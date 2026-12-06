"""Runs sync pairs as async rclone jobs, schedules them and tracks progress."""
from __future__ import annotations

import logging
import os
import time
from collections import deque
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from .rc import RcClient
from .store import Pair, Store

log = logging.getLogger("rclone-desk.engine")

# The bundled rclone captures bisync output per job (see patches/), so
# jobs can safely run side by side.
MAX_PARALLEL = 2


@dataclass
class Running:
    pid: str
    jobid: int
    started: float
    resync: bool
    dry: bool
    stats: dict
    group: str


@dataclass
class Event:
    when: float
    pair: str
    text: str
    level: str = "info"   # info | ok | warn | error


class SyncEngine(QObject):
    pair_changed = pyqtSignal(str)            # pair id
    progress = pyqtSignal(str, dict)          # pair id, core/stats
    log_event = pyqtSignal(object)            # Event
    finished = pyqtSignal(str, bool, str)     # pair id, ok, message
    busy_changed = pyqtSignal(bool)

    def __init__(self, rc: RcClient, store: Store, parent=None):
        super().__init__(parent)
        self.rc = rc
        self.store = store
        self.remote_types: dict[str, str] = {}
        self.running: dict[str, Running] = {}
        self.queue: deque[tuple[str, bool, bool, bool]] = deque()
        self.events: deque[Event] = deque(maxlen=1000)
        self.poll_timer = QTimer(self, interval=1000, timeout=self._poll)
        self.sched_timer = QTimer(self, interval=30_000, timeout=self.tick)

    def start(self):
        self.sched_timer.start()
        QTimer.singleShot(3000, self.tick)

    # ---- helpers ----------------------------------------------------------
    def _emit(self, pair: Pair | None, text: str, level="info"):
        ev = Event(time.time(), pair.name if pair else "Rclone Desk", text, level)
        self.events.append(ev)
        getattr(log, "error" if level == "error" else "info")("[%s] %s", ev.pair, text)
        self.log_event.emit(ev)

    def remote_spec(self, pair: Pair) -> str:
        """Add backend flags via an rclone connection string, e.g. gdrive,skip_gdocs=true:Docs."""
        name, _, path = pair.remote.partition(":")
        if pair.skip_gdocs and self.remote_types.get(name) == "drive":
            return f"{name},skip_gdocs=true:{path}"
        return pair.remote

    def is_running(self, pid: str) -> bool:
        return pid in self.running or any(q[0] == pid for q in self.queue)

    # ---- scheduling -------------------------------------------------------
    def tick(self):
        if self.store.settings.paused:
            return
        now = time.time()
        for p in self.store.pairs:
            if p.due(now) and not self.is_running(p.id):
                self.run(p.id)

    def run(self, pid: str, resync=False, dry=False, force=False):
        pair = self.store.pair(pid)
        if not pair or self.is_running(pid):
            return
        if len(self.running) >= MAX_PARALLEL:
            self.queue.append((pid, resync, dry, force))
            self._emit(pair, "Queued")
            self.pair_changed.emit(pid)
            return
        self._launch(pair, resync, dry, force)

    def _launch(self, pair: Pair, resync: bool, dry: bool, force: bool):
        if not os.path.isdir(pair.local):
            if pair.mode == "download":
                os.makedirs(pair.local, exist_ok=True)
            else:
                self._finish(pair, False, f"Local folder {pair.local} does not exist", record=True)
                return
        if pair.mode == "bisync" and not pair.initialised and not dry and not getattr(pair, "_mkdir_done", False):
            # bisync won't start if a side's root folder is missing (e.g. a new
            # Drive folder typed in the dialog), so create both first.
            os.makedirs(pair.local, exist_ok=True)
            name, _, path = self.remote_spec(pair).partition(":")

            def made(_r=None):
                pair._mkdir_done = True
                self._launch(pair, resync, dry, force)

            def failed(msg):
                self._finish(pair, False, f"Could not create cloud folder {pair.remote}: {msg}", record=True)
                self._next()

            self.rc.call("operations/mkdir", {"fs": f"{name}:", "remote": path}, made, failed)
            return
        pair.__dict__.pop("_mkdir_done", None)
        method, params = self._job(pair, resync, dry, force)
        group = f"pair-{pair.id}-{int(time.time() * 1000)}"   # fresh stats per run
        params.update({"_async": True, "_group": group})
        if pair.excludes:
            params["_filter"] = {"ExcludeRule": pair.excludes}
        verb = "Previewing" if dry else ("First sync (resync)" if resync or (pair.mode == "bisync" and not pair.initialised) else "Syncing")
        self._emit(pair, f"{verb}: {pair.local} ⇄ {pair.remote}")

        def ok(res):
            jid = int(res["jobid"])
            self.running[pair.id] = Running(pair.id, jid, time.time(), params.get("resync", False), dry, {}, group)
            if not self.poll_timer.isActive():
                self.poll_timer.start()
                self.busy_changed.emit(True)
            self.pair_changed.emit(pair.id)

        def err(msg):
            self._finish(pair, False, msg, record=not dry)
            self._next()

        self.rc.call(method, params, ok, err)

    def _job(self, pair: Pair, resync: bool, dry: bool, force: bool) -> tuple[str, dict]:
        local, remote = pair.local, self.remote_spec(pair)
        if pair.mode == "bisync":
            do_resync = resync or not pair.initialised
            p = {
                "path1": local,
                "path2": remote,
                "resync": do_resync,
                "conflictResolve": pair.conflict,
                "conflictLoser": "num",
                "resilient": True,
                "recover": True,
                "maxLock": "2m",
                "maxDelete": pair.max_delete,
                "createEmptySrcDirs": True,
                "dryRun": dry,
            }
            if do_resync:
                # Only with resync: any resyncMode other than "none" *implies* --resync.
                p["resyncMode"] = "newer"
            if force:
                p["force"] = True
            return "sync/bisync", p
        src, dst = (remote, local) if pair.mode == "download" else (local, remote)
        method = "sync/copy" if pair.mode == "backup" else "sync/sync"
        p = {"srcFs": src, "dstFs": dst, "createEmptySrcDirs": True}
        if dry:
            p["_config"] = {"DryRun": True}
        return method, p

    def stop(self, pid: str):
        self.queue = deque(q for q in self.queue if q[0] != pid)
        r = self.running.get(pid)
        if r:
            self.rc.call("job/stop", {"jobid": r.jobid})
            self._emit(self.store.pair(pid), "Stop requested", "warn")
        self.pair_changed.emit(pid)

    # ---- progress ---------------------------------------------------------
    def _poll(self):
        if not self.running:
            self.poll_timer.stop()
            self.busy_changed.emit(False)
            return
        for pid, r in list(self.running.items()):
            self.rc.call("core/stats", {"group": r.group},
                         lambda s, pid=pid: self._on_stats(pid, s), quiet=True)
            self.rc.call("job/status", {"jobid": r.jobid},
                         lambda st, pid=pid: self._on_status(pid, st),
                         lambda e, pid=pid: self._on_status(pid, {"finished": True, "success": False, "error": e}))

    def _on_stats(self, pid, stats):
        r = self.running.get(pid)
        if r:
            r.stats = stats
            self.progress.emit(pid, stats)

    def _on_status(self, pid, st):
        r = self.running.get(pid)
        pair = self.store.pair(pid)
        if not r or not st.get("finished"):
            return
        del self.running[pid]

        def final(stats):
            r.stats = stats or r.stats
            self.rc.call("core/stats-delete", {"group": r.group}, quiet=True)
            self._complete(pid, pair, r, st)

        # fetch final counts first: fast jobs can finish between two polls
        self.rc.call("core/stats", {"group": r.group}, final, lambda _e: final(None), quiet=True)

    def _complete(self, pid, pair, r, st):
        if not pair:
            self._next()
            return
        s = r.stats
        n, errs = s.get("transfers", 0), s.get("errors", 0)
        dels = s.get("deletes", 0)
        out = st.get("output") if isinstance(st.get("output"), dict) else {}
        if r.dry and "copied1to2" in out:
            # bisync reports what it would copy each way (patched rclone)
            n = out.get("copied1to2", 0) + out.get("copied2to1", 0)
        if st.get("success"):
            if r.dry:
                msg = f"Preview: {n} file(s) would transfer, {dels} would be deleted"
            else:
                msg = f"Up to date · {n} transferred" + (f", {dels} deleted" if dels else "")
                if pair.mode == "bisync":
                    pair.initialised = True
            self._finish(pair, True, msg, record=not r.dry, changed=n + dels)
        else:
            err = (st.get("error") or "failed").strip()
            needs = out.get("needsResync") if "needsResync" in out else "--resync" in err
            if needs and pair.mode == "bisync":
                pair.initialised = False
                err += "\nUse “Repair” to run a fresh resync."
            self._finish(pair, False, err + (f" ({errs} error(s))" if errs else ""), record=not r.dry)
        self._next()

    def _finish(self, pair: Pair, ok: bool, msg: str, record=True, changed=0):
        if record:
            pair.last_run = time.time()
            pair.last_ok = ok
            pair.last_msg = msg.splitlines()[0][:300] if msg else ""
            self.store.save()
        self._emit(pair, msg, "ok" if ok else "error")
        self.finished.emit(pair.id, ok, msg if (not ok or changed) else "")
        self.pair_changed.emit(pair.id)

    def _next(self):
        while self.queue and len(self.running) < MAX_PARALLEL:
            pid, resync, dry, force = self.queue.popleft()
            pair = self.store.pair(pid)
            if pair:
                self._launch(pair, resync, dry, force)
