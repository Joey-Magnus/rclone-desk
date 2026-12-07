"""Share a cloud folder with other devices on the local network (rclone serve)."""
from __future__ import annotations

import socket

from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLineEdit,
                             QMessageBox, QSpinBox, QVBoxLayout)

from .store import Share
from .widgets import heading, muted

KINDS = {
    "http": ("Web page", "Open in any browser to view and download files. Read-only."),
    "webdav": ("Network folder (WebDAV)", "Connect from a file manager on another computer or phone. Read-only."),
    "dlna": ("Media server (DLNA)", "Smart TVs and media players find it by themselves. No password possible."),
}


def lan_ip() -> str:
    """This computer's address on the local network (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def share_url(sh: Share) -> str:
    if sh.kind == "dlna":
        return "appears on TVs and media players as a media server"
    return f"http://{lan_ip()}:{sh.port}/"


def start_params(sh: Share) -> dict:
    p = {"type": sh.kind, "fs": sh.remote, "addr": f":{sh.port}", "vfsOpt": {"ReadOnly": True}}
    if sh.kind != "dlna" and sh.user and sh.password:
        p.update({"user": sh.user, "pass": sh.password})
    return p


class ShareDialog(QDialog):
    def __init__(self, remotes: dict[str, str], used_ports: set[int], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Share on the network")
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Share a cloud folder on your network", 1.3))
        lay.addWidget(muted("Other devices on the same Wi-Fi or wired network can read the folder through this "
                            "computer, without signing in to your cloud account. It runs while Rclone Desk is open."))
        form = QFormLayout()
        self.account = QComboBox()
        for n in sorted(remotes):
            self.account.addItem(n, n)
        form.addRow("Account", self.account)
        self.sub = QLineEdit()
        self.sub.setPlaceholderText("folder to share, empty = everything")
        form.addRow("Cloud folder", self.sub)
        self.kind = QComboBox()
        for k, (label, _d) in KINDS.items():
            self.kind.addItem(label, k)
        form.addRow("Share as", self.kind)
        self.kind_help = muted("")
        form.addRow(self.kind_help)
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        port = 8080
        while port in used_ports:
            port += 1
        self.port.setValue(port)
        form.addRow("Port", self.port)
        self.user = QLineEdit()
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("User name", self.user)
        form.addRow("Password", self.pw)
        self.auto = QCheckBox("Start sharing whenever Rclone Desk starts")
        form.addRow(self.auto)
        lay.addLayout(form)
        self.kind.currentIndexChanged.connect(self._kind)
        self._kind()
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Start sharing")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _kind(self):
        k = self.kind.currentData()
        self.kind_help.setText(KINDS[k][1])
        for w in (self.user, self.pw):
            w.setEnabled(k != "dlna")

    def _ok(self):
        k = self.kind.currentData()
        user, pw = self.user.text().strip(), self.pw.text()
        if bool(user) != bool(pw):
            QMessageBox.warning(self, "Password", "Fill in both the user name and the password, or neither.")
            return
        if not (user and pw) and QMessageBox.warning(
                self, "No password",
                "Without a password, anyone on your network can read these files"
                + (" (media servers cannot have one)" if k == "dlna" else "") + ". Share anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        self.result_share = Share(remote=f"{self.account.currentData()}:{self.sub.text().strip().strip('/')}",
                                  kind=k, port=self.port.value(), user=user, password=pw, auto=self.auto.isChecked())
        self.accept()
