"""The scan folder (spec 003 section 5.8, DAT-1 to DAT-8).

    <root>/YYYYMMDD-HHMMSS-<scan name>/
        scan.json          versions, plan, devices, setups, roles, signal settings, status
        points.csv         one row per point, flushed when the point ends (DAT-3)
        index.csv          one row per trace: spec 002's columns + point, target, position, kept, pass
        trace_00001.csv    time_s, CHn_V ... written with zeescan_scope's write_frame_csv (DAT-2)
        events.csv         time, event, detail
        curve.txt          the old LabVIEW table for pass 1; curve_pass2.txt for pass 2 (DAT-5)

Every file is written on the writer's own thread through a queue of 32 items; when it is full
the caller waits, so a slow disk slows the scan down instead of losing traces (DAT-7).
"""

from __future__ import annotations

import csv
import json
import logging
import queue
import shutil
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Callable

from zeescan_scope.driver import COUNTS_PER_DIV, Frame, Setup, write_frame_csv

from .plan import folder_name, size_text

log = logging.getLogger("zeescan_scan")

MIN_FREE_START = 2e9     # DAT-6
MIN_FREE_RUN = 1e9       # FLT-5
SCALING = f"volts = counts * WAV:RANG / {COUNTS_PER_DIV} + WAV:OFFS; t = (i - WAV:TRIG) / TIM:SRAT"


class WriteError(Exception):
    """The folder can't be used (DAT-1, DAT-6). The text is the warning for the operator."""


def default_root() -> Path:
    return Path.home() / "Documents" / "zeescan-scan"


def free_bytes(path: Path) -> float:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return float(shutil.disk_usage(p).free)


def check_root(root: Path | str, need_bytes: float, disk_free: Callable[[Path], float] = free_bytes,
               min_free: float = MIN_FREE_START) -> None:
    """DAT-1, DAT-6 / W-12: raise WriteError if a scan can't be saved under `root`."""
    root = Path(root)
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".zeescan-write-test"
        probe.write_text("")
        probe.unlink()
    except OSError as e:
        raise WriteError(f"Can't save to {root}: {e.strerror or e}. Choose another folder.") from e
    free = disk_free(root)
    if free < min_free or free < 2 * need_bytes:
        raise WriteError(f"Only {free / 1e9:.1f} GB free on {root.anchor or root}. This scan needs "
                         f"about {size_text(need_bytes)}; at least {min_free / 1e9:.0f} GB must be "
                         "free to start.")


def index_header(channels: tuple[int, ...]) -> list[str]:
    """DAT-2: spec 002 REC-2's columns in the same order, then five more."""
    cols = ["trace", "time", "file", "points", "dt_s", "t0_s", "tdiv_s", "trig_mode", "trig_source",
            "trig_level_V", "trig_slope", "trig_position_pct"]
    for c in channels:
        cols += [f"CH{c}_vdiv_V", f"CH{c}_offset_V", f"CH{c}_position_div", f"CH{c}_coupling",
                 f"CH{c}_probe", f"CH{c}_clipped"]
    return cols + ["point", "target_mm", "position_mm", "kept", "pass"]


def points_header(channels: tuple[int, ...], with_t: bool) -> list[str]:
    """DAT-3."""
    cols = ["pass", "direction", "point", "target_mm", "position_mm", "position_after_mm",
            "time_start", "time_end", "traces", "first_trace", "last_trace", "setup", "status"]
    for c in channels:
        cols += [f"CH{c}_signal", f"CH{c}_std", f"CH{c}_clipped"]
    return cols + (["T_OA", "T_CA", "T_ratio"] if with_t else [])


class ScanWriter:
    def __init__(self, root: Path | str, name: str, channels: tuple[int, ...], meta: dict,
                 setup: Setup, *, with_t: bool = True, trig_mode: str = "NORMAL", queue_size: int = 32,
                 disk_free: Callable[[Path], float] = free_bytes, now: Callable[[], datetime] = datetime.now):
        root = Path(root)
        self.channels = tuple(channels)
        self.disk_free = disk_free
        self.now = now
        self.trig_mode = trig_mode
        self.started = now()
        base = f"{self.started:%Y%m%d-%H%M%S}-{folder_name(name)}"
        folder, k = root / base, 2
        while folder.exists():
            folder, k = root / f"{base}-{k}", k + 1
        try:
            folder.mkdir(parents=True)
        except OSError as e:
            raise WriteError(f"Can't create {folder}: {e.strerror or e}.") from e
        self.folder = folder
        self.count = 0                       # traces handed to the writer
        self.error: Exception | None = None
        self.meta = {**meta, "started": self.started.isoformat(timespec="milliseconds"), "ended": None,
                     "status": "running", "scaling": SCALING,
                     "channels": [f"CH{c}" for c in self.channels],
                     "setups": [{"number": 1, "setup": asdict(setup)}]}
        self._write_json()
        self._pending: list[list] = []       # index rows of the point in progress
        self._q: queue.Queue = queue.Queue(maxsize=queue_size)
        self._index = open(folder / "index.csv", "w", newline="", encoding="utf-8")
        self._iw = csv.writer(self._index)
        self._iw.writerow(index_header(self.channels))
        self._index.flush()
        self._points = open(folder / "points.csv", "w", newline="", encoding="utf-8")
        self._pw = csv.writer(self._points)
        self._pw.writerow(points_header(self.channels, with_t))
        self._points.flush()
        self._events = open(folder / "events.csv", "w", newline="", encoding="utf-8")
        self._ew = csv.writer(self._events)
        self._ew.writerow(["time", "event", "detail"])
        self._events.flush()
        self._thread = threading.Thread(target=self._run, name="zscan-writer", daemon=True)
        self._thread.start()
        log.info("scan folder %s", folder)

    # ---- called by the sequencer --------------------------------------------------------------
    def trace(self, frame: Frame, *, pass_no: int, point: int, target: float, position: float) -> int:
        """DAT-4: queue one trace; blocks while the queue is full. Returns its number."""
        self.count += 1
        number = self.count
        name = f"trace_{number:05d}.csv"
        s, tr = frame.setup, frame.setup.trigger
        traces = [frame.trace(c) for c in self.channels]
        row = [number, frame.t_wall.isoformat(timespec="milliseconds"), name, frame.n,
               f"{frame.dt:.6g}", f"{frame.t0:.6g}", f"{s.tdiv:.6g}", self.trig_mode,
               tr.source, f"{tr.level:.6g}", tr.slope, f"{tr.position:g}"]
        for t in traces:
            c = s.channel(t.ch)
            row += [f"{t.scale:.6g}", f"{t.offs:.6g}", f"{c.position:g}", c.coupling, c.probe,
                    int(t.clipped)]
        row += [point, f"{target:.4f}", f"{position:.4f}", None, pass_no]
        self._pending.append(row)
        sub = Frame(frame.seq, frame.t_wall, frame.srat, frame.trig_index, tuple(traces), frame.setup)
        self._q.put(("trace", (sub, name)))
        return number

    def close_point(self, kept: bool) -> None:
        """Write the index rows of the point that just ended. kept=False for a point that was
        stopped or skipped part-way, whose traces stay on disk but don't count (STP-2)."""
        rows, self._pending = self._pending, []
        for r in rows:
            r[-2] = 1 if kept else 0
        if rows:
            self._q.put(("index", rows))

    def point(self, row: list) -> None:
        self._q.put(("point", row))

    def event(self, kind: str, detail: str = "") -> None:
        log.info("%s %s", kind, detail)
        self._q.put(("event", (self.now(), kind, detail)))

    def add_setup(self, number: int, setup: Setup) -> None:
        self.meta["setups"].append({"number": number, "setup": asdict(setup)})

    def low_disk(self) -> bool:
        """FLT-5."""
        return self.disk_free(self.folder) < MIN_FREE_RUN

    def finish(self, status: str, curve_files: dict[str, str] | None = None, **extra) -> None:
        """SEQ-7 / STP-2: close every file; scan.json gets the end time and the status."""
        self.close_point(False)
        self._q.put(("stop", None))
        self._thread.join(timeout=60)
        self.meta.update(extra)
        self.meta["ended"] = self.now().isoformat(timespec="milliseconds")
        self.meta["status"] = status
        self.meta["traces"] = self.count
        self._write_json()
        for name, text in (curve_files or {}).items():
            (self.folder / name).write_text(text, encoding="utf-8")

    def flush(self) -> None:
        """Wait until everything queued so far is on disk (tests, pause)."""
        self._q.join()

    # ---- writer thread ----------------------------------------------------------------------------
    def _write_json(self) -> None:
        (self.folder / "scan.json").write_text(json.dumps(self.meta, indent=1, default=str),
                                              encoding="utf-8")

    def _run(self) -> None:
        while True:
            kind, item = self._q.get()
            try:
                if kind == "stop":
                    break
                if self.error is not None:
                    continue
                if kind == "trace":
                    frame, name = item
                    write_frame_csv(frame, self.folder / name)
                elif kind == "index":
                    self._iw.writerows(item)
                    self._index.flush()
                elif kind == "point":
                    self._pw.writerow(item)
                    self._points.flush()
                elif kind == "event":
                    when, k, detail = item
                    self._ew.writerow([when.isoformat(timespec="milliseconds"), k, detail])
                    self._events.flush()
            except Exception as e:  # noqa: BLE001  (disk full, folder removed, ...)
                self.error = e
                log.exception("scan writer failed")
            finally:
                self._q.task_done()
        for f in (self._index, self._points, self._events):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass


def curve_text(header: dict, rows: list[tuple[float, float, float, float, float]]) -> str:
    """DAT-5: the old program's header lines, then Position(mm) CA OA Trans. N.Trans, tab-separated."""
    order = ["Name of scan", "Date", "Sample", "Solvent", "Wavelength", "Beam waist", "Focal length",
             "Energy", "Aperture size", "Linear transmission", "Notes"]
    lines = [f"{k}\t{header.get(k, '')}" for k in order]
    lines.append("")
    lines.append("Position(mm)\tCA\tOA\tTrans.\tN.Trans")
    for pos, ca, oa, trans, ntrans in rows:
        lines.append(f"{pos:.4f}\t{ca:.6g}\t{oa:.6g}\t{trans:.6g}\t{ntrans:.6g}")
    return "\n".join(lines) + "\n"
