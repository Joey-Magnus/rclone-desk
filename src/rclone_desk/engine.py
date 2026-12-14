"""Runs sync pairs as async rclone jobs, schedules them and tracks progress."""
from __future__ import annotations

import logging
import os
import re
import shutil
import time
from collections import deque
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from . import paths
from .rc import RcClient
from .store import Pair, Store

log = logging.getLogger("rclone-desk.engine")

# The bundled rclone captures bisync output per job (see patches/), so
# jobs can safely run side by side.
MAX_PARALLEL = 2

# "<path>: Failed to copy: open /local/...: file name too long" and similar
# errors for names the local file system can't hold (Linux: 255 bytes).
TOO_LONG_RE = re.compile(r" ERROR : (.+): Failed to [^:]*: (?:open|mkdir|rename|stat|lstat) (/.*): file name too long\s*$")
STAMP = "%Y-%m-%d_%H%M%S"     # archive folder per run; sorts by time
# Google Docs export formats per pair setting
EXPORTS = {"office": "docx,xlsx,pptx,svg", "pdf": "pdf"}
GLOB_CHARS = re.compile(r"([\\*?\[\]{}])")


def exclude_rule(path: str) -> list[str]:
    """Filter rules matching exactly this path (and its contents, if a folder)."""
    esc = "/" + GLOB_CHARS.sub(r"\\\1", path.strip("/"))
    return [esc, esc + "/**"]


def find_too_long(log_path, offset: int, local_root: str) -> list[str]:
    """Paths (relative to the pair) that failed because their name is too long.

    Reads the whole log written since `offset`, with no line cap, and keeps
    only errors whose local path lies inside this pair's folder, so a pair
    running in parallel can't add skips to another.
    """
    root = local_root.rstrip("/") + "/"
    found: list[str] = []
    try:
        with open(log_path, "rb") as f:
            f.seek(offset)
            for raw in f:
                if b"file name too long" not in raw:
                    continue
                m = TOO_LONG_RE.search(raw.decode("utf-8", "replace"))
                if m and m.group(2).startswith(root) and m.group(1) not in found:
                    found.append(m.group(1))
    except OSError as e:
        log.warning("could not read %s for skipped files: %s", log_path, e)
    return found


@dataclass
class Running:
    pid: str
    jobid: int
    started: float
    resync: bool
    dry: bool
    stats: dict
    group: str
    log_offset: int = 0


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

    def remote_spec(self, pair: Pair, path: str | None = None) -> str:
        """Add backend flags via an rclone connection string, e.g. gdrive,skip_gdocs=true:Docs.

        `path` swaps in another path on the same remote, with the same flags.
        """
        name, _, own = pair.remote.partition(":")
        path = own if path is None else path
        opts = []
        if self.remote_types.get(name) == "drive":
            fmt = EXPORTS.get(pair.gdocs) if pair.mode == "download" else None
            if fmt:
                opts.append(f"export_formats='{fmt}'")
            elif pair.skip_gdocs or pair.gdocs == "skip":
                opts.append("skip_gdocs=true")
            if pair.shared_with_me and pair.mode == "download":
                opts.append("shared_with_me=true")
        return ",".join([name] + opts) + f":{path}"

    def filters(self, pair: Pair) -> dict:
        """The rclone filter for a run: exclude rules plus the size and age limits."""
        f: dict = {"ExcludeRule": self.rules(pair)}
        if pair.max_size_mb > 0:
            f["MaxSize"] = f"{pair.max_size_mb}M"
        if pair.max_age_days > 0:
            f["MaxAge"] = f"{pair.max_age_days}d"
        return f

    # ---- archive of replaced and deleted files ------------------------------
    def local_archive(self, pair: Pair) -> str:
        return str(paths.ARCHIVE_DIR / pair.id)

    def cloud_archive(self, pair: Pair) -> str:
        """Path of the pair's archive on its cloud account (no remote name)."""
        return f"{paths.CLOUD_ARCHIVE}/{pair.id}"

    def rules(self, pair: Pair) -> list[str]:
        """Every exclude rule for a run: the user's, automatic skips, unticked folders."""
        rules = list(pair.excludes) + [r for p in pair.skipped for r in exclude_rule(p)]
        rules += [exclude_rule(p)[1] for p in pair.unselected]
        rules.append(f"/{paths.CLOUD_ARCHIVE}/**")    # the archive itself is never synced
        return rules

    def _prune_archive(self, pair: Pair):
        days = self.store.settings.keep_days
        if days <= 0:
            return
        cutoff = time.strftime(STAMP, time.localtime(time.time() - days * 86400))
        root = self.local_archive(pair)
        try:
            for d in os.listdir(root):
                if d < cutoff:
                    shutil.rmtree(os.path.join(root, d))
                    log.info("[%s] archive: removed local %s (older than %d days)", pair.name, d, days)
        except FileNotFoundError:
            pass
        except OSError as e:
            log.error("[%s] archive: could not prune %s: %s", pair.name, root, e)
        name = pair.remote.partition(":")[0]

        def listed(res):
            for e in res.get("list") or []:
                if e.get("IsDir") and e["Name"] < cutoff:
                    log.info("[%s] archive: removing cloud %s (older than %d days)", pair.name, e["Name"], days)
                    self.rc.call("operations/purge", {"fs": f"{name}:", "remote": e["Path"]})

        # quiet: the folder does not exist until something has been archived
        self.rc.call("operations/list", {"fs": f"{name}:", "remote": self.cloud_archive(pair)}, listed, quiet=True)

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
        params["_filter"] = self.filters(pair)
        log.info("[%s] %s filter: max size %s, max age %s, %d exclude rule(s); checksum=%s track renames=%s",
                 pair.name, method, params["_filter"].get("MaxSize", "none"), params["_filter"].get("MaxAge", "none"),
                 len(params["_filter"]["ExcludeRule"]), pair.checksum, pair.track_renames)
        try:
            log_offset = os.path.getsize(paths.RCLONE_LOG)
        except OSError:
            log_offset = 0
        verb = "Previewing" if dry else ("First sync (resync)" if resync or (pair.mode == "bisync" and not pair.initialised) else "Syncing")
        self._emit(pair, f"{verb}: {pair.local} ⇄ {pair.remote}")

        def ok(res):
            jid = int(res["jobid"])
            self.running[pair.id] = Running(pair.id, jid, time.time(), params.get("resync", False), dry, {}, group,
                                            log_offset)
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
        keep = pair.keep_versions and not dry
        stamp = time.strftime(STAMP)
        arch_local = f"{self.local_archive(pair)}/{stamp}"
        arch_cloud = self.remote_spec(pair, f"{self.cloud_archive(pair)}/{stamp}")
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
            if keep:
                p["backupDir1"], p["backupDir2"] = arch_local, arch_cloud
            if pair.checksum:
                p["compare"] = "size,modtime,checksum"
            if pair.track_renames:
                p["_config"] = {"TrackRenames": True}
                p["maxDeleteRenamesAware"] = True     # a rename must not count towards the delete brake
            return "sync/bisync", p
        src, dst = (remote, local) if pair.mode == "download" else (local, remote)
        method = "sync/copy" if pair.mode == "backup" else "sync/sync"
        p = {"srcFs": src, "dstFs": dst, "createEmptySrcDirs": True}
        cfg: dict = {}
        if dry:
            cfg["DryRun"] = True
        elif keep:
            cfg["BackupDir"] = arch_local if pair.mode == "download" else arch_cloud
        if pair.checksum:
            cfg["CheckSum"] = True
        if pair.track_renames and method == "sync/sync":
            cfg["TrackRenames"] = True
        if cfg:
            p["_config"] = cfg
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
        too_long = [p for p in find_too_long(paths.RCLONE_LOG, r.log_offset, pair.local) if p not in pair.skipped]
        if too_long and not r.dry:
            pair.skipped.extend(too_long)
            self.store.save()
            for p in too_long:
                self._emit(pair, f"Skipping “{p}”: its name is too long for this computer's file system. "
                                 "It stays in Drive; rename it there to sync it.", "warn")
        skip_note = f" · {len(pair.skipped)} skipped (name too long)" if pair.skipped else ""
        if not st.get("success") and too_long and not r.dry:
            # Each retry needs new skips, so this ends once no new names fail.
            self._emit(pair, f"Retrying without {len(too_long)} file(s) that can't be stored here")
            self._next()
            self.run(pid, resync=r.resync)
            return
        if st.get("success"):
            if r.dry:
                msg = f"Preview: {n} file(s) would transfer, {dels} would be deleted"
            else:
                msg = f"Up to date · {n} transferred" + (f", {dels} deleted" if dels else "") + skip_note
                if pair.mode == "bisync":
                    pair.initialised = True
                if pair.keep_versions:
                    self._prune_archive(pair)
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
