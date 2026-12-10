import os
from pathlib import Path

APP_ID = "rclone-desk"
APP_NAME = "Rclone Desk"
VERSION = "1.2.1"

_xdg_config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
_xdg_cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
_xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))

CONFIG_DIR = _xdg_config / APP_ID
CACHE_DIR = _xdg_cache / APP_ID
DATA_DIR = _xdg_data / APP_ID
# Replaced and deleted files are kept here (local side) and in this folder
# at the top of the cloud account (cloud side), one sub-folder per run.
ARCHIVE_DIR = DATA_DIR / "archive"
CLOUD_ARCHIVE = ".rclone-desk-archive"
STATE_FILE = CONFIG_DIR / "state.json"
APP_LOG = CACHE_DIR / "rclone-desk.log"
RCLONE_LOG = CACHE_DIR / "rclone.log"
AUTOSTART_FILE = _xdg_config / "autostart" / f"{APP_ID}.desktop"

# Where the .deb puts the rclone binary built from source.
BUNDLED_RCLONE = "/usr/lib/rclone-desk/rclone"

for d in (CONFIG_DIR, CACHE_DIR, DATA_DIR):
    d.mkdir(parents=True, exist_ok=True)
