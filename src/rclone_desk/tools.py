"""Per-folder and per-account tools: choose folders, archive/restore, verify, duplicates."""
from __future__ import annotations

import logging
import os
import shutil
import time

from PyQt6.QtCore import QProcess, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                             QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar,
                             QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QToolButton,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .engine import STAMP, SyncEngine
from .rc import RcClient, run_job
from .store import Pair
from .widgets import heading, human_bytes, icon, muted

log = logging.getLogger("rclone-desk.tools")

PATH, PLACEHOLDER = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1


# --------------------------------------------------------------------------
class FolderSelectDialog(QDialog):
    """Tick the cloud folders to sync; everything else is left alone."""

    def __init__(self, rc: RcClient, remote: str, base: str, unselected: list[str], parent=None):
        super().__init__(parent)
        self.rc, self.remote, self.base = rc, remote, base.strip("/")
        self.unsel = set(unselected)
        self.setWindowTitle("Choose folders to sync")
        self.resize(520, 600)
        lay = QVBoxLayout(self)
        where = f"{remote}:{self.base}" if self.base else f"{remote}: (everything)"
        lay.addWidget(muted(f"Folders in {where}. Untick a folder to leave it out. Files already on this "
                            "computer stay where they are; they just stop syncing."))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.itemChanged.connect(self._changed)
        lay.addWidget(self.tree)
        self.root = QTreeWidgetItem(self.tree, ["All folders"])
        self.root.setIcon(0, icon("folder-cloud", "folder-remote", "folder"))
        self.root.setData(0, PATH, "")
        self._placeholder(self.root)
        self.root.setExpanded(True)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _placeholder(self, item):
        ph = QTreeWidgetItem(item, ["Loading…"])
        ph.setData(0, PLACEHOLDER, True)

    def _expand(self, item):
        if item.childCount() != 1 or not item.child(0).data(0, PLACEHOLDER):
            return
        rel = item.data(0, PATH)
        full = "/".join(x for x in (self.base, rel) if x)

        def ok(res):
            item.takeChildren()
            self.tree.blockSignals(True)
            for e in sorted(res.get("list", []), key=lambda e: e["Name"].lower()):
                child_rel = f"{rel}/{e['Name']}".strip("/")
                c = QTreeWidgetItem(item, [e["Name"]])
                c.setIcon(0, icon("folder"))
                c.setData(0, PATH, child_rel)
                c.setCheckState(0, Qt.CheckState.Unchecked if child_rel in self.unsel else Qt.CheckState.Checked)
                self._placeholder(c)
            self.tree.blockSignals(False)
            if not item.childCount():
                QTreeWidgetItem(item, ["(no folders)"]).setDisabled(True)

        def err(e):
            item.takeChildren()
            QTreeWidgetItem(item, [f"Error: {e}"]).setDisabled(True)

        self.rc.call("operations/list", {"fs": f"{self.remote}:", "remote": full, "opt": {"dirsOnly": True}}, ok, err)

    def _changed(self, item, _col):
        rel = item.data(0, PATH)
        if not rel:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self.unsel.discard(rel)
        else:
            self.unsel.add(rel)
            item.setExpanded(False)

    def result_unselected(self) -> list[str]:
        """Unticked folders, without those already inside another unticked one."""
        out = []
        for p in sorted(self.unsel):
            if not any(p.startswith(q + "/") for q in self.unsel):
                out.append(p)
        return out


# --------------------------------------------------------------------------
def stamp_label(stamp: str) -> str:
    try:
        return time.strftime("%d %b %Y %H:%M", time.strptime(stamp, STAMP))
    except ValueError:
        return stamp


class ArchiveDialog(QDialog):
    """Files a sync replaced or deleted, kept so they can be brought back."""

    def __init__(self, rc: RcClient, engine: SyncEngine, pair: Pair, keep_days: int, parent=None):
        super().__init__(parent)
        self.rc, self.engine, self.pair = rc, engine, pair
        self.acct = pair.remote.partition(":")[0]
        self.setWindowTitle(f"Replaced and deleted files: {pair.name}")
        self.resize(820, 560)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Replaced and deleted files", 1.3))
        keep = f"for {keep_days} days" if keep_days else "until you empty this list"
        lay.addWidget(muted(f"When a sync overwrites or deletes a file, the old copy is kept here {keep}. "
                            "“Cloud” copies are stored in the folder "
                            f"“.rclone-desk-archive” at the top of “{self.acct}”."))
        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["Replaced on", "Old copy kept", "File", "Size"])
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl.verticalHeader().hide()
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl.setShowGrid(False)
        self.tbl.setSortingEnabled(True)
        lay.addWidget(self.tbl, 1)
        self.status = muted("Loading…")
        lay.addWidget(self.status)
        row = QHBoxLayout()
        self.restore_btn = QPushButton(icon("edit-undo", "document-revert"), "Put back")
        self.restore_btn.setToolTip("Copy the old version back to where it was")
        self.restore_btn.clicked.connect(self._restore)
        self.save_btn = QPushButton(icon("document-save-as"), "Save a copy…")
        self.save_btn.clicked.connect(self._save_copy)
        empty = QPushButton(icon("edit-delete", "trash-empty"), "Empty…")
        empty.clicked.connect(self._empty)
        for b in (self.restore_btn, self.save_btn):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(empty)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self.rows: list[dict] = []
        self._load()

    def _load(self):
        self.rows = []
        root = self.engine.local_archive(self.pair)
        for stamp in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            base = os.path.join(root, stamp)
            for d, _dirs, files in os.walk(base):
                for f in files:
                    full = os.path.join(d, f)
                    self.rows.append({"stamp": stamp, "side": "local", "rel": os.path.relpath(full, base),
                                      "size": os.path.getsize(full), "src": full})
        self._fill()
        arch = self.engine.cloud_archive(self.pair)

        def ok(res):
            for e in res.get("list") or []:
                if e.get("IsDir"):
                    continue
                stamp, _, rel = e["Path"][len(arch) + 1:].partition("/")
                self.rows.append({"stamp": stamp, "side": "cloud", "rel": rel, "size": e.get("Size", 0), "src": e["Path"]})
            self._fill(done=True)

        def err(e):
            # a missing folder just means nothing was archived in the cloud yet
            if "not found" not in e.lower():
                log.error("archive list failed for %s: %s", self.pair.name, e)
                self.status.setText(f"Could not read the cloud archive: {e[:200]}")
            self._fill(done=True, keep_status="not found" not in e.lower())

        self.rc.call("operations/list", {"fs": f"{self.acct}:", "remote": arch, "opt": {"recurse": True}}, ok, err, quiet=True)

    def _fill(self, done=False, keep_status=False):
        self.tbl.setSortingEnabled(False)
        self.tbl.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            vals = [stamp_label(r["stamp"]), "This computer" if r["side"] == "local" else "Cloud",
                    r["rel"], human_bytes(r["size"])]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.ItemDataRole.UserRole, i)
                self.tbl.setItem(i, j, it)
        self.tbl.setSortingEnabled(True)
        self.tbl.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        if done and not keep_status:
            self.status.setText(f"{len(self.rows)} file(s)" if self.rows else
                                "Nothing here yet. Old copies appear after a sync replaces or deletes a file.")

    def _current(self) -> dict | None:
        it = self.tbl.item(self.tbl.currentRow(), 0)
        if it is None:
            QMessageBox.information(self, "Choose a file", "Select a file in the list first.")
            return None
        return self.rows[it.data(Qt.ItemDataRole.UserRole)]

    def _restore(self):
        r = self._current()
        if not r:
            return
        where = "this computer" if r["side"] == "local" else "the cloud"
        if QMessageBox.question(self, "Put back", f"Copy this old version of “{r['rel']}” back to {where}?\n\n"
                                "If a file with that name exists there now it is replaced, and the next sync "
                                "carries the change to the other side.") != QMessageBox.StandardButton.Yes:
            return
        if r["side"] == "local":
            dst = os.path.join(self.pair.local, r["rel"])
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(r["src"], dst)
                os.utime(dst)     # newer than the copy that replaced it, so the sync keeps it
                self.status.setText(f"Put back: {dst}")
            except OSError as e:
                log.error("restore %s failed: %s", r["src"], e)
                QMessageBox.warning(self, "Put back", str(e))
            return
        self.status.setText("Copying…")
        self.rc.call("operations/copyfile",
                     {"srcFs": f"{self.acct}:", "srcRemote": r["src"],
                      "dstFs": self.pair.remote, "dstRemote": r["rel"]},
                     lambda _r: self.status.setText(f"Put back in the cloud: {r['rel']}"),
                     lambda e: (self.status.setText(""), QMessageBox.warning(self, "Put back", e[:500])))

    def _save_copy(self):
        r = self._current()
        if not r:
            return
        d = QFileDialog.getExistingDirectory(self, "Save a copy in", os.path.expanduser("~"))
        if not d:
            return
        name = os.path.basename(r["rel"])
        if r["side"] == "local":
            try:
                shutil.copy2(r["src"], os.path.join(d, name))
                self.status.setText(f"Saved {os.path.join(d, name)}")
            except OSError as e:
                QMessageBox.warning(self, "Save a copy", str(e))
            return
        self.status.setText("Downloading…")
        self.rc.call("operations/copyfile", {"srcFs": f"{self.acct}:", "srcRemote": r["src"], "dstFs": d, "dstRemote": name},
                     lambda _r: self.status.setText(f"Saved {os.path.join(d, name)}"),
                     lambda e: (self.status.setText(""), QMessageBox.warning(self, "Save a copy", e[:500])))

    def _empty(self):
        if QMessageBox.warning(self, "Empty the archive",
                               f"Permanently delete all {len(self.rows)} kept old copies for “{self.pair.name}”, "
                               "on this computer and in the cloud?\n\nYour current files are not touched. "
                               "This cannot be undone.",
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel) \
                != QMessageBox.StandardButton.Yes:
            return
        shutil.rmtree(self.engine.local_archive(self.pair), ignore_errors=True)
        self.rc.call("operations/purge", {"fs": f"{self.acct}:", "remote": self.engine.cloud_archive(self.pair)},
                     lambda _r: self._load(), lambda _e: self._load(), quiet=True)


# --------------------------------------------------------------------------
class VerifyDialog(QDialog):
    """Compare both sides by checksum without changing anything."""

    def __init__(self, rc: RcClient, engine: SyncEngine, pair: Pair, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Verify: {pair.name}")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        self.head = heading("Comparing both sides…", 1.3)
        lay.addWidget(self.head)
        self.info = muted("Every file's size and checksum is compared. Nothing is changed. "
                          "Large folders can take a while.")
        lay.addWidget(self.info)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        one_way = pair.mode == "backup"
        src, dst = (engine.remote_spec(pair), pair.local) if pair.mode == "download" else (pair.local, engine.remote_spec(pair))
        self.names = ("the cloud", "this computer") if pair.mode == "download" else ("this computer", "the cloud")
        params = {"srcFs": src, "dstFs": dst, "oneWay": one_way, "_filter": engine.filters(pair)}
        log.info("verify %s: %s vs %s", pair.name, src, dst)
        self.job = run_job(rc, "operations/check", params, self._done, self._failed)

    def _list(self, title, lines):
        if not lines:
            return
        box = QPlainTextEdit("\n".join(lines))
        box.setReadOnly(True)
        self.tabs.addTab(box, f"{title} ({len(lines)})")

    def _done(self, out):
        differ, miss_src, miss_dst, errs = (out.get(k) or [] for k in ("differ", "missingOnSrc", "missingOnDst", "error"))
        n = len(differ) + len(miss_src) + len(miss_dst) + len(errs)
        log.info("verify finished: %s; differ=%d missingOnSrc=%d missingOnDst=%d errors=%d",
                 out.get("status"), len(differ), len(miss_src), len(miss_dst), len(errs))
        self.head.setText("Both sides match ✔" if n == 0 else f"{n} file(s) do not match")
        hash_note = f" Compared with {out['hashType']} checksums." if out.get("hashType") else " Compared by size (no shared checksum type)."
        self.info.setText(("Every file is the same on both sides." if n == 0 else
                           "Run “Sync now” to bring them in line, then verify again.") + hash_note)
        self._list("Different content", differ)
        self._list(f"Missing on {self.names[0]}", miss_src)
        self._list(f"Missing in {self.names[1]}" if self.names[1] == "the cloud" else f"Missing on {self.names[1]}", miss_dst)
        self._list("Could not be read", errs)
        self.tabs.setVisible(n > 0)
        self.job = None
        self.bb.setStandardButtons(QDialogButtonBox.StandardButton.Close)

    def _failed(self, e):
        # operations/check reports "N differences found" as an error but still
        # only after logging each one; point at the log for the list.
        log.error("verify failed: %s", e)
        self.head.setText("Verify could not finish")
        self.info.setText(e[:600])
        self.tabs.hide()
        self.job = None
        self.bb.setStandardButtons(QDialogButtonBox.StandardButton.Close)

    def reject(self):
        if self.job:
            self.job.stop()
        super().reject()


# --------------------------------------------------------------------------
class DedupeDialog(QDialog):
    """Find files that share a name in one folder (Google Drive allows this)."""

    def __init__(self, rc: RcClient, name: str, parent=None):
        super().__init__(parent)
        self.rc, self.name = rc, name
        self.setWindowTitle(f"Duplicate names in {name}")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        self.head = heading("Looking for duplicates…", 1.3)
        lay.addWidget(self.head)
        lay.addWidget(muted("Google Drive lets two files in one folder share a name. That confuses syncing, "
                            "because a computer folder can only hold one of them."))
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        lay.addWidget(self.out, 1)
        row = QHBoxLayout()
        self.fix = QPushButton(icon("edit-rename"), "Rename duplicates")
        self.fix.setToolTip("Adds -1, -2… to the extra copies. Nothing is deleted.")
        self.fix.setEnabled(False)
        self.fix.clicked.connect(lambda: self._run("rename"))
        row.addWidget(self.fix)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self.proc: QProcess | None = None
        self._run("list")

    def _run(self, mode):
        self.fix.setEnabled(False)
        self.out.clear()
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(
            lambda: self.out.appendPlainText(bytes(self.proc.readAllStandardOutput()).decode(errors="replace").rstrip()))
        self.proc.finished.connect(lambda code, _s: self._done(mode, code))
        log.info("dedupe %s on %s:", mode, self.name)
        self.proc.setProcessEnvironment(self.rc.child_env())
        self.proc.start(self.rc.binary, ["dedupe", "--dedupe-mode", mode, "--by-hash=false", f"{self.name}:"])

    def _done(self, mode, code):
        text = self.out.toPlainText().strip()
        if code != 0:
            log.error("dedupe %s failed (%s): %s", mode, code, text[-1000:])
            self.head.setText("Could not check for duplicates")
        elif mode == "list":
            self.head.setText("Duplicate names found" if text else "No duplicate names ✔")
            self.fix.setEnabled(bool(text))
        else:
            self.head.setText("Duplicates renamed")

    def reject(self):
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(2000)
        super().reject()


# --------------------------------------------------------------------------
TRANSFER_MODES = [
    ("sync/copy", "Copy", "Files are added and updated in the destination. Nothing is deleted anywhere."),
    ("sync/move", "Move", "Files are copied to the destination, then removed from the source."),
    ("sync/sync", "Mirror", "The destination is made identical to the source. Files that exist only in the "
                            "destination are deleted there."),
]


class TransferDialog(QDialog):
    """Copy, move or mirror a folder from one account to another (or within one)."""

    def __init__(self, rc: RcClient, remotes: dict[str, str], start_account: str = "", parent=None):
        super().__init__(parent)
        self.rc = rc
        self.handle = None
        self.group = ""
        self.dry = False
        self.setWindowTitle("Copy between accounts")
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Copy between accounts", 1.3))
        lay.addWidget(muted("Send a folder straight from one cloud account to another. Where both ends are the same "
                            "service the provider copies it itself; otherwise the data passes through this computer "
                            "without being saved here."))
        form = QFormLayout()
        self.src_acct, self.src_path = self._end(form, "From", remotes, start_account)
        self.dst_acct, self.dst_path = self._end(form, "To", remotes, "")
        self.mode = QComboBox()
        for method, label, _d in TRANSFER_MODES:
            self.mode.addItem(label, method)
        form.addRow("What to do", self.mode)
        self.mode_help = muted("")
        form.addRow(self.mode_help)
        lay.addLayout(form)
        self.mode.currentIndexChanged.connect(lambda i: self.mode_help.setText(TRANSFER_MODES[i][2]))
        self.mode_help.setText(TRANSFER_MODES[0][2])
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.hide()
        lay.addWidget(self.bar)
        self.status = muted("")
        lay.addWidget(self.status)
        row = QHBoxLayout()
        self.b_preview = QPushButton(icon("view-preview", "document-preview"), "Preview")
        self.b_preview.setToolTip("Count what would be copied and deleted, without changing anything")
        self.b_preview.clicked.connect(lambda: self._start(True))
        self.b_start = QPushButton(icon("media-playback-start"), "Start")
        self.b_start.clicked.connect(lambda: self._start(False))
        self.b_stop = QPushButton(icon("media-playback-stop"), "Stop")
        self.b_stop.clicked.connect(self._stop)
        self.b_stop.setEnabled(False)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for b in (self.b_preview, self.b_start, self.b_stop):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self.timer = QTimer(self, interval=1000, timeout=self._poll)

    def _end(self, form, label, remotes, current):
        acct = QComboBox()
        for n in sorted(remotes):
            acct.addItem(n, n)
        if current:
            acct.setCurrentIndex(max(0, acct.findData(current)))
        path = QLineEdit()
        path.setPlaceholderText("folder, empty = everything")
        pick = QPushButton(icon("folder-open"), "Browse…")

        def browse():
            from .dialogs import RemoteFolderDialog
            if acct.currentData():
                d = RemoteFolderDialog(self.rc, acct.currentData(), path.text(), self)
                if d.exec():
                    path.setText(d.path())

        pick.clicked.connect(browse)
        row = QHBoxLayout()
        row.addWidget(acct, 1)
        row.addWidget(QLabel(":"))
        row.addWidget(path, 2)
        row.addWidget(pick)
        form.addRow(label, row)
        return acct, path

    def ends(self) -> tuple[str, str]:
        return (f"{self.src_acct.currentData()}:{self.src_path.text().strip().strip('/')}",
                f"{self.dst_acct.currentData()}:{self.dst_path.text().strip().strip('/')}")

    def _start(self, dry: bool):
        src, dst = self.ends()
        method = self.mode.currentData()
        if not self.src_acct.currentData() or not self.dst_acct.currentData():
            return
        (sa, sp), (da, dp) = src.split(":", 1), dst.split(":", 1)
        if sa == da and (sp == "" or (dp + "/").startswith(sp + "/")):
            QMessageBox.warning(self, "Folders", "The destination must be a different folder, and not inside the "
                                                 "source folder.")
            return
        if not dry and method != "sync/copy":
            what = ("delete files that exist only in the destination" if method == "sync/sync"
                    else "remove the files from the source once they are copied")
            if QMessageBox.warning(self, self.mode.currentText(),
                                   f"{self.mode.currentText()} {src} → {dst}?\n\nThis will {what}. "
                                   "Use Preview first to see the numbers.",
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel) \
                    != QMessageBox.StandardButton.Yes:
                return
        self.dry = dry
        self.group = f"transfer-{int(time.time() * 1000)}"
        params = {"srcFs": src, "dstFs": dst, "createEmptySrcDirs": True, "_group": self.group}
        if method == "sync/move":
            params["deleteEmptySrcDirs"] = True
        if dry:
            params["_config"] = {"DryRun": True}
        log.info("transfer %s %s -> %s (dry=%s)", method, src, dst, dry)
        self._busy(True)
        self.status.setText("Counting…" if dry else "Starting…")
        self.handle = run_job(self.rc, method, params, lambda _o: self._ended(None), lambda e: self._ended(e or "failed"))
        self.timer.start()

    def _busy(self, on: bool):
        for w in (self.b_preview, self.b_start, self.src_acct, self.src_path, self.dst_acct, self.dst_path, self.mode):
            w.setEnabled(not on)
        self.b_stop.setEnabled(on)
        self.bar.setVisible(on and not self.dry)
        self.bar.setValue(0)

    def _poll(self):
        def st(s):
            total, done = s.get("totalBytes") or 0, s.get("bytes") or 0
            if total:
                self.bar.setValue(int(done / total * 1000))
            eta = s.get("eta")
            self.status.setText(
                f"{human_bytes(done)} of {human_bytes(total)} · {human_bytes(s.get('speed') or 0)}/s"
                + (f" · about {int(eta) // 60} min left" if eta else "") + f" · {s.get('transfers', 0)} file(s) done")
        if not self.dry:
            self.rc.call("core/stats", {"group": self.group}, st, quiet=True)

    def _ended(self, err):
        self.timer.stop()
        group, dry, stopped = self.group, self.dry, bool(self.handle and self.handle.stopped)
        self.handle = None

        def final(s):
            s = s or {}
            n, dels, errs = s.get("transfers", 0), s.get("deletes", 0), s.get("errors", 0)
            self.rc.call("core/stats-delete", {"group": group}, quiet=True)
            self._busy(False)
            if err:
                log.error("transfer failed after %s file(s), %s error(s): %s", n, errs, err)
                self.status.setText(("Stopped" if stopped else "Failed") + f" after {n} file(s): {err[:300]}")
            elif dry:
                self.status.setText(f"Preview: {n} file(s) ({human_bytes(s.get('bytes') or 0)}) would be copied, "
                                    f"{dels} would be deleted. Nothing was changed.")
            else:
                log.info("transfer finished: %s file(s), %s deleted", n, dels)
                self.status.setText(f"Done ✔ {n} file(s) copied ({human_bytes(s.get('bytes') or 0)})"
                                    + (f", {dels} deleted" if dels else ""))

        self.rc.call("core/stats", {"group": group}, final, lambda _e: final(None), quiet=True)

    def _stop(self):
        if self.handle:
            self.handle.stop()
            self.status.setText("Stopping…")

    def reject(self):
        if self.handle:
            if QMessageBox.question(self, "Still running", "Stop the transfer and close?") \
                    != QMessageBox.StandardButton.Yes:
                return
            self.handle.stop()
        self.timer.stop()
        super().reject()


# --------------------------------------------------------------------------
def folder_sizes(files: list[dict]) -> tuple[dict[str, list], dict[str, set]]:
    """Total size and file count of every folder, and each folder's sub-folders.

    `files` is a recursive, files-only listing. Keys are folder paths ("" is the
    top). Files of unknown size (Google Docs report -1) count as 0 bytes.
    """
    totals: dict[str, list] = {"": [0, 0]}
    children: dict[str, set] = {"": set()}
    for f in files:
        size = max(0, f.get("Size") or 0)
        parts = f["Path"].split("/")[:-1]
        totals[""][0] += size
        totals[""][1] += 1
        parent = ""
        for i in range(len(parts)):
            d = "/".join(parts[:i + 1])
            t = totals.setdefault(d, [0, 0])
            t[0] += size
            t[1] += 1
            children.setdefault(parent, set()).add(d)
            children.setdefault(d, set())
            parent = d
    return totals, children


class _Num(QTableWidgetItem):
    def __lt__(self, other):
        return (self.data(PATH) or 0) < (other.data(PATH) or 0)


class AnalyzerDialog(QDialog):
    """Show which folders and files use the most space in an account."""

    def __init__(self, rc: RcClient, account: str, start: str = "", parent=None):
        super().__init__(parent)
        self.rc, self.account, self.base = rc, account, start.strip("/")
        self.totals: dict[str, list] = {}
        self.children: dict[str, set] = {}
        self.files: list[dict] = []
        self.cur = ""
        self.setWindowTitle(f"What uses space in {account}")
        self.resize(760, 600)
        lay = QVBoxLayout(self)
        self.head = heading("Measuring every folder…", 1.3)
        lay.addWidget(self.head)
        self.note = muted("Every file is listed once, which can take a few minutes on a large account. "
                          "Nothing is downloaded.")
        lay.addWidget(self.note)
        tabs = QTabWidget()
        fw = QWidget()
        fl = QVBoxLayout(fw)
        fl.setContentsMargins(0, 6, 0, 0)
        nav = QHBoxLayout()
        self.up = QToolButton()
        self.up.setIcon(icon("go-up"))
        self.up.setToolTip("Up one folder")
        self.up.clicked.connect(lambda: self._show(self.cur.rpartition("/")[0]))
        nav.addWidget(self.up)
        self.where = QLabel()
        nav.addWidget(self.where, 1)
        fl.addLayout(nav)
        self.tbl = self._table(["Folder", "Size", "Files", "Share"])
        self.tbl.itemDoubleClicked.connect(self._open)
        fl.addWidget(self.tbl, 1)
        tabs.addTab(fw, "Folders")
        self.big = self._table(["File", "Size"])
        tabs.addTab(self.big, "Largest files")
        tabs.setEnabled(False)
        self.tabs = tabs
        lay.addWidget(tabs, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        log.info("analyzer: listing %s:%s", account, self.base)
        self.started = time.time()
        self.handle = run_job(rc, "operations/list",
                              {"fs": f"{account}:", "remote": self.base,
                               "opt": {"recurse": True, "filesOnly": True, "noModTime": True, "noMimeType": True}},
                              self._listed, self._failed)

    def _table(self, headers):
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        t.verticalHeader().hide()
        t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        t.setShowGrid(False)
        return t

    def _listed(self, out):
        self.handle = None
        files = out.get("list") or []
        if self.base:      # paths come back relative to the account; make them relative to the start folder
            cut = len(self.base) + 1
            files = [{**f, "Path": f["Path"][cut:]} for f in files]
        self.files = files
        self.totals, self.children = folder_sizes(files)
        total, count = self.totals[""]
        log.info("analyzer: %s:%s has %d files, %d bytes (listed in %.0f s)", self.account, self.base, count, total,
                 time.time() - self.started)
        self.head.setText(f"{human_bytes(total)} in {count:,} file(s)")
        unknown = sum(1 for f in files if (f.get("Size") or 0) < 0)
        self.note.setText("Double-click a folder to look inside it."
                          + (f" {unknown:,} Google Docs, Sheets and Slides are not counted: they use no storage."
                             if unknown else ""))
        self.tabs.setEnabled(True)
        top = sorted(files, key=lambda f: -(f.get("Size") or 0))[:500]
        self.big.setRowCount(len(top))
        for i, f in enumerate(top):
            self.big.setItem(i, 0, QTableWidgetItem(icon("text-x-generic", "unknown"), f["Path"]))
            it = _Num(human_bytes(max(0, f.get("Size") or 0)))
            it.setData(PATH, f.get("Size") or 0)
            self.big.setItem(i, 1, it)
        self._show("")

    def rows(self, folder: str) -> list[tuple[str, str, int, int, bool]]:
        """(name, path, size, files, is_folder) for a folder's contents, biggest first."""
        out = [(d.rpartition("/")[2], d, self.totals[d][0], self.totals[d][1], True)
               for d in self.children.get(folder, ())]
        prefix = folder + "/" if folder else ""
        own = [f for f in self.files if f["Path"].startswith(prefix) and "/" not in f["Path"][len(prefix):]]
        if own:
            out.append(("(files directly in this folder)", "", sum(max(0, f.get("Size") or 0) for f in own),
                        len(own), False))
        return sorted(out, key=lambda r: -r[2])

    def _show(self, folder: str):
        self.cur = folder
        self.up.setEnabled(bool(folder))
        shown = "/".join(p for p in (self.base, folder) if p)
        self.where.setText(f"{self.account}:{shown}" if shown else f"{self.account}: (top level)")
        rows = self.rows(folder)
        whole = self.totals.get(folder, [0, 0])[0] or 1
        self.tbl.setSortingEnabled(False)
        self.tbl.setRowCount(len(rows))
        for i, (name, path, size, count, is_dir) in enumerate(rows):
            n = QTableWidgetItem(icon("folder") if is_dir else icon("text-x-generic", "unknown"), name)
            n.setData(PATH, path if is_dir else None)
            self.tbl.setItem(i, 0, n)
            for j, (text, val) in enumerate(((human_bytes(size), size), (f"{count:,}", count),
                                             (f"{size / whole * 100:.0f}%", size)), start=1):
                it = _Num(text)
                it.setData(PATH, val)
                self.tbl.setItem(i, j, it)
        self.tbl.setSortingEnabled(True)
        self.tbl.sortByColumn(1, Qt.SortOrder.DescendingOrder)

    def _open(self, item):
        path = self.tbl.item(item.row(), 0).data(PATH)
        if path:
            self._show(path)

    def _failed(self, e):
        self.handle = None
        log.error("analyzer: listing %s:%s failed: %s", self.account, self.base, e)
        self.head.setText("Could not measure this account")
        self.note.setText(e[:500])

    def reject(self):
        if self.handle:
            self.handle.stop()
        super().reject()


def open_folder(path: str):
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))
