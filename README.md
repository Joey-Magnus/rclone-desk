# Rclone Desk

A Qt/KDE desktop app for **Google Drive (and other cloud) sync on Linux**, powered by a bundled,
source-built [rclone](https://github.com/rclone/rclone).

- **Sync folders:** pair a local folder with a cloud folder:
  - two-way sync (rclone `bisync`)
  - mirror to the cloud
  - mirror to this computer
  - backup that never deletes

  Each pair runs on its own schedule. Features include a preview (dry run), a
  safety brake on mass deletes, conflict rules, ignore patterns, size and age
  limits, a folder tree to choose what syncs, and a checksum **verify** that
  changes nothing. A pair can compare file contents (checksums) instead of
  size and date, and notice renamed files instead of uploading them again.
- **Safety net:** files a sync replaces or deletes are kept (30 days by
  default) and can be put back from "Replaced and deleted files".
- **Accounts:** Google Drive, OneDrive, Dropbox, Box, pCloud, Nextcloud/WebDAV,
  SFTP, S3-compatible storage and Backblaze B2, plus any other rclone remote.
  - guided setup of **your own Google API key** (rclone's shared key is rate
    limited from 1 April 2027)
  - **encrypted folders** (rclone `crypt`): files are encrypted before upload
  - **combined storage** (rclone `union`): several accounts pooled into one
  - **split large files** (`chunker`) and **compressed folders** (`compress`)
  - used and free storage, empty trash, find duplicate names
  - optional **password** that encrypts the saved sign-ins (rclone config
    encryption); the desktop keyring can remember it if `secret-tool` is
    installed
- **Files:** browse an account without syncing it: upload, download, rename,
  delete and copy a share link.
  - Google Drive **Shared with me**: browse, download, or copy into your Drive;
    a shared folder can also be mirrored to this computer
  - Google Drive **Trash**: see trashed files and put a folder's trash back
  - **Copy between accounts:** copy, move or mirror a folder from one cloud to
    another, with a preview
  - **What uses space:** sizes of every folder and the largest files
- **Google Docs:** skipped by default, or exported as Office files or PDF when
  mirroring to this computer.
- **Drive as folder:** mount an account with the VFS cache and browse it in
  Dolphin. It can mount automatically at start.
- **Share on network:** serve a cloud folder to other devices at home as a web
  page, a WebDAV folder, a DLNA media server, an SFTP, FTP, S3 or NFS server,
  or a restic backup target. Shares are read-only unless you allow changes.
- **Activity:** live transfers with speed and progress, plus a history of what
  happened and rclone's live log.
- **Tray and background:** the app runs in the system tray and can start at
  login. It also offers pause/resume, notifications and a bandwidth limit
  (schedules supported).
- **Updates:** the app checks this repository's releases when it starts and
  offers a one-click install (checksum verified, installed with `apt` after
  the usual password prompt). A copy left running in the tray is replaced by
  the new version automatically. The check can be turned off in Settings.

It uses its own rclone (`/usr/lib/rclone-desk/rclone`), started as a private
`rclone rcd` on 127.0.0.1 with a random password. It shares
`~/.config/rclone/rclone.conf` with any rclone CLI you have.

![Rclone Desk](docs/screenshot.png)

## Install

Download the `.deb` from [Releases](https://github.com/Joey-Magnus/rclone-desk/releases), then:

```bash
sudo apt install ./rclone-desk_1.3.0_amd64.deb
```

If apt prints `Download is performed unsandboxed as root ... couldn't be accessed by
user '_apt'`, that is only a notice: the install still succeeds. To avoid it, copy
the .deb to `/tmp` first and install it from there.

Depends on `python3-pyqt6` and `qt6-svg-plugins`. `fuse3` is recommended for
mounts. Runs on Ubuntu/Kubuntu 24.04+, Debian 13+.

## Build

```bash
sudo apt install golang-go python3-pyqt6 git   # Go >= 1.26
./build-deb.sh                      # -> dist/rclone-desk_<ver>_<arch>.deb
cd src && python3 -m rclone_desk    # run from source
python3 tests/e2e.py build/rclone   # end-to-end test against the real rclone
```

`build-deb.sh` fetches rclone at a pinned upstream commit into `upstream/`,
applies `patches/` and builds it with `CGO_ENABLED=0`.

Logs are written to `~/.cache/rclone-desk/` (`rclone-desk.log`, `rclone.log`,
`crash.log`). Settings are saved in `~/.config/rclone-desk/state.json`.

## rclone improvements

The review of upstream commit `2884f21` turned up the issues below. All of
them are fixed in the bundled rclone (`patches/`), and each was sent
upstream: a pull request for the small bug fixes, and an issue with a
ready branch for the bigger changes, as rclone's contributing guide asks.

| Change | Upstream |
|---|---|
| drive: fix changes missed after a failed change-notify poll (mounts went stale) | [PR #10552](https://github.com/rclone/rclone/pull/10552) |
| rc: return the `progress` field documented for `job/status` | [PR #10553](https://github.com/rclone/rclone/pull/10553) |
| drive: don't retry the whole sync when the drive is full | [PR #10554](https://github.com/rclone/rclone/pull/10554) |
| drive: resume uploads from the offset the server committed (HTTP 308 `Range`) | [issue #10555](https://github.com/rclone/rclone/issues/10555), [PR #10563](https://github.com/rclone/rclone/pull/10563) |
| bisync: stop `sync/bisync` over rc taking over the process log (broke concurrent jobs, hid live logs) | [issue #10556](https://github.com/rclone/rclone/issues/10556) |
| rc: `core/log` to read recent log lines while jobs run | [issue #10557](https://github.com/rclone/rclone/issues/10557), [PR #10564](https://github.com/rclone/rclone/pull/10564) |
| bisync: stopping a job with `job/stop` shuts down gracefully, so no `--resync` is needed | [issue #10558](https://github.com/rclone/rclone/issues/10558) |
| bisync: atomic lock files; locks left by dead processes are cleared | [issue #10559](https://github.com/rclone/rclone/issues/10559) |
| bisync: `needsResync`, `retryable` and copy counts in rc results; documented that `resyncMode` implies resync | [issue #10560](https://github.com/rclone/rclone/issues/10560) |

PRs #10563 and #10564 are by Saurabh Bhoir. They build on the issue
branches and fix two bugs in them: a chunk could be skipped after repeated
partial commits, and `core/log` could panic when `since` was past the newest
line. Both fixes are included in the bundled rclone since 1.1.1.

How they were tested:

- **New unit tests:** every change has new unit tests. The Drive token fix's
  test was checked to fail without the fix.
- **bisync golden suite:** all 130 cases pass with `-race`.
- **`make quicktest`:** clean. The only failure is `cmd/gitannex`, which
  needs `rclone` on PATH and fails on unmodified master too.
- **End-to-end:** this app's test (`tests/e2e.py`) has 31 checks against
  the built daemon, including:
  - graceful stop
  - stale-lock recovery
  - parallel two-way syncs
  - live log
- **Not tested:** the Drive changes have not been run against a real Google
  Drive account.
