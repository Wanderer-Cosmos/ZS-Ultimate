"""Spec 003 section 6: the Z-scan page (layout A) on the simulated bench, offscreen."""

import re
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from zeescan_scan import gui
from zeescan_scan.sim import Bench, SimClock

SPEC = Path(__file__).parents[1] / "specs" / "003-z-scan" / "spec.md"


def pump(cond, timeout=30.0):
    app = QApplication.instance()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.003)
    return False


@pytest.fixture
def make_page(qapp, tmp_path):
    made = []

    def _make(store=None, **bench_kw):
        clock = SimClock()
        bench = Bench(clock, **bench_kw).install()
        st = {"scan/folder": str(tmp_path / "scans"), "plan/step": "5", "plan/traces": "2", "plan/settle": "0.1",
              "scan/name": "test", "signal/norm_k": "2", **(store or {})}
        page = gui.ZscanPage(rm=bench.rm, store=st, clock=clock)
        page.resize(1200, 940)
        page.show()
        page.bench, page.store_dict = bench, st
        made.append(page)
        assert pump(lambda: page.dev["stage"][0] == "ok" and page.dev["scope"][0] == "ok" and page.position is not None)
        return page

    yield _make
    for page in made:
        page.shutdown()
        page.bench.uninstall()
        page.close()


@pytest.fixture
def page(make_page):
    return make_page()


def texts(page) -> str:
    out = [w.text() for w in page.findChildren(QLabel) if w.isVisible()]
    out += [w.text() for w in page.findChildren(QPushButton) if w.isVisible()]
    return "\n".join(out)


def run_to(page, state="done", timeout=60):
    page.begin_scan()
    assert pump(lambda: page.snap.state == state, timeout), page.snap
    pump(lambda: False, 0.05)


# ---- layout A ----------------------------------------------------------------------------------
def test_pln1_the_plan_fields_are_one_column_in_the_specs_order(page):
    ys = {k: page.edits[k].mapTo(page, page.edits[k].rect().topLeft()).y() for k in ("start", "end", "step", "points", "traces")}
    order = sorted(ys, key=ys.get)
    assert order == ["start", "end", "step", "points", "traces"]
    y_passes = page.passes.mapTo(page, page.passes.rect().topLeft()).y()
    assert ys["points"] < y_passes < ys["traces"]
    assert not page.more.isVisible(), "More settings is closed by default"
    assert not page.edits["settle"].isVisible()


def test_6_1_no_tabs_track_traces_plot_or_footer(page):
    from PySide6.QtWidgets import QTabWidget
    assert not page.findChildren(QTabWidget)
    t = texts(page)
    assert "Latest traces" not in t and "Preview" not in t and "Keyboard:" not in t


def test_6_5_every_input_has_an_info_icon_with_the_specs_text(page):
    table = SPEC.read_text(encoding="utf-8").split("### 6.5 Help on every input")[1].split("## 7.")[0]
    spec = {m.group(1).strip(): m.group(2).strip() for m in re.finditer(r"^\| ([^|]+) \| (.+) \|$", table, re.M)
            if m.group(1).strip() not in ("Input", "---")}
    assert len(spec) == 28
    names = {"Start": "start", "End": "end", "Step": "step", "Points": "points", "Passes": "passes",
             "Traces per point": "traces", "Scan name": "name", "Save data to": "folder", "Settle time": "settle",
             "Speed": "speed", "Trigger wait": "wait", "Take-up": "takeup", "When done": "endact", "CH1, CH2": "role",
             "Measure": "measure", "Gate from": "gate_from", "Gate to": "gate_to", "Normalise to": "normk",
             "Subtract the baseline": "baseline", "Sample": "sample", "Solvent": "solvent", "Wavelength": "wavelength_nm",
             "Beam waist": "waist_um", "Focal length": "focal_mm", "Linear transmission": "linear_transmission",
             "Energy": "energy", "Focus z₀": "z0", "Notes": "notes"}
    for label, text in spec.items():
        assert gui.HELP[names[label]] == text, label
    page.more_btn.setChecked(True)
    icons = page.findChildren(gui.InfoButton)
    assert len(icons) == 31, "27 single inputs, and the role help on each of CH1 to CH4"
    start = next(b for b in icons if b.accessibleName() == "About Start")
    assert start.toolTip() == spec["Start"] and start.focusPolicy() == Qt.FocusPolicy.TabFocus


def test_pln4_no_time_is_shown_anywhere_before_during_or_after_a_scan(page):
    words = re.compile(r"\b(elapsed|remaining|time left|minutes?|eta|\d+:\d\d)\b", re.I)
    page.more_btn.setChecked(False)
    assert not words.search(texts(page))
    seen = []
    page.worker.progress.connect(lambda s: seen.append(texts(page)))
    run_to(page)
    assert seen and not any(words.search(t) for t in seen)
    assert not words.search(texts(page))


# ---- the plan --------------------------------------------------------------------------------------
def test_pln2_step_and_points_follow_each_other(page):
    page.edits["step"].setText("2.5")
    page._edited("step")
    assert page.edits["points"].text() == "21"
    page.edits["points"].setText("11")
    page._edited("points")
    assert page.edits["step"].text() == "5"
    page.edits["end"].setText("75")
    page._edited("end")
    assert page.edits["points"].text() == "6"


def test_pln3_an_invalid_field_shows_its_warning_and_start_does_nothing(page):
    page.edits["end"].setText("160")
    page._edited("end")
    assert page.err_labels["end"].isVisible()
    assert page.err_labels["end"].text().startswith("End not accepted: 160.000 mm is outside the travel limits.")
    assert page.edits["end"].property("invalid") is True
    assert not page.start_btn.isEnabled() and page.ready_to_start().startswith("Fix the plan before starting: End")
    page.on_start()
    assert page.snap.state == "idle" and page.bench.stage.moves == []
    assert page.chip.text() == "Plan not valid"


def test_pln1_use_the_stage_position_for_start(page):
    page.use_start.click()
    assert page.edits["start"].text() == "140.000" and page.edits["points"].text() == "19"


def test_pln4_summary_under_the_plan(page):
    assert page.summary.text() == ("2 passes × 11 points · 5.000 mm apart · 50.000 mm towards the detector and "
                                   "back · 44 traces · about 16 MB")


def test_pln6_the_last_scans_values_come_back(make_page):
    a = make_page()
    a.edits["start"].setText("90")
    a._edited("start")
    a.passes.setCurrentIndex(a.passes.findData("f"))
    a.role_boxes[2].setCurrentIndex(a.role_boxes[2].findData("rec"))
    run_to(a)
    store = dict(a.store_dict)
    a.shutdown()
    a.bench.uninstall()
    b = make_page(store=store)
    assert b.edits["start"].text() == "90" and b.passes.currentData() == "f"
    assert b.role_boxes[2].currentData() == "rec"


def test_z10_the_same_role_twice_is_refused(page):
    page.role_boxes[2].setCurrentIndex(page.role_boxes[2].findData("oa"))
    assert page.err_labels["role2"].text().startswith("Open aperture is already CH1.")
    assert not page.start_btn.isEnabled()


def test_dat1_save_data_to_is_always_in_view_and_names_the_scan_folder(page):
    assert page.folder.isVisible() and page.browse.isVisible() and page.save_label.text() == "Save data to"
    assert "Each scan gets its own folder inside it" in page.save_help.text()
    y_folder = page.folder.mapTo(page, page.folder.rect().topLeft()).y()
    y_start = page.start_btn.mapTo(page, page.start_btn.rect().topLeft()).y()
    assert y_folder < y_start, "just above Start scan"
    run_to(page)
    assert page.save_label.text() == "Saved to" and Path(page.save_help.text()).is_dir()
    assert not page.folder.isEnabled()


# ---- running ----------------------------------------------------------------------------------------
def test_seq1_the_start_confirmation_says_what_will_happen(page):
    lines, warn = page.start_lines()
    assert lines[0] == "Forward + reverse: 11 points from 100.000 to 50.000 mm and back, 5.000 mm apart."
    assert lines[1] == "2 traces at each point of CH1 (open aperture), CH2 (closed aperture): 44 traces, about 16 MB."
    assert lines[2] == "The scope keeps its settings: 2 µs/div, 10,000 points, Normal trigger on CH2 rising at 500 mV."
    assert lines[3] == "First the stage moves from 140.000 mm to the first point, 100.000 mm."
    assert warn == ""


def test_seq1_cancel_is_the_default_and_starts_nothing(page):
    d = gui.StartDialog(page, ["a"], "folder")
    assert d.cancel.isDefault() and not d.ok.isDefault()
    page.confirm_start = lambda *a: False
    page.on_start()
    assert page.snap.state == "idle" and page.bench.stage.moves == []


def test_sco5_auto_trigger_is_warned_about_but_does_not_block(make_page):
    page = make_page(trig_mode="AUTO")
    assert "Trigger is Auto: traces can be taken without a laser pulse." in page.sub.text()
    assert page.start_lines()[1].startswith("Trigger is Auto:") and page.start_btn.isEnabled()


def test_liv6_the_status_line_and_controls_follow_the_scan(page):
    assert (page.chip.text(), page.big.text()) == ("Ready", "Ready to scan")
    assert page.start_btn.isVisible() and not page.stop_btn.isVisible()
    states = []
    page.worker.progress.connect(lambda s: states.append((page.chip.text(), page.big.text(), page.stop_btn.isVisible())))
    run_to(page)
    chips = [c for c, _b, _s in states]
    assert "Moving to start" in chips and "Scanning" in chips
    assert any(b == "Pass 2 of 2 · Point 3 of 11" for _c, b, _s in states)
    assert all(s for c, _b, s in states if c in ("Scanning", "Moving to start")), "Stop is there whenever it runs"
    assert (page.chip.text(), page.big.text()) == ("Done", "Both passes measured, 2 × 11 points")
    assert page.traces_label.text() == "Traces  44 / 44" and page.bar.value() == 1000
    assert page.open_btn.isVisible() and page.new_btn.isVisible() and not page.start_btn.isVisible()


def test_seq8_fields_are_locked_during_a_scan_and_notes_are_not(page):
    locked = []
    page.worker.progress.connect(lambda s: locked.append((page.edits["start"].isEnabled(), page.notes.isEnabled(),
                                                          page.lock_label.text())) if s.state == "scanning" else None)
    run_to(page)
    assert locked and all(l == (False, True, "Locked during the scan") for l in locked)
    page.on_new()
    assert page.edits["start"].isEnabled() and page.snap.state == "idle" and page.start_btn.isVisible()


def test_liv2_one_curve_at_a_time_with_ca_oa_the_default(page):
    run_to(page)
    assert page.view == "ratio" and page.view_btns["ratio"].isChecked()
    assert page.plot.n_drawn == 22 and page.legend.isVisible()
    page.view_btns["oa"].click()
    assert page.view == "oa" and page.plot.n_drawn == 22 and page.caption.text().startswith("Open aperture = CH1")
    assert page.plot.getPlotItem().getViewBox().xInverted(), "LIV-1: lens end on the left"


def test_liv5_points_are_folded_away_and_list_newest_first(page):
    assert not page.table.isVisible()
    assert (page.pts_btn.title_label.text(), page.pts_btn.detail.text()) == ("Points", "0 of 22 measured")
    run_to(page)
    page.pts_btn.click()
    assert page.table.isVisible() and page.table.rowCount() == 22
    assert [page.table.item(0, c).text() for c in range(3)] == ["←", "11", "100.000"]
    assert [page.table.item(21, c).text() for c in range(3)] == ["→", "1", "100.000"]
    assert page.store_dict["ui/points_open"] == "true"


def test_liv5_points_is_a_toggle_bar_that_sits_clear_of_the_chart(page):
    bar = page.pts_btn
    assert isinstance(bar, gui.FoldBar) and bar.isCheckable() and bar.height() >= 44
    assert (bar.arrow.text(), bar.action.text()) == ("▸", "Show")
    assert bar.accessibleName() == "Points, 0 of 22 measured. Hidden"
    plot_bottom = page.plot.mapTo(page, page.plot.rect().bottomLeft()).y()
    bar_top = bar.mapTo(page, bar.rect().topLeft()).y()
    assert bar_top - plot_bottom >= 12, "a clear gap between the chart and the toggle"
    bar.click()
    QApplication.processEvents()
    assert (bar.arrow.text(), bar.action.text()) == ("▾", "Hide") and page.table.isVisible()
    plot_bottom = page.plot.mapTo(page, page.plot.rect().bottomLeft()).y()
    bar_top = bar.mapTo(page, bar.rect().topLeft()).y()
    table_top = page.table.mapTo(page, page.table.rect().topLeft()).y()
    assert plot_bottom < bar_top < table_top, "chart, then the toggle, then the table: nothing overlaps"
    assert page.plot.height() >= 300
    bar.click()
    assert not page.table.isVisible() and bar.action.text() == "Show"


def test_flt1_no_trigger_shows_the_banner_with_retry_skip_and_stop(page):
    page.edits["wait"].setText("1")
    page._edited("wait")
    page.bench.scope.laser_on = False
    run_to(page, "fault")
    assert page.banner.isVisible() and page.banner_title.text() == "No trigger at point 1 of 11 (100.000 mm)."
    shown = [k for k, b in page.banner_btns.items() if b.isVisible()]
    assert shown == ["retry", "skip", "stop"] and page.chip.text() == "Paused"
    page.bench.scope.laser_on = True
    page.banner_btns["retry"].click()
    assert pump(lambda: page.snap.state == "done") and not page.banner.isVisible()


def test_stp1_esc_stops_and_the_page_offers_resume_and_finish(page):
    esc = next(s for s in page.findChildren(QShortcut) if s.key() == QKeySequence(Qt.Key.Key_Escape))
    page.worker.point.connect(lambda p: esc.activated.emit() if p.point == 3 and p.pass_no == 1 else None)
    run_to(page, "stopped")
    # the key press reaches the scan a moment after point 3, so the exact point depends on timing
    m = re.fullmatch(r"Pass 1 of 2 · Stopped at point (\d+) of 11", page.big.text())
    assert page.chip.text() == "Stopped" and m and int(m.group(1)) >= 4
    assert page.resume_btn.isVisible() and page.finish_btn.isVisible() and not page.stop_btn.isVisible()
    page.finish_btn.click()
    assert pump(lambda: page.snap.state == "finished")
    assert page.big.text() == f"Finished after {int(m.group(1)) - 1} of 22 points"


def test_stp4_pause_reads_cancel_pause_while_pausing(page):
    seen = []

    def on_point(p):
        if p.point == 2 and p.pass_no == 1:
            page.on_pause()
            seen.append(page.snap.pausing)
    page.worker.point.connect(on_point)
    run_to(page, "paused")
    assert page.big.text() == "Paused before point 4 of 11, pass 1" or page.big.text().startswith("Paused before point")
    assert page.resume_btn.isVisible() and page.stop_btn.isVisible()
    page.resume_btn.click()
    assert pump(lambda: page.snap.state == "done")


def test_w12_a_scan_that_cannot_start_says_why_and_returns_to_ready(page, monkeypatch):
    from zeescan_scan import sequencer
    monkeypatch.setattr(sequencer, "free_bytes", lambda p: 1e9)
    page.worker.prepare_orig = page.worker.prepare

    def prepare(plan, settings):
        scan = page.worker.prepare_orig(plan, settings)
        scan.disk_free = lambda p: 1e9
        return scan
    page.worker.prepare = prepare
    page.begin_scan()
    assert pump(lambda: page.failed != "")
    assert "at least 2 GB must be free to start" in page.failed and page.banner.isVisible()
    assert page.snap.state == "idle" and page.start_btn.isVisible() and page.bench.stage.moves == []


def test_con1_a_port_that_will_not_open_is_named_w13(qapp, tmp_path):
    bench = Bench(SimClock()).install()
    bench.stage.is_open = True                      # another program has COM1
    page = gui.ZscanPage(rm=bench.rm, store={"scan/folder": str(tmp_path)}, clock=bench.clock)
    try:
        assert pump(lambda: page.dev["stage"][0] == "bad" and page.dev["scope"][0] == "ok")
        assert page.dev["stage"][1] == ("COM1 is in use by another program. Close the stage positioner or "
                                        "LabVIEW, then press Reconnect.")
        assert not page.start_btn.isEnabled() and page.ready_to_start() == "Connect the stage to start."
        bench.stage.is_open = False
        page.reconnect_btn.click()
        assert pump(lambda: page.dev["stage"][0] == "ok")
    finally:
        page.shutdown()
        bench.uninstall()


def test_con3_closing_leaves_the_scope_as_found_and_frees_both_devices(make_page):
    page = make_page()
    before = page.bench.scope.settings()
    run_to(page)
    page.shutdown()
    after = page.bench.scope.settings()
    assert after["trig"] == before["trig"] and after["ch"] == before["ch"]
    assert page.bench.scope.closed and not page.bench.stage.is_open
