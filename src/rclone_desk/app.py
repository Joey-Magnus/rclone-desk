"""Entry point: logging, single instance, rclone daemon, main window."""
from __future__ import annotations

import argparse
import faulthandler
import logging
import logging.handlers
import os
import signal
import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QMessageBox

from . import paths


def setup_logging(debug: bool):
    h = logging.handlers.RotatingFileHandler(paths.APP_LOG, maxBytes=2_000_000, backupCount=3)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(h)
    if debug or sys.stderr.isatty():
        root.addHandler(logging.StreamHandler())
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    faulthandler.enable(open(paths.CACHE_DIR / "crash.log", "a"))

    def hook(t, v, tb):
        logging.getLogger("rclone-desk").critical("uncaught exception", exc_info=(t, v, tb))
    sys.excepthook = hook


def _hand_over_to_running(key: str, log) -> bool:
    """True if another instance is running and should keep the job."""
    import socket as pysocket
    import struct
    import time

    from .updater import vtuple

    sock = QLocalSocket()
    sock.connectToServer(key)
    if not sock.waitForConnected(300):
        return False
    theirs = ""
    if sock.waitForReadyRead(700):        # 1.2+ announces its version; older ones say nothing
        theirs = bytes(sock.readAll()).decode(errors="replace").strip()
    if theirs and vtuple(theirs) >= vtuple(paths.VERSION):
        log.info("already running (%s); asked it to show itself", theirs)
        return True
    # Older instance: find its pid from the socket and ask it to quit.
    try:
        s = pysocket.socket(fileno=os.dup(int(sock.socketDescriptor())))
        pid, _uid, _gid = struct.unpack("3i", s.getsockopt(pysocket.SOL_SOCKET, pysocket.SO_PEERCRED, 12))
        s.close()
    except OSError as e:
        log.error("older instance (%s) is running but its pid could not be read: %s", theirs or "pre-1.2", e)
        return True
    sock.disconnectFromServer()
    log.info("replacing older running instance %s (pid %d) with %s", theirs or "pre-1.2", pid, paths.VERSION)
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:
        log.error("could not stop pid %d: %s", pid, e)
        return True
    deadline = time.time() + 25           # it stops rclone first, which may take 15 s
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        time.sleep(0.2)
    log.error("older instance pid %d did not exit within 25 s; leaving it running", pid)
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(prog=paths.APP_ID, description="Google Drive sync for the desktop, powered by rclone")
    ap.add_argument("--minimized", action="store_true", help="start hidden in the tray")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--version", action="version", version=f"{paths.APP_NAME} {paths.VERSION}")
    args = ap.parse_args(argv)
    setup_logging(args.debug)
    log = logging.getLogger("rclone-desk")
    log.info("starting %s %s (pid %d)", paths.APP_NAME, paths.VERSION, os.getpid())

    app = QApplication(sys.argv[:1])
    app.setApplicationName(paths.APP_ID)
    app.setApplicationDisplayName(paths.APP_NAME)
    app.setDesktopFileName(paths.APP_ID)
    app.setQuitOnLastWindowClosed(False)
    from PyQt6.QtGui import QIcon
    if QIcon.themeName() in ("", "hicolor") or QIcon.fromTheme("folder").isNull():
        # non-KDE sessions: look in the XDG icon folders and use Breeze if installed
        dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
        extra = [os.path.join(d, "icons") for d in [os.path.expanduser("~/.local/share")] + dirs]
        QIcon.setThemeSearchPaths(QIcon.themeSearchPaths() + [d for d in extra if os.path.isdir(d)])
        QIcon.setThemeName("breeze")

    # single instance: a second launch raises the first window, unless that
    # one is an older version left running in the tray after an upgrade, in
    # which case it is asked to quit and this one takes over.
    key = f"{paths.APP_ID}-{os.getuid()}" + os.environ.get("RCLONE_DESK_INSTANCE", "")   # suffix: tests only
    if _hand_over_to_running(key, log):
        return 0
    QLocalServer.removeServer(key)
    server = QLocalServer()
    server.listen(key)

    from .engine import SyncEngine
    from .rc import RcClient
    from . import vault
    from .store import Store, rclone_env
    from .window import MainWindow

    store = Store()
    rc = RcClient()
    rc.extra_env = rclone_env(store.settings)
    if rc.binary and vault.is_encrypted(vault.config_path(rc.binary)):
        # the saved accounts are password protected: nothing works without it
        pw = vault.unlock(rc.binary)
        if pw is None:
            log.info("no config password given; quitting")
            return 0
        rc.config_pass = pw
    engine = SyncEngine(rc, store)
    win = MainWindow(rc, store, engine)

    def greet():
        c = server.nextPendingConnection()
        if c:
            # tell the caller our version; it decides whether to replace us
            c.write(f"{paths.VERSION}\n".encode())
            c.flush()
            c.disconnected.connect(c.deleteLater)
        win.show_front()

    server.newConnection.connect(greet)

    rc.ready.connect(win.on_ready)

    def failed(msg):
        log.error("rclone daemon failure: %s", msg)
        if not win.quitting:
            QMessageBox.critical(win, paths.APP_NAME, msg)

    rc.failed.connect(failed)
    app.aboutToQuit.connect(rc.stop)
    app.aboutToQuit.connect(lambda: log.info("quitting"))
    signal.signal(signal.SIGINT, lambda *_: win.quit())
    signal.signal(signal.SIGTERM, lambda *_: (setattr(win, "quitting", True), app.quit()))
    QTimer(app, interval=500, timeout=lambda: None).start()  # let Python see signals

    if not (args.minimized or store.settings.start_minimized):
        win.show()
    rc.start()
    code = app.exec()
    if getattr(win, "restart_requested", False):
        # a newer version was installed, or a setting needs a fresh start
        server.close()
        argv = [a for a in sys.orig_argv if a != "--minimized"]
        if not win.isVisible():
            argv.append("--minimized")
        log.info("restarting: %s", argv[0])
        os.execv(argv[0], argv)
    return code


if __name__ == "__main__":
    sys.exit(main())
