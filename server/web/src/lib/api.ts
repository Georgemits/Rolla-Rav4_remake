/** REST calls to the api (through Caddy, same origin). In demo mode nothing leaves the browser. */
import {
	demoDevices,
	demoEvaluation,
	demoFuel,
	demoFuelAdd,
	demoHealth,
	demoRules,
	demoRulesPut,
	demoSystem,
	demoTripSamples,
	demoTrips
} from './demo.ts';
import { serverErrors, type FieldErrors } from './forms.ts';
import { isDemo } from './mode.ts';
import type {
	Device,
	Evaluation,
	FuelLog,
	RuleSettings,
	SystemInfo,
	Trip,
	TripSamples,
	UiSettings,
	VehicleHealth
} from './types.ts';

export class ApiError extends Error {
	status: number | null; // null = the server could not be reached at all
	constructor(message: string, status: number | null) {
		super(message);
		this.status = status;
	}
}

/** HTTP 422 from the api: one Greek message per field. */
export class InvalidInput extends ApiError {
	fields: FieldErrors;
	constructor(fields: FieldErrors) {
		super('invalid input', 422);
		this.fields = fields;
	}
}

/** Greek text for the user; `status` null = the server could not be reached at all. */
export function explain(e: unknown): string {
	if (e instanceof ApiError && e.status === null) return 'Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;';
	if (e instanceof ApiError && e.status === 404) return 'Δεν βρέθηκε.';
	if (e instanceof ApiError) return `Ο server απάντησε με σφάλμα (${e.status}). Δοκίμασε ξανά σε λίγο.`;
	return 'Κάτι πήγε στραβά. Δοκίμασε ξανά.';
}

async function get<T>(path: string, timeoutMs = 10_000): Promise<T> {
	let r: Response;
	try {
		r = await fetch(path, { signal: AbortSignal.timeout(timeoutMs), headers: { Accept: 'application/json' } });
	} catch {
		throw new ApiError('unreachable', null);
	}
	// 502/504 from Caddy: the api container is not answering; to the user that is "server unreachable"
	if (r.status === 502 || r.status === 504) throw new ApiError('bad gateway', null);
	if (!r.ok) throw new ApiError(r.statusText, r.status);
	return (await r.json()) as T;
}

export async function trips(): Promise<Trip[]> {
	if (isDemo()) return demoTrips();
	return (await get<{ trips: Trip[] }>('/api/trips')).trips;
}

export async function trip(id: number): Promise<Trip> {
	if (isDemo()) {
		const t = demoTrips().find((x) => x.id === id);
		if (!t) throw new ApiError('not found', 404);
		return t;
	}
	return get<Trip>(`/api/trips/${id}`);
}

export async function tripSamples(t: Trip): Promise<TripSamples> {
	if (isDemo()) return demoTripSamples(t);
	// long trips: 10 s buckets keep the chart light; short ones raw
	const resolution = (t.minutes ?? 0) > 20 ? '10s' : 'raw';
	return get<TripSamples>(`/api/trips/${t.id}/samples?fields=kph,rpm&resolution=${resolution}`);
}

export async function evaluation(t: Trip): Promise<Evaluation> {
	if (isDemo()) return demoEvaluation(t);
	return get<Evaluation>(`/api/trips/${t.id}/evaluation`);
}

/** Is the api reachable? true / false (unreachable) — used for the offline banner. */
export async function reachable(): Promise<boolean> {
	if (isDemo()) return true;
	try {
		await get<unknown>('/healthz', 5000);
		return true;
	} catch (e) {
		return !(e instanceof ApiError && e.status === null);
	}
}

async function send<T>(method: 'PUT' | 'POST', path: string, body: unknown): Promise<T> {
	let r: Response;
	try {
		r = await fetch(path, {
			method,
			signal: AbortSignal.timeout(10_000),
			headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
			body: JSON.stringify(body)
		});
	} catch {
		throw new ApiError('unreachable', null);
	}
	if (r.status === 502 || r.status === 504) throw new ApiError('bad gateway', null);
	if (r.status === 422) throw new InvalidInput(serverErrors(await r.json().catch(() => null)));
	if (!r.ok) throw new ApiError(r.statusText, r.status);
	return (await r.json()) as T;
}

export async function vehicleHealth(): Promise<VehicleHealth> {
	if (isDemo()) return demoHealth();
	return get<VehicleHealth>('/api/vehicle/health');
}

/** PWA preferences on the server (D-024): the same accent on every device. Demo mode: not called. */
export async function uiSettings(): Promise<UiSettings> {
	return get<UiSettings>('/api/ui');
}

export async function saveUiSettings(values: Partial<UiSettings>): Promise<UiSettings> {
	return send<UiSettings>('PUT', '/api/ui', values);
}

export async function ruleSettings(): Promise<RuleSettings> {
	if (isDemo()) return demoRules();
	return get<RuleSettings>('/api/rules');
}

export async function saveRules(values: Record<string, Record<string, number>>): Promise<RuleSettings> {
	if (isDemo()) return demoRulesPut(values);
	return send<RuleSettings>('PUT', '/api/rules', values);
}

export async function fuelLog(): Promise<FuelLog> {
	if (isDemo()) return demoFuel();
	return get<FuelLog>('/api/fuel');
}

export async function addFuel(litres: number, odometer_km: number): Promise<FuelLog> {
	if (isDemo()) return demoFuelAdd(litres, odometer_km);
	return send<FuelLog>('POST', '/api/fuel', { litres, odometer_km });
}

export async function devices(): Promise<Device[]> {
	if (isDemo()) return demoDevices();
	return (await get<{ devices: Device[] }>('/api/devices')).devices;
}

/** Υγεία → Σύστημα (D-027): read-only; nothing here can change the server. */
export async function system(): Promise<SystemInfo> {
	if (isDemo()) return demoSystem();
	return get<SystemInfo>('/api/system');
}
