// Stream smoother: turns bursty chunked streaming into steady, smooth text without
// ever lagging behind the engine. Pure logic, no DOM, no Svelte, clock injected, so it
// is unit-testable headless.
//
// The model:
//   - push(text, now): buffer the chunk and maintain a smoothed arrival-rate estimate
//     (chars per second) over a sliding window.
//   - pump(now, ): release characters to the renderer. While streaming, release at a
//     rate slightly above the measured arrival so small bursts get spread out instead
//     of hitting the screen whole; if the backlog grows (the engine burst faster than
//     the display), the drain term pulls it down within a bounded window so the UI
//     never falls behind. When the turn is done, the remainder drains within a fraction
//     of a second: smooth, but never a terrible delay and never a stall.
//   - flush(now): immediate release, the liveness escape hatch (done events, watchdog).
//
// Kill switch: the caller can simply not create a smoother and append directly.

export interface SmootherSnapshot {
	pendingChars: number;
	rate: number;
	done: boolean;
}

export interface SmootherOptions {
	// Minimum chars released per pump call so tiny deltas never freeze the display.
	minCharsPerFrame?: number;
	// If a backlog larger than rate * this builds, drain it within this many seconds.
	catchUpSeconds?: number;
	// Tail drain: finish whatever is pending within this many seconds after done.
	doneDrainSeconds?: number;
}

export interface StreamSmoother {
	push(text: string, now: number): void;
	markDone(now: number): void;
	pump(now: number): void;
	flush(now: number): void;
	snapshot(): SmootherSnapshot;
}

export function createStreamSmoother(
	onFlush: (text: string) => void,
	opts: SmootherOptions = {}
): StreamSmoother {
	const minPerFrame = opts.minCharsPerFrame ?? 12;
	const catchUpSeconds = opts.catchUpSeconds ?? 0.35;
	const doneDrainSeconds = opts.doneDrainSeconds ?? 0.12;

	let pending = '';
	let rate = 200; // chars per second, smoothed estimate, sane default before data
	let windowStart = 0;
	let windowChars = 0;
	let lastPump = 0;
	let done = false;
	let doneAt = 0;

	function noteArrival(len: number, now: number) {
		if (windowStart === 0) {
			windowStart = now;
		}
		windowChars += len;
		const span = now - windowStart;
		if (span >= 500) {
			// A long silence (thinking, a tool round) leaves the window open over seconds of
			// nothing, so the measured rate collapses to ~0 and the hold target with it; the
			// next burst then arrives far faster than the collapsed estimate predicts. Cap
			// the span the average is computed over so one quiet gap cannot poison the rate.
			const measured = (windowChars / Math.min(span, 1500)) * 1000;
			rate = rate * 0.5 + measured * 0.5;
			windowStart = now;
			windowChars = 0;
		}
	}

	function release(upto: number) {
		if (upto <= 0 || !pending) return;
		const take = Math.min(pending.length, Math.ceil(upto));
		const slice = pending.slice(0, take);
		pending = pending.slice(take);
		onFlush(slice);
	}

	return {
		push(text: string, now: number) {
			if (!text) return;
			pending += text;
			noteArrival(text.length, now);
		},
		markDone(now: number) {
			done = true;
			doneAt = now;
		},
		pump(now: number) {
			if (!pending) return;
			if (lastPump === 0) lastPump = now;
			const dt = (now - lastPump) / 1000;
			if (dt <= 0) return;
			lastPump = now;
			if (done) {
				// Tail drain: accelerate linearly toward a hard deadline so the tail
				// always completes (exponential decay never reaches zero), spreading
				// the work over frames instead of stalling or dumping.
				const deadline = doneAt + doneDrainSeconds * 3000;
				if (now >= deadline) {
					release(pending.length);
					return;
				}
				const rem = Math.max(0.016, (deadline - now) / 1000);
				release(pending.length * (dt / rem) + minPerFrame);
				return;
			}
			const steady = rate * dt * 1.15 + minPerFrame;
			// Buffer up to half a second of measured arrivals; drain only the excess
		// above that hold target, so small bursts spread out and big backlogs still
		// drain within catchUpSeconds instead of falling behind the engine.
		const holdTarget = rate * 0.15;
		const excess = Math.max(0, pending.length - holdTarget);
		const extra = (excess / catchUpSeconds) * dt;
			release(Math.min(pending.length, steady + extra));
		},
		flush(_now: number) {
			if (pending) {
				const slice = pending;
				pending = '';
				onFlush(slice);
			}
		},
		snapshot(): SmootherSnapshot {
			return { pendingChars: pending.length, rate, done };
		}
	};
}