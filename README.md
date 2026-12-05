# Rclone Desk

A Qt/KDE desktop app for **Google Drive sync on Linux**, powered by a bundled,
source-built [rclone](https://github.com/rclone/rclone).

- **Sync folders:** pair a local folder with a Drive folder:
  - two-way sync (rclone `bisync`)
  - mirror to the cloud
  - mirror to this computer
  - backup that never deletes

  Each pair runs on its own schedule. Features include a preview (dry run), a
  safety brake on mass deletes, conflict rules, ignore patterns and skipping
  Google Docs.
- **Accounts:** connect Google Drive with your browser (OAuth). You can choose a
  shared drive, use your own API client ID, and see used and free storage.
- **Drive as folder:** mount Drive with the VFS cache and browse it in Dolphin.
  It can mount automatically at start.
- **Activity:** live transfers with speed and progress, plus a history of what
  happened.
- **Tray and background:** the app runs in the system tray and can start at
  login. It also offers pause/resume, notifications, a bandwidth limit
  (schedules supported) and a single-instance check.

It uses its own rclone (`/usr/lib/rclone-desk/rclone`), started as a private
`rclone rcd` on 127.0.0.1 with a random password. It shares
`~/.config/rclone/rclone.conf` with any rclone CLI you have.

![Rclone Desk](docs/screenshot.png)

## Install

Download the `.deb` from [Releases](https://github.com/Joey-Magnus/rclone-desk/releases), then:

```bash
sudo apt install ./rclone-desk_1.0.0_amd64.deb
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

## rclone review: suggested improvements

This review covers upstream commit `2884f21` (2026-12-04). Items marked
**patched** are fixed in the bundled binary (`patches/`).

1. **Bug: `sync/bisync` over rc takes over the process-wide logger.**
   (`cmd/bisync/rc.go:176`)
   - It changes the global log level and output, and restores them by popping a
     shared stack.
   - Two bisync jobs at once pop each other's capture.
   - Logs from mounts and other jobs vanish into the bisync buffer.
   - The log is only written out at the end, so nothing shows while it runs.
   - *Workaround here:* jobs run one at a time.
   - *Fix:* collect output with `log.Handler.AddOutput` instead of redirecting.
2. **Stopping a bisync with `job/stop` forces a full `--resync`.**
   (`cmd/bisync/operations.go:412`)
   - Graceful shutdown only happens on a signal. A cancelled rc context is
     marked critical.
   - *Fix:* watch `ctx.Done()` and run the same graceful cutoff. Until then the
     app warns before stopping.
3. **Bug (patched): Drive change polling drops changes after a temporary
   error.** (`backend/drive/drive.go:3332`)
   - `changeNotifyRunner` returned an empty page token on error, so the next
     poll started from a fresh token.
   - Every change made in the meantime was skipped, and mounts showed stale
     listings.
4. **`job/status` documents a `progress` field it never returned (patched).**
   - It now returns the job group's stats while the job runs.
5. **Bug: bisync lock files never expire after a crash, and creating them isn't
   atomic.** (`cmd/bisync/lockfile.go`)
   - The default `--max-lock` is effectively forever, and the PID is never
     checked.
   - The lock is created with check-then-write instead of `O_EXCL`.
   - *Workaround here:* the app passes `maxLock=2m`. Bisync renews the lock
     while it runs.
6. **bisync over rc returns only text.** A GUI has to scrape output to find
   "needs resync" or conflicts. It should add `needsResync`, `retryable` and
   per-direction counts.
7. **Drive resumable upload ignores the committed `Range` on HTTP 308.**
   (`backend/drive/upload.go:211`) After retries run out, the whole file
   restarts. (Uncertain how often Google commits less than a full chunk.)
8. **"Drive full" (`storageQuotaExceeded`) is retried** unless
   `--drive-stop-on-upload-limit` is set, which re-runs whole syncs for
   nothing. It should be `NoRetryError`.
9. **No log streaming over rc.** A ring buffer with `core/log?since=` would let
   GUIs show live logs.
10. **`resyncMode` quietly turns on resync.** Passing `resyncMode=newer` to
    `sync/bisync` without `resync` still runs a full resync every time, so
    deletes never propagate. I found this through this app's end-to-end test.
    The rc docs should say so, or `resyncMode` should be ignored unless
    `resync` is set.
11. **OAuth uses one fixed port (53682)**, so only one sign-in can run at a time.
    The GUI serialises sign-ins.
