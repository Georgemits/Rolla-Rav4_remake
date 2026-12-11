"""Notifiers: self-hosted ntfy, and Telegram behind the same interface (disabled by default).

`configured()` builds the list from the environment:
  NTFY_URL (e.g. http://ntfy:80), NTFY_TOPIC (default corolla)         → ntfy
  TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID (both set)                     → Telegram
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import httpx

TIMEOUT = 10

RULE_TITLES = {
    "warmup_time": "Χρόνος ζεστάματος",
    "coolant_max": "Θερμοκρασία ψυκτικού",
    "fuel_trim": "Fuel trims",
    "idle_stability": "Σταθερότητα ρελαντί",
    "charging": "Φόρτιση μπαταρίας",
    "sensor_stuck": "Αισθητήρες",
    "dtc_present": "Κωδικοί βλάβης",
}
UNITS = {"warmup_time": " λεπτά", "coolant_max": " °C", "fuel_trim": " %", "idle_stability": " rpm (διακύμανση)",
         "charging": " V", "sensor_stuck": "", "dtc_present": ""}
LEVEL = {"warning": "Προσοχή", "critical": "Κρίσιμο", "ok": "Εντάξει"}
PRIORITY = {"critical": "5", "warning": "4", "ok": "3"}  # ntfy: urgent / high / default
TAGS = {"critical": "rotating_light", "warning": "warning", "ok": "white_check_mark"}


@dataclass
class Message:
    rule: str
    status: str          # the new status: warning | critical | ok (recovery)
    title: str
    body: str


def message(rule: str, status: str, value: float | None, detail: dict, trip_id: int | None) -> Message:
    name = RULE_TITLES.get(rule, rule)
    if status == "ok":
        return Message(rule, status, f"Corolla: {name} εντάξει", f"{name}: ξανά εντός ορίων (διαδρομή #{trip_id}).")
    if rule == "dtc_present":
        what = "ενεργοί κωδικοί " + ", ".join(detail.get("codes", []))
    elif rule == "sensor_stuck":
        parts = [f"κολλημένο {m}" for m in detail.get("stuck", [])]
        parts += [f"{m} εκτός ορίων" for m in detail.get("out_of_range", {})]
        what = ", ".join(parts)
    else:
        what = f"{value:g}{UNITS.get(rule, '')}" if value is not None else ""
    return Message(rule, status, f"Corolla: {name}: {LEVEL[status]}",
                   f"{name}: {what} (διαδρομή #{trip_id}). Δες την εφαρμογή, Διαδρομές.")


class Notifier:
    channel = "base"

    def send(self, m: Message) -> None:  # raises on failure
        raise NotImplementedError


class Ntfy(Notifier):
    channel = "ntfy"

    def __init__(self, url: str, topic: str):
        self.url, self.topic = url.rstrip("/"), topic

    def send(self, m: Message) -> None:
        # JSON publishing keeps the Greek title intact (HTTP headers are not UTF-8 safe)
        r = httpx.post(self.url, timeout=TIMEOUT, json={
            "topic": self.topic, "title": m.title, "message": m.body,
            "priority": int(PRIORITY[m.status]), "tags": [TAGS[m.status], f"rule-{m.rule}"]})
        r.raise_for_status()


class Telegram(Notifier):
    channel = "telegram"

    def __init__(self, token: str, chat_id: str, api: str = "https://api.telegram.org"):
        self.url, self.chat_id = f"{api}/bot{token}/sendMessage", chat_id

    def send(self, m: Message) -> None:
        r = httpx.post(self.url, timeout=TIMEOUT, json={"chat_id": self.chat_id, "text": f"{m.title}\n{m.body}"})
        r.raise_for_status()


def configured(env=os.environ) -> list[Notifier]:
    out: list[Notifier] = []
    if env.get("NTFY_URL"):
        out.append(Ntfy(env["NTFY_URL"], env.get("NTFY_TOPIC", "corolla")))
    if env.get("TELEGRAM_BOT_TOKEN") and env.get("TELEGRAM_CHAT_ID"):
        out.append(Telegram(env["TELEGRAM_BOT_TOKEN"], env["TELEGRAM_CHAT_ID"]))
    return out
