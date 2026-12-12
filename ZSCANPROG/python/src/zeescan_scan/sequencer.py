"""The scan itself (spec 003 sections 5.2, 5.4 to 5.6). Owns the stage and the scope. No Qt.

`Scan.run()` is called on a worker thread and returns when the scan is done or finished.
Everything it does is one step after another: move, settle, read the position, check the
scope's setup, take the traces, read the position again, save the point (SEQ-3). It never
blocks for longer than one query, one transfer or one 100 ms poll, so `stop()` acts within
about 200 ms (NFR-1).

The other methods (`stop`, `pause`, `resume`, `retry`, `skip`, `check_again`,
`continue_new`, `reconnect`, `finish`, `set_notes`) may be called from any thread.

The scope is only read (SCO-1): this module calls `setup`, `arm_single`, `start`, `stop`,
`done`, `condition`, `read`, `recover` and `local`, never a setter.
"""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable

from zeescan_scope import __version__ as scope_version
from zeescan_scope.driver import EmptyRecord, ScopeError, Setup, eng
from zeescan_stage import __version__ as stage_version
from zeescan_stage.driver import StageError

from . import __version__
from .plan import TOLERANCE_MM, Plan, approach, mm
from .reduce import DEFAULT_ROLES, ROLES, PointData, SignalConfig, curves, signal
from .sim import Clock
from .writer import ScanWriter, WriteError, check_root, curve_text, free_bytes

log = logging.getLogger("zeescan_scan")

WAITING = ("paused", "stopped", "fault")
ENDED = ("done", "finished", "failed")
MOVE_POLL = 0.1
TRIGGER_POLL = 0.02


@dataclass
class ScanSettings:
    """Everything about a scan that isn't the plan."""

    name: str = "scan"
    root: str = ""
    roles: dict[int, str] = field(default_factory=lambda: dict(DEFAULT_ROLES))
    signal: SignalConfig = field(default_factory=SignalConfig)
    sample: dict = field(default_factory=dict)      # Z-16 and the DAT-5 header fields
    notes: str = ""


@dataclass(frozen=True)
class Snapshot:
    """What the window shows of a running scan (LIV-6)."""

    state: str = "idle"          # starting, approach, scanning, paused, stopped, fault, done, finished, failed
    pausing: bool = False        # STP-4
    fault: str = ""              # notrigger, changed, notatpoint, device, disk
    device: str = ""             # for fault "device": stage or scope
    message: str = ""            # the banner's text (P-1 to P-5), or why the scan couldn't start
    changes: tuple[str, ...] = ()
    pass_i: int = 0
    point_i: int = 0
    trace_i: int = 0
    position: float | None = None
    target: float | None = None
    traces_done: int = 0
    traces_total: int = 0
    folder: str = ""
    auto_trigger: bool = False   # SCO-5


class _Stop(Exception):
    pass


class _Fault(Exception):
    def __init__(self, kind: str, message: str, device: str = "", changes: tuple[str, ...] = ()):
        super().__init__(message)
        self.kind, self.message, self.device, self.changes = kind, message, device, changes


def setup_changes(old: Setup, new: Setup, channels: tuple[int, ...]) -> list[str]:
    """SCO-6 / FLT-2: every difference that matters, as "CH1 scale 500 mV/div → 1 V/div"."""
    out: list[str] = []
    for n in channels:
        a, b = old.channel(n), new.channel(n)
        if a.display != b.display:
            out.append(f"CH{n} switched {'on' if b.display else 'off'}")
        if abs(a.vdiv - b.vdiv) > 1e-9 * max(a.vdiv, b.vdiv, 1e-12):
            out.append(f"CH{n} scale {eng(a.vdiv, 'V')}/div → {eng(b.vdiv, 'V')}/div")
        if abs(a.offset - b.offset) > 1e-9:
            out.append(f"CH{n} offset {eng(a.offset, 'V')} → {eng(b.offset, 'V')}")
        if abs(a.position - b.position) > 1e-9:
            out.append(f"CH{n} position {a.position:g} div → {b.position:g} div")
        if a.coupling != b.coupling:
            out.append(f"CH{n} coupling {a.coupling} → {b.coupling}")
        if a.probe != b.probe:
            out.append(f"CH{n} probe ×{a.probe} → ×{b.probe}")
        if a.bandwidth != b.bandwidth:
            out.append(f"CH{n} bandwidth {a.bandwidth} → {b.bandwidth}")
    if abs(old.tdiv - new.tdiv) > 1e-9 * max(old.tdiv, new.tdiv):
        out.append(f"Timebase {eng(old.tdiv, 's')}/div → {eng(new.tdiv, 's')}/div")
    if old.record_length != new.record_length:
        out.append(f"Record length {old.record_length:,} → {new.record_length:,} points")
    a, b = old.trigger, new.trigger
    if a.source != b.source:
        out.append(f"Trigger source {a.source} → {b.source}")
    if a.slope != b.slope:
        out.append(f"Trigger slope {a.slope} → {b.slope}")
    if abs(a.level - b.level) > 1e-9:
        out.append(f"Trigger level {eng(a.level, 'V')} → {eng(b.level, 'V')}")
    if abs(a.position - b.position) > 1e-9:
        out.append(f"Trigger position {a.position:g} % → {b.position:g} %")
    return out


class Scan:
    def __init__(self, stage, scope, plan: Plan, settings: ScanSettings, *, clock: Clock | None = None,
                 on_event: Callable[[str, object], None] | None = None,
                 reopen: Callable[[str], object] | None = None,
                 disk_free: Callable = free_bytes, now: Callable[[], datetime] = datetime.now,
                 stage_info: dict | None = None):
        self.stage, self.scope = stage, scope
        self.plan, self.settings = plan, settings
        self.clock = clock or Clock()
        self.on_event = on_event or (lambda kind, data: None)
        self.reopen = reopen
        self.disk_free, self.now = disk_free, now
        self.stage_info = stage_info or {}

        self.state = "idle"
        self.fault: _Fault | None = None
        self.pass_i = self.point_i = self.trace_i = 0
        self.position: float | None = None
        self.target: float | None = None
        self.points: list[list[PointData]] = [[] for _ in range(plan.n_passes)]
        self.setup: Setup | None = None
        self.setup_no = 1
        self.channels: tuple[int, ...] = ()
        self.auto = False
        self.writer: ScanWriter | None = None
        self.message = ""

        self._stop_evt = threading.Event()
        self._pause_req = False
        self._cmds: queue.Queue = queue.Queue()
        self._at_point = False           # the stage is at the current point and settled
        self._setup_checked = False
        self._redo = False
        self._cur: PointData | None = None
        self._t_start: datetime | None = None
        self._first_trace = 0
        self._noted_extra: set[int] = set()
        self._seq = 0

    # ---- from any thread ----------------------------------------------------------------------
    def stop(self) -> None:
        """STP-1: acts at once."""
        self._stop_evt.set()
        self._cmds.put("stop")

    def pause(self, on: bool = True) -> None:
        """STP-3, STP-4: hold before the next point; pause(False) cancels it."""
        if self.state in ("approach", "scanning"):
            self._pause_req = on
            self._emit()

    def resume(self) -> None:
        self._cmds.put("resume")

    def retry(self) -> None:
        self._cmds.put("retry")

    def skip(self) -> None:
        self._cmds.put("skip")

    def check_again(self) -> None:
        self._cmds.put("check_again")

    def continue_new(self) -> None:
        self._cmds.put("continue_new")

    def reconnect(self) -> None:
        self._cmds.put("reconnect")

    def finish(self) -> None:
        self._cmds.put("finish")

    def set_notes(self, text: str) -> None:
        """SEQ-8: notes stay editable; a changed note is saved as an event."""
        self.settings.notes = text
        if self.writer:
            self.writer.event("note", text)

    @property
    def active(self) -> bool:
        return self.state not in ("idle",) + ENDED

    # ---- events ------------------------------------------------------------------------------------
    def snapshot(self) -> Snapshot:
        f = self.fault
        done = (self.pass_i * self.plan.n + self.point_i) * self.plan.traces + self.trace_i
        return Snapshot(state=self.state, pausing=self._pause_req and self.state in ("approach", "scanning"),
                        fault=f.kind if f else "", device=f.device if f else "",
                        message=f.message if f else self.message, changes=f.changes if f else (),
                        pass_i=min(self.pass_i, self.plan.n_passes - 1), point_i=self.point_i,
                        trace_i=self.trace_i, position=self.position, target=self.target,
                        traces_done=min(done, self.plan.total_traces), traces_total=self.plan.total_traces,
                        folder=str(self.writer.folder) if self.writer else "", auto_trigger=self.auto)

    def _emit(self) -> None:
        self.on_event("progress", self.snapshot())

    def _set(self, state: str) -> None:
        self.state = state
        self._emit()

    def _event(self, kind: str, detail: str = "") -> None:
        if self.writer:
            self.writer.event(kind, detail)

    # ---- device calls -------------------------------------------------------------------------------
    def _scope(self, fn):
        """CON-4: a timeout or VISA error is retried once after recover()."""
        try:
            return fn()
        except EmptyRecord:
            raise
        except ScopeError as e:
            log.warning("scope: %s; recovering", e)
            try:
                self.scope.recover()
                return fn()
            except EmptyRecord:
                raise
            except ScopeError as e2:
                raise _Fault("device", self._p4("scope", str(e2)), device="scope") from e2

    def _stage(self, fn):
        try:
            return fn()
        except StageError as e:
            raise _Fault("device", self._p4("stage controller", str(e)), device="stage") from e

    def _p4(self, what: str, detail: str) -> str:
        i = self.point_i + 1
        return (f"The {what} isn't responding. {detail} The scan is paused at point {i}; reconnect, "
                f"then resume. Point {i} is measured again.")

    def _check_stop(self) -> None:
        if self._stop_evt.is_set():
            raise _Stop

    def _sleep(self, seconds: float, step: float = MOVE_POLL) -> None:
        """Wait in short slices so Stop is seen in time."""
        left = seconds
        while left > 1e-9:
            self._check_stop()
            s = min(step, left)
            self.clock.sleep(s)
            left -= s
        self._check_stop()

    # ---- the scan -------------------------------------------------------------------------------------
    def run(self) -> None:
        try:
            self._begin()
        except (WriteError, _Fault, StageError, ScopeError) as e:
            self.message = getattr(e, "message", str(e))
            log.error("scan not started: %s", self.message)
            if self.writer:
                self.writer.event("fault", self.message)
                self.writer.finish("fault")
            self._set("failed")
            return
        while self.state not in ENDED:
            if self.state in WAITING:
                self._handle(self._cmds.get())
            else:
                self._advance()

    def _begin(self) -> None:
        """SEQ-1, after the confirmation: disk, setup, folder, speed."""
        self._set("starting")
        plan, st = self.plan, self.settings
        setup = self._scope(self.scope.setup)
        self.channels = setup.on
        if not self.channels:                                                         # W-10
            raise _Fault("start", "Switch on at least one channel on the scope. This program only "
                                  "reads the scope's settings.")
        check_root(st.root, plan.size_bytes(len(self.channels), setup.record_length), self.disk_free)
        self.setup = setup
        mode = setup.trigger.mode
        self.auto = mode in ("AUTO", "ALEVEL")                                        # SCO-1, SCO-5
        self.auto_mode = mode if self.auto else "AUTO"
        roles = {ch: st.roles.get(ch, "rec") for ch in self.channels}
        with_t = "oa" in roles.values() or "ca" in roles.values()
        meta = {
            "program": {"zeescan-scan": __version__, "zeescan-stage": stage_version,
                        "zeescan-scope": scope_version},
            "name": st.name, "sample": st.sample, "notes": st.notes,
            "plan": {"start": plan.start, "end": plan.end, "step": plan.step, "points": plan.n,
                     "traces_per_point": plan.traces, "settle_s": plan.settle, "speed_mm_s": plan.speed,
                     "trigger_wait_s": plan.wait, "takeup_mm": plan.takeup, "passes": plan.passes,
                     "end_action": plan.end_action,
                     "pass_positions": [list(p) for p in plan.pass_points],
                     "pass_directions": list(plan.pass_names)},
            "stage": self.stage_info, "scope": {"idn": getattr(self.scope, "idn", ""),
                                                "trigger_mode": "AUTO" if self.auto else "NORMAL"},
            "roles": {f"CH{ch}": ROLES[r] for ch, r in roles.items()},
            "signal": {"measure": st.signal.measure, "gate_s": st.signal.gate,
                       "baseline": st.signal.baseline, "normalise_points": st.signal.norm_k},
        }
        self.writer = ScanWriter(st.root, st.name, self.channels, meta, setup, with_t=with_t,
                                 trig_mode=mode if self.auto else "NORMAL",
                                 disk_free=self.disk_free, now=self.now)
        self._event("start", plan.describe())
        _vi, vm = self._stage(lambda: self.stage.speed)
        if abs(vm - plan.speed) > 0.005:                                              # spec 001 SPD-3
            self._stage(lambda: self.stage.set_speed(plan.speed))
        self.position = self._stage(lambda: self.stage.position)
        self._set("approach")

    def _advance(self) -> None:
        try:
            self._point()
        except _Stop:
            self._enter_stopped()
        except _Fault as f:
            self._enter_fault(f)

    def _enter_stopped(self) -> None:
        """STP-1: stop both devices; the trace in progress is dropped."""
        for fn in (self._halt_stage, self.scope.stop):
            try:
                fn()
            except (StageError, ScopeError) as e:
                log.warning("while stopping: %s", e)
        self._refresh_position()
        self.fault = None
        self._pause_req = False
        self._event("stop", f"pass {self.pass_i + 1}, point {self.point_i + 1}, {self.trace_i} traces taken")
        self._local()
        self._set("stopped")

    def _enter_fault(self, f: _Fault) -> None:
        if f.device == "scope":
            try:
                self._halt_stage()
            except StageError:
                pass
        elif f.device == "stage":
            try:
                self.scope.stop()
            except ScopeError:
                pass
        self.fault = f
        self._pause_req = False
        self._event("fault", f"{f.kind}: {f.message}")
        if f.device != "scope":
            self._local()
        self._set("fault")

    def _halt_stage(self) -> None:
        if self.stage.moving:
            self.stage.stop()

    def _refresh_position(self) -> None:
        try:
            self.position = self.stage.position
        except StageError:
            pass

    def _local(self) -> None:
        """SCO-3: while the scan waits, the scope's own keys work."""
        try:
            self.scope.local()
        except Exception as e:  # noqa: BLE001
            log.warning("go to local failed: %s", e)

    # ---- one point (SEQ-3) --------------------------------------------------------------------------------
    def _point(self) -> None:
        plan = self.plan
        target = plan.pass_points[self.pass_i][self.point_i]
        direction = plan.pass_dirs[self.pass_i]
        self.target = target
        first = self.pass_i == 0 and self.point_i == 0
        if not self._at_point:
            self.state = "approach" if first else "scanning"
            self._go_to(target, direction)                       # steps 1 to 3
            self._at_point = True
            self._setup_checked = False
            self._start_point(target)
        self.state = "scanning"
        if not self._setup_checked:                              # step 4
            self._check_setup()
            self._setup_checked = True
        self._emit()
        while self.trace_i < plan.traces:                        # step 5
            self._check_stop()
            frame = self._acquire()
            self._take(frame)
            self.trace_i += 1
            self._emit()
            if self.trace_i < plan.traces and self.writer.low_disk():      # FLT-5
                raise _Fault("disk", f"Less than 1 GB free on {self.writer.folder.anchor or self.writer.folder}. "
                                     "Free some space, then resume.")
        self._end_point()                                        # steps 6 and 7

    def _go_to(self, target: float, direction: int) -> None:
        pos = self._stage(lambda: self.stage.position)
        self.position = pos
        targets, skipped = approach(pos, target, direction, self.plan.takeup, self.stage.limits)
        if skipped:                                              # SEQ-2
            self._event("approach", f"take-up skipped: {mm(target - direction * self.plan.takeup)} mm "
                                    "is outside the travel limits")
        if len(targets) > 1:
            self._event("approach", f"take-up to {mm(targets[0])} mm, then {mm(target)} mm")
        for t in targets:
            self._move(t)
        self._sleep(self.plan.settle)                            # step 2
        pos = self._stage(lambda: self.stage.position)           # step 3
        self.position = pos
        if abs(pos - target) > TOLERANCE_MM + 1e-9:              # FLT-4, P-3
            raise _Fault("notatpoint", f"The stage is at {mm(pos)} mm, not at {mm(target)} mm. Check "
                                       "that nothing blocks the stage, then retry the move.")

    def _move(self, target: float) -> None:
        """SEQ-6: an absolute move with every spec 001 check; this thread polls MVG (NFR-1)."""
        self._check_stop()
        start = self.position if self.position is not None else target
        if abs(start - target) < 1e-9:
            return
        self._stage(lambda: self.stage.move_abs(target, wait=False))
        self._emit()
        limit = abs(target - start) / max(self.plan.speed, 1e-3) * 1.5 + 5.0      # spec 001 LIM-10
        t0 = self.clock.now()
        while True:
            self.clock.sleep(MOVE_POLL)
            self._check_stop()
            if not self._stage(lambda: self.stage.moving):
                return
            if self.clock.now() - t0 > limit:
                self._stage(self.stage.stop)
                raise _Fault("device", self._p4("stage controller", f"The move to {mm(target)} mm did not "
                                                f"finish within {limit:.1f} s; the stage was stopped."),
                             device="stage")
            self._refresh_position()
            self._emit()

    def _start_point(self, target: float) -> None:
        self.trace_i = 0
        self._t_start = self.now()
        self._first_trace = self.writer.count + 1
        self._cur = PointData(pass_no=self.pass_i + 1, direction=self.plan.pass_names[self.pass_i],
                              point=self.point_i + 1, target=target, position=self.position,
                              signals={c: [] for c in self.channels}, clipped={c: 0 for c in self.channels})

    def _check_setup(self) -> None:
        """SCO-6: read the setup; any difference from the scan's setup pauses with FLT-2."""
        new = self._scope(self.scope.setup)
        for n in new.on:
            if n not in self.channels and n not in self._noted_extra:
                self._noted_extra.add(n)
                self._event("note", f"CH{n} was switched on during the scan; it is not recorded")
        changes = setup_changes(self.setup, new, self.channels)
        if changes:
            self._new_setup = new
            i = self.point_i + 1
            raise _Fault("changed", f"The scope's settings changed at point {i}. {'. '.join(changes)}. "
                                    "Traces with different settings can't be compared directly. Put the "
                                    "setting back on the scope and press Check again, or continue with the "
                                    f"new settings: point {i} is then measured with them and the change is "
                                    "noted in the data.", changes=tuple(changes))

    def _acquire(self):
        """SEQ-4: one new acquisition, armed now."""
        plan, scope = self.plan, self.scope
        channels, setup = self.channels, self.setup
        self._seq += 1
        if self.auto:                                            # spec 002 ACQ-1
            for _ in range(5):
                self._scope(lambda: scope.start(self.auto_mode))
                self._sleep(setup.record_time + 0.05, TRIGGER_POLL)
                self._scope(scope.stop)
                self._scope(scope.condition)
                try:
                    return self._scope(lambda: scope.read(channels, setup, self._seq))
                except EmptyRecord:
                    continue
            raise _Fault("device", self._p4("scope", "It returned no record five times in a row."),
                         device="scope")
        self._scope(scope.arm_single)                            # spec 002 ACQ-2
        t0 = self.clock.now()
        while True:
            self.clock.sleep(TRIGGER_POLL)
            self._check_stop()
            if self._scope(scope.done):
                break
            if self.clock.now() - t0 > plan.wait:                # FLT-1, P-1
                self._scope(scope.stop)
                i, pos = self.point_i + 1, mm(self.position)
                raise _Fault("notrigger", f"No trigger at point {i} of {plan.n} ({pos} mm). The scope "
                                          f"hasn't triggered for {plan.wait:g} s. Check that the laser is "
                                          f"firing and the trigger cable is in. The stage stays at {pos} mm; "
                                          f"{self.trace_i} of {plan.traces} traces of this point are saved.")
        try:
            return self._scope(lambda: scope.read(channels, setup, self._seq))
        except EmptyRecord as e:
            raise _Fault("device", self._p4("scope", str(e)), device="scope") from e

    def _take(self, frame) -> None:
        cur, cfg = self._cur, self.settings.signal
        self.writer.trace(frame, pass_no=cur.pass_no, point=cur.point, target=cur.target, position=cur.position)
        t = frame.time
        for tr in frame.traces:
            cur.signals[tr.ch].append(signal(t, tr.volts, cfg))
            if tr.clipped:                                       # FLT-6
                cur.clipped[tr.ch] += 1
                self._event("clip", f"CH{tr.ch}, trace {self.writer.count}, point {cur.point}")

    def _end_point(self) -> None:
        cur = self._cur
        after = self._stage(lambda: self.stage.position)         # step 6
        self.position = after
        if abs(after - cur.position) > TOLERANCE_MM + 1e-9:      # SEQ-5
            cur.status = "moved"
        elif self._redo:
            cur.status = "redone"
        self.writer.close_point(True)
        self._write_point(cur, after)
        self.points[self.pass_i].append(cur)
        self._event("point done", f"pass {cur.pass_no}, point {cur.point}, {mm(cur.position)} mm")
        self.on_event("point", cur)
        self._next_point()

    def _write_point(self, cur: PointData, after: float | None) -> None:
        """DAT-3."""
        pts = self.points[self.pass_i] + [cur]
        row = [cur.pass_no, cur.direction, cur.point, f"{cur.target:.4f}", f"{cur.position:.4f}",
               "" if after is None else f"{after:.4f}",
               self._t_start.isoformat(timespec="milliseconds"), self.now().isoformat(timespec="milliseconds"),
               self.trace_i, self._first_trace if self.trace_i else "",
               self._first_trace + self.trace_i - 1 if self.trace_i else "", self.setup_no, cur.status]
        for c in self.channels:
            row += [f"{cur.mean(c):.6g}", f"{cur.std(c):.6g}", cur.clipped.get(c, 0)]
        roles = self.settings.roles
        if "oa" in [roles.get(c) for c in self.channels] or "ca" in [roles.get(c) for c in self.channels]:
            if cur.status == "skipped":
                row += ["", "", ""]
            else:
                cv = curves(pts, {c: roles.get(c, "rec") for c in self.channels}, self.settings.signal.norm_k)
                row += ["" if a is None else f"{a[-1]:.6g}" for a in (cv.oa, cv.ca, cv.ratio)]
        self.writer.point(row)

    def _next_point(self) -> None:
        self._cur = None
        self._at_point = False
        self._redo = False
        self.trace_i = 0
        self.point_i += 1
        if self.point_i >= self.plan.n:
            self.point_i = 0
            self.pass_i += 1
        if self.pass_i >= self.plan.n_passes:
            self._done()
        elif self._pause_req:                                    # STP-3
            self._pause_req = False
            self.fault = None
            self._event("pause", f"before pass {self.pass_i + 1}, point {self.point_i + 1}")
            self._local()
            self._set("paused")
        else:
            self._emit()

    # ---- ending ---------------------------------------------------------------------------------------------
    def _curve_files(self, final: bool = True) -> dict[str, str]:
        """DAT-5: one old-format table per pass, each normalised on its own."""
        st = self.settings
        roles = {c: st.roles.get(c, "rec") for c in self.channels}
        sample = st.sample
        header = {"Name of scan": st.name, "Date": self.writer.started.strftime("%Y-%m-%d %H:%M:%S"),
                  "Sample": sample.get("sample", ""), "Solvent": sample.get("solvent", ""),
                  "Wavelength": sample.get("wavelength_nm", ""), "Beam waist": sample.get("waist_um", ""),
                  "Focal length": sample.get("focal_mm", ""), "Energy": sample.get("energy", ""),
                  "Aperture size": sample.get("aperture", ""),
                  "Linear transmission": sample.get("linear_transmission", ""),
                  "Notes": st.notes.replace("\n", " ")}
        files = {}
        for i, pts in enumerate(self.points):
            cv = curves(pts, roles, st.signal.norm_k, final=final)
            if cv.raw_ca is None or cv.raw_oa is None or not len(cv.position):
                continue
            rows = []
            for k in range(len(cv.position)):
                trans = cv.raw_ca[k] / cv.raw_oa[k] if cv.raw_oa[k] else float("nan")
                rows.append((cv.position[k], cv.raw_ca[k], cv.raw_oa[k], trans, cv.ratio[k]))
            files["curve.txt" if i == 0 else f"curve_pass{i + 1}.txt"] = curve_text(header, rows)
        return files

    def _done(self) -> None:
        """SEQ-7."""
        plan = self.plan
        self.pass_i, self.point_i = plan.n_passes - 1, plan.n
        if plan.end_action == "back" and self.position is not None \
                and abs(self.position - plan.first) > TOLERANCE_MM:
            try:
                self.target = plan.first
                self._move(plan.first)
                self._refresh_position()
                self._event("end", f"back at the start, {mm(plan.first)} mm")
            except (_Stop, _Fault) as e:
                self._event("end", f"the move back to the start didn't finish: {e}")
        self._event("end", "done")
        self.writer.finish("done", self._curve_files(), notes=self.settings.notes)
        self._local()
        self._set("done")

    def _finish(self) -> None:
        """STP-2: close the files with what was measured."""
        self._event("end", "finished after a stop")
        self.writer.finish("stopped", self._curve_files(), notes=self.settings.notes)
        self._set("finished")

    # ---- commands while waiting --------------------------------------------------------------------------------
    def _handle(self, cmd: str) -> None:
        state, kind = self.state, self.fault.kind if self.fault else ""
        if cmd == "stop":
            if state != "stopped":
                self._stop_evt.clear()
                self._enter_stopped()
            return
        if cmd == "finish" and state == "stopped":
            return self._finish()
        self._stop_evt.clear()
        if state == "paused" and cmd == "resume":
            return self._go("resume", "")
        if state == "stopped" and cmd == "resume":               # STP-2: the point is measured again
            self._reset_point()
            return self._go("resume", f"pass {self.pass_i + 1}, point {self.point_i + 1} measured again")
        if state != "fault":
            return
        if kind == "notrigger" and cmd == "retry":               # FLT-1: its traces so far are kept
            return self._go("resume", "retry after no trigger")
        if kind == "notrigger" and cmd == "skip":
            return self._skip()
        if kind == "changed" and cmd == "check_again":           # FLT-2
            self._setup_checked = False
            return self._go("resume", "setup checked again")
        if kind == "changed" and cmd == "continue_new":
            self.setup_no += 1
            self.setup = self._new_setup
            self.writer.add_setup(self.setup_no, self.setup)
            self._event("setup change", "; ".join(self.fault.changes))
            self._setup_checked = True
            return self._go("resume", f"continuing with setup {self.setup_no}")
        if kind == "notatpoint" and cmd == "retry":              # FLT-4
            self._at_point = False
            self.writer.close_point(False)
            return self._go("resume", "retry the move")
        if kind == "disk" and cmd == "resume":                   # FLT-5
            return self._go("resume", "after low disk")
        if kind == "device" and cmd == "reconnect":              # FLT-3
            return self._reconnect()

    def _go(self, event: str, detail: str) -> None:
        self.fault = None
        self._event(event, detail)
        self._set("scanning")

    def _reset_point(self) -> None:
        """Drop the point in progress: its traces stay on disk with kept = 0."""
        self.writer.close_point(False)
        self._redo = self._redo or self.trace_i > 0 or self._at_point
        self._at_point = False
        self._cur = None
        self.trace_i = 0

    def _skip(self) -> None:
        cur = self._cur
        cur.status = "skipped"
        self.writer.close_point(False)
        self._write_point(cur, None)
        self.points[self.pass_i].append(cur)
        self._event("skip", f"pass {cur.pass_no}, point {cur.point}")
        self.on_event("point", cur)
        self.fault = None
        self.state = "scanning"
        self._next_point()

    def _reconnect(self) -> None:
        dev = self.fault.device
        try:
            if self.reopen is not None:
                new = self.reopen(dev)
                if dev == "stage":
                    self.stage = new
                else:
                    self.scope = new
            elif dev == "scope":
                self.scope.recover()
            else:
                _ = self.stage.position
        except (StageError, ScopeError) as e:
            self.fault = replace_fault(self.fault, self._p4("stage controller" if dev == "stage" else "scope", str(e)))
            self._emit()
            return
        self._event("resume", f"{dev} reconnected")
        self.fault = None
        self._reset_point()
        self._refresh_position()
        self._local()
        self._set("stopped")


def replace_fault(f: _Fault, message: str) -> _Fault:
    return _Fault(f.kind, message, f.device, f.changes)
