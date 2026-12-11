"""Test helpers: the real ELM327 emulator (sim/, not shipped) in the test's own event loop, and a
small real HTTP ingest receiver. Tests run their coroutine with asyncio.run()."""
from __future__ import annotations

import json
import threading
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sim.elm327.emulator import Ecu, Emulator
from sim.elm327.faults import FaultSet


@asynccontextmanager
async def emulator(faults=(), latency=(0, 0), has_maf=True, seed=1, speedup=1.0, pty=False):
    ecu = Ecu(seed=seed, faults=FaultSet(faults), has_maf=has_maf, speedup=speedup)
    emu = Emulator(ecu, latency, seed=seed)
    srv = await emu.start_tcp("127.0.0.1", 0)
    emu.port = srv.sockets[0].getsockname()[1]
    emu.pty_path = await emu.start_pty() if pty else None
    try:
        yield emu
    finally:
        if pty:
            emu._pty_task.cancel()
        await emu.close()


class Receiver:
    """POST /ingest stand-in with the real semantics that matter to the node: bearer token, PK (ts),
    200 {accepted, duplicates}. `script` is a list of status codes to return first (then 200)."""

    def __init__(self, token="t0k3n", script=None, port=0):
        self.token = token
        self.script = list(script or [])
        self.rows: dict[int, dict] = {}
        self.bodies: list[dict] = []
        self.reports: list[dict] = []  # POST /ingest/status: the node's health reports (report.py)
        self.statuses: list[int] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers.get("Authorization") != f"Bearer {outer.token}":
                    return self._send(401, {"detail": "bad token"})
                if self.path.rstrip("/").endswith("/ingest/status"):
                    outer.reports.append(body)
                    return self._send(200, {"ok": True})
                if outer.script:
                    code = outer.script.pop(0)
                    if code != 200:
                        return self._send(code, {"detail": f"scripted {code}"})
                outer.bodies.append(body)
                acc = dup = 0
                for s in body["samples"]:
                    if s["ts"] in outer.rows:
                        dup += 1
                    else:
                        outer.rows[s["ts"]] = {**s, "_boot": body["boot_id"], "_synced": body["time_synced"]}
                        acc += 1
                self._send(200, {"accepted": acc, "duplicates": dup})

            def _send(self, code, obj):
                outer.statuses.append(code)
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        ThreadingHTTPServer.allow_reuse_address = True
        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/ingest"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
