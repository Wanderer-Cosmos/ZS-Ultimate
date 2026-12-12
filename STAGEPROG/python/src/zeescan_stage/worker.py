"""Serial worker thread for the window (spec 001 NFR-1).

The worker owns the Stage and runs in its own QThread. The window never talks
to the serial port: it sends requests through queued signals and gets back
position, moving state, refusals (LIM-7) and errors (CON-3).

Full-travel presets (SWP-2) are ordinary absolute moves, so they come in
through `move` like any other.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .driver import LimitError, Stage, StageBusyError, StageError, outside_limits_message

POLL_MS = 200   # POS-1


class StageWorker(QObject):
    connected = Signal(str, object, float, float)   # firmware, Limits, position, max velocity
    status = Signal(float, bool)                    # position, moving
    refused = Signal(str)                           # LIM-7 warning text; nothing was sent
    failed = Signal(str)                            # CON-3: no reply or couldn't open
    notice = Signal(str)                            # LIM-9 warning on connect
    zeroed = Signal(float, object)                  # old position, new Limits (ZER-2)
    reconnected = Signal()
    move_ended = Signal()                           # done, stopped, refused or failed
    logged = Signal(str, str, str)                  # command, result, kind (ACT-1)

    def __init__(self, port: str, timeout: float = 2.0):
        super().__init__()
        self.port = port
        self.timeout = timeout
        self.stage: Stage | None = None
        self.timer: QTimer | None = None
        self.active: str | None = None     # command of the move in progress
        self.vm: float | None = None       # max velocity last set on the controller

    # ---- lifecycle ----------------------------------------------------------
    @Slot()
    def open(self) -> None:
        try:
            self.stage = Stage(self.port, timeout=self.timeout)
            self.stage.initialize()        # mm units, as intialize2.vi (no POS=0)
            _vi, self.vm = self.stage.speed
            pos = self.stage.position
            version = self.stage.version
        except (StageError, OSError) as e:
            self.stage = None
            self.failed.emit(f"Couldn't connect on {self.port}. {e}")
            return
        self.connected.emit(version, self.stage.limits, pos, self.vm)
        self.logged.emit(f"Connect {self.port}", f"MicroLYNX {version}", "info")
        if not self.stage.limits.contains(pos):
            self.notice.emit(outside_limits_message(pos, self.stage.limits))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(POLL_MS)

    @Slot()
    def close(self) -> None:
        if self.timer:
            self.timer.stop()
        if self.stage:
            self.stage.close()
            self.stage = None

    @Slot()
    def reconnect(self) -> None:
        if self.stage is None:
            self.open()
            return
        try:
            self.stage.command("")
        except StageError as e:
            self.failed.emit(str(e))
            return
        self.logged.emit(f"Reconnect {self.port}", "Connected", "ok")
        self.reconnected.emit()
        if self.timer:
            self.timer.start(POLL_MS)

    # ---- polling ------------------------------------------------------------
    @Slot()
    def poll(self) -> None:
        if not self.stage:
            return
        try:
            pos = self.stage.position
            moving = self.stage.moving
        except StageError as e:
            self._fail(str(e))
            return
        self.status.emit(pos, moving)
        if self.active and not moving:
            self.logged.emit(self.active, f"Done · {pos:.3f} mm", "ok")
            self.active = None
            self.move_ended.emit()

    def _fail(self, msg: str) -> None:
        if self.timer:
            self.timer.stop()
        self.active = None
        self.logged.emit("PRINT POS", "No reply", "err")
        self.move_ended.emit()
        self.failed.emit(msg)

    def _start(self, cmd: str, send: Callable[[], object], speed: float) -> None:
        """Set the speed if it changed (SPD-3), send one move, report it."""
        try:
            if self.vm is None or abs(self.vm - speed) > 1e-4:
                self.stage.set_speed(speed)
                self.vm = speed
                self.logged.emit(f"VM={speed:.4f}", "Set", "info")
            send()
        except (LimitError, StageBusyError) as e:
            self.logged.emit(cmd, "Not sent", "warn")
            self.refused.emit(str(e))
            self.move_ended.emit()
            return
        except StageError as e:
            self._fail(str(e))
            return
        self.active = cmd
        self.logged.emit(cmd, "Moving…", "run")
        self.poll()

    # ---- requests -----------------------------------------------------------
    @Slot(str, float, float)
    def move(self, kind: str, value: float, speed: float) -> None:
        """kind 'rel' (MOVR) or 'abs' (MOVA). Full-travel presets arrive here as 'abs'."""
        if not self.stage:
            return
        cmd = f"{'MOVR' if kind == 'rel' else 'MOVA'} {value:.4f}"
        send = ((lambda: self.stage.move_rel(value, wait=False)) if kind == "rel"
                else (lambda: self.stage.move_abs(value, wait=False)))
        self._start(cmd, send, speed)

    @Slot()
    def stop(self) -> None:
        """STP-1: never refused."""
        if not self.stage:
            return
        try:
            self.stage.stop()
            pos = self.stage.position
        except StageError as e:
            self._fail(str(e))
            return
        self.logged.emit(self.active or "SSTP 0", f"Stopped · {pos:.3f} mm", "warn")
        self.active = None
        self.move_ended.emit()
        self.poll()

    @Slot()
    def set_zero(self) -> None:
        if not self.stage:
            return
        try:
            old = self.stage.position
            self.stage.set_zero()
        except StageError as e:
            self._fail(str(e))
            return
        self.logged.emit("POS=0", f"Zero set · was {old:.3f} mm", "info")
        self.zeroed.emit(old, self.stage.limits)
        self.poll()
