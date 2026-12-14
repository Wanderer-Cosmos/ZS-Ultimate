"""Yokogawa DL1700 protocol over NI-VISA (spec 002 section 3) and allowed values (section 4).

Everything the program sends to the scope goes through `DL1700`. Malformed values are
refused before anything is sent (SET-1); everything else is sent, read back, and a note is
returned when the scope stored something else (SET-2), because the scope snaps out-of-range
values silently.

    uv run scope-read [file.csv] [--resource GPIB0::7::INSTR]     (RD-1)
"""

from __future__ import annotations

import csv
import logging
import math
import re
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import numpy as np
import pyvisa
from pyvisa import constants

log = logging.getLogger("zeescan_scope")

DEFAULT_RESOURCE = "GPIB0::7::INSTR"
IDN_PREFIX = "YOKOGAWA,7017"
COUNTS_PER_DIV = 3072            # section 3: volts = counts * RANG / 3072 + OFFS
ADC_HI, ADC_LO = 16256, -16384   # section 3: clip limits, relative to the screen centre
CHANNELS = (1, 2, 3, 4)


# ---- allowed values (section 4) ---------------------------------------------------------
def _ladder_125(lo: float, hi: float) -> tuple[float, ...]:
    out, decade = [], 10.0 ** math.floor(math.log10(lo))
    while decade <= hi * 1.0001:
        for m in (1, 2, 5):
            v = float(f"{m * decade:.3g}")
            if lo * 0.9999 <= v <= hi * 1.0001:
                out.append(v)
        decade *= 10
    return tuple(out)


VDIV_X1 = _ladder_125(2e-3, 10.0)           # A-1, probe x1
PROBES = (1, 10, 100)                        # A-2
POSITION_RANGE = (-4.0, 4.0)                 # A-3
COUPLINGS = ("AC", "DC", "GND", "DC50")      # A-5
BANDWIDTHS = ("FULL", "100MHZ", "20MHZ")     # A-6
TDIVS = _ladder_125(1e-9, 50.0)              # A-7
RECORD_LENGTHS = (1000, 10000, 100000)       # A-8
TRIG_MODES = ("AUTO", "ALEVEL", "NORMAL")    # A-9
TRIG_SOURCES = ("1", "2", "3", "4", "EXTERNAL", "LINE")   # A-10
SLOPES = ("RISE", "FALL", "BOTH")
DC50_MAX_V = 5.0                             # A-13, assumed (spec Q-1)


def vdiv_ladder(probe: int = 1) -> tuple[float, ...]:
    """A-1: the V/div steps for a probe factor."""
    return tuple(float(f"{v * probe:.3g}") for v in VDIV_X1)


def tdiv_ladder() -> tuple[float, ...]:
    return TDIVS


def step(ladder: tuple[float, ...], value: float, direction: int) -> float:
    """The next ladder value above (+1) or below (-1) `value` (which may be off the ladder)."""
    if direction > 0:
        return next((v for v in ladder if v > value * 1.0001), ladder[-1])
    return next((v for v in reversed(ladder) if v < value * 0.9999), ladder[0])


class ScopeError(Exception):
    """The scope did not answer, answered something unexpected, or VISA failed (CON-3)."""


class ScopeTimeout(ScopeError):
    pass


class NotDL1700(ScopeError):
    pass


class SettingError(ScopeError, ValueError):
    """SET-1 / SAFE-1: refused before anything was sent."""


class EmptyRecord(ScopeError):
    """No completed acquisition on the scope (section 3: empty block)."""


_PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "k": 1e3}
_NUMBER = re.compile(r"\s*([-+−]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(\S*)\s*")


def parse_value(value, unit: str = "") -> float:
    """A-12: '500m', '500 mV', '0.5', '2 ms', 1e-3 -> float. Raises SettingError otherwise.

    After the number only a unit prefix (p n u µ m k) and/or `unit` may follow.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise SettingError(f"{value!r} is not a number")
    if isinstance(value, str):
        m = _NUMBER.fullmatch(value)
        if not m:
            raise SettingError(f"'{value.strip()}' is not a number")
        num, rest = m.group(1).replace("−", "-"), m.group(2)
        factor = 1.0
        if unit and rest.lower().endswith(unit.lower()):
            rest = rest[: len(rest) - len(unit)]
        if rest:
            if rest not in _PREFIX:
                raise SettingError(f"'{value.strip()}' is not a value{' in ' + unit if unit else ''}")
            factor = _PREFIX[rest]
        v = float(num) * factor
    else:
        v = float(value)
    if not math.isfinite(v):
        raise SettingError(f"{value!r} is not a finite number")
    return v


def eng(value: float, unit: str = "", digits: int = 3) -> str:
    """1e-3, 'V' -> '1 mV'; 2.5e-6, 's' -> '2.5 µs'. Uses a typographic minus."""
    if value == 0 or not math.isfinite(value):
        return f"0 {unit}".strip() if value == 0 else str(value)
    exp = int(math.floor(math.log10(abs(value)) / 3) * 3)
    exp = max(-12, min(3, exp))
    prefix = {-12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k"}[exp]
    txt = f"{value / 10 ** exp:.{digits}g}"
    return f"{txt} {prefix}{unit}".replace("-", "−").strip()


# ---- data ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class ChannelSetup:
    n: int
    display: bool
    vdiv: float
    position: float
    offset: float
    coupling: str
    probe: int
    bandwidth: str


@dataclass(frozen=True)
class TriggerSetup:
    mode: str          # the scope's mode: AUTO, ALEVEL, NORMAL, SINGLE, NSINGLE
    source: str
    level: float
    slope: str
    position: float    # percent


@dataclass(frozen=True)
class Timebase:
    tdiv: float
    record_length: int


@dataclass(frozen=True)
class Setup:
    channels: tuple[ChannelSetup, ...]
    tdiv: float
    record_length: int
    trigger: TriggerSetup

    def channel(self, n: int) -> ChannelSetup:
        return self.channels[n - 1]

    @property
    def on(self) -> tuple[int, ...]:
        return tuple(c.n for c in self.channels if c.display)

    @property
    def record_time(self) -> float:
        return 10 * self.tdiv


def to_volts(counts: np.ndarray, scale: float, offs: float) -> np.ndarray:
    return counts.astype(np.float64) * (scale / COUNTS_PER_DIV) + offs


def time_axis(n: int, srat: float, trig_index: int) -> np.ndarray:
    """DSP-3: sample i is at (i - WAV:TRIG?) / sample rate."""
    return (np.arange(n, dtype=np.float64) - trig_index) / srat


def clipped(counts: np.ndarray, position: float) -> bool:
    c = counts.astype(np.int32) + int(round(position * COUNTS_PER_DIV))
    return bool(np.any(c >= ADC_HI) or np.any(c <= ADC_LO))


def parse_block(raw: bytes) -> np.ndarray:
    """IEEE 488.2 definite block of big-endian int16 -> counts (possibly empty)."""
    raw = raw.lstrip()
    if raw[:1] != b"#" or len(raw) < 2 or not raw[1:2].isdigit():
        raise ScopeError(f"not a data block: {raw[:16]!r}")
    nd = int(raw[1:2])
    if nd == 0:
        body = raw[2:].rstrip(b"\r\n")
    else:
        size = int(raw[2:2 + nd])
        body = raw[2 + nd: 2 + nd + size]
        if len(body) != size:
            raise ScopeError(f"block truncated: {len(body)} of {size} bytes")
    if len(body) % 2:
        raise ScopeError("block has an odd number of bytes")
    return np.frombuffer(body, dtype=">i2").astype(np.int16)


@dataclass(frozen=True)
class Trace:
    ch: int
    counts: np.ndarray
    scale: float        # WAV:RANG? = V/div
    offs: float         # WAV:OFFS?
    position: float
    clipped: bool

    @property
    def volts(self) -> np.ndarray:
        return to_volts(self.counts, self.scale, self.offs)


@dataclass(frozen=True)
class Frame:
    seq: int
    t_wall: datetime
    srat: float
    trig_index: int
    traces: tuple[Trace, ...]
    setup: Setup
    meta: dict = field(default_factory=dict, compare=False)

    @property
    def n(self) -> int:
        return len(self.traces[0].counts) if self.traces else 0

    @property
    def dt(self) -> float:
        return 1.0 / self.srat

    @property
    def t0(self) -> float:
        return -self.trig_index / self.srat

    @property
    def time(self) -> np.ndarray:
        return time_axis(self.n, self.srat, self.trig_index)

    def trace(self, ch: int) -> Trace | None:
        return next((t for t in self.traces if t.ch == ch), None)


# ---- reply parsing --------------------------------------------------------------------------
def _bandwidth(reply: str) -> str:
    r = reply.strip().upper()
    if r.startswith("FULL"):
        return "FULL"
    try:
        hz = float(r)
    except ValueError:
        return r
    return f"{round(hz / 1e6)}MHZ"


def parse_channel(n: int, reply: str) -> ChannelSetup:
    """':CHANn?' with header off: DISPLAY;VDIV;POSITION;COUPLING;PROBE;OFFSET;BWIDTH;..."""
    f = reply.split(";")
    try:
        return ChannelSetup(n=n, display=f[0].strip() == "1", vdiv=float(f[1]), position=float(f[2]),
                            coupling=f[3].strip().upper(), probe=int(float(f[4])), offset=float(f[5]),
                            bandwidth=_bandwidth(f[6]))
    except (IndexError, ValueError) as e:
        raise ScopeError(f"unexpected reply to :CHAN{n}?: {reply!r}") from e


def parse_trigger(mode: str, simple: str, position: str) -> TriggerSetup:
    """':TRIG:SIMP?' with header off: SOURCE;LEVEL;SLOPE;COUPLING;HFREJECTION;HYSTERESIS."""
    f = simple.split(";")
    try:
        return TriggerSetup(mode=mode.strip().upper(), source=f[0].strip().upper(), level=float(f[1]),
                            slope=f[2].strip().upper(), position=float(position))
    except (IndexError, ValueError) as e:
        raise ScopeError(f"unexpected trigger reply: {simple!r}") from e


def _close(a: float, b: float, rel: float = 1e-3) -> bool:
    return abs(a - b) <= rel * max(abs(a), abs(b), 1e-12)


# ---- the scope ------------------------------------------------------------------------------
class DL1700:
    """One open session to the scope. Use from one thread only (spec NFR-1)."""

    def __init__(self, resource: str = DEFAULT_RESOURCE, timeout: float = 3.0, rm=None):
        self.resource = resource
        try:
            self.rm = rm or pyvisa.ResourceManager()
            self.inst = self.rm.open_resource(resource, read_termination=None,
                                              write_termination="\n", timeout=int(timeout * 1000))
        except (pyvisa.errors.Error, OSError, ValueError) as e:
            raise ScopeError(f"Couldn't open {resource}: {e}") from e
        self._len: int | None = None
        try:
            self.inst.clear()        # CON-1: drop replies another program or a timeout left behind
        except pyvisa.errors.VisaIOError as e:
            self.inst.close()
            raise self._wrap(e, "device clear") from e
        idn = self.query("*IDN?")                      # CON-1
        if not idn.startswith(IDN_PREFIX):
            self.inst.close()
            raise NotDL1700(f"{resource} is not a DL1700 ({idn})")
        self.idn = idn
        self.firmware = idn.split(",")[-1]
        self.write(":COMM:HEAD OFF;:COMM:VERB ON")
        self.at_connect = {
            "running": bool(int(self.query(":STAT:COND?")) & 1),
            "trig_mode": self.query(":TRIG:MODE?").upper(),
            "filt1": self.query(":STAT:FILT1?").upper(),
            "wav": self.query(":WAV:TRAC?;:WAV:FORM?;:WAV:BYT?;:WAV:STAR?;:WAV:END?").split(";"),
        }
        self._mode: str | None = self.at_connect["trig_mode"]
        self._init_session()
        log.info("connected %s: %s", resource, idn)

    def _init_session(self) -> None:
        self.write("*CLS;:STAT:FILT1 FALL;:WAV:FORM WORD;:WAV:BYT MSBF")
        self._len = None
        self.errors()

    # ---- low level -------------------------------------------------------------------------
    def write(self, cmd: str) -> None:
        log.debug("send %s", cmd)
        try:
            self.inst.write(cmd)
        except pyvisa.errors.VisaIOError as e:
            raise self._wrap(e, cmd) from e

    def _read(self, cmd: str) -> bytes:
        try:
            return self.inst.read_raw()
        except pyvisa.errors.VisaIOError as e:
            raise self._wrap(e, cmd) from e

    def query(self, cmd: str) -> str:
        self.write(cmd)
        return self._read(cmd).decode("ascii", "replace").strip()

    def _wrap(self, e: pyvisa.errors.VisaIOError, cmd: str) -> ScopeError:
        if e.error_code == constants.StatusCode.error_timeout:
            return ScopeTimeout(f"No reply from the scope to {cmd.split(';')[0]}")
        return ScopeError(f"GPIB error on {cmd.split(';')[0]}: {e.description}")

    def errors(self) -> list[str]:
        """CON-4: drain :STAT:ERR?."""
        out = []
        for _ in range(16):
            e = self.query(":STAT:ERR?")
            if e.startswith("0"):
                break
            out.append(e)
            log.warning("scope error %s", e)
        return out

    # ---- setup -------------------------------------------------------------------------------
    def channel(self, n: int) -> ChannelSetup:
        return parse_channel(n, self.query(f":CHAN{n}?"))

    def trigger(self) -> TriggerSetup:
        t = parse_trigger(self.query(":TRIG:MODE?"), self.query(":TRIG:SIMP?"), self.query(":TRIG:POS?"))
        self._mode = t.mode                 # also picks up a mode set on the front panel
        return t

    def setup(self) -> Setup:
        return Setup(channels=tuple(self.channel(n) for n in CHANNELS),
                     tdiv=float(self.query(":TIM:TDIV?")),
                     record_length=int(float(self.query(":ACQ:RLEN?"))),
                     trigger=self.trigger())

    def _apply(self, cmds: list[str]) -> list[str]:
        for c in cmds:
            log.info("set %s", c)
            self.write(c)
        return [f"The scope reported an error: {e}" for e in self.errors()]

    def set_channel(self, n: int, *, dc50_ok: bool = False, **changes) -> tuple[ChannelSetup, list[str]]:
        """CHN-1..7. Returns the stored setup and SET-2 notes. DC50 needs dc50_ok (SAFE-1)."""
        if n not in CHANNELS:
            raise SettingError(f"There is no channel {n}")
        unknown = set(changes) - {"display", "vdiv", "position", "offset", "coupling", "probe", "bandwidth"}
        if unknown:
            raise SettingError(f"Unknown channel setting {sorted(unknown)}")
        want: dict = {}
        cmds: list[str] = []
        if "probe" in changes:                          # first: it rescales V/div
            p = int(parse_value(changes["probe"]))
            if p not in PROBES:
                raise SettingError(f"Probe must be one of {', '.join(f'×{x}' for x in PROBES)}")
            want["probe"] = p
            cmds.append(f":CHAN{n}:PROB {p}")
        if "vdiv" in changes:
            v = parse_value(changes["vdiv"], "V")
            if v <= 0:
                raise SettingError("V/div must be above 0")
            want["vdiv"] = v
            cmds.append(f":CHAN{n}:VDIV {v:.6g}")
        if "offset" in changes:
            want["offset"] = parse_value(changes["offset"], "V")
            cmds.append(f":CHAN{n}:OFFS {want['offset']:.6g}")
        if "position" in changes:
            want["position"] = round(parse_value(changes["position"], "div"), 2)
            cmds.append(f":CHAN{n}:POS {want['position']:.2f}")
        if "coupling" in changes:
            c = str(changes["coupling"]).upper()
            if c not in COUPLINGS:
                raise SettingError(f"Coupling must be one of {', '.join(COUPLINGS)}")
            if c == "DC50" and not dc50_ok:
                raise SettingError("DC50 (50 Ω) needs the SAFE-1 check first")
            want["coupling"] = c
            cmds.append(f":CHAN{n}:COUP {c}")
        if "bandwidth" in changes:
            b = str(changes["bandwidth"]).upper()
            if b not in BANDWIDTHS:
                raise SettingError(f"Bandwidth must be one of {', '.join(BANDWIDTHS)}")
            want["bandwidth"] = b
            cmds.append(f":CHAN{n}:BWID {b}")
        if "display" in changes:
            want["display"] = bool(changes["display"])
            cmds.append(f":CHAN{n}:DISP {'ON' if want['display'] else 'OFF'}")
        notes = self._apply(cmds)
        got = self.channel(n)
        notes += self._compare(f"CH{n}", want, got, {"vdiv": ("V/div", "V"), "offset": ("offset", "V"),
                                                    "position": ("position", "div")})
        return got, notes

    def set_timebase(self, tdiv=None, record_length=None) -> tuple[Timebase, list[str]]:
        """TIM-1, TIM-2."""
        want: dict = {}
        cmds: list[str] = []
        if tdiv is not None:
            t = parse_value(tdiv, "s")
            if t <= 0:
                raise SettingError("T/div must be above 0")
            want["tdiv"] = t
            cmds.append(f":TIM:TDIV {t:.6g}")
        if record_length is not None:
            r = int(parse_value(record_length))
            if r not in RECORD_LENGTHS:
                raise SettingError(f"Record length must be one of {', '.join(f'{x:,}' for x in RECORD_LENGTHS)}")
            want["record_length"] = r
            cmds.append(f":ACQ:RLEN {r}")
        notes = self._apply(cmds)
        got = Timebase(float(self.query(":TIM:TDIV?")), int(float(self.query(":ACQ:RLEN?"))))
        notes += self._compare("Timebase", want, got, {"tdiv": ("T/div", "s"), "record_length": ("record length", "")})
        self._len = None
        return got, notes

    def set_trigger(self, **changes) -> tuple[TriggerSetup, list[str]]:
        """TRG-1..3. mode is AUTO, ALEVEL or NORMAL; SINGLE is only used by arm_single()."""
        unknown = set(changes) - {"mode", "source", "level", "slope", "position"}
        if unknown:
            raise SettingError(f"Unknown trigger setting {sorted(unknown)}")
        want: dict = {}
        cmds: list[str] = []
        if "mode" in changes:
            m = str(changes["mode"]).upper()
            if m not in TRIG_MODES:
                raise SettingError(f"Trigger mode must be one of {', '.join(TRIG_MODES)}")
            want["mode"] = m
            cmds.append(f":TRIG:MODE {m}")
        if "source" in changes:
            s = str(changes["source"]).upper().removeprefix("CH")
            s = {"EXT": "EXTERNAL"}.get(s, s)
            if s not in TRIG_SOURCES:
                raise SettingError("Trigger source must be CH1 to CH4, EXT or LINE")
            want["source"] = s
            cmds.append(f":TRIG:SIMP:SOUR {s}")
        if "slope" in changes:
            sl = str(changes["slope"]).upper()
            if sl not in SLOPES:
                raise SettingError(f"Slope must be one of {', '.join(SLOPES)}")
            want["slope"] = sl
            cmds.append(f":TRIG:SIMP:SLOP {sl}")
        if "level" in changes:
            want["level"] = parse_value(changes["level"], "V")
            cmds.append(f":TRIG:SIMP:LEV {want['level']:.6g}")
        if "position" in changes:
            want["position"] = parse_value(changes["position"], "%")
            cmds.append(f":TRIG:POS {want['position']:.3f}")
        notes = self._apply(cmds)
        got = self.trigger()
        notes += self._compare("Trigger", want, got, {"level": ("level", "V"), "position": ("position", "%")})
        self._len = None
        return got, notes

    @staticmethod
    def _compare(what: str, want: dict, got, units: dict) -> list[str]:
        """SET-2: one note per value the scope stored differently."""
        notes = []
        for key, asked in want.items():
            stored = getattr(got, key)
            same = _close(asked, stored) if isinstance(asked, float) else asked == stored
            if not same:
                label, unit = units.get(key, (key, ""))
                fmt = (lambda v: eng(v, unit)) if isinstance(asked, float) and unit not in ("%", "div") \
                    else (lambda v: f"{v:g} {unit}".strip() if isinstance(v, float) else str(v))
                notes.append(f"{what} {label}: the scope set {fmt(stored)} (asked {fmt(asked)})")
        for n in notes:
            log.warning("%s", n)
        return notes

    # ---- acquisition (ACQ-1, ACQ-2, ACQ-5) ------------------------------------------------------
    def condition(self) -> int:
        return int(self.query(":STAT:COND?"))

    def _set_mode(self, mode: str) -> None:
        """Send :TRIG:MODE only when it changes: a :STAR right after any :TRIG:MODE takes
        about 1 s instead of 0.15 s on the scope (section 3)."""
        if self._mode != mode:
            self.write(f":TRIG:MODE {mode}")
            self._mode = mode

    def start(self, mode: str = "AUTO") -> None:
        """ACQ-1: free-running acquisition; stop() after one record time keeps a new record."""
        self._set_mode(mode)
        self.write(":STAR")

    def arm_single(self) -> None:
        """ACQ-2: stop, clear the done latch (the stop may have set it), arm one acquisition."""
        self.write(":STOP")
        self.query(":STAT:EESR?")
        self._set_mode("SINGLE")
        self.write(":STAR")

    def done(self) -> bool:
        """Bit 0 of EESR latches when the run state falls (FILT1 FALL). Reading clears it."""
        return bool(int(self.query(":STAT:EESR?")) & 1)

    def stop(self) -> None:
        self.write(":STOP")

    def read(self, channels, setup: Setup, seq: int = 0) -> Frame:
        """ACQ-6, ACQ-7: one frame from the record the scope holds. Raises EmptyRecord."""
        n, srat, trig = self.query(":WAV:LENG?;:TIM:SRAT?;:WAV:TRIG?").split(";")
        n, srat, trig = int(float(n)), float(srat), int(float(trig))
        if n <= 0:
            raise EmptyRecord("The scope holds no record")
        if n != self._len:
            self.write(f":WAV:STAR 0;:WAV:END {n - 1}")
            self._len = n
        traces = []
        for ch in channels:
            rng, offs = (float(x) for x in self.query(f":WAV:TRAC {ch};:WAV:RANG?;:WAV:OFFS?").split(";"))
            self.write(":WAV:SEND?")
            counts = parse_block(self._read(":WAV:SEND?"))
            if counts.size == 0:
                raise EmptyRecord(f"CH{ch} has no complete record")
            pos = setup.channel(ch).position
            traces.append(Trace(ch, counts, rng, offs, pos, clipped(counts, pos)))
        return Frame(seq=seq, t_wall=datetime.now(), srat=srat, trig_index=trig,
                     traces=tuple(traces), setup=setup)

    # ---- connection ------------------------------------------------------------------------------
    def recover(self) -> None:
        """CON-3: device clear, *CLS, status filter, header off, IDN check."""
        log.warning("recovering the GPIB session")
        try:
            self.inst.clear()
        except pyvisa.errors.VisaIOError as e:
            raise self._wrap(e, "device clear") from e
        self.write(":COMM:HEAD OFF;:COMM:VERB ON")
        self._init_session()
        self._mode = None                   # unknown after a failure: send it next time
        if not self.query("*IDN?").startswith(IDN_PREFIX):
            raise NotDL1700("The scope no longer answers as a DL1700")

    def local(self) -> None:
        """PNL-1: go to local, so the front panel works."""
        try:
            self.inst.control_ren(constants.RENLineOperation.address_gtl)
        except (pyvisa.errors.VisaIOError, AttributeError) as e:
            log.warning("go to local failed: %s", e)

    def close(self, trig_mode: str | None = None, restore: bool = True) -> None:
        """CON-2: never leave SINGLE; restore filter, transfer settings and run state; local."""
        try:
            if restore:
                self.write(":STOP")
                mode = (trig_mode or self.at_connect["trig_mode"]).upper()
                if mode not in TRIG_MODES:
                    mode = "NORMAL"
                trac, form, byt, star, end = self.at_connect["wav"]
                self.write(f":TRIG:MODE {mode};:STAT:FILT1 {self.at_connect['filt1']};"
                           f":WAV:TRAC {trac};:WAV:FORM {form};:WAV:BYT {byt};"
                           f":WAV:STAR {star};:WAV:END {end}")
                if self.at_connect["running"]:
                    self.write(":STAR")
                self.errors()
            self.local()
        finally:
            try:
                self.inst.close()
            except Exception:  # noqa: BLE001
                pass
            log.info("closed %s", self.resource)

    def __enter__(self) -> "DL1700":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def write_frame_csv(frame: Frame, path: Path) -> None:
    """time_s, CHn_V... with 7 significant digits (also used by the recorder, REC-2)."""
    cols = [frame.time] + [t.volts for t in frame.traces]
    header = "time_s," + ",".join(f"CH{t.ch}_V" for t in frame.traces)
    np.savetxt(path, np.column_stack(cols), delimiter=",", fmt="%.7g", header=header, comments="")


def main(argv: list[str] | None = None) -> int:
    """RD-1: read the channels that are on into one CSV; stop/start like the window does."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    args = list(sys.argv[1:] if argv is None else argv)
    resource = DEFAULT_RESOURCE
    if "--resource" in args:
        i = args.index("--resource")
        resource = args[i + 1]
        del args[i:i + 2]
    out = Path(args[0]) if args else Path(f"scope_{datetime.now():%Y%m%d-%H%M%S}.csv")
    with DL1700(resource) as s:
        setup = s.setup()
        chans = setup.on
        if not chans:
            print("No channel is on.")
            return 1
        s.stop()
        s.condition()                      # returns once STOP has been processed
        try:
            frame = s.read(chans, setup)
        except EmptyRecord as e:
            print(f"{e}. Let the scope trigger once, then try again.")
            return 1
    write_frame_csv(frame, out)
    print(f"{out}: {frame.n} points, {', '.join(f'CH{c}' for c in chans)}, "
          f"{eng(frame.srat, 'S/s')}, trigger at index {frame.trig_index}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
