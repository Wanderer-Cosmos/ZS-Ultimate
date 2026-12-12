"""Spec 003 Z-11 to Z-14 and LIV-2: from traces to the curve."""

import numpy as np
import pytest

from zeescan_scan.reduce import PointData, SignalConfig, curves, signal

T = np.linspace(-10e-6, 10e-6, 2001)
PULSE = 0.05 + np.where(T > 0, 2.0 * np.exp(-T / 2e-6), 0.0)      # 50 mV offset, 2 V pulse


def test_z11_peak_to_peak():
    assert signal(T, PULSE, SignalConfig("pp")) == pytest.approx(2.0, rel=1e-2)


def test_z11_z13_peak_is_the_maximum_minus_the_baseline():
    assert signal(T, PULSE, SignalConfig("peak", baseline=True)) == pytest.approx(2.0, rel=1e-2)
    assert signal(T, PULSE, SignalConfig("peak", baseline=False)) == pytest.approx(2.05, rel=1e-2)


def test_z11_mean_and_area():
    assert signal(T, np.full(T.size, 0.3), SignalConfig("mean")) == pytest.approx(0.3)
    area = signal(T, PULSE, SignalConfig("area", baseline=True))
    assert area == pytest.approx(2.0 * 2e-6 * (1 - np.exp(-5)), rel=2e-2)


def test_z12_the_gate_limits_the_samples_used():
    late = SignalConfig("pp", gate=(5e-6, 10e-6))
    assert signal(T, PULSE, late) < 0.2
    assert np.isnan(signal(T, PULSE, SignalConfig("pp", gate=(1.0, 2.0))))


def point(i, pos, oa, ca, n=5, pass_no=1, status="ok"):
    return PointData(pass_no, "forward", i, pos, pos, {1: [oa] * n, 2: [ca] * n}, {1: 0, 2: 0}, status)


ROLES = {1: "oa", 2: "ca"}


def test_z14_live_curves_are_normalised_to_the_first_k_points():
    pts = [point(i + 1, 100 - i, 2.0, 1.0 * (1 + 0.1 * (i >= 3))) for i in range(8)]
    cv = curves(pts, ROLES, k=3)
    assert cv.ratio[:3] == pytest.approx([1, 1, 1]) and cv.ratio[5] == pytest.approx(1.1)
    assert cv.oa == pytest.approx(np.ones(8))


def test_z14_final_curves_use_the_first_and_last_k_points():
    ca = [1.0, 1.0, 1.0, 1.5, 0.5, 1.2, 1.2, 1.2]
    pts = [point(i + 1, 100 - i, 2.0, c) for i, c in enumerate(ca)]
    cv = curves(pts, ROLES, k=3, final=True)
    assert cv.ca[0] == pytest.approx(1.0 / 1.1)


def test_liv2_ratio_is_ca_over_oa_and_skipped_points_are_left_out():
    pts = [point(1, 100, 2.0, 1.0), point(2, 99, 2.0, 1.0, status="skipped"), point(3, 98, 1.0, 1.0)]
    cv = curves(pts, ROLES, k=1)
    assert list(cv.position) == [100.0, 98.0]
    assert cv.ratio == pytest.approx([1.0, 2.0])


def test_liv2_a_reference_channel_is_divided_out_first():
    a = PointData(1, "forward", 1, 100, 100, {1: [2.0], 2: [1.0], 3: [1.0]})
    b = PointData(1, "forward", 2, 99, 99, {1: [4.0], 2: [2.0], 3: [2.0]})        # twice the energy
    cv = curves([a, b], {1: "oa", 2: "ca", 3: "ref"}, k=1)
    assert cv.oa == pytest.approx([1, 1]) and cv.ca == pytest.approx([1, 1])


def test_liv2_error_bars_are_one_standard_error():
    p = PointData(1, "forward", 1, 100, 100, {1: [1.9, 2.0, 2.1], 2: [1.0, 1.0, 1.0]})
    assert p.sem(1) == pytest.approx(0.1 / np.sqrt(3))
    cv = curves([p], ROLES, k=1)
    assert cv.oa_err[0] == pytest.approx(p.sem(1) / 2.0)


def test_liv2_without_roles_there_is_no_ratio():
    cv = curves([point(1, 100, 2.0, 1.0)], {1: "rec", 2: "rec"})
    assert cv.oa is None and cv.ca is None and cv.ratio is None
