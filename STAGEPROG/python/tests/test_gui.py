"""The PySide6 window against the simulated controller, off-screen (spec 001 section 6).

These drive the real window and worker thread; the controller is the fake from
conftest.py, so the stage never moves.
"""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from conftest import FakeMicroLynx  # noqa: E402
from zeescan_stage import driver, gui  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def wait_until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def settle(seconds=0.4):
    wait_until(lambda: False, seconds)


@pytest.fixture
def window(qapp, monkeypatch):
    fake = FakeMicroLynx(pos=140.0)
    monkeypatch.setattr(driver.serial, "Serial", lambda *a, **k: fake)
    w = gui.MainWindow(port="COM1", timeout=0.3)
    w.show()
    assert wait_until(lambda: w.connected_ok and w.position == 140.0), "window never connected"
    fake.sent.clear()
    yield w, fake
    w.close()


def click(button):
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


# ---- CON-5, POS-3, POS-4 ----------------------------------------------------------
def test_con5_header_shows_firmware_and_ready_state(window):
    w, _fake = window
    assert "firmware 1.552" in w.subtitle.text()
    assert w.conn_pill.text() == "Connected"
    assert w.state_pill.text() == "Ready"
    assert "Current position 140.000 mm" in w.track.accessibleName()


# ---- LIM-8: out-of-range input warns and sends nothing -------------------------------
def test_lim8_out_of_range_input_warns_and_sends_nothing(window):
    w, fake = window
    w.dist_edit.setText("25")
    assert w.move_msg.text().startswith("Move not sent: it would end at 165.000 mm")
    assert w.move_btn.text() == "Move"
    click(w.move_btn)
    settle()
    assert fake.writes == []
    assert "Not sent" in w.log_list.item(0).text()


# ---- MOV-2 and MOV-5: a valid relative move is sent and finishes --------------------
def test_mov2_relative_move_is_sent(window):
    w, fake = window
    w.dist_edit.setText("-1")
    assert w.move_btn.text() == "Move −1.000 mm"
    click(w.move_btn)
    assert wait_until(lambda: "MOVR -1.0000" in fake.writes)
    assert wait_until(lambda: w.position == 139.0 and w.state_pill.text() == "Ready")
    assert w.undo_btn.isVisible() and w.undo_btn.text() == "Return to 140.000 mm"   # MOV-8


# ---- MOV-1: two exclusive options, switching keeps the target --------------------------
def test_mov1_mode_cards_are_exclusive_and_keep_the_target(window):
    w, _fake = window
    w.dist_edit.setText("-1")
    click(w.abs_card)
    assert w.abs_card.radio.isChecked() and not w.rel_card.radio.isChecked()
    assert w.dist_edit.text() == "139.000"
    assert w.move_btn.text() == "Move to 139.000 mm"


# ---- SPD-2: a bad speed blocks moves ----------------------------------------------------
def test_spd2_bad_speed_blocks_moves(window):
    w, fake = window
    w.speed_edit.setText("30")
    assert w.speed_msg.text() == "Speed not set: 30.00 mm/s is outside 0.50 to 23.62 mm/s."
    assert w.move_msg.text().startswith("Fix the speed before moving.")
    click(w.move_btn)
    settle()
    assert fake.writes == []


# ---- MOV-7, STP-1: while moving the form locks; Stop works ----------------------------
def test_stp1_stop_works_while_moving_and_form_locks(window):
    w, fake = window
    fake.moving = True                  # the next move stays "moving" until stopped
    w.dist_edit.setText("-1")
    click(w.move_btn)
    assert wait_until(lambda: w.moving and w.moving_box.isVisible())
    assert not w.form.isVisible() and not w.rel_card.isEnabled()
    assert w.stop_btn.isEnabled()
    click(w.stop_btn)
    assert wait_until(lambda: "SSTP 0" in fake.sent)
    assert wait_until(lambda: not w.moving and w.form.isVisible())


# ---- ZER-1 to ZER-3 ------------------------------------------------------------------
def test_zer3_cancel_sends_nothing(window, monkeypatch):
    w, fake = window
    monkeypatch.setattr(w, "ask_set_zero", lambda: False)
    w.on_zero()
    settle()
    assert fake.writes == []


def test_zer2_confirm_shifts_limits_and_saved_positions(window, monkeypatch):
    w, fake = window
    monkeypatch.setattr(w, "ask_set_zero", lambda: True)
    w.on_zero()
    assert wait_until(lambda: "POS=0" in fake.writes and w.limits.travel_max == 10.0)
    assert (w.limits.travel_min, w.limits.travel_max) == (-140.0, 10.0)
    assert [p for _n, p in w.saved] == [-90.0, -65.0, -40.0]


# ---- SAV-3: Go on a saved position is an absolute move -----------------------------------
def test_sav3_go_moves_to_a_saved_position(window):
    w, fake = window
    w._abs_move(75.0, "MOVA 75.0000")
    assert wait_until(lambda: "MOVA 75.0000" in fake.writes and w.position == 75.0)


# ---- CON-3: not responding ------------------------------------------------------------
def test_con3_not_responding_shows_banner_and_locks_moves(window):
    w, fake = window
    fake.responding = False
    assert wait_until(lambda: w.offline, timeout=3.0)
    assert w.banner.isVisible() and w.conn_pill.text() == "Not responding"
    assert "Last known position 140.000 mm" in w.track.accessibleName()
    assert not w.move_btn.isEnabled() and w.stop_btn.isEnabled()
    fake.responding = True
    click(w.reconnect_btn)
    assert wait_until(lambda: not w.offline and not w.banner.isVisible())


# ---- SWP-1 to SWP-5: full travel, one move, confirmed first ---------------------------------
def test_swp3_nothing_moves_without_confirmation(window, monkeypatch):
    w, fake = window
    asked = []
    monkeypatch.setattr(w, "ask_sweep", lambda plan: asked.append(plan) or False)   # Cancel
    click(w.sweep_buttons["to_detector"])
    settle()
    assert [p.confirm_title for p in asked] == ["Move to the detector end?"]
    assert fake.writes == []
    assert w.state_pill.text() == "Ready"


def test_swp2_lens_to_detector_is_one_move_after_confirming(window, monkeypatch):
    w, fake = window
    monkeypatch.setattr(w, "ask_sweep", lambda plan: True)
    b = w.sweep_buttons["to_detector"]
    assert b.title.text() == "Lens → Detector"
    assert b.caption.text() == "To 0.000 mm · 140.000 mm towards the detector"
    click(b)
    assert wait_until(lambda: w.position == 0.0 and w.state_pill.text() == "Ready", timeout=4.0)
    assert fake.writes == ["MOVA 0.0000"]           # one move, no detour to the lens end
    # SWP-4: now at the detector end, that row is greyed out; the other one says how far
    assert not b.isEnabled() and b.caption.text() == "Already at the detector end"
    other = w.sweep_buttons["to_lens"]
    assert other.isEnabled() and other.caption.text() == "To 150.000 mm · 150.000 mm towards the lens"


def test_mov5_no_time_estimates_anywhere_on_screen(window):
    w, fake = window
    w.dist_edit.setText("-1")
    assert w.move_msg.text() == "Ends at 139.000 mm"
    fake._execute, execute = None, fake._execute

    def keeps_moving(cmd):
        result = execute(cmd)
        if cmd.upper().startswith(("MOVR", "MOVA")):
            fake.moving = True
        return result

    fake._execute = keeps_moving
    click(w.move_btn)
    assert wait_until(lambda: w.moving and w.moving_box.isVisible())
    shown = [w.move_msg.text(), w.moving_eta.text(), w.moving_title.text(),
             *(b.caption.text() for b in w.sweep_buttons.values())]
    assert not any(" s left" in t or "about" in t or "takes" in t for t in shown), shown
    assert w.moving_eta.text().endswith("%")
    click(w.stop_btn)


def test_swp5_full_travel_shows_progress_locks_rows_and_stops(window, monkeypatch):
    w, fake = window
    monkeypatch.setattr(w, "ask_sweep", lambda plan: True)
    execute = fake._execute

    def keeps_moving(cmd):                          # the stage keeps moving once the move is sent
        result = execute(cmd)
        if cmd.upper().startswith("MOVA"):
            fake.moving = True
        return result

    fake._execute = keeps_moving
    click(w.sweep_buttons["to_lens"])
    assert wait_until(lambda: w.moving and w.moving_title.text() == "Detector → Lens · moving to 150.000 mm")
    assert not any(b.isEnabled() for b in w.sweep_buttons.values())     # SWP-4 while moving
    click(w.stop_btn)
    assert wait_until(lambda: "SSTP 0" in fake.sent and not w.moving)
    assert fake.writes == ["MOVA 150.0000"]


# ---- KEY-1: ← moves towards the lens (left on the track) ----------------------------------
def test_key1_left_arrow_moves_towards_the_lens(window):
    w, fake = window
    w.track.setFocus()
    QTest.keyClick(w, Qt.Key.Key_Left)
    assert wait_until(lambda: "MOVR 0.1000" in fake.writes)
    QTest.keyClick(w, Qt.Key.Key_Right)
    assert wait_until(lambda: "MOVR -0.1000" in fake.writes)


# ---- KEY-1: keyboard jog goes through the same checks -------------------------------------
def test_key1_jog_past_the_limit_is_refused(window):
    w, fake = window
    w.track.setFocus()
    for _ in range(3):
        w.on_jog(10.0)          # 140 -> 150 allowed once, then refused
        settle(0.3)
    assert fake.writes.count("MOVR 10.0000") == 1
    assert "past the lens end" in w.move_msg.text()
