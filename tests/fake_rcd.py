#!/usr/bin/env python3
"""Minimal stand-in for `rclone rcd` used only for UI screenshots/tests."""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

port = int(next(a for a in sys.argv if a.startswith("--rc-addr=")).rsplit(":", 1)[1])
jobs = {}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        m = self.path.strip("/")
        out = {}
        if m == "core/version":
            out = {"version": "v1.73.0-fake"}
        elif m == "config/dump":
            out = {"gdrive": {"type": "drive", "scope": "drive"}, "work": {"type": "drive"}}
        elif m == "operations/about":
            out = {"total": 15 * 2**30, "used": 9.3 * 2**30, "trashed": 412 * 2**20}
        elif m in ("sync/bisync", "sync/sync", "sync/copy"):
            jid = len(jobs) + 1
            jobs[jid] = time.time()
            out = {"jobid": jid}
        elif m == "job/status":
            done = time.time() - jobs[body["jobid"]] > 30
            out = {"finished": done, "success": True}
        elif m == "core/stats":
            t = min(1, (time.time() - min(jobs.values() or [time.time()])) / 30)
            out = {"bytes": int(t * 840e6), "totalBytes": int(840e6), "speed": 28e6, "eta": int(30 - t * 30),
                   "transfers": 37, "transferring": [
                       {"name": "Photos/2026/IMG_4411.HEIC", "percentage": 64, "speedAvg": 9e6, "size": 4.1e6},
                       {"name": "Projects/thesis-final-v7.odt", "percentage": 22, "speedAvg": 2e6, "size": 1.8e6}]}
        elif m == "mount/listmounts":
            out = {"mountPoints": [{"Fs": "gdrive:", "MountPoint": "/home/u/GoogleDrive"}]}
        elif m == "operations/list":
            out = {"list": [{"Name": n, "Path": n, "IsDir": True} for n in ("Documents", "Photos", "Projects")]}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
