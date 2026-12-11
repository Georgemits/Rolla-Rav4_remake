import assert from 'node:assert/strict';
import { test } from 'node:test';
import { describe, RULES } from './rules.ts';

test('every rule of the worker has a Greek name (keys as in rules.default.yaml)', () => {
	assert.deepEqual(RULES.map((r) => r.key).sort(), [
		'charging', 'coolant_max', 'dtc_present', 'fuel_trim', 'idle_stability', 'sensor_stuck', 'warmup_time'
	]);
});

test('describe: order, units, DTC codes, stuck sensors, unknown', () => {
	const out = describe([
		{ rule: 'dtc_present', value: 1, status: 'critical', detail: { codes: ['P0171'] } },
		{ rule: 'coolant_max', value: 113.4, status: 'critical', detail: {} },
		{ rule: 'warmup_time', value: 9.2, status: 'ok', detail: {} },
		{ rule: 'sensor_stuck', value: 1, status: 'warning', detail: { stuck: ['map_kpa'], out_of_range: {} } },
		{ rule: 'charging', value: null, status: 'unknown', detail: { reason: 'x' } },
		{ rule: 'nonsense', value: 1, status: 'ok', detail: {} }
	]);
	assert.deepEqual(
		out.map((o) => [o.key, o.value, o.text]),
		[
			['coolant_max', '113 °C', 'Εκτός ορίων'],
			['warmup_time', '9′', 'Εντός ορίων'],
			['charging', '–', 'Χωρίς αρκετά δεδομένα'],
			['sensor_stuck', 'map_kpa', 'Εκτός ορίων, παρακολούθηση'],
			['dtc_present', 'P0171', 'Εκτός ορίων']
		]
	);
});
