"""Update check against the project's GitHub releases, and one-click install.

The check sends no personal data: one anonymous GET to the public releases
API. Installing downloads the .deb, verifies its SHA-256 against the digest
GitHub publishes for the asset, and runs `pkexec apt-get install` so the
system asks for the password the usual way.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile

from PyQt6.QtCore import QObject, QProcess, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import paths

log = logging.getLogger("rclone-desk.update")

REPO = "Joey-Magnus/rclone-desk"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
CHECK_EVERY_MS = 24 * 3600 * 1000


def vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def installed_version() -> str:
    """Version of the code on disk (differs from the running one after an upgrade)."""
    try:
        with open(paths.__file__, encoding="utf-8") as f:
            m = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M)
        return m.group(1) if m else paths.VERSION
    except OSError as e:
        log.warning("could not read installed version: %s", e)
        return paths.VERSION


def is_packaged() -> bool:
    return paths.__file__.startswith("/usr/lib/rclone-desk/")


class Updater(QObject):
    available = pyqtSignal(str, str)      # version, release notes
    status = pyqtSignal(str)              # progress text while installing
    failed = pyqtSignal(str)
    installed = pyqtSignal(str)           # version now on disk

    def __init__(self, parent=None):
        super().__init__(parent)
        self.nam = QNetworkAccessManager(self)
        self.latest: dict | None = None
        self.proc: QProcess | None = None
        self.busy = False
        self.timer = QTimer(self, interval=CHECK_EVERY_MS, timeout=self.check)

    def start(self):
        self.timer.start()
        QTimer.singleShot(4000, self.check)

    def _get(self, url: str) -> QNetworkReply:
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(b"User-Agent", b"rclone-desk-updater")
        req.setRawHeader(b"Accept", b"application/vnd.github+json")
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        req.setTransferTimeout(60_000)
        return self.nam.get(req)

    def check(self, manual=False):
        reply = self._get(LATEST_URL)

        def done():
            raw = bytes(reply.readAll())
            err = reply.error()
            reply.deleteLater()
            if err != QNetworkReply.NetworkError.NoError:
                log.warning("update check failed: %s", reply.errorString())
                if manual:
                    self.failed.emit(f"Could not check for updates: {reply.errorString()}")
                return
            try:
                rel = json.loads(raw)
                ver = rel["tag_name"].lstrip("v")
            except (ValueError, KeyError, AttributeError) as e:
                log.warning("update check: unexpected reply (%s): %r", e, raw[:200])
                if manual:
                    self.failed.emit("Could not check for updates: unexpected reply from GitHub.")
                return
            log.info("update check: latest %s, running %s", ver, paths.VERSION)
            if vtuple(ver) > vtuple(paths.VERSION):
                self.latest = rel
                self.available.emit(ver, rel.get("body") or "")
            elif manual:
                self.status.emit(f"You have the latest version ({paths.VERSION}).")

        reply.finished.connect(done)

    # ---- install ---------------------------------------------------------
    def asset(self) -> dict | None:
        for a in (self.latest or {}).get("assets", []):
            if a.get("name", "").endswith("_amd64.deb"):
                return a
        return None

    def can_install(self) -> bool:
        a = self.asset()
        return bool(is_packaged() and a and str(a.get("digest", "")).startswith("sha256:")
                    and shutil.which("pkexec") and shutil.which("apt-get"))

    def install(self):
        a = self.asset()
        if self.busy or not a:
            return
        self.busy = True
        want = a["digest"].split(":", 1)[1].lower()
        self.status.emit(f"Downloading {a['name']}…")
        reply = self._get(a["browser_download_url"])
        reply.downloadProgress.connect(
            lambda got, total: self.status.emit(f"Downloading… {got * 100 // total}%") if total > 0 else None)

        def done():
            data = bytes(reply.readAll())
            err = reply.error()
            reply.deleteLater()
            if err != QNetworkReply.NetworkError.NoError:
                return self._fail(f"Download failed: {reply.errorString()}")
            got = hashlib.sha256(data).hexdigest()
            if got != want:
                log.error("update checksum mismatch: got %s want %s (%d bytes)", got, want, len(data))
                return self._fail("The download did not match its published checksum, so it was not installed.")
            # world-readable temp dir so apt's sandbox user can read the file
            d = tempfile.mkdtemp(prefix="rclone-desk-update-")
            os.chmod(d, 0o755)
            deb = os.path.join(d, a["name"])
            with open(deb, "wb") as f:
                f.write(data)
            os.chmod(deb, 0o644)
            self._apt(deb, d)

        reply.finished.connect(done)

    def _apt(self, deb: str, tmpdir: str):
        self.status.emit("Waiting for your password to install…")
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)

        def finished(code, _status):
            out = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.busy = False
            if code == 0:
                log.info("update installed: %s", installed_version())
                self.installed.emit(installed_version())
            elif code in (126, 127):
                log.info("update: password prompt dismissed (code %s)", code)
                self.failed.emit("Update cancelled.")
            else:
                log.error("apt-get install failed (%s): %s", code, out[-2000:])
                self.failed.emit("Installing the update failed: " + (out.strip().splitlines() or ["unknown error"])[-1])

        self.proc.finished.connect(finished)
        self.proc.start("pkexec", ["apt-get", "install", "-y", "--allow-downgrades", deb])

    def _fail(self, msg: str):
        self.busy = False
        self.failed.emit(msg)
