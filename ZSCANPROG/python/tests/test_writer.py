"""Spec 003 section 5.8 (DAT): what a scan leaves on disk."""

import csv
import json
import re

import numpy as np
import pytest

from zeescan_scan import writer as W
from zeescan_scope import plot as scope_plot


def test_dat1_folder_name_and_contents(rig):
    s = rig.scan()
    s.run()
    folder = s.writer.folder
    assert folder.parent == rig.root and re.fullmatch(r"\d{8}-\d{6}-test", folder.name)
    names = {p.name for p in folder.iterdir()}
    assert {"scan.json", "points.csv", "index.csv", "events.csv", "curve.txt", "curve_pass2.txt",
            "trace_00001.csv", "trace_00066.csv"} <= names
    assert len([n for n in names if n.startswith("trace_")]) == 66


def test_dat1_scan_json_holds_versions_plan_devices_setup_roles_and_signal(rig):
    s = rig.scan(sample={"sample": "ZnSe, 2 mm", "wavelength_nm": "532"})
    s.run()
    meta = json.loads((s.writer.folder / "scan.json").read_text(encoding="utf-8"))
    assert set(meta["program"]) == {"zeescan-scan", "zeescan-stage", "zeescan-scope"}
    assert meta["plan"]["passes"] == "fr" and meta["plan"]["points"] == 11
    assert meta["plan"]["pass_positions"][1][0] == 50.0 and meta["plan"]["pass_directions"] == ["forward", "reverse"]
    assert meta["sample"]["sample"] == "ZnSe, 2 mm"
    assert meta["scope"]["idn"].startswith("YOKOGAWA,7017")
    assert meta["setups"][0]["setup"]["tdiv"] == 2e-6 and "WAV:RANG" in meta["scaling"]
    assert meta["channels"] == ["CH1", "CH2"]


def test_dat1_events_cover_the_scan(rig):
    s = rig.scan(rig.plan(passes="f"))
    s.run()
    kinds = [e["event"] for e in rig.rows("events.csv")]
    assert kinds[0] == "start" and kinds[-1] == "end" and kinds.count("point done") == 11


def test_dat2_index_has_the_scope_viewers_columns_then_five_more(rig):
    s = rig.scan(rig.plan(passes="f"))
    s.run()
    with open(s.writer.folder / "index.csv", newline="", encoding="utf-8") as f:
        header = next(csv.reader(f))
    assert header[:12] == ["trace", "time", "file", "points", "dt_s", "t0_s", "tdiv_s", "trig_mode",
                           "trig_source", "trig_level_V", "trig_slope", "trig_position_pct"]
    assert header[12:18] == ["CH1_vdiv_V", "CH1_offset_V", "CH1_position_div", "CH1_coupling", "CH1_probe",
                             "CH1_clipped"]
    assert header[-5:] == ["point", "target_mm", "position_mm", "kept", "pass"]
    row = rig.rows("index.csv")[0]
    assert row["trig_mode"] == "NORMAL" and row["file"] == "trace_00001.csv" and row["pass"] == "1"


def test_dat2_scope_plot_reads_a_scan_folder_unchanged(rig):
    s = rig.scan(rig.plan(passes="f"))
    s.run()
    rows = scope_plot.read_index(s.writer.folder)
    t, chans = scope_plot.load(s.writer.folder / rows[24]["file"])
    assert set(chans) == {"CH1", "CH2"} and t.size == chans["CH1"].size == 10020
    assert chans["CH1"].max() > 1.0, "a pulse, in volts"


def test_dat3_points_columns_and_one_row_per_point(rig):
    s = rig.scan()
    s.run()
    with open(s.writer.folder / "points.csv", newline="", encoding="utf-8") as f:
        header = next(csv.reader(f))
    assert header == ["pass", "direction", "point", "target_mm", "position_mm", "position_after_mm",
                      "time_start", "time_end", "traces", "first_trace", "last_trace", "setup", "status",
                      "CH1_signal", "CH1_std", "CH1_clipped", "CH2_signal", "CH2_std", "CH2_clipped",
                      "T_OA", "T_CA", "T_ratio"]
    pts = rig.rows("points.csv")
    assert (pts[0]["first_trace"], pts[0]["last_trace"], pts[1]["first_trace"]) == ("1", "3", "4")
    assert float(pts[0]["T_ratio"]) == pytest.approx(1.0)
    assert pts[11]["point"] == "1" and pts[11]["pass"] == "2"


def test_dat4_trace_numbers_are_consecutive_over_the_whole_scan(rig):
    s = rig.scan()
    s.run()
    assert [int(r["trace"]) for r in rig.rows("index.csv")] == list(range(1, 67))


def test_dat5_curve_files_keep_the_old_columns_one_per_pass(rig):
    s = rig.scan(sample={"sample": "ZnSe", "solvent": "", "wavelength_nm": "532", "linear_transmission": "0.72"},
                 notes="first try")
    s.run()
    text = (s.writer.folder / "curve.txt").read_text(encoding="utf-8").splitlines()
    assert text[0] == "Name of scan\ttest" and text[2] == "Sample\tZnSe" and text[4] == "Wavelength\t532"
    assert text[9] == "Linear transmission\t0.72" and text[10] == "Notes\tfirst try"
    assert text[12] == "Position(mm)\tCA\tOA\tTrans.\tN.Trans"
    data = np.array([[float(x) for x in line.split("\t")] for line in text[13:]])
    assert data.shape == (11, 5) and data[0, 0] == 100.0 and data[-1, 0] == 50.0
    assert data[:, 3] == pytest.approx(data[:, 1] / data[:, 2], rel=1e-4)
    assert data[[0, 1, 2, -3, -2, -1], 4].mean() == pytest.approx(1.0, rel=1e-4), "final normalisation"
    back = (s.writer.folder / "curve_pass2.txt").read_text(encoding="utf-8").splitlines()
    assert back[13].startswith("50.0000\t") and back[-1].startswith("100.0000\t")


def test_dat5_one_pass_writes_one_curve_file(rig):
    s = rig.scan(rig.plan(passes="f"))
    s.run()
    assert (s.writer.folder / "curve.txt").exists() and not (s.writer.folder / "curve_pass2.txt").exists()


def test_dat6_check_root_refuses_a_nearly_full_disk_or_a_scan_that_does_not_fit(tmp_path):
    W.check_root(tmp_path / "new" / "folder", 180e6, disk_free=lambda p: 5e9)
    with pytest.raises(W.WriteError, match="Only 1.5 GB free"):
        W.check_root(tmp_path, 180e6, disk_free=lambda p: 1.5e9)
    with pytest.raises(W.WriteError, match="This scan needs about 3.0 GB"):
        W.check_root(tmp_path, 3e9, disk_free=lambda p: 5e9)


def test_dat1_a_root_that_cannot_be_written_is_refused(tmp_path):
    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    with pytest.raises(W.WriteError, match="Can't save to"):
        W.check_root(blocker / "sub", 1e6, disk_free=lambda p: 5e9)


def test_dat8_every_finished_point_is_on_disk_before_the_scan_ends(rig):
    seen = {}

    def peek(kind, d):
        if kind == "point" and d.point == 4 and not seen:
            rig.last.writer.flush()
            seen["points"] = len(rig.rows("points.csv"))
            seen["index"] = len(rig.rows("index.csv"))
            seen["status"] = json.loads((rig.last.writer.folder / "scan.json").read_text(encoding="utf-8"))["status"]
    rig.scan(rig.plan(passes="f"), on_event=peek).run()
    assert seen == {"points": 4, "index": 12, "status": "running"}


def test_dat1_two_scans_in_the_same_second_get_different_folders(rig):
    a = rig.scan(rig.plan(passes="f", step=25))
    a.run()
    b = rig.scan(rig.plan(passes="f", step=25))
    b.run()
    assert a.writer.folder != b.writer.folder
