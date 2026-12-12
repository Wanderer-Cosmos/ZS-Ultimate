"""Python control of the 2-channel Arduino pulse generator (PULSEPROG/firmware/pulsegen)."""

from .driver import (
    CHANNELS,
    MAX_BURST,
    MAX_US,
    MIN_US,
    TICK_US,
    ChannelState,
    LimitError,
    PulseGen,
    PulseGenError,
)

__all__ = [
    "PulseGen", "ChannelState", "PulseGenError", "LimitError",
    "CHANNELS", "MIN_US", "MAX_US", "MAX_BURST", "TICK_US",
]
__version__ = "0.1.0"
