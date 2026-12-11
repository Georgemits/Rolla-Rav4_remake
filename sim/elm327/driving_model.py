"""Driving model: a deterministic, physics-ish 2000 Corolla 1.4 VVT-i (4ZZ-FE, 5-speed manual).

Feeds the ELM327 emulator, the synthetic source and the fake node.
Phases: idle → accelerate → cruise → brake → … ; seeded, so the same seed and the same
sequence of ``step(dt)`` calls give exactly the same values.

Values are "true" physical values; the emulator quantizes them through the protocol encoders.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from .faults import FaultSet

# E11 Corolla 1.4 manual gearbox, 175/65 R14 tyres (rolling circumference ≈ 1.83 m)
GEAR_RATIOS = (3.545, 1.904, 1.310, 1.031, 0.815)
FINAL_DRIVE = 4.312
TYRE_CIRCUMFERENCE_M = 1.83
DISPLACEMENT_L = 1.398
VE_DEFAULT = 0.80


def rpm_for(kph: float, gear: int) -> float:
    wheel_rps = (kph / 3.6) / TYRE_CIRCUMFERENCE_M
    return wheel_rps * 60 * GEAR_RATIOS[gear - 1] * FINAL_DRIVE


def speed_density_maf(map_kpa: float, rpm: float, iat_c: float, ve: float = VE_DEFAULT) -> float:
    """Speed-density formula: MAF ≈ (MAP·VE·1.398·rpm/120·28.97) / (8.314·(IAT+273.15)) g/s."""
    return (map_kpa * ve * DISPLACEMENT_L * rpm / 120 * 28.97) / (8.314 * (iat_c + 273.15))


@dataclass
class State:
    t: float = 0.0  # simulated seconds since engine start
    running: bool = True
    phase: str = "idle"
    phase_left: float = 30.0
    target_kph: float = 0.0
    kph: float = 0.0
    gear: int = 0  # 0 = neutral / clutch in
    rpm: float = 0.0
    throttle_pct: float = 14.5
    load_pct: float = 25.0
    map_kpa: float = 32.0
    coolant_c: float = 20.0
    iat_c: float = 20.0
    stft_pct: float = 0.0
    ltft_pct: float = -2.3
    battery_v: float = 12.6
    odometer_km: float = 0.0
    extra: dict = field(default_factory=dict)


class DrivingModel:
    def __init__(self, seed: int = 1, faults: FaultSet | None = None, ambient_c: float | None = None,
                 has_maf: bool = True, trip_s: float | None = None):
        self.rng = random.Random(seed)
        self.faults = faults if faults is not None else FaultSet()
        self.ambient_c = ambient_c if ambient_c is not None else round(self.rng.uniform(8, 28), 1)
        self.has_maf = has_maf
        self.trip_s = trip_s  # if set: after this long, brake to a stop, idle briefly, engine off
        self.s = State(coolant_c=self.ambient_c, iat_c=self.ambient_c,
                       phase_left=self.rng.uniform(20, 45))
        self.s.rpm = self._idle_rpm()

    # ------------------------------------------------------------ public

    @property
    def running(self) -> bool:
        return self.s.running

    def stop_engine(self) -> None:
        self.s.running = False
        self.s.kph = self.s.rpm = 0.0
        self.s.gear = 0
        self.s.phase = "off"

    def start_engine(self) -> None:
        """Restart (e.g. a new trip). Coolant keeps whatever temperature it had."""
        self.s.running = True
        self.s.t = 0.0
        self.s.phase, self.s.phase_left = "idle", self.rng.uniform(15, 40)
        self.s.rpm = self._idle_rpm()

    def soak(self, seconds: float) -> None:
        """Engine off for ``seconds``: coolant cools towards ambient (Newton cooling)."""
        k = 1 / 1800
        self.s.coolant_c = self.ambient_c + (self.s.coolant_c - self.ambient_c) * math.exp(-k * seconds)
        self.s.iat_c = self.ambient_c

    def step(self, dt: float) -> None:
        s = self.s
        if not s.running:
            s.battery_v = 12.5
            return
        s.t += dt
        self._phase_machine(dt)
        self._drivetrain(dt)
        self._thermal(dt)
        self._fuel_and_electrics()
        s.odometer_km += s.kph * dt / 3600

    def advance(self, seconds: float, dt: float = 0.1) -> None:
        n = int(seconds / dt)
        for _ in range(n):
            self.step(dt)
        rest = seconds - n * dt
        if rest > 1e-9:
            self.step(rest)

    def snapshot(self) -> dict:
        """Current true values keyed like the Sample contract (no ts)."""
        s = self.s
        if not s.running:
            return {"rpm": 0, "kph": 0, "coolant_c": round(s.coolant_c, 1), "iat_c": round(s.iat_c, 1),
                    "throttle_pct": 0.0, "load_pct": 0.0, "map_kpa": 101, "maf_gs": 0.0 if self.has_maf else None,
                    "stft_pct": 0.0, "ltft_pct": round(s.ltft_pct, 1), "battery_v": round(s.battery_v, 2),
                    "engine_run_s": 0}
        maf = speed_density_maf(s.map_kpa, s.rpm, s.iat_c) if self.has_maf else None
        return {
            "rpm": round(s.rpm, 1),
            "kph": round(s.kph, 1),
            "coolant_c": round(s.coolant_c, 1),
            "iat_c": round(s.iat_c, 1),
            "throttle_pct": round(s.throttle_pct, 1),
            "load_pct": round(s.load_pct, 1),
            "map_kpa": round(s.map_kpa, 1),
            "maf_gs": round(maf, 2) if maf is not None else None,
            "stft_pct": round(s.stft_pct, 1),
            "ltft_pct": round(s.ltft_pct, 1),
            "battery_v": round(s.battery_v, 2),
            "engine_run_s": int(s.t),
        }

    def dtcs(self) -> list[str]:
        return self.faults.dtcs()

    # ------------------------------------------------------------ internals

    def _idle_rpm(self) -> float:
        # Cold fast idle ~1250 rpm, settling to ~750 rpm once warm.
        warm = min(1.0, max(0.0, (self.s.coolant_c - 20) / 60))
        return 1250 - 500 * warm

    def _phase_machine(self, dt: float) -> None:
        s, r = self.s, self.rng
        if self.trip_s is not None and s.t >= self.trip_s and s.phase not in ("final-brake", "final-idle"):
            s.phase, s.target_kph = "final-brake", 0.0
        if s.phase == "final-brake":
            if s.kph <= 0.1:
                s.phase, s.phase_left = "final-idle", 8.0
            return
        if s.phase == "final-idle":
            s.phase_left -= dt
            if s.phase_left <= 0:
                self.stop_engine()
            return
        s.phase_left -= dt
        if s.phase == "idle" and s.phase_left <= 0:
            s.phase, s.target_kph = "accelerate", r.choice([30, 40, 50, 50, 60, 80, 90, 100, 110])
        elif s.phase == "accelerate" and s.kph >= s.target_kph - 0.5:
            s.phase, s.phase_left = "cruise", r.uniform(20, 120)
        elif s.phase == "cruise" and s.phase_left <= 0:
            if r.random() < 0.35:
                s.phase, s.target_kph = "brake", 0.0
            elif r.random() < 0.5:
                s.phase, s.target_kph = "accelerate", min(120, s.target_kph + r.choice([10, 20, 30]))
            else:
                s.phase, s.target_kph = "brake", max(0.0, s.target_kph - r.choice([20, 30, 40]))
        elif s.phase == "brake" and s.kph <= s.target_kph + 0.5:
            if s.target_kph <= 0.5:
                s.phase, s.phase_left = "idle", r.uniform(5, 40)
            else:
                s.phase, s.phase_left = "cruise", r.uniform(20, 90)

    def _drivetrain(self, dt: float) -> None:
        s, r = self.s, self.rng
        if s.phase in ("accelerate",):
            accel = 1.0 + 0.8 * (1 - s.kph / 140)  # m/s² falls with speed
            s.kph = min(s.target_kph, s.kph + accel * 3.6 * dt)
            s.throttle_pct = 35 + 20 * (1 - s.kph / 140) + r.uniform(-2, 2)
            s.load_pct = 70 + r.uniform(-6, 8)
            s.map_kpa = 80 + r.uniform(-6, 10)
        elif s.phase == "cruise":
            s.kph = max(0.0, s.kph + r.uniform(-0.4, 0.4) * dt * 10 / 10)
            s.kph += (s.target_kph - s.kph) * 0.05 * dt
            s.throttle_pct = 17 + s.kph / 10 + r.uniform(-1.5, 1.5)
            s.load_pct = 32 + s.kph / 8 + r.uniform(-3, 3)
            s.map_kpa = 44 + s.kph / 8 + r.uniform(-3, 3)
        elif s.phase in ("brake", "final-brake"):
            s.kph = max(s.target_kph, s.kph - 2.8 * 3.6 * dt)
            s.throttle_pct = 14.5
            s.load_pct = 12 + r.uniform(-2, 2)
            s.map_kpa = 24 + r.uniform(-2, 2)
        else:  # idle
            s.kph = 0.0
            s.throttle_pct = 14.5 + r.uniform(-0.3, 0.3)
            s.load_pct = 24 + r.uniform(-2, 2)
            s.map_kpa = 32 + r.uniform(-2, 2)

        # gear and rpm
        idle = self._idle_rpm()
        if s.kph < 8:
            s.gear = 0 if s.phase in ("idle", "final-idle") else 1
        else:
            if s.gear == 0:
                s.gear = 1
            up = 3200 if s.phase == "accelerate" else 2300
            while s.gear < 5 and rpm_for(s.kph, s.gear) > up:
                s.gear += 1
            while s.gear > 1 and rpm_for(s.kph, s.gear) < 1300:
                s.gear -= 1
        if s.gear == 0:
            target = idle + self.rng.gauss(0, 15)
        else:
            target = max(idle, rpm_for(s.kph, s.gear))
        s.rpm += (target - s.rpm) * min(1.0, 4 * dt)
        s.rpm = max(0.0, s.rpm + r.gauss(0, 5))

    def _thermal(self, dt: float) -> None:
        s = self.s
        heat = 0.025 + s.rpm / 3000 * 0.08 + s.load_pct / 100 * 0.06  # °C/s while cold
        if "overheat" in self.faults and s.coolant_c >= 85:
            target = 116.0
            s.coolant_c += (target - s.coolant_c) * 0.004 * dt * 10
        elif s.coolant_c < 88:
            s.coolant_c += heat * dt
        else:
            # thermostat open + fan: hover 86–92
            s.coolant_c += (89 - s.coolant_c) * 0.02 * dt + self.rng.gauss(0, 0.05) * dt
        # IAT: ambient + heat soak at low speed
        soak = 6 if s.kph < 15 else 2
        s.iat_c += ((self.ambient_c + soak) - s.iat_c) * 0.01 * dt

    def _fuel_and_electrics(self) -> None:
        s, r = self.s, self.rng
        lean = "lean" in self.faults
        closed_loop = s.coolant_c > 40
        s.ltft_pct = 15.6 if lean else -2.3
        s.stft_pct = (2.4 if lean else 0.0) + (r.gauss(0, 1.8) if closed_loop else 0.0)
        s.stft_pct = max(-25, min(25, s.stft_pct))
        if "weak-alternator" in self.faults:
            s.battery_v = 12.9 + r.gauss(0, 0.03)
        else:
            cold_boost = 0.3 if s.coolant_c < 40 else 0.0
            s.battery_v = 14.1 + cold_boost + r.gauss(0, 0.04)

    def samples(self, duration_s: float, interval_s: float = 1.0, dt: float = 0.1):
        """Yield (t_seconds, snapshot) every ``interval_s`` until duration or engine off."""
        elapsed = 0.0
        while elapsed < duration_s and self.running:
            self.advance(interval_s, dt)
            elapsed += interval_s
            if not self.running:
                break
            yield elapsed, self.snapshot()
