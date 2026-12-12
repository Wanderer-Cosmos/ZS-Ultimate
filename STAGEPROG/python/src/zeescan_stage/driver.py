"""Python driver for the Z-scan translation stage (IMS MicroLYNX indexer on COM1).

Implements specs/001-stage-positioner/spec.md. Requirement IDs in comments
(R-1, LIM-1, MOV-2, ...) refer to that spec; section 4 of the spec is the
source of truth for every limit in `Limits`.

Port of the LabVIEW VIs in STAGEPROG/stage:

    SerialConnect2.vi  -> Stage.__init__      (COM1, 9600 8N1, no flow control)
    intialize2.vi      -> Stage.initialize()  (MUNIT in mm, optional POS=0, speed)
    SetSpeed.vi        -> Stage.set_speed()   (VI = start, VM = max velocity)
    Movrel.vi          -> Stage.move_rel()    (MOVR <mm>)
    HOME.vi            -> Stage.home()        (MOVA 0)
    SerialPOS.vi       -> Stage.position      (PRINT POS)
    SerialDisconnect2  -> Stage.close()

Every move and speed change is checked before anything is written to the
port. A refused request raises LimitError or StageBusyError (both StageError)
with the warning text from spec section 6.4, logs it at WARNING, and sends
nothing.
"""

from __future__ import annotations

import dataclasses
import logging
import math
import re
import sys
import time
from dataclasses import dataclass
from numbers import Real

import serial

log = logging.getLogger("zeescan_stage")

# Same expression the LabVIEW initialise VI sends: 51200 microsteps/rev on a
# 0.062" lead screw, converted to cm (/2.54) and then mm (/10).
MUNIT_COMMANDS = ("MUNIT=51200/0.062", "MUNIT=MUNIT/2.54", "MUNIT=MUNIT/10")
STEPS_PER_MM = 51200 / 0.062 / 2.54 / 10  # 32512.066
DECIMALS = 4                               # R-6: commands carry 4 decimals
RESOLUTION_MM = 10 ** -DECIMALS
_EPS = RESOLUTION_MM / 2


@dataclass(frozen=True)
class Limits:
    """Allowed ranges, spec section 4 (R-1, R-3)."""

    travel_min: float = 0.0
    travel_max: float = 150.0
    vel_min: float = 0.5
    vel_max: float = 23.62

    def shifted(self, offset: float) -> "Limits":
        """Travel limits moved by `offset` mm (ZER-2)."""
        return dataclasses.replace(self, travel_min=round(self.travel_min + offset, DECIMALS),
                                   travel_max=round(self.travel_max + offset, DECIMALS))

    def contains(self, position: float) -> bool:
        return self.travel_min - _EPS <= position <= self.travel_max + _EPS


DEFAULT_LIMITS = Limits()
MAX_VEL_MM_S = DEFAULT_LIMITS.vel_max
TRAVEL_MM = DEFAULT_LIMITS.travel_max - DEFAULT_LIMITS.travel_min
DEFAULT_VEL_MM_S = 10.0


class StageError(RuntimeError):
    """Communication or controller problem (CON-2, CON-3), or a refused request."""


class LimitError(StageError, ValueError):
    """A requested value is outside the allowed ranges; nothing was sent (LIM-1 to LIM-5)."""


class StageBusyError(StageError):
    """A move was requested while the stage is moving; nothing was sent (LIM-6)."""


# ---- formatting (spec 6.4: 3 decimals for mm, 2 for mm/s, ASCII minus so the
# messages print on a cp1252 Windows console) ----
def _mm(v: float) -> str:
    return f"{v:.3f}"


def _signed(v: float) -> str:
    return f"{v:+.3f}"


def _vel(v: float) -> str:
    return f"{v:.2f}"


# ---- pure checks (no I/O); the GUI uses them for live validation (LIM-8) ----
def as_number(field: str, value) -> float:
    """R-5 / LIM-3: accept only finite real numbers (not bool, text or expressions)."""
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(float(value)):
        raise LimitError(f"{field} not accepted: {value!r} isn't a plain number. "
                         "Use a number such as -1.5 or 12.25.")
    return float(value)


def parse_number(field: str, text: str) -> float:
    """Parse operator-typed text strictly: '−1.5', '+2', '0,5' are fine; '1+200', 'nan' are not."""
    s = str(text).strip().replace("−", "-").replace(",", ".")
    if not re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)", s):
        raise LimitError(f"{field} not accepted: {text!r} isn't a plain number. "
                         "Use a number such as -1.5 or 12.25.")
    return as_number(field, float(s))


def check_target(target: float, limits: Limits, *, position: float | None = None,
                 distance: float | None = None) -> None:
    """R-1 / LIM-1: raise LimitError (W-1 or W-2) if `target` is outside the travel limits."""
    if limits.contains(target):
        return
    if distance is not None and position is not None:
        end = "detector" if target < limits.travel_min else "lens"
        raise LimitError(
            f"Move not sent: it would end at {_mm(target)} mm, past the {end} end. "
            f"From {_mm(position)} mm you can move {_signed(limits.travel_min - position)} "
            f"to {_signed(limits.travel_max - position)} mm.")
    raise LimitError(
        f"Move not sent: {_mm(target)} mm is outside the travel limits. "
        f"Enter a position from {_mm(limits.travel_min)} to {_mm(limits.travel_max)} mm.")


def check_speed(max_vel: float, start_vel: float | None, limits: Limits) -> None:
    """R-3, R-4 / LIM-2: raise LimitError (W-3 or W-4) for a disallowed speed."""
    vm = as_number("Max velocity", max_vel)
    if not limits.vel_min <= vm <= limits.vel_max:
        raise LimitError(f"Speed not set: {_vel(vm)} mm/s is outside "
                         f"{_vel(limits.vel_min)} to {_vel(limits.vel_max)} mm/s.")
    if start_vel is not None:
        vi = as_number("Start velocity", start_vel)
        if not 0 < vi < vm:
            raise LimitError(f"Speed not set: start velocity {vi:.3f} mm/s must be above 0 "
                             f"and below the max velocity ({_vel(vm)} mm/s).")


SWEEP_DIRECTIONS = ("to_detector", "to_lens")


def sweep_end(direction: str, limits: Limits) -> float:
    """SWP-2: where a full-travel move goes. The lens end is travel_max, the detector end travel_min."""
    if direction == "to_detector":
        return limits.travel_min
    if direction == "to_lens":
        return limits.travel_max
    raise LimitError(f"Move not sent: unknown direction {direction!r}. "
                     "Use 'to_detector' or 'to_lens'.")


def outside_limits_message(position: float, limits: Limits) -> str:
    """W-9 (LIM-9)."""
    return (f"The stage reports {_mm(position)} mm, outside the travel limits "
            f"{_mm(limits.travel_min)} to {_mm(limits.travel_max)} mm. "
            "Only moves that end inside the limits are allowed.")


def plan_move(value: float, *, relative: bool, position: float, limits: Limits) -> tuple[float, float]:
    """Check a move without any I/O. Returns (target, rounded value) or raises LimitError.

    Covers R-1, R-2, R-5, R-6 (LIM-1, LIM-3, LIM-4).
    """
    v = round(as_number("Distance" if relative else "Target position", value), DECIMALS)
    if relative:
        if v == 0:
            raise LimitError("Move not sent: the distance is 0 mm. Enter a distance other "
                             "than 0 (smallest step 0.0001 mm).")
        target = round(position + v, DECIMALS)
        check_target(target, limits, position=position, distance=v)
    else:
        target = v
        check_target(target, limits)
    return target, v


# ---- raw command allow-list (R-7 / LIM-5) ----
_READ_ONLY = re.compile(r"\s*(PRINT\s+[A-Z][A-Z0-9_]*)?\s*", re.I)
_STOP = re.compile(r"\s*SSTP\s+[01]\s*", re.I)
_MOVE = re.compile(r"\s*(MOVR|MOVA)\s+(\S+)\s*", re.I)
_SPEED = re.compile(r"\s*(VM|VI)\s*=\s*(\S+)\s*", re.I)


class Stage:
    def __init__(self, port: str = "COM1", timeout: float = 2.0, limits: Limits = DEFAULT_LIMITS):
        """Open the serial port (CON-1) and check where the stage is (LIM-9)."""
        self.timeout = timeout
        self.limits = limits
        self.ser = serial.Serial(port, 9600, bytesize=8, parity="N", stopbits=1,
                                 xonxoff=False, rtscts=False, timeout=0.05)
        self._send("")  # sync: an empty line returns just the prompt
        pos = self.position
        if not self.limits.contains(pos):
            log.warning("%s", outside_limits_message(pos, self.limits))

    # ---- connection -------------------------------------------------------
    def close(self) -> None:
        if self.ser.is_open:
            self.ser.close()

    def __enter__(self) -> "Stage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- low level --------------------------------------------------------
    def _send(self, cmd: str, timeout: float | None = None) -> str:
        """Write one command, return its output (echo and prompt removed). CON-2, CON-3."""
        self.ser.reset_input_buffer()
        self.ser.write((cmd + "\r").encode("ascii"))
        log.debug("sent %r", cmd)
        buf = bytearray()
        deadline = time.monotonic() + (timeout or self.timeout)
        while True:
            b = self.ser.read(1)
            if b:
                buf += b
                # The prompt ('>' ok, '?' error) comes after the echoed line.
                if b in (b">", b"?") and b"\n" in buf:
                    break
            elif time.monotonic() > deadline:
                raise StageError(f"No reply to {cmd!r} within {timeout or self.timeout:.0f} s. "
                                 "Check that the controller is on and the cable is in RS-232 IN.")
        text = buf.decode("ascii", "replace")
        _echo, _, rest = text.partition("\r\n")
        if text.endswith("?"):
            raise StageError(f"Controller rejected command {cmd!r}")
        return rest[:-1].strip()

    def _refuse(self, err: StageError) -> StageError:
        """LIM-7: log a refusal at WARNING and hand the error back to be raised."""
        log.warning("%s", err)
        return err

    def command(self, cmd: str, timeout: float | None = None) -> str:
        """Send a raw command if R-7 allows it; MOVR/MOVA/VM/VI are range-checked (LIM-5)."""
        if any(c in cmd for c in ":;\r\n"):
            raise self._refuse(self._not_allowed(cmd))
        if _READ_ONLY.fullmatch(cmd) or _STOP.fullmatch(cmd):
            return self._send(cmd, timeout)
        m = _MOVE.fullmatch(cmd)
        if m:
            verb, value = m.group(1).upper(), self._parse_raw(m.group(2))
            self._prepare_move(value, relative=verb == "MOVR")
            return self._send(cmd, timeout)
        m = _SPEED.fullmatch(cmd)
        if m:
            name, value = m.group(1).upper(), self._parse_raw(m.group(2))
            try:
                if name == "VM":
                    check_speed(value, self.query_float("VI"), self.limits)
                else:
                    check_speed(self.query_float("VM"), value, self.limits)
            except LimitError as e:
                raise self._refuse(e) from None
            return self._send(cmd, timeout)
        raise self._refuse(self._not_allowed(cmd))

    def _parse_raw(self, text: str) -> float:
        try:
            return parse_number("Value", text)
        except LimitError as e:
            raise self._refuse(e) from None

    @staticmethod
    def _not_allowed(cmd: str) -> LimitError:
        return LimitError(f"Command not sent: {cmd!r} isn't allowed directly. Only PRINT queries, "
                          "SSTP, and range-checked MOVR, MOVA, VM and VI can be sent; use the "
                          "Stage methods for anything else.")

    def query(self, var: str) -> str:
        if not re.fullmatch(r"[A-Z0-9_]+", var, re.I):
            raise self._refuse(self._not_allowed(f"PRINT {var}"))
        return self._send(f"PRINT {var}")

    def query_float(self, var: str) -> float:
        return float(self.query(var))

    # ---- state ------------------------------------------------------------
    @property
    def position(self) -> float:
        """Current position in mm (PRINT POS)."""
        return self.query_float("POS")

    @property
    def moving(self) -> bool:
        return self.query("MVG").upper() == "TRUE"

    @property
    def speed(self) -> tuple[float, float]:
        """(start velocity VI, max velocity VM) in mm/s."""
        return self.query_float("VI"), self.query_float("VM")

    @property
    def version(self) -> str:
        return self.query("VER").split("=")[-1].strip()

    # ---- checks without moving (LIM-8) -------------------------------------
    def check_move(self, value: float, *, relative: bool, position: float | None = None) -> str | None:
        """Return the warning text a move would get, or None if it's allowed. Sends nothing
        if `position` is given (use the last polled position for live validation)."""
        try:
            plan_move(value, relative=relative,
                      position=self.position if position is None else position, limits=self.limits)
        except LimitError as e:
            return str(e)
        return None

    def check_speed(self, max_vel: float) -> str | None:
        """Return the warning text for a max velocity, or None if allowed (no I/O)."""
        try:
            check_speed(max_vel, None, self.limits)
        except LimitError as e:
            return str(e)
        return None

    # ---- setup ------------------------------------------------------------
    def initialize(self, set_zero: bool = False, start_vel: float | None = None,
                   max_vel: float | None = None) -> None:
        """Equivalent of intialize2.vi: set mm units, optionally zero and set speed."""
        for c in MUNIT_COMMANDS:
            self._send(c)
        if set_zero:
            self.set_zero()
        if max_vel is not None:
            self.set_speed(max_vel, start_vel)

    def set_zero(self) -> None:
        """Declare the current position 0 mm (POS=0) and shift the limits with it (ZER-2)."""
        pos = self.position
        self._send("POS=0")
        self.limits = self.limits.shifted(-pos)
        log.info("Zero set at former %s mm; travel limits now %s to %s mm",
                 _mm(pos), _mm(self.limits.travel_min), _mm(self.limits.travel_max))

    def set_speed(self, max_vel: float, start_vel: float | None = None) -> None:
        """SetSpeed.vi: VI = start velocity, VM = max velocity (mm/s). LIM-2, SPD-3."""
        try:
            vm = as_number("Max velocity", max_vel)
            check_speed(vm, start_vel if start_vel is not None else self.query_float("VI"),
                        self.limits)
        except LimitError as e:
            raise self._refuse(e) from None
        if start_vel is not None:
            self._send(f"VI={start_vel:.4f}")
        self._send(f"VM={vm:.4f}")

    # ---- motion -----------------------------------------------------------
    def _prepare_move(self, value: float, *, relative: bool) -> tuple[float, float]:
        """All checks for a move (LIM-1, LIM-3, LIM-4, LIM-6). Returns (target, value)."""
        try:
            as_number("Distance" if relative else "Target position", value)
            if self.moving:
                raise StageBusyError("Move not sent: the stage is still moving. "
                                     "Wait for it to stop, or press Stop motion.")
            return plan_move(value, relative=relative, position=self.position, limits=self.limits)
        except (LimitError, StageBusyError) as e:
            raise self._refuse(e) from None

    def move_rel(self, mm: float, wait: bool = True) -> float:
        """Movrel.vi (MOVR, MOV-2). +mm is towards the lens, −mm towards the detector.
        Returns the target position."""
        target, d = self._prepare_move(mm, relative=True)
        self._send(f"MOVR {d:.{DECIMALS}f}")
        if wait:
            self.wait_for_stop(distance=abs(d))
        return target

    def move_abs(self, mm: float, wait: bool = True) -> float:
        """Move to an absolute position in mm (MOVA, MOV-3). Returns the target position."""
        before = None
        target, x = self._prepare_move(mm, relative=False)
        if wait:
            before = self.position
        self._send(f"MOVA {x:.{DECIMALS}f}")
        if wait:
            self.wait_for_stop(distance=abs(x - before))
        return target

    def home(self, wait: bool = True) -> float:
        """HOME.vi: MOVA 0, back to POS=0 (MOV-6). Not a limit-switch home."""
        return self.move_abs(0.0, wait=wait)

    def sweep(self, direction: str) -> float:
        """SWP-2, SWP-6: one blocking move from wherever the stage is to the detector end
        ("to_detector") or the lens end ("to_lens"), with every range check. Sends nothing if
        the stage is already there. Returns the final position."""
        try:
            end = sweep_end(direction, self.limits)
        except LimitError as e:
            raise self._refuse(e) from None
        if abs(self.position - end) <= _EPS * 10:
            return self.position
        self.move_abs(end, wait=True)
        return self.position

    def stop(self) -> None:
        """Decelerate and stop the current move (SSTP 0, STP-1). Never refused."""
        self._send("SSTP 0")

    def wait_for_stop(self, distance: float | None = None, timeout: float | None = None,
                      poll: float = 0.1) -> float:
        """Block until MVG is FALSE; returns the final position in mm (MOV-7).

        LIM-10: stops the stage and raises StageError if the move takes longer than
        1.5 × distance / VM + 5 s.
        """
        if timeout is None:
            _vi, vm = self.speed
            span = distance if distance is not None else TRAVEL_MM
            timeout = span / max(vm, 1e-3) * 1.5 + 5.0
        deadline = time.monotonic() + timeout
        time.sleep(poll)
        while self.moving:
            if time.monotonic() > deadline:
                self.stop()
                raise StageError(f"Move did not finish within {timeout:.1f} s; stage stopped.")
            time.sleep(poll)
        return self.position


def main() -> None:
    """Read-only status check (`uv run stage-status [COM1]`): does not move the stage."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    port = sys.argv[1] if len(sys.argv) > 1 else "COM1"
    with Stage(port) as s:
        vi, vm = s.speed
        lim = s.limits
        print(f"Controller firmware : {s.version}")
        print(f"Position            : {s.position:.3f} mm")
        print(f"Travel limits       : {lim.travel_min:.3f} to {lim.travel_max:.3f} mm")
        print(f"Speed VI / VM       : {vi:.3f} / {vm:.3f} mm/s "
              f"(VM allowed {lim.vel_min:.2f} to {lim.vel_max:.2f})")
        print(f"Moving              : {s.moving}")
