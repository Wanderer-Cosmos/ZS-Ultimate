"""Fixtures: the simulated bench of zeescan_scan.sim on a virtual clock (spec 003 NFR-4).

A whole scan runs in well under a second of real time. Nothing here opens a real port.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")       # the window tests never show on screen
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

import pytest  # noqa: E402

from zeescan_scan import plan as planmod
from zeescan_scan.sequencer import Scan, ScanSettings
from zeescan_scan.sim import Bench, SimClock
from zeescan_scope.driver import DL1700
from zeescan_stage import Stage


class Rig:
    """One simulated bench with the drivers open and a helper to run scans on it."""

    def __init__(self, tmp_path: Path, pos: float = 140.0, **scope):
        self.clock = SimClock()
        self.bench = Bench(self.clock, pos=pos, **scope).install()
        self.stage = Stage("COM1", timeout=0.3)
        self.stage.initialize()
        self.scope = DL1700("GPIB0::7::INSTR", timeout=0.5, rm=self.bench.rm)
        self.root = tmp_path / "scans"
        self.events: list[tuple[str, object]] = []
        self.free = 5e11
        self.bench.stage.sent.clear()
        self.bench.stage.log.clear()
        self.bench.scope.sent.clear()
        self.bench.scope.log.clear()

    def plan(self, passes="fr", end_action="stay", **values):
        values = {"step": "5", "traces": "3", "settle": "0.2", **{k: str(v) for k, v in values.items()}}
        p, err = planmod.check(values, record_time=self.scope.setup().record_time, passes=passes,
                               end_action=end_action)
        assert not err, err
        self.bench.scope.sent.clear()
        self.bench.scope.log.clear()
        return p

    def scan(self, plan=None, on_event=None, **settings) -> Scan:
        plan = plan or self.plan()
        st = ScanSettings(name="test", root=str(self.root), **settings)

        def handler(kind, data):
            self.events.append((kind, data))
            if on_event:
                on_event(kind, data)

        self.last = Scan(self.stage, self.scope, plan, st, clock=self.clock, on_event=handler,
                         disk_free=lambda p: self.free)
        return self.last

    def close(self):
        self.bench.uninstall()

    # ---- reading what a scan wrote ----
    def rows(self, name: str) -> list[dict]:
        with open(self.last.writer.folder / name, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def states(self) -> list[str]:
        out = []
        for kind, d in self.events:
            if kind == "progress" and (not out or out[-1] != d.state):
                out.append(d.state)
        return out


@pytest.fixture(scope="session")
def qapp():
    """One QApplication, set up as the lab window's main() does (NAV-9)."""
    import pyqtgraph as pg
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    pg.setConfigOptions(antialias=False)
    return app


@pytest.fixture
def make_rig(tmp_path):
    rigs = []

    def _make(**kw):
        r = Rig(tmp_path, **kw)
        rigs.append(r)
        return r

    yield _make
    for r in rigs:
        r.close()


@pytest.fixture
def rig(make_rig):
    return make_rig()
