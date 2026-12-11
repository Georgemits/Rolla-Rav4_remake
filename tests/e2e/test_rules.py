"""S2 fault assertions: emulator → real node → compose stack → worker rules → real ntfy.

Four trips, ignition switched with the emulator's control endpoint (speedup 30: one real minute is a
half-hour drive, so the engine warms up and the overheat develops):
  A normal · B overheat + weak alternator + DTC · C the same faults · D repaired
Expected, read back from the real ntfy server: exactly one alert per fault (after B), nothing after C,
exactly one recovery per fault (after D), and nothing from any other rule.

This module runs its own stack with MTF_TRIP_GAP_S=15, so a trip ends 15 s after the last sample
instead of 5 min (the only difference from production; every other S2–S6 suite keeps 5 min).
"""
from __future__ import annotations

import json
import re
import time

import httpx
import pytest

from tests.e2e.nodeharness import EmulatorProc, NodeProc, wait_for
from tests.e2e.stack import Stack

GAP_S = 15
FAULTS = ["overheat", "weak-alternator", "dtc"]
EXPECT = {"coolant_max": "critical", "charging": "warning", "dtc_present": "critical"}


@pytest.fixture(scope="module")
def stack():
    s = Stack()
    try:
        s.init()
        text = re.sub(r"^MTF_TRIP_GAP_S=.*\n?", "", s.env_file.read_text(), flags=re.M)
        s.env_file.write_text(text.rstrip("\n") + f"\nMTF_TRIP_GAP_S={GAP_S}\n")
        s.up()
        yield s
    finally:
        s.down()


def ntfy_messages(stack) -> list[dict]:
    r = httpx.get(f"{stack.ntfy}/corolla/json", params={"poll": "1", "since": "all"}, timeout=10)
    r.raise_for_status()
    msgs = [json.loads(line) for line in r.text.splitlines() if line.strip()]
    return [m for m in msgs if m.get("event") == "message"]


def rule_of(m: dict) -> str:
    return next(t[5:] for t in m.get("tags", []) if t.startswith("rule-"))


def trips(stack) -> list[dict]:
    return sorted(httpx.get(stack.ui + "/api/trips", timeout=10).json()["trips"], key=lambda t: t["start_ts"])


def drive(stack, emu, node, n_trips_after: int, seconds: float, start: bool = True) -> dict:
    """Ignition on, drive `seconds`, ignition off; wait until the worker closed and evaluated that trip."""
    if start:
        emu.post("/engine/start")
    before = node.status().get("sampling", {}).get("samples", 0)
    node.wait_samples(before + 20)              # the node is sampling this trip
    time.sleep(seconds)
    emu.post("/engine/stop")
    node.wait_drained()

    def evaluated():
        t = trips(stack)
        return len(t) == n_trips_after and not t[-1]["open"] and t[-1]["status"] != "unknown" and t[-1]
    trip = wait_for(evaluated, GAP_S + 90, f"trip {n_trips_after} closed and evaluated")
    ev = httpx.get(f"{stack.ui}/api/trips/{trip['id']}/evaluation", timeout=10).json()["rules"]
    return {"trip": trip, "rules": {r["rule"]: r for r in ev}}


def settle(stack, expected: int) -> list[dict]:
    """ntfy messages once the worker had time for its notification pass (interval 2 s)."""
    if expected:
        wait_for(lambda: len(ntfy_messages(stack)) >= expected, 30, f"{expected} ntfy messages")
    time.sleep(6)  # a few more worker passes (2 s): a duplicate would show up here
    return ntfy_messages(stack)


def test_one_notification_per_fault_and_one_on_recovery(stack):
    token = stack.create_device()
    emu = EmulatorProc(seed=4, speedup=30)
    node = NodeProc({"mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": emu.tcp_port},
                    [stack.ingest + "/ingest"], token, extra={"sampler": {"dtc_interval_s": 5.0}})
    try:
        a = drive(stack, emu, node, 1, 60, start=False)   # the emulator starts with the engine running
        assert {k: r["status"] for k, r in a["rules"].items() if k in EXPECT} == {k: "ok" for k in EXPECT}
        assert settle(stack, 0) == []        # a healthy first trip sends nothing

        for f in FAULTS:
            emu.fault(f)
        b = drive(stack, emu, node, 2, 75)
        assert {k: b["rules"][k]["status"] for k in EXPECT} == EXPECT, b["rules"]
        assert b["rules"]["coolant_max"]["value"] > 112 and b["rules"]["charging"]["value"] < 13.5
        assert b["rules"]["dtc_present"]["detail"]["codes"] == ["P0171"]
        msgs = settle(stack, 3)
        assert sorted((rule_of(m), m["priority"]) for m in msgs) == [
            ("charging", 4), ("coolant_max", 5), ("dtc_present", 5)]
        assert all(m["title"].startswith("Corolla: ") for m in msgs)

        c = drive(stack, emu, node, 3, 60)    # the faults persist: no repeat
        assert {k: c["rules"][k]["status"] for k in EXPECT} == EXPECT
        assert len(settle(stack, 3)) == 3

        for f in FAULTS:
            emu.fault(f, on=False)
        d = drive(stack, emu, node, 4, 60)    # repaired
        assert {k: d["rules"][k]["status"] for k in EXPECT} == {k: "ok" for k in EXPECT}, d["rules"]
        msgs = settle(stack, 6)
        per_rule = {}
        for m in msgs:
            per_rule.setdefault(rule_of(m), []).append(m["priority"])
        # exactly one alert and one recovery per fault, nothing from the other rules
        assert per_rule == {"coolant_max": [5, 3], "charging": [4, 3], "dtc_present": [5, 3]}, per_rule
        assert stack.psql("SELECT count(*) FROM notifications_sent") == "6"
        # trip statuses as the UI shows them
        assert [t["status"] for t in trips(stack)] == [a["trip"]["status"], "critical", "critical",
                                                      d["trip"]["status"]]
        assert d["trip"]["status"] in ("ok", "warning")
    finally:
        node.stop()
        emu.stop()
