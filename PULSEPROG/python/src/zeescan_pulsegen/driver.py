"""Python driver for the 2-channel Arduino pulse generator (PULSEPROG/firmware/pulsegen).

    from zeescan_pulsegen import PulseGen

    with PulseGen("COM5") as gen:
        gen.configure(1, freq_hz=1000, width_us=100, output=True)
        gen.configure(2, period_us=1000, width_us=50, delay_us=200, output=True)
        gen.run()                  # both start from one t0; CH2 fires 200 us after CH1
        print(gen.status(1))

Every value is checked here against the firmware limits before anything is
sent (a refused value raises LimitError and nothing reaches the port), and the
firmware checks again. Times are in microseconds and are rounded to the
generator's 0.5 us resolution.

The outputs keep running after the port is closed: the generator only changes
when told to.
"""

from __future__ import annotations

import argparse
import logging
import math
import re
import sys
import time
from dataclasses import dataclass
from numbers import Real

import serial

log = logging.getLogger("zeescan_pulsegen")

BAUD = 115200
TICK_US = 0.5                   # Timer1 at 16 MHz / 8
MIN_US = 30.0                   # shortest high time, low time and non-zero delay
MAX_US = 1_000_000_000.0        # longest period or delay (1000 s)
MAX_BURST = 1_000_000_000
CHANNELS = (1, 2)
POLARITIES = ("POS", "NEG")
BOOT_WAIT_S = 3.0               # an Uno that resets on connect needs ~1-2 s to boot


class PulseGenError(RuntimeError):
    """No reply, an unexpected reply, or a command the generator rejected."""


class LimitError(PulseGenError, ValueError):
    """A requested value is outside the generator's range; nothing was sent."""


_STATUS = re.compile(r"CH([12]) OUT=([01]) RUN=([01]) PER=(\d+\.\d) WID=(\d+\.\d) "
                     r"DEL=(\d+\.\d) POL=(POS|NEG) BURST=(\d+)")


@dataclass(frozen=True)
class ChannelState:
    channel: int
    output: bool        # OUT ON: enabled, started by RUN
    running: bool       # producing pulses now (False after STOP or a finished burst)
    period_us: float
    width_us: float
    delay_us: float
    polarity: str       # POS: idle low, pulse high. NEG: inverted
    burst: int          # pulses per start, 0 = continuous

    @property
    def freq_hz(self) -> float:
        return 1e6 / self.period_us

    @property
    def duty(self) -> float:
        return self.width_us / self.period_us

    @classmethod
    def parse(cls, line: str) -> "ChannelState":
        m = _STATUS.fullmatch(line.strip())
        if not m:
            raise PulseGenError(f"Unexpected status reply: {line!r}")
        ch, out, run, per, wid, dly, pol, burst = m.groups()
        return cls(int(ch), out == "1", run == "1", float(per), float(wid), float(dly),
                   pol, int(burst))

    def __str__(self) -> str:
        state = "running" if self.running else "stopped"
        burst = "continuous" if self.burst == 0 else f"burst of {self.burst}"
        return (f"CH{self.channel}  {'ON ' if self.output else 'OFF'} {state:7s}  "
                f"{self.freq_hz:.6g} Hz  period {self.period_us:.1f} us  "
                f"width {self.width_us:.1f} us ({self.duty:.1%})  delay {self.delay_us:.1f} us  "
                f"{self.polarity}  {burst}")


# ---- pure checks (no I/O) ----
def _number(field: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(float(value)):
        raise LimitError(f"{field} not accepted: {value!r} isn't a plain number.")
    return float(value)


def quantize_us(field: str, value) -> float:
    """Round a time in us to the 0.5 us resolution."""
    return round(_number(field, value) / TICK_US) * TICK_US


def check_channel(ch) -> int:
    if isinstance(ch, bool) or ch not in CHANNELS:
        raise LimitError(f"Channel not accepted: {ch!r}. Use 1 or 2.")
    return int(ch)


def check_timing(period_us: float, width_us: float) -> None:
    if not 2 * MIN_US <= period_us <= MAX_US:
        raise LimitError(f"Period not accepted: {period_us:.1f} us is outside "
                         f"{2 * MIN_US:.0f} us to {MAX_US:.0f} us (1000 s).")
    if not MIN_US <= width_us <= period_us - MIN_US:
        raise LimitError(f"Width not accepted: {width_us:.1f} us. With a period of "
                         f"{period_us:.1f} us the width can be {MIN_US:.0f} to "
                         f"{period_us - MIN_US:.1f} us (high and low time >= {MIN_US:.0f} us).")


def check_delay(delay_us: float) -> None:
    if delay_us != 0 and not MIN_US <= delay_us <= MAX_US:
        raise LimitError(f"Delay not accepted: {delay_us:.1f} us. Use 0, or {MIN_US:.0f} us "
                         f"to {MAX_US:.0f} us.")


def check_burst(n) -> int:
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MAX_BURST:
        raise LimitError(f"Burst not accepted: {n!r}. Use a whole number of pulses from 1 to "
                         f"{MAX_BURST}, or 0 for continuous.")
    return n


def check_polarity(p) -> str:
    s = str(p).strip().upper()
    if s not in POLARITIES:
        raise LimitError(f"Polarity not accepted: {p!r}. Use 'POS' (pulse high) or 'NEG' (pulse low).")
    return s


def _open_port(port: str, timeout: float):
    """Open with DTR/RTS off: on most Windows setups this keeps an Uno from resetting."""
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = BAUD
    ser.timeout = timeout
    ser.dtr = False
    ser.rts = False
    ser.open()
    return ser


class PulseGen:
    def __init__(self, port: str | None = None, *, timeout: float = 1.0,
                 boot_wait: float = BOOT_WAIT_S, ser=None):
        """Connect and identify the generator.

        If the board resets when the port opens (its outputs stop and it needs
        about a second to boot), `reset_on_connect` is True after this returns.
        """
        if ser is None:
            if port is None:
                raise ValueError("Give a serial port, e.g. PulseGen('COM5').")
            ser = _open_port(port, timeout)
        self.ser = ser
        self.port = port
        self.reset_on_connect = False
        try:
            self.idn = self._hello(boot_wait)
        except Exception:
            self.close()
            raise
        if not self.idn.startswith("PULSEGEN,"):
            self.close()
            raise PulseGenError(f"{port or 'port'}: not a pulse generator (*IDN? gave {self.idn!r}).")

    def _hello(self, boot_wait: float) -> str:
        deadline = time.monotonic() + boot_wait
        self.ser.reset_input_buffer()
        while True:
            try:
                return self.query("*IDN?")
            except PulseGenError:
                if time.monotonic() >= deadline:
                    raise
                if not self.reset_on_connect:
                    log.warning("No answer from the generator; waiting for it to boot "
                                "(it probably reset when the port opened, outputs are stopped).")
                self.reset_on_connect = True
                time.sleep(0.2)
                self.ser.reset_input_buffer()

    # ---- protocol ----
    def query(self, cmd: str) -> str:
        """Send one command line and return its one reply line; ERR replies raise."""
        self.ser.write((cmd + "\n").encode("ascii"))
        raw = self.ser.readline()
        if not raw.endswith(b"\n"):
            raise PulseGenError(f"No reply to {cmd!r} from the generator (got {raw!r}).")
        reply = raw.decode("ascii", "replace").strip()
        if reply.startswith("ERR"):
            raise PulseGenError(f"Generator rejected {cmd!r}: {reply[3:].strip()}")
        return reply

    def command(self, cmd: str) -> None:
        reply = self.query(cmd)
        if reply != "OK":
            raise PulseGenError(f"Unexpected reply to {cmd!r}: {reply!r}")

    # ---- high level ----
    def status(self, ch: int) -> ChannelState:
        ch = check_channel(ch)
        state = ChannelState.parse(self.query(f"CH{ch}?"))
        if state.channel != ch:
            raise PulseGenError(f"Asked for CH{ch}, got a reply for CH{state.channel}.")
        return state

    def configure(self, ch: int, *, period_us=None, freq_hz=None, width_us=None,
                  delay_us=None, polarity=None, burst=None, output=None) -> ChannelState:
        """Change any of a channel's settings; returns the new state.

        Period, frequency and width apply at the next edge without stopping the
        output. Delay and burst apply at the next start (run() or output=True).
        Changing polarity restarts a running channel. output=True starts the
        channel now if it isn't running; output=False stops it.
        All values are checked before anything is sent.
        """
        ch = check_channel(ch)
        if period_us is not None and freq_hz is not None:
            raise LimitError("Give period_us or freq_hz, not both.")
        if freq_hz is not None:
            f = _number("Frequency", freq_hz)
            if f <= 0:
                raise LimitError(f"Frequency not accepted: {f:g} Hz. Use a frequency above 0.")
            period_us = 1e6 / f
        p_new = None if period_us is None else quantize_us("Period", period_us)
        w_new = None if width_us is None else quantize_us("Width", width_us)

        tail = []
        if delay_us is not None:
            d = quantize_us("Delay", delay_us)
            check_delay(d)
            tail.append(f"CH{ch}:DEL {d:.1f}")
        if polarity is not None:
            tail.append(f"CH{ch}:POL {check_polarity(polarity)}")
        if burst is not None:
            tail.append(f"CH{ch}:BURST {check_burst(burst)}")
        if output is not None:
            if not isinstance(output, bool):
                raise LimitError(f"Output not accepted: {output!r}. Use True or False.")
            tail.append(f"CH{ch}:OUT {'ON' if output else 'OFF'}")   # last: starts with the new settings

        timing = []
        if p_new is not None or w_new is not None:
            cur = self.status(ch)
            p = cur.period_us if p_new is None else p_new
            w = cur.width_us if w_new is None else w_new
            check_timing(p, w)
            per = [] if p_new is None else [f"CH{ch}:PER {p:.1f}"]
            wid = [] if w_new is None else [f"CH{ch}:WID {w:.1f}"]
            # The firmware checks each command against the other current value,
            # so send them in an order where every step is valid on its own.
            timing = per + wid if p >= cur.width_us + MIN_US else wid + per

        for cmd in timing + tail:
            self.command(cmd)
        return self.status(ch)

    def output(self, ch: int, on: bool) -> None:
        self.configure(ch, output=bool(on))

    def run(self) -> None:
        """(Re)start every enabled channel from one common time zero, re-arming bursts."""
        self.command("RUN")

    def stop(self) -> None:
        """Stop both channels (outputs go idle; enabled flags are kept for run())."""
        self.command("STOP")

    def close(self) -> None:
        try:
            self.ser.close()
        except Exception:  # noqa: BLE001 - closing must not raise
            pass

    def __enter__(self) -> "PulseGen":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="pulsegen",
        description="Send commands to the Arduino pulse generator, then print both channels.",
        epilog='example: pulsegen COM5 "CH1:FREQ 1000" "CH1:WID 100" "CH1:OUT ON" RUN')
    ap.add_argument("port", help="serial port, e.g. COM5")
    ap.add_argument("commands", nargs="*", help="firmware commands, sent in order")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    try:
        with PulseGen(args.port) as gen:
            print(gen.idn)
            for cmd in args.commands:
                print(f"{cmd} -> {gen.query(cmd)}")
            for ch in CHANNELS:
                print(gen.status(ch))
    except (serial.SerialException, PulseGenError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
