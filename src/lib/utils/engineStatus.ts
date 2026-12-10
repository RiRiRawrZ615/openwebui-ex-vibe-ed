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

	// STALE MEANS "NOT CURRENT", NOT "SHOW NOTHING".
	//
	// This used to suppress every chip the moment the log went quiet for 30 seconds, which is what
	// happens the instant a turn finishes. The result was that a finished message had NO stats at
	// all: no engine rate, no ctx, no eta, nothing but a bare log-age chip that the component then
	// rebranded to "engine idle". RiRi's report was "absolutely none of the generation or engine
	// stats work" while tail-eng showed the engine working fine, and that is exactly this path.
	//
	// The 585 incident that motivated the gate was real, but the lesson was narrower than the fix:
	// a dead log must not be presented as a LIVE measurement. It does not follow that a finished
	// turn's own figures should be thrown away. So staleness now changes the LABEL, not the
	// presence, of the chips:
	//
	//   live   -> the engine's current rate and current window fill
	//   stale  -> the LAST TURN's rate and elapsed, labelled as the last turn, plus the window
	//             fill (which is carried state and does not go out of date the way a rate does)
	//
	// A rate is time-sensitive and is marked stale; the window fill is a measurement of the prompt
	// that was sent and does not decay. eta is dropped when stale, because it is a forward-looking
	// estimate and a stale one would be a prediction about a turn that already ended.
	const stale = value.live === false;
	const lastDone = value.last_done;
	// When stale, fall back to the last completed turn's figures rather than reporting nothing.
	const statusSource = stale ? (lastDone ?? status) : status;
	const ageSuffix = stale && typeof value.age_seconds === 'number' ? ` from ${value.age_seconds} s ago` : '';

	// The rate was ungated, so the row always carried both the engine rate and the front-end arrival
	// rate even when the setting said one of them. Same rule as exStats.ts: this side shows only when
	// the source is engine or both.
	const rateSource = settings?.statsTokenSource ?? 'both';
	const rateAllowed = rateSource === 'engine' || rateSource === 'both';

	// A prefill line has no "tok/s" field. It counts prompt tokens read and seconds so far, so before
	// this the one phase where watching the rate matters most was the one phase with no rate on the
	// row: the chip fell through to "no speed" and read as though the engine were stalled while it
	// was busy reading a million-token prompt. The rate now comes from the line's own two figures.
	//
	// AND ONE LINE NEVER CARRIED A REAL RATE. The counter on a prefill line is cumulative for the
	// whole event including conversation-cache hits, which are counted instantly, so dividing one
	// line's figures charged cached tokens to the reading clock and printed 2,400-3,100 tok/s on
	// reads the hardware does at ~1,000. The backend now reports the windowed delta between two
	// lines of the same event instead, which is the only figure a prefill can prove.
	const shownPhase = statusSource.phase === 'reading the prompt' ? 'prefill' : statusSource.phase;
	const isPrefillPhase = shownPhase === 'prefill';
	const phase = statusSource.tool ? `${shownPhase} ${statusSource.tool}` : shownPhase;
	const engineRate = statusSource.speed ?? statusSource.prefill_speed ?? null;

	// NO PREFILL RATE ON THIS ROW EITHER (RiRi, 2026-12-10, same rule as EnginePulse). While the
	// phase is 'reading the prompt', no rate chip is pushed at all. The progress readout already
	// carries the phase, and the prefill rate is the one figure the log cannot prove: cache hits
	// are counted instantly, so every division that includes them overstates the read rate. The
	// windowed-delta computation above still runs, because the stale last-turn path can report a
	// completed prefill turn's honest figure, but during the read itself the chip stays off. The
	// rule is phase-scoped: answering and thinking keep their rates.
	// On a stale log the figure is the last COMPLETED turn's rate. Saying "during done" would be
	// meaningless, so it is described as what it is.
	const rateLabel = stale ? `last turn (${statusSource.elapsed ?? '?'} s)` : `during ${phase}`;

	// A CACHED PREFILL IS NOT A RATE.
	//
	// The engine reuses its prompt cache, so a cached read genuinely "reads" 38,618 tokens in one
	// second. Dividing those two produced 38,618 tok/s on the chip, which is not a speed the
	// hardware has. The backend now flags that case instead of dividing, and the chip says
	// "cached" rather than printing a fake number.
	if (!isPrefillPhase && rateAllowed && statusSource.prefill_cached) {
		chips.push({
			label: 'prefill',
			value: 'cached',
			title: 'The prompt was already in the KV cache, so there is no read rate to report. A cached prefill is not a speed.'
		});
	} else if (!isPrefillPhase && rateAllowed && engineRate) {
		chips.push({
			label: 'engine',
			value: `${engineRate} tok/s`,
			title:
				statusSource.prefill_speed && !statusSource.speed
					? `Prompt tokens read between the last two engine log lines, ${rateLabel}. A windowed rate: one line's counter minus the previous line's, over the seconds between them. The engine prints no rate on a prefill line, and a single line's figures would charge cached tokens to the reading clock`
					: `Engine's own rate from its log, ${rateLabel}. It updates about once a second, so it lags the live arrival rate. Hidden when the token source is set to live only${ageSuffix}`
		});
	} else if (!isPrefillPhase && rateAllowed && statusSource.no_speed) {
		chips.push({ label: 'engine', value: 'no speed', title: 'The log line for this turn carries no speed, so no rate is inferred from it' });
	}

	// The engine's own token count, against the engine's configured window. This is one of the two
	// counters on the row, so it shows only when the row is set to engine or both. The other one is the
	// front-end arrival count in exStats.ts, and the two are not the same measurement.
	const source = settings?.statsTokenSource ?? 'both';
	// The window fill is carried state, not a live rate, so it is shown whether or not the log is
	// currently ticking. It answers "how full is this chat" and that does not go stale.
	if (source === 'engine' || source === 'both') {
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

	if (stale && typeof value.age_seconds === 'number') {
		// Kept, but it is no longer the ONLY thing on the row. Its job is to say the rate above is
		// the last turn's rather than a live number.
		chips.push({
			label: 'log',
			value: `${value.age_seconds} s`,
			title: 'The log has not updated for this long. The engine rate shown is the last completed turn; the window fill is current.'
		});
	}

	return chips;
}