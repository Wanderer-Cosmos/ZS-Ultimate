# Spec 003: Z-scan acquisition

| | |
|---|---|
| Status | First build done on the simulators, 2026-11-21. First bench run 2026-11-21 (operator at the bench): three forward scans on the real stage and scope, trigger Auto, 3 channels at 100,000 points. Two were stopped and resumed by hand; the third measured all 151 points from 0 to 150 mm with no fault. At close, go-to-local failed once with a GPIB bus error. No pulsed (Normal trigger) scan, reverse pass or fault path has been run on the bench yet |
| Owner | DPHY-NLO Lab |
| Last updated | 2026-11-21 |
| Replaces | The Z-scan loop of `New Folder/z scan files/NewZscanYoko.vi` ("SSSU Z-scan Program") and the scan part of `Z-Scan prog.vi` |
| Builds on | Spec 001 (`STAGEPROG/python`, package `zeescan-stage`) and spec 002 (`SCOPEPROG/python`, package `zeescan-scope`), used as libraries and **not changed** |
| Design | [Z-scan acquisition canvas](https://claude.ai/artifact/5bapgdosbcGxkPzCCB5XLk) (14 artboards, layout A since 2026-11-21; "Ready" is interactive: it runs a simulated scan, and the navigation bar switches pages and collapses) |
| Code | `ZSCANPROG/python`, package `zeescan-scan`: `sim.py` (the simulated bench used by the tests and by `uv run zeescan --simulate`), `shell.py` (the lab window: navigation bar, pages, who holds which device), `plan.py` (scan plan and its checks, no Qt), `reduce.py` (signal per trace, transmittance, no Qt), `sequencer.py` (the scan, owns the stage and the scope, no Qt), `writer.py` (scan folder, own thread), `worker.py` (`QThread` around the sequencer), `gui.py` (PySide6 + pyqtgraph window), `plot.py` (`zscan-plot`) |
| Tests | `tests/`; every test name starts with the requirement ID it checks. They run against the simulated controller and the simulated DL1700 of specs 001 and 002 |

## How this spec is used

Same rules as specs 001 and 002: change the requirement here first, then the test named after its ID (`test_seq3_…`), then the code until `uv run pytest` passes, then the traceability table (section 10). Where code and spec disagree, the spec is right. Section 4 is the single source of truth for every allowed value.

The stage positioner (spec 001) and the scope viewer (spec 002) stay as they are. This program imports their drivers (`zeescan_stage.Stage`, `zeescan_scope.driver.DL1700`, `Frame`, `write_frame_csv`) for the scan, and their windows (`zeescan_stage.gui.MainWindow`, `zeescan_scope.gui.MainWindow`), which it shows unchanged as the Stage and Oscilloscope pages of the lab window (section 5.11). It reads a few of the windows' attributes for the navigation bar and calls nothing else in them. If a requirement here seems to need a change in either package, that is a change to spec 001 or 002 first, agreed with the lab.

## 1. Purpose

Give the bench one window, the **lab window**, with the Z-scan, the oscilloscope and the stage as pages of it, and run a Z-scan from it: step the sample through the focus, and at every position record the stage position together with the traces of every scope channel that is on, so the Z-scan curve can be seen while it is measured and recomputed later from the raw traces.

Goals:

- **Every trace is tied to where it was taken.** A trace is acquired only after the stage has stopped and settled at its point, and the position saved with it is read from the controller, not assumed from the plan.
- **No position outside the travel is ever commanded.** The whole plan is checked before the first move, and every move still goes through spec 001's range checks.
- **The scope setup belongs to the operator.** The program reads the scope's settings and never changes them. If they change during a scan, the scan pauses and says what changed.
- **Nothing is lost.** Every trace acquired for a point is saved, and a scan that is stopped, faults or crashes leaves a readable folder up to the last finished point.
- **The operator can always stop**, and can resume a stopped scan from the point where it stopped.

Non-goals (section 8 lists more): setting up the scope (that is the scope viewer's or the front panel's job), fitting the curve (β, n₂), controlling the laser or the pulse generator, more than one axis.

## 2. Users and context

The same operators as specs 001 and 002, at the same bench, often in dim light. A scan runs for minutes to an hour; the operator starts it, works on something else at the bench and checks in short glances, sometimes from a few metres away. From there they need to see: is it running, which point, does the curve look right, does it need me.

One user per device: COM1 (the stage) and `GPIB0::7` (the scope) can each be used by one program or page at a time. Inside the lab window the pages hand the devices to each other (NAV-4). Outside it, the stand-alone stage positioner, the stand-alone scope viewer and LabVIEW must be closed while the lab window needs their device (CON-2).

A Z-scan here measures the transmitted pulse energy through the sample as the sample moves along the beam through the focus of the lens. Usually one detector sees all the light (open aperture, OA) and one sees the light through an aperture (closed aperture, CA); a third channel may monitor the input energy (reference). Each is on its own scope channel.

## 3. System facts

From specs 001 and 002 (verified on hardware there), and from the old LabVIEW program (read from the VI's text, 2026-11-21, not verified by running it).

| Item | Value | Source |
|---|---|---|
| Stage | IMS MicroLYNX on COM1, positions in mm, 0 to 150 mm travel, `+` towards the lens, open loop (no encoder). Moves are `MOVA`/`MOVR`; finished when `PRINT MVG` is `FALSE` | Spec 001 §3 |
| Stage resolution | 0.0001 mm in commands (32,512 steps per mm) | Spec 001 R-6 |
| Stage speed | 10 mm/s normal, 0.50 to 23.62 mm/s allowed; `ACCL` 30.758 mm/s², so a 1 mm step takes about 0.4 s plus the `MVG` poll | Spec 001 §3, R-3 |
| Stage zero | Limits are 0 to 150 mm from the controller's zero. A zero set in the stage positioner is not remembered by the controller's next user (spec 001 Q-1) | Spec 001 ZER-2 |
| Scope | Yokogawa DL1700 on `GPIB0::7::INSTR`, 4 channels | Spec 002 §3 |
| One triggered trace | `arm_single()` (about 185 ms), wait for the `EESR` done latch, `read()`. In SINGLE the scope never auto-triggers | Spec 002 §3, ACQ-2 |
| One AUTO trace | `start()`, wait one record time + 50 ms, `stop()`, `read()`; an empty block means "no complete record", try again | Spec 002 ACQ-1 |
| Transfer | 77 ms per channel at 10,000 points (WORD); 0.8 s per channel at 100,000 | Spec 002 §3, A-8 |
| Throughput | With 2 channels at 10,000 points and a laser at 10 Hz (confirmed 2026-11-22, Q-3), about 0.45 s per trace: the scan uses about one pulse in four or five | Estimate from the rows above |
| Scope settings | The scope snaps settings silently; another program or the front panel can change them at any time | Spec 002 §3 |
| Trace file | `time_s, CHn_V`, 7 significant digits, about 0.35 MB per trace with 2 channels at 10,000 points | Spec 002 REC-2, README |
| Old program inputs | STEP SIZE, STEPS, Velocity (mm/s), Averages; header fields Name of scan, Date, Sample, Solvent, Wavelength, Beam waist, Focal length, Energy (in mW), Aperture size, Linear transmission, Notes | `NewZscanYoko.vi` |
| Old program method | `HOME.vi`, then `Movrel.vi` by STEP SIZE for STEPS points; at each point the scope's own measurement (Measure item P-P) of CH1 and CH2, averaged "Averages" times | `NewZscanYoko.vi` |
| Old output | One spreadsheet per scan: header lines, then columns `Position(mm)  CA  OA  Trans.  N.Trans`; no raw traces | `NewZscanYoko.vi` |
| Newer program ("SSSIHL Z-SCAN") | Tabs User inputs, Zscan parameters, Data acquisition, Final result. Stage by `intialize2.vi`, `HOME.vi`, `Movrel.vi` (relative distance in mm, max velocity). Scope by the DL1700 driver's own measurement (`Config Measure`, `Read Measure`, measure item P-P) on CH1 and CH2, not by traces. **Forward and reverse scans**, each with its own position, CH1 and CH2 arrays and its own CH2/CH1 graph. Saves a text file chosen with a file dialog: a header of sample, energy, sample type (solution/film), solvent, Q-delay, voltage, linear transmittance and date, then `POSITION  CH1  CH2  CH2/CH1  ch 3`. Also drives the laser (start/stop, shutter, Q-delay, voltage) through the `New laser sub vis` | `YKREAD.vi` (2025-09-16), read from the VI's labels and sub-VI names, 2026-11-21; its wiring was not read |
| Existing windows | `zeescan_stage.gui.MainWindow(port)` and `zeescan_scope.gui.MainWindow(resource, rm=…)` connect to their device in `__init__` and release it in `closeEvent` (`_teardown`). Both run embedded in a `QStackedWidget` after `setWindowFlags(Qt.WindowType.Widget)`, at 1200 × 940 px. Minimum size hints: stage 763 × 167 px, scope 1014 × 699 px | Checked on the test simulators, offscreen, 2026-11-21 |
| Stage window teardown | Closes the serial port without `SSTP`: a move that is running carries on to its target | `zeescan_stage` `gui._teardown`, `worker.close` |
| Scope window teardown | Stops the loop, ends a recording ("window closed"), restores the trigger mode, `FILT1`, transfer settings and run state, sends GTL | `zeescan_scope` `worker.close`, spec 002 CON-2 |
| Their shortcuts | `QShortcut`s on the window: Esc and the arrows (stage), Space (scope) | Both `gui.py` |
| Their headers | A `QFrame` named `"header"` at the top of each window, 12 px top and bottom margins, 1 px bottom border. Measured height including the border: stage 70 px, scope 62 px (it depends on the fonts installed) | Both `gui.py`; screenshots on the simulators, 2026-11-21 |
| Their `main()` | `app.setStyle("Fusion")`; the scope also sets `pyqtgraph` antialias off | Both `gui.py` |

## 4. Allowed values (single source of truth)

| ID | Setting | Allowed | Default | Notes |
|---|---|---|---|---|
| Z-1 | Start, end | Inside the stage's travel limits (spec 001 R-1); start ≠ end | Last scan's values | Either can be the larger, so a scan can run towards the detector or towards the lens |
| Z-2 | Step | 0.0010 mm to the distance from start to end | 1.000 mm | Always entered as a positive distance; the direction comes from start → end |
| Z-3 | Points | 2 to 1001 | 51 | Step and points are linked (PLN-2) |
| Z-4 | Traces per point | 1 to 1000 | 10 | The old program's "Averages" |
| Z-5 | Settle time | 0 to 10 s, 0.1 s steps | 0.5 s | Wait after the stage stops, before the first trace of a point |
| Z-6 | Speed | Spec 001 R-3: 0.50 to 23.62 mm/s | 10.00 mm/s | Used for every move of the scan |
| Z-7 | Trigger wait | One record time + 0.5 s to 60 s | 5 s | How long one trace may wait for a trigger before the scan pauses (FLT-1) |
| Z-8 | Position tolerance | 0.0005 mm | Fixed | Read position vs planned point (SEQ-3, SEQ-5) |
| Z-9 | Take-up distance | 0 to 2 mm | 0.5 mm | Approach to the start from the scan direction (SEQ-2) |
| Z-10 | Channel role | Closed aperture (CA), Open aperture (OA), Reference, Record only. CA, OA and Reference at most once each | CH1 OA, CH2 CA, others Record only (answered 2026-11-21, Q-1) | Every channel that is on is recorded whatever its role |
| Z-11 | Signal measure | Peak-to-peak, Peak (max − baseline), Mean, Area (integral − baseline) | Peak-to-peak | The old program's measure (Q-2) |
| Z-12 | Gate | From/to in time, inside the record, from < to | Whole record | Same gate for every channel |
| Z-13 | Baseline | Mean of the samples before t = 0, subtracted (Peak, Area only) | On | Needs a trigger position above 0 % |
| Z-14 | Normalisation | Divide by the mean of the first k points (live) and of the first k and last k points (final) | k = 3 | 1 ≤ k ≤ points ÷ 4 |
| Z-15 | Scan name | Letters, digits, space, `-`, `_`, `.`; 1 to 40 characters | Sample name | Part of the folder name |
| Z-16 | Sample numbers | Wavelength (nm), beam waist (µm), focal length (mm), energy or power (with unit µJ or mW), aperture S (0 to 1), linear transmission (0 to 1), focus z₀ (mm, inside the travel) | Last scan's values; all optional | Saved with the data; z₀ also labels the plot (LIV-1) |
| Z-17 | Number format | Spec 001 R-5: finite plain decimal numbers; for the gate also a unit prefix as spec 002 A-12 (`2u`, `1.5 µs`) | | Refused before anything is sent |
| Z-18 | Passes | **Forward** (start → end), **Reverse** (end → start), **Forward + reverse** (start → end, then back over the same points) | Forward + reverse | "Forward" is the plan as entered, whichever end it starts from (SEQ-9) |

Every point is computed, never accumulated: point i (0-based) is at `start + i × d × step`, rounded to 0.0001 mm, where d is +1 or −1 from start → end. When the step doesn't divide the distance, the last point is the last whole step before the end (PLN-2). A reverse pass visits exactly the same positions in the opposite order, so forward and reverse points can be compared one to one.

## 5. Functional requirements

Unless stated otherwise the starting state is: both devices connected, stage idle at 140.000 mm, scope with CH1 and CH2 on, 2 µs/div, 10,000 points, trigger NORMAL on CH2 rising, plan 100.000 → 50.000 mm, step 1.000 mm (51 points), 10 traces per point, settle 0.5 s.

### 5.1 Connection (CON)

- **CON-1 Two devices.** On start the program opens the stage (spec 001 CON-1, `Stage(port)`, then `initialize()` without `set_zero`) and the scope (spec 002 CON-1, `DL1700(resource)`). Each has its own status pill in the header; a failure of one doesn't block the other. A scan can't start until both are connected.
- **CON-2 Exclusive use.** Inside the lab window the pages share the devices by NAV-4. Before opening a device the program also checks whether a stand-alone stage positioner, stand-alone scope viewer or LabVIEW is running outside it, and if so names it and doesn't open that device until it is closed (W-14). A COM port that won't open gives W-13.
- **CON-3 Leaving things as found.** On close the program stops the stage if it is moving, and closes the scope with spec 002 CON-2 (`DL1700.close(trig_mode=…)`, the trigger mode from SCO-1), so the scope ends in its own trigger mode, running if it was running, front panel in local. Closing the window during a scan asks first (STP-5).
- **CON-4 Recovery.** A timeout or VISA error on the scope is retried once after `DL1700.recover()` (spec 002 CON-3). A second failure, or a stage that doesn't answer (spec 001 CON-3), pauses the scan with FLT-3.

### 5.2 Using the scope (SCO): read, never change

- **SCO-1 Settings are read, not set.** The program never sends a command that changes a channel, the timebase or the trigger. It sends only what acquisition needs: `:STOP`, `:STAR`, `:TRIG:MODE SINGLE` inside `arm_single()` (NORMAL scans only), the status and waveform queries, and the waveform transfer settings that `DL1700.close()` restores. The scan's trigger mode is the scope's mode at connect; SINGLE left by another program counts as NORMAL.
  - Given a full simulated scan, then the simulated scope's command log contains no `:CHAN`, `:TIM`, `:ACQ` or `:TRIG` setter other than `:TRIG:MODE SINGLE` during the scan and the restore sent by `DL1700.close()`, and after close every setting equals its value before connect.
- **SCO-2 Setup seen on the Oscilloscope page.** The Z-scan page has no scope panel (layout A, 2026-11-21). The operator sets and checks the scope on the Oscilloscope page (spec 002) before the scan. The Z-scan page reads the setup when it takes the scope, and every 2 s while no scan runs (spec 002 ACQ-9), to fill the start confirmation (SEQ-1): for each channel that is on its V/div, offset, coupling and probe; T/div, record length and sample rate; trigger mode, source, slope, level and position.
- **SCO-3 Front panel.** While a scan is paused or stopped the program sends GTL (spec 002 PNL-1), so the scope's own keys work. Resume takes control again and checks the setup (SCO-6) before the next trace. There is no hand-back button.
- **SCO-4 No preview on the Z-scan page** (removed 2026-11-21, layout A). The live signal is checked on the Oscilloscope page before the scan; during the scan the points table (LIV-5) gives each point's signal.
- **SCO-5 Trigger mode warning.** When the scope is in AUTO or AUTO LEVEL, the status line (LIV-6) and the start dialog say: "Trigger is Auto: traces can be taken without a laser pulse. Use Normal for pulsed measurements." It doesn't block the scan.
- **SCO-6 Setup checked at every point.** Before the first trace of each point the program reads the setup and compares it with the setup at scan start: on/off and V/div, offset, position, coupling, probe, bandwidth of each recorded channel; T/div; record length; trigger source, slope, level and position. Any difference pauses the scan with FLT-2. A channel switched on during the scan is noted and not recorded.

### 5.3 Scan plan (PLN)

- **PLN-1 Inputs.** One column of plain labelled fields, one per row, label on the left (layout A, section 6.1): **Start**, **End**, **Step**, **Points**, **Passes** (Z-18, a drop-down: Forward, Reverse, Forward + reverse), **Traces per point** and **Scan name**. A line under End, "Stage at 140.000 mm · use for Start · End", fills in where the stage is. Settle time, speed, trigger wait, take-up distance and what to do at the end are under **More settings**, below the scan control, closed by default.
- **PLN-2 Step and points are linked.** Editing the step recomputes the points (`floor(distance / step) + 1`); editing the points recomputes the step (`distance / (points − 1)`, rounded to 0.0001 mm). When the step doesn't divide the distance, the help line says "Last point 50.500 mm: the next step would pass the end."
- **PLN-3 Checked as you type.** Every field is checked against section 4 as the operator types, without I/O, and shows the warning under it (section 6.4). Every planned point is also checked with spec 001's `check_target` against the stage's current limits. Start scan with any invalid field shows the warnings and does nothing.
- **PLN-4 Summary.** Under the plan, for one pass: "51 points · 1.000 mm apart · 50.000 mm towards the detector · 510 traces · about 180 MB"; for Forward + reverse: "2 passes × 51 points · 1.000 mm apart · 50.000 mm towards the detector and back · 1,020 traces · about 370 MB". The size is passes × points × traces × channels × record length × 18 bytes. No time is shown anywhere on the page: no estimate, no time left, no elapsed time (spec 001 MOV-5; decided 2026-11-21, Q-6).
- **PLN-5 No track on the Z-scan page** (removed 2026-11-21, layout A). The stage position is in the line under End (PLN-1) and in the status line (LIV-6); the full-travel track is on the Stage page.
- **PLN-6 Remembered.** The plan, the roles, the measure and the sample details of the last scan are restored when the program starts.
- **PLN-7 No Go to start button** (removed 2026-11-21, layout A). To check the beam on the sample before a scan, move the stage on the Stage page; the scan's own approach (SEQ-2) still arrives in the scan direction.

### 5.4 Running a scan (SEQ)

- **SEQ-1 Start.** Start scan opens a confirmation (section 6.2, Start confirmation) that says the passes, the points and the direction ("Forward + reverse: 51 points from 100.000 to 50.000 mm and back, 1.000 mm apart."), the traces, the channels and their roles, the scope settings in one line, the folder, and where the stage moves first. Cancel is the default. On confirm, in this order: the plan is checked again (PLN-3); the disk is checked (DAT-6); the setup is read and kept as the scan's setup (SCO-6); the folder and `scan.json` are written (DAT-1); the speed is sent if it differs (spec 001 SPD-3); the stage approaches the start (SEQ-2).
- **SEQ-2 Approach.** Every point of a pass must be reached moving in that pass's direction, so the screw's backlash is always taken up the same way within a pass. The rule below applies at the start of every pass (for a reverse pass, "start" is its first point and the direction is reversed). If the stage is on the scan side of the start (it would reach the start moving against the scan direction), it first goes to start − d × take-up, then to the start. If that position is outside the limits it goes straight to the start and the take-up is noted in `events.csv`.
  - Given the stage at 40.000 mm and the plan 100 → 50 (towards the detector), then it moves to 100.500 mm, then to 100.000 mm.
  - Given the stage at 140.000 mm and the same plan, then it moves straight to 100.000 mm.
- **SEQ-3 At each point, in this order.** (1) `move_abs(point)` with every spec 001 LIM check, and wait until `MVG` is `FALSE`, with spec 001 LIM-10's time limit; (2) wait the settle time; (3) read `PRINT POS` → `position_mm`; if it differs from the point by more than Z-8, pause with FLT-4; (4) read the setup (SCO-6); (5) acquire the traces (SEQ-4); (6) read `PRINT POS` again → `position_after_mm`; (7) write the point (DAT-3) and update the live view.
  - Given a simulated scan, then for every point the command log shows the move, `MVG` `FALSE`, the settle wait, `POS`, and only then the first `:STAR` of that point.
- **SEQ-4 Traces.** At each point the program takes the set number of traces, each a new acquisition armed after step (3) (spec 002 ACQ-6): NORMAL by `arm_single()` and the done latch, AUTO by the ACQ-1 cycle. Each trace reads every recorded channel and is saved with its point number and position (DAT-4). The trace count shows "Trace 4 of 10".
- **SEQ-5 Position after.** If `position_after_mm` differs from `position_mm` by more than Z-8, the point is flagged "Moved during traces" in `points.csv` and the points table; the scan goes on.
- **SEQ-6 Absolute targets.** Moves are absolute (`MOVA`) to the computed point, never repeated relative steps, so rounding never adds up over a scan.
- **SEQ-7 End.** After the last point of the last pass the scan is Done: `scan.json` gets the end time and status, the curve files are written (DAT-5), and the stage does what "When the scan ends" says: **Stay at the last point** (default) or **Go back to the start**. After Forward + reverse the last point is the start, so neither moves the stage.
- **SEQ-8 Locked while running.** During a scan the plan, roles, measure, gate and scope controls are read-only. Notes stay editable; a changed note is saved as an event.
- **SEQ-9 Passes** (Z-18, added 2026-11-21). Forward runs the plan's points in order, Reverse in the opposite order, and Forward + reverse runs pass 1 forward and pass 2 reverse over the same positions. Each pass follows SEQ-2 to SEQ-6 on its own. At the turnaround, pass 2 starts with the take-up of SEQ-2: the stage goes past the end by the take-up distance (skipped and noted in `events.csv` if that is outside the limits) and comes back, so the end point is measured again, this time arriving in the reverse direction. Pause, Stop and Resume work on (pass, point) pairs: a resume continues the same pass at the same point.
  - Given 100.000 → 50.000 mm, step 1.000 mm, take-up 0.500 mm, Forward + reverse, then the stage visits 100, 99 … 50 (pass 1), then 49.500, then 50, 51 … 100 (pass 2): 102 points in all, each saved with its pass.
  - Given the same plan with Reverse, then the stage approaches from below 50.000 (take-up to 49.500 when it is above 50.000), then visits 50, 51 … 100.
  - Given the scan is stopped at pass 2, point 12, when Resume is pressed, then pass 2, point 12 is measured again from its first trace.

### 5.5 Pause and stop (STP)

- **STP-1 Stop.** "Stop" is red, in the scan control at the bottom of the left column, next to Pause, never disabled during a scan, with Esc as a shortcut shown on the button. It acts at once: `SSTP 0` if the stage is moving, `:STOP` on the scope, the trace in progress is dropped. The scan becomes **Stopped at point i of n** (with "pass p of 2" for Forward + reverse). Stop never needs a confirmation.
- **STP-2 After a stop.** Two choices: **Resume from point i** (primary) and **Finish scan**. Resume redoes point i from its first trace: its earlier traces stay on disk and in `index.csv` with `kept = 0`, so nothing is lost and nothing counts twice. Finish closes the files with status `stopped`. Closing the window while stopped is the same as Finish.
- **STP-3 Pause.** "Pause" lets the current point finish, then holds before the next move: "Paused before point i + 1" (or "Paused before point 1 of pass 2" at the turnaround). Resume continues with that point. While paused the scope's front panel can be used (SCO-3); Resume first reads the setup and checks it (SCO-6).
- **STP-4 Pausing shows.** Between the click and the end of the point the status chip reads "Pausing after this point" and the button reads "Cancel pause", which cancels it.
- **STP-5 Closing during a scan.** Closing the window while scanning or paused asks: "Stop the scan and close? The data so far is saved." with Cancel (default) and "Stop and close".

### 5.6 Problems during a scan (FLT)

Each problem pauses the scan with a banner that says what happened, where the stage is and what to do. The stage is never moved by a problem except to stop it.

- **FLT-1 No trigger.** A trace that isn't triggered within the trigger wait (Z-7) pauses the scan with P-1. Choices: **Retry** (re-arm and continue the point; its traces so far are kept), **Skip this point** (written with status `skipped`; the scan moves on), **Stop**.
- **FLT-2 Scope settings changed** (SCO-6). Pauses with P-2, listing each change as "CH1 1 V/div → 2 V/div". Choices: **Check again** (put it back on the scope first; if the setup now matches, the scan resumes with no note), **Continue with new settings** (point i and the later points are measured with them, carry the new setup number, and the change is written to `events.csv`), **Stop**. The check runs before the first trace of a point, so no point mixes two setups.
- **FLT-3 Device not responding** (CON-4). Pauses with P-4 naming the device; the other device is stopped. **Reconnect**, then **Resume from point i** (STP-2).
- **FLT-4 Stage not at the point** (SEQ-3 step 3). Pauses with P-3. **Retry the move** or **Stop**.
- **FLT-5 Disk almost full.** Below 1 GB free the scan pauses after the current trace with P-5.
- **FLT-6 Clipping doesn't pause.** A trace with clipped samples (spec 002 §3) on a recorded channel is saved and flagged; the point is marked in the table and on the curve, and a yellow note N-1 counts the clipped traces and the positions. Changing the V/div to fix it pauses the scan by FLT-2, which is intended.

### 5.7 Live view (LIV)

- **LIV-1 Z-scan curve.** The main plot shows the normalised transmittance against the stage position over the scan range (plus one step either side), drawn **with the lens end on the left** like the Stage page's track, so the plot reads in the beam's direction. The x axis is labelled in stage mm; when focus z₀ is entered, a second label row shows z = z₀ − position, negative on the lens side.
- **LIV-2 Curves.** One curve at a time, chosen by a three-way switch above the plot: **CA/OA** (the default: closed aperture divided by open aperture, CH2/CH1, the refractive part), **Open aperture** (CH1) and **Closed aperture** (CH2), each normalised by Z-14 (changed 2026-11-21, layout A). With a Reference channel, OA and CA are divided by it first. With no CA/OA roles, each recorded channel's signal is shown. The OA and CA curves use their channels' colours (spec 002 DSP-2), CA/OA is slate; markers differ in shape too (circle OA, square CA, diamond CA/OA). Each point shows the mean of its traces with a bar of ± one standard error. With two passes, pass 1 (forward) is drawn with solid lines and filled markers and pass 2 (reverse) with dashed lines and hollow markers in the same colour, and a small legend next to the switch says so. Each pass is normalised on its own (Z-14).
- **LIV-3 Planned points.** Points not yet measured are hollow ticks on the axis; the current point is a vertical line; skipped points are crossed; clipped points have an amber outline.
- **LIV-4 No latest-traces plot** (removed 2026-11-21, layout A). The waveforms are seen on the Oscilloscope page before the scan; every trace is saved (DAT-4) and `scope-plot` opens any of them. The gate is typed under More settings.
- **LIV-5 Points table.** Under the curve, behind a toggle bar that is clearly separate from the chart (changed 2026-11-21): a bordered bar, 44 px tall, at least 12 px below the chart, with an arrow (▸ closed, ▾ open), "Points", the count "23 of 102 measured" and the word **Show** or **Hide** on the right. Closed by default; the choice is remembered. Open, the chart shrinks (never below 300 px) to make room for a 240 px table, and on a short window the card scrolls, so the table never sits on the chart. One row per point, newest first: pass (→ forward, ← reverse), number, position, OA and CA signal (V or V·s), CA/OA normalised, and flags (Clipped, Skipped, Moved, Redone). **More settings** in the settings column uses the same toggle bar.
- **LIV-6 Progress.** One status line at the top of the right column: a state chip (Ready, Moving to start, Scanning, Pausing after this point, Paused, Stopped, Done), "Point 23 of 51" (preceded by "Pass 2 of 2 ·" when there are two passes) with the position "72.000 mm", and traces done out of all traces (no time, PLN-4); under it one line of detail ("Trace 4 of 10 · CH1 open aperture and CH2 closed aperture") and a thin progress bar of traces done out of all traces of all passes.
- **LIV-7 Recomputing.** Changing the measure, gate, baseline or normalisation before a scan or after it recomputes the curve from the traces in memory (or from disk after Done); during a scan they are locked (SEQ-8).

### 5.8 Data (DAT)

- **DAT-1 Folder.** Each scan writes `<root>/YYYYMMDD-HHMMSS-<scan name>/`. The root is chosen in the **Save data to** box, always visible in the left column just above Start scan (a path field and **Browse…**, with "Each scan gets its own folder inside it", the free space and the scan's expected size under it), and remembered; default `Documents/zeescan-scan`. During a scan the box reads "Saving to" and shows the scan's own folder, read-only; after the scan it reads "Saved to" with the folder and the files in it. A root that doesn't exist or can't be written is refused before the scan starts. The folder holds:
  - `scan.json`: program versions (`zeescan-scan`, `zeescan-stage`, `zeescan-scope`), start and end time, status (`running`, `done`, `stopped`, `fault`), the sample details (Z-16) and notes, the plan and every point position, the stage port, firmware, limits and speed, the scope IDN, the setup at start and every later setup (numbered), the scaling formula (spec 002), the roles, the measure, gate, baseline and normalisation.
  - `points.csv`: one row per point (DAT-3).
  - `index.csv` and `trace_00001.csv` …: one row and one file per trace (DAT-4).
  - `events.csv`: time, event, detail: start, approach, point done, pause, resume, stop, setup change, fault, skip, clip, note, end.
  - `curve.txt` (pass 1) and `curve_pass2.txt` (pass 2, when there is one): the old program's table (DAT-5), written at the end.
- **DAT-2 Compatible with `scope-plot`.** `index.csv` has spec 002 REC-2's columns in the same order, then five more: `point`, `target_mm`, `position_mm`, `kept`, `pass`. Trace files are spec 002's format, written with `zeescan_scope.driver.write_frame_csv`. So `uv run scope-plot <scan folder> --trace 25` works unchanged.
- **DAT-3 Points.** `points.csv` columns: `pass` (1 or 2), `direction` (`forward` or `reverse`), `point` (1 to n within the pass), `target_mm`, `position_mm`, `position_after_mm`, `time_start`, `time_end`, `traces`, `first_trace`, `last_trace`, `setup`, `status` (`ok`, `skipped`, `redone`, `moved`), then for each recorded channel `CHn_signal`, `CHn_std`, `CHn_clipped`, then `T_OA`, `T_CA`, `T_ratio` when the roles are set. Each row is written and flushed when its point ends.
- **DAT-4 Traces.** Every trace acquired during the scan is written, including those of a point that is later redone (`kept = 0`). Trace numbers are consecutive over the whole scan.
- **DAT-5 Old format.** One file per pass, `curve.txt` and `curve_pass2.txt`, each normalised on its own and tab-separated: the old program's header lines (Name of scan, Date, Sample, Solvent, Wavelength, Beam waist, Focal length, Energy, Aperture size, Linear transmission, Notes), then the columns `Position(mm)`, `CA`, `OA`, `Trans.`, `N.Trans` with the final normalisation, so the lab's existing Origin or Excel templates keep working (Q-4).
- **DAT-6 Disk.** A scan won't start with less than 2 GB free or less than twice its estimated size (W-12), and pauses below 1 GB (FLT-5).
- **DAT-7 Writer.** Files are written on their own thread through a queue of 32 traces (spec 002 REC-6). When it is full, acquisition waits; no trace is lost.
- **DAT-8 Crash-safe.** Every file is flushed row by row. After a crash or power cut, the folder has every finished point in `points.csv` and every trace before the crash; `scan.json` still says `running`, which `zscan-plot` reports as "incomplete".

### 5.9 Plot command (ANL)

- **ANL-1** `uv run zscan-plot <scan folder>` draws the curves of LIV-2 from `points.csv`. `--measure`, `--gate 0:4u`, `--baseline on|off` and `--norm k` recompute them from the trace files; `--pass 1|2|both` chooses the passes (default both, drawn as LIV-2). `--save file.png` writes an image; `--csv file.csv` writes the recomputed table.

### 5.10 Keyboard (KEY)

- **KEY-1** On the Z-scan page, Esc stops (STP-1) whenever a scan is running or the stage is moving, and Ctrl+Enter opens the start confirmation. Esc is shown on the Stop button; there is no footer legend (layout A). In the whole lab window, Ctrl+1, Ctrl+2 and Ctrl+3 show the Oscilloscope, Stage and Z-scan pages, in the bar's order (NAV-4 to NAV-6 apply).

### 5.11 Lab window and navigation (NAV)

The Z-scan page is one of three pages of the lab window. The other two are the existing programs' windows, shown as they are.

- **NAV-1 Three pages, one window.** `uv run zeescan` opens the lab window: a navigation bar on the left, and three pages: **Z-scan** (this spec), **Oscilloscope** (`zeescan_scope.gui.MainWindow`, spec 002) and **Stage** (`zeescan_stage.gui.MainWindow`, spec 001). The two existing windows are embedded unchanged: created with their usual arguments, made a child widget (`setWindowFlags(Qt.WindowType.Widget)`) and put in a `QStackedWidget`. Their headers, footers, styles and shortcuts stay theirs. `uv run scope-viewer` and `uv run stage-positioner` keep working on their own. The lab window opens on the last page used (Z-scan the first time).
- **NAV-2 Collapsible bar.** Open, the bar is 240 px wide: the menu button and "Z-scan lab" at the top, then one row per page with its icon and title only, in this order: Oscilloscope, Stage, Z-scan (Z-scan last, changed 2026-11-21), no subtitles: no status line, port or device names (changed 2026-11-21). Collapsed, it is a 72 px rail: the menu button, then each page's icon with its short title under it (Scope, Stage, Z-scan). No status dots either. The only mark is a lock on the Oscilloscope and Stage rows during a scan (NAV-6). The title and the status in words (NAV-3) are the row's tooltip and accessible name. The menu button (`aria-expanded`) toggles the bar and the choice is remembered. It doesn't open on hover. Below 1280 px window width it starts collapsed, because the scope page needs 1014 px (section 3).
- **NAV-3 Status on each row.** The window reads the pages' state every 500 ms, read-only: from the stage window only `connected_ok`, `offline`, `position`, `moving` and `target`; from the scope window only `state` and `recording`. The status is never shown on the bar itself (NAV-2); it is only the row's tooltip and accessible name, and the window needs it for NAV-5 and NAV-6.

  | Page | Status in words (tooltip) |
  |---|---|
  | Z-scan | Ready · Plan not valid · Moving to start · Scanning, pass 2, 23 of 51 · Pausing after 23 of 51 · Paused at point 23 · Stopped at point 23 · Done, 51 points |
  | Oscilloscope | Not open · GPIB0::7 is with Z-scan · Running · Idle · Recording · Offline · Locked during the scan |
  | Stage | Not open · COM1 is with Z-scan · COM1 is held by another program · Ready, 140.000 mm · Moving to 75.000 mm · Not responding · Locked during the scan |

- **NAV-4 One page per device.** COM1 belongs to the Stage page or the Z-scan page, GPIB0::7 to the Oscilloscope page or the Z-scan page, never to both. Showing a page gives it the devices it needs: Z-scan needs both, Oscilloscope needs GPIB0::7, Stage needs COM1.
  - The page that held the device gives it up. An existing window is closed with `close()`, so its own teardown releases the port (and, for the scope, restores it and sends GTL, spec 002 CON-2). The Z-scan page closes only that device (CON-3) and connects it again when it is shown.
  - A page that isn't shown keeps its devices until another page needs them, so switching between Oscilloscope and Stage is instant and both keep running.
  - An existing window is created when its page is first shown, and created again after it gave up its device; while it connects, its own header says so.
  - Given the Oscilloscope page running, when the Stage page is shown, then the scope keeps running. When the Z-scan page is then shown, the scope window and the stage window close and the Z-scan page connects to both devices.
- **NAV-5 Busy pages are asked first.** Before taking a device from a page that is using it, the window asks; the first button keeps everything as it is and is the default (also on Esc):
  - Stage moving (`moving`): "The stage is moving to 75.000 mm. Closing the stage page wouldn't stop it." **Keep the stage page** / **Stop the stage and switch** (presses the stage window's own Stop, waits until `moving` is false, then switches). This matters because the stage window's teardown doesn't stop a move (section 3).
  - Scope recording (`recording`): "The oscilloscope is recording. Opening the Z-scan needs the scope, so the recording would stop. The files written so far stay as they are." **Keep recording** / **Stop recording and open Z-scan**.
- **NAV-6 Locked during a scan.** From Start until the scan is Done or finished (so also while it moves to the start, is paused or is stopped, because a resumed scan needs the same devices and stage position), the Oscilloscope and Stage rows show a lock, and showing them shows a lock page instead of their window: "The {stage | oscilloscope} is in use by the Z-scan", the scan's point and position, the reason ("so every point stays where the scan put it" or "so every trace is taken with the same settings"), and **Back to Z-scan** (primary) with **Stop scan** (red, Esc) while the scan runs, or "Finish the scan on the Z-scan page to free it" when it is stopped. The scope's lock page adds: "To use the scope's own keys, pause or stop the scan: the front panel is handed back until it resumes." (SCO-3)
- **NAV-7 The scan stays in sight.** During a scan the only other pages are lock pages, and they show the scan's state and point (NAV-6). Esc on a lock page stops the scan.
- **NAV-8 Shortcuts belong to the shown page.** Only the shown page's shortcuts work: Space never starts a hidden scope page's Run, and the arrow keys never jog a hidden stage page. Qt doesn't deliver shortcuts to hidden widgets; a test for each page checks it.
- **NAV-9 Set up as when run alone.** Before the first page is created, the lab window does what both programs' `main()` do: Fusion style, `pyqtgraph` antialias off, the same logging.
- **NAV-10 Closing.** Closing the lab window during a scan asks first (STP-5). Then every open page is closed with its own teardown, so both ports are free and the scope is back in local.
- **NAV-11 One top line.** The bar's top row (menu button and "Z-scan lab") is always exactly as tall as the shown page's header, borders included, so the two bottom borders form one straight line across the window (added 2026-11-21).
  - The Z-scan page's header and the lock pages' header are 70 px including the border (69 px minimum content height).
  - For the Stage and Oscilloscope pages the window finds the existing header (`findChild(QFrame, "header")`), reads its height, and follows it when it changes (an event filter on its resize events). Nothing in those windows is changed. Measured: stage 70 px, scope 62 px.
  - Given the Oscilloscope page is shown, then the bar's top row is 62 px; when the Z-scan page is shown, it becomes 70 px.
- **NAV-12 The lab's icon** (added 2026-11-22). The lab window uses the lab's own icon (`zeescan_scan/icons/zscan.ico`, 16 to 256 px in one file) in the title bar, on the Windows taskbar and in Alt+Tab; its dialogs use it too.
  - Setting the window icon is not enough on Windows: the taskbar groups buttons by program, and a script started by Python counts as Python, so the taskbar would show Python's icon. Before the first window is created the program therefore gives itself its own identity (`SetCurrentProcessExplicitAppUserModelID`, `DPHY-NLO.Zeescan.LabWindow`).
  - The Oscilloscope and Stage pages have no title bar of their own inside the lab window. Run stand-alone (`scope-viewer`, `stage-positioner`) they still show the default icon; giving them the icon is a change to specs 001 and 002.

## 6. User interface

### 6.1 Layout (desktop, 1440 px reference width with the bar open, so the Z-scan page is 1200 px)

0. **Navigation bar** (NAV-2), left, full height: 240 px open, 72 px collapsed. Its top row lines up with the page header (NAV-11). The selected page's row is a light blue pill (`#EEF4FF`, text `#1D4ED8`), flat on the left and round on the right. The page fills the rest of the window.
1. **Header:** "Z-scan" with "Stage COM1 · Scope GPIB0::7" under it; a pill per device (Connected, Not responding, In use by …); More (⋯): Open scan folder, Connection settings.
2. **Banner** (only when paused by a problem, section 5.6).
3. **Left column, 360 px: Scan settings** (layout A, chosen 2026-11-21: like the old LabVIEW panel, no tabs). One card, top to bottom:
   - The plan fields, one per row with the label on the left (PLN-1): Start, End, the "Stage at … · use for Start · End" line, Step, Points, Passes, Traces per point, Scan name.
   - **Save data to** (DAT-1): path field and Browse…, the free space and the scan's size under it.
   - The summary (PLN-4).
   - The scan control, under a divider: **Start scan** (primary, full width) when ready; **Pause** and **Stop** (red, Esc) side by side while scanning; **Resume** and **Stop** while paused; **Resume** and **Finish scan** when stopped; **Open scan folder** and **New scan** when done. One short note under it.
   - **More settings**, closed by default: Motion (settle time, speed, trigger wait, take-up, when done), Signal (CH1 and CH2 roles Z-10, measure Z-11, gate Z-12, normalisation Z-14, baseline Z-13), Sample details for the file header (Z-15, Z-16, with energy and focus z₀) and Notes (editable during the scan).
   - Every input has an info icon after its label that explains it on hover or focus (6.5).
   - While a scan runs the fields are locked and the card's title says "Locked during the scan"; Notes stay editable.
4. **Right column, the rest of the width: Scan.** One card:
   - The status line and progress bar (LIV-6).
   - The curve switch (LIV-2) and, with two passes, the Forward / Reverse line legend.
   - The clipping note N-1 when there is one (FLT-6).
   - The Z-scan curve (LIV-1, LIV-3), 460 px tall.
   - The **Points** toggle bar and, when open, the table (LIV-5).
   - The curve's caption ("CA/OA = CH2/CH1 · normalised to the first 3 points") is on its own line under the curve switch, and the card scrolls on a short window.

Not on the Z-scan page any more (2026-11-21): the full-travel track (PLN-5), latest traces (LIV-4), the preview (SCO-4), the Scope tab (SCO-2) and the footer (KEY-1). Below about 1000 px the two columns stack, settings first.

### 6.2 States (one design artboard each)

| State | Design artboard | Requirements |
|---|---|---|
| Ready | Ready (interactive) | PLN-*, DAT-1, LIV-1, LIV-2 |
| Start confirmation | Start confirmation | SEQ-1, SEQ-2, SCO-5 |
| Scanning (pass 2 of a forward + reverse scan) | Scanning | SEQ-3, SEQ-4, SEQ-9, LIV-1 to LIV-6, STP-1, STP-3 |
| No trigger | Paused: no trigger | FLT-1 |
| Scope settings changed | Paused: scope settings changed | SCO-6, FLT-2 |
| Stopped | Stopped | STP-1, STP-2 |
| Done (both passes) | Done | SEQ-7, SEQ-9, DAT-1, DAT-5 |
| Invalid plan | Plan not valid | PLN-3, W-1 to W-9 |
| Device in use | Stage in use | CON-2, W-13, W-14 |
| Oscilloscope page | Oscilloscope page (existing window) | NAV-1, NAV-2, NAV-4 |
| Stage page | Stage page (existing window) | NAV-1, NAV-4 |
| Bar collapsed | Scanning, bar collapsed | NAV-2, NAV-7 |
| Stage page during a scan | Stage page during a scan | NAV-6 |
| Switching while recording | Switching while the scope records | NAV-5 |

The Oscilloscope and Stage artboards show screenshots of the real windows running on the test simulators, embedded 1200 px wide (stage 1200 × 970 px, scope 1200 × 940 px). They were taken on Windows' own renderer with its installed fonts (Segoe UI and Consolas, as the lab PC has no Inter or JetBrains Mono) at 2× scale, so they stay sharp when zoomed (2026-11-21). An earlier grab used Qt's offscreen renderer, which fell back to a narrow font (Agency FB) and 1× pixels, so it looked blurry and squeezed; the windows themselves were never like that.

### 6.3 Visual rules

- As spec 001 §6.3: Inter for text, JetBrains Mono for numbers; one accent blue `#1D4ED8` for actions and selection; red `#C81E1E` / `#B42318` only for Stop and errors; green `#067647` for Ready, Connected and Done; amber `#B54708` for Paused and warnings.
- Channel colours as spec 002 DSP-2: CH1 `#2a78d6`, CH2 `#eb6834`, CH3 `#1baf7a`, CH4 `#eda100`. CA/OA is slate `#344054`.
- Text contrast at least 4.5:1; click targets at least 44 px; one primary button per panel.
- The info icons (6.5) are 20 px circles, the one exception to the 44 px target size: they only show help, never act, and the same text is reachable by keyboard focus.
- The point number and current position in the status line are at least 18 px; the plot is the largest thing on the page.

### 6.4 Messages

Numbers use 3 decimals for mm, 2 for mm/s, and engineering units for time and volts. Messages use the ASCII minus `-` (spec 001 §6.4).

| ID | When | Message |
|---|---|---|
| W-1 | Start or end outside the travel (Z-1) | {Start\|End} not accepted: {value} mm is outside the travel limits. Enter a position from {travel_min} to {travel_max} mm. |
| W-2 | Start = end | Start and end are the same. Enter an end at least {min_step} mm from the start. |
| W-3 | Step outside Z-2 | Step not accepted: {step} mm is outside 0.001 to {distance} mm, the distance from start to end. |
| W-4 | Points outside Z-3 | Points not accepted: use 2 to 1001 points. |
| W-5 | Traces outside Z-4 | Traces per point not accepted: use 1 to 1000. |
| W-6 | Settle outside Z-5 | Settle time not accepted: use 0 to 10 s. |
| W-7 | Trigger wait outside Z-7 | Trigger wait not accepted: use {min} to 60 s. The scope needs {record} per trace. |
| W-8 | Speed outside Z-6 | Spec 001 W-3. |
| W-9 | Not a number (Z-17) | {Field} not accepted: {value} isn't a plain number. Use a number such as 1.5 or 100. |
| W-10 | No channel on | Switch on at least one channel on the scope. This program only reads the scope's settings. |
| W-11 | Roles | {Role} is already CH{n}. Each of CA, OA and Reference can be one channel. |
| W-12 | Disk | Only {free} GB free on {drive}. This scan needs about {size}; at least 2 GB must be free to start. |
| W-13 | Port won't open | {port} is in use by another program. Close the stage positioner or LabVIEW, then press Reconnect. |
| W-14 | Other program running | {program} is running. Close it first: it uses {port\|GPIB0::7} too. |
| P-1 | No trigger (FLT-1) | **No trigger at point {i} of {n} ({pos} mm).** The scope hasn't triggered for {wait} s. Check that the laser is firing and the trigger cable is in. The stage stays at {pos} mm; {k} of {N} traces of this point are saved. |
| P-2 | Settings changed (FLT-2) | **The scope's settings changed at point {i}.** {changes}. Traces with different settings can't be compared directly. Put the setting back on the scope and press Check again, or continue with the new settings: point {i} is then measured with them and the change is noted in the data. |
| P-3 | Stage not at point (FLT-4) | **The stage is at {pos} mm, not at {target} mm.** Check that nothing blocks the stage, then retry the move. |
| P-4 | Device not responding (FLT-3) | **The {stage controller\|scope} isn't responding.** {spec 001 CON-3 or spec 002 CON-3 detail}. The scan is paused at point {i}; reconnect, then resume. Point {i} is measured again. |
| P-5 | Disk low (FLT-5) | **Less than 1 GB free on {drive}.** Free some space, then resume. |
| N-1 | Clipping (FLT-6) | CH{n} clipped in {k} traces at {m} points ({from} to {to} mm). They are saved and flagged; the scan goes on. Raising the V/div on the scope pauses the scan and measures the point again. |

### 6.5 Help on every input (added 2026-11-21)

Every input in the settings column has a small round **i** icon right after its label. Hovering over it, or moving keyboard focus to it (Tab), shows a dark tooltip with the explanation below; it closes when the pointer or focus leaves. The icon is a real button with the accessible name "About {label}", and the tooltip is linked by `aria-describedby`, so a screen reader reads it too. The icon never changes anything. In Qt: a `QToolButton` with the text "i" and `setToolTip()` set to the text, shown on hover and on focus. The texts live in one table in the code (`gui.HELP`) so they can be checked against this one.

| Input | Help text |
|---|---|
| Start | Where the scan begins, in stage mm (0.000 to 150.000). The line under End fills it from where the stage is now. |
| End | Where the scan ends. A smaller number than Start runs towards the detector; a larger one towards the lens. |
| Step | Distance between neighbouring points, from 0.001 mm up to the Start to End distance. Changing it recomputes Points. |
| Points | How many positions the stage stops at in one pass, 2 to 1001. Changing it recomputes Step. |
| Passes | Forward runs Start to End. Reverse runs End to Start. Forward + reverse does both over the same points, to show drift or sample damage. |
| Traces per point | How many laser shots are recorded at each position, 1 to 1000. Their mean is plotted with a ± standard error bar; more traces give a smoother curve but a bigger scan. |
| Scan name | Names the scan's folder: date, time, then this name. The sample and wavelength work well, e.g. ZnSe 532 nm. |
| Save data to | The folder that holds all scans. Each scan gets its own subfolder with every trace, points.csv and curve.txt. |
| Settle time | Wait after each move before the first trace, so the stage and sample stop vibrating. 0 to 10 s. |
| Speed | Stage speed for every move, 0.50 to 23.62 mm/s. |
| Trigger wait | How long to wait for a laser pulse before the scan pauses with "No trigger". |
| Take-up | The stage goes this far past each pass's first point and comes back, so every point is reached moving the same way and the screw's backlash is always taken up the same way. |
| When done | Where the stage goes after the last point: stay there, or go back to the first point. |
| CH1, CH2 | What this channel's detector sees. Open aperture: all the light (absorption). Closed aperture: light through the small aperture (refraction). Reference: the input energy, divided out. Record only: saved, not plotted. |
| Measure | How each trace becomes one number: peak-to-peak (as the old LabVIEW program), peak, mean, or area under the pulse. |
| Gate from | Start of the part of each trace that is measured, in µs from the trigger. Set the gate around the laser pulse. |
| Gate to | End of the part of each trace that is measured, in µs from the trigger. |
| Normalise to | This many points at each end of a pass, far from the focus, are taken as transmittance 1. |
| Subtract the baseline | Subtracts the mean of the samples before the trigger, which removes any DC offset. Used with Peak, Mean and Area. |
| Sample | What the sample is, for the file header, e.g. ZnSe, 2 mm. |
| Solvent | The solvent, for a solution. Leave empty for a film or crystal. |
| Wavelength | Laser wavelength in nm, for the file header. |
| Beam waist | Beam radius at the focus in µm, needed later to fit the curve. |
| Focal length | Focal length of the lens in mm, for the file header. |
| Linear transmission | Sample transmission at low intensity, 0 to 1, needed later to fit the curve. |
| Energy | Pulse energy at the sample, for the file header. |
| Focus z₀ | Stage position of the focus. The curve then gets a second axis, z = z₀ − position. Leave empty if you don't know it yet. |
| Notes | Free text saved with the scan: alignment, filters, anything unusual. You can edit it during the scan. |

## 7. Non-functional requirements

- **NFR-1 Responsive:** no serial, GPIB or file I/O on the UI thread. One worker thread owns both the `Stage` and the `DL1700`, because a scan is strictly one step after another. It never blocks for longer than one query, one transfer or one 100 ms poll, so Stop and Pause are handled within 200 ms. Moves are sent with `wait=False` and the worker polls `MVG` itself.
- **NFR-2 Platform:** Windows 10, Python 3.12, uv (`uv sync`, `uv run zeescan`), NI-VISA installed. `zeescan-stage` and `zeescan-scope` are path dependencies (`[tool.uv.sources]`, `../../STAGEPROG/python` and `../../SCOPEPROG/python`).
- **NFR-3 Accessible:** real buttons, labels, inputs and drop-downs; everything reachable by keyboard; contrast and target sizes as in 6.3.
- **NFR-4 Testable without hardware:** the sequence, faults and files are tested against the simulated controller and DL1700, with a simulated clock so a 51-point scan runs in under a second. Hardware tests (`tests/hw/`) run a 3-point scan on the bench and leave the scope's settings as they were.
- **NFR-5 Traceable:** every command, pause, fault and resume is logged on the `zeescan_scan` logger and in `events.csv`.
- **NFR-6 Unchanged neighbours:** `uv run pytest` in `STAGEPROG/python` and `SCOPEPROG/python` still passes, with no file changed there.

## 8. Out of scope

- Changing scope settings from this program (use the scope viewer or the front panel, before the scan).
- Fitting the curves (nonlinear absorption β, nonlinear index n₂) and beam-waist calibration.
- Laser, shutter or pulse-generator control (`PULSEPROG`); energy meter readout. A pulse-generator page could be a fourth page of the lab window later (Q-10).
- Restyling the Oscilloscope and Stage pages, or merging their headers into the lab window's: they are shown exactly as they are.
- Two-way or repeated scans, adaptive steps (finer near the focus), more than one axis.
- Averaging on the scope or saving only averaged traces (Q-5).

## 9. Open questions

| ID | Question | Affects |
|---|---|---|
| Q-1 | ~~Which scope channel is which detector?~~ **Answered 2026-11-21:** CH1 is the open aperture detector and CH2 the closed aperture detector, so CA/OA = CH2/CH1, the ratio `YKREAD.vi` plots. (`NewZscanYoko.vi` wrote CA before OA, which had suggested the reverse.) | Z-10, LIV-2 |
| Q-2 | Which signal measure does the lab want by default? The old program used the scope's P-P; Peak or Area with baseline is less sensitive to noise and ringing. | Z-11 |
| Q-3 | ~~What is the laser's repetition rate?~~ **Answered 2026-11-22:** 10 Hz, one pulse every 100 ms. The default trigger wait of 5 s is far longer than that, so it stays. One trace is one pulse; reading a trace takes longer than 100 ms (about 185 ms to arm, then 77 ms per channel at 10,000 points or 0.8 s per channel at 100,000), so the scan uses some pulses and lets the others pass. | Z-7, section 3 |
| Q-4 | Can the lab share an old Z-scan data file, so `curve.txt` copies its exact header layout? | DAT-5 |
| Q-5 | For long scans, is saving every trace (about 180 MB for 51 × 10) acceptable, or should there be an option to save one averaged trace per point? | DAT-4 |
| Q-6 | ~~Should a scan show an estimated time left, or the elapsed time?~~ **Answered 2026-11-21:** neither. No time is shown anywhere on the page (PLN-4, LIV-6). The files still record when each point was measured (DAT-3, `events.csv`). | LIV-6 |
| Q-7 | Where is the controller's zero after a power cycle (spec 001 Q-1)? This program uses the default 0 to 150 mm limits from the controller's zero; a zero set in the stage positioner earlier in the day would shift where those limits really are. | Z-1, SEQ-2 |
| Q-8 | Is backlash take-up needed at all on this stage, and is 0.5 mm enough? Check by approaching a point from both sides and comparing the CA signal. | Z-9, SEQ-2 |
| Q-9 | Should the stage go back to the start after a scan by default? Drawn as "Stay at the last point" so nothing moves while nobody watches. | SEQ-7 |
| Q-10 | Should the pulse generator (`PULSEPROG`) get a page in the lab window? It has a driver and a command-line tool but no window yet. | NAV-1 |
| Q-11 | What is the lab PC's screen width? With the bar open the window needs at least 1254 px for the scope page; on a 1280 or 1366 px screen the bar should stay collapsed. | NAV-2 |

## 10. Traceability

First build 2026-11-21. Everything below was tested on the simulated bench (`zeescan_scan.sim`: a simulated MicroLYNX and DL1700 sharing one clock, following the fakes of specs 001 and 002). First bench run 2026-11-21 (operator at the bench): three forward scans on the real stage and scope, trigger Auto, 3 channels at 100,000 points. Two were stopped and resumed by hand; the third measured all 151 points from 0 to 150 mm with no fault. At close, go-to-local failed once with a GPIB bus error. No pulsed (Normal trigger) scan, reverse pass or fault path has been run on the bench yet. `tests/hw/` (NFR-4) is not written. `uv run pytest`: 151 tests pass.

| Requirement | Code | Tests | Status |
|---|---|---|---|
| Z-1 to Z-18 | `plan.check`, `plan.Plan`, `reduce.SignalConfig` | `tests/test_plan.py::test_z*`, `test_reduce.py::test_z1*` | Done on the simulators. Z-16: the aperture size S has no field in the window yet |
| CON-1, CON-3, CON-4 | `worker.ZscanWorker.open_device`, `close_device`, `sequencer.Scan._scope` | `test_con1_*`, `test_con3_*`, `test_con4_*` | Done on the simulators |
| CON-2 | `worker.open_device` (W-13 only) | `test_con1_a_port_that_will_not_open_is_named_w13` | Partly: a port that won't open is named (W-13). Looking for a running stand-alone program or LabVIEW (W-14) is not built |
| SCO-1 | `sequencer` (only `setup`, `arm_single`, `start`, `stop`, `done`, `condition`, `read`, `recover`, `local`) | `test_sco1_no_setting_is_changed_and_the_scope_is_left_as_found` | Done on the simulators |
| SCO-2, SCO-3, SCO-5 | `worker._idle`, `sequencer.Scan._local`, `gui.ZscanPage.start_lines` | `test_seq1_the_start_confirmation_*`, `test_stp3_pause_*`, `test_sco5_*` | Done on the simulators |
| SCO-6 | `sequencer.setup_changes`, `Scan._check_setup` | `test_sco6_*`, `test_flt2_*` | Done on the simulators |
| PLN-1 to PLN-4, PLN-6 | `plan`, `gui.ZscanPage._settings_card`, `_validate`, `_link`, `_restore` | `test_pln*` in `test_plan.py` and `test_gui.py` | Done on the simulators |
| SEQ-1 to SEQ-8 | `sequencer.Scan`, `gui.StartDialog` | `tests/test_sequencer.py::test_seq*` (command timeline on the simulators) | Done on the simulators |
| Z-18, SEQ-9 | `plan.Plan.pass_points`, `plan.approach`, `sequencer.Scan` | `test_z18_*`, `test_seq9_*` | Done on the simulators |
| STP-1 to STP-5 | `sequencer.Scan.stop`, `pause`, `resume`, `finish`, `shell.LabWindow.closeEvent` | `test_stp*` | Done on the simulators |
| FLT-1 to FLT-6 | `sequencer.Scan` fault paths, `gui.ZscanPage._banner` | `test_flt*` | Done on the simulators |
| LIV-1, LIV-2, LIV-5, LIV-6 | `reduce.curves`, `gui.CurvePlot`, `gui.ZscanPage._refresh`, `_fill_table` | `test_liv*`, `test_reduce.py` | Done on the simulators |
| LIV-3 | `gui.CurvePlot.draw` | `test_liv2_*` | Partly: planned ticks, the current point's line and the amber outline of clipped points are drawn; skipped points are left out rather than crossed |
| LIV-7 | `plot.main` | `test_anl1_measure_gate_and_norm_recompute_*` | Partly: recomputing with another measure, gate or normalisation is done by `zscan-plot`, not in the window |
| DAT-1 to DAT-8 | `writer.ScanWriter`, `writer.check_root`, `writer.curve_text` | `tests/test_writer.py::test_dat*` | Done on the simulators. An index row is written when its point ends, so `kept` is always right; the trace files themselves are written at once |
| ANL-1 | `plot.main` | `tests/test_plot.py` | Done |
| KEY-1 | `gui.ZscanPage._shortcuts`, `shell.LabWindow` | `test_key1_*`, `test_stp1_esc_*`, `test_nav7_*` | Done |
| 6.1 layout A, 6.5 help | `gui.ZscanPage`, `gui.HELP`, `gui.InfoButton` | `test_6_1_*`, `test_6_5_*` (the help texts are compared with the table in 6.5), `test_pln4_no_time_is_shown_*` | Done. The header's More (⋯) menu is not built |
| NAV-1 to NAV-4, NAV-9 | `shell.LabWindow`, `shell.NavBar` | `tests/test_shell.py::test_nav1_*` to `test_nav4_*` (both existing windows on the simulators) | Done on the simulators. NAV-2: starting collapsed below 1280 px is not built |
| NAV-5 | `shell.LabWindow._free_for_zscan`, `ask` | `test_nav5_*` | Done on the simulators |
| NAV-6, NAV-7 | `shell.LockPage` | `test_nav6_*`, `test_nav7_*` | Done on the simulators |
| NAV-8 | Qt (shortcuts of hidden widgets don't fire) | none yet | Not tested |
| NAV-10 | `shell.LabWindow.closeEvent`, `gui.ZscanPage.shutdown` | `test_nav10_*`, `test_stp5_*` | Done on the simulators |
| NAV-11 | `shell.LabWindow._sync_top` | `test_nav11_*` | Done on the simulators |
| NAV-12 | `shell.app_icon`, `shell.set_taskbar_identity` | `test_nav12_*`; Windows asked directly (`WM_GETICON`, the process's AppUserModelID) on 2026-11-22 | Done |
| NFR-1 | `worker.ZscanWorker` (one `QThread` owns both devices) | Stop measured at 16 ms on the simulators in real time | Done on the simulators |
| NFR-4 | `sim.Bench`, `sim.SimClock` | the whole suite | Simulators done; `tests/hw/` not written |
| NFR-6 | no file changed in `STAGEPROG/python` or `SCOPEPROG/python` | their own `uv run pytest`: 138 and 135 tests pass | Done |
