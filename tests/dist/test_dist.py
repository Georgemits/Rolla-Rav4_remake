"""make dist: archive of the committed tree, release notes, MANIFEST with sha256, secrets scan.

The scan is exercised on planted secrets (it must fail), and the real dist build runs into a temp dir.
"""
import hashlib
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "scripts" / "dist.sh"
VERSION = (ROOT / "VERSION").read_text().strip()
FAKE_KEY = "tskey-" + "auth-k123456CNTRL-abcdefghijklmnop"  # built at runtime: no key-shaped literal in source


def scan(d: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(DIST), "--scan", str(d)], capture_output=True, text=True)


def make_zip(d: Path, files: dict[str, str]) -> None:
    with zipfile.ZipFile(d / "src.zip", "w") as z:
        for name, text in files.items():
            z.writestr(name, text)


def test_scan_passes_clean_dir_with_examples(tmp_path):
    make_zip(tmp_path, {"p/node/mikethefreak.toml.example": 'authkey = "tskey-auth-..."\n',
                        "p/node/config.example.toml": "token = '...'\n", "p/README.md": "hi",
                        "p/deploy.example.toml": 'tailscale_authkey = ""\n'})
    (tmp_path / "RELEASE_NOTES.md").write_text("notes")
    r = scan(tmp_path)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("files,why", [
    ({"p/x.py": f"KEY = '{FAKE_KEY}'"}, "SECRET VALUE"),
    ({"p/server/.env": "POSTGRES_PASSWORD=x"}, "SECRET FILE"),
    ({"p/node/config.toml": "[server]"}, "SECRET FILE"),
    ({"p/mikethefreak.toml": "[tailscale]"}, "SECRET FILE"),
    ({"p/deploy.toml": "[car]"}, "SECRET FILE"),
    ({"p/id.txt": "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nabc\n"}, "SECRET VALUE"),  # split like FAKE_KEY
])
def test_scan_fails_on_secrets_inside_the_zip(tmp_path, files, why):
    make_zip(tmp_path, files)
    r = scan(tmp_path)
    assert r.returncode != 0 and why in r.stderr, (r.returncode, r.stderr)


def test_scan_finds_an_early_secret_in_a_big_zip(tmp_path):
    """Regression: `unzip -p | grep -q` under pipefail passed big zips (SIGPIPE read as "clean")."""
    import random
    rnd = random.Random(1)
    with zipfile.ZipFile(tmp_path / "src.zip", "w", zipfile.ZIP_STORED) as z:
        z.writestr("p/a.py", f"KEY = '{FAKE_KEY}'\n")
        for i in range(40):  # ~8 MB of later content, far beyond a pipe buffer
            z.writestr(f"p/blob{i}.bin", rnd.randbytes(200_000).hex()[:200_000])
    r = scan(tmp_path)
    assert r.returncode != 0 and "SECRET VALUE" in r.stderr, r.stderr


def test_scan_finds_an_early_secret_name_in_a_long_file_list(tmp_path):
    with zipfile.ZipFile(tmp_path / "src.zip", "w") as z:
        z.writestr("p/.env", "A=1")
        for i in range(6000):
            z.writestr(f"p/f/{i:05d}-some-long-file-name-to-fill-the-listing.txt", "x")
    r = scan(tmp_path)
    assert r.returncode != 0 and "SECRET FILE" in r.stderr, r.stderr


def test_scan_fails_on_loose_secret_files(tmp_path):
    (tmp_path / "notes.md").write_text(f"use {FAKE_KEY}")
    assert scan(tmp_path).returncode != 0
    (tmp_path / "notes.md").unlink()
    (tmp_path / ".env").write_text("A=1")
    assert scan(tmp_path).returncode != 0


def test_dist_builds_archive_notes_and_manifest(tmp_path):
    out = tmp_path / "dist"
    out.mkdir()
    (out / f"mikethefreak-pi-v{VERSION}.img.xz").write_bytes(b"\xfd7zXZ fake image")  # a built image is kept
    r = subprocess.run([str(DIST)], cwd=ROOT, env={**os.environ, "DIST_DIR": str(out)},
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    name = f"mikethefreak-telemetry-v{VERSION}"
    z = zipfile.ZipFile(out / f"{name}.zip")
    names = z.namelist()
    head = subprocess.run(["git", "ls-tree", "-r", "--name-only", "HEAD"], cwd=ROOT, capture_output=True,
                          text=True).stdout.splitlines()
    # exactly the commit
    assert {n.removeprefix(name + "/") for n in names if not n.endswith("/")} == set(head)
    assert all(n.startswith(name + "/") for n in names)
    assert not [n for n in names if "node_modules" in n or n.startswith((f"{name}/dist/", f"{name}/build/",
                                                                     f"{name}/server/web/build/"))
                or n.endswith("/.env")]
    notes = (out / "RELEASE_NOTES.md").read_text()
    assert notes.startswith(f"## [{VERSION}]") and "## [" not in notes[3:]
    manifest = dict(line.split("  ", 1)[::-1] for line in (out / "MANIFEST.txt").read_text().splitlines())
    files = sorted(p.name for p in out.iterdir() if p.name != "MANIFEST.txt")
    assert sorted(manifest) == files
    for f, digest in manifest.items():
        assert hashlib.sha256((out / f).read_bytes()).hexdigest() == digest, f
