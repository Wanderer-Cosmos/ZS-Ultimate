"""A simulated bench: MicroLYNX stage controller, DL1700 scope and a pulsed laser (spec 003 NFR-4).

The two simulators speak the protocols of specs 001 and 002 (they follow the fakes in those
packages' test suites) and share one bench, so the pulses the scope records depend on where
the stage is: a Z-scan on the simulators gives a real-looking curve. Used by the tests and by
`uv run zeescan --simulate`; never by a normal start.

    bench = Bench()                  # real time
    bench = Bench(SimClock())        # virtual time: a whole scan in well under a second
    bench.install()                  # zeescan_stage opens the simulated port
    scope = DL1700(rm=bench.rm)      # zeescan_scope opens the simulated scope
"""

from __future__ import annotations

import math
import re
import time

import numpy as np
import pyvisa
import serial
from pyvisa import constants

from zeescan_scope import driver as scope_driver
from zeescan_stage import driver as stage_driver

LADDER = scope_driver.VDIV_X1
TDIVS = scope_driver.TDIVS


# ---- time ---------------------------------------------------------------------------------
class Clock:
    """Real time. The sequencer and the simulators only use these two calls."""

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class SimClock(Clock):
    """Virtual time: sleep() returns at once and moves the clock."""

    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.t += seconds


# ---- the sample: what the detectors see at a stage position ------------------------------------
def transmittance(position_mm: float, z0: float = 75.0, z_r: float = 5.0,
                  q: float = 0.124, phi: float = 3.6) -> tuple[float, float]:
    """(open aperture, closed aperture) normalised transmittance of the simulated sample."""
    x = (z0 - position_mm) / z_r
    oa = 1.0 - q / (1.0 + x * x)
    ratio = 1.0 + phi * x / ((x * x + 9.0) * (x * x + 1.0))
    return oa, oa * ratio


# ---- stage controller ---------------------------------------------------------------------------
class SimMicroLynx:
    """The subset of serial.Serial the stage driver uses, with moves that take time."""

    def __init__(self, clock: Clock, pos: float = 140.0, vm: float = 10.0, vi: float = 0.031):
        self.clock = clock
        self.vars = {"VM": vm, "VI": vi, "ACCL": 30.758, "DECL": 30.758, "MUNIT": 32512.066}
        self._from = self._to = pos
        self._t0 = self._t1 = 0.0
        self.responding = True
        self.stuck_at: float | None = None      # the stage stalls here instead of reaching targets
        self.sent: list[str] = []
        self.log: list[tuple[float, str]] = []  # (time, command), for timeline tests
        self.out = bytearray()
        self.is_open = False

    # --- motion model ---
    def pos_at(self, t: float) -> float:
        if t >= self._t1 or self._t1 <= self._t0:
            return self._to
        f = (t - self._t0) / (self._t1 - self._t0)
        return round(self._from + (self._to - self._from) * f, 4)

    @property
    def pos(self) -> float:
        return self.pos_at(self.clock.now())

    @property
    def moving(self) -> bool:
        return self.clock.now() < self._t1

    def _go(self, target: float) -> None:
        now = self.clock.now()
        start = self.pos
        if self.stuck_at is not None:
            target = self.stuck_at
        dist = abs(target - start)
        self._from, self._to, self._t0 = start, round(target, 4), now
        self._t1 = now + (dist / max(self.vars["VM"], 1e-3) + 0.3 if dist > 0 else 0.0)

    def _halt(self) -> None:
        p = self.pos
        self._from = self._to = p
        self._t1 = self._t0

    # --- serial.Serial ---
    def reset_input_buffer(self) -> None:
        self.out.clear()

    def close(self) -> None:
        self.is_open = False

    def read(self, n: int = 1) -> bytes:
        chunk = bytes(self.out[:n])
        del self.out[:n]
        if not chunk:
            time.sleep(0.002)
        return chunk

    def write(self, data: bytes) -> int:
        cmd = data.decode("ascii").rstrip("\r")
        self.sent.append(cmd)
        self.log.append((self.clock.now(), cmd))
        if self.responding:
            ok, output = self._execute(cmd.strip())
            echo = cmd.encode() + b"\r\n"
            if not ok:
                self.out += echo + b"?"
            elif output is None:
                self.out += echo + b">"
            else:
                self.out += echo + output.encode() + b"\r\n\r\n>"
        return len(data)

    def _execute(self, cmd: str):
        u = cmd.upper()
        if u == "":
            return True, None
        m = re.fullmatch(r"PRINT\s+(\w+)", u)
        if m:
            name = m.group(1)
            if name == "MVG":
                return True, "TRUE" if self.moving else "FALSE"
            if name == "POS":
                return True, f"{self.pos:.3f}" if abs(self.pos * 1000 - round(self.pos * 1000)) < 1e-6 \
                    else f"{self.pos:.4f}"
            if name == "VER":
                return True, "VER       = 1.552"
            if name in self.vars:
                return True, f"{self.vars[name]:.3f}"
            return False, None
        m = re.fullmatch(r"(MOVR|MOVA)\s+([-+]?[\d.]+)", u)
        if m:
            v = float(m.group(2))
            self._go(self.pos + v if m.group(1) == "MOVR" else v)
            return True, None
        m = re.fullmatch(r"(VM|VI|POS|MUNIT)\s*=\s*(.+)", u)
        if m:
            name, expr = m.groups()
            try:
                value = float(expr)
            except ValueError:
                return True, None          # expressions such as 51200/0.062 are accepted as they are
            if name == "POS":
                self._from = self._to = value
                self._t1 = self._t0
            else:
                self.vars[name] = value
            return True, None
        if re.fullmatch(r"SSTP\s+[01]", u):
            self._halt()
            return True, None
        return False, None

    @property
    def moves(self) -> list[float]:
        """Targets of every MOVA sent, in order."""
        return [float(c.split()[1]) for c in self.sent if c.upper().startswith("MOVA")]


# ---- scope ----------------------------------------------------------------------------------------
class SimDL1700:
    """The subset of a pyvisa resource the scope driver uses. Channel 1 sees the open aperture
    detector, channel 2 the closed aperture one; the laser fires `laser_hz` times a second."""

    def __init__(self, clock: Clock, bench: "Bench", idn: str = "YOKOGAWA,701710,0,F1.52",
                 trig_mode: str = "NORMAL", tdiv: float = 2e-6, rlen: int = 10000, seed: int = 1):
        self.clock, self.bench = clock, bench
        self.idn = idn
        self.ch = {n: dict(display=n in (1, 2), vdiv=0.5, position=-3.0, offset=0.0, coupling="DC",
                           probe=1, bandwidth="FULL") for n in (1, 2, 3, 4)}
        self.tdiv, self.rlen = tdiv, rlen
        self.trig = dict(mode=trig_mode, source="2", level=0.5, slope="RISE", position=50.0)
        self.filt1 = "RISE"
        self.eesr = 0
        self.wav = dict(trace=1, form="ASCII", byt="MSBFIRST", start=0, end=10000)
        self.laser_on = True
        self.laser_hz = 10.0
        self.gain = {1: 2.24, 2: 1.54, 3: 1.0, 4: 0.0}     # volts of pulse height at T = 1
        self.rng = np.random.default_rng(seed)
        self.running = False
        self.run_mode: str | None = None
        self.run_start = 0.0
        self.record: dict[int, np.ndarray] | None = None
        self.acquisitions = 0
        self.errors: list[str] = []
        self.replies: list[bytes] = []
        self.sent: list[str] = []
        self.log: list[tuple[float, str]] = []
        self.ren: list = []
        self.cleared = 0
        self.closed = True
        self.silent = False             # no replies at all (cable pulled)
        self.timeouts = 0               # this many reads time out, then normal again
        self.timeout = 3000
        self._start()

    # ---- pyvisa resource ------------------------------------------------------------------------
    def write(self, cmd: str) -> int:
        for seg in cmd.split(";"):
            seg = seg.strip()
            if seg:
                self.sent.append(seg)
                self.log.append((self.clock.now(), seg))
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

    def clear(self) -> None:
        self.cleared += 1
        self.replies.clear()

    def control_ren(self, mode) -> None:
        self.ren.append(mode)

    def close(self) -> None:
        self.closed = True

    # ---- helpers for tests -------------------------------------------------------------------------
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

    def settings(self) -> dict:
        """Everything the operator can set, for "left as found" checks."""
        return {"ch": {n: dict(c) for n, c in self.ch.items()}, "tdiv": self.tdiv, "rlen": self.rlen,
                "trig": dict(self.trig), "filt1": self.filt1, "wav": dict(self.wav)}

    # ---- acquisition model ---------------------------------------------------------------------------
    def _start(self) -> None:
        self.running = True
        self.run_mode = self.trig["mode"]
        self.run_start = self.clock.now()
        self.record = None
        if self.filt1 == "RISE":
            self.eesr |= 1

    def _fall(self) -> None:
        self.running = False
        if self.filt1 == "FALL":
            self.eesr |= 1

    def _trigger_time(self) -> float | None:
        """When the next laser pulse arrives after the run started (None: no laser)."""
        if not self.laser_on:
            return None
        period = 1.0 / self.laser_hz
        return math.ceil((self.run_start + 1e-9) / period) * period

    def _generate(self, t_trig: float | None) -> None:
        t = (np.arange(self.n) - self.trig_index) / self.srat
        pos = self.bench.stage.pos_at(t_trig if t_trig is not None else self.clock.now())
        oa, ca = transmittance(pos)
        energy = 1.0 + self.rng.normal(0, 0.01)
        tau_r, tau_f = 0.15e-6, 1.4e-6
        shape = np.where(t > 0, (1 - np.exp(-np.clip(t, 0, None) / tau_r)) * np.exp(-np.clip(t, 0, None) / tau_f), 0.0)
        level = {1: oa, 2: ca, 3: 1.0, 4: 0.0}
        rec = {}
        for n, c in self.ch.items():
            if not c["display"]:
                continue
            v = self.rng.normal(0, 0.002, t.size)
            if t_trig is not None:
                v = v + self.gain[n] * level[n] * energy * (1 + self.rng.normal(0, 0.004)) * shape
            counts = np.round((v - c["offset"]) / c["vdiv"] * 24) * 128      # 8-bit ADC, 24 levels/div
            centre = np.clip(counts + round(c["position"] * 3072), -16384, 16256)
            rec[n] = (centre - round(c["position"] * 3072)).astype(np.int16)
        self.record = rec
        self.acquisitions += 1

    def _update(self) -> None:
        if not self.running or self.run_mode not in ("SINGLE", "NSINGLE"):
            return
        t_trig = self._trigger_time()
        if t_trig is not None and self.clock.now() >= t_trig + 5 * self.tdiv:
            self._generate(t_trig)
            self._fall()

    def _stop(self) -> None:
        if not self.running:
            return
        self._update()
        if not self.running:
            return
        if self.run_mode not in ("SINGLE", "NSINGLE"):
            t_trig = self._trigger_time()
            now = self.clock.now()
            if self.run_mode in ("AUTO", "ALEVEL"):
                if now >= self.run_start + 10 * self.tdiv:
                    self._generate(t_trig if t_trig is not None and t_trig <= now else None)
            elif t_trig is not None and now >= t_trig + 5 * self.tdiv:
                self._generate(t_trig)
        self._fall()

    def _cond(self) -> int:
        self._update()
        waiting = self.running and self.run_mode not in ("AUTO", "ALEVEL") and not self.laser_on
        return (1 if self.running else 0) | (4 if waiting else 0)

    # ---- commands ------------------------------------------------------------------------------------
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
        h, arg = head.upper(), arg.strip()
        a, q = arg.upper(), head.endswith("?")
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
        if h == ":STAR":
            return self._start()
        if h == ":STOP":
            return self._stop()
        if h.startswith(":CHAN"):
            return self._chan(h, a, q)
        if h.startswith(":TRIG"):
            return self._trig(h, a)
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

    def _trig(self, h: str, a: str) -> None:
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
            t["level"] = float(a)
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
            return self._reply(self._block())
        self.errors.append(f'113,"Undefined header;{h}"')


class SimRM:
    """Stands in for pyvisa.ResourceManager. One session at a time, like a GPIB address."""

    def __init__(self, scope: SimDL1700):
        self.scope = scope
        self.opened: list[str] = []

    def open_resource(self, resource, **kw):
        if not self.scope.closed:
            raise pyvisa.errors.VisaIOError(constants.StatusCode.error_resource_busy)
        self.opened.append(resource)
        self.scope.closed = False
        return self.scope


class Bench:
    """One stage, one scope, one clock."""

    def __init__(self, clock: Clock | None = None, pos: float = 140.0, **scope):
        self.clock = clock or Clock()
        self.stage = SimMicroLynx(self.clock, pos=pos)
        self.scope = SimDL1700(self.clock, self, **scope)
        self.rm = SimRM(self.scope)
        self._real_serial = None

    def open_port(self, port="COM1", *a, **k):
        """Stands in for serial.Serial: a COM port opens once."""
        if self.stage.is_open:
            raise serial.SerialException(f"could not open port '{port}': PermissionError(13, 'Access is denied.')")
        self.stage.is_open = True
        self.stage.out.clear()
        return self.stage

    def install(self) -> "Bench":
        """Make zeescan_stage open the simulated port (the scope takes `rm=bench.rm`)."""
        if self._real_serial is None:
            self._real_serial = stage_driver.serial.Serial
            stage_driver.serial.Serial = self.open_port
        return self

    def uninstall(self) -> None:
        if self._real_serial is not None:
            stage_driver.serial.Serial = self._real_serial
            self._real_serial = None
