#!/usr/bin/env python3
"""Drive the real window against fake_rcd and save a screenshot of each page."""
import json
import os
import sys
import tempfile
import time
import faulthandler; faulthandler.dump_traceback_later(60, exit=True)

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1]
home = tempfile.mkdtemp()
os.environ.update(XDG_CONFIG_HOME=f"{home}/cfg", XDG_CACHE_HOME=f"{home}/cache", XDG_DATA_HOME=f"{home}/data",
                  RCLONE_DESK_INSTANCE="-shots")
os.makedirs(f"{home}/cfg/rclone-desk")
os.makedirs(f"{home}/docs")
now = time.time()
json.dump({"pairs": [
    {"name": "Documents", "local": f"{home}/docs", "remote": "gdrive:Documents", "mode": "bisync",
     "id": "a1", "initialised": True, "last_run": now - 240, "last_ok": True, "last_msg": "Up to date · 12 transferred"},
    {"name": "Photos", "local": f"{home}/docs", "remote": "gdrive:Photos", "mode": "backup", "interval_min": 60,
     "id": "b2", "last_run": now - 7200, "last_ok": False, "last_msg": "googleapi: Error 403: rate limit exceeded"},
    {"name": "Thesis", "local": f"{home}/docs", "remote": "work:Thesis", "mode": "download", "interval_min": 0,
     "id": "c3", "enabled": False},
], "mounts": [{"remote": "gdrive:", "mountpoint": f"{home}/GoogleDrive"}],
   "shares": [{"remote": "gdrive:Films", "kind": "dlna", "port": 8080},
              {"remote": "gdrive:Photos", "kind": "http", "port": 8081, "user": "me", "password": "x"},
              {"remote": "gdrive:Backups", "kind": "restic", "port": 8082, "user": "me", "password": "x"}],
   "settings": {"check_updates": False}}, open(f"{home}/cfg/rclone-desk/state.json", "w"))

wrapper = f"{home}/rclone"
with open(wrapper, "w") as f:
    f.write(f"#!/bin/sh\nshift\nexec {sys.executable} {HERE}/fake_rcd.py \"$@\"\n")
os.chmod(wrapper, 0o755)
os.environ["RCLONE_DESK_RCLONE"] = wrapper
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from PyQt6.QtCore import QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from rclone_desk import app as appmod  # noqa: E402

shots = []


def step():
    wins = [w for w in QApplication.topLevelWidgets() if w.objectName() == "" and hasattr(w, "nav")]
    if not wins:
        QTimer.singleShot(300, step)
        return
    w = wins[0]
    if not shots:
        w.mount = lambda m, quiet=False: None   # don't try to mount
        w.resize(1100, 720)
        w.engine.run("a1")                       # show a live sync
        w._update_available("9.9.9", "")           # show the update banner
    i = len(shots)
    if i < 7:
        w.nav.setCurrentRow(i)
        QTimer.singleShot(2500 if i == 0 else 900, lambda: (w.grab().save(f"{OUT}/page{i}.png"), shots.append(i), step()))
    else:
        w.quitting = True
        w.engine.running.clear()
        QApplication.quit()


from rclone_desk import window as winmod  # noqa: E402
_orig = winmod.MainWindow.on_ready
def _ready(self, v):
    _orig(self, v)
    QTimer.singleShot(800, step)
winmod.MainWindow.on_ready = _ready
sys.exit(appmod.main(["--debug"]))
