"""The docs Mike customises from must match the repository: the required diagrams exist, and every
repo path, `make` target, relative link and anchor they mention is real. Catches drift when code moves."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ["README.md", "docs/ARCHITECTURE.md", "docs/CUSTOMIZE.md", "docs/QUICKSTART.md", "docs/TESTING.md",
        "docs/INSTALL_PI.md", "docs/INSTALL_CAR.md", "docs/TROUBLESHOOTING.md"]
TOP = ("node/", "server/", "sim/", "docs/", "tests/", "scripts/", "reference/")
MIGRATIONS = "server/db/migrations/"
GENERATED = {"server/.env", "server/mikethefreak-ca.crt"}  # written by make init / make https-ca


def text(doc):
    return (ROOT / doc).read_text()


def test_architecture_has_the_four_required_diagrams():
    t = text("docs/ARCHITECTURE.md")
    for kind in ("flowchart", "stateDiagram", "sequenceDiagram", "erDiagram"):
        assert f"```mermaid\n{kind}" in t, kind


def test_customize_covers_the_required_topics():
    t = text("docs/CUSTOMIZE.md")
    for must in ("New PID", "New rule", "New card", "New notification channel", "MTF_HTTPS", "ESP32",
                 "Bluetooth Classic", "ELMduino", "does not join the tailnet"):
        assert must in t, must


@pytest.mark.parametrize("doc", DOCS)
def test_repo_paths_in_backticks_exist(doc):
    missing = []
    for m in re.finditer(r"`([^`\s]+)`", text(doc)):
        p = m.group(1).split("::")[0].rstrip(".,:;")
        if not p.startswith(TOP) or p in GENERATED or any(c in p for c in "<>*{}$"):
            continue
        if p.startswith(MIGRATIONS) and p.endswith(".sql"):
            continue  # a migration the doc asks you to add: checked by the test below
        if not (ROOT / p).exists():
            missing.append(p)
    assert missing == [], f"{doc}: {missing}"


def make_targets():
    return set(re.findall(r"^([A-Za-z][\w-]*):", (ROOT / "Makefile").read_text(), re.M))


@pytest.mark.parametrize("doc", DOCS)
def test_make_targets_exist(doc):
    used = set(re.findall(r"`make ([a-z][\w-]*)", text(doc)))
    assert used - make_targets() == set(), doc


def slug(heading: str) -> str:  # GitHub's heading anchors
    s = heading.strip().lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


def anchors(doc):
    t = text(doc)
    return {slug(h) for h in re.findall(r"^#+ (.+)$", t, re.M)} | set(re.findall(r'<a id="([^"]+)"', t))


@pytest.mark.parametrize("doc", DOCS)
def test_relative_links_and_anchors_resolve(doc):
    bad = []
    base = (ROOT / doc).parent
    for target in re.findall(r"\]\(([^)\s]+)\)", text(doc)):
        if re.match(r"[a-z]+:", target):
            continue
        path, _, anchor = target.partition("#")
        f = (base / path).resolve() if path else ROOT / doc
        if not f.exists():
            bad.append(target)
        elif anchor and f.suffix == ".md" and anchor not in anchors(str(f.relative_to(ROOT))):
            bad.append(target)
    assert bad == [], f"{doc}: {bad}"


def test_the_checks_themselves_catch_drift(tmp_path):
    """The helpers must be able to fail: a slug, a missing anchor and an unknown make target."""
    assert slug("5. HTTPS (optional)") == "5-https-optional"
    assert slug("5. HTTPS (προαιρετικό)") == "5-https-προαιρετικό"  # non-ASCII headings keep their letters
    assert "https" in anchors("docs/CUSTOMIZE.md")
    assert "nope" not in make_targets() and "update" in make_targets()


def test_migrations_the_doc_asks_for_are_accepted_by_the_api(tmp_path, monkeypatch):
    """The example migrations in CUSTOMIZE §1, added to a copy of the real directory, must pass the api's
    discover() (name rule, ordering, .plain variants) and run after every existing migration."""
    import shutil
    monkeypatch.syspath_prepend(str(ROOT / "server" / "api"))
    from mtf_api.migrate import discover
    src = ROOT / MIGRATIONS
    d = tmp_path / "m"
    shutil.copytree(src, d)
    t = text("docs/CUSTOMIZE.md")
    names = sorted({Path(n).name for n in re.findall(r"`((?:server/db/migrations/)?\d{3}\w*\.(?:\w+\.)?sql)`", t)}
                   - {p.name for p in src.iterdir()})
    assert len(names) >= 3, names  # 100 column + the 101 pair
    for n in names:  # with the `-- mtf: ...` headers the doc gives on the same line as the file name
        line = next(ln for ln in t.splitlines() if f"{n}`" in ln)
        head = "".join(h + "\n" for h in re.findall(r"`(-- mtf: [^`]+)`", line))
        (d / n).write_text(head + "SELECT 1;\n")
    before = {m.version for m in discover(src)}
    found = discover(d)
    new = [m for m in found if m.version not in before]
    assert {m.version for m in new} == {"100_fuel_kpa", "101_samples_1m_fuel"}
    assert found[-len(new):] == new, "new migrations run after every existing one"
    for ts in (True, False):  # with or without TimescaleDB: the column, then exactly one samples_1m rebuild
        assert [m.version for m in new if m.applies(ts)] == ["100_fuel_kpa", "101_samples_1m_fuel"]
    assert [m.transaction for m in new if m.applies(True)] == [True, False]
