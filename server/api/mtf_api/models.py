"""Pydantic models mirroring docs/contract/*.schema.json (a test asserts they agree)."""
from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Num = float | None


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ts: int = Field(ge=0)
    rpm: Num = Field(default=None, ge=0, le=16383.75)
    kph: Num = Field(default=None, ge=0, le=255)
    coolant_c: Num = Field(default=None, ge=-40, le=215)
    iat_c: Num = Field(default=None, ge=-40, le=215)
    throttle_pct: Num = Field(default=None, ge=0, le=100)
    load_pct: Num = Field(default=None, ge=0, le=100)
    map_kpa: Num = Field(default=None, ge=0, le=255)
    maf_gs: Num = Field(default=None, ge=0, le=655.35)
    stft_pct: Num = Field(default=None, ge=-100, le=99.22)
    ltft_pct: Num = Field(default=None, ge=-100, le=99.22)
    battery_v: Num = Field(default=None, ge=0, le=30)
    engine_run_s: int | None = Field(default=None, ge=0, le=65535)
    lat: Num = Field(default=None, ge=-90, le=90)
    lon: Num = Field(default=None, ge=-180, le=180)


METRICS = [f for f in Sample.model_fields if f != "ts"]

Dtc = Annotated[str, StringConstraints(pattern=r"^[PCBU][0-9A-F]{4}$")]


class IngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str = Field(min_length=1, max_length=64)
    sw: str | None = Field(default=None, max_length=32)
    boot_id: str | None = Field(default=None, max_length=64)
    time_synced: bool = True
    samples: list[Sample] = Field(max_length=1000)
    dtc: list[Dtc] | None = Field(default=None, max_length=64)


class IngestResponse(BaseModel):
    accepted: int
    duplicates: int
