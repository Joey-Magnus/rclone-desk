#!/usr/bin/env python3
"""Drive the dialogs (off-screen) against a real rclone rcd and local "cloud" folders.

Usage: python3 tests/gui.py /path/to/rclone
Covers what tests/e2e.py cannot reach without widgets: the file browser's Drive
views, copy between accounts, the storage analyzer, the sync-folder options,
share and account dialogs.
"""
import os
import sys
import tempfile
import time

RCLONE = os.path.abspath(sys.argv[1])
T = tempfile.mkdtemp(prefix="rdesk-gui-")
os.environ.update(XDG_CONFIG_HOME=f"{T}/cfg", XDG_CACHE_HOME=f"{T}/cache", XDG_DATA_HOME=f"{T}/data",
                  RCLONE_CONFIG=f"{T}/rclone.conf", RCLONE_DESK_RCLONE=RCLONE, QT_QPA_PLATFORM="offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from PyQt6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from rclone_desk import serve, vault  # noqa: E402
from rclone_desk.accounts import UnionDialog, WrapDialog  # noqa: E402
from rclone_desk.browser import FileBrowser  # noqa: E402
from rclone_desk.dialogs import PairDialog  # noqa: E402
from rclone_desk.rc import RcClient  # noqa: E402
from rclone_desk.store import Pair  # noqa: E402
from rclone_desk.tools import AnalyzerDialog, TransferDialog, folder_sizes  # noqa: E402

app = QApplication(sys.argv[:1])
fails = []
# every confirmation is answered "Yes"; the text is kept so tests can look at it
asked = []
for fn in ("warning", "question", "information", "critical"):
    setattr(QMessageBox, fn, staticmethod(lambda *a, **k: (asked.append(a[2] if len(a) > 2 else ""),
                                                           QMessageBox.StandardButton.Yes)[1]))


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        fails.append(what)


def wait(pred, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        loop = QEventLoop()
        QTimer.singleShot(50, loop.quit)
        loop.exec()
        if pred():
            return True
    return False


def call(method, params=None):
    box = {}
    rc.call(method, params or {}, lambda r: box.setdefault("ok", r), lambda e: box.setdefault("err", e))
    wait(lambda: box, 30)
    return box


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


rc = RcClient()
rc.start()
check(wait(lambda: rc.version, 20), f"rcd started ({rc.version})")
for name in ("one", "two"):
    os.makedirs(f"{T}/{name}")
    call("config/create", {"name": name, "type": "alias", "parameters": {"remote": f"{T}/{name}"}})
write(f"{T}/one/Photos/2025/a.jpg", b"x" * 5000)
write(f"{T}/one/Photos/2026/b.jpg", b"x" * 3000)
write(f"{T}/one/Photos/cover.png", b"x" * 100)
write(f"{T}/one/Docs/report.odt", b"x" * 700)
write(f"{T}/one/top.txt", b"x" * 10)
write(f"{T}/two/Backup/stale.txt", b"old")
remotes = {"one": "alias", "two": "alias", "g": "drive"}

# ---- file browser: Drive views ------------------------------------------------------
br = FileBrowser(rc)
br.show()
br.set_accounts(remotes)
br.account.setCurrentIndex(br.account.findData("one"))
check(wait(lambda: len(br.entries) == 3) and br.fs() == "one:" and br.mode() == "" and not br.view.isVisible(),
      f"browser lists a normal account, no Drive views offered: {[e['Name'] for e in br.entries]}")
check(br.b_upload.isVisible() and not br.b_restore.isVisible() and not br.b_copy_mine.isVisible(),
      "normal view shows upload, hides trash and shared buttons")
br.account.blockSignals(True)
br.view.blockSignals(True)                      # no real Google account here: look at the state only
br.account.setCurrentIndex(br.account.findData("g"))
br.view.setCurrentIndex(br.view.findData("trash"))
br._sel_changed()
check(br.fs() == "g,trashed_only=true:" and br.b_restore.isVisible() and br.b_all_trash.isVisible()
      and not br.b_upload.isVisible() and not br.b_delete.isVisible() and not br.b_rename.isVisible(),
      f"trash view: {br.fs()} with put-back, without upload/delete/rename")
br.view.setCurrentIndex(br.view.findData("shared"))
br._sel_changed()
check(br.fs() == "g,shared_with_me=true:" and br.b_copy_mine.isVisible() and not br.b_restore.isVisible()
      and not br.b_upload.isVisible(), f"shared view: {br.fs()} with copy-to-my-Drive")
sent = []
orig_call = rc.call
rc.call = lambda m, p=None, ok=None, err=None, quiet=False: sent.append((m, p)) or orig_call(m, p, ok, err, quiet)
br.view.setCurrentIndex(br.view.findData("trash"))
br.path = "Old/Stuff"
br.restore()
m, p = next(((m, p) for m, p in sent if m == "backend/command"), (None, {}))
check(p.get("command") == "untrash" and p.get("fs") == "g:" and p.get("arg") == ["Old/Stuff"] and p.get("_async") is True
      and "Old/Stuff" in asked[-1], f"put back sends untrash for the shown folder after asking: {p}")
rc.call = orig_call
wait(lambda: br.jobs == 0, 15)
br.view.setCurrentIndex(0)
br.account.blockSignals(False)
br.view.blockSignals(False)
br.hide()

# ---- storage analyzer ----------------------------------------------------------------
totals, children = folder_sizes([{"Path": "a/b/x", "Size": 5}, {"Path": "a/y", "Size": 2}, {"Path": "z", "Size": -1}])
check(totals == {"": [7, 3], "a": [7, 2], "a/b": [5, 1]} and children[""] == {"a"} and children["a"] == {"a/b"},
      f"folder sizes add up, unknown sizes count as 0: {totals}")
an = AnalyzerDialog(rc, "one")
an.show()
check(wait(lambda: an.tabs.isEnabled(), 30) and an.totals[""] == [8810, 5], f"analyzer measured the account: {an.totals.get('')}")
rows = an.rows("")
check([(r[0], r[2], r[3]) for r in rows] == [("Photos", 8100, 3), ("Docs", 700, 1), ("(files directly in this folder)", 10, 1)],
      f"analyzer orders folders by size: {[(r[0], r[2]) for r in rows]}")
an._show("Photos")
check(an.tbl.item(0, 0).text() == "2025" and an.tbl.item(0, 1).text().startswith("4.9") and an.up.isEnabled()
      and an.big.item(0, 0).text() == "Photos/2025/a.jpg", "analyzer drills into a folder and lists the largest files")
an.reject()
an2 = AnalyzerDialog(rc, "one", "Photos")
check(wait(lambda: an2.tabs.isEnabled(), 30) and an2.totals[""] == [8100, 3] and "2025" in an2.children[""],
      f"analyzer can start from a sub-folder: {an2.totals.get('')}")
an2.reject()

# ---- copy between accounts -------------------------------------------------------------
td = TransferDialog(rc, {"one": "alias", "two": "alias"}, "one")
td.show()
td.src_path.setText("Photos")
td.dst_acct.setCurrentIndex(td.dst_acct.findData("one"))
td.dst_path.setText("Photos/inside")
asked.clear()
td._start(False)
check(td.handle is None and asked and "different folder" in asked[-1], "refuses a destination inside the source")
td.dst_acct.setCurrentIndex(td.dst_acct.findData("two"))
td.dst_path.setText("Backup")
td._start(True)
check(wait(lambda: td.handle is None, 30) and "3 file(s)" in td.status.text() and "would be copied" in td.status.text()
      and not os.path.exists(f"{T}/two/Backup/cover.png"), f"preview counts and changes nothing: {td.status.text()}")
td._start(False)
check(wait(lambda: td.handle is None, 30) and td.status.text().startswith("Done") and os.path.exists(f"{T}/two/Backup/2025/a.jpg")
      and os.path.exists(f"{T}/two/Backup/stale.txt"), f"copy adds files and deletes nothing: {td.status.text()}")
td.mode.setCurrentIndex(td.mode.findData("sync/sync"))
asked.clear()
td._start(False)
check(wait(lambda: td.handle is None, 30) and asked and "delete files" in asked[0] and not os.path.exists(f"{T}/two/Backup/stale.txt")
      and "1 deleted" in td.status.text(), f"mirror asks first, then deletes the extra file: {td.status.text()}")
td.mode.setCurrentIndex(td.mode.findData("sync/move"))
td.src_path.setText("Docs")
td.dst_path.setText("Moved")
td._start(False)
check(wait(lambda: td.handle is None, 30) and os.path.exists(f"{T}/two/Moved/report.odt") and not os.path.exists(f"{T}/one/Docs"),
      f"move removes the source folder: {td.status.text()}")
td.src_acct.setCurrentIndex(td.src_acct.findData("two"))
td.src_path.setText("NoSuchFolder")
td.dst_path.setText("X")
td.mode.setCurrentIndex(0)
td._start(False)
check(wait(lambda: td.handle is None, 30) and td.status.text().startswith("Failed") and td.b_start.isEnabled(),
      f"a failing transfer says why: {td.status.text()[:90]}")
td.reject()

# ---- sync-folder dialog ------------------------------------------------------------------
os.makedirs(f"{T}/local")
pd = PairDialog(rc, remotes)
pd.show()
pd.local.setText(f"{T}/local")
pd.account.setCurrentIndex(pd.account.findData("g"))
pd.rpath.setText("Team/Plans")
for b in pd.mode_group.buttons():
    b.setChecked(b.property("mode") == "download")
check(pd.shared.isVisible() and pd.shared.isEnabled() and not pd.conflict.isEnabled(), "shared-with-me option offered for Drive downloads")
pd.shared.setChecked(True)
pd.max_size.setValue(2048)
pd.max_age.setValue(365)
pd.checksum.setChecked(True)
pd.track_renames.setChecked(True)
pd._save()
p = pd.result_pair
check((p.shared_with_me, p.max_size_mb, p.max_age_days, p.checksum, p.track_renames, p.mode, p.remote)
      == (True, 2048, 365, True, True, "download", "g:Team/Plans"), f"new options are saved: {p}")
pd2 = PairDialog(rc, remotes, Pair(name="x", local=f"{T}/local", remote="one:Photos", mode="bisync", initialised=True))
pd2.show()
check(not pd2.shared.isVisible() and pd2.conflict.isEnabled(), "shared-with-me hidden for other services")
pd2._save()
check(pd2.result_pair.initialised, "saving without changes keeps a two-way sync initialised")
pd3 = PairDialog(rc, remotes, pd2.result_pair)
pd3.max_size.setValue(100)
pd3._save()
check(not pd3.result_pair.initialised and pd3.result_pair.max_size_mb == 100, "changing a size limit makes two-way sync compare afresh")
pd4 = PairDialog(rc, remotes, p)
for b in pd4.mode_group.buttons():
    b.setChecked(b.property("mode") == "bisync")
pd4._save()
check(not pd4.result_pair.shared_with_me, "shared-with-me is dropped when the mode is not Mirror to computer")

# ---- share dialog ---------------------------------------------------------------------------
sd = serve.ShareDialog({"one": "alias"}, {8080})
sd.show()
check(sd.port.value() == 8081 and [sd.kind.itemData(i) for i in range(sd.kind.count())]
      == ["http", "webdav", "dlna", "sftp", "ftp", "s3", "nfs", "restic"], "share dialog offers every kind and a free port")
state = {}
for i in range(sd.kind.count()):
    sd.kind.setCurrentIndex(i)
    state[sd.kind.currentData()] = (sd.pw.isEnabled(), sd.writable.isEnabled(), sd.writable.isChecked())
check(state["http"] == (True, False, False) and state["dlna"] == (False, False, False) and state["nfs"][0] is False
      and state["restic"] == (True, False, True) and state["sftp"][:2] == (True, True), f"per-kind options: {state}")
sd.kind.setCurrentIndex(sd.kind.findData("s3"))
asked.clear()
sd._ok()
check(not hasattr(sd, "result_share") and "access key" in asked[-1], "S3 share insists on a key")
sd.kind.setCurrentIndex(sd.kind.findData("webdav"))
sd.writable.setChecked(True)
asked.clear()
sd._ok()
sh = sd.result_share
check(sh.writable and "change and delete" in asked[-1] and serve.start_params(sh)["vfsOpt"] == {"ReadOnly": False},
      "writable share without password warns that anyone can change files")
urls = {k: serve.share_url(type(sh)(remote="one:", kind=k, port=9000, user="me", password="pw")) for k in serve.KINDS}
check(urls["sftp"].startswith("sftp://me@") and urls["ftp"].startswith("ftp://") and "mountport=9000" in urls["nfs"]
      and urls["restic"].startswith("restic -r rest:http://me:") and "pw" not in "".join(urls.values()),
      "each share kind shows how to reach it, without the password")

# ---- account dialogs ------------------------------------------------------------------------
ud = UnionDialog(rc, {"one": "alias", "two": "alias"})
ud.show()
asked.clear()
ud._go()
check(not ud.created and "at least two" in asked[-1], "combined storage needs two accounts")
for i in range(ud.list.count()):
    ud.list.item(i).setCheckState(Qt.CheckState.Checked)
ud._go()
check(wait(lambda: ud.created == "pool", 10), "combined storage created")
ls = [e["Name"] for e in call("operations/list", {"fs": "pool:", "remote": ""}).get("ok", {}).get("list", [])]
check({"Photos", "Backup", "Moved"} <= set(ls), f"it shows the folders of both accounts: {ls}")
wd = WrapDialog(rc, "chunker", {"one": "alias", "two": "alias", "pool": "union"})
wd.show()
wd.size.setValue(1)
wd._go()
check(wait(lambda: wd.created == "big", 10), "split-files account created")
dump = call("config/dump").get("ok", {})
check(dump.get("big") == {"type": "chunker", "remote": "one:Chunked", "chunk_size": "1M"}
      and dump.get("pool", {}).get("upstreams") == "one: two:", f"saved settings: {dump.get('big')} {dump.get('pool')}")
wc = WrapDialog(rc, "compress", {"one": "alias"})
wc.show()
wc._go()
check(wait(lambda: wc.created == "packed", 10), "compressed folder created")

# ---- password dialog ------------------------------------------------------------------------
vd = vault.SetPasswordDialog()
vd.show()
vd.pw1.setText("short")
vd.pw2.setText("short")
asked.clear()
vd._ok()
check(vd.result() == 0 and asked, "password dialog refuses a short password")
vd.pw1.setText("long enough pw")
vd.pw2.setText("long enough pX")
vd._ok()
check(vd.result() == 0, "password dialog refuses a mismatch")
vd.pw2.setText("long enough pw")
vd._ok()
check(vd.result() == 1 and vd.password() == "long enough pw", "password dialog accepts a good password")
check(vd.remember.isVisible() == bool(vault.keyring_tool()), "keyring option only shown when a keyring tool exists")

rc.stop()
print(f"\n{'ALL PASSED' if not fails else f'{len(fails)} FAILED: ' + '; '.join(fails)}  (logs in {T}/cache)")
sys.exit(1 if fails else 0)
