"""Test fixtures: a simulated MicroLYNX controller (spec NFR-4).

The fake speaks the protocol verified on the real controller (spec section 3):
it echoes the command line, then prints any output, then '>' (accepted) or
'?' (rejected). Every command it receives is recorded in `sent`, so tests can
assert that a refused request never reached the port.
"""

import re
import time

import pytest

from zeescan_stage import driver

_WRITES = re.compile(r"\s*(MOVR|MOVA|VM|VI|POS|MUNIT|ACCL|DECL)\b", re.I)


class FakeMicroLynx:
    def __init__(self, pos=140.0, vm=10.0, vi=0.031, moving=False, responding=True):
        self.vars = {"POS": pos, "VM": vm, "VI": vi, "ACCL": 30.758, "DECL": 30.758,
                     "MUNIT": 32512.066}
        self.moving = moving
        self.responding = responding
        self.mvg_true_polls = 0          # report MVG TRUE this many more times
        self.sent: list[str] = []
        self.out = bytearray()
        self.is_open = True

    # --- the subset of serial.Serial the driver uses ---
    def reset_input_buffer(self):
        self.out.clear()

    def close(self):
        self.is_open = False

    def read(self, n=1):
        chunk = bytes(self.out[:n])
        del self.out[:n]
        if not chunk:
            time.sleep(0.002)
        return chunk

    def write(self, data: bytes):
        line = data.decode("ascii")
        assert line.endswith("\r"), "commands must end with CR"
        cmd = line[:-1]
        self.sent.append(cmd)
        if self.responding:
            ok, output = self._execute(cmd.strip())
            echo = cmd.encode() + b"\r\n"
            if not ok:
                self.out += echo + b"?"
            elif output is None:
                self.out += echo + b">"
            else:
                self.out += echo + output.encode() + b"\r\n\r\n>"
        return len(data)

    # --- controller behaviour ---
    def _execute(self, cmd: str):
        u = cmd.upper()
        if u == "":
            return True, None
        m = re.fullmatch(r"PRINT\s+(\w+)", u)
        if m:
            name = m.group(1)
            if name == "MVG":
                if self.moving or self.mvg_true_polls:
                    self.mvg_true_polls = max(0, self.mvg_true_polls - 1)
                    return True, "TRUE"
                return True, "FALSE"
            if name == "VER":
                return True, "VER       = 1.552"
            if name in self.vars:
                return True, f"{self.vars[name]:.3f}"
            return False, None
        m = re.fullmatch(r"(MOVR|MOVA)\s+([-+]?[\d.]+)", u)
        if m:
            v = float(m.group(2))
            self.vars["POS"] = round(self.vars["POS"] + v if m.group(1) == "MOVR" else v, 4)
            return True, None
        m = re.fullmatch(r"(VM|VI|POS|MUNIT)\s*=\s*(.+)", u)
        if m:
            name, expr = m.groups()
            try:
                self.vars[name] = float(expr)
            except ValueError:
                pass  # expressions such as 51200/0.062 are accepted as-is
            return True, None
        if re.fullmatch(r"SSTP\s+[01]", u):
            self.moving = False
            return True, None
        return False, None

    @property
    def writes(self) -> list[str]:
        """Commands that change the controller (moves, speeds, zero, units)."""
        return [c for c in self.sent if _WRITES.match(c)]


@pytest.fixture
def make_stage(monkeypatch):
    """make_stage(pos=..., vm=..., vi=..., moving=..., limits=...) -> (Stage, FakeMicroLynx).

    The commands sent while connecting are cleared, so `fake.sent` holds only
    what the test itself caused.
    """
    def _make(limits=None, timeout=0.3, **controller):
        fake = FakeMicroLynx(**controller)
        monkeypatch.setattr(driver.serial, "Serial", lambda *a, **k: fake)
        kwargs = {"timeout": timeout}
        if limits is not None:
            kwargs["limits"] = limits
        stage = driver.Stage("COM1", **kwargs)
        fake.sent.clear()
        return stage, fake

    return _make
