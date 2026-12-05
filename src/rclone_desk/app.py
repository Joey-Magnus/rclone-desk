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

    # single instance: a second launch just raises the first window
    key = f"{paths.APP_ID}-{os.getuid()}"
    sock = QLocalSocket()
    sock.connectToServer(key)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        log.info("already running; asked it to show itself")
        return 0
    QLocalServer.removeServer(key)
    server = QLocalServer()
    server.listen(key)

    from .engine import SyncEngine
    from .rc import RcClient
    from .store import Store
    from .window import MainWindow

    store = Store()
    rc = RcClient()
    engine = SyncEngine(rc, store)
    win = MainWindow(rc, store, engine)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), win.show_front()))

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
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
