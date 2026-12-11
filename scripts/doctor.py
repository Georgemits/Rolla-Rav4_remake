#!/usr/bin/env python3
"""make doctor: is the whole deployment healthy? Run on the server. One line per check, and for every
problem the fix and the TROUBLESHOOTING section that explains it.

  ✅ fine   ⚠️  worth a look, not broken   ❌ broken (exit code 1)

What it looks at: server/.env and deploy.toml, Tailscale's address against TS_BIND_IP, every container's
state and healthcheck, the three ports answering on TS_BIND_IP, when each Pi last sent data and with
which version, free disk space, the newest backup. With PI=<host> (from a laptop or phone in the
tailnet, where Tailscale SSH to the Pi is allowed) it also asks the Pi itself (`mtf-node status`).

`--report [PATH]` writes the same checks as JSON for the app (Υγεία → Σύστημα, D-027), default
${DATA_DIR}/status/doctor.json; the systemd timer that `make init` installs runs it every 5 minutes.
The Pi lines are left out there: the api shows each Pi's own, fresher report.

gather() collects facts (each may be missing); evaluate() turns them into checks and is pure (tested).
Env: MTF_ENV_FILE, MTF_DEPLOY_FILE, and the compose overrides of server/scripts/lib.sh.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import deploy  # noqa: E402

TS = "docs/TROUBLESHOOTING.md"
SERVICES = ("db", "api", "worker", "web", "ntfy")
DAY = 86400


@dataclass
class Check:
    level: str  # ok | warn | fail
    name: str
    detail: str
    fix: str = ""


def ago(seconds: float) -> str:
    if seconds < 120:
        return f"{int(seconds)} s ago"
    if seconds < 7200:
        return f"{int(seconds // 60)} min ago"
    if seconds < 2 * DAY:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // DAY)} days ago"


# ---------------------------------------------------------------------------- evaluate (pure)

def evaluate(f: dict) -> list[Check]:
    out: list[Check] = []
    env = f.get("env")
    if env is None:
        return [Check("fail", "server/.env", "missing", f"make init  ({TS} §4)")]
    mode = f.get("env_mode")
    if mode is not None and mode & 0o077:
        out.append(Check("warn", "server/.env", f"mode {oct(mode)[2:]}: others can read the passwords",
                         "chmod 600 server/.env"))
    else:
        out.append(Check("ok", "server/.env", "present"))

    dep = f.get("deploy")
    if dep == "absent":
        out.append(Check("ok", "deploy.toml", "not used (server/.env edited by hand)"))
    elif isinstance(dep, str):
        out.append(Check("fail", "deploy.toml", dep.splitlines()[0], "fix deploy.toml, then make init"))
    elif dep is not None:
        drift = deploy.env_changes("".join(f"{k}={v}\n" for k, v in env.items()), dep.env())
        if drift:
            out.append(Check("warn", "deploy.toml", "differs from server/.env: "
                             + ", ".join(k for k, _, _ in drift), "make init  (then make up)"))
        else:
            out.append(Check("ok", "deploy.toml", "matches server/.env"))

    bind = env.get("TS_BIND_IP", "")
    ts_ip = f.get("tailscale_ip")
    if ts_ip is None:
        out.append(Check("fail", "Tailscale", "no IPv4: not running or not logged in",
                         f"sudo tailscale up  ({TS} §4)"))
    elif ts_ip != bind:
        out.append(Check("fail", "Tailscale", f"address is {ts_ip} but TS_BIND_IP is {bind!r}",
                         "make init && make up  (the ports listen on the old address)"))
    else:
        out.append(Check("ok", "Tailscale", f"{ts_ip} = TS_BIND_IP"))

    cont = f.get("containers")
    if cont is None:
        out.append(Check("fail", "containers", "docker compose did not answer", "is Docker running? make ps"))
    else:
        wanted = list(SERVICES) + (["grafana"] if "grafana" in env.get("COMPOSE_PROFILES", "") else [])
        for svc in wanted:
            c = cont.get(svc)
            if c is None:
                out.append(Check("fail", svc, "not created", "make up"))
            elif c["state"] != "running":
                out.append(Check("fail", svc, c["state"], f"make logs S={svc}, then make up"))
            elif c["health"] == "starting":
                out.append(Check("warn", svc, "starting (its healthcheck has not passed yet)",
                                 f"wait a minute; if it stays: make logs S={svc}"))
            elif c["health"] not in ("", "healthy"):
                out.append(Check("fail", svc, f"running but {c['health']}", f"make logs S={svc}"))
            else:
                out.append(Check("ok", svc, "running" + (", healthy" if c["health"] else "")))

    for name, ok in (f.get("endpoints") or {}).items():
        out.append(Check("ok", name, "answers") if ok else
                   Check("fail", name, "does not answer on TS_BIND_IP", f"make ps; make logs S=web  ({TS} §4)"))

    devices = f.get("devices")
    version = f.get("version", "")
    if devices is not None:
        if not devices:
            out.append(Check("warn", "Pi", "no device on the server yet", "make card BOOT=…/bootfs"))
        for d in devices:
            label = f"Pi {d['name']}"
            if d["last_seen_s"] is None:
                out.append(Check("warn", label, "has never sent data",
                                 f"first boot done? Read mikethefreak-firstboot.log on the card  ({TS} §1)"))
                continue
            age = d["last_seen_s"]
            sw = d.get("sw") or "?"
            msg = f"last data {ago(age)}, version {sw}"
            if age > 7 * DAY:
                out.append(Check("warn", label, msg, f"normal if the car was not driven; else {TS} §3"))
            elif version and sw != "?" and sw.split("+")[0] != version:
                out.append(Check("warn", label, msg + f" (server {version})", "make deploy-node HOST=" + d["name"]))
            else:
                out.append(Check("ok", label, msg))

    pi = f.get("pi_status")
    if pi is not None:
        if isinstance(pi, str):
            out.append(Check("warn", "Pi (ssh)", pi, f"car off or no network?  ({TS} §2–3)"))
        elif pi.get("problems"):
            out.append(Check("warn", "Pi (ssh)", "; ".join(pi["problems"]), f"{TS} §2–3"))
        else:
            out.append(Check("ok", "Pi (ssh)", "mtf-node status: OK"))

    free = f.get("disk_free")
    if free is not None:
        gb = free / 1e9
        if gb < 2:
            out.append(Check("fail", "disk", f"{gb:.1f} GB free in DATA_DIR", f"{TS} §4, docs/CUSTOMIZE.md §7"))
        elif gb < 10:
            out.append(Check("warn", "disk", f"{gb:.1f} GB free in DATA_DIR", "docs/CUSTOMIZE.md §7"))
        else:
            out.append(Check("ok", "disk", f"{gb:.0f} GB free in DATA_DIR"))

    if "backup_age_s" in f:
        age = f["backup_age_s"]
        if age is None:
            out.append(Check("warn", "backup", "none yet", "make backup"))
        elif age > 8 * DAY:
            out.append(Check("warn", "backup", f"newest is {ago(age)}", "make backup"))
        else:
            out.append(Check("ok", "backup", f"newest is {ago(age)}"))
    return out


# ---------------------------------------------------------------------------- gather (side effects)

def run(cmd: list[str], timeout: float = 30) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def compose(*args: str, timeout: float = 60):
    return run(["bash", "-c", '. server/scripts/lib.sh && compose "$@"', "compose", *args], timeout)


def http_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def parse_ps(stdout: str) -> dict:
    """`compose ps --format json`: one object per line (Compose v2.21+) or one array."""
    s = stdout.strip()
    rows = json.loads(s) if s.startswith("[") else [json.loads(ln) for ln in s.splitlines() if ln.strip()]
    return {r["Service"]: {"state": r.get("State", ""), "health": r.get("Health", "")} for r in rows}


def gather(pi_host: str | None) -> dict:
    f: dict = {"version": (ROOT / "VERSION").read_text().strip()}
    env_file = Path(os.environ.get("MTF_ENV_FILE") or ROOT / "server/.env")
    if not env_file.is_file():
        f["env"] = None
        return f
    f["env"] = env = deploy.env_values(env_file.read_text())
    f["env_mode"] = env_file.stat().st_mode & 0o777
    try:
        f["deploy"] = deploy.load() if deploy.deploy_path().is_file() else "absent"
    except deploy.Invalid as e:
        f["deploy"] = str(e)

    p = run(["tailscale", "ip", "-4"], timeout=10)
    f["tailscale_ip"] = p.stdout.split()[0] if p and p.returncode == 0 and p.stdout.split() else None

    p = compose("ps", "-a", "--format", "json")
    try:
        f["containers"] = parse_ps(p.stdout) if p and p.returncode == 0 else None
    except (ValueError, KeyError):
        f["containers"] = None

    bind = env.get("TS_BIND_IP", "")
    if bind:
        f["endpoints"] = {
            f"app :{env.get('UI_PORT', '8080')}": http_ok(f"http://{bind}:{env.get('UI_PORT', '8080')}/healthz"),
            f"ingest :{env.get('INGEST_PORT', '8081')}": http_ok(f"http://{bind}:{env.get('INGEST_PORT', '8081')}/healthz"),
            f"ntfy :{env.get('NTFY_PORT', '8082')}": http_ok(f"http://{bind}:{env.get('NTFY_PORT', '8082')}/v1/health"),
        }

    if f["containers"] and f["containers"].get("db", {}).get("state") == "running":
        p = compose("exec", "-T", "db", "psql", "-U", "mtf", "-d", "mtf", "-qtAX", "-F", "\t", "-c",
                    "SELECT name, extract(epoch FROM now() - last_seen_at), coalesce(sw, '') FROM devices ORDER BY name")
        if p and p.returncode == 0:
            f["devices"] = [{"name": n, "last_seen_s": float(a) if a else None, "sw": sw}
                            for n, a, sw in (ln.split("\t") for ln in p.stdout.splitlines() if ln.strip())]

    data_dir = Path(env.get("DATA_DIR", ""))
    if data_dir.is_dir():
        f["disk_free"] = shutil.disk_usage(data_dir).free
        dumps = sorted((data_dir / "backups").glob("mtf-*.dump"), key=lambda p: p.stat().st_mtime)
        f["backup_age_s"] = time.time() - dumps[-1].stat().st_mtime if dumps else None

    if pi_host:
        p = run(["tailscale", "ssh", f"mtf@{pi_host}", "mtf-node", "status", "--json"], timeout=25)
        if p is None:
            f["pi_status"] = f"{pi_host} did not answer over Tailscale SSH"
        else:
            try:
                f["pi_status"] = json.loads(p.stdout)
            except ValueError:
                f["pi_status"] = f"{pi_host}: {(p.stderr or p.stdout).strip()[:160] or 'no answer'}"
    return f


ICON = {"ok": "✅", "warn": "⚠️ ", "fail": "❌"}


def report(checks: list[Check], version: str, now_ms: int) -> dict:
    """The JSON the api serves read-only: host checks only (each Pi reports itself)."""
    return {"at": now_ms, "version": version,
            "checks": [{"level": c.level, "name": c.name, "detail": c.detail, "fix": c.fix}
                       for c in checks if not c.name.startswith("Pi")]}


def write_report(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.chmod(0o644)
    tmp.replace(path)  # atomic: the api never reads half a file


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="doctor.py")
    ap.add_argument("--pi", help="also ask this Pi over Tailscale SSH (mtf-node status)")
    ap.add_argument("--report", nargs="?", const="", metavar="PATH",
                    help="write the checks as JSON for the app (default ${DATA_DIR}/status/doctor.json)")
    args = ap.parse_args(argv)
    facts = gather(args.pi)
    checks = evaluate(facts)
    if args.report is not None:
        data_dir = (facts.get("env") or {}).get("DATA_DIR", "")
        path = Path(args.report or f"{data_dir}/status/doctor.json")
        if not args.report and not data_dir:
            print("no DATA_DIR in server/.env: run make init", file=sys.stderr)
            return 1
        try:
            write_report(path, report(checks, facts["version"], int(time.time() * 1000)))
        except OSError as e:
            print(f"cannot write {path}: {e} (make init creates it with the right owner)", file=sys.stderr)
            return 1
        print(f"wrote {path}")
        return 0
    print(f"mikethefreak doctor  (v{facts['version']})")
    width = max(len(c.name) for c in checks)
    for c in checks:
        print(f" {ICON[c.level]} {c.name:<{width}}  {c.detail}")
        if c.fix and c.level != "ok":
            print(f"    {'':<{width}}  → {c.fix}")
    bad = sum(c.level == "fail" for c in checks)
    warn = sum(c.level == "warn" for c in checks)
    print("all good" if not bad and not warn else f"{bad} problem(s), {warn} warning(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
