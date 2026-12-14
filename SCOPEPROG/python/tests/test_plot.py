"""scope-plot on a recording (REC-2 files): every mode writes an image."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from frames import make_frame, make_setup  # noqa: E402
from zeescan_scope import plot  # noqa: E402
from zeescan_scope.recorder import Recorder  # noqa: E402


@pytest.fixture
def session(tmp_path):
    setup = make_setup(on=(1, 2, 3))
    r = Recorder(tmp_path / "rec", (1, 2, 3), "YOKOGAWA,701710,0,F1.52", setup, disk_free=lambda p: 1e11)
    for i in range(4):
        r.submit(make_frame(seq=i + 1, on=(1, 2, 3), srat=1e6, setup=setup))
    r.stop()
    return r.folder


def test_load_reads_every_channel(session):
    t, chans = plot.load(session / "trace_00001.csv")
    assert list(chans) == ["CH1", "CH2", "CH3"] and t.size == 10020
    assert set(np.unique(chans["CH2"])) == {0.0, 1.0}


def test_summary_has_one_point_per_trace(session):
    el, stats = plot.summary(session, plot.read_index(session))
    assert el.size == 4 and el[0] == 0 and stats["CH2"]["vpp"] == pytest.approx([1.0] * 4)


@pytest.mark.parametrize("extra", [[], ["--trace", "3"], ["--all"], ["--summary"]])
def test_every_mode_writes_an_image(session, tmp_path, extra):
    out = tmp_path / "p.png"
    assert plot.main([str(session), *extra, "--save", str(out)]) == 0
    assert out.stat().st_size > 5000


def test_a_single_trace_file_and_bad_input(session, tmp_path):
    out = tmp_path / "f.png"
    assert plot.main([str(session / "trace_00002.csv"), "--save", str(out)]) == 0 and out.exists()
    assert plot.main([str(tmp_path / "nothing")]) == 1
    with pytest.raises(SystemExit, match="No trace 9"):
        plot.main([str(session), "--trace", "9", "--save", str(out)])
