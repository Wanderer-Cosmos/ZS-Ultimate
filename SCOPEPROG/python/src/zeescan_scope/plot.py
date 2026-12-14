"""Plot a recording made by scope-viewer (spec 002 REC-2). Uses pyqtgraph, nothing extra to install.

    uv run scope-plot <session folder>                   trace 1, every recorded channel
    uv run scope-plot <session folder> --trace 25        another trace
    uv run scope-plot <session folder> --all             every trace overlaid, a panel per channel
    uv run scope-plot <session folder> --summary         mean and peak-to-peak of each trace over time
    uv run scope-plot <trace_00007.csv>                  one trace file
    add  --save plot.png  to write an image instead of opening a window

In the window: drag to pan, scroll to zoom, right-click > View All to reset.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

COLORS = {"CH1": "#2a78d6", "CH2": "#eb6834", "CH3": "#1baf7a", "CH4": "#eda100"}   # as the window
GRID, AXIS, TEXT, MUTED = "#E5E7EB", "#D1D5DB", "#111827", "#6B7280"


def load(path: Path) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """A trace CSV -> (time in s, {"CH1": volts, ...})."""
    d = np.genfromtxt(path, delimiter=",", names=True)
    return d["time_s"], {n.removesuffix("_V"): d[n] for n in d.dtype.names[1:]}


def read_index(session: Path) -> list[dict]:
    with open(session / "index.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def summary(session: Path, rows: list[dict]) -> tuple[np.ndarray, dict[str, dict[str, np.ndarray]]]:
    """Seconds since the first trace, and per channel the mean and peak-to-peak of each trace."""
    times, stats = [], {}
    for r in rows:
        _, chans = load(session / r["file"])
        times.append(datetime.fromisoformat(r["time"]))
        for name, v in chans.items():
            s = stats.setdefault(name, {"mean": [], "vpp": []})
            s["mean"].append(float(v.mean()))
            s["vpp"].append(float(np.ptp(v)))
    el = np.array([(x - times[0]).total_seconds() for x in times])
    return el, {n: {k: np.array(v) for k, v in s.items()} for n, s in stats.items()}


# ---- drawing ------------------------------------------------------------------------------------------
def _style(p, pg, xlabel: str, ylabel: str, xunits: str = "s", yunits: str = "V") -> None:
    """Grid and grey axes; labels carry units so pyqtgraph shows ms, mV ... by itself."""
    p.showGrid(x=True, y=True, alpha=0.6)
    for name in ("left", "bottom"):
        ax = p.getAxis(name)
        ax.setPen(pg.mkPen(AXIS))
        ax.setTextPen(pg.mkPen(MUTED))
    if xlabel:
        p.setLabel("bottom", xlabel, units=xunits, color=MUTED)
    p.setLabel("left", ylabel, units=yunits, color=MUTED)


def build(args, pg):
    """The plot as a GraphicsLayoutWidget, and a window title."""
    win = pg.GraphicsLayoutWidget()
    win.setBackground("w")
    path = args.path
    if path.is_file():
        files, title = [path], path.name
        mode = "trace"
    else:
        rows = read_index(path)
        if not rows:
            raise SystemExit(f"{path} has no traces")
        if args.summary:
            mode, title = "summary", f"{path.name}: {len(rows)} traces"
        elif args.all:
            mode, title = "all", f"{path.name}: {len(rows)} traces overlaid"
            files = [path / r["file"] for r in rows]
        else:
            r = next((r for r in rows if int(r["trace"]) == args.trace), None)
            if r is None:
                raise SystemExit(f"No trace {args.trace}; the session has traces 1 to {len(rows)}")
            mode, title = "trace", f"{path.name} · trace {args.trace} · {r['time']}"
            files = [path / r["file"]]

    win.addLabel(title, color=TEXT, size="11pt", justify="left")
    win.nextRow()
    if mode == "trace":
        t, chans = load(files[0])
        p = win.addPlot()
        if len(chans) > 1:
            p.addLegend(offset=(-10, 10), labelTextColor=TEXT)
        for name, v in chans.items():
            p.plot(t, v, pen=pg.mkPen(COLORS.get(name, TEXT), width=1.5), name=name)
        p.addItem(pg.InfiniteLine(0, angle=90, pen=pg.mkPen("#9CA3AF", style=pg.QtCore.Qt.PenStyle.DashLine)))
        _style(p, pg, "Time", "Voltage")
    elif mode == "all":
        _, first = load(files[0])
        names = list(first)
        plots = {}
        for i, name in enumerate(names):
            p = win.addPlot()
            _style(p, pg, "Time" if i == len(names) - 1 else "", name)
            if plots:
                p.setXLink(next(iter(plots.values())))
            if i < len(names) - 1:
                p.getAxis("bottom").setStyle(showValues=False)   # time is read off the last panel
            plots[name] = p
            win.nextRow()
        alpha = max(25, min(200, int(2550 / len(files))))
        for f in files:
            tt, chans = load(f)
            for name, v in chans.items():
                c = pg.mkColor(COLORS.get(name, TEXT))
                c.setAlpha(alpha)
                plots[name].plot(tt, v, pen=pg.mkPen(c, width=1))
    else:
        el, stats = summary(path, rows)
        p1 = win.addPlot()
        win.nextRow()
        p2 = win.addPlot()
        p2.setXLink(p1)
        p1.getAxis("bottom").setStyle(showValues=False)
        if len(stats) > 1:
            p1.addLegend(offset=(-10, 10), labelTextColor=TEXT)
        for name, s in stats.items():
            col = COLORS.get(name, TEXT)
            kw = dict(pen=pg.mkPen(col, width=1.5), symbol="o", symbolSize=6, symbolBrush=col, symbolPen="w")
            p1.plot(el, s["mean"], name=name, **kw)
            p2.plot(el, s["vpp"], **kw)
        _style(p1, pg, "", "Mean")
        _style(p2, pg, "Time since the first trace", "Peak-to-peak")
    return win, title, mode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scope-plot", description="Plot a scope-viewer recording.")
    ap.add_argument("path", type=Path, help="a session folder or one trace_NNNNN.csv")
    ap.add_argument("--trace", type=int, default=1, help="trace number to plot (default 1)")
    ap.add_argument("--all", action="store_true", help="overlay every trace, one panel per channel")
    ap.add_argument("--summary", action="store_true", help="mean and peak-to-peak of each trace over time")
    ap.add_argument("--save", type=Path, help="write a PNG instead of opening a window")
    args = ap.parse_args(argv)
    if not args.path.exists():
        print(f"{args.path} doesn't exist", file=sys.stderr)
        return 1

    if args.save and "QT_QPA_PLATFORM" not in os.environ:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"          # no window flashes up
        fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if fonts.is_dir():
            os.environ.setdefault("QT_QPA_FONTDIR", str(fonts))
    os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")
    import pyqtgraph as pg
    from PySide6.QtWidgets import QApplication

    from PySide6.QtGui import QFont, QFontDatabase

    app = QApplication.instance() or QApplication(sys.argv[:1])
    family = next((f for f in ("Inter", "Segoe UI") if f in QFontDatabase.families()), "")
    if family:
        app.setFont(QFont(family, 9))
    pg.setConfigOptions(antialias=True)
    win, title, mode = build(args, pg)
    rows = {"trace": 1, "all": 0, "summary": 2}[mode] or len(win.ci.items) - 1
    win.resize(1100, 520 if mode == "trace" else 120 + 240 * max(rows, 1))
    win.setWindowTitle(f"scope-plot · {title}")
    if args.save:
        win.show()
        app.processEvents()
        win.grab().save(str(args.save))
        print(f"saved {args.save}")
        win.close()
        return 0
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
