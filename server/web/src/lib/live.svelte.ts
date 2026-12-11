/**
 * The one live-data store: a single EventSource('/api/live'), reconnected with backoff on
 * error and immediately when the page becomes visible again. In demo mode a DemoDrive feeds it.
 */
import { reachable } from './api.ts';
import { DemoDrive } from './demo.ts';
import { isDemo } from './mode.ts';
import { TripMeter, withoutNulls } from './samples.ts';
import type { LiveStatus, Sample } from './types.ts';

export const HISTORY = 60; // samples kept for the sparklines
export const LIVE_WINDOW_S = 6; // "Live" while the last sample is younger than this
export const METRIC_KEYS = [
	'coolant_c',
	'battery_v',
	'throttle_pct',
	'load_pct',
	'iat_c',
	'map_kpa',
	'stft_pct',
	'ltft_pct'
] as const;

class Live {
	/** latest value of every field (slow PIDs carried forward, like the server does) */
	values = $state<Sample>({ ts: 0 });
	lastTs = $state<number | null>(null);
	connected = $state(false); // the server's view: node delivered recently
	reachable = $state<boolean | null>(null); // null = not known yet
	now = $state(Date.now());
	tripStart = $state<number | null>(null);
	tripKm = $state(0);
	history = $state<Record<string, number[]>>(Object.fromEntries(METRIC_KEYS.map((k) => [k, []])));
	demo = $state(false);

	private meter = new TripMeter();
	private es: EventSource | null = null;
	private retryMs = 2000;
	private retryTimer: ReturnType<typeof setTimeout> | null = null;
	private started = false;

	get ageS(): number | null {
		return this.lastTs === null ? null : (this.now - this.lastTs) / 1000;
	}
	get live(): boolean {
		const a = this.ageS;
		return a !== null && a < LIVE_WINDOW_S;
	}

	push(raw: Sample): void {
		const s = withoutNulls(raw);
		if (!this.meter.add(s)) return; // older or duplicate frame
		this.tripStart = this.meter.start;
		this.tripKm = this.meter.km;
		this.values = { ...this.values, ...s };
		if (this.lastTs === null || s.ts > this.lastTs) this.lastTs = s.ts;
		for (const k of METRIC_KEYS) {
			const v = s[k];
			if (typeof v === 'number') {
				const h = [...this.history[k], v];
				if (h.length > HISTORY) h.shift();
				this.history[k] = h;
			}
		}
	}

	start(): void {
		if (this.started || typeof window === 'undefined') return;
		this.started = true;
		setInterval(() => (this.now = Date.now()), 1000);
		this.demo = isDemo();
		if (this.demo) {
			this.reachable = true;
			this.connected = true;
			const drive = new DemoDrive();
			const t0 = Date.now() - 45 * 1000;
			for (let i = 0; i < 45; i++) this.push(drive.next(t0 + i * 1000)); // ~45 s of history
			setInterval(() => this.push(drive.next(Date.now())), 1000);
			return;
		}
		this.connect();
		document.addEventListener('visibilitychange', () => {
			if (document.visibilityState === 'visible' && !this.es) this.reconnectNow();
		});
		window.addEventListener('online', () => this.reconnectNow());
	}

	private reconnectNow(): void {
		if (this.retryTimer) clearTimeout(this.retryTimer);
		this.retryTimer = null;
		this.retryMs = 2000;
		this.connect();
	}

	private connect(): void {
		this.es?.close();
		const es = new EventSource('/api/live');
		this.es = es;
		es.addEventListener('sample', (e) => {
			this.reachable = true;
			this.retryMs = 2000;
			this.push(JSON.parse((e as MessageEvent).data) as Sample);
		});
		es.addEventListener('status', (e) => {
			this.reachable = true;
			this.retryMs = 2000;
			const st = JSON.parse((e as MessageEvent).data) as LiveStatus;
			this.connected = st.connected;
			if (st.last_ts !== null && (this.lastTs === null || st.last_ts > this.lastTs)) this.lastTs = st.last_ts;
		});
		es.onerror = async () => {
			// Let us manage retries (the browser's own would hammer an unreachable tailnet).
			es.close();
			if (this.es === es) this.es = null;
			this.reachable = await reachable();
			if (document.visibilityState !== 'visible') return; // resumes on visibilitychange
			this.retryTimer = setTimeout(() => this.connect(), this.retryMs);
			this.retryMs = Math.min(this.retryMs * 2, 30_000);
		};
	}
}

export const live = new Live();
