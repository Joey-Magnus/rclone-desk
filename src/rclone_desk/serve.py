"""Share a cloud folder with other devices on the local network (rclone serve)."""
from __future__ import annotations

import socket

from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLineEdit,
                             QMessageBox, QSpinBox, QVBoxLayout)

from .store import Share
from .widgets import heading, muted

KINDS = {
    "http": ("Web page", "Open in any browser to view and download files. Always read-only."),
    "webdav": ("Network folder (WebDAV)", "Connect from a file manager on another computer or phone."),
    "dlna": ("Media server (DLNA)", "Smart TVs and media players find it by themselves. No password possible."),
    "sftp": ("SFTP server", "For file managers and backup tools that speak SFTP (SSH file transfer)."),
    "ftp": ("FTP server", "For older devices such as scanners and cameras. FTP sends passwords unencrypted."),
    "s3": ("S3 server", "For apps that store data in S3-compatible storage. The user name and password are "
                        "the access key and the secret key; each top-level folder appears as a bucket."),
    "nfs": ("NFS share", "For Linux and macOS computers. No password possible; the other computer mounts it."),
    "restic": ("Restic backup target", "Lets the restic backup program on other computers back up into this "
                                       "cloud folder. Always writable."),
}
NO_PASSWORD = {"dlna", "nfs"}            # kinds that cannot ask for one
NEEDS_PASSWORD = {"s3"}                  # kinds that do not work without one
ALWAYS_READ_ONLY = {"http", "dlna"}
ALWAYS_WRITABLE = {"restic"}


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
    """How another device reaches the share: a link, or a short instruction."""
    ip = lan_ip()
    if sh.kind == "dlna":
        return "appears on TVs and media players as a media server"
    if sh.kind == "sftp":
        return f"sftp://{sh.user + '@' if sh.user else ''}{ip}:{sh.port}/"
    if sh.kind == "ftp":
        return f"ftp://{ip}:{sh.port}/"
    if sh.kind == "s3":
        return f"S3 endpoint http://{ip}:{sh.port} (access key = user name, secret key = password)"
    if sh.kind == "nfs":
        return f"sudo mount -t nfs -o port={sh.port},mountport={sh.port},tcp {ip}:/ /mnt/cloud"
    if sh.kind == "restic":
        return f"restic -r rest:http://{sh.user + ':…@' if sh.user else ''}{ip}:{sh.port}/ init"
    return f"http://{ip}:{sh.port}/"


def writable(sh: Share) -> bool:
    return sh.kind in ALWAYS_WRITABLE or (sh.writable and sh.kind not in ALWAYS_READ_ONLY)


def start_params(sh: Share) -> dict:
    p = {"type": sh.kind, "fs": sh.remote, "addr": f":{sh.port}"}
    if sh.kind != "restic":                    # restic serves the storage directly, without a file-system layer
        p["vfsOpt"] = {"ReadOnly": not writable(sh)}
    has_pw = bool(sh.user and sh.password) and sh.kind not in NO_PASSWORD
    if sh.kind == "s3":
        if has_pw:
            p["auth_key"] = [f"{sh.user},{sh.password}"]
    elif has_pw:
        p.update({"user": sh.user, "pass": sh.password})
    elif sh.kind == "sftp":
        p["no_auth"] = True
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
        self.writable = QCheckBox("Let other devices add, change and delete files")
        form.addRow(self.writable)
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
            w.setEnabled(k not in NO_PASSWORD)
        self.writable.setEnabled(k not in ALWAYS_READ_ONLY and k not in ALWAYS_WRITABLE)
        if k in ALWAYS_WRITABLE:
            self.writable.setChecked(True)
        elif k in ALWAYS_READ_ONLY:
            self.writable.setChecked(False)

    def _ok(self):
        k = self.kind.currentData()
        user, pw = self.user.text().strip(), self.pw.text()
        if k in NO_PASSWORD:
            user = pw = ""
        if bool(user) != bool(pw):
            QMessageBox.warning(self, "Password", "Fill in both the user name and the password, or neither.")
            return
        if k in NEEDS_PASSWORD and not (user and pw):
            QMessageBox.warning(self, "Password", "An S3 server needs an access key (user name) and a secret key "
                                                  "(password).")
            return
        can_write = self.writable.isChecked()
        if not (user and pw) and QMessageBox.warning(
                self, "No password",
                "Without a password, anyone on your network can "
                + ("read, change and delete" if can_write else "read") + " these files"
                + (" (this kind of share cannot have one)" if k in NO_PASSWORD else "") + ". Share anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        self.result_share = Share(remote=f"{self.account.currentData()}:{self.sub.text().strip().strip('/')}",
                                  kind=k, port=self.port.value(), user=user, password=pw, auto=self.auto.isChecked(),
                                  writable=can_write)
        self.accept()
