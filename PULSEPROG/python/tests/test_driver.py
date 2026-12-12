"""PulseGen against the simulated firmware (tests/conftest.py)."""

import math

import pytest
from conftest import FakeGen

from zeescan_pulsegen import driver
from zeescan_pulsegen.driver import LimitError, PulseGenError


# ---- connect -------------------------------------------------------------------
def test_connect_identifies_the_generator(make_gen):
    gen, fake = make_gen()
    assert gen.idn.startswith("PULSEGEN,")
    assert gen.reset_on_connect is False


def test_connect_waits_for_a_board_that_reset(make_gen):
    gen, _fake = make_gen(silent_queries=2)          # bootloader eats the first lines
    assert gen.idn.startswith("PULSEGEN,")
    assert gen.reset_on_connect is True


def test_connect_refuses_another_device(make_gen):
    with pytest.raises(PulseGenError, match="not a pulse generator"):
        make_gen(idn="YOKOGAWA,DL1700")


def test_connect_gives_up_after_boot_wait(make_gen):
    with pytest.raises(PulseGenError, match="No reply"):
        make_gen(timeout_s=0.3, silent_queries=10**6)


# ---- status ----------------------------------------------------------------------
def test_status_parses_the_firmware_line(make_gen):
    gen, _ = make_gen()
    s = gen.status(1)
    assert (s.channel, s.output, s.running) == (1, False, False)
    assert (s.period_us, s.width_us, s.delay_us) == (1000.0, 100.0, 0.0)
    assert (s.polarity, s.burst) == ("POS", 0)
    assert s.freq_hz == 1000.0 and s.duty == 0.1
    assert "1000 Hz" in str(s)


def test_status_rejects_garbage():
    with pytest.raises(PulseGenError, match="Unexpected status"):
        driver.ChannelState.parse("CH1 OUT=banana")


# ---- configure: command format ------------------------------------------------------
def test_frequency_is_sent_as_a_period_rounded_to_half_a_microsecond(make_gen):
    gen, fake = make_gen()
    s = gen.configure(1, freq_hz=3, width_us=10_000.26)
    assert fake.writes == ["CH1:PER 333333.5", "CH1:WID 10000.5"]
    assert s.period_us == 333333.5 and s.width_us == 10000.5


def test_output_is_switched_on_last(make_gen):
    gen, fake = make_gen()
    s = gen.configure(2, period_us=500, width_us=50, delay_us=200, polarity="neg",
                      burst=10, output=True)
    assert fake.writes == ["CH2:PER 500.0", "CH2:WID 50.0", "CH2:DEL 200.0",
                           "CH2:POL NEG", "CH2:BURST 10", "CH2:OUT ON"]
    assert (s.output, s.running, s.polarity, s.burst, s.delay_us) == (True, True, "NEG", 10, 200.0)


def test_width_alone_keeps_the_period(make_gen):
    gen, fake = make_gen()
    gen.configure(1, width_us=900)
    assert fake.writes == ["CH1:WID 900.0"]
    assert gen.status(1).period_us == 1000.0


# ---- configure: each firmware step must be valid on its own ---------------------------
def test_shrinking_the_period_below_the_old_width_sends_width_first(make_gen):
    gen, fake = make_gen()
    gen.configure(1, period_us=100_000, width_us=90_000)
    fake.sent.clear()
    s = gen.configure(1, period_us=100, width_us=40)    # PER 100 first would clash with WID 90000
    assert fake.writes == ["CH1:WID 40.0", "CH1:PER 100.0"]
    assert (s.period_us, s.width_us) == (100.0, 40.0)


def test_growing_the_width_past_the_old_period_sends_period_first(make_gen):
    gen, fake = make_gen()
    s = gen.configure(1, period_us=1_000_000, width_us=500_000)
    assert fake.writes == ["CH1:PER 1000000.0", "CH1:WID 500000.0"]
    assert (s.period_us, s.width_us) == (1_000_000.0, 500_000.0)


# ---- limits: refused before anything is sent -----------------------------------------
@pytest.mark.parametrize("kwargs, message", [
    (dict(width_us=10), "Width not accepted"),
    (dict(period_us=1000, width_us=980), "Width not accepted"),
    (dict(period_us=59), "Period not accepted"),
    (dict(period_us=2e9), "Period not accepted"),
    (dict(freq_hz=0), "Frequency not accepted"),
    (dict(freq_hz=20_000), "Period not accepted"),      # 50 us < 2 x 30 us
    (dict(freq_hz=10_000), "Width not accepted"),       # 100 us period, 100 us width
    (dict(period_us=100, freq_hz=10), "not both"),
    (dict(delay_us=10), "Delay not accepted"),
    (dict(burst=-1), "Burst not accepted"),
    (dict(burst=2.5), "Burst not accepted"),
    (dict(polarity="up"), "Polarity not accepted"),
    (dict(output="yes"), "Output not accepted"),
    (dict(period_us=math.nan), "plain number"),
    (dict(width_us=True), "plain number"),
])
def test_out_of_range_values_send_nothing(make_gen, kwargs, message):
    gen, fake = make_gen()
    with pytest.raises(LimitError, match=message):
        gen.configure(1, **kwargs)
    assert fake.writes == []


def test_bad_channel_number(make_gen):
    gen, fake = make_gen()
    with pytest.raises(LimitError, match="Channel"):
        gen.configure(3, output=True)
    assert fake.sent == []


# ---- firmware replies -----------------------------------------------------------------
def test_firmware_error_is_raised_with_its_reason(make_gen):
    gen, _ = make_gen()
    with pytest.raises(PulseGenError, match=r"rejected 'CH1:WID 5': width must be"):
        gen.command("CH1:WID 5")


def test_no_reply_raises(make_gen):
    gen, fake = make_gen()
    fake.responding = False
    with pytest.raises(PulseGenError, match="No reply to 'RUN'"):
        gen.run()


def test_run_and_stop(make_gen):
    gen, fake = make_gen()
    gen.configure(1, output=True)
    gen.stop()
    assert gen.status(1).running is False and gen.status(1).output is True
    gen.run()
    assert gen.status(1).running is True
    assert fake.writes == ["CH1:OUT ON", "STOP", "RUN"]


# ---- command line ---------------------------------------------------------------------
def test_cli_sends_commands_in_order_and_prints_both_channels(monkeypatch, capsys):
    fake = FakeGen()
    monkeypatch.setattr(driver, "_open_port", lambda port, timeout: fake)
    assert driver.main(["COM9", "CH1:FREQ 2000", "CH1:OUT ON", "RUN"]) == 0
    out = capsys.readouterr().out
    assert "CH1:FREQ 2000 -> OK" in out
    assert "CH1  ON  running  2000 Hz" in out and "CH2  OFF stopped" in out
    assert fake.writes == ["CH1:FREQ 2000", "CH1:OUT ON", "RUN"]


def test_cli_reports_a_rejected_command(monkeypatch, capsys):
    monkeypatch.setattr(driver, "_open_port", lambda port, timeout: FakeGen())
    assert driver.main(["COM9", "CH1:WID 1"]) == 1
    assert "width must be" in capsys.readouterr().err
