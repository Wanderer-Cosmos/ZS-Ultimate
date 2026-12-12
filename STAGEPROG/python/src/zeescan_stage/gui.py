"""Stage positioner window, PySide6 (spec 001 section 6).

Layout (6.1): header, alert banner, left column (stage position; move and
saved positions side by side), right column (Stop motion, small speed field,
activity), footer. Serial I/O runs in `worker.StageWorker` on its own thread
(NFR-1); every check the window shows comes from `viewmodel`, which reuses the
driver's checks (LIM-8).

Run:  uv run stage-positioner [COM1]
"""

from __future__ import annotations

import logging
import sys
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QButtonGroup, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu,
    QProgressBar, QPushButton, QRadioButton, QScrollArea, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget,
)
from serial.tools import list_ports

from . import viewmodel as vm
from .driver import DEFAULT_LIMITS, DEFAULT_VEL_MM_S, Limits
from .worker import POLL_MS, StageWorker

# ---- visual rules (spec 6.3) ----------------------------------------------------
ACCENT, ACCENT_BG, ACCENT_SOFT = "#1D4ED8", "#EEF4FF", "#93B4F5"
RED, RED_TEXT, RED_BG = "#C81E1E", "#B42318", "#FEF3F2"
GREEN, GREEN_BG = "#067647", "#ECFDF3"
TEXT, TEXT2, MUTED, BORDER, GROUND, RAIL = "#101828", "#475467", "#98A2B3", "#E3E7EC", "#F4F6F8", "#E9EDF2"
LOG_COLORS = {"ok": GREEN, "run": ACCENT, "warn": "#B54708", "err": RED_TEXT, "info": TEXT2}


def _pick(families: list[str]) -> str:
    have = set(QFontDatabase.families())
    return next((f for f in families if f in have), families[-1])


QSS = """
QMainWindow, QWidget#ground { background: %(ground)s; }
QWidget { color: %(text)s; font-size: 14px; }
QFrame#card { background: white; border: 1px solid %(border)s; border-radius: 12px; }
QFrame#header, QFrame#footer { background: white; border: none; }
QFrame#header { border-bottom: 1px solid %(border)s; }
QFrame#footer { border-top: 1px solid %(border)s; }
QFrame#banner { background: %(red_bg)s; border-bottom: 1px solid #FECDCA; }
QLabel { background: transparent; border: none; }
QLabel#h1 { font-size: 17px; font-weight: 600; }
QLabel#h2 { font-size: 16px; font-weight: 600; }
QLabel#muted { color: %(text2)s; font-size: 13px; }
QLabel#help { color: %(text2)s; font-size: 13px; }
QLabel#help[warn="true"] { color: %(red_text)s; }
QLabel#pill { border-radius: 14px; padding: 4px 12px; font-size: 13px; font-weight: 500; }
QLabel#pill[kind="ok"] { background: %(green_bg)s; color: %(green)s; }
QLabel#pill[kind="run"] { background: %(accent_bg)s; color: %(accent)s; }
QLabel#pill[kind="bad"] { background: %(red_bg)s; color: %(red_text)s; }
QLabel#pill[kind="idle"] { background: #F2F4F7; color: %(text2)s; }
QPushButton, QToolButton { min-height: 40px; padding: 0 16px; border: 1px solid #D0D5DD; border-radius: 8px;
    background: white; color: #344054; font-weight: 500; }
QPushButton:hover, QToolButton:hover { background: #F8F9FB; }
QPushButton:disabled { color: %(muted)s; background: #F2F4F7; border-color: %(border)s; }
QPushButton#primary { background: %(accent)s; color: white; border: none; font-weight: 600; }
QPushButton#primary:hover { background: #1E40AF; }
QPushButton#primary:disabled { background: %(accent_soft)s; color: white; }
QPushButton#stop { background: %(red)s; color: white; border: none; border-radius: 12px; min-height: 60px;
    font-size: 17px; font-weight: 600; }
QPushButton#stop:hover { background: #A51818; }
QPushButton#link { border: none; background: transparent; color: %(accent)s; padding: 0 8px; }
QPushButton#link:hover { text-decoration: underline; }
QPushButton#danger { background: %(red_text)s; color: white; border: none; font-weight: 600; }
QPushButton#step { min-width: 56px; padding: 0 8px; }
QDialog#confirm { background: white; }
QLabel#dialogTitle { font-size: 19px; font-weight: 600; }
QLabel#dialogBody { font-size: 15px; color: #344054; }
QPushButton#textButton { border: none; background: transparent; color: #344054; }
QPushButton#textButton:hover { background: #F2F4F7; }
QFrame#travelList { background: white; border: 1px solid %(border)s; border-radius: 10px; }
QFrame#travelDivider { background: %(border)s; border: none; max-height: 1px; min-height: 1px; }
QPushButton#travelRow { border: none; border-radius: 9px; background: white; padding: 0; min-height: 64px; }
QPushButton#travelRow:hover { background: #F8F9FB; }
QPushButton#travelRow:disabled { background: #F8F9FB; }
QLineEdit, QComboBox { min-height: 40px; border: 1px solid #D0D5DD; border-radius: 8px; padding: 0 10px;
    background: white; }
QLineEdit[invalid="true"] { border: 2px solid #D92D20; }
QLineEdit:disabled { background: #F2F4F7; color: %(muted)s; }
QFrame#modeCard { background: white; border: 2px solid %(border)s; border-radius: 10px; }
QFrame#modeCard[selected="true"] { background: %(accent_bg)s; border-color: %(accent)s; }
QFrame#modeCard:disabled { background: #F8F9FB; }
QRadioButton { font-size: 15px; font-weight: 600; spacing: 10px; }
QFrame#modeCard[selected="true"] QRadioButton { color: %(accent)s; }
QFrame#lockNote { background: #F8F9FB; border-radius: 8px; }
QProgressBar { border: none; background: %(rail)s; border-radius: 4px; max-height: 8px; }
QProgressBar::chunk { background: %(accent)s; border-radius: 4px; }
QListWidget#log { border: none; background: transparent; }
QListWidget#log::item { border-top: 1px solid #EEF1F4; padding: 6px 0; }
QScrollArea { border: none; background: %(ground)s; }
""" % dict(ground=GROUND, text=TEXT, text2=TEXT2, border=BORDER, red_bg=RED_BG, red_text=RED_TEXT,
           green=GREEN, green_bg=GREEN_BG, accent=ACCENT, accent_bg=ACCENT_BG, accent_soft=ACCENT_SOFT,
           red=RED, muted=MUTED, rail=RAIL)


def _repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)


def card() -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(22, 20, 22, 20)
    lay.setSpacing(12)
    return f, lay


def label(text: str = "", name: str | None = None, wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    if name:
        lbl.setObjectName(name)
    lbl.setWordWrap(wrap)
    return lbl


# ---- track (POS-2, POS-3) ----------------------------------------------------------
class TrackWidget(QWidget):
    """The bench drawn as a bar: detector end left, lens end right."""

    def __init__(self, mono: str):
        super().__init__()
        self.mono = mono
        self.limits: Limits = DEFAULT_LIMITS
        self.position: float | None = None
        self.target: float | None = None
        self.pins: list[tuple[str, float]] = []
        self.stale = False
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_state(self, *, limits=None, position=None, target=None, pins=None, stale=None) -> None:
        if limits is not None:
            self.limits = limits
        if position is not None:
            self.position = position
        self.target = target
        if pins is not None:
            self.pins = pins
        if stale is not None:
            self.stale = stale
        word = "Last known position" if self.stale else "Current position"
        pos = "unknown" if self.position is None else f"{vm.fmt(self.position)} mm"
        self.setAccessibleName(f"Stage track. {word} {pos}.")
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lim = self.limits
        x0, x1 = 12.0, self.width() - 12.0
        span = (lim.travel_max - lim.travel_min) or 1.0

        def X(v: float) -> float:   # POS-2: lens end (travel_max) at the left
            return x0 + vm.screen_fraction(min(max(v, lim.travel_min), lim.travel_max), lim) * (x1 - x0)

        sans = QFont(self.font())
        small = QFont(sans)
        small.setPixelSize(11)
        mono = QFont(self.mono)
        mono.setPixelSize(12)
        rail_y = 50.0

        # saved-position pins with labels above
        p.setFont(small)
        for name, pos in self.pins:
            x = X(pos)
            p.setPen(QPen(QColor(MUTED), 2))
            p.drawLine(int(x), 24, int(x), int(rail_y + 18))
            p.setPen(QColor(TEXT2))
            w = p.fontMetrics().horizontalAdvance(name)
            p.drawText(int(min(max(x - w / 2, x0), x1 - w)), 16, name)

        # rail and end stops
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(RAIL))
        p.drawRoundedRect(QRectF(x0, rail_y, x1 - x0, 6), 3, 3)
        p.setPen(QPen(QColor(MUTED), 2))
        for x in (x0, x1):
            p.drawLine(int(x), int(rail_y - 8), int(x), int(rail_y + 14))

        # target and the stretch still to travel (MOV-7)
        if self.target is not None and self.position is not None:
            a, b = sorted((X(self.position), X(self.target)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ACCENT_SOFT))
            p.drawRect(QRectF(a, rail_y, b - a, 6))
            pen = QPen(QColor(ACCENT), 2, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(X(self.target) - 9, rail_y - 12, 18, 30), 6, 6)

        # carriage and the position text under it (POS-3)
        if self.position is not None:
            x = X(self.position)
            colour = QColor(MUTED if self.stale else ACCENT)
            p.setPen(QPen(QColor("white"), 2))
            p.setBrush(colour)
            p.drawRoundedRect(QRectF(x - 9, rail_y - 12, 18, 30), 6, 6)

            word = "Last known position " if self.stale else "Current position "
            value = f"{vm.fmt(self.position)} mm"
            label_font = QFont(sans)
            label_font.setPixelSize(13)
            value_font = QFont(self.mono)
            value_font.setPixelSize(13)
            value_font.setWeight(QFont.Weight.DemiBold)
            p.setFont(label_font)
            w1 = p.fontMetrics().horizontalAdvance(word)
            p.setFont(value_font)
            w2 = p.fontMetrics().horizontalAdvance(value)
            left = x + 9 - (w1 + w2) if vm.label_left_of_carriage(self.position, lim) else x - 9
            left = min(max(left, 0), self.width() - (w1 + w2))
            y = int(rail_y + 40)
            p.setFont(label_font)
            p.setPen(QColor(TEXT2))
            p.drawText(int(left), y, word)
            p.setFont(value_font)
            p.setPen(QColor(MUTED if self.stale else TEXT))
            p.drawText(int(left + w1), y, value)

        # tick labels and the two ends
        p.setFont(mono)
        p.setPen(QColor(TEXT2))
        values = vm.ticks(lim)
        for i, v in enumerate(values):
            text = f"{v:g}".replace("-", "−")
            w = p.fontMetrics().horizontalAdvance(text)
            x = X(v)
            # values run travel_min..travel_max, i.e. right edge to left edge
            tx = x1 - w if i == 0 else (x0 if i == len(values) - 1 else x - w / 2)
            p.drawText(int(tx), int(rail_y + 66), text)
        ends = QFont(sans)
        ends.setPixelSize(13)
        ends.setWeight(QFont.Weight.Medium)
        p.setFont(ends)
        p.setPen(QColor("#344054"))
        p.drawText(int(x0), int(rail_y + 88), "← Lens end")
        right = "Detector end →"
        p.drawText(int(x1 - p.fontMetrics().horizontalAdvance(right)), int(rail_y + 88), right)
        p.end()


# ---- mode cards (MOV-1) -------------------------------------------------------------
class ModeCard(QFrame):
    """A radio button with a description; clicking anywhere on the card selects it."""

    def __init__(self, title: str, description: str, group: QButtonGroup):
        super().__init__()
        self.setObjectName("modeCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(2)
        self.radio = QRadioButton(title)
        group.addButton(self.radio)
        self.desc = label(description, "muted", wrap=True)
        self.desc.setContentsMargins(30, 0, 0, 0)
        lay.addWidget(self.radio)
        lay.addWidget(self.desc)
        self.radio.toggled.connect(self._sync)
        self.setMinimumHeight(72)

    def _sync(self, on: bool) -> None:
        self.setProperty("selected", on)
        _repolish(self)
        _repolish(self.radio)

    def mousePressEvent(self, event) -> None:
        if self.isEnabled():
            self.radio.setChecked(True)
        super().mousePressEvent(event)


# ---- confirmation dialog (SWP-3, ZER-1), Material UI Dialog style ------------------------
class ConfirmDialog(QDialog):
    """Question as the title, what will happen, an optional note, then Cancel and one filled
    action button on the right. Cancel is the default, so Enter and Esc both cancel."""

    def __init__(self, parent: QWidget, window_title: str, title: str, text: str, action: str,
                 note: str | None = None):
        super().__init__(parent)
        self.setObjectName("confirm")
        self.setWindowTitle(window_title)
        self.setModal(True)
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 22)
        lay.setSpacing(12)
        heading = label(title, "dialogTitle", wrap=True)
        body = label(text, "dialogBody", wrap=True)
        lay.addWidget(heading)
        lay.addWidget(body)
        if note:
            box = QFrame()
            box.setObjectName("lockNote")
            nl = QHBoxLayout(box)
            nl.setContentsMargins(12, 10, 12, 10)
            nl.addWidget(label(note, "muted", wrap=True))
            lay.addWidget(box)
        lay.addSpacing(10)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("textButton")
        self.ok_btn = QPushButton(action)
        self.ok_btn.setObjectName("primary")
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn.clicked.connect(self.accept)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.ok_btn)
        lay.addLayout(row)
        self.ok_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(True)
        self.cancel_btn.setFocus()

    def confirmed(self) -> bool:
        return self.exec() == QDialog.DialogCode.Accepted


# ---- full-travel rows (SWP-1, SWP-4), Material UI ListItemButton style ------------------
class EndArrowIcon(QWidget):
    """An arrow running into a bar (MUI FirstPage / LastPage), on a tinted tile."""

    def __init__(self, points_right: bool):
        super().__init__()
        self.points_right = points_right
        self.setFixedSize(36, 36)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event) -> None:
        on = self.isEnabled()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ACCENT_BG if on else "#F2F4F7"))
        p.drawRoundedRect(QRectF(0, 0, 36, 36), 8, 8)
        pen = QPen(QColor(ACCENT if on else MUTED), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        if self.points_right:      # line, head pointing right, bar at the right
            p.drawLine(10, 18, 23, 18)
            p.drawPolyline([QPointF(18, 13), QPointF(23, 18), QPointF(18, 23)])
            p.drawLine(26, 11, 26, 25)
        else:                      # mirrored: towards the lens end on the left
            p.drawLine(26, 18, 13, 18)
            p.drawPolyline([QPointF(18, 13), QPointF(13, 18), QPointF(18, 23)])
            p.drawLine(10, 11, 10, 25)
        p.end()


class TravelRow(QPushButton):
    """One full-width list row: icon tile, bold direction, destination line, chevron."""

    def __init__(self, title: str, points_right: bool):
        super().__init__()
        self.setObjectName("travelRow")
        self.setMinimumHeight(64)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)
        self.icon = EndArrowIcon(points_right)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title = label(title)
        self.caption = label("", wrap=True)
        self.chevron = label("›")
        for w in (self.title, self.caption, self.chevron):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        texts.addWidget(self.title)
        texts.addWidget(self.caption)
        lay.addWidget(self.icon)
        lay.addLayout(texts, 1)
        lay.addWidget(self.chevron)
        self.setAccessibleName(title.replace("→", "to"))
        self._colour()

    def _colour(self) -> None:
        # Qt style sheets can't grey child labels by the parent's :disabled state, so do it here.
        on = self.isEnabled()
        self.title.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {TEXT if on else MUTED};")
        self.caption.setStyleSheet(f"font-size: 13px; color: {TEXT2};")
        self.chevron.setStyleSheet(f"font-size: 22px; color: {MUTED if on else BORDER};")
        self.setCursor(Qt.CursorShape.PointingHandCursor if on else Qt.CursorShape.ArrowCursor)
        self.icon.update()

    def changeEvent(self, event) -> None:
        if event.type() == event.Type.EnabledChange:
            self._colour()
        super().changeEvent(event)

    def set_caption(self, text: str) -> None:
        self.caption.setText(text)
        self.setAccessibleDescription(text)


# ---- main window ----------------------------------------------------------------------
class MainWindow(QMainWindow):
    request_move = Signal(str, float, float)
    request_stop = Signal()
    request_zero = Signal()
    request_reconnect = Signal()

    def __init__(self, port: str = "COM1", timeout: float = 2.0):
        super().__init__()
        self.setWindowTitle("Z-scan stage positioner")
        self.resize(1280, 900)
        self.sans = _pick(["Inter", "Segoe UI", "Arial"])
        self.mono = _pick(["JetBrains Mono", "Cascadia Mono", "Consolas", "Courier New"])
        f = QFont(self.sans)
        f.setPixelSize(14)
        self.setFont(f)
        self.setStyleSheet(QSS)

        self.port = port
        self.timeout = timeout
        self.limits: Limits = DEFAULT_LIMITS
        self.position: float | None = None
        self.moving = False
        self.offline = False
        self.connected_ok = False
        self.target: float | None = None
        self.start: float | None = None
        self.prev: float | None = None
        self.controller_vm = DEFAULT_VEL_MM_S
        self.saved: list[list] = [["Scan start", 50.0], ["Focus z₀", 75.0], ["Scan end", 100.0]]
        self.history: list[tuple[str, str, str, str]] = []
        self.flash: tuple[str, float] | None = None
        self.sweep_info: str | None = None   # "Lens → Detector" while a full-travel move runs (SWP-5)
        self.thread: QThread | None = None
        self.worker: StageWorker | None = None

        self._build()
        self._shortcuts()
        self._refresh()
        self.connect_to(port)

    # ---- layout ------------------------------------------------------------------
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("ground")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._header())
        outer.addWidget(self._banner())

        body = QWidget()
        self.body = QBoxLayout(QBoxLayout.Direction.LeftToRight, body)
        self.body.setContentsMargins(24, 24, 24, 24)
        self.body.setSpacing(16)

        left = QVBoxLayout()
        left.setSpacing(16)
        left.addWidget(self._position_panel())
        self.lower = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.lower.setSpacing(16)
        self.lower.addWidget(self._move_panel(), 3)
        self.lower.addWidget(self._saved_panel(), 2)
        left.addLayout(self.lower)
        left.addStretch(1)

        right = QVBoxLayout()
        right.setSpacing(16)
        self.stop_btn = QPushButton("Stop motion    Esc")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.setToolTip("Stops the stage (SSTP 0). Always available.")
        self.stop_btn.clicked.connect(self.on_stop)
        right.addWidget(self.stop_btn)
        right.addWidget(self._speed_panel())
        right.addWidget(self._log_panel())
        right.addStretch(1)

        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        rw.setMinimumWidth(320)
        rw.setMaximumWidth(400)
        self.body.addWidget(lw, 1)
        self.body.addWidget(rw, 0)
        self.right_col = rw

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        body.setObjectName("ground")
        outer.addWidget(scroll, 1)
        outer.addWidget(self._footer())
        self.setCentralWidget(root)

    def _header(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("header")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(24, 12, 24, 12)
        lay.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("Z-scan stage", "h1"))
        self.subtitle = label("IMS MicroLYNX · connecting… · 150 mm travel", "muted")
        titles.addWidget(self.subtitle)
        lay.addLayout(titles, 1)

        self.conn_pill = label("Connecting…", "pill")
        lay.addWidget(self.conn_pill)
        lay.addSpacing(8)
        lay.addWidget(label("Port", "muted"))
        self.port_box = QComboBox()
        ports = [p.device for p in list_ports.comports()] or []
        if self.port not in ports:
            ports.insert(0, self.port)
        self.port_box.addItems(ports)
        self.port_box.setCurrentText(self.port)
        self.port_box.setAccessibleName("Serial port")
        self.port_box.activated.connect(lambda _i: self.connect_to(self.port_box.currentText()))
        lay.addWidget(self.port_box)
        self.conn_btn = QPushButton("Disconnect")
        self.conn_btn.clicked.connect(self.on_connect_button)
        lay.addWidget(self.conn_btn)

        more = QToolButton()
        more.setText("⋯")
        more.setAccessibleName("More actions")
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(more)
        self.zero_action = menu.addAction("Set current position as 0…", self.on_zero)
        menu.addAction("Export activity log…", self.on_export)
        more.setMenu(menu)
        lay.addWidget(more)
        return bar

    def _banner(self) -> QFrame:
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        lay = QHBoxLayout(self.banner)
        lay.setContentsMargins(24, 12, 24, 12)
        texts = QVBoxLayout()
        self.banner_title = label("", wrap=True)
        self.banner_title.setStyleSheet(f"color: #7A271A; font-weight: 600; font-size: 15px;")
        self.banner_text = label("", wrap=True)
        self.banner_text.setStyleSheet("color: #912018;")
        texts.addWidget(self.banner_title)
        texts.addWidget(self.banner_text)
        lay.addLayout(texts, 1)
        self.reconnect_btn = QPushButton("Reconnect")
        self.reconnect_btn.setObjectName("danger")
        self.reconnect_btn.clicked.connect(self.on_reconnect)
        other = QPushButton("Choose another port")
        other.clicked.connect(lambda: (self.port_box.setFocus(), self.port_box.showPopup()))
        lay.addWidget(self.reconnect_btn)
        lay.addWidget(other)
        self.banner.hide()
        return self.banner

    def _position_panel(self) -> QFrame:
        f, lay = card()
        top = QHBoxLayout()
        top.addWidget(label("Stage position", "h2"), 1)
        self.state_pill = label("Ready", "pill")
        top.addWidget(self.state_pill)
        lay.addLayout(top)
        self.notice = label("", "help", wrap=True)
        self.notice.setProperty("warn", True)
        self.notice.hide()
        lay.addWidget(self.notice)
        self.track = TrackWidget(self.mono)
        lay.addWidget(self.track)
        return f

    def _move_panel(self) -> QFrame:
        f, lay = card()
        lay.addWidget(label("Move", "h2"))
        lay.addWidget(label("How to move · choose one", "muted"))
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.rel_card = ModeCard("Relative", "Move by a distance from where the stage is now", self.mode_group)
        self.abs_card = ModeCard("Absolute", "", self.mode_group)
        cards = QHBoxLayout()
        cards.setSpacing(10)
        cards.addWidget(self.rel_card)
        cards.addWidget(self.abs_card)
        lay.addLayout(cards)
        self.rel_card.radio.setChecked(True)
        self.rel_card.radio.toggled.connect(self.on_mode)

        # the form (hidden while moving or not responding)
        self.form = QWidget()
        fl = QVBoxLayout(self.form)
        fl.setContentsMargins(0, 6, 0, 0)
        fl.setSpacing(6)
        self.dist_label = label("Distance (+ towards lens, − towards detector)")
        self.dist_label.setStyleSheet("font-weight: 500;")
        fl.addWidget(self.dist_label)
        row = QHBoxLayout()
        self.dist_edit = QLineEdit("-1.000")
        mf = QFont(self.mono)
        mf.setPixelSize(18)
        self.dist_edit.setFont(mf)
        self.dist_edit.setMaximumWidth(260)
        self.dist_edit.setAccessibleName("Distance in millimetres")
        self.dist_edit.textChanged.connect(self._on_edit)
        self.dist_edit.returnPressed.connect(self.on_move)
        self.dist_label.setBuddy(self.dist_edit)
        row.addWidget(self.dist_edit)
        row.addWidget(label("mm", "muted"))
        row.addStretch(1)
        fl.addLayout(row)
        self.move_msg = label("", "help", wrap=True)
        fl.addWidget(self.move_msg)

        steps = QHBoxLayout()
        steps.setSpacing(6)
        for k in vm.STEPS:
            b = QPushButton(f"{k:+g}".replace("-", "−"))
            b.setObjectName("step")
            b.setFont(QFont(self.mono))
            b.setAccessibleName(f"Step {k:+g} millimetres")
            b.clicked.connect(lambda _c=False, k=k: self.on_step(k))
            steps.addWidget(b)
        steps.addStretch(1)
        fl.addLayout(steps)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.move_btn = QPushButton("Move")
        self.move_btn.setObjectName("primary")
        self.move_btn.setMinimumHeight(46)
        self.move_btn.clicked.connect(self.on_move)
        self.home_btn = QPushButton("Go to 0 mm")
        self.home_btn.setMinimumHeight(46)
        self.home_btn.clicked.connect(self.on_home)
        self.undo_btn = QPushButton("")
        self.undo_btn.setObjectName("link")
        self.undo_btn.clicked.connect(self.on_undo)
        actions.addWidget(self.move_btn)
        actions.addWidget(self.home_btn)
        actions.addWidget(self.undo_btn)
        actions.addStretch(1)
        fl.addLayout(actions)
        lay.addWidget(self.form)

        # moving view (MOV-7)
        self.moving_box = QWidget()
        ml = QVBoxLayout(self.moving_box)
        ml.setContentsMargins(0, 6, 0, 0)
        mrow = QHBoxLayout()
        self.moving_title = label("")
        self.moving_title.setStyleSheet("font-weight: 500; font-size: 15px;")
        self.moving_eta = label("", "muted")
        mrow.addWidget(self.moving_title, 1)
        mrow.addWidget(self.moving_eta)
        ml.addLayout(mrow)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Move progress")
        ml.addWidget(self.progress)
        self.lock_note = QFrame()
        self.lock_note.setObjectName("lockNote")
        nl = QHBoxLayout(self.lock_note)
        nl.setContentsMargins(12, 10, 12, 10)
        self.lock_text = label("", "muted", wrap=True)
        nl.addWidget(self.lock_text)
        ml.addWidget(self.lock_note)
        lay.addWidget(self.moving_box)
        lay.addStretch(1)
        return f

    def _saved_panel(self) -> QFrame:
        """SWP-1 and SAV-1: Presets = full travel (a list of two rows), then saved positions."""
        f, lay = card()
        lay.addWidget(label("Presets", "h2"))
        lay.addWidget(label("Full travel", "muted"))
        box = QFrame()
        box.setObjectName("travelList")
        sweeps = QVBoxLayout(box)       # one full-width row each, in one bordered list (SWP-1)
        sweeps.setContentsMargins(1, 1, 1, 1)
        sweeps.setSpacing(0)
        self.sweep_buttons: dict[str, TravelRow] = {}
        for i, (direction, (title, _end)) in enumerate(vm.SWEEPS.items()):
            if i:
                divider = QFrame()
                divider.setObjectName("travelDivider")
                sweeps.addWidget(divider)
            b = TravelRow(title, points_right=direction == "to_detector")
            b.clicked.connect(lambda _c=False, d=direction: self.on_sweep(d))
            self.sweep_buttons[direction] = b
            sweeps.addWidget(b)
        lay.addWidget(box)
        lay.addSpacing(6)
        top = QHBoxLayout()
        top.addWidget(label("Saved positions", "muted"), 1)
        self.save_btn = QPushButton("Save current")
        self.save_btn.setObjectName("link")
        self.save_btn.clicked.connect(self.on_save_current)
        top.addWidget(self.save_btn)
        lay.addLayout(top)
        self.saved_grid = QGridLayout()
        self.saved_grid.setVerticalSpacing(8)
        lay.addLayout(self.saved_grid)
        lay.addStretch(1)
        return f

    def _speed_panel(self) -> QFrame:
        f, lay = card()
        lay.setContentsMargins(20, 12, 20, 12)
        lay.setSpacing(4)
        row = QHBoxLayout()
        title = label("Speed")
        title.setStyleSheet("font-weight: 600; font-size: 15px;")
        row.addWidget(title, 1)
        self.speed_edit = QLineEdit(f"{DEFAULT_VEL_MM_S:.2f}")
        self.speed_edit.setFont(QFont(self.mono))
        self.speed_edit.setMaximumWidth(100)
        self.speed_edit.setAccessibleName("Speed in millimetres per second")
        self.speed_edit.textChanged.connect(self._on_edit)
        title.setBuddy(self.speed_edit)
        row.addWidget(self.speed_edit)
        row.addWidget(label("mm/s", "muted"))
        lay.addLayout(row)
        self.speed_msg = label("", "help", wrap=True)
        lay.addWidget(self.speed_msg)
        return f

    def _log_panel(self) -> QFrame:
        f, lay = card()
        lay.addWidget(label("Activity", "h2"))
        self.log_list = QListWidget()
        self.log_list.setObjectName("log")
        lf = QFont(self.mono)
        lf.setPixelSize(12)
        self.log_list.setFont(lf)
        self.log_list.setMinimumHeight(170)
        self.log_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.log_list.setWordWrap(True)
        self.log_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self.log_list)
        return f

    def _footer(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("footer")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(24, 8, 24, 8)
        lay.addWidget(label("Keyboard:  ←  towards lens  ·  →  towards detector  (0.1 mm, Shift 1 mm)  ·  Enter  move  ·  Esc  stop", "muted"), 1)
        self.footer_right = label("", "muted")
        lay.addWidget(self.footer_right)
        return bar

    def _shortcuts(self) -> None:
        """KEY-1: ← moves towards the lens (left on the track), → towards the detector.
        Arrow keys go to a text field first when it has focus."""
        for seq, fn in (("Esc", self.on_stop), ("Left", lambda: self.on_jog(0.1)),
                        ("Right", lambda: self.on_jog(-0.1)), ("Shift+Left", lambda: self.on_jog(1.0)),
                        ("Shift+Right", lambda: self.on_jog(-1.0))):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(fn)

    def resizeEvent(self, event) -> None:
        """6.1: below ~900 px the columns stack."""
        w = event.size().width()
        self.body.setDirection(QBoxLayout.Direction.TopToBottom if w < 900 else QBoxLayout.Direction.LeftToRight)
        self.lower.setDirection(QBoxLayout.Direction.TopToBottom if w < 1100 else QBoxLayout.Direction.LeftToRight)
        self.right_col.setMaximumWidth(16777215 if w < 900 else 400)
        super().resizeEvent(event)

    # ---- connection -----------------------------------------------------------------
    def connect_to(self, port: str) -> None:
        self._teardown()
        self.port = port
        self.connected_ok = False
        self.offline = False
        self._set_pill(self.conn_pill, "Connecting…", "idle")
        self.thread = QThread(self)
        self.worker = StageWorker(port, self.timeout)
        self.worker.moveToThread(self.thread)
        w = self.worker
        self.thread.started.connect(w.open)
        w.connected.connect(self.on_connected)
        w.status.connect(self.on_status)
        w.refused.connect(self.on_refused)
        w.failed.connect(self.on_failed)
        w.notice.connect(self.on_notice)
        w.zeroed.connect(self.on_zeroed)
        w.reconnected.connect(self.on_reconnected)
        w.move_ended.connect(self.on_move_ended)
        w.logged.connect(self.add_log)
        self.request_move.connect(w.move)
        self.request_stop.connect(w.stop)
        self.request_zero.connect(w.set_zero)
        self.request_reconnect.connect(w.reconnect)
        self.thread.start()
        self._refresh()

    def _teardown(self) -> None:
        if not self.thread:
            return
        for sig in (self.request_move, self.request_stop, self.request_zero, self.request_reconnect):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(self.worker, "close", Qt.ConnectionType.BlockingQueuedConnection)
        self.thread.quit()
        self.thread.wait(3000)
        self.thread = self.worker = None
        self.connected_ok = False

    def on_connect_button(self) -> None:
        if self.thread:
            self._teardown()
            self._set_pill(self.conn_pill, "Disconnected", "idle")
            self.add_log(f"Disconnect {self.port}", "Port closed", "info")
            self.conn_btn.setText("Connect")
            self._refresh()
        else:
            self.connect_to(self.port_box.currentText())

    def on_connected(self, version: str, limits: Limits, pos: float, vmax: float) -> None:
        self.connected_ok = True
        self.offline = False
        self.limits = limits
        self.position = pos
        self.controller_vm = vmax
        self.subtitle.setText(f"IMS MicroLYNX · firmware {version} · "
                              f"{limits.travel_max - limits.travel_min:g} mm travel")    # CON-5
        self._set_pill(self.conn_pill, "Connected", "ok")
        self.conn_btn.setText("Disconnect")
        self.banner.hide()
        self.notice.hide()
        self._refresh()

    def on_failed(self, msg: str) -> None:
        """CON-3: banner, last known position, controls locked, Stop still there."""
        self.offline = True
        self.moving = False
        self.target = None
        self._set_pill(self.conn_pill, "Not responding", "bad")
        self.banner_title.setText(f"The controller isn't responding on {self.port}")
        self.banner_text.setText(f"{msg} The stage stays where it is.")
        self.banner.show()
        self._refresh()

    def on_reconnect(self) -> None:
        if self.worker is None or not self.connected_ok:
            self.connect_to(self.port_box.currentText())
        else:
            self.request_reconnect.emit()

    def on_reconnected(self) -> None:
        self.offline = False
        self._set_pill(self.conn_pill, "Connected", "ok")
        self.banner.hide()
        self._refresh()

    def on_notice(self, msg: str) -> None:
        self.notice.setText(msg)
        self.notice.show()

    # ---- state from the worker ------------------------------------------------------
    def on_status(self, pos: float, moving: bool) -> None:
        self.position = pos
        self.moving = moving
        if self.offline:
            self.offline = False
            self.banner.hide()
            self._set_pill(self.conn_pill, "Connected", "ok")
        if self.limits.contains(pos):
            self.notice.hide()
        self._refresh()

    def on_move_ended(self) -> None:
        self.target = None
        self.sweep_info = None
        self._refresh()

    def on_refused(self, msg: str) -> None:
        """LIM-7: a warning in the Move panel, not a crash."""
        self.target = None
        self.flash = (msg, time.monotonic() + 8.0)   # stays until an edit, a new move, or 8 s
        self._refresh()

    def _on_edit(self, *_args) -> None:
        self.flash = None
        self._refresh()

    def on_zeroed(self, old: float, limits: Limits) -> None:
        """ZER-2: saved positions shift with the limits."""
        self.limits = limits
        for s in self.saved:
            s[1] = round(s[1] - old, 4)
        self.prev = None
        self._refresh()

    def add_log(self, cmd: str, result: str, kind: str) -> None:
        """ACT-1: newest first, last 5 shown; the full history can be exported."""
        stamp = time.strftime("%H:%M:%S")
        self.history.append((stamp, cmd, result, kind))
        item = QListWidgetItem(f"{stamp}  {cmd}\n          {result}")
        item.setForeground(QColor(LOG_COLORS.get(kind, TEXT2)))
        self.log_list.insertItem(0, item)
        while self.log_list.count() > 5:
            self.log_list.takeItem(self.log_list.count() - 1)

    # ---- actions --------------------------------------------------------------------
    def mode(self) -> str:
        return "rel" if self.rel_card.radio.isChecked() else "abs"

    def can_move(self) -> bool:
        return self.connected_ok and not self.offline and not self.moving and self.position is not None

    def speed_check(self) -> vm.SpeedCheck:
        return vm.check_speed_text(self.speed_edit.text(), self.limits)

    def move_check(self) -> vm.MoveCheck:
        return vm.check_move_text(self.mode(), self.dist_edit.text(), self.position or 0.0,
                                  self.limits, self.speed_check())

    def _send_move(self, kind: str, value: float, target: float) -> None:
        if not self.can_move():
            return
        speed = self.speed_check()
        self.flash = None
        self.prev = self.position
        self.start = self.position
        self.target = target
        self.request_move.emit(kind, value, speed.value)
        self._refresh()

    def on_move(self) -> None:
        if not self.can_move():
            return
        check = self.move_check()
        if not check.ok:   # LIM-8: warn, send nothing
            self.add_log(f"{'MOVR' if self.mode() == 'rel' else 'MOVA'} {self.dist_edit.text()}",
                         "Not sent", "warn")
            self.dist_edit.setFocus()
            self.dist_edit.selectAll()
            return
        self._send_move(self.mode(), check.value, check.target)

    def _abs_move(self, target: float, what: str) -> None:
        if not self.can_move():
            return
        check = vm.check_move_text("abs", f"{target:.4f}", self.position, self.limits, self.speed_check())
        if not check.ok:
            self.on_refused(check.message)
            self.add_log(what, "Not sent", "warn")
            return
        self._send_move("abs", check.value, check.target)

    def on_home(self) -> None:
        self._abs_move(0.0, "MOVA 0")

    def on_undo(self) -> None:
        if self.prev is not None:
            self._abs_move(self.prev, f"MOVA {self.prev:.4f}")

    def on_jog(self, step: float) -> None:
        if not self.can_move():
            return
        check = vm.check_move_text("rel", f"{step}", self.position, self.limits, self.speed_check())
        if not check.ok:
            self.on_refused(check.message)
            return
        self._send_move("rel", check.value, check.target)

    def on_sweep(self, direction: str) -> None:
        """SWP-2, SWP-3: one absolute move to that end, only after the dialog is confirmed."""
        if not self.can_move():
            return
        speed = self.speed_check()
        if not speed.ok:
            self.on_refused("Fix the speed before moving. " + speed.message)
            return
        plan = vm.sweep_plan(direction, self.position, self.limits, speed.value)
        if plan.at_end:                                # SWP-4: nothing to do
            return
        if not self.ask_sweep(plan):                   # Cancel sends nothing
            self.add_log(plan.label, "Cancelled", "info")
            return
        check = vm.check_move_text("abs", f"{plan.target:.4f}", self.position, self.limits, speed)
        if not check.ok:                               # every LIM check still applies
            self.on_refused(check.message)
            self.add_log(f"MOVA {plan.target:.4f}", "Not sent", "warn")
            return
        self.sweep_info = plan.label
        self._send_move("abs", check.value, check.target)

    def ask_sweep(self, plan: vm.SweepPlan) -> bool:
        """SWP-3: Material UI-style confirmation; Cancel is the default and Esc cancels."""
        return ConfirmDialog(self, plan.label, plan.confirm_title, plan.confirm_text, plan.confirm_action,
                             note="You can stop it at any time with Stop motion or Esc.").confirmed()

    def on_step(self, step: float) -> None:
        self.dist_edit.setText(vm.apply_step(self.dist_edit.text(), self.mode(), step,
                                             self.position or 0.0, self.limits))

    def on_mode(self, _on: bool) -> None:
        if self.position is not None:
            self.dist_edit.setText(vm.convert_for_mode(self.dist_edit.text(), self.mode(), self.position))
        self._refresh()

    def on_stop(self) -> None:
        self.request_stop.emit()

    def ask_set_zero(self) -> bool:
        """ZER-1: confirmation dialog; Cancel is the default."""
        p = self.position or 0.0
        lim = self.limits
        text = (f"The stage doesn't move. Its position, now {vm.fmt(p)} mm, becomes 0.000 mm, and every "
                f"other number shifts with it:\n\n"
                f"•  Travel limits become {vm.fmt(lim.travel_min - p)} to {vm.fmt(lim.travel_max - p)} mm\n"
                f"•  Saved positions shift by {vm.signed(-p)} mm, so they still point to the same places\n"
                f"•  Go to 0 mm will bring the stage back here")
        return ConfirmDialog(self, "Set zero", "Set the current position as 0 mm?", text,
                             "Set as 0 mm").confirmed()

    def on_zero(self) -> None:
        if self.can_move() and self.ask_set_zero():
            self.request_zero.emit()

    def on_save_current(self) -> None:
        if self.position is None or len(self.saved) >= vm.MAX_SAVED:
            return
        self.saved.append([f"Saved {len(self.saved) + 1}", self.position])
        self._refresh()

    def on_export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export activity log", "stage-activity.txt", "Text (*.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                for stamp, cmd, result, _kind in self.history:
                    fh.write(f"{stamp}\t{cmd}\t{result}\n")

    # ---- rendering ------------------------------------------------------------------
    def _set_pill(self, pill: QLabel, text: str, kind: str) -> None:
        pill.setText(text)
        pill.setProperty("kind", kind)
        _repolish(pill)

    def _set_warn(self, w: QWidget, on: bool, prop: str = "warn") -> None:
        w.setProperty(prop, on)
        _repolish(w)

    def _refresh(self, *_args) -> None:
        if not hasattr(self, "footer_right"):
            return
        lim = self.limits
        rel = self.mode() == "rel"
        live = self.connected_ok and not self.offline

        # state pill (POS-4)
        if self.offline or not self.connected_ok:
            self._set_pill(self.state_pill, "Position not updating", "idle")
        elif self.moving or self.target is not None:
            self._set_pill(self.state_pill, f"Moving to {vm.fmt(self.target)} mm" if self.target is not None
                           else "Moving", "run")
        else:
            self._set_pill(self.state_pill, "Ready", "ok")

        # track
        self.track.set_state(limits=lim, position=self.position,
                             target=self.target if (self.moving or self.target is not None) else None,
                             pins=[(n, p) for n, p in self.saved], stale=not live)

        # mode cards
        self.abs_card.desc.setText(f"Go to an exact position, {vm.fmt(lim.travel_min)} to {vm.fmt(lim.travel_max)} mm")
        self.dist_label.setText("Distance (+ towards lens, − towards detector)" if rel else "Target position")

        # speed (SPD-1, SPD-2)
        sp = self.speed_check()
        self.speed_msg.setText(sp.message)
        self._set_warn(self.speed_msg, not sp.ok)
        self._set_warn(self.speed_edit, not sp.ok, "invalid")

        # move form (LIM-8, MOV-5)
        busy = self.moving or self.target is not None
        check = self.move_check()
        flash = self.flash if self.flash and time.monotonic() < self.flash[1] else None
        self.move_msg.setText(flash[0] if flash else check.message)
        self._set_warn(self.move_msg, bool(flash) or not check.ok)
        self._set_warn(self.dist_edit, not check.ok, "invalid")
        self.move_btn.setText(check.button)

        can = live and not busy and self.position is not None
        self.form.setVisible(not busy)
        self.moving_box.setVisible(busy or not live)
        for w in (self.rel_card, self.abs_card, self.dist_edit, self.move_btn, self.home_btn,
                  self.save_btn, self.speed_edit):
            w.setEnabled(can)
        for direction, b in self.sweep_buttons.items():   # SWP-1, SWP-4
            if self.position is None:
                b.set_caption("")
                b.setEnabled(False)
                continue
            plan = vm.sweep_plan(direction, self.position, lim)
            b.set_caption(plan.caption)
            b.setEnabled(can and not plan.at_end)
        self.zero_action.setEnabled(can)
        self.form.setEnabled(can)
        undo = (can and self.prev is not None and self.position is not None
                and abs(self.prev - self.position) > 0.0005 and lim.contains(self.prev))
        self.undo_btn.setVisible(undo)
        if undo:
            self.undo_btn.setText(f"Return to {vm.fmt(self.prev)} mm")

        # moving / locked view (MOV-7, CON-3)
        if busy and self.target is not None and self.position is not None:
            pct = vm.progress(self.start if self.start is not None else self.position,
                              self.position, self.target)
            if self.sweep_info:                       # SWP-5
                self.moving_title.setText(f"{self.sweep_info} · moving to {vm.fmt(self.target)} mm")
            else:
                self.moving_title.setText(f"Moving to {vm.fmt(self.target)} mm")
            self.moving_eta.setText(f"{pct}%")
            self.progress.setValue(pct)
            self.progress.show()
            self.lock_text.setText("Move controls are locked until the stage stops. Use Stop motion to take over.")
        elif not live:
            self.moving_title.setText("")
            self.moving_eta.setText("")
            self.progress.hide()
            self.lock_text.setText("Reconnect to move the stage. Your distance and speed settings are kept."
                                   if self.thread else "Connect to move the stage.")

        # saved positions (SAV-1, SAV-3); rebuilt only when something shown changes
        here = [self.position is not None and abs(p - self.position) < 0.0005 for _n, p in self.saved]
        key = (tuple((n, p) for n, p in self.saved), tuple(here), can)
        if key != getattr(self, "_saved_key", None):
            self._saved_key = key
            self._render_saved(can)
        self.save_btn.setEnabled(can and len(self.saved) < vm.MAX_SAVED)

        self.footer_right.setText(f"Travel limits {vm.fmt(lim.travel_min)} to {vm.fmt(lim.travel_max)} mm · "
                                  f"position polled every {POLL_MS} ms")

    def _render_saved(self, can: bool) -> None:
        while self.saved_grid.count():
            item = self.saved_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for row, (name, pos) in enumerate(self.saved):
            self.saved_grid.addWidget(label(name), row, 0)
            pl = label(f"{vm.fmt(pos)} mm", "muted")
            pl.setFont(QFont(self.mono))
            self.saved_grid.addWidget(pl, row, 1)
            if self.position is not None and abs(pos - self.position) < 0.0005:
                here = label("Here")
                here.setStyleSheet(f"color: {GREEN}; font-weight: 500;")
                self.saved_grid.addWidget(here, row, 2)
            else:
                go = QPushButton("Go")
                go.setAccessibleName(f"Go to {name}")
                go.setEnabled(can)
                go.clicked.connect(lambda _c=False, p=pos: self._abs_move(p, f"MOVA {p:.4f}"))
                self.saved_grid.addWidget(go, row, 2)

    def closeEvent(self, event) -> None:
        self._teardown()   # CON-4
        super().closeEvent(event)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port = sys.argv[1] if len(sys.argv) > 1 else "COM1"
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    win = MainWindow(port)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
