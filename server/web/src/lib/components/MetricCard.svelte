<script lang="ts">
	import { num } from '#lib/format.ts';
	import Sparkline from './Sparkline.svelte';
	import { theme } from '#lib/theme.svelte.ts';

	let {
		key,
		label,
		unit,
		digits = 0,
		value,
		level = 'ok',
		history
	}: {
		key: string;
		label: string;
		unit: string;
		digits?: number;
		value: number | undefined;
		level?: 'ok' | 'warn' | 'crit';
		history: number[];
	} = $props();
	const COLORS = $derived({ ok: theme.accent, warn: '#e3b341', crit: '#f85149' });
</script>

<div class="card metric" class:warn={level === 'warn'} class:crit={level === 'crit'} data-testid="metric-{key}">
	<div class="label">{label}</div>
	<div class="val"><span data-testid="value-{key}">{num(value, digits)}</span><small>{unit}</small></div>
	<Sparkline data={history} color={COLORS[level]} />
</div>
