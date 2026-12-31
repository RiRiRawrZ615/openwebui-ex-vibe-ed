<!-- Live tok/s readout, mounted immediately to the left of the engine pulse.

It is drawn the same way the pulse is (same pill shape, same mono size, same self-contained
style block) so the two read as one status strip above the composer rather than as two
unrelated widgets.

Which counter it shows follows the settings choice, one or the other, never both:
  engine -> the engine's own rate, read from its log (1 s cadence, lags)
  live   -> the front-end arrival rate, measured as chunks land (fast)
A stored legacy value is normalised by resolveExSettings to 'engine'.

The figure is in the composer, not the stats row under the message: that row is inside the
box that grows as a reply streams, and that is exactly where numbers bounce. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { settings, liveTokRate } from '$lib/stores';
	import { engineStatus } from '$lib/utils/engineStatus';
	import { resolveExSettings } from '$lib/utils/exSettings';

	let value: any = null;
	let timer: ReturnType<typeof setInterval> | null = null;

	$: exSettings = resolveExSettings($settings);
	$: enabled =
		exSettings.engineStatus !== false &&
		exSettings.liveStats !== false &&
		exSettings.showTokRate !== false;
	$: source = exSettings.statsTokenSource === 'live' ? 'live' : 'engine';

	onMount(() => {
		timer = setInterval(() => {
			if (enabled) value = engineStatus(exSettings, localStorage.token);
		}, 2000);
		return () => {
			if (timer) clearInterval(timer);
		};
	});

	$: if (enabled) value = engineStatus(exSettings, localStorage.token);

	// ONLY WHILE GENERATING. This chip exists to be watched during a turn, so a finished
	// chat should not show a rate at all. It used to fall back to last_done whenever the log
	// went quiet, which meant that a moment after opening any page the chip appeared with the
	// previous turn's rate as though the engine were still running. The pulse keeps that
	// fallback (it is a phase readout and says "last turn"); the rate chip does not.
	$: engineLive = value?.live !== false;
	$: engineRate = (() => {
		if (!value || !engineLive) return null;
		const rate = value.status?.speed ?? value.status?.prefill_speed ?? null;
		return typeof rate === 'number' && rate > 0 ? rate : null;
	})();

	$: rate = source === 'live' ? $liveTokRate || null : engineRate;
	$: shown = typeof rate === 'number' ? Math.round(rate * 10) / 10 : null;
</script>

{#if enabled && shown !== null}
	<span
		class="owv-tok-rate"
		title={source === 'live'
			? 'Live arrival rate: tokens landing per second, measured as chunks arrive. Fast, and it is the front-end count.'
			: "Engine's own rate, from its live log (shown while a turn is running)"}
	>
		<span class="value">{shown}</span>
		<span class="unit">tok/s</span>
	</span>
{/if}

<style>
	/* Mirrors EnginePulse's .ex-pulse so the two chips sit level with each other. Kept
	   self-contained for the same reason: no rule here depends on a generated utility. */
	.owv-tok-rate {
		display: inline-flex;
		align-items: center;
		gap: 0.25rem;
		height: 1.5rem;
		padding: 0 0.5rem;
		border: none;
		border-radius: 1rem;
		background-color: var(--color-white, #ffffff);
		font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
		font-size: 0.6875rem;
		line-height: 1;
		white-space: nowrap;
		color: var(--color-gray-400, #9ca3af);
	}
	:global(html.dark) .owv-tok-rate {
		background-color: var(--color-gray-900, #14293f);
		color: var(--color-gray-500, #6b7280);
	}
	.owv-tok-rate .value {
		font-variant-numeric: tabular-nums;
		color: var(--color-gray-600, #4b5563);
	}
	:global(html.dark) .owv-tok-rate .value {
		color: var(--color-gray-300, #d4d4d4);
	}
	.owv-tok-rate .unit {
		color: var(--color-gray-400, #9ca3af);
	}
	:global(html.dark) .owv-tok-rate .unit {
		color: var(--color-gray-500, #6b7280);
	}
</style>
