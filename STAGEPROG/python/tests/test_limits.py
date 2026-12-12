"""Range protection, spec 001 section 4 (R-1 to R-7) and 5.1 (LIM-1 to LIM-10).

Each test name starts with the requirement it checks. "Not sent" is checked
on the simulated controller: `fake.writes` must stay empty.
"""

import logging
import math

import pytest

from zeescan_stage.driver import (
    LimitError,
    Limits,
    StageBusyError,
    StageError,
    check_speed,
    parse_number,
)

W2_DEFAULT = "Enter a position from 0.000 to 150.000 mm."


# ---- LIM-1: out-of-range targets are never sent -------------------------------
def test_lim1_relative_move_past_lens_end_is_not_sent(make_stage):
    stage, fake = make_stage(pos=140.0)
    with pytest.raises(LimitError) as err:
        stage.move_rel(25, wait=False)
    assert fake.writes == []
    assert fake.vars["POS"] == 140.0
    assert str(err.value) == ("Move not sent: it would end at 165.000 mm, past the lens end. "
                              "From 140.000 mm you can move -140.000 to +10.000 mm.")


def test_lim1_relative_move_past_detector_end_is_not_sent(make_stage):
    stage, fake = make_stage(pos=5.0)
    with pytest.raises(LimitError, match="past the detector end"):
        stage.move_rel(-6, wait=False)
    assert fake.writes == []


@pytest.mark.parametrize("target", [150.0001, 150.5, -0.5, -0.0001, 1000])
def test_lim1_absolute_move_outside_limits_is_not_sent(make_stage, target):
    stage, fake = make_stage()
    with pytest.raises(LimitError) as err:
        stage.move_abs(target, wait=False)
    assert fake.writes == []
    assert str(err.value).startswith("Move not sent: ")
    assert str(err.value).endswith(W2_DEFAULT)


def test_lim1_the_limits_themselves_are_allowed(make_stage):
    stage, fake = make_stage(pos=140.0)
    stage.move_rel(10, wait=False)
    assert fake.writes[-1] == "MOVR 10.0000"
    stage.move_abs(0, wait=False)
    assert fake.writes[-1] == "MOVA 0.0000"
    stage.move_abs(150, wait=False)
    assert fake.writes[-1] == "MOVA 150.0000"


def test_lim1_home_is_range_checked_like_any_move(make_stage):
    stage, fake = make_stage(limits=Limits(travel_min=10, travel_max=160))
    with pytest.raises(LimitError):
        stage.home(wait=False)
    assert fake.writes == []


# ---- LIM-2: speed outside range is never sent ---------------------------------
@pytest.mark.parametrize("vm", [30, 23.63, 0.49, 0.4, 0, -5])
def test_lim2_max_velocity_outside_range_is_not_sent(make_stage, vm):
    stage, fake = make_stage()
    with pytest.raises(LimitError, match=r"^Speed not set: .* is outside 0\.50 to 23\.62 mm/s\.$"):
        stage.set_speed(vm)
    assert fake.writes == []


@pytest.mark.parametrize("vm", [0.5, 10, 23.62])
def test_lim2_allowed_max_velocity_is_sent(make_stage, vm):
    stage, fake = make_stage()
    stage.set_speed(vm)
    assert fake.writes == [f"VM={vm:.4f}"]


@pytest.mark.parametrize("vi", [10, 12, 0, -1])
def test_lim2_start_velocity_must_be_above_0_and_below_max(make_stage, vi):
    stage, fake = make_stage()
    with pytest.raises(LimitError, match="start velocity"):
        stage.set_speed(10, start_vel=vi)
    assert fake.writes == []


def test_lim2_max_velocity_below_current_start_velocity_is_refused(make_stage):
    stage, fake = make_stage(vi=5.0)
    with pytest.raises(LimitError, match=r"below the max velocity \(4\.00 mm/s\)"):
        stage.set_speed(4)
    assert fake.writes == []


# ---- LIM-3: only real numbers --------------------------------------------------
@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, "5", True, None, [1]])
def test_lim3_non_numbers_are_refused_everywhere(make_stage, bad):
    stage, fake = make_stage()
    for call in (lambda: stage.move_rel(bad, wait=False),
                 lambda: stage.move_abs(bad, wait=False),
                 lambda: stage.set_speed(bad)):
        with pytest.raises(LimitError, match="isn't a plain number"):
            call()
    assert fake.writes == []


@pytest.mark.parametrize("text", ["1+200", "nan", "inf", "", "abc", "1e3", "5 5", "--1"])
def test_lim3_typed_text_must_be_a_plain_number(text):
    with pytest.raises(LimitError, match="isn't a plain number"):
        parse_number("Distance", text)


@pytest.mark.parametrize("text, value", [("−1.5", -1.5), ("+2", 2.0), ("0,5", 0.5), (" 12.25 ", 12.25), (".5", 0.5)])
def test_lim3_plain_numbers_are_accepted(text, value):
    assert parse_number("Distance", text) == value


# ---- LIM-4: zero-length moves ----------------------------------------------------
@pytest.mark.parametrize("d", [0, 0.0, 0.00004, -0.00004])
def test_lim4_zero_length_move_is_refused(make_stage, d):
    stage, fake = make_stage()
    with pytest.raises(LimitError, match="the distance is 0 mm"):
        stage.move_rel(d, wait=False)
    assert fake.writes == []


def test_lim4_values_are_rounded_to_0_0001_mm(make_stage):
    stage, fake = make_stage()
    stage.move_rel(-0.00006, wait=False)
    assert fake.writes == ["MOVR -0.0001"]


# ---- LIM-5: raw commands are allow-listed --------------------------------------
@pytest.mark.parametrize("cmd", [
    "MUNIT=1", "POS=5", "ACCL=100", "EX 1", "SAVE", "LIST",
    "MOVR 1+200", "MOVR abc", "VM=MUNIT",
    "PRINT POS : MOVR 500", "PRINT POS; MOVR 500", "PRINT POS MOVR 500",
    "MOVR 5\rMOVR 5", "SSTP 2", "PRINT VI, VM",
])
def test_lim5_disallowed_raw_commands_are_not_sent(make_stage, cmd):
    stage, fake = make_stage()
    with pytest.raises(LimitError):
        stage.command(cmd)
    assert fake.sent == []


def test_lim5_raw_move_gets_the_same_range_check(make_stage):
    stage, fake = make_stage(pos=140.0)
    with pytest.raises(LimitError, match="it would end at 160.000 mm"):
        stage.command("MOVR 20")
    with pytest.raises(LimitError, match="outside the travel limits"):
        stage.command("MOVA 151")
    assert fake.writes == []


def test_lim5_raw_speed_gets_the_same_range_check(make_stage):
    stage, fake = make_stage()
    with pytest.raises(LimitError):
        stage.command("VM=40")
    with pytest.raises(LimitError):
        stage.command("VI=20")
    assert fake.writes == []


@pytest.mark.parametrize("cmd", ["", "PRINT POS", "PRINT VER", "SSTP 0", "MOVR -1", "MOVA 75", "VM=12"])
def test_lim5_allowed_raw_commands_are_sent(make_stage, cmd):
    stage, fake = make_stage()
    stage.command(cmd)
    assert fake.sent[-1] == cmd


# ---- LIM-6: no new move while moving --------------------------------------------
def test_lim6_move_while_moving_is_refused_but_stop_works(make_stage):
    stage, fake = make_stage(moving=True)
    with pytest.raises(StageBusyError) as err:
        stage.move_rel(-1, wait=False)
    assert str(err.value) == ("Move not sent: the stage is still moving. "
                              "Wait for it to stop, or press Stop motion.")
    assert fake.writes == []
    stage.stop()
    assert fake.sent[-1] == "SSTP 0"


# ---- LIM-7: refusals warn, they don't crash ---------------------------------------
def test_lim7_refusal_is_logged_as_a_warning(make_stage, caplog):
    stage, _fake = make_stage()
    caplog.set_level(logging.WARNING, logger="zeescan_stage")
    with pytest.raises(LimitError):
        stage.move_rel(25, wait=False)
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert caplog.records[0].getMessage().startswith("Move not sent: it would end at 165.000 mm")


def test_lim7_messages_print_on_a_cp1252_console(make_stage):
    stage, _fake = make_stage()
    for msg in (stage.check_move(25, relative=True, position=140.0),
                stage.check_move(-0.00001, relative=True, position=140.0),
                stage.check_speed(30)):
        msg.encode("cp1252")  # raises UnicodeEncodeError if a message can't be printed


def test_lim7_refusals_are_stage_errors():
    assert issubclass(LimitError, StageError) and issubclass(LimitError, ValueError)
    assert issubclass(StageBusyError, StageError)


def test_lim7_stage_keeps_working_after_a_refusal(make_stage):
    stage, fake = make_stage()
    with pytest.raises(LimitError):
        stage.move_rel(25, wait=False)
    stage.move_rel(-1, wait=False)
    assert fake.writes == ["MOVR -1.0000"]


# ---- LIM-8: checks the UI can run while typing (no I/O) -----------------------------
def test_lim8_check_move_reports_without_sending(make_stage):
    stage, fake = make_stage()
    assert stage.check_move(25, relative=True, position=140.0).startswith("Move not sent")
    assert stage.check_move(-1, relative=True, position=140.0) is None
    assert stage.check_move(150.5, relative=False, position=140.0).endswith(W2_DEFAULT)
    assert fake.sent == []


def test_lim8_check_speed_reports_without_sending(make_stage):
    stage, fake = make_stage()
    assert stage.check_speed(30) == "Speed not set: 30.00 mm/s is outside 0.50 to 23.62 mm/s."
    assert stage.check_speed(10) is None
    assert fake.sent == []


def test_lim8_pure_speed_check_matches_spec_copy():
    with pytest.raises(LimitError) as err:
        check_speed(10, 10, Limits())
    assert str(err.value) == ("Speed not set: start velocity 10.000 mm/s must be above 0 "
                              "and below the max velocity (10.00 mm/s).")


# ---- LIM-9: stage already outside the limits ---------------------------------------
def test_lim9_outside_limits_on_connect_warns(make_stage, caplog):
    caplog.set_level(logging.WARNING, logger="zeescan_stage")
    make_stage(pos=160.0)
    assert any(r.getMessage() == ("The stage reports 160.000 mm, outside the travel limits "
                                  "0.000 to 150.000 mm. Only moves that end inside the limits "
                                  "are allowed.") for r in caplog.records)


def test_lim9_only_moves_that_end_inside_are_allowed(make_stage):
    stage, fake = make_stage(pos=160.0)
    with pytest.raises(LimitError, match="From 160.000 mm you can move -160.000 to -10.000 mm"):
        stage.move_rel(1, wait=False)
    with pytest.raises(LimitError):
        stage.move_rel(-5, wait=False)       # 155: still outside
    stage.move_rel(-20, wait=False)          # 140: inside
    assert fake.writes == ["MOVR -20.0000"]


# ---- LIM-10: moves that don't finish are stopped -------------------------------------
def test_lim10_move_that_never_finishes_is_stopped(make_stage):
    stage, fake = make_stage()
    stage.move_rel(-1, wait=False)
    fake.moving = True
    with pytest.raises(StageError, match="did not finish"):
        stage.wait_for_stop(distance=1, timeout=0.3, poll=0.05)
    assert fake.sent[-1] == "SSTP 0"


# ---- SWP-2, SWP-6: full travel is one move ---------------------------------------------
@pytest.mark.parametrize("direction, end", [("to_detector", "MOVA 0.0000"), ("to_lens", "MOVA 150.0000")])
def test_swp6_full_travel_is_a_single_move_from_anywhere(make_stage, direction, end):
    stage, fake = make_stage(pos=140.0)
    stage.sweep(direction)
    assert fake.writes == [end]


def test_swp6_already_at_that_end_sends_nothing(make_stage):
    stage, fake = make_stage(pos=0.0)
    assert stage.sweep("to_detector") == 0.0
    assert fake.writes == []


def test_swp6_unknown_direction_is_refused(make_stage):
    stage, fake = make_stage()
    with pytest.raises(LimitError, match="unknown direction 'left'"):
        stage.sweep("left")
    assert fake.writes == []


def test_swp2_full_travel_ends_follow_a_new_zero(make_stage):
    stage, fake = make_stage(pos=140.0)
    stage.set_zero()
    fake.sent.clear()
    stage.sweep("to_lens")
    stage.sweep("to_detector")
    assert fake.writes == ["MOVA 10.0000", "MOVA -140.0000"]


# ---- ZER-2: zero shifts the limits -------------------------------------------------
def test_zer2_set_zero_shifts_the_limits(make_stage):
    stage, fake = make_stage(pos=140.0)
    stage.set_zero()
    assert fake.writes == ["POS=0"]
    assert (stage.limits.travel_min, stage.limits.travel_max) == (-140.0, 10.0)
    stage.move_abs(-140, wait=False)         # the detector end, same physical place as before
    assert fake.writes[-1] == "MOVA -140.0000"
    with pytest.raises(LimitError):
        stage.move_rel(-1, wait=False)       # now past the detector end
