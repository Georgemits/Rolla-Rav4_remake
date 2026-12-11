"""S0: the contract schemas in docs/contract are valid and match the documented example payloads."""
import json
from pathlib import Path

import jsonschema
import pytest
from referencing import Registry, Resource

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "contract"

SPEC_SAMPLE = {"ts": 1765380000123, "rpm": 2150, "kph": 54, "coolant_c": 88, "iat_c": 21,
               "throttle_pct": 18.4, "load_pct": 34.1, "map_kpa": 62, "maf_gs": None,
               "stft_pct": 1.6, "ltft_pct": -2.3, "battery_v": 14.1, "engine_run_s": 312,
               "lat": None, "lon": None}


def _schema(name):
    return json.loads((CONTRACT / name).read_text())


def _validator(name):
    registry = Registry().with_resources(
        (s["$id"].rsplit("/", 1)[-1], Resource.from_contents(s))
        for s in (_schema(p.name) for p in CONTRACT.glob("*.schema.json"))
    )
    return jsonschema.Draft202012Validator(_schema(name), registry=registry)


@pytest.mark.parametrize("path", sorted(CONTRACT.glob("*.schema.json")), ids=lambda p: p.name)
def test_every_schema_is_valid_draft_2020_12(path):
    jsonschema.Draft202012Validator.check_schema(json.loads(path.read_text()))


def test_spec_sample_validates():
    _validator("sample.schema.json").validate(SPEC_SAMPLE)


def test_sample_requires_ts_and_rejects_unknown_fields():
    v = _validator("sample.schema.json")
    assert not v.is_valid({"rpm": 800})
    assert not v.is_valid({"ts": 1, "rpm_typo": 800})
    assert not v.is_valid({"ts": 1, "rpm": -5})
    assert v.is_valid({"ts": 1})


def test_ingest_body_from_spec_validates_and_limits_apply():
    v = _validator("ingest.schema.json")
    body = {"device": "mikethefreak-pi", "sw": "0.1.0", "boot_id": "6f1c0d1e-1111-2222-3333-444455556666",
            "time_synced": True, "samples": [SPEC_SAMPLE], "dtc": ["P0171"]}
    v.validate(body)
    assert not v.is_valid({**body, "samples": [{"ts": 1}] * 1001})
    assert not v.is_valid({**body, "dtc": ["X0171"]})
    assert not v.is_valid({**body, "samples": [{"rpm": 1}]})


def test_ingest_response_shape():
    v = _validator("ingest-response.schema.json")
    assert v.is_valid({"accepted": 3, "duplicates": 0})
    assert not v.is_valid({"accepted": 3})
    assert not v.is_valid({"accepted": 3, "duplicates": 0, "extra": 1})
    assert not v.is_valid({"accepted": -1, "duplicates": 0})


def test_live_status_shape():
    v = _validator("status.schema.json")
    assert v.is_valid({"last_ts": None, "connected": False})
    assert not v.is_valid({"last_ts": 1, "connected": True, "x": 1})
