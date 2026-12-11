import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseNum, serverErrors, validateFuel, validateRules, type Limits } from './forms.ts';

const LIMITS: Limits = {
	coolant_max: {
		warn_c: { min: 90, max: 125, label: 'Ψυκτικό, warning', unit: '°C' },
		crit_c: { min: 95, max: 130, label: 'Ψυκτικό, critical', unit: '°C' }
	},
	charging: {
		min_v: { min: 12, max: 14.5, label: 'Φόρτιση min', unit: 'V' },
		max_v: { min: 13.5, max: 15.5, label: 'Φόρτιση max', unit: 'V' }
	}
};
const CURRENT = { coolant_max: { warn_c: 105, crit_c: 112 }, charging: { min_v: 13.5, max_v: 14.7 } };

test('parseNum accepts a decimal comma and rejects junk', () => {
	assert.equal(parseNum('13,5'), 13.5);
	assert.equal(parseNum(' 105 '), 105);
	for (const bad of ['', 'abc', '1e3', '12a', '1.2.3', '--1']) assert.equal(parseNum(bad), null, bad);
});

test('validateRules: ranges, numbers, cross checks against stored values', () => {
	assert.deepEqual(validateRules({ 'coolant_max.warn_c': '100' }, LIMITS, CURRENT), {
		values: { coolant_max: { warn_c: 100 } },
		errors: {}
	});
	assert.equal(
		validateRules({ 'coolant_max.warn_c': '140' }, LIMITS, CURRENT).errors['coolant_max.warn_c'],
		'Ψυκτικό, warning: πρέπει να είναι 90–125 °C.'
	);
	assert.match(validateRules({ 'coolant_max.warn_c': 'x' }, LIMITS, CURRENT).errors['coolant_max.warn_c'], /δώσε αριθμό/);
	const cross = validateRules({ 'charging.min_v': '14,2', 'charging.max_v': '14' }, LIMITS, CURRENT).errors;
	assert.deepEqual(Object.keys(cross).sort(), ['charging.max_v', 'charging.min_v']);
	// only warn typed, above the stored critical
	assert.match(validateRules({ 'coolant_max.warn_c': '115' }, LIMITS, CURRENT).errors['coolant_max.warn_c'], /critical/);
});

test('validateFuel', () => {
	assert.deepEqual(validateFuel('38,5', '214830', null), { litres: 38.5, odometer_km: 214830, errors: {} });
	assert.match(validateFuel('0', '214830', null).errors.litres, /0–60/);
	assert.match(validateFuel('70', '214830', null).errors.litres, /0–60/);
	assert.match(validateFuel('', '214830', null).errors.litres, /Συμπλήρωσε/);
	assert.match(validateFuel('30', '214', null).errors.odometer_km, /οδόμετρου/);
	assert.match(validateFuel('30', '214000', 214830).errors.odometer_km, /214830/);
});

test('serverErrors reads the api 422 body', () => {
	assert.deepEqual(serverErrors({ detail: [{ field: 'charging.min_v', message: 'x' }] }), { 'charging.min_v': 'x' });
	assert.deepEqual(serverErrors({ detail: 'nope' }), {});
	assert.deepEqual(serverErrors(null), {});
});
