"""Window logic without Qt: DSP-2, DSP-5, A-13/SAFE-1, REC-9 (spec 002)."""

import numpy as np
import pytest

from frames import make_frame, make_setup
from zeescan_scope import viewmodel as vm
from zeescan_scope.viewmodel import TraceSummary


def test_dsp2_volts_to_divisions_use_offset_and_position():
    y = vm.to_divisions(np.array([0.0, 1.0]), vdiv=1.0, offset=0.0, position=-4.0)
    assert list(y) == [-4.0, -3.0]
    assert list(vm.to_divisions(np.array([0.7]), 0.1, 0.5, 1.0)) == pytest.approx([3.0])


def test_dsp5_square_wave_readouts():
    fr = make_frame(srat=1e6)                     # 10 ms record: 10 periods
    r = vm.measure(fr.trace(2), fr.srat)
    assert r.freq == pytest.approx(1000.0, rel=1e-3)
    assert r.vpp == pytest.approx(1.0) and r.mean == pytest.approx(0.5, abs=0.02)
    assert r.rms == pytest.approx(np.sqrt(0.5), abs=0.02) and not r.clipped
    assert r.lines() == ["Vpp 1 V", "Mean 501 mV", "RMS 708 mV", "Freq 1 kHz"]


def test_dsp5_one_period_is_not_enough_for_a_frequency():
    fr = make_frame()                             # 1 ms record: one rising edge
    assert vm.measure(fr.trace(2), fr.srat).freq is None


def test_dsp5_sine_frequency():
    fr = make_frame(on=(3,))
    assert vm.measure(fr.trace(3), fr.srat).freq == pytest.approx(1e4, rel=1e-3)


def test_dsp5_noise_on_an_empty_input_has_no_frequency():
    fr = make_frame()
    r = vm.measure(fr.trace(1), fr.srat)          # ±10 mV noise at 100 mV/div
    assert r.freq is None and "Freq —" in r.lines()


def test_dsp5_clipped_trace_says_so():
    setup = make_setup(vdiv={1: 0.1, 2: 0.1, 3: 0.5, 4: 0.5})
    fr = make_frame(setup=setup)
    tr = fr.trace(2)
    # 1 V at 0.1 V/div from position -4 is far above the screen: limit the counts like the ADC
    k = np.clip(tr.counts.astype(int) - 12288, -16384, 16256) + 12288
    from zeescan_scope.driver import Trace, clipped
    t2 = Trace(2, k.astype(np.int16), tr.scale, tr.offs, -4.0, clipped(k, -4.0))
    r = vm.measure(t2, fr.srat)
    assert r.clipped and r.lines()[-1] == "Clipped"


def test_window_mode_hides_single():
    assert vm.window_mode("SINGLE") == "NORMAL" and vm.window_mode("ALEVEL") == "ALEVEL"


def test_dsp1_axis_spans_ten_divisions_around_the_trigger():
    assert vm.frame_axis(make_setup(tdiv=1e-4)) == pytest.approx((-5e-4, 5e-4))


# ---- A-13 / SAFE-1 --------------------------------------------------------------------------
def ch2(probe=1):
    return make_setup(probe={2: probe}).channel(2)


def summary(t=100.0, vdiv=1.0, probe=1, clipped=False, peak=1.08):
    return TraceSummary(t, vdiv, probe, clipped, peak)


def test_safe1_probe_x10_is_refused():
    ok, msg = vm.dc50_check(ch2(probe=10), [summary()], now=101.0)
    assert not ok and "probe ×1" in msg


def test_safe1_needs_a_recent_trace_at_1v_per_div_or_more():
    assert not vm.dc50_check(ch2(), [], 101.0)[0]
    assert not vm.dc50_check(ch2(), [summary(t=90.0)], 101.0)[0]          # older than 5 s
    ok, msg = vm.dc50_check(ch2(), [summary(vdiv=0.5)], 101.0)
    assert not ok and "1 V/div" in msg


def test_safe1_clipped_or_too_high_is_refused():
    ok, msg = vm.dc50_check(ch2(), [summary(clipped=True)], 101.0)
    assert not ok and "clipped" in msg
    ok, msg = vm.dc50_check(ch2(), [summary(peak=7.2)], 101.0)
    assert not ok and "7.2 V" in msg


def test_safe1_ok_gives_the_confirmation_text():
    ok, msg = vm.dc50_check(ch2(), [summary()], 101.0)
    assert ok and msg.startswith("Switch CH2 to DC 50 Ω?") and "1.08 V" in msg


# ---- REC-9 -------------------------------------------------------------------------------------
def test_rec9_estimate():
    mb, gb_h = vm.recording_estimate(10020, 2, fps=3.0)
    assert mb == pytest.approx(0.37, abs=0.01) and gb_h == pytest.approx(4.0, abs=0.1)
