"""Main window: sidebar navigation, pages, tray icon."""
from __future__ import annotations

import logging
import os
import time

from PyQt6.QtCore import QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import QAction, QCloseEvent, QDesktopServices, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                             QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QSplitter,
                             QStackedWidget, QSystemTrayIcon, QTableWidget, QTableWidgetItem,
                             QToolButton, QVBoxLayout, QWidget)

from . import paths, serve, vault
from .accounts import (ClientIdDialog, CryptDialog, FormAccountDialog, OAuthAccountDialog, ProviderPicker,
                       UnionDialog, WrapDialog)
from .browser import FileBrowser
from .dialogs import ConnectDriveDialog, MountDialog, PairDialog
from .engine import Event, SyncEngine
from .rc import RcClient
from .store import DRIVE_CHUNKS_MB, Store, rclone_env
from .tools import AnalyzerDialog, ArchiveDialog, DedupeDialog, TransferDialog, VerifyDialog
from .updater import Updater, installed_version, vtuple
from .widgets import (AMBER, BLUE, GREEN, RED, AccountCard, Badge, Card, EmptyState, PairCard,
                      heading, human_bytes, icon, muted, stylesheet)

log = logging.getLogger("rclone-desk.ui")


def app_icon() -> QIcon:
    ic = QIcon.fromTheme(paths.APP_ID)
    if ic.isNull():
        here = os.path.join(os.path.dirname(__file__), "..", "..", "data", f"{paths.APP_ID}.svg")
        ic = QIcon(os.path.abspath(here))
    return ic


class Page(QWidget):
    """Header (title, subtitle, actions) above a scrolling body."""

    def __init__(self, title, subtitle=""):
        super().__init__()
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 22, 28, 12)
        outer.setSpacing(14)
        head = QHBoxLayout()
        tl = QVBoxLayout()
        tl.setSpacing(2)
        self.title = heading(title, 1.8)
        self.subtitle = muted(subtitle)
        tl.addWidget(self.title)
        tl.addWidget(self.subtitle)
        head.addLayout(tl, 1)
        self.action_row = QHBoxLayout()
        head.addLayout(self.action_row)
        outer.addLayout(head)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.body_w = QWidget()
        self.body_w.setObjectName("page")
        self.body = QVBoxLayout(self.body_w)
        self.body.setContentsMargins(0, 0, 6, 0)
        self.body.setSpacing(10)
        self.body.addStretch(1)
        self.scroll.setWidget(self.body_w)
        self.stack.addWidget(self.scroll)

    def add_action(self, text, icon_names, slot, primary=False):
        b = QPushButton(icon(*icon_names), text)
        b.clicked.connect(slot)
        if primary:
            b.setDefault(True)
        self.action_row.addWidget(b)
        return b

    def clear_body(self):
        while self.body.count() > 1:
            w = self.body.takeAt(0).widget()
            if w:
                w.deleteLater()

    def add_card(self, w):
        self.body.insertWidget(self.body.count() - 1, w)


class MainWindow(QMainWindow):
    def __init__(self, rc: RcClient, store: Store, engine: SyncEngine):
        super().__init__()
        self.rc, self.store, self.engine = rc, store, engine
        self.remotes: dict[str, str] = {}
        self.remote_cfg: dict[str, dict] = {}
        self.share_ids: dict[str, str] = {}      # Share.id -> running rclone server id
        self.restart_requested = False
        self.updater = Updater(self)
        self.cards: dict[str, PairCard] = {}
        self.acct_cards: dict[str, AccountCard] = {}
        self.quitting = False
        self.setWindowTitle(paths.APP_NAME)
        self.setWindowIcon(app_icon())
        self.resize(1040, 700)
        self.setMinimumSize(760, 500)

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        side = QWidget()
        side.setObjectName("sidebar")
        side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        side.setFixedWidth(220)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(10, 16, 10, 12)
        brand = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(34, 34))
        brand.addWidget(logo)
        bt = QVBoxLayout()
        bt.setSpacing(0)
        bt.addWidget(heading(paths.APP_NAME, 1.15))
        bt.addWidget(muted("Cloud sync"))
        brand.addLayout(bt, 1)
        sl.addLayout(brand)
        sl.addSpacing(12)
        self.nav = QListWidget()
        self.nav.setObjectName("sidebar")
        self.nav.setIconSize(QSize(22, 22))
        self.nav.setFrameShape(QListWidget.Shape.NoFrame)
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sl.addWidget(self.nav, 1)
        self.status_dot = Badge("Starting…", AMBER)
        sl.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignLeft)
        self.version_lbl = muted("")
        sl.addWidget(self.version_lbl)
        root.addWidget(side)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.banner = QWidget()
        self.banner.setObjectName("banner")
        self.banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(28, 8, 28, 8)
        self.banner_lbl = QLabel()
        self.banner_lbl.setOpenExternalLinks(True)
        bl.addWidget(self.banner_lbl, 1)
        self.banner_btn = QPushButton(icon("system-software-update", "download"), "Install")
        self.banner_btn.clicked.connect(self._install_update)
        bl.addWidget(self.banner_btn)
        later = QToolButton()
        later.setIcon(icon("window-close", "dialog-close"))
        later.setAutoRaise(True)
        later.setToolTip("Not now")
        later.clicked.connect(self.banner.hide)
        bl.addWidget(later)
        self.banner.hide()
        right.addWidget(self.banner)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, 1)
        root.addLayout(right, 1)
        self.setCentralWidget(central)

        self._build_sync_page()
        self._build_accounts_page()
        self._build_files_page()
        self._build_mounts_page()
        self._build_shares_page()
        self._build_activity_page()
        self._build_settings_page()
        for text, icons in [("Sync folders", ("folder-sync", "emblem-synchronizing", "view-refresh")),
                            ("Accounts", ("folder-gdrive", "folder-cloud", "user-identity")),
                            ("Files", ("system-file-manager", "folder-open", "folder")),
                            ("Drive as folder", ("drive-harddisk", "folder-remote")),
                            ("Share on network", ("network-workgroup", "folder-network", "network-server")),
                            ("Activity", ("view-statistics", "office-chart-line", "view-list-details")),
                            ("Settings", ("configure", "preferences-system"))]:
            QListWidgetItem(icon(*icons), text, self.nav)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)

        self._build_tray()
        self.apply_style()
        engine.pair_changed.connect(self._pair_changed)
        engine.progress.connect(self._progress)
        engine.log_event.connect(self._event)
        engine.finished.connect(self._finished)
        engine.busy_changed.connect(lambda _b: self._update_status())
        QTimer(self, interval=30_000, timeout=self._refresh_cards).start()
        self.updater.available.connect(self._update_available)
        self.updater.status.connect(self._update_status_text)
        self.updater.failed.connect(lambda m: (self._update_status_text(m), self.banner_btn.setEnabled(True),
                                               self._toast("Update", m, True)))
        self.updater.installed.connect(lambda _v: self._check_upgraded())
        # after a package upgrade the old code keeps running; switch to the new one
        QTimer(self, interval=60_000, timeout=self._check_upgraded).start()

    # ---- style ------------------------------------------------------------
    def apply_style(self):
        self.setStyleSheet(stylesheet(QApplication.palette()))

    def changeEvent(self, e):
        if e.type() in (e.Type.PaletteChange, e.Type.ApplicationPaletteChange):
            QTimer.singleShot(0, self.apply_style)
        super().changeEvent(e)

    # ---- sync page ----------------------------------------------------------
    def _build_sync_page(self):
        p = self.sync_page = Page("Sync folders", "Keep folders on this computer and Google Drive in step.")
        self.sync_all_btn = p.add_action("Sync all", ("view-refresh",), self.sync_all)
        p.add_action("Add sync folder", ("list-add",), self.add_pair, primary=True)
        self.empty_sync = EmptyState(("folder-gdrive", "folder-cloud"), "Let's get your Drive syncing",
                                     "Connect your Google account, then choose a folder on this computer to keep "
                                     "in sync with a folder in Drive.", "Connect Google Drive")
        self.empty_sync.button.clicked.connect(self._empty_action)
        p.stack.addWidget(self.empty_sync)
        self.pages.addWidget(p)

    def _empty_action(self):
        (self.connect_drive if not self.remotes else self.add_pair)()

    def _rebuild_pairs(self):
        p = self.sync_page
        p.clear_body()
        self.cards.clear()
        if not self.store.pairs:
            self.empty_sync.findChild(QPushButton).setText(
                "Connect Google Drive" if not self.remotes else "Add your first sync folder")
            labels = self.empty_sync.findChildren(QLabel)
            labels[1].setText("Let's get your Drive syncing" if not self.remotes else "Choose what to sync")
            p.stack.setCurrentIndex(1)
            self.sync_all_btn.setEnabled(False)
        else:
            p.stack.setCurrentIndex(0)
            self.sync_all_btn.setEnabled(True)
        for pair in self.store.pairs:
            c = PairCard(pair)
            c.sync_now.connect(lambda pid: self.engine.run(pid))
            c.stop.connect(self.stop_pair)
            c.preview.connect(lambda pid: self.engine.run(pid, dry=True))
            c.repair.connect(self.repair_pair)
            c.edit.connect(self.edit_pair)
            c.remove.connect(self.remove_pair)
            c.toggle.connect(self.toggle_pair)
            c.open_local.connect(lambda pid: QDesktopServices.openUrl(
                QUrl.fromLocalFile(self.store.pair(pid).local)))
            c.archive.connect(lambda pid: ArchiveDialog(self.rc, self.engine, self.store.pair(pid),
                                                        self.store.settings.keep_days, self).exec())
            c.verify.connect(self.verify_pair)
            self.cards[pair.id] = c
            p.add_card(c)
            self._pair_changed(pair.id)
        self._update_status()

    def _refresh_cards(self):
        for pid in self.cards:
            self._pair_changed(pid)

    def _pair_changed(self, pid):
        c, pair = self.cards.get(pid), self.store.pair(pid)
        if c and pair:
            queued = any(q[0] == pid for q in self.engine.queue)
            c.update_from(pair, pid in self.engine.running, queued)
        self._update_status()

    def _progress(self, pid, stats):
        c = self.cards.get(pid)
        if c:
            c.show_progress(stats)
        self._update_transfers(stats)

    def add_pair(self):
        if not self.remotes:
            if QMessageBox.question(self, "No account yet", "Connect a Google Drive account first?") \
                    == QMessageBox.StandardButton.Yes:
                self.connect_drive()
            return
        d = PairDialog(self.rc, self.remotes, parent=self)
        if d.exec():
            self.store.pairs.append(d.result_pair)
            self.store.save()
            self._rebuild_pairs()
            self.engine.run(d.result_pair.id)

    def edit_pair(self, pid):
        pair = self.store.pair(pid)
        if self.engine.is_running(pid):
            QMessageBox.information(self, "Busy", "Wait for this folder to finish syncing, then edit it.")
            return
        d = PairDialog(self.rc, self.remotes, pair, self)
        if d.exec():
            self.store.save()
            self._rebuild_pairs()

    def remove_pair(self, pid):
        pair = self.store.pair(pid)
        if QMessageBox.question(self, "Remove sync folder",
                                f"Stop syncing “{pair.name}”?\n\nNo files are deleted, "
                                "on this computer or in the cloud.") != QMessageBox.StandardButton.Yes:
            return
        self.engine.stop(pid)
        self.store.pairs.remove(pair)
        self.store.save()
        self._rebuild_pairs()

    def toggle_pair(self, pid):
        pair = self.store.pair(pid)
        pair.enabled = not pair.enabled
        self.store.save()
        self._pair_changed(pid)

    def stop_pair(self, pid):
        pair = self.store.pair(pid)
        # The bundled rclone wraps a stopped bisync up gracefully (see patches/),
        # finishing the file in flight and saving its listings, so no resync is needed.
        self.engine.stop(pid)

    def verify_pair(self, pid):
        if self.engine.is_running(pid):
            QMessageBox.information(self, "Busy", "Wait for this folder to finish syncing, then verify it.")
            return
        VerifyDialog(self.rc, self.engine, self.store.pair(pid), self).exec()

    def repair_pair(self, pid):
        pair = self.store.pair(pid)
        if QMessageBox.question(self, "Repair sync",
                                f"Run a fresh resync of “{pair.name}”?\n\nBoth sides are compared file by "
                                "file. Where a file differs the newer copy wins; nothing is deleted."
                                ) == QMessageBox.StandardButton.Yes:
            self.engine.run(pid, resync=True)

    def sync_all(self):
        for p in self.store.pairs:
            if p.enabled:
                self.engine.run(p.id)

    # ---- accounts -----------------------------------------------------------
    def _build_accounts_page(self):
        p = self.acct_page = Page("Accounts", "Cloud accounts on this computer: Google Drive and any other service rclone supports.")
        p.add_action("Refresh", ("view-refresh",), self.refresh_remotes)
        p.add_action("Add account", ("list-add",), self.add_account, primary=True)
        e = EmptyState(("folder-gdrive", "folder-cloud"), "No accounts yet",
                       "Connect a Google account to start syncing.", "Connect Google Drive")
        e.button.clicked.connect(self.connect_drive)
        p.stack.addWidget(e)
        self.pages.addWidget(p)

    def refresh_remotes(self, then=None):
        def ok(res):
            self.remote_cfg = {n: (v or {}) for n, v in res.items()}
            self.remotes = {n: v.get("type", "?") for n, v in self.remote_cfg.items()}
            self.engine.remote_types = dict(self.remotes)
            self._rebuild_accounts()
            self._rebuild_pairs()
            self.browser.set_accounts(self.remotes)
            if then:
                then()

        self.rc.call("config/dump", {}, ok, lambda e: self._toast("Could not read rclone config", e, True))

    def _rebuild_accounts(self):
        p = self.acct_page
        p.clear_body()
        self.acct_cards.clear()
        p.stack.setCurrentIndex(0 if self.remotes else 1)
        for name, typ in sorted(self.remotes.items(), key=lambda kv: (kv[1] != "drive", kv[0])):
            c = AccountCard(name, typ, self.remote_cfg.get(name))
            c.remove.connect(self.remove_remote)
            c.browse.connect(self.browse_account)
            c.own_key.connect(self.own_key)
            c.empty_trash.connect(self.empty_trash)
            c.dedupe.connect(lambda n: DedupeDialog(self.rc, n, self).exec())
            self.acct_cards[name] = c
            p.add_card(c)
            self.rc.call("operations/about", {"fs": f"{name}:"},
                         lambda r, c=c: c.set_about(r), lambda e, c=c: c.set_about(None, e.splitlines()[0][:120]))

    def browse_account(self, name):
        self.browser.account.setCurrentIndex(max(0, self.browser.account.findData(name)))
        self.nav.setCurrentRow(2)

    def add_account(self):
        pick = ProviderPicker(self)
        if not pick.exec():
            return
        key, label, kind = pick.choice()
        if kind == "drive":
            return self.connect_drive()
        if kind == "crypt":
            d = CryptDialog(self.rc, self.remotes, self)
        elif kind == "union":
            d = UnionDialog(self.rc, self.remotes, self)
        elif kind == "wrap":
            d = WrapDialog(self.rc, key, self.remotes, self)
        elif kind == "oauth":
            d = OAuthAccountDialog(self.rc, key, label, set(self.remotes), self)
        else:
            d = FormAccountDialog(self.rc, key, label, set(self.remotes), self)
        if d.exec():
            self._toast(f"{label} connected", f"“{d.created}” is ready to use.")
        self.refresh_remotes()

    def own_key(self, name):
        if ClientIdDialog(self.rc, name, self).exec():
            self._toast("Google API key saved", f"“{name}” now uses your own key.")
        self.refresh_remotes()

    def empty_trash(self, name):
        if QMessageBox.warning(self, "Empty trash",
                               f"Permanently delete everything in the trash of “{name}”?\n\n"
                               "This frees the storage it uses and cannot be undone.",
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel) \
                != QMessageBox.StandardButton.Yes:
            return
        self.rc.call("operations/cleanup", {"fs": f"{name}:"},
                     lambda _r: (self._toast("Trash emptied", name), self.refresh_remotes()),
                     lambda e: self._toast("Could not empty the trash", e, True))

    def connect_drive(self):
        d = ConnectDriveDialog(self.rc, set(self.remotes), self)
        if d.exec():
            self._toast("Google Drive connected", f"“{d.created}” is ready to sync.")
            self.refresh_remotes(then=lambda: (self.nav.setCurrentRow(0), self.add_pair()) if not self.store.pairs else None)
        else:
            self.refresh_remotes()

    def remove_remote(self, name):
        used = [p.name for p in self.store.pairs if p.remote.split(":")[0] == name]
        msg = f"Disconnect “{name}” from this computer?\n\nYour files in the cloud are not touched."
        if used:
            msg += "\n\nThese sync folders use it and will stop working: " + ", ".join(used)
        if QMessageBox.warning(self, "Disconnect account", msg,
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) \
                != QMessageBox.StandardButton.Yes:
            return
        self.rc.call("config/delete", {"name": name}, lambda _r: self.refresh_remotes())

    # ---- files ---------------------------------------------------------------
    def _build_files_page(self):
        p = Page("Files", "Browse an account without syncing it: upload, download, rename, delete, share a link.")
        p.add_action("What uses space…", ("view-statistics", "office-chart-pie", "drive-harddisk"), self.analyze)
        p.add_action("Copy between accounts…", ("folder-copy", "edit-copy", "folder-sync"), self.transfer)
        self.browser = FileBrowser(self.rc)
        self.browser.notify.connect(self._toast)
        p.stack.addWidget(self.browser)
        p.stack.setCurrentWidget(self.browser)
        self.pages.addWidget(p)

    def analyze(self):
        acct = self.browser.account.currentData()
        if not acct:
            return self.add_account()
        AnalyzerDialog(self.rc, acct, self.browser.path if self.browser.mode() == "" else "", self).exec()

    def transfer(self):
        if not self.remotes:
            return self.add_account()
        TransferDialog(self.rc, self.remotes, self.browser.account.currentData() or "", self).exec()
        self.browser.go(self.browser.path)

    # ---- network shares -------------------------------------------------------
    def _build_shares_page(self):
        p = self.share_page = Page("Share on network", "Let other devices at home read a cloud folder through this computer.")
        p.add_action("Share a folder", ("list-add",), self.add_share, primary=True)
        e = EmptyState(("network-workgroup", "folder-network", "network-server"), "Stream your cloud at home",
                       "Share a cloud folder as a web page, a network folder, or a media server your TV can find. "
                       "It runs while Rclone Desk is open.", "Share a folder")
        e.button.clicked.connect(self.add_share)
        p.stack.addWidget(e)
        self.pages.addWidget(p)

    def _rebuild_shares(self):
        p = self.share_page
        p.clear_body()
        p.stack.setCurrentIndex(0 if self.store.shares else 1)
        for sh in self.store.shares:
            on = sh.id in self.share_ids
            c = Card()
            lay = QHBoxLayout(c)
            lay.setContentsMargins(16, 12, 16, 12)
            g = QLabel()
            g.setPixmap(icon("network-workgroup", "folder-network", "network-server").pixmap(36, 36))
            lay.addWidget(g)
            v = QVBoxLayout()
            t = QHBoxLayout()
            t.addWidget(heading(sh.remote, 1.1))
            t.addWidget(Badge(serve.KINDS[sh.kind][0], BLUE))
            t.addWidget(Badge("Sharing" if on else "Stopped", GREEN if on else AMBER))
            t.addStretch(1)
            v.addLayout(t)
            url = serve.share_url(sh)
            addr = QLabel(f'<a href="{url}">{url}</a>' if url.startswith("http") else url)
            addr.setOpenExternalLinks(True)
            addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            v.addWidget(addr)
            rw = serve.writable(sh)
            v.addWidget(muted(("Password protected" if sh.user else
                               f"No password: anyone on your network can {'change' if rw else 'read'} it")
                              + (" · other devices can change files" if rw else " · read-only")
                              + (" · starts with Rclone Desk" if sh.auto else "")))
            lay.addLayout(v, 1)
            tb = QPushButton(icon("media-playback-stop" if on else "media-playback-start"), "Stop" if on else "Start")
            tb.clicked.connect(lambda _=False, sh=sh, on=on: self.stop_share(sh) if on else self.start_share(sh))
            lay.addWidget(tb)
            rm = QToolButton()
            rm.setIcon(icon("edit-delete", "list-remove"))
            rm.setAutoRaise(True)
            rm.setToolTip("Remove this share")
            rm.clicked.connect(lambda _=False, sh=sh: self.forget_share(sh))
            lay.addWidget(rm)
            p.add_card(c)

    def add_share(self):
        if not self.remotes:
            self.add_account()
            return
        d = serve.ShareDialog(self.remotes, {s.port for s in self.store.shares}, self)
        if d.exec():
            self.store.shares.append(d.result_share)
            self.store.save()
            self.start_share(d.result_share)

    def start_share(self, sh, quiet=False):
        def ok(res):
            self.share_ids[sh.id] = res.get("id", "")
            log.info("share started: %s as %s on %s (id %s)", sh.remote, sh.kind, res.get("addr"), res.get("id"))
            self._rebuild_shares()
            if not quiet:
                self._toast("Sharing started", serve.share_url(sh))

        def err(e):
            self._rebuild_shares()
            self._toast(f"Could not share {sh.remote}", e, True)

        self.rc.call("serve/start", serve.start_params(sh), ok, err)

    def stop_share(self, sh, then=None):
        sid = self.share_ids.pop(sh.id, None)
        done = lambda *_: (self._rebuild_shares(), then() if then else None)   # noqa: E731
        if sid:
            self.rc.call("serve/stop", {"id": sid}, done, done)
        else:
            done()

    def forget_share(self, sh):
        def gone():
            if sh in self.store.shares:
                self.store.shares.remove(sh)
                self.store.save()
            self._rebuild_shares()
        self.stop_share(sh, gone)

    # ---- mounts ------------------------------------------------------------
    def _build_mounts_page(self):
        p = self.mount_page = Page("Drive as folder", "Browse your whole Drive in Dolphin without downloading it.")
        p.add_action("Add", ("list-add",), self.add_mount, primary=True)
        e = EmptyState(("drive-harddisk", "folder-remote"), "Open your Drive like a USB stick",
                       "Files appear instantly and download only when you open them. "
                       "Great for large drives; use Sync folders for offline work.", "Open a drive as a folder")
        e.button.clicked.connect(self.add_mount)
        p.stack.addWidget(e)
        self.pages.addWidget(p)
        self.active_mounts: set[str] = set()

    def refresh_mounts(self):
        def ok(res):
            self.active_mounts = {m.get("MountPoint") for m in res.get("mountPoints") or []}
            self._rebuild_mounts()
        self.rc.call("mount/listmounts", {}, ok, lambda e: self._rebuild_mounts())

    def _rebuild_mounts(self):
        p = self.mount_page
        p.clear_body()
        p.stack.setCurrentIndex(0 if self.store.mounts else 1)
        for m in self.store.mounts:
            c = Card()
            lay = QHBoxLayout(c)
            lay.setContentsMargins(16, 12, 16, 12)
            g = QLabel()
            g.setPixmap(icon("drive-harddisk", "folder-remote").pixmap(36, 36))
            lay.addWidget(g)
            v = QVBoxLayout()
            on = m.mountpoint in self.active_mounts
            t = QHBoxLayout()
            t.addWidget(heading(m.remote, 1.1))
            t.addWidget(Badge("Open" if on else "Closed", GREEN if on else AMBER))
            t.addStretch(1)
            v.addLayout(t)
            v.addWidget(muted(f"{m.mountpoint} · cache: {m.cache_mode}"
                              + (" · opens at start" if m.auto else "")))
            lay.addLayout(v, 1)
            if on:
                b = QPushButton(icon("folder-open"), "Show in Dolphin")
                b.clicked.connect(lambda _=False, mp=m.mountpoint: QDesktopServices.openUrl(QUrl.fromLocalFile(mp)))
                lay.addWidget(b)
            tb = QPushButton(icon("media-eject" if on else "media-playback-start"), "Close" if on else "Open")
            tb.clicked.connect(lambda _=False, m=m, on=on: self.unmount(m) if on else self.mount(m))
            lay.addWidget(tb)
            rm = QToolButton()
            rm.setIcon(icon("edit-delete", "list-remove"))
            rm.setAutoRaise(True)
            rm.setToolTip("Forget this folder")
            rm.clicked.connect(lambda _=False, m=m: self.forget_mount(m))
            lay.addWidget(rm)
            p.add_card(c)

    def add_mount(self):
        if not self.remotes:
            self.connect_drive()
            return
        d = MountDialog(self.rc, self.remotes, self)
        if d.exec():
            self.store.mounts.append(d.result_mount)
            self.store.save()
            self.mount(d.result_mount)

    def mount(self, m, quiet=False):
        try:
            os.makedirs(m.mountpoint, exist_ok=True)
        except OSError as e:
            self._toast(f"Could not open {m.remote}", f"{m.mountpoint}: {e}", True)
            return
        params = {"fs": m.remote if ":" in m.remote else m.remote + ":", "mountPoint": m.mountpoint,
                  "vfsOpt": {"CacheMode": m.cache_mode, "VFSCacheMaxAge": "24h"},
                  "mountOpt": {"VolumeName": m.remote.split(":")[0]}}
        self.rc.call("mount/mount", params,
                     lambda _r: (self.refresh_mounts(), quiet or self._toast("Drive opened", m.mountpoint)),
                     lambda e: (self.refresh_mounts(), self._toast(f"Could not open {m.remote}", e, True)))

    def unmount(self, m):
        self.rc.call("mount/unmount", {"mountPoint": m.mountpoint}, lambda _r: self.refresh_mounts(),
                     lambda e: (self.refresh_mounts(), self._toast("Could not close the drive", e, True)))

    def forget_mount(self, m):
        if m.mountpoint in self.active_mounts:
            self.unmount(m)
        self.store.mounts.remove(m)
        self.store.save()
        self._rebuild_mounts()

    # ---- activity ------------------------------------------------------------
    def _build_activity_page(self):
        p = self.act_page = Page("Activity", "What is transferring now and what happened recently.")
        p.add_action("Open log folder", ("folder-open",),
                     lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.CACHE_DIR))))
        split = QSplitter(Qt.Orientation.Vertical)
        self.xfer = QTableWidget(0, 4)
        self.xfer.setHorizontalHeaderLabels(["Transferring", "Progress", "Speed", "Size"])
        self.xfer.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.xfer.verticalHeader().hide()
        self.xfer.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.xfer.setShowGrid(False)
        self.xfer.setAlternatingRowColors(True)
        self.log_tbl = QTableWidget(0, 3)
        self.log_tbl.setHorizontalHeaderLabels(["Time", "Folder", "What happened"])
        self.log_tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.log_tbl.verticalHeader().hide()
        self.log_tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.log_tbl.setShowGrid(False)
        self.log_tbl.setWordWrap(True)
        self.live_log = QPlainTextEdit()
        self.live_log.setReadOnly(True)
        self.live_log.setMaximumBlockCount(3000)
        self.live_log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        f = self.live_log.font()
        f.setFamily("monospace")
        f.setStyleHint(f.StyleHint.Monospace)
        self.live_log.setFont(f)
        self.live_log.setPlaceholderText("rclone's log appears here as it runs.")
        split.addWidget(self.xfer)
        split.addWidget(self.log_tbl)
        split.addWidget(self.live_log)
        split.setSizes([160, 260, 220])
        self.log_since = 0
        self.log_timer = QTimer(self, interval=2000, timeout=self._poll_log)
        p.stack.addWidget(split)
        p.stack.setCurrentWidget(split)
        self.pages.addWidget(p)

    def _poll_log(self):
        def ok(res):
            if res.get("dropped") and self.log_since:
                self.live_log.appendPlainText("\u2026 (older lines skipped)")
            text = "".join(line.get("text", "") for line in res.get("lines") or [])
            if text:
                bar = self.live_log.verticalScrollBar()
                at_end = bar.value() >= bar.maximum() - 4
                self.live_log.appendPlainText(text.rstrip("\n"))
                if at_end:
                    bar.setValue(bar.maximum())
            self.log_since = res.get("next", self.log_since)

        # core/log only exists in the bundled (patched) rclone; stop polling otherwise.
        self.rc.call("core/log", {"since": self.log_since}, ok, lambda _e: self.log_timer.stop(), quiet=True)

    def _update_transfers(self, stats):
        rows = stats.get("transferring") or []
        self.xfer.setRowCount(len(rows))
        for i, t in enumerate(rows):
            vals = [t.get("name", ""), f"{t.get('percentage', 0)}%",
                    f"{human_bytes(t.get('speedAvg') or t.get('speed') or 0)}/s", human_bytes(t.get("size"))]
            for j, v in enumerate(vals):
                self.xfer.setItem(i, j, QTableWidgetItem(v))

    def _event(self, ev: Event):
        self.log_tbl.insertRow(0)
        color = {"ok": GREEN, "error": RED, "warn": AMBER}.get(ev.level)
        items = [time.strftime("%H:%M:%S", time.localtime(ev.when)), ev.pair, ev.text]
        for j, v in enumerate(items):
            it = QTableWidgetItem(v)
            if color and j == 2:
                it.setForeground(Qt.GlobalColor.darkGreen if ev.level == "ok" else
                                 (Qt.GlobalColor.red if ev.level == "error" else Qt.GlobalColor.darkYellow))
            self.log_tbl.setItem(0, j, it)
        if self.log_tbl.rowCount() > 1000:
            self.log_tbl.removeRow(self.log_tbl.rowCount() - 1)
        if not self.engine.running:
            self.xfer.setRowCount(0)

    # ---- settings -------------------------------------------------------------
    def _build_settings_page(self):
        p = Page("Settings")
        s = self.store.settings
        c = Card()
        f = QFormLayout(c)
        f.setContentsMargins(20, 18, 20, 18)
        f.setVerticalSpacing(12)
        self.cb_login = QCheckBox("Start Rclone Desk when I log in")
        self.cb_login.setChecked(paths.AUTOSTART_FILE.exists())
        self.cb_login.toggled.connect(self._set_autostart)
        f.addRow(self.cb_login)
        self.cb_min = QCheckBox("Start hidden in the system tray")
        self.cb_min.setChecked(s.start_minimized)
        f.addRow(self.cb_min)
        self.cb_tray = QCheckBox("Keep syncing in the tray when the window is closed")
        self.cb_tray.setChecked(s.close_to_tray)
        f.addRow(self.cb_tray)
        self.cb_notify = QCheckBox("Show notifications when files change or a sync fails")
        self.cb_notify.setChecked(s.notify)
        f.addRow(self.cb_notify)
        self.bw = QLineEdit(s.bwlimit)
        self.bw.setPlaceholderText("unlimited  (e.g. 2M, or 08:00,1M 19:00,off)")
        f.addRow("Bandwidth limit", self.bw)
        self.transfers = QSpinBox()
        self.transfers.setRange(1, 32)
        self.transfers.setValue(s.transfers)
        f.addRow("Files at a time", self.transfers)
        self.keep_days = QSpinBox()
        self.keep_days.setRange(0, 3650)
        self.keep_days.setSpecialValueText("forever")
        self.keep_days.setSuffix(" days")
        self.keep_days.setValue(s.keep_days)
        f.addRow("Keep replaced and deleted files for", self.keep_days)
        self.cb_updates = QCheckBox("Check for new versions of Rclone Desk when it starts")
        self.cb_updates.setChecked(s.check_updates)
        f.addRow(self.cb_updates)
        self.chunk = QComboBox()
        for mb in DRIVE_CHUNKS_MB:
            self.chunk.addItem(f"{mb} MB" + (" (normal)" if mb == 8 else ""), mb)
        self.chunk.setCurrentIndex(max(0, self.chunk.findData(s.drive_chunk_mb)))
        self.chunk.setToolTip("Bigger pieces upload large files faster on a fast connection. Each file being "
                              "uploaded keeps one piece in memory, so 64 MB with 4 files at a time uses 256 MB.")
        f.addRow("Google Drive upload piece size", self.chunk)
        self.cb_abuse = QCheckBox("Let me download files Google has flagged as malware or spam")
        self.cb_abuse.setToolTip("Google refuses to hand over files it has flagged unless you confirm you accept "
                                 "the risk. Only your own files can be downloaded this way.")
        self.cb_abuse.setChecked(s.drive_ack_abuse)
        f.addRow(self.cb_abuse)
        f.addRow(muted("The two Google Drive settings apply after Rclone Desk restarts."))
        save = QPushButton(icon("document-save"), "Apply")
        save.clicked.connect(self._save_settings)
        f.addRow(save)
        p.add_card(c)
        lock = Card()
        ll = QHBoxLayout(lock)
        ll.setContentsMargins(20, 16, 20, 16)
        lv = QVBoxLayout()
        lv.addWidget(heading("Password for saved accounts", 1.1))
        self.cfg_path = vault.config_path(self.rc.binary)
        locked = vault.is_encrypted(self.cfg_path)
        lv.addWidget(muted(
            ("The file holding your account sign-ins is encrypted. " + (
                "The keyring unlocks it when Rclone Desk starts." if vault.keyring_get()
                else "The password is asked each time Rclone Desk starts."))
            if locked else
            "The file holding your account sign-ins is not encrypted. Anyone who can read your home folder, or "
            "a backup of it, could use your cloud accounts."))
        ll.addLayout(lv, 1)
        lb = QPushButton(icon("dialog-password", "object-locked"),
                         "Remove password…" if locked else "Set a password…")
        lb.clicked.connect(self.unprotect_config if locked else self.protect_config)
        ll.addWidget(lb)
        p.add_card(lock)
        about = Card()
        al = QVBoxLayout(about)
        al.setContentsMargins(20, 16, 20, 16)
        ah = QHBoxLayout()
        ah.addWidget(heading(f"{paths.APP_NAME} {paths.VERSION}", 1.1))
        ah.addStretch(1)
        chk = QPushButton(icon("system-software-update", "view-refresh"), "Check for updates")
        chk.clicked.connect(lambda: (self.update_lbl.setText("Checking…"), self.updater.check(manual=True)))
        ah.addWidget(chk)
        al.addLayout(ah)
        self.update_lbl = muted("")
        al.addWidget(self.update_lbl)
        self.about_lbl = muted("")
        al.addWidget(self.about_lbl)
        links = QLabel('<a href="https://rclone.org/drive/">Google Drive guide</a> · '
                       '<a href="https://rclone.org/bisync/">How two-way sync works</a>')
        links.setOpenExternalLinks(True)
        al.addWidget(links)
        p.add_card(about)
        self.pages.addWidget(p)

    def _set_autostart(self, on):
        if on:
            paths.AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
            paths.AUTOSTART_FILE.write_text(
                "[Desktop Entry]\nType=Application\nName=Rclone Desk\nExec=rclone-desk --minimized\n"
                "Icon=rclone-desk\nX-GNOME-Autostart-enabled=true\nX-KDE-autostart-after=panel\n")
        elif paths.AUTOSTART_FILE.exists():
            paths.AUTOSTART_FILE.unlink()

    def _save_settings(self):
        s = self.store.settings
        s.start_minimized = self.cb_min.isChecked()
        s.close_to_tray = self.cb_tray.isChecked()
        s.notify = self.cb_notify.isChecked()
        s.bwlimit = self.bw.text().strip()
        s.transfers = self.transfers.value()
        s.keep_days = self.keep_days.value()
        s.check_updates = self.cb_updates.isChecked()
        s.drive_chunk_mb = self.chunk.currentData()
        s.drive_ack_abuse = self.cb_abuse.isChecked()
        self.store.save()
        self.apply_rclone_settings(announce=True)
        if rclone_env(s) != self.rc.extra_env:
            log.info("Drive settings changed to %s (running with %s); restart needed", rclone_env(s), self.rc.extra_env)
            if QMessageBox.question(self, "Restart needed",
                                    "The Google Drive settings apply after a restart. Restart Rclone Desk now?\n\n"
                                    "Open drives and network shares close for a moment."
                                    ) == QMessageBox.StandardButton.Yes:
                self._restart()

    # ---- password for the saved accounts ---------------------------------------
    def _idle_or_explain(self) -> bool:
        if self.engine.running or self.engine.queue or self.browser.jobs:
            QMessageBox.information(self, "Busy", "Wait for the running syncs and transfers to finish first.")
            return False
        return True

    def protect_config(self):
        if not self._idle_or_explain():
            return
        d = vault.SetPasswordDialog(self)
        if not d.exec():
            return
        # rclone must not be running: it would write the file back unencrypted
        log.info("stopping rclone to encrypt %s", self.cfg_path)
        self.rc.stop()
        err = vault.set_password(self.rc.binary, self.cfg_path, d.password())
        if err:
            QMessageBox.critical(self, "Password not set",
                                 f"rclone could not encrypt the file, so nothing was changed:\n\n{err}")
        elif d.remember.isChecked() and not vault.keyring_set(d.password()):
            QMessageBox.warning(self, "Keyring", "The file is encrypted, but the keyring did not save the password. "
                                                 "You will be asked for it when Rclone Desk starts.")
        elif not d.remember.isChecked():
            vault.keyring_clear()
        self._restart()

    def unprotect_config(self):
        if not self._idle_or_explain():
            return
        pw, ok = QInputDialog.getText(self, "Remove password", "Type the current password to stop encrypting the "
                                                               "file that holds your account sign-ins:",
                                      QLineEdit.EchoMode.Password)
        if not ok:
            return
        if not vault.check(self.rc.binary, pw):
            QMessageBox.warning(self, "Remove password", "That is not the current password.")
            return
        log.info("stopping rclone to decrypt %s", self.cfg_path)
        self.rc.stop()
        err = vault.remove_password(self.rc.binary, self.cfg_path, pw)
        if err:
            QMessageBox.critical(self, "Password not removed", f"rclone could not decrypt the file:\n\n{err}")
        else:
            vault.keyring_clear()
        self._restart()

    def _restart(self):
        """Quit and start again (app.main re-executes itself)."""
        log.info("restart requested")
        self.restart_requested = True
        self.quitting = True
        self.tray.hide()
        QApplication.quit()

    def apply_rclone_settings(self, announce=False):
        s = self.store.settings
        self.rc.call("core/bwlimit", {"rate": s.bwlimit or "off"},
                     err=lambda e: self._toast("Bandwidth limit not valid", e, True))
        self.rc.call("options/set", {"main": {"Transfers": s.transfers}},
                     (lambda _r: self._toast("Settings applied", "")) if announce else None)

    # ---- updates ---------------------------------------------------------------
    def _update_available(self, version, _notes):
        page = f'<a href="https://github.com/Joey-Magnus/rclone-desk/releases/tag/v{version}">Release notes</a>'
        self.banner_lbl.setText(f"<b>Rclone Desk {version} is available.</b> You have {paths.VERSION}. {page}")
        self.banner_btn.setText("Install" if self.updater.can_install() else "Download")
        self.banner_btn.setEnabled(True)
        self.banner.show()
        self.update_lbl.setText(f"Version {version} is available.")
        self._toast("Update available", f"Rclone Desk {version} is ready to install.")

    def _install_update(self):
        if not self.updater.can_install():
            # not installed from the .deb, or no checksum to verify against
            QDesktopServices.openUrl(QUrl("https://github.com/Joey-Magnus/rclone-desk/releases/latest"))
            return
        self.banner_btn.setEnabled(False)
        self.updater.install()

    def _update_status_text(self, text):
        self.update_lbl.setText(text)
        if self.banner.isVisible():
            self.banner_lbl.setText(text)

    def _check_upgraded(self):
        """Restart into a newer version installed while this one was running."""
        disk = installed_version()
        if vtuple(disk) <= vtuple(paths.VERSION) or self.restart_requested:
            return
        if self.engine.running or self.browser.jobs or QApplication.activeModalWidget():
            log.info("version %s is installed; restarting once idle", disk)
            self.banner_lbl.setText(f"<b>Rclone Desk {disk} is installed.</b> It starts as soon as the current work finishes.")
            self.banner_btn.hide()
            self.banner.show()
            return
        log.info("version %s is installed (running %s): restarting", disk, paths.VERSION)
        self._restart()

    # ---- status / tray -------------------------------------------------------
    def _build_tray(self):
        self.tray = QSystemTrayIcon(app_icon(), self)
        m = QMenu()
        m.addAction(icon("window"), "Open Rclone Desk", self.show_front)
        m.addAction(icon("view-refresh"), "Sync all now", self.sync_all)
        self.pause_act = QAction(self)
        self.pause_act.triggered.connect(self.toggle_pause)
        m.addAction(self.pause_act)
        m.addSeparator()
        m.addAction(icon("application-exit"), "Quit", self.quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.toggle_visible() if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()
        self._update_pause()

    def toggle_pause(self):
        self.store.settings.paused = not self.store.settings.paused
        self.store.save()
        self._update_pause()
        self._update_status()

    def _update_pause(self):
        p = self.store.settings.paused
        self.pause_act.setText("Resume automatic sync" if p else "Pause automatic sync")
        self.pause_act.setIcon(icon("media-playback-start" if p else "media-playback-pause"))

    def _update_status(self):
        n_run = len(self.engine.running) + len(self.engine.queue)
        bad = [p for p in self.store.pairs if p.last_ok is False]
        if not self.rc.version:
            text, col = "Starting…", AMBER
        elif n_run:
            text, col = f"Syncing {n_run} folder{'s' * (n_run > 1)}…", BLUE
        elif self.store.settings.paused:
            text, col = "Paused", AMBER
        elif bad:
            text, col = f"{len(bad)} need{'s' * (len(bad) == 1)} attention", RED
        elif self.store.pairs:
            text, col = "Everything up to date", GREEN
        else:
            text, col = "Ready", GREEN
        self.status_dot.set(text, col)
        self.tray.setToolTip(f"{paths.APP_NAME}: {text}")
        self.sync_page.subtitle.setText(
            text + " · Keep folders on this computer and Google Drive in step." if self.store.pairs
            else "Keep folders on this computer and Google Drive in step.")

    def _finished(self, pid, ok, msg):
        pair = self.store.pair(pid)
        if msg and pair:
            self._toast(f"{pair.name}: {'synced' if ok else 'sync failed'}", msg.splitlines()[0], not ok)

    def _toast(self, title, text, error=False):
        log.log(logging.ERROR if error else logging.INFO, "notify: %s %s", title, text)
        if self.store.settings.notify or error:
            self.tray.showMessage(title, text[:300],
                                  QSystemTrayIcon.MessageIcon.Critical if error else QSystemTrayIcon.MessageIcon.Information,
                                  8000 if error else 4000)

    def show_front(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def toggle_visible(self):
        self.hide() if self.isVisible() else self.show_front()

    # ---- lifecycle -----------------------------------------------------------
    def on_ready(self, version):
        self.version_lbl.setText(f"rclone {version}")
        self.about_lbl.setText(f"Powered by rclone {version}. Logs: {paths.CACHE_DIR}")
        self.apply_rclone_settings()
        self.refresh_remotes()
        self.refresh_mounts()
        for m in self.store.mounts:
            if m.auto:
                self.mount(m, quiet=True)
        self._rebuild_shares()
        for sh in self.store.shares:
            if sh.auto:
                self.start_share(sh, quiet=True)
        if self.store.settings.check_updates:
            self.updater.start()
        self.engine.start()
        self.log_timer.start()
        self._poll_log()
        self._update_status()

    def closeEvent(self, e: QCloseEvent):
        if not self.quitting and self.store.settings.close_to_tray and QSystemTrayIcon.isSystemTrayAvailable():
            e.ignore()
            self.hide()
            return
        self.quit()

    def quit(self):
        if self.engine.running and QMessageBox.question(
                self, "Quit", "A sync is still running. Quit anyway? It will be stopped.") \
                != QMessageBox.StandardButton.Yes:
            return
        self.quitting = True
        self.tray.hide()
        QApplication.quit()
