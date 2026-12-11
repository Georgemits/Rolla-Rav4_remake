<script lang="ts">
	/* Speed and rpm over a trip (uPlot): km/h on the left axis, rpm on the right. */
	import { onDestroy, onMount } from 'svelte';
	import uPlot from 'uplot';
	import 'uplot/dist/uPlot.min.css';
	import { theme } from '#lib/theme.svelte.ts';

	let { ts, kph, rpm }: { ts: number[]; kph: (number | null)[]; rpm: (number | null)[] } = $props();
	let el: HTMLDivElement | undefined = $state();
	let plot: uPlot | null = null;

	function make(width: number) {
		if (!el) return;
		plot?.destroy();
		const axis = { stroke: '#8b98a7', grid: { stroke: '#2a333e', width: 1 }, ticks: { stroke: '#2a333e' } };
		plot = new uPlot(
			{
				width,
				height: 200,
				legend: { show: true },
				cursor: { drag: { x: false, y: false } },
				scales: { x: { time: true }, kph: { range: [0, Math.max(60, ...kph.map((v) => v ?? 0)) * 1.1] }, rpm: { range: [0, 7000] } },
				axes: [
					{ ...axis, values: (_u, vals) => vals.map((v) => new Date(v * 1000).toLocaleTimeString('el-GR', { hour: '2-digit', minute: '2-digit' })) },
					{ ...axis, scale: 'kph', label: 'km/h', size: 44 },
					{ ...axis, scale: 'rpm', side: 1, label: 'rpm', size: 50, grid: { show: false } }
				],
				series: [
					{ label: 'Ώρα', value: (_u, v) => (v == null ? '–' : new Date(v * 1000).toLocaleTimeString('el-GR')) },
					{ label: 'km/h', scale: 'kph', stroke: theme.accent, width: 1.8 },
					{ label: 'στροφές', scale: 'rpm', stroke: '#e3b341', width: 1.2 }
				]
			},
			[ts.map((t) => t / 1000), kph, rpm] as uPlot.AlignedData,
			el
		);
	}

	onMount(() => {
		if (!el) return;
		make(el.clientWidth);
		const ro = new ResizeObserver(() => el && plot?.setSize({ width: el.clientWidth, height: 200 }));
		ro.observe(el);
		return () => ro.disconnect();
	});
	onDestroy(() => plot?.destroy());
</script>

<div class="tripchart" bind:this={el} data-testid="trip-chart" data-points={ts.length}></div>
