"""Window form logic without Qt, spec 001 MOV-1, MOV-4, MOV-5, LIM-8, SPD-1, SPD-2, POS-2, POS-3, MOV-7."""

import pytest

from zeescan_stage import viewmodel as vm
from zeescan_stage.driver import Limits

L = Limits()
OK_SPEED = vm.check_speed_text("10", L)


# ---- SPD-1, SPD-2 -----------------------------------------------------------
def test_spd1_default_speed_is_accepted_with_help_text():
    assert OK_SPEED.ok and OK_SPEED.value == 10.0
    assert OK_SPEED.message == "Allowed 0.50 to 23.62 mm/s · used for every move"


@pytest.mark.parametrize("text", ["30", "0.4", "abc", "", "1+1"])
def test_spd2_bad_speed_is_flagged(text):
    s = vm.check_speed_text(text, L)
    assert not s.ok and s.value is None
    assert s.message.startswith(("Speed not set", "Speed not accepted"))


def test_spd2_bad_speed_blocks_moves():
    check = vm.check_move_text("rel", "-1", 140.0, L, vm.check_speed_text("30", L))
    assert not check.ok
    assert check.message.startswith("Fix the speed before moving. Speed not set")


# ---- LIM-8, MOV-5 --------------------------------------------------------------
def test_mov5_relative_label_and_helper():
    c = vm.check_move_text("rel", "-1", 140.0, L, OK_SPEED)
    assert c.ok and c.button == "Move −1.000 mm" and c.target == 139.0
    assert c.message == "Ends at 139.000 mm"          # no time estimate on screen


def test_mov5_absolute_label():
    c = vm.check_move_text("abs", "75", 140.0, L, OK_SPEED)
    assert c.ok and c.button == "Move to 75.000 mm" and c.target == 75.0


def test_lim8_out_of_range_input_shows_the_driver_warning():
    c = vm.check_move_text("rel", "+25", 140.0, L, OK_SPEED)
    assert not c.ok and c.button == "Move" and c.target is None
    assert c.message == ("Move not sent: it would end at 165.000 mm, past the lens end. "
                         "From 140.000 mm you can move -140.000 to +10.000 mm.")


@pytest.mark.parametrize("text", ["", "abc", "1+2", "nan"])
def test_lim8_non_numbers_show_a_warning(text):
    c = vm.check_move_text("rel", text, 140.0, L, OK_SPEED)
    assert not c.ok and "isn't a plain number" in c.message


# ---- MOV-1 ------------------------------------------------------------------------
def test_mov1_switching_mode_keeps_the_target():
    assert vm.convert_for_mode("-1.000", "abs", 140.0) == "139.000"
    assert vm.convert_for_mode("139.000", "rel", 140.0) == "-1.000"
    assert vm.convert_for_mode("abc", "abs", 140.0) == "abc"


# ---- MOV-4 -------------------------------------------------------------------------
def test_mov4_steps_set_the_distance_in_relative():
    assert vm.apply_step("-1.000", "rel", 10.0, 140.0, L) == "10.000"


def test_mov4_steps_adjust_the_target_in_absolute_clamped_to_limits():
    assert vm.apply_step("140.000", "abs", -1.0, 140.0, L) == "139.000"
    assert vm.apply_step("145.000", "abs", 10.0, 140.0, L) == "150.000"
    assert vm.apply_step("junk", "abs", 0.1, 140.0, L) == "140.100"


# ---- POS-2, POS-3, MOV-7 --------------------------------------------------------------
def test_pos2_seven_ticks_across_the_limits():
    assert vm.ticks(L) == [0, 25, 50, 75, 100, 125, 150]
    assert vm.ticks(L.shifted(-140)) == [-140, -115, -90, -65, -40, -15, 10]


def test_pos2_lens_end_is_on_the_left_detector_end_on_the_right():
    assert vm.screen_fraction(150.0, L) == 0.0      # lens end, left edge
    assert vm.screen_fraction(0.0, L) == 1.0        # detector end, right edge
    assert vm.screen_fraction(140.0, L) == pytest.approx(10 / 150)
    shifted = L.shifted(-140)
    assert vm.screen_fraction(10.0, shifted) == 0.0 and vm.screen_fraction(-140.0, shifted) == 1.0


def test_pos3_label_side_follows_the_half_of_the_track():
    assert vm.label_left_of_carriage(140.0, L) is False   # near the lens end = left half of the track
    assert vm.label_left_of_carriage(20.0, L) is True     # near the detector end = right half


def test_mov4_step_buttons_run_plus_to_minus_so_left_buttons_move_left():
    assert vm.STEPS == (10.0, 1.0, 0.1, -0.1, -1.0, -10.0)


# ---- SWP-1 to SWP-4: full travel, one move, confirmed first ----------------------------
def test_swp1_lens_to_detector_row_and_dialog_text():
    p = vm.sweep_plan("to_detector", 140.0, L, 10.0)
    assert p.label == "Lens → Detector" and p.target == 0.0 and not p.at_end
    assert p.caption == "To 0.000 mm · 140.000 mm towards the detector"
    assert p.confirm_title == "Move to the detector end?"
    assert p.confirm_text == ("The stage moves once, from 140.000 mm to 0.000 mm "
                              "(140.000 mm towards the detector) at 10.00 mm/s.")
    assert p.confirm_action == "Move to detector end"


def test_swp2_detector_to_lens_goes_straight_to_the_lens_end():
    p = vm.sweep_plan("to_lens", 140.0, L, 10.0)
    assert p.label == "Detector → Lens" and p.target == 150.0
    assert p.caption == "To 150.000 mm · 10.000 mm towards the lens"
    assert p.confirm_action == "Move to lens end"


def test_swp4_already_at_that_end():
    p = vm.sweep_plan("to_detector", 0.0, L)
    assert p.at_end and p.caption == "Already at the detector end"


def test_swp2_full_travel_ends_follow_the_zero():
    shifted = L.shifted(-140)
    assert vm.sweep_plan("to_lens", 0.0, shifted).target == 10.0
    assert vm.sweep_plan("to_detector", 0.0, shifted).target == -140.0


def test_mov7_progress_is_a_percentage_only():
    assert vm.progress(140.0, 102.4, 75.0) == 58
    assert vm.progress(10.0, 10.0, 10.0) == 100
