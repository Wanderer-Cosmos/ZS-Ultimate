"""GPIB worker thread for the window (spec 002 NFR-1, ACQ, CON-3, REC, PNL).

The worker owns the DL1700 and lives in its own QThread. The window never talks to the
scope: it sends requests through queued signals and receives frames, setups, notes,
refusals and errors. The acquisition loop is a chain of single-shot timers, so between
any two GPIB operations the thread's event loop runs and Stop or a setting change is
handled at once (ACQ-5, ACQ-8).

Per frame (spec section 5.2):
  AUTO / AUTO LEVEL  start -> wait one record time + 50 ms -> stop -> read (ACQ-1)
  NORMAL             arm_single -> poll the done latch -> read (ACQ-2)
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from . import viewmodel as vm
from .driver import DEFAULT_RESOURCE, DL1700, EmptyRecord, Frame, ScopeError, SettingError, Setup, eng
from .recorder import Recorder, RecordError

log = logging.getLogger("zeescan_scope")

REFRESH_S = 2.0          # ACQ-9
AUTO_MARGIN_S = 0.05     # ACQ-1
AUTO_TRIES = 3
WAIT_TRIGGER_S = 0.5     # ACQ-3
PROGRESS_MS = 250


class ScopeWorker(QObject):
    connected = Signal(str, object)          # IDN, Setup
    setup_changed = Signal(object)           # Setup
    frame = Signal(object)                   # Frame
    state = Signal(str, str)                 # state, detail (DSP-6)
    fps = Signal(float)
    notes = Signal(list)                     # SET-2 / CON-4 notes
    refused = Signal(str)                    # SET-1, SAFE-1, REC-4: nothing was sent
    failed = Signal(str)                     # CON-3: offline
    logged = Signal(str, str)                # message, kind (info, ok, warn, err)
    dc50_checked = Signal(int, bool, str)    # SAFE-1
    recording = Signal(int, float, str)      # traces, MB, folder (REC-9)
    recording_started = Signal(str)          # folder
    recording_stopped = Signal(str)          # reason

    def __init__(self, resource: str = DEFAULT_RESOURCE, timeout: float = 3.0, rm=None):
        super().__init__()
        self.resource, self.timeout, self.rm = resource, timeout, rm
        self.scope: DL1700 | None = None
        self.setup: Setup | None = None
        self.mode = "AUTO"            # the window's trigger mode (A-9)
        self.loop: str | None = None  # "run", "single" or None
        self.phase: str | None = None # "auto" or "armed" while a frame is under way
        self.held = False
        self.seq = 0
        self.tries = 0
        self.errors_in_row = 0
        self.t_phase = 0.0
        self.t_refresh = 0.0
        self.t_last_frame = 0.0
        self.rate = 0.0
        self.waiting_shown = False
        self.recorder: Recorder | None = None
        self.recorder_factory = Recorder
        self.history: dict[int, list[vm.TraceSummary]] = {1: [], 2: [], 3: [], 4: []}
        self._resume_loop: str | None = None
        self._loop_before_offline: str | None = None
        self.step_timer: QTimer | None = None
        self.progress_timer: QTimer | None = None
        self.idle_timer: QTimer | None = None

    # ---- lifecycle (CON-1, CON-2) -------------------------------------------------------------
    @Slot()
    def open(self) -> None:
        if self.step_timer is None:
            self.step_timer = QTimer(self)
            self.step_timer.setSingleShot(True)
            self.step_timer.timeout.connect(self._step)
            self._step_fn = None
            self.progress_timer = QTimer(self)
            self.progress_timer.setInterval(PROGRESS_MS)
            self.progress_timer.timeout.connect(self._progress)
            self.idle_timer = QTimer(self)
            self.idle_timer.setInterval(int(REFRESH_S * 1000))
            self.idle_timer.timeout.connect(self._idle_refresh)
        try:
            self.scope = DL1700(self.resource, timeout=self.timeout, rm=self.rm)
            self.mode = vm.window_mode(self.scope.at_connect["trig_mode"])
            self.setup = self._shown(self.scope.setup())
        except ScopeError as e:
            self.scope = None
            self._offline(f"Couldn't connect to the scope on {self.resource}. {e}")
            return
        self.t_refresh = time.monotonic()
        self.errors_in_row = 0
        self.connected.emit(self.scope.idn, self.setup)
        self.logged.emit(f"Connected to {self.scope.idn} on {self.resource}", "ok")
        self.idle_timer.start()
        resume, self._loop_before_offline = self._loop_before_offline, None
        if resume == "run" or (resume is None and self.scope.at_connect["running"]):
            self.run()        # the scope was running, or the program was before it went offline
        else:
            self._state("Idle")

    @Slot()
    def close(self) -> None:
        self._halt()
        if self.idle_timer:
            self.idle_timer.stop()
        self._stop_recording("window closed")
        if self.scope:
            try:
                self.scope.close(trig_mode=self.mode)
            except ScopeError as e:
                log.warning("close: %s", e)
            self.scope = None

    @Slot()
    def reconnect(self) -> None:
        if self.scope is not None:
            try:
                self.scope.close(restore=False)
            except ScopeError:
                pass
            self.scope = None
        self.open()

    # ---- loop control (ACQ-1 .. ACQ-5) --------------------------------------------------------------
    @Slot()
    def run(self) -> None:
        if self._ready():
            self.loop = "run"
            self._restart()

    @Slot()
    def single(self) -> None:
        if self._ready():
            self.loop = "single"
            self._restart()

    @Slot()
    def stop(self) -> None:
        if not self.scope or self.held:
            return
        self.loop = None
        self._abort()
        self._state("Idle")

    def _ready(self) -> bool:
        return self.scope is not None and not self.held and self.setup is not None

    def _halt(self) -> None:
        """Stop timers and forget the frame under way (no GPIB)."""
        self.loop = None
        self.phase = None
        if self.step_timer:
            self.step_timer.stop()
        if self.progress_timer:
            self.progress_timer.stop()

    def _abort(self) -> None:
        """ACQ-5 / ACQ-8: stop the acquisition under way; its data is discarded."""
        was = self.phase
        self.phase = None
        if self.step_timer:
            self.step_timer.stop()
        if self.progress_timer:
            self.progress_timer.stop()
        if was and self.scope:
            self._guard(self.scope.stop)

    def _restart(self) -> None:
        self._abort()
        self._schedule(0, self._next_frame)

    def _schedule(self, seconds: float, fn) -> None:
        """Run fn once after `seconds` (replaces anything scheduled before)."""
        self.step_timer.stop()
        self._step_fn = fn
        self.step_timer.start(max(0, int(seconds * 1000)))

    def _step(self) -> None:
        fn, self._step_fn = self._step_fn, None
        if fn:
            fn()

    def _next_frame(self) -> None:
        if not self.loop or not self.scope or self.held:
            return
        if time.monotonic() - self.t_refresh > REFRESH_S and not self._refresh():
            return
        if not self.setup.on:                                        # ACQ-7
            self.loop = None
            self._state("Idle", "No channel is on")
            return
        self.tries = 0
        self._begin()

    def _begin(self) -> None:
        self.t_phase = time.monotonic()
        self.waiting_shown = False
        if self.mode == "NORMAL":                                   # ACQ-2
            if not self._guard(self.scope.arm_single):
                return
            self.phase = "armed"
            self._schedule(self._poll_s(), self._poll)
        else:                                                       # ACQ-1
            if not self._guard(lambda: self.scope.start(self.mode)):
                return
            self.phase = "auto"
            self._schedule(self._auto_wait(), self._auto_stop)
        self._state("Running")
        if self.setup.record_time > 1.0:
            self.progress_timer.start()

    def _record_time(self) -> float:
        return self.setup.record_time

    def _auto_wait(self) -> float:
        return (self._record_time() + AUTO_MARGIN_S) * (2 ** self.tries)

    def _poll_s(self) -> float:
        return min(0.1, max(0.02, self.setup.tdiv))

    def _auto_stop(self) -> None:
        if self.phase != "auto":
            return
        if not self._guard(self.scope.stop):
            return
        self.phase = None
        self._read()

    def _poll(self) -> None:
        if self.phase != "armed":
            return
        done = self._guard(self.scope.done, default=None)
        if done is None:
            return
        if done:
            self.phase = None
            self._read()
            return
        if not self.waiting_shown and time.monotonic() - self.t_phase > self._record_time() + WAIT_TRIGGER_S:
            self.waiting_shown = True
            self._state("Waiting for trigger")                     # ACQ-3
        self._schedule(self._poll_s(), self._poll)

    def _read(self) -> None:
        self.progress_timer.stop()
        try:
            fr = self.scope.read(self.setup.on, self.setup, seq=self.seq + 1)
        except EmptyRecord as e:
            self.tries += 1
            if self.tries < AUTO_TRIES and self.mode != "NORMAL":   # ACQ-1: wait longer
                self.t_phase = time.monotonic()
                if self._guard(lambda: self.scope.start(self.mode)):
                    self.phase = "auto"
                    self._schedule(self._auto_wait(), self._auto_stop)
                return
            self.logged.emit(f"Missing frame: {e}", "warn")
            if self.recorder:
                self.recorder.event("missing", str(e))
            self._after_frame()
            return
        except ScopeError as e:
            self._fault(e)
            return
        self.errors_in_row = 0
        self._deliver(fr)

    def _deliver(self, fr: Frame) -> None:
        """ACQ-6: one completed acquisition -> one frame (and one recorded trace)."""
        self.seq = fr.seq
        fr.meta["mode"] = self.mode
        now = time.monotonic()
        if self.t_last_frame:
            dt = now - self.t_last_frame
            self.rate = 1 / dt if not self.rate else 0.7 * self.rate + 0.3 / dt
            self.fps.emit(self.rate)
        self.t_last_frame = now
        for t in fr.traces:
            h = self.history[t.ch]
            h.append(vm.TraceSummary.of(t, fr.setup.channel(t.ch).probe, now))
            while h and now - h[0].t > 10:
                h.pop(0)
        self.frame.emit(fr)
        if self.recorder:
            self.recorder.submit(fr)                                # REC-3, REC-6 (may wait)
            self.recording.emit(self.recorder.count, self.recorder.mb, str(self.recorder.folder))
            if self.recorder.done:
                self._stop_recording(self.recorder.reason)
        self._after_frame()

    def _after_frame(self) -> None:
        if self.loop == "single":                                   # ACQ-4
            self.loop = None
            self._state("Idle")
            return
        if self.loop == "run":
            self._schedule(0, self._next_frame)

    def _progress(self) -> None:
        if not self.phase:
            return
        el = time.monotonic() - self.t_phase
        if self.phase == "armed" and el > self._record_time() + WAIT_TRIGGER_S:
            self._state("Waiting for trigger")
        else:
            self._state("Acquiring", f"{el:.1f} / {self._record_time():.1f} s")

    # ---- setup refresh (ACQ-9) ------------------------------------------------------------------
    def _shown(self, s: Setup) -> Setup:
        """The setup as the window shows it. While a NORMAL frame is armed the scope reports
        SINGLE (our own arming): show the window's mode. Any other mode was set on the scope
        (front panel) and becomes the window's mode."""
        if s.trigger.mode in vm.TRIG_MODE_LABELS:
            self.mode = s.trigger.mode
        elif s.trigger.mode != self.mode:
            s = replace(s, trigger=replace(s.trigger, mode=self.mode))
        return s

    def _refresh(self) -> bool:
        s = self._guard(self.scope.setup, default=None)
        if s is None:
            return False
        self.t_refresh = time.monotonic()
        self.errors_in_row = 0
        s = self._shown(s)
        if s != self.setup:
            self.setup = s
            self.setup_changed.emit(s)
        return True

    def _idle_refresh(self) -> None:
        if self.scope and not self.held and not self.loop and not self.phase:
            self._refresh()

    # ---- settings (SET, CHN, TIM, TRG, SAFE-1, REC-4) ---------------------------------------------
    @Slot(str, int, dict)
    def apply(self, kind: str, ch: int, changes: dict) -> None:
        if not self.scope or self.held:
            return
        changes = dict(changes)
        if kind == "channel":
            if self.recorder and ch in self.recorder.channels and changes.get("display") is False:
                self.refused.emit(f"CH{ch} is being recorded. Stop recording first.")     # REC-4
                return
        dc50 = kind == "channel" and str(changes.get("coupling", "")).upper() == "DC50"
        confirmed = changes.pop("dc50_confirmed", False)
        if dc50:                                                    # SAFE-1, checked again here
            ok, msg = vm.dc50_check(self.setup.channel(ch), self.history[ch], time.monotonic())
            if not ok or not confirmed:
                self.refused.emit(msg if not ok else "Switching to DC50 needs confirmation.")
                return
        active = self.phase is not None
        self._abort()                                               # ACQ-8
        try:
            if kind == "channel":
                _, notes = self.scope.set_channel(ch, dc50_ok=dc50, **changes)
            elif kind == "timebase":
                _, notes = self.scope.set_timebase(**changes)
            elif kind == "trigger":
                _, notes = self.scope.set_trigger(**changes)
            else:
                raise SettingError(f"Unknown setting group {kind}")
        except SettingError as e:
            self.refused.emit(str(e))
            if active and self.loop:
                self._schedule(0, self._next_frame)
            return
        except ScopeError as e:
            self._fault(e)
            return
        what = _describe(kind, ch, changes)
        self.logged.emit(what, "info")
        if notes:
            self.notes.emit(notes)
        if self.recorder:
            self.recorder.event("setting", "; ".join([what] + notes))                       # REC-5
        if not self._refresh():
            return
        if self.loop:
            self._schedule(0, self._next_frame)

    @Slot(int)
    def check_dc50(self, ch: int) -> None:
        if self.setup:
            ok, msg = vm.dc50_check(self.setup.channel(ch), self.history[ch], time.monotonic())
            self.dc50_checked.emit(ch, ok, msg)

    # ---- recording (REC) ------------------------------------------------------------------------------
    @Slot(str, int)
    def start_recording(self, folder: str, max_traces: int) -> None:
        if not self.scope or self.recorder:
            return
        try:
            self.recorder = self.recorder_factory(folder, self.setup.on, self.scope.idn, self.setup,
                                                  max_traces)
        except RecordError as e:
            self.refused.emit(str(e))
            return
        self.recording_started.emit(str(self.recorder.folder))
        self.logged.emit(f"Recording to {self.recorder.folder}", "ok")
        if not self.loop:
            self.run()

    @Slot()
    def stop_recording(self) -> None:
        self._stop_recording("")

    def _stop_recording(self, reason: str) -> None:
        r, self.recorder = self.recorder, None
        if not r:
            return
        r.stop(reason)
        msg = reason or f"Recorded {r.count} traces"
        if r.error:
            msg = f"Recording stopped: {r.error}"
        self.recording.emit(r.count, r.mb, str(r.folder))
        self.recording_stopped.emit(f"{msg} in {r.folder}")
        self.logged.emit(f"{msg} ({r.count} traces, {r.mb:.1f} MB)", "warn" if r.error else "ok")

    # ---- front panel (PNL-1) --------------------------------------------------------------------------
    @Slot()
    def hold(self) -> None:
        if not self.scope or self.held:
            return
        self._resume_loop = self.loop
        self._abort()
        self._halt()
        if self.recorder:
            self._stop_recording("Recording stopped: front panel handed back")
        try:
            self.scope.start(self.mode)      # the scope's own screen keeps running for the operator
        except ScopeError as e:
            log.warning("hold: %s", e)
        self.scope.local()
        self.held = True
        self.idle_timer.stop()
        self._state("Front panel")
        self.logged.emit("Front panel handed back to the scope", "info")

    @Slot()
    def resume(self) -> None:
        if not self.scope or not self.held:
            return
        self.held = False
        if not self._refresh():
            return
        self.idle_timer.start()
        self.logged.emit("Took control from the front panel", "info")
        if getattr(self, "_resume_loop", None):
            self.loop = self._resume_loop
            self._restart()
        else:
            self._guard(self.scope.stop)
            self._state("Idle")

    # ---- errors (CON-3) ------------------------------------------------------------------------------
    def _guard(self, fn, default=False):
        try:
            r = fn()
            return True if r is None else r
        except ScopeError as e:
            self._fault(e)
            return default

    def _fault(self, e: Exception) -> None:
        log.warning("scope error: %s", e)
        self.phase = None
        if self.step_timer:
            self.step_timer.stop()
        if self.errors_in_row == 0 and self.scope:
            self.errors_in_row = 1
            self.logged.emit(f"{e}. Recovering…", "warn")
            try:
                self.scope.recover()
            except ScopeError as e2:
                self._offline(f"{e2}")
                return
            if self.recorder:
                self.recorder.event("error", f"{e} (recovered)")
            if self.loop:
                self._schedule(0, self._next_frame)
            return
        self._offline(str(e))

    def _offline(self, msg: str) -> None:
        if self.loop:
            self._loop_before_offline = self.loop
        self._halt()
        if self.recorder:
            self.recorder.event("error", msg)
            self._stop_recording(f"Recording stopped: {msg}")
        self.errors_in_row = 0
        self._state("Offline", msg)
        self.failed.emit(msg)
        self.logged.emit(msg, "err")

    def _state(self, state: str, detail: str = "") -> None:
        self.state.emit(state, detail)


def _describe(kind: str, ch: int, changes: dict) -> str:
    def val(k, v):
        if k == "vdiv":
            return vm.fmt_vdiv(float(v)) if not isinstance(v, str) else v
        if k == "tdiv":
            return vm.fmt_tdiv(float(v)) if not isinstance(v, str) else v
        if k in ("offset", "level"):
            return eng(float(v), "V") if not isinstance(v, str) else v
        if k == "display":
            return "on" if v else "off"
        return str(v)
    parts = ", ".join(f"{k} {val(k, v)}" for k, v in changes.items())
    where = f"CH{ch}" if kind == "channel" else kind.capitalize()
    return f"{where}: {parts}"
