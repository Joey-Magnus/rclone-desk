#!/usr/bin/env python3
"""A newer launch replaces an older running copy, and a running copy restarts
itself when a newer version appears on disk.

Usage: python3 tests/instance.py /path/to/rclone
"""
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

RCLONE = os.path.abspath(sys.argv[1])
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
T = tempfile.mkdtemp(prefix="rdesk-inst-")
shutil.copytree(os.path.join(SRC, "rclone_desk"), f"{T}/lib/rclone_desk")
env = dict(os.environ, XDG_CONFIG_HOME=f"{T}/cfg", XDG_CACHE_HOME=f"{T}/cache", XDG_DATA_HOME=f"{T}/data",
           RCLONE_CONFIG=f"{T}/rclone.conf", RCLONE_DESK_RCLONE=RCLONE, RCLONE_DESK_INSTANCE="-insttest",
           QT_QPA_PLATFORM="offscreen")
os.makedirs(f"{T}/cfg/rclone-desk")
open(f"{T}/cfg/rclone-desk/state.json", "w").write('{"settings": {"check_updates": false}}')
LOG = f"{T}/cache/rclone-desk/rclone-desk.log"
fails = []


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        fails.append(what)


def launch(version=None):
    pre = f"from rclone_desk import paths; paths.VERSION={version!r}; " if version else ""
    code = f'import sys; sys.path.insert(0, "{T}/lib"); {pre}from rclone_desk.app import main; sys.exit(main())'
    return subprocess.Popen([sys.executable, "-I", "-c", code, "--minimized"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def log():
    return open(LOG).read() if os.path.exists(LOG) else ""


def wait(pred, t=40):
    end = time.time() + t
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.3)
    return False


cur = re.search(r'VERSION = "([^"]+)"', open(f"{T}/lib/rclone_desk/paths.py").read()).group(1)
old = launch("1.1.1")                      # behaves like a copy left in the tray
check(wait(lambda: "rcd ready" in log()), "old copy started")
new = launch()
check(wait(lambda: old.poll() is not None, 30), "new launch made the old copy exit")
check(wait(lambda: log().count("rcd ready") == 2) and new.poll() is None, "new copy took over and is running")
check("replacing older running instance 1.1.1" in log(), "replacement is logged with the old version")
third = launch()
check(wait(lambda: third.poll() == 0, 10) and new.poll() is None and "already running" in log(),
      "same-version launch only raises the running copy")

# upgrade on disk: the running copy restarts into it by itself (checks once a minute)
p = f"{T}/lib/rclone_desk/paths.py"
text = open(p).read().replace(f'VERSION = "{cur}"', 'VERSION = "99.0.0"')
open(p, "w").write(text)
check(wait(lambda: "starting Rclone Desk 99.0.0" in log(), 80), "running copy restarted into the newer installed version")
check(wait(lambda: log().count("rcd ready") == 3, 30) and new.poll() is None, "restarted copy is up (same process id)")
new.send_signal(signal.SIGTERM)
check(wait(lambda: new.poll() is not None, 25), "clean exit on SIGTERM")
print(f"\n{'ALL PASSED' if not fails else str(len(fails)) + ' FAILED: ' + '; '.join(fails)}  (log {LOG})")
sys.exit(1 if fails else 0)
