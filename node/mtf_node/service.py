"""The node service: wires source → sampler → buffer → uplink, plus clock, status, the health report
to the server (report.py) and watchdog.

Started by systemd (mtf-node.service, Type=notify). It does NOT wait for the network: sampling
starts as soon as the adapter answers; the uplink catches up whenever the server is reachable.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from pathlib import Path

from . import __version__, pairing, report, sdnotify
from .buffer import Buffer
from .clock import Clock, SyncProbe
from .config import Config
from .elm import Elm327Client
from .gps import Gpsd
from .sampler import Sampler
from .sources.synthetic import SyntheticSource
from .transports import from_config
from .uplink import Uplink, http_post

log = logging.getLogger("mtf.node")


def write_status(path: Path, status: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(status, indent=1, default=str))
    tmp.replace(path)


class Node:
    def __init__(self, cfg: Config, clock: Clock | None = None):
        self.cfg = cfg
        self.stop = asyncio.Event()
        self.buffer = Buffer(cfg.buffer_path, cfg.buffer.max_rows)
        self.clock = clock or Clock(SyncProbe(cfg.clock.sync_probe, cfg.clock.trust_rtc))
        self.clock.on_sync.append(self._rebase)
        self.source = None
        self.sampler: Sampler | None = None
        self.gps = Gpsd(cfg.gps.host, cfg.gps.port) if cfg.gps.enabled else None
        self.uplink = Uplink(self.buffer, cfg.server.endpoints, cfg.server.token, cfg.node.device, __version__,
                             self.clock.boot_id, cfg.uplink.live_interval_s, cfg.uplink.backlog_chunk,
                             cfg.server.timeout_s, cfg.uplink.backoff_initial_s, cfg.uplink.backoff_max_s,
                             dtc_source=lambda: self.sampler.state.dtc if self.sampler else None)
        self.reporter = report.Reporter(cfg.server.endpoints, cfg.server.token, http_post, cfg.server.timeout_s)
        self.started = time.time()
        self.mac: str | None = None
        self.pair_error: str | None = None

    def _rebase(self, boot: str, offset_ms: int) -> None:
        n = self.buffer.rebase(boot, offset_ms)
        log.info("buffer rebased", extra={"rows": n, "offset_ms": offset_ms})

    async def _make_source(self):
        o = self.cfg.obd
        if o.mode == "synthetic":
            return SyntheticSource(o.synthetic_seed, o.synthetic_faults)
        if o.mode == "bluetooth":
            while not self.stop.is_set():
                try:
                    self.mac = await pairing.ensure_paired(o.mac, o.name_hints, o.pin, self.cfg.state_path)
                    self.pair_error = None
                    break
                except (pairing.PairingError, OSError, asyncio.TimeoutError) as e:
                    self.pair_error = str(e)
                    log.warning("pairing failed, retrying in 30 s", extra={"error": str(e)})
                    try:
                        await asyncio.wait_for(self.stop.wait(), 30)
                    except asyncio.TimeoutError:
                        pass
            if self.stop.is_set():
                return None
        return Elm327Client(from_config(o, self.mac), o.timeout_s, o.protocol, o.allow_clear_dtc,
                            self.cfg.sampler.disable_after_no_data)

    def status(self) -> dict:
        s = self.sampler.state if self.sampler else None
        up = self.uplink.state
        src = self.source
        return {
            "version": __version__,
            "updated_ms": int(time.time() * 1000),
            "uptime_s": int(time.time() - self.started),
            "obd": {
                "mode": self.cfg.obd.mode, "mac": self.mac or self.cfg.obd.mac or None,
                "link": s.link if s else ("pairing" if self.cfg.obd.mode == "bluetooth" else "starting"),
                "pair_error": self.pair_error, "adapter": s.adapter if s else "",
                "supported": sorted(f"{p:02X}" for p in getattr(src, "supported", set())),
                "disabled": sorted(f"{p:02X}" for p in getattr(src, "disabled", set())),
                "last_error": s.last_error if s else None, "garbled": s.garbled if s else 0,
                "reconnects": s.reconnects if s else 0,
            },
            "sampling": {
                "samples": s.samples if s else 0, "last_sample_ts": s.last_sample_ts if s else None,
                "last_values": s.last_values if s else {}, "dtc": s.dtc if s else None,
            },
            "buffer": {"depth": self.buffer.depth(), "dropped": self.buffer.dropped(),
                       "waiting_for_clock": self.buffer.pending_unsynced(self.clock.boot_id)},
            "uplink": {"last_ok_ms": up.last_ok_ms, "endpoint": up.endpoint, "last_error": up.last_error,
                       "accepted": up.accepted, "duplicates": up.duplicates, "quarantined": up.quarantined, "rounds": up.rounds,
                       "retry_s": up.backoff_s},
            "clock": self.clock.state(),
        }

    async def _housekeeping(self) -> None:
        path = Path(self.cfg.node.status_file)
        wd = sdnotify.watchdog_interval_s()
        while not self.stop.is_set():
            self.clock.check()
            st = self.status()
            try:
                write_status(path, st)
            except OSError as e:
                log.warning("cannot write status file", extra={"error": str(e)})
            sdnotify.notify(f"STATUS=link={st['obd']['link']} buffer={st['buffer']['depth']} "
                            f"clock={'synced' if st['clock']['synced'] else 'unsynced'}")
            if wd:
                sdnotify.notify("WATCHDOG=1")
            try:
                await asyncio.wait_for(self.stop.wait(), min(2.0, wd or 2.0))
            except asyncio.TimeoutError:
                pass

    async def _reporting(self) -> None:
        """The health report to the server, in its own task: a slow server never delays the watchdog."""
        while not self.stop.is_set():
            try:
                rep = report.build(self.status(), self.cfg.node.device, self.clock.boot_id, int(time.time() * 1000))
                await self.reporter.tick(rep, time.monotonic())
            except Exception as e:  # noqa: BLE001 - the report is optional, sampling is not
                log.warning("status report failed", extra={"error": str(e)})
            try:
                await asyncio.wait_for(self.stop.wait(), 5.0)
            except asyncio.TimeoutError:
                pass

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop.set)
        self.clock.check(force=True)
        sdnotify.notify("READY=1")
        log.info("node started", extra={"version": __version__, "mode": self.cfg.obd.mode,
                                        "boot_id": self.clock.boot_id, "clock_synced": self.clock.synced})
        tasks = [asyncio.create_task(self._housekeeping()), asyncio.create_task(self.uplink.run(self.stop)),
                 asyncio.create_task(self._reporting())]
        if self.gps:
            tasks.append(asyncio.create_task(self.gps.run(self.stop)))
        self.source = await self._make_source()
        if self.source is not None:
            sc = self.cfg.sampler
            self.sampler = Sampler(self.source, self.clock, self.buffer,
                                   [int(p, 16) for p in sc.fast_pids], [int(p, 16) for p in sc.slow_pids],
                                   sc.slow_every, sc.dtc_interval_s,
                                   max(sc.min_cycle_s, 1.0 if self.cfg.obd.mode == "synthetic" else 0.0),
                                   gps=self.gps)
            tasks.append(asyncio.create_task(self.sampler.run(self.stop)))
        await self.stop.wait()
        sdnotify.notify("STOPPING=1")
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.source is not None:
            try:
                await self.source.close()
            except OSError:
                pass
        write_status(Path(self.cfg.node.status_file), {**self.status(), "stopped": True})
        self.buffer.close()
        log.info("node stopped")


def setup_logging(level: str) -> None:
    # journald adds timestamps; key=value extras keep lines greppable.
    class Fmt(logging.Formatter):
        STD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message"}

        def format(self, r):
            extra = " ".join(f"{k}={v}" for k, v in vars(r).items() if k not in self.STD)
            return f"{r.levelname.lower()} {r.name}: {r.getMessage()}" + (f" {extra}" if extra else "")

    h = logging.StreamHandler()
    h.setFormatter(Fmt())
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO), handlers=[h], force=True)


def main(cfg: Config) -> None:
    setup_logging(cfg.node.log_level)
    os.makedirs(cfg.node.data_dir, exist_ok=True)
    asyncio.run(Node(cfg).run())
