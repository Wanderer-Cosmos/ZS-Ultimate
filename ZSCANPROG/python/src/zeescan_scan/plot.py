"""Plot a finished or interrupted scan (spec 003 ANL-1). Uses pyqtgraph, nothing extra to install.

    uv run zscan-plot <scan folder>                     CA/OA, open and closed aperture of every pass
    uv run zscan-plot <scan folder> --pass 2            one pass (1, 2 or both)
    uv run zscan-plot <scan folder> --measure peak --gate 0:4u --baseline on --norm 3
                                                        recompute from the trace files
    add  --save plot.png  to write an image,  --csv table.csv  to write the table

Without the recompute options the curves come from points.csv as the scan measured them.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

import numpy as np

from zeescan_scope.driver import SettingError, parse_value

from .reduce import MEASURES, PointData, SignalConfig, curves, signal

COLORS = {"ratio": "#344054", "oa": "#2a78d6", "ca": "#eb6834"}
TITLES = {"ratio": "CA/OA", "oa": "Open aperture", "ca": "Closed aperture"}
ROLE_KEYS = {"Open aperture": "oa", "Closed aperture": "ca", "Reference": "ref", "Record only": "rec"}


def read_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def parse_gate(text: str) -> tuple[float, float]:
    """'0:4u' -> (0.0, 4e-6). A bare number is in seconds; a unit prefix is allowed (spec Z-17)."""
    try:
        a, b = (x.strip() for x in text.split(":"))
        prefix = b[-1] if b and b[-1] in "pnuµmk" else ""
        if prefix and a and a[-1] not in "pnuµmk":       # "0:4u" means 0 to 4 µs
            a += prefix
        lo, hi = parse_value(a, "s"), parse_value(b, "s")
    except (ValueError, SettingError) as e:
        raise SystemExit(f"--gate {text!r} isn't from:to, such as 0:4u") from e
    if lo >= hi:
        raise SystemExit("--gate: from must be below to")
    return lo, hi


def load(folder: Path, cfg: SignalConfig | None = None) -> tuple[dict, dict[int, str], list[list[PointData]]]:
    """(scan.json, roles, the points of each pass). With `cfg` the signals are recomputed from
    the trace files; otherwise they are the means the scan wrote to points.csv."""
    meta = json.loads((folder / "scan.json").read_text(encoding="utf-8"))
    roles = {int(k.removeprefix("CH")): ROLE_KEYS.get(v, "rec") for k, v in meta.get("roles", {}).items()}
    channels = [int(c.removeprefix("CH")) for c in meta.get("channels", [])]
    passes: dict[int, list[PointData]] = {}
    by_point: dict[tuple[int, int], list[str]] = {}
    if cfg is not None:
        for r in read_rows(folder / "index.csv"):
            if r["kept"] == "1":
                by_point.setdefault((int(r["pass"]), int(r["point"])), []).append(r["file"])
    for r in read_rows(folder / "points.csv"):
        p = PointData(int(r["pass"]), r["direction"], int(r["point"]), float(r["target_mm"]),
                      float(r["position_mm"]), status=r["status"])
        if p.status != "skipped":
            if cfg is None:
                n = max(1, int(r["traces"] or 1))
                for c in channels:
                    mean, std = float(r[f"CH{c}_signal"]), float(r[f"CH{c}_std"] or 0)
                    # two values that give the row's mean and its standard error of the mean
                    half = std / np.sqrt(n) if n > 1 else 0.0
                    p.signals[c] = [mean - half, mean + half] if half else [mean]
            else:
                for c in channels:
                    p.signals[c] = []
                for name in by_point.get((p.pass_no, p.point), []):
                    d = np.genfromtxt(folder / name, delimiter=",", names=True)
                    for c in channels:
                        p.signals[c].append(signal(d["time_s"], d[f"CH{c}_V"], cfg))
        passes.setdefault(p.pass_no, []).append(p)
    return meta, roles, [passes[k] for k in sorted(passes)]


def table(per_pass: list, which: list[int]) -> list[list]:
    rows = [["pass", "position_mm", "T_OA", "T_CA", "T_ratio"]]
    for i, cv in zip(which, per_pass):
        for k in range(len(cv.position)):
            rows.append([i, f"{cv.position[k]:.4f}"] + [
                "" if a is None else f"{a[k]:.6g}" for a in (cv.oa, cv.ca, cv.ratio)])
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="zscan-plot", description="Plot a Z-scan folder (spec 003 ANL-1).")
    ap.add_argument("folder", type=Path)
    ap.add_argument("--pass", dest="which", choices=("1", "2", "both"), default="both")
    ap.add_argument("--measure", choices=tuple(MEASURES))
    ap.add_argument("--gate", help="from:to in seconds, such as 0:4u")
    ap.add_argument("--baseline", choices=("on", "off"))
    ap.add_argument("--norm", type=int, help="points at each end taken as transmittance 1")
    ap.add_argument("--save", type=Path, help="write an image instead of opening a window")
    ap.add_argument("--csv", type=Path, help="write the table")
    a = ap.parse_args(argv)
    folder = a.folder
    if not (folder / "points.csv").exists():
        print(f"{folder} is not a scan folder: it has no points.csv")
        return 1
    meta0 = json.loads((folder / "scan.json").read_text(encoding="utf-8"))
    sig = meta0.get("signal", {})
    recompute = a.measure is not None or a.gate is not None or a.baseline is not None
    cfg = None
    if recompute:
        gate = parse_gate(a.gate) if a.gate else (tuple(sig["gate_s"]) if sig.get("gate_s") else None)
        cfg = SignalConfig(a.measure or sig.get("measure", "pp"), gate,
                           (a.baseline == "on") if a.baseline else bool(sig.get("baseline", True)))
    k = a.norm or int(sig.get("normalise_points", 3))
    meta, roles, passes = load(folder, cfg)
    if meta.get("status") == "running":                                 # DAT-8
        print("This scan is incomplete: it was interrupted before it ended. Showing what was saved.")
    which = [1, 2] if a.which == "both" else [int(a.which)]
    which = [i for i in which if i <= len(passes)]
    if not which:
        print(f"This scan has {len(passes)} pass(es); there is no pass {a.which}.")
        return 1
    per_pass = [curves(passes[i - 1], roles, k, final=True) for i in which]
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(table(per_pass, which))
        print(f"wrote {a.csv}")
    if a.csv and not a.save and os.environ.get("ZSCAN_PLOT_NO_WINDOW"):
        return 0

    import pyqtgraph as pg
    from pyqtgraph.exporters import ImageExporter
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pg.setConfigOptions(antialias=True, background="w", foreground="#111827")
    win = pg.GraphicsLayoutWidget(title=f"{meta.get('name', folder.name)} · {folder.name}")
    win.resize(1100, 820)
    views = [v for v in ("ratio", "oa", "ca") if any(cv.get(v)[0] is not None for cv in per_pass)]
    for row, view in enumerate(views):
        pi = win.addPlot(row=row, col=0)
        pi.invertX(True)                                                # LIV-1: lens end on the left
        pi.showGrid(x=True, y=True, alpha=0.15)
        pi.setLabel("left", TITLES[view])
        if row == len(views) - 1:
            pi.setLabel("bottom", "← Lens end · stage position (mm) · Detector end →")
        pi.addLine(y=1.0, pen=pg.mkPen("#98A2B3", style=Qt.PenStyle.DashLine))
        for i, cv in zip(which, per_pass):
            y, err = cv.get(view)
            if y is None or not len(y):
                continue
            reverse = passes[i - 1][0].direction == "reverse" and len(which) > 1
            color = COLORS[view]
            pi.addItem(pg.ErrorBarItem(x=cv.position, y=y, height=2 * np.nan_to_num(err), beam=0,
                                       pen=pg.mkPen(color)))
            pi.plot(cv.position, y, pen=pg.mkPen(color, width=2, style=Qt.PenStyle.DashLine if reverse
                                                 else Qt.PenStyle.SolidLine),
                    symbol="o", symbolSize=7, symbolPen=pg.mkPen(color, width=2),
                    symbolBrush=pg.mkBrush("w") if reverse else pg.mkBrush(color),
                    name=f"pass {i}")
    if a.save:
        win.show()
        app.processEvents()
        ImageExporter(win.scene()).export(str(a.save))
        print(f"wrote {a.save}")
        return 0
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
