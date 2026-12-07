"""File browser for any account: look around, upload, download, rename, delete, share."""
from __future__ import annotations

import logging
import os

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
                             QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
                             QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from .rc import RcClient, run_job
from .widgets import human_bytes, icon, muted

log = logging.getLogger("rclone-desk.browser")

ENTRY = Qt.ItemDataRole.UserRole


class SizeItem(QTableWidgetItem):
    def __lt__(self, other):
        return (self.data(ENTRY) or 0) < (other.data(ENTRY) or 0)


class FileBrowser(QWidget):
    notify = pyqtSignal(str, str, bool)      # title, text, is_error

    def __init__(self, rc: RcClient, parent=None):
        super().__init__(parent)
        self.rc = rc
        self.path = ""
        self.entries: list[dict] = []
        self.jobs = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.account = QComboBox()
        self.account.setMinimumWidth(140)
        self.account.currentIndexChanged.connect(lambda _i: self.go(""))
        bar.addWidget(self.account)
        up = QToolButton()
        up.setIcon(icon("go-up"))
        up.setToolTip("Up one folder")
        up.clicked.connect(lambda: self.go(self.path.rpartition("/")[0]))
        bar.addWidget(up)
        self.where = QLineEdit()
        self.where.setPlaceholderText("top level")
        self.where.returnPressed.connect(lambda: self.go(self.where.text().strip().strip("/")))
        bar.addWidget(self.where, 1)
        ref = QToolButton()
        ref.setIcon(icon("view-refresh"))
        ref.setToolTip("Reload")
        ref.clicked.connect(lambda: self.go(self.path))
        bar.addWidget(ref)
        lay.addLayout(bar)

        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Name", "Size", "Changed"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl.verticalHeader().hide()
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl.setShowGrid(False)
        self.tbl.setSortingEnabled(True)
        self.tbl.itemDoubleClicked.connect(self._open)
        self.tbl.itemSelectionChanged.connect(self._sel_changed)
        lay.addWidget(self.tbl, 1)

        row = QHBoxLayout()
        self.b_upload = self._btn(row, "Upload files…", ("document-send", "go-up"), self.upload)
        self.b_upload_dir = self._btn(row, "Upload folder…", ("folder-upload", "folder-new"), self.upload_dir)
        self.b_mkdir = self._btn(row, "New folder…", ("folder-new",), self.mkdir)
        row.addStretch(1)
        self.b_down = self._btn(row, "Download…", ("download", "document-save"), self.download)
        self.b_link = self._btn(row, "Copy share link", ("edit-link", "insert-link", "edit-copy"), self.share_link)
        self.b_rename = self._btn(row, "Rename…", ("edit-rename",), self.rename)
        self.b_delete = self._btn(row, "Delete…", ("edit-delete",), self.delete)
        lay.addLayout(row)
        self.status = muted("")
        lay.addWidget(self.status)
        self._sel_changed()

    def _btn(self, row, text, icons, slot):
        b = QPushButton(icon(*icons), text)
        b.clicked.connect(slot)
        row.addWidget(b)
        return b

    # ---- navigation ----------------------------------------------------------
    def set_accounts(self, names: list[str]):
        cur = self.account.currentData()
        self.account.blockSignals(True)
        self.account.clear()
        for n in names:
            self.account.addItem(n, n)
        i = self.account.findData(cur)
        self.account.setCurrentIndex(max(0, i))
        self.account.blockSignals(False)
        if names and (i < 0 or not self.entries):
            self.go("")
        elif not names:
            self.tbl.setRowCount(0)
            self.status.setText("Connect an account to browse its files.")

    def fs(self) -> str:
        return f"{self.account.currentData()}:"

    def go(self, path: str):
        if not self.account.currentData():
            return
        acct = self.account.currentData()
        self.status.setText("Loading…")

        def ok(res):
            if acct != self.account.currentData():
                return           # the user switched account while this was loading
            self.path = path
            self.where.setText(path)
            self.entries = sorted(res.get("list") or [], key=lambda e: (not e.get("IsDir"), e["Name"].lower()))
            self._fill()

        def err(e):
            log.error("list %s:%s failed: %s", acct, path, e)
            self.where.setText(self.path)
            self.status.setText(f"Could not open “{path or 'top level'}”: {e[:200]}")

        self.rc.call("operations/list", {"fs": f"{acct}:", "remote": path}, ok, err)

    def _fill(self):
        self.tbl.setSortingEnabled(False)
        self.tbl.setRowCount(len(self.entries))
        for i, e in enumerate(self.entries):
            is_dir = e.get("IsDir")
            name = QTableWidgetItem(icon("folder") if is_dir else icon("text-x-generic", "unknown"), e["Name"])
            name.setData(ENTRY, e)
            size = SizeItem("" if is_dir or e.get("Size", -1) < 0 else human_bytes(e.get("Size")))
            size.setData(ENTRY, -1 if is_dir else e.get("Size", 0))
            when = QTableWidgetItem((e.get("ModTime") or "")[:16].replace("T", " "))
            for j, it in enumerate((name, size, when)):
                self.tbl.setItem(i, j, it)
        self.tbl.setSortingEnabled(True)
        n_dirs = sum(1 for e in self.entries if e.get("IsDir"))
        self.status.setText(f"{n_dirs} folder(s), {len(self.entries) - n_dirs} file(s)")
        self._sel_changed()

    def selected(self) -> list[dict]:
        rows = sorted({i.row() for i in self.tbl.selectedItems()})
        return [self.tbl.item(r, 0).data(ENTRY) for r in rows]

    def _sel_changed(self):
        sel = self.selected()
        have_acct = bool(self.account.currentData())
        for b in (self.b_upload, self.b_upload_dir, self.b_mkdir):
            b.setEnabled(have_acct)
        self.b_down.setEnabled(bool(sel))
        self.b_delete.setEnabled(bool(sel))
        self.b_rename.setEnabled(len(sel) == 1)
        self.b_link.setEnabled(len(sel) == 1)

    def _open(self, item):
        e = self.tbl.item(item.row(), 0).data(ENTRY)
        if e.get("IsDir"):
            self.go(e["Path"])

    # ---- transfers -------------------------------------------------------------
    def _transfer(self, method, params, what):
        self.jobs += 1
        self.status.setText(f"{what}…")

        def end(err=None):
            self.jobs -= 1
            if err:
                log.error("%s failed: %s", what, err)
                self.notify.emit(f"{what} failed", err, True)
            else:
                self.notify.emit(f"{what} finished", "", False)
            if not self.jobs:
                self.go(self.path)

        run_job(self.rc, method, params, lambda _o: end(), lambda e: end(e or "failed"))

    def upload(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Upload files", os.path.expanduser("~"))
        for f in files:
            d, name = os.path.split(f)
            self._transfer("operations/copyfile", {"srcFs": d, "srcRemote": name, "dstFs": self.fs(),
                                                   "dstRemote": f"{self.path}/{name}".strip("/")}, f"Upload of {name}")

    def upload_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Upload a folder", os.path.expanduser("~"))
        if d:
            name = os.path.basename(d.rstrip("/"))
            self._transfer("sync/copy", {"srcFs": d, "dstFs": self.fs() + f"{self.path}/{name}".strip("/"),
                                         "createEmptySrcDirs": True}, f"Upload of {name}")

    def download(self):
        sel = self.selected()
        d = QFileDialog.getExistingDirectory(self, "Download to", os.path.expanduser("~/Downloads"))
        if not d:
            return
        for e in sel:
            if e.get("IsDir"):
                self._transfer("sync/copy", {"srcFs": self.fs() + e["Path"], "dstFs": os.path.join(d, e["Name"]),
                                             "createEmptySrcDirs": True}, f"Download of {e['Name']}")
            else:
                self._transfer("operations/copyfile", {"srcFs": self.fs(), "srcRemote": e["Path"], "dstFs": d,
                                                       "dstRemote": e["Name"]}, f"Download of {e['Name']}")

    # ---- changes ---------------------------------------------------------------
    def mkdir(self):
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        if ok and name.strip():
            self.rc.call("operations/mkdir", {"fs": self.fs(), "remote": f"{self.path}/{name.strip()}".strip("/")},
                         lambda _r: self.go(self.path), lambda e: QMessageBox.warning(self, "New folder", e[:500]))

    def rename(self):
        e = self.selected()[0]
        new, ok = QInputDialog.getText(self, "Rename", "New name:", text=e["Name"])
        new = new.strip().strip("/")
        if not ok or not new or new == e["Name"]:
            return
        dst = f"{self.path}/{new}".strip("/")
        done, bad = (lambda _r: self.go(self.path)), (lambda err: QMessageBox.warning(self, "Rename", err[:500]))
        if e.get("IsDir"):
            self.rc.call("sync/move", {"srcFs": self.fs() + e["Path"], "dstFs": self.fs() + dst,
                                       "deleteEmptySrcDirs": True, "createEmptySrcDirs": True}, done, bad)
        else:
            self.rc.call("operations/movefile", {"srcFs": self.fs(), "srcRemote": e["Path"],
                                                 "dstFs": self.fs(), "dstRemote": dst}, done, bad)

    def delete(self):
        sel = self.selected()
        names = ", ".join(e["Name"] for e in sel[:5]) + ("…" if len(sel) > 5 else "")
        n_dirs = sum(1 for e in sel if e.get("IsDir"))
        if QMessageBox.warning(self, "Delete from the cloud",
                               f"Delete {len(sel)} item(s) from “{self.account.currentData()}”?\n\n{names}\n\n"
                               + ("Folders are deleted with everything inside them. " if n_dirs else "")
                               + "Google Drive moves deleted items to its trash for 30 days; other services "
                                 "may delete them for good.",
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel) \
                != QMessageBox.StandardButton.Yes:
            return
        left = [len(sel)]

        def one(err=None):
            left[0] -= 1
            if err:
                log.error("delete failed: %s", err)
                self.notify.emit("Delete failed", err, True)
            if not left[0]:
                self.go(self.path)

        for e in sel:
            log.info("deleting %s%s", self.fs(), e["Path"])
            self.rc.call("operations/purge" if e.get("IsDir") else "operations/deletefile",
                         {"fs": self.fs(), "remote": e["Path"]}, lambda _r: one(), lambda err: one(err))

    def share_link(self):
        e = self.selected()[0]
        self.status.setText("Creating a share link…")

        def ok(res):
            url = res.get("url", "")
            QApplication.clipboard().setText(url)
            self.status.setText(f"Link copied: {url}")
            self.notify.emit("Share link copied", f"Anyone with the link can view “{e['Name']}”.", False)

        def err(msg):
            self.status.setText("")
            QMessageBox.warning(self, "Share link", f"This account could not make a link:\n\n{msg[:500]}")

        if QMessageBox.question(self, "Share link", f"Make “{e['Name']}” viewable by anyone who has the link, "
                                "and copy the link?") == QMessageBox.StandardButton.Yes:
            self.rc.call("operations/publiclink", {"fs": self.fs(), "remote": e["Path"]}, ok, err)
        else:
            self.status.setText("")


