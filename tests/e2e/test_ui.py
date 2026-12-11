"""S6: the PWA in Chromium (Playwright) against the real compose stack, fed by the fake node.

Pages load, the gauge moves with values that are in the database, trips list and detail match the
api, demo mode works with no server, the offline banner appears when /api is unreachable, no console
errors. The app is opened as http://mtf.test:<port> (mapped to 127.0.0.1), i.e. a plain-HTTP origin
that is NOT a secure context, like the tailnet IP on the phone: the app must work without a service
worker there. Screenshots of the 4 screens (iPhone-sized viewport): see SHOTS.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
# Tests never modify tracked files: screenshots go to build/screenshots (CI artifact); `make screenshots`
# (MTF_SCREENSHOTS=update) refreshes the committed set in docs/screenshots.
SHOTS = ROOT / ("docs/screenshots" if os.environ.get("MTF_SCREENSHOTS") == "update" else "build/screenshots")
ACCENT = "rgb(176, 124, 255)"  # #b07cff
PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True,
         "has_touch": True, "locale": "el-GR", "timezone_id": "Europe/Athens"}


@pytest.fixture(scope="module")
def stack(live_stack):
    return live_stack


@pytest.fixture(scope="module")
def history(stack):
    """Two past trips (back-filled), turned into trips by the worker."""
    token = stack.create_device()
    p = subprocess.run([sys.executable, "-m", "sim.uplink.fake_node", "--endpoint", stack.ingest + "/ingest",
                        "--token", token, "--trips", "2", "--trip-minutes", "4", "--speedup", "0", "--seed", "11"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    end = time.time() + 90
    while time.time() < end:
        trips = httpx.get(stack.ui + "/api/trips").json()["trips"]
        # the back-fill ends now, so the newest trip stays open (gap rule) and the older one is closed
        if len(trips) == 2 and sum(t["sample_count"] for t in trips) > 400 and not trips[1]["open"]:
            return {"token": token, "trips": trips}
        time.sleep(1)
    pytest.fail(f"worker did not build 2 trips: {trips}")


@pytest.fixture(scope="module")
def live_feed(stack, history):
    """The fake node in real time (speedup 1): live samples through /ingest → SSE."""
    started_ms = int(time.time() * 1000)
    p = subprocess.Popen([sys.executable, "-m", "sim.uplink.fake_node", "--endpoint", stack.ingest + "/ingest",
                          "--token", history["token"], "--trips", "1", "--trip-minutes", "10", "--speedup", "1",
                          "--seed", "12"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    p.started_ms = started_ms  # only samples newer than this come from the live run
    yield p
    p.terminate()
    p.wait(timeout=10)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        # mtf.test → 127.0.0.1: a plain-HTTP, non-localhost origin (not a secure context)
        b = pw.chromium.launch(args=["--host-resolver-rules=MAP mtf.test 127.0.0.1"])
        yield b
        b.close()


class Console:
    def __init__(self, page: Page):
        self.errors: list[str] = []
        page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))


@pytest.fixture
def page(browser, stack):
    ctx = browser.new_context(**PHONE)
    pg = ctx.new_page()
    pg.console = Console(pg)
    pg.base = stack.ui.replace("127.0.0.1", "mtf.test")
    yield pg
    ctx.close()


def shoot_full(page: Page, name: str) -> None:
    """Whole page with the fixed bottom nav below the content (a full_page capture would draw it on top
    of the last card): the viewport is made as tall as the content for the shot, then restored."""
    size = page.viewport_size
    height = page.evaluate("document.documentElement.scrollHeight + document.querySelector('nav').offsetHeight")
    page.set_viewport_size({"width": size["width"], "height": height})
    page.screenshot(path=SHOTS / f"{name}.png")
    page.set_viewport_size(size)


def live_value_in_db(stack, feed, field: str, value: int) -> bool:
    """Did the live run (not the back-filled history) send this value (rounded like the UI)?"""
    return int(stack.psql(f"SELECT count(*) FROM samples WHERE round({field}) = {value} "
                          f"AND ts >= TIMESTAMPTZ 'epoch' + {feed.started_ms} * INTERVAL '1 ms'")) > 0


RED = ("#f85149", "rgb(248,81,73)", "rgb(248, 81, 73)")
SVG_RED_COUNT = """el => [...el.querySelectorAll('svg path')].filter(p =>
    [p.getAttribute('fill'), p.getAttribute('stroke')].some(c => c && %s.includes(c.toLowerCase()))).length""" % (
    list(RED),)
SVG_SHOWS_VALUE = """el => el.dataset.value !== '' &&
    [...el.querySelectorAll('svg text')].some(t => t.textContent.trim() === el.dataset.value)"""


def test_live_screen_gauge_moves_with_values_from_the_node(page, stack, live_feed):
    page.goto(page.base + "/")
    expect(page.locator("header")).to_contain_text("mikethefreak's Corolla")
    assert page.evaluate("window.isSecureContext") is False
    nav = page.locator("nav a")
    expect(nav).to_have_text(["Live", "Διαδρομές", "Υγεία", "Ρυθμίσεις"])
    pill = page.get_by_test_id("status-pill")
    expect(pill).to_contain_text("Live", timeout=20_000)
    gauge = page.get_by_test_id("gauge-rpm")
    seen = []
    end = time.time() + 45
    while time.time() < end and len(set(seen)) < 3:
        page.wait_for_function("([el, prev]) => el.dataset.value !== '' && el.dataset.value !== prev",
                               arg=[gauge.element_handle(), seen[-1] if seen else ""], timeout=15_000)
        # what ECharts actually drew: the detail text in the gauge's SVG shows the value
        page.wait_for_function(SVG_SHOWS_VALUE, arg=gauge.element_handle(), timeout=5_000)
        seen.append(gauge.get_attribute("data-value"))
    assert len(set(seen)) >= 3, seen  # the needle moved
    for v in seen:  # and every value shown is one the live run really sent (rounded like the gauge)
        assert live_value_in_db(stack, live_feed, "rpm", int(v)), (v, seen)
    # ranges: rpm 0–7000 with red from 6200, speed 0–180
    assert (gauge.get_attribute("data-max"), gauge.get_attribute("data-red-from")) == ("7000", "6200")
    speed = page.get_by_test_id("gauge-km/h")
    assert (speed.get_attribute("data-max"), speed.get_attribute("data-red-from")) == ("180", "")
    labels = gauge.locator("svg text").all_text_contents()
    assert "7" in labels and "0" in labels and "8" not in labels, labels
    # the live trip timer runs (the SSE status event must not freeze it at 0:00)
    dur = page.get_by_test_id("trip-duration")
    expect(dur).not_to_have_text("0:00", timeout=15_000)
    before = dur.inner_text()
    expect(dur).not_to_have_text(before, timeout=15_000)
    kph = page.get_by_test_id("gauge-km/h").get_attribute("data-value")
    assert kph != "" and 0 <= int(kph) <= 180
    # metric cards: numbers the live run sent, not placeholders
    coolant = page.get_by_test_id("value-coolant_c")
    expect(coolant).to_have_text(re.compile(r"^\d+$"))
    assert live_value_in_db(stack, live_feed, "coolant_c", int(coolant.inner_text()))
    # sparklines are drawn: the load card's canvas has non-transparent pixels
    spark = page.get_by_test_id("metric-load_pct").locator("canvas")
    page.wait_for_function("""c => c.width > 0 && c.getContext('2d').getImageData(0, 0, c.width, c.height)
        .data.some((v, i) => i % 4 === 3 && v > 0)""", arg=spark.element_handle(), timeout=10_000)
    expect(page.get_by_test_id("value-battery_v")).to_have_text(re.compile(r"^\d+\.\d$"))  # as in the UI mockup: 14.1 V
    expect(page.get_by_test_id("live-banner")).to_be_visible()
    # plain HTTP, not localhost: no service worker API at all, and the app above worked without it
    assert page.evaluate("'serviceWorker' in navigator") is False
    # the accent: active nav item in #b07cff
    assert nav.first.evaluate("e => getComputedStyle(e).color") == ACCENT
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=SHOTS / "live.png")
    assert page.console.errors == []


def test_trips_list_and_detail_match_the_api(page, stack, history):
    trips = httpx.get(stack.ui + "/api/trips").json()["trips"]
    page.goto(page.base + "/trips")
    rows = page.get_by_test_id("trip-row")
    expect(rows).to_have_count(len(trips))
    closed = [t for t in trips if not t["open"]][0]
    row = page.locator(f'a[href="/trips/{closed["id"]}"]')
    expect(row).to_contain_text(f'{closed["km"]:.1f} km')
    expect(page.locator('nav a[aria-current="page"]')).to_have_text("Διαδρομές")
    page.screenshot(path=SHOTS / "trips.png")
    row.click()
    expect(page.get_by_test_id("trip-title")).to_have_text(f'Διαδρομή #{closed["id"]}')
    samples = httpx.get(f'{stack.ui}/api/trips/{closed["id"]}/samples?fields=kph,rpm&resolution=raw').json()
    chart = page.get_by_test_id("trip-chart")
    expect(chart).to_have_attribute("data-points", str(len(samples["ts"])))
    expect(chart.locator("canvas")).to_have_count(1)
    expect(page.get_by_test_id("evaluation")).to_be_visible()
    shoot_full(page, "trip")
    assert page.console.errors == []


def test_health_screen_matches_the_api(page, stack, history):
    def evaluated():
        h = httpx.get(stack.ui + "/api/vehicle/health").json()
        return h if h["trip"] else None
    end = time.time() + 90
    while not (h := evaluated()) and time.time() < end:
        time.sleep(1)
    assert h, "the worker never evaluated a trip"
    # the fake node's short trips never reach warm idle: send some through the ingest port (3 days ago)
    t0 = int(time.time() * 1000) - 3 * 86_400_000
    batch = {"device": "mikethefreak-pi", "sw": "test", "boot_id": "ui-ltft", "time_synced": True,
             "samples": [{"ts": t0 + i * 1000, "rpm": 760, "kph": 0, "coolant_c": 90, "ltft_pct": 3.25}
                         for i in range(10)]}
    r = httpx.post(stack.ingest + "/ingest", json=batch, headers={"Authorization": f"Bearer {history['token']}"})
    assert r.status_code == 200, r.text
    h = httpx.get(stack.ui + "/api/vehicle/health").json()
    assert h["ltft_weekly"], h
    page.goto(page.base + "/health")
    expect(page.locator('nav a[aria-current="page"]')).to_have_text("Υγεία")
    checks = page.get_by_test_id("health-checks")
    expect(checks).to_contain_text(f'Διαδρομή #{h["trip"]["id"]}')
    shown = [r for r in h["rules"] if r["rule"] != "dtc_present"]
    expect(checks.locator(".check")).to_have_count(len(shown))
    expect(checks).to_contain_text("Θερμοκρασία ψυκτικού")
    dtc = page.get_by_test_id("dtc")
    expect(dtc).to_contain_text("Κανένας ενεργός κωδικός")
    expect(dtc).to_contain_text("Τελευταίος έλεγχος")
    bars = page.get_by_test_id("ltft").locator(".bars > div")
    expect(bars).to_have_count(8)
    values = [v for v in bars.evaluate_all("els => els.map(e => e.dataset.value)") if v != ""]
    assert [float(v) for v in values] == [w["ltft_pct"] for w in h["ltft_weekly"]]
    # a fault code read by the node (through the ingest port) shows up as an active code; then it clears
    def read_dtcs(codes):
        r = httpx.post(stack.ingest + "/ingest", headers={"Authorization": f"Bearer {history['token']}"},
                       json={**batch, "samples": [], "dtc": codes})
        assert r.status_code == 200, r.text
    read_dtcs(["P0171"])
    page.reload()
    expect(dtc.locator(".check")).to_have_count(1)
    expect(dtc).to_contain_text("P0171")
    expect(dtc).to_contain_text("Ενεργός από")
    shoot_full(page, "health")
    read_dtcs([])
    page.reload()
    expect(dtc).to_contain_text("Κανένας ενεργός κωδικός")
    assert page.console.errors == []


def test_settings_validation(page, stack, history):
    """Invalid thresholds: inline error from the form, and a 422 from the server shown inline too."""
    puts = []
    page.on("request", lambda r: puts.append(r) if r.method == "PUT" and "/api/rules" in r.url else None)
    page.goto(page.base + "/settings")
    coolant, vmin, vmax = page.locator("#rCoolant"), page.locator("#rVmin"), page.locator("#rVmax")
    expect(coolant).to_have_value("105")
    err = page.locator("#rulesErr")
    save = page.get_by_role("button", name="Αποθήκευση ορίων")
    # 1) out of range: caught by the form, nothing sent
    coolant.fill("140")
    save.click()
    expect(err).to_have_text("Ψυκτικό, warning: πρέπει να είναι 90–125 °C.")
    expect(coolant).to_have_class(re.compile(r"\bbad\b"))
    coolant.fill("abc")
    save.click()
    expect(err).to_have_text("Ψυκτικό, warning: δώσε αριθμό.")
    vmin.fill("14,4")
    vmax.fill("14,2")
    coolant.fill("105")
    save.click()
    expect(err).to_contain_text("Το min τάσης πρέπει να είναι μικρότερο από το max.")
    assert puts == []
    # typing clears the error
    vmin.fill("13.5")
    expect(err).to_have_text("")
    expect(vmin).not_to_have_class(re.compile(r"\bbad\b"))
    # 2) the server is the authority. Another client set coolant 95/100 °C meanwhile (critical is not on this
    #    form); the page still knows 112, so its warning 105 passes the form and the api answers 422.
    assert httpx.put(stack.ui + "/api/rules", json={"coolant_max": {"warn_c": 95, "crit_c": 100}}).status_code == 200
    with page.expect_response(lambda r: r.request.method == "PUT" and "/api/rules" in r.url) as resp:
        save.click()
    assert resp.value.status == 422
    expect(err).to_have_text("Το warning ψυκτικού πρέπει να είναι μικρότερο από το critical.")
    expect(coolant).to_have_class(re.compile(r"\bbad\b"))
    assert httpx.get(stack.ui + "/api/rules").json()["rules"]["coolant_max"] == {"warn_c": 95, "crit_c": 100}
    # 3) a valid change is saved (decimal comma accepted) and confirmed
    assert httpx.put(stack.ui + "/api/rules", json={"coolant_max": {"crit_c": 112}}).status_code == 200
    coolant.fill("100")
    vmin.fill("13,4")
    vmax.fill("14.7")
    with page.expect_response(lambda r: r.request.method == "PUT" and "/api/rules" in r.url) as resp:
        save.click()
    assert resp.value.status == 200
    expect(page.locator(".toast")).to_have_text("Τα όρια αποθηκεύτηκαν")
    expect(err).to_have_text("")
    stored = httpx.get(stack.ui + "/api/rules").json()["rules"]
    assert stored["coolant_max"]["warn_c"] == 100 and stored["charging"]["min_v"] == 13.4
    page.wait_for_function("getComputedStyle(document.querySelector('.toast')).opacity === '0'")
    shoot_full(page, "settings")
    # fuel log: inline errors, then an entry that shows up in the list and in the api
    litres, km = page.locator("#fLit"), page.locator("#fKm")
    add = page.get_by_role("button", name="Καταχώρηση")
    litres.fill("75")
    km.fill("214830")
    add.click()
    expect(page.locator("#fuelErr")).to_have_text("Τα λίτρα πρέπει να είναι 0–60 (ρεζερβουάρ ~50 l).")
    litres.fill("38,5")
    km.fill("214")
    add.click()
    expect(page.locator("#fuelErr")).to_have_text("Βάλε την ένδειξη του οδόμετρου σε km.")
    km.fill("214830")
    add.click()
    expect(page.locator(".toast")).to_have_text("Το γέμισμα καταχωρήθηκε")
    expect(page.get_by_test_id("fuel-entries")).to_contain_text("38.5 l")
    entries = httpx.get(stack.ui + "/api/fuel").json()["entries"]
    assert [(e["litres"], e["odometer_km"]) for e in entries] == [(38.5, 214830)]
    # the api's own check: an odometer going backwards is a 422 (form and api agree)
    r = httpx.post(stack.ui + "/api/fuel", json={"litres": 20, "odometer_km": 214000})
    assert r.status_code == 422 and r.json()["detail"][0]["field"] == "odometer_km"
    # back to the defaults for the other tests
    assert httpx.put(stack.ui + "/api/rules", json={"coolant_max": {"warn_c": 105},
                                                    "charging": {"min_v": 13.5, "max_v": 14.7}}).status_code == 200
    expect(page.get_by_test_id("devices")).to_contain_text("mikethefreak-pi")
    assert [e for e in page.console.errors if "422" not in e] == []


def block_server(page: Page) -> None:
    page.route(re.compile(r".*/(api/.*|healthz)$"), lambda r: r.abort("connectionrefused"))


def test_offline_banner_when_the_server_is_unreachable(page):
    block_server(page)
    page.goto(page.base + "/")
    banner = page.get_by_test_id("offline-banner")
    expect(banner).to_have_text("Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;", timeout=15_000)
    expect(page.get_by_test_id("status-pill")).to_contain_text("Αναμονή")
    page.goto(page.base + "/trips")
    expect(page.get_by_role("alert").first).to_contain_text("Είναι ανοιχτό το Tailscale;")
    # only the refused requests themselves may be logged, no script errors
    assert [e for e in page.console.errors if "ERR_CONNECTION_REFUSED" not in e] == []


def test_system_section_shows_the_server_and_the_pi_read_only(page, stack, history):
    """Υγεία → Σύστημα (D-027): what make doctor wrote on the host, the Pi's own report, recent problems.
    Read-only: no button, no form, and the api route refuses anything but GET."""
    now = int(time.time() * 1000)
    (stack.data_dir / "status" / "doctor.json").write_text(json.dumps({"at": now - 120_000, "version": "e2e", "checks": [
        {"level": "ok", "name": "Tailscale", "detail": "127.0.0.1 = TS_BIND_IP", "fix": ""},
        {"level": "fail", "name": "worker", "detail": "exited", "fix": "make logs S=worker, then make up"}]}))
    hdr = {"Authorization": f"Bearer {history['token']}"}
    st = {"device": "mikethefreak-pi", "sw": "e2e", "at": now, "problems": ["OBD link is no-ecu"],
          "obd": {"link": "no-ecu", "adapter": "ELM327 v1.5"}, "buffer": {"depth": 12, "dropped": 0}, "clock_synced": True}
    assert httpx.post(stack.ingest + "/ingest/status", json=st, headers=hdr).status_code == 200
    assert httpx.post(stack.ingest + "/ingest", json={"device": "x", "samples": []},
                      headers={"Authorization": "Bearer old-card"}).status_code == 401
    page.goto(page.base + "/health")
    server = page.get_by_test_id("system-server")
    expect(server).to_contain_text("Τελευταίος πριν 2 λεπτά")
    expect(server).to_contain_text("exited → στον server: make logs S=worker, then make up")
    expect(server.locator(".sd[style*='--crit']")).to_have_count(1)
    pi = page.get_by_test_id("system-pi")
    expect(pi).to_contain_text("Pi · mikethefreak-pi")
    expect(pi).to_contain_text("Ο αντάπτορας απαντά, η ECU όχι")
    expect(pi).to_contain_text("12 δείγματα περιμένουν αποστολή")
    expect(pi).to_contain_text("OBD link is no-ecu")
    ev = page.get_by_test_id("system-events")
    ev.locator("summary").click()
    expect(ev).to_contain_text("unknown device token")
    section = page.locator("section[aria-label='Υγεία']")
    expect(section.locator("button, input, form, select")).to_have_count(0)
    shoot_full(page, "system")
    assert page.console.errors == []


def test_demo_mode_works_without_any_server(page):
    block_server(page)
    page.goto(page.base + "/?demo=1")
    expect(page.get_by_test_id("demo-flag")).to_be_visible()
    expect(page.get_by_test_id("offline-banner")).to_have_count(0)
    gauge = page.get_by_test_id("gauge-rpm")
    first = gauge.get_attribute("data-value")
    page.wait_for_function("([el, v]) => el.dataset.value !== v", arg=[gauge.element_handle(), first])
    expect(page.get_by_test_id("status-pill")).to_contain_text("Live")
    # demo stays on while navigating (sessionStorage); trips come from the demo data
    page.locator("nav a", has_text="Διαδρομές").click()
    expect(page.get_by_test_id("trip-row").first).to_be_visible()
    page.get_by_test_id("trip-row").first.click()
    expect(page.get_by_test_id("trip-chart").locator("canvas")).to_have_count(1)
    page.locator("nav a", has_text="Υγεία").click()
    expect(page.get_by_test_id("health-checks").locator(".check")).to_have_count(6)
    expect(page.get_by_test_id("ltft").locator(".bars > div[data-value='-1.9']")).to_have_count(1)
    expect(page.get_by_test_id("system-server")).to_contain_text("running, healthy")
    expect(page.get_by_test_id("system-pi")).to_contain_text("Συνδεδεμένος")
    page.locator("nav a", has_text="Ρυθμίσεις").click()
    expect(page.locator("#rCoolant")).to_have_value("105")
    page.locator("#rCoolant").fill("200")
    page.get_by_role("button", name="Αποθήκευση ορίων").click()
    expect(page.locator("#rulesErr")).to_contain_text("90–125")
    expect(page.locator("#fuelForm")).to_contain_text("Συντελεστής 1.06 (VE 0.85), από 2 διαστήματα.")
    page.locator("#fLit").fill("41")
    page.locator("#fKm").fill("215900")
    page.get_by_role("button", name="Καταχώρηση").click()
    expect(page.get_by_test_id("fuel-entries")).to_contain_text("41.0 l · 215900 km")
    assert page.console.errors == []


def test_secure_context_registers_the_service_worker_but_never_caches_api(browser, stack, history):
    """On 127.0.0.1 (a secure context, like the optional HTTPS mode) the service worker is used."""
    ctx = browser.new_context(**PHONE)
    page = ctx.new_page()
    errors = Console(page).errors
    page.goto(stack.ui + "/")
    assert page.evaluate("window.isSecureContext") is True
    reg = page.evaluate("navigator.serviceWorker.ready.then(r => r.active && r.active.scriptURL)")
    assert reg.endswith("/sw.js")
    sw = httpx.get(stack.ui + "/sw.js")
    assert sw.headers["cache-control"] == "no-cache"
    precache = re.findall(r"url:`([^`]+)`", sw.text)
    assert "index.html" in json.dumps(precache) and not [u for u in precache if "api" in u]
    assert re.search(r"denylist:\[[^\]]*\\/api", sw.text), "navigateFallbackDenylist /api missing"
    # with the SW controlling the page, /api answers come from the server and are never cached
    page.reload()
    page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=20_000)
    for _ in range(2):
        ct = page.evaluate("fetch('/api/trips').then(r => r.headers.get('content-type'))")
        assert ct.startswith("application/json")
    page.goto(stack.ui + "/api/trips")  # a navigation: must not get the index.html fallback
    assert page.evaluate("document.contentType") == "application/json"
    cached = page.evaluate("""caches.keys().then(ks => Promise.all(ks.map(k => caches.open(k)
        .then(c => c.keys()).then(rs => rs.map(r => r.url))))).then(a => a.flat())""")
    assert cached and not [u for u in cached if "/api" in u or "/healthz" in u], cached
    ctx.close()
    assert errors == []


def test_rpm_above_6200_turns_the_gauge_red(page, stack, history, live_feed):
    page.goto(page.base + "/")
    gauge = page.get_by_test_id("gauge-rpm")
    expect(page.get_by_test_id("status-pill")).to_contain_text("Live", timeout=20_000)
    page.wait_for_function(SVG_SHOWS_VALUE, arg=gauge.element_handle(), timeout=10_000)
    calm = gauge.evaluate(SVG_RED_COUNT)
    assert calm >= 1  # the red zone of the axis, 6.2–7
    # one real sample at 6600 rpm through /ingest, stamped 30 s ahead (ingest allows up to a day) so the
    # live run's samples cannot overtake it while we look (older frames are ignored by the UI)
    now = int(time.time() * 1000) + 30_000
    r = httpx.post(stack.ingest + "/ingest", headers={"Authorization": f"Bearer {history['token']}"},
                   json={"device": "mikethefreak-pi", "samples": [{"ts": now, "rpm": 6600, "kph": 120}]})
    assert r.status_code == 200
    page.wait_for_function("el => el.dataset.value === '6600'", arg=gauge.element_handle(), timeout=10_000)
    page.wait_for_function(f"el => ({SVG_RED_COUNT})(el) > {calm}", arg=gauge.element_handle(), timeout=5_000)
    assert page.console.errors == []


BLUE = "rgb(88, 166, 255)"  # #58a6ff, the "Μπλε" accent of src/lib/theme.ts
SVG_HAS_COLOUR = """([el, cols]) => [...el.querySelectorAll('svg path')].some(p =>
    [p.getAttribute('fill'), p.getAttribute('stroke')].some(c => c && cols.includes(c.toLowerCase())))"""
CANVAS_HAS_RGB = """([c, rgb]) => { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 200 && Math.abs(d[i] - rgb[0]) < 8 &&
        Math.abs(d[i + 1] - rgb[1]) < 8 && Math.abs(d[i + 2] - rgb[2]) < 8) return true; return false; }"""


def test_accent_is_chosen_once_on_the_server_and_every_device_shows_it(page, browser, stack, history, live_feed):
    """Ρυθμίσεις → Εμφάνιση (D-024): the phone picks a colour, it is stored by the api, and a second
    device with nothing cached shows it in CSS, in the ECharts gauge and in the canvas sparklines;
    after a reload app.html paints the cached colour before the app talks to the server."""
    puts = []
    page.on("request", lambda r: puts.append(r) if r.method == "PUT" and "/api/ui" in r.url else None)
    try:
        page.goto(page.base + "/settings")
        nav = page.locator('nav a[aria-current="page"]')
        expect(nav).to_have_text("Ρυθμίσεις")
        purple, blue = page.get_by_test_id("accent-purple"), page.get_by_test_id("accent-blue")
        expect(purple).to_have_attribute("aria-checked", "true")
        assert nav.evaluate("e => getComputedStyle(e).color") == ACCENT
        with page.expect_response(lambda r: r.request.method == "PUT" and "/api/ui" in r.url) as resp:
            blue.click()
        assert resp.value.status == 200
        expect(blue).to_have_attribute("aria-checked", "true")
        expect(purple).to_have_attribute("aria-checked", "false")
        expect(page.locator(".toast")).to_have_text("Χρώμα: Μπλε")
        assert nav.evaluate("e => getComputedStyle(e).color") == BLUE
        assert httpx.get(stack.ui + "/api/ui").json() == {"accent": "blue"}

        # the "laptop": a separate browser context, empty localStorage
        laptop = browser.new_context(**PHONE)
        try:
            other = laptop.new_page()
            other.console = Console(other)
            other.goto(page.base + "/")
            expect(other.get_by_test_id("status-pill")).to_contain_text("Live", timeout=20_000)
            live_nav = other.locator('nav a[aria-current="page"]')
            other.wait_for_function("e => getComputedStyle(e).color === '%s'" % BLUE, arg=live_nav.element_handle(),
                                    timeout=10_000)
            gauge = other.get_by_test_id("gauge-rpm")
            other.wait_for_function(SVG_HAS_COLOUR, arg=[gauge.element_handle(), ["#58a6ff"]], timeout=15_000)
            assert not gauge.evaluate("el => (" + SVG_HAS_COLOUR + ")([el, ['#b07cff']])")
            spark = other.get_by_test_id("metric-load_pct").locator("canvas")
            other.wait_for_function(CANVAS_HAS_RGB, arg=[spark.element_handle(), [88, 166, 255]], timeout=15_000)
            assert not spark.evaluate("c => (" + CANVAS_HAS_RGB + ")([c, [176, 124, 255]])")
            assert other.evaluate("localStorage.getItem('mtf.accent')") == "blue"
            # reload: the cached colour is on <html> before the app's own code runs
            other.reload(wait_until="domcontentloaded")
            assert other.evaluate("document.documentElement.style.getPropertyValue('--accent')") == "#58a6ff"
            assert other.console.errors == []
        finally:
            laptop.close()

        # demo mode never writes to the server
        n = len(puts)
        page.goto(page.base + "/settings?demo=1")
        page.get_by_test_id("accent-pink").click()
        expect(page.get_by_test_id("accent-pink")).to_have_attribute("aria-checked", "true")
        assert len(puts) == n
        assert httpx.get(stack.ui + "/api/ui").json() == {"accent": "blue"}
        assert page.console.errors == []
    finally:  # the other tests expect the default purple
        assert httpx.put(stack.ui + "/api/ui", json={"accent": "purple"}).status_code == 200


def test_ios_home_screen_metadata(page, stack):
    page.goto(page.base + "/")
    assert page.locator('meta[name="apple-mobile-web-app-capable"]').get_attribute("content") == "yes"
    icon = page.locator('link[rel="apple-touch-icon"]').get_attribute("href")
    manifest = page.locator('link[rel="manifest"]').get_attribute("href")
    r = httpx.get(stack.ui + icon)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    m = httpx.get(stack.ui + manifest)
    assert m.status_code == 200
    data = m.json()
    assert data["name"] == "mikethefreak's Corolla" and data["display"] == "standalone"
    assert data["theme_color"].lower() == "#0e0b14"
    sizes = {i["sizes"] for i in data["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for i in data["icons"]:
        assert httpx.get(stack.ui + i["src"]).status_code == 200, i


def test_live_reconnects_after_an_outage_and_on_visibilitychange(page, live_feed):
    attempts = []

    def refuse(route):
        attempts.append(time.time())
        route.abort("connectionrefused")
    page.route(re.compile(r".*/(api/live|healthz)$"), refuse)
    page.goto(page.base + "/")
    expect(page.get_by_test_id("offline-banner")).to_be_visible(timeout=15_000)
    # let the backoff grow (2 s, 4 s, 8 s …): right after the 3rd failed /api/live the next try is ≥ 8 s away
    end = time.time() + 30
    while time.time() < end and len(attempts) < 6:  # 3 × (/api/live + /healthz)
        page.wait_for_timeout(200)
    assert len(attempts) >= 6, attempts
    page.unroute(re.compile(r".*/(api/live|healthz)$"))
    t0 = time.time()
    with page.expect_request(re.compile(r".*/api/live$"), timeout=3_000):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # page visible again
    assert time.time() - t0 < 3  # not the ≥ 8 s backoff
    # recovered without a reload: banner gone, live data again
    expect(page.get_by_test_id("offline-banner")).to_have_count(0, timeout=10_000)
    expect(page.get_by_test_id("status-pill")).to_contain_text("Live", timeout=20_000)
    assert [e for e in page.console.errors if "ERR_CONNECTION_REFUSED" not in e] == []


def test_reconnects_by_itself_after_the_server_comes_back(page, live_feed):
    page.route(re.compile(r".*/(api/live|healthz)$"), lambda r: r.abort("connectionrefused"))
    page.goto(page.base + "/")
    expect(page.get_by_test_id("offline-banner")).to_be_visible(timeout=15_000)
    page.unroute(re.compile(r".*/(api/live|healthz)$"))
    # no user action: the backoff retry (≤ 8 s by now) reconnects
    expect(page.get_by_test_id("offline-banner")).to_have_count(0, timeout=20_000)
    expect(page.get_by_test_id("status-pill")).to_contain_text("Live", timeout=20_000)
