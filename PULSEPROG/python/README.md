# zeescan-pulsegen

Python driver for the 2-channel Arduino pulse generator in `../firmware/pulsegen`
(see `../README.md` for wiring, limits and the serial command set).

## Setup

```
uv sync
```

## Command line

```
uv run pulsegen COM5                       # print both channels
uv run pulsegen COM5 "CH1:FREQ 1000" "CH1:WID 100" "CH1:OUT ON" RUN
```

Commands are sent in order, each reply is printed, then both channels are shown.

## From a script

```python
from zeescan_pulsegen import PulseGen

with PulseGen("COM5") as gen:
    gen.configure(1, freq_hz=1000, width_us=100, output=True)
    gen.configure(2, period_us=1000, width_us=50, delay_us=200,
                  polarity="POS", burst=0, output=True)
    gen.run()                         # common t0: CH2 fires 200 us after CH1
    print(gen.status(1))

    for f in (100, 200, 500, 1000):  # change live, no restart
        gen.configure(1, freq_hz=f)
```

- All times are in µs and are rounded to 0.5 µs.
- Values are checked before anything is sent. An out-of-range value raises
  `LimitError` and leaves the generator unchanged.
- `configure()` sends period and width in whichever order keeps every step
  valid, so any valid pair can be set from any previous state.
- The outputs keep running after the script closes the port.

| Method | |
|---|---|
| `configure(ch, period_us=, freq_hz=, width_us=, delay_us=, polarity=, burst=, output=)` | change any settings; returns a `ChannelState` |
| `status(ch)` | `ChannelState`: output, running, period_us, width_us, delay_us, polarity, burst, freq_hz, duty |
| `output(ch, on)` | enable and start, or stop |
| `run()` / `stop()` | restart all enabled channels together / stop both |
| `query(cmd)` / `command(cmd)` | raw firmware command |

## Tests

```
uv run pytest
```

The tests run against a simulated board (`tests/conftest.py`) that applies the
firmware's command rules. No hardware is needed.
