"""Account dialogs: other cloud providers, encrypted folders, own Google API key."""
from __future__ import annotations

import logging
import re

from PyQt6.QtCore import QProcess, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
                             QSpinBox, QVBoxLayout)

from .rc import RcClient
from .widgets import heading, icon, muted

log = logging.getLogger("rclone-desk.accounts")

NAME_RE = re.compile(r"^[\w][\w. -]*$")

# (key, label, description, icon names, kind)   kind: drive | oauth | form | crypt
PROVIDERS = [
    ("drive", "Google Drive", "Sign in with your Google account", ("folder-gdrive", "folder-cloud"), "drive"),
    ("onedrive", "Microsoft OneDrive", "Personal or work/school account", ("folder-onedrive", "folder-cloud"), "oauth"),
    ("dropbox", "Dropbox", "Sign in with your Dropbox account", ("folder-dropbox", "folder-cloud"), "oauth"),
    ("box", "Box", "Sign in with your Box account", ("folder-cloud",), "oauth"),
    ("pcloud", "pCloud", "Sign in with your pCloud account", ("folder-cloud",), "oauth"),
    ("webdav", "Nextcloud / WebDAV", "Nextcloud, ownCloud or any WebDAV server", ("folder-nextcloud", "folder-remote"), "form"),
    ("sftp", "SFTP (SSH server)", "Any computer or NAS you can reach over SSH", ("folder-remote", "network-server"), "form"),
    ("s3", "S3-compatible storage", "Amazon S3, Cloudflare R2, Wasabi, MinIO…", ("folder-cloud", "network-server"), "form"),
    ("b2", "Backblaze B2", "Application key from your B2 account", ("folder-cloud",), "form"),
    ("crypt", "Encrypted folder", "Encrypt files before they leave this computer", ("folder-locked", "document-encrypt"), "crypt"),
    ("union", "Combined storage", "Pool several accounts into one big drive", ("folder-cloud", "drive-multidisk"), "union"),
    ("chunker", "Split large files", "Store files bigger than a service allows, in pieces", ("folder-cloud", "split"), "wrap"),
    ("compress", "Compressed folder", "Compress files before upload to save space", ("folder-tar", "application-x-archive", "folder-cloud"), "wrap"),
]

# field: (key, label, placeholder, kind)   kind: text | password | int | choice:a,b,c
FORMS = {
    "webdav": [("url", "Server address", "https://cloud.example.com/remote.php/dav/files/USER/", "text"),
               ("vendor", "Server type", "", "choice:nextcloud,owncloud,sharepoint,other"),
               ("user", "User name", "", "text"),
               ("pass", "Password or app password", "", "password")],
    "sftp": [("host", "Server", "nas.local", "text"),
             ("port", "Port", "22", "int"),
             ("user", "User name", "", "text"),
             ("pass", "Password", "leave empty to use your SSH key or agent", "password"),
             ("key_file", "SSH key file", "optional, e.g. ~/.ssh/id_ed25519", "text")],
    "s3": [("provider", "Provider", "", "choice:AWS,Cloudflare,Wasabi,Minio,DigitalOcean,Other"),
           ("access_key_id", "Access key ID", "", "text"),
           ("secret_access_key", "Secret access key", "", "password"),
           ("region", "Region", "e.g. us-east-1 (auto for R2)", "text"),
           ("endpoint", "Endpoint", "leave empty for AWS", "text")],
    "b2": [("account", "Key ID", "", "text"),
           ("key", "Application key", "", "password")],
}


def suggest_name(base: str, existing: set[str]) -> str:
    name, n = base, 1
    while name in existing:
        n += 1
        name = f"{base}{n}"
    return name


class ProviderPicker(QDialog):
    """First step of "Add account": choose what to connect."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add an account")
        self.resize(520, 560)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("What do you want to connect?", 1.3))
        self.list = QListWidget()
        self.list.setIconSize(self.list.iconSize() * 2)
        self.list.setSpacing(2)
        for key, label, desc, icons, _kind in PROVIDERS:
            it = QListWidgetItem(icon(*icons), f"{label}\n{desc}")
            it.setData(Qt.ItemDataRole.UserRole, key)
            self.list.addItem(it)
        self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        lay.addWidget(self.list, 1)
        more = QLabel('rclone supports 70+ services. For one not listed here, run <code>rclone config</code> in a '
                      'terminal; the account then appears in Rclone Desk. '
                      '<a href="https://rclone.org/overview/">Full list</a>')
        more.setWordWrap(True)
        more.setOpenExternalLinks(True)
        lay.addWidget(more)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Continue")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def choice(self) -> tuple[str, str, str]:
        key = self.list.currentItem().data(Qt.ItemDataRole.UserRole)
        for k, label, _d, _i, kind in PROVIDERS:
            if k == key:
                return k, label, kind
        return "drive", "Google Drive", "drive"


class OAuthDialog(QDialog):
    """Runs `rclone config create|update …` and waits for the browser sign-in."""

    def __init__(self, rc: RcClient, args: list[str], title: str, cleanup_name: str = "", parent=None):
        super().__init__(parent)
        self.rc, self.args, self.cleanup_name = rc, args, cleanup_name
        self.auth_url = ""
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Waiting for sign-in…", 1.3))
        lay.addWidget(muted("Finish signing in in your browser, then come back here. "
                            "If no browser window opened, use the button below."))
        self.open_btn = QPushButton(icon("internet-web-browser", "applications-internet"), "Open sign-in page")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.auth_url)))
        lay.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setMaximumHeight(140)
        lay.addWidget(self.out)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._done)
        # never log args: they can hold a client secret
        log.info("running rclone %s (%d args)", " ".join(args[:3]), len(args))
        self.proc.setProcessEnvironment(rc.child_env())
        self.proc.start(rc.binary, args)
        self.proc.closeWriteChannel()

    def _read(self):
        txt = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        self.out.appendPlainText(txt.strip())
        m = re.search(r"(http://127\.0\.0\.1:\d+/auth\?state=\S+)", txt)
        if m:
            self.auth_url = m.group(1)
            self.open_btn.setEnabled(True)

    def _done(self, code, _status):
        if code == 0:
            self.accept()
            return
        tail = self.out.toPlainText()[-800:]
        log.error("rclone %s failed (%s): %s", " ".join(self.args[:3]), code, tail)
        QMessageBox.warning(self, "Sign-in failed", "rclone could not finish connecting:\n\n" + tail)
        super().reject()

    def reject(self):
        if self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.finished.disconnect(self._done)
            self.proc.kill()
            self.proc.waitForFinished(2000)
            if self.cleanup_name:   # rclone may have written a half-made remote
                self.rc.call("config/delete", {"name": self.cleanup_name}, quiet=True)
        super().reject()


class OAuthAccountDialog(QDialog):
    """Nickname for a sign-in provider, then the browser flow."""

    def __init__(self, rc: RcClient, rtype: str, label: str, existing: set[str], parent=None):
        super().__init__(parent)
        self.rc, self.rtype, self.existing = rc, rtype, existing
        self.created = ""
        self.setWindowTitle(f"Connect {label}")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.addWidget(heading(f"Connect {label}", 1.3))
        lay.addWidget(muted("Your browser will open so you can sign in and allow access. Rclone Desk never sees "
                            "your password; rclone stores the access token in ~/.config/rclone/rclone.conf."))
        form = QFormLayout()
        self.name = QLineEdit(suggest_name(rtype, existing))
        form.addRow("Account nickname", self.name)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Sign in")
        bb.accepted.connect(self._go)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _go(self):
        name = self.name.text().strip()
        if not NAME_RE.match(name) or name in self.existing:
            QMessageBox.warning(self, "Nickname", "Pick a new nickname using letters, digits, - _ . or space.")
            return
        d = OAuthDialog(self.rc, ["config", "create", name, self.rtype], self.windowTitle(), name, self)
        if d.exec():
            self.created = name
            self.accept()


class FormAccountDialog(QDialog):
    """Providers set up with an address and keys instead of a browser sign-in."""

    def __init__(self, rc: RcClient, rtype: str, label: str, existing: set[str], parent=None):
        super().__init__(parent)
        self.rc, self.rtype, self.existing = rc, rtype, existing
        self.created = ""
        self.setWindowTitle(f"Connect {label}")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(heading(f"Connect {label}", 1.3))
        form = QFormLayout()
        self.name = QLineEdit(suggest_name(rtype, existing))
        form.addRow("Account nickname", self.name)
        self.fields: dict[str, object] = {}
        for key, flabel, hint, kind in FORMS[rtype]:
            if kind.startswith("choice:"):
                w = QComboBox()
                w.addItems(kind.split(":", 1)[1].split(","))
            elif kind == "int":
                w = QSpinBox()
                w.setRange(1, 65535)
                w.setValue(int(hint))
            else:
                w = QLineEdit()
                w.setPlaceholderText(hint)
                if kind == "password":
                    w.setEchoMode(QLineEdit.EchoMode.Password)
            self.fields[key] = w
            form.addRow(flabel, w)
        lay.addLayout(form)
        self.status = muted("")
        lay.addWidget(self.status)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setText("Connect")
        self.bb.accepted.connect(self._go)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)

    def _go(self):
        name = self.name.text().strip()
        if not NAME_RE.match(name) or name in self.existing:
            QMessageBox.warning(self, "Nickname", "Pick a new nickname using letters, digits, - _ . or space.")
            return
        params = {}
        for key, w in self.fields.items():
            v = w.currentText() if isinstance(w, QComboBox) else (str(w.value()) if isinstance(w, QSpinBox) else w.text().strip())
            if v:
                params[key] = v
        self.bb.setEnabled(False)
        self.status.setText("Connecting…")

        def created(_r):
            # prove the details work before keeping the account
            self.rc.call("operations/list", {"fs": f"{name}:", "remote": "", "opt": {"dirsOnly": True}},
                         lambda _l: self._ok(name), lambda e: self._bad(name, e))

        # obscure: rclone stores passwords scrambled, as its own config tool does
        self.rc.call("config/create", {"name": name, "type": self.rtype, "parameters": params,
                                       "opt": {"obscure": True, "nonInteractive": True}},
                     created, lambda e: self._bad(name, e))

    def _ok(self, name):
        self.created = name
        self.accept()

    def _bad(self, name, e):
        self.rc.call("config/delete", {"name": name}, quiet=True)
        self.bb.setEnabled(True)
        self.status.setText("")
        QMessageBox.warning(self, "Could not connect", f"The server did not accept these details:\n\n{e[:600]}")


class CryptDialog(QDialog):
    """An encrypted folder inside an existing account (rclone crypt)."""

    def __init__(self, rc: RcClient, remotes: dict[str, str], parent=None):
        super().__init__(parent)
        self.rc, self.existing = rc, set(remotes)
        self.created = ""
        self.setWindowTitle("Encrypted folder")
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Create an encrypted folder", 1.3))
        lay.addWidget(muted("Files are encrypted on this computer before upload, so the cloud provider only sees "
                            "scrambled names and contents. It shows up as its own account: sync folders to it, or "
                            "open it as a folder, like any other."))
        form = QFormLayout()
        self.name = QLineEdit(suggest_name("secret", self.existing))
        form.addRow("Nickname", self.name)
        self.account = QComboBox()
        for n, t in sorted(remotes.items()):
            if t != "crypt":
                self.account.addItem(n, n)
        form.addRow("Stored in account", self.account)
        self.folder = QLineEdit("Encrypted")
        form.addRow("Cloud folder", self.folder)
        self.pw1 = QLineEdit()
        self.pw1.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw2 = QLineEdit()
        self.pw2.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password", self.pw1)
        form.addRow("Repeat password", self.pw2)
        lay.addLayout(form)
        warn = muted("There is no password reset. If you lose this password the files cannot be read by anyone, "
                     "including you. Write it down somewhere safe.")
        lay.addWidget(warn)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Create")
        bb.accepted.connect(self._go)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _go(self):
        name, folder = self.name.text().strip(), self.folder.text().strip().strip("/")
        if not NAME_RE.match(name) or name in self.existing:
            QMessageBox.warning(self, "Nickname", "Pick a new nickname using letters, digits, - _ . or space.")
            return
        if not self.account.currentData():
            QMessageBox.warning(self, "Account", "Connect an account first; the encrypted folder lives inside it.")
            return
        if not folder:
            QMessageBox.warning(self, "Folder", "Give the encrypted files a folder of their own.")
            return
        if len(self.pw1.text()) < 8 or self.pw1.text() != self.pw2.text():
            QMessageBox.warning(self, "Password", "Use at least 8 characters and type the same password twice.")
            return
        params = {"remote": f"{self.account.currentData()}:{folder}", "password": self.pw1.text(),
                  "filename_encryption": "standard", "directory_name_encryption": "true"}

        def ok(_r):
            self.created = name
            self.accept()

        self.rc.call("config/create", {"name": name, "type": "crypt", "parameters": params,
                                       "opt": {"obscure": True, "nonInteractive": True}},
                     ok, lambda e: QMessageBox.warning(self, "Encrypted folder", e[:600]))


class UnionDialog(QDialog):
    """Several accounts shown as one (rclone union)."""

    def __init__(self, rc: RcClient, remotes: dict[str, str], parent=None):
        super().__init__(parent)
        self.rc, self.existing = rc, set(remotes)
        self.created = ""
        self.setWindowTitle("Combined storage")
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Pool accounts into one drive", 1.3))
        lay.addWidget(muted("Tick two or more accounts. Together they appear as one account whose size is the sum "
                            "of them all. Each new file goes to the account with the most free space; existing "
                            "files stay where they are and can still be reached through their own account."))
        form = QFormLayout()
        self.name = QLineEdit(suggest_name("pool", self.existing))
        form.addRow("Nickname", self.name)
        lay.addLayout(form)
        self.list = QListWidget()
        for n, t in sorted(remotes.items()):
            if t != "union":
                it = QListWidgetItem(n)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Unchecked)
                self.list.addItem(it)
        lay.addWidget(self.list, 1)
        self.folder = QLineEdit()
        self.folder.setPlaceholderText("optional: use only this folder of each account, e.g. Pool")
        lay.addWidget(self.folder)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Create")
        bb.accepted.connect(self._go)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def chosen(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.CheckState.Checked]

    def _go(self):
        name, picked = self.name.text().strip(), self.chosen()
        if not NAME_RE.match(name) or name in self.existing:
            QMessageBox.warning(self, "Nickname", "Pick a new nickname using letters, digits, - _ . or space.")
            return
        if len(picked) < 2:
            QMessageBox.warning(self, "Accounts", "Tick at least two accounts to combine.")
            return
        params = union_params(picked, self.folder.text())

        def ok(_r):
            self.created = name
            self.accept()

        log.info("creating union %s over %s", name, params["upstreams"])
        self.rc.call("config/create", {"name": name, "type": "union", "parameters": params,
                                       "opt": {"nonInteractive": True}},
                     ok, lambda e: QMessageBox.warning(self, "Combined storage", e[:600]))


def union_params(accounts: list[str], folder: str = "") -> dict:
    """rclone union settings: new files go to the upstream with the most free space."""
    folder = folder.strip().strip("/")
    ups = " ".join(f'"{a}:{folder}"' if " " in a + folder else f"{a}:{folder}" for a in accounts)
    return {"upstreams": ups, "create_policy": "mfs", "action_policy": "epall", "search_policy": "ff"}


# what each wrapper adds: (heading, explanation, default folder, extra field)
WRAPPERS = {
    "chunker": ("Split large files into pieces",
                "Some services refuse files above a certain size. Files stored through this account are cut into "
                "pieces on upload and put back together on download. Always reach them through this account: "
                "looked at directly, the folder holds the pieces.", "Chunked"),
    "compress": ("Compress files before upload",
                 "Files stored through this account are compressed (gzip) on this computer first, which saves space "
                 "for text, documents and databases; photos, video and archives are already compressed and gain "
                 "little. Always reach them through this account. rclone marks this feature as experimental.",
                 "Compressed"),
}


class WrapDialog(QDialog):
    """A folder of an existing account seen through a chunker or compress layer."""

    def __init__(self, rc: RcClient, rtype: str, remotes: dict[str, str], parent=None):
        super().__init__(parent)
        self.rc, self.rtype, self.existing = rc, rtype, set(remotes)
        self.created = ""
        title, text, folder = WRAPPERS[rtype]
        self.setWindowTitle(title)
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        lay.addWidget(heading(title, 1.3))
        lay.addWidget(muted(text))
        form = QFormLayout()
        self.name = QLineEdit(suggest_name("big" if rtype == "chunker" else "packed", self.existing))
        form.addRow("Nickname", self.name)
        self.account = QComboBox()
        for n, t in sorted(remotes.items()):
            if t != rtype:
                self.account.addItem(n, n)
        form.addRow("Stored in account", self.account)
        self.folder = QLineEdit(folder)
        form.addRow("Cloud folder", self.folder)
        self.size = QSpinBox()
        self.size.setRange(1, 1_000_000)
        self.size.setValue(2048)
        self.size.setSuffix(" MB")
        if rtype == "chunker":
            form.addRow("Size of each piece", self.size)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Create")
        bb.accepted.connect(self._go)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _go(self):
        name, folder = self.name.text().strip(), self.folder.text().strip().strip("/")
        if not NAME_RE.match(name) or name in self.existing:
            QMessageBox.warning(self, "Nickname", "Pick a new nickname using letters, digits, - _ . or space.")
            return
        if not self.account.currentData():
            QMessageBox.warning(self, "Account", "Connect an account first; this folder lives inside it.")
            return
        if not folder:
            QMessageBox.warning(self, "Folder", "Give these files a folder of their own.")
            return
        params = {"remote": f"{self.account.currentData()}:{folder}"}
        if self.rtype == "chunker":
            params["chunk_size"] = f"{self.size.value()}M"

        def ok(_r):
            self.created = name
            self.accept()

        log.info("creating %s %s over %s", self.rtype, name, params["remote"])
        self.rc.call("config/create", {"name": name, "type": self.rtype, "parameters": params,
                                       "opt": {"nonInteractive": True}},
                     ok, lambda e: QMessageBox.warning(self, self.windowTitle(), e[:600]))


class ClientIdDialog(QDialog):
    """Guided setup of the user's own Google API client for a Drive account."""

    STEPS = (
        '<ol style="margin-left:-18px">'
        '<li>Open the <a href="https://console.cloud.google.com/projectcreate">Google Cloud console</a> '
        'and create a project (any name).</li>'
        '<li>Open <a href="https://console.cloud.google.com/apis/library/drive.googleapis.com">Google Drive API</a> '
        'and press <b>Enable</b>.</li>'
        '<li>Open <a href="https://console.cloud.google.com/auth/overview">Google Auth Platform</a>, press '
        '<b>Get started</b>, choose audience <b>External</b>, and add your own Google address under '
        '<b>Audience → Test users</b>. Under <b>Data access</b> add the scope <code>…/auth/drive</code>.</li>'
        '<li>Under <b>Clients</b> create a client of type <b>Desktop app</b>.</li>'
        '<li>Copy its Client ID and Client secret into the boxes below.</li>'
        '</ol>'
        'Tip: under <b>Audience</b>, press <b>Publish app</b> so the sign-in does not expire every 7 days. '
        '<a href="https://rclone.org/drive/#making-your-own-client-id">rclone\'s full guide</a>')

    def __init__(self, rc: RcClient, name: str, parent=None):
        super().__init__(parent)
        self.rc, self.name = rc, name
        self.setWindowTitle("Use your own Google API key")
        self.setMinimumWidth(600)
        lay = QVBoxLayout(self)
        lay.addWidget(heading(f"Your own Google API key for “{name}”", 1.3))
        lay.addWidget(muted("By default every rclone user in the world shares one Google API key, and Google will "
                            "rate-limit it heavily from 1 April 2027. A key of your own is free, takes about five "
                            "minutes, and gives this account its own quota."))
        steps = QLabel(self.STEPS)
        steps.setWordWrap(True)
        steps.setOpenExternalLinks(True)
        steps.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(steps)
        form = QFormLayout()
        self.cid = QLineEdit()
        self.cid.setPlaceholderText("…apps.googleusercontent.com")
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Client ID", self.cid)
        form.addRow("Client secret", self.secret)
        lay.addLayout(form)
        lay.addWidget(muted("After you press the button your browser opens once more so Google can issue a new "
                            "sign-in for your key. Sync folders keep working; nothing is re-downloaded."))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Save and sign in again")
        bb.accepted.connect(self._go)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _go(self):
        cid, secret = self.cid.text().strip(), self.secret.text().strip()
        if not cid.endswith(".apps.googleusercontent.com") or not secret:
            QMessageBox.warning(self, "API key", "The Client ID ends in .apps.googleusercontent.com, and the "
                                                 "secret must not be empty.")
            return
        # `config update` re-runs the browser sign-in because the old token belongs to the old key.
        d = OAuthDialog(self.rc, ["config", "update", self.name, f"client_id={cid}", f"client_secret={secret}",
                                  "config_refresh_token=true"],
                        "Sign in again with your key", parent=self)
        if d.exec():
            self.accept()
        else:
            # rclone saved the new key before the sign-in; without a matching
            # sign-in the account would stop working, so go back to the old one.
            log.info("own-key sign-in for %s not finished; restoring the previous key", self.name)
            self.rc.call("config/update", {"name": self.name, "parameters": {"client_id": "", "client_secret": ""},
                                           "opt": {"nonInteractive": True}})
