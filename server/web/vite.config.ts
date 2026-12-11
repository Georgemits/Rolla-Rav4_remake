import adapter from '@sveltejs/adapter-static';
import { withPwa } from '@vite-pwa/sveltekit';
import { defineConfig } from 'vite';

export default defineConfig({
	plugins: [
		// withPwa runs the sveltekit() plugin itself (@vite-pwa/sveltekit v2, Kit 3)
		withPwa(
			{
				// Static SPA served by Caddy (try_files → index.html), no server-side rendering.
				adapter: adapter({ pages: 'build', assets: 'build', fallback: 'index.html', strict: true }),
				version: { name: process.env.MTF_VERSION ?? 'dev' }
			},
			{
			// Registered by hand, and only in a secure context (plain HTTP on the tailnet is not one).
			injectRegister: false,
			registerType: 'autoUpdate',
			manifest: {
				name: "mikethefreak's Corolla",
				short_name: 'Corolla',
				description: 'Τηλεμετρία του Corolla',
				lang: 'el',
				start_url: '/',
				display: 'standalone',
				background_color: '#0e0b14',
				theme_color: '#0e0b14',
				icons: [
					{ src: '/icon-192.png', sizes: '192x192', type: 'image/png' },
					{ src: '/icon-512.png', sizes: '512x512', type: 'image/png' },
					{ src: '/icon.svg', sizes: 'any', type: 'image/svg+xml' }
				]
			},
			// SPA: no prerendered pages; index.html (adapter fallback) is precached for offline start
			kit: { adapterFallback: 'index.html', spa: true },
			generateSW: {
				globPatterns: ['client/**/*.{js,css,svg,png,webmanifest}'],
				globStrict: false, // the plugin adds prerendered/**, which is empty in a SPA
				navigateFallback: '/index.html',
				navigateFallbackDenylist: [/^\/api\//, /^\/healthz/],
				runtimeCaching: [] // never cache /api (live data)
			}
		}
		)
	],
	server: { proxy: { '/api': 'http://127.0.0.1:8080', '/healthz': 'http://127.0.0.1:8080' } }
});
