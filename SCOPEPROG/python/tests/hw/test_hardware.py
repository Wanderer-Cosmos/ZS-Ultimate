"""Checks on the real DL1700 (spec 002 section 3). Run only with the scope connected:

    $env:SCOPE_RESOURCE = "GPIB0::7::INSTR"; uv run pytest -m hardware -s

Every test leaves the scope as it found it: settings it changes are put back, and closing
the session restores the trigger mode, transfer settings and run state (CON-2).
"""

import os
import time

import numpy as np
import pytest

from zeescan_scope import driver
from zeescan_scope.driver import DL1700, EmptyRecord

RESOURCE = os.environ.get("SCOPE_RESOURCE")
pytestmark = [pytest.mark.hardware,
              pytest.mark.skipif(not RESOURCE, reason="set SCOPE_RESOURCE to run on the scope")]


@pytest.fixture
def scope():
    s = DL1700(RESOURCE)
    before = s.setup()
    yield s
    after_mode = s.at_connect["trig_mode"]
    s.close(trig_mode=after_mode if after_mode in driver.TRIG_MODES else None)
    check = DL1700(RESOURCE)
    try:
        assert check.setup() == before, "the test changed the scope's setup"
    finally:
        check.close()


def auto_frame(s, setup, tries=3):
    for k in range(tries):
        s.start(setup.trigger.mode if setup.trigger.mode in ("AUTO", "ALEVEL") else "AUTO")
        time.sleep((setup.record_time + 0.05) * 2 ** k)
        s.stop()
        try:
            return s.read(setup.on, setup)
        except EmptyRecord:
            continue
    pytest.fail("no complete record in AUTO")


def test_hw_con1_identity_and_setup(scope):
    assert scope.idn.startswith("YOKOGAWA,7017")
    s = scope.setup()
    assert s.on, "switch at least one channel on for the hardware tests"
    assert s.tdiv in driver.TDIVS and s.trigger.position >= 0


def test_hw_acq1_word_frame_matches_the_scopes_ascii(scope):
    setup = scope.setup()
    fr = auto_frame(scope, setup)
    assert fr.n == int(setup.record_length * 1.002)
    assert fr.trig_index == int(setup.record_length * setup.trigger.position / 100)
    ch = fr.traces[0].ch
    scope.write(f":WAV:TRAC {ch};:WAV:FORM ASC")
    ascii_v = np.array([float(x) for x in scope.query(":WAV:SEND?").split(",") if x.strip()])
    scope.write(":WAV:FORM WORD")
    assert np.max(np.abs(fr.trace(ch).volts - ascii_v)) < 1e-6 * max(1.0, fr.trace(ch).scale)


def test_hw_acq1_each_auto_cycle_is_a_new_record(scope):
    setup = scope.setup()
    a = auto_frame(scope, setup).traces[0].counts
    b = auto_frame(scope, setup).traces[0].counts
    assert not np.array_equal(a, b)                    # noise alone makes two records differ


def test_hw_acq2_single_completes_when_triggered(scope):
    setup = scope.setup()
    scope.arm_single()
    end = time.monotonic() + max(2.0, 3 * setup.record_time)
    while time.monotonic() < end and not scope.done():
        time.sleep(0.02)
    if time.monotonic() >= end:
        scope.stop()
        pytest.skip("no trigger on the current source and level")
    fr = scope.read(setup.on, setup)
    assert fr.n > 0


def test_hw_set2_unchanged_value_gives_no_note_and_snapped_value_does(scope):
    setup = scope.setup()
    ch = setup.on[0]
    _, notes = scope.set_channel(ch, vdiv=setup.channel(ch).vdiv)
    assert notes == []
    tb, notes = scope.set_timebase(tdiv=setup.tdiv * 1.5)
    assert tb.tdiv == setup.tdiv and notes and "asked" in notes[0]
    scope.set_timebase(tdiv=setup.tdiv)


def test_hw_nfr6_frame_rate(scope):
    setup = scope.setup()
    auto_frame(scope, setup)
    n, t = 8, time.perf_counter()
    for _ in range(n):
        auto_frame(scope, setup)
    fps = n / (time.perf_counter() - t)
    print(f"\n{fps:.2f} frames/s with {len(setup.on)} channel(s) at {setup.tdiv:g} s/div, "
          f"{setup.record_length} points")
    assert fps > 1.0
