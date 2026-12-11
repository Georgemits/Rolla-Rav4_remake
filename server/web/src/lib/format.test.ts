import assert from 'node:assert/strict';
import { test } from 'node:test';
import { duration, liveLabel, num, tripDate } from './format.ts';

test('num', () => {
	assert.equal(num(14.06, 1), '14.1');
	assert.equal(num(null), '–');
	assert.equal(num(Number.NaN), '–');
});

test('duration', () => {
	assert.equal(duration(0), '0:00');
	assert.equal(duration(65), '1:05');
	assert.equal(duration(3725), '1:02:05');
});

test('liveLabel', () => {
	assert.equal(liveLabel(null, false), 'Αναμονή για δεδομένα');
	assert.equal(liveLabel(0.4, true), 'Live · μόλις τώρα');
	assert.equal(liveLabel(4, true), 'Live · πριν 4 s');
	assert.equal(liveLabel(600, false), 'Offline · πριν 10 λεπτά');
	assert.equal(liveLabel(3 * 86400, false), 'Offline · πριν 3 μέρες');
});

test('tripDate is Greek', () => {
	const ms = new Date(2026, 11, 10, 18, 42).getTime();
	assert.equal(tripDate(ms), 'Πέμ 10 Δεκ, 18:42');
});
