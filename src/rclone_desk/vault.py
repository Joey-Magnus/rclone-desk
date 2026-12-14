"""Password protection for the saved accounts (rclone's config encryption).

rclone can encrypt rclone.conf with a password. Every rclone process then
needs that password (RCLONE_CONFIG_PASS). It is asked for when Rclone Desk
starts, unless the user let the desktop's keyring remember it.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess

from PyQt6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QInputDialog, QLineEdit,
                             QMessageBox, QVBoxLayout)

from .widgets import heading, muted

log = logging.getLogger("rclone-desk.vault")

ENC_HEADER = "# Encrypted rclone configuration File"
ST_ATTRS = ["application", "rclone-desk", "purpose", "config-password"]


def _run(cmd: list[str], env_extra: dict | None = None, stdin: str = "", timeout=30) -> tuple[int, str]:
    """Run a command; returns (exit code, combined output). Never logs stdin or the environment."""
    env = {**os.environ, "RCLONE_ASK_PASSWORD": "false", **(env_extra or {})}
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        log.error("%s timed out after %s s", " ".join(cmd[:3]), timeout)
        return 124, "timed out"
    except OSError as e:
        log.error("%s could not run: %s", cmd[0], e)
        return 127, str(e)


def config_path(binary: str | None) -> str:
    """Where rclone keeps its config file."""
    if os.environ.get("RCLONE_CONFIG"):
        return os.environ["RCLONE_CONFIG"]
    if binary:
        code, out = _run([binary, "config", "file"], timeout=10)
        last = out.splitlines()[-1].strip() if out else ""
        if code == 0 and last.startswith("/"):
            return last
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "rclone", "rclone.conf")


def is_encrypted(path: str) -> bool:
    try:
        with open(path, "r", errors="replace") as f:
            return f.readline().startswith(ENC_HEADER)
    except OSError:
        return False


def check(binary: str, password: str) -> bool:
    """True if `password` opens the config file."""
    code, out = _run([binary, "listremotes"], {"RCLONE_CONFIG_PASS": password})
    if code != 0:
        log.info("config password check failed (exit %s): %s", code, out[-200:])
    return code == 0


def set_password(binary: str, path: str, password: str) -> str:
    """Encrypt the config file. Returns "" on success, else what went wrong.

    Only call while no other rclone process is running: one that loaded the
    plain file would write it back unencrypted.
    """
    code, out = _run([binary, "config", "encryption", "set"], stdin=f"{password}\n{password}\n")
    if code != 0 or not is_encrypted(path):
        log.error("config encryption set failed (exit %s, encrypted=%s): %s", code, is_encrypted(path), out[-300:])
        return out[-300:] or f"rclone exited with code {code}"
    if not check(binary, password):
        log.error("config encrypted but the new password does not open it")
        return "The file was encrypted but the password did not open it afterwards."
    log.info("config file %s is now encrypted", path)
    return ""


def remove_password(binary: str, path: str, password: str) -> str:
    """Decrypt the config file. Returns "" on success, else what went wrong."""
    code, out = _run([binary, "config", "encryption", "remove"], {"RCLONE_CONFIG_PASS": password})
    if code != 0 or is_encrypted(path):
        log.error("config encryption remove failed (exit %s, encrypted=%s): %s", code, is_encrypted(path), out[-300:])
        return out[-300:] or f"rclone exited with code {code}"
    log.info("config file %s is no longer encrypted", path)
    return ""


# ---- desktop keyring ---------------------------------------------------------
# Uses `secret-tool` (package libsecret-tools), which talks to the desktop's
# Secret Service: GNOME Keyring, or KWallet on Plasma 6.
def keyring_tool() -> str:
    """"secret-tool" if this computer has it, else ""."""
    return "secret-tool" if shutil.which("secret-tool") else ""


def keyring_get() -> str:
    if not keyring_tool():
        return ""
    code, out = _run(["secret-tool", "lookup", *ST_ATTRS], timeout=20)
    if code != 0 or not out:
        log.info("keyring has no saved config password (exit %s)", code)
        return ""
    return out.split("\n")[0]


def keyring_set(password: str) -> bool:
    """Save the password; True only if it reads back the same."""
    if not keyring_tool():
        return False
    code, out = _run(["secret-tool", "store", "--label=Rclone Desk: password for saved accounts", *ST_ATTRS],
                     stdin=password, timeout=60)
    ok = code == 0 and keyring_get() == password
    if not ok:
        log.error("keyring did not save the config password (exit %s): %s", code, out[-200:])
    return ok


def keyring_clear():
    if keyring_tool():
        code, out = _run(["secret-tool", "clear", *ST_ATTRS], timeout=20)
        log.info("keyring: cleared the saved config password (exit %s) %s", code, out[-100:])


# ---- dialogs -----------------------------------------------------------------
def unlock(binary: str, parent=None) -> str | None:
    """Password for an encrypted config: from the keyring, else asked. None if the user gave up."""
    saved = keyring_get()
    if saved and check(binary, saved):
        log.info("config password taken from the keyring")
        return saved
    if saved:
        log.error("the config password saved in the keyring no longer opens the config file")
    msg = "Your saved accounts are protected with a password. Type it to start Rclone Desk."
    while True:
        pw, ok = QInputDialog.getText(parent, "Rclone Desk", msg, QLineEdit.EchoMode.Password)
        if not ok:
            return None
        if pw and check(binary, pw):
            return pw
        msg = "That password did not open your saved accounts. Try again."


class SetPasswordDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Protect saved accounts")
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Protect saved accounts with a password", 1.3))
        lay.addWidget(muted("The sign-ins for your cloud accounts are kept in a file on this computer. With a "
                            "password, that file is encrypted, so someone who copies it cannot use your accounts."))
        form = QFormLayout()
        self.pw1, self.pw2 = QLineEdit(), QLineEdit()
        for w in (self.pw1, self.pw2):
            w.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password", self.pw1)
        form.addRow("Repeat password", self.pw2)
        lay.addLayout(form)
        tool = keyring_tool()
        self.remember = QCheckBox("Remember it in this computer's keyring, so Rclone Desk can start by itself")
        self.remember.setChecked(bool(tool))
        self.remember.setVisible(bool(tool))
        lay.addWidget(self.remember)
        lay.addWidget(muted(
            ("" if tool else "The password will be asked every time Rclone Desk starts, including at login. To have "
                             "the keyring remember it, install the package libsecret-tools first. ")
            + "There is no password reset: if you lose it you must connect every account again. rclone in a "
              "terminal will ask for the same password. Rclone Desk restarts to apply this; open drives and "
              "network shares close for a moment."))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Encrypt and restart")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _ok(self):
        if len(self.pw1.text()) < 8 or self.pw1.text() != self.pw2.text() or "\n" in self.pw1.text():
            QMessageBox.warning(self, "Password", "Use at least 8 characters and type the same password twice.")
            return
        self.accept()

    def password(self) -> str:
        return self.pw1.text()
