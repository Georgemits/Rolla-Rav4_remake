"""S5 Persistence & exposure: the real compose stack, fed by the fake node.

Proves: init-host prepares .env + data dir; every published port is bound to TS_BIND_IP; the two-port
split (404s); ingest → worker → trips over the real Caddy/api/db; data survives down/up;
`make update` keeps the db container; token rotation; backup/restore.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from tests.e2e.stack import ROOT, Stack


@pytest.fixture(scope="module")
def stack():
    s = Stack()
    try:
        s.init()
        s.up()
        yield s
    finally:
        s.down()


@pytest.fixture(scope="module")
def token(stack):
    return stack.create_device()


def env_values(path) -> dict:
    out = {}
    for line in open(path):
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.split("#")[0].strip()
    return out


def image_uid(image: str, user: str | None = None) -> int:
    args = ["docker", "run", "--rm", "--entrypoint", "id", image, "-u"] + ([user] if user else [])
    return int(subprocess.run(args, capture_output=True, text=True, check=True).stdout)


# ------------------------------------------------------------------ init-host


def test_init_host_env_file_and_secrets(stack):
    env = env_values(stack.env_file)
    assert stat.S_IMODE(os.stat(stack.env_file).st_mode) == 0o600
    assert env["TS_BIND_IP"] == "127.0.0.1"
    assert env["DATA_DIR"] == str(stack.data_dir)
    for k in ("POSTGRES_PASSWORD", "GRAFANA_ADMIN_PASSWORD"):
        assert env[k] not in ("", "change-me") and len(env[k]) >= 32


def test_init_host_is_idempotent(stack):
    before = env_values(stack.env_file)
    out = stack.init().stdout
    assert "generated" not in out
    assert env_values(stack.env_file) == before


def test_data_dir_owned_by_each_container_user(stack):
    d = stack.data_dir
    assert {p.name for p in d.iterdir()} >= {"pgdata", "grafana", "ntfy", "caddy", "backups", "status"}
    assert os.stat(d / "pgdata").st_uid == image_uid("timescale/timescaledb:2.32.3-pg16", "postgres") == 70
    assert os.stat(d / "grafana").st_uid == image_uid("grafana/grafana:13.3.3") == 472
    assert os.stat(d / "ntfy").st_uid == image_uid("binwiederhier/ntfy:v2.38.4")
    assert os.stat(d / "caddy").st_uid == image_uid("caddy:2.11.9-alpine")
    assert os.stat(d / "backups").st_uid == os.getuid()
    assert os.stat(d / "status").st_uid == os.getuid(), "make doctor (this user) writes the app's report"


def test_no_named_volumes_all_state_in_data_dir(stack):
    for c in stack.containers():
        for m in c["Mounts"]:
            assert m["Type"] == "bind", (c["Name"], m)
            assert m["Source"].startswith(str(stack.data_dir)) or m["Source"].startswith(str(ROOT / "server")), m


# ------------------------------------------------------------------ exposure


def test_every_running_published_port_is_on_ts_bind_ip(stack):
    seen = {}
    for c in stack.containers():
        svc = c["Config"]["Labels"]["com.docker.compose.service"]
        for _, binds in (c["NetworkSettings"]["Ports"] or {}).items():
            for b in binds or []:
                seen.setdefault(svc, []).append(b["HostPort"])
                assert b["HostIp"] == stack.bind_ip, (svc, b)
    assert set(seen) == {"web", "ntfy"}, seen  # db, api, worker publish nothing
    assert sorted(seen["web"]) == sorted([str(stack.ui_port), str(stack.ingest_port)])


def test_compose_config_requires_ts_bind_ip():
    env = {k: v for k, v in os.environ.items() if k != "TS_BIND_IP"}
    p = subprocess.run(["docker", "compose", "-f", "server/compose.yaml", "--env-file", "server/.env.example",
                        "config", "-q"], cwd=ROOT, env={**env, "DATA_DIR": "/tmp/x"}, capture_output=True, text=True)
    assert p.returncode != 0 and "TS_BIND_IP" in p.stderr


def test_compose_config_with_grafana_profile_binds_everything_to_ts_ip():
    env = {**os.environ, "TS_BIND_IP": "100.64.0.9", "DATA_DIR": "/tmp/x", "COMPOSE_PROFILES": "grafana"}
    cfg = json.loads(subprocess.run(
        ["docker", "compose", "-f", "server/compose.yaml", "--env-file", "server/.env.example", "config",
         "--format", "json"], cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout)
    ports = {name: [(p["host_ip"], p["published"]) for p in svc.get("ports", [])]
             for name, svc in cfg["services"].items()}
    assert ports["grafana"] == [("100.64.0.9", "3000")]
    assert all(ip == "100.64.0.9" for v in ports.values() for ip, _ in v)
    assert ports["db"] == [] and ports["api"] == []


def test_not_reachable_on_other_host_addresses(stack):
    """Bound to 127.0.0.1 only: the container's bridge address on the host is not served."""
    other = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
    other = [a for a in other if ":" not in a and not a.startswith("127.")]
    if not other:
        raise AssertionError("no non-loopback IPv4 on this host to test against")
    for port in (stack.ui_port, stack.ingest_port, stack.ntfy_port):
        with pytest.raises(httpx.ConnectError):
            httpx.get(f"http://{other[0]}:{port}/healthz", timeout=2)


# ------------------------------------------------------------------ port split


def test_ui_port_serves_pwa_api_healthz_but_not_ingest(stack, token):
    assert stack.wait_http(stack.ui + "/healthz").json()["db"] is True
    r = httpx.get(stack.ui + "/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert httpx.get(stack.ui + "/api/trips").status_code == 200
    r = httpx.post(stack.ui + "/ingest", json={"device": "x", "samples": []},
                   headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 404


@pytest.mark.parametrize("method,path", [("GET", "/"), ("GET", "/api/trips"), ("GET", "/api/live"),
                                         ("GET", "/ingest"), ("PUT", "/ingest"), ("GET", "/index.html")])
def test_ingest_port_is_404_for_everything_else(stack, method, path):
    assert httpx.request(method, stack.ingest + path, timeout=5).status_code == 404


def test_ingest_port_accepts_post_ingest_and_healthz(stack, token):
    assert stack.wait_http(stack.ingest + "/healthz").status_code == 200
    now = int(time.time() * 1000)
    r = httpx.post(stack.ingest + "/ingest", headers={"Authorization": f"Bearer {token}"},
                   json={"device": "mikethefreak-pi", "samples": [{"ts": now - 2 * 86_400_000, "rpm": 800}]})
    assert r.status_code == 200 and r.json() == {"accepted": 1, "duplicates": 0}
    assert httpx.post(stack.ingest + "/ingest", json={"device": "x", "samples": []},
                      headers={"Authorization": "Bearer nope"}).status_code == 401


def test_ntfy_is_up_on_its_port(stack):
    assert stack.wait_http(stack.ntfy + "/v1/health").json()["healthy"] is True


# ------------------------------------------------------------------ data path


def test_fake_node_data_lands_in_db_and_becomes_trips(stack, token, tmp_path):
    before = int(stack.psql("SELECT count(*) FROM samples"))
    dump = tmp_path / "truth.jsonl"
    p = subprocess.run([sys.executable, "-m", "sim.uplink.fake_node", "--endpoint", stack.ingest + "/ingest",
                        "--token", token, "--trips", "2", "--trip-minutes", "3", "--speedup", "0", "--seed", "5",
                        "--dump", str(dump)], cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    summary = json.loads(p.stdout.splitlines()[-1])
    truth = [json.loads(line) for line in dump.read_text().splitlines()]
    assert summary["accepted"] == len(truth)
    assert int(stack.psql("SELECT count(*) FROM samples")) == before + len(truth)
    # spot-check values: DB vs the generator's ground truth
    t = truth[len(truth) // 2]
    row = stack.psql(f"SELECT rpm, kph, coolant_c FROM samples WHERE ts = TIMESTAMPTZ 'epoch' + {t['ts']} * "
                     "INTERVAL '1 ms'").split("|")
    assert [float(x) for x in row] == pytest.approx([t["rpm"], t["kph"], t["coolant_c"]])
    # the worker (2 s interval in compose.test.yaml) turns them into two trips
    end = time.time() + 60
    trips = []
    while time.time() < end:
        trips = [x for x in httpx.get(stack.ui + "/api/trips").json()["trips"] if x["start_ts"] >= truth[0]["ts"]]
        if len(trips) == 2 and sum(x["sample_count"] for x in trips) == len(truth):
            break
        time.sleep(1)
    assert len(trips) == 2 and sum(x["sample_count"] for x in trips) == len(truth)
    assert all(x["km"] > 0.3 for x in trips)


def test_sse_streams_through_caddy(stack, token):
    events = []
    got, subscribed = threading.Event(), threading.Event()

    def read():
        with httpx.stream("GET", stack.ui + "/api/live", timeout=30) as r:
            for line in r.iter_lines():
                if line.startswith("event: status"):
                    subscribed.set()  # the api sends a status frame right after subscribing
                if line.startswith("data:") and '"rpm": 4321' in line:
                    events.append(json.loads(line[5:]))
                    got.set()
                    return

    t = threading.Thread(target=read, daemon=True)
    t.start()
    assert subscribed.wait(10), "no status frame from /api/live through Caddy"
    now = int(time.time() * 1000)
    httpx.post(stack.ingest + "/ingest", headers={"Authorization": f"Bearer {token}"},
               json={"device": "mikethefreak-pi", "samples": [{"ts": now, "rpm": 4321}]})
    assert got.wait(10), "sample event did not arrive through Caddy (buffering?)"
    assert events[0]["ts"] == now


def test_api_logs_are_json(stack):
    out = stack.compose("logs", "--no-log-prefix", "api").stdout
    lines = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    ingest = [x for x in lines if x.get("msg") == "ingest"]
    assert ingest and {"level", "device", "accepted"} <= set(ingest[0])


def test_rotate_token(stack):
    old = stack.create_device("rotate-me")
    hdr = {"Authorization": f"Bearer {old}"}
    body = {"device": "rotate-me", "samples": [{"ts": int(time.time() * 1000) - 5000}]}
    assert httpx.post(stack.ingest + "/ingest", headers=hdr, json=body).status_code == 200
    out = stack.sh("server/scripts/rotate-token.sh", "rotate-me").stdout
    new = out.split("token:")[1].split()[0]
    assert httpx.post(stack.ingest + "/ingest", headers=hdr, json=body).status_code == 401
    assert httpx.post(stack.ingest + "/ingest", headers={"Authorization": f"Bearer {new}"},
                      json=body).status_code == 200
    assert "exists already" in stack.sh("server/scripts/create-device.sh", "rotate-me", check=False).stderr


# ------------------------------------------------------------------ persistence


def wait_worker_caught_up(stack, timeout=60):
    """Every sample lies inside a trip of its device: the worker has processed everything."""
    end = time.time() + timeout
    while time.time() < end:
        if stack.psql("SELECT count(*) FROM samples s WHERE NOT EXISTS (SELECT 1 FROM trips t WHERE "
                      "t.device_id = s.device_id AND s.ts BETWEEN t.start_ts AND t.end_ts)") == "0":
            return
        time.sleep(1)
    raise AssertionError("worker did not catch up")


def test_data_survives_down_and_up(stack):
    wait_worker_caught_up(stack)
    counts = stack.psql("SELECT (SELECT count(*) FROM samples) || ',' || (SELECT count(*) FROM trips)")
    stack.make("down")
    assert stack.compose("ps", "-q").stdout.strip() == ""
    stack.up()
    assert stack.psql("SELECT (SELECT count(*) FROM samples) || ',' || (SELECT count(*) FROM trips)") == counts
    stack.wait_http(stack.ui + "/healthz")


def test_make_update_rebuilds_app_and_keeps_the_db_container(stack):
    before = {s: stack.container_id(s) for s in ("db", "api", "worker", "web", "ntfy")}
    # A new release = new app images (the version is part of the image tag).
    stack.env["MTF_NO_PULL"] = "1"
    out = stack.sh("make", "--no-print-directory", "update", "MTF_VERSION=9.9.9-e2e", timeout=1200).stdout
    assert "skipping git pull" in out
    after = {s: stack.container_id(s) for s in before}
    assert after["db"] == before["db"] and after["ntfy"] == before["ntfy"]
    for s in ("api", "worker", "web"):
        assert after[s] != before[s], f"{s} was not recreated"
        img = json.loads(stack.sh("docker", "inspect", after[s]).stdout)[0]["Config"]["Image"]
        assert img.endswith(":9.9.9-e2e"), img
    stack.wait_http(stack.ui + "/healthz")
    assert int(stack.psql("SELECT count(*) FROM samples")) > 0


def test_backup_and_restore(stack):
    out = stack.make("backup").stdout
    path = out.split("backup: ")[1].split()[0]
    assert os.path.getsize(path) > 1000
    n = stack.psql("SELECT count(*) FROM samples")
    stack.psql("DELETE FROM devices WHERE name = 'rotate-me'")
    stack.sh("server/scripts/restore.sh", path, "--yes", timeout=600)
    stack.wait_http(stack.ui + "/healthz", timeout=120)
    assert stack.psql("SELECT count(*) FROM devices WHERE name = 'rotate-me'") == "1"
    assert stack.psql("SELECT count(*) FROM samples") == n


# ------------------------------------------------------------------ make card / make doctor


def test_make_card_creates_a_device_whose_token_the_api_accepts(stack, tmp_path):
    import tomllib
    deploy = (ROOT / "deploy.example.toml").read_text()
    key = "tskey-" + "auth-kE2ECARD-1234567890abcdef"  # split: no key-shaped literal in the source
    deploy = (deploy.replace('tailscale_authkey = ""', f'tailscale_authkey = "{key}"')
              .replace('hostname = "mikethefreak-pi"', 'hostname = "card-pi"')
              .replace("ο-κωδικός-του-hotspot", "hotspot-pass-1").replace("ο-κωδικός-του-σπιτιού", "home-pass-22"))
    Path(stack.env["MTF_DEPLOY_FILE"]).write_text(deploy)
    out = tmp_path / "mikethefreak.toml"
    p = stack.sh("make", "--no-print-directory", "card", f"OUT={out}")
    assert "removed tailscale_authkey" in p.stdout
    card = tomllib.loads(out.read_text())
    token = card["server"]["token"]
    body = {"device": "card-pi", "samples": [{"ts": int(time.time() * 1000) - 5000}]}
    assert httpx.post(stack.ingest + "/ingest", headers={"Authorization": f"Bearer {token}"}, json=body).status_code == 200
    Path(stack.env["MTF_DEPLOY_FILE"]).unlink()


def test_make_doctor_on_the_running_stack(stack, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "tailscale").write_text(f"#!/bin/sh\necho {stack.bind_ip}\n")
    (fake / "tailscale").chmod(0o755)
    env = {**stack.env, "PATH": f"{fake}:{os.environ['PATH']}"}
    stack.compose("up", "-d", "--wait", "--wait-timeout", "300", timeout=400)  # restore/update restarted services
    p = subprocess.run(["make", "--no-print-directory", "doctor"], cwd=ROOT, env=env, capture_output=True,
                       text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    for line in ("✅ Tailscale", "✅ db", "✅ api", "✅ worker", "✅ web", "✅ ntfy", "✅ backup",
                 f"✅ app :{stack.ui_port}", f"✅ ingest :{stack.ingest_port}", f"✅ ntfy :{stack.ntfy_port}",
                 "✅ Pi card-pi"):
        assert line in p.stdout, (line, p.stdout)
    # a stopped service is a problem, with its fix
    stack.compose("stop", "worker")
    try:
        p = subprocess.run(["make", "--no-print-directory", "doctor"], cwd=ROOT, env=env, capture_output=True,
                           text=True, timeout=120)
        assert p.returncode != 0 and "❌ worker" in p.stdout and "make logs S=worker" in p.stdout
    finally:
        stack.compose("start", "worker")


def test_system_view_end_to_end(stack, token, tmp_path):
    """D-027 through the real Caddy: the Pi's report on the ingest port only, the host report written by
    make doctor on the host and read by the api through its read-only mount, refused uploads as events."""
    st = {"device": "mikethefreak-pi", "sw": "0.5.0", "at": int(time.time() * 1000), "problems": ["clock not synced yet"],
          "obd": {"link": "connected"}, "buffer": {"depth": 7}, "clock_synced": False}
    hdr = {"Authorization": f"Bearer {token}"}
    assert httpx.post(stack.ingest + "/ingest/status", json=st, headers=hdr).status_code == 200
    assert httpx.post(stack.ui + "/ingest/status", json=st, headers=hdr).status_code == 404, "not on the UI port"
    assert httpx.post(stack.ingest + "/ingest", json={"device": "x", "samples": []},
                      headers={"Authorization": "Bearer stale"}).status_code == 401

    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "tailscale").write_text(f"#!/bin/sh\necho {stack.bind_ip}\n")
    (fake / "tailscale").chmod(0o755)
    env = {**stack.env, "PATH": f"{fake}:{os.environ['PATH']}"}
    stack.compose("up", "-d", "--wait", "--wait-timeout", "300", timeout=400)
    p = subprocess.run([sys.executable, "scripts/doctor.py", "--report"], cwd=ROOT, env=env, capture_output=True,
                       text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    assert (stack.data_dir / "status" / "doctor.json").exists()

    s = httpx.get(stack.ui + "/api/system", timeout=10).json()
    assert s["host_missing"] is None and {"Tailscale", "api", "worker"} <= {c["name"] for c in s["host"]["checks"]}
    assert not any(c["name"].startswith("Pi") for c in s["host"]["checks"])
    pi = next(d for d in s["devices"] if d["name"] == "mikethefreak-pi")
    assert pi["status"]["problems"] == ["clock not synced yet"] and pi["status"]["buffer"]["depth"] == 7
    assert any("unknown device token" in e["message"] for e in s["events"])
    assert s["worker_last_pass"] and s["worker_last_pass"] > time.time() * 1000 - 120_000
    # the api can read the host report but never write it
    api = stack.container_id("api")
    w = stack.sh("docker", "exec", api, "sh", "-c", "touch /status/x", check=False)
    assert w.returncode != 0 and "Read-only" in w.stderr
