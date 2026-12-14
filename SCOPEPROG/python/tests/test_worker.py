"""Acquisition worker against the simulated scope: ACQ, CON, REC, SAFE, PNL (spec 002).

The worker runs in the test's thread here; its timers fire while `pump()` processes events.
test_gui.py runs it on its own QThread.
"""

import csv
import functools
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication  # noqa: E402
from pyvisa import constants  # noqa: E402

from conftest import FakeDL1700, FakeRM  # noqa: E402
from zeescan_scope import worker as worker_mod  # noqa: E402
from zeescan_scope.recorder import Recorder  # noqa: E402
from zeescan_scope.worker import ScopeWorker  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QCoreApplication.instance() or QCoreApplication([])


def pump(cond=lambda: False, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.002)
    return False


class Rec:
    """Collects every signal of a worker."""

    def __init__(self, w: ScopeWorker):
        self.frames, self.states, self.notes, self.refused, self.failed = [], [], [], [], []
        self.logged, self.setups, self.dc50, self.stopped, self.started = [], [], [], [], []
        w.frame.connect(self.frames.append)
        w.state.connect(lambda s, d: self.states.append((s, d)))
        w.notes.connect(self.notes.extend)
        w.refused.connect(self.refused.append)
        w.failed.connect(self.failed.append)
        w.logged.connect(lambda m, k: self.logged.append(m))
        w.setup_changed.connect(self.setups.append)
        w.dc50_checked.connect(lambda c, ok, m: self.dc50.append((c, ok, m)))
        w.recording_stopped.connect(self.stopped.append)
        w.recording_started.connect(self.started.append)

    @property
    def state(self):
        return self.states[-1][0] if self.states else None


@pytest.fixture
def make_worker(qapp, tmp_path, monkeypatch):
    made = []

    def _make(**fake_kw):
        f = FakeDL1700(**fake_kw)
        w = ScopeWorker(rm=FakeRM(f), timeout=0.3)
        w.recorder_factory = functools.partial(Recorder, disk_free=lambda p: 100e9)
        r = Rec(w)
        w.open()
        made.append(w)
        return w, f, r

    yield _make
    for w in made:
        w.close()


# ---- CON / ACQ --------------------------------------------------------------------------------
def test_con1_open_starts_running_when_the_scope_was_running(make_worker):
    w, f, r = make_worker()
    assert pump(lambda: len(r.frames) >= 3)
    assert w.loop == "run" and r.state == "Running"


def test_con1_open_stays_idle_when_the_scope_was_stopped(make_worker):
    w, f, r = make_worker(running=False)
    pump(timeout=0.2)
    assert r.frames == [] and r.state == "Idle"


def test_acq1_acq6_auto_frames_are_new_acquisitions_with_consecutive_numbers(make_worker):
    w, f, r = make_worker()
    assert pump(lambda: len(r.frames) >= 6)
    seqs = [fr.seq for fr in r.frames]
    assert seqs == list(range(1, len(seqs) + 1))
    assert f.acquisitions >= len(r.frames)
    assert all(fr.meta["mode"] == "AUTO" and fr.n == 10020 for fr in r.frames)


def test_acq2_normal_frames_use_single_and_the_latch(make_worker):
    w, f, r = make_worker()
    w.apply("trigger", 0, {"mode": "NORMAL"})
    n0 = len(r.frames)
    assert pump(lambda: len(r.frames) >= n0 + 3)
    assert f.trig["mode"] == "SINGLE" and r.frames[-1].meta["mode"] == "NORMAL"
    assert w.setup.trigger.mode == "NORMAL"           # the window shows Normal, not Single


def test_acq3_acq5_waiting_for_trigger_then_stop_is_quick(make_worker):
    w, f, r = make_worker(trigger_present=False)
    w.apply("trigger", 0, {"mode": "NORMAL"})
    assert pump(lambda: r.state == "Waiting for trigger", timeout=2)
    n = len(r.frames)
    t = time.monotonic()
    w.stop()
    assert pump(lambda: r.state == "Idle", timeout=0.2) and time.monotonic() - t < 0.2
    assert not f.running and len(r.frames) == n


def test_acq4_single_gives_exactly_one_frame(make_worker):
    w, f, r = make_worker(running=False)
    w.single()
    assert pump(lambda: len(r.frames) == 1)
    pump(timeout=0.3)
    assert len(r.frames) == 1 and r.state == "Idle" and w.loop is None


def test_acq7_no_channel_on_keeps_the_loop_idle(make_worker):
    w, f, r = make_worker()
    w.apply("channel", 1, {"display": False})
    w.apply("channel", 2, {"display": False})
    assert pump(lambda: r.states[-1] == ("Idle", "No channel is on"))


def test_acq8_setting_while_armed_discards_that_acquisition(make_worker):
    w, f, r = make_worker(trigger_present=False)
    w.apply("trigger", 0, {"mode": "NORMAL"})
    pump(lambda: w.phase == "armed")
    w.apply("channel", 2, {"vdiv": 0.5})
    assert r.frames == [] or all(fr.setup.channel(2).vdiv == 1.0 for fr in r.frames)
    f.trigger_present = True
    assert pump(lambda: any(fr.setup.channel(2).vdiv == 0.5 for fr in r.frames))
    assert all(fr.trace(2).scale == fr.setup.channel(2).vdiv for fr in r.frames)


def test_acq9_front_panel_changes_are_picked_up(make_worker, monkeypatch):
    monkeypatch.setattr(worker_mod, "REFRESH_S", 0.05)
    w, f, r = make_worker()
    pump(lambda: len(r.frames) >= 1)
    f.ch[2]["vdiv"] = 2.0                        # changed on the scope itself
    assert pump(lambda: any(s.channel(2).vdiv == 2.0 for s in r.setups))
    assert pump(lambda: r.frames[-1].trace(2).scale == 2.0)


def test_set2_notes_reach_the_window(make_worker):
    w, f, r = make_worker()
    w.apply("channel", 2, {"vdiv": 0.3})
    assert r.notes == ["CH2 V/div: the scope set 200 mV (asked 300 mV)"]


def test_set1_refusal_sends_nothing(make_worker):
    w, f, r = make_worker(running=False)
    before = list(f.writes)
    w.apply("timebase", 0, {"tdiv": "fast"})
    assert r.refused and f.writes == before


def test_con3_a_timeout_is_recovered_and_frames_continue(make_worker):
    w, f, r = make_worker()
    pump(lambda: len(r.frames) >= 2)
    f.timeouts = 1
    n = len(r.frames)
    assert pump(lambda: len(r.frames) >= n + 3)
    assert f.cleared >= 1 and any("Recovering" in m for m in r.logged) and not r.failed


def test_con3_a_dead_scope_goes_offline(make_worker):
    w, f, r = make_worker()
    pump(lambda: len(r.frames) >= 1)
    f.silent = True
    assert pump(lambda: bool(r.failed), timeout=5)
    assert r.state == "Offline" and w.loop is None


def test_con2_close_restores_the_mode_and_goes_local(make_worker):
    w, f, r = make_worker()
    w.apply("trigger", 0, {"mode": "NORMAL"})
    pump(lambda: len(r.frames) >= 1)
    w.close()
    assert f.trig["mode"] == "NORMAL" and f.running and f.closed
    assert f.ren[-1] == constants.RENLineOperation.address_gtl


# ---- REC ----------------------------------------------------------------------------------------
def index_rows(folder):
    with open(os.path.join(folder, "index.csv"), newline="") as fh:
        return list(csv.reader(fh))[1:]


def test_rec3_every_frame_while_recording_is_written(make_worker, tmp_path):
    w, f, r = make_worker()
    w.start_recording(str(tmp_path), 0)
    assert r.started
    first = len(r.frames)
    pump(lambda: len(r.frames) >= first + 5)
    w.stop_recording()
    last = len(r.frames)
    assert r.stopped and "Recorded" in r.stopped[0]
    rows = index_rows(r.started[0])
    assert len(rows) == last - first and [int(x[0]) for x in rows] == list(range(1, len(rows) + 1))


def test_rec4_a_recorded_channel_cant_be_switched_off(make_worker, tmp_path):
    w, f, r = make_worker()
    w.start_recording(str(tmp_path), 0)
    w.apply("channel", 2, {"display": False})
    assert r.refused == ["CH2 is being recorded. Stop recording first."] and f.ch[2]["display"]
    w.stop_recording()


def test_rec5_settings_during_recording_are_logged(make_worker, tmp_path):
    w, f, r = make_worker()
    w.start_recording(str(tmp_path), 0)
    pump(lambda: len(r.frames) >= 2)
    w.apply("channel", 2, {"vdiv": 0.3})
    pump(lambda: len(r.frames) >= 4)
    w.stop_recording()
    with open(os.path.join(r.started[0], "events.csv"), newline="") as fh:
        ev = list(csv.reader(fh))
    setting = [e for e in ev if e[1] == "setting"]
    assert setting and "200 mV" in setting[0][2]


def test_rec8_trace_limit_stops_the_session(make_worker, tmp_path):
    w, f, r = make_worker()
    w.start_recording(str(tmp_path), 3)
    assert pump(lambda: bool(r.stopped))
    assert "limit" in r.stopped[0] and len(index_rows(r.started[0])) == 3 and w.recorder is None


# ---- SAFE-1 ---------------------------------------------------------------------------------------
def test_safe1_dc50_needs_history_and_confirmation(make_worker):
    w, f, r = make_worker(running=False)
    w.check_dc50(2)
    assert r.dc50[-1][1] is False                      # no trace yet
    w.single()
    pump(lambda: len(r.frames) == 1)
    w.check_dc50(2)
    assert r.dc50[-1][1] is True and "Switch CH2 to DC 50 Ω?" in r.dc50[-1][2]
    w.apply("channel", 2, {"coupling": "DC50"})        # not confirmed
    assert f.ch[2]["coupling"] == "DC" and r.refused
    w.apply("channel", 2, {"coupling": "DC50", "dc50_confirmed": True})
    assert f.ch[2]["coupling"] == "DC50"


def test_safe1_dc50_refused_with_a_x10_probe(make_worker):
    w, f, r = make_worker(running=False)
    w.apply("channel", 2, {"probe": 10})
    w.single()
    pump(lambda: len(r.frames) == 1)
    w.apply("channel", 2, {"coupling": "DC50", "dc50_confirmed": True})
    assert f.ch[2]["coupling"] == "DC" and "probe ×1" in r.refused[-1]


# ---- PNL-1 ----------------------------------------------------------------------------------------
def test_pnl1_front_panel_hands_back_and_take_control_resumes(make_worker):
    w, f, r = make_worker()
    pump(lambda: len(r.frames) >= 2)
    w.hold()
    assert r.state == "Front panel" and f.ren[-1] == constants.RENLineOperation.address_gtl
    assert f.running                                 # the scope's own screen keeps running
    sent = len(f.sent)
    pump(timeout=0.3)
    assert len(f.sent) == sent                       # no GPIB traffic while held
    n = len(r.frames)
    w.resume()
    assert pump(lambda: len(r.frames) >= n + 2)
