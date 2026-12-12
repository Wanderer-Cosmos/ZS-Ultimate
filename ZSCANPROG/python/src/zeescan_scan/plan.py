"""The scan plan and its checks (spec 003 sections 4 and 5.3). No Qt, no I/O.

Section 4 of the spec is the single source of truth for every limit here. `check()` takes the
text the operator typed and returns a `Plan` or the warning for each field (section 6.4).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from zeescan_stage.driver import DECIMALS, DEFAULT_LIMITS, LimitError, Limits

MIN_STEP = 0.001            # Z-2
POINTS_RANGE = (2, 1001)    # Z-3
TRACES_RANGE = (1, 1000)    # Z-4
SETTLE_RANGE = (0.0, 10.0)  # Z-5
TRIGGER_WAIT_MAX = 60.0     # Z-7
TOLERANCE_MM = 0.0005       # Z-8
TAKEUP_RANGE = (0.0, 2.0)   # Z-9
PASSES = ("f", "r", "fr")   # Z-18: forward, reverse, forward + reverse
PASS_NAMES = {"f": "Forward", "r": "Reverse", "fr": "Forward + reverse"}
BYTES_PER_SAMPLE = 18       # PLN-4

DEFAULTS = {"start": "100.000", "end": "50.000", "step": "1.000", "points": "51", "traces": "10",
            "settle": "0.5", "speed": "10.00", "wait": "5.0", "takeup": "0.500"}
FIELD_NAMES = {"start": "Start", "end": "End", "step": "Step", "points": "Points",
               "traces": "Traces per point", "settle": "Settle time", "speed": "Speed",
               "wait": "Trigger wait", "takeup": "Take-up"}

_NUMBER = re.compile(r"[-+]?(\d+\.?\d*|\.\d+)")
_NAME = re.compile(r"[A-Za-z0-9 ._-]{1,40}")


def mm(v: float) -> str:
    return f"{v:.3f}"


def parse(field: str, text) -> float:
    """Z-17 / W-9: a finite plain decimal number, or LimitError."""
    s = str(text).strip().replace("−", "-").replace(",", ".")
    if not _NUMBER.fullmatch(s) or not math.isfinite(float(s)):
        raise LimitError(f"{FIELD_NAMES.get(field, field)} not accepted: {str(text).strip()!r} isn't a "
                         "plain number. Use a number such as 1.5 or 100.")
    return float(s)


def points_for(distance: float, step: float) -> int:
    """PLN-2: the number of points a step gives."""
    return int(math.floor(distance / step + 1e-9)) + 1


def step_for(distance: float, points: int) -> float:
    """PLN-2: the step a number of points gives, rounded to the stage's resolution."""
    return round(distance / (points - 1), DECIMALS)


def check_name(name: str) -> str | None:
    """Z-15."""
    if not _NAME.fullmatch(name.strip()):
        return "Scan name not accepted: use 1 to 40 letters, digits, spaces, - _ or ."
    return None


def folder_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-") or "scan"


@dataclass(frozen=True)
class Plan:
    start: float
    end: float
    step: float
    n: int                      # points in one pass
    traces: int
    settle: float
    speed: float
    wait: float
    takeup: float
    passes: str = "fr"          # Z-18
    end_action: str = "stay"    # SEQ-7: "stay" or "back"

    @property
    def d(self) -> int:
        """+1 towards the lens, -1 towards the detector, for the plan as entered."""
        return 1 if self.end > self.start else -1

    @property
    def distance(self) -> float:
        return abs(self.end - self.start)

    @property
    def points(self) -> tuple[float, ...]:
        """Z-18 note: every point is computed from the start, never accumulated."""
        return tuple(round(self.start + i * self.d * self.step, DECIMALS) for i in range(self.n))

    @property
    def last(self) -> float:
        return self.points[-1]

    @property
    def pass_points(self) -> tuple[tuple[float, ...], ...]:
        """SEQ-9: the positions of each pass, in the order they are visited."""
        fwd = self.points
        rev = tuple(reversed(fwd))
        return {"f": (fwd,), "r": (rev,), "fr": (fwd, rev)}[self.passes]

    @property
    def pass_dirs(self) -> tuple[int, ...]:
        """The direction of motion of each pass (+1 towards the lens)."""
        return {"f": (self.d,), "r": (-self.d,), "fr": (self.d, -self.d)}[self.passes]

    @property
    def pass_names(self) -> tuple[str, ...]:
        return {"f": ("forward",), "r": ("reverse",), "fr": ("forward", "reverse")}[self.passes]

    @property
    def n_passes(self) -> int:
        return len(self.pass_points)

    @property
    def first(self) -> float:
        return self.pass_points[0][0]

    @property
    def total_points(self) -> int:
        return self.n_passes * self.n

    @property
    def total_traces(self) -> int:
        return self.total_points * self.traces

    def towards(self, pass_index: int = 0) -> str:
        return "lens" if self.pass_dirs[pass_index] > 0 else "detector"

    def size_bytes(self, channels: int, record_length: int) -> int:
        """PLN-4."""
        return self.total_traces * max(1, channels) * record_length * BYTES_PER_SAMPLE

    def summary(self, channels: int = 2, record_length: int = 10000) -> str:
        """PLN-4. No time is shown."""
        size = size_text(self.size_bytes(channels, record_length))
        if self.n_passes > 1:
            return (f"2 passes × {self.n} points · {mm(self.step)} mm apart · {mm(self.distance)} mm "
                    f"towards the {self.towards()} and back · {self.total_traces:,} traces · about {size}")
        return (f"{self.n} points · {mm(self.step)} mm apart · {mm(self.distance)} mm towards the "
                f"{self.towards()} · {self.total_traces:,} traces · about {size}")

    def describe(self) -> str:
        """SEQ-1: the first line of the start confirmation."""
        if self.passes == "fr":
            return (f"Forward + reverse: {self.n} points from {mm(self.start)} to {mm(self.last)} mm "
                    f"and back, {mm(self.step)} mm apart.")
        if self.passes == "r":
            return (f"Reverse: {self.n} points from {mm(self.last)} to {mm(self.start)} mm, "
                    f"{mm(self.step)} mm apart, towards the {self.towards()}.")
        return (f"Forward: {self.n} points from {mm(self.start)} to {mm(self.last)} mm, "
                f"{mm(self.step)} mm apart, towards the {self.towards()}.")


def size_text(n_bytes: float) -> str:
    mb = n_bytes / 1e6
    if mb >= 1000:
        return f"{mb / 1000:.1f} GB"
    if mb >= 100:
        return f"{round(mb / 10) * 10:.0f} MB"
    return f"{max(1, round(mb)):.0f} MB"


def check(values: dict, limits: Limits = DEFAULT_LIMITS, *, record_time: float = 0.0,
          passes: str = "fr", end_action: str = "stay") -> tuple[Plan | None, dict[str, str]]:
    """PLN-3: check every field against section 4. Returns (plan, {}) or (None, {field: warning})."""
    v = {**DEFAULTS, **values}
    err: dict[str, str] = {}
    num: dict[str, float] = {}
    for key in FIELD_NAMES:
        try:
            num[key] = parse(key, v[key])
        except LimitError as e:
            err[key] = str(e)

    for key in ("start", "end"):                                            # Z-1, W-1
        if key in num and not limits.contains(num[key]):
            err[key] = (f"{FIELD_NAMES[key]} not accepted: {mm(num[key])} mm is outside the travel "
                        f"limits. Enter a position from {mm(limits.travel_min)} to "
                        f"{mm(limits.travel_max)} mm.")
    ends_ok = "start" not in err and "end" not in err
    if ends_ok and abs(num["end"] - num["start"]) < MIN_STEP - 1e-9:        # W-2
        err["end"] = (f"Start and end are the same. Enter an end at least {mm(MIN_STEP)} mm "
                      "from the start.")
        ends_ok = False
    distance = abs(num["end"] - num["start"]) if ends_ok else None

    n = None
    if "step" in num and distance is not None:                              # Z-2, W-3
        if not MIN_STEP - 1e-9 <= num["step"] <= distance + 1e-9:
            err["step"] = (f"Step not accepted: {mm(num['step'])} mm is outside {mm(MIN_STEP)} to "
                           f"{mm(distance)} mm, the distance from start to end.")
        else:
            n = points_for(distance, num["step"])
    if "points" in num:                                                     # Z-3, W-4
        p = num["points"]
        if p != int(p) or not POINTS_RANGE[0] <= p <= POINTS_RANGE[1] or (n is not None and n > POINTS_RANGE[1]):
            err["points"] = f"Points not accepted: use {POINTS_RANGE[0]} to {POINTS_RANGE[1]} points."
    if "traces" in num:                                                     # Z-4, W-5
        t = num["traces"]
        if t != int(t) or not TRACES_RANGE[0] <= t <= TRACES_RANGE[1]:
            err["traces"] = f"Traces per point not accepted: use {TRACES_RANGE[0]} to {TRACES_RANGE[1]}."
    if "settle" in num and not SETTLE_RANGE[0] <= num["settle"] <= SETTLE_RANGE[1]:   # Z-5, W-6
        err["settle"] = "Settle time not accepted: use 0 to 10 s."
    if "speed" in num and not limits.vel_min <= num["speed"] <= limits.vel_max:       # Z-6, W-8
        err["speed"] = (f"Speed not set: {num['speed']:.2f} mm/s is outside "
                        f"{limits.vel_min:.2f} to {limits.vel_max:.2f} mm/s.")
    if "wait" in num:                                                       # Z-7, W-7
        lo = record_time + 0.5
        if not lo - 1e-9 <= num["wait"] <= TRIGGER_WAIT_MAX:
            err["wait"] = (f"Trigger wait not accepted: use {lo:.1f} to {TRIGGER_WAIT_MAX:.0f} s. "
                           f"The scope needs {record_time:.3g} s per trace.")
    if "takeup" in num and not TAKEUP_RANGE[0] <= num["takeup"] <= TAKEUP_RANGE[1]:   # Z-9
        err["takeup"] = "Take-up not accepted: use 0 to 2 mm."
    if passes not in PASSES:
        err["passes"] = "Passes not accepted: choose Forward, Reverse or Forward + reverse."

    if err or n is None:
        return None, err
    return Plan(start=round(num["start"], DECIMALS), end=round(num["end"], DECIMALS),
                step=round(num["step"], DECIMALS), n=n, traces=int(num["traces"]),
                settle=num["settle"], speed=num["speed"], wait=num["wait"], takeup=num["takeup"],
                passes=passes, end_action=end_action), {}


def approach(position: float, target: float, direction: int, takeup: float,
             limits: Limits = DEFAULT_LIMITS) -> tuple[list[float], bool]:
    """SEQ-2: the moves that bring the stage to `target` arriving in `direction`.

    Returns (targets, takeup_skipped). When the stage is at or past the target (seen in the
    scan direction), it first goes back by the take-up distance. If that is outside the travel
    limits, it goes straight to the target and the caller notes it (takeup_skipped).
    """
    if (target - position) * direction > TOLERANCE_MM or takeup <= 0:
        return [target], False
    back = round(target - direction * takeup, DECIMALS)
    if not limits.contains(back):
        return [target], True
    return [back, target], False


def check_roles(roles: dict[int, str]) -> str | None:
    """Z-10 / W-11: CA, OA and Reference at most once each."""
    names = {"ca": "Closed aperture", "oa": "Open aperture", "ref": "Reference"}
    seen: dict[str, int] = {}
    for ch in sorted(roles):
        r = roles[ch]
        if r in names:
            if r in seen:
                return (f"{names[r]} is already CH{seen[r]}. Each of CA, OA and Reference can be "
                        "one channel.")
            seen[r] = ch
    return None
