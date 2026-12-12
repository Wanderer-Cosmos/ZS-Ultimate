"""The lab window (spec 003 section 5.11, NAV-1 to NAV-11).

One window, a collapsible bar on the left, three pages: Oscilloscope and Stage are the existing
windows of specs 002 and 001, embedded unchanged; Z-scan is `gui.ZscanPage`. The window decides
which page holds which device (NAV-4), asks before taking a device from a busy page (NAV-5) and
locks the other pages during a scan (NAV-6).

    uv run zeescan [COM1] [GPIB0::7::INSTR]
    uv run zeescan --simulate          the whole window on the simulated bench, no hardware
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QEvent, QEventLoop, QObject, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton, QStackedWidget,
    QToolButton, QVBoxLayout, QWidget,
)

from zeescan_scope import gui as scope_gui
from zeescan_scope.driver import DEFAULT_RESOURCE
from zeescan_stage import gui as stage_gui

from .gui import BLUE, BORDER, GROUND, HEADER_H, MUTED, RED, SLATE, TEXT, Store, ZscanPage, _pick

log = logging.getLogger("zeescan_scan")

PAGES = ("scope", "stage", "zscan")                     # NAV-2: the bar's order, Z-scan last
TITLES = {"scope": ("Oscilloscope", "Scope"), "stage": ("Stage", "Stage"), "zscan": ("Z-scan", "Z-scan")}
OPEN_W, RAIL_W = 240, 72
ICON_FILE = Path(__file__).parent / "icons" / "zscan.ico"      # NAV-12: 16 to 256 px in one file
APP_ID = "DPHY-NLO.Zeescan.LabWindow"


def app_icon() -> QIcon:
    """NAV-12: the lab's own icon, for the title bar, the taskbar and Alt+Tab."""
    return QIcon(str(ICON_FILE))


def set_taskbar_identity() -> bool:
    """NAV-12: tell Windows this is its own program, not "python.exe".

    Windows groups taskbar buttons by program and shows that program's icon. A script started
    by Python counts as Python, so without this the taskbar shows Python's icon whatever icon
    the window has. Must be called before the first window is shown. True when it was set.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID) == 0
    except (AttributeError, OSError):
        return False

QSS = f"""
QFrame#nav {{ background: white; border: none; border-right: 1px solid {BORDER}; }}
QFrame#navTop {{ background: white; border: none; border-bottom: 1px solid {BORDER}; }}
QLabel#navTitle {{ font-size: 16px; font-weight: 600; color: {TEXT}; }}
QToolButton#menu {{ border: none; border-radius: 22px; background: transparent; min-width: 44px; min-height: 44px; }}
QToolButton#menu:hover {{ background: #F2F4F7; }}
QToolButton#navRow {{ border: none; border-top-right-radius: 24px; border-bottom-right-radius: 24px;
    background: transparent; color: {SLATE}; font-size: 15px; font-weight: 500; text-align: left;
    padding: 0 14px 0 22px; min-height: 48px; }}
QToolButton#navRow:hover {{ background: #F8F9FB; }}
QToolButton#navRow:checked {{ background: #EEF4FF; color: {BLUE}; font-weight: 600; }}
QToolButton#navRail {{ border: none; background: transparent; color: {MUTED}; font-size: 12px; font-weight: 500;
    padding: 4px 0; min-height: 56px; }}
QToolButton#navRail:checked {{ color: {BLUE}; font-weight: 600; }}
QWidget#lockPage {{ background: {GROUND}; }}
QFrame#lockHeader {{ background: white; border: none; border-bottom: 1px solid {BORDER}; }}
QFrame#lockCard {{ background: white; border: 1px solid {BORDER}; border-radius: 16px; }}
QLabel#lockTitle {{ font-size: 22px; font-weight: 600; color: {TEXT}; }}
QLabel#lockText {{ font-size: 15px; color: {SLATE}; }}
QLabel#lockState {{ background: #F8F9FB; border-radius: 10px; padding: 12px 16px; font-size: 16px; font-weight: 600; color: {TEXT}; }}
QPushButton#lockBack {{ background: {BLUE}; color: white; border: none; border-radius: 8px; font-weight: 600;
    font-size: 15px; min-height: 48px; padding: 0 20px; }}
QPushButton#lockStop {{ background: white; color: #B42318; border: 1px solid #FDA29B; border-radius: 8px;
    font-weight: 600; font-size: 15px; min-height: 48px; padding: 0 18px; }}
"""

_ICONS = {      # simple line icons, drawn on a 24 x 24 grid
    "zscan": [[(2, 12), (5, 12), (8, 18), (11, 18), (13, 6), (16, 6), (19, 12), (22, 12)]],
    "scope": [[(3, 5), (21, 5), (21, 19), (3, 19), (3, 5)], [(6, 14), (9, 14), (9, 9), (12, 9), (12, 14), (15, 14), (15, 9), (18, 9)]],
    "stage": [[(7, 8), (3, 12), (7, 16)], [(17, 8), (21, 12), (17, 16)], [(3, 12), (21, 12)]],
    "menu": [[(4, 7), (20, 7)], [(4, 12), (20, 12)], [(4, 17), (20, 17)]],
    "lock": [[(5, 11), (19, 11), (19, 21), (5, 21), (5, 11)], [(8, 11), (8, 7), (10, 4), (14, 4), (16, 7), (16, 11)]],
}


def icon(name: str, color: str, lock: bool = False, size: int = 24) -> QIcon:
    scale = 2
    pm = QPixmap(size * scale, size * scale)
    pm.setDevicePixelRatio(scale)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(color), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    k = size / 24

    def stroke(lines, dx=0.0, dy=0.0, f=1.0):
        for pts in lines:
            path = QPainterPath()
            path.moveTo(dx + pts[0][0] * k * f, dy + pts[0][1] * k * f)
            for x, y in pts[1:]:
                path.lineTo(dx + x * k * f, dy + y * k * f)
            p.drawPath(path)
    stroke(_ICONS[name])
    if lock:                                            # NAV-6: the only mark on a row
        p.setPen(QPen(QColor(SLATE), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor("white"))
        p.drawEllipse(size - 12, -1, 13, 13)
        stroke(_ICONS["lock"], dx=size - 10.5, dy=0.2, f=0.42)
    p.end()
    return QIcon(pm)


class NavBar(QFrame):
    """NAV-2: 240 px open, a 72 px rail collapsed. Titles only; a lock during a scan."""

    def __init__(self, on_page, on_toggle, font_family: str):
        super().__init__()
        self.setObjectName("nav")
        self.is_open = True
        self.current = "zscan"
        self.locked: set[str] = set()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.top = QFrame()
        self.top.setObjectName("navTop")
        self.top.setFixedHeight(HEADER_H)
        h = QHBoxLayout(self.top)
        h.setContentsMargins(10, 0, 10, 0)
        h.setSpacing(8)
        self.menu = QToolButton()
        self.menu.setObjectName("menu")
        self.menu.setIcon(icon("menu", SLATE))
        self.menu.setIconSize(QSize(22, 22))
        self.menu.setCheckable(True)                    # "expanded" for assistive technology
        self.menu.setChecked(True)
        self.menu.clicked.connect(on_toggle)
        self.title = QLabel("Z-scan lab")
        self.title.setObjectName("navTitle")
        h.addWidget(self.menu)
        h.addWidget(self.title)
        h.addStretch(1)
        v.addWidget(self.top)
        v.addSpacing(10)
        self.rows: dict[str, QToolButton] = {}
        for name in PAGES:
            b = QToolButton()
            b.setCheckable(True)
            b.setIconSize(QSize(24, 24))
            b.clicked.connect(lambda _c=False, n=name: on_page(n))
            self.rows[name] = b
            v.addWidget(b)
            v.addSpacing(4)
        v.addStretch(1)
        self.set_open(True)

    def set_open(self, is_open: bool) -> None:
        self.is_open = is_open
        self.setFixedWidth(OPEN_W if is_open else RAIL_W)
        self.title.setVisible(is_open)
        self.menu.setChecked(is_open)
        self.menu.setAccessibleName("Collapse the navigation bar" if is_open else "Expand the navigation bar")
        self.menu.setToolTip(self.menu.accessibleName())
        self.top.layout().setContentsMargins(10 if is_open else 14, 0, 10, 0)
        for name, b in self.rows.items():
            b.setObjectName("navRow" if is_open else "navRail")
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if is_open
                                 else Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setText(("   " + TITLES[name][0]) if is_open else TITLES[name][1])
            b.setFixedWidth(OPEN_W - 12 if is_open else RAIL_W)
            b.style().unpolish(b)
            b.style().polish(b)
        self.refresh()

    def refresh(self) -> None:
        for name, b in self.rows.items():
            on = name == self.current
            b.setChecked(on)
            b.setIcon(icon(name, BLUE if on else SLATE, lock=name in self.locked))

    def set_status(self, name: str, status: str) -> None:
        """NAV-3: the status is the row's tooltip and accessible name, never on the bar."""
        text = f"{TITLES[name][0]}: {status}"
        b = self.rows[name]
        if b.toolTip() != text:
            b.setToolTip(text)
            b.setAccessibleName(text)


class LockPage(QWidget):
    """NAV-6: shown instead of the Oscilloscope or Stage page during a scan."""

    def __init__(self, on_back, on_stop):
        super().__init__()
        self.setObjectName("lockPage")
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        head = QFrame()
        head.setObjectName("lockHeader")
        head.setFixedHeight(HEADER_H)
        hh = QHBoxLayout(head)
        hh.setContentsMargins(24, 0, 24, 0)
        self.name = QLabel()
        self.name.setStyleSheet("font-size: 17px; font-weight: 600;")
        tag = QLabel("In use by the Z-scan")
        tag.setStyleSheet(f"background: #F2F4F7; color: {SLATE}; border-radius: 14px; padding: 4px 12px; font-weight: 500; font-size: 13px;")
        hh.addWidget(self.name)
        hh.addSpacing(8)
        hh.addWidget(tag)
        hh.addStretch(1)
        v.addWidget(head)
        mid = QHBoxLayout()
        mid.setContentsMargins(24, 96, 24, 24)
        card = QFrame()
        card.setObjectName("lockCard")
        card.setMaximumWidth(580)
        c = QVBoxLayout(card)
        c.setContentsMargins(32, 32, 32, 32)
        c.setSpacing(12)
        self.title = QLabel()
        self.title.setObjectName("lockTitle")
        self.text = QLabel()
        self.text.setObjectName("lockText")
        self.state = QLabel()
        self.state.setObjectName("lockState")
        self.extra = QLabel()
        self.extra.setObjectName("lockText")
        for w in (self.title, self.text, self.state, self.extra):
            w.setWordWrap(True)
            c.addWidget(w)
        row = QHBoxLayout()
        self.back = QPushButton("Back to Z-scan")
        self.back.setObjectName("lockBack")
        self.back.clicked.connect(on_back)
        self.stop = QPushButton("Stop scan   Esc")
        self.stop.setObjectName("lockStop")
        self.stop.setAccessibleName("Stop scan")
        self.stop.clicked.connect(on_stop)
        row.addWidget(self.back)
        row.addWidget(self.stop)
        row.addStretch(1)
        c.addSpacing(8)
        c.addLayout(row)
        mid.addStretch(1)
        mid.addWidget(card, 4)
        mid.addStretch(1)
        wrap = QVBoxLayout()
        wrap.addLayout(mid)
        wrap.addStretch(1)
        v.addLayout(wrap, 1)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=on_stop)      # NAV-7

    def show_for(self, page: str, zscan: ZscanPage) -> None:
        stage = page == "stage"
        self.name.setText("Stage" if stage else "Oscilloscope")
        self.title.setText(f"The {'stage' if stage else 'oscilloscope'} is in use by the Z-scan")
        self.text.setText(
            "The stage window opens again when the scan is finished. Until then nothing else moves the stage, "
            "so every point stays where the scan put it." if stage else
            "The scope window opens again when the scan is finished. Until then nothing else talks to the scope, "
            "so every trace is taken with the same settings.")
        s = zscan.snap
        pos = f" · {zscan.position:.3f} mm" if zscan.position is not None else ""
        self.state.setText(zscan.status_text() + pos)
        stopped = s.state == "stopped"
        self.stop.setVisible(not stopped)
        extra = []
        if not stage:
            extra.append("To use the scope's own keys, pause or stop the scan: the front panel is handed back "
                         "until it resumes.")
        if stopped:
            extra.append("The scan is stopped and can still resume. Finish the scan on the Z-scan page to free it.")
        self.extra.setText(" ".join(extra))
        self.extra.setVisible(bool(extra))


class LabWindow(QMainWindow):
    def __init__(self, port: str = "COM1", resource: str = DEFAULT_RESOURCE, rm=None, store=None, clock=None):
        super().__init__()
        self.port, self.resource, self.rm = port, resource, rm
        self.store = Store(store)
        self.setWindowTitle("Z-scan lab")
        self.setWindowIcon(app_icon())                  # NAV-12
        self.resize(1440, 960)
        family = _pick(["Inter", "Segoe UI", "Arial"])
        f = QFont(family)
        f.setPixelSize(14)
        self.setFont(f)
        self.setStyleSheet(QSS)

        self.windows: dict[str, QMainWindow | None] = {"scope": None, "stage": None}
        self.owner = {"com": None, "gpib": None}        # NAV-4: which page holds each device
        self.page = ""
        self._closed = False

        central = QWidget()
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.nav = NavBar(self.show_page, self.toggle_nav, family)
        h.addWidget(self.nav)
        self.stack = QStackedWidget()
        h.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.holders: dict[str, QWidget] = {}
        for name in ("scope", "stage"):
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            self.holders[name] = w
            self.stack.addWidget(w)
        self.zscan = ZscanPage(port, resource, rm, store=store, clock=clock, connect=False)
        self.zscan.state_changed.connect(self._refresh)
        self.stack.addWidget(self.zscan)
        self.lock = LockPage(lambda: self.show_page("zscan"), self.zscan.on_stop)
        self.stack.addWidget(self.lock)

        for i, name in enumerate(PAGES, start=1):       # KEY-1: Ctrl+1, 2, 3 in the bar's order
            QShortcut(QKeySequence(f"Ctrl+{i}"), self, activated=lambda n=name: self.show_page(n))
        self._hfilter = _HeaderWatch(self._sync_top)
        self.timer = QTimer(self)                       # NAV-3
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()

        self.nav.set_open(str(self.store.get("ui/nav_open", "true")).lower() != "false")
        last = str(self.store.get("ui/page", "zscan"))
        self.show_page(last if last in PAGES else "zscan")

    # ---- the bar -------------------------------------------------------------------------------
    def toggle_nav(self) -> None:
        self.nav.set_open(not self.nav.is_open)
        self.store.set("ui/nav_open", "true" if self.nav.is_open else "false")

    # ---- pages and devices (NAV-4 to NAV-6) -------------------------------------------------------
    def show_page(self, name: str) -> None:
        if name not in PAGES:
            return
        if name != "zscan" and self.zscan.active:       # NAV-6: locked during a scan
            self.page = name
            self.lock.show_for(name, self.zscan)
            self.stack.setCurrentWidget(self.lock)
            self._after_switch()
            return
        if name == "zscan":
            if not self._free_for_zscan():
                self._after_switch()
                return
            self.owner = {"com": "zscan", "gpib": "zscan"}
            self.zscan.acquire()
            self.stack.setCurrentWidget(self.zscan)
        else:
            dev = "gpib" if name == "scope" else "com"
            if self.owner[dev] == "zscan":
                self.zscan.release("scope" if name == "scope" else "stage")
                self.owner[dev] = None
            if self.windows[name] is None:
                self._create_window(name)
            self.owner[dev] = name
            self.stack.setCurrentWidget(self.holders[name])
        self.page = name
        self.store.set("ui/page", name)
        self._after_switch()

    def _after_switch(self) -> None:
        self.nav.current = self.page
        self._refresh()
        self._sync_top()

    def _create_window(self, name: str) -> None:
        """NAV-1: the existing window, created with its usual arguments and made a child widget."""
        if name == "scope":
            win = scope_gui.MainWindow(self.resource, rm=self.rm)
        else:
            win = stage_gui.MainWindow(self.port)
        win.setWindowFlags(Qt.WindowType.Widget)
        self.holders[name].layout().addWidget(win)
        win.show()
        self.windows[name] = win
        header = win.findChild(QFrame, "header")        # NAV-11
        if header is not None:
            header.installEventFilter(self._hfilter)

    def _close_window(self, name: str) -> None:
        win = self.windows[name]
        if win is None:
            return
        win.close()                                     # its own teardown releases the device
        self.holders[name].layout().removeWidget(win)
        win.deleteLater()
        self.windows[name] = None
        self.owner["gpib" if name == "scope" else "com"] = None

    def ask(self, title: str, text: str, keep: str, take: str) -> bool:
        """NAV-5: True to take the device. The first button keeps everything and is the default."""
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(title)
        box.setInformativeText(text)
        k = box.addButton(keep, QMessageBox.ButtonRole.RejectRole)
        t = box.addButton(take, QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(k)
        box.setEscapeButton(k)
        box.exec()
        return box.clickedButton() is t

    def _free_for_zscan(self) -> bool:
        """NAV-4, NAV-5: the Z-scan needs both devices; busy pages are asked first."""
        scope, stage = self.windows["scope"], self.windows["stage"]
        if scope is not None and scope.recording:
            if not self.ask("The oscilloscope is recording",
                            "Opening the Z-scan needs the scope, so the recording would stop. The files written "
                            "so far stay as they are.", "Keep recording", "Stop recording and open Z-scan"):
                return False
        if stage is not None and stage.moving:
            target = f"{stage.target:.3f} mm" if stage.target is not None else "its target"
            if not self.ask("The stage is moving",
                            f"The stage is moving to {target}. Closing the stage page wouldn't stop it.",
                            "Keep the stage page", "Stop the stage and switch"):
                return False
            stage.on_stop()                             # the stage window's own Stop
            self._wait(lambda: not stage.moving, 5000)
        self._close_window("scope")
        self._close_window("stage")
        return True

    def _wait(self, cond, timeout_ms: int) -> None:
        loop = QEventLoop()
        t = QTimer()
        t.setInterval(50)
        t.timeout.connect(lambda: cond() and loop.quit())
        t.start()
        QTimer.singleShot(timeout_ms, loop.quit)
        if not cond():
            loop.exec()
        t.stop()

    # ---- status, locks, the top line ---------------------------------------------------------------
    def status(self, name: str) -> str:
        """NAV-3: read-only, from a few attributes of each page."""
        if name == "zscan":
            return self.zscan.status_text()
        if self.zscan.active:
            return "Locked during the scan"
        win = self.windows[name]
        if name == "scope":
            if win is None:
                return f"{self.resource.removesuffix('::INSTR')} is with Z-scan" if self.owner["gpib"] == "zscan" else "Not open"
            return "Recording" if win.recording else win.state
        if win is None:
            return f"{self.port} is with Z-scan" if self.owner["com"] == "zscan" else "Not open"
        if win.offline:
            return "Not responding"
        if not win.connected_ok:
            return "Connecting"
        if win.moving:
            return f"Moving to {win.target:.3f} mm" if win.target is not None else "Moving"
        return f"Ready, {win.position:.3f} mm" if win.position is not None else "Ready"

    def _refresh(self) -> None:
        if self._closed:
            return
        active = self.zscan.active
        self.nav.locked = {"scope", "stage"} if active else set()
        self.nav.refresh()
        for name in PAGES:
            self.nav.set_status(name, self.status(name))
        if self.page in ("scope", "stage"):
            if active and self.stack.currentWidget() is not self.lock:
                self.show_page(self.page)
            elif active:
                self.lock.show_for(self.page, self.zscan)
            elif self.stack.currentWidget() is self.lock:
                self.show_page(self.page)               # the scan ended: the real page comes back

    def _sync_top(self) -> None:
        """NAV-11: the bar's top row is as tall as the shown page's header."""
        h = HEADER_H
        win = self.windows.get(self.page)
        if win is not None and self.stack.currentWidget() is self.holders.get(self.page):
            header = win.findChild(QFrame, "header")
            if header is not None and header.height() > 20:
                h = header.height()
        if self.nav.top.height() != h:
            self.nav.top.setFixedHeight(h)

    # ---- closing (NAV-10, STP-5) -----------------------------------------------------------------------
    def confirm_close(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Stop the scan and close?")
        box.setText("Stop the scan and close?")
        box.setInformativeText("The data so far is saved.")
        cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        stop = box.addButton("Stop and close", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is stop

    def closeEvent(self, event) -> None:
        s = self.zscan.snap.state
        if s in ("starting", "approach", "scanning", "paused", "fault") and not self.confirm_close():
            event.ignore()
            return
        self.timer.stop()
        self._closed = True
        self._close_window("scope")
        self._close_window("stage")
        self.zscan.shutdown()
        super().closeEvent(event)


class _HeaderWatch(QObject):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def eventFilter(self, obj, event) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            QTimer.singleShot(0, self.callback)
        return False


def parse_args(argv: list[str]):
    """The command line. Anything that isn't understood stops here, before a port is opened:
    `--help` prints the help, and a mistyped option is never taken for a port name."""
    import argparse
    ap = argparse.ArgumentParser(prog="zeescan", allow_abbrev=False,
                                 description="The Z-scan lab window: Oscilloscope, Stage "
                                 "and Z-scan pages (spec 003).")
    ap.add_argument("port", nargs="?", default="COM1", help="the stage's serial port (default COM1)")
    ap.add_argument("resource", nargs="?", default=DEFAULT_RESOURCE,
                    help=f"the scope's VISA resource (default {DEFAULT_RESOURCE})")
    ap.add_argument("--simulate", action="store_true",
                    help="run on a simulated stage, scope and laser; no port is opened")
    a = ap.parse_args(argv)
    if a.port.startswith("-") or a.resource.startswith("-"):
        ap.error("a port or resource name can't start with '-'")
    return a


def main(argv: list[str] | None = None) -> None:
    a = parse_args(list(sys.argv[1:] if argv is None else argv))
    simulate, port, resource = a.simulate, a.port, a.resource
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    set_taskbar_identity()                              # NAV-12: before any window exists
    app = QApplication.instance() or QApplication(sys.argv)
    app.setWindowIcon(app_icon())                       # dialogs and message boxes get it too
    app.setStyle("Fusion")                              # NAV-9: as both programs' main() do
    pg.setConfigOptions(antialias=False)
    rm = store = None
    if simulate:
        from .sim import Bench
        from .writer import default_root
        bench = Bench().install()
        rm = bench.rm
        log.warning("SIMULATED bench: no stage and no scope is being used")
        # Simulated runs keep their own remembered values and their own data folder, so made-up
        # data never lands among real scans and the real plan isn't overwritten.
        store = QSettings("DPHY-NLO Lab", "zeescan-scan-simulated")
        if not store.value("scan/folder"):
            store.setValue("scan/folder", str(default_root().with_name("zeescan-scan-simulated")))
            store.setValue("scan/name", "simulated")
    win = LabWindow(port, resource, rm=rm, store=store)
    if simulate:
        win.setWindowTitle("Z-scan lab (simulated bench)")
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
