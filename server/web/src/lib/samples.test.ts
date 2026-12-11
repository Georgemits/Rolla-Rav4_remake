import assert from 'node:assert/strict';
import { test } from 'node:test';
import { TRIP_GAP_MS, TripMeter, withoutNulls } from './samples.ts';
import type { Sample } from './types.ts';

test('withoutNulls drops the fields a sample did not carry, keeps zeros', () => {
	const s = { ts: 5, rpm: 0, kph: null, coolant_c: 88 } as unknown as Sample;
	assert.deepEqual(withoutNulls(s), { ts: 5, rpm: 0, coolant_c: 88 });
	// merged over the previous values, slow PIDs carry forward instead of becoming null
	assert.deepEqual({ ...{ ts: 1, kph: 40, coolant_c: 87 }, ...withoutNulls(s) }, { ts: 5, rpm: 0, kph: 40, coolant_c: 88 });
});

test('TripMeter: duration and km from samples; duplicates ignored; a long gap starts a new trip', () => {
	const m = new TripMeter();
	const t0 = 1_800_000_000_000;
	assert.equal(m.add({ ts: t0, kph: 0 }), true);
	assert.equal(m.start, t0);
	for (let i = 1; i <= 3600; i++) m.add({ ts: t0 + i * 1000, kph: 60 }); // one hour at 60 km/h
	assert.ok(Math.abs(m.km - 60) < 1e-6, String(m.km));
	assert.equal(m.add({ ts: t0 + 1000, kph: 200 }), false); // older frame
	assert.ok(Math.abs(m.km - 60) < 1e-6);
	const later = t0 + 3600_000 + TRIP_GAP_MS + 1;
	m.add({ ts: later, kph: 30 });
	assert.equal(m.start, later);
	assert.equal(m.km, 0);
});
