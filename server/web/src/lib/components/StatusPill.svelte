<script lang="ts">
	import { liveLabel } from '#lib/format.ts';

	let { ageS, live }: { ageS: number | null; live: boolean } = $props();
</script>

<span class="pill" class:live class:stale={!live} role="status" data-testid="status-pill">
	<span class="dot"></span><span>{liveLabel(ageS, live)}</span>
</span>
