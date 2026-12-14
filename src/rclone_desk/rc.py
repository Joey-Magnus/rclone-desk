"""Talks to a private `rclone rcd` daemon over its JSON remote-control API.

The daemon listens on 127.0.0.1 on a free port with a random user/password,
so other local users cannot drive it. All calls are asynchronous
(QNetworkAccessManager) so the UI never blocks.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import shutil
import socket

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import paths

log = logging.getLogger("rclone-desk.rc")


def find_rclone() -> str | None:
    """Bundled binary first, then $RCLONE_DESK_RCLONE, then PATH."""
    for cand in (os.environ.get("RCLONE_DESK_RCLONE"), paths.BUNDLED_RCLONE):
        if cand and os.access(cand, os.X_OK):
            return cand
    return shutil.which("rclone")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RcClient(QObject):
    ready = pyqtSignal(str)          # rclone version
    failed = pyqtSignal(str)         # daemon could not start / died

    def __init__(self, parent=None):
        super().__init__(parent)
        self.binary = find_rclone()
        self.nam = QNetworkAccessManager(self)
        self.proc: QProcess | None = None
        self.port = 0
        self.user = "desk"
        self.password = secrets.token_urlsafe(24)
        self.version = ""
        self.config_pass = ""            # password of an encrypted rclone.conf; never logged
        self.extra_env: dict[str, str] = {}   # RCLONE_* settings that only apply at start
        self._stopping = False
        self._probe_tries = 0

    # ---- daemon lifecycle -------------------------------------------------
    def child_env(self) -> QProcessEnvironment:
        """Environment for any rclone process: adds the config password, never asks on a terminal."""
        env = QProcessEnvironment.systemEnvironment()
        if self.config_pass:
            env.insert("RCLONE_CONFIG_PASS", self.config_pass)
        env.insert("RCLONE_ASK_PASSWORD", "false")
        return env

    def start(self):
        if not self.binary:
            self.failed.emit("rclone was not found. Reinstall rclone-desk or put rclone on PATH.")
            return
        self._stopping = False
        self.version = ""
        self.port = _free_port()
        self.proc = QProcess(self)
        env = self.child_env()
        for k, v in self.extra_env.items():
            env.insert(k, v)
        if self.extra_env:
            log.info("rcd settings from the environment: %s", self.extra_env)
        self.proc.setProcessEnvironment(env)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._drain)
        self.proc.finished.connect(self._on_exit)
        args = [
            "rcd",
            f"--rc-addr=127.0.0.1:{self.port}",
            f"--rc-user={self.user}",
            f"--rc-pass={self.password}",
            "--rc-job-expire-duration=10m",
            f"--log-file={paths.RCLONE_LOG}",
            "--log-level=INFO",
            "--use-json-log=false",
        ]
        log.info("starting %s rcd on port %d", self.binary, self.port)
        self.proc.start(self.binary, args)
        self._probe_tries = 0
        QTimer.singleShot(150, self._probe)

    def _drain(self):
        data = bytes(self.proc.readAllStandardOutput()).decode(errors="replace").strip()
        if data:
            log.info("rcd: %s", data)

    def _probe(self):
        def ok(res):
            self.version = res.get("version", "?")
            log.info("rcd ready, rclone %s", self.version)
            self.ready.emit(self.version)

        def bad(_err):
            self._probe_tries += 1
            if self._probe_tries > 60:
                self.failed.emit("rclone daemon did not answer within 15 s. See " + str(paths.RCLONE_LOG))
            elif self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
                QTimer.singleShot(250, self._probe)

        self.call("core/version", {}, ok, bad, quiet=True)

    def _on_exit(self, code, status):
        log.warning("rcd exited code=%s status=%s", code, status)
        if not self._stopping:
            self.failed.emit(f"rclone daemon exited unexpectedly (code {code}). Log: {paths.RCLONE_LOG}")

    def stop(self):
        self._stopping = True
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            # SIGTERM: rclone runs its exit handlers (unmounts, flushes VFS cache)
            self.proc.terminate()
            if not self.proc.waitForFinished(15000):
                log.error("rcd did not exit 15s after SIGTERM; killing (pid %s)", self.proc.processId())
                self.proc.kill()
                self.proc.waitForFinished(3000)

    # ---- API calls --------------------------------------------------------
    def call(self, method: str, params: dict | None = None, ok=None, err=None, quiet=False):
        req = QNetworkRequest(QUrl(f"http://127.0.0.1:{self.port}/{method}"))
        req.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        req.setRawHeader(b"Authorization", f"Basic {token}".encode())
        req.setTransferTimeout(0)  # sync calls may legitimately run long
        reply = self.nam.post(req, json.dumps(params or {}).encode())

        def done():
            raw = bytes(reply.readAll())
            net_err = reply.error()
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
            reply.deleteLater()
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                body = {"error": raw.decode(errors="replace")[:500]}
            # rclone signals failure with an HTTP error status; a successful
            # reply may still carry an empty "error" field (e.g. job/status).
            if net_err != QNetworkReply.NetworkError.NoError or status >= 400:
                msg = (body.get("error") if isinstance(body, dict) else "") or f"HTTP {status}: {reply.errorString()}"
                if not quiet:
                    log.error("rc %s failed: %s (params=%s)", method, msg, _redact(params))
                if err:
                    err(msg)
            elif ok:
                ok(body)

        reply.finished.connect(done)
        return reply


def run_job(rc: "RcClient", method: str, params: dict, ok, err, owner: QObject | None = None):
    """Run a long call as an rclone job and report its output when it ends.

    Unlike a plain call this survives slow operations without holding an HTTP
    request open, and the job can be stopped with the returned handle's stop().
    """
    class Handle:
        jobid = None
        stopped = False

        def stop(self):
            self.stopped = True
            if self.jobid is not None:
                rc.call("job/stop", {"jobid": self.jobid}, quiet=True)

    h = Handle()

    def poll():
        def st(res):
            if not res.get("finished"):
                QTimer.singleShot(700, poll)
            elif res.get("success"):
                ok(res.get("output") or {})
            else:
                err("Stopped" if h.stopped else (res.get("error") or "failed"))
        rc.call("job/status", {"jobid": h.jobid}, st, err)

    def started(res):
        h.jobid = res.get("jobid")
        if h.stopped:
            h.stop()
        poll()

    rc.call(method, {**params, "_async": True}, started, err)
    return h


def _redact(params):
    if not isinstance(params, dict):
        return params
    return {k: ("***" if "pass" in k or "token" in k or "secret" in k else v) for k, v in params.items()}
