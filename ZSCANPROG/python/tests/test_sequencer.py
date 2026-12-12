"""Spec 003 sections 5.2 and 5.4 to 5.6: the scan on the simulated bench (virtual clock)."""

import json

import numpy as np
import pytest

from zeescan_scan.reduce import SignalConfig, curves
from zeescan_scan.sequencer import setup_changes


def once(fn):
    """Run fn the first time its condition holds."""
    state = {"done": False, "busy": False}

    def wrapper(kind, data):
        if state["done"] or state["busy"]:
            return
        state["busy"] = True                 # fn may cause another event (pause() emits one)
        try:
            if fn(kind, data):
                state["done"] = True
        finally:
            state["busy"] = False
    return wrapper


def at(pass_i, point_i, trace_i=None, state="scanning"):
    def cond(kind, d):
        return (kind == "progress" and d.state == state and d.pass_i == pass_i and d.point_i == point_i
                and (trace_i is None or d.trace_i == trace_i))
    return cond


# ---- SEQ: the sequence ---------------------------------------------------------------------------
def test_seq9_forward_and_reverse_visit_order_with_turnaround_takeup(rig):
    s = rig.scan()
    s.run()
    assert s.state == "done"
    down = [100.0 - 5 * i for i in range(11)]
    assert rig.bench.stage.moves == down + [49.5] + list(reversed(down))
    pts = rig.rows("points.csv")
    assert len(pts) == 22
    assert [p["pass"] for p in pts] == ["1"] * 11 + ["2"] * 11
    assert pts[0]["direction"] == "forward" and pts[11]["direction"] == "reverse"
    assert [float(p["position_mm"]) for p in pts[11:]] == list(reversed(down))
    assert any("take-up to 49.500 mm" in e["detail"] for e in rig.rows("events.csv"))


def test_seq9_reverse_only_approaches_from_below_the_end(rig):
    s = rig.scan(rig.plan(passes="r"))
    s.run()
    assert rig.bench.stage.moves[:3] == [49.5, 50.0, 55.0] and rig.bench.stage.moves[-1] == 100.0
    assert {p["direction"] for p in rig.rows("points.csv")} == {"reverse"}


def test_seq2_from_the_scan_side_the_stage_overshoots_the_start_first(make_rig):
    rig = make_rig(pos=40.0)
    rig.scan(rig.plan(passes="f")).run()
    assert rig.bench.stage.moves[:3] == [100.5, 100.0, 95.0]


def test_seq2_from_the_other_side_it_goes_straight_to_the_start(rig):
    rig.scan(rig.plan(passes="f")).run()
    assert rig.bench.stage.moves[:2] == [100.0, 95.0]


def test_seq3_each_point_moves_settles_reads_the_position_then_acquires(rig):
    rig.scan(rig.plan(passes="f")).run()
    stage, scope = rig.bench.stage.log, rig.bench.scope.log
    moves = [(t, c) for t, c in stage if c.startswith("MOVA")]
    for k, (t_move, cmd) in enumerate(moves[:4]):
        t_next = moves[k + 1][0]
        mvg = [t for t, c in stage if c == "PRINT MVG" and t_move < t < t_next]
        pos = [t for t, c in stage if c == "PRINT POS" and t_move < t <= t_next]
        stars = [t for t, c in scope if c == ":STAR" and t_move < t < t_next]
        assert mvg and pos and len(stars) == 3
        stopped = max(t for t in mvg if t <= min(stars))        # the poll that saw MVG FALSE
        assert min(stars) - stopped >= 0.2 - 1e-9, "the settle time comes before the first trace"
        assert any(stopped + 0.2 - 1e-9 <= p <= min(stars) for p in pos), \
            "the position is read after the settle time and before the first trace"
        assert any(p >= max(stars) for p in pos), "and read again after the last trace"


def test_seq4_every_trace_is_a_new_acquisition(rig):
    s = rig.scan(rig.plan(passes="f"))
    s.run()
    assert rig.bench.scope.sent.count(":STAR") == 33, "one arm per trace"
    idx = rig.rows("index.csv")
    assert [int(r["trace"]) for r in idx] == list(range(1, 34))
    assert idx[4]["point"] == "2" and float(idx[4]["position_mm"]) == 95.0 and idx[4]["kept"] == "1"


def test_seq6_moves_are_absolute(rig):
    rig.scan(rig.plan(passes="f")).run()
    assert not [c for c in rig.bench.stage.sent if c.upper().startswith("MOVR")]


def test_seq5_a_stage_that_moved_during_the_traces_is_flagged(rig):
    def nudge(kind, d):
        if at(0, 2, 1)(kind, d):
            rig.bench.stage._from = rig.bench.stage._to = 90.002
            return True
    s = rig.scan(rig.plan(passes="f"), on_event=once(nudge))
    s.run()
    pts = rig.rows("points.csv")
    assert pts[2]["status"] == "moved" and float(pts[2]["position_after_mm"]) == 90.002
    assert pts[1]["status"] == "ok"


def test_seq7_done_writes_the_end_time_status_and_curve_files(rig):
    s = rig.scan()
    s.run()
    meta = json.loads((s.writer.folder / "scan.json").read_text(encoding="utf-8"))
    assert meta["status"] == "done" and meta["ended"] and meta["traces"] == 66
    assert (s.writer.folder / "curve.txt").exists() and (s.writer.folder / "curve_pass2.txt").exists()
    assert rig.bench.stage.pos == 100.0, "after forward + reverse the stage is back at the start"


def test_seq7_go_back_to_the_start_after_one_pass(rig):
    rig.scan(rig.plan(passes="f", end_action="back")).run()
    assert rig.bench.stage.moves[-1] == 100.0 and rig.bench.stage.pos == 100.0


def test_seq7_stay_at_the_last_point_is_the_default(rig):
    rig.scan(rig.plan(passes="f")).run()
    assert rig.bench.stage.pos == 50.0


def test_seq1_the_speed_is_sent_only_when_it_differs(rig):
    rig.scan(rig.plan(passes="f")).run()
    assert not [c for c in rig.bench.stage.sent if c.startswith("VM=")]
    rig.bench.stage.sent.clear()
    rig.scan(rig.plan(passes="f", speed=5)).run()
    assert [c for c in rig.bench.stage.sent if c.startswith("VM=")] == ["VM=5.0000"]


def test_liv_the_simulated_curve_has_a_valley_then_a_peak_around_the_focus(rig):
    s = rig.scan(rig.plan(step=2.5, traces=5))
    s.run()
    cv = curves(s.points[0], {1: "oa", 2: "ca"}, k=3, final=True)
    assert cv.oa.min() == pytest.approx(0.88, abs=0.03) and cv.position[np.argmin(cv.oa)] == 75.0
    assert cv.ratio.max() > 1.1 and cv.ratio.min() < 0.9
    back = curves(s.points[1], {1: "oa", 2: "ca"}, k=3, final=True)
    assert list(back.position) == list(reversed(cv.position))


# ---- SCO: the scope is read, never set ----------------------------------------------------------------
def test_sco1_no_setting_is_changed_and_the_scope_is_left_as_found(rig):
    before = rig.bench.scope.settings()
    was_running = rig.bench.scope.running
    rig.bench.scope.sent.clear()
    rig.scan().run()
    setters = [c for c in rig.bench.scope.writes
               if c.startswith((":CHAN", ":TIM", ":ACQ", ":TRIG")) and c != ":TRIG:MODE SINGLE"]
    assert setters == []
    rig.scope.close()
    after = rig.bench.scope.settings()
    assert after["ch"] == before["ch"] and after["tdiv"] == before["tdiv"] and after["rlen"] == before["rlen"]
    assert after["trig"] == before["trig"], "never left in SINGLE"
    assert rig.bench.scope.ren, "front panel back in local"
    assert was_running is False or rig.bench.scope.running


def test_sco6_a_changed_setting_pauses_before_the_first_trace_of_the_point(rig):
    def change(kind, d):
        if at(0, 2, 3)(kind, d) or (kind == "point" and d.point == 2):
            rig.bench.scope.ch[1]["vdiv"] = 1.0
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            seen.append(d)
            rig.last.stop()
            rig.last.finish()
    seen = []
    s = rig.scan(rig.plan(passes="f"), on_event=lambda k, d: (once_change(k, d), react(k, d)))
    once_change = once(change)
    s.run()
    assert seen and seen[0].fault == "changed" and seen[0].point_i == 2 and seen[0].trace_i == 0
    assert seen[0].changes == ("CH1 scale 500 mV/div → 1 V/div",)
    assert "The scope's settings changed at point 3." in seen[0].message


def test_flt2_check_again_resumes_without_a_note_once_the_setting_is_back(rig):
    def change(kind, d):
        if kind == "point" and d.point == 2:
            rig.bench.scope.ch[1]["vdiv"] = 1.0
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            rig.bench.scope.ch[1]["vdiv"] = 0.5
            rig.last.check_again()
    ch = once(change)
    s = rig.scan(rig.plan(passes="f"), on_event=lambda k, d: (ch(k, d), react(k, d)))
    s.run()
    assert s.state == "done" and {p["setup"] for p in rig.rows("points.csv")} == {"1"}
    assert not [e for e in rig.rows("events.csv") if e["event"] == "setup change"]


def test_flt2_continue_with_new_settings_numbers_the_setup_and_notes_the_change(rig):
    def change(kind, d):
        if kind == "point" and d.point == 2:
            rig.bench.scope.ch[1]["vdiv"] = 1.0
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            rig.last.continue_new()
    ch = once(change)
    s = rig.scan(rig.plan(passes="f"), on_event=lambda k, d: (ch(k, d), react(k, d)))
    s.run()
    pts = rig.rows("points.csv")
    assert [p["setup"] for p in pts[:3]] == ["1", "1", "2"] and pts[-1]["setup"] == "2"
    assert [e["detail"] for e in rig.rows("events.csv") if e["event"] == "setup change"] == \
        ["CH1 scale 500 mV/div → 1 V/div"]
    meta = json.loads((s.writer.folder / "scan.json").read_text(encoding="utf-8"))
    assert [x["number"] for x in meta["setups"]] == [1, 2]


def test_sco6_what_counts_as_a_change(rig):
    a = rig.scope.setup()
    rig.bench.scope.trig["level"] = 0.7
    rig.bench.scope.tdiv = 5e-6
    rig.bench.scope.ch[3]["display"] = True
    b = rig.scope.setup()
    assert setup_changes(a, b, (1, 2)) == ["Timebase 2 µs/div → 5 µs/div", "Trigger level 500 mV → 700 mV"]
    assert setup_changes(a, a, (1, 2)) == []


def test_sco5_auto_trigger_scans_use_the_auto_cycle_and_never_arm_single(make_rig):
    rig = make_rig(trig_mode="AUTO")
    s = rig.scan(rig.plan(passes="f"))
    s.run()
    assert s.state == "done" and s.auto and rig.events[-1][1].auto_trigger
    assert ":TRIG:MODE SINGLE" not in rig.bench.scope.sent
    assert len(rig.rows("index.csv")) == 33


# ---- STP: stop and pause ----------------------------------------------------------------------------------
def test_stp1_stop_acts_at_once_and_resume_measures_the_point_again(rig):
    def stop(kind, d):
        if at(0, 4, 2)(kind, d):
            rig.last.stop()
            rig.last.resume()
            return True
    s = rig.scan(rig.plan(passes="f"), on_event=once(stop))
    s.run()
    assert s.state == "done" and "stopped" in rig.states()
    idx = rig.rows("index.csv")
    assert len(idx) == 35, "the 2 traces of the stopped point stay on disk"
    dropped = [r for r in idx if r["kept"] == "0"]
    assert [r["point"] for r in dropped] == ["5", "5"]
    pts = rig.rows("points.csv")
    assert len(pts) == 11 and pts[4]["status"] == "redone" and pts[4]["traces"] == "3"
    assert (pts[4]["first_trace"], pts[4]["last_trace"]) == ("15", "17")
    assert rig.bench.stage.moves[4:7] == [80.0, 80.5, 80.0], \
        "the resume approaches the point again in the scan direction"


def test_stp1_stop_while_moving_sends_sstp(rig):
    def stop(kind, d):
        if kind == "progress" and d.state == "approach" and d.position is not None and d.position < 135:
            rig.last.stop()
            rig.last.finish()
            return True
    s = rig.scan(rig.plan(passes="f"), on_event=once(stop))
    s.run()
    assert s.state == "finished" and "SSTP 0" in rig.bench.stage.sent
    assert 100.0 < rig.bench.stage.pos < 140.0 and not rig.bench.stage.moving


def test_stp2_finish_closes_the_files_with_status_stopped(rig):
    def stop(kind, d):
        if at(0, 3, 1)(kind, d):
            rig.last.stop()
            rig.last.finish()
            return True
    s = rig.scan(rig.plan(passes="f"), on_event=once(stop))
    s.run()
    meta = json.loads((s.writer.folder / "scan.json").read_text(encoding="utf-8"))
    assert s.state == "finished" and meta["status"] == "stopped"
    assert len(rig.rows("points.csv")) == 3 and (s.writer.folder / "curve.txt").exists()


def test_seq9_a_stop_in_pass_2_resumes_in_pass_2_at_the_same_point(rig):
    def stop(kind, d):
        if at(1, 3, 1)(kind, d):
            rig.last.stop()
            rig.last.resume()
            return True
    s = rig.scan(on_event=once(stop))
    s.run()
    pts = rig.rows("points.csv")
    assert len(pts) == 22 and (pts[14]["pass"], pts[14]["point"], pts[14]["status"]) == ("2", "4", "redone")


def test_stp3_pause_lets_the_point_finish_and_holds_before_the_next(rig):
    seen = []

    def pause(kind, d):
        if at(0, 2, 1)(kind, d):
            rig.last.pause()
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "paused":
            seen.append((d.pass_i, d.point_i, d.trace_i, len(rig.last.points[0])))
            rig.last.resume()
    p = once(pause)
    s = rig.scan(rig.plan(passes="f"), on_event=lambda k, d: (p(k, d), react(k, d)))
    s.run()
    assert seen == [(0, 3, 0, 3)], "paused before point 4, with point 3 complete"
    assert s.state == "done" and all(r["kept"] == "1" for r in rig.rows("index.csv"))
    assert rig.bench.scope.ren, "while paused the front panel is handed back (SCO-3)"


def test_stp4_pausing_shows_and_can_be_cancelled(rig):
    flags = []

    def pause(kind, d):
        if at(0, 2, 1)(kind, d):
            rig.last.pause()
            flags.append(rig.last.snapshot().pausing)
            rig.last.pause(False)
            flags.append(rig.last.snapshot().pausing)
            return True
    s = rig.scan(rig.plan(passes="f"), on_event=once(pause))
    s.run()
    assert flags == [True, False] and "paused" not in rig.states()


def test_stp3_pause_at_the_turnaround_holds_before_point_1_of_pass_2(rig):
    seen = []

    def pause(kind, d):
        if at(0, 10, 1)(kind, d):
            rig.last.pause()
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "paused":
            seen.append((d.pass_i, d.point_i))
            rig.last.resume()
    p = once(pause)
    rig.scan(on_event=lambda k, d: (p(k, d), react(k, d))).run()
    assert seen == [(1, 0)]


# ---- FLT: problems pause the scan ------------------------------------------------------------------------------
def test_flt1_no_trigger_pauses_and_retry_keeps_the_traces_so_far(rig):
    seen = []

    def laser_off(kind, d):
        if at(0, 1, 2)(kind, d):
            rig.bench.scope.laser_on = False
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            seen.append(d)
            rig.bench.scope.laser_on = True
            rig.last.retry()
    off = once(laser_off)
    s = rig.scan(rig.plan(passes="f", wait=2), on_event=lambda k, d: (off(k, d), react(k, d)))
    t0 = rig.clock.t
    s.run()
    assert len(seen) == 1 and seen[0].fault == "notrigger" and seen[0].trace_i == 2
    assert seen[0].message.startswith("No trigger at point 2 of 11 (95.000 mm). The scope hasn't "
                                      "triggered for 2 s.")
    assert "2 of 3 traces of this point are saved" in seen[0].message
    assert rig.clock.t - t0 > 2, "it waited the trigger wait"
    assert s.state == "done" and len(rig.rows("index.csv")) == 33
    assert all(r["kept"] == "1" for r in rig.rows("index.csv"))
    assert rig.bench.stage.moves.count(95.0) == 1, "the stage is not moved by a problem"


def test_flt1_skip_writes_the_point_as_skipped_and_moves_on(rig):
    def laser_off(kind, d):
        if at(0, 1, 1)(kind, d):
            rig.bench.scope.laser_on = False
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            rig.bench.scope.laser_on = True
            rig.last.skip()
    off = once(laser_off)
    s = rig.scan(rig.plan(passes="f", wait=2), on_event=lambda k, d: (off(k, d), react(k, d)))
    s.run()
    pts = rig.rows("points.csv")
    assert s.state == "done" and len(pts) == 11 and pts[1]["status"] == "skipped" and pts[1]["T_ratio"] == ""
    assert [r["kept"] for r in rig.rows("index.csv") if r["point"] == "2"] == ["0"]
    assert len(curves(s.points[0], {1: "oa", 2: "ca"}).position) == 10


def test_flt4_a_stage_that_is_not_at_the_point_pauses_and_retry_moves_again(rig):
    seen = []

    def stall(kind, d):
        if kind == "point" and d.point == 2:
            rig.bench.stage.stuck_at = 91.3
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            seen.append(d)
            rig.bench.stage.stuck_at = None
            rig.last.retry()
    st = once(stall)
    s = rig.scan(rig.plan(passes="f"), on_event=lambda k, d: (st(k, d), react(k, d)))
    s.run()
    assert seen[0].fault == "notatpoint"
    assert seen[0].message == ("The stage is at 91.300 mm, not at 90.000 mm. Check that nothing blocks "
                               "the stage, then retry the move.")
    assert s.state == "done" and float(rig.rows("points.csv")[2]["position_mm"]) == 90.0


def test_flt3_a_scope_that_stops_answering_pauses_naming_the_device(rig):
    seen = []

    def unplug(kind, d):
        if at(0, 2, 1)(kind, d):
            rig.bench.scope.silent = True
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            seen.append(d)
            rig.bench.scope.silent = False
            rig.last.reconnect()
        elif kind == "progress" and d.state == "stopped" and seen:
            rig.last.resume()
    un = once(unplug)
    s = rig.scan(rig.plan(passes="f"), on_event=lambda k, d: (un(k, d), react(k, d)))
    s.run()
    assert seen[0].fault == "device" and seen[0].device == "scope"
    assert seen[0].message.startswith("The scope isn't responding.")
    assert "Point 3 is measured again." in seen[0].message
    assert rig.bench.scope.cleared >= 2, "one retry after recover() before giving up (CON-4)"
    assert s.state == "done" and rig.rows("points.csv")[2]["status"] == "redone"


def test_con4_one_timeout_is_retried_after_recover_without_pausing(rig):
    def glitch(kind, d):
        if at(0, 2, 1)(kind, d):
            rig.bench.scope.timeouts = 1
            return True
    s = rig.scan(rig.plan(passes="f"), on_event=once(glitch))
    s.run()
    assert s.state == "done" and "fault" not in rig.states()


def test_flt5_low_disk_pauses_after_the_current_trace(rig):
    seen = []

    def fill(kind, d):
        if at(0, 1, 1)(kind, d):
            rig.free = 0.5e9
            return True

    def react(kind, d):
        if kind == "progress" and d.state == "fault":
            seen.append(d)
            rig.free = 5e11
            rig.last.resume()
    f = once(fill)
    s = rig.scan(rig.plan(passes="f"), on_event=lambda k, d: (f(k, d), react(k, d)))
    s.run()
    assert seen[0].fault == "disk" and seen[0].message.startswith("Less than 1 GB free on ")
    assert s.state == "done" and len(rig.rows("index.csv")) == 33


def test_flt6_clipping_is_flagged_and_does_not_pause(rig):
    rig.bench.scope.ch[2]["position"] = 4.0         # CH2's pulse now runs off the top of the screen
    s = rig.scan(rig.plan(passes="f"))
    s.run()
    assert s.state == "done" and "fault" not in rig.states()
    pts = rig.rows("points.csv")
    assert all(p["CH2_clipped"] == "3" and p["CH1_clipped"] == "0" for p in pts)
    assert all(r["CH2_clipped"] == "1" for r in rig.rows("index.csv"))
    assert s.points[0][0].any_clipped
    assert [e for e in rig.rows("events.csv") if e["event"] == "clip"]


def test_w10_a_scan_with_no_channel_on_does_not_start(rig):
    rig.bench.scope.ch[1]["display"] = rig.bench.scope.ch[2]["display"] = False
    s = rig.scan()
    s.run()
    assert s.state == "failed" and s.message.startswith("Switch on at least one channel on the scope.")
    assert rig.bench.stage.moves == []


def test_dat6_a_scan_does_not_start_on_a_nearly_full_disk_w12(rig):
    rig.free = 1.5e9
    s = rig.scan()
    s.run()
    assert s.state == "failed" and "at least 2 GB must be free to start" in s.message
    assert rig.bench.stage.moves == [] and not list(rig.root.glob("*-test"))


def test_seq8_a_changed_note_is_saved_as_an_event(rig):
    def note(kind, d):
        if at(0, 1, 1)(kind, d):
            rig.last.set_notes("ND filter 0.3 added")
            return True
    s = rig.scan(rig.plan(passes="f"), on_event=once(note))
    s.run()
    assert [e["detail"] for e in rig.rows("events.csv") if e["event"] == "note"] == ["ND filter 0.3 added"]
    assert json.loads((s.writer.folder / "scan.json").read_text(encoding="utf-8"))["notes"] == "ND filter 0.3 added"


def test_z11_the_signal_settings_are_used_and_recorded(rig):
    s = rig.scan(rig.plan(passes="f"), signal=SignalConfig("peak", gate=(0.0, 4e-6), baseline=True, norm_k=2))
    s.run()
    meta = json.loads((s.writer.folder / "scan.json").read_text(encoding="utf-8"))
    assert meta["signal"] == {"measure": "peak", "gate_s": [0.0, 4e-6], "baseline": True, "normalise_points": 2}
    assert meta["roles"] == {"CH1": "Open aperture", "CH2": "Closed aperture"}
    assert 1.0 < float(rig.rows("points.csv")[0]["CH1_signal"]) < 2.0
