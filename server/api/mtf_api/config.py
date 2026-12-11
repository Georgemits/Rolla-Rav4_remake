"""Settings from the environment (set by compose from server/.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _version() -> str:
    if os.environ.get("MTF_VERSION"):
        return os.environ["MTF_VERSION"]
    # /app/VERSION in the image; <repo>/VERSION when run from a checkout
    for p in [d / "VERSION" for d in HERE.parents[:3]]:
        if p.exists():
            return p.read_text().strip()
    return "0.0.0"


def _migrations() -> Path:
    if os.environ.get("MTF_MIGRATIONS_DIR"):
        return Path(os.environ["MTF_MIGRATIONS_DIR"])
    candidates = [HERE.parent / "migrations"] + [d / "db" / "migrations" for d in HERE.parents[:2]]
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.environ.get(
        "DATABASE_URL", "postgresql://mtf:mtf@localhost:5432/mtf"))
    migrations_dir: Path = field(default_factory=_migrations)
    version: str = field(default_factory=_version)
    max_body_bytes: int = 512 * 1024
    max_samples: int = 1000
    max_future_ms: int = 24 * 3600 * 1000
    # Earliest plausible sample time; anything older is an unsynced clock that was never rebased.
    min_ts_ms: int = 1_577_836_800_000  # 2020-01-01T00:00:00Z
    rate_per_s: float = float(os.environ.get("MTF_INGEST_RATE_PER_S", "5"))
    rate_burst: int = int(os.environ.get("MTF_INGEST_RATE_BURST", "60"))
    status_interval_s: float = float(os.environ.get("MTF_STATUS_INTERVAL_S", "5"))
    connected_window_s: float = float(os.environ.get("MTF_CONNECTED_WINDOW_S", "30"))
    run_migrations: bool = os.environ.get("MTF_RUN_MIGRATIONS", "1") == "1"
    # written on the host by `make doctor` (systemd timer), mounted read-only (D-027)
    host_report: Path = field(default_factory=lambda: Path(os.environ.get(
        "MTF_HOST_REPORT", "/status/doctor.json")))
