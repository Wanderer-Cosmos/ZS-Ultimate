/*
  pulsegen.ino - 2-channel pulse generator for Arduino Uno / Nano (ATmega328P, 16 MHz)

  Outputs (5 V TTL, idle LOW at power-up):
      CH1 = pin 9  (OC1A)
      CH2 = pin 10 (OC1B)

  Every edge is made by the Timer1 output-compare hardware (set/clear on match),
  so edges are crystal-timed: serial traffic and the rest of loop() cannot move
  them. The compare interrupt only schedules the *next* edge, which is why the
  shortest high/low time is limited by interrupt latency (MIN_US), not by the
  0.5 us resolution.

      resolution          0.5 us
      high / low time     MIN_US (30 us) .. period - MIN_US
      period              2 * MIN_US .. 1000 s   (max ~16 kHz at 50 % duty)
      delay               0, or MIN_US .. 1000 s
      burst               0 (continuous) or 1 .. 1e9 pulses

  Serial: 115200 8N1. A command is one line ending in \n (\r is ignored),
  case-insensitive. Each command gets exactly one reply line:
  OK, ERR <reason>, or the answer of a query.

      *IDN?             PULSEGEN,ATMEGA328P,2,<version>
      CHn:PER <us>      period in us, e.g. 1000 or 12.5          (live)
      CHn:FREQ <Hz>     set the period as a frequency, e.g. 1000   (live)
      CHn:WID <us>      active (pulse) time in us                  (live)
      CHn:DEL <us>      delay from start to the first active edge  (next start)
      CHn:POL POS|NEG   POS: idle LOW, pulse HIGH. NEG: inverted   (restarts CHn)
      CHn:BURST <N>     N pulses per start, then idle; 0 = endless (next start)
      CHn:OUT ON|OFF    enable and start / stop and disable CHn
      CHn?              CHn OUT=1 RUN=1 PER=1000.0 WID=100.0 DEL=0.0 POL=POS BURST=0
      RUN               restart every enabled channel from one common t0
                        (so DEL sets the CH1-CH2 timing), re-arming bursts
      STOP              stop all channels (OUT settings are kept for RUN)

  "live" settings take effect at the next edge, without stopping the output.
  Long names (PERIOD, FREQUENCY, WIDTH, DELAY, POLARITY, OUTPUT) also work.

  Do not use analogWrite/digitalWrite on pins 9 and 10, or the Servo library:
  they reconfigure Timer1.
*/

#include <util/atomic.h>
#include <ctype.h>
#include <stdlib.h>
#include <string.h>

#define FW_VERSION "1.0"
#define MIN_US 30            // must stay above the worst-case compare-ISR latency
#define STR_(x) #x
#define STR(x) STR_(x)

// Timer1 runs at 16 MHz / 8 = 2 ticks per microsecond.
const uint32_t MIN_TICKS   = 2UL * MIN_US;
const uint32_t MAX_TICKS   = 2000000000UL;  // 1000 s
const uint32_t MAX_BURST   = 1000000000UL;
const uint16_t LEAD_TICKS  = 200;           // start -> t0: 100 us, time to set both channels up
const uint16_t CHUNK_TICKS = 0x8000;        // step for intervals longer than 65535 ticks

struct Channel {
  // settings, written by loop() with interrupts off
  uint32_t hi;        // active time, ticks
  uint32_t lo;        // idle time, ticks (period = hi + lo)
  uint32_t delay;     // t0 -> first active edge, ticks (0 or >= MIN_TICKS)
  uint32_t burst;     // pulses per start, 0 = endless
  bool inv;           // true: active level is LOW
  bool enabled;       // OUT ON
  // run state, owned by the compare ISR while running
  bool running;
  bool lvl;           // logical level on the pin now (true = active)
  uint32_t rem;       // ticks from the pending match to the next edge; 0 = the pending match IS the edge
  uint32_t left;      // pulses still to emit in this burst (0 = endless)
  uint16_t next;      // TCNT1 value of the pending match
};

Channel ch[2];

// ---------------------------------------------------------------- Timer1 helpers
// All of these touch shared timer registers: call them with interrupts off.

static inline uint8_t ieBit(uint8_t i)   { return i == 0 ? _BV(OCIE1A) : _BV(OCIE1B); }
static inline uint8_t flagBit(uint8_t i) { return i == 0 ? _BV(OCF1A) : _BV(OCF1B); }

static inline void setCompare(uint8_t i, uint16_t t) {
  if (i == 0) OCR1A = t; else OCR1B = t;
}

// What the pin does at its next compare match: go HIGH (set) or LOW (clear).
static inline __attribute__((always_inline)) void setAction(uint8_t i, bool high) {
  const uint8_t setBits = (i == 0) ? _BV(COM1A1) | _BV(COM1A0) : _BV(COM1B1) | _BV(COM1B0);
  const uint8_t clrBits = (i == 0) ? _BV(COM1A1) : _BV(COM1B1);
  TCCR1A = (TCCR1A & ~setBits) | (high ? setBits : clrBits);
}

// Drive the pin to a logical level right now (a forced compare match, no interrupt).
static void drive(uint8_t i, bool logical) {
  setAction(i, logical != ch[i].inv);
  TCCR1C = (i == 0) ? _BV(FOC1A) : _BV(FOC1B);
}

// Runs right after channel i's compare match: work out what that match was and
// program the next one. Intervals over 65535 ticks are split into CHUNK_TICKS
// steps whose action re-asserts the current level, so the pin does not change.
// Always inlined so each ISR is compiled for a constant channel (direct
// addresses, few registers saved): ISR latency is what sets MIN_US.
static inline __attribute__((always_inline)) void service(uint8_t i) {
  Channel &c = ch[i];
  uint32_t rem = c.rem;
  bool lvl = c.lvl;
  if (rem == 0) {                           // the match that just fired was an edge
    lvl = !lvl;
    c.lvl = lvl;
    if (lvl) {
      rem = c.hi;
    } else if (c.left != 0 && --c.left == 0) {
      TIMSK1 &= ~ieBit(i);                  // burst done; the action stays "go idle"
      c.running = false;
      return;
    } else {
      rem = c.lo;
    }
  }
  uint16_t step;
  bool target;
  if (rem > 0xFFFF) {
    step = CHUNK_TICKS;
    rem -= CHUNK_TICKS;
    target = lvl;                           // hold
  } else {
    step = (uint16_t)rem;
    rem = 0;
    target = !lvl;                          // edge
  }
  c.rem = rem;
  c.next += step;
  setCompare(i, c.next);
  setAction(i, target != c.inv);
}

ISR(TIMER1_COMPA_vect) { service(0); }
ISR(TIMER1_COMPB_vect) { service(1); }

static void stopChannel(uint8_t i) {
  TIMSK1 &= ~ieBit(i);
  ch[i].running = false;
  ch[i].lvl = false;
  drive(i, false);                          // later matches keep re-asserting idle
}

// Start channel i so that t0 (a TCNT1 value at least a few us ahead) is its
// time zero: the first active edge comes at t0 + delay.
static void startChannel(uint8_t i, uint16_t t0) {
  Channel &c = ch[i];
  TIMSK1 &= ~ieBit(i);
  drive(i, false);
  c.lvl = false;
  c.left = c.burst;
  c.next = t0;
  c.rem = c.delay;                          // 0: the match at t0 is the first edge
  setCompare(i, t0);
  setAction(i, (c.rem == 0) != c.inv);      // edge to active, or hold idle
  TIFR1 = flagBit(i);                       // drop any stale match flag
  TIMSK1 |= ieBit(i);
  c.running = true;
}

static void runAll() {
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    uint16_t t0 = TCNT1 + LEAD_TICKS;
    for (uint8_t i = 0; i < 2; i++) {
      if (ch[i].enabled) startChannel(i, t0);
      else stopChannel(i);
    }
  }
}

// ---------------------------------------------------------------- parsing

// "<digits>[.<digits>]" microseconds -> ticks, rounded to the nearest 0.5 us.
// Values above 1e9 us saturate so the caller's range check rejects them.
static bool parseUs(const char *s, uint32_t &ticks) {
  uint32_t whole = 0;
  bool digits = false;
  for (; isdigit((unsigned char)*s); s++) {
    digits = true;
    whole = (whole <= 100000000UL) ? whole * 10 + (*s - '0') : 1000000001UL;
  }
  uint8_t hundredths = 0;
  if (*s == '.') {
    s++;
    for (uint8_t n = 0; isdigit((unsigned char)*s); s++, n++) {
      digits = true;
      if (n == 0) hundredths = (*s - '0') * 10;
      else if (n == 1) hundredths += *s - '0';
    }
  }
  if (!digits || *s != '\0') return false;
  if (whole > 1000000000UL) whole = 1000000001UL;
  ticks = whole * 2 + (hundredths >= 75 ? 2 : hundredths >= 25 ? 1 : 0);
  return true;
}

static bool parseHz(const char *s, uint32_t &ticks) {
  char *end;
  double f = strtod(s, &end);
  if (end == s || *end != '\0' || !(f > 0)) return false;
  double t = 2000000.0 / f + 0.5;
  ticks = (t >= 4.0e9) ? 0xFFFFFFFFUL : (uint32_t)t;
  return true;
}

static bool parseCount(const char *s, uint32_t &n) {
  if (!isdigit((unsigned char)*s)) return false;
  char *end;
  unsigned long v = strtoul(s, &end, 10);
  if (*end != '\0' || v > MAX_BURST) return false;
  n = v;
  return true;
}

static bool named(const char *p, const char *shortName, const char *longName) {
  return !strcmp(p, shortName) || !strcmp(p, longName);
}

// ---------------------------------------------------------------- replies

static void ok() { Serial.println(F("OK")); }

static void err(const __FlashStringHelper *msg) {
  Serial.print(F("ERR "));
  Serial.println(msg);
}

static void printUs(uint32_t ticks) {
  Serial.print(ticks >> 1);
  Serial.print((ticks & 1) ? F(".5") : F(".0"));
}

static void report(uint8_t i) {
  Channel s;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { s = ch[i]; }
  Serial.print(F("CH"));      Serial.print(i + 1);
  Serial.print(F(" OUT="));   Serial.print(s.enabled ? 1 : 0);
  Serial.print(F(" RUN="));   Serial.print(s.running ? 1 : 0);
  Serial.print(F(" PER="));   printUs(s.hi + s.lo);
  Serial.print(F(" WID="));   printUs(s.hi);
  Serial.print(F(" DEL="));   printUs(s.delay);
  Serial.print(F(" POL="));   Serial.print(s.inv ? F("NEG") : F("POS"));
  Serial.print(F(" BURST=")); Serial.println(s.burst);
}

// ---------------------------------------------------------------- commands

static void channelCommand(uint8_t i, char *p) {
  if (!strcmp(p, "?")) { report(i); return; }
  if (*p != ':') { err(F("use CHn:<setting> <value> or CHn?")); return; }
  p++;
  char *arg = strchr(p, ' ');
  if (!arg) { err(F("missing value")); return; }
  *arg++ = '\0';
  while (*arg == ' ') arg++;

  Channel &c = ch[i];
  uint32_t t;

  if (named(p, "PER", "PERIOD") || named(p, "FREQ", "FREQUENCY")) {
    bool good = (p[0] == 'P') ? parseUs(arg, t) : parseHz(arg, t);
    if (!good) { err(F("bad number")); return; }
    if (t < c.hi + MIN_TICKS || t > MAX_TICKS) {
      err(F("period must be >= width + " STR(MIN_US) " us and <= 1000 s"));
      return;
    }
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { c.lo = t - c.hi; }
    ok();
  } else if (named(p, "WID", "WIDTH")) {
    if (!parseUs(arg, t)) { err(F("bad number")); return; }
    uint32_t period = c.hi + c.lo;
    if (t < MIN_TICKS || t + MIN_TICKS > period) {
      err(F("width must be >= " STR(MIN_US) " us and <= period - " STR(MIN_US) " us"));
      return;
    }
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { c.hi = t; c.lo = period - t; }
    ok();
  } else if (named(p, "DEL", "DELAY")) {
    if (!parseUs(arg, t)) { err(F("bad number")); return; }
    if ((t != 0 && t < MIN_TICKS) || t > MAX_TICKS) {
      err(F("delay must be 0 or " STR(MIN_US) " us .. 1000 s"));
      return;
    }
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { c.delay = t; }
    ok();
  } else if (named(p, "BURST", "BURST")) {
    if (!parseCount(arg, t)) { err(F("burst must be a whole number 0 .. 1000000000")); return; }
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { c.burst = t; }
    ok();
  } else if (named(p, "POL", "POLARITY")) {
    bool neg;
    if (!strcmp(arg, "POS")) neg = false;
    else if (!strcmp(arg, "NEG")) neg = true;
    else { err(F("use POS or NEG")); return; }
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
      c.inv = neg;
      if (c.running) startChannel(i, TCNT1 + LEAD_TICKS);
      else drive(i, false);
    }
    ok();
  } else if (named(p, "OUT", "OUTPUT")) {
    bool on;
    if (!strcmp(arg, "ON") || !strcmp(arg, "1")) on = true;
    else if (!strcmp(arg, "OFF") || !strcmp(arg, "0")) on = false;
    else { err(F("use ON or OFF")); return; }
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
      c.enabled = on;
      if (!on) stopChannel(i);
      else if (!c.running) startChannel(i, TCNT1 + LEAD_TICKS);
    }
    ok();
  } else {
    err(F("unknown setting, use PER FREQ WID DEL POL BURST OUT"));
  }
}

static void handle(char *s) {
  while (*s == ' ') s++;
  char *e = s + strlen(s);
  while (e > s && e[-1] == ' ') *--e = '\0';
  if (*s == '\0') return;                   // blank line: no reply

  if (!strcmp(s, "*IDN?")) {
    Serial.println(F("PULSEGEN,ATMEGA328P,2," FW_VERSION));
  } else if (!strcmp(s, "RUN")) {
    runAll();
    ok();
  } else if (!strcmp(s, "STOP")) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { stopChannel(0); stopChannel(1); }
    ok();
  } else if (s[0] == 'C' && s[1] == 'H' && (s[2] == '1' || s[2] == '2')) {
    channelCommand(s[2] - '1', s + 3);
  } else {
    err(F("unknown command"));
  }
}

// ---------------------------------------------------------------- setup / loop

void setup() {
  for (uint8_t i = 0; i < 2; i++) {         // defaults: 1 kHz, 100 us pulses, off
    ch[i].hi = 200;
    ch[i].lo = 1800;
    ch[i].delay = 0;
    ch[i].burst = 0;
    ch[i].inv = false;
    ch[i].enabled = false;
    ch[i].running = false;
  }
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    TIMSK1 = 0;
    TCCR1B = 0;                             // timer stopped while configuring
    TCCR1A = 0;                             // normal mode (the core set it up for PWM)
    TCNT1 = 0;
    PORTB &= ~(_BV(PB1) | _BV(PB2));
    DDRB |= _BV(PB1) | _BV(PB2);            // pins 9 and 10 as outputs
    drive(0, false);                        // compare units own the pins, idle LOW
    drive(1, false);
    TIFR1 = _BV(OCF1A) | _BV(OCF1B) | _BV(TOV1);
    TCCR1B = _BV(CS11);                     // clk/8 -> 0.5 us ticks
  }
  Serial.begin(115200);
}

void loop() {
  static char line[48];
  static uint8_t len = 0;
  static bool tooLong = false;

  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      line[len] = '\0';
      if (tooLong) err(F("line too long"));
      else handle(line);
      len = 0;
      tooLong = false;
    } else if (len < sizeof(line) - 1) {
      line[len++] = (char)toupper((unsigned char)c);
    } else {
      tooLong = true;
    }
  }
}
