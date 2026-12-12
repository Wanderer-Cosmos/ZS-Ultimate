# zeescan-scan

The lab window for the Z-scan bench: one window with three pages, **Oscilloscope**, **Stage** and
**Z-scan**. The first two are the existing programs (`SCOPEPROG/python`, `STAGEPROG/python`), shown
unchanged. The Z-scan page moves the stage through the focus and, at every position, records the stage
position together with the traces of every scope channel that is on.

Behaviour is specified in [specs/003-z-scan/spec.md](specs/003-z-scan/spec.md).

**Status (2026-11-21):** built and tested on a simulated bench. One first run on the real bench completed
a 151-point forward scan with the trigger on Auto; a pulsed scan, a reverse pass and the fault paths have
not been run on real hardware yet.

## Run

    uv sync
    uv run zeescan --simulate        # the whole window on a simulated stage, scope and laser
    uv run zeescan                   # the real bench: COM1 and GPIB0::7::INSTR
    uv run zeescan COM3 GPIB0::7::INSTR

`--simulate` opens no port. The window title says "(simulated bench)".

Close the stand-alone stage positioner, the stand-alone scope viewer and LabVIEW before starting on the
real bench: COM1 and the scope can each be used by one program at a time.

## What a scan does

1. You enter Start, End, Step (or Points), Passes and Traces per point, and choose the folder under
   **Save data to**. Every input has a small **i** that explains it.
2. **Start scan** shows what will happen and asks once.
3. At each point: move, settle, read the position, check that the scope's settings haven't changed,
   take the traces, read the position again, save.
4. **Stop** (Esc) acts at once; **Resume** measures that point again. **Pause** waits for the point to end.
5. A problem (no trigger, a changed scope setting, a device not answering, a full disk) pauses the scan
   and says what to do. It never moves the stage.

The program never changes a scope setting. Set the scope on the Oscilloscope page first.

## What a scan saves

    <Save data to>/YYYYMMDD-HHMMSS-<scan name>/
        scan.json           plan, devices, scope setup, roles, signal settings, status
        points.csv          one row per point: pass, position, signal of each channel, T_OA, T_CA, T_ratio
        index.csv           one row per trace (the scope viewer's columns, plus point, position, kept, pass)
        trace_00001.csv ... every trace, in the scope viewer's format
        events.csv          start, pauses, faults, notes, end
        curve.txt           the old LabVIEW table for pass 1 (Position, CA, OA, Trans., N.Trans)
        curve_pass2.txt     the same for the reverse pass

`uv run scope-plot <scan folder> --trace 25` (from `SCOPEPROG/python`) opens any trace.

## Plot a scan again

    uv run zscan-plot <scan folder>
    uv run zscan-plot <scan folder> --pass 2
    uv run zscan-plot <scan folder> --measure peak --gate 0:4u --norm 3     # recompute from the traces
    uv run zscan-plot <scan folder> --save plot.png --csv table.csv

## Tests

    uv run pytest

Every test name starts with the requirement it checks (`test_seq9_...`, `test_nav5_...`). They run on
the simulated bench with a virtual clock; the window tests run offscreen.

## Code

| File | What it holds |
|---|---|
| `plan.py` | The scan plan and its checks (no Qt) |
| `reduce.py` | One number per trace, and the normalised curves (no Qt) |
| `sequencer.py` | The scan: owns the stage and the scope, one step after another (no Qt) |
| `writer.py` | The scan folder, written on its own thread |
| `worker.py` | The Qt thread that owns both devices |
| `gui.py` | The Z-scan page |
| `shell.py` | The lab window: side bar, pages, who holds which device |
| `plot.py` | `zscan-plot` |
| `sim.py` | The simulated stage, scope and laser |
