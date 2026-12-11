"""Shared fixtures for server S0 tests: a real PostgreSQL in Docker (TimescaleDB and plain),
a fresh database per test, and the api served by a real uvicorn on a real socket."""
from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import asyncpg
import pytest

SERVER = Path(__file__).resolve().parent
sys.path[:0] = [str(SERVER / "api"), str(SERVER / "worker")]

TIMESCALE_IMAGE = "timescale/timescaledb:2.32.3-pg16"  # keep in sync with compose.yaml
PLAIN_IMAGE = "postgres:16.16-alpine"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class PgContainer:
    def __init__(self, image: str):
        self.port = _free_port()
        self.name = f"mtf-test-pg-{uuid.uuid4().hex[:8]}"
        subprocess.run(["docker", "run", "-d", "--rm", "--name", self.name, "-e", "POSTGRES_PASSWORD=test",
                        "-e", "POSTGRES_USER=test", "-p", f"127.0.0.1:{self.port}:5432", image],
                       check=True, capture_output=True, timeout=120)
        self.admin = f"postgresql://test:test@127.0.0.1:{self.port}/postgres"
        end = time.time() + 90
        while True:
            try:
                asyncio.run(self._ping())
                break
            except (OSError, asyncpg.PostgresError, asyncpg.exceptions.InterfaceError, ConnectionError):
                if time.time() > end:
                    self.stop()
                    raise
                time.sleep(0.5)

    async def _ping(self):
        c = await asyncpg.connect(self.admin, timeout=3)
        await c.fetchval("SELECT 1")
        await c.close()

    def new_db(self) -> str:
        name = "t_" + uuid.uuid4().hex[:12]

        async def create():
            c = await asyncpg.connect(self.admin)
            await c.execute(f'CREATE DATABASE "{name}"')
            await c.close()
        asyncio.run(create())
        return f"postgresql://test:test@127.0.0.1:{self.port}/{name}"

    def stop(self):
        subprocess.run(["docker", "rm", "-fv", self.name], capture_output=True, timeout=60)


@pytest.fixture(scope="session")
def timescale():
    if os.environ.get("MTF_TEST_PG_ADMIN"):
        raise pytest.UsageError("external DB not supported; tests start their own containers")
    c = PgContainer(TIMESCALE_IMAGE)
    yield c
    c.stop()


@pytest.fixture(scope="session")
def plain_pg():
    c = PgContainer(PLAIN_IMAGE)
    yield c
    c.stop()


@pytest.fixture
def dsn(timescale):
    return timescale.new_db()


def run(coro):
    return asyncio.run(coro)


async def _q(dsn, sql, *args):
    c = await asyncpg.connect(dsn)
    try:
        return await c.fetch(sql, *args)
    finally:
        await c.close()


def q(dsn, sql, *args):
    """Run one query in a fresh connection and return the rows."""
    return run(_q(dsn, sql, *args))


def add_device(dsn, name="mikethefreak-pi") -> str:
    token = secrets.token_urlsafe(24)
    q(dsn, "INSERT INTO devices(name, token_sha256) VALUES ($1, $2)", name,
      hashlib.sha256(token.encode()).hexdigest())
    return token


class ApiServer:
    def __init__(self, dsn: str, **overrides):
        import uvicorn
        from mtf_api.config import Settings
        from mtf_api.main import create_app

        settings = Settings(database_url=dsn, **overrides)
        self.app = create_app(settings)
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port,
                                                    log_level="warning", lifespan="on"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        end = time.time() + 30
        while not self.server.started:
            if time.time() > end or not self.thread.is_alive():
                raise RuntimeError("api did not start")
            time.sleep(0.05)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(10)


@pytest.fixture
def api(dsn):
    s = ApiServer(dsn)
    yield s
    s.stop()
