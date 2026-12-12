"""From traces to the Z-scan curve (spec 003 Z-10 to Z-14, LIV-2). No Qt, no I/O.

    signal(time, volts, cfg)      one trace of one channel -> one number (Z-11 to Z-13)
    PointData                     the mean signal of every channel at one stage position
    curves(points, roles, k)      normalised OA, CA and CA/OA transmittance of one pass (Z-14)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

MEASURES = {"pp": "Peak-to-peak", "peak": "Peak", "mean": "Mean", "area": "Area"}   # Z-11
ROLES = {"ca": "Closed aperture", "oa": "Open aperture", "ref": "Reference", "rec": "Record only"}
DEFAULT_ROLES = {1: "oa", 2: "ca", 3: "rec", 4: "rec"}                              # Z-10 (Q-1)


@dataclass(frozen=True)
class SignalConfig:
    measure: str = "pp"                 # Z-11
    gate: tuple[float, float] | None = None   # Z-12, seconds from the trigger; None = whole record
    baseline: bool = True               # Z-13
    norm_k: int = 3                     # Z-14

    @property
    def unit(self) -> str:
        return "V·s" if self.measure == "area" else "V"


def signal(time: np.ndarray, volts: np.ndarray, cfg: SignalConfig) -> float:
    """Z-11 to Z-13: one number for one trace of one channel."""
    if cfg.gate is not None:
        sel = (time >= cfg.gate[0]) & (time <= cfg.gate[1])
        if not sel.any():
            return float("nan")
        t, v = time[sel], volts[sel]
    else:
        t, v = time, volts
    base = 0.0
    if cfg.baseline and cfg.measure in ("peak", "area"):
        pre = volts[time < 0]
        base = float(pre.mean()) if pre.size else 0.0
    if cfg.measure == "pp":
        return float(v.max() - v.min())
    if cfg.measure == "peak":
        return float(v.max() - base)
    if cfg.measure == "mean":
        return float(v.mean())
    if cfg.measure == "area":
        return float(np.trapezoid(v - base, t))
    raise ValueError(f"unknown measure {cfg.measure!r}")


@dataclass
class PointData:
    """One measured point: per channel the signal of each of its traces."""

    pass_no: int                 # 1 or 2
    direction: str               # "forward" or "reverse"
    point: int                   # 1 to n within the pass
    target: float
    position: float
    signals: dict[int, list[float]] = field(default_factory=dict)
    clipped: dict[int, int] = field(default_factory=dict)       # channel -> clipped traces
    status: str = "ok"           # ok, skipped, redone, moved

    def mean(self, ch: int) -> float:
        s = self.signals.get(ch) or []
        return float(np.mean(s)) if s else float("nan")

    def std(self, ch: int) -> float:
        s = self.signals.get(ch) or []
        return float(np.std(s, ddof=1)) if len(s) > 1 else 0.0

    def sem(self, ch: int) -> float:
        s = self.signals.get(ch) or []
        return self.std(ch) / np.sqrt(len(s)) if len(s) > 1 else 0.0

    @property
    def any_clipped(self) -> bool:
        return any(self.clipped.values())


def _role_channel(roles: dict[int, str], role: str) -> int | None:
    return next((ch for ch in sorted(roles) if roles[ch] == role), None)


def _norm(values: np.ndarray, k: int, final: bool) -> float:
    """Z-14: the mean of the first k points (live) or of the first and last k (final)."""
    good = np.isfinite(values)
    idx = np.flatnonzero(good)
    if idx.size == 0:
        return float("nan")
    k = max(1, min(k, idx.size))
    use = idx[:k]
    if final and idx.size >= 2 * k:
        use = np.concatenate([idx[:k], idx[-k:]])
    m = float(values[use].mean())
    return m if m != 0 else float("nan")


@dataclass(frozen=True)
class Curves:
    """Normalised transmittance of one pass, one entry per measured point (nan where unknown)."""

    position: np.ndarray
    oa: np.ndarray | None        # None when no channel has the role
    ca: np.ndarray | None
    ratio: np.ndarray | None     # CA/OA
    oa_err: np.ndarray | None    # one standard error, in normalised units
    ca_err: np.ndarray | None
    ratio_err: np.ndarray | None
    raw_oa: np.ndarray | None    # mean signals before normalising (for the table and curve.txt)
    raw_ca: np.ndarray | None

    def get(self, name: str):
        return getattr(self, name), getattr(self, name + "_err")


def curves(points: list[PointData], roles: dict[int, str], k: int = 3, final: bool = False) -> Curves:
    """LIV-2: OA, CA and CA/OA of the measured points of one pass, each normalised on its own."""
    pts = [p for p in points if p.status != "skipped"]
    pos = np.array([p.position for p in pts], dtype=float)
    oa_ch, ca_ch, ref_ch = (_role_channel(roles, r) for r in ("oa", "ca", "ref"))

    def series(ch):
        if ch is None:
            return None, None
        mean = np.array([p.mean(ch) for p in pts], dtype=float)
        sem = np.array([p.sem(ch) for p in pts], dtype=float)
        if ref_ch is not None:
            ref = np.array([p.mean(ref_ch) for p in pts], dtype=float)
            with np.errstate(divide="ignore", invalid="ignore"):
                mean, sem = mean / ref, sem / ref
        return mean, sem

    raw_oa, sem_oa = series(oa_ch)
    raw_ca, sem_ca = series(ca_ch)

    def normalised(raw, sem):
        if raw is None or raw.size == 0:
            return (None, None) if raw is None else (raw, sem)
        n = _norm(raw, k, final)
        return raw / n, sem / abs(n)

    oa, oa_err = normalised(raw_oa, sem_oa)
    ca, ca_err = normalised(raw_ca, sem_ca)
    ratio = ratio_err = None
    if raw_oa is not None and raw_ca is not None:
        with np.errstate(divide="ignore", invalid="ignore"):
            r = raw_ca / raw_oa
            rel = np.sqrt((sem_ca / raw_ca) ** 2 + (sem_oa / raw_oa) ** 2)
        if r.size:
            n = _norm(r, k, final)
            ratio, ratio_err = r / n, np.abs(r / n) * rel
        else:
            ratio, ratio_err = r, r
    return Curves(pos, oa, ca, ratio, oa_err, ca_err, ratio_err, raw_oa, raw_ca)
