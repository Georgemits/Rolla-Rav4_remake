<script lang="ts">
	import { HISTORY } from '#lib/live.svelte.ts';
	import { theme } from '#lib/theme.svelte.ts';

	let { data, color }: { data: number[]; color?: string } = $props();
	const stroke = $derived(color ?? theme.accent);
	let canvas: HTMLCanvasElement | undefined = $state();

	function draw(c: HTMLCanvasElement, d: number[], col: string) {
		const dpr = window.devicePixelRatio || 1;
		const w = c.clientWidth;
		const h = c.clientHeight;
		if (!w) return;
		c.width = w * dpr;
		c.height = h * dpr;
		const ctx = c.getContext('2d');
		if (!ctx) return;
		ctx.scale(dpr, dpr);
		ctx.clearRect(0, 0, w, h);
		if (d.length < 2) return;
		const min = Math.min(...d);
		const span = Math.max(...d) - min || 1;
		ctx.beginPath();
		d.forEach((v, i) => {
			const x = (i / (HISTORY - 1)) * w;
			const y = h - 3 - ((v - min) / span) * (h - 6);
			if (i) ctx.lineTo(x, y);
			else ctx.moveTo(x, y);
		});
		ctx.strokeStyle = col;
		ctx.lineWidth = 1.6;
		ctx.lineJoin = 'round';
		ctx.stroke();
	}

	$effect(() => {
		if (canvas) draw(canvas, data, stroke);
	});
</script>

<svelte:window onresize={() => canvas && draw(canvas, data, stroke)} />
<canvas bind:this={canvas} aria-hidden="true"></canvas>
