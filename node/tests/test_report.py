"""S0: the Pi's health report (report.py): contract shape, when it is sent, old servers (404)."""
import asyncio
import json
import time
from pathlib import Path

import jsonschema
from mtf_node import report

from node.tests.test_cli_status import status

SCHEMA = json.loads((Path(__file__).resolve().parents[2] / "docs/contract/node-status.schema.json").read_text())


def test_report_matches_the_contract_and_carries_the_problems():
    now = int(time.time() * 1000)
    rep = report.build(status(obd__link="no-ecu", buffer__depth=42), "mikethefreak-pi", "boot1", now)
    jsonschema.Draft202012Validator(SCHEMA).validate(rep)
    assert rep["obd"]["link"] == "no-ecu" and rep["buffer"]["depth"] == 42 and rep["at"] == now
    assert any("ECU does not answer" in p for p in rep["problems"])
    assert report.build(status(), "p", "b", now)["problems"] == []


def test_report_cuts_long_values_to_the_contract():
    rep = report.build(status(uplink__last_error="x" * 1000, obd__adapter="A" * 300), "p", "b", 1)
    jsonschema.Draft202012Validator(SCHEMA).validate(rep)


def test_status_url_comes_from_the_ingest_endpoints():
    assert report.status_url("http://mike-server:8081/ingest") == "http://mike-server:8081/ingest/status"
    assert report.status_url("http://mike-server:8081/other") is None
    r = report.Reporter(["http://a:8081/ingest", "http://100.64.0.1:8081/ingest/"], "t", None)
    assert r.urls == ["http://a:8081/ingest/status", "http://100.64.0.1:8081/ingest/status"]


def test_sent_every_minute_and_at_once_when_the_problems_change():
    r = report.Reporter(["http://a/ingest"], "t", None)
    assert r.due([], 0)
    r.done(200, [], 0)
    assert not r.due([], 30) and r.due([], 61)
    assert r.due(["OBD link is no-ecu"], 31), "a new problem goes out right away"
    r.done(200, ["OBD link is no-ecu"], 31)
    assert not r.due(["OBD link is no-ecu"], 40)
    assert r.due([], 41), "and so does its recovery"


def test_old_server_404_is_asked_again_only_every_15_minutes():
    r = report.Reporter(["http://a/ingest"], "t", None)
    r.done(404, [], 0)
    assert not r.due([], 600) and r.due([], 901)


def test_send_tries_the_next_endpoint_and_uses_the_token():
    calls = []

    def post(url, body, token, timeout):
        calls.append((url, token, json.loads(body)["device"]))
        if "dead" in url:
            raise OSError("refused")
        return 200, {"ok": True}
    r = report.Reporter(["http://dead/ingest", "http://ok/ingest"], "t0k3n", post)
    rep = report.build(status(), "mikethefreak-pi", "b", 1)
    asyncio.run(r.tick(rep, 0))
    assert calls == [("http://dead/ingest/status", "t0k3n", "mikethefreak-pi"),
                     ("http://ok/ingest/status", "t0k3n", "mikethefreak-pi")]
    assert r.last_code == 200 and not r.due([], 1)


def test_nothing_answering_is_retried_next_minute():
    def post(*a):
        raise OSError("down")
    r = report.Reporter(["http://a/ingest"], "t", post)
    asyncio.run(r.tick(report.build(status(), "p", "b", 1), 0))
    assert r.last_code is None and not r.due([], 30) and r.due([], 61)
