"""Per-folder and per-account tools: choose folders, archive/restore, verify, duplicates."""
from __future__ import annotations

import logging
import os
import shutil
import time

from PyQt6.QtCore import QProcess, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
                             QMessageBox, QPlainTextEdit, QPushButton, QTableWidget,
                             QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout)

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
        params = {"srcFs": src, "dstFs": dst, "oneWay": one_way, "_filter": {"ExcludeRule": engine.rules(pair)}}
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


def open_folder(path: str):
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))
