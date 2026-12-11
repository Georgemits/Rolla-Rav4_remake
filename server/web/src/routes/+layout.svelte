<script lang="ts">
	import '../app.css';
	import { page } from '$app/state';
	import StatusPill from '#lib/components/StatusPill.svelte';
	import { live } from '#lib/live.svelte.ts';
	import { syncAccent } from '#lib/theme.svelte.ts';
	import { onMount } from 'svelte';

	let { children } = $props();

	onMount(() => {
		live.start();
		syncAccent();
		// Plain HTTP on the tailnet is not a secure context: no service worker there.
		if (window.isSecureContext && 'serviceWorker' in navigator && !import.meta.env.DEV) {
			import('virtual:pwa-register').then(({ registerSW }) => registerSW({ immediate: true }));
		}
	});

	const NAV = [
		{ href: '/', label: 'Live', icon: '<path d="M4 16a8 8 0 1 1 16 0"/><path d="M12 16l4-5"/>' },
		{ href: '/trips', label: 'Διαδρομές', icon: '<circle cx="6" cy="18" r="2"/><circle cx="18" cy="6" r="2"/><path d="M8 18h6a4 4 0 0 0 0-8h-4a4 4 0 0 1 0-8h6"/>' },
		{ href: '/health', label: 'Υγεία', icon: '<path d="M3 12h4l2-5 4 10 2-5h6"/>' },
		{ href: '/settings', label: 'Ρυθμίσεις', icon: '<circle cx="12" cy="12" r="3"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.6-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14 3h-4l-.5 2.6a7 7 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.6A7 7 0 0 0 5 12c0 .4 0 .8.1 1.2l-2 1.6 2 3.4 2.4-1a7 7 0 0 0 2 1.2L10 21h4l.5-2.6a7 7 0 0 0 2-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2z"/>' }
	];
	const current = (href: string) => (href === '/' ? page.url.pathname === '/' : page.url.pathname.startsWith(href));
</script>

<header>
	<div class="wrap">
		<div class="car">
			mikethefreak<span class="tag">'s</span> Corolla{#if live.demo}<span class="demo-flag" data-testid="demo-flag">demo</span>{/if}
			<small>1.4 VVT-i · ISO 9141-2</small>
		</div>
		<StatusPill ageS={live.ageS} live={live.live} />
	</div>
</header>

{#if live.reachable === false}
	<div class="offline" role="alert" data-testid="offline-banner">
		<div class="wrap">Δεν βρίσκω τον server. Είναι ανοιχτό το Tailscale;</div>
	</div>
{/if}

<main class="wrap">
	{@render children()}
</main>

<nav aria-label="Κύρια πλοήγηση">
	<div class="wrap">
		{#each NAV as n (n.href)}
			<a href={n.href} aria-current={current(n.href) ? 'page' : undefined}>
				<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">{@html n.icon}</svg>
				{n.label}
			</a>
		{/each}
	</div>
</nav>
