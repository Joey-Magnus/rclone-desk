#!/usr/bin/env python3
"""End-to-end: real rclone rcd + SyncEngine against a local "cloud" remote.

Usage: python3 tests/e2e.py /path/to/rclone
Checks every sync mode, excludes, dry-run, resync gating, job progress (patched
job/status) and a FUSE mount. Uses a throwaway RCLONE_CONFIG.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

RCLONE = os.path.abspath(sys.argv[1])
T = tempfile.mkdtemp(prefix="rdesk-e2e-")
os.environ.update(XDG_CONFIG_HOME=f"{T}/cfg", XDG_CACHE_HOME=f"{T}/cache",
                  RCLONE_CONFIG=f"{T}/rclone.conf", RCLONE_DESK_RCLONE=RCLONE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402

from rclone_desk.engine import SyncEngine  # noqa: E402
from rclone_desk.rc import RcClient  # noqa: E402
from rclone_desk.store import Pair, Store  # noqa: E402

app = QCoreApplication(sys.argv)
fails = []


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        fails.append(what)


def wait(pred, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        loop = QEventLoop()
        QTimer.singleShot(100, loop.quit)
        loop.exec()
        if pred():
            return True
    return False


def call(rc, method, params=None):
    box = {}
    rc.call(method, params or {}, lambda r: box.setdefault("ok", r), lambda e: box.setdefault("err", e))
    wait(lambda: box, 30)
    return box


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


rc = RcClient()
store = Store()
eng = SyncEngine(rc, store)
results = {}
progress_seen = {}
eng.finished.connect(lambda pid, ok, msg: results.__setitem__(pid, (ok, msg)))
eng.progress.connect(lambda pid, st: progress_seen.__setitem__(pid, st))
rc.start()
check(wait(lambda: rc.version, 20), f"rcd started ({rc.version})")

cloud = f"{T}/cloud"
os.makedirs(cloud)
r = call(rc, "config/create", {"name": "cloud", "type": "alias", "parameters": {"remote": cloud}})
check("ok" in r, f"config/create alias remote {r.get('err', '')}")
eng.remote_types = {"cloud": "alias"}


def run(pair, **kw):
    results.pop(pair.id, None)
    eng.run(pair.id, **kw)
    ok = wait(lambda: pair.id in results, 120)
    return results.get(pair.id) if ok else (False, "timeout")


# ---- two-way ----------------------------------------------------------------
local = f"{T}/local"
write(f"{local}/a.txt", "A1")
write(f"{local}/sub/b.txt", "B1")
write(f"{local}/junk.tmp", "ignore me")
write(f"{cloud}/docs/c.txt", "C1")
p = Pair(name="docs", local=local, remote="cloud:docs", mode="bisync", interval_min=0)
store.pairs.append(p)
ok, msg = run(p)
check(ok and p.initialised, f"bisync first run (resync) ok: {msg}")
check(os.path.exists(f"{cloud}/docs/a.txt") and os.path.exists(f"{local}/c.txt"), "files copied both ways")
check(not os.path.exists(f"{cloud}/docs/junk.tmp"), "exclude rule *.tmp honoured")

time.sleep(1.1)
write(f"{local}/a.txt", "A2-local")
write(f"{cloud}/docs/new-in-cloud.txt", "N")
os.remove(f"{local}/sub/b.txt")
ok, msg = run(p)
check(ok, f"bisync second run ok: {msg}")
check(open(f"{cloud}/docs/a.txt").read() == "A2-local", "local edit reached cloud")
check(os.path.exists(f"{local}/new-in-cloud.txt"), "cloud add reached local")
check(not os.path.exists(f"{cloud}/docs/sub/b.txt"), "local delete reached cloud")

# conflict: both sides change → newer wins, loser kept numbered
write(f"{cloud}/docs/c.txt", "C-cloud")
time.sleep(1.1)
write(f"{local}/c.txt", "C-local-newer")
ok, msg = run(p)
check(ok, f"bisync conflict run ok: {msg}")
check(open(f"{cloud}/docs/c.txt").read() == "C-local-newer", "conflict: newer copy wins")

# dry run changes nothing
write(f"{local}/dry.txt", "D")
before = p.last_run
ok, msg = run(p, dry=True)
check(ok and not os.path.exists(f"{cloud}/docs/dry.txt") and p.last_run == before, f"dry run changes nothing: {msg}")

# ---- big file for progress (patched job/status progress) --------------------
with open(f"{local}/big.bin", "wb") as f:
    f.write(os.urandom(64 * 2**20))
call(rc, "core/bwlimit", {"rate": "40M"})
eng.run(p.id)
wait(lambda: p.id in eng.running, 10)
jid = eng.running[p.id].jobid if p.id in eng.running else None
st = call(rc, "job/status", {"jobid": jid}).get("ok", {}) if jid else {}
check("progress" in st and isinstance(st["progress"], dict), "patched job/status returns progress while running")
results.pop(p.id, None)
wait(lambda: p.id in results, 120)
call(rc, "core/bwlimit", {"rate": "off"})
check(results.get(p.id, (False,))[0] and os.path.getsize(f"{cloud}/docs/big.bin") == 64 * 2**20, "large file synced")
check(bool(progress_seen.get(p.id, {}).get("totalBytes")), "core/stats progress reached the UI signal")

# ---- one-way modes ---------------------------------------------------------
up_l = f"{T}/up"
write(f"{up_l}/x.txt", "X")
write(f"{cloud}/up/stale.txt", "S")
up = Pair(name="up", local=up_l, remote="cloud:up", mode="upload", interval_min=0)
store.pairs.append(up)
ok, msg = run(up)
check(ok and os.path.exists(f"{cloud}/up/x.txt") and not os.path.exists(f"{cloud}/up/stale.txt"), f"mirror to cloud: {msg}")

dn = Pair(name="dn", local=f"{T}/dn", remote="cloud:up", mode="download", interval_min=0)
store.pairs.append(dn)
ok, msg = run(dn)
check(ok and os.path.exists(f"{T}/dn/x.txt"), f"mirror to computer (creates folder): {msg}")

bk_l = f"{T}/bk"
write(f"{bk_l}/keep.txt", "K")
write(f"{cloud}/bk/cloud-only.txt", "C")
bk = Pair(name="bk", local=bk_l, remote="cloud:bk", mode="backup", interval_min=0)
store.pairs.append(bk)
ok, msg = run(bk)
check(ok and os.path.exists(f"{cloud}/bk/keep.txt") and os.path.exists(f"{cloud}/bk/cloud-only.txt"), f"backup never deletes: {msg}")

# ---- error path: missing local folder ----------------------------------------
bad = Pair(name="bad", local=f"{T}/missing", remote="cloud:x", mode="upload", interval_min=0)
store.pairs.append(bad)
ok, msg = run(bad)
check(not ok and "does not exist" in msg, "missing local folder reported, not crashed")

# ---- scheduler -------------------------------------------------------------
sch = Pair(name="sched", local=up_l, remote="cloud:sched", mode="backup", interval_min=1)
store.pairs.append(sch)
results.pop(sch.id, None)
eng.tick()
check(wait(lambda: sch.id in results, 60) and results[sch.id][0], "scheduler runs a due pair")

# ---- mount ------------------------------------------------------------------
if shutil.which("fusermount3"):
    mp = f"{T}/mnt"
    os.makedirs(mp)
    r = call(rc, "mount/mount", {"fs": "cloud:", "mountPoint": mp, "vfsOpt": {"CacheMode": "full"}})
    check("ok" in r, f"mount/mount {r.get('err', '')}")
    check(wait(lambda: os.path.exists(f"{mp}/up/x.txt"), 10), "mounted files visible")
    lm = call(rc, "mount/listmounts").get("ok", {})
    check(any(m.get("MountPoint") == mp for m in lm.get("mountPoints") or []), "mount/listmounts lists it")
    r = call(rc, "mount/unmount", {"mountPoint": mp})
    check("ok" in r, f"mount/unmount {r.get('err', '')}")
else:
    print("SKIP mount (no fusermount3)")

# ---- OAuth start (no browser, killed after URL appears) ------------------------
fakebin = f"{T}/bin"
os.makedirs(fakebin)
write(f"{fakebin}/xdg-open", "#!/bin/sh\nexit 0\n")
os.chmod(f"{fakebin}/xdg-open", 0o755)
env = dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}")
proc = subprocess.Popen([RCLONE, "config", "create", "gd", "drive", "scope=drive"], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True)
out = ""
end = time.time() + 15
while time.time() < end and "auth?state=" not in out:
    line = proc.stdout.readline()
    if not line:
        break
    out += line
proc.kill()
check("http://127.0.0.1:53682/auth?state=" in out, "config create drive starts OAuth and prints sign-in URL")

rc.stop()
print(f"\n{'ALL PASSED' if not fails else f'{len(fails)} FAILED: ' + '; '.join(fails)}  (logs in {T}/cache)")
sys.exit(1 if fails else 0)
