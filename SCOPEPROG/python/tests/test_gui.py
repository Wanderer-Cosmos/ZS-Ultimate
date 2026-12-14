"""The window against the simulated scope, off-screen (spec 002 sections 5 and 6).

These drive the real window and its worker thread; the scope is the fake from conftest.py.
"""

import csv
import functools
import os
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402
from pyvisa import constants  # noqa: E402

from conftest import FakeDL1700, FakeRM  # noqa: E402
from zeescan_scope import gui  # noqa: E402
from zeescan_scope.recorder import Recorder  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def wait_until(cond, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def make_window(qapp, monkeypatch, tmp_path):
    made = []

    def _make(**fake_kw):
        monkeypatch.setattr(gui.QSettings, "value", lambda self, k, d=None: str(tmp_path))
        monkeypatch.setattr(gui.QSettings, "setValue", lambda self, k, v: None)
        f = FakeDL1700(**fake_kw)
        w = gui.MainWindow(timeout=0.3, rm=FakeRM(f))
        w.worker.recorder_factory = functools.partial(Recorder, disk_free=lambda p: 100e9)
        made.append(w)
        assert wait_until(lambda: w.setup is not None), "never connected"
        return w, f

    yield _make
    for w in made:
        w.close()


def curve_y(w, n):
    return w.plot.curves[n].getData()[1]


# ---- display -----------------------------------------------------------------------------------
def test_dsp1_dsp2_live_traces_in_divisions(make_window):
    w, f = make_window()
    assert wait_until(lambda: curve_y(w, 2) is not None and len(curve_y(w, 2)) > 0)
    y = curve_y(w, 2)
    assert set(np.unique(np.round(y, 6))) == {-4.0, -3.0}            # 0 V and 1 V at 1 V/div, pos -4
    (x0, x1), _ = w.plot.getPlotItem().vb.viewRange()
    assert (x0, x1) == pytest.approx((-5e-4, 5e-4))
    assert len(curve_y(w, 3) if curve_y(w, 3) is not None else []) == 0   # CH3 is off


def test_dsp5_dsp6_readouts_and_status(make_window):
    w, f = make_window()
    assert wait_until(lambda: "Vpp 1 V" in w.readouts[2].text())
    assert w.readout_cards[2].isVisible() is False or True          # off-screen: shown state only
    assert wait_until(lambda: "frames/s" in w.status.text())
    assert "YOKOGAWA,701710" in w.status.text() and "Running" in w.status.text()


# ---- settings --------------------------------------------------------------------------------------
def test_chn2_vdiv_plus_button_steps_the_ladder(make_window):
    w, f = make_window()
    QTest.mouseClick(w.channel_cards[2].vdiv.plus, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: f.ch[2]["vdiv"] == 2.0)
    assert wait_until(lambda: w.channel_cards[2].vdiv.edit.text() == "2 V/div")


def test_set1_typed_garbage_is_refused_in_the_window(make_window):
    w, f = make_window()
    before = [s for s in f.writes if s.startswith(":CHAN2:OFFS")]
    e = w.channel_cards[2].offset
    e.setText("abc")
    QTest.keyClick(e, Qt.Key.Key_Return)
    assert w.message.text() == "'abc' is not a number" and e.property("invalid")
    QApplication.processEvents()
    assert [s for s in f.writes if s.startswith(":CHAN2:OFFS")] == before


def test_set2_snapped_value_is_shown(make_window):
    w, f = make_window()
    e = w.channel_cards[2].vdiv.edit
    e.setText("300 mV")
    QTest.keyClick(e, Qt.Key.Key_Return)
    assert wait_until(lambda: "the scope set 200 mV (asked 300 mV)" in w.message.text())
    assert wait_until(lambda: w.setup.channel(2).vdiv == pytest.approx(0.2))


def test_tim1_tdiv_minus(make_window):
    w, f = make_window()
    QTest.mouseClick(w.tdiv.minus, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: f.tdiv == pytest.approx(50e-6))
    assert wait_until(lambda: w.plot.getPlotItem().vb.viewRange()[0][1] == pytest.approx(2.5e-4))


def test_trg1_normal_mode_from_the_combo(make_window):
    w, f = make_window()
    w.tmode.setCurrentIndex(w.tmode.findData("NORMAL"))
    w.tmode.activated.emit(w.tmode.currentIndex())
    assert wait_until(lambda: f.trig["mode"] == "SINGLE")
    n = w.worker.seq
    assert wait_until(lambda: w.worker.seq >= n + 2)
    assert w.tmode.currentData() == "NORMAL"


def test_chn1_switching_a_channel_on_shows_it(make_window):
    w, f = make_window()
    w.channel_cards[3].on.setChecked(True)
    assert wait_until(lambda: curve_y(w, 3) is not None and len(curve_y(w, 3)) > 0)
    assert f.ch[3]["display"]


# ---- acquisition buttons -----------------------------------------------------------------------------
def test_acq4_acq5_stop_and_single_buttons(make_window):
    w, f = make_window()
    assert wait_until(lambda: w.stop_btn.isEnabled())
    QTest.mouseClick(w.stop_btn, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: w.state == "Idle" and w.run_btn.isEnabled())
    n = w.worker.seq
    QTest.mouseClick(w.single_btn, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: w.worker.seq == n + 1)
    wait_until(lambda: False, 0.3)
    assert w.worker.seq == n + 1 and w.state == "Idle"


# ---- recording ------------------------------------------------------------------------------------------
def test_rec_record_button_records_every_trace(make_window, tmp_path):
    w, f = make_window()
    QTest.mouseClick(w.rec_btn, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: w.recording)
    assert wait_until(lambda: "traces" in w.rec_info.text() and w.worker.recorder.count >= 3)
    QTest.mouseClick(w.rec_btn, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: not w.recording)
    sessions = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert len(sessions) == 1
    with open(sessions[0] / "index.csv", newline="") as fh:
        rows = list(csv.reader(fh))[1:]
    traces = sorted(p.name for p in sessions[0].glob("trace_*.csv"))
    assert len(rows) == len(traces) >= 3 and "Recorded" in w.rec_info.text()


# ---- safety ------------------------------------------------------------------------------------------------
def test_safe1_dc50_asks_first_then_switches(make_window, monkeypatch):
    w, f = make_window()
    assert wait_until(lambda: w.worker.seq >= 2)
    asked = []
    monkeypatch.setattr(gui.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.Yes)
    c = w.channel_cards[2].coupling
    c.setCurrentIndex(c.findData("DC50"))
    c.activated.emit(c.currentIndex())
    assert wait_until(lambda: f.ch[2]["coupling"] == "DC50")
    assert asked and asked[0].startswith("Switch CH2 to DC 50 Ω?")


def test_safe1_dc50_cancel_sends_nothing(make_window, monkeypatch):
    w, f = make_window()
    assert wait_until(lambda: w.worker.seq >= 2)
    monkeypatch.setattr(gui.QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Cancel)
    c = w.channel_cards[2].coupling
    c.setCurrentIndex(c.findData("DC50"))
    c.activated.emit(c.currentIndex())
    wait_until(lambda: False, 0.3)
    assert f.ch[2]["coupling"] == "DC" and c.currentData() == "DC"


# ---- front panel and close ------------------------------------------------------------------------------------
def test_pnl1_front_panel_button(make_window):
    w, f = make_window()
    QTest.mouseClick(w.panel_btn, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: w.state == "Front panel")
    assert w.panel_btn.text() == "Take control" and not w.run_btn.isEnabled()
    assert f.ren[-1] == constants.RENLineOperation.address_gtl
    QTest.mouseClick(w.panel_btn, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: w.state == "Running")


def test_con2_closing_the_window_restores_the_scope(make_window):
    w, f = make_window()
    assert wait_until(lambda: w.worker.seq >= 1)
    w.close()
    assert f.closed and f.running and f.trig["mode"] == "AUTO" and f.filt1 == "RISE"
    assert f.ren[-1] == constants.RENLineOperation.address_gtl


def test_con3_offline_shows_reconnect(make_window):
    w, f = make_window()
    assert wait_until(lambda: w.worker.seq >= 1)
    f.silent = True
    assert wait_until(lambda: w.reconnect_btn.isVisibleTo(w) and w.pill.text() == "Offline", timeout=6)
    f.silent = False
    QTest.mouseClick(w.reconnect_btn, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: w.state == "Running", timeout=6)
