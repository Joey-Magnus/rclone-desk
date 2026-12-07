"""Persistent app state: sync pairs, mounts and settings (JSON in ~/.config)."""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import asdict, dataclass, field

from . import paths

log = logging.getLogger("rclone-desk.store")

MODES = {
    "bisync": ("Two-way sync", "Changes on either side are copied to the other, deletions included."),
    "upload": ("Mirror to cloud", "The cloud folder is made identical to this computer. Cloud-only files are removed."),
    "download": ("Mirror to computer", "This computer is made identical to the cloud folder. Local-only files are removed."),
    "backup": ("Backup to cloud", "New and changed files are copied up. Nothing is ever deleted in the cloud."),
}

DEFAULT_EXCLUDES = [".~lock.*#", "*.tmp", "*.part", "*.crdownload", ".Trash-*/**", "~$*", ".DS_Store", "Thumbs.db"]


@dataclass
class Pair:
    name: str
    local: str
    remote: str                       # e.g. "gdrive:Documents"
    mode: str = "bisync"
    interval_min: int = 15            # 0 = manual only
    enabled: bool = True
    skip_gdocs: bool = True           # Google Docs can't round-trip as files
    conflict: str = "newer"           # bisync --conflict-resolve
    max_delete: int = 50              # percent safety brake
    excludes: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))
    # Cloud paths skipped automatically because this computer can't store
    # them (e.g. a name longer than the file system allows). Cleared when the
    # pair's folders change.
    skipped: list[str] = field(default_factory=list)
    unselected: list[str] = field(default_factory=list)   # cloud folders left out of the sync
    keep_versions: bool = True        # keep replaced/deleted files in the archive
    gdocs: str = "skip"               # skip | office | pdf (export; "Mirror to computer" only)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    initialised: bool = False         # bisync needs one --resync run first
    last_run: float = 0.0
    last_ok: bool | None = None
    last_msg: str = ""

    def due(self, now: float) -> bool:
        return self.enabled and self.interval_min > 0 and now - self.last_run >= self.interval_min * 60


@dataclass
class Mount:
    remote: str
    mountpoint: str
    auto: bool = True
    cache_mode: str = "full"


@dataclass
class Share:
    """A cloud folder served on the local network."""
    remote: str
    kind: str = "http"                # http | webdav | dlna
    port: int = 8080
    user: str = ""
    password: str = ""
    auto: bool = False
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


@dataclass
class Settings:
    start_minimized: bool = False
    close_to_tray: bool = True
    notify: bool = True
    bwlimit: str = ""                 # e.g. "4M" or "08:00,1M 19:00,off"
    transfers: int = 4
    paused: bool = False
    check_updates: bool = True
    keep_days: int = 30               # how long archived files are kept; 0 = forever


class Store:
    def __init__(self):
        self.pairs: list[Pair] = []
        self.mounts: list[Mount] = []
        self.shares: list[Share] = []
        self.settings = Settings()
        self.load()

    def load(self):
        if not paths.STATE_FILE.exists():
            return
        try:
            raw = json.loads(paths.STATE_FILE.read_text())
            known = Pair.__dataclass_fields__
            self.pairs = [Pair(**{k: v for k, v in p.items() if k in known}) for p in raw.get("pairs", [])]
            self.mounts = [Mount(**m) for m in raw.get("mounts", [])]
            self.shares = [Share(**{k: v for k, v in m.items() if k in Share.__dataclass_fields__})
                           for m in raw.get("shares", [])]
            s = raw.get("settings", {})
            self.settings = Settings(**{k: v for k, v in s.items() if k in Settings.__dataclass_fields__})
        except Exception:
            log.exception("could not read %s; keeping a copy and starting fresh", paths.STATE_FILE)
            paths.STATE_FILE.rename(paths.STATE_FILE.with_suffix(f".broken-{int(time.time())}"))

    def save(self):
        data = {
            "pairs": [asdict(p) for p in self.pairs],
            "mounts": [asdict(m) for m in self.mounts],
            "shares": [asdict(m) for m in self.shares],
            "settings": asdict(self.settings),
        }
        tmp = paths.STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.chmod(tmp, 0o600)          # may hold a network-share password
        os.replace(tmp, paths.STATE_FILE)

    def pair(self, pid: str) -> Pair | None:
        return next((p for p in self.pairs if p.id == pid), None)
