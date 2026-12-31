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

export function engineChips(
	value: EngineStatusResponse | null,
	_settings: Record<string, unknown>
): { label: string; value: string; title: string }[] {
	// EMPTY ON PURPOSE (RiRi, 2026-12-31).
	//
	// Every engine figure this row used to carry has a better home now:
	//   engine rate      -> TokRate chip, beside the engine pulse in the composer
	//   window fill/ctx  -> the context ring beside the terminal icon
	//   eta              -> the pulse above the composer (prefill only)
	//   log age          -> existed only to qualify the rate chip that used to sit above it
	//
	// So there is nothing left to draw here. The function stays exported so the component
	// signatures do not change; the row simply never has an engine chip to show.
	void value;
	return [];
}