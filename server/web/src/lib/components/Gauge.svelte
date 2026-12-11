<script lang="ts">
	/* ECharts gauge: ticks, labels, needle, red zone, value animation. */
	import { GaugeChart } from 'echarts/charts';
	import * as echarts from 'echarts/core';
	import { SVGRenderer } from 'echarts/renderers';
	import { onDestroy, onMount } from 'svelte';
	import { theme } from '#lib/theme.svelte.ts';

	echarts.use([GaugeChart, SVGRenderer]);

	let {
		value,
		max,
		split,
		unit,
		redFrom = null,
		scale = 1,
		label
	}: {
		value: number | undefined;
		max: number; // in display units (rpm gauge: ×1000)
		split: number;
		unit: string;
		redFrom?: number | null; // display units; null = no red zone
		scale?: number; // display value = value / scale
		label: string;
	} = $props();

	let el: HTMLDivElement | undefined = $state();
	let chart: echarts.ECharts | null = null;

	function option() {
		const red = redFrom !== null ? redFrom / max : 1;
		return {
			animationDurationUpdate: 600,
			series: [
				{
					type: 'gauge',
					min: 0,
					max,
					splitNumber: split,
					startAngle: 215,
					endAngle: -35,
					radius: '96%',
					center: ['50%', '56%'],
					axisLine: { lineStyle: { width: 10, color: redFrom !== null ? [[red, '#2e2640'], [1, '#f85149']] : [[1, '#2e2640']] } },
					progress: { show: true, width: 10, itemStyle: { color: theme.accent } },
					pointer: { length: '62%', width: 4, itemStyle: { color: '#e6edf3' } },
					anchor: { show: true, size: 12, itemStyle: { color: '#17131f', borderColor: '#e6edf3', borderWidth: 2 } },
					axisTick: { distance: -10, length: 4, splitNumber: 4, lineStyle: { color: '#5b6672', width: 1 } },
					splitLine: { distance: -10, length: 10, lineStyle: { color: '#8b98a7', width: 2 } },
					axisLabel: { distance: 14, color: '#8b98a7', fontSize: 10 },
					title: { offsetCenter: [0, '78%'], color: '#8b98a7', fontSize: 11 },
					detail: {
						valueAnimation: true,
						offsetCenter: [0, '50%'],
						formatter: (v: number) => String(Math.round(v * scale)),
						color: '#e6edf3',
						fontSize: 22,
						fontWeight: 600,
						fontFamily: 'ui-monospace, Menlo, monospace'
					},
					data: [{ value: 0, name: unit }]
				}
			]
		};
	}

	onMount(() => {
		if (!el) return;
		chart = echarts.init(el, null, { renderer: 'svg' });
		chart.setOption(option());
		const ro = new ResizeObserver(() => chart?.resize());
		ro.observe(el);
		return () => ro.disconnect();
	});
	onDestroy(() => chart?.dispose());

	$effect(() => {
		const v = value === undefined ? 0 : Math.min(value / scale, max);
		const hot = redFrom !== null && v >= redFrom;
		chart?.setOption({
			series: [{ progress: { itemStyle: { color: hot ? '#f85149' : theme.accent } }, data: [{ value: v, name: unit }] }]
		});
	});
</script>

<div class="card gauge">
	<div
		class="gchart"
		bind:this={el}
		role="img"
		aria-label={label}
		data-testid="gauge-{unit}"
		data-value={value === undefined ? '' : String(Math.round(value))}
		data-max={max * scale}
		data-red-from={redFrom === null ? '' : redFrom * scale}
	></div>
</div>
