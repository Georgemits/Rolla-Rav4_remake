<script lang="ts">
	export type Check = { status: 'ok' | 'warn' | 'crit' | 'muted'; name: string; detail: string; value: string };
	let { checks }: { checks: Check[] } = $props();
</script>

{#each checks as c (c.name)}
	<div class="check">
		<span class="sd" style="background:var(--{c.status === 'muted' ? 'muted' : c.status})"></span>
		<div><div class="n">{c.name}</div><div class="d">{c.detail}</div></div>
		<div class="v">{c.value}</div>
	</div>
{/each}
