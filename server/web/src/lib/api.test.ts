import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { ApiError, explain, reachable, trips } from './api.ts';

const realFetch = globalThis.fetch;
afterEach(() => {
	globalThis.fetch = realFetch;
});
function respond(status: number, body: unknown = {}) {
	globalThis.fetch = (async () => new Response(JSON.stringify(body), { status })) as typeof fetch;
}

test('502/504 from Caddy (api container down) count as "server unreachable"', async () => {
	for (const status of [502, 504]) {
		respond(status);
		const e = await trips().catch((x) => x);
		assert.ok(e instanceof ApiError && e.status === null, String(status));
		assert.equal(explain(e), 'Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;');
		assert.equal(await reachable(), false);
	}
});

test('a network failure is "unreachable"; other errors keep their status and are still reachable', async () => {
	globalThis.fetch = (async () => {
		throw new TypeError('Failed to fetch');
	}) as typeof fetch;
	assert.equal(explain(await trips().catch((x) => x)), 'Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;');
	respond(500);
	const e = await trips().catch((x) => x);
	assert.ok(e instanceof ApiError && e.status === 500);
	assert.match(explain(e), /σφάλμα \(500\)/);
	assert.equal(await reachable(), true); // the server answered: no offline banner
	respond(404);
	assert.equal(explain(await trips().catch((x) => x)), 'Δεν βρέθηκε.');
	respond(200, { trips: [{ id: 1 }] });
	assert.deepEqual(await trips(), [{ id: 1 }]);
});
