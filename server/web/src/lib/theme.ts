/* Accent colour chosen in Ρυθμίσεις → Εμφάνιση. Kept per device in localStorage (D-024).
   Every accent is light enough for the dark button text (#1a0b2e) and distinct from the status
   colours ok/warn/crit (green, yellow, red), so a sparkline in the accent never looks like a warning. */

export type Accent = { id: string; label: string; color: string };

export const ACCENTS: readonly Accent[] = [
	{ id: 'purple', label: 'Μωβ', color: '#b07cff' },
	{ id: 'blue', label: 'Μπλε', color: '#58a6ff' },
	{ id: 'teal', label: 'Τιρκουάζ', color: '#39c5bb' },
	{ id: 'pink', label: 'Ροζ', color: '#ff7eb6' },
	{ id: 'silver', label: 'Ασημί', color: '#c9d1d9' }
];

export const DEFAULT_ACCENT = 'purple';
export const STORAGE_KEY = 'mtf.accent';

/** The accent for an id; unknown or missing ids fall back to the default. */
export function accentById(id: string | null | undefined): Accent {
	return ACCENTS.find((a) => a.id === id) ?? ACCENTS.find((a) => a.id === DEFAULT_ACCENT)!;
}

type Store = Pick<Storage, 'getItem' | 'setItem'>;

/** Reads the saved accent; a broken or blocked storage (private mode) gives the default. */
export function loadAccent(storage: Store | undefined): Accent {
	try {
		return accentById(storage?.getItem(STORAGE_KEY));
	} catch {
		return accentById(null);
	}
}

/** Saves the accent id (only known ids); returns the accent that is now in effect. */
export function saveAccent(storage: Store | undefined, id: string): Accent {
	const a = accentById(id);
	try {
		storage?.setItem(STORAGE_KEY, a.id);
	} catch {
		/* storage blocked: the choice lasts until the page is reloaded */
	}
	return a;
}
