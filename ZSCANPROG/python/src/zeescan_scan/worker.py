"""The worker thread of the Z-scan page (spec 003 NFR-1, CON-1 to CON-4).

One QObject on one QThread owns the `Stage` and the `DL1700`: no serial, GPIB or file I/O
happens on the UI thread. While idle it reads the stage position every 500 ms and the scope's
setup every 2 s (SCO-2). `start_scan` runs `Scan.run()` on this thread; the window talks to
the running scan through `worker.scan` (its `stop`, `pause`, ... are thread-safe).
"""

from __future__ import annotations

import logging

import serial
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from zeescan_scope.driver import DEFAULT_RESOURCE, DL1700, TRIG_MODES, ScopeError
from zeescan_stage.driver import Stage, StageError

from .sequencer import ENDED, Scan
from .sim import Clock

log = logging.getLogger("zeescan_scan")

IDLE_MS = 500
SETUP_EVERY = 4          # idle ticks between setup reads: 2 s (spec 002 ACQ-9)


class ZscanWorker(QObject):
    device = Signal(str, str, str)       # "stage" | "scope", "connected" | "failed" | "closed", detail
    idle = Signal(object, object)        # stage position (or None), scope Setup (or None)
    progress = Signal(object)            # sequencer.Snapshot
    point = Signal(object)               # reduce.PointData
    ended = Signal(str, str)             # final state, message

    def __init__(self, port: str = "COM1", resource: str = DEFAULT_RESOURCE, rm=None,
                 timeout: float = 2.0, clock: Clock | None = None):
        super().__init__()
        self.port, self.resource, self.rm, self.timeout = port, resource, rm, timeout
        self.clock = clock
        self.stage: Stage | None = None
        self.scope: DL1700 | None = None
        self.scan: Scan | None = None
        self.stage_info: dict = {}
        self.setup = None
        self.trig_mode: str | None = None    # the operator's trigger mode, restored on close (CON-3)
        self._timer: QTimer | None = None
        self._tick = 0

    # ---- connection -------------------------------------------------------------------------
    @Slot()
    def start(self) -> None:
        self._timer = QTimer(self)
        self._timer.setInterval(IDLE_MS)
        self._timer.timeout.connect(self._idle)
        self._timer.start()

    @Slot(str)
    def open_device(self, which: str) -> None:
        """CON-1: each device on its own; a failure of one doesn't block the other."""
        if which == "stage" and self.stage is None:
            try:
                st = Stage(self.port, timeout=self.timeout)
                st.initialize()                              # mm units; never set_zero
                _vi, vm = st.speed
                self.stage_info = {"port": self.port, "firmware": st.version, "speed_mm_s": vm,
                                   "travel_min_mm": st.limits.travel_min, "travel_max_mm": st.limits.travel_max}
                self.stage = st
                self.device.emit("stage", "connected", f"MicroLYNX {st.version}")
            except serial.SerialException:                   # W-13
                self.device.emit("stage", "failed", f"{self.port} is in use by another program. Close the "
                                 "stage positioner or LabVIEW, then press Reconnect.")
            except (StageError, OSError) as e:
                self.device.emit("stage", "failed", str(e))
        if which == "scope" and self.scope is None:
            try:
                sc = DL1700(self.resource, timeout=3.0, rm=self.rm)
                self.setup = sc.setup()
                mode = self.setup.trigger.mode
                self.trig_mode = mode if mode in TRIG_MODES else "NORMAL"
                self.scope = sc
                self.device.emit("scope", "connected", f"DL1700 {sc.firmware}")
            except ScopeError as e:
                self.device.emit("scope", "failed", str(e))
        self._idle(force=True)

    @Slot(str)
    def close_device(self, which: str) -> None:
        """CON-3: leave things as found."""
        if which == "stage" and self.stage is not None:
            try:
                if self.stage.moving:
                    self.stage.stop()
            except StageError as e:
                log.warning("closing the stage: %s", e)
            try:
                self.stage.close()
            finally:
                self.stage = None
                self.device.emit("stage", "closed", "")
        if which == "scope" and self.scope is not None:
            try:
                self.scope.close(trig_mode=self.trig_mode)
            except ScopeError as e:
                log.warning("closing the scope: %s", e)
            finally:
                self.scope = None
                self.setup = None
                self.device.emit("scope", "closed", "")

    @Slot()
    def close(self) -> None:
        if self._timer:
            self._timer.stop()
        self.close_device("stage")
        self.close_device("scope")

    def reopen(self, which: str):
        """FLT-3: called by the scan (on this thread) to reconnect a device."""
        if which == "stage":
            old, self.stage = self.stage, None
            try:
                if old is not None:
                    old.close()
            except Exception:  # noqa: BLE001
                pass
            st = Stage(self.port, timeout=self.timeout)
            st.initialize()
            self.stage = st
            return st
        self.scope.recover()
        return self.scope

    # ---- idle ------------------------------------------------------------------------------------
    @Slot()
    def _idle(self, force: bool = False) -> None:
        pos = None
        if self.stage is not None:
            try:
                pos = self.stage.position
            except StageError as e:
                self.device.emit("stage", "failed", str(e))
                try:
                    self.stage.close()
                except Exception:  # noqa: BLE001
                    pass
                self.stage = None
        self._tick += 1
        if self.scope is not None and (force or self._tick % SETUP_EVERY == 0):
            try:
                self.setup = self.scope.setup()
                mode = self.setup.trigger.mode
                if mode in TRIG_MODES:
                    self.trig_mode = mode
                self.scope.local()                           # the front panel stays usable while idle
            except ScopeError as e:
                self.device.emit("scope", "failed", str(e))
                try:
                    self.scope.close(restore=False)
                except Exception:  # noqa: BLE001
                    pass
                self.scope = None
                self.setup = None
        self.idle.emit(pos, self.setup)

    # ---- the scan -----------------------------------------------------------------------------------
    def prepare(self, plan, settings) -> Scan | None:
        """Called on the UI thread just before `run_scan`, so the window has the Scan object
        (and its thread-safe Stop) from the first moment."""
        if self.stage is None or self.scope is None:
            return None
        kw = {"clock": self.clock} if self.clock is not None else {}
        self.scan = Scan(self.stage, self.scope, plan, settings, on_event=self._event,
                         reopen=self.reopen, stage_info=self.stage_info, **kw)
        return self.scan

    def _event(self, kind: str, data) -> None:
        (self.progress if kind == "progress" else self.point).emit(data)

    @Slot()
    def run_scan(self) -> None:
        scan = self.scan
        if scan is None:
            return
        self._timer.stop()
        try:
            scan.run()
        except Exception as e:  # noqa: BLE001  (a bug must not leave the window stuck in "Scanning")
            log.exception("scan crashed")
            scan.state, scan.message = "failed", f"The scan stopped on an internal error: {e}"
        finally:
            self.stage, self.scope = scan.stage, scan.scope
            self._timer.start()
        assert scan.state in ENDED
        self.ended.emit(scan.state, scan.message)
