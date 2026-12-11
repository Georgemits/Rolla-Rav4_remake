"""S5 (static half): compose properties, Tailscale ACL and drop-in content, init-host branches
(tailscale lookup, drop-in confirmation) with fake `tailscale` / `systemctl` binaries."""
from __future__ import annotations

import json
import os
import pwd
import re
import subprocess
from pathlib import Path

import pytest

from tests.e2e.stack import ROOT, SERVER, remove_container_owned


def compose_config(*extra_files: str, **env) -> dict:
    e = {**os.environ, "TS_BIND_IP": "100.64.0.9", "DATA_DIR": "/tmp/x", "COMPOSE_PROFILES": "grafana", **env}
    files = [a for f in ("compose.yaml", *extra_files) for a in ("-f", f"server/{f}")]
    return json.loads(subprocess.run(
        ["docker", "compose", *files, "--env-file", "server/.env.example", "config",
         "--format", "json"], cwd=ROOT, env=e, capture_output=True, text=True, check=True).stdout)


def test_https_mode_config_binds_its_port_to_ts_bind_ip_too():
    cfg = compose_config("compose.https.yaml")
    ports = {n: sorted((p["host_ip"], p["published"]) for p in s.get("ports", []))
             for n, s in cfg["services"].items()}
    assert ports["web"] == [("100.64.0.9", "8080"), ("100.64.0.9", "8081"), ("100.64.0.9", "8443")]
    assert all(ip == "100.64.0.9" for ps in ports.values() for ip, _ in ps), ports
    assert not ports.get("db") and not ports.get("api")
    web = cfg["services"]["web"]
    assert web["environment"]["MTF_HTTPS_HOST"] == "100.64.0.9"  # empty in .env → TS_BIND_IP
    assert any(v["target"] == "/etc/caddy/extra/https.caddy" and v.get("read_only") for v in web["volumes"])


def test_https_ca_refuses_when_https_mode_is_off(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text((SERVER / ".env.example").read_text())  # MTF_HTTPS=0
    p = subprocess.run(["server/scripts/https-ca.sh"], cwd=ROOT, capture_output=True, text=True, timeout=60,
                       env={**os.environ, "MTF_ENV_FILE": str(env_file)})
    assert p.returncode != 0 and "HTTPS mode is off" in p.stderr


# ------------------------------------------------------------------ compose

def test_compose_project_services_and_policies():
    cfg = compose_config()
    assert cfg["name"] == "mikethefreak"
    svcs = cfg["services"]
    assert set(svcs) == {"db", "api", "worker", "web", "ntfy", "grafana"}
    assert not any("tailscale" in (s.get("image") or "") or "tailscale" in n for n, s in svcs.items())
    assert svcs["db"]["stop_grace_period"] in ("1m0s", "60s", 60, "1m")
    for name, s in svcs.items():
        assert s["restart"] == "unless-stopped", name
        assert s["logging"]["driver"] == "json-file" and s["logging"]["options"]["max-size"], name
        assert s["deploy"]["resources"]["limits"]["memory"], name
        if name != "grafana":
            assert s.get("healthcheck", {}).get("test"), f"{name} has no healthcheck"
    assert svcs["grafana"]["profiles"] == ["grafana"]
    assert cfg.get("volumes") in (None, {}), "no named volumes: all state in DATA_DIR"
    for name, s in svcs.items():
        for v in s.get("volumes", []):
            assert v["type"] == "bind", (name, v)


def test_images_are_pinned():
    for name, s in compose_config()["services"].items():
        img = s.get("image", "")
        if "build" in s:
            continue
        assert re.search(r":\d+\.\d+\.\d+", img) or re.search(r":v\d+\.\d+\.\d+", img), (name, img)


# ------------------------------------------------------------------ Tailscale files

def test_dropin_waits_for_tailscale():
    text = (SERVER / "tailscale/docker-after-tailscale.conf").read_text()
    assert re.search(r"^After=.*tailscaled\.service", text, re.M)
    assert re.search(r"^Wants=.*tailscaled\.service", text, re.M)
    pre = re.search(r"^ExecStartPre=(.*)$", text, re.M).group(1)
    assert "tailscale ip -4" in pre


def hujson(text: str) -> dict:
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    return json.loads(text)


def test_acl_example():
    raw = (SERVER / "tailscale/acl.example.hujson").read_text()
    assert "allow-all" in raw.lower()
    acl = hujson(raw)
    assert "tag:car" in acl["tagOwners"]
    by_src = {tuple(g["src"]): g for g in acl["grants"]}
    assert by_src[("tag:car",)]["ip"] == ["tcp:8081"]
    assert sorted(by_src[("autogroup:member",)]["ip"]) == sorted(["tcp:8080", "tcp:8082", "tcp:3000"])
    assert any(r["src"] == ["autogroup:member"] and r["dst"] == ["tag:car"] for r in acl["ssh"])
    assert len(acl["grants"]) == 2, "no other (wider) grants in the example"
    assert '"tcp:8443"' in raw and "MTF_HTTPS" in raw, "HTTPS mode needs a hint to allow its port"


# ------------------------------------------------------------------ init-host branches

def fake_bin(d: Path, name: str, script: str) -> None:
    d.mkdir(exist_ok=True)
    (d / name).write_text("#!/bin/sh\n" + script + "\n")
    (d / name).chmod(0o755)


@pytest.fixture
def workdir(tmp_path):
    yield tmp_path
    remove_container_owned(tmp_path)


def run_init(workdir, *args, path_prefix=None, input=None, extra_env=None):
    env = {k: v for k, v in os.environ.items() if k != "TS_BIND_IP"}
    env["MTF_ENV_FILE"] = str(workdir / ".env")
    env["MTF_DEPLOY_FILE"] = str(workdir / "deploy.toml")  # absent unless the test writes it
    if path_prefix:
        env["PATH"] = f"{path_prefix}:{env['PATH']}"
    env.update(extra_env or {})
    return subprocess.run(["server/scripts/init-host.sh", "--data-dir", str(workdir / "data"), *args], cwd=ROOT,
                          env=env, capture_output=True, text=True, timeout=300,
                          input="" if input is None else input)  # never a terminal: prompts get "no"


def test_ts_bind_ip_comes_from_tailscale(workdir):
    fake_bin(workdir / "bin", "tailscale", 'echo 100.101.102.103; echo fd7a:115c:a1e0::1')
    p = run_init(workdir, "--no-dropin", path_prefix=workdir / "bin")
    assert p.returncode == 0, p.stderr
    assert "TS_BIND_IP=100.101.102.103" in (workdir / ".env").read_text().splitlines()


def test_tailscale_without_ipv4_fails_and_writes_nothing(workdir):
    fake_bin(workdir / "bin", "tailscale", 'exit 1')
    p = run_init(workdir, "--no-dropin", path_prefix=workdir / "bin")
    assert p.returncode != 0 and "no IPv4" in p.stderr
    assert not (workdir / ".env").exists()


def test_tailscale_not_installed(workdir):
    p = run_init(workdir, "--no-dropin", extra_env={"PATH": "/usr/local/bin:/usr/bin:/bin"}) \
        if not any(Path(d, "tailscale").exists() for d in ("/usr/local/bin", "/usr/bin", "/bin")) else None
    if p is None:
        raise AssertionError("tailscale is installed on this host: this branch needs a host without it")
    assert p.returncode != 0 and "not installed" in p.stderr


def dropin_env(workdir):
    fake_bin(workdir / "bin", "systemctl", f'echo "$@" >> {workdir}/systemctl.log')
    return {"TS_BIND_IP": "127.0.0.1", "MTF_DROPIN_DIR": str(workdir / "dropin"),
            "MTF_UNIT_DIR": str(workdir / "units"), "MTF_SYSTEMCTL": str(workdir / "bin" / "systemctl")}


@pytest.mark.parametrize("answer", ["n\n", ""])
def test_dropin_not_installed_without_confirmation(workdir, answer):
    p = run_init(workdir, input=answer, extra_env=dropin_env(workdir))
    assert p.returncode == 0, p.stderr
    assert not (workdir / "dropin" / "10-after-tailscale.conf").exists()
    assert "skipped the drop-in" in p.stdout
    assert not (workdir / "systemctl.log").exists()


def test_dropin_installed_with_confirmation_and_idempotent(workdir):
    p = run_init(workdir, "--no-timer", input="y\n", extra_env=dropin_env(workdir))
    assert p.returncode == 0, p.stderr
    target = workdir / "dropin" / "10-after-tailscale.conf"
    assert target.read_text() == (SERVER / "tailscale/docker-after-tailscale.conf").read_text()
    assert (workdir / "systemctl.log").read_text().split() == ["daemon-reload"]
    p = run_init(workdir, "--yes", "--no-timer", extra_env=dropin_env(workdir))
    assert "already installed" in p.stdout
    assert (workdir / "systemctl.log").read_text().split() == ["daemon-reload"]  # not reloaded again


def test_dropin_installed_with_yes(workdir):
    p = run_init(workdir, "--yes", "--no-timer", extra_env=dropin_env(workdir))
    assert p.returncode == 0, p.stderr
    assert (workdir / "dropin" / "10-after-tailscale.conf").exists()


def test_dockerfile_base_images_are_pinned():
    for df in sorted(SERVER.glob("*/Dockerfile")):
        froms = re.findall(r"^FROM\s+(\S+)", df.read_text(), re.M)
        assert froms, df
        for img in froms:
            assert re.search(r":\d+\.\d+\.\d+", img), f"{df}: {img} is not pinned to an exact version"


def test_init_takes_the_servers_settings_from_deploy_toml(workdir):
    """deploy.toml → .env on the first run; later, a changed value is applied only after a yes."""
    deploy = (ROOT / "deploy.example.toml").read_text()
    (workdir / "deploy.toml").write_text(deploy.replace("ui_port = 8080", "ui_port = 9191")
                                         .replace('ntfy_topic = "corolla"', 'ntfy_topic = "rolla"'))
    p = run_init(workdir, "--no-dropin", extra_env={"TS_BIND_IP": "127.0.0.1"})
    assert p.returncode == 0, p.stderr
    env = (workdir / ".env").read_text().splitlines()
    assert "NTFY_TOPIC=rolla" in env and any(ln.startswith("UI_PORT=9191 ") for ln in env)
    assert f"DATA_DIR={workdir / 'data'}" in env, "--data-dir still wins over deploy.toml"
    secrets = [ln for ln in env if ln.startswith("POSTGRES_PASSWORD=")]

    (workdir / "deploy.toml").write_text(deploy.replace("ui_port = 8080", "ui_port = 9292"))
    before = (workdir / ".env").read_text()
    p = run_init(workdir, "--no-dropin", extra_env={"TS_BIND_IP": "127.0.0.1"})
    assert p.returncode != 0 and "UI_PORT: '9191' → '9292'" in p.stdout and "not applied" in p.stderr
    assert (workdir / ".env").read_text() == before
    p = run_init(workdir, "--no-dropin", "--yes", extra_env={"TS_BIND_IP": "127.0.0.1"})
    assert p.returncode == 0, p.stderr
    env = (workdir / ".env").read_text().splitlines()
    assert any(ln.startswith("UI_PORT=9292 ") for ln in env) and "NTFY_TOPIC=corolla" in env
    assert [ln for ln in env if ln.startswith("POSTGRES_PASSWORD=")] == secrets, "secrets are never touched"


# ------------------------------------------------------------------ the doctor timer (D-027)


@pytest.mark.parametrize("answer", ["n\n", ""])
def test_doctor_timer_not_installed_without_confirmation(workdir, answer):
    p = run_init(workdir, "--no-dropin", input=answer, extra_env=dropin_env(workdir))
    assert p.returncode == 0, p.stderr
    assert "skipped the doctor timer" in p.stdout and not (workdir / "units").exists()
    assert (workdir / "data" / "status").is_dir() and (workdir / "data" / "status").stat().st_uid == os.getuid()


def test_doctor_timer_installed_for_this_repo_and_user_and_idempotent(workdir):
    p = run_init(workdir, "--no-dropin", "--yes", extra_env=dropin_env(workdir))
    assert p.returncode == 0, p.stderr
    svc = (workdir / "units" / "mtf-doctor.service").read_text()
    assert "@" not in svc.replace("@…@", ""), "every placeholder filled"
    assert f"User={pwd.getpwuid(os.getuid()).pw_name}" in svc
    assert f"ExecStart=/usr/bin/env python3 {ROOT}/scripts/doctor.py --report" in svc
    assert f"MTF_ENV_FILE={workdir / '.env'}" in svc
    assert "OnUnitActiveSec=5min" in (workdir / "units" / "mtf-doctor.timer").read_text()
    assert (workdir / "systemctl.log").read_text().splitlines() == ["daemon-reload", "enable --now mtf-doctor.timer"]
    p = run_init(workdir, "--no-dropin", "--yes", extra_env=dropin_env(workdir))
    assert "doctor timer already installed" in p.stdout
    assert len((workdir / "systemctl.log").read_text().splitlines()) == 2, "not reloaded again"
