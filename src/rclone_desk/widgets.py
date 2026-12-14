"""Reusable visual building blocks (cards, badges, headers)."""
from __future__ import annotations

import time

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPalette
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMenu, QProgressBar, QPushButton,
                             QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from .store import MODES, Pair

GREEN, AMBER, RED, BLUE = "#27ae60", "#f39c12", "#da4453", "#3daee9"   # Breeze accents


def icon(*names: str) -> QIcon:
    for n in names:
        ic = QIcon.fromTheme(n)
        if not ic.isNull():
            return ic
    return QIcon()


def human_bytes(n: float | None) -> str:
    if n is None:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def ago(ts: float) -> str:
    if not ts:
        return "never"
    d = time.time() - ts
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    return time.strftime("%d %b %H:%M", time.localtime(ts))


def heading(text: str, size=1.6, bold=True) -> QLabel:
    lab = QLabel(text)
    f = lab.font()
    f.setPointSizeF(f.pointSizeF() * size)
    f.setBold(bold)
    lab.setFont(f)
    return lab


def muted(text: str = "", wrap=True) -> QLabel:
    lab = QLabel(text)
    lab.setWordWrap(wrap)
    lab.setProperty("muted", True)
    return lab


class Badge(QLabel):
    def __init__(self, text="", color=BLUE, parent=None):
        super().__init__(text, parent)
        self.set(text, color)

    def set(self, text, color):
        self.setText(text)
        c = QColor(color)
        self.setStyleSheet(
            f"QLabel{{color:{color};background:rgba({c.red()},{c.green()},{c.blue()},38);"
            "border-radius:9px;padding:2px 9px;font-weight:600;}")


class Card(QFrame):
    """A rounded panel that follows the palette (light & dark)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)


class PairCard(Card):
    sync_now = pyqtSignal(str)
    stop = pyqtSignal(str)
    edit = pyqtSignal(str)
    preview = pyqtSignal(str)
    repair = pyqtSignal(str)
    remove = pyqtSignal(str)
    toggle = pyqtSignal(str)
    open_local = pyqtSignal(str)
    archive = pyqtSignal(str)
    verify = pyqtSignal(str)

    def __init__(self, pair: Pair, parent=None):
        super().__init__(parent)
        self.pid = pair.id
        root = QHBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(14)

        self.glyph = QLabel()
        self.glyph.setFixedSize(40, 40)
        self.glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.glyph, 0, Qt.AlignmentFlag.AlignTop)

        mid = QVBoxLayout()
        mid.setSpacing(4)
        top = QHBoxLayout()
        self.title = heading(pair.name, 1.15)
        self.mode = Badge()
        self.state = Badge()
        top.addWidget(self.title)
        top.addWidget(self.mode)
        top.addStretch(1)
        top.addWidget(self.state)
        mid.addLayout(top)
        self.route = muted(wrap=False)
        self.route.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        mid.addWidget(self.route)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.hide()
        mid.addWidget(self.bar)
        self.detail = muted()
        mid.addWidget(self.detail)
        root.addLayout(mid, 1)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.go = QPushButton(icon("view-refresh", "emblem-synchronizing"), "Sync now")
        self.go.clicked.connect(self._go)
        btns.addWidget(self.go)
        more = QToolButton()
        more.setIcon(icon("overflow-menu", "application-menu", "open-menu"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more.setAutoRaise(True)
        self.menu = QMenu(self)
        self.a_open = self.menu.addAction(icon("folder-open"), "Open local folder", lambda: self.open_local.emit(self.pid))
        self.a_prev = self.menu.addAction(icon("view-preview", "document-preview"), "Preview changes (dry run)", lambda: self.preview.emit(self.pid))
        self.a_edit = self.menu.addAction(icon("document-edit", "configure"), "Edit…", lambda: self.edit.emit(self.pid))
        self.a_pause = self.menu.addAction("", lambda: self.toggle.emit(self.pid))
        self.menu.addAction(icon("edit-undo", "document-revert"), "Replaced and deleted files…", lambda: self.archive.emit(self.pid))
        self.menu.addAction(icon("dialog-ok-apply", "emblem-checked"), "Verify both sides match…", lambda: self.verify.emit(self.pid))
        self.a_repair = self.menu.addAction(icon("tools-wizard", "run-build"), "Repair (fresh resync)", lambda: self.repair.emit(self.pid))
        self.menu.addSeparator()
        self.menu.addAction(icon("list-remove", "edit-delete"), "Remove pair (keeps files)", lambda: self.remove.emit(self.pid))
        more.setMenu(self.menu)
        btns.addWidget(more)
        root.addLayout(btns)
        self.running = False
        self.update_from(pair, False)

    def _go(self):
        (self.stop if self.running else self.sync_now).emit(self.pid)

    def update_from(self, pair: Pair, running: bool, queued=False):
        self.running = running or queued
        self.title.setText(pair.name)
        self.mode.set(MODES[pair.mode][0], BLUE)
        arrow = {"bisync": "⇄", "upload": "→", "backup": "→", "download": "←"}[pair.mode]
        self.route.setText(f"{pair.local}   {arrow}   {pair.remote}")
        self.a_pause.setText("Resume automatic sync" if not pair.enabled else "Pause automatic sync")
        self.a_pause.setIcon(icon("media-playback-start" if not pair.enabled else "media-playback-pause"))
        self.a_repair.setVisible(pair.mode == "bisync")
        sched = "manual" if pair.interval_min == 0 else f"every {pair.interval_min} min"
        if running or queued:
            self.state.set("Queued" if queued else "Syncing…", BLUE)
            self.go.setText("Stop")
            self.go.setIcon(icon("process-stop", "media-playback-stop"))
            self._glyph("emblem-synchronizing", "view-refresh")
            self.bar.setVisible(True)
            if queued:
                self.bar.setRange(0, 0)
            return
        self.bar.hide()
        self.go.setText("Sync now")
        self.go.setIcon(icon("view-refresh", "emblem-synchronizing"))
        if not pair.enabled:
            self.state.set("Paused", AMBER)
            self._glyph("media-playback-pause")
        elif pair.last_ok is None:
            self.state.set("Not synced yet", AMBER)
            self._glyph("emblem-question", "dialog-question")
        elif pair.last_ok:
            self.state.set("Up to date", GREEN)
            self._glyph("emblem-checked", "emblem-ok-symbolic", "dialog-ok")
        else:
            self.state.set("Needs attention", RED)
            self._glyph("emblem-error", "dialog-error")
        self.detail.setText(f"Last sync {ago(pair.last_run)} · {sched}"
                            + (f" · {pair.last_msg}" if pair.last_msg else ""))

    def _glyph(self, *names):
        self.glyph.setPixmap(icon(*names).pixmap(32, 32))

    def show_progress(self, stats: dict):
        total, done = stats.get("totalBytes", 0), stats.get("bytes", 0)
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(done / total * 1000))
        else:
            self.bar.setRange(0, 0)
        cur = stats.get("transferring") or []
        name = cur[0].get("name", "") if cur else ""
        eta = stats.get("eta")
        bits = [f"{human_bytes(done)} of {human_bytes(total)}" if total else "Checking files…",
                f"{human_bytes(stats.get('speed', 0))}/s" if stats.get("speed") else "",
                f"{int(eta)}s left" if eta else "",
                name]
        self.detail.setText(" · ".join(b for b in bits if b))


TYPE_LABELS = {"drive": "Google Drive", "onedrive": "OneDrive", "dropbox": "Dropbox", "box": "Box",
               "pcloud": "pCloud", "webdav": "WebDAV", "sftp": "SFTP", "s3": "S3", "b2": "Backblaze B2",
               "crypt": "Encrypted", "alias": "Alias", "memory": "Memory", "union": "Combined",
               "chunker": "Split files", "compress": "Compressed"}
TYPE_ICONS = {"drive": ("folder-gdrive", "google-drive"), "onedrive": ("folder-onedrive",),
              "dropbox": ("folder-dropbox",), "crypt": ("folder-locked", "document-encrypt"),
              "sftp": ("folder-remote", "network-server"), "webdav": ("folder-nextcloud", "folder-remote")}


class AccountCard(Card):
    remove = pyqtSignal(str)
    browse = pyqtSignal(str)
    own_key = pyqtSignal(str)
    empty_trash = pyqtSignal(str)
    dedupe = pyqtSignal(str)

    def __init__(self, name: str, rtype: str, cfg: dict | None = None, parent=None):
        super().__init__(parent)
        self.name = name
        cfg = cfg or {}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)
        g = QLabel()
        g.setPixmap(icon(*TYPE_ICONS.get(rtype, ()), "folder-cloud", "folder-remote", "network-server").pixmap(40, 40))
        lay.addWidget(g, 0, Qt.AlignmentFlag.AlignTop)
        mid = QVBoxLayout()
        top = QHBoxLayout()
        top.addWidget(heading(name, 1.15))
        top.addWidget(Badge(TYPE_LABELS.get(rtype, rtype), GREEN if rtype == "drive" else BLUE))
        shared_key = rtype == "drive" and not cfg.get("client_id")
        if shared_key:
            warn = Badge("Shared Google key", AMBER)
            warn.setToolTip("This account uses the API key all rclone users share. Google will rate-limit it "
                            "heavily from 1 April 2027. Use “Use my own key” to avoid slow syncs.")
            top.addWidget(warn)
        top.addStretch(1)
        mid.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setRange(0, 0)
        mid.addWidget(self.bar)
        self.usage = muted("Checking storage…")
        mid.addWidget(self.usage)
        if rtype == "crypt":
            mid.addWidget(muted(f"Encrypted files are stored in {cfg.get('remote', '?')}"))
        elif rtype == "union":
            mid.addWidget(muted(f"Combines {cfg.get('upstreams', '?')}"))
        elif rtype in ("chunker", "compress"):
            mid.addWidget(muted(f"Stored in {cfg.get('remote', '?')}"))
        lay.addLayout(mid, 1)
        if shared_key:
            k = QPushButton(icon("dialog-password", "password-show-on"), "Use my own key")
            k.clicked.connect(lambda: self.own_key.emit(name))
            lay.addWidget(k)
        b = QPushButton(icon("folder-open"), "Browse")
        b.clicked.connect(lambda: self.browse.emit(name))
        lay.addWidget(b)
        more = QToolButton()
        more.setIcon(icon("overflow-menu", "application-menu", "open-menu"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more.setAutoRaise(True)
        m = QMenu(self)
        if rtype == "drive":
            m.addAction(icon("dialog-password"), "Use my own Google API key…", lambda: self.own_key.emit(name))
            m.addAction(icon("edit-find", "edit-copy"), "Find duplicate names…", lambda: self.dedupe.emit(name))
        m.addAction(icon("trash-empty", "edit-delete"), "Empty this account's trash…", lambda: self.empty_trash.emit(name))
        m.addSeparator()
        m.addAction(icon("list-remove", "edit-delete"), "Disconnect this account", lambda: self.remove.emit(name))
        more.setMenu(m)
        lay.addWidget(more)

    def set_about(self, about: dict | None, err: str = ""):
        if about is None:
            self.bar.setRange(0, 1)
            self.bar.setValue(0)
            self.usage.setText(f"Storage unavailable: {err}" if err else "Storage unavailable")
            return
        used, total = about.get("used"), about.get("total")
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(used / total * 1000))
            pct = used / total * 100
            self.usage.setText(f"{human_bytes(used)} of {human_bytes(total)} used ({pct:.0f}%)"
                               + (f" · {human_bytes(about.get('trashed'))} in trash" if about.get("trashed") else ""))
        else:
            self.bar.setRange(0, 1)
            self.bar.setValue(0)
            self.usage.setText(f"{human_bytes(used)} used" if used is not None else "Connected")


class EmptyState(QWidget):
    def __init__(self, icon_names, title, text, button_text, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        g = QLabel()
        g.setPixmap(icon(*icon_names).pixmap(96, 96))
        g.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(g)
        t = heading(title, 1.4)
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(t)
        m = muted(text)
        m.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # A word-wrapped label added with an alignment flag gets its height
        # computed for the wrong width and clips its last lines; give it a
        # row of its own with stretches either side instead.
        m.setMaximumWidth(480)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(m, 4)
        row.addStretch(1)
        lay.addLayout(row)
        self.button = QPushButton(button_text)
        self.button.setDefault(True)
        self.button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        lay.addSpacing(8)
        lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(2)


def stylesheet(pal: QPalette) -> str:
    base = pal.color(QPalette.ColorRole.Base)
    win = pal.color(QPalette.ColorRole.Window)
    text = pal.color(QPalette.ColorRole.WindowText)
    hl = pal.color(QPalette.ColorRole.Highlight)
    dark = win.lightness() < 128
    card = base.lighter(112) if dark else base
    border = text.name() + ("22" if dark else "1a")
    side = win.darker(108) if not dark else win.darker(125)
    mut = QColor(text)
    mut.setAlpha(160)
    return f"""
    #card {{ background:{card.name()}; border:1px solid {QColor(border).name(QColor.NameFormat.HexArgb)}; border-radius:12px; }}
    #card:hover {{ border-color:{hl.name()}; }}
    #banner {{ background:rgba({hl.red()},{hl.green()},{hl.blue()},50); border-bottom:1px solid {hl.name()}; }}
    #sidebar {{ background:{side.name()}; border:none; padding:8px 6px; }}
    #sidebar::item {{ border-radius:8px; padding:9px 10px; margin:2px 0; }}
    #sidebar::item:selected {{ background:{hl.name()}; color:{pal.color(QPalette.ColorRole.HighlightedText).name()}; }}
    #sidebar::item:hover:!selected {{ background:{QColor(hl.red(), hl.green(), hl.blue(), 40).name(QColor.NameFormat.HexArgb)}; }}
    QLabel[muted="true"] {{ color:rgba({mut.red()},{mut.green()},{mut.blue()},160); }}
    QProgressBar {{ border:none; border-radius:3px; background:{QColor(text.red(), text.green(), text.blue(), 30).name(QColor.NameFormat.HexArgb)}; }}
    QProgressBar::chunk {{ border-radius:3px; background:{hl.name()}; }}
    QScrollArea {{ border:none; background:transparent; }}
    #page {{ background:transparent; }}
    """
