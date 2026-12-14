# Spec 002: Scope viewer and trace recorder

| | |
|---|---|
| Status | Draft for lab review |
| Owner | DPHY-NLO Lab |
| Last updated | 2026-11-20 |
| Replaces | Reading the scope from LabVIEW (`Z-Scan prog.vi`, `YOKO-LABVIEW DRIVER/Ykdl1700.llb`) for viewing and recording |
| Code | `src/zeescan_scope/driver.py` (scope protocol), `viewmodel.py` (form logic and measurements, no Qt), `recorder.py` (trace files), `worker.py` (GPIB thread), `gui.py` (PySide6 window) |
| Tests | `tests/`; every test name starts with the requirement ID it checks. `tests/hw/` runs on the real scope only |
| Probe | `tools/probe_dl1700.py`, results in `tools/probe_results.json` |

## How this spec is used

Same rules as spec 001: change the requirement here first, then the test named after its ID (`test_acq2_…`), then the code until `uv run pytest` passes, then the traceability table (section 10). Where code and spec disagree, the spec is right. Section 4 is the single source of truth for every allowed value; the constants in `driver.py` must match it.

## 1. Purpose

See the Z-scan scope's waveforms live on the lab PC, set the scope up from there, and record every captured trace to disk, so a measurement can be checked and re-plotted later without LabVIEW.

Goals:

- The live view shows the same signal the scope acquired, with correct volts and seconds.
- Every trace acquired while recording is saved, numbered and timestamped. None is lost, none is saved twice.
- A setting the scope adjusts or refuses is never shown as if it had been applied.
- The operator can always stop, and can always hand the front panel back.

Non-goals (section 8 lists more): FFT and math channels, the scope's own measurements, roll display, coupling with the stage for a Z-scan.

## 2. Users and context

The same operators as spec 001, at the same bench, often in dim light. They know oscilloscopes; they don't know the scope's GPIB commands. One scope, one program at a time: **never run this program and LabVIEW `Z-Scan prog.vi` together**, both use `GPIB0::7`.

## 3. System facts (verified on hardware, 2026-11-20)

| Item | Value |
|---|---|
| Scope | Yokogawa DL1700 series, `*IDN?` = `YOKOGAWA,701710,0,F1.52`, 4 channels |
| Link | NI GPIB-USB-HS, NI-VISA 25.0, resource `GPIB0::7::INSTR`; replies end with EOI (no termination character needed) |
| Session setup | `:COMM:HEAD OFF;VERB ON`. With header on, replies are valid commands (`:CHANNEL2:VDIV 1.000E+00;…`) |
| Error queue | `:STAT:ERR?` returns `0,"No error"` or `code,"text"`. An unknown header queues error 113 and a query of it times out (`:SYST:ERR?`, `:COMM:REM?` and `:COMM:LOCK?` all do this) |
| Run state | `:STAT:COND?` bit 0 = running, bit 2 = waiting for trigger (5 = armed, no trigger yet) |
| Done latch | With `:STAT:FILT1 FALL`, bit 0 of `:STAT:EESR?` latches when the run state falls (acquisition finished or stopped); reading EESR clears it |
| Data while running | `:WAV:SEND?` while running returns an empty block (`#…0`). Data exists only after the scope stops |
| Single | `:TRIG:MODE SING;:STAR` takes about 185 ms to arm, then stops by itself after one triggered acquisition. In SINGLE the scope does not auto-trigger. `:SST? n` does the same and blocks; its timeout is about n × 10 ms + 1.2 s and it leaves `TRIG:MODE` at SINGLE. A timed-out single stays armed |
| Stop | `:STOP` after a completed acquisition keeps that record. `:STOP` before any record completed leaves an empty block: an empty block always means "no complete acquisition", never an old one |
| AUTO cycle | `:STAR` (trigger mode already AUTO), wait one record time, `:STOP` gives a new record every cycle (about 230 ms per cycle at 100 µs/div, with or without a trigger) |
| Mode change cost | A `:STAR` sent after any `:TRIG:MODE` command, even one that repeats the current mode, takes about 1,050 ms instead of 145 ms. `:TRIG:MODE` is therefore sent only when the mode changes |
| Stale replies | After a timeout, or when another program left a query unread, old replies wait in the output buffer. A device clear removes them |
| Waveform transfer | `:WAV:TRAC n;FORM WORD;BYT MSBF;STAR 0;END n−1`, then `:WAV:SEND?` returns `#8nnnnnnnn` + big-endian int16 counts |
| Scaling | volts = counts × `WAV:RANG?` / 3072 + `WAV:OFFS?` (exact to 3×10⁻⁸ V against the ASCII transfer at 0.1, 0.5, 1 and 2 V/div). `WAV:RANG?` is the V/div. One ADC step is 128 counts = 1/24 div |
| BYTE format | BYTE = WORD >> 8 (12 counts per div) and loses half of the 8-bit resolution: not used |
| Clipping | The ADC spans ±16384 counts around the screen centre (±5.33 div). Relative to the centre, counts + position × 3072 ≥ 16256 or ≤ −16384 is a clipped sample |
| Record | `WAV:LENG?` = record length × 1.002 (10,000 → 10,020; 1,000 → 1,002). The extra points follow the nominal record |
| Time axis | Sample i is at t = (i − `WAV:TRIG?`) / `TIM:SRAT?`; `WAV:TRIG?` = record length × trigger position / 100. A rising edge on CH2 at the trigger level lands 2 samples before t = 0 at 50 % and 20 % trigger position |
| Off channel | A channel that is switched off reports a length but sends an empty block |
| Setters | Values outside the allowed set are not refused: the scope snaps them silently and queues no error (0.3 V/div → 0.2, 3 ms/div → 2 ms, position 9 → 4, offset 100 V → 1 V, trigger position 150 → 100, record 1234 → 1000, 2,000,000 → 500,000). Trigger level is clamped to the range on screen, so it depends on the source channel's V/div, position and offset |
| Probe | Changing `PROB` rescales the reported V/div (50 mV at ×1 ↔ 500 mV at ×10) |
| Speed | One 10,020-point WORD trace: 77 ms. Probe frame rates at 100 µs/div, 10,000 points: 3.8 frames/s with 1 channel, 3.2 with 2, 2.4 with 4 (arming 185 ms per frame). The window itself, 1 channel: 3.1 frames/s (bench check 2026-11-20) |
| Local | `GTL` (go to local) is accepted. Any later command makes the scope remote again |

## 4. Allowed values (single source of truth)

| ID | Setting | Allowed | Notes |
|---|---|---|---|
| A-1 | V/div | 1-2-5 steps from 2 mV to 10 V at probe ×1, all multiplied by the probe factor | The ladder steps by one value per click |
| A-2 | Probe | ×1, ×10, ×100 | |
| A-3 | Position | −4.00 to +4.00 div, 0.01 div steps | |
| A-4 | Offset | Any finite voltage; the scope clamps it (A-12) | |
| A-5 | Coupling | AC, DC, GND, DC50 (50 Ω, SAFE-1) | |
| A-6 | Bandwidth | Full, 100 MHz, 20 MHz | |
| A-7 | T/div | 1-2-5 steps from 1 ns to 50 s | Long T/div means long frames (ACQ-3) |
| A-8 | Record length | 1,000, 10,000 or 100,000 points | 100,000 points takes about 0.8 s per channel to transfer |
| A-9 | Trigger mode | AUTO, AUTO LEVEL, NORMAL | The scope's SINGLE is used internally only (ACQ-2) |
| A-10 | Trigger source and slope | CH1 to CH4, EXT, LINE; rising, falling, both | |
| A-11 | Trigger level and position | Level: any finite voltage, the scope clamps it (A-12). Position: 0 to 100 % | |
| A-12 | Number format | Finite decimal numbers with an optional unit prefix (`500m`, `0.5`, `2 ms`). No NaN, infinity, text or expressions | Refused before anything is sent |
| A-13 | DC50 input | Only with probe ×1, and only after a trace at ≥ 1 V/div from the last 5 s on that channel is unclipped with its peak \|V\| ≤ 5 V | 5 V is an assumed rating, see Q-1 |

## 5. Functional requirements

Unless stated otherwise the starting state is: connected, CH2 on at 1 V/div with the 1 kHz 0–1 V square wave, CH1 on, 100 µs/div, 10,000 points, trigger AUTO on CH2 rising at 0.5 V, position 50 %, idle.

### 5.1 Connection (CON)

- **CON-1 Connect.** On start the program opens the resource, clears the device (section 3, stale replies), checks that `*IDN?` starts with `YOKOGAWA,7017`, sends `:COMM:HEAD OFF;VERB ON`, notes the run state, the trigger mode and the `FILT1` setting, sets `*CLS;:STAT:FILT1 FALL`, and reads the whole setup.
  - Given another instrument at the address, then the program says "GPIB0::7 is not a DL1700 (…IDN…)" and sends nothing else.
- **CON-2 Close.** On close (window or `close()`), the program stops the loop, sets the scope's trigger mode to the one shown in the window (never SINGLE), puts `FILT1` back, restarts acquisition if the scope was running at connect, and sends GTL.
  - Given the window is closed while armed in NORMAL, then the scope ends in NORMAL, running, with its front panel in local.
- **CON-3 Recovery.** On a timeout or VISA error the worker clears the device, sends `*CLS`, sets `FILT1` again, checks `*IDN?` and retries the cycle once. A second failure stops the loop, shows the error with a Reconnect button, and writes an event in the recording if one is running.
- **CON-4 Errors.** After every setting change the error queue is read until empty; each error is shown in the status line and logged.

### 5.2 Acquisition (ACQ)

- **ACQ-1 Run, AUTO and AUTO LEVEL.** Each frame: `:STAR` (with `:TRIG:MODE <mode>` before it only when the mode changes, section 3), wait one record time (record length ÷ sample rate) + 50 ms, `:STOP`, read. If any block is empty the wait doubles for the next try; after 3 empty tries the frame is reported as missing.
- **ACQ-2 Run, NORMAL.** Each frame: `:STOP`, clear EESR, `:STAR` (with `:TRIG:MODE SINGLE` before it only when the mode changes), poll `:STAT:EESR?` bit 0 every clamp(T/div, 20 ms, 100 ms) until it latches, read.
- **ACQ-3 Progress.** While a frame is under way the window shows "Acquiring" with the elapsed and expected time when the record takes more than 1 s, and "Waiting for trigger" when a NORMAL frame isn't done 0.5 s after its record time.
- **ACQ-4 Single.** Single acquires exactly one frame by ACQ-1 or ACQ-2 for the current mode, then the loop is idle.
- **ACQ-5 Stop.** Stop sends `:STOP` and leaves the loop idle; the last frame stays on screen. Given NORMAL with no trigger, when Stop is pressed, then the loop is idle within 200 ms.
- **ACQ-6 One frame, one acquisition.** Every frame comes from a completed acquisition made for it; frames carry a sequence number that increases by 1. Data is never taken from an earlier block.
- **ACQ-7 Channels read.** Each frame reads the channels that are on, in channel order, each with its own `WAV:RANG?` and `WAV:OFFS?`. With no channel on, the loop stays idle and says so.
- **ACQ-8 Settings between frames.** A setting requested while a frame is under way stops that acquisition, is applied, is read back, and the next frame starts. The interrupted acquisition is discarded, not shown or recorded.
- **ACQ-9 Front-panel changes.** The setup is read again at least every 2 s, so changes made on the scope itself show in the window.

### 5.3 Settings (SET, CHN, TIM, TRG)

- **SET-1 Malformed input** (A-12) is refused before anything is sent, with a message under the field.
- **SET-2 Read-back.** Every setting is read back after it is sent. When the scope stored a different value, the window shows the stored value and says "The scope set 200 mV/div (asked 300 mV/div)".
- **CHN-1** Each channel can be switched on and off. **CHN-2** V/div steps along A-1 for the channel's probe; it can also be typed. **CHN-3** Position (A-3). **CHN-4** Offset (A-4). **CHN-5** Coupling (A-5); DC50 follows SAFE-1. **CHN-6** Probe (A-2); the V/div shown follows the scope's read-back. **CHN-7** Bandwidth (A-6).
- **TIM-1** T/div steps along A-7 or can be typed. **TIM-2** Record length (A-8).
- **TRG-1** Mode (A-9). **TRG-2** Source and slope (A-10). **TRG-3** Level and position (A-11), with SET-2 when clamped.

### 5.4 Display (DSP)

- **DSP-1** The plot has a 10 × 8 division graticule. The horizontal span is the record: 10 × T/div, with t = 0 at the trigger point and a marker there.
- **DSP-2** Each channel is drawn in divisions: y = (V − offset) / V/div + position. One y axis, as on the scope; each channel has its colour (CH1 `#2a78d6`, CH2 `#eb6834`, CH3 `#1baf7a`, CH4 `#eda100`) and a ground marker at its position.
- **DSP-3** Time is computed as in section 3 and shown in engineering units.
- **DSP-4** Hovering shows the time and each channel's voltage at that time.
- **DSP-5** For each channel on: Vpp, mean, RMS and frequency (hysteresis edges at 40 % and 60 % of the high–low span; "—" when fewer than 2 rising edges). A channel with clipped samples shows "Clipped" next to its readouts.
- **DSP-6** The status line shows the IDN, frames per second, the loop state (Idle, Running, Acquiring, Waiting for trigger, Front panel, Offline) and the last error.

### 5.5 Recording (REC)

- **REC-1 Session.** Record starts a session in `<folder>/YYYYMMDD-HHMMSS/`. The folder is chosen in the window and remembered; the default is `Documents/zeescan-scope`.
- **REC-2 Files.**
  - `session.json`: IDN, program version, start time, the setup at start, the scaling formula.
  - `index.csv`: one row per trace: trace number, ISO time to the ms, file name, points, sample interval, t0, T/div, trigger mode, source, level, slope, position, and per recorded channel V/div, offset, position, coupling, probe and clipped (0/1). Each row is written and flushed when its trace is.
  - `trace_00001.csv` …: columns `time_s`, then `CHn_V` for each recorded channel, 7 significant digits.
  - `events.csv`: time, event (start, stop, setting, error, missing frame, disk), detail.
- **REC-3 Every trace.** Every frame acquired while recording is written; trace numbers are consecutive.
- **REC-4 Channel set.** The channels recorded are the channels on at start and can't change during a session: switching one of them off is refused with "Stop recording first".
- **REC-5 Settings.** A setting changed during a session is written to `events.csv`, and each trace's row carries the settings it was taken with.
- **REC-6 Writer.** Files are written on their own thread through a queue of 32 frames. When the queue is full the acquisition waits: the frame rate drops, no trace is lost.
- **REC-7 Disk guard.** Recording won't start with less than 2 GB free, and stops with an event below 1 GB.
- **REC-8 Limit.** An optional number of traces (0 = no limit) stops the session when reached.
- **REC-9 Progress.** While recording, the window shows the trace count, elapsed time, MB written and the expected GB per hour.

### 5.6 Safety (SAFE)

- **SAFE-1 DC50.** Switching a channel to DC50 is refused unless A-13 holds, with a message saying what is missing. When A-13 holds, a confirmation names the channel and the input rating before anything is sent.

### 5.7 Front panel (PNL)

- **PNL-1** "Front panel" stops the loop and sends GTL so the scope's keys work; while held there is no GPIB traffic. "Take control" reads the whole setup again and resumes the previous loop state.

### 5.8 Snapshot command (RD)

- **RD-1** `uv run scope-read [file.csv]` reads the channels that are on into one CSV, like the window's frame: it stops the scope if running, reads, and starts it again. It restores the waveform transfer settings (`WAV:TRAC`, `FORM`, `STAR`, `END`) and changes nothing else.
- **RD-2** `uv run scope-plot <session folder | trace file>` plots a recording. It shows one trace (`--trace n`, default 1) with every recorded channel on one axis in the viewer's colours, or every trace overlaid with a panel per channel (`--all`), or each trace's mean and peak-to-peak against time (`--summary`). `--save file.png` writes an image instead of opening a window.

## 6. User interface

Desktop window, 1320 px reference width, styled after Tailwind CSS:
- **Colours:** the gray scale for surfaces and text, blue-600 `#2563EB` for primary actions, red-600 for Stop and recording, and green/amber/red badges for state. All colours are in `gui.TW`.
- **Type:** Segoe UI (Windows' system font; Inter if installed), 13 px text, 600 weight for titles and values.
- **Shapes:** white cards with a gray-200 border and 10 px corners, inputs and buttons with 6 px corners.
- **Forms:** every field has its label above it.

- **Header:** title with "Yokogawa DL1700 · firmware · address" under it; a Connected / Offline badge; Reconnect when offline.
- **Left, wide:** the plot (DSP-1 to DSP-4), and under it one stat card per channel that is on: Vpp, mean, RMS and frequency in a 2 × 2 grid, with a Clipped badge (DSP-5).
- **Right column, 360 px, scrolling, top to bottom:**
  - Acquisition: Run (primary), Stop (red), Single, a state badge and frames/s.
  - Channels: a card per channel headed by an on/off switch in the channel's colour. When the channel is on:
    - Scale as a − value + input group;
    - Position and Offset side by side;
    - Coupling as a segmented control (DC, AC, GND, 50 Ω);
    - Probe and Bandwidth as dropdowns.
  - Timebase: Time / div as a − value + group, record length.
  - Trigger: Mode and Slope as segmented controls; Source and Level; Position.
  - Recording: Folder with Browse, Stop after, the Record / Stop recording button, then count, elapsed, MB and GB/hour.
  - Front panel: Hand back the front panel / Take control.
- **Alerts:** notes, refusals and errors appear as a coloured alert at the top of the right column.
- **Status line:** DSP-6.

## 7. Non-functional requirements

- **NFR-1 Responsive:** GPIB I/O and file writing never run on the UI thread. A worker thread owns the scope; no call blocks it for longer than one query or one transfer, so Stop and settings are handled between them.
- **NFR-2 Platform:** Windows 10, Python 3.12, uv (`uv sync`, `uv run scope-viewer`), NI-VISA installed.
- **NFR-3 Accessible:** real buttons, labels and inputs, reachable by keyboard.
- **NFR-4 Testable without hardware:** the requirements are tested against a simulated DL1700 (`tests/conftest.py`) and real blocks saved by the probe (`tests/data/`).
- **NFR-5 Traceable:** commands that change the scope, read-back differences and errors are logged on the `zeescan_scope` logger.
- **NFR-6 Frame rate:** at least the rates in section 3 (about 3 frames/s with 2 channels at 10,000 points).

## 8. Out of scope

- FFT, math channels, the scope's own measurements and cursors (beyond hover), zoom.
- Averaging and envelope acquisition, history memory, roll display, advanced trigger types (A→B, pattern, width, TV).
- Saving or loading whole scope setups.
- Running a Z-scan together with the stage. That will be its own spec.

## 9. Open questions

| ID | Question | Affects |
|---|---|---|
| Q-1 | What is the DL1700's maximum input on DC50 (50 Ω)? 5 V peak is assumed. Check the user's manual and update A-13. | SAFE-1 |
| Q-2 | How does the scope behave at slow T/div where it may switch to roll mode (≥ 100 ms/div)? Test that ACQ-1 and ACQ-2 still give whole records. | ACQ-1, ACQ-2, A-7 |
| Q-3 | Is the 2-sample offset between the trigger point and the digitised edge the same at other T/div? It is 0.02 % of the record at 10,000 points. | DSP-3 |
| Q-4 | Which other record lengths does the scope accept (it accepted 1,000, 10,000, 100,000 and 500,000)? | A-8 |
| Q-5 | ACQ-2 (NORMAL) was verified on the scope by the probe, but not yet through the window: during the bench check the trigger source was CH1, which was switched off. Repeat with the source on a channel that has a signal. | ACQ-2, ACQ-3 |

## 10. Traceability

| Requirement | Code | Tests | Status |
|---|---|---|---|
| Section 3 facts | `tools/probe_dl1700.py` | `tests/hw/test_hardware.py` (on the scope) | Verified 2026-11-20 |
| A-1 to A-12 | `driver.VDIV_X1`, `driver.TDIVS`, `driver.parse_value`, `driver.DL1700.set_*` | `tests/test_driver.py::test_a*`, `test_set1_*` | Implemented |
| A-13, SAFE-1 | `viewmodel.dc50_check`, `worker.ScopeWorker.apply`, `MainWindow.on_dc50` | `test_safe1_*` (viewmodel, worker, gui) | Implemented; 5 V rating open (Q-1) |
| CON-1, CON-2 | `driver.DL1700.__init__`, `DL1700.close`, `worker.open`, `worker.close`, `MainWindow._teardown` | `test_con1_*`, `test_con2_*` | Implemented, bench-checked |
| CON-3, CON-4 | `driver.DL1700.recover`, `driver.DL1700.errors`, `worker._fault`, `worker._offline` | `test_con3_*`, `test_con4_*` | Implemented |
| ACQ-1, ACQ-6, ACQ-7 | `driver.DL1700.start`, `stop`, `read`, `worker._auto_stop`, `worker._read` | `test_acq1_*`, `test_acq6_*`, `test_acq7_*`, `test_hw_acq1_*` | Implemented, bench-checked |
| ACQ-2, ACQ-3 | `driver.DL1700.arm_single`, `done`, `worker._poll`, `worker._progress` | `test_acq2_*`, `test_acq3_*` | Implemented; see Q-5 |
| ACQ-4, ACQ-5, ACQ-8, ACQ-9 | `worker.single`, `stop`, `apply`, `_refresh` | `test_acq4_*`, `test_acq5_*`, `test_acq8_*`, `test_acq9_*` | Implemented |
| SET-1, SET-2, CHN, TIM, TRG | `driver.DL1700.set_channel`, `set_timebase`, `set_trigger`, `MainWindow._apply` | `test_set*`, `test_chn*`, `test_tim*`, `test_trg*` | Implemented |
| DSP-1 to DSP-6 | `viewmodel`, `gui.ScopePlot`, `MainWindow.on_frame`, `_status` | `test_dsp*` | Implemented, bench-checked |
| REC-1 to REC-9 | `recorder.Recorder`, `worker.start_recording`, `MainWindow._record` | `tests/test_recorder.py`, `test_rec*` (worker, gui) | Implemented, bench-checked (20 traces) |
| PNL-1 | `worker.ScopeWorker.hold`, `resume` | `test_pnl1_*` | Implemented; front-panel keys still to be tried by hand |
| RD-1 | `driver.main` | `test_rd1_*` | Implemented |
| RD-2 | `plot.main` | `tests/test_plot.py` | Implemented |
