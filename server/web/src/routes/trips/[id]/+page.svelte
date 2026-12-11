<script lang="ts">
	import { page } from '$app/state';
	import { evaluation, explain, trip, tripSamples } from '#lib/api.ts';
	import CheckList, { type Check } from '#lib/components/CheckList.svelte';
	import TripChart from '#lib/components/TripChart.svelte';
	import { num, STATUS_BADGE, tripDate } from '#lib/format.ts';
	import { describe } from '#lib/rules.ts';
	import type { Evaluation, Trip, TripSamples } from '#lib/types.ts';

	let t = $state<Trip | null>(null);
	let samples = $state<TripSamples | null>(null);
	let evalRows = $state<Evaluation | null>(null);
	let error = $state<string | null>(null);

	const LEVEL: Record<string, Check['status']> = { ok: 'ok', warning: 'warn', critical: 'crit' };

	async function load(id: number) {
		error = null;
		t = null;
		samples = null;
		evalRows = null;
		try {
			const tr = await trip(id);
			t = tr;
			[samples, evalRows] = await Promise.all([tripSamples(tr), evaluation(tr)]);
		} catch (e) {
			error = explain(e);
		}
	}
	$effect(() => {
		load(Number(page.params.id));
	});

	const checks = $derived<Check[]>(
		describe(evalRows?.rules ?? []).map((d) => ({
			status: LEVEL[d.status] ?? 'muted',
			name: d.name,
			detail: d.text,
			value: d.value
		}))
	);
</script>

<section class="view" aria-label="Διαδρομή">
	<a class="back" href="/trips">‹ Διαδρομές</a>
	{#if error}
		<div class="card empty" role="alert">{error}</div>
	{:else if t}
		<div class="card">
			<div style="display:flex;justify-content:space-between;align-items:center;gap:10px">
				<div>
					<div style="font-weight:650;font-size:17px" data-testid="trip-title">Διαδρομή #{t.id}</div>
					<div style="color:var(--muted);font-size:12px;margin-top:3px">{tripDate(t.start_ts)}</div>
				</div>
				<span class="badge {STATUS_BADGE[t.status][0]}">{STATUS_BADGE[t.status][1]}</span>
			</div>
			<div class="stats">
				<div class="stat"><div class="k">Απόσταση</div><div class="v">{num(t.km, 1)} km</div></div>
				<div class="stat"><div class="k">Διάρκεια</div><div class="v">{num(t.minutes)}′</div></div>
				<div class="stat"><div class="k">Κατανάλωση</div><div class="v">{num(t.l_per_100km_est, 1)} l</div></div>
				<div class="stat"><div class="k">Μέση</div><div class="v">{num(t.avg_kph)} km/h</div></div>
				<div class="stat"><div class="k">Μέγιστη</div><div class="v">{num(t.max_kph)} km/h</div></div>
				<div class="stat"><div class="k">Ρελαντί</div><div class="v">{num(t.idle_minutes)}′</div></div>
			</div>
		</div>
		<h2>Ταχύτητα και στροφές</h2>
		<div class="card chart">
			{#if samples && samples.ts.length > 1}
				<TripChart ts={samples.ts} kph={samples.kph as (number | null)[]} rpm={samples.rpm as (number | null)[]} />
			{:else if samples}
				<div class="empty">Λίγα δεδομένα για γράφημα.</div>
			{:else}
				<div class="empty">Φόρτωση…</div>
			{/if}
		</div>
		<h2>Αξιολόγηση</h2>
		<div class="card" data-testid="evaluation">
			{#if checks.length}
				<CheckList {checks} />
			{:else}
				<div class="empty">Η αξιολόγηση της διαδρομής δεν είναι ακόμα διαθέσιμη.</div>
			{/if}
		</div>
	{:else}
		<div class="empty">Φόρτωση…</div>
	{/if}
</section>
