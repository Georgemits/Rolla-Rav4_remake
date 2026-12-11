"""deploy.toml → server/.env and → the Pi's card (scripts/deploy.py). The card is checked by the Pi's own
first-boot validator; the server scripts are replaced by fakes that log how they were called."""
from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import deploy  # noqa: E402

EXAMPLE = (ROOT / "deploy.example.toml").read_text()
AUTHKEY = "tskey-" + "auth-kDEPLOYTEST-1234567890abcdef"  # split: no key-shaped literal in the source
TOKEN = "f00d" * 16


def filled(**subs) -> str:
    """The example with real-looking values (what a user writes), then `subs` as regex → replacement."""
    t = (EXAMPLE.replace('tailscale_authkey = ""', f'tailscale_authkey = "{AUTHKEY}"')
         .replace("ο-κωδικός-του-hotspot", "hotspot-pass-1").replace("ο-κωδικός-του-σπιτιού", "home-pass-22"))
    for pat, rep in subs.items():
        t, n = re.subn(pat, rep, t, flags=re.M)
        assert n, pat
    return t


def errors(text: str) -> str:
    with pytest.raises(deploy.Invalid) as e:
        deploy.parse(text)
    return str(e.value)


# ---------------------------------------------------------------------------- the file itself

def test_example_values_are_the_defaults():
    """deploy.example.toml shows the defaults: a setting left out means exactly what the example says."""
    d = tomllib.loads(EXAMPLE)
    for section, defaults in deploy.DEFAULTS.items():
        assert set(d[section]) == set(defaults), section
        for k, v in defaults.items():
            if k != "wifi":
                assert d[section][k] == v, (section, k)


def test_every_managed_key_is_a_real_env_key():
    example_env = (ROOT / "server/.env.example").read_text()
    for k in deploy.parse(EXAMPLE).env():
        assert re.search(rf"^#?\s*{k}=", example_env, re.M), k


def test_all_problems_are_reported_at_once():
    msg = errors(filled(**{r"^ui_port = 8080": "ui_port = 8082", r'^obd_pin = "1234"': "obd_pin = 1234",
                           r'^ntfy_topic = "corolla"': 'ntfy_topic = "my topic"', r"^grafana = false": "grafana = 1",
                           r'^telegram_chat_id = ""': 'telegram_chat_id = "42"'}))
    for part in ("ntfy_port and server.ui_port are both 8082", "car.obd_pin must be text in quotes", "ntfy_topic",
                 "grafana must be true or false", "both telegram_bot_token and telegram_chat_id"):
        assert part in msg, part


def test_a_typo_is_named_not_ignored():
    assert "unknown setting(s) in [server]: ui_prot" in errors(filled(**{r"^ui_port": "ui_prot"}))
    assert "unknown section(s): sever" in errors("[sever]\nname = 'x'\n")


def test_ports_of_optional_services_count_only_when_on():
    same = {r"^grafana_port = 3000": "grafana_port = 8080"}
    deploy.parse(filled(**same))  # Grafana off: its port is not opened
    assert "every port must be different" in errors(filled(**same, **{r"^grafana = false": "grafana = true"}))


def test_env_mapping():
    env = deploy.parse(filled(**{r"^grafana = false": "grafana = true", r"^https = false": "https = true",
                                 r'^name = "mike-server"': 'name = "nas"'})).env()
    assert env["SERVER_HOST"] == "nas" and env["COMPOSE_PROFILES"] == "grafana" and env["MTF_HTTPS"] == "1"
    assert env["UI_PORT"] == "8080" and env["INGEST_PORT"] == "8081" and env["NTFY_TOPIC"] == "corolla"


# ---------------------------------------------------------------------------- server/.env

def test_env_apply_keeps_comments_secrets_and_unmanaged_lines():
    text = "TS_BIND_IP=100.1.2.3\nUI_PORT=8080        # app\nPOSTGRES_PASSWORD=s3cret\n# COMPOSE_PROFILES=grafana\n"
    out = deploy.env_apply(text, {"UI_PORT": "9090", "COMPOSE_PROFILES": "", "NTFY_TOPIC": "car"})
    assert "UI_PORT=9090        # app" in out.splitlines()
    assert "POSTGRES_PASSWORD=s3cret" in out and "TS_BIND_IP=100.1.2.3" in out
    assert "NTFY_TOPIC=car" in out.splitlines()
    assert "COMPOSE_PROFILES=\n" not in out, "an empty value for an absent key is left out"
    assert deploy.env_values(out)["UI_PORT"] == "9090"


def run(*args, cwd=None, env=None, stdin=None):
    return subprocess.run([sys.executable, str(ROOT / "scripts/deploy.py"), *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})}, stdin=stdin or subprocess.DEVNULL, timeout=60)


@pytest.fixture
def files(tmp_path):
    (tmp_path / "deploy.toml").write_text(filled(**{r"^ui_port = 8080": "ui_port = 9090"}))
    (tmp_path / ".env").write_text((ROOT / "server/.env.example").read_text())
    return tmp_path


def test_env_on_a_fresh_file_applies_without_asking(files):
    p = run("env", "--env-file", str(files / ".env"), "--fresh", env={"MTF_DEPLOY_FILE": str(files / "deploy.toml")})
    assert p.returncode == 0, p.stderr
    assert deploy.env_values((files / ".env").read_text())["UI_PORT"] == "9090"
    assert stat.S_IMODE((files / ".env").stat().st_mode) == 0o600


def test_env_never_changes_existing_values_without_a_yes(files):
    before = (files / ".env").read_text()
    p = run("env", "--env-file", str(files / ".env"), env={"MTF_DEPLOY_FILE": str(files / "deploy.toml")})
    assert p.returncode == 1 and "UI_PORT: '8080' → '9090'" in p.stdout and "not applied" in p.stderr
    assert (files / ".env").read_text() == before
    p = run("env", "--env-file", str(files / ".env"), "--yes", env={"MTF_DEPLOY_FILE": str(files / "deploy.toml")})
    assert p.returncode == 0 and deploy.env_values((files / ".env").read_text())["UI_PORT"] == "9090"
    p = run("env", "--env-file", str(files / ".env"), env={"MTF_DEPLOY_FILE": str(files / "deploy.toml")})
    assert p.returncode == 0 and "already matches" in p.stdout


def test_telegram_token_is_not_printed(files):
    (files / "deploy.toml").write_text(filled(**{r'^telegram_bot_token = ""': 'telegram_bot_token = "123:SECRETBOT"',
                                                 r'^telegram_chat_id = ""': 'telegram_chat_id = "42"'}))
    p = run("env", "--env-file", str(files / ".env"), env={"MTF_DEPLOY_FILE": str(files / "deploy.toml")})
    assert "SECRETBOT" not in p.stdout + p.stderr and "TELEGRAM_BOT_TOKEN: '' → '(set)'" in p.stdout


# ---------------------------------------------------------------------------- the card

def test_card_passes_the_pis_own_validation_with_the_same_values():
    dep = deploy.parse(filled(**{r'^obd_mode = "bluetooth"': 'obd_mode = "synthetic"'}))
    text = deploy.render_card(dep, TOKEN)
    fb = deploy.firstboot()
    s = fb.validate(text, Path("/usr/share/zoneinfo"))
    assert (s.hostname, s.server_host, s.ingest_port, s.token, s.authkey) == (
        "mikethefreak-pi", "mike-server", 8081, TOKEN, AUTHKEY)
    assert [(w["ssid"], w["psk"], w["priority"]) for w in s.wifi] == [
        ("iPhone του Mike", "hotspot-pass-1", 10), ("home", "home-pass-22", 20)]
    assert s.obd["mode"] == "synthetic" and s.obd["pin"] == "1234"


def test_card_is_scrubbed_by_the_pi_after_first_boot():
    """The Pi replaces every secret it applied with "applied": that must work on a card this tool wrote."""
    fb = deploy.firstboot()
    text = deploy.render_card(deploy.parse(filled()), TOKEN)
    out = fb.scrub(text, {"psk:iPhone του Mike", "psk:home", "authkey", "token"})
    assert AUTHKEY not in out and TOKEN not in out and "hotspot-pass-1" not in out
    assert fb.validate(out, Path("/usr/share/zoneinfo")).pending_secrets() == []


@pytest.mark.parametrize("subs,why", [
    ({r'^tailscale_authkey = .*$': 'tailscale_authkey = ""'}, "tailscale_authkey is empty"),
    ({r"hotspot-pass-1": "ο-κωδικός-του-hotspot"}, "still the example's text"),
    ({r"hotspot-pass-1": "short"}, "the Pi would refuse this card: wifi 'iPhone του Mike': password must be 8–63"),
    ({r'^hostname = "mikethefreak-pi"': 'hostname = "Mike_Pi"'}, "the Pi would refuse this card: hostname"),
    ({r'^timezone = "Europe/Athens"': 'timezone = "Europe/Atlantis"'}, "unknown timezone"),
    ({r'^tailscale_authkey = .*$': 'tailscale_authkey = "abc"'}, "must start with tskey-"),
])
def test_card_problems_are_caught_before_anything_is_created(subs, why):
    with pytest.raises(deploy.Invalid) as e:
        deploy.check_card(deploy.parse(filled(**subs)))
    assert why in str(e.value)


@pytest.fixture
def card_env(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    log = tmp_path / "calls"
    for name, body in {
        "create-device.sh": f'if [ -e "{tmp_path}/exists" ]; then echo "error: device \'$1\' exists already; use rotate-token.sh $1" >&2; exit 1; fi',
        "rotate-token.sh": "true",
    }.items():
        (scripts / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{body}\n'
                                    f'echo "device: $1"; echo "token:  {TOKEN}"\n')
        (scripts / name).chmod(0o755)
    boot = tmp_path / "bootfs"
    boot.mkdir()
    (boot / "cmdline.txt").write_text("console=tty1\n")
    (tmp_path / "deploy.toml").write_text(filled())
    env = {"MTF_DEPLOY_FILE": str(tmp_path / "deploy.toml"), "MTF_SERVER_SCRIPTS": str(scripts)}
    return tmp_path, boot, log, env


def calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def test_card_writes_the_boot_partition_and_forgets_the_authkey(card_env):
    tmp, boot, log, env = card_env
    p = run("card", "--boot", str(boot), env=env)
    assert p.returncode == 0, p.stderr
    card = tomllib.loads((boot / "mikethefreak.toml").read_text())
    assert card["server"] == {"host": "mike-server", "ingest_port": 8081, "token": TOKEN}
    assert card["tailscale"]["authkey"] == AUTHKEY
    assert calls(log) == ["create-device.sh mikethefreak-pi"]
    left = (tmp / "deploy.toml").read_text()
    assert AUTHKEY not in left and 'tailscale_authkey = ""' in left
    assert left == filled().replace(AUTHKEY, ""), "only the key changed: comments and Wi-Fi stay"
    p = run("card", "--boot", str(boot), env=env)
    assert p.returncode == 1 and "tailscale_authkey is empty" in p.stderr, "a used key is never reused"


def test_card_refuses_a_folder_that_is_not_the_boot_partition(card_env):
    tmp, boot, log, env = card_env
    (boot / "cmdline.txt").unlink()
    p = run("card", "--boot", str(boot), env=env)
    assert p.returncode == 1 and "bootfs" in p.stderr
    assert calls(log) == [] and not (boot / "mikethefreak.toml").exists()
    assert AUTHKEY in (tmp / "deploy.toml").read_text()


def test_card_for_an_existing_device_rotates_its_token_only_when_told(card_env):
    tmp, boot, log, env = card_env
    (tmp / "exists").touch()
    p = run("card", "--boot", str(boot), env=env)
    assert p.returncode == 1 and "nothing written" in p.stderr and "stops sending" in p.stdout
    assert calls(log) == ["create-device.sh mikethefreak-pi"] and not (boot / "mikethefreak.toml").exists()
    p = run("card", "--out", str(tmp / "card.toml"), "--yes", env=env)
    assert p.returncode == 0, p.stderr
    assert calls(log)[-1] == "rotate-token.sh mikethefreak-pi"
    assert stat.S_IMODE((tmp / "card.toml").stat().st_mode) == 0o600
    assert tomllib.loads((tmp / "card.toml").read_text())["server"]["token"] == TOKEN
