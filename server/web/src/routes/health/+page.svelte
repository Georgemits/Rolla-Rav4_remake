<script lang="ts">
	import { explain, vehicleHealth } from '#lib/api.ts';
	import CheckList, { type Check } from '#lib/components/CheckList.svelte';
	import { tripDate } from '#lib/format.ts';
	import { describe } from '#lib/rules.ts';
	import type { VehicleHealth } from '#lib/types.ts';

	const WEEK = 7 * 86_400_000;
	const N_WEEKS = 8;
	const LEVEL: Record<string, Check['status']> = { ok: 'ok', warning: 'warn', critical: 'crit' };

	let h = $state<VehicleHealth | null>(null);
	let error = $state<string | null>(null);

	$effect(() => {
		vehicleHealth()
			.then((v) => (h = v))
			.catch((e) => (error = explain(e)));
	});

	// fuel_trim etc. for the last evaluated trip; DTCs have their own card below
	const checks = $derived<Check[]>(
		describe((h?.rules ?? []).filter((r) => r.rule !== 'dtc_present')).map((d) => ({
			status: LEVEL[d.status] ?? 'muted',
			name: d.name,
			detail: d.text,
			value: d.value
		}))
	);

	/** The last N weeks, oldest first; a week without warm idle data is an empty slot. */
	const bars = $derived.by(() => {
		const now = Date.now();
		return Array.from({ length: N_WEEKS }, (_, i) => {
			const ago = N_WEEKS - 1 - i;
			const w = h?.ltft_weekly.find((x) => Math.floor((now - x.week) / WEEK) === ago);
			return { label: ago === 0 ? 'τώρα' : `−${ago}εβ`, v: w ? w.ltft_pct : null };
		});
	});
	const scale = $derived(Math.max(12, ...bars.map((b) => Math.abs(b.v ?? 0))));
</script>

<section class="view" aria-label="Υγεία">
	{#if error}
		<div class="card empty" role="alert">{error}</div>
	{:else if !h}
		<div class="empty">Φόρτωση…</div>
	{:else}
		<h2>Έλεγχοι τελευταίας διαδρομής</h2>
		<div class="card" data-testid="health-checks">
			{#if h.trip && checks.length}
				<div class="hint" style="margin:0 0 4px">
					<a href="/trips/{h.trip.id}">Διαδρομή #{h.trip.id}</a> · {tripDate(h.trip.start_ts)}
				</div>
				<CheckList {checks} />
			{:else}
				<div class="empty">Δεν υπάρχει ακόμα αξιολογημένη διαδρομή.</div>
			{/if}
		</div>

		<h2>Κωδικοί βλάβης (DTC)</h2>
		<div class="card" data-testid="dtc">
			{#if h.dtc.active.length}
				{#each h.dtc.active as d (d.code)}
					<div class="check">
						<span class="sd" style="background:var(--crit)"></span>
						<div>
							<div class="n" style="font-family:var(--mono)">{d.code}</div>
							<div class="d">Ενεργός από {tripDate(d.since)}</div>
						</div>
					</div>
				{/each}
			{:else}
				<div class="check">
					<span class="sd" style="background:var(--ok)"></span>
					<div>
						<div class="n">Κανένας ενεργός κωδικός</div>
						<div class="d">
							{h.dtc.checked_ts ? `Τελευταίος έλεγχος: ${tripDate(h.dtc.checked_ts)}` : 'Δεν έχει γίνει ακόμα έλεγχος.'}
						</div>
					</div>
				</div>
			{/if}
		</div>

		<h2>Long-term fuel trim ανά εβδομάδα</h2>
		<div class="card" data-testid="ltft">
			<div class="bars">
				{#each bars as b, i (i)}
					<div
						class={b.v !== null && b.v < 0 ? 'neg' : ''}
						style="height:{b.v === null ? 0 : (Math.abs(b.v) / scale) * 100}%"
						title={b.v === null ? 'χωρίς δεδομένα' : `${b.v}%`}
						data-value={b.v ?? ''}
					></div>
				{/each}
			</div>
			<div class="barlabels">
				{#each bars as b, i (i)}<span>{b.label}</span>{/each}
			</div>
			<div class="hint">Μέσο LTFT στο ρελαντί. Σταθερά πάνω από +10% συνήθως σημαίνει διαρροή αέρα.</div>
		</div>
	{/if}
</section>
