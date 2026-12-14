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

# Google Drive only: other places to look, reached with rclone connection-string flags
VIEWS = [("", "My files"), ("shared", "Shared with me"), ("trash", "Trash")]
VIEW_FLAGS = {"": "", "shared": ",shared_with_me=true", "trash": ",trashed_only=true"}


class SizeItem(QTableWidgetItem):
    def __lt__(self, other):
        return (self.data(ENTRY) or 0) < (other.data(ENTRY) or 0)


class FileBrowser(QWidget):
    notify = pyqtSignal(str, str, bool)      # title, text, is_error

    def __init__(self, rc: RcClient, parent=None):
        super().__init__(parent)
        self.rc = rc
        self.types: dict[str, str] = {}
        self.deep = False            # trash: showing every trashed file below the folder, not one level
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
        self.view = QComboBox()
        for key, label in VIEWS:
            self.view.addItem(label, key)
        self.view.setToolTip("Google Drive: your own files, files other people shared with you, or the trash")
        self.view.currentIndexChanged.connect(lambda _i: self.go(""))
        bar.addWidget(self.view)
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
        self.b_all_trash = self._btn(row, "Show all trashed files below here", ("edit-find", "view-list-tree"),
                                     lambda: self.go(self.path, deep=True))
        self.b_restore = self._btn(row, "Put back…", ("edit-undo", "trash-restore", "document-revert"), self.restore)
        self.b_copy_mine = self._btn(row, "Copy to my Drive…", ("edit-copy", "folder-new"), self.copy_to_mine)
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
    def set_accounts(self, remotes: dict[str, str]):
        """`remotes` maps each account name to its rclone type."""
        self.types = dict(remotes)
        names = sorted(remotes)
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

    def mode(self) -> str:
        """"" for the account's own files, or "shared" / "trash" on Google Drive."""
        if self.types.get(self.account.currentData()) != "drive":
            return ""
        return self.view.currentData() or ""

    def fs(self) -> str:
        return f"{self.account.currentData()}{VIEW_FLAGS[self.mode()]}:"

    def go(self, path: str, deep=False):
        acct = self.account.currentData()
        self.view.setVisible(self.types.get(acct) == "drive")
        if not acct:
            return
        mode, fs = self.mode(), self.fs()
        deep = deep and mode == "trash"
        self.status.setText("Looking through every folder for trashed files; this can take a while…" if deep
                            else "Loading…")

        def ok(res):
            if (acct, mode) != (self.account.currentData(), self.mode()):
                return           # the user switched account or view while this was loading
            self.path, self.deep = path, deep
            self.where.setText(path)
            self.entries = sorted(res.get("list") or [], key=lambda e: (not e.get("IsDir"), e["Path"].lower()))
            self._fill()

        def err(e):
            log.error("list %s%s (deep=%s) failed: %s", fs, path, deep, e)
            self.where.setText(self.path)
            self.status.setText(f"Could not open “{path or 'top level'}”: {e[:200]}")

        if deep:
            # every folder is walked, so run it as a job: no HTTP request is held open
            run_job(self.rc, "operations/list", {"fs": fs, "remote": path, "opt": {"recurse": True, "filesOnly": True}},
                    ok, err)
        else:
            self.rc.call("operations/list", {"fs": fs, "remote": path}, ok, err)

    def _fill(self):
        self.tbl.setSortingEnabled(False)
        self.tbl.setRowCount(len(self.entries))
        for i, e in enumerate(self.entries):
            is_dir = e.get("IsDir")
            shown = e["Path"][len(self.path):].lstrip("/") if self.deep else e["Name"]
            name = QTableWidgetItem(icon("folder") if is_dir else icon("text-x-generic", "unknown"), shown)
            name.setData(ENTRY, e)
            size = SizeItem("" if is_dir or e.get("Size", -1) < 0 else human_bytes(e.get("Size")))
            size.setData(ENTRY, -1 if is_dir else e.get("Size", 0))
            when = QTableWidgetItem((e.get("ModTime") or "")[:16].replace("T", " "))
            for j, it in enumerate((name, size, when)):
                self.tbl.setItem(i, j, it)
        self.tbl.setSortingEnabled(True)
        n_dirs = sum(1 for e in self.entries if e.get("IsDir"))
        n_files = len(self.entries) - n_dirs
        if self.mode() == "trash":
            where = f"“{self.path}”" if self.path else "the top level"
            self.status.setText(
                f"{n_files} trashed file(s) anywhere below {where}." if self.deep else
                f"{n_files} trashed file(s) directly in {where}. Folders are shown so you can look inside them; "
                "a trashed file stays in the folder it was deleted from.")
        else:
            self.status.setText(f"{n_dirs} folder(s), {n_files} file(s)")
        self._sel_changed()

    def selected(self) -> list[dict]:
        rows = sorted({i.row() for i in self.tbl.selectedItems()})
        return [self.tbl.item(r, 0).data(ENTRY) for r in rows]

    def _sel_changed(self):
        sel = self.selected()
        have_acct = bool(self.account.currentData())
        mode = self.mode()
        for b in (self.b_upload, self.b_upload_dir, self.b_mkdir):
            b.setEnabled(have_acct)
            b.setVisible(mode == "")
        for b in (self.b_delete, self.b_rename, self.b_link):
            b.setVisible(mode == "")
        self.b_all_trash.setVisible(mode == "trash")
        self.b_restore.setVisible(mode == "trash")
        self.b_copy_mine.setVisible(mode == "shared")
        self.b_copy_mine.setEnabled(bool(sel))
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

    # ---- Google Drive: shared with me, trash ---------------------------------------
    def copy_to_mine(self):
        """Copy the selected shared items into the user's own Drive."""
        from .dialogs import RemoteFolderDialog
        acct, sel = self.account.currentData(), self.selected()
        dlg = RemoteFolderDialog(self.rc, acct, "", self)
        dlg.setWindowTitle("Copy to which folder in your Drive?")
        if not dlg.exec():
            return
        dest = dlg.path().strip("/")
        for e in sel:
            to = f"{dest}/{e['Name']}".strip("/")
            log.info("copying shared item %s%s to %s:%s", self.fs(), e["Path"], acct, to)
            if e.get("IsDir"):
                self._transfer("sync/copy", {"srcFs": self.fs() + e["Path"], "dstFs": f"{acct}:{to}",
                                             "createEmptySrcDirs": True}, f"Copy of {e['Name']} to your Drive")
            else:
                self._transfer("operations/copyfile", {"srcFs": self.fs(), "srcRemote": e["Path"],
                                                       "dstFs": f"{acct}:", "dstRemote": to},
                               f"Copy of {e['Name']} to your Drive")

    def restore(self):
        """Take everything trashed in the shown folder (and below it) out of the trash."""
        acct, path = self.account.currentData(), self.path
        where = f"“{path}”" if path else "the whole Drive"
        if QMessageBox.question(
                self, "Put back from the trash",
                f"Put back every trashed file and folder in {where}, including those in its sub-folders?\n\n"
                "Google Drive can only put back a whole folder's trash at once, so open the folder the file was "
                "deleted from first if you want just that folder's files."
                + ("" if path else "\n\nEvery folder in the Drive is checked, which can take a while.")
                ) != QMessageBox.StandardButton.Yes:
            return
        self.jobs += 1
        self.status.setText("Putting files back…")
        log.info("untrash %s:%s", acct, path)

        def done(out=None, err=None):
            self.jobs -= 1
            res = (out or {}).get("result") or {}
            n, bad = res.get("Untrashed", 0), res.get("Errors", 0)
            if err or bad:
                log.error("untrash %s:%s: %s restored, %s error(s): %s", acct, path, n, bad, err)
                self.notify.emit("Could not put everything back", err or f"{n} put back, {bad} failed. See the log.", True)
            else:
                log.info("untrash %s:%s: %s restored", acct, path, n)
                self.notify.emit("Put back from the trash", f"{n} item(s) are back in {where}.", False)
            self.go(self.path)

        params = {"command": "untrash", "fs": f"{acct}:"}
        if path:
            params["arg"] = [path]
        run_job(self.rc, "backend/command", params, lambda o: done(o), lambda e: done(err=e or "failed"))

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


