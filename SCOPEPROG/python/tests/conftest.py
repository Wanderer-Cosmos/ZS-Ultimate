"""Test fixtures: a simulated DL1700 (spec 002 NFR-4).

The fake speaks the subset of the protocol the driver uses, with the behaviour verified on
the real scope (spec section 3): `;`-joined commands with full paths, replies joined by `;`,
no data while running, an empty block after a STOP that came before any record completed,
the EESR done latch with FILT1 FALL, silent snapping of out-of-range values, and int16 WORD
blocks. Acquisition uses real time: a record takes 10 x T/div (plus `arm_delay`).

Every command segment is kept in `sent`, so tests can check what reached the scope.
"""

from __future__ import annotations

import math
import time

import numpy as np
import pytest
import pyvisa
from pyvisa import constants

from zeescan_scope import driver

LADDER = driver.VDIV_X1
TDIVS = driver.TDIVS


def square_1khz(t):
    return np.where(np.mod(t * 1e3, 1.0) < 0.5, 1.0, 0.0)


class FakeDL1700:
    def __init__(self, idn="YOKOGAWA,701710,0,F1.52", trigger_present=True, arm_delay=0.0,
                 tdiv=100e-6, rlen=10000, running=True, trig_mode="AUTO", seed=1):
        self.idn = idn
        self.ch = {n: dict(display=n in (1, 2), vdiv=1.0 if n == 2 else 0.1,
                           position=-4.0 if n == 2 else 0.0, offset=0.0, coupling="DC",
                           probe=1, bandwidth="FULL") for n in (1, 2, 3, 4)}
        self.tdiv, self.rlen = tdiv, rlen
        self.trig = dict(mode=trig_mode, source="2", level=0.5, slope="RISE", position=50.0)
        self.filt1 = "RISE"
        self.eesr = 0
        self.wav = dict(trace=1, form="ASCII", byt="MSBFIRST", start=0, end=10000)
        self.trigger_present = trigger_present
        self.arm_delay = arm_delay
        self.rng = np.random.default_rng(seed)
        self.signals = {1: lambda t: self.rng.normal(0, 0.01, t.size),
                        2: square_1khz,
                        3: lambda t: 0.5 * np.sin(2 * np.pi * 1e4 * t),
                        4: lambda t: np.full(t.size, 0.2)}
        self.running = False
        self.run_mode = None
        self.run_start = 0.0
        self.record: dict[int, np.ndarray] | None = None
        self.acquisitions = 0
        if running:
            self._start()
        self.errors: list[str] = []
        self.replies: list[bytes] = []
        self.sent: list[str] = []
        self.timeout = 3000
        self.ren: list = []
        self.cleared = 0
        self.closed = False
        self.silent = False             # no replies at all (cable pulled)
        self.timeouts = 0               # this many reads time out, then normal again

    # ---- the subset of a pyvisa resource the driver uses ----------------------------------
    def write(self, cmd: str) -> int:
        assert not self.closed, "write after close"
        for seg in cmd.split(";"):
            seg = seg.strip()
            if seg:
                self.sent.append(seg)
                self._segment(seg)
        return len(cmd)

    def read_raw(self, size=None) -> bytes:
        self._update()
        if self.timeouts:
            self.timeouts -= 1
            self.replies.clear()
            raise pyvisa.errors.VisaIOError(constants.StatusCode.error_timeout)
        if self.silent or not self.replies:
            raise pyvisa.errors.VisaIOError(constants.StatusCode.error_timeout)
        out = b";".join(self.replies) + b"\n"
        self.replies.clear()
        return out

    def clear(self):
        self.cleared += 1
        self.replies.clear()

    def control_ren(self, mode):
        self.ren.append(mode)

    def close(self):
        self.closed = True

    # ---- helpers for tests ------------------------------------------------------------------
    @property
    def writes(self) -> list[str]:
        """Segments that change the scope (not queries)."""
        return [s for s in self.sent if "?" not in s]

    @property
    def srat(self) -> float:
        return self.rlen / (10 * self.tdiv)

    @property
    def n(self) -> int:
        return int(self.rlen * 1.002)

    @property
    def trig_index(self) -> int:
        return int(self.rlen * self.trig["position"] / 100)

    # ---- acquisition model ------------------------------------------------------------------------
    def _start(self):
        self.running = True
        self.run_mode = self.trig["mode"]
        self.run_start = time.perf_counter()
        self.record = None
        if self.filt1 == "RISE":
            self.eesr |= 1

    def _fall(self):
        self.running = False
        if self.filt1 == "FALL":
            self.eesr |= 1

    def _complete_time(self) -> float:
        return self.run_start + self.arm_delay + 10 * self.tdiv

    def _can_trigger(self) -> bool:
        return self.run_mode in ("AUTO", "ALEVEL") or self.trigger_present

    def _generate(self, triggered: bool):
        t = (np.arange(self.n) - self.trig_index) / self.srat
        if not triggered:
            t = t + self.rng.uniform(0, 1e-3)
        rec = {}
        for n, c in self.ch.items():
            if not c["display"]:
                continue
            v = self.signals[n](t)
            counts = np.round((v - c["offset"]) / c["vdiv"] * 24) * 128
            centre = counts + round(c["position"] * 3072)
            centre = np.clip(centre, -16384, 16256)
            rec[n] = (centre - round(c["position"] * 3072)).astype(np.int16)
        self.record = rec
        self.acquisitions += 1

    def _update(self):
        if not self.running:
            return
        if self.run_mode in ("SINGLE", "NSINGLE") and self.trigger_present \
                and time.perf_counter() >= self._complete_time():
            self._generate(True)
            self._fall()

    def _stop(self):
        if not self.running:
            return
        self._update()
        if not self.running:
            return
        if self.run_mode not in ("SINGLE", "NSINGLE") and self._can_trigger() \
                and time.perf_counter() >= self._complete_time():
            self._generate(self.trigger_present)
        self._fall()

    def _cond(self) -> int:
        self._update()
        waiting = self.running and not self._can_trigger()
        return (1 if self.running else 0) | (4 if waiting else 0)

    # ---- command handling ---------------------------------------------------------------------------
    def _reply(self, text) -> None:
        self.replies.append(text if isinstance(text, bytes) else str(text).encode())

    def _block(self) -> bytes:
        c = None
        if not self.running and self.record is not None:
            c = self.record.get(self.wav["trace"])
        if c is None:
            return b"#800000000"
        data = c.astype(">i2").tobytes()
        return b"#8%08d" % len(data) + data

    def _segment(self, seg: str) -> None:
        self._update()
        head, _, arg = seg.partition(" ")
        h = head.upper()
        arg = arg.strip()
        a = arg.upper()
        q = h.endswith("?")
        if h == "*IDN?":
            return self._reply(self.idn)
        if h == "*CLS":
            self.errors.clear()
            self.eesr = 0
            return
        if h in (":COMM:HEAD", ":COMM:VERB"):
            return
        if h == ":STAT:COND?":
            return self._reply(self._cond())
        if h == ":STAT:EESR?":
            v, self.eesr = self.eesr, 0
            return self._reply(v)
        if h == ":STAT:FILT1":
            self.filt1 = a
            return
        if h == ":STAT:FILT1?":
            return self._reply(self.filt1)
        if h == ":STAT:ERR?":
            return self._reply(self.errors.pop(0) if self.errors else '0,"No error"')
        if h == ":STAR":            # while running: restarts without a fall (seen on the scope)
            return self._start()
        if h == ":STOP":
            return self._stop()
        if h.startswith(":CHAN"):
            return self._chan(h, a, q)
        if h.startswith(":TRIG"):
            return self._trig(h, a, q)
        if h.startswith(":WAV"):
            return self._wav(h, a, q)
        if h == ":TIM:TDIV":
            v = float(arg)
            self.tdiv = max([x for x in TDIVS if x <= v * 1.0001] or [TDIVS[0]])
            return
        if h == ":TIM:TDIV?":
            return self._reply(f"{self.tdiv:.1E}")
        if h == ":TIM:SRAT?":
            return self._reply(f"{self.srat:.1E}")
        if h == ":ACQ:RLEN":
            v = float(arg)
            self.rlen = max([x for x in (1000, 10000, 100000, 500000) if x <= v] or [1000])
            return
        if h == ":ACQ:RLEN?":
            return self._reply(self.rlen)
        self.errors.append(f'113,"Undefined header;{seg}"')

    def _chan(self, h: str, a: str, q: bool) -> None:
        n = int(h[5])
        c = self.ch[n]
        sub = h[7:].rstrip("?")
        if h == f":CHAN{n}?":
            bw = "FULL" if c["bandwidth"] == "FULL" else f"{int(c['bandwidth'][:-3]) * 1e6:.6E}"
            return self._reply(f"{1 if c['display'] else 0};{c['vdiv']:.3E};{c['position']:.2f};"
                               f"{c['coupling']};{c['probe']};{c['offset']:.1E};{bw};{c['vdiv']:.3E};0;"
                               f'1.00000E+00;0.00000E+00;"";"CH{n}"')
        if q:
            return self.errors.append(f'113,"Undefined header;{h}"')
        if sub == "DISP":
            c["display"] = a in ("ON", "1")
        elif sub == "VDIV":
            v = float(a) / c["probe"]
            c["vdiv"] = max([x for x in LADDER if x <= v * 1.0001] or [LADDER[0]]) * c["probe"]
        elif sub == "PROB":
            p = int(float(a))
            c["vdiv"] = c["vdiv"] / c["probe"] * p
            c["probe"] = p
        elif sub == "POS":
            c["position"] = round(max(-4.0, min(4.0, float(a))), 2)
        elif sub == "OFFS":
            lim = (1.0 if c["vdiv"] / c["probe"] < 0.05 else 10.0) * c["probe"]
            c["offset"] = max(-lim, min(lim, float(a)))
        elif sub == "COUP":
            c["coupling"] = a
        elif sub == "BWID":
            c["bandwidth"] = a
        else:
            self.errors.append(f'113,"Undefined header;{h}"')

    def _trig(self, h: str, a: str, q: bool) -> None:
        t = self.trig
        names = {"AUTO": "AUTO", "ALEV": "ALEVEL", "ALEVEL": "ALEVEL", "NORM": "NORMAL",
                 "NORMAL": "NORMAL", "SING": "SINGLE", "SINGLE": "SINGLE", "NSIN": "NSINGLE"}
        if h == ":TRIG:MODE":
            t["mode"] = names[a]
        elif h == ":TRIG:MODE?":
            self._reply(t["mode"])
        elif h == ":TRIG:SIMP?":
            self._reply(f"{t['source']};{t['level']:.3E};{t['slope']};DC;OFF;LOW")
        elif h == ":TRIG:SIMP:SOUR":
            t["source"] = {"EXT": "EXTERNAL"}.get(a, a)
        elif h == ":TRIG:SIMP:SLOP":
            t["slope"] = a
        elif h == ":TRIG:SIMP:LEV":
            v = float(a)
            if t["source"] in "1234":
                c = self.ch[int(t["source"])]
                lo = c["offset"] + (-4 - c["position"]) * c["vdiv"]
                hi = c["offset"] + (4 - c["position"]) * c["vdiv"]
                v = max(lo, min(hi, v))
            t["level"] = v
        elif h == ":TRIG:POS":
            t["position"] = max(0.0, min(100.0, float(a)))
        elif h == ":TRIG:POS?":
            self._reply(f"{t['position']:.3f}")
        else:
            self.errors.append(f'113,"Undefined header;{h}"')

    def _wav(self, h: str, a: str, q: bool) -> None:
        w = self.wav
        key = {":WAV:TRAC": "trace", ":WAV:FORM": "form", ":WAV:BYT": "byt", ":WAV:STAR": "start",
               ":WAV:END": "end"}.get(h.rstrip("?"))
        if key and q:
            return self._reply(w[key])
        if key:
            w[key] = int(a) if key in ("trace", "start", "end") else \
                {"ASC": "ASCII", "MSBF": "MSBFIRST"}.get(a, a)
            return
        c = self.ch[w["trace"]]
        if h == ":WAV:LENG?":
            return self._reply(self.n)
        if h == ":WAV:TRIG?":
            return self._reply(self.trig_index)
        if h == ":WAV:RANG?":
            return self._reply(f"{c['vdiv']:.7E}")
        if h == ":WAV:OFFS?":
            return self._reply(f"{c['offset']:.7E}")
        if h == ":WAV:SEND?":
            assert w["form"] == "WORD", "the driver must transfer WORD"
            return self._reply(self._block())
        self.errors.append(f'113,"Undefined header;{h}"')


class FakeRM:
    def __init__(self, fake: FakeDL1700):
        self.fake = fake
        self.opened: list[tuple[str, dict]] = []

    def open_resource(self, resource, **kw):
        self.opened.append((resource, kw))
        self.fake.closed = False         # a reconnect opens the same scope again
        return self.fake


@pytest.fixture
def fake():
    return FakeDL1700()


@pytest.fixture
def make_scope(monkeypatch):
    """make_scope(**FakeDL1700 kwargs) -> (DL1700, FakeDL1700), with `sent` cleared after connect."""
    def _make(**kw):
        f = FakeDL1700(**kw)
        monkeypatch.setattr(driver.pyvisa, "ResourceManager", lambda *a, **k: FakeRM(f))
        s = driver.DL1700("GPIB0::7::INSTR", timeout=0.5)
        f.sent.clear()
        return s, f
    return _make


def wait_for(cond, timeout=2.0, poll=0.002):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if cond():
            return True
        time.sleep(poll)
    return False
