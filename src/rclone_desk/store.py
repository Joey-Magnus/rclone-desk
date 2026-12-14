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
    max_size_mb: int = 0              # leave out files larger than this; 0 = no limit
    max_age_days: int = 0             # leave out files not changed for this long; 0 = no limit
    checksum: bool = False            # compare file contents (checksums), not only size and time
    track_renames: bool = False       # move renamed files instead of uploading them again
    shared_with_me: bool = False      # Drive: the cloud folder is in "Shared with me"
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
    kind: str = "http"                # http | webdav | dlna | sftp | ftp | s3 | nfs | restic
    writable: bool = False            # other devices may change files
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
    drive_chunk_mb: int = 8           # Google Drive upload chunk size (rclone's default is 8M)
    drive_ack_abuse: bool = False     # download files Google has flagged as malware or spam


DRIVE_CHUNKS_MB = (8, 16, 32, 64, 128, 256)     # rclone needs a power of two


def rclone_env(s: Settings) -> dict[str, str]:
    """Settings rclone only reads when it starts, as RCLONE_* environment variables."""
    env = {}
    if s.drive_chunk_mb in DRIVE_CHUNKS_MB and s.drive_chunk_mb != 8:
        env["RCLONE_DRIVE_CHUNK_SIZE"] = f"{s.drive_chunk_mb}M"
    if s.drive_ack_abuse:
        env["RCLONE_DRIVE_ACKNOWLEDGE_ABUSE"] = "true"
    return env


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
