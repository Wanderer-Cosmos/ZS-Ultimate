"""Hardware probe for the DL1700 (spec 002, step 1). Changes settings temporarily, restores them.

    uv run python tools/probe_dl1700.py [single] [modes] [format] [auto] [autouniq] [timeaxis]
                                        [setters] [speed] [gtl]

Every section starts from the setup saved at the start and the whole setup is put back in
`finally`, even after an error. Results are printed and kept in tools/probe_results.json;
real waveform blocks for the parser tests go to tests/data/.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import pyvisa
from pyvisa import constants

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "tests" / "data"
RESULTS: dict = {}


class Probe:
    def __init__(self, resource="GPIB0::7::INSTR"):
        self.rm = pyvisa.ResourceManager()
        self.s = self.rm.open_resource(resource, read_termination=None, write_termination="\n",
                                       timeout=5000)

    def w(self, cmd: str) -> None:
        self.s.write(cmd)

    def raw(self, cmd: str) -> bytes:
        self.s.write(cmd)
        return self.s.read_raw()

    def q(self, cmd: str) -> str:
        return self.raw(cmd).decode("ascii", "replace").strip()

    def qt(self, cmd: str) -> tuple[str, float]:
        t = time.perf_counter()
        r = self.q(cmd)
        return r, time.perf_counter() - t

    def errors(self) -> list[str]:
        out = []
        for _ in range(10):
            e = self.q(":STAT:ERR?")
            if e.startswith("0"):
                break
            out.append(e)
        return out

    def eesr(self) -> int:
        return int(self.q(":STAT:EESR?"))

    def cond(self) -> int:
        return int(self.q(":STAT:COND?"))

    # ---- save / restore ------------------------------------------------------
    FIELDS_CH = ["PROBE", "VDIV", "OFFSET", "POSITION", "COUPLING", "BWIDTH", "DISPLAY"]

    def save(self) -> dict:
        self.w(":COMM:HEAD ON")
        snap = {k: self.q(k) for k in (":CHAN1?", ":CHAN2?", ":CHAN3?", ":CHAN4?", ":TIM?",
                                        ":TRIG:MODE?", ":TRIG:POS?", ":TRIG:SIMP?", ":ACQ?",
                                        ":WAV?", ":STAT?")}
        self.w(":COMM:HEAD OFF")
        snap["running"] = self.cond() & 1
        return snap

    @staticmethod
    def _fields(reply: str) -> dict[str, str]:
        """':ACQUIRE:RLENGTH 10000;MODE NORMAL;AVERAGE:COUNT 2' -> {'RLENGTH': '10000', ...}.

        The key is the last path component of each `;` part; the first occurrence wins.
        """
        out: dict[str, str] = {}
        for part in reply.split(";"):
            bits = part.strip().split(None, 1)
            if len(bits) == 2:
                out.setdefault(bits[0].rsplit(":", 1)[-1], bits[1])
        return out

    def restore(self, snap: dict) -> list[str]:
        cmds = [":STOP"]
        for n in range(1, 5):
            f = self._fields(snap[f":CHAN{n}?"])
            cmds += [f":CHAN{n}:{k} {f[k]}" for k in self.FIELDS_CH if k in f]
        acq = self._fields(snap[":ACQ?"])
        simp = self._fields(snap[":TRIG:SIMP?"])
        wav = self._fields(snap[":WAV?"])
        st = self._fields(snap[":STAT?"])
        cmds += [
            f":TIM:TDIV {self._fields(snap[':TIM?']).get('TDIV')}",
            f":ACQ:RLEN {acq.get('RLENGTH')}",
            f":ACQ:MODE {acq.get('MODE')}",
            f":TRIG:SIMP:SOUR {simp.get('SOURCE')};LEV {simp.get('LEVEL')};SLOP {simp.get('SLOPE')}",
            f":TRIG:POS {self._fields(snap[':TRIG:POS?']).get('POSITION')}",
            f":TRIG:MODE {self._fields(snap[':TRIG:MODE?']).get('MODE')}",
            f":WAV:TRAC {wav.get('TRACE')};FORM {wav.get('FORMAT')};BYT {wav.get('BYTEORDER')};"
            f"STAR {wav.get('START')};END {wav.get('END')}",
            f":STAT:EESE {st.get('EESE')};FILT1 {st.get('FILTER1')}",
        ]
        if snap["running"]:
            cmds.append(":STAR")
        problems = []
        for c in cmds:               # every command is tried, whatever happened before
            try:
                self.w(c)
            except Exception as e:   # noqa: BLE001
                problems.append(f"{c}: {e!r}")
        errs = problems + self.errors()
        now = self.save()
        diffs = {k: (snap[k], now[k]) for k in snap if snap[k] != now[k]}
        return errs + [f"DIFF {k}: was {a!r} now {b!r}" for k, (a, b) in diffs.items()]

    # ---- waveform helpers ------------------------------------------------------
    def block(self, cmd=":WAV:SEND?") -> bytes:
        raw = self.raw(cmd)
        assert raw[:1] == b"#", raw[:20]
        nd = int(raw[1:2])
        n = int(raw[2:2 + nd])
        return raw[2 + nd: 2 + nd + n]

    def read_ch(self, ch: int, fmt: str):
        self.w(f":WAV:TRAC {ch}")
        n = int(self.q(":WAV:LENG?"))
        self.w(f":WAV:STAR 0;END {n - 1}")
        rng, off = float(self.q(":WAV:RANG?")), float(self.q(":WAV:OFFS?"))
        if fmt == "ASCII":
            self.w(":WAV:FORM ASC")
            txt = self.q(":WAV:SEND?")
            return np.array([float(x) for x in txt.split(",") if x.strip()]), rng, off, None
        self.w(f":WAV:FORM {fmt};BYT MSBF")
        data = self.block()
        counts = np.frombuffer(data, dtype=">i2" if fmt == "WORD" else "i1").astype(np.int32)
        return counts, rng, off, data


def section_single(p: Probe) -> dict:
    r: dict = {}
    p.w(":TIM:TDIV 100US;:TRIG:MODE AUTO;:TRIG:SIMP:SOUR 2;LEV 0.5;SLOP RISE")
    p.w("*CLS;:STAT:FILT1 FALL;:STAT:EESE 1")
    p.w(":STOP")
    time.sleep(0.2)
    r["eesr_after_stop"] = p.eesr()
    p.eesr()
    times = []
    for _ in range(3):
        p.eesr()
        v, dt = p.qt(":SST? 100")
        times.append((v, round(dt * 1000, 1), p.q(":TRIG:MODE?"), p.cond(), p.eesr()))
    r["sst100_at_100us (reply, ms, mode, cond, eesr)"] = times
    p.w(":TIM:TDIV 20MS")      # 200 ms per acquisition
    p.eesr()
    v, dt = p.qt(":SST? 100")
    r["sst100_at_20ms"] = (v, round(dt * 1000), p.cond(), p.eesr())
    # NORMAL trigger at a level the 0-1 V square never reaches
    p.w(":TIM:TDIV 100US;:TRIG:MODE NORM;:TRIG:SIMP:LEV 1.6")
    p.s.timeout = 20000
    p.eesr()
    v, dt = p.qt(":SST? 1")
    r["sst1_no_trigger"] = (v, round(dt * 1000), p.q(":TRIG:MODE?"), p.cond(), p.eesr())
    time.sleep(0.5)
    r["after_0.5s (cond, eesr)"] = (p.cond(), p.eesr())
    v, dt = p.qt(":SST? 5")
    r["sst5_no_trigger"] = (v, round(dt * 1000), p.cond())
    p.w(":STOP")
    time.sleep(0.1)
    r["stop_after_untriggered (cond, eesr)"] = (p.cond(), p.eesr())
    # non-query single start + latch polling, AUTO mode
    p.w(":TRIG:MODE AUTO;:TRIG:SIMP:LEV 0.5")
    for label, cmd in (("SSTART_cmd", ":SSTART"), ("TRIG_SING_STAR", ":TRIG:MODE SING;:STAR")):
        p.eesr()
        t = time.perf_counter()
        p.w(cmd)
        seen = []
        while time.perf_counter() - t < 3:
            c, e = p.cond(), p.eesr()
            seen.append((round((time.perf_counter() - t) * 1000), c, e))
            if e & 1:
                break
        r[label + " (ms, cond, eesr)"] = seen[:3] + (["..."] if len(seen) > 6 else []) + seen[-3:]
        r[label + " mode_after"] = p.q(":TRIG:MODE?")
        r[label + " errors"] = p.errors()
        p.w(":TRIG:MODE AUTO")
    # does SST? in AUTO mode (no trigger possible) still complete on the auto timer?
    p.w(":TRIG:SIMP:LEV 1.6")
    p.eesr()
    v, dt = p.qt(":SST? 100")
    r["sst100_auto_no_trigger"] = (v, round(dt * 1000), p.cond(), p.eesr())
    r["errors"] = p.errors()
    p.s.timeout = 5000
    return r


def arm_and_wait(p: Probe, limit=3.0) -> float | None:
    """Single acquisition via TRIG:MODE SING;:STAR and the EESR bit-0 latch. Seconds, or None."""
    p.eesr()
    t = time.perf_counter()
    p.w(":TRIG:MODE SING;:STAR")
    while time.perf_counter() - t < limit:
        if p.eesr() & 1:
            return time.perf_counter() - t
    return None


def section_modes(p: Probe) -> dict:
    r: dict = {}
    p.w("*CLS;:STAT:FILT1 FALL;:STAT:EESE 1")
    p.w(":TIM:TDIV 100US;:TRIG:SIMP:SOUR 2;LEV 0.5;SLOP RISE;:TRIG:MODE AUTO;:STAR")
    time.sleep(0.3)
    p.w(":WAV:TRAC 2;FORM WORD;BYT MSBF;STAR 0;END 10019")
    reads = []
    for _ in range(5):
        t = time.perf_counter()
        try:
            d = p.block()
            reads.append((round((time.perf_counter() - t) * 1000), len(d), hash(d) & 0xFFFF))
        except Exception as e:  # noqa: BLE001
            reads.append(repr(e))
            p.s.clear()
    r["read_while_running (ms, bytes, hash)"] = reads
    r["read_while_running errors"] = p.errors()
    r["cond while running"] = p.cond()
    # what does STOP leave behind when a single acquisition never triggered?
    dt = arm_and_wait(p)
    r["triggered single at 100us (s)"] = dt
    a = p.block()
    r["A srat, leng"] = (p.q(":TIM:SRAT?"), p.q(":WAV:LENG?"))
    p.w(":TIM:TDIV 200US;:TRIG:SIMP:LEV 1.6")
    p.eesr()
    p.w(":TRIG:MODE SING;:STAR")
    time.sleep(0.8)
    r["armed untriggered (cond, eesr)"] = (p.cond(), p.eesr())
    p.w(":STOP")
    time.sleep(0.1)
    r["after STOP (cond, eesr)"] = (p.cond(), p.eesr())
    r["B srat, leng"] = (p.q(":TIM:SRAT?"), p.q(":WAV:LENG?"))
    try:
        b = p.block()
        cb = np.frombuffer(b, ">i2")
        r["B same as A"] = a == b
        r["B counts min/max/levels"] = (int(cb.min()), int(cb.max()), len(np.unique(cb)))
    except Exception as e:  # noqa: BLE001
        r["B read"] = repr(e)
        p.s.clear()
    r["errors"] = p.errors()
    return r


def section_format(p: Probe) -> dict:
    r: dict = {}
    p.w("*CLS;:STAT:FILT1 FALL;:STAT:EESE 1")
    p.w(":TIM:TDIV 100US;:TRIG:SIMP:SOUR 2;LEV 0.5;SLOP RISE")
    DATA.mkdir(parents=True, exist_ok=True)
    for vdiv in (0.5, 1.0, 2.0, 0.1):
        p.w(f":CHAN2:VDIV {vdiv};:TRIG:SIMP:LEV {min(0.5, 2 * vdiv)}")
        dt = arm_and_wait(p)
        volts, rng, off, _ = p.read_ch(2, "ASCII")
        wc, _, _, wraw = p.read_ch(2, "WORD")
        res = {"done_s": dt, "rang": rng, "offs": off, "n": len(volts)}
        try:
            bc, _, _, braw = p.read_ch(2, "BYTE")
        except Exception as e:  # noqa: BLE001
            bc, braw = None, None
            res["BYTE"] = repr(e)
            p.s.clear()
        sel = np.abs(volts - off) > 1e-6
        res["WORD counts per RANG"] = float(np.median(wc[sel] * rng / (volts[sel] - off)))
        res["WORD max err V"] = float(np.max(np.abs(wc * rng / 3072 + off - volts)))
        res["WORD min/max"] = (int(wc.min()), int(wc.max()))
        if bc is not None:
            res["BYTE counts per RANG"] = float(np.median(bc[sel] * rng / (volts[sel] - off)))
            res["BYTE == WORD>>8"] = bool(np.array_equal(bc, wc >> 8))
            res["BYTE min/max"] = (int(bc.min()), int(bc.max()))
        res["errors"] = p.errors()
        r[f"CH2 at {vdiv} V/div"] = res
        if vdiv == 1.0:
            meta = {"source": "DL1700 701710 F1.52, CH2 probe-cal square wave, 2026-11-20",
                    "rang": rng, "offs": off, "srat": float(p.q(":TIM:SRAT?")),
                    "trig_pos": float(p.q(":TRIG:POS?")), "tdiv": float(p.q(":TIM:TDIV?")),
                    "vdiv": vdiv, "position": float(p.q(":CHAN2:POS?")), "n": len(volts)}
            (DATA / "ch2_1v_word.bin").write_bytes(wraw)
            if braw is not None:
                (DATA / "ch2_1v_byte.bin").write_bytes(braw)
            np.savetxt(DATA / "ch2_1v_ascii.txt", volts, fmt="%.6g")
            (DATA / "ch2_1v_meta.json").write_text(json.dumps(meta, indent=1))
    return r


def section_timeaxis(p: Probe) -> dict:
    r: dict = {}
    p.w("*CLS;:STAT:FILT1 FALL;:STAT:EESE 1")
    p.w(":TIM:TDIV 100US;:TRIG:SIMP:SOUR 2;LEV 0.5;SLOP RISE")
    for pos in (50.0, 20.0):
        p.w(f":TRIG:POS {pos}")
        arm_and_wait(p)
        v, rng, off, _ = p.read_ch(2, "ASCII")
        n = len(v)
        up = np.nonzero((v[:-1] < 0.5) & (v[1:] >= 0.5))[0] + 1
        guess = n * pos / 100
        edge = int(up[np.argmin(np.abs(up - guess))]) if len(up) else None
        r[f"pos {pos}"] = {"n": n, "rlen": p.q(":ACQ:RLEN?"), "edge_index": edge,
                           "n*pos/100": guess, "(n-20)*pos/100": (n - 20) * pos / 100,
                           "rlen*pos/100": 10000 * pos / 100, "srat": p.q(":TIM:SRAT?")}
    for q in (":WAV:TRIG?", ":WAV:SRAT?", ":WAV:BITS?", ":WAV:TYPE?"):
        try:
            r[q] = p.q(q)
        except Exception as e:  # noqa: BLE001
            r[q] = repr(e)
            p.s.clear()
    p.w(":ACQ:RLEN 1000")
    arm_and_wait(p)
    p.w(":WAV:TRAC 2")
    r["rlen 1000 -> leng, srat"] = (p.q(":WAV:LENG?"), p.q(":TIM:SRAT?"))
    r["errors"] = p.errors()
    return r


SETTERS = [
    (":CHAN3:DISP ON", ":CHAN3:DISP?"), (":CHAN3:DISP OFF", ":CHAN3:DISP?"),
    (":CHAN2:VDIV 500MV", ":CHAN2:VDIV?"), (":CHAN2:VDIV 0.3", ":CHAN2:VDIV?"),
    (":CHAN2:VDIV 50", ":CHAN2:VDIV?"), (":CHAN2:VDIV 0.001", ":CHAN2:VDIV?"),
    (":CHAN2:POS 1.5", ":CHAN2:POS?"), (":CHAN2:POS 9", ":CHAN2:POS?"),
    (":CHAN2:OFFS 0.2", ":CHAN2:OFFS?"), (":CHAN2:OFFS 100", ":CHAN2:OFFS?"),
    (":CHAN2:COUP AC", ":CHAN2:COUP?"), (":CHAN2:COUP GND", ":CHAN2:COUP?"),
    (":CHAN2:BWID 20MHZ", ":CHAN2:BWID?"), (":CHAN2:BWID 100MHZ", ":CHAN2:BWID?"),
    (":CHAN3:PROB 1", ":CHAN3:VDIV?"), (":CHAN3:PROB 10", ":CHAN3:VDIV?"),
    (":CHAN3:VDIV 50", ":CHAN3:VDIV?"), (":CHAN3:PROB 100", ":CHAN3:PROB?"),
    (":TIM:TDIV 1MS", ":TIM:TDIV?"), (":TIM:TDIV 3MS", ":TIM:TDIV?"),
    (":TIM:TDIV 0.00001", ":TIM:TDIV?"), (":TIM:TDIV 1E-9", ":TIM:TDIV?"),
    (":TIM:TDIV 50", ":TIM:TDIV?"),
    (":TRIG:MODE NORM", ":TRIG:MODE?"), (":TRIG:MODE ALEV", ":TRIG:MODE?"),
    (":TRIG:MODE NSIN", ":TRIG:MODE?"),
    (":TRIG:SIMP:SOUR 2", ":TRIG:SIMP:SOUR?"), (":TRIG:SIMP:SOUR EXT", ":TRIG:SIMP:SOUR?"),
    (":TRIG:SIMP:SOUR LINE", ":TRIG:SIMP:SOUR?"), (":TRIG:SIMP:SOUR 2", ":TRIG:SIMP:SOUR?"),
    (":TRIG:SIMP:LEV 0.25", ":TRIG:SIMP:LEV?"), (":TRIG:SIMP:LEV 50", ":TRIG:SIMP:LEV?"),
    (":TRIG:SIMP:SLOP FALL", ":TRIG:SIMP:SLOP?"), (":TRIG:SIMP:SLOP BOTH", ":TRIG:SIMP:SLOP?"),
    (":TRIG:POS 30", ":TRIG:POS?"), (":TRIG:POS 150", ":TRIG:POS?"),
    (":ACQ:RLEN 1000", ":ACQ:RLEN?"), (":ACQ:RLEN 1234", ":ACQ:RLEN?"),
    (":ACQ:RLEN 100000", ":ACQ:RLEN?"), (":ACQ:RLEN 2000000", ":ACQ:RLEN?"),
    (":ACQ:RLEN 10000", ":ACQ:RLEN?"),
]


def section_setters(p: Probe) -> dict:
    r: dict = {}
    p.w(":STOP")
    for cmd, q in SETTERS:
        try:
            p.w(cmd)
            r[cmd] = (p.q(q), p.errors())
        except Exception as e:  # noqa: BLE001
            r[cmd] = repr(e)
            p.s.clear()
    # reading a channel that is switched off
    p.w(":CHAN3:DISP OFF;:WAV:TRAC 3;FORM WORD")
    try:
        r["off channel LENG"] = p.q(":WAV:LENG?")
        d = p.block()
        r["off channel SEND bytes"] = len(d)
    except Exception as e:  # noqa: BLE001
        r["off channel SEND"] = repr(e)
        p.s.clear()
    r["off channel errors"] = p.errors()
    for q in (":COMM:REM?", ":COMM:LOCK?", ":CHAN2:MODE?"):
        try:
            r[q] = (p.q(q), p.errors())
        except Exception as e:  # noqa: BLE001
            r[q] = repr(e)
            p.s.clear()
            p.errors()
    return r


def section_speed(p: Probe) -> dict:
    r: dict = {}
    p.w("*CLS;:STAT:FILT1 FALL;:STAT:EESE 1")
    p.w(":TIM:TDIV 100US;:TRIG:SIMP:SOUR 2;LEV 0.5;SLOP RISE;:WAV:BYT MSBF")
    for fmt in ("WORD", "BYTE"):
        arm_and_wait(p)
        p.w(f":WAV:TRAC 2;FORM {fmt}")
        ts = []
        for _ in range(5):
            t = time.perf_counter()
            p.block()
            ts.append(time.perf_counter() - t)
        r[f"{fmt} transfer ms (10020 pts)"] = round(1000 * min(ts), 1)
    for chans in ([2], [1, 2], [1, 2, 3, 4]):
        for c in (1, 2, 3, 4):
            p.w(f":CHAN{c}:DISP {'ON' if c in chans else 'OFF'}")
        arms, total = [], time.perf_counter()
        for _ in range(8):
            arms.append(arm_and_wait(p) or float("nan"))
            p.q(":WAV:LENG?;:TIM:SRAT?;:TRIG:POS?") if False else None
            for c in chans:
                p.w(f":WAV:TRAC {c};FORM BYTE")
                p.q(":WAV:RANG?")
                p.q(":WAV:OFFS?")
                p.block()
        total = time.perf_counter() - total
        r[f"single-loop fps {chans}"] = round(8 / total, 2)
        r[f"arm ms {chans}"] = round(1000 * float(np.nanmedian(arms)), 1)
    # read-while-running loop, if the scope allows it
    p.w(":CHAN1:DISP ON;:CHAN3:DISP OFF;:CHAN4:DISP OFF;:TRIG:MODE AUTO;:STAR")
    time.sleep(0.2)
    t = time.perf_counter()
    try:
        for _ in range(8):
            for c in (1, 2):
                p.w(f":WAV:TRAC {c};FORM BYTE")
                p.block()
        r["running-read fps [1, 2]"] = round(8 / (time.perf_counter() - t), 2)
    except Exception as e:  # noqa: BLE001
        r["running-read"] = repr(e)
        p.s.clear()
    r["errors"] = p.errors()
    return r


def section_auto(p: Probe) -> dict:
    """How to get an untriggered (AUTO) frame: data must exist after STOP."""
    r: dict = {}
    p.w("*CLS;:STAT:FILT1 FALL;:STAT:EESE 1")
    p.w(":TIM:TDIV 100US;:TRIG:SIMP:SOUR 2;SLOP RISE;:WAV:TRAC 2;FORM WORD;BYT MSBF")
    for label, lev in (("trigger present", 0.5), ("no trigger", 1.6)):
        p.w(f":TRIG:SIMP:LEV {lev};:TRIG:MODE AUTO")
        rows = []
        for wait in (0.0, 0.05, 0.1, 0.2, 0.4, 0.8):
            p.w(":STOP")
            p.cond()
            t = time.perf_counter()
            p.w(":STAR")
            p.cond()                       # returns once STAR has been processed
            t_star = time.perf_counter() - t
            time.sleep(wait)
            p.w(":STOP")
            p.cond()
            n = len(p.block())
            rows.append((wait, round(1000 * t_star), n))
        r[f"AUTO run, wait, STOP: {label} (wait s, STAR ms, bytes)"] = rows
    # single armed without trigger, then switch to AUTO while armed
    p.w(":TRIG:SIMP:LEV 1.6")
    p.eesr()
    p.w(":TRIG:MODE SING;:STAR")
    time.sleep(0.3)
    p.w(":TRIG:MODE AUTO")
    seen = []
    t = time.perf_counter()
    while time.perf_counter() - t < 1.0:
        seen.append((round(1000 * (time.perf_counter() - t)), p.cond(), p.eesr()))
    r["single armed -> MODE AUTO (ms, cond, eesr) first/last"] = seen[:3] + seen[-2:]
    p.w(":STOP")
    p.cond()
    r["  then STOP: bytes"] = len(p.block())
    r["errors"] = p.errors()
    return r


def section_autouniq(p: Probe) -> dict:
    """Is the record after AUTO STAR -> (wait) -> STOP a new acquisition each time?"""
    r: dict = {}
    p.w("*CLS;:STAT:FILT1 FALL;:STAT:EESE 1")
    p.w(":TRIG:SIMP:SOUR 2;SLOP RISE;:TRIG:MODE AUTO;:WAV:TRAC 2;FORM WORD;BYT MSBF")
    for tdiv, lev, waits in (("100US", 1.6, (0.0,)), ("100US", 0.5, (0.0,)),
                             ("20MS", 1.6, (0.0, 0.1, 0.25)), ("20MS", 0.5, (0.0, 0.25))):
        p.w(f":TIM:TDIV {tdiv};:TRIG:SIMP:LEV {lev}")
        for wait in waits:
            rows, prev = [], None
            for _ in range(4):
                p.w(":STOP")
                p.cond()
                t = time.perf_counter()
                p.w(":STAR")
                p.cond()
                time.sleep(wait)
                p.w(":STOP")
                p.cond()
                t_cycle = time.perf_counter() - t
                d = p.block()
                h = hash(d) & 0xFFFFFF
                c = np.frombuffer(d, ">i2") if d else np.array([0])
                first_up = int(np.argmax(c > 1536)) if c.any() else -1
                rows.append((round(1000 * t_cycle), len(d), h != prev, first_up))
                prev = h
            r[f"{tdiv} lev {lev} wait {wait} (cycle ms, bytes, new, first-high idx)"] = rows
    r["errors"] = p.errors()
    return r


SECTIONS = {"single": section_single, "modes": section_modes, "format": section_format,
            "auto": section_auto, "autouniq": section_autouniq,
            "timeaxis": section_timeaxis, "setters": section_setters, "speed": section_speed,
            "gtl": lambda p: {"note": "go-to-local is sent at the end of every run"}}


def main() -> None:
    names = sys.argv[1:] or list(SECTIONS)
    p = Probe()
    print("IDN", p.q("*IDN?"))
    p.w(":COMM:HEAD OFF;VERB ON")
    print("pending errors", p.errors())
    snap = p.save()
    try:
        for name in names:
            print(f"\n=== {name} ===")
            try:
                res = SECTIONS[name](p)
            except Exception as e:      # keep going; restore still runs
                res = {"EXCEPTION": repr(e)}
                p.s.clear()
            RESULTS[name] = res
            for k, v in res.items():
                print(f"  {k}: {v}")
            left = p.restore(snap)
            if left:
                print("  restore:", left)
    finally:
        left = p.restore(snap)
        print("\nfinal restore:", left or "OK, setup identical to start")
        p.s.control_ren(constants.RENLineOperation.address_gtl)   # front panel back to local
        print("go to local: sent")
        p.s.close()
        out = HERE / "probe_results.json"
        old = json.loads(out.read_text()) if out.exists() else {}
        old.update(RESULTS)
        out.write_text(json.dumps(old, indent=1, default=str))


if __name__ == "__main__":
    main()
