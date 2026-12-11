"""Plain-SQL migrations, applied in order at api startup (DECISIONS D-010).

File name: NNN_name.sql, optionally NNN_name.<variant>.sql for an alternative of the same version.
Header directives (comment lines at the top):
    -- mtf: requires timescaledb      only when the extension is available
    -- mtf: requires !timescaledb     only when it is not (plain PostgreSQL fallback)
    -- mtf: no-transaction            run outside a transaction (continuous aggregates need this)
Applied versions are recorded in schema_migrations. A pg advisory lock serialises concurrent runners.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

import asyncpg

log = logging.getLogger("mtf.migrate")
LOCK_ID = 727_001
_NAME = re.compile(r"^(\d{3})_([a-z0-9_]+)(?:\.([a-z0-9]+))?\.sql$")


@dataclass
class Migration:
    version: str  # e.g. "003_samples_1m"
    path: Path
    requires: str | None
    transaction: bool

    def applies(self, has_timescale: bool) -> bool:
        if self.requires is None:
            return True
        if self.requires == "timescaledb":
            return has_timescale
        if self.requires == "!timescaledb":
            return not has_timescale
        raise ValueError(f"{self.path.name}: unknown requirement {self.requires!r}")


def discover(directory: Path) -> list[Migration]:
    out = []
    for p in sorted(directory.glob("*.sql")):
        m = _NAME.match(p.name)
        if not m:
            raise ValueError(f"bad migration file name {p.name}")
        requires, transaction = None, True
        for line in p.read_text().splitlines():
            if not line.startswith("--"):
                break
            d = re.match(r"--\s*mtf:\s*(.+)$", line)
            if not d:
                continue
            words = d.group(1).split()
            if words[0] == "requires":
                requires = words[1]
            elif words[0] == "no-transaction":
                transaction = False
        out.append(Migration(f"{m.group(1)}_{m.group(2)}", p, requires, transaction))
    return out


async def timescale_available(conn: asyncpg.Connection) -> bool:
    return bool(await conn.fetchval(
        "SELECT count(*) FROM pg_available_extensions WHERE name = 'timescaledb'"))


async def migrate(dsn_or_conn, directory: Path) -> list[str]:
    """Apply pending migrations; return the versions applied now."""
    conn = dsn_or_conn if isinstance(dsn_or_conn, asyncpg.Connection) else await asyncpg.connect(dsn_or_conn)
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", LOCK_ID)
        try:
            await conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY, file text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())""")
            done = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}
            has_ts = await timescale_available(conn)
            applied = []
            for mig in discover(directory):
                if mig.version in done or not mig.applies(has_ts):
                    continue
                sql = mig.path.read_text()
                log.info("applying migration %s", mig.path.name)
                if mig.transaction:
                    async with conn.transaction():
                        await conn.execute(sql)
                        await conn.execute("INSERT INTO schema_migrations(version, file) VALUES ($1, $2)",
                                           mig.version, mig.path.name)
                else:
                    for stmt in split_statements(sql):
                        await conn.execute(stmt)
                    await conn.execute("INSERT INTO schema_migrations(version, file) VALUES ($1, $2)",
                                       mig.version, mig.path.name)
                done.add(mig.version)
                applied.append(mig.version)
            return applied
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", LOCK_ID)
    finally:
        if conn is not dsn_or_conn:
            await conn.close()


def split_statements(sql: str) -> list[str]:
    """Split on ';' at line ends (no-transaction files keep to simple statements)."""
    body = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    return [s.strip() for s in re.split(r";\s*\n", body + "\n") if s.strip()]
