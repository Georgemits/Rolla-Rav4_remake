<script lang="ts">
	import { explain, trips } from '#lib/api.ts';
	import { num, STATUS_BADGE, tripDate } from '#lib/format.ts';
	import type { Trip } from '#lib/types.ts';
	import { onMount } from 'svelte';

	let list = $state<Trip[] | null>(null);
	let error = $state<string | null>(null);

	async function load() {
		error = null;
		try {
			list = await trips();
		} catch (e) {
			error = explain(e);
		}
	}
	onMount(load);
</script>

<section class="view" aria-label="Διαδρομές">
	<h2>Πρόσφατες διαδρομές</h2>
	{#if error}
		<div class="card empty" role="alert">{error}<br /><button class="btn ghost" onclick={load}>Δοκίμασε ξανά</button></div>
	{:else if list === null}
		<div class="empty">Φόρτωση…</div>
	{:else if list.length === 0}
		<div class="card empty" data-testid="no-trips">Δεν υπάρχουν ακόμα διαδρομές. Η πρώτη εμφανίζεται εδώ μετά την πρώτη οδήγηση.</div>
	{:else}
		<div class="list" data-testid="trip-list">
			{#each list as t (t.id)}
				<a class="row" href="/trips/{t.id}" data-testid="trip-row">
					<div class="main">
						<div class="title">{tripDate(t.start_ts)}{#if t.open}&nbsp;· σε εξέλιξη{/if}</div>
						<div class="sub">{num(t.km, 1)} km · {num(t.minutes)}′ · {num(t.l_per_100km_est, 1)} l/100km</div>
					</div>
					<span class="badge {STATUS_BADGE[t.status][0]}">{STATUS_BADGE[t.status][1]}</span><span class="chev">›</span>
				</a>
			{/each}
		</div>
	{/if}
</section>
