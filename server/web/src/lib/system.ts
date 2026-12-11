/** Υγεία → Σύστημα (D-027): turns GET /api/system into Greek check lines. Pure; tested in system.test.ts.
 * Read-only by design: every fix it names is a command on the server, never a button here. */
import { ago } from './format.ts';
import type { HostCheck, SystemDevice, SystemInfo } from './types.ts';

/** Same shape as CheckList's Check (a .svelte type cannot be imported by the unit tests). */
export type Line = { status: 'ok' | 'warn' | 'crit' | 'muted'; name: string; detail: string; value: string };

const REPORT_STALE_S = 15 * 60; // the timer runs every 5 min
const WORKER_STALE_S = 120; // a pass every 15 s
const LEVEL: Record<HostCheck['level'], Line['status']> = { ok: 'ok', warn: 'warn', fail: 'crit' };

const LINK: Record<string, [Line['status'], string]> = {
	connected: ['ok', 'Συνδεδεμένος'],
	pairing: ['warn', 'Δεν έχει γίνει ακόμα σύζευξη (αντάπτορας στην πρίζα, κλειδί στο ON;)'],
	'no-ecu': ['warn', 'Ο αντάπτορας απαντά, η ECU όχι (κλειδί στο ON;)'],
	reconnecting: ['warn', 'Χάθηκε, ξανασυνδέεται'],
	starting: ['muted', 'Ξεκινάει']
};

export function serverLines(s: SystemInfo): Line[] {
	const out: Line[] = [];
	if (!s.host) {
		out.push({
			status: 'warn',
			name: 'Έλεγχος του server',
			detail:
				s.host_missing === 'unreadable'
					? 'Η αναφορά δεν διαβάζεται. Στον server: make doctor'
					: 'Δεν υπάρχει ακόμα αναφορά. Στον server: make init (εγκαθιστά τον έλεγχο κάθε 5 λεπτά)',
			value: ''
		});
	} else {
		const age = (s.now - s.host.at) / 1000;
		out.push(
			age > REPORT_STALE_S
				? {
						status: 'warn',
						name: 'Έλεγχος του server',
						detail: `Τελευταίος ${ago(age)}: σταμάτησε; Στον server: systemctl status mtf-doctor.timer`,
						value: ''
					}
				: { status: 'ok', name: 'Έλεγχος του server', detail: `Τελευταίος ${ago(age)}`, value: `v${s.host.version}` }
		);
		for (const c of s.host.checks) {
			const fix = c.fix && c.level !== 'ok' ? ` → στον server: ${c.fix}` : '';
			out.push({ status: LEVEL[c.level] ?? 'warn', name: c.name, detail: c.detail + fix, value: '' });
		}
	}
	const w = s.worker_last_pass === null ? null : (s.now - s.worker_last_pass) / 1000;
	out.push(
		w === null
			? { status: 'warn', name: 'Επεξεργασία διαδρομών', detail: 'Δεν έχει ολοκληρώσει ακόμα κύκλο', value: '' }
			: w > WORKER_STALE_S
				? { status: 'crit', name: 'Επεξεργασία διαδρομών', detail: `Τελευταίος κύκλος ${ago(w)} → στον server: make logs S=worker`, value: '' }
				: { status: 'ok', name: 'Επεξεργασία διαδρομών', detail: `Τελευταίος κύκλος ${ago(w)}`, value: '' }
	);
	return out;
}

export function piLines(d: SystemDevice, now: number, serverVersion: string): Line[] {
	const out: Line[] = [];
	const seen = d.last_seen === null ? null : (now - d.last_seen) / 1000;
	out.push(
		seen === null
			? { status: 'warn', name: 'Δεδομένα', detail: 'Δεν έχει στείλει ακόμα', value: '' }
			: {
					status: seen > 7 * 86400 ? 'warn' : 'ok',
					name: 'Δεδομένα',
					detail: `Τελευταία αποστολή ${ago(seen)}`,
					value: d.sw ? `v${d.sw}` : ''
				}
	);
	const st = d.status;
	if (!st) {
		out.push({
			status: 'muted',
			name: 'Κατάσταση',
			detail: 'Αυτό το Pi δεν στέλνει κατάσταση (θέλει 0.5.0 ή νεότερο → στον server: make deploy-node)',
			value: ''
		});
		return out;
	}
	if (d.status_at !== null) {
		out.push({
			status: 'muted',
			name: 'Αναφορά',
			detail: `Η τελευταία κατάσταση που έστειλε, ${ago((now - d.status_at) / 1000)}`,
			value: ''
		});
	}
	const link = st.obd?.link ?? '';
	const [ls, lt] = LINK[link] ?? ['warn', link || 'άγνωστο'];
	// the adapter's name in the text, not the value column: a long name would overflow a phone screen
	const adapter = st.obd?.adapter ? ` · ${st.obd.adapter}` : '';
	out.push({ status: ls, name: 'Αντάπτορας OBD', detail: lt + adapter, value: '' });
	out.push(
		st.clock_synced === false
			? { status: 'warn', name: 'Ρολόι', detail: 'Δεν έχει συγχρονιστεί ακόμα (τα δείγματα κρατιούνται)', value: '' }
			: { status: 'ok', name: 'Ρολόι', detail: 'Συγχρονισμένο', value: '' }
	);
	const b = st.buffer ?? {};
	const dropped = b.dropped ?? 0;
	out.push(
		dropped > 0
			? { status: 'crit', name: 'Buffer', detail: `Χάθηκαν ${dropped} δείγματα: γέμισε`, value: '' }
			: { status: 'ok', name: 'Buffer', detail: `${b.depth ?? 0} δείγματα περιμένουν αποστολή`, value: '' }
	);
	if ((st.upload?.quarantined ?? 0) > 0) {
		out.push({
			status: 'warn',
			name: 'Απορρίφθηκαν',
			detail: `${st.upload?.quarantined} δείγματα δεν τα δέχτηκε ο server (δες τα πρόσφατα σφάλματα)`,
			value: ''
		});
	}
	out.push(
		st.problems.length
			? { status: 'warn', name: 'Προβλήματα', detail: st.problems.join(' · '), value: `${st.problems.length}` }
			: { status: 'ok', name: 'Προβλήματα', detail: 'Κανένα', value: '' }
	);
	if (st.sw && st.sw !== serverVersion) {
		out.push({
			status: 'warn',
			name: 'Έκδοση',
			detail: `Pi ${st.sw}, server ${serverVersion} → στον server: make deploy-node`,
			value: ''
		});
	}
	return out;
}

/** Worst status first in a summary: crit > warn > ok; muted lines do not count. */
export function worst(lines: Line[]): Line['status'] {
	for (const s of ['crit', 'warn'] as const) if (lines.some((l) => l.status === s)) return s;
	return 'ok';
}
