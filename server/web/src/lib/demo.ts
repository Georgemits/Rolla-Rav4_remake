/** UI demo mode (`?demo=1`): a built-in generator, no backend at all. */
import type {
	Device,
	Evaluation,
	FuelEntry,
	FuelLog,
	RuleSettings,
	Sample,
	SystemInfo,
	Trip,
	TripSamples,
	VehicleHealth
} from './types.ts';

/** Small deterministic PRNG so demo trips look the same on every visit. */
export function rng(seed: number): () => number {
	let s = seed >>> 0 || 1;
	return () => {
		s = (s * 1664525 + 1013904223) >>> 0;
		return s / 4294967296;
	};
}

const GEAR_RPM_PER_KPH = [0, 110, 62, 44, 34, 28];

export class DemoDrive {
	kph = 0;
	target = 50;
	coolant = 62;
	t = 0;
	private r: () => number;
	constructor(seed = 7) {
		this.r = rng(seed);
	}
	next(ts: number): Sample {
		const r = this.r;
		this.t++;
		if (this.t % 12 === 0) this.target = [0, 30, 50, 50, 70, 90, 40][Math.floor(r() * 7)];
		this.kph = Math.max(0, this.kph + Math.max(-6, Math.min(5, (this.target - this.kph) * 0.35)) + (r() - 0.5) * 2);
		const gear = this.kph < 15 ? 1 : this.kph < 30 ? 2 : this.kph < 50 ? 3 : this.kph < 75 ? 4 : 5;
		const rpm = this.kph < 2 ? 760 + r() * 40 : 900 + this.kph * GEAR_RPM_PER_KPH[gear] + r() * 120;
		const throttle = Math.max(8, Math.min(95, (this.target - this.kph) * 2.2 + this.kph * 0.25 + 10 + r() * 4));
		this.coolant = Math.min(91 + r(), this.coolant + 0.9);
		return {
			ts,
			rpm: Math.round(rpm / 0.25) * 0.25,
			kph: Math.round(this.kph),
			coolant_c: Math.round(this.coolant),
			battery_v: Math.round((14.05 + (r() - 0.5) * 0.15) * 10) / 10,
			throttle_pct: Math.round(throttle * 10) / 10,
			load_pct: Math.round(Math.min(100, throttle * 0.9 + 12) * 10) / 10,
			iat_c: Math.round(24 + r() * 2),
			map_kpa: Math.round(Math.min(100, 30 + throttle * 0.7)),
			stft_pct: Math.round((r() - 0.5) * 60) / 10,
			ltft_pct: -2.3,
			engine_run_s: this.t
		};
	}
}

const DAY = 86_400_000;
function at(daysAgo: number, h: number, m: number): number {
	const d = new Date(Date.now() - daysAgo * DAY);
	d.setHours(h, m, 0, 0);
	return d.getTime();
}

export function demoTrips(): Trip[] {
	const rows: [number, number, number, number, number, number, number, number, Trip['status']][] = [
		// id, daysAgo, h, m, minutes, km, max_kph, l/100km, status
		[128, 0, 18, 42, 24, 14.2, 88, 7.4, 'ok'],
		[127, 0, 8, 15, 19, 11.8, 76, 7.9, 'warning'],
		[126, 1, 19, 3, 41, 38.5, 112, 6.6, 'ok'],
		[125, 1, 8, 20, 18, 11.6, 71, 8.1, 'ok'],
		[124, 2, 21, 10, 9, 4.1, 52, 9.3, 'ok']
	];
	return rows.map(([id, ago, h, m, min, km, max, l, status]) => ({
		id,
		device: 'mikethefreak-pi',
		start_ts: at(ago, h, m),
		end_ts: at(ago, h, m) + min * 60_000,
		km,
		minutes: min,
		idle_minutes: Math.round(min * 0.18 * 10) / 10,
		avg_kph: Math.round((km / min) * 60),
		max_kph: max,
		l_per_100km_est: l,
		sample_count: min * 60 * 4,
		open: false,
		status
	}));
}

export function demoTripSamples(trip: Trip): TripSamples {
	const n = 240;
	const r = rng(trip.id);
	const ts: number[] = [];
	const kph: number[] = [];
	const rpm: number[] = [];
	let v = 0;
	const avg = trip.avg_kph ?? 40;
	const max = trip.max_kph ?? 90;
	for (let i = 0; i < n; i++) {
		const target = avg * (1 + Math.sin(i / 14 + trip.id) * 0.6);
		v = Math.max(0, v + (target - v) * 0.25 + (r() - 0.5) * 6);
		if (i < 4 || i > n - 5) v *= 0.5;
		const k = Math.min(v, max);
		ts.push(trip.start_ts + Math.round((i / (n - 1)) * (trip.end_ts - trip.start_ts)));
		kph.push(Math.round(k));
		rpm.push(Math.round(k < 2 ? 780 : 900 + k * 38 + r() * 200));
	}
	return { trip_id: trip.id, resolution: '10s', fields: ['kph', 'rpm'], ts, kph, rpm };
}

export function demoEvaluation(trip: Trip): Evaluation {
	const warm = trip.status === 'warning';
	return {
		trip_id: trip.id,
		rules: [
			{ rule: 'coolant_max', value: 91, status: 'ok', detail: {} },
			{ rule: 'warmup_time', value: warm ? 24 : 9, status: warm ? 'warning' : 'ok', detail: {} },
			{ rule: 'fuel_trim', value: -1.8, status: 'ok', detail: {} },
			{ rule: 'idle_stability', value: 14, status: 'ok', detail: {} },
			{ rule: 'charging', value: 14.1, status: 'ok', detail: {} },
			{ rule: 'sensor_stuck', value: 0, status: 'ok', detail: { stuck: [], out_of_range: {} } },
			{ rule: 'dtc_present', value: 0, status: 'ok', detail: { codes: [] } }
		]
	};
}

// ---------------------------------------------------------------- Υγεία + Ρυθμίσεις (in memory only)

const DEMO_LIMITS: RuleSettings['limits'] = {
	coolant_max: {
		warn_c: { min: 90, max: 125, label: 'Ψυκτικό, warning', unit: '°C' },
		crit_c: { min: 95, max: 130, label: 'Ψυκτικό, critical', unit: '°C' }
	},
	fuel_trim: {
		warn_pct: { min: 1, max: 30, label: 'Fuel trim, warning', unit: '%' },
		crit_pct: { min: 2, max: 40, label: 'Fuel trim, critical', unit: '%' }
	},
	charging: {
		min_v: { min: 12, max: 14.5, label: 'Φόρτιση min', unit: 'V' },
		max_v: { min: 13.5, max: 15.5, label: 'Φόρτιση max', unit: 'V' }
	}
};
let demoRuleValues: RuleSettings['rules'] = {
	coolant_max: { warn_c: 105, crit_c: 112 },
	fuel_trim: { warn_pct: 15, crit_pct: 25 },
	charging: { min_v: 13.5, max_v: 14.7 }
};
let demoFuelEntries: FuelEntry[] = [
	{ id: 3, ts: Date.now() - 6 * DAY, litres: 38.2, odometer_km: 215410 },
	{ id: 2, ts: Date.now() - 19 * DAY, litres: 40.1, odometer_km: 214880 },
	{ id: 1, ts: Date.now() - 33 * DAY, litres: 35.0, odometer_km: 214330 }
];

export function demoRules(): RuleSettings {
	return { rules: structuredClone(demoRuleValues), limits: DEMO_LIMITS, overridden: [] };
}

export function demoRulesPut(values: RuleSettings['rules']): RuleSettings {
	const next = structuredClone(demoRuleValues);
	for (const [k, v] of Object.entries(values)) next[k] = { ...next[k], ...v };
	demoRuleValues = next;
	return demoRules();
}

export function demoFuel(): FuelLog {
	return { entries: [...demoFuelEntries], calibration: { factor: 1.06, ve: 0.848, pairs: 2 } };
}

export function demoFuelAdd(litres: number, odometer_km: number): FuelLog {
	demoFuelEntries = [{ id: demoFuelEntries.length + 1, ts: Date.now(), litres, odometer_km }, ...demoFuelEntries];
	return demoFuel();
}

export function demoHealth(): VehicleHealth {
	const last = demoTrips().find((t) => !t.open) ?? demoTrips()[0];
	const week = 7 * 86_400_000;
	const now = Date.now();
	const ltft = [-1.2, -1.8, -2.4, -1.6, -2.0, -2.3, -2.1, -1.9];
	return {
		trip: { id: last.id, start_ts: last.start_ts, end_ts: last.end_ts, status: last.status },
		rules: demoEvaluation(last).rules,
		dtc: { active: [], checked_ts: now - 20 * 60_000 },
		ltft_weekly: ltft.map((v, i) => ({ week: now - (ltft.length - 1 - i) * week, ltft_pct: v, samples: 600 }))
	};
}

export function demoDevices(): Device[] {
	return [{ name: 'mikethefreak-pi', sw: 'demo', created_at: Date.now() - 30 * 86_400_000, last_seen_at: Date.now() }];
}

export function demoSystem(): SystemInfo {
	const now = Date.now();
	return {
		version: 'demo',
		now,
		host: {
			at: now - 3 * 60_000,
			version: 'demo',
			checks: [
				{ level: 'ok', name: 'Tailscale', detail: '100.64.0.9 = TS_BIND_IP', fix: '' },
				...['db', 'api', 'worker', 'web', 'ntfy'].map((n) => ({
					level: 'ok' as const,
					name: n,
					detail: 'running, healthy',
					fix: ''
				})),
				{ level: 'ok', name: 'disk', detail: '212 GB free in DATA_DIR', fix: '' },
				{ level: 'warn', name: 'backup', detail: 'newest is 9 days ago', fix: 'make backup' }
			]
		},
		host_missing: null,
		worker_last_pass: now - 8_000,
		devices: [
			{
				name: 'mikethefreak-pi',
				sw: 'demo',
				last_seen: now - 4_000,
				status_at: now - 40_000,
				status: {
					at: now - 40_000,
					sw: 'demo',
					uptime_s: 1800,
					problems: [],
					obd: { link: 'connected', mode: 'bluetooth', adapter: 'ELM327 v1.5' },
					buffer: { depth: 4, waiting_for_clock: 0, dropped: 0 },
					upload: { last_ok: now - 4_000, quarantined: 0 },
					clock_synced: true
				}
			}
		],
		events: [
			{
				at: now - 26 * 3_600_000,
				last_at: now - 25 * 3_600_000,
				source: 'worker',
				level: 'warning',
				message: 'notification via ntfy failed: connection refused',
				count: 3
			}
		]
	};
}
