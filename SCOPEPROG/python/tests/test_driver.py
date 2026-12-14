"""Driver tests: allowed values (section 4), protocol (section 3), CON, SET, ACQ, RD (spec 002)."""

import csv
import json
import time
from pathlib import Path

import numpy as np
import pytest
from pyvisa import constants

from conftest import FakeDL1700, FakeRM, wait_for
from zeescan_scope import driver
from zeescan_scope.driver import EmptyRecord, NotDL1700, ScopeError, ScopeTimeout, SettingError

DATA = Path(__file__).parent / "data"


# ---- section 4 -----------------------------------------------------------------------------
def test_a1_vdiv_ladder_is_125_from_2mv_to_10v():
    assert driver.VDIV_X1 == (0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0)
    assert driver.vdiv_ladder(10)[0] == 0.02 and driver.vdiv_ladder(10)[-1] == 100.0


def test_a1_step_moves_one_ladder_value():
    lad = driver.VDIV_X1
    assert driver.step(lad, 0.5, +1) == 1.0
    assert driver.step(lad, 0.3, +1) == 0.5      # off-ladder values go to the next step
    assert driver.step(lad, 0.3, -1) == 0.2
    assert driver.step(lad, 10.0, +1) == 10.0    # the ends stay put
    assert driver.step(lad, 0.002, -1) == 0.002


def test_a7_tdiv_ladder_is_125_from_1ns_to_50s():
    t = driver.tdiv_ladder()
    assert t[0] == 1e-9 and t[-1] == 50.0
    assert 100e-6 in t and 2e-3 in t and 3e-3 not in t


@pytest.mark.parametrize("text,unit,value", [
    ("500m", "V", 0.5), ("500 mV", "V", 0.5), ("500mv", "V", 0.5), ("0.5", "V", 0.5),
    ("2 ms", "s", 2e-3), ("10 µs", "s", 1e-5), ("10us", "s", 1e-5), ("−0.25 V", "V", -0.25),
    ("1.5 div", "div", 1.5), ("50%", "%", 50.0), (1e-3, "", 1e-3), (10, "", 10.0), ("1e-3", "", 1e-3),
])
def test_a12_parse_value_accepts_numbers_with_prefix_and_unit(text, unit, value):
    assert driver.parse_value(text, unit) == pytest.approx(value)


@pytest.mark.parametrize("text,unit", [
    ("abc", "V"), ("1+2", "V"), ("nan", "V"), ("inf", ""), ("", "V"), (True, ""), (None, ""),
    ("5 Hz", "V"), ("1e999", ""), (float("nan"), ""), ("2 ms", "V"), ("5 MV", "V"),
])
def test_a12_parse_value_refuses_everything_else(text, unit):
    with pytest.raises(SettingError):
        driver.parse_value(text, unit)


def test_eng_formats_with_prefixes():
    assert driver.eng(0.2, "V") == "200 mV"
    assert driver.eng(1e-4, "s") == "100 µs"
    assert driver.eng(-0.5, "V") == "−500 mV"
    assert driver.eng(10e6, "S/s") == "10000 kS/s" or driver.eng(10e6, "S/s").endswith("S/s")


# ---- section 3 on real data from the probe ----------------------------------------------------
def real():
    meta = json.loads((DATA / "ch2_1v_meta.json").read_text())
    body = (DATA / "ch2_1v_word.bin").read_bytes()
    ascii_v = np.loadtxt(DATA / "ch2_1v_ascii.txt")
    return meta, body, ascii_v


def test_dsp3_word_scaling_matches_the_scopes_ascii_volts():
    meta, body, ascii_v = real()
    counts = driver.parse_block(b"#8%08d" % len(body) + body + b"\n")
    assert counts.size == meta["n"] == 10020
    v = driver.to_volts(counts, meta["rang"], meta["offs"])
    assert np.max(np.abs(v - ascii_v)) < 1e-5        # the saved ASCII has 6 significant digits


def test_dsp3_trigger_point_is_at_wav_trig_index():
    meta, body, ascii_v = real()
    trig_index = int(10000 * meta["trig_pos"] / 100)
    t = driver.time_axis(meta["n"], meta["srat"], trig_index)
    up = np.nonzero((ascii_v[:-1] < 0.5) & (ascii_v[1:] >= 0.5))[0] + 1
    edge = up[np.argmin(np.abs(up - trig_index))]
    assert abs(t[edge]) <= 3 / meta["srat"]          # section 3: 2 samples before t = 0


def test_parse_block_handles_empty_truncated_and_garbage():
    assert driver.parse_block(b"#800000000\n").size == 0
    with pytest.raises(ScopeError):
        driver.parse_block(b"#800000010\x00\x01")
    with pytest.raises(ScopeError):
        driver.parse_block(b"1.0,2.0")


def test_clipping_is_judged_around_the_screen_centre():
    assert driver.clipped(np.array([0, 28544], np.int16), position=-4.0)      # real 0.1 V/div clip
    assert not driver.clipped(np.array([-256, 3328], np.int16), position=-4.0)
    assert driver.clipped(np.array([-16384], np.int16), position=0.0)


# ---- CON --------------------------------------------------------------------------------------
def test_con1_connect_sets_header_filter_and_word(make_scope):
    s, f = make_scope()
    assert s.idn.startswith("YOKOGAWA,7017") and s.firmware == "F1.52"
    assert f.filt1 == "FALL" and f.wav["form"] == "WORD" and f.wav["byt"] == "MSBFIRST"
    assert s.at_connect == {"running": True, "trig_mode": "AUTO", "filt1": "RISE",
                            "wav": ["1", "ASCII", "MSBFIRST", "0", "10000"]}


def test_con1_another_instrument_is_refused_after_idn_only(monkeypatch):
    f = FakeDL1700(idn="KEITHLEY INSTRUMENTS,MODEL 2000")
    monkeypatch.setattr(driver.pyvisa, "ResourceManager", lambda *a, **k: FakeRM(f))
    with pytest.raises(NotDL1700, match="not a DL1700"):
        driver.DL1700()
    assert f.sent == ["*IDN?"] and f.closed


def test_con1_stale_replies_are_cleared_before_idn(monkeypatch):
    f = FakeDL1700()
    f.replies.append(b'0,"No error"')            # left behind by a timeout or another program
    monkeypatch.setattr(driver.pyvisa, "ResourceManager", lambda *a, **k: FakeRM(f))
    s = driver.DL1700()
    assert s.idn == "YOKOGAWA,701710,0,F1.52" and f.cleared == 1


def test_con2_close_restores_and_goes_to_local(make_scope):
    s, f = make_scope()
    s.arm_single()
    s.close(trig_mode="NORMAL")
    assert f.trig["mode"] == "NORMAL" and f.filt1 == "RISE"
    assert f.wav == {"trace": 1, "form": "ASCII", "byt": "MSBFIRST", "start": 0, "end": 10000}
    assert f.running                                   # it was running at connect
    assert f.ren == [constants.RENLineOperation.address_gtl] and f.closed


def test_con2_close_never_leaves_single(make_scope):
    s, f = make_scope(trig_mode="SINGLE", running=False)
    s.close()
    assert f.trig["mode"] == "NORMAL" and not f.running


def test_con3_recover_after_a_timeout(make_scope):
    s, f = make_scope()
    f.timeouts = 1
    with pytest.raises(ScopeTimeout):
        s.setup()
    cleared = f.cleared
    s.recover()
    assert f.cleared == cleared + 1 and f.filt1 == "FALL"
    assert s.setup().channel(2).vdiv == 1.0


def test_con4_scope_errors_are_reported(make_scope):
    s, f = make_scope()
    f.errors.append('221,"Setting conflict"')
    _, notes = s.set_channel(2, position=1)
    assert any("221" in n for n in notes)


# ---- SET / CHN / TIM / TRG / SAFE ----------------------------------------------------------------
@pytest.mark.parametrize("call", [
    lambda s: s.set_channel(2, vdiv="abc"),
    lambda s: s.set_channel(2, vdiv=0),
    lambda s: s.set_channel(2, coupling="XYZ"),
    lambda s: s.set_channel(2, probe=3),
    lambda s: s.set_channel(2, bandwidth="5MHZ"),
    lambda s: s.set_channel(5, display=True),
    lambda s: s.set_channel(2, colour="red"),
    lambda s: s.set_timebase(tdiv="fast"),
    lambda s: s.set_timebase(record_length=1234),
    lambda s: s.set_trigger(source="CH5"),
    lambda s: s.set_trigger(mode="SINGLE"),
    lambda s: s.set_trigger(level="1+1"),
])
def test_set1_malformed_input_is_refused_and_nothing_is_sent(make_scope, call):
    s, f = make_scope()
    with pytest.raises(SettingError):
        call(s)
    assert f.writes == []


def test_set2_snapped_value_is_reported(make_scope):
    s, f = make_scope()
    got, notes = s.set_channel(2, vdiv=0.3)
    assert got.vdiv == pytest.approx(0.2)
    assert notes == ["CH2 V/div: the scope set 200 mV (asked 300 mV)"]


def test_set2_no_note_when_the_scope_kept_the_value(make_scope):
    s, _ = make_scope()
    got, notes = s.set_channel(2, vdiv="500 mV", position="-3", offset=0)
    assert (got.vdiv, got.position, notes) == (0.5, -3.0, [])


def test_tim1_tim2_timebase_and_record_length(make_scope):
    s, f = make_scope()
    tb, notes = s.set_timebase(tdiv="3 ms", record_length=1000)
    assert (tb.tdiv, tb.record_length) == (2e-3, 1000)
    assert notes == ["Timebase T/div: the scope set 2 ms (asked 3 ms)"]


def test_trg3_clamped_level_is_reported(make_scope):
    s, _ = make_scope()
    got, notes = s.set_trigger(source="CH2", level=50)
    assert got.source == "2" and got.level == pytest.approx(8.0)   # 1 V/div, position -4
    assert notes and "level" in notes[0]


def test_trg1_trg2_mode_slope_position(make_scope):
    s, _ = make_scope()
    got, notes = s.set_trigger(mode="normal", slope="fall", position=20)
    assert (got.mode, got.slope, got.position, notes) == ("NORMAL", "FALL", 20.0, [])


def test_chn6_probe_rescales_vdiv(make_scope):
    s, _ = make_scope()
    got, _ = s.set_channel(3, probe=10)
    assert (got.probe, got.vdiv) == (10, 1.0)


def test_safe1_dc50_is_never_sent_without_the_check(make_scope):
    s, f = make_scope()
    with pytest.raises(SettingError, match="DC50"):
        s.set_channel(2, coupling="DC50")
    assert f.writes == []
    got, _ = s.set_channel(2, coupling="DC50", dc50_ok=True)
    assert got.coupling == "DC50"


# ---- ACQ --------------------------------------------------------------------------------------------
def test_acq1_auto_frame_is_a_new_record(make_scope):
    s, f = make_scope()
    setup = s.setup()
    s.start()
    time.sleep(0.003)
    s.stop()
    fr = s.read(setup.on, setup, seq=7)
    assert fr.seq == 7 and [t.ch for t in fr.traces] == [1, 2]
    assert fr.n == 10020 and fr.trig_index == 5000 and fr.srat == 1e7
    ch2 = fr.trace(2).volts
    assert set(np.unique(ch2)) == {0.0, 1.0}
    assert fr.time[5000] == 0.0 and fr.t0 == pytest.approx(-5e-4)


def test_acq1_stop_before_a_record_completes_is_empty(make_scope):
    s, f = make_scope(tdiv=0.02)                  # 200 ms record
    setup = s.setup()
    s.start()
    s.stop()
    with pytest.raises(EmptyRecord):
        s.read(setup.on, setup)


def test_acq2_single_waits_for_the_latch(make_scope):
    s, f = make_scope(arm_delay=0.02)
    setup = s.setup()
    s.arm_single()
    assert f.trig["mode"] == "SINGLE"
    assert not s.done()
    assert wait_for(s.done)
    fr = s.read(setup.on, setup)
    assert fr.trace(2).volts[fr.trig_index] == 1.0     # triggered on the rising edge


def test_acq2_without_trigger_it_stays_armed_and_stop_leaves_nothing(make_scope):
    s, f = make_scope(trigger_present=False)
    setup = s.setup()
    s.arm_single()
    time.sleep(0.01)
    assert not s.done() and s.condition() == 5
    s.stop()
    with pytest.raises(EmptyRecord):
        s.read(setup.on, setup)


def test_acq6_no_data_while_running(make_scope):
    s, f = make_scope()
    setup = s.setup()
    time.sleep(0.003)
    with pytest.raises(EmptyRecord):
        s.read(setup.on, setup)


def test_acq7_an_off_channel_has_no_record(make_scope):
    s, f = make_scope()
    setup = s.setup()
    assert setup.on == (1, 2)
    s.start()
    time.sleep(0.003)
    s.stop()
    with pytest.raises(EmptyRecord, match="CH3"):
        s.read((3,), setup)


# ---- RD-1 -------------------------------------------------------------------------------------------
def test_rd1_snapshot_writes_csv_and_puts_the_scope_back(monkeypatch, tmp_path):
    f = FakeDL1700()
    monkeypatch.setattr(driver.pyvisa, "ResourceManager", lambda *a, **k: FakeRM(f))
    time.sleep(0.003)
    out = tmp_path / "snap.csv"
    assert driver.main([str(out)]) == 0
    rows = list(csv.reader(out.open()))
    assert rows[0] == ["time_s", "CH1_V", "CH2_V"] and len(rows) == 1 + 10020
    assert float(rows[1 + 5000][0]) == 0.0
    assert f.running and f.trig["mode"] == "AUTO" and f.wav["form"] == "ASCII" and f.filt1 == "RISE"
    changed = [w for w in f.writes if w.startswith((":CHAN", ":TIM", ":ACQ", ":TRIG:SIMP", ":TRIG:POS"))]
    assert changed == []


def test_acq1_trigger_mode_is_sent_only_when_it_changes(make_scope):
    # section 3: a :STAR right after :TRIG:MODE takes ~1 s instead of 0.15 s on the scope
    s, f = make_scope()
    s.start("AUTO")
    s.start("AUTO")
    s.arm_single()
    s.arm_single()
    s.trigger()                       # a front-panel change would be read here
    f.trig["mode"] = "NORMAL"
    s.trigger()
    s.start("AUTO")
    modes = [c for c in f.sent if c.startswith(":TRIG:MODE ")]
    assert modes == [":TRIG:MODE SINGLE", ":TRIG:MODE AUTO"]
    assert f.sent.count(":STAR") == 5
