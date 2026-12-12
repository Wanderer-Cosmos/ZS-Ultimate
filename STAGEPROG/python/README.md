# zeescan-stage

Python port of the LabVIEW stage program in `STAGEPROG/` (Stage Positioner.vi.vi and the
VIs in `stage/`). It drives the Z-scan translation stage through an IMS MicroLYNX
indexer on RS-232 (COM1, 9600 8N1, no flow control).

Stage: 150 mm travel, max 23.62 mm/s. Positive displacement is towards the lens,
negative towards the detector. Positions are motor step counts in mm (open loop).

## Setup

```
uv sync
```

## Use

```
uv run stage-status            # read-only: firmware, position, speed, moving flag
uv run stage-positioner        # PySide6 window (spec section 6)
uv run stage-positioner COM3   # another port
```

The window shows the stage as a track (lens end left, detector end right) with
the current position under the carriage, Relative / Absolute move options,
step buttons, full-travel presets (Lens → Detector and Detector → Lens, one move
each, after a confirmation), saved positions, a Stop button (Esc), a small speed
field, and an activity log. No time estimates are shown. Serial I/O runs on a
worker thread, so the window never freezes.

From a script, `stage.sweep("to_detector")` or `stage.sweep("to_lens")` makes the
same single full-travel move.

| File | Role |
|---|---|
| `driver.py` | Controller protocol and every range check |
| `viewmodel.py` | Form logic for the window, no Qt (unit-tested) |
| `worker.py` | Owns the serial port in its own thread |
| `gui.py` | The PySide6 window |

From Python:

```python
from zeescan_stage import LimitError, Stage

with Stage("COM1") as s:
    s.initialize()               # mm units, as intialize2.vi (no POS=0 unless set_zero=True)
    s.set_speed(max_vel=10)      # mm/s
    s.move_rel(-2.0)             # waits until the move has finished
    try:
        s.move_rel(+500)         # refused: nothing is sent
    except LimitError as warning:
        print(warning)           # "Move not sent: it would end at ... From ... you can move ..."
```

## Range checks

Every move and speed change is checked before anything reaches the controller:

| What | Allowed |
|---|---|
| Move target (absolute, or current + relative) | 0.000 to 150.000 mm (shifts with `set_zero()`) |
| Relative distance | not 0 after rounding to 0.0001 mm |
| Max velocity | 0.50 to 23.62 mm/s |
| Start velocity | above 0 and below max velocity |
| Values | finite numbers only (no NaN, infinity, text, expressions) |
| Raw `Stage.command()` | `PRINT <variable>`, `SSTP`, and range-checked `MOVR`/`MOVA`/`VM=`/`VI=` only |

A refused request raises `LimitError` (or `StageBusyError` while the stage is
moving), logs a warning on the `zeescan_stage` logger and sends nothing. The
window shows the same warning under the field as you type.

## Spec-driven development

The behaviour is defined in [specs/001-stage-positioner/spec.md](specs/001-stage-positioner/spec.md).
Change the spec first, then the test named after the requirement (`test_lim1_…`),
then the code:

```
uv run pytest
```

The tests run against a simulated controller (`tests/conftest.py`), so they need
no hardware and never move the stage.

## LabVIEW → Python

| LabVIEW VI | Python |
|---|---|
| SerialConnect2.vi | `Stage("COM1")` |
| intialize2.vi | `Stage.initialize()` |
| SetSpeed.vi | `Stage.set_speed(max_vel, initial_vel)` |
| Movrel.vi | `Stage.move_rel(mm)` |
| HOME.vi | `Stage.home()` (MOVA 0, no limit-switch search) |
| SerialPOS.vi | `Stage.position` |
| SerialDisconnect2.vi | `Stage.close()` |

Unlike the VIs, the driver reads every reply, raises `StageError` when the controller
rejects a command, waits on the MVG (moving) flag instead of a fixed delay, and only
zeroes the position (`POS=0`) when asked.
