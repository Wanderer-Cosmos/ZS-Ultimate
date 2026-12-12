# Spec 001: Stage positioner

| | |
|---|---|
| Status | Draft for lab review |
| Owner | DPHY-NLO Lab |
| Last updated | 2026-11-19 |
| Replaces | `STAGEPROG/Stage Positioner.vi.vi` and the VIs in `STAGEPROG/stage/` |
| Design | [Z-scan stage positioner canvas](https://claude.ai/artifact/JQkd3rz7yfj6fD8MjV7cYK) (5 states) |
| Code | `src/zeescan_stage/driver.py` (controller), `viewmodel.py` (form logic, no Qt), `worker.py` (serial thread), `gui.py` (PySide6 window) |
| Tests | `tests/`; every test name starts with the requirement ID it checks |

## How this spec is used

This project is spec-driven. A change starts here, not in the code:

1. Change or add the requirement and its acceptance criteria in this file.
2. Add or change the test named after the requirement ID (`test_lim1_…`).
3. Change the code until `uv run pytest` passes.
4. Update the traceability table (section 10).

Where the code and this spec disagree, the spec is right and the code is a bug. Section 4 (allowed ranges) is the single source of truth for every limit; the constants in `driver.Limits` must match it.

## 1. Purpose

Move the Z-scan sample stage between the detector and the lens to a known position, quickly and without ever driving it outside its travel, so the operator can concentrate on the optics.

Goals:

- No move or speed outside the allowed ranges is ever sent to the controller. A refused request warns the operator and the program keeps running.
- The operator can always see where the stage is and whether it is moving, and can always stop it.
- Runs on the lab PC with no LabVIEW licence.

Non-goals (section 8 lists more): running a Z-scan acquisition, homing on limit switches, changing controller configuration.

## 2. Users and context

Lab operators (students and researchers) at the optical bench during Z-scan measurements. They often work in dim light, may have gloves on, and look at the screen in short glances while aligning optics. They know the experiment, not the controller's command language. One operator, one stage, one serial port at a time.

## 3. System facts (verified on hardware, 2026-11-19)

| Item | Value |
|---|---|
| Controller | IMS MicroLYNX-class stepper indexer, firmware 1.552 (`PRINT VER`) |
| Link | COM1, RS-232, 9600 baud, 8 data bits, no parity, 1 stop bit, no flow control |
| Line ending | Commands end with CR |
| Reply format | The controller echoes the command line, then any output lines, then `>` if accepted or `?` if rejected |
| Units | `MUNIT = 51200/0.062/2.54/10` = 32512.066 steps per mm, so all positions are in mm |
| Travel | 150 mm. `+` is towards the lens, `−` towards the detector |
| Velocities | `VM` (max) 10 mm/s, `VI` (start) 0.031 mm/s, `ACCL` = `DECL` = 30.758 |
| Moving flag | `PRINT MVG` returns `TRUE` or `FALSE` |
| Stop | `SSTP 0` (accepted while idle; not yet tested during a move, see Q-4) |
| Position | `PRINT POS` is a motor step count converted to mm (open loop, no encoder) |
| Max velocity | 23.62 mm/s (from the LabVIEW front panel) |

## 4. Allowed ranges (single source of truth)

| ID | Quantity | Allowed | Notes |
|---|---|---|---|
| R-1 | Move target (absolute position, or current position + relative distance) | `travel_min ≤ target ≤ travel_max`, default 0.000 to 150.000 mm | Both limits shift when zero is set (ZER-2) |
| R-2 | Relative distance | Not 0 after rounding to 0.0001 mm; the target must meet R-1 | |
| R-3 | Max velocity `VM` | 0.50 to 23.62 mm/s | Default and normal value 10.00 mm/s |
| R-4 | Start velocity `VI` | Above 0 and below `VM` | Not changed by the UI; checked whenever `VM` changes |
| R-5 | Number format | Finite decimal numbers only. No NaN, infinity, booleans, text or expressions such as `1+200` | |
| R-6 | Resolution | Distances and positions are rounded to 0.0001 mm before they're checked and sent | Commands carry 4 decimals |
| R-7 | Raw commands | Only `PRINT <one variable>` queries, `SSTP 0` or `SSTP 1`, and `MOVR`, `MOVA`, `VM=`, `VI=` whose values pass R-1 to R-5. One command per line: no `:`, `;`, CR or LF inside a command | Everything else is refused |

## 5. Functional requirements

Each requirement has acceptance criteria written as Given / When / Then. Unless stated otherwise the starting state is: connected, position 140.000 mm, limits 0 to 150 mm, max velocity 10 mm/s, stage idle.

### 5.1 Range protection (LIM), highest priority

**LIM-1 Out-of-range targets are never sent.** A move whose target breaks R-1 is refused before anything is written to the serial port.
- Given position 140.000, when a relative move of +25 is requested, then no `MOVR` is sent, warning W-1 is shown, and the position stays 140.000.
- Given any position, when an absolute move to 150.0001 or to −0.5 is requested, then no `MOVA` is sent and warning W-2 is shown.
- Given position 140.000, when a relative move of +10 or an absolute move to 150 is requested, then it is sent (the limit itself is allowed).

**LIM-2 Speed outside range is never sent.** A max velocity outside R-3, or a start velocity that breaks R-4, is refused before anything is written.
- When max velocity 30 or 0.4 is requested, then no `VM=` is sent and W-3 is shown.
- Given `VI` is 0.031, when max velocity 0.02 is requested, then it is refused (R-3 first; R-4 also fails).
- When start velocity 10 is requested with max velocity 10, then no `VI=` is sent and W-4 is shown.

**LIM-3 Only real numbers are accepted.** NaN, infinity, booleans, text and expressions are refused with W-5 and nothing is sent.

**LIM-4 Zero-length moves are refused.** A relative distance that rounds to 0 at 0.0001 mm (for example 0.00004) is refused with W-6.

**LIM-5 Raw commands are allow-listed.** `Stage.command()` sends only what R-7 allows. `MOVR`, `MOVA`, `VM=` and `VI=` given there pass the same checks as LIM-1 to LIM-4.
- When `command("MUNIT=1")`, `command("POS=5")`, `command("MOVR 1+200")` or `command("PRINT POS : MOVR 500")` is called, then nothing is sent and W-8 is shown.
- When `command("MOVR 20")` is called at 140.000, then nothing is sent and W-1 is shown.
- When `command("PRINT POS")` or `command("MOVR -1")` is called, then it is sent.

**LIM-6 No new move while the stage is moving.** If `MVG` is `TRUE`, a move request is refused with W-7 and nothing is sent. Stop is never refused.

**LIM-7 Refusals warn, they don't crash.** Every refusal raises `LimitError` (range or format) or `StageBusyError` (moving); both are `StageError`. The message is the matching copy from section 6.4. The refusal is logged at WARNING on the `zeescan_stage` logger and added to the activity log as "Not sent". The program keeps running and the stage state is unchanged.

**LIM-8 The UI checks as the operator types.** The distance, target and speed fields show the warning inline as soon as the value is out of range or not a number. Pressing Move with an invalid value shows the warning and sends nothing.

**LIM-9 Stage already outside the limits.** If the controller reports a position outside the limits when the program connects (for example after a power cycle or a manual move), warning W-9 is shown and logged. Only moves that end inside the limits are allowed; moves back towards the range work normally.
- Given the stage reports 160.000, when a relative move of −20 is requested, then it is sent. When +1 is requested, it is refused with W-1.

**LIM-10 Moves that don't finish are stopped.** If `MVG` stays `TRUE` longer than 1.5 × (distance ÷ max velocity) + 5 s, the program sends `SSTP 0` and reports an error.

### 5.2 Connection (CON)

- **CON-1** Opens the port at the settings in section 3. Port is chosen in the header (default COM1).
- **CON-2** A `?` reply raises `StageError` naming the rejected command. Output is read only up to the prompt.
- **CON-3** No prompt within 2 s raises `StageError`. The UI switches to the "Not responding" state: red header pill, a banner that says what to check (controller power, RS-232 IN cable) with Reconnect and Choose another port, the position shown as "Last known position" in grey, and move controls locked. Stop stays available.
- **CON-4** Disconnect and closing the window close the port.
- **CON-5** The header shows the controller model, firmware (`PRINT VER`) and travel.

### 5.3 Position (POS)

- **POS-1** While connected and idle or moving, the position is read with `PRINT POS` every 200 ms.
- **POS-2** The track shows the travel as a horizontal bar with the **lens end on the left and the detector end on the right** (changed 2026-11-20), so `+` (towards the lens) moves the carriage left. Tick labels at 7 evenly spaced positions across the limits, the lens-end value (`travel_max`) at the left, and the carriage as a marker. Saved positions are labelled pins on the track. During a move, the target is a dashed marker and the stretch still to travel is highlighted.
- **POS-3** The current position is small text (13 px) directly under the carriage, "Current position 140.000 mm", 3 decimals, following the carriage. When the carriage is in the right half of the track the text sits to its left, in the left half to its right, so it never leaves the track. When the controller isn't responding it reads "Last known position" in grey. There is no large position number.
- **POS-4** A status chip next to the panel title reads "Ready", "Moving to X mm" or "Position not updating".

### 5.4 Motion (MOV)

- **MOV-1** Move mode is two mutually exclusive options, shown as two radio cards side by side under "How to move · choose one": Relative ("Move by a distance from where the stage is now") and Absolute ("Go to an exact position, {travel_min} to {travel_max} mm"). The selected card has a blue outline and fill. Default is Relative. Switching converts the entered value so the target stays the same.
- **MOV-2** A relative move sends `MOVR d` with 4 decimals.
- **MOV-3** An absolute move sends `MOVA x` with 4 decimals.
- **MOV-4** Step buttons in screen order +10, +1, +0.1, −0.1, −1, −10, so the buttons on the left move the carriage left (towards the lens), matching the track. In Relative they set the distance; in Absolute they adjust the target, clamped to the limits.
- **MOV-5** The Move button says what will happen ("Move −1.000 mm", "Move to 75.000 mm"). Under the field: "Ends at X mm". No time estimates are shown anywhere on screen (changed 2026-11-20).
- **MOV-6** "Go to 0 mm" sends `MOVA 0`. It is not a limit-switch home.
- **MOV-7** A move is finished when `MVG` reads `FALSE`. While moving, the Move panel shows the target, a progress bar and the percentage done (no time left), and the move controls and mode cards are locked, with the note "Move controls are locked until the stage stops. Use Stop motion to take over."
- **MOV-8** After a move, "Return to X mm" moves back to the position before it.

### 5.5 Stop (STP)

- **STP-1** "Stop motion" is always visible, red, full width at the top of the right column, never disabled, with Esc as a shortcut. It sends `SSTP 0`.
- **STP-2** A stopped move is logged as "Stopped · X mm".

### 5.6 Speed (SPD)

- **SPD-1** Speed is one small field under Stop: label "Speed", a numeric input with "mm/s", and the help line "Allowed 0.50 to 23.62 mm/s · used for every move". Default 10.00. No slider, presets, start velocity or acceleration on the main screen, because speed is set once and left.
- **SPD-2** An out-of-range or non-numeric value turns the field red with W-3 or W-5 under it. Moves are refused until it is fixed ("Fix the speed before moving." followed by the warning).
- **SPD-3** The speed is sent as `VM=` before a move only when it differs from the controller's value. `VI` is not changed by the UI.

### 5.7 Saved positions (SAV)

- **SAV-1** A list of named positions (name, position, Go). Default examples: Scan start 50, Focus z₀ 75, Scan end 100 (to be replaced by the lab's values, Q-5).
- **SAV-2** "Save current" adds the current position, up to 6 entries.
- **SAV-3** Go is an absolute move and goes through LIM-1. When the stage is at a saved position, the row shows "Here" instead of Go.

### 5.8 Zero (ZER)

- **ZER-1** "Set current position as 0…" is only in the More (⋯) menu. It opens a confirmation dialog: title "Set the current position as 0 mm?", what changes (travel limits, saved positions, Go to 0), and the buttons Cancel and "Set as 0 mm".
- **ZER-2** On confirm, the program sends `POS=0` and shifts the travel limits and saved positions by −(old position), so they still point to the same physical places.
- **ZER-3** Cancel sends nothing and changes nothing.

### 5.9 Activity log (ACT)

- **ACT-1** The last 5 entries: time, command, and result ("Done · X mm", "Moving…", "Stopped · X mm", "No reply in 2 s", "Not sent · reason").

### 5.10 Keyboard (KEY)

- **KEY-1** ← jogs +0.1 mm (towards the lens, left on the track) and → jogs −0.1 mm (towards the detector); with Shift, 1 mm. Enter runs Move; Esc stops. Keyboard moves go through the same checks as buttons. The footer shows this legend.

### 5.11 Full travel (SWP)

Revised 2026-11-20: one move per preset (no two-leg sweep) and a confirmation before it starts. The controls follow the Material UI `List` / `ListItemButton` and `Dialog` patterns.

- **SWP-1** The Saved positions panel is called **Presets**. At its top, under "Full travel", is a list of two full-width rows in one bordered box: **Lens → Detector** first, then **Detector → Lens**. The whole row is clickable. Each row has an icon tile with an arrow running into a bar, pointing the way the carriage moves on the track (right for Lens → Detector, left for Detector → Lens); the direction in bold; a second line with the destination and distance, "To 0.000 mm · 140.000 mm towards the detector"; and a chevron at the right.
- **SWP-2** Each preset is **one** absolute move from wherever the stage is to that end: Lens → Detector goes to `travel_min` (the detector end), Detector → Lens to `travel_max` (the lens end). The ends are the current travel limits, so they follow a new zero. The move has every LIM check.
- **SWP-3** **Nothing moves until it's confirmed.** Clicking a row opens a dialog: title "Move to the detector end?"; body "The stage moves once, from 140.000 mm to 0.000 mm (140.000 mm towards the detector) at 10.00 mm/s."; the note "You can stop it at any time with Stop motion or Esc."; buttons **Cancel** (the default, also on Esc) and **Move to detector end**. If the speed field is invalid, the speed warning shows instead of the dialog.
- **SWP-4** A row is greyed out and can't be clicked when the stage is within 0.0005 mm of that end; its second line then reads "Already at the detector end". Both rows are greyed out while the stage moves or the controller isn't responding.
- **SWP-5** While the move runs, the Move panel shows "Lens → Detector · moving to 0.000 mm" with the progress bar and locked controls, as for any move. Stop motion stops it.
- **SWP-6** For scripts, `Stage.sweep("to_detector" | "to_lens")` makes the same single move and blocks until done. It sends nothing if the stage is already at that end.

## 6. User interface

### 6.1 Layout (desktop, 1280 px reference width)

1. **Header:** stage name, controller and firmware, connection pill, port select, Disconnect, More (⋯).
2. **Banner** (only when not responding, CON-3).
3. **Left column:** Stage position panel (title, status chip, track, position text). Below it, side by side: Move panel and Presets (full travel, then saved positions).
4. **Right column:** Stop motion, Speed (small), Activity.
5. **Footer:** keyboard legend, travel limits, poll rate.

Below about 900 px the columns stack; the Stop button stays first in the right column.

### 6.2 States (one design artboard each)

| State | Design artboard | Requirements |
|---|---|---|
| Ready | Ready (interactive) | POS-*, MOV-1 to MOV-6, SPD-1 |
| Moving | Moving | MOV-7, STP-1, LIM-6 |
| Out-of-range input | Out-of-range input | LIM-1, LIM-8 |
| Not responding | Controller not responding | CON-3 |
| Set zero | Set zero confirmation | ZER-1 to ZER-3 |
| Full-travel confirmation | Full-travel confirmation | SWP-3 |

### 6.3 Visual rules

- Fonts: Inter for text, JetBrains Mono for numbers.
- One accent colour, blue `#1D4ED8`, for actions and selection. Red `#C81E1E` / `#B42318` only for Stop and errors. Green `#067647` for Ready and Connected.
- Text contrast at least 4.5:1. Click targets at least 44 px.
- One primary (filled) button per panel.

### 6.4 Warning copy

The program shows these messages exactly; the driver raises them as the exception text. Numbers use 3 decimals for mm and 2 for mm/s. Messages use the plain ASCII minus `-`, because the lab PC's console (code page 1252) can't print `−` and a script printing a warning would crash (found 2026-11-19).

| ID | When | Message |
|---|---|---|
| W-1 | Relative move breaks R-1 | Move not sent: it would end at {target} mm, past the {detector\|lens} end. From {position} mm you can move {min_move} to {max_move} mm. |
| W-2 | Absolute move breaks R-1 | Move not sent: {target} mm is outside the travel limits. Enter a position from {travel_min} to {travel_max} mm. |
| W-3 | Max velocity breaks R-3 | Speed not set: {vm} mm/s is outside {vel_min} to {vel_max} mm/s. |
| W-4 | Start velocity breaks R-4 | Speed not set: start velocity {vi} mm/s must be above 0 and below the max velocity ({vm} mm/s). |
| W-5 | Value breaks R-5 | {Field} not accepted: {value} isn't a plain number. Use a number such as -1.5 or 12.25. |
| W-6 | Distance breaks R-2 | Move not sent: the distance is 0 mm. Enter a distance other than 0 (smallest step 0.0001 mm). |
| W-7 | Moving (LIM-6) | Move not sent: the stage is still moving. Wait for it to stop, or press Stop motion. |
| W-8 | Raw command breaks R-7 | Command not sent: {command} isn't allowed directly. Only PRINT queries, SSTP, and range-checked MOVR, MOVA, VM and VI can be sent; use the Stage methods for anything else. |
| W-9 | Outside limits on connect (LIM-9) | The stage reports {position} mm, outside the travel limits {travel_min} to {travel_max} mm. Only moves that end inside the limits are allowed. |

## 7. Non-functional requirements

- **NFR-1 Responsive:** serial I/O never runs on the UI thread. A worker thread owns the `Stage`, polls every 200 ms and reports position, moving state, refusals and errors to the window by signals; the window sends requests (move, stop, speed, zero, reconnect) the same way. Form checks (LIM-8) run in the window without I/O, against the last polled position.
- **NFR-2 Platform:** Windows 10, Python 3.12, installed and run with uv (`uv sync`, `uv run stage-positioner`).
- **NFR-3 Accessible:** real buttons, labels and radio inputs; everything reachable by keyboard; contrast and target sizes as in 6.3.
- **NFR-4 Testable without hardware:** every LIM requirement is covered by automated tests that run against a simulated controller.
- **NFR-5 Traceable:** commands sent, refusals and errors are logged on the `zeescan_stage` logger.

## 8. Out of scope

- Z-scan acquisition (oscilloscope or power meter readout, scan sequencing, data saving). That will be its own spec.
- Homing on limit switches, encoder feedback.
- Changing `MUNIT`, `ACCL`, `DECL`, I/O or stored controller programs.
- More than one stage or axis.

## 9. Open questions

| ID | Question | Affects |
|---|---|---|
| Q-1 | Where is 0 after the controller is power-cycled, and is 0 always the detector end? The limits assume 0 to 150 mm from the controller's zero. | LIM-1, LIM-9 |
| Q-2 | Is 0.50 mm/s a low enough minimum speed? It comes from the design. | R-3 |
| Q-3 | Are the stage's limit switches wired to the controller (`PRINT IO` shows inputs 13 to 18 high)? If so they should be read and shown. | Out of scope today |
| Q-4 | Does `SSTP 0` stop a move cleanly? Test on the bench with a short, slow move. | STP-1, LIM-10 |
| Q-5 | Which saved positions does the lab need, and should they be kept between sessions? | SAV-1 |
| Q-6 | Resolved 2026-11-19: the window is built in PySide6 (`pyside6-essentials`). Inter and JetBrains Mono are used if installed, else Segoe UI and Consolas. | Section 6 |

## 10. Traceability

| Requirement | Code | Tests | Status |
|---|---|---|---|
| R-1 to R-7 | `driver.Limits`, `driver.check_*` | `tests/test_limits.py` | Implemented |
| LIM-1 | `driver.check_target`, `Stage.move_rel`, `Stage.move_abs` | `test_lim1_*` | Implemented |
| LIM-2 | `driver.check_speed`, `Stage.set_speed` | `test_lim2_*` | Implemented |
| LIM-3 | `driver.as_number` | `test_lim3_*` | Implemented |
| LIM-4 | `Stage._prepare_move` | `test_lim4_*` | Implemented |
| LIM-5 | `Stage.command` | `test_lim5_*` | Implemented |
| LIM-6 | `Stage._prepare_move` | `test_lim6_*` | Implemented |
| LIM-7 | `driver._refuse`, `worker.StageWorker.move`, `MainWindow.on_refused` | `test_lim7_*`, `test_gui.py::test_lim8_*` | Implemented |
| LIM-8 | `viewmodel.check_move_text`, `MainWindow._refresh` | `test_viewmodel.py::test_lim8_*`, `test_gui.py::test_lim8_*` | Implemented |
| LIM-9 | `Stage.__init__` | `test_lim9_*` | Implemented |
| LIM-10 | `Stage.wait_for_stop` | `test_lim10_*` | Implemented |
| CON-2, CON-3 | `Stage._send`, `worker._fail`, `MainWindow.on_failed` | `test_con2_*`, `test_con3_*` (both files) | Implemented |
| CON-4, CON-5 | `MainWindow._teardown`, `on_connected` | `test_gui.py::test_con5_*` | Implemented |
| MOV-1 | `viewmodel.convert_for_mode`, `gui.ModeCard` | `test_mov1_*` (both files) | Implemented |
| MOV-2, MOV-3 | `Stage.move_rel`, `Stage.move_abs` | `test_mov2_*`, `test_mov3_*` | Implemented |
| MOV-4, MOV-5 | `viewmodel.apply_step`, `viewmodel.check_move_text` | `test_viewmodel.py::test_mov4_*`, `test_mov5_*` | Implemented |
| MOV-6, MOV-8 | `MainWindow.on_home`, `on_undo` | `test_gui.py::test_mov2_*` (Return button) | Implemented |
| MOV-7 | `viewmodel.progress`, `MainWindow._refresh` | `test_mov7_*`, `test_gui.py::test_stp1_*` | Implemented |
| POS-1 to POS-4 | `worker.poll`, `gui.TrackWidget`, `viewmodel.ticks`, `label_left_of_carriage` | `test_viewmodel.py::test_pos*`, `test_gui.py::test_con5_*` | Implemented |
| SPD-1 to SPD-3 | `viewmodel.check_speed_text`, `worker.move` | `test_spd*` (both files) | Implemented |
| SAV-1 to SAV-3 | `MainWindow._render_saved`, `_abs_move` | `test_gui.py::test_sav3_*` | Implemented; not kept between sessions (Q-5) |
| ZER-1 to ZER-3 | `MainWindow.ask_set_zero`, `on_zeroed`, `Stage.set_zero` | `test_zer2_*` (both files), `test_gui.py::test_zer3_*` | Implemented |
| STP-1, STP-2 | `Stage.stop`, `worker.stop`, Esc shortcut | `test_stp1_*` (both files) | Implemented; `SSTP 0` during a real move untested (Q-4) |
| ACT-1 | `MainWindow.add_log`, `on_export` | `test_gui.py::test_lim8_*` | Implemented |
| KEY-1 | `MainWindow._shortcuts`, `on_jog` | `test_gui.py::test_key1_*` | Implemented |
| POS-2 orientation | `viewmodel.screen_fraction`, `gui.TrackWidget` | `test_viewmodel.py::test_pos2_*` | Implemented |
| SWP-1 to SWP-5 | `viewmodel.sweep_plan`, `gui.TravelRow`, `MainWindow.on_sweep`, `ask_sweep` | `test_viewmodel.py::test_swp*`, `test_gui.py::test_swp*` | Implemented |
| SWP-6 | `Stage.sweep` | `test_limits.py::test_swp6_*` | Implemented |
| NFR-1 | `worker.StageWorker` in a `QThread` | all `test_gui.py` | Implemented |
