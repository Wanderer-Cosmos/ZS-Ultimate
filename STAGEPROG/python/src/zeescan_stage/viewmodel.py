"""Form logic for the window, without Qt, so it can be unit-tested.

Spec 001: MOV-1 (mode switch keeps the target), MOV-4 (step buttons), MOV-5
(button label and helper), LIM-8 (checks while typing), SPD-1/SPD-2 (speed
field), POS-2/POS-3 (track ticks, position label side), MOV-7 (progress).
All checks reuse the driver's, so the window and the driver can't disagree.
"""

from __future__ import annotations

from dataclasses import dataclass

from .driver import LimitError, Limits, check_speed, parse_number, plan_move, sweep_end

# MOV-4: screen order. The lens end is on the left (POS-2), so the buttons on the
# left (+) move the carriage left.
STEPS = (10.0, 1.0, 0.1, -0.1, -1.0, -10.0)
MAX_SAVED = 6
# SWP-1: direction -> (row title, the end it goes to)
SWEEPS = {"to_detector": ("Lens → Detector", "detector"),
          "to_lens": ("Detector → Lens", "lens")}


def fmt(v: float) -> str:
    """mm with 3 decimals and a typographic minus (the window can show it)."""
    return f"{v:.3f}".replace("-", "−")


def signed(v: float) -> str:
    return f"{v:+.3f}".replace("-", "−")


@dataclass(frozen=True)
class SpeedCheck:
    value: float | None
    message: str
    ok: bool


def check_speed_text(text: str, limits: Limits) -> SpeedCheck:
    """SPD-1, SPD-2."""
    try:
        v = parse_number("Speed", text)
        check_speed(v, None, limits)
    except LimitError as e:
        return SpeedCheck(None, str(e), False)
    return SpeedCheck(v, f"Allowed {limits.vel_min:.2f} to {limits.vel_max:.2f} mm/s · used for every move", True)


@dataclass(frozen=True)
class MoveCheck:
    ok: bool
    message: str            # helper text when ok, warning when not
    button: str             # Move button label (MOV-5)
    target: float | None
    value: float | None     # rounded distance (relative) or position (absolute)


def check_move_text(mode: str, text: str, position: float, limits: Limits,
                    speed: SpeedCheck) -> MoveCheck:
    """LIM-8 and MOV-5: what the Move panel shows for the current input."""
    rel = mode == "rel"
    idle_label = "Move" if rel else "Move to position"
    try:
        v = parse_number("Distance" if rel else "Target position", text)
        target, v = plan_move(v, relative=rel, position=position, limits=limits)
    except LimitError as e:
        return MoveCheck(False, str(e), idle_label, None, None)
    if not speed.ok:
        return MoveCheck(False, "Fix the speed before moving. " + speed.message, idle_label, None, None)
    label = f"Move {signed(v)} mm" if rel else f"Move to {fmt(v)} mm"
    return MoveCheck(True, f"Ends at {fmt(target)} mm", label, target, v)   # no time estimate (MOV-5)


def convert_for_mode(text: str, new_mode: str, position: float) -> str:
    """MOV-1: switching mode keeps the same target. Unparseable text is left alone."""
    try:
        v = parse_number("Value", text)
    except LimitError:
        return text
    return f"{(v - position) if new_mode == 'rel' else (position + v):.3f}"


def apply_step(text: str, mode: str, step: float, position: float, limits: Limits) -> str:
    """MOV-4: relative sets the distance; absolute adjusts the target within the limits."""
    if mode == "rel":
        return f"{step:.3f}"
    try:
        base = parse_number("Value", text)
    except LimitError:
        base = position
    return f"{min(limits.travel_max, max(limits.travel_min, base + step)):.3f}"


def ticks(limits: Limits, count: int = 7) -> list[float]:
    """POS-2: evenly spaced tick values across the limits."""
    span = limits.travel_max - limits.travel_min
    return [round(limits.travel_min + span * i / (count - 1), 1) for i in range(count)]


def screen_fraction(value: float, limits: Limits) -> float:
    """POS-2: where a position sits on the track, 0 = left edge (lens end, travel_max),
    1 = right edge (detector end, travel_min)."""
    span = (limits.travel_max - limits.travel_min) or 1.0
    return (limits.travel_max - value) / span


def label_left_of_carriage(position: float, limits: Limits) -> bool:
    """POS-3: when the carriage is in the right half of the track, the label sits to its left."""
    return screen_fraction(position, limits) > 0.5


@dataclass(frozen=True)
class SweepPlan:
    direction: str
    label: str              # row title, "Lens → Detector" (SWP-1)
    target: float           # the end it goes to, one move (SWP-2)
    at_end: bool            # already there: row greyed out (SWP-4)
    caption: str            # second line of the row (SWP-1, SWP-4)
    confirm_title: str      # dialog (SWP-3)
    confirm_text: str
    confirm_action: str


def sweep_plan(direction: str, position: float, limits: Limits, speed: float | None = None) -> SweepPlan:
    """SWP-1 to SWP-4: one move from `position` to the chosen end, and everything the row and
    the confirmation dialog show for it."""
    target = sweep_end(direction, limits)
    label, end = SWEEPS[direction]
    distance = abs(position - target)
    at_end = distance <= 0.0005
    caption = (f"Already at the {end} end" if at_end
               else f"To {fmt(target)} mm · {fmt(distance)} mm towards the {end}")
    at_speed = f" at {speed:.2f} mm/s" if speed else ""
    text = (f"The stage moves once, from {fmt(position)} mm to {fmt(target)} mm "
            f"({fmt(distance)} mm towards the {end}){at_speed}.")
    return SweepPlan(direction, label, target, at_end, caption,
                     f"Move to the {end} end?", text, f"Move to {end} end")


def progress(start: float, position: float, target: float) -> int:
    """MOV-7: percent of the current move done (no time left is shown)."""
    total = abs(target - start)
    return 100 if total == 0 else round(min(1.0, abs(position - start) / total) * 100)
