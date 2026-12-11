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
