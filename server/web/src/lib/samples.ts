import type { Sample } from './types.ts';

/** The api sends every field, null when the sample did not carry it: drop those so slow PIDs carry forward. */
export function withoutNulls(s: Sample): Sample {
	return Object.fromEntries(Object.entries(s).filter(([, v]) => v !== null && v !== undefined)) as Sample;
}

export const TRIP_GAP_MS = 5 * 60_000; // same rule as the worker: a gap > 5 min starts a new trip

/**
 * Live trip duration/distance from the sample stream. Only samples move it: the SSE status event's
 * last_ts is display-only, so it can never make the first live sample look like a continuation.
 */
export class TripMeter {
	start: number | null = null;
	km = 0;
	last: number | null = null;

	/** false if the sample is older than (or a duplicate of) the last one and must be ignored */
	add(s: Sample): boolean {
		const prev = this.last;
		if (prev !== null && s.ts <= prev) return false;
		if (prev === null || s.ts - prev > TRIP_GAP_MS) {
			this.start = s.ts;
			this.km = 0;
		} else if (typeof s.kph === 'number') {
			this.km += (s.kph * Math.min(s.ts - prev, 5000)) / 3_600_000;
		}
		this.last = s.ts;
		return true;
	}
}
