"""S7 (image build, static half): node/image/build.sh assembles a pinned pi-gen tree with our stage,
and everything in it follows pi-gen's conventions. The full build runs in image.yml (DECISIONS D-018)."""
from __future__ import annotations

import filecmp
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("pigen") / "pi-gen"
    p = subprocess.run([str(ROOT / "node/image/build.sh"), "--prepare-only", str(work)], capture_output=True,
                       text=True, timeout=600)
    assert p.returncode == 0, p.stdout + p.stderr
    return work


def config_vars(path: Path) -> dict:
    out = {}
    for line in path.read_text().splitlines():
        if m := re.match(r'^([A-Z_]+)=(.*)$', line):
            out[m.group(1)] = m.group(2).strip('"')
    return out


def test_all_shell_scripts_parse():
    scripts = [*(ROOT / "node/setup").glob("*.sh"), ROOT / "node/setup/mtf-maint", ROOT / "node/image/build.sh",
               *(ROOT / "node/image/stage-mtf").rglob("*.sh"), ROOT / "node/scripts/deploy-node.sh"]
    for s in scripts:
        assert subprocess.run(["bash", "-n", str(s)]).returncode == 0, s
        assert s.stat().st_mode & 0o111, f"{s} is not executable"


def test_pinned_pi_gen_and_our_stage(tree):
    head = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    assert head.strip() == "ed270be6b116314973d34ba01715c8e7a700a24e"
    stage = tree / "stage-mtf"
    assert (stage / "prerun.sh").stat().st_mode & 0o111 and "copy_previous" in (stage / "prerun.sh").read_text()
    assert (stage / "EXPORT_IMAGE").is_file() and (tree / "stage2/SKIP_IMAGES").exists()
    run = stage / "00-mtf/00-run.sh"
    assert run.stat().st_mode & 0o111 and "setup-pi.sh --src /var/tmp/mtf-src --chroot" in run.read_text()
    # pi-gen's on_chroot mounts a fresh tmpfs over ${ROOTFS_DIR}/tmp: files staged there vanish in the chroot
    assert "${ROOTFS_DIR}/tmp/" not in run.read_text() and " /tmp/" not in run.read_text()
    # pi-gen's build.sh runs NN-run.sh from the sub-stage directory: the relative files/repo path works
    assert 'pushd "${SUB_STAGE_DIR}"' in (tree / "build.sh").read_text()


def test_config_uses_real_pi_gen_variables_and_no_secrets(tree):
    ours = config_vars(ROOT / "node/image/config")
    build_sh = (tree / "build.sh").read_text() + (tree / "build-docker.sh").read_text() + \
        "".join(p.read_text() for p in (tree / "stage0").rglob("*.sh")) + \
        "".join(p.read_text() for p in (tree / "stage1").rglob("*.sh")) + \
        "".join(p.read_text() for p in (tree / "stage2").rglob("*.sh"))
    for var in ours:
        assert var in build_sh, f"{var} is not a pi-gen setting"
    assert ours["RELEASE"] == "bookworm" and ours["DISABLE_FIRST_BOOT_USER_RENAME"] == "1"
    assert ours["STAGE_LIST"].split() == ["stage0", "stage1", "stage2", "stage-mtf"]
    assert "FIRST_USER_PASS" not in ours  # appended at build time only
    built = config_vars(tree / "config")
    assert re.fullmatch(r"[0-9a-f]{48}", built["FIRST_USER_PASS"])
    for stage in ours["STAGE_LIST"].split():
        assert (tree / stage).is_dir(), stage


def test_repo_payload_is_self_contained(tree):
    repo = tree / "stage-mtf/00-mtf/files/repo"
    assert (repo / "VERSION").read_text() == (ROOT / "VERSION").read_text()
    files = list(repo.rglob("*"))
    assert not [f for f in files if f.is_symlink()]
    assert not [f for f in files if "tests" in f.parts or f.name in ("conftest.py", "emulator.py")]
    assert filecmp.cmp(repo / "node/mtf_elm/protocol.py", ROOT / "sim/elm327/protocol.py", shallow=False)
    for needed in ("node/setup/setup-pi.sh", "node/setup/firstboot.py", "node/setup/mtf-maint",
                   "node/mikethefreak.toml.example", "node/systemd/mtf-node.service", "node/pyproject.toml"):
        assert (repo / needed).is_file(), needed
    text = "\n".join(f.read_text(errors="ignore") for f in files if f.is_file())
    assert not re.search(r"tskey-auth-[A-Za-z0-9]{6,}", text), "a real Tailscale key in the image payload"
