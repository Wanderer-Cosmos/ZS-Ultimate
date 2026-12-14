"""Form logic and measurements for the window, without Qt, so it can be unit-tested.

Spec 002: DSP-2 (channels in divisions), DSP-5 (readouts), A-13/SAFE-1 (DC50 check),
REC-9 (recording estimate), and the labels the window shows. Allowed values come from the
driver, so the window and the driver can't disagree.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .driver import DC50_MAX_V, ChannelSetup, Setup, Trace, eng

CH_COLORS = {1: "#2a78d6", 2: "#eb6834", 3: "#1baf7a", 4: "#eda100"}   # DSP-2
TRIG_MODE_LABELS = {"AUTO": "Auto", "ALEVEL": "Auto level", "NORMAL": "Normal"}
SOURCE_LABELS = {"1": "CH1", "2": "CH2", "3": "CH3", "4": "CH4", "EXTERNAL": "EXT", "LINE": "Line"}
SLOPE_LABELS = {"RISE": "Rising", "FALL": "Falling", "BOTH": "Both"}
COUPLING_LABELS = {"DC": "DC", "AC": "AC", "GND": "GND", "DC50": "DC 50 Ω"}
BANDWIDTH_LABELS = {"FULL": "Full", "100MHZ": "100 MHz", "20MHZ": "20 MHz"}


def window_mode(scope_mode: str) -> str:
    """The trigger mode the window shows: the scope's SINGLE/NSINGLE are shown as Normal."""
    return scope_mode if scope_mode in TRIG_MODE_LABELS else "NORMAL"


def to_divisions(volts: np.ndarray, vdiv: float, offset: float, position: float) -> np.ndarray:
    """DSP-2: y = (V - offset) / V/div + position."""
    return (volts - offset) / vdiv + position


def fmt_vdiv(v: float) -> str:
    return f"{eng(v, 'V')}/div"


def fmt_tdiv(t: float) -> str:
    return f"{eng(t, 's')}/div"


def fmt_points(n: int) -> str:
    return f"{n:,}"


# ---- DSP-5 readouts -------------------------------------------------------------------------
@dataclass(frozen=True)
class Readout:
    vpp: float
    mean: float
    rms: float
    freq: float | None
    clipped: bool

    def lines(self) -> list[str]:
        f = "—" if self.freq is None else eng(self.freq, "Hz", 4)
        out = [f"Vpp {eng(self.vpp, 'V')}", f"Mean {eng(self.mean, 'V')}",
               f"RMS {eng(self.rms, 'V')}", f"Freq {f}"]
        return out + (["Clipped"] if self.clipped else [])


def rising_edges(v: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Hysteresis edge detector: rising crossings of 60 % after the signal was below 40 %.

    Returns (indices of the 50 % crossing before each rising edge, low level, high level).
    The levels are the medians of the samples below and above the midpoint.
    """
    if v.size < 4:
        return np.array([], dtype=int), float("nan"), float("nan")
    lo_, hi_ = float(v.min()), float(v.max())
    mid = (lo_ + hi_) / 2
    low = float(np.median(v[v <= mid]))
    high = float(np.median(v[v > mid])) if np.any(v > mid) else hi_
    amp = high - low
    if amp <= 0:
        return np.array([], dtype=int), low, high
    state = np.zeros(v.size, dtype=np.int8)
    state[v > low + 0.6 * amp] = 1
    state[v < low + 0.4 * amp] = -1
    idx = np.where(state != 0, np.arange(v.size), 0)          # forward-fill the last decided state
    np.maximum.accumulate(idx, out=idx)
    filled = state[idx]
    first = np.flatnonzero(state)
    if first.size == 0:
        return np.array([], dtype=int), low, high
    filled[: first[0]] = 0
    rises = np.flatnonzero((filled[1:] == 1) & (filled[:-1] == -1)) + 1
    ref = low + 0.5 * amp
    above = v > ref
    out = []
    for r in rises:                   # walk back to the 50 % crossing (few samples)
        j = r
        while j > 0 and above[j - 1]:
            j -= 1
        out.append(j)
    return np.array(out, dtype=int), low, high


def measure(trace: Trace, srat: float) -> Readout:
    """DSP-5: Vpp, mean, RMS and frequency; frequency only for a periodic signal spanning
    at least half a division (noise on an empty input gives '—')."""
    v = trace.volts
    vpp = float(v.max() - v.min())
    mean = float(v.mean())
    rms = float(np.sqrt(np.mean(v * v)))
    freq = None
    edges, low, high = rising_edges(v)
    if len(edges) >= 2 and (high - low) >= 0.5 * trace.scale:
        periods = np.diff(edges) / srat
        if len(periods) < 2 or float(np.std(periods) / np.mean(periods)) < 0.1:
            freq = float((len(edges) - 1) / ((edges[-1] - edges[0]) / srat))
    return Readout(vpp, mean, rms, freq, trace.clipped)


# ---- A-13 / SAFE-1 ------------------------------------------------------------------------------
@dataclass(frozen=True)
class TraceSummary:
    """What the DC50 check needs to remember about one trace of a channel."""
    t: float           # time.monotonic() when it arrived
    vdiv: float
    probe: int
    clipped: bool
    peak: float        # max |V|

    @classmethod
    def of(cls, trace: Trace, probe: int, t: float) -> "TraceSummary":
        return cls(t, trace.scale, probe, trace.clipped, float(np.max(np.abs(trace.volts))))


def dc50_check(ch: ChannelSetup, recent: list[TraceSummary], now: float,
               window_s: float = 5.0) -> tuple[bool, str]:
    """A-13: (allowed, message). The message explains a refusal or is the confirmation text."""
    name = f"CH{ch.n}"
    if ch.probe != 1:
        return False, f"DC50 needs probe ×1. {name} is set to ×{ch.probe}."
    fresh = [r for r in recent if now - r.t <= window_s and r.vdiv >= 1.0 and r.probe == 1]
    if not fresh:
        return False, (f"Set {name} to 1 V/div or more and let a trace come in, so the signal "
                       f"can be checked before the 50 Ω input is switched on.")
    last = fresh[-1]
    if last.clipped:
        return False, f"{name} is clipped at {fmt_vdiv(last.vdiv)}. Check the signal at a larger V/div first."
    if last.peak > DC50_MAX_V:
        return False, (f"{name} peaks at {eng(last.peak, 'V')}, above the {DC50_MAX_V:g} V "
                       f"rating assumed for the 50 Ω input.")
    return True, (f"Switch {name} to DC 50 Ω? The last trace peaks at {eng(last.peak, 'V')}; "
                  f"the 50 Ω input is assumed to take at most {DC50_MAX_V:g} V.")


# ---- REC-9 ----------------------------------------------------------------------------------------
def csv_bytes_per_trace(points: int, channels: int) -> int:
    """Rough size of one trace CSV: 'time_s' ~15 characters and ~11 per channel per row."""
    return points * (15 + 11 * channels)


def recording_estimate(points: int, channels: int, fps: float) -> tuple[float, float]:
    """(MB per trace, GB per hour)."""
    b = csv_bytes_per_trace(points, channels)
    return b / 1e6, b * max(fps, 0.0) * 3600 / 1e9


def fps_text(fps: float) -> str:
    return "—" if not math.isfinite(fps) or fps <= 0 else f"{fps:.1f} frames/s"


def frame_axis(setup: Setup) -> tuple[float, float]:
    """DSP-1: the plotted time span, from the trigger position and 10 divisions."""
    span = 10 * setup.tdiv
    start = -span * setup.trigger.position / 100
    return start, start + span
