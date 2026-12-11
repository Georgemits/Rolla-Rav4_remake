import assert from 'node:assert/strict';
import { test } from 'node:test';
import { piLines, serverLines, worst } from './system.ts';
import type { SystemDevice, SystemInfo } from './types.ts';

const NOW = 1_765_380_000_000;
const MIN = 60_000;

function info(over: Partial<SystemInfo> = {}): SystemInfo {
	return {
		version: '0.5.0',
		now: NOW,
		host: {
			at: NOW - 3 * MIN,
			version: '0.5.0',
			checks: [
				{ level: 'ok', name: 'Tailscale', detail: '100.64.0.9 = TS_BIND_IP', fix: '' },
				{ level: 'fail', name: 'worker', detail: 'exited', fix: 'make logs S=worker, then make up' }
			]
		},
		host_missing: null,
		worker_last_pass: NOW - 10_000,
		devices: [],
		events: [],
		...over
	};
}

function pi(over: Partial<SystemDevice> = {}): SystemDevice {
	return {
		name: 'mikethefreak-pi',
		sw: '0.5.0',
		last_seen: NOW - 2 * MIN,
		status_at: NOW - MIN,
		status: {
			at: NOW - MIN,
			sw: '0.5.0',
			problems: [],
			obd: { link: 'connected', mode: 'bluetooth', adapter: 'ELM327 v1.5' },
			buffer: { depth: 12, waiting_for_clock: 0, dropped: 0 },
			upload: { last_ok: NOW - MIN, quarantined: 0 },
			clock_synced: true
		},
		...over
	};
}

test('server: fresh report, its checks with the fix as a server command, the worker', () => {
	const l = serverLines(info());
	assert.deepEqual(l[0], { status: 'ok', name: 'Έλεγχος του server', detail: 'Τελευταίος πριν 3 λεπτά', value: 'v0.5.0' });
	assert.equal(l[1].status, 'ok');
	assert.deepEqual(l[2], {
		status: 'crit',
		name: 'worker',
		detail: 'exited → στον server: make logs S=worker, then make up',
		value: ''
	});
	assert.deepEqual(l[3], { status: 'ok', name: 'Επεξεργασία διαδρομών', detail: 'Τελευταίος κύκλος πριν 10 s', value: '' });
	assert.equal(worst(l), 'crit');
});

test('server: no report, unreadable report, stale report, stalled worker', () => {
	assert.match(serverLines(info({ host: null, host_missing: 'missing' }))[0].detail, /make init/);
	assert.match(serverLines(info({ host: null, host_missing: 'unreadable' }))[0].detail, /make doctor/);
	const stale = serverLines(info({ host: { at: NOW - 40 * MIN, version: '0.5.0', checks: [] } }));
	assert.equal(stale[0].status, 'warn');
	assert.match(stale[0].detail, /mtf-doctor\.timer/);
	const w = serverLines(info({ worker_last_pass: NOW - 10 * MIN })).at(-1)!;
	assert.equal(w.status, 'crit');
	assert.match(w.detail, /πριν 10 λεπτά → στον server: make logs S=worker/);
	assert.equal(serverLines(info({ worker_last_pass: null })).at(-1)!.status, 'warn');
});

test('pi: healthy report', () => {
	const l = piLines(pi(), NOW, '0.5.0');
	assert.deepEqual(
		l.map((x) => [x.name, x.status]),
		[
			['Δεδομένα', 'ok'],
			['Αναφορά', 'muted'],
			['Αντάπτορας OBD', 'ok'],
			['Ρολόι', 'ok'],
			['Buffer', 'ok'],
			['Προβλήματα', 'ok']
		]
	);
	assert.equal(l[4].detail, '12 δείγματα περιμένουν αποστολή');
	assert.equal(l[2].detail, 'Συνδεδεμένος · ELM327 v1.5');
	assert.equal(worst(l), 'ok');
});

test('pi: problems, lost samples, no ECU, old version', () => {
	const p = pi();
	p.status = {
		...p.status!,
		sw: '0.4.9',
		problems: ['OBD link is no-ecu', 'clock not synced yet'],
		obd: { link: 'no-ecu' },
		buffer: { depth: 5, dropped: 40 },
		upload: { quarantined: 3 },
		clock_synced: false
	};
	const l = piLines(p, NOW, '0.5.0');
	const by = Object.fromEntries(l.map((x) => [x.name, x]));
	assert.equal(by['Αντάπτορας OBD'].detail, 'Ο αντάπτορας απαντά, η ECU όχι (κλειδί στο ON;)');
	assert.equal(by['Ρολόι'].status, 'warn');
	assert.equal(by['Buffer'].status, 'crit');
	assert.match(by['Απορρίφθηκαν'].detail, /^3 δείγματα/);
	assert.equal(by['Προβλήματα'].detail, 'OBD link is no-ecu · clock not synced yet');
	assert.match(by['Έκδοση'].detail, /make deploy-node/);
	assert.equal(worst(l), 'crit');
});

test('pi: never sent, and an older Pi without status', () => {
	const l = piLines(pi({ last_seen: null, status: null, status_at: null }), NOW, '0.5.0');
	assert.deepEqual(
		l.map((x) => x.status),
		['warn', 'muted']
	);
	assert.match(l[1].detail, /0\.5\.0/);
});
