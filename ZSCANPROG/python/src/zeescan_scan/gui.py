"""The Z-scan page (spec 003 section 6, layout A): settings on the left, one curve on the right.

No serial, GPIB or file I/O happens here (NFR-1): the page talks to `worker.ZscanWorker`.
Every input has an info icon whose text is in `HELP` (spec 6.5). No time is shown anywhere
(PLN-4): no estimate, no time left, no elapsed time.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QMetaObject, QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QTableWidget, QTableWidgetItem, QToolButton, QToolTip, QVBoxLayout, QWidget,
)

from zeescan_scope.driver import DEFAULT_RESOURCE, SettingError, eng, parse_value
from zeescan_stage.driver import DEFAULT_LIMITS

from . import plan as planmod
from .reduce import DEFAULT_ROLES, MEASURES, ROLES, PointData, SignalConfig, curves
from .sequencer import ScanSettings, Snapshot
from .worker import ZscanWorker
from .writer import default_root, free_bytes

log = logging.getLogger("zeescan_scan")

BLUE, RED, RED_DARK, GREEN, AMBER = "#1D4ED8", "#C81E1E", "#B42318", "#067647", "#B54708"
TEXT, MUTED, BORDER, GROUND, SLATE = "#101828", "#475467", "#E3E7EC", "#F4F6F8", "#344054"
CH_COLORS = {1: "#2a78d6", 2: "#eb6834", 3: "#1baf7a", 4: "#eda100"}       # spec 002 DSP-2
HEADER_H = 70                                                              # NAV-11
ACTIVE = ("starting", "approach", "scanning", "paused", "stopped", "fault")

# Spec 003 section 6.5: one text per input.
HELP = {
    "start": "Where the scan begins, in stage mm (0.000 to 150.000). The line under End fills it from where the stage is now.",
    "end": "Where the scan ends. A smaller number than Start runs towards the detector; a larger one towards the lens.",
    "step": "Distance between neighbouring points, from 0.001 mm up to the Start to End distance. Changing it recomputes Points.",
    "points": "How many positions the stage stops at in one pass, 2 to 1001. Changing it recomputes Step.",
    "passes": "Forward runs Start to End. Reverse runs End to Start. Forward + reverse does both over the same points, to show drift or sample damage.",
    "traces": "How many laser shots are recorded at each position, 1 to 1000. Their mean is plotted with a ± standard error bar; more traces give a smoother curve but a bigger scan.",
    "name": "Names the scan's folder: date, time, then this name. The sample and wavelength work well, e.g. ZnSe 532 nm.",
    "folder": "The folder that holds all scans. Each scan gets its own subfolder with every trace, points.csv and curve.txt.",
    "settle": "Wait after each move before the first trace, so the stage and sample stop vibrating. 0 to 10 s.",
    "speed": "Stage speed for every move, 0.50 to 23.62 mm/s.",
    "wait": "How long to wait for a laser pulse before the scan pauses with \"No trigger\".",
    "takeup": "The stage goes this far past each pass's first point and comes back, so every point is reached moving the same way and the screw's backlash is always taken up the same way.",
    "endact": "Where the stage goes after the last point: stay there, or go back to the first point.",
    "role": "What this channel's detector sees. Open aperture: all the light (absorption). Closed aperture: light through the small aperture (refraction). Reference: the input energy, divided out. Record only: saved, not plotted.",
    "measure": "How each trace becomes one number: peak-to-peak (as the old LabVIEW program), peak, mean, or area under the pulse.",
    "gate_from": "Start of the part of each trace that is measured, in µs from the trigger. Set the gate around the laser pulse.",
    "gate_to": "End of the part of each trace that is measured, in µs from the trigger.",
    "normk": "This many points at each end of a pass, far from the focus, are taken as transmittance 1.",
    "baseline": "Subtracts the mean of the samples before the trigger, which removes any DC offset. Used with Peak, Mean and Area.",
    "sample": "What the sample is, for the file header, e.g. ZnSe, 2 mm.",
    "solvent": "The solvent, for a solution. Leave empty for a film or crystal.",
    "wavelength_nm": "Laser wavelength in nm, for the file header.",
    "waist_um": "Beam radius at the focus in µm, needed later to fit the curve.",
    "focal_mm": "Focal length of the lens in mm, for the file header.",
    "linear_transmission": "Sample transmission at low intensity, 0 to 1, needed later to fit the curve.",
    "energy": "Pulse energy at the sample, for the file header.",
    "z0": "Stage position of the focus. The curve then gets a second axis, z = z₀ − position. Leave empty if you don't know it yet.",
    "notes": "Free text saved with the scan: alignment, filters, anything unusual. You can edit it during the scan.",
}

QSS = f"""
QWidget#zscanPage {{ background: {GROUND}; }}
QWidget {{ color: {TEXT}; font-size: 14px; }}
QFrame#header {{ background: white; border: none; border-bottom: 1px solid {BORDER}; }}
QFrame#card {{ background: white; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#divider {{ background: {BORDER}; max-height: 1px; min-height: 1px; border: none; }}
QLabel#title {{ font-size: 17px; font-weight: 600; }}
QLabel#cardTitle {{ font-size: 16px; font-weight: 600; }}
QLabel#muted, QLabel#help {{ color: {MUTED}; font-size: 13px; }}
QLabel#group {{ color: {MUTED}; font-size: 13px; font-weight: 600; }}
QLabel#error {{ color: {RED_DARK}; font-size: 13px; }}
QLabel#summary {{ background: #F8F9FB; border-radius: 6px; padding: 8px 10px; font-size: 13px; color: {SLATE}; }}
QLabel#big {{ font-size: 20px; font-weight: 600; }}
QLabel#bigPos {{ font-size: 18px; font-weight: 500; color: {SLATE}; }}
QLabel#pill, QLabel#chip {{ border-radius: 14px; padding: 4px 12px; font-size: 13px; font-weight: 600; }}
QLabel#pill[kind="ok"], QLabel#chip[kind="ok"] {{ background: #ECFDF3; color: {GREEN}; }}
QLabel#pill[kind="bad"], QLabel#chip[kind="bad"] {{ background: #FEF3F2; color: {RED_DARK}; }}
QLabel#pill[kind="idle"], QLabel#chip[kind="idle"] {{ background: #F2F4F7; color: {SLATE}; }}
QLabel#chip[kind="run"] {{ background: #EEF4FF; color: {BLUE}; }}
QLabel#chip[kind="warn"] {{ background: #FFFAEB; color: {AMBER}; }}
QLineEdit, QComboBox, QPlainTextEdit {{ background: white; border: 1px solid #D0D5DD; border-radius: 6px;
    padding: 0 8px; min-height: 38px; selection-background-color: {BLUE}; }}
QPlainTextEdit {{ padding: 6px 8px; }}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 2px solid {BLUE}; }}
QLineEdit[invalid="true"] {{ border: 2px solid #D92D20; }}
QLineEdit:disabled, QComboBox:disabled {{ background: #F8F9FB; color: {SLATE}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QPushButton {{ background: white; border: 1px solid #D0D5DD; border-radius: 8px; padding: 0 14px;
    min-height: 40px; font-weight: 500; color: {SLATE}; }}
QPushButton:hover {{ background: #F8F9FB; }}
QPushButton:disabled {{ color: #98A2B3; background: #F2F4F7; }}
QPushButton#primary {{ background: {BLUE}; color: white; border: none; font-weight: 600; min-height: 52px; font-size: 16px; }}
QPushButton#primary:hover {{ background: #1E40AF; }}
QPushButton#primary:disabled {{ background: #E9EDF2; color: #667085; }}
QPushButton#stop {{ background: {RED}; color: white; border: none; font-weight: 600; min-height: 52px; font-size: 15px; }}
QPushButton#stop:hover {{ background: #9B1515; }}
QPushButton#big {{ min-height: 52px; font-size: 15px; }}
QPushButton#link {{ border: none; background: transparent; color: {BLUE}; padding: 0 2px; min-height: 24px; font-size: 13px; }}
QPushButton#link:disabled {{ color: #98A2B3; background: transparent; }}
QPushButton#foldBar {{ border: 1px solid #D0D5DD; border-radius: 8px; background: #F8F9FB; min-height: 44px; padding: 0; }}
QPushButton#foldBar:hover {{ background: #F2F4F7; }}
QPushButton#foldBar:checked {{ background: #EEF4FF; border-color: #BFD2FA; }}
QPushButton#foldBar:focus {{ border: 2px solid {BLUE}; }}
QLabel#foldArrow {{ color: {SLATE}; font-size: 13px; }}
QLabel#foldTitle {{ font-weight: 600; color: {TEXT}; }}
QLabel#foldDetail {{ color: {MUTED}; font-size: 13px; }}
QLabel#foldAction {{ color: {BLUE}; font-size: 13px; font-weight: 500; }}
QPushButton#seg {{ border: 1px solid #D0D5DD; border-radius: 0; min-height: 34px; font-size: 13px; }}
QPushButton#seg:checked {{ background: #EEF4FF; color: {BLUE}; border-color: {BLUE}; }}
QToolButton#info {{ border: 1px solid #98A2B3; border-radius: 10px; min-width: 18px; max-width: 18px;
    min-height: 18px; max-height: 18px; font-size: 11px; font-weight: 600; font-style: italic;
    color: {MUTED}; background: white; }}
QToolButton#info:hover, QToolButton#info:focus {{ border-color: {BLUE}; color: {BLUE}; }}
QFrame#banner {{ background: #FFFAEB; border: none; border-bottom: 1px solid #FEDF89; }}
QFrame#banner[kind="bad"] {{ background: #FEF3F2; border-bottom: 1px solid #FECDCA; }}
QLabel#bannerTitle {{ font-size: 15px; font-weight: 600; color: #93370D; }}
QLabel#bannerText {{ color: #7A2E0E; }}
QLabel#note {{ background: #FFFAEB; border: 1px solid #FEDF89; border-radius: 8px; padding: 8px 12px; color: #7A2E0E; }}
QProgressBar {{ background: #E9EDF2; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar::chunk {{ background: {BLUE}; border-radius: 3px; }}
QTableWidget {{ border: 1px solid #EEF1F4; border-radius: 8px; gridline-color: #F2F4F7; background: white; }}
QHeaderView::section {{ background: #F8F9FB; border: none; border-bottom: 1px solid #EEF1F4; padding: 6px 8px;
    font-size: 12px; font-weight: 500; color: {MUTED}; }}
QScrollArea {{ border: none; background: transparent; }}
QToolTip {{ background: {TEXT}; color: white; border: none; padding: 8px 10px; font-size: 13px; }}
"""


def _pick(families: list[str]) -> str:
    have = set(QFontDatabase.families())
    return next((f for f in families if f in have), families[-1])


def _repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)


def label(text: str = "", name: str | None = None, wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


def set_kind(w: QWidget, text: str, kind: str) -> None:
    w.setText(text)
    if w.property("kind") != kind:
        w.setProperty("kind", kind)
        _repolish(w)


class Store:
    """PLN-6: remembered values. A QSettings in the program, a dict in the tests."""

    def __init__(self, backend=None):
        self.b = backend if backend is not None else QSettings("DPHY-NLO Lab", "zeescan-scan")

    def get(self, key: str, default=""):
        if isinstance(self.b, dict):
            return self.b.get(key, default)
        v = self.b.value(key, default)
        return default if v is None else v

    def set(self, key: str, value) -> None:
        if isinstance(self.b, dict):
            self.b[key] = value
        else:
            self.b.setValue(key, value)


class InfoButton(QToolButton):
    """Spec 6.5: a small round i; its text shows on hover and on keyboard focus."""

    def __init__(self, what: str, text: str):
        super().__init__()
        self.setObjectName("info")
        self.setText("i")
        self.setToolTip(text)
        self.setAccessibleName(f"About {what}")
        self.setAccessibleDescription(text)
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        QToolTip.showText(self.mapToGlobal(self.rect().bottomLeft()), self.toolTip(), self)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        QToolTip.hideText()


class FoldBar(QPushButton):
    """A show/hide toggle that reads as one: a bordered bar with an arrow, a title, a short
    detail and the word Show or Hide. Used for Points and More settings."""

    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("foldBar")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title = title
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 0, 14, 0)
        h.setSpacing(10)
        self.arrow = label("▸", "foldArrow")
        self.title_label = label(title, "foldTitle")
        self.detail = label("", "foldDetail")
        self.action = label("Show", "foldAction")
        for w in (self.arrow, self.title_label, self.detail, self.action):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        h.addWidget(self.arrow)
        h.addWidget(self.title_label)
        h.addWidget(self.detail)
        h.addStretch(1)
        h.addWidget(self.action)
        self.toggled.connect(self._sync)
        self._sync(False)

    def _sync(self, on: bool) -> None:
        self.arrow.setText("▾" if on else "▸")
        self.action.setText("Hide" if on else "Show")
        detail = f", {self.detail.text()}" if self.detail.text() else ""
        self.setAccessibleName(f"{self.title}{detail}. {'Shown' if on else 'Hidden'}")

    def set_detail(self, text: str) -> None:
        if self.detail.text() != text:
            self.detail.setText(text)
            self._sync(self.isChecked())


class NotesEdit(QPlainTextEdit):
    """Notes stay editable during a scan; `left` fires when the operator leaves the box."""

    left = Signal()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.left.emit()


class ZAxis(pg.AxisItem):
    """LIV-1: the second label row, z = z0 - position."""

    z0: float | None = None

    def tickStrings(self, values, scale, spacing):
        if self.z0 is None:
            return ["" for _ in values]
        out = []
        for v in values:
            z = self.z0 - v
            out.append("0" if abs(z) < 1e-9 else f"{z:+.3g}".replace("-", "−"))
        return out


class CurvePlot(pg.PlotWidget):
    """LIV-1 to LIV-3: normalised transmittance against the stage position, lens end on the left."""

    STYLE = {"ratio": (SLATE, "d"), "oa": (CH_COLORS[1], "o"), "ca": (CH_COLORS[2], "s")}

    def __init__(self, mono: str):
        self.zaxis = ZAxis("top")
        super().__init__(axisItems={"top": self.zaxis}, background="w")
        self.setMinimumHeight(460)
        self.setMenuEnabled(False)
        self.setMouseEnabled(x=False, y=False)
        self.hideButtons()
        pi = self.getPlotItem()
        pi.invertX(True)                                   # lens end (larger mm) on the left
        pi.showGrid(x=True, y=True, alpha=0.15)
        f = QFont(mono)
        f.setPixelSize(12)
        for ax in ("bottom", "left", "top"):
            a = pi.getAxis(ax)
            a.setTickFont(f)
            a.setTextPen(pg.mkPen(MUTED))
            a.setPen(pg.mkPen("#D0D5DD"))
        pi.setLabel("bottom", "← Lens end · stage position (mm) · Detector end →", color=SLATE)
        pi.setLabel("left", "Normalised transmittance", color=SLATE)
        pi.showAxis("top", False)
        self.one = pg.InfiniteLine(pos=1.0, angle=0, pen=pg.mkPen("#98A2B3", style=Qt.PenStyle.DashLine))
        self.cur = pg.InfiniteLine(angle=90, pen=pg.mkPen("#93B4F5", width=2))
        self.focus = pg.InfiniteLine(angle=90, pen=pg.mkPen("#667085", width=1.5, style=Qt.PenStyle.DashLine),
                                     label="z₀ {value:.3f} mm", labelOpts={"position": 0.95, "color": SLATE})
        self.empty = pg.TextItem("", color=MUTED, anchor=(0.5, 0.5))
        self.items_: list = []
        self.n_drawn = 0

    def sizeHint(self):
        """The chart asks for no more than its minimum height; the layout gives it what is left.
        So with Points open the chart shrinks to make room instead of pushing the table off."""
        from PySide6.QtCore import QSize
        return QSize(400, self.minimumHeight())

    def minimumSizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(300, self.minimumHeight())

    def draw(self, per_pass: list, view: str, plan, *, current: float | None, z0: float | None,
             clipped: list[set], planned: list[float]) -> None:
        """per_pass: one reduce.Curves per pass (pass 1 solid and filled, pass 2 dashed and hollow)."""
        pi = self.getPlotItem()
        for it in self.items_:
            pi.removeItem(it)
        self.items_ = []
        for it in (self.one, self.cur, self.focus, self.empty):
            if it.scene() is not None:
                pi.removeItem(it)
        color, symbol = self.STYLE[view]
        lo = hi = None
        if plan is not None:
            lo, hi = min(plan.start, plan.last), max(plan.start, plan.last)
            pad = max(plan.step, (hi - lo) * 0.02)
            pi.setXRange(lo - pad, hi + pad, padding=0)
        ys = []
        self.n_drawn = 0
        for i, cv in enumerate(per_pass):
            y, err = cv.get(view) if cv is not None else (None, None)
            if y is None or not len(y):
                continue
            x = cv.position
            good = np.isfinite(y)
            x, y, err = x[good], y[good], np.nan_to_num(err[good])
            ys += [y - err, y + err]
            reverse = i > 0
            pen = pg.mkPen(color, width=2 if view == "ratio" else 1.5,
                           style=Qt.PenStyle.DashLine if reverse else Qt.PenStyle.SolidLine)
            bars = pg.ErrorBarItem(x=x, y=y, height=2 * err, beam=0, pen=pg.mkPen(color, width=1))
            line = pg.PlotDataItem(x, y, pen=pen, symbol=symbol, symbolSize=8,
                                   symbolPen=pg.mkPen(color, width=2),
                                   symbolBrush=pg.mkBrush("w") if reverse else pg.mkBrush(color))
            for it in (bars, line):
                pi.addItem(it)
                self.items_.append(it)
            clip = [k for k, p in enumerate(x) if round(float(p), 4) in clipped[i]] if i < len(clipped) else []
            if clip and view != "oa":                     # LIV-3: clipped points have an amber outline
                ring = pg.ScatterPlotItem(x[clip], y[clip], size=15, symbol="o", brush=None,
                                          pen=pg.mkPen(AMBER, width=2))
                pi.addItem(ring)
                self.items_.append(ring)
            self.n_drawn += len(x)
        if planned:                                       # LIV-3: points not yet measured are ticks
            ticks = pg.VTickGroup(planned, yrange=[0, 0.025], pen=pg.mkPen("#98A2B3"))
            pi.addItem(ticks)
            self.items_.append(ticks)
        pi.addItem(self.one)
        if ys:
            ymin, ymax = float(np.min(np.concatenate(ys))), float(np.max(np.concatenate(ys)))
            span = max(ymax - ymin, 0.05)
            pi.setYRange(min(ymin, 1.0) - 0.15 * span, max(ymax, 1.0) + 0.15 * span, padding=0)
        else:
            pi.setYRange(0.75, 1.25, padding=0)
        if current is not None:
            self.cur.setValue(current)
            pi.addItem(self.cur)
        show_z = z0 is not None and lo is not None
        self.zaxis.z0 = z0 if show_z else None
        pi.showAxis("top", show_z)
        if show_z:
            pi.getAxis("top").setLabel("z = z₀ − position (mm)", color=SLATE)
            if lo <= z0 <= hi:
                self.focus.setValue(z0)
                pi.addItem(self.focus)

    def say(self, text: str) -> None:
        pi = self.getPlotItem()
        self.empty.setText(text)
        vb = pi.getViewBox().viewRange()
        self.empty.setPos(sum(vb[0]) / 2, sum(vb[1]) / 2)
        pi.addItem(self.empty)


class StartDialog(QDialog):
    """SEQ-1: what the scan will do. Cancel is the default."""

    def __init__(self, parent: QWidget, lines: list[str], folder: str, warning: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Start the Z-scan?")
        self.setModal(True)
        self.setMinimumWidth(560)
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 24, 28, 24)
        v.setSpacing(10)
        t = label("Start the Z-scan?")
        t.setStyleSheet("font-size: 20px; font-weight: 600;")
        v.addWidget(t)
        for ln in lines:
            v.addWidget(label("•  " + ln, wrap=True))
        v.addWidget(label(f"Saved to {folder}", "muted", wrap=True))
        if warning:
            v.addWidget(label(warning, "note", wrap=True))
        v.addWidget(label("Stop (Esc) acts at once, and you can resume from the same point.", "muted", wrap=True))
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel = QPushButton("Cancel")
        self.ok = QPushButton("Start scan")
        self.ok.setObjectName("primary")
        self.ok.setStyleSheet("min-height: 44px; font-size: 15px;")
        self.cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
        row.addWidget(self.cancel)
        row.addWidget(self.ok)
        v.addSpacing(10)
        v.addLayout(row)
        self.cancel.setDefault(True)
        self.cancel.setFocus()


class ZscanPage(QWidget):
    """One page of the lab window. `state_changed` tells the shell when to lock the other pages."""

    state_changed = Signal()
    FIELDS = ("start", "end", "step", "points", "traces", "settle", "speed", "wait", "takeup")
    SAMPLE = (("sample", "Sample", ""), ("solvent", "Solvent", ""), ("wavelength_nm", "Wavelength", "nm"),
              ("waist_um", "Beam waist", "µm"), ("focal_mm", "Focal length", "mm"),
              ("linear_transmission", "Linear transmission", ""), ("energy", "Energy", "µJ"))

    def __init__(self, port: str = "COM1", resource: str = DEFAULT_RESOURCE, rm=None, store=None,
                 clock=None, connect: bool = True):
        super().__init__()
        self.setObjectName("zscanPage")
        self.port, self.resource = port, resource
        self.store = Store(store)
        self.sans = _pick(["Inter", "Segoe UI", "Arial"])
        self.mono = _pick(["JetBrains Mono", "Cascadia Mono", "Consolas", "Courier New"])
        f = QFont(self.sans)
        f.setPixelSize(14)
        self.setFont(f)
        self.setStyleSheet(QSS)

        self.limits = DEFAULT_LIMITS
        self.position: float | None = None
        self.setup = None
        self.dev = {"stage": ("idle", "Not connected"), "scope": ("idle", "Not connected")}
        self.plan = None
        self.errors: dict[str, str] = {}
        self.scan = None
        self.snap = Snapshot()
        self.points: list[list[PointData]] = [[]]
        self.view = "ratio"
        self.failed = ""
        self._table_dirty = False
        self.scan_plan = None
        self.scan_cfg = None
        self.scan_roles: dict[int, str] = {}

        self.thread = QThread(self)
        self.worker = ZscanWorker(port, resource, rm, clock=clock)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.start)
        self.worker.device.connect(self.on_device)
        self.worker.idle.connect(self.on_idle)
        self.worker.progress.connect(self.on_progress)
        self.worker.point.connect(self.on_point)
        self.worker.ended.connect(self.on_ended)
        self.thread.start()

        self._build()
        self._restore()
        self._shortcuts()
        self._validate()
        self._refresh()
        if connect:
            self.acquire()

    # ---- devices (CON-1, NAV-4) ----------------------------------------------------------------
    def _call(self, method: str, *args, block: bool = False) -> None:
        from PySide6.QtCore import Q_ARG
        if self.thread is None:                         # after shutdown(): nothing left to call
            return
        kind = Qt.ConnectionType.BlockingQueuedConnection if block else Qt.ConnectionType.QueuedConnection
        QMetaObject.invokeMethod(self.worker, method, kind, *[Q_ARG(str, a) for a in args])

    def acquire(self, which: tuple[str, ...] = ("stage", "scope")) -> None:
        """The page is shown: it needs both devices."""
        for w in which:
            if self.dev[w][0] != "ok":
                self.dev[w] = ("idle", "Connecting…")
                self._call("open_device", w)
        self._refresh()

    def release(self, which: str) -> None:
        """Another page needs this device. Returns when the port is free."""
        if not self.active:
            self._call("close_device", which, block=True)

    def shutdown(self) -> None:
        """NAV-10: stop a scan that is still open, close both devices, end the thread."""
        if self.thread is None:
            return
        if self.scan is not None and self.active:
            self.scan.stop()
            self.scan.finish()
        QMetaObject.invokeMethod(self.worker, "close", Qt.ConnectionType.BlockingQueuedConnection)
        self.thread.quit()
        self.thread.wait(5000)
        self.thread = None
        for sig in (self.worker.device, self.worker.idle, self.worker.progress, self.worker.point,
                    self.worker.ended):                 # a signal still queued must not reach a closed page
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        self.snap = Snapshot()

    @property
    def active(self) -> bool:
        """NAV-6: from Start until Done or Finish the scan needs both devices."""
        return self.snap.state in ACTIVE

    # ---- layout -----------------------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._header())
        root.addWidget(self._banner())
        body = QHBoxLayout()
        body.setContentsMargins(24, 20, 24, 24)
        body.setSpacing(16)
        body.addWidget(self._settings_card(), 0)
        body.addWidget(self._scan_card(), 1)
        holder = QWidget()
        holder.setLayout(body)
        root.addWidget(holder, 1)

    def _header(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("header")
        bar.setFixedHeight(HEADER_H)
        h = QHBoxLayout(bar)
        h.setContentsMargins(24, 0, 24, 0)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addStretch(1)
        col.addWidget(label("Z-scan", "title"))
        col.addWidget(label(f"Stage {self.port} · Scope {self.resource.removesuffix('::INSTR')}", "muted"))
        col.addStretch(1)
        h.addLayout(col)
        h.addStretch(1)
        self.stage_pill = label("", "pill")
        self.scope_pill = label("", "pill")
        self.reconnect_btn = QPushButton("Reconnect")
        self.reconnect_btn.clicked.connect(lambda: self.acquire())
        for w in (self.stage_pill, self.scope_pill, self.reconnect_btn):
            h.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        return bar

    def _banner(self) -> QFrame:
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        h = QHBoxLayout(self.banner)
        h.setContentsMargins(24, 12, 24, 12)
        h.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.banner_title = label("", "bannerTitle", wrap=True)
        self.banner_text = label("", "bannerText", wrap=True)
        col.addWidget(self.banner_title)
        col.addWidget(self.banner_text)
        h.addLayout(col, 1)
        self.banner_btns: dict[str, QPushButton] = {}
        for key, text in (("retry", "Retry"), ("skip", "Skip this point"), ("check_again", "Check again"),
                          ("continue_new", "Continue with new settings"), ("reconnect", "Reconnect"),
                          ("resume", "Resume"), ("dismiss", "OK"), ("stop", "Stop scan")):
            b = QPushButton(text)
            b.clicked.connect(lambda _c=False, k=key: self._banner_action(k))
            self.banner_btns[key] = b
            h.addWidget(b)
        self.banner.setVisible(False)
        return self.banner

    def _row(self, key: str, text: str, widget: QWidget, unit: str = "", bold: bool = True) -> QWidget:
        """One input: label and info icon on the left, the input, and its warning under it."""
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        h = QHBoxLayout()
        h.setSpacing(6)
        lb = label(text)
        if bold:
            lb.setStyleSheet("font-weight: 500;")
        lb.setBuddy(widget)
        widget.setAccessibleName(text)
        left = QWidget()
        left.setFixedWidth(128)
        lh = QHBoxLayout(left)
        lh.setContentsMargins(0, 0, 0, 0)
        lh.setSpacing(6)
        lh.addWidget(lb)
        lh.addWidget(InfoButton(text, HELP[key if key in HELP else "role"]))
        lh.addStretch(1)
        h.addWidget(left)
        h.addWidget(widget, 1)
        if unit:
            u = label(unit, "muted")
            u.setFixedWidth(30)
            h.addWidget(u)
        v.addLayout(h)
        err = label("", "error", wrap=True)
        err.setVisible(False)
        v.addWidget(err)
        self.err_labels[key] = err
        return box

    def _number(self, key: str) -> QLineEdit:
        e = QLineEdit()
        e.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        e.setFont(QFont(self.mono))
        e.textEdited.connect(lambda _t, k=key: self._edited(k))
        self.edits[key] = e
        return e

    def _settings_card(self) -> QWidget:
        self.edits: dict[str, QLineEdit] = {}
        self.err_labels: dict[str, QLabel] = {}
        self.lockable: list[QWidget] = []
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(360)
        v = QVBoxLayout(card)
        v.setContentsMargins(20, 16, 20, 12)
        v.setSpacing(10)
        top = QHBoxLayout()
        top.addWidget(label("Scan settings", "cardTitle"))
        top.addStretch(1)
        self.lock_label = label("", "muted")
        top.addWidget(self.lock_label)
        v.addLayout(top)

        v.addWidget(self._row("start", "Start", self._number("start"), "mm"))
        v.addWidget(self._row("end", "End", self._number("end"), "mm"))
        use = QHBoxLayout()
        use.setContentsMargins(0, 0, 0, 0)
        use.setSpacing(2)
        self.stage_at = label("Stage position unknown", "muted")
        self.use_start = QPushButton("Start")
        self.use_end = QPushButton("End")
        for b, k in ((self.use_start, "start"), (self.use_end, "end")):
            b.setObjectName("link")
            b.setAccessibleName(f"Use the stage position for {b.text()}")
            b.clicked.connect(lambda _c=False, key=k: self._use_position(key))
        use.addWidget(self.stage_at)
        use.addWidget(self.use_start)
        use.addWidget(label("·", "muted"))
        use.addWidget(self.use_end)
        use.addStretch(1)
        v.addLayout(use)
        v.addWidget(self._row("step", "Step", self._number("step"), "mm"))
        v.addWidget(self._row("points", "Points", self._number("points"), " "))
        self.passes = QComboBox()
        for k in planmod.PASSES:
            self.passes.addItem(planmod.PASS_NAMES[k], k)
        self.passes.currentIndexChanged.connect(self._changed)
        v.addWidget(self._row("passes", "Passes", self.passes))
        v.addWidget(self._row("traces", "Traces per point", self._number("traces"), " "))
        self.name = QLineEdit()
        self.name.textEdited.connect(self._changed)
        v.addWidget(self._row("name", "Scan name", self.name))

        fl = QHBoxLayout()
        fl.setSpacing(6)
        self.save_label = label("Save data to")
        self.save_label.setStyleSheet("font-weight: 500;")
        fl.addWidget(self.save_label)
        fl.addWidget(InfoButton("Save data to", HELP["folder"]))
        fl.addStretch(1)
        v.addLayout(fl)
        fr = QHBoxLayout()
        fr.setSpacing(8)
        self.folder = QLineEdit()
        self.folder.setAccessibleName("Save data to")
        self.folder.setFont(QFont(self.mono))
        self.folder.textEdited.connect(self._changed)
        self.browse = QPushButton("Browse…")
        self.browse.clicked.connect(self._browse)
        fr.addWidget(self.folder, 1)
        fr.addWidget(self.browse)
        v.addLayout(fr)
        self.save_help = label("", "help", wrap=True)
        v.addWidget(self.save_help)
        self.summary = label("", "summary", wrap=True)
        v.addWidget(self.summary)

        div = QFrame()
        div.setObjectName("divider")
        v.addWidget(div)
        self.start_btn = QPushButton("▶  Start scan")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.on_start)
        v.addWidget(self.start_btn)
        run = QHBoxLayout()
        run.setSpacing(10)
        self.pause_btn = QPushButton("Pause")
        self.resume_btn = QPushButton("Resume")
        self.stop_btn = QPushButton("Stop   Esc")
        self.finish_btn = QPushButton("Finish scan")
        self.open_btn = QPushButton("Open scan folder")
        self.new_btn = QPushButton("New scan")
        self.pause_btn.setObjectName("big")
        self.finish_btn.setObjectName("big")
        self.new_btn.setObjectName("big")
        self.resume_btn.setObjectName("primary")
        self.open_btn.setObjectName("primary")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.setAccessibleName("Stop")
        self.pause_btn.clicked.connect(self.on_pause)
        self.resume_btn.clicked.connect(lambda: self.scan and self.scan.resume())
        self.stop_btn.clicked.connect(self.on_stop)
        self.finish_btn.clicked.connect(lambda: self.scan and self.scan.finish())
        self.open_btn.clicked.connect(self._open_folder)
        self.new_btn.clicked.connect(self.on_new)
        for b in (self.pause_btn, self.resume_btn, self.stop_btn, self.finish_btn, self.open_btn, self.new_btn):
            run.addWidget(b, 1)
        v.addLayout(run)
        self.ctl_note = label("", "help", wrap=True)
        v.addWidget(self.ctl_note)

        div2 = QFrame()
        div2.setObjectName("divider")
        v.addWidget(div2)
        self.more_btn = FoldBar("More settings")
        self.more_btn.toggled.connect(self._toggle_more)
        v.addWidget(self.more_btn)
        self.more = self._more_panel()
        self.more.setVisible(False)
        v.addWidget(self.more)
        v.addStretch(1)

        self.lockable += [self.passes, self.name, self.folder, self.browse, self.use_start, self.use_end]
        self.lockable += [self.edits[k] for k in self.FIELDS]
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(card)
        scroll.setFixedWidth(378)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.settings_card = card
        return scroll

    def _more_panel(self) -> QWidget:
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 8)
        v.setSpacing(10)
        v.addWidget(label("Motion", "group"))
        v.addWidget(self._row("settle", "Settle time", self._number("settle"), "s", bold=False))
        v.addWidget(self._row("speed", "Speed", self._number("speed"), "mm/s", bold=False))
        v.addWidget(self._row("wait", "Trigger wait", self._number("wait"), "s", bold=False))
        v.addWidget(self._row("takeup", "Take-up", self._number("takeup"), "mm", bold=False))
        self.endact = QComboBox()
        self.endact.addItem("Stay at the last point", "stay")
        self.endact.addItem("Go back to the start", "back")
        self.endact.currentIndexChanged.connect(self._changed)
        v.addWidget(self._row("endact", "When done", self.endact, bold=False))

        v.addWidget(label("Signal", "group"))
        self.role_boxes: dict[int, QComboBox] = {}
        for ch in (1, 2, 3, 4):
            cb = QComboBox()
            for k, name in ROLES.items():
                cb.addItem(name, k)
            cb.currentIndexChanged.connect(self._changed)
            self.role_boxes[ch] = cb
            row = self._row(f"role{ch}", f"CH{ch}", cb, bold=False)
            row.setVisible(ch <= 2)
            cb.row = row
            v.addWidget(row)
        self.measure = QComboBox()
        for k, name in MEASURES.items():
            self.measure.addItem(name, k)
        self.measure.currentIndexChanged.connect(self._changed)
        v.addWidget(self._row("measure", "Measure", self.measure, bold=False))
        self.gate_from = QLineEdit()
        self.gate_to = QLineEdit()
        for e in (self.gate_from, self.gate_to):
            e.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            e.setFont(QFont(self.mono))
            e.setPlaceholderText("whole record")
            e.textEdited.connect(self._changed)
        v.addWidget(self._row("gate_from", "Gate from", self.gate_from, "µs", bold=False))
        v.addWidget(self._row("gate_to", "Gate to", self.gate_to, "µs", bold=False))
        self.normk = QLineEdit()
        self.normk.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.normk.setFont(QFont(self.mono))
        self.normk.textEdited.connect(self._changed)
        v.addWidget(self._row("normk", "Normalise to", self.normk, "pts", bold=False))
        bl = QHBoxLayout()
        bl.setContentsMargins(134, 0, 0, 0)
        self.baseline = QCheckBox("Subtract the baseline")
        self.baseline.toggled.connect(self._changed)
        bl.addWidget(self.baseline)
        bl.addWidget(InfoButton("Subtract the baseline", HELP["baseline"]))
        bl.addStretch(1)
        v.addLayout(bl)

        v.addWidget(label("Sample details for the file header", "group"))
        self.sample_edits: dict[str, QLineEdit] = {}
        for key, text, unit in self.SAMPLE:
            e = QLineEdit()
            e.textEdited.connect(self._changed)
            self.sample_edits[key] = e
            v.addWidget(self._row(key, text, e, unit, bold=False))
        self.z0 = QLineEdit()
        self.z0.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.z0.setFont(QFont(self.mono))
        self.z0.textEdited.connect(self._changed)
        v.addWidget(self._row("z0", "Focus z₀", self.z0, "mm", bold=False))
        self.notes = NotesEdit()
        self.notes.setPlaceholderText("Alignment, filters, anything unusual")
        self.notes.setFixedHeight(76)
        self.notes.setTabChangesFocus(True)
        self.notes.left.connect(self._notes_left)
        v.addWidget(self._row("notes", "Notes", self.notes, bold=False))
        self.lockable += [self.endact, self.measure, self.gate_from, self.gate_to, self.normk, self.baseline,
                          self.z0, *self.role_boxes.values(), *self.sample_edits.values()]
        return box

    def _scan_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        v = QVBoxLayout(card)
        v.setContentsMargins(20, 16, 20, 14)
        v.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.chip = label("Ready", "chip")
        self.big = label("", "big", wrap=True)             # wraps on a narrow window instead of being cut
        self.big_pos = label("", "bigPos")
        self.big_pos.setFont(QFont(self.mono))
        self.traces_label = label("", "muted")
        top.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.big, 1)
        top.addWidget(self.big_pos, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.traces_label, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(top)
        self.sub = label("", "muted", wrap=True)
        v.addWidget(self.sub)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setAccessibleName("Scan progress")
        v.addWidget(self.bar)

        sw = QHBoxLayout()
        sw.setSpacing(0)
        sw.setContentsMargins(0, 8, 0, 0)
        self.view_group = QButtonGroup(self)
        self.view_btns: dict[str, QPushButton] = {}
        for key, text in (("ratio", "CA/OA"), ("oa", "Open aperture"), ("ca", "Closed aperture")):
            b = QPushButton(text)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setChecked(key == "ratio")
            b.clicked.connect(lambda _c=False, k=key: self._set_view(k))
            self.view_group.addButton(b)
            self.view_btns[key] = b
            sw.addWidget(b)
        sw.addStretch(1)
        self.legend = label("━━ Forward    ╌╌ Reverse", "muted")
        sw.addWidget(self.legend)
        v.addLayout(sw)
        self.caption = label("", "muted", wrap=True)       # on its own line, so the card can be narrow
        v.addWidget(self.caption)
        self.clip_note = label("", "note", wrap=True)
        self.clip_note.setVisible(False)
        v.addWidget(self.clip_note)
        self.plot = CurvePlot(self.mono)
        self.plot.setAccessibleName("Z-scan curve")
        v.addWidget(self.plot, 1)

        v.addSpacing(12)                                   # the toggle is its own bar, clear of the chart
        self.pts_btn = FoldBar("Points")
        self.pts_btn.toggled.connect(self._toggle_points)
        v.addWidget(self.pts_btn)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Pass", "#", "Position mm", "OA", "CA", "CA/OA", "Note"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setFont(QFont(self.mono))
        self.table.setFixedHeight(240)
        self.table.setVisible(False)
        v.addWidget(self.table)
        scroll = QScrollArea()                             # on a short screen the card scrolls; nothing overlaps
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(card)
        return scroll

    def _shortcuts(self) -> None:
        """KEY-1."""
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.on_stop)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.on_start)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self.on_start)

    # ---- remembered values (PLN-6) ---------------------------------------------------------------------
    def _restore(self) -> None:
        g = self.store.get
        for k in self.FIELDS:
            self.edits[k].setText(str(g(f"plan/{k}", planmod.DEFAULTS[k])))
        self.passes.setCurrentIndex(max(0, self.passes.findData(g("plan/passes", "fr"))))
        self.endact.setCurrentIndex(max(0, self.endact.findData(g("plan/end_action", "stay"))))
        self.name.setText(str(g("scan/name", "scan")))
        self.folder.setText(str(g("scan/folder", str(default_root()))))
        for ch, cb in self.role_boxes.items():
            cb.setCurrentIndex(max(0, cb.findData(g(f"roles/CH{ch}", DEFAULT_ROLES[ch]))))
        self.measure.setCurrentIndex(max(0, self.measure.findData(g("signal/measure", "pp"))))
        self.gate_from.setText(str(g("signal/gate_from", "")))
        self.gate_to.setText(str(g("signal/gate_to", "")))
        self.normk.setText(str(g("signal/norm_k", "3")))
        self.baseline.setChecked(str(g("signal/baseline", "true")).lower() != "false")
        for k, e in self.sample_edits.items():
            e.setText(str(g(f"sample/{k}", "")))
        self.z0.setText(str(g("sample/z0", "")))
        self.pts_btn.setChecked(str(g("ui/points_open", "false")).lower() == "true")
        self._link("step")

    def _save(self) -> None:
        s = self.store.set
        for k in self.FIELDS:
            s(f"plan/{k}", self.edits[k].text())
        s("plan/passes", self.passes.currentData())
        s("plan/end_action", self.endact.currentData())
        s("scan/name", self.name.text())
        s("scan/folder", self.folder.text())
        for ch, cb in self.role_boxes.items():
            s(f"roles/CH{ch}", cb.currentData())
        s("signal/measure", self.measure.currentData())
        s("signal/gate_from", self.gate_from.text())
        s("signal/gate_to", self.gate_to.text())
        s("signal/norm_k", self.normk.text())
        s("signal/baseline", "true" if self.baseline.isChecked() else "false")
        for k, e in self.sample_edits.items():
            s(f"sample/{k}", e.text())
        s("sample/z0", self.z0.text())

    # ---- the plan (PLN-1 to PLN-4) -----------------------------------------------------------------------
    def _edited(self, key: str) -> None:
        self._link(key)
        self._changed()

    def _link(self, key: str) -> None:
        """PLN-2: step and points are linked."""
        try:
            start = planmod.parse("start", self.edits["start"].text())
            end = planmod.parse("end", self.edits["end"].text())
            dist = abs(end - start)
            if dist >= planmod.MIN_STEP:
                if key == "points":
                    n = planmod.parse("points", self.edits["points"].text())
                    if n == int(n) and n >= 2:
                        self.edits["step"].setText(f"{planmod.step_for(dist, int(n)):.4f}".rstrip("0").rstrip("."))
                elif key in ("step", "start", "end"):
                    step = planmod.parse("step", self.edits["step"].text())
                    if planmod.MIN_STEP <= step <= dist:
                        self.edits["points"].setText(str(planmod.points_for(dist, step)))
        except Exception:  # noqa: BLE001  (not a number yet: the warning under the field says so)
            pass

    def _changed(self, *_a) -> None:
        self._validate()
        self._refresh()

    def _use_position(self, key: str) -> None:
        if self.position is not None:
            self.edits[key].setText(f"{self.position:.3f}")
            self._edited(key)

    def signal_config(self) -> tuple[SignalConfig | None, dict[str, str]]:
        """Z-11 to Z-14, Z-17."""
        err: dict[str, str] = {}
        gate = None
        a, b = self.gate_from.text().strip(), self.gate_to.text().strip()
        if a or b:
            try:
                lo = parse_value(a if any(c.isalpha() or c == "µ" for c in a) else a + "u", "s")
                hi = parse_value(b if any(c.isalpha() or c == "µ" for c in b) else b + "u", "s")
                if lo >= hi:
                    err["gate_to"] = "Gate not accepted: From must be below To."
                gate = (lo, hi)
            except SettingError:
                err["gate_from"] = "Gate not accepted: enter both ends as numbers in µs, such as 0 and 4."
        k = 3
        try:
            kv = planmod.parse("normk", self.normk.text())
            n = self.plan.n if self.plan else 51
            if kv != int(kv) or not 1 <= kv <= max(1, n // 4):
                raise ValueError
            k = int(kv)
        except Exception:  # noqa: BLE001
            n = self.plan.n if self.plan else 51
            err["normk"] = f"Normalise to not accepted: use 1 to {max(1, n // 4)} points."
        if err:
            return None, err
        return SignalConfig(self.measure.currentData(), gate, self.baseline.isChecked(), k), {}

    def roles(self) -> dict[int, str]:
        return {ch: cb.currentData() for ch, cb in self.role_boxes.items()}

    def _validate(self) -> None:
        values = {k: self.edits[k].text() for k in self.FIELDS}
        rt = self.setup.record_time if self.setup is not None else 0.0
        self.plan, err = planmod.check(values, self.limits, record_time=rt, passes=self.passes.currentData(),
                                       end_action=self.endact.currentData())
        name_err = planmod.check_name(self.name.text())
        if name_err:
            err["name"] = name_err
        _cfg, sig_err = self.signal_config()
        err.update(sig_err)
        on = self.setup.on if self.setup is not None else (1, 2)
        role_err = planmod.check_roles({ch: r for ch, r in self.roles().items() if ch in on})
        if role_err:
            err["role2"] = role_err
        self.errors = err
        for key, lb in self.err_labels.items():
            msg = err.get(key, "")
            lb.setText(msg)
            lb.setVisible(bool(msg))
            e = self.edits.get(key)
            if e is not None and e.property("invalid") != bool(msg):
                e.setProperty("invalid", bool(msg))
                _repolish(e)

    # ---- from the worker ---------------------------------------------------------------------------------
    def on_device(self, which: str, what: str, detail: str) -> None:
        self.dev[which] = {"connected": ("ok", "Connected"), "failed": ("bad", detail),
                           "closed": ("idle", "Not connected")}[what]
        if what != "connected" and which == "stage":
            self.position = None
        if what != "connected" and which == "scope":
            self.setup = None
        self._refresh()
        self.state_changed.emit()

    def on_idle(self, position, setup) -> None:
        if self.active:
            return
        self.position = position
        changed = (setup is None) != (self.setup is None) or \
            (setup is not None and self.setup is not None and (setup.on != self.setup.on or setup.tdiv != self.setup.tdiv
                                                               or setup.record_length != self.setup.record_length))
        self.setup = setup
        if changed:
            self._validate()
        self._refresh()

    def on_progress(self, snap: Snapshot) -> None:
        was = self.snap
        self.snap = snap
        if snap.position is not None:
            self.position = snap.position
        # the plot only changes with the state or the point; a trace or a position doesn't redraw it
        moved_on = (was.state, was.pass_i, was.point_i) != (snap.state, snap.pass_i, snap.point_i)
        self._refresh(draw=moved_on)
        if was.state != snap.state:
            self.state_changed.emit()

    def on_point(self, p: PointData) -> None:
        while len(self.points) < p.pass_no:
            self.points.append([])
        self.points[p.pass_no - 1].append(p)
        self._table_dirty = True
        self._refresh()

    def on_ended(self, state: str, message: str) -> None:
        self.snap = self.scan.snapshot() if self.scan is not None else Snapshot(state=state)
        if state == "failed":
            self.failed = message
            self.snap = Snapshot()
        self._refresh()
        self.state_changed.emit()

    # ---- actions -----------------------------------------------------------------------------------------
    def ready_to_start(self) -> str:
        """'' when Start can run, else why not."""
        if self.dev["stage"][0] != "ok":
            return "Connect the stage to start."
        if self.dev["scope"][0] != "ok":
            return "Connect the scope to start."
        if self.errors:
            names = [planmod.FIELD_NAMES.get(k, {"name": "Scan name", "normk": "Normalise to", "gate_from": "Gate",
                                                 "gate_to": "Gate", "role2": "Channel roles"}.get(k, k))
                     for k in self.errors]
            return f"Fix the plan before starting: {', '.join(dict.fromkeys(names))} {'are' if len(names) > 1 else 'is'} not valid."
        if self.setup is not None and not self.setup.on:
            return "Switch on at least one channel on the scope. This program only reads the scope's settings."
        return ""

    def start_lines(self) -> tuple[list[str], str]:
        """SEQ-1: the lines of the start confirmation, and the SCO-5 warning."""
        p, s = self.plan, self.setup
        roles = self.roles()
        chans = ", ".join(f"CH{c} ({ROLES[roles[c]].lower()})" for c in s.on)
        size = planmod.size_text(p.size_bytes(len(s.on), s.record_length))
        tr = s.trigger
        mode = {"AUTO": "Auto", "ALEVEL": "Auto level"}.get(tr.mode, "Normal")
        scope = (f"The scope keeps its settings: {eng(s.tdiv, 's')}/div, {s.record_length:,} points, {mode} "
                 f"trigger on {'CH' + tr.source if tr.source in '1234' else tr.source.title()} "
                 f"{'rising' if tr.slope == 'RISE' else 'falling' if tr.slope == 'FALL' else 'both edges'} "
                 f"at {eng(tr.level, 'V')}.")
        pos = self.position if self.position is not None else p.first
        targets, _sk = planmod.approach(pos, p.first, p.pass_dirs[0], p.takeup, self.limits)
        if abs(pos - p.first) < planmod.TOLERANCE_MM and len(targets) == 1:
            move = f"The stage is already at the first point, {planmod.mm(p.first)} mm."
        elif len(targets) > 1:
            move = (f"First the stage moves from {planmod.mm(pos)} mm to {planmod.mm(targets[0])} mm, then to "
                    f"the first point, {planmod.mm(p.first)} mm, so it arrives moving in the scan direction.")
        else:
            move = f"First the stage moves from {planmod.mm(pos)} mm to the first point, {planmod.mm(p.first)} mm."
        lines = [p.describe(), f"{p.traces} traces at each point of {chans}: {p.total_traces:,} traces, about {size}.",
                 scope, move]
        warn = ""
        if tr.mode in ("AUTO", "ALEVEL"):
            warn = "Trigger is Auto: traces can be taken without a laser pulse. Use Normal for pulsed measurements."
        return lines, warn

    def on_start(self) -> None:
        if self.active or self.snap.state in ("done", "finished"):
            return
        self._validate()
        self._refresh()
        if self.ready_to_start():
            return
        lines, warn = self.start_lines()
        folder = os.path.join(self.folder.text(), "…-" + planmod.folder_name(self.name.text()))
        if self.confirm_start(lines, folder, warn):
            self.begin_scan()

    def confirm_start(self, lines: list[str], folder: str, warn: str) -> bool:
        return StartDialog(self, lines, folder, warn).exec() == QDialog.DialogCode.Accepted

    def scan_settings(self) -> ScanSettings:
        cfg, _ = self.signal_config()
        sample = {k: e.text().strip() for k, e in self.sample_edits.items()}
        sample["z0_mm"] = self.z0.text().strip()
        on = self.setup.on if self.setup is not None else (1, 2)
        return ScanSettings(name=self.name.text().strip(), root=self.folder.text().strip(),
                            roles={ch: r for ch, r in self.roles().items() if ch in on},
                            signal=cfg, sample=sample, notes=self.notes.toPlainText())

    def begin_scan(self) -> None:
        self._validate()
        if self.active or self.ready_to_start():
            self._refresh()
            return
        self._save()
        self.failed = ""
        self.points = [[] for _ in range(self.plan.n_passes)]
        self.scan_plan = self.plan
        self.scan_cfg = self.signal_config()[0]
        self.scan_roles = self.roles()
        self.scan = self.worker.prepare(self.plan, self.scan_settings())
        if self.scan is None:
            return
        self.snap = Snapshot(state="starting", traces_total=self.plan.total_traces)
        self._table_dirty = True
        self._refresh()
        self.state_changed.emit()
        QMetaObject.invokeMethod(self.worker, "run_scan", Qt.ConnectionType.QueuedConnection)

    def on_stop(self) -> None:
        """STP-1: never needs a confirmation."""
        if self.scan is not None and self.snap.state in ("starting", "approach", "scanning", "paused", "fault"):
            self.scan.stop()

    def on_pause(self) -> None:
        if self.scan is not None:
            self.scan.pause(not self.snap.pausing)

    def on_new(self) -> None:
        self.snap = Snapshot()
        self.scan = None
        self.points = [[]]
        self._table_dirty = True
        self._validate()
        self._refresh()
        self.state_changed.emit()

    def _banner_action(self, key: str) -> None:
        if key == "dismiss":
            self.failed = ""
            self._refresh()
        elif key == "stop":
            self.on_stop()
        elif self.scan is not None:
            getattr(self.scan, key)()

    def _notes_left(self) -> None:
        if self.scan is not None and self.active and self.notes.toPlainText() != self.scan.settings.notes:
            self.scan.set_notes(self.notes.toPlainText())           # SEQ-8

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Save data to", self.folder.text())
        if d:
            self.folder.setText(os.path.normpath(d))
            self._changed()

    def _open_folder(self) -> None:
        if self.snap.folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.snap.folder))

    def _toggle_more(self, on: bool) -> None:
        self.more.setVisible(on)

    def _toggle_points(self, on: bool) -> None:
        self.table.setVisible(on)
        self.plot.setMinimumHeight(300 if on else 460)     # the chart gives the table room, never overlaps it
        self.store.set("ui/points_open", "true" if on else "false")
        self._refresh()

    def _set_view(self, key: str) -> None:
        self.view = key
        self._refresh()

    # ---- showing the state ----------------------------------------------------------------------------------
    def status_text(self) -> str:
        """NAV-3: the Z-scan row's status in words."""
        s, p = self.snap, self.scan_plan if self.scan is not None else self.plan
        st = s.state
        if st in ("idle", "failed"):
            return "Ready" if not self.errors else "Plan not valid"
        if st in ("starting", "approach"):
            return "Moving to start"
        n = p.n
        if st == "scanning":
            pre = "Pausing after" if s.pausing else "Scanning,"
            return f"{pre} {'pass ' + str(s.pass_i + 1) + ', ' if p.n_passes > 1 else ''}{s.point_i + 1} of {n}"
        if st in ("paused", "fault"):
            return f"Paused at point {s.point_i + 1}"
        if st == "stopped":
            return f"Stopped at point {s.point_i + 1}"
        return f"Done, {sum(len(x) for x in self.points)} points"

    def _refresh(self, draw: bool = True) -> None:
        s, st = self.snap, self.snap.state
        idle = st in ("idle", "failed")
        plan = self.plan if idle else self.scan_plan
        locked = not idle

        # header
        for which, pill in (("stage", self.stage_pill), ("scope", self.scope_pill)):
            kind, text = self.dev[which]
            short = text if kind != "bad" else "Not connected"
            set_kind(pill, f"{'Stage' if which == 'stage' else 'Scope'} · {short}", kind)
            pill.setToolTip(text if kind == "bad" else "")
        need = [w for w in ("stage", "scope") if self.dev[w][0] != "ok"]
        self.reconnect_btn.setVisible(bool(need) and idle)

        # banner (FLT-1 to FLT-5, W-13, a scan that couldn't start)
        show = {k: False for k in self.banner_btns}
        title = text = ""
        kind = "warn"
        if st == "fault":
            msg = s.message
            title, _, text = msg.partition(". ")
            title += "."
            fk = s.fault
            show["stop"] = True
            if fk == "notrigger":
                show["retry"] = show["skip"] = True
            elif fk == "changed":
                show["check_again"] = show["continue_new"] = True
            elif fk == "notatpoint":
                show["retry"] = True
                self.banner_btns["retry"].setText("Retry the move")
            elif fk == "device":
                show["reconnect"] = True
            elif fk == "disk":
                show["resume"] = True
            if fk == "notrigger":
                self.banner_btns["retry"].setText("Retry")
        elif self.failed:
            title, text, kind = "The scan didn't start.", self.failed, "bad"
            show["dismiss"] = True
        elif idle and need:
            which = need[0]
            title = f"The {'stage' if which == 'stage' else 'scope'} isn't connected."
            text, kind = self.dev[which][1], "bad" if self.dev[which][0] == "bad" else "warn"
            if self.dev[which][0] != "bad":
                title = ""
        self.banner.setVisible(bool(title))
        if title:
            self.banner_title.setText(title)
            self.banner_text.setText(text)
            if self.banner.property("kind") != kind:
                self.banner.setProperty("kind", kind)
                _repolish(self.banner)
            for k, b in self.banner_btns.items():
                b.setVisible(show[k])

        # settings column
        for w in self.lockable:
            w.setEnabled(not locked)
        self.lock_label.setText("" if idle else "Finished" if st in ("done", "finished") else "Locked during the scan")
        self.use_start.setEnabled(idle and self.position is not None)
        self.use_end.setEnabled(idle and self.position is not None)
        self.stage_at.setText(f"Stage at {self.position:.3f} mm · use for" if self.position is not None
                              else "Stage position unknown · use for")
        on = self.setup.on if self.setup is not None else (1, 2)
        for ch, cb in self.role_boxes.items():
            cb.row.setVisible(ch in on or ch <= 2)
        n_ch, rlen = (len(on) or 1, self.setup.record_length) if self.setup is not None else (2, 10000)
        self.summary.setVisible(plan is not None)
        if plan is not None:
            self.summary.setText(plan.summary(n_ch, rlen))
        if idle:
            self.save_label.setText("Save data to")
            need_b = plan.size_bytes(n_ch, rlen) if plan is not None else 0
            try:
                free = f"{free_bytes(Path(self.folder.text() or '.')) / 1e9:.0f} GB free"
            except OSError:
                free = "folder not found"
            self.save_help.setText("Each scan gets its own folder inside it · " + free +
                                   (f" · this scan needs about {planmod.size_text(need_b)}" if plan else ""))
        else:
            self.save_label.setText("Saved to" if st in ("done", "finished") else "Saving to")
            self.save_help.setText(s.folder or "…")

        why = self.ready_to_start() if idle else ""
        self.start_btn.setVisible(idle)
        self.start_btn.setEnabled(idle and not why)
        running = st in ("starting", "approach", "scanning")
        self.pause_btn.setVisible(st in ("approach", "scanning"))
        self.pause_btn.setText("Cancel pause" if s.pausing else "Pause")
        self.resume_btn.setVisible(st == "stopped" or (st == "paused"))
        self.stop_btn.setVisible(running or st in ("paused", "fault"))
        self.finish_btn.setVisible(st == "stopped")
        self.open_btn.setVisible(st in ("done", "finished"))
        self.new_btn.setVisible(st in ("done", "finished"))
        note = why or ("Stage and scope connected. The scope keeps the settings made on the Oscilloscope page."
                       if idle else "")
        if st == "fault":
            note = "Paused: choose what to do in the message at the top."
        elif st in ("starting", "approach"):
            note = "The stage moves to the start in the scan direction first."
        elif st == "stopped":
            note = f"Nothing is lost. Finish scan closes the files with the {sum(len(x) for x in self.points)} points measured."
        elif st in ("done", "finished") and s.auto_trigger is not None:
            note = "points.csv, every trace and the curve files are in the folder above."
        self.ctl_note.setText(note)
        self.ctl_note.setStyleSheet(f"color: {RED_DARK};" if idle and why and self.errors else "")

        # status line (LIV-6): no time anywhere
        n = plan.n if plan is not None else 0
        np_ = plan.n_passes if plan is not None else 1
        pre = f"Pass {s.pass_i + 1} of {np_} · " if np_ > 1 else ""
        pos_txt = f"{self.position:.3f} mm" if self.position is not None else ""
        chip, kind, big, sub = "Ready", "ok", "Ready to scan", ""
        done_pts = sum(len(x) for x in self.points)
        if idle:
            if need:
                chip, kind, big = "Not connected", "idle", "Waiting for the " + " and the ".join(need)
            elif self.errors or plan is None:
                chip, kind, big = "Plan not valid", "bad", "Not ready to scan"
                sub = "Fix the plan to start: the fields in red say what is allowed."
            else:
                sub = (f"{'2 passes × ' if np_ > 1 else ''}{n} points · {planmod.mm(plan.first)} → "
                       f"{planmod.mm(plan.pass_points[0][-1])} mm{' and back' if np_ > 1 else ''}")
                if self.setup is not None and self.setup.trigger.mode in ("AUTO", "ALEVEL"):       # SCO-5
                    sub += " · Trigger is Auto: traces can be taken without a laser pulse. Use Normal for pulsed measurements."
        elif st in ("starting", "approach"):
            chip, kind, big = "Moving to start", "run", "Moving to the start"
            sub = f"Point 1 of {n} is at {planmod.mm(plan.first)} mm"
        elif st == "scanning":
            chip, kind = ("Pausing after this point", "warn") if s.pausing else ("Scanning", "run")
            big = f"{pre}Point {s.point_i + 1} of {n}"
            roles = self.scan_roles
            who = " and ".join(f"CH{c} {ROLES[roles.get(c, 'rec')].lower()}" for c in on[:2])
            sub = f"Trace {min(s.trace_i + 1, plan.traces)} of {plan.traces} · {who}"
        elif st == "paused":
            chip, kind = "Paused", "warn"
            big = f"Paused before point {s.point_i + 1} of {n}" + (f", pass {s.pass_i + 1}" if np_ > 1 else "")
            sub = "Resume carries on with this point. The scope's own keys work while the scan is paused."
        elif st == "fault":
            chip, kind, big = "Paused", "warn", f"{pre}Point {s.point_i + 1} of {n}"
            sub = {"notrigger": f"No trigger · {s.trace_i} of {plan.traces} traces of this point saved",
                   "changed": "The scope settings changed before the first trace of this point",
                   "notatpoint": "The stage did not reach the point",
                   "device": "A device isn't responding", "disk": "The disk is almost full"}.get(s.fault, "")
        elif st == "stopped":
            chip, kind, big = "Stopped", "idle", f"{pre}Stopped at point {s.point_i + 1} of {n}"
            sub = f"Resume measures point {s.point_i + 1} again from its first trace; its traces so far stay on disk, marked not kept"
        else:
            chip, kind = "Done", "ok"
            total = np_ * n
            big = (f"Both passes measured, 2 × {n} points" if np_ > 1 else f"All {n} points measured") \
                if done_pts >= total else f"Finished after {done_pts} of {total} points"
            sub = f"{s.traces_done:,} traces saved"
        set_kind(self.chip, chip, kind)
        self.big.setText(big)
        self.big_pos.setText(pos_txt if not idle or self.position is not None else "")
        total = s.traces_total or (plan.total_traces if plan is not None else 0)
        self.traces_label.setText(f"Traces  {s.traces_done:,} / {total:,}" if total else "")
        self.sub.setText(sub)
        self.bar.setValue(int(1000 * s.traces_done / total) if total and not idle else 0)

        if draw:
            self._draw(plan, idle)

    def _draw(self, plan, idle: bool) -> None:
        s = self.snap
        cfg = self.scan_cfg if not idle else self.signal_config()[0]
        k = cfg.norm_k if cfg is not None else 3
        roles = self.scan_roles if not idle else self.roles()
        final = s.state in ("done", "finished")
        per_pass = [curves(pts, roles, k, final=final) for pts in self.points]
        np_ = plan.n_passes if plan is not None else 1
        self.legend.setVisible(np_ > 1)
        self.caption.setText({"ratio": "CA/OA = CH2/CH1", "oa": "Open aperture = CH1",
                              "ca": "Closed aperture = CH2"}[self.view] + f" · normalised to the first {k} points")
        z0 = None
        try:
            z0 = planmod.parse("z0", self.z0.text()) if self.z0.text().strip() else None
        except Exception:  # noqa: BLE001
            z0 = None
        current = None
        planned: list[float] = []
        if plan is not None:
            if self.active and s.point_i < plan.n:
                current = plan.pass_points[s.pass_i][s.point_i]
            if idle:
                planned = list(plan.points)
            elif self.active:
                planned = list(plan.pass_points[s.pass_i][s.point_i:])
        clipped = [{round(p.position, 4) for p in pts if p.any_clipped} for pts in self.points]
        self.plot.draw(per_pass, self.view, plan, current=current, z0=z0, clipped=clipped, planned=planned)
        if self.plot.n_drawn == 0:
            self.plot.say("Fix the plan to see the points." if plan is None else
                          f"The curve fills in as points are measured.\nThe ticks along the bottom are the {plan.n} planned points.")

        # FLT-6 / N-1
        clip_pts = [p for pts in self.points for p in pts if p.any_clipped]
        self.clip_note.setVisible(bool(clip_pts))
        if clip_pts:
            chans = sorted({c for p in clip_pts for c, kk in p.clipped.items() if kk})
            traces = sum(sum(p.clipped.values()) for p in clip_pts)
            lo, hi = min(p.position for p in clip_pts), max(p.position for p in clip_pts)
            self.clip_note.setText(
                f"{' and '.join(f'CH{c}' for c in chans)} clipped in {traces} traces at {len(clip_pts)} points "
                f"({planmod.mm(hi)} to {planmod.mm(lo)} mm). They are saved and flagged; the scan goes on. Raising "
                "the V/div on the scope pauses the scan and measures the point again.")

        done = sum(len(x) for x in self.points)
        total = plan.total_points if plan is not None else 0
        self.pts_btn.set_detail(f"{done} of {total} measured")
        if self.table.isVisible() and self._table_dirty:
            self._fill_table(per_pass)

    def _fill_table(self, per_pass) -> None:
        """LIV-5: newest first."""
        self._table_dirty = False
        rows = []
        for i, pts in enumerate(self.points):
            cv = per_pass[i]
            kept = [p for p in pts if p.status != "skipped"]
            ratio = {id(p): cv.ratio[j] for j, p in enumerate(kept)} if cv.ratio is not None else {}
            oa_ch = next((c for c, r in (self.scan_roles if self.scan else self.roles()).items() if r == "oa"), None)
            ca_ch = next((c for c, r in (self.scan_roles if self.scan else self.roles()).items() if r == "ca"), None)
            for p in pts:
                flags = [f for f, on in (("Clipped", p.any_clipped), ("Skipped", p.status == "skipped"),
                                         ("Moved", p.status == "moved"), ("Redone", p.status == "redone")) if on]
                rows.append(("←" if p.direction == "reverse" else "→", str(p.point), f"{p.position:.3f}",
                             f"{p.mean(oa_ch):.3f}" if oa_ch in p.signals and p.signals[oa_ch] else "—",
                             f"{p.mean(ca_ch):.3f}" if ca_ch in p.signals and p.signals[ca_ch] else "—",
                             f"{ratio[id(p)]:.3f}" if id(p) in ratio and np.isfinite(ratio[id(p)]) else "—",
                             " · ".join(flags)))
        rows.reverse()
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                it = QTableWidgetItem(text)
                if c == 6 and text:
                    it.setForeground(QColor(AMBER))
                self.table.setItem(r, c, it)
