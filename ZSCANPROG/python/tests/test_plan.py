"""Spec 003 section 4 (Z-1 to Z-18) and 5.3 (PLN): the plan and its checks."""

import pytest

from zeescan_scan import plan as P
from zeescan_stage.driver import DEFAULT_LIMITS


def ok(passes="fr", **values):
    plan, err = P.check({k: str(v) for k, v in values.items()}, record_time=20e-6, passes=passes)
    assert not err, err
    return plan


def errors(passes="fr", **values):
    plan, err = P.check({k: str(v) for k, v in values.items()}, record_time=20e-6, passes=passes)
    assert plan is None
    return err


def test_z1_defaults_give_51_points_towards_the_detector():
    p = ok()
    assert (p.start, p.end, p.step, p.n, p.traces) == (100.0, 50.0, 1.0, 51, 10)
    assert p.d == -1 and p.towards() == "detector"
    assert p.points[0] == 100.0 and p.points[-1] == 50.0


def test_z1_start_or_end_outside_the_travel_is_refused_w1():
    e = errors(end=160)
    assert e["end"] == ("End not accepted: 160.000 mm is outside the travel limits. "
                        "Enter a position from 0.000 to 150.000 mm.")
    assert "start" in errors(start=-1)


def test_z1_start_equal_to_end_is_refused_w2():
    assert errors(start=50, end=50)["end"].startswith("Start and end are the same.")


def test_z1_either_end_can_be_the_larger():
    p = ok(start=50, end=100)
    assert p.d == 1 and p.towards() == "lens" and p.points[1] == 51.0


@pytest.mark.parametrize("step", ["0.0005", "60"])
def test_z2_step_outside_its_range_is_refused_w3(step):
    assert errors(step=step)["step"].startswith("Step not accepted:")


@pytest.mark.parametrize("points", ["1", "1002", "2.5"])
def test_z3_points_outside_2_to_1001_are_refused_w4(points):
    assert errors(points=points)["points"] == "Points not accepted: use 2 to 1001 points."


def test_z3_a_step_that_gives_more_than_1001_points_is_refused():
    assert "points" in errors(start=0, end=150, step="0.1")


@pytest.mark.parametrize("traces", ["0", "1001", "1.5"])
def test_z4_traces_outside_1_to_1000_are_refused_w5(traces):
    assert errors(traces=traces)["traces"] == "Traces per point not accepted: use 1 to 1000."


def test_z5_settle_outside_0_to_10_s_is_refused_w6():
    assert errors(settle=11)["settle"] == "Settle time not accepted: use 0 to 10 s."


def test_z6_speed_outside_the_stage_limits_is_refused_w8():
    assert errors(speed=30)["speed"] == "Speed not set: 30.00 mm/s is outside 0.50 to 23.62 mm/s."


def test_z7_trigger_wait_needs_a_record_time_plus_half_a_second_w7():
    plan, err = P.check({"wait": "0.6"}, record_time=1.0)
    assert plan is None and err["wait"].startswith("Trigger wait not accepted: use 1.5 to 60 s.")
    assert "wait" in errors(wait=61)


def test_z9_takeup_outside_0_to_2_mm_is_refused():
    assert "takeup" in errors(takeup=3)


@pytest.mark.parametrize("text", ["1+2", "abc", "nan", "", "1e3"])
def test_z17_only_plain_numbers_are_accepted_w9(text):
    e = errors(start=text)
    assert "isn't a plain number" in e["start"] and e["start"].startswith("Start not accepted:")


def test_z17_a_comma_and_a_typographic_minus_are_read_as_numbers():
    assert P.parse("step", "0,5") == 0.5 and P.parse("start", "−2") == -2.0


def test_z15_scan_name():
    assert P.check_name("ZnSe 532 nm") is None
    assert P.check_name("a/b") is not None and P.check_name("") is not None
    assert P.folder_name("ZnSe 532 nm") == "ZnSe-532-nm"


def test_z10_each_role_once_w11():
    assert P.check_roles({1: "oa", 2: "ca", 3: "rec", 4: "rec"}) is None
    assert P.check_roles({1: "oa", 2: "oa"}) == ("Open aperture is already CH1. Each of CA, OA and "
                                                 "Reference can be one channel.")


def test_z18_passes_visit_the_same_positions_in_opposite_order():
    f, r, fr = ok(passes="f"), ok(passes="r"), ok(passes="fr")
    assert f.pass_points == (f.points,) and f.pass_dirs == (-1,)
    assert r.pass_points == (tuple(reversed(f.points)),) and r.pass_dirs == (1,) and r.first == 50.0
    assert fr.pass_points == (f.points, tuple(reversed(f.points))) and fr.pass_dirs == (-1, 1)
    assert fr.total_points == 102 and fr.total_traces == 1020 and f.total_points == 51


def test_z18_points_are_computed_not_accumulated():
    p = ok(start=100, end=50, step="0.1")
    assert p.points[333] == 66.7 and p.n == 501


def test_pln2_step_and_points_are_linked():
    assert P.points_for(50.0, 1.0) == 51 and P.points_for(50.0, 0.1) == 501
    assert P.step_for(50.0, 51) == 1.0 and P.step_for(50.0, 4) == 16.6667


def test_pln2_the_last_point_is_the_last_whole_step_before_the_end():
    p = ok(start=100, end=50, step="1.5")
    assert p.n == 34 and p.last == 50.5


def test_pln3_every_planned_point_is_inside_the_limits():
    p = ok(start=0, end=150, step="0.15")
    assert all(DEFAULT_LIMITS.contains(x) for x in p.points)


def test_pln4_summary_for_one_and_two_passes():
    assert ok(passes="f").summary() == ("51 points · 1.000 mm apart · 50.000 mm towards the detector · "
                                        "510 traces · about 180 MB")
    assert ok().summary() == ("2 passes × 51 points · 1.000 mm apart · 50.000 mm towards the detector "
                              "and back · 1,020 traces · about 370 MB")


def test_pln4_no_time_is_in_the_summary():
    s = ok().summary() + ok().describe()
    assert not any(w in s.lower() for w in ("min", "second", " s ", "time", "elapsed"))


def test_seq1_describe():
    assert ok().describe() == "Forward + reverse: 51 points from 100.000 to 50.000 mm and back, 1.000 mm apart."
    assert ok(passes="r").describe() == ("Reverse: 51 points from 50.000 to 100.000 mm, 1.000 mm apart, "
                                         "towards the lens.")


def test_seq2_approach_from_the_scan_side_takes_up_the_backlash():
    assert P.approach(40.0, 100.0, -1, 0.5) == ([100.5, 100.0], False)


def test_seq2_approach_from_the_other_side_goes_straight():
    assert P.approach(140.0, 100.0, -1, 0.5) == ([100.0], False)


def test_seq2_takeup_outside_the_limits_is_skipped_and_noted():
    assert P.approach(100.0, 150.0, -1, 0.5) == ([150.0], True)


def test_seq9_at_the_turnaround_the_stage_goes_past_the_end_and_comes_back():
    assert P.approach(50.0, 50.0, 1, 0.5) == ([49.5, 50.0], False)
