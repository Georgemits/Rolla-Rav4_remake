/** The rules engine's rules (server/worker/rules.default.yaml): Greek names and how to show a value. */
import { num } from './format.ts';

export type RuleResult = { rule: string; value: number | null; status: string; detail: unknown };

export const RULES: { key: string; name: string; unit: string; digits: number }[] = [
	{ key: 'coolant_max', name: 'Θερμοκρασία ψυκτικού', unit: '°C', digits: 0 },
	{ key: 'warmup_time', name: 'Χρόνος ζεστάματος', unit: '′', digits: 0 },
	{ key: 'fuel_trim', name: 'Fuel trims', unit: '%', digits: 1 },
	{ key: 'idle_stability', name: 'Σταθερότητα ρελαντί', unit: 'rpm', digits: 0 },
	{ key: 'charging', name: 'Φόρτιση', unit: 'V', digits: 1 },
	{ key: 'sensor_stuck', name: 'Αισθητήρες', unit: '', digits: 0 },
	{ key: 'dtc_present', name: 'Κωδικοί βλάβης', unit: '', digits: 0 }
];

const STATUS_TEXT: Record<string, string> = {
	ok: 'Εντός ορίων',
	warning: 'Εκτός ορίων, παρακολούθηση',
	critical: 'Εκτός ορίων',
	unknown: 'Χωρίς αρκετά δεδομένα'
};

type Detail = { codes?: string[]; stuck?: string[]; out_of_range?: Record<string, number>; reason?: string };

/** One line per rule, in RULES order; rules the server did not report are left out. */
export function describe(results: RuleResult[]) {
	const by = new Map(results.map((r) => [r.rule, r]));
	return RULES.filter((d) => by.has(d.key)).map((d) => {
		const r = by.get(d.key)!;
		const det = (r.detail ?? {}) as Detail;
		let value = r.value === null ? '–' : `${num(r.value, d.digits)}${d.unit ? ' ' + d.unit : ''}`.replace(' ′', '′');
		if (d.key === 'dtc_present') value = det.codes?.length ? det.codes.join(', ') : 'κανένας';
		if (d.key === 'sensor_stuck') {
			const bad = [...(det.stuck ?? []), ...Object.keys(det.out_of_range ?? {})];
			value = r.status === 'unknown' ? '–' : bad.length ? bad.join(', ') : 'εντάξει';
		}
		return { key: d.key, name: d.name, status: r.status, text: STATUS_TEXT[r.status] ?? r.status, value };
	});
}
