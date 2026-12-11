"""S5, optional parts: a real compose stack with the Grafana profile and HTTPS mode switched on in .env.

Proves: the HTTPS site serves the PWA and the read API with a certificate from Caddy's own CA (and is not
trusted without it), does not serve /ingest, and is bound to TS_BIND_IP like every other port; `make
https-ca` hands out that CA; Grafana starts with the provisioned datasource and dashboard, and its queries
return what is in the database. The default stack (test_server.py) proves both are off by default.
"""
from __future__ import annotations

import re
import ssl
import subprocess
import time

import httpx
import pytest

from tests.e2e.stack import Stack, free_port


@pytest.fixture(scope="module")
def stack():
    s = Stack()
    try:
        s.init()
        s.https_port = free_port()
        text = s.env_file.read_text()
        for k, v in {"MTF_HTTPS": "1", "HTTPS_PORT": str(s.https_port), "COMPOSE_PROFILES": "grafana"}.items():
            text = re.sub(rf"^#?\s*{k}=.*\n?", "", text, flags=re.M)
            text = text.rstrip("\n") + f"\n{k}={v}\n"
        s.env_file.write_text(text)
        s.up()
        yield s
    finally:
        s.down()


def env_value(stack, key: str) -> str:
    return re.search(rf"^{key}=(.*)$", stack.env_file.read_text(), re.M).group(1).strip()


@pytest.fixture(scope="module")
def ca(stack, tmp_path_factory):
    p = stack.make("https-ca")
    path = re.search(r"^Root CA: (\S+)$", p.stdout, re.M).group(1)
    pem = open(path).read()
    assert pem.startswith("-----BEGIN CERTIFICATE-----")
    return path


@pytest.fixture(scope="module")
def https(stack, ca):
    url = f"https://{stack.bind_ip}:{stack.https_port}"
    ctx = ssl.create_default_context(cafile=ca)
    with httpx.Client(base_url=url, verify=ctx, timeout=10) as c:
        end = time.time() + 60
        while True:
            try:
                c.get("/healthz")
                break
            except httpx.HTTPError:
                if time.time() > end:
                    raise
                time.sleep(1)
        yield c


def test_https_serves_the_pwa_and_api_with_the_caddy_ca(stack, https):
    r = https.get("/")
    assert r.status_code == 200 and "<html" in r.text.lower()
    assert r.http_version in ("HTTP/1.1", "HTTP/2")
    assert https.get("/api/trips").json() == {"trips": []}
    assert https.get("/healthz").status_code == 200
    assert https.get("/manifest.webmanifest").status_code == 200
    # same routes as the plain UI site: no ingest here either
    assert https.post("/ingest", json={}).status_code == 404


def test_https_certificate_is_for_the_server_address_and_untrusted_without_the_ca(stack, ca):
    with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
        httpx.get(f"https://{stack.bind_ip}:{stack.https_port}/healthz", timeout=10)
    out = subprocess.run(["openssl", "s_client", "-connect", f"{stack.bind_ip}:{stack.https_port}",
                          "-CAfile", ca, "-verify_return_error"], input="", capture_output=True, text=True,
                         timeout=30)
    assert "Verify return code: 0 (ok)" in out.stdout, out.stdout[-1500:]


def test_optional_ports_are_on_ts_bind_ip_too(stack):
    seen = {}
    for c in stack.containers():
        svc = c["Config"]["Labels"]["com.docker.compose.service"]
        for _, binds in (c["NetworkSettings"]["Ports"] or {}).items():
            for b in binds or []:
                seen.setdefault(svc, set()).add(b["HostPort"])
                assert b["HostIp"] == stack.bind_ip, (svc, b)
    assert seen["web"] == {str(stack.ui_port), str(stack.ingest_port), str(stack.https_port)}
    assert seen["grafana"] == {str(stack.grafana_port)}
    assert set(seen) == {"web", "ntfy", "grafana"}


def grafana(stack) -> httpx.Client:
    return httpx.Client(base_url=f"http://{stack.bind_ip}:{stack.grafana_port}",
                        auth=("admin", env_value(stack, "GRAFANA_ADMIN_PASSWORD")), timeout=20)


def test_grafana_datasource_and_dashboard_are_provisioned(stack):
    with grafana(stack) as g:
        end = time.time() + 120
        while True:
            try:
                if g.get("/api/health").json().get("database") == "ok":
                    break
            except (httpx.HTTPError, ValueError):
                pass
            assert time.time() < end, "grafana did not come up"
            time.sleep(2)
        assert httpx.get(f"http://{stack.bind_ip}:{stack.grafana_port}/api/search").status_code == 401
        h = g.get("/api/datasources/uid/mikethefreak-db/health")
        assert h.status_code == 200 and h.json()["status"] == "OK", h.text
        found = g.get("/api/search", params={"query": "Corolla"}).json()
        assert [d["uid"] for d in found] == ["mikethefreak-overview"]
        dash = g.get("/api/dashboards/uid/mikethefreak-overview").json()["dashboard"]
        assert {p["title"] for p in dash["panels"]} >= {"Στροφές και ταχύτητα", "Θερμοκρασίες", "Διαδρομές"}


def test_grafana_panels_query_the_database(stack):
    token = stack.create_device()
    now = int(time.time() * 1000)
    body = {"device": "mikethefreak-pi", "sw": "test", "boot_id": "g", "time_synced": True,
            "samples": [{"ts": now - 600_000 + i * 1000, "rpm": 2000 + i, "kph": 50, "coolant_c": 90, "iat_c": 20,
                         "battery_v": 14.1, "stft_pct": 1.5, "ltft_pct": -2.0} for i in range(120)]}
    r = httpx.post(stack.ingest + "/ingest", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=10)
    assert r.status_code == 200 and r.json()["accepted"] == 120
    with grafana(stack) as g:
        dash = g.get("/api/dashboards/uid/mikethefreak-overview").json()["dashboard"]
        # every panel's SQL runs without an error; time series return data for the samples just sent
        for p in dash["panels"]:
            for t in p["targets"]:
                res = g.post("/api/ds/query", json={"queries": [{**t, "intervalMs": 60000, "maxDataPoints": 500}],
                                                    "from": "now-1h", "to": "now"})
                assert res.status_code == 200, (p["title"], res.text)
                r = res.json()["results"][t["refId"]]
                assert "error" not in r, (p["title"], r.get("error"))
                if p["type"] == "timeseries":
                    values = [v for fr in r["frames"] for col in fr["data"]["values"][1:] for v in col
                              if v is not None]
                    assert values, f'{p["title"]}: no data'
        panel = next(p for p in dash["panels"] if p["title"] == "Στροφές και ταχύτητα")
        q = {**panel["targets"][0], "intervalMs": 60000, "maxDataPoints": 500}
        res = g.post("/api/ds/query", json={"queries": [q], "from": "now-1h", "to": "now"})
        assert res.status_code == 200, res.text
        frames = res.json()["results"]["A"]["frames"]
        fields = {f["name"]: vals for fr in frames for f, vals in zip(fr["schema"]["fields"], fr["data"]["values"],
                                                                      strict=True)}
        rpm = [v for v in fields["rpm"] if v is not None]
        assert len(rpm) in (2, 3)  # 2 minutes of samples → 2 or 3 one-minute buckets
        db_avg = float(stack.psql("SELECT avg(rpm) FROM samples"))
        assert min(rpm) <= db_avg <= max(rpm)
