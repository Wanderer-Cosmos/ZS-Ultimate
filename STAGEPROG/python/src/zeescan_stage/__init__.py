"""Python control of the Z-scan translation stage (IMS MicroLYNX indexer).

Behaviour is specified in specs/001-stage-positioner/spec.md.
"""

from .driver import (
    DEFAULT_LIMITS,
    MAX_VEL_MM_S,
    STEPS_PER_MM,
    TRAVEL_MM,
    Limits,
    LimitError,
    Stage,
    StageBusyError,
    StageError,
)

__all__ = [
    "Stage", "Limits", "DEFAULT_LIMITS",
    "StageError", "LimitError", "StageBusyError",
    "MAX_VEL_MM_S", "STEPS_PER_MM", "TRAVEL_MM",
]
__version__ = "0.2.0"
