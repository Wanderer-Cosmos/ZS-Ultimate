"""Retake the manual's screenshots. Runs the lab window on the simulated bench: no stage,
no scope and no laser is used, and nothing is shown on screen.

From ZSCANPROG/python:

    uv run python ../../manual/make_figures.py

The pictures go to the figures/ folder next to this file, at 2x size for print.
"""
import os
import sys
import tempfile
import threading
import time

os.environ["QT_SCALE_FACTOR"] = "2"
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
import pyqtgraph as pg  # noqa: E402

app = QApplication([])
app.setStyle("Fusion")
pg.setConfigOptions(antialias=False)

from zeescan_scan import gui  # noqa: E402
from zeescan_scan.shell import LabWindow  # noqa: E402
from zeescan_scan.sim import Bench, SimClock  # noqa: E402
from zeescan_scope import gui as scope_gui  # noqa: E402

scope_gui.QSettings.setValue = lambda self, k, v: None      # leave the lab PC's saved settings alone
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "figures")
os.makedirs(OUT, exist_ok=True)
BS = chr(92)
ROOT = "D:" + BS + "Z-scan data"                            # the example folder shown in the pictures
FOLDER = ROOT + BS + "20261122-103012-ZnSe-532-nm"
clock = SimClock()
bench = Bench(clock).install()
store = {"scan/folder": ROOT, "plan/step": "2.5", "plan/traces": "5", "scan/name": "ZnSe 532 nm",
         "sample/z0": "75", "sample/sample": "ZnSe, 2 mm", "sample/wavelength_nm": "532", "sample/waist_um": "25",
         "sample/focal_mm": "150", "sample/linear_transmission": "0.72", "sample/energy": "0.80"}
real_root = tempfile.mkdtemp()                              # where the simulated data really goes
w = LabWindow(rm=bench.rm, store=store, clock=clock)
w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
w.resize(1440, 940)
w.show()
z = w.zscan


def pump(cond=lambda: False, t=20.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.004)
        if cond():
            return True
    return False


def example_paths():
    """Show the example folder instead of the temp folder."""
    z.folder.setText(ROOT)
    if z.snap.state != "idle":
        z.save_help.setText(FOLDER)


def shot(name, widget=None, tidy=True):
    pump(t=0.5)
    if tidy:
        example_paths()
        app.sendPostedEvents()
    (widget or w).grab().save(os.path.join(OUT, name + ".png"))
    print("saved", name)


assert pump(lambda: z.dev["stage"][0] == "ok" and z.dev["scope"][0] == "ok" and z.position is not None)
shot("zscan-ready", tidy=False)

# the settings column with More settings open, cut into two pictures just under the Start button
z.more_btn.click()
pump(t=0.5)
whole = z.settings_card.grab().toImage()
cut = (z.start_btn.mapTo(z.settings_card, z.start_btn.rect().bottomLeft()).y() + 6) * 2
whole.copy(0, 0, whole.width(), cut).save(os.path.join(OUT, "zscan-settings-main.png"))
whole.copy(0, cut, whole.width(), whole.height() - cut).save(os.path.join(OUT, "zscan-settings-more.png"))
print("saved zscan-settings-main, zscan-settings-more")
z.more_btn.click()

lines, warn = z.start_lines()
dlg = gui.StartDialog(z, lines, FOLDER, warn)
dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
dlg.show()
shot("zscan-start-dialog", dlg, tidy=False)
dlg.close()

z.folder.setText(real_root)
z._changed()
reached, release = threading.Event(), threading.Event()


def hold(s):
    """Runs on the scan's own thread: hold the simulated scan still while its picture is taken."""
    if not reached.is_set() and s.state == "scanning" and s.pass_i == 1 and s.point_i == 8 and s.trace_i == 2:
        reached.set()
        release.wait(30)
        bench.scope.laser_on = False                        # the next trace gets no trigger


z.worker.progress.connect(hold, Qt.ConnectionType.DirectConnection)
z.begin_scan()
assert pump(reached.is_set, 120)
shot("zscan-scanning")
release.set()
assert pump(lambda: z.snap.state == "fault", 120), z.snap
shot("zscan-no-trigger")
w.show_page("stage")
shot("lock-page", tidy=False)
w.show_page("zscan")
bench.scope.laser_on = True
z.scan.retry()
assert pump(lambda: z.snap.state == "done", 120)
z.pts_btn.click()
shot("zscan-done")
z.pts_btn.click()
z.on_new()

w.show_page("scope")
assert pump(lambda: w.windows["scope"] is not None and w.windows["scope"].setup is not None, 10)
pump(t=1.5)
shot("scope-page", tidy=False)
w.show_page("stage")
assert pump(lambda: w.windows["stage"].connected_ok and w.windows["stage"].position is not None, 10)
shot("stage-page", tidy=False)
w.close()
print("done:", OUT)
