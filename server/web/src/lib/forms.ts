/** Ρυθμίσεις form validation. Same limits and messages as the api (server/api/mtf_api/vehicle.py),
 * which stays the authority: anything the form lets through is checked again and may come back as 422. */

export type Limit = { min: number; max: number; label: string; unit: string };
export type Limits = Record<string, Record<string, Limit>>;
export type RuleValues = Record<string, Record<string, number>>;
export type FieldErrors = Record<string, string>; // 'rule.param' or 'litres' → message

export const FUEL_MAX_L = 60;
export const ODOMETER_MIN_KM = 1000;

/** "13,5" and "13.5" are both numbers (Greek keyboards type a comma). */
export function parseNum(s: string): number | null {
	const t = String(s).trim().replace(',', '.');
	if (!/^[-+]?(\d+\.?\d*|\.\d+)$/.test(t)) return null;
	const v = Number(t);
	return Number.isFinite(v) ? v : null;
}

const fmt = (v: number) => String(v);

const CROSS: [string, string, string, string][] = [
	['coolant_max', 'warn_c', 'crit_c', 'Το warning ψυκτικού πρέπει να είναι μικρότερο από το critical.'],
	['fuel_trim', 'warn_pct', 'crit_pct', 'Το warning fuel trim πρέπει να είναι μικρότερο από το critical.'],
	['charging', 'min_v', 'max_v', 'Το min τάσης πρέπει να είναι μικρότερο από το max.']
];

/** inputs: 'rule.param' → typed text; current: stored values (for cross checks with untouched fields). */
export function validateRules(
	inputs: Record<string, string>,
	limits: Limits,
	current: RuleValues
): { values: RuleValues; errors: FieldErrors } {
	const errors: FieldErrors = {};
	const values: RuleValues = {};
	for (const [field, text] of Object.entries(inputs)) {
		const [rule, param] = field.split('.');
		const lim = limits[rule]?.[param];
		if (!lim) continue;
		const v = parseNum(text);
		if (v === null) errors[field] = `${lim.label}: δώσε αριθμό.`;
		else if (v < lim.min || v > lim.max)
			errors[field] = `${lim.label}: πρέπει να είναι ${fmt(lim.min)}–${fmt(lim.max)} ${lim.unit}.`;
		else (values[rule] ??= {})[param] = v;
	}
	if (Object.keys(errors).length === 0) {
		for (const [rule, a, b, msg] of CROSS) {
			const merged = { ...(current[rule] ?? {}), ...(values[rule] ?? {}) };
			if (merged[a] !== undefined && merged[b] !== undefined && merged[a] >= merged[b]) {
				errors[`${rule}.${a}`] = msg;
				errors[`${rule}.${b}`] = msg;
			}
		}
	}
	return { values, errors };
}

export function validateFuel(
	litresText: string,
	kmText: string,
	lastOdometer: number | null
): { litres: number; odometer_km: number; errors: FieldErrors } {
	const errors: FieldErrors = {};
	const litres = parseNum(litresText);
	const km = parseNum(kmText);
	if (litres === null) errors.litres = 'Συμπλήρωσε τα λίτρα.';
	else if (litres <= 0 || litres > FUEL_MAX_L) errors.litres = `Τα λίτρα πρέπει να είναι 0–${FUEL_MAX_L} (ρεζερβουάρ ~50 l).`;
	if (km === null) errors.odometer_km = 'Συμπλήρωσε τα χιλιόμετρα.';
	else if (km < ODOMETER_MIN_KM || km > 2_000_000) errors.odometer_km = 'Βάλε την ένδειξη του οδόμετρου σε km.';
	else if (lastOdometer !== null && km <= lastOdometer)
		errors.odometer_km = `Το οδόμετρο πρέπει να είναι πάνω από το προηγούμενο (${fmt(lastOdometer)} km).`;
	return { litres: litres ?? NaN, odometer_km: km ?? NaN, errors };
}

/** The api's 422 body ({detail: [{field, message}]}) as FieldErrors. */
export function serverErrors(body: unknown): FieldErrors {
	const out: FieldErrors = {};
	const d = (body as { detail?: unknown })?.detail;
	if (Array.isArray(d)) for (const e of d) if (e && typeof e.message === 'string') out[String(e.field ?? '')] = e.message;
	return out;
}
