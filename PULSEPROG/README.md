# PULSEPROG: 2-channel Arduino pulse generator

An Arduino Uno / Nano (ATmega328P, 16 MHz) as a two-output pulse generator,
controlled over USB serial from a terminal or from Python.

| Folder | Content |
|---|---|
| `firmware/pulsegen/pulsegen.ino` | The sketch (full command list in its header) |
| `python/` | `zeescan-pulsegen`: Python driver and `pulsegen` command-line tool |

## What it does

- **CH1 = pin 9, CH2 = pin 10**, 5 V TTL, both idle LOW at power-up.
- Each channel has its own period/frequency, width, delay, polarity and burst count.
  The two channels are fully independent, and `RUN` starts both from one common
  time zero, so the delay sets the CH1-to-CH2 timing.
- Edges are made by the Timer1 hardware (output compare set/clear), not by
  software. That makes them crystal-accurate with no jitter, and serial commands
  never disturb them. Period, frequency and width can be changed while the
  output runs; the new value applies from the next edge.

| | |
|---|---|
| Resolution | 0.5 µs |
| High time, low time | ≥ 30 µs each |
| Period | 60 µs (16.7 kHz) to 1000 s |
| Delay | 0, or 30 µs to 1000 s |
| Burst | 1 to 10⁹ pulses, or 0 = continuous |

The 30 µs minimum comes from interrupt latency: after each edge the compare
interrupt has to program the next one in time. Faster or shorter pulses need a
different board (Teensy 4, ESP32, STM32) or a dedicated generator.

## Wiring

- Ground the target to the Arduino GND.
- A pin can source about 20 mA. To drive a 50 Ω input, put a buffer in between
  (for example a 74AC/74HC gate, or a line driver).
- During reset and the ~1 s bootloader the pins float. If the target must never
  see a spurious edge (a laser trigger, say), add a 10 kΩ pull-down on each output.

## Flash the firmware

Open `firmware/pulsegen/pulsegen.ino` in the Arduino IDE, choose **Arduino Uno**
(or Nano), and upload. Tested here: it compiles with IDE 1.8.16, using 8.2 kB
of flash and 410 B of RAM.

## Commands (serial, 115200 baud, end each line with newline)

```
*IDN?               -> PULSEGEN,ATMEGA328P,2,1.0
CH1:FREQ 1000       1 kHz (or CH1:PER 1000 for a period in us)
CH1:WID 100         100 us pulse
CH2:PER 1000
CH2:WID 50
CH2:DEL 200         CH2 fires 200 us after CH1
CH2:POL NEG         CH2 idles high and pulses low
CH2:BURST 10        10 pulses per RUN, then idle
CH1:OUT ON          enable (and start) CH1
CH2:OUT ON
RUN                 restart both from one t0, re-arm bursts
CH1?                -> CH1 OUT=1 RUN=1 PER=1000.0 WID=100.0 DEL=0.0 POL=POS BURST=0
STOP                both idle; OUT settings kept for the next RUN
```

Each command gets exactly one reply line: `OK`, `ERR <reason>`, or the answer.
The Arduino IDE Serial Monitor (set to "Newline", 115200) works as a terminal.

## Python

See [python/README.md](python/README.md).

```
cd python
uv sync
uv run pulsegen COM5 "CH1:FREQ 1000" "CH1:WID 100" "CH1:OUT ON" RUN
```

**Auto-reset:** opening the serial port can reset an Uno. That stops the outputs
and clears the settings. The driver opens the port with DTR off, which prevents
the reset on most Windows setups. If the board still resets on connect
(`gen.reset_on_connect` is True, and a warning is logged), put a 10 µF capacitor
between RESET and GND. Remove it again to upload new firmware.
