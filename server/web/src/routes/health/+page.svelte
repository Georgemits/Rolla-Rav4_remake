<script lang="ts">
	import { explain, system, vehicleHealth } from '#lib/api.ts';
	import CheckList, { type Check } from '#lib/components/CheckList.svelte';
	import { tripDate } from '#lib/format.ts';
	import { describe } from '#lib/rules.ts';
	import { piLines, serverLines } from '#lib/system.ts';
	import type { SystemInfo, VehicleHealth } from '#lib/types.ts';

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

	// Σύστημα (D-027): read-only, loaded on its own so one failing request never hides the other
	let sys = $state<SystemInfo | null>(null);
	let sysError = $state<string | null>(null);
	$effect(() => {
		system()
			.then((s) => (sys = s))
			.catch((e) => (sysError = explain(e)));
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

	<h2>Σύστημα</h2>
	{#if sysError}
		<div class="card empty" data-testid="system-error">{sysError}</div>
	{:else if !sys}
		<div class="empty">Φόρτωση…</div>
	{:else}
		<div class="card" data-testid="system-server">
			<div class="hint" style="margin:0 0 4px">Server</div>
			<CheckList checks={serverLines(sys)} />
		</div>
		{#each sys.devices as d (d.name)}
			<div class="card" data-testid="system-pi">
				<div class="hint" style="margin:0 0 4px">Pi · {d.name}</div>
				<CheckList checks={piLines(d, sys.now, sys.version)} />
			</div>
		{:else}
			<div class="card empty">Δεν υπάρχει ακόμα Pi. Στον server: make card</div>
		{/each}
		<div class="card" data-testid="system-events">
			{#if sys.events.length}
				<details>
					<summary>Πρόσφατα σφάλματα ({sys.events.length})</summary>
					{#each sys.events as e (e.at + e.message)}
						<div class="check">
							<span class="sd" style="background:var(--{e.level === 'error' ? 'crit' : 'warn'})"></span>
							<div>
								<div class="n event">{e.message}</div>
								<div class="d">
									{tripDate(e.last_at)} · {e.source}{e.count > 1 ? ` · ${e.count} φορές` : ''}
								</div>
							</div>
						</div>
					{/each}
				</details>
			{:else}
				<div class="check">
					<span class="sd" style="background:var(--ok)"></span>
					<div><div class="n">Κανένα πρόσφατο σφάλμα</div></div>
				</div>
			{/if}
		</div>
		<div class="hint">
			Μόνο για ανάγνωση. Ό,τι χρειάζεται διόρθωση γίνεται στον server: <code>make doctor</code> δείχνει τα ίδια
			αναλυτικά.
		</div>
	{/if}
</section>
