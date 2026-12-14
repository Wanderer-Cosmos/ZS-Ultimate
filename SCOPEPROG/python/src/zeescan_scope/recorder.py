"""Trace recorder (spec 002 section 5.5, REC-1 to REC-8).

One session folder per recording:

    YYYYMMDD-HHMMSS/
        session.json       IDN, program version, start time, setup at start, scaling
        index.csv          one row per trace, flushed as it is written
        trace_00001.csv    time_s, CHn_V ... (7 significant digits)
        events.csv         start, stop, setting, error, missing, disk

Files are written by a thread of their own; `submit()` blocks when 32 frames are waiting,
so a slow disk slows acquisition down instead of losing traces (REC-6).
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

from . import __version__
from .driver import COUNTS_PER_DIV, Frame, Setup, write_frame_csv

log = logging.getLogger("zeescan_scope")

MIN_FREE_START = 2e9     # REC-7
MIN_FREE_RUN = 1e9


class RecordError(Exception):
    pass


def default_folder() -> Path:
    return Path.home() / "Documents" / "zeescan-scope"


def _free(path: Path) -> float:
    return float(shutil.disk_usage(path).free)


class Recorder:
    def __init__(self, root: Path | str, channels: tuple[int, ...], idn: str, setup: Setup,
                 max_traces: int = 0, queue_size: int = 32,
                 disk_free: Callable[[Path], float] = _free,
                 min_free_start: float = MIN_FREE_START, min_free_run: float = MIN_FREE_RUN):
        if not channels:
            raise RecordError("Switch on at least one channel to record")
        root = Path(root)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise RecordError(f"Couldn't create {root}: {e}") from e
        free = disk_free(root)
        if free < min_free_start:                                   # REC-7
            raise RecordError(f"Only {free / 1e9:.1f} GB free on {root.anchor or root}. "
                              f"Recording needs at least {min_free_start / 1e9:.0f} GB.")
        self.channels = tuple(channels)
        self.max_traces = max_traces
        self.disk_free = disk_free
        self.min_free_run = min_free_run
        self.started = datetime.now()
        name = self.started.strftime("%Y%m%d-%H%M%S")
        folder, k = root / name, 2
        while folder.exists():
            folder, k = root / f"{name}-{k}", k + 1
        folder.mkdir()
        self.folder = folder
        self.count = 0
        self.bytes = 0
        self.done = False             # the worker should stop recording
        self.reason = ""
        self.error: Exception | None = None
        self._q: queue.Queue = queue.Queue(maxsize=queue_size)
        (folder / "session.json").write_text(json.dumps({
            "idn": idn, "program": f"zeescan-scope {__version__}",
            "started": self.started.isoformat(timespec="milliseconds"),
            "channels": [f"CH{c}" for c in self.channels],
            "scaling": f"volts = counts * WAV:RANG / {COUNTS_PER_DIV} + WAV:OFFS; t = (i - WAV:TRIG) / TIM:SRAT",
            "setup": asdict(setup),
        }, indent=1))
        self._index = open(folder / "index.csv", "w", newline="", encoding="utf-8")
        self._iw = csv.writer(self._index)
        self._iw.writerow(self._index_header())
        self._index.flush()
        self._events = open(folder / "events.csv", "w", newline="", encoding="utf-8")
        self._ew = csv.writer(self._events)
        self._ew.writerow(["time", "event", "detail"])
        self._write_event("start", f"channels {', '.join(f'CH{c}' for c in self.channels)}"
                                   + (f", limit {max_traces} traces" if max_traces else ""))
        self._thread = threading.Thread(target=self._run, name="scope-recorder", daemon=True)
        self._thread.start()
        log.info("recording to %s", folder)

    # ---- API (worker thread) ------------------------------------------------------------------
    def submit(self, frame: Frame) -> None:
        """REC-3, REC-6: queue a frame; blocks while the queue is full."""
        if not self.done:
            self._q.put(("frame", frame))

    def event(self, kind: str, detail: str = "") -> None:
        self._q.put(("event", (datetime.now(), kind, detail)))

    def stop(self, detail: str = "") -> None:
        self._q.put(("stop", detail))
        self._thread.join(timeout=30)

    @property
    def mb(self) -> float:
        return self.bytes / 1e6

    # ---- writer thread --------------------------------------------------------------------------
    def _index_header(self) -> list[str]:
        cols = ["trace", "time", "file", "points", "dt_s", "t0_s", "tdiv_s", "trig_mode", "trig_source",
                "trig_level_V", "trig_slope", "trig_position_pct"]
        for c in self.channels:
            cols += [f"CH{c}_vdiv_V", f"CH{c}_offset_V", f"CH{c}_position_div", f"CH{c}_coupling",
                     f"CH{c}_probe", f"CH{c}_clipped"]
        return cols

    def _write_event(self, kind: str, detail: str, when: datetime | None = None) -> None:
        when = when or datetime.now()
        self._ew.writerow([when.isoformat(timespec="milliseconds"), kind, detail])
        self._events.flush()

    def _finish(self, reason: str) -> None:
        if not self.done:
            self.done, self.reason = True, reason

    def _run(self) -> None:
        try:
            while True:
                kind, item = self._q.get()
                if kind == "stop":
                    self._write_event("stop", item or f"{self.count} traces")
                    break
                if kind == "event":
                    when, k, detail = item
                    self._write_event(k, detail, when)
                elif not self.done:
                    self._write_frame(item)
        except Exception as e:  # noqa: BLE001  (disk full, folder removed, ...)
            self.error = e
            self._finish(f"Recording stopped: {e}")
            log.exception("recorder failed")
            try:
                self._write_event("error", str(e))
            except Exception:  # noqa: BLE001
                pass
        finally:
            for f in (self._index, self._events):
                try:
                    f.close()
                except Exception:  # noqa: BLE001
                    pass

    def _write_frame(self, frame: Frame) -> None:
        traces = [frame.trace(c) for c in self.channels]
        missing = [c for c, t in zip(self.channels, traces) if t is None]
        if missing:
            self._write_event("missing", f"frame {frame.seq}: no data for "
                                         f"{', '.join(f'CH{c}' for c in missing)}", frame.t_wall)
            return
        number = self.count + 1
        name = f"trace_{number:05d}.csv"
        sub = Frame(frame.seq, frame.t_wall, frame.srat, frame.trig_index, tuple(traces), frame.setup)
        path = self.folder / name
        write_frame_csv(sub, path)
        s, tr = frame.setup, frame.setup.trigger
        row = [number, frame.t_wall.isoformat(timespec="milliseconds"), name, sub.n,
               f"{sub.dt:.6g}", f"{sub.t0:.6g}", f"{s.tdiv:.6g}", frame.meta.get("mode", tr.mode),
               tr.source, f"{tr.level:.6g}", tr.slope, f"{tr.position:g}"]
        for t in traces:
            c = s.channel(t.ch)
            row += [f"{t.scale:.6g}", f"{t.offs:.6g}", f"{c.position:g}", c.coupling, c.probe,
                    int(t.clipped)]
        self._iw.writerow(row)
        self._index.flush()
        self.count = number
        self.bytes += path.stat().st_size
        if self.max_traces and self.count >= self.max_traces:            # REC-8
            self._write_event("limit", f"limit of {self.max_traces} traces reached")
            self._finish(f"Recorded {self.count} traces (limit reached)")
        elif self.disk_free(self.folder) < self.min_free_run:             # REC-7
            self._write_event("disk", f"less than {self.min_free_run / 1e9:.0f} GB free")
            self._finish("Recording stopped: the disk is almost full")
