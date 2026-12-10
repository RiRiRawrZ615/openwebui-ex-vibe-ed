// Engine status, read through the route, which reads the log the launcher writes. Nothing here opens
// the engine, and nothing here asks a model what the engine is doing.
//
// The fetch is cached with a minimum interval. A message component re-runs its reactive statements on
// every streamed chunk, so without a floor this would hit the route on every chunk. The engine prints a
// status line about once a second, so a three-second floor looks live without turning the row into a
// poll loop.

import { getExEngineStatus, type EngineStatusResponse } from '$lib/apis/ex';

const MIN_REFRESH_MS = 3000;

let cached: EngineStatusResponse | null = null;
let fetchedAt = 0;
let inFlight = false;

export function engineStatus(settings: Record<string, unknown>, token: string): EngineStatusResponse | null {
	if (!settings?.engineStatus) return null;

	const now = Date.now();
	if (cached && now - fetchedAt < MIN_REFRESH_MS) return cached;
	if (inFlight) return cached;

	inFlight = true;
	getExEngineStatus(token)
		.then((value) => {
			if (value && !('error' in value)) {
				cached = value as EngineStatusResponse;
				fetchedAt = Date.now();
			}
		})
		.catch(() => {
			// The row keeps whatever it already had. A failed read is not reported as a measurement.
		})
		.finally(() => {
			inFlight = false;
		});

	return cached;
}

export function engineChips(value: EngineStatusResponse | null, settings: Record<string, unknown>) {
	// Labels are kept apart on purpose. The engine's own decode speed and the frontend's windowed
	// arrival rate are different measurements, and on a turn with tool calls they can be far apart.
	const chips: { label: string; value: string; title: string }[] = [];
	const status = value?.status;

	if (!value || !status) return chips;

	// A stale log is not evidence of what the engine is doing now. Rendering its figures as engine,
	// ctx, or eta chips made a file that stopped updating 20 hours ago look like a live measurement:
	// the 585 incident, where a dead log's "prompt 46 + 539 generated" summary was shown as the
	// window fill all evening. The 'log' chip below already reports the staleness, so the measured
	// chips are suppressed entirely when the log is not live, and only that honest chip renders.
	const stale = value.live === false;

	// The rate was ungated, so the row always carried both the engine rate and the front-end arrival
	// rate even when the setting said one of them. Same rule as exStats.ts: this side shows only when
	// the source is engine or both.
	const rateSource = settings?.statsTokenSource ?? 'both';
	const rateAllowed = !stale && (rateSource === 'engine' || rateSource === 'both');

	// A prefill line has no "tok/s" field. It counts prompt tokens read and seconds so far, so before
	// this the one phase where watching the rate matters most was the one phase with no rate on the
	// row: the chip fell through to "no speed" and read as though the engine were stalled while it
	// was busy reading a million-token prompt. The rate now comes from the line's own two figures.
	const shownPhase = status.phase === 'reading the prompt' ? 'prefill' : status.phase;
	const phase = status.tool ? `${shownPhase} ${status.tool}` : shownPhase;
	const engineRate = status.speed ?? status.prefill_speed ?? null;

	if (rateAllowed && engineRate) {
		chips.push({
			label: 'engine',
			value: `${engineRate} tok/s`,
			title:
				status.prefill_speed && !status.speed
					? `Prompt tokens read over seconds spent reading, during ${phase}. The engine prints no rate on a prefill line, so these are its two figures divided, not a measured rate`
					: `Engine's own rate from its log, during ${phase}. Not the measured arrival rate`
		});
	} else if (rateAllowed && status.no_speed) {
		chips.push({ label: 'engine', value: 'no speed', title: 'The log line for this turn carries no speed, so no rate is inferred from it' });
	}

	// The engine's own token count, against the engine's configured window. This is one of the two
	// counters on the row, so it shows only when the row is set to engine or both. The other one is the
	// front-end arrival count in exStats.ts, and the two are not the same measurement.
	const source = settings?.statsTokenSource ?? 'both';
	if (!stale && (source === 'engine' || source === 'both')) {
		const fill = value.fill;
		if (fill?.fill && fill.window) {
			// The window fill, which only grows across a chat. That is what makes it a window
			// measurement rather than a turn measurement.
			chips.push({
				label: 'ctx',
				value: `${fill.fill.toLocaleString('en-US')}/${fill.window.toLocaleString('en-US')}`,
				title: `Window fill, source ${fill.source}. 'engine' is the size of the request the engine read; 'carried' is the last request size plus this turn's output; 'estimate' is the message list only. Not the generation budget`
			});
		} else if (status.tokens !== undefined && value.ceiling?.value) {
			chips.push({
				label: 'ctx',
				value: `${status.tokens.toLocaleString('en-US')}/${value.ceiling.value.toLocaleString('en-US')}`,
				title: `Tokens produced in this turn against the engine's configured window (${value.ceiling.source}). No request size has been read yet, so this is not the window fill`
			});
		}
	}

	// The eta chip only ever shows a figure for prefill, which is the one phase where the engine
	// prints the size of the work left. During thinking and answering the budget is a cap and not an
	// expected length, so time-to-exhaust-the-cap is not an estimate of when the reply lands. That
	// arithmetic is what put 1419.8 s on a turn producing 2,841 tokens against a 98,304 cap.
	if (!stale && settings?.engineStatusEta && value?.eta?.seconds) {
		chips.push({
			label: 'eta',
			value: `${value.eta.seconds} s`,
			title: `Prompt left to read at the prefill rate the log reports. ${value.eta.based_on ?? ''}`.trim()
		});
	}

	if (value.live === false && typeof value.age_seconds === 'number') {
		chips.push({ label: 'log', value: `${value.age_seconds} s`, title: 'The log has not updated for this long, so these figures are not current' });
	}

	return chips;
}