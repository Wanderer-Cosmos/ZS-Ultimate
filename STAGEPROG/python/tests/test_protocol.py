"""Connection, motion and stop, spec 001 sections 5.2, 5.4 and 5.5."""

import time

import pytest

from zeescan_stage.driver import StageError


# ---- CON-2: reply handling ------------------------------------------------------
def test_con2_output_is_read_up_to_the_prompt(make_stage):
    stage, _fake = make_stage(pos=140.0, vm=10.0, vi=0.031)
    assert stage.position == 140.0
    assert stage.speed == (0.031, 10.0)
    assert stage.version == "1.552"
    assert stage.moving is False


def test_con2_rejected_command_raises_naming_it(make_stage):
    stage, _fake = make_stage()
    with pytest.raises(StageError, match="rejected command 'PRINT BOGUS'"):
        stage.query("BOGUS")


# ---- CON-3: no reply -------------------------------------------------------------
def test_con3_no_reply_raises_within_the_timeout(make_stage):
    stage, fake = make_stage(timeout=0.3)
    fake.responding = False
    t0 = time.monotonic()
    with pytest.raises(StageError, match="No reply"):
        _ = stage.position
    assert time.monotonic() - t0 < 1.0


# ---- MOV-2, MOV-3: command format ---------------------------------------------------
def test_mov2_relative_move_sends_movr_with_4_decimals(make_stage):
    stage, fake = make_stage(pos=140.0)
    assert stage.move_rel(-1, wait=False) == 139.0
    assert fake.writes == ["MOVR -1.0000"]


def test_mov3_absolute_move_sends_mova_with_4_decimals(make_stage):
    stage, fake = make_stage()
    assert stage.move_abs(75, wait=False) == 75.0
    assert fake.writes == ["MOVA 75.0000"]


def test_mov7_wait_ends_when_mvg_is_false(make_stage):
    stage, fake = make_stage(pos=140.0)
    stage.move_rel(-1, wait=False)
    fake.mvg_true_polls = 2
    assert stage.wait_for_stop(distance=1, poll=0.01) == 139.0


# ---- STP-1: stop is never refused ------------------------------------------------------
def test_stp1_stop_is_sent_even_while_moving(make_stage):
    stage, fake = make_stage(moving=True)
    stage.stop()
    assert fake.sent == ["SSTP 0"]
