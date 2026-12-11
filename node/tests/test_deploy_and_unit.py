"""S0: systemd unit properties and `make deploy-node` with fake ssh/rsync (commands recorded, files
copied locally), including that the shipped tree runs on its own (no symlinks, no sim code)."""
import configparser
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODE = ROOT / "node"


def unit():
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read(NODE / "systemd/mtf-node.service")
    return cp


def test_unit_starts_early_and_is_supervised():
    u = unit()
    assert "bluetooth.target" in u["Unit"]["After"]
    assert "network-online" not in (NODE / "systemd/mtf-node.service").read_text().replace(
        "NOT after network-online", "")
    s = u["Service"]
    assert s["Type"] == "notify" and s["Restart"] == "always" and int(s["WatchdogSec"]) > 0
    assert s["ExecStart"].split()[:2] == ["/opt/mtf-node/venv/bin/mtf-node", "run"]
    assert "/etc/mtf-node/config.toml" in s["ExecStart"]
    assert u["Install"]["WantedBy"] == "multi-user.target"


FAKE_SSH = """#!/bin/sh
# drop ssh options and the host, record the remote command
while [ "$1" = "-o" ]; do shift 2; done
shift
echo "$*" >> "$DEPLOY_LOG"
case "$*" in *"restart mtf-node"*) [ -n "$FAIL_RESTART" ] && exit 1;; esac
exit 0
"""

FAKE_RSYNC = """#!/bin/sh
# last arg is HOST:/path -> copy into $DEPLOY_ROOT/path with the real flags (except remote)
echo "rsync $*" >> "$DEPLOY_LOG"
eval dst=\\${$#}
path=${dst#*:}
case "$path" in */) mkdir -p "$DEPLOY_ROOT$path";; *) mkdir -p "$(dirname "$DEPLOY_ROOT$path")";; esac
n=$#; i=1; args=""
for a in "$@"; do [ $i -lt $n ] && args="$args '$a'"; i=$((i+1)); done
eval rsync $args "'$DEPLOY_ROOT$path'"
"""


def deploy(tmp_path, **env):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in (("ssh", FAKE_SSH), ("rsync", FAKE_RSYNC)):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    e = {**os.environ, "MTF_SSH": str(bin_ / "ssh"), "MTF_RSYNC": str(bin_ / "rsync"),
         "DEPLOY_LOG": str(tmp_path / "log"), "DEPLOY_ROOT": str(tmp_path / "pi"), **env}
    p = subprocess.run(["make", "--no-print-directory", "deploy-node", "HOST=mikethefreak-pi"], cwd=ROOT, env=e,
                       capture_output=True, text=True, timeout=120)
    return p, (tmp_path / "log").read_text().splitlines()


def test_deploy_order_and_shipped_tree(tmp_path):
    p, log = deploy(tmp_path)
    assert p.returncode == 0, p.stderr
    steps = [next(i for i, line in enumerate(log) if key in line) for key in
             ("mtf-maint rw", "rsync", "systemctl restart mtf-node", "mtf-node status", "mtf-maint ro")]
    assert steps == sorted(steps), log
    src = tmp_path / "pi/opt/mtf-node/src"
    assert (src / "mtf_node/VERSION").read_text() == (ROOT / "VERSION").read_text()
    shipped = list(src.rglob("*"))
    assert not [q for q in shipped if q.is_symlink()], "symlinks shipped"
    assert not [q for q in shipped if "tests" in q.parts or q.name == "emulator.py"]
    assert (src / "mtf_elm/protocol.py").read_bytes() == (ROOT / "sim/elm327/protocol.py").read_bytes()
    # Run the remote install command exactly as deploy-node sent it, rebased into tmp_path:
    # no sudo, /opt /usr/local /etc under tmp_path/pi, python3 = this interpreter, fake systemctl.
    cmd = next(line for line in log if "pip install" in line)
    pi = tmp_path / "pi"
    for d in ("usr/local/bin", "etc/systemd/system", "bin"):
        (pi / d).mkdir(parents=True, exist_ok=True)
    (pi / "bin/systemctl").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/systemctl.log\n')
    (pi / "bin/systemctl").chmod(0o755)
    local = (cmd.replace("sudo ", "").replace("/opt/", f"{pi}/opt/")
             .replace("/usr/local/bin/", f"{pi}/usr/local/bin/").replace("/etc/systemd/", f"{pi}/etc/systemd/")
             .replace("python3 -m venv", f"{sys.executable} -m venv"))
    r = subprocess.run(["sh", "-c", local], capture_output=True, text=True, timeout=300,
                       env={**os.environ, "PATH": f"{pi}/bin:{os.environ['PATH']}"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "systemctl.log").read_text().split("\n")[:3] == ["daemon-reload", "enable mtf-node",
                                                                         "restart mtf-node"]
    assert (pi / "etc/systemd/system/mtf-node.service").read_text() == (NODE / "systemd/mtf-node.service").read_text()
    venv = pi / "opt/mtf-node/venv"
    assert os.readlink(pi / "usr/local/bin/mtf-node") == f"{venv}/bin/mtf-node"
    r = subprocess.run([str(pi / "usr/local/bin/mtf-node"), "version"], capture_output=True, text=True,
                       cwd=tmp_path, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0 and r.stdout.strip() == (ROOT / "VERSION").read_text().strip(), r.stderr
    r = subprocess.run([str(venv / "bin/python"), "-I", "-c", "import mtf_elm.protocol, mtf_node; "
                        "print(mtf_elm.protocol.__file__)"], capture_output=True, text=True, cwd=tmp_path)
    assert str(venv) in r.stdout, r.stdout + r.stderr  # installed copy, not the repo


def test_failed_restart_still_leaves_maintenance_mode(tmp_path):
    p, log = deploy(tmp_path, FAIL_RESTART="1")
    assert p.returncode != 0
    assert "mtf-maint ro" in log[-1]


def test_deploy_without_host_is_refused():
    p = subprocess.run(["node/scripts/deploy-node.sh"], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "HOST": ""})
    assert p.returncode == 2 and "usage" in p.stderr
