"""Spec 003 section 5.11 (NAV): the lab window, with both existing windows on the simulators."""

import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QFrame

from zeescan_scan import shell
from zeescan_scan.sim import Bench, SimClock
from zeescan_scope import gui as scope_gui
from zeescan_stage import gui as stage_gui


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
def make_lab(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(scope_gui.QSettings, "setValue", lambda self, k, v: None)   # leave the lab PC's settings
    made = []

    def _make(store=None, **bench_kw):
        clock = SimClock()
        bench = Bench(clock, **bench_kw).install()
        st = {"scan/folder": str(tmp_path / "scans"), "plan/step": "5", "plan/traces": "2", "plan/settle": "0.1",
              "scan/name": "test", "signal/norm_k": "2", **(store or {})}
        win = shell.LabWindow(rm=bench.rm, store=st, clock=clock)
        win.resize(1440, 960)
        win.show()
        win.bench, win.store_dict = bench, st
        win.confirm_close = lambda: True
        made.append(win)
        return win

    yield _make
    for win in made:
        win.close()
        win.bench.uninstall()


@pytest.fixture
def lab(make_lab):
    win = make_lab()
    assert pump(lambda: zscan_ready(win))
    return win


def zscan_ready(win) -> bool:
    z = win.zscan
    return z.dev["stage"][0] == "ok" and z.dev["scope"][0] == "ok" and z.position is not None


def scope_up(win) -> bool:
    w = win.windows["scope"]
    return w is not None and w.setup is not None


def stage_up(win) -> bool:
    w = win.windows["stage"]
    return w is not None and w.connected_ok and w.position is not None


def start_scan(win, until="scanning"):
    win.zscan.begin_scan()
    assert pump(lambda: win.zscan.snap.state == until)


# ---- NAV-1, NAV-2: pages and the bar -----------------------------------------------------------------
def test_nav1_opens_on_the_z_scan_page_the_first_time(lab):
    assert lab.page == "zscan" and lab.stack.currentWidget() is lab.zscan
    assert lab.windows == {"scope": None, "stage": None}, "the other windows are created when first shown"


def test_nav1_the_existing_windows_are_embedded_unchanged(lab):
    lab.show_page("scope")
    assert pump(lambda: scope_up(lab))
    win = lab.windows["scope"]
    assert type(win) is scope_gui.MainWindow and win.parent() is lab.holders["scope"]
    assert not win.isWindow() and lab.stack.currentWidget() is lab.holders["scope"]
    lab.show_page("stage")
    assert pump(lambda: stage_up(lab))
    assert type(lab.windows["stage"]) is stage_gui.MainWindow and not lab.windows["stage"].isWindow()


def test_nav2_the_bar_lists_oscilloscope_stage_then_z_scan_with_titles_only(lab):
    assert shell.PAGES == ("scope", "stage", "zscan")
    ys = [lab.nav.rows[n].y() for n in shell.PAGES]
    assert ys == sorted(ys) and len(set(ys)) == 3
    assert [lab.nav.rows[n].text().strip() for n in shell.PAGES] == ["Oscilloscope", "Stage", "Z-scan"]
    assert lab.nav.width() == 240 and lab.nav.rows["zscan"].isChecked()


def test_nav2_the_menu_button_collapses_the_bar_to_a_rail_and_it_is_remembered(make_lab):
    lab = make_lab()
    lab.nav.menu.click()
    assert lab.nav.width() == 72 and not lab.nav.title.isVisible()
    assert [lab.nav.rows[n].text() for n in shell.PAGES] == ["Scope", "Stage", "Z-scan"]
    assert lab.nav.menu.accessibleName() == "Expand the navigation bar"
    assert lab.store_dict["ui/nav_open"] == "false"
    again = make_lab(store=dict(lab.store_dict))
    assert again.nav.width() == 72


def test_nav1_the_last_page_used_comes_back(make_lab):
    lab = make_lab()
    lab.show_page("stage")
    assert pump(lambda: stage_up(lab))
    store = dict(lab.store_dict)
    lab.close()
    again = make_lab(store=store)
    assert again.page == "stage" and pump(lambda: stage_up(again))


def test_key1_ctrl_1_2_3_follow_the_bars_order(lab):
    keys = {s.key().toString(): s for s in lab.findChildren(QShortcut) if s.parent() is lab}
    keys["Ctrl+2"].activated.emit()
    assert lab.page == "stage"
    keys["Ctrl+1"].activated.emit()
    assert lab.page == "scope"
    keys["Ctrl+3"].activated.emit()
    assert lab.page == "zscan"


# ---- NAV-3: status in words ------------------------------------------------------------------------------
def test_nav3_the_status_is_only_the_rows_tooltip(lab):
    assert lab.status("zscan") == "Ready"
    assert lab.status("scope") == "GPIB0::7 is with Z-scan" and lab.status("stage") == "COM1 is with Z-scan"
    lab._refresh()
    assert lab.nav.rows["stage"].toolTip() == "Stage: COM1 is with Z-scan"
    assert lab.nav.rows["stage"].text().strip() == "Stage", "no status on the bar itself"
    lab.show_page("stage")
    assert pump(lambda: stage_up(lab))
    assert lab.status("stage") == "Ready, 140.000 mm"
    assert lab.status("scope") == "GPIB0::7 is with Z-scan", "only the stage was handed over"


# ---- NAV-4: one page per device ---------------------------------------------------------------------------
def test_nav4_showing_a_page_gives_it_its_device_and_the_other_keeps_running(lab):
    assert lab.owner == {"com": "zscan", "gpib": "zscan"}
    lab.show_page("scope")
    assert pump(lambda: scope_up(lab))
    assert lab.owner == {"com": "zscan", "gpib": "scope"}
    assert lab.zscan.dev["scope"][0] != "ok" and lab.zscan.dev["stage"][0] == "ok"
    lab.show_page("stage")
    assert pump(lambda: stage_up(lab))
    assert lab.owner == {"com": "stage", "gpib": "scope"}
    assert lab.windows["scope"] is not None and not lab.bench.scope.closed, "the scope page keeps its device"


def test_nav4_showing_z_scan_closes_both_windows_and_connects_both_devices(lab):
    lab.show_page("scope")
    assert pump(lambda: scope_up(lab))
    lab.show_page("stage")
    assert pump(lambda: stage_up(lab))
    lab.show_page("zscan")
    assert lab.windows == {"scope": None, "stage": None}
    assert pump(lambda: zscan_ready(lab)) and lab.owner == {"com": "zscan", "gpib": "zscan"}


def test_nav4_the_scope_window_restores_the_scope_when_it_gives_it_up(lab):
    before = lab.bench.scope.trig["mode"]
    lab.show_page("scope")
    assert pump(lambda: scope_up(lab))
    lab.show_page("zscan")
    assert lab.bench.scope.trig["mode"] == before and lab.bench.scope.ren, "spec 002 CON-2: restored, local"


# ---- NAV-5: busy pages are asked first -----------------------------------------------------------------------
def test_nav5_a_recording_scope_is_not_taken_without_asking(lab):
    lab.show_page("scope")
    assert pump(lambda: scope_up(lab))
    lab.windows["scope"].recording = True
    asked = []
    lab.ask = lambda title, text, keep, take: asked.append((title, keep, take)) or False
    lab.show_page("zscan")
    assert asked == [("The oscilloscope is recording", "Keep recording", "Stop recording and open Z-scan")]
    assert lab.page == "scope" and lab.windows["scope"] is not None
    lab.ask = lambda *a: True
    lab.show_page("zscan")
    assert lab.page == "zscan" and lab.windows["scope"] is None


def test_nav5_a_moving_stage_is_stopped_first_because_closing_the_page_would_not(lab):
    lab.show_page("stage")
    assert pump(lambda: stage_up(lab))
    win = lab.windows["stage"]
    lab.bench.clock.sleep(0.0)
    win._abs_move(20.0, "MOVA 20.0000")
    assert pump(lambda: win.moving)
    asked = []
    lab.ask = lambda title, text, keep, take: asked.append((text, keep, take)) or False
    lab.show_page("zscan")
    assert asked[0][0] == "The stage is moving to 20.000 mm. Closing the stage page wouldn't stop it."
    assert asked[0][1:] == ("Keep the stage page", "Stop the stage and switch") and lab.page == "stage"
    lab.ask = lambda *a: True
    lab.show_page("zscan")
    assert "SSTP 0" in lab.bench.stage.sent and lab.page == "zscan" and not lab.bench.stage.moving


# ---- NAV-6, NAV-7: locked during a scan -----------------------------------------------------------------------
def test_nav6_during_a_scan_the_other_pages_show_a_lock_page(lab):
    lab.zscan.worker.point.connect(lambda p: lab.zscan.on_stop() if p.point == 2 else None)
    start_scan(lab, "stopped")
    assert lab.nav.locked == {"scope", "stage"} and lab.status("stage") == "Locked during the scan"
    lab.show_page("stage")
    assert lab.stack.currentWidget() is lab.lock and lab.windows["stage"] is None
    assert lab.lock.title.text() == "The stage is in use by the Z-scan"
    assert "Stopped at point 3" in lab.lock.state.text()
    assert not lab.lock.stop.isVisible() and "Finish the scan on the Z-scan page" in lab.lock.extra.text()
    lab.show_page("scope")
    assert lab.lock.title.text() == "The oscilloscope is in use by the Z-scan"
    assert "the front panel is handed back until it resumes" in lab.lock.extra.text()
    lab.lock.back.click()
    assert lab.page == "zscan" and lab.stack.currentWidget() is lab.zscan


def test_nav6_when_the_scan_is_finished_the_real_page_comes_back(lab):
    lab.zscan.worker.point.connect(lambda p: lab.zscan.on_stop() if p.point == 2 else None)
    start_scan(lab, "stopped")
    lab.show_page("stage")
    lab.zscan.scan.finish()
    assert pump(lambda: lab.zscan.snap.state == "finished")
    assert pump(lambda: stage_up(lab)) and lab.stack.currentWidget() is lab.holders["stage"]
    assert lab.nav.locked == set()


def test_nav7_esc_on_a_lock_page_stops_the_scan(lab):
    lab.bench.scope.laser_on = False                # no trigger: the scan pauses, still holding both devices
    start_scan(lab, "fault")
    lab.show_page("scope")
    assert lab.lock.stop.isVisible()
    esc = next(s for s in lab.lock.findChildren(QShortcut) if s.key() == QKeySequence(Qt.Key.Key_Escape))
    esc.activated.emit()
    assert pump(lambda: lab.zscan.snap.state == "stopped")


# ---- NAV-11: one top line ----------------------------------------------------------------------------------------
def test_nav11_the_bars_top_row_is_as_tall_as_the_shown_pages_header(lab):
    assert lab.nav.top.height() == 70 == lab.zscan.findChild(QFrame, "header").height()
    lab.show_page("scope")
    assert pump(lambda: scope_up(lab))
    header = lab.windows["scope"].findChild(QFrame, "header")
    assert pump(lambda: lab.nav.top.height() == header.height(), 5) and header.height() < 70
    lab.show_page("zscan")
    assert lab.nav.top.height() == 70


# ---- NAV-10: closing ----------------------------------------------------------------------------------------------
def test_nav10_closing_frees_both_ports_and_leaves_the_scope_in_local(lab):
    lab.show_page("stage")
    assert pump(lambda: stage_up(lab))
    lab.close()
    assert not lab.bench.stage.is_open and lab.bench.scope.closed and lab.bench.scope.ren


def test_stp5_closing_during_a_scan_asks_first(lab):
    lab.bench.scope.laser_on = False
    start_scan(lab, "fault")
    lab.confirm_close = lambda: False
    lab.close()
    assert lab.isVisible() and lab.zscan.snap.state == "fault", "Cancel keeps the scan as it is"
    lab.confirm_close = lambda: True
    lab.close()
    assert not lab.bench.stage.is_open and lab.bench.scope.closed


# ---- the command line ----------------------------------------------------------------------------------------------
def test_cli_help_and_unknown_options_stop_before_any_port_is_opened(capsys):
    for argv in (["--help"], ["--simulat"], ["--", "-x"]):
        with pytest.raises(SystemExit):
            shell.parse_args(argv)
    assert "--simulate" in capsys.readouterr().out


def test_cli_defaults_and_simulate():
    a = shell.parse_args([])
    assert (a.port, a.resource, a.simulate) == ("COM1", "GPIB0::7::INSTR", False)
    a = shell.parse_args(["--simulate", "COM3"])
    assert (a.port, a.simulate) == ("COM3", True)


# ---- NAV-12: the lab's own icon ---------------------------------------------------------------------------------------
def test_nav12_the_lab_window_has_the_labs_icon_in_every_size_windows_asks_for(lab):
    assert shell.ICON_FILE.exists()
    icon = lab.windowIcon()
    assert not icon.isNull()
    sizes = {s.width() for s in icon.availableSizes()}
    assert {16, 32, 48, 256} <= sizes, "title bar, taskbar, Alt+Tab and large views"


def test_nav12_windows_is_told_this_is_its_own_program_not_python():
    import sys
    assert shell.set_taskbar_identity() is (sys.platform == "win32")
    assert shell.APP_ID == "DPHY-NLO.Zeescan.LabWindow"
