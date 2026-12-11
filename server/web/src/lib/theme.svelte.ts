/* The accent in effect, reactive: canvas/SVG charts (gauges, sparklines, trip chart) read
   theme.accent, CSS reads var(--accent).
   The server is the authority (GET/PUT /api/ui, D-024), so every device shows the same colour.
   localStorage only caches the last colour the server gave, so app.html can paint it before the
   app has talked to the server. Demo mode never calls the server: the choice stays in this browser. */
import { saveUiSettings, uiSettings } from './api.ts';
import { isDemo } from './mode.ts';
import { accentById, loadAccent, saveAccent } from './theme.ts';

const storage = () => (typeof localStorage === 'undefined' ? undefined : localStorage);
const initial = loadAccent(storage());

export const theme = $state({ accent: initial.color, id: initial.id });

function apply(id: string): void {
	const a = saveAccent(storage(), id); // unknown ids become the default here too
	theme.accent = a.color;
	theme.id = a.id;
	if (typeof document !== 'undefined') document.documentElement.style.setProperty('--accent', a.color);
}

/** At start-up: take the server's choice (made on another device, perhaps). Offline: keep the cache. */
export async function syncAccent(): Promise<void> {
	if (isDemo()) return;
	try {
		apply((await uiSettings()).accent);
	} catch {
		/* server unreachable: the cached colour stays; the offline banner says why */
	}
}

/** Ρυθμίσεις → Εμφάνιση. Saved on the server first; throws (ApiError) and changes nothing if it fails. */
export async function setAccent(id: string): Promise<void> {
	if (isDemo()) return apply(accentById(id).id);
	apply((await saveUiSettings({ accent: id })).accent);
}
