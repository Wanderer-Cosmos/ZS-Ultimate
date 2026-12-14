"""Scope viewer window, PySide6 + pyqtgraph (spec 002 section 6).

Layout (6): header, plot with readouts under it on the left, a scrolling control column on
the right (Acquisition, Channels, Timebase, Trigger, Recording, Front panel), status line.
GPIB I/O runs in `worker.ScopeWorker` on its own thread (NFR-1); the window only sends
requests and draws what comes back.

Look: Tailwind-style (gray/blue palette, rounded-md inputs, labels above fields, toggle
switches, segmented controls, stat readouts). All colours live in `TW` below.

Run:  uv run scope-viewer [GPIB0::7::INSTR]
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")

import numpy as np  # noqa: E402
import pyqtgraph as pg  # noqa: E402
from PySide6.QtCore import QDir, QMetaObject, QRectF, QSettings, QSize, Qt, QThread, QTimer, Signal  # noqa: E402
from PySide6.QtGui import QColor, QFont, QFontDatabase, QKeySequence, QPainter, QPen, QShortcut  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton, QAbstractSpinBox, QApplication, QButtonGroup, QComboBox, QDoubleSpinBox, QFileDialog,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from . import viewmodel as vm  # noqa: E402
from .driver import (  # noqa: E402
    COUNTS_PER_DIV, DEFAULT_RESOURCE, PROBES, RECORD_LENGTHS, SLOPES, TRIG_MODES, TRIG_SOURCES, Frame,
    SettingError, Setup, eng, parse_value, step, tdiv_ladder, vdiv_ladder,
)
from .recorder import default_folder  # noqa: E402
from .worker import ScopeWorker  # noqa: E402

QDir.addSearchPath("zs", str(Path(__file__).parent / "assets"))

# ---- Tailwind palette (gray, blue, red, green, amber) -------------------------------------------
TW = {
    "gray50": "#F9FAFB", "gray100": "#F3F4F6", "gray200": "#E5E7EB", "gray300": "#D1D5DB",
    "gray400": "#9CA3AF", "gray500": "#6B7280", "gray600": "#4B5563", "gray700": "#374151",
    "gray900": "#111827",
    "blue50": "#EFF6FF", "blue100": "#DBEAFE", "blue300": "#93C5FD", "blue600": "#2563EB",
    "blue700": "#1D4ED8",
    "red50": "#FEF2F2", "red300": "#FCA5A5", "red600": "#DC2626", "red700": "#B91C1C",
    "green50": "#F0FDF4", "green700": "#15803D",
    "amber50": "#FFFBEB", "amber800": "#92400E",
}

QSS = """
QMainWindow, QWidget#ground { background: %(gray50)s; }
QWidget { color: %(gray900)s; font-size: 13px; }
QToolTip { background: %(gray900)s; color: white; border: none; padding: 4px 8px; }

QFrame#card { background: white; border: 1px solid %(gray200)s; border-radius: 10px; }
QFrame#header { background: white; border: none; border-bottom: 1px solid %(gray200)s; }
QFrame#footer { background: white; border: none; border-top: 1px solid %(gray200)s; }
QLabel { background: transparent; border: none; }
QLabel#title { font-size: 16px; font-weight: 600; }
QLabel#cardTitle { font-size: 14px; font-weight: 600; }
QLabel#field { font-size: 12px; font-weight: 500; color: %(gray600)s; }
QLabel#hint { font-size: 12px; color: %(gray500)s; }
QLabel#statLabel { font-size: 11px; font-weight: 500; color: %(gray500)s; }
QLabel#statValue { font-size: 15px; font-weight: 600; color: %(gray900)s; }
QLabel#chName { font-size: 13px; font-weight: 600; }

QLabel#badge { border-radius: 6px; padding: 2px 8px; font-size: 12px; font-weight: 500;
    border: 1px solid; }
QLabel#badge[kind="ok"] { background: %(green50)s; color: %(green700)s; border-color: #BBF7D0; }
QLabel#badge[kind="run"] { background: %(blue50)s; color: %(blue700)s; border-color: #BFDBFE; }
QLabel#badge[kind="warn"] { background: %(amber50)s; color: %(amber800)s; border-color: #FDE68A; }
QLabel#badge[kind="bad"] { background: %(red50)s; color: %(red700)s; border-color: #FECACA; }
QLabel#badge[kind="idle"] { background: %(gray50)s; color: %(gray600)s; border-color: %(gray200)s; }

QLabel#alert { font-size: 13px; border-radius: 8px; padding: 10px 12px; border: 1px solid; }
QLabel#alert[kind="warn"] { background: %(amber50)s; color: %(amber800)s; border-color: #FDE68A; }
QLabel#alert[kind="err"] { background: %(red50)s; color: %(red700)s; border-color: #FECACA; }
QLabel#alert[kind="info"] { background: %(blue50)s; color: %(blue700)s; border-color: #BFDBFE; }

QPushButton { min-height: 32px; padding: 0 12px; border-radius: 6px; font-size: 13px; font-weight: 600;
    background: white; color: %(gray900)s; border: 1px solid %(gray300)s; }
QPushButton:hover { background: %(gray50)s; }
QPushButton:pressed { background: %(gray100)s; }
QPushButton:focus { border-color: %(blue600)s; }
QPushButton:disabled { background: %(gray50)s; color: %(gray400)s; border-color: %(gray200)s; }
QPushButton#primary { background: %(blue600)s; color: white; border-color: %(blue600)s; }
QPushButton#primary:hover { background: %(blue700)s; border-color: %(blue700)s; }
QPushButton#primary:disabled { background: %(blue300)s; border-color: %(blue300)s; color: white; }
QPushButton#danger { background: %(red600)s; color: white; border-color: %(red600)s; }
QPushButton#danger:hover { background: %(red700)s; border-color: %(red700)s; }
QPushButton#danger:disabled { background: %(red300)s; border-color: %(red300)s; color: white; }
QPushButton#record { color: %(red700)s; }
QPushButton#record[active="true"] { background: %(red600)s; color: white; border-color: %(red600)s; }
QPushButton#groupLeft { border-top-right-radius: 0; border-bottom-right-radius: 0; min-width: 32px;
    max-width: 32px; padding: 0; font-size: 16px; font-weight: 500; color: %(gray600)s; }
QPushButton#groupRight { border-top-left-radius: 0; border-bottom-left-radius: 0; min-width: 32px;
    max-width: 32px; padding: 0; font-size: 16px; font-weight: 500; color: %(gray600)s; }
QPushButton#groupEnd { border-top-left-radius: 0; border-bottom-left-radius: 0; font-weight: 500; }

QLineEdit, QComboBox, QAbstractSpinBox { min-height: 30px; border: 1px solid %(gray300)s; border-radius: 6px;
    padding: 0 10px; background: white; color: %(gray900)s; selection-background-color: %(blue100)s;
    selection-color: %(gray900)s; }
QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover { border-color: %(gray400)s; }
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus { border-color: %(blue600)s; }
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled { background: %(gray50)s;
    color: %(gray400)s; border-color: %(gray200)s; }
QLineEdit[invalid="true"] { border-color: %(red600)s; background: %(red50)s; }
QLineEdit#groupMid { border-radius: 0; border-left: none; border-right: none; font-weight: 600; }
QLineEdit#groupStart { border-top-right-radius: 0; border-bottom-right-radius: 0; border-right: none; }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button { subcontrol-origin: border; width: 0px; border: none; }   /* Qt 6.12 collapses the text to 1 px without this */
QAbstractSpinBox QLineEdit { border: none; padding: 0; margin: 0; min-height: 0; background: transparent; }
QComboBox::drop-down { border: none; width: 26px; subcontrol-origin: padding; subcontrol-position: center right; }
QComboBox::down-arrow { image: url(zs:chevron-down.svg); width: 16px; height: 16px; }
QComboBox::down-arrow:disabled { image: url(zs:chevron-down-disabled.svg); }
QComboBox QAbstractItemView { background: white; border: 1px solid %(gray200)s; padding: 4px; outline: 0;
    selection-background-color: %(gray100)s; selection-color: %(gray900)s; }

QFrame#segmented { background: %(gray100)s; border: none; border-radius: 8px; }
QPushButton#segment { min-height: 26px; padding: 0 8px; border: 1px solid transparent; border-radius: 6px;
    background: transparent; color: %(gray600)s; font-weight: 500; }
QPushButton#segment:hover { color: %(gray900)s; }
QPushButton#segment:checked { background: white; color: %(gray900)s; border-color: %(gray200)s;
    font-weight: 600; }
QPushButton#segment:disabled { color: %(gray400)s; }

QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: %(gray300)s; border-radius: 3px; min-height: 32px; }
QScrollBar::handle:vertical:hover { background: %(gray400)s; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { height: 0;
    background: none; }
""" % TW

STATE_BADGES = {"Running": "run", "Acquiring": "run", "Idle": "idle", "Waiting for trigger": "warn",
                "Front panel": "idle", "Offline": "bad"}


def pick_font() -> str:
    have = set(QFontDatabase.families())
    return next((f for f in ("Inter", "Segoe UI Variable Text", "Segoe UI") if f in have), "")


def _repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)


def card(title: str = "", badge: QLabel | None = None) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 14, 16, 16)
    lay.setSpacing(12)
    if title:
        head = QHBoxLayout()
        head.addWidget(label(title, "cardTitle"))
        head.addStretch(1)
        if badge is not None:
            head.addWidget(badge)
        lay.addLayout(head)
    return f, lay


def label(text: str = "", name: str | None = None, wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    return lab


def badge(text: str, kind: str = "idle") -> QLabel:
    b = label(text, "badge")
    b.setProperty("kind", kind)
    b.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return b


def set_badge(b: QLabel, text: str, kind: str) -> None:
    b.setText(text)
    if b.property("kind") != kind:
        b.setProperty("kind", kind)
        _repolish(b)


def button(text: str, name: str | None = None, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def field(text: str, widget: QWidget) -> QWidget:
    """A label above its input (Tailwind form layout)."""
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    lay.addWidget(label(text, "field"))
    lay.addWidget(widget)
    return w


def row(*widgets: QWidget, spacing: int = 10) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w, 1)
    return lay


def combo(items: dict, name: str) -> QComboBox:
    c = QComboBox()
    for key, text in items.items():
        c.addItem(text, key)
    c.setAccessibleName(name)
    c.setCursor(Qt.CursorShape.PointingHandCursor)
    return c


def spin(lo: float, hi: float, decimals: int, suffix: str, step_: float, name: str) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSuffix(suffix)
    s.setSingleStep(step_)
    s.setKeyboardTracking(False)
    s.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    s.lineEdit().setTextMargins(9, 0, 0, 0)     # QSS padding is ignored inside spin boxes
    s.setAccessibleName(name)
    return s


def set_combo(c, key) -> None:
    """Select `key` in a QComboBox or Segmented without emitting a request."""
    i = c.findData(key)
    if i >= 0 and i != c.currentIndex():
        c.blockSignals(True)
        c.setCurrentIndex(i)
        c.blockSignals(False)


# ---- custom controls ------------------------------------------------------------------------------
class Toggle(QAbstractButton):
    """A Tailwind-style switch with its label, coloured like its channel (CHN-1)."""

    W, H = 36, 20

    def __init__(self, text: str, color: str):
        super().__init__()
        self.setText(text)
        self.setCheckable(True)
        self.color = QColor(color)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        f = self.font()
        f.setWeight(QFont.Weight.DemiBold)
        self.setFont(f)

    def sizeHint(self) -> QSize:
        return QSize(self.W + 10 + self.fontMetrics().horizontalAdvance(self.text()) + 2, max(self.H + 4, 24))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = (self.height() - self.H) / 2
        track = QRectF(1, y, self.W, self.H)
        if self.hasFocus():
            p.setPen(QPen(QColor(TW["blue600"]), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(-1, -1, 1, 1), self.H / 2 + 1, self.H / 2 + 1)
        on = self.isChecked()
        col = self.color if on else QColor(TW["gray200"])
        if not self.isEnabled():
            col.setAlpha(110)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(track, self.H / 2, self.H / 2)
        k = self.H - 4
        x = track.right() - k - 2 if on else track.left() + 2
        p.setBrush(QColor("white"))
        p.setPen(QPen(QColor(0, 0, 0, 30), 1))
        p.drawEllipse(QRectF(x, y + 2, k, k))
        p.setPen(QColor(TW["gray900"] if self.isEnabled() else TW["gray400"]))
        p.drawText(QRectF(self.W + 10, 0, self.width() - self.W - 10, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())


class Segmented(QFrame):
    """Segmented control with the QComboBox calls the window uses (findData, currentData, ...)."""

    activated = Signal(int)

    def __init__(self, items: dict, name: str):
        super().__init__()
        self.setObjectName("segmented")
        self.setAccessibleName(name)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.keys = list(items)
        self.buttons: list[QPushButton] = []
        for i, (key, text) in enumerate(items.items()):
            b = QPushButton(text)
            b.setObjectName("segment")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setAccessibleName(f"{name}: {text}")
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.group.addButton(b, i)
            lay.addWidget(b)
            self.buttons.append(b)
            b.clicked.connect(lambda _=False, i=i: self._clicked(i))
        self._index = -1

    def _clicked(self, i: int) -> None:
        self._index = i
        if not self.signalsBlocked():
            self.activated.emit(i)

    def count(self) -> int:
        return len(self.keys)

    def findData(self, key) -> int:
        return self.keys.index(key) if key in self.keys else -1

    def itemData(self, i: int):
        return self.keys[i]

    def currentIndex(self) -> int:
        return self._index

    def currentData(self):
        return self.keys[self._index] if self._index >= 0 else None

    def setCurrentIndex(self, i: int) -> None:
        self._index = i
        if 0 <= i < len(self.buttons):
            self.buttons[i].setChecked(True)


class LadderField(QWidget):
    """[−] value [+] on a 1-2-5 ladder; the value can also be typed (CHN-2, TIM-1)."""

    changed = Signal(object)          # a float from the buttons, or the typed text

    def __init__(self, unit: str, fmt, name: str):
        super().__init__()
        self.unit, self.fmt, self.ladder, self.value = unit, fmt, (), 0.0
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.minus = button("−", "groupLeft", f"Smaller {name}")
        self.plus = button("+", "groupRight", f"Larger {name}")
        self.edit = QLineEdit()
        self.edit.setObjectName("groupMid")
        self.edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.edit.setAccessibleName(name)
        lay.addWidget(self.minus)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.plus)
        self.minus.clicked.connect(lambda: self._step(-1))
        self.plus.clicked.connect(lambda: self._step(+1))
        self.edit.returnPressed.connect(lambda: self.changed.emit(self.edit.text()))
        self.edit.editingFinished.connect(self._restore_if_unchanged)

    def set(self, value: float, ladder) -> None:
        self.value, self.ladder = value, tuple(ladder)
        if not self.edit.hasFocus():
            self.edit.setText(self.fmt(value))
        self.edit.setProperty("invalid", False)
        _repolish(self.edit)

    def _step(self, d: int) -> None:
        if self.ladder:
            nxt = step(self.ladder, self.value, d)
            if nxt != self.value:
                self.changed.emit(nxt)

    def _restore_if_unchanged(self) -> None:
        if not self.edit.property("invalid"):
            self.edit.setText(self.fmt(self.value))


class ChannelCard(QFrame):
    """CHN-1..7 for one channel."""

    request = Signal(int, dict)        # channel, changes
    dc50 = Signal(int)

    def __init__(self, n: int):
        super().__init__()
        self.n = n
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 14)
        lay.setSpacing(12)
        head = QHBoxLayout()
        self.on = Toggle(f"CH{n}", vm.CH_COLORS[n])
        self.on.setAccessibleName(f"CH{n} on")
        head.addWidget(self.on)
        head.addStretch(1)
        self.summary = label("", "hint")
        head.addWidget(self.summary)
        lay.addLayout(head)
        self.body = QWidget()
        b = QVBoxLayout(self.body)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(10)
        self.vdiv = LadderField("V", vm.fmt_vdiv, f"CH{n} volts per division")
        self.position = spin(-4.0, 4.0, 2, " div", 0.1, f"CH{n} position")
        self.offset = QLineEdit()
        self.offset.setAccessibleName(f"CH{n} offset")
        self.coupling = Segmented({"DC": "DC", "AC": "AC", "GND": "GND", "DC50": "50 Ω"}, f"CH{n} coupling")
        self.probe = combo({p: f"×{p}" for p in PROBES}, f"CH{n} probe")
        self.bandwidth = combo(vm.BANDWIDTH_LABELS, f"CH{n} bandwidth")
        b.addWidget(field("Scale", self.vdiv))
        b.addLayout(row(field("Position", self.position), field("Offset", self.offset)))
        b.addWidget(field("Coupling", self.coupling))
        b.addLayout(row(field("Probe", self.probe), field("Bandwidth", self.bandwidth)))
        lay.addWidget(self.body)
        self.on.toggled.connect(lambda v: self.request.emit(n, {"display": v}))
        self.vdiv.changed.connect(lambda v: self.request.emit(n, {"vdiv": v}))
        self.position.valueChanged.connect(lambda v: self.request.emit(n, {"position": round(v, 2)}))
        self.offset.returnPressed.connect(lambda: self.request.emit(n, {"offset": self.offset.text()}))
        self.coupling.activated.connect(self._coupling)
        self.probe.activated.connect(lambda i: self.request.emit(n, {"probe": self.probe.itemData(i)}))
        self.bandwidth.activated.connect(lambda i: self.request.emit(n, {"bandwidth": self.bandwidth.itemData(i)}))
        self.current_coupling = "DC"

    def _coupling(self, i: int) -> None:
        key = self.coupling.itemData(i)
        set_combo(self.coupling, self.current_coupling)       # shown again once the scope has it
        if key == "DC50":
            self.dc50.emit(self.n)                             # SAFE-1 first
        elif key != self.current_coupling:
            self.request.emit(self.n, {"coupling": key})

    def show_setup(self, c) -> None:
        self.on.blockSignals(True)
        self.on.setChecked(c.display)
        self.on.blockSignals(False)
        self.on.update()
        self.body.setVisible(c.display)
        self.vdiv.set(c.vdiv, vdiv_ladder(c.probe))
        self.position.blockSignals(True)
        self.position.setValue(c.position)
        self.position.blockSignals(False)
        if not self.offset.hasFocus():
            self.offset.setText(eng(c.offset, "V"))
        self.current_coupling = c.coupling
        set_combo(self.coupling, c.coupling)
        set_combo(self.probe, c.probe)
        set_combo(self.bandwidth, c.bandwidth)
        self.summary.setText(f"{vm.fmt_vdiv(c.vdiv)} · {vm.COUPLING_LABELS.get(c.coupling, c.coupling)}"
                             if c.display else "Off")


class ReadoutCard(QFrame):
    """DSP-5 as Tailwind stats: Vpp, mean, RMS, frequency."""

    NAMES = ("Vpp", "Mean", "RMS", "Freq")

    def __init__(self, n: int):
        super().__init__()
        self.setObjectName("card")
        self.setMinimumWidth(190)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(8)
        head = QHBoxLayout()
        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(f"background: {vm.CH_COLORS[n]}; border-radius: 5px;")
        head.addWidget(dot)
        head.addWidget(label(f"CH{n}", "chName"))
        head.addStretch(1)
        self.clip = badge("Clipped", "bad")
        self.clip.setVisible(False)
        head.addWidget(self.clip)
        lay.addLayout(head)
        g = QGridLayout()
        g.setHorizontalSpacing(20)
        g.setVerticalSpacing(0)
        self.values: dict[str, QLabel] = {}
        for i, name in enumerate(self.NAMES):           # 2 x 2: Vpp Mean / RMS Freq
            r, c = 2 * (i // 2), i % 2
            g.addWidget(label(name.upper(), "statLabel"), r, c)
            v = label("—", "statValue")
            v.setMinimumWidth(80)
            g.addWidget(v, r + 1, c)
            self.values[name] = v
        g.setRowMinimumHeight(2, 22)
        lay.addLayout(g)
        self._lines: list[str] = []

    def set_readout(self, r: vm.Readout) -> None:
        self.values["Vpp"].setText(eng(r.vpp, "V"))
        self.values["Mean"].setText(eng(r.mean, "V"))
        self.values["RMS"].setText(eng(r.rms, "V"))
        self.values["Freq"].setText("—" if r.freq is None else eng(r.freq, "Hz", 4))
        self.clip.setVisible(r.clipped)
        self._lines = r.lines()

    def text(self) -> str:
        return "\n".join(self._lines)


class ScopePlot(pg.PlotWidget):
    """DSP-1..4: 10 x 8 divisions, channels drawn in divisions, time in seconds."""

    def __init__(self, font_family: str = ""):
        super().__init__(background="w")
        self.setMinimumSize(560, 400)
        self.setMouseEnabled(False, False)
        self.hideButtons()
        self.setMenuEnabled(False)
        pi = self.getPlotItem()
        tick_font = QFont(font_family) if font_family else QFont()
        tick_font.setPixelSize(11)
        for name in ("left", "bottom"):
            ax = pi.getAxis(name)
            ax.setPen(pg.mkPen(TW["gray300"]))
            ax.setTextPen(pg.mkPen(TW["gray500"]))
            ax.setStyle(tickFont=tick_font, tickLength=0)
            ax.enableAutoSIPrefix(False)      # tick labels already carry the units
        pi.getAxis("left").setWidth(34)
        pi.showGrid(x=True, y=True, alpha=0.5)
        pi.setYRange(-4, 4, padding=0)
        pi.getAxis("left").setTicks([[(y, f"{y:+d}" if y else "0") for y in range(-4, 5)], []])
        self.curves = {}
        self.grounds = {}
        for n, col in vm.CH_COLORS.items():
            c = pi.plot([], [], pen=pg.mkPen(col, width=1.5), name=f"CH{n}")
            c.setDownsampling(auto=True, method="peak")
            c.setClipToView(True)
            self.curves[n] = c
            g = pg.TextItem(f"{n}▶", color=col, anchor=(0, 0.5))
            g.setVisible(False)
            pi.addItem(g, ignoreBounds=True)
            self.grounds[n] = g
        self.t0_line = pg.InfiniteLine(0, angle=90, pen=pg.mkPen(TW["gray400"], width=1,
                                                                   style=Qt.PenStyle.DashLine))
        pi.addItem(self.t0_line, ignoreBounds=True)
        self.level_line = pg.InfiniteLine(0, angle=0, pen=pg.mkPen(TW["blue600"], width=1,
                                                                     style=Qt.PenStyle.DotLine))
        pi.addItem(self.level_line, ignoreBounds=True)
        self.cross = pg.InfiniteLine(0, angle=90, pen=pg.mkPen(TW["gray400"], width=1))
        self.cross.setVisible(False)
        pi.addItem(self.cross, ignoreBounds=True)
        self.hover = pg.TextItem("", color=TW["gray900"], fill=pg.mkBrush(255, 255, 255, 235),
                                 border=pg.mkPen(TW["gray200"]), anchor=(0, 0))
        self.hover.setVisible(False)
        pi.addItem(self.hover, ignoreBounds=True)
        self.frame: Frame | None = None
        self.span = (-5e-4, 5e-4)
        self.scene().sigMouseMoved.connect(self._mouse)

    def show_setup(self, s: Setup) -> None:
        start, end = vm.frame_axis(s)
        self.span = (start, end)
        pi = self.getPlotItem()
        pi.setXRange(start, end, padding=0)
        ticks = [(start + k * s.tdiv, eng(start + k * s.tdiv, "s")) for k in range(11)]
        pi.getAxis("bottom").setTicks([ticks, []])
        for n, g in self.grounds.items():
            c = s.channel(n)
            g.setVisible(c.display)
            g.setPos(start, c.position)
        src = s.trigger.source
        if src in "1234" and s.channel(int(src)).display:
            c = s.channel(int(src))
            self.level_line.setPos((s.trigger.level - c.offset) / c.vdiv + c.position)
            self.level_line.setPen(pg.mkPen(vm.CH_COLORS[int(src)], width=1, style=Qt.PenStyle.DotLine))
            self.level_line.setVisible(True)
        else:
            self.level_line.setVisible(False)

    def show_frame(self, fr: Frame) -> None:
        self.frame = fr
        t = fr.time
        shown = set()
        for tr in fr.traces:
            y = tr.counts.astype(np.float32) / COUNTS_PER_DIV + np.float32(tr.position)   # DSP-2
            self.curves[tr.ch].setData(t, y)
            shown.add(tr.ch)
        for n, c in self.curves.items():
            if n not in shown:
                c.setData([], [])

    def _mouse(self, pos) -> None:
        """DSP-4: time and each channel's voltage under the pointer."""
        pi = self.getPlotItem()
        if self.frame is None or not pi.vb.sceneBoundingRect().contains(pos):
            self.cross.setVisible(False)
            self.hover.setVisible(False)
            return
        p = pi.vb.mapSceneToView(pos)
        fr = self.frame
        i = int(round(p.x() * fr.srat + fr.trig_index))
        if not 0 <= i < fr.n:
            self.cross.setVisible(False)
            self.hover.setVisible(False)
            return
        lines = [f"t = {eng(fr.time[i], 's', 4)}"] + [f"CH{tr.ch} = {eng(float(tr.volts[i]), 'V', 4)}"
                                                       for tr in fr.traces]
        self.cross.setPos(fr.time[i])
        self.cross.setVisible(True)
        self.hover.setText("\n".join(lines))
        x = p.x() if p.x() < (self.span[0] + self.span[1]) / 2 else p.x() - (self.span[1] - self.span[0]) * 0.22
        self.hover.setPos(x, 3.8)
        self.hover.setVisible(True)


class MainWindow(QMainWindow):
    request_run = Signal()
    request_single = Signal()
    request_stop = Signal()
    request_apply = Signal(str, int, dict)
    request_check_dc50 = Signal(int)
    request_start_rec = Signal(str, int)
    request_stop_rec = Signal()
    request_hold = Signal()
    request_resume = Signal()
    request_reconnect = Signal()

    def __init__(self, resource: str = DEFAULT_RESOURCE, timeout: float = 3.0, rm=None):
        super().__init__()
        self.resource, self.timeout, self.rm = resource, timeout, rm
        self.setWindowTitle("Z-scan oscilloscope")
        family = pick_font()
        self.setStyleSheet((f'QWidget {{ font-family: "{family}"; }}\n' if family else "") + QSS)
        self.resize(1320, 860)
        self.settings = QSettings("DPHY-NLO Lab", "zeescan-scope")
        self.setup: Setup | None = None
        self.idn = ""
        self.fps = 0.0
        self.state = "Offline"
        self.recording = False
        self.rec_started = 0.0
        self.held = False
        self.thread: QThread | None = None
        self.worker: ScopeWorker | None = None
        self._build(family)
        self.msg_timer = QTimer(self)
        self.msg_timer.setSingleShot(True)
        self.msg_timer.timeout.connect(lambda: self.message.setVisible(False))
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self._space)
        self._start_worker()

    # ---- layout ----------------------------------------------------------------------------------
    def _build(self, family: str) -> None:
        root = QWidget()
        root.setObjectName("ground")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(24, 12, 24, 12)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("Z-scan oscilloscope", "title"))
        self.subtitle = label(f"Yokogawa DL1700 · {self.resource}", "hint")
        titles.addWidget(self.subtitle)
        hl.addLayout(titles)
        hl.addStretch(1)
        self.pill = badge("Connecting…", "idle")
        hl.addWidget(self.pill)
        self.reconnect_btn = button("Reconnect", "primary", "Reconnect to the scope")
        self.reconnect_btn.setVisible(False)
        self.reconnect_btn.clicked.connect(self._reconnect)
        hl.addWidget(self.reconnect_btn)
        outer.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(20, 20, 12, 20)
        body.setSpacing(20)
        left = QVBoxLayout()
        left.setSpacing(16)
        plot_card, pl = card()
        pl.setContentsMargins(8, 12, 16, 8)
        self.plot = ScopePlot(family)
        pl.addWidget(self.plot, 1)
        left.addWidget(plot_card, 1)
        self.readouts: dict[int, ReadoutCard] = {}
        self.readout_cards = self.readouts
        rrow = QHBoxLayout()
        rrow.setSpacing(16)
        for n in (1, 2, 3, 4):
            r = ReadoutCard(n)
            r.setVisible(False)
            self.readouts[n] = r
            rrow.addWidget(r)
        rrow.addStretch(1)
        left.addLayout(rrow)
        body.addLayout(left, 1)

        side = QWidget()
        side.setFixedWidth(360)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(16)
        self.message = label("", "alert", wrap=True)
        self.message.setVisible(False)
        sl.addWidget(self.message)

        self.state_badge = badge("Connecting…", "idle")
        acq, al = card("Acquisition", self.state_badge)
        self.run_btn = button("Run", "primary", "Run continuously (Space)")
        self.stop_btn = button("Stop", "danger", "Stop acquisition (Space)")
        self.single_btn = button("Single", None, "Acquire one frame")
        al.addLayout(row(self.run_btn, self.stop_btn, self.single_btn, spacing=8))
        self.state_label = label("Connecting…", "hint")
        al.addWidget(self.state_label)
        self.run_btn.clicked.connect(self.request_run.emit)
        self.stop_btn.clicked.connect(self.request_stop.emit)
        self.single_btn.clicked.connect(self.request_single.emit)
        sl.addWidget(acq)

        self.channel_cards: dict[int, ChannelCard] = {}
        for n in (1, 2, 3, 4):
            cc = ChannelCard(n)
            cc.request.connect(lambda ch, ch_changes: self._apply("channel", ch, ch_changes))
            cc.dc50.connect(self.request_check_dc50.emit)
            self.channel_cards[n] = cc
            sl.addWidget(cc)

        tb, tl = card("Timebase")
        self.tdiv = LadderField("s", vm.fmt_tdiv, "time per division")
        self.tdiv.changed.connect(lambda v: self._apply("timebase", 0, {"tdiv": v}))
        self.rlen = combo({r: f"{r:,} points" for r in RECORD_LENGTHS}, "Record length")
        self.rlen.activated.connect(lambda i: self._apply("timebase", 0, {"record_length": self.rlen.itemData(i)}))
        tl.addWidget(field("Time / div", self.tdiv))
        tl.addWidget(field("Record length", self.rlen))
        sl.addWidget(tb)

        tg, gl = card("Trigger")
        self.tmode = Segmented({m: vm.TRIG_MODE_LABELS[m] for m in TRIG_MODES}, "Trigger mode")
        self.tslope = Segmented({s: vm.SLOPE_LABELS[s] for s in SLOPES}, "Trigger slope")
        self.tsource = combo({s: vm.SOURCE_LABELS[s] for s in TRIG_SOURCES}, "Trigger source")
        self.tlevel = QLineEdit()
        self.tlevel.setAccessibleName("Trigger level")
        self.tpos = spin(0, 100, 1, " %", 5, "Trigger position")
        gl.addWidget(field("Mode", self.tmode))
        gl.addWidget(field("Slope", self.tslope))
        gl.addLayout(row(field("Source", self.tsource), field("Level", self.tlevel)))
        gl.addLayout(row(field("Position", self.tpos), QWidget()))
        self.tmode.activated.connect(lambda i: self._apply("trigger", 0, {"mode": self.tmode.itemData(i)}))
        self.tsource.activated.connect(lambda i: self._apply("trigger", 0, {"source": self.tsource.itemData(i)}))
        self.tslope.activated.connect(lambda i: self._apply("trigger", 0, {"slope": self.tslope.itemData(i)}))
        self.tlevel.returnPressed.connect(lambda: self._apply("trigger", 0, {"level": self.tlevel.text()}))
        self.tpos.valueChanged.connect(lambda v: self._apply("trigger", 0, {"position": v}))
        sl.addWidget(tg)

        rc, rcl = card("Recording")
        folder_row = QWidget()
        fr = QHBoxLayout(folder_row)
        fr.setContentsMargins(0, 0, 0, 0)
        fr.setSpacing(0)
        self.folder = QLineEdit(self.settings.value("record_folder", str(default_folder())))
        self.folder.setObjectName("groupStart")
        self.folder.setCursorPosition(0)
        self.folder.setAccessibleName("Recording folder")
        browse = button("Browse", "groupEnd", "Choose the recording folder")
        browse.clicked.connect(self._browse)
        fr.addWidget(self.folder, 1)
        fr.addWidget(browse)
        rcl.addWidget(field("Folder", folder_row))
        self.limit = QSpinBox()
        self.limit.setRange(0, 1_000_000)
        self.limit.setSpecialValueText("No limit")
        self.limit.setSuffix(" traces")
        self.limit.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.limit.lineEdit().setTextMargins(9, 0, 0, 0)
        self.limit.setAccessibleName("Stop after this many traces")
        rcl.addWidget(field("Stop after", self.limit))
        self.rec_btn = button("●  Record", "record", "Record every trace of the channels that are on")
        self.rec_btn.clicked.connect(self._record)
        rcl.addWidget(self.rec_btn)
        self.rec_info = label("Each trace is saved as a CSV in a new session folder.", "hint", wrap=True)
        rcl.addWidget(self.rec_info)
        sl.addWidget(rc)

        fp, fpl = card("Front panel")
        fpl.addWidget(label("Stop and let the scope's own keys work.", "hint", wrap=True))
        self.panel_btn = button("Hand back the front panel", None,
                                "Stop and let the scope's own keys work (PNL-1)")
        self.panel_btn.clicked.connect(self._panel)
        fpl.addWidget(self.panel_btn)
        sl.addWidget(fp)
        sl.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(side)
        scroll.setFixedWidth(376)
        body.addWidget(scroll)
        outer.addLayout(body, 1)

        footer = QFrame()
        footer.setObjectName("footer")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(24, 8, 24, 8)
        self.status = label("", "hint")
        fl.addWidget(self.status, 1)
        outer.addWidget(footer)
        self.setCentralWidget(root)
        self._enable(False)

    # ---- worker -------------------------------------------------------------------------------------
    def _start_worker(self) -> None:
        self.thread = QThread(self)
        self.worker = ScopeWorker(self.resource, self.timeout, self.rm)
        self.worker.moveToThread(self.thread)
        w = self.worker
        self.thread.started.connect(w.open)
        self.request_run.connect(w.run)
        self.request_single.connect(w.single)
        self.request_stop.connect(w.stop)
        self.request_apply.connect(w.apply)
        self.request_check_dc50.connect(w.check_dc50)
        self.request_start_rec.connect(w.start_recording)
        self.request_stop_rec.connect(w.stop_recording)
        self.request_hold.connect(w.hold)
        self.request_resume.connect(w.resume)
        self.request_reconnect.connect(w.reconnect)
        w.connected.connect(self.on_connected)
        w.setup_changed.connect(self.on_setup)
        w.frame.connect(self.on_frame)
        w.state.connect(self.on_state)
        w.fps.connect(self.on_fps)
        w.notes.connect(lambda notes: self.show_message(" ".join(notes), "warn"))
        w.refused.connect(lambda m: self.show_message(m, "warn"))
        w.failed.connect(self.on_failed)
        w.dc50_checked.connect(self.on_dc50)
        w.recording.connect(self.on_recording)
        w.recording_started.connect(self.on_rec_started)
        w.recording_stopped.connect(self.on_rec_stopped)
        self.thread.start()

    def _teardown(self) -> None:
        """CON-2: the worker restores the scope and sends GTL before the thread ends."""
        if not self.thread:
            return
        for sig in (self.request_run, self.request_single, self.request_stop, self.request_apply,
                    self.request_check_dc50, self.request_start_rec, self.request_stop_rec,
                    self.request_hold, self.request_resume, self.request_reconnect):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        QMetaObject.invokeMethod(self.worker, "close", Qt.ConnectionType.BlockingQueuedConnection)
        self.thread.quit()
        self.thread.wait(5000)
        self.thread = self.worker = None

    def closeEvent(self, event) -> None:
        self._teardown()
        super().closeEvent(event)

    # ---- requests -------------------------------------------------------------------------------------
    def _apply(self, kind: str, ch: int, changes: dict) -> None:
        """SET-1: typed values are checked here before anything is sent."""
        units = {"vdiv": "V", "offset": "V", "tdiv": "s", "level": "V"}
        for k, v in changes.items():
            if k in units and isinstance(v, str):
                try:
                    changes[k] = parse_value(v, units[k])
                except SettingError as e:
                    self.show_message(str(e), "warn")
                    self._mark_invalid(kind, ch, k)
                    return
        self.request_apply.emit(kind, ch, changes)

    def _mark_invalid(self, kind: str, ch: int, key: str) -> None:
        w = {("channel", "vdiv"): lambda: self.channel_cards[ch].vdiv.edit,
             ("channel", "offset"): lambda: self.channel_cards[ch].offset,
             ("timebase", "tdiv"): lambda: self.tdiv.edit,
             ("trigger", "level"): lambda: self.tlevel}.get((kind, key))
        if w:
            e = w()
            e.setProperty("invalid", True)
            _repolish(e)

    def _space(self) -> None:
        (self.request_stop if self.state in ("Running", "Acquiring", "Waiting for trigger")
         else self.request_run).emit()

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Recording folder", self.folder.text())
        if d:
            self.folder.setText(d)

    def _record(self) -> None:
        if self.recording:
            self.request_stop_rec.emit()
            return
        self.settings.setValue("record_folder", self.folder.text())
        self.request_start_rec.emit(self.folder.text(), self.limit.value())

    def _panel(self) -> None:
        (self.request_resume if self.held else self.request_hold).emit()

    def _reconnect(self) -> None:
        set_badge(self.pill, "Connecting…", "idle")
        self.request_reconnect.emit()

    # ---- from the worker ----------------------------------------------------------------------------
    def on_connected(self, idn: str, setup: Setup) -> None:
        self.idn = idn
        self.subtitle.setText(f"Yokogawa DL1700 · firmware {idn.split(',')[-1]} · {self.resource}")
        set_badge(self.pill, "Connected", "ok")
        self.reconnect_btn.setVisible(False)
        self._enable(True)
        self.on_setup(setup)

    def on_setup(self, s: Setup) -> None:
        self.setup = s
        for n, cc in self.channel_cards.items():
            cc.show_setup(s.channel(n))
            self.readouts[n].setVisible(s.channel(n).display)
        self.tdiv.set(s.tdiv, tdiv_ladder())
        set_combo(self.rlen, s.record_length)
        set_combo(self.tmode, vm.window_mode(s.trigger.mode))
        set_combo(self.tsource, s.trigger.source)
        set_combo(self.tslope, s.trigger.slope)
        if not self.tlevel.hasFocus():
            self.tlevel.setText(eng(s.trigger.level, "V"))
        self.tlevel.setProperty("invalid", False)
        _repolish(self.tlevel)
        self.tpos.blockSignals(True)
        self.tpos.setValue(s.trigger.position)
        self.tpos.blockSignals(False)
        self.plot.show_setup(s)
        self._status()

    def on_frame(self, fr: Frame) -> None:
        self.plot.show_frame(fr)
        for tr in fr.traces:
            self.readouts[tr.ch].set_readout(vm.measure(tr, fr.srat))         # DSP-5

    def on_state(self, state: str, detail: str) -> None:
        self.state = state
        self.held = state == "Front panel"
        running = state in ("Running", "Acquiring", "Waiting for trigger")
        self.run_btn.setEnabled(not running and not self.held and state != "Offline")
        self.single_btn.setEnabled(not running and not self.held and state != "Offline")
        self.stop_btn.setEnabled(running)
        set_badge(self.state_badge, state, STATE_BADGES.get(state, "idle"))
        self.state_label.setText(detail or self._fps_line())
        self.panel_btn.setText("Take control" if self.held else "Hand back the front panel")
        self.panel_btn.setObjectName("primary" if self.held else "")
        _repolish(self.panel_btn)
        self._enable(state != "Offline" and not self.held, keep_panel=True)
        self._status()

    def _fps_line(self) -> str:
        return vm.fps_text(self.fps) if self.state in ("Running", "Acquiring") else ""

    def on_fps(self, fps: float) -> None:
        self.fps = fps
        if self.state in ("Running", "Acquiring"):
            self.state_label.setText(self._fps_line())
        self._status()

    def on_failed(self, msg: str) -> None:
        set_badge(self.pill, "Offline", "bad")
        self.reconnect_btn.setVisible(True)
        self._enable(False)
        self.show_message(msg, "err", sticky=True)

    def on_dc50(self, ch: int, ok: bool, msg: str) -> None:
        """SAFE-1: refusal, or confirmation before anything is sent."""
        if not ok:
            self.show_message(msg, "warn")
            return
        answer = QMessageBox.question(self, f"Switch CH{ch} to 50 Ω?", msg,
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self.request_apply.emit("channel", ch, {"coupling": "DC50", "dc50_confirmed": True})

    def on_rec_started(self, folder: str) -> None:
        self.recording = True
        self.rec_started = time.monotonic()
        self.rec_btn.setText("■  Stop recording")
        self.rec_btn.setProperty("active", True)
        _repolish(self.rec_btn)
        self.folder.setEnabled(False)
        self.limit.setEnabled(False)
        self.rec_info.setText(f"Recording to {folder}")

    def on_recording(self, count: int, mb: float, folder: str) -> None:
        if not self.recording:
            return
        el = time.monotonic() - self.rec_started
        frame = self.plot.frame
        pts = frame.n if frame else 0
        _, gbh = vm.recording_estimate(pts, len(frame.traces) if frame else 1, self.fps)
        self.rec_info.setText(f"{count:,} traces · {int(el // 60)}:{int(el % 60):02d} · {mb:,.1f} MB"
                              f" · about {gbh:.1f} GB/hour\n{folder}")

    def on_rec_stopped(self, msg: str) -> None:
        self.recording = False
        self.rec_btn.setText("●  Record")
        self.rec_btn.setProperty("active", False)
        _repolish(self.rec_btn)
        self.folder.setEnabled(True)
        self.limit.setEnabled(True)
        self.rec_info.setText(msg)
        self.show_message(msg, "info")

    # ---- helpers --------------------------------------------------------------------------------------
    def show_message(self, text: str, kind: str = "info", sticky: bool = False) -> None:
        self.message.setText(text)
        self.message.setProperty("kind", kind)
        _repolish(self.message)
        self.message.setVisible(True)
        if sticky:
            self.msg_timer.stop()
        else:
            self.msg_timer.start(10000)
        self._status(text)

    def _enable(self, on: bool, keep_panel: bool = False) -> None:
        for cc in self.channel_cards.values():
            cc.setEnabled(on)
        for w in (self.tdiv, self.rlen, self.tmode, self.tsource, self.tslope, self.tlevel, self.tpos,
                  self.rec_btn):
            w.setEnabled(on)
        if not on and not keep_panel:
            for b in (self.run_btn, self.stop_btn, self.single_btn):
                b.setEnabled(False)
        self.panel_btn.setEnabled(self.worker is not None and self.state != "Offline")

    def _status(self, last: str = "") -> None:
        parts = [self.idn or self.resource, self._fps_line(), self.state]
        if last:
            parts.append(last)
        self.status.setText("  ·  ".join(p for p in parts if p))
        if self.idn and self.state != "Offline":
            set_badge(self.pill, "Connected", "ok")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    resource = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_RESOURCE
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    pg.setConfigOptions(antialias=False)
    win = MainWindow(resource)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
