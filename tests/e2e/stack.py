"""A real compose stack for e2e tests (Part B, S2–S6): temp DATA_DIR, TS_BIND_IP=127.0.0.1,
free host ports, its own compose project. Brought up exactly like Mike does: init-host.sh + make up."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server"
CLEANUP_IMAGE = "caddy:2.11.9-alpine"  # any small pinned image already used by the stack


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def remove_container_owned(path: Path) -> None:
    """Delete a temp dir whose contents belong to container users (postgres, grafana…) from inside a
    throwaway container that mounts only that dir (no sudo rm)."""
    subprocess.run(["docker", "run", "--rm", "-v", f"{path}:/t", "--entrypoint", "sh", CLEANUP_IMAGE,
                    "-c", "rm -rf /t/* /t/.[!.]*"], capture_output=True, timeout=120)
    shutil.rmtree(path, ignore_errors=True)


class Stack:
    def __init__(self, bind_ip: str = "127.0.0.1"):
        self.tmp = Path(tempfile.mkdtemp(prefix="mtf-e2e-"))
        self.data_dir = self.tmp / "data"
        self.env_file = self.tmp / ".env"
        self.project = "mtf-e2e-" + uuid.uuid4().hex[:8]
        self.bind_ip = bind_ip
        self.ui_port, self.ingest_port, self.ntfy_port, self.grafana_port = (free_port() for _ in range(4))
        shutil.copy(SERVER / ".env.example", self.env_file)
        text = self.env_file.read_text()
        for k, v in {"UI_PORT": self.ui_port, "INGEST_PORT": self.ingest_port, "NTFY_PORT": self.ntfy_port,
                     "GRAFANA_PORT": self.grafana_port}.items():
            text = re.sub(rf"^{k}=.*$", f"{k}={v}", text, flags=re.M)
        self.env_file.write_text(text)
        self.env = {**os.environ, "MTF_ENV_FILE": str(self.env_file), "MTF_PROJECT": self.project,
                    "MTF_COMPOSE_FILES": "compose.yaml compose.test.yaml", "TS_BIND_IP": bind_ip,
                    # never the developer's own deploy.toml: the test .env above is the whole configuration
                    "MTF_DEPLOY_FILE": str(self.tmp / "deploy.toml")}
        self.ui = f"http://{bind_ip}:{self.ui_port}"
        self.ingest = f"http://{bind_ip}:{self.ingest_port}"
        self.ntfy = f"http://{bind_ip}:{self.ntfy_port}"

    # ---------------------------------------------------------------- commands

    def sh(self, *cmd: str, check: bool = True, timeout: int = 900, input: str | None = None):
        p = subprocess.run(cmd, cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=timeout,
                           input=input)
        if check and p.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} failed ({p.returncode}):\n{p.stdout[-3000:]}\n{p.stderr[-3000:]}")
        return p

    def make(self, target: str, **kw):
        return self.sh("make", "--no-print-directory", target, **kw)

    def compose(self, *args: str, **kw):
        return self.sh("bash", "-c", '. server/scripts/lib.sh && compose "$@"', "compose", *args, **kw)

    def init(self):
        return self.sh("server/scripts/init-host.sh", "--yes", "--no-dropin", "--no-timer", "--data-dir", str(self.data_dir))

    def up(self):
        self.make("up", timeout=1200)
        return self

    def container_id(self, service: str) -> str:
        return self.compose("ps", "-q", service).stdout.strip()

    def containers(self) -> list[dict]:
        ids = self.compose("ps", "-aq").stdout.split()
        return json.loads(self.sh("docker", "inspect", *ids).stdout) if ids else []

    def create_device(self, name: str = "mikethefreak-pi") -> str:
        out = self.sh("server/scripts/create-device.sh", name).stdout
        return re.search(r"^token:\s+(\S+)$", out, re.M).group(1)

    def psql(self, sql: str) -> str:
        return self.compose("exec", "-T", "db", "psql", "-U", "mtf", "-d", "mtf", "-qtAX", "-c", sql).stdout.strip()

    def wait_http(self, url: str, timeout: float = 60) -> httpx.Response:
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                r = httpx.get(url, timeout=3)
                if r.status_code == 200:
                    return r
                last = r.status_code
            except httpx.HTTPError as e:
                last = e
            time.sleep(0.5)
        raise AssertionError(f"{url} not ready: {last}")

    def down(self):
        self.compose("down", "--remove-orphans", check=False, timeout=300)
        remove_container_owned(self.tmp)
