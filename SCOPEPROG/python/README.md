# zeescan-scope

A live viewer, remote control and trace recorder for the Z-scan oscilloscope: a Yokogawa
DL1700 (`YOKOGAWA,701710`) on `GPIB0::7`, through the NI GPIB-USB-HS adapter. It replaces
reading the scope from LabVIEW (`Z-Scan prog.vi`, `YOKO-LABVIEW DRIVER/Ykdl1700.llb`).

Don't run it at the same time as the LabVIEW Z-scan program; both use `GPIB0::7`.

## Setup

Needs NI-VISA (already on the lab PC) and uv.

```
uv sync
```

## Use

```
uv run scope-viewer                    # the window
uv run scope-viewer GPIB0::7::INSTR    # another address
uv run scope-read trace.csv            # one snapshot of the channels that are on, no window
```

**The window:**

| Area | What it does |
|---|---|
| Plot | The live waveform on a 10 × 8 division graticule, like the scope's screen. Each channel is drawn with its own V/div and position, t = 0 is the trigger point, and the dotted line is the trigger level. Hover over the plot to read the time and each channel's voltage |
| Under the plot | Vpp, mean, RMS and frequency for each channel that is on. "Clipped" means the signal went off the screen |
| Acquire | **Run**, **Stop** and **Single**. Space toggles Run and Stop |
| Channels | On/off, V/div (− / + or type `500 mV`), position, offset, coupling, probe and bandwidth |
| Timebase | T/div and record length (1,000, 10,000 or 100,000 points) |
| Trigger | Mode (Auto, Auto level, Normal), source, slope, level and position |
| Record | Saves **every** trace of the channels that are on, until you press Stop or reach the "Stop after" count |
| Front panel | Hands the scope's keys back to you. **Take control** reads the scope's settings again and carries on |

When the scope stores a different value from the one you asked for, the window tells you. For example, "The scope set 200 mV/div (asked 300 mV/div)". Switching a channel to DC 50 Ω needs probe ×1, a recent unclipped trace at 1 V/div or more, and a confirmation.

When you close the window, the scope is left in the trigger mode shown, running if it was running when the program started, with its front panel back in local.

## Recordings

Each recording is a session folder (default `Documents/zeescan-scope/YYYYMMDD-HHMMSS/`):

| File | Contents |
|---|---|
| `trace_00001.csv` … | `time_s, CH1_V, CH2_V …`, one row per sample (7 significant digits) |
| `index.csv` | One row per trace: number, time to the ms, file, points, sample interval, t0, T/div, trigger settings, and V/div, offset, position, coupling, probe and clipped for each channel |
| `events.csv` | Start, stop, every setting changed during the recording, errors |
| `session.json` | The scope's identity, the full setup at the start and the scaling formula |

Two channels at 10,000 points make about 0.3–0.4 MB per trace, roughly 4 GB per hour at 3 traces/s. The window shows the running total and an estimate. Recording won't start with less than 2 GB free, and stops below 1 GB.

## Plotting a recording

```
uv run scope-plot "<session folder>"                  trace 1, all recorded channels on one plot
uv run scope-plot "<session folder>" --trace 25       another trace
uv run scope-plot "<session folder>" --all            every trace overlaid, one panel per channel
uv run scope-plot "<session folder>" --summary        mean and peak-to-peak of each trace over time
uv run scope-plot "<folder>	race_00007.csv"          one trace file
```

Add `--save plot.png` to write an image instead of opening a window. In the window, drag to pan, scroll to zoom, and right-click > View All to reset. Channels keep the same colours as in the viewer.

The CSVs also open directly in Excel or Origin: column A is the time in seconds, and the next columns are the channels in volts. Plot B, C and D against A as an XY scatter with lines.

## Speed

The scope sends about 0.26 MB/s over GPIB and needs about 0.15–0.2 s to start each acquisition. At 10,000 points that gives about 3 frames/s with one channel and 2.4 with four; 1,000 points is faster. The scope's own screen is faster still, so use it for fast-changing signals.

## How it is built

| File | Role |
|---|---|
| `driver.py` | The DL1700 protocol over NI-VISA, allowed values, scaling. Also `scope-read` |
| `viewmodel.py` | Readouts, the DC50 check, formatting (no Qt, unit-tested) |
| `recorder.py` | Session folders, written on their own thread |
| `worker.py` | Owns the scope in its own thread; runs the acquisition loop |
| `gui.py` | The PySide6 + pyqtgraph window |
| `plot.py` | `scope-plot`: plots of recorded sessions |
| `tools/probe_dl1700.py` | The hardware probe whose results are the spec's "system facts" |

The behaviour is defined in [specs/002-scope-viewer/spec.md](specs/002-scope-viewer/spec.md). As with the stage program, the spec is changed first, then the test named after the requirement, then the code.

```
uv run pytest                                                 # no scope needed (simulated DL1700)
$env:SCOPE_RESOURCE = "GPIB0::7::INSTR"; uv run pytest -m hardware -s   # on the real scope
```

The hardware tests put back every setting they change.
