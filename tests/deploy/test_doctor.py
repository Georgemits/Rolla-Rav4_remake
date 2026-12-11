"""make doctor: evaluate() over hand-made facts (the live gather() runs in S5 against the real stack)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import deploy  # noqa: E402
import doctor  # noqa: E402

HEALTHY = {s: {"state": "running", "health": "healthy"} for s in doctor.SERVICES}


def facts(**over) -> dict:
    f = {"version": "0.4.0", "env": {"TS_BIND_IP": "100.64.0.9", "UI_PORT": "8080"}, "env_mode": 0o600,
         "deploy": "absent", "tailscale_ip": "100.64.0.9", "containers": dict(HEALTHY),
         "endpoints": {"app :8080": True, "ingest :8081": True, "ntfy :8082": True},
         "devices": [{"name": "mikethefreak-pi", "last_seen_s": 300.0, "sw": "0.4.0"}],
         "disk_free": 50e9, "backup_age_s": 3600.0}
    f.update(over)
    return f


def levels(checks, name=None) -> dict:
    return {c.name: c.level for c in checks if name is None or c.name == name}


def find(checks, name):
    return next(c for c in checks if c.name == name)


def test_healthy_deployment_is_all_ok():
    checks = doctor.evaluate(facts())
    assert set(levels(checks).values()) == {"ok"}, [c for c in checks if c.level != "ok"]
    assert {"Tailscale", "db", "api", "worker", "web", "ntfy", "Pi mikethefreak-pi", "disk", "backup"} <= set(levels(checks))


def test_no_env_stops_early_with_the_fix():
    checks = doctor.evaluate(facts(env=None))
    assert [(c.level, c.name) for c in checks] == [("fail", "server/.env")] and "make init" in checks[0].fix


def test_tailscale_address_changed_since_init():
    c = find(doctor.evaluate(facts(tailscale_ip="100.64.0.10")), "Tailscale")
    assert c.level == "fail" and "TS_BIND_IP" in c.detail and "make init" in c.fix
    assert find(doctor.evaluate(facts(tailscale_ip=None)), "Tailscale").level == "fail"


def test_containers_missing_stopped_or_unhealthy():
    cont = dict(HEALTHY, worker={"state": "running", "health": "unhealthy"}, db={"state": "exited", "health": ""})
    del cont["ntfy"]
    lv = levels(doctor.evaluate(facts(containers=cont)))
    assert lv["worker"] == lv["db"] == lv["ntfy"] == "fail" and lv["api"] == "ok"
    assert find(doctor.evaluate(facts(containers=cont)), "worker").fix == "make logs S=worker"
    assert levels(doctor.evaluate(facts(containers=None)))["containers"] == "fail"
    starting = dict(HEALTHY, worker={"state": "running", "health": "starting"})
    assert levels(doctor.evaluate(facts(containers=starting)))["worker"] == "warn", "just (re)started: not broken"


def test_grafana_is_expected_only_with_its_profile():
    assert "grafana" not in levels(doctor.evaluate(facts()))
    env = {"TS_BIND_IP": "100.64.0.9", "COMPOSE_PROFILES": "grafana"}
    assert levels(doctor.evaluate(facts(env=env)))["grafana"] == "fail"


def test_endpoint_down():
    c = find(doctor.evaluate(facts(endpoints={"app :8080": False})), "app :8080")
    assert c.level == "fail"


@pytest.mark.parametrize("device,level,word", [
    ({"last_seen_s": None, "sw": ""}, "warn", "never sent"),
    ({"last_seen_s": 10 * 86400.0, "sw": "0.4.0"}, "warn", "10 days ago"),
    ({"last_seen_s": 60.0, "sw": "0.3.0"}, "warn", "server 0.4.0"),
    ({"last_seen_s": 60.0, "sw": "0.4.0"}, "ok", "60 s ago"),
])
def test_pi_seen_from_the_server(device, level, word):
    c = find(doctor.evaluate(facts(devices=[{"name": "p", **device}])), "Pi p")
    assert c.level == level and word in c.detail
    if "server 0.4.0" in c.detail:
        assert c.fix == "make deploy-node HOST=p"


def test_no_device_yet_points_to_make_card():
    c = find(doctor.evaluate(facts(devices=[])), "Pi")
    assert c.level == "warn" and "make card" in c.fix


def test_pi_over_ssh():
    assert find(doctor.evaluate(facts(pi_status={"problems": []})), "Pi (ssh)").level == "ok"
    c = find(doctor.evaluate(facts(pi_status={"problems": ["OBD not connected"]})), "Pi (ssh)")
    assert c.level == "warn" and "OBD not connected" in c.detail
    assert find(doctor.evaluate(facts(pi_status="no answer")), "Pi (ssh)").level == "warn"
    assert "Pi (ssh)" not in levels(doctor.evaluate(facts()))


def test_disk_and_backup_thresholds():
    assert levels(doctor.evaluate(facts(disk_free=1e9)))["disk"] == "fail"
    assert levels(doctor.evaluate(facts(disk_free=5e9)))["disk"] == "warn"
    assert levels(doctor.evaluate(facts(backup_age_s=None)))["backup"] == "warn"
    assert levels(doctor.evaluate(facts(backup_age_s=9 * 86400.0)))["backup"] == "warn"


def test_deploy_toml_drift_and_errors():
    dep = deploy.parse((ROOT / "deploy.example.toml").read_text())
    env = {**dep.env(), "TS_BIND_IP": "100.64.0.9"}
    assert find(doctor.evaluate(facts(env=env, deploy=dep)), "deploy.toml").level == "ok"
    env["UI_PORT"] = "9999"
    c = find(doctor.evaluate(facts(env=env, deploy=dep)), "deploy.toml")
    assert c.level == "warn" and "UI_PORT" in c.detail and "make init" in c.fix
    assert find(doctor.evaluate(facts(deploy="server.ui_port must be 1–65535")), "deploy.toml").level == "fail"


def test_world_readable_env_is_flagged():
    assert levels(doctor.evaluate(facts(env_mode=0o644)))["server/.env"] == "warn"


def test_parse_ps_both_compose_formats():
    line = '{"Service":"api","State":"running","Health":"healthy"}\n{"Service":"db","State":"exited","Health":""}\n'
    arr = '[{"Service":"api","State":"running","Health":"healthy"},{"Service":"db","State":"exited","Health":""}]'
    want = {"api": {"state": "running", "health": "healthy"}, "db": {"state": "exited", "health": ""}}
    assert doctor.parse_ps(line) == doctor.parse_ps(arr) == want


def test_report_for_the_app_has_the_host_checks_only(tmp_path):
    """Each Pi reports itself to the api: the host report leaves the Pi lines out (D-027)."""
    checks = doctor.evaluate(facts(pi_status={"problems": []}))
    rep = doctor.report(checks, "0.5.0", 1_765_380_000_000)
    names = [c["name"] for c in rep["checks"]]
    assert "Tailscale" in names and "backup" in names and not any(n.startswith("Pi") for n in names)
    assert rep["at"] == 1_765_380_000_000 and rep["version"] == "0.5.0"
    assert set(rep["checks"][0]) == {"level", "name", "detail", "fix"}
    path = tmp_path / "status" / "doctor.json"
    doctor.write_report(path, rep)
    import json
    import stat
    assert json.loads(path.read_text()) == rep
    assert stat.S_IMODE(path.stat().st_mode) == 0o644, "the api container (another uid) reads it"
    assert not list(path.parent.glob("*.tmp"))
