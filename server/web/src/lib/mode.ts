/** Demo mode is chosen with ?demo=1 (kept for the browser tab) and left with ?demo=0. */
const KEY = 'mtf-demo';

export function isDemo(): boolean {
	if (typeof window === 'undefined') return false;
	const q = new URLSearchParams(window.location.search).get('demo');
	if (q === '1') sessionStorage.setItem(KEY, '1');
	if (q === '0') sessionStorage.removeItem(KEY);
	return sessionStorage.getItem(KEY) === '1';
}
