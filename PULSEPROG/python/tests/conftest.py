"""A simulated pulse generator that applies the firmware's command rules.

It mirrors pulsegen.ino: times in 0.5 us ticks, every command checked against
the channel's *current* other values, one reply line per command. Every
command line it receives is recorded in `sent`.
"""

import re
import time

import pytest

from zeescan_pulsegen import driver

MIN_T, MAX_T, MAX_BURST = 60, 2_000_000_000, 1_000_000_000


def _ticks(text):
    m = re.fullmatch(r"(\d*)(?:\.(\d*))?", text)
    if not m or not (m.group(1) or m.group(2)):
        return None
    whole = int(m.group(1) or 0)
    h = int(((m.group(2) or "") + "00")[:2])
    return min(whole, 1_000_000_001) * 2 + (2 if h >= 75 else 1 if h >= 25 else 0)


class FakeGen:
    def __init__(self, idn="PULSEGEN,ATMEGA328P,2,1.0", silent_queries=0):
        self.idn = idn
        self.silent_queries = silent_queries   # first N lines get no reply (board booting)
        self.responding = True
        self.ch = [dict(hi=200, lo=1800, delay=0, burst=0, neg=False, out=False, run=False)
                   for _ in range(2)]
        self.sent: list[str] = []
        self.out = bytearray()
        self.is_open = True

    @property
    def writes(self):
        """Commands other than queries."""
        return [c for c in self.sent if not c.endswith("?")]

    # --- the subset of serial.Serial the driver uses ---
    def reset_input_buffer(self):
        self.out.clear()

    def close(self):
        self.is_open = False

    def write(self, data: bytes):
        line = data.decode("ascii")
        assert line.endswith("\n") and "\n" not in line[:-1], "one command per line"
        self.sent.append(line[:-1])
        if self.silent_queries:
            self.silent_queries -= 1
        elif self.responding:
            self.out += (self._execute(line[:-1].strip().upper()) + "\n").encode()
        return len(data)

    def readline(self):
        i = self.out.find(b"\n")
        if i < 0:
            time.sleep(0.01)                     # serial timeout: partial or empty
            chunk, self.out = bytes(self.out), bytearray()
            return chunk
        chunk = bytes(self.out[:i + 1])
        del self.out[:i + 1]
        return chunk

    # --- firmware behaviour ---
    def _execute(self, s):
        if s == "*IDN?":
            return self.idn
        if s == "RUN":
            for c in self.ch:
                c["run"] = c["out"]
            return "OK"
        if s == "STOP":
            for c in self.ch:
                c["run"] = False
            return "OK"
        m = re.fullmatch(r"CH([12])(\?|:(\w+) +(\S+))", s)
        if not m:
            return "ERR unknown command"
        c = self.ch[int(m.group(1)) - 1]
        if m.group(2) == "?":
            us = lambda t: f"{t // 2}.{5 if t & 1 else 0}"
            return (f"CH{m.group(1)} OUT={int(c['out'])} RUN={int(c['run'])} "
                    f"PER={us(c['hi'] + c['lo'])} WID={us(c['hi'])} DEL={us(c['delay'])} "
                    f"POL={'NEG' if c['neg'] else 'POS'} BURST={c['burst']}")
        name, arg = m.group(3), m.group(4)
        if name in ("PER", "PERIOD", "FREQ", "FREQUENCY"):
            if name.startswith("P"):
                t = _ticks(arg)
            else:
                try:
                    t = round(2e6 / float(arg)) if float(arg) > 0 else None
                except ValueError:
                    t = None
            if t is None:
                return "ERR bad number"
            if t < c["hi"] + MIN_T or t > MAX_T:
                return "ERR period must be >= width + 30 us and <= 1000 s"
            c["lo"] = t - c["hi"]
        elif name in ("WID", "WIDTH"):
            t = _ticks(arg)
            if t is None:
                return "ERR bad number"
            period = c["hi"] + c["lo"]
            if t < MIN_T or t + MIN_T > period:
                return "ERR width must be >= 30 us and <= period - 30 us"
            c["hi"], c["lo"] = t, period - t
        elif name in ("DEL", "DELAY"):
            t = _ticks(arg)
            if t is None:
                return "ERR bad number"
            if (t != 0 and t < MIN_T) or t > MAX_T:
                return "ERR delay must be 0 or 30 us .. 1000 s"
            c["delay"] = t
        elif name == "BURST":
            if not arg.isdigit() or int(arg) > MAX_BURST:
                return "ERR burst must be a whole number 0 .. 1000000000"
            c["burst"] = int(arg)
        elif name in ("POL", "POLARITY"):
            if arg not in ("POS", "NEG"):
                return "ERR use POS or NEG"
            c["neg"] = arg == "NEG"
        elif name in ("OUT", "OUTPUT"):
            if arg not in ("ON", "OFF", "1", "0"):
                return "ERR use ON or OFF"
            c["out"] = arg in ("ON", "1")
            c["run"] = c["out"]
        else:
            return "ERR unknown setting, use PER FREQ WID DEL POL BURST OUT"
        return "OK"


@pytest.fixture
def make_gen():
    """make_gen(**fake_kwargs) -> (PulseGen, FakeGen) with the fake's connect traffic cleared."""
    def _make(timeout_s=0.5, **kw):
        fake = FakeGen(**kw)
        gen = driver.PulseGen(ser=fake, boot_wait=timeout_s)
        fake.sent.clear()
        return gen, fake
    return _make
