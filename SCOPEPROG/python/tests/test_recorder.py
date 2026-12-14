"""Recorder: REC-1 to REC-8 (spec 002)."""

import csv
import json
import threading
import time

import numpy as np
import pytest

from conftest import wait_for
from frames import make_frame, make_setup
from zeescan_scope import recorder as rec_mod
from zeescan_scope.recorder import RecordError, Recorder

IDN = "YOKOGAWA,701710,0,F1.52"
PLENTY = lambda p: 100e9   # noqa: E731


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


def start(tmp_path, channels=(1, 2), **kw):
    kw.setdefault("disk_free", PLENTY)
    return Recorder(tmp_path, channels, IDN, make_setup(), **kw)


def test_rec1_rec2_session_folder_and_files(tmp_path):
    r = start(tmp_path)
    for i in range(3):
        r.submit(make_frame(seq=i + 1))
    r.stop()
    folder = r.folder
    assert folder.parent == tmp_path and len(folder.name) == len("20261120-153000")
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["events.csv", "index.csv", "session.json",
                     "trace_00001.csv", "trace_00002.csv", "trace_00003.csv"]
    s = json.loads((folder / "session.json").read_text())
    assert s["idn"] == IDN and s["channels"] == ["CH1", "CH2"] and "3072" in s["scaling"]
    assert s["setup"]["channels"][1]["vdiv"] == 1.0


def test_rec2_trace_csv_round_trips_the_volts(tmp_path):
    r = start(tmp_path)
    fr = make_frame()
    r.submit(fr)
    r.stop()
    data = np.loadtxt(r.folder / "trace_00001.csv", delimiter=",", skiprows=1)
    assert rows(r.folder / "trace_00001.csv")[0] == ["time_s", "CH1_V", "CH2_V"]
    assert data.shape == (10020, 3)
    assert np.allclose(data[:, 0], fr.time, rtol=1e-6, atol=1e-12)
    assert np.allclose(data[:, 2], fr.trace(2).volts, rtol=1e-6, atol=1e-9)
    assert data[5000, 0] == 0.0


def test_rec2_index_rows_carry_the_settings(tmp_path):
    r = start(tmp_path)
    r.submit(make_frame())
    r.stop()
    head, row = rows(r.folder / "index.csv")
    d = dict(zip(head, row))
    assert d["trace"] == "1" and d["file"] == "trace_00001.csv" and d["points"] == "10020"
    assert d["dt_s"] == "1e-07" and d["t0_s"] == "-0.0005" and d["tdiv_s"] == "0.0001"
    assert (d["trig_mode"], d["trig_source"], d["trig_level_V"], d["trig_slope"]) == ("AUTO", "2", "0.5", "RISE")
    assert (d["CH2_vdiv_V"], d["CH2_position_div"], d["CH2_coupling"], d["CH2_probe"], d["CH2_clipped"]) == \
        ("1", "-4", "DC", "1", "0")


def test_rec3_every_frame_is_written_with_consecutive_numbers(tmp_path):
    r = start(tmp_path)
    for i in range(10):
        r.submit(make_frame(seq=100 + i))
    r.stop()
    numbers = [int(x[0]) for x in rows(r.folder / "index.csv")[1:]]
    assert numbers == list(range(1, 11)) and r.count == 10 and r.mb > 2


def test_rec4_only_the_recorded_channels_and_missing_ones_are_logged(tmp_path):
    r = start(tmp_path, channels=(2,))
    r.submit(make_frame(on=(1, 2)))          # extra channel: ignored
    r.submit(make_frame(on=(1,)))            # recorded channel missing: event, no trace
    r.stop()
    assert rows(r.folder / "trace_00001.csv")[0] == ["time_s", "CH2_V"]
    assert r.count == 1 and not (r.folder / "trace_00002.csv").exists()
    ev = rows(r.folder / "events.csv")
    assert [e[1] for e in ev[1:]] == ["start", "missing", "stop"]


def test_rec5_setting_events_are_logged_in_order(tmp_path):
    r = start(tmp_path)
    r.submit(make_frame())
    r.event("setting", "CH2 V/div 500 mV")
    r.submit(make_frame(seq=2))
    r.stop()
    ev = [e[1:] for e in rows(r.folder / "events.csv")[1:]]
    assert ev[1] == ["setting", "CH2 V/div 500 mV"] and ev[-1] == ["stop", "2 traces"]


def test_rec6_a_full_queue_makes_submit_wait_and_nothing_is_lost(tmp_path, monkeypatch):
    gate = threading.Event()
    real = rec_mod.write_frame_csv

    def slow(frame, path):
        gate.wait(5)
        real(frame, path)

    monkeypatch.setattr(rec_mod, "write_frame_csv", slow)
    r = start(tmp_path, queue_size=2)
    done = threading.Event()

    def producer():
        for i in range(5):
            r.submit(make_frame(seq=i + 1))
        done.set()

    th = threading.Thread(target=producer)
    th.start()
    time.sleep(0.2)
    assert not done.is_set()                 # blocked: 1 being written + 2 queued
    gate.set()
    th.join(5)
    r.stop()
    assert done.is_set() and r.count == 5


def test_rec6_index_is_readable_while_recording(tmp_path):
    r = start(tmp_path)
    r.submit(make_frame())
    r.submit(make_frame(seq=2))
    assert wait_for(lambda: r.count == 2)
    assert len(rows(r.folder / "index.csv")) == 3            # flushed per row
    r.stop()


def test_rec7_refuses_to_start_on_a_full_disk(tmp_path):
    with pytest.raises(RecordError, match="at least 2 GB"):
        start(tmp_path, disk_free=lambda p: 1.5e9)
    assert list(tmp_path.iterdir()) == []


def test_rec7_stops_below_1gb(tmp_path):
    free = iter([3e9, 0.5e9])
    r = start(tmp_path, disk_free=lambda p: next(free))
    r.submit(make_frame())
    assert wait_for(lambda: r.done)
    r.submit(make_frame(seq=2))              # ignored once done
    r.stop()
    assert r.count == 1 and "disk" in r.reason
    assert "disk" in [e[1] for e in rows(r.folder / "events.csv")]


def test_rec8_stops_at_the_trace_limit(tmp_path):
    r = start(tmp_path, max_traces=2)
    for i in range(2):
        r.submit(make_frame(seq=i + 1))
    assert wait_for(lambda: r.done)
    r.stop()
    assert r.count == 2 and "limit" in r.reason


def test_rec1_refuses_without_channels(tmp_path):
    with pytest.raises(RecordError, match="at least one channel"):
        start(tmp_path, channels=())
