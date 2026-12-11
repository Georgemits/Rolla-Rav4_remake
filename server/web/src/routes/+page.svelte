<script lang="ts">
	import Gauge from '#lib/components/Gauge.svelte';
	import MetricCard from '#lib/components/MetricCard.svelte';
	import { duration, num } from '#lib/format.ts';
	import { live } from '#lib/live.svelte.ts';

	const REDLINE = 6200; // rpm, 4ZZ-FE (red from 6.2); change it here (docs/CUSTOMIZE.md §3)
	type Level = 'ok' | 'warn' | 'crit';
	const METRICS: { key: keyof typeof live.values; label: string; unit: string; d: number; level?: (v: number) => Level }[] = [
		{ key: 'coolant_c', label: 'Ψυκτικό', unit: '°C', d: 0, level: (v) => (v > 112 ? 'crit' : v > 105 ? 'warn' : 'ok') },
		{ key: 'battery_v', label: 'Τάση', unit: 'V', d: 1, level: (v) => (v < 13.5 || v > 14.7 ? 'warn' : 'ok') },
		{ key: 'throttle_pct', label: 'Πεταλούδα', unit: '%', d: 0 },
		{ key: 'load_pct', label: 'Φορτίο', unit: '%', d: 0 },
		{ key: 'iat_c', label: 'Αέρας εισαγωγής', unit: '°C', d: 0 },
		{ key: 'map_kpa', label: 'MAP', unit: 'kPa', d: 0 },
		{ key: 'stft_pct', label: 'STFT', unit: '%', d: 1, level: (v) => (Math.abs(v) > 15 ? 'warn' : 'ok') },
		{ key: 'ltft_pct', label: 'LTFT', unit: '%', d: 1, level: (v) => (Math.abs(v) > 10 ? 'warn' : 'ok') }
	];

	function levelOf(m: (typeof METRICS)[number]): Level {
		const v = live.values[m.key];
		return typeof v === 'number' && m.level ? m.level(v) : 'ok';
	}
	const warnings = $derived(METRICS.filter((m) => levelOf(m) !== 'ok').map((m) => m.label));
	const tripS = $derived(live.tripStart !== null && live.lastTs !== null ? (live.lastTs - live.tripStart) / 1000 : 0);
</script>

<section class="view" aria-label="Live">
	<div class="hero">
		<Gauge value={live.values.rpm} max={7} split={7} scale={1000} unit="rpm" redFrom={REDLINE / 1000} label="Στροφές κινητήρα" />
		<Gauge value={live.values.kph} max={180} split={6} unit="km/h" label="Ταχύτητα" />
	</div>
	<div class="tripbar card">
		<span>Διάρκεια <b data-testid="trip-duration">{duration(tripS)}</b></span>
		<span>Απόσταση <b data-testid="trip-km">{num(live.tripKm, 1)} km</b></span>
	</div>

	<h2>Κινητήρας</h2>
	<div class="grid">
		{#each METRICS as m (m.key)}
			<MetricCard
				key={m.key}
				label={m.label}
				unit={m.unit}
				digits={m.d}
				value={live.values[m.key] as number | undefined}
				level={levelOf(m)}
				history={live.history[m.key] ?? []}
			/>
		{/each}
	</div>

	<div class="banner" class:warn={warnings.length > 0} data-testid="live-banner">
		{#if warnings.length}
			Εκτός ορίων: {warnings.join(', ')}
		{:else if live.lastTs === null}
			Δεν έχουν έρθει ακόμα δεδομένα. Μόλις το αυτοκίνητο ανάψει, οι τιμές εμφανίζονται εδώ.
		{:else}
			Δεδομένα από K-line (ISO 9141-2), περίπου 4 φορές το δευτερόλεπτο όσο ο κινητήρας δουλεύει.
		{/if}
	</div>
</section>
