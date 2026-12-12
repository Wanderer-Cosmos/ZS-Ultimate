"""Spec 003 ANL-1: zscan-plot."""

import csv
import json

import pytest

from zeescan_scan import plot
from zeescan_scan.reduce import curves


@pytest.fixture
def scan_folder(rig, monkeypatch):
    monkeypatch.setenv("ZSCAN_PLOT_NO_WINDOW", "1")
    s = rig.scan()
    s.run()
    return s


def read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_anl1_the_table_from_points_csv_matches_the_scan(scan_folder, tmp_path):
    out = tmp_path / "t.csv"
    assert plot.main([str(scan_folder.writer.folder), "--csv", str(out)]) == 0
    rows = read(out)
    assert len(rows) == 22 and {r["pass"] for r in rows} == {"1", "2"}
    want = curves(scan_folder.points[0], {1: "oa", 2: "ca"}, 3, final=True)
    got = [float(r["T_ratio"]) for r in rows[:11]]
    assert got == pytest.approx(list(want.ratio), rel=1e-4)


def test_anl1_pass_chooses_the_passes(scan_folder, tmp_path):
    out = tmp_path / "t.csv"
    plot.main([str(scan_folder.writer.folder), "--pass", "2", "--csv", str(out)])
    rows = read(out)
    assert len(rows) == 11 and {r["pass"] for r in rows} == {"2"} and float(rows[0]["position_mm"]) == 50.0


def test_anl1_measure_gate_and_norm_recompute_from_the_trace_files(scan_folder, tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    plot.main([str(scan_folder.writer.folder), "--csv", str(a)])
    plot.main([str(scan_folder.writer.folder), "--measure", "area", "--gate", "0:4u", "--baseline", "on",
               "--norm", "2", "--csv", str(b)])
    ra, rb = read(a), read(b)
    assert len(rb) == 22
    oa_pp = [float(r["T_OA"]) for r in ra[:11]]
    oa_area = [float(r["T_OA"]) for r in rb[:11]]
    assert oa_area != oa_pp, "another measure gives other numbers"
    assert oa_area == pytest.approx(oa_pp, abs=0.05), "but the same curve"
    assert min(oa_area) == pytest.approx(0.88, abs=0.04)


def test_anl1_gate_text():
    assert plot.parse_gate("0:4u") == (0.0, 4e-6)
    assert plot.parse_gate("1:4u") == pytest.approx((1e-6, 4e-6))
    assert plot.parse_gate("-1e-6:2e-6") == (-1e-6, 2e-6)
    with pytest.raises(SystemExit):
        plot.parse_gate("4u:1u")


def test_anl1_save_writes_an_image(scan_folder, tmp_path, qapp):
    out = tmp_path / "plot.png"
    assert plot.main([str(scan_folder.writer.folder), "--save", str(out)]) == 0
    assert out.stat().st_size > 5000


def test_dat8_an_interrupted_scan_is_reported_as_incomplete(scan_folder, tmp_path, capsys):
    f = scan_folder.writer.folder / "scan.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    meta["status"] = "running"
    f.write_text(json.dumps(meta), encoding="utf-8")
    plot.main([str(scan_folder.writer.folder), "--csv", str(tmp_path / "t.csv")])
    assert "This scan is incomplete" in capsys.readouterr().out


def test_anl1_a_folder_that_is_not_a_scan_is_refused(tmp_path, capsys):
    assert plot.main([str(tmp_path)]) == 1
    assert "is not a scan folder" in capsys.readouterr().out
