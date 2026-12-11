import assert from 'node:assert/strict';
import { test } from 'node:test';
import { accentById, ACCENTS, DEFAULT_ACCENT, loadAccent, saveAccent, STORAGE_KEY } from './theme.ts';

function memory(): Storage & { data: Map<string, string> } {
	const data = new Map<string, string>();
	return {
		data,
		getItem: (k: string) => data.get(k) ?? null,
		setItem: (k: string, v: string) => void data.set(k, v)
	} as Storage & { data: Map<string, string> };
}

const broken = {
	getItem: () => {
		throw new Error('SecurityError');
	},
	setItem: () => {
		throw new Error('QuotaExceededError');
	}
};

test('the default accent is the original purple of the UI mockup', () => {
	assert.equal(DEFAULT_ACCENT, 'purple');
	assert.equal(accentById(null).color, '#b07cff');
	assert.equal(accentById('no-such-colour').id, 'purple');
});

test('accent ids and colours are unique and valid hex', () => {
	assert.equal(new Set(ACCENTS.map((a) => a.id)).size, ACCENTS.length);
	assert.equal(new Set(ACCENTS.map((a) => a.color)).size, ACCENTS.length);
	for (const a of ACCENTS) assert.match(a.color, /^#[0-9a-f]{6}$/);
});

// WCAG relative luminance: the button text #1a0b2e sits on the accent, the accent sits on --bg #0e0b14
function lum(hex: string): number {
	const [r, g, b] = [1, 3, 5].map((i) => {
		const c = parseInt(hex.slice(i, i + 2), 16) / 255;
		return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
	});
	return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
const contrast = (a: string, b: string) => {
	const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
	return (x + 0.05) / (y + 0.05);
};

test('every accent is readable: button text on it and it on the background (WCAG AA, 4.5:1)', () => {
	for (const a of ACCENTS) {
		assert.ok(contrast(a.color, '#1a0b2e') >= 4.5, `${a.id} vs button text: ${contrast(a.color, '#1a0b2e')}`);
		assert.ok(contrast(a.color, '#0e0b14') >= 4.5, `${a.id} vs background: ${contrast(a.color, '#0e0b14')}`);
	}
});

test('save then load round-trips through storage', () => {
	const s = memory();
	assert.equal(loadAccent(s).id, 'purple');
	assert.equal(saveAccent(s, 'teal').id, 'teal');
	assert.equal(s.data.get(STORAGE_KEY), 'teal');
	assert.equal(loadAccent(s).color, '#39c5bb');
});

test('an unknown id is never stored; a tampered value loads as the default', () => {
	const s = memory();
	assert.equal(saveAccent(s, 'javascript:alert(1)').id, 'purple');
	assert.equal(s.data.get(STORAGE_KEY), 'purple');
	s.data.set(STORAGE_KEY, 'red;}body{display:none');
	assert.equal(loadAccent(s).id, 'purple');
});

test('blocked or missing storage does not throw', () => {
	assert.equal(loadAccent(broken).id, 'purple');
	assert.equal(saveAccent(broken, 'pink').id, 'pink');
	assert.equal(loadAccent(undefined).id, 'purple');
});

test('app.html applies the same accents before the first paint', async () => {
	const { readFile } = await import('node:fs/promises');
	const html = await readFile(new URL('../app.html', import.meta.url), 'utf8');
	const m = html.match(/var ACCENTS = (\{[^}]*\});/);
	assert.ok(m, 'accent map not found in app.html');
	const map = JSON.parse(m[1].replace(/'/g, '"').replace(/(\w+):/g, '"$1":'));
	assert.deepEqual(map, Object.fromEntries(ACCENTS.map((a) => [a.id, a.color])));
	assert.match(html, new RegExp(`localStorage\\.getItem\\('${STORAGE_KEY.replace('.', '\\.')}'\\)`));
});
