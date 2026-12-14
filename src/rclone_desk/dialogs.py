"""Dialogs: connect Google Drive, pick a cloud folder, edit a sync pair, add a mount."""
from __future__ import annotations

import logging
import os
import re

from PyQt6.QtCore import QProcess, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                             QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog,
                             QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                             QRadioButton, QSpinBox, QStackedWidget, QTabWidget, QTreeWidget,
                             QTreeWidgetItem, QVBoxLayout, QWidget)

from .rc import RcClient
from .store import DEFAULT_EXCLUDES, MODES, Mount, Pair
from .widgets import heading, icon, muted

log = logging.getLogger("rclone-desk.dialogs")

NAME_RE = re.compile(r"^[\w][\w. -]*$")


# --------------------------------------------------------------------------
class ConnectDriveDialog(QDialog):
    """Creates a `drive` remote. OAuth runs in the user's browser via rclone."""

    def __init__(self, rc: RcClient, existing: set[str], parent=None):
        super().__init__(parent)
        self.rc = rc
        self.existing = existing
        self.proc: QProcess | None = None
        self.auth_url = ""
        self.created = ""
        self.setWindowTitle("Connect Google Drive")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        self.pages = QStackedWidget()
        lay.addWidget(self.pages)

        # page 0: options
        p0 = QWidget()
        f = QVBoxLayout(p0)
        f.addWidget(heading("Connect a Google Drive account", 1.3))
        f.addWidget(muted("Your browser will open so you can sign in to Google and allow access. "
                          "Rclone Desk never sees your password; rclone stores the access token in "
                          "~/.config/rclone/rclone.conf."))
        form = QFormLayout()
        self.name = QLineEdit(self._suggest())
        form.addRow("Account nickname", self.name)
        self.scope = QComboBox()
        self.scope.addItem("Full access to My Drive (recommended)", "drive")
        self.scope.addItem("Only files created by Rclone Desk", "drive.file")
        self.scope.addItem("Read-only", "drive.readonly")
        form.addRow("Access", self.scope)
        f.addLayout(form)
        adv = QGroupBox("Use my own Google API client (optional, faster)")
        adv.setCheckable(True)
        adv.setChecked(False)
        af = QFormLayout(adv)
        self.cid = QLineEdit()
        self.csecret = QLineEdit()
        self.csecret.setEchoMode(QLineEdit.EchoMode.Password)
        af.addRow("Client ID", self.cid)
        af.addRow("Client secret", self.csecret)
        hint = QLabel('<a href="https://rclone.org/drive/#making-your-own-client-id">Why and how?</a> '
                      "rclone's shared client is rate-limited across all its users.")
        hint.setOpenExternalLinks(True)
        hint.setWordWrap(True)
        af.addRow(hint)
        self.adv = adv
        f.addWidget(adv)
        f.addStretch(1)
        self.pages.addWidget(p0)

        # page 1: waiting for browser
        p1 = QWidget()
        w = QVBoxLayout(p1)
        w.addWidget(heading("Waiting for Google sign-in…", 1.3))
        w.addWidget(muted("Finish signing in in your browser, then come back here. "
                          "If no browser window opened, use the button below."))
        self.open_btn = QPushButton(icon("internet-web-browser", "applications-internet"), "Open sign-in page")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.auth_url)))
        w.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setMaximumHeight(120)
        w.addWidget(self.out)
        w.addStretch(1)
        self.pages.addWidget(p1)

        # page 2: optional shared drive
        p2 = QWidget()
        s = QVBoxLayout(p2)
        s.addWidget(heading("Connected ✔", 1.3))
        s.addWidget(muted("Choose which drive this account should open. You can add another account "
                          "nickname later for a different shared drive."))
        self.drives = QComboBox()
        self.drives.addItem("My Drive", "")
        s.addWidget(self.drives)
        s.addStretch(1)
        self.pages.addWidget(p2)

        self.buttons = QDialogButtonBox()
        self.next_btn = self.buttons.addButton("Sign in with Google", QDialogButtonBox.ButtonRole.AcceptRole)
        self.next_btn.setIcon(icon("go-next"))
        self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._next)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)

    def _suggest(self):
        base, n = "gdrive", 1
        name = base
        while name in self.existing:
            n += 1
            name = f"{base}{n}"
        return name

    def _next(self):
        page = self.pages.currentIndex()
        if page == 0:
            name = self.name.text().strip()
            if not NAME_RE.match(name) or name in self.existing:
                QMessageBox.warning(self, "Nickname", "Pick a new nickname using letters, digits, - _ . or space.")
                return
            self._start_oauth(name)
        elif page == 2:
            team = self.drives.currentData()
            if team:
                self.rc.call("config/update", {"name": self.created, "parameters": {"team_drive": team}},
                             lambda _r: self.accept(),
                             lambda e: QMessageBox.warning(self, "Shared drive", e))
            else:
                self.accept()

    def _start_oauth(self, name):
        args = ["config", "create", name, "drive", f"scope={self.scope.currentData()}"]
        if self.adv.isChecked() and self.cid.text().strip():
            args += [f"client_id={self.cid.text().strip()}", f"client_secret={self.csecret.text().strip()}"]
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(lambda code, _s: self._done(name, code))
        log.info("running rclone config create %s drive (scope=%s)", name, self.scope.currentData())
        self.proc.start(self.rc.binary, args)
        self.proc.closeWriteChannel()
        self.pages.setCurrentIndex(1)
        self.next_btn.setEnabled(False)
        self.next_btn.setText("Waiting…")

    def _read(self):
        txt = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        self.out.appendPlainText(txt.strip())
        m = re.search(r"(http://127\.0\.0\.1:\d+/auth\?state=\S+)", txt)
        if m:
            self.auth_url = m.group(1)
            self.open_btn.setEnabled(True)

    def _done(self, name, code):
        if code != 0:
            self.pages.setCurrentIndex(0)
            self.next_btn.setEnabled(True)
            self.next_btn.setText("Try again")
            log.error("config create failed (%s): %s", code, self.out.toPlainText()[-2000:])
            QMessageBox.warning(self, "Google sign-in failed",
                                "rclone could not finish connecting:\n\n" + self.out.toPlainText()[-800:])
            return
        self.created = name
        self.pages.setCurrentIndex(2)
        self.next_btn.setEnabled(True)
        self.next_btn.setText("Finish")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).hide()
        self.rc.call("backend/command", {"command": "drives", "fs": f"{name}:"}, self._got_drives, lambda _e: None)

    def _got_drives(self, res):
        for d in res.get("result") or []:
            self.drives.addItem(icon("folder-network", "folder-remote"), f"Shared drive: {d.get('name')}", d.get("id"))

    def reject(self):
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(2000)
            # rclone may have written a half-made remote; tidy it up.
            self.rc.call("config/delete", {"name": self.name.text().strip()}, quiet=True)
        super().reject()


# --------------------------------------------------------------------------
class RemoteFolderDialog(QDialog):
    """Browse a remote's folders lazily and pick one."""

    def __init__(self, rc: RcClient, remote: str, start: str = "", parent=None, title="Choose a cloud folder"):
        super().__init__(parent)
        self.rc, self.remote = rc, remote
        self.setWindowTitle(title)
        self.resize(520, 560)
        lay = QVBoxLayout(self)
        lay.addWidget(muted(f"Folders in “{remote}”"))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.itemDoubleClicked.connect(lambda *_: self.accept())
        lay.addWidget(self.tree)
        root = QTreeWidgetItem(self.tree, ["(top level)"])
        root.setIcon(0, icon("folder-gdrive", "folder-cloud", "folder-remote"))
        root.setData(0, Qt.ItemDataRole.UserRole, "")
        self._placeholder(root)
        root.setExpanded(True)
        self.tree.setCurrentItem(root)
        row = QHBoxLayout()
        mk = QPushButton(icon("folder-new"), "New folder…")
        mk.clicked.connect(self._mkdir)
        row.addWidget(mk)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)

    def _placeholder(self, item):
        ph = QTreeWidgetItem(item, ["Loading…"])
        ph.setData(0, Qt.ItemDataRole.UserRole + 1, True)

    def _expand(self, item):
        if item.childCount() != 1 or not item.child(0).data(0, Qt.ItemDataRole.UserRole + 1):
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)

        def ok(res):
            item.takeChildren()
            for e in sorted(res.get("list", []), key=lambda e: e["Name"].lower()):
                c = QTreeWidgetItem(item, [e["Name"]])
                c.setIcon(0, icon("folder"))
                c.setData(0, Qt.ItemDataRole.UserRole, e["Path"])
                self._placeholder(c)
            if not item.childCount():
                QTreeWidgetItem(item, ["(no folders)"]).setDisabled(True)

        def err(e):
            item.takeChildren()
            QTreeWidgetItem(item, [f"Error: {e}"]).setDisabled(True)

        self.rc.call("operations/list", {"fs": f"{self.remote}:", "remote": path, "opt": {"dirsOnly": True}}, ok, err)

    def _mkdir(self):
        item = self.tree.currentItem() or self.tree.topLevelItem(0)
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        if not ok or not name.strip():
            return
        base = item.data(0, Qt.ItemDataRole.UserRole) or ""
        path = f"{base}/{name.strip()}".strip("/")

        def done(_r):
            item.takeChildren()
            self._placeholder(item)
            item.setExpanded(False)
            item.setExpanded(True)

        self.rc.call("operations/mkdir", {"fs": f"{self.remote}:", "remote": path}, done,
                     lambda e: QMessageBox.warning(self, "New folder", e))

    def path(self) -> str:
        it = self.tree.currentItem()
        return (it.data(0, Qt.ItemDataRole.UserRole) or "") if it else ""


# --------------------------------------------------------------------------
class PairDialog(QDialog):
    def __init__(self, rc: RcClient, remotes: dict[str, str], pair: Pair | None = None, parent=None):
        super().__init__(parent)
        self.rc, self.remotes = rc, remotes
        self.editing = pair
        self.setWindowTitle("Edit sync folder" if pair else "Add a sync folder")
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        lay.addWidget(heading(self.windowTitle(), 1.3))

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.local = QLineEdit(pair.local if pair else str(os.path.expanduser("~/GoogleDrive")))
        lb = QPushButton(icon("folder-open"), "")
        lb.setToolTip("Choose folder")
        lb.clicked.connect(self._pick_local)
        row = QHBoxLayout()
        row.addWidget(self.local)
        row.addWidget(lb)
        form.addRow("On this computer", row)

        self.account = QComboBox()
        for name, typ in sorted(remotes.items(), key=lambda kv: (kv[1] != "drive", kv[0])):
            self.account.addItem(icon("folder-gdrive", "folder-cloud") if typ == "drive" else icon("folder-remote"),
                                 name, name)
        self.rpath = QLineEdit()
        self.rpath.setPlaceholderText("folder in the cloud, empty = everything")
        rb = QPushButton(icon("folder-open"), "Browse…")
        rb.clicked.connect(self._pick_remote)
        row2 = QHBoxLayout()
        row2.addWidget(self.account, 1)
        row2.addWidget(QLabel(":"))
        row2.addWidget(self.rpath, 2)
        row2.addWidget(rb)
        form.addRow("In the cloud", row2)
        self.name = QLineEdit(pair.name if pair else "")
        self.name.setPlaceholderText("e.g. Documents")
        form.addRow("Name", self.name)
        lay.addLayout(form)

        # mode cards
        modes = QGroupBox("How should they stay in sync?")
        ml = QVBoxLayout(modes)
        self.mode_group = QButtonGroup(self)
        for key, (title, desc) in MODES.items():
            rb_ = QRadioButton(title)
            f = rb_.font()
            f.setBold(True)
            rb_.setFont(f)
            rb_.setProperty("mode", key)
            self.mode_group.addButton(rb_)
            ml.addWidget(rb_)
            d = muted(desc)
            d.setContentsMargins(26, 0, 0, 6)
            ml.addWidget(d)
        lay.addWidget(modes)

        sched = QHBoxLayout()
        sched.addWidget(QLabel("Sync automatically every"))
        self.interval = QSpinBox()
        self.interval.setRange(0, 24 * 60)
        self.interval.setSuffix(" min")
        self.interval.setSpecialValueText("manual only")
        sched.addWidget(self.interval)
        sched.addStretch(1)
        lay.addLayout(sched)

        # options, in two tabs so the dialog stays short enough for small screens
        tabs = QTabWidget()
        what, how = QWidget(), QWidget()
        wl, hl = QFormLayout(what), QFormLayout(how)
        tabs.addTab(what, "What to sync")
        tabs.addTab(how, "How to sync")
        self.unselected = list(pair.unselected) if pair else []
        fr = QHBoxLayout()
        self.folders_lbl = muted("")
        choose = QPushButton(icon("view-list-tree", "folder"), "Choose folders…")
        choose.clicked.connect(self._choose_folders)
        fr.addWidget(self.folders_lbl, 1)
        fr.addWidget(choose)
        wl.addRow("Folders to sync", fr)
        self.max_size = QSpinBox()
        self.max_size.setRange(0, 10_000_000)
        self.max_size.setSpecialValueText("no limit")
        self.max_size.setSuffix(" MB")
        self.max_size.setToolTip("Bigger files are left where they are and not synced. 1 GB is 1024 MB.")
        wl.addRow("Leave out files larger than", self.max_size)
        self.max_age = QSpinBox()
        self.max_age.setRange(0, 36500)
        self.max_age.setSpecialValueText("no limit")
        self.max_age.setSuffix(" days")
        self.max_age.setToolTip("Files not changed for longer than this are left where they are and not synced.")
        wl.addRow("Leave out files not changed for", self.max_age)
        self.excludes = QPlainTextEdit()
        self.excludes.setPlaceholderText("one pattern per line, e.g. *.iso or node_modules/**")
        self.excludes.setMaximumHeight(90)
        wl.addRow("Ignore files matching", self.excludes)
        self.gdocs = QComboBox()
        self.gdocs.addItem("Skip them (they are not real files)", "skip")
        self.gdocs.addItem("Download as Word, Excel and PowerPoint files", "office")
        self.gdocs.addItem("Download as PDF", "pdf")
        wl.addRow("Google Docs, Sheets, Slides", self.gdocs)
        self.gdocs_help = muted("Downloading Docs works with “Mirror to computer” only: an exported copy can't be "
                                "synced back as a Google Doc.")
        wl.addRow(self.gdocs_help)
        self.shared = QCheckBox("The cloud folder is in “Shared with me” (works with “Mirror to computer” only)")
        self.shared.setToolTip("Files other people shared with you are not inside your own Drive, so they can "
                               "only be copied down to this computer.")
        wl.addRow(self.shared)
        self.skipped = muted()
        self.skipped.setVisible(bool(pair and pair.skipped))
        if pair and pair.skipped:
            self.skipped.setText(f"{len(pair.skipped)} file(s) in Drive are skipped because their names are too long "
                                 "for this computer. Rename them in Drive to sync them.")
            self.skipped.setToolTip("\n".join(pair.skipped))
        wl.addRow(self.skipped)

        self.keep_versions = QCheckBox("Keep files that a sync replaces or deletes, so they can be put back")
        hl.addRow(self.keep_versions)
        self.conflict = QComboBox()
        for k, label in [("newer", "Keep the newer file"), ("older", "Keep the older file"),
                         ("larger", "Keep the larger file"), ("path1", "Computer wins"),
                         ("path2", "Cloud wins"), ("none", "Keep both (rename)")]:
            self.conflict.addItem(label, k)
        hl.addRow("If a file changed on both sides", self.conflict)
        self.max_delete = QSpinBox()
        self.max_delete.setRange(1, 100)
        self.max_delete.setSuffix(" %")
        hl.addRow("Stop if a sync would delete more than", self.max_delete)
        self.checksum = QCheckBox("Compare file contents (checksums), not only size and date")
        self.checksum.setToolTip("Slower, because every file's checksum is read on each sync, but it notices a "
                                 "file whose contents changed while its size and date stayed the same.")
        hl.addRow(self.checksum)
        self.track_renames = QCheckBox("Notice renamed and moved files instead of uploading them again")
        self.track_renames.setToolTip("Saves time and bandwidth when you reorganise folders. Both sides must "
                                      "support checksums; encrypted folders do not.")
        hl.addRow(self.track_renames)
        lay.addWidget(tabs)
        self.tabs = tabs

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        p = pair or Pair(name="", local="", remote="")
        if pair:
            name, _, path = pair.remote.partition(":")
            i = self.account.findData(name)
            if i >= 0:
                self.account.setCurrentIndex(i)
            self.rpath.setText(path)
        for b in self.mode_group.buttons():
            b.setChecked(b.property("mode") == p.mode)
        self.interval.setValue(p.interval_min)
        self.keep_versions.setChecked(p.keep_versions)
        self.gdocs.setCurrentIndex(max(0, self.gdocs.findData(p.gdocs)))
        self.mode_group.buttonToggled.connect(lambda *_: self._mode_changed())
        self._mode_changed()
        self._folders_text()
        self.conflict.setCurrentIndex(max(0, self.conflict.findData(p.conflict)))
        self.max_delete.setValue(p.max_delete)
        self.max_size.setValue(p.max_size_mb)
        self.max_age.setValue(p.max_age_days)
        self.checksum.setChecked(p.checksum)
        self.track_renames.setChecked(p.track_renames)
        self.shared.setChecked(p.shared_with_me)
        self.account.currentIndexChanged.connect(lambda *_: self._mode_changed())
        self.excludes.setPlainText("\n".join(p.excludes if pair else DEFAULT_EXCLUDES))
        self.local.textChanged.connect(self._autoname)
        self.rpath.textChanged.connect(self._autoname)
        self._autoname()

    def _mode_changed(self):
        mode = next((b.property("mode") for b in self.mode_group.buttons() if b.isChecked()), "bisync")
        self.gdocs.setEnabled(mode == "download")
        self.gdocs_help.setVisible(mode != "download")
        drive = self.remotes.get(self.account.currentData()) == "drive"
        self.shared.setVisible(drive)
        self.shared.setEnabled(mode == "download")
        self.conflict.setEnabled(mode == "bisync")
        self.track_renames.setEnabled(mode in ("bisync", "upload", "download"))

    def _folders_text(self):
        n = len(self.unselected)
        self.folders_lbl.setText("Everything in the cloud folder" if not n else f"All except {n} folder(s) you unticked")

    def _choose_folders(self):
        from .tools import FolderSelectDialog
        acct = self.account.currentData()
        if not acct:
            return
        d = FolderSelectDialog(self.rc, acct, self.rpath.text(), self.unselected, self)
        if d.exec():
            self.unselected = d.result_unselected()
            self._folders_text()

    def _autoname(self):
        if self.editing:
            return
        base = self.rpath.text().strip("/").split("/")[-1] or os.path.basename(self.local.text().rstrip("/"))
        self.name.setPlaceholderText(base or "e.g. Documents")

    def _pick_local(self):
        d = QFileDialog.getExistingDirectory(self, "Choose a folder on this computer", self.local.text())
        if d:
            self.local.setText(d)

    def _pick_remote(self):
        acct = self.account.currentData()
        if not acct:
            return
        dlg = RemoteFolderDialog(self.rc, acct, self.rpath.text(), self)
        if dlg.exec():
            self.rpath.setText(dlg.path())

    def _save(self):
        local = os.path.abspath(os.path.expanduser(self.local.text().strip()))
        acct = self.account.currentData()
        mode = next((b.property("mode") for b in self.mode_group.buttons() if b.isChecked()), "bisync")
        if not acct:
            QMessageBox.warning(self, "No account", "Connect a Google Drive account first.")
            return
        if local in ("/", os.path.expanduser("~")):
            QMessageBox.warning(self, "Folder", "Pick a dedicated folder, not / or your whole home folder.")
            return
        if not os.path.isdir(local):
            if mode != "download" and QMessageBox.question(
                    self, "Create folder?", f"{local} does not exist. Create it?") != QMessageBox.StandardButton.Yes:
                return
            os.makedirs(local, exist_ok=True)
        remote = f"{acct}:{self.rpath.text().strip().strip('/')}"
        p = self.editing or Pair(name="", local="", remote="")
        shared = self.shared.isChecked() and self.remotes.get(acct) == "drive" and mode == "download"
        # what each side is compared on; a change needs a fresh two-way comparison
        compared = (self.max_size.value(), self.max_age.value(), self.checksum.isChecked())
        if compared != (p.max_size_mb, p.max_age_days, p.checksum) and mode == "bisync":
            p.initialised = False
        p.max_size_mb, p.max_age_days, p.checksum = compared
        p.track_renames = self.track_renames.isChecked() and mode != "backup"
        changed_ends = (p.local, p.remote, p.mode, p.shared_with_me) != (local, remote, mode, shared)
        p.shared_with_me = shared
        p.name = self.name.text().strip() or self.name.placeholderText()
        p.local, p.remote, p.mode = local, remote, mode
        p.interval_min = self.interval.value()
        p.keep_versions = self.keep_versions.isChecked()
        p.gdocs = self.gdocs.currentData() if mode == "download" else "skip"
        p.skip_gdocs = p.gdocs == "skip"
        if sorted(self.unselected) != sorted(p.unselected) and mode == "bisync":
            p.initialised = False      # a different folder selection needs a fresh comparison
        p.unselected = list(self.unselected)
        p.conflict = self.conflict.currentData()
        p.max_delete = self.max_delete.value()
        p.excludes = [ln.strip() for ln in self.excludes.toPlainText().splitlines() if ln.strip()]
        if changed_ends:
            p.initialised = False      # new endpoints → bisync must resync first
            p.skipped = []
            p.last_ok = None
        self.result_pair = p
        self.accept()


# --------------------------------------------------------------------------
class MountDialog(QDialog):
    def __init__(self, rc: RcClient, remotes: dict[str, str], parent=None):
        super().__init__(parent)
        self.rc = rc
        self.setWindowTitle("Open a drive as a folder")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Open a drive as a folder", 1.3))
        lay.addWidget(muted("Your files show up in Dolphin without downloading them all. Files download "
                            "when opened and upload when saved. Needs FUSE (fuse3)."))
        form = QFormLayout()
        self.account = QComboBox()
        for n in sorted(remotes):
            self.account.addItem(n, n)
        self.sub = QLineEdit()
        self.sub.setPlaceholderText("optional sub-folder")
        form.addRow("Account", self.account)
        form.addRow("Cloud folder", self.sub)
        self.point = QLineEdit()
        pb = QPushButton(icon("folder-open"), "")
        pb.clicked.connect(self._pick)
        r = QHBoxLayout()
        r.addWidget(self.point)
        r.addWidget(pb)
        form.addRow("Show it at", r)
        self.cache = QComboBox()
        self.cache.addItem("Full: best for editing documents (recommended)", "full")
        self.cache.addItem("Writes only: lower disk use", "writes")
        self.cache.addItem("Off: streaming only", "off")
        form.addRow("Local cache", self.cache)
        self.auto = QCheckBox("Open automatically when Rclone Desk starts")
        self.auto.setChecked(True)
        form.addRow(self.auto)
        lay.addLayout(form)
        self.account.currentTextChanged.connect(lambda t: self.point.setText(os.path.expanduser(f"~/{t}")))
        self.point.setText(os.path.expanduser(f"~/{self.account.currentText() or 'GoogleDrive'}"))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "Mount point", os.path.expanduser("~"))
        if d:
            self.point.setText(d)

    def _ok(self):
        mp = os.path.abspath(os.path.expanduser(self.point.text().strip()))
        if os.path.isdir(mp) and os.listdir(mp):
            QMessageBox.warning(self, "Folder not empty", f"{mp} must be an empty folder.")
            return
        os.makedirs(mp, exist_ok=True)
        remote = f"{self.account.currentData()}:{self.sub.text().strip().strip('/')}"
        self.result_mount = Mount(remote=remote, mountpoint=mp, auto=self.auto.isChecked(),
                                  cache_mode=self.cache.currentData())
        self.accept()
