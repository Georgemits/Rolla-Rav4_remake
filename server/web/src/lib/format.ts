/** Greek formatting helpers (pure; unit-tested in format.test.ts). */
const DAYS = ['Κυρ', 'Δευ', 'Τρί', 'Τετ', 'Πέμ', 'Παρ', 'Σάβ'];
const MONTHS = ['Ιαν', 'Φεβ', 'Μαρ', 'Απρ', 'Μαΐ', 'Ιουν', 'Ιουλ', 'Αυγ', 'Σεπ', 'Οκτ', 'Νοε', 'Δεκ'];

export function tripDate(ms: number): string {
	const d = new Date(ms);
	const hh = String(d.getHours()).padStart(2, '0');
	const mm = String(d.getMinutes()).padStart(2, '0');
	return `${DAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}, ${hh}:${mm}`;
}

export function num(v: number | null | undefined, digits = 0, dash = '–'): string {
	if (v === null || v === undefined || !Number.isFinite(v)) return dash;
	return v.toFixed(digits);
}

export function duration(seconds: number): string {
	const s = Math.max(0, Math.floor(seconds));
	const h = Math.floor(s / 3600);
	const m = Math.floor((s % 3600) / 60);
	const r = String(s % 60).padStart(2, '0');
	return h ? `${h}:${String(m).padStart(2, '0')}:${r}` : `${m}:${r}`;
}

/** "μόλις τώρα" / "πριν 4 s" / "πριν 3 λεπτά" / "πριν 5 ώρες" / "πριν 2 μέρες" — age in seconds. */
export function ago(ageS: number): string {
	const a = Math.max(0, Math.round(ageS));
	if (a <= 1) return 'μόλις τώρα';
	if (a < 120) return `πριν ${a} s`;
	if (a < 7200) return `πριν ${Math.round(a / 60)} λεπτά`;
	if (a < 172800) return `πριν ${Math.round(a / 3600)} ώρες`;
	return `πριν ${Math.round(a / 86400)} μέρες`;
}

/** "Live · μόλις τώρα" / "Live · πριν 4 s" / "Offline · πριν 3 λεπτά" — age in seconds. */
export function liveLabel(ageS: number | null, live: boolean): string {
	if (ageS === null) return 'Αναμονή για δεδομένα';
	return `${live ? 'Live' : 'Offline'} · ${ago(ageS)}`;
}

export const STATUS_BADGE: Record<string, [string, string]> = {
	ok: ['b-ok', 'OK'],
	warning: ['b-warn', 'Προσοχή'],
	critical: ['b-crit', 'Κρίσιμο'],
	unknown: ['b-muted', '—']
};
