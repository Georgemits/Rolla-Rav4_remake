/** Shapes of the api's JSON (docs/contract). */
export type Sample = {
	ts: number;
	rpm?: number;
	kph?: number;
	coolant_c?: number;
	iat_c?: number;
	throttle_pct?: number;
	load_pct?: number;
	map_kpa?: number;
	maf_gs?: number;
	stft_pct?: number;
	ltft_pct?: number;
	battery_v?: number;
	engine_run_s?: number;
	lat?: number;
	lon?: number;
};
export type LiveStatus = { last_ts: number | null; connected: boolean };
export type TripStatus = 'ok' | 'warning' | 'critical' | 'unknown';
export type Trip = {
	id: number;
	device: string;
	start_ts: number;
	end_ts: number;
	km: number | null;
	minutes: number | null;
	idle_minutes: number | null;
	avg_kph: number | null;
	max_kph: number | null;
	l_per_100km_est: number | null;
	sample_count: number;
	open: boolean;
	status: TripStatus;
};
export type TripSamples = { trip_id: number; resolution: string; fields: string[]; ts: number[] } & Record<
	string,
	unknown
>;
export type Evaluation = {
	trip_id: number;
	rules: { rule: string; value: number | null; status: string; detail: unknown }[];
};
export type RuleSettings = {
	rules: Record<string, Record<string, number>>;
	limits: Record<string, Record<string, { min: number; max: number; label: string; unit: string }>>;
	overridden: string[];
};
export type FuelEntry = { id: number; ts: number; litres: number; odometer_km: number };
export type FuelLog = { entries: FuelEntry[]; calibration: { factor: number; ve: number; pairs: number } };
export type VehicleHealth = {
	trip: { id: number; start_ts: number; end_ts: number; status: TripStatus } | null;
	rules: Evaluation['rules'];
	dtc: { active: { code: string; since: number }[]; checked_ts: number | null };
	ltft_weekly: { week: number; ltft_pct: number; samples: number }[];
};
export type Device = { name: string; sw: string | null; created_at: number; last_seen_at: number | null };

/** GET/PUT /api/ui (D-024). */
export type UiSettings = { accent: string };

/** GET /api/system (D-027): read-only. Host checks come from `make doctor` on the server. */
export type HostCheck = { level: 'ok' | 'warn' | 'fail'; name: string; detail: string; fix: string };
export type NodeStatus = {
	at: number;
	sw?: string;
	uptime_s?: number;
	problems: string[];
	obd?: { link?: string; mode?: string; adapter?: string };
	buffer?: { depth?: number; waiting_for_clock?: number; dropped?: number };
	upload?: { last_ok?: number | null; quarantined?: number };
	clock_synced?: boolean;
};
export type SystemDevice = {
	name: string;
	sw: string | null;
	last_seen: number | null;
	status: NodeStatus | null;
	status_at: number | null;
};
export type SystemEvent = {
	at: number;
	last_at: number;
	source: string;
	level: 'warning' | 'error';
	message: string;
	count: number;
};
export type SystemInfo = {
	version: string;
	now: number;
	host: { at: number; version: string; checks: HostCheck[] } | null;
	host_missing: string | null;
	worker_last_pass: number | null;
	devices: SystemDevice[];
	events: SystemEvent[];
};
