<!-- Per-message generation stats.

Sits below the message, not above it. The old placement put the row before the answer, which
pushed the text down by a line and, worse, read as a header for the reply rather than a
footnote about it. llama-ui puts its counters under the message, and that is the right place:
the answer is the content, the numbers describe how it arrived.

Per-message, not per-turn. The previous version divided the whole message by elapsed wall time,
so a long agentic turn reported one blended number that described the turn instead of the reply.
Rates here come from a trailing arrival window (see ArrivalRate in exStats.ts), which is what
makes the figure mean "right now".

During streaming the numbers are estimates from a character heuristic and are marked with a
leading tilde. Once the provider sends its usage block they are replaced with real figures.
-->
<script lang="ts">
	import { statChips, groupDigits, type Stats } from '$lib/utils/exStats';

	export let stats: Stats = {};
	export let approximate = false;
	export let windowTokens: number | undefined = undefined;
	// Engine figures from the log, kept as a separate list because they are a different measurement from
	// the ones above. A windowed arrival rate and the engine's decode speed are not the same thing, and
	// folding them into one number would hide which one is which.
	export let engineChips: { label: string; value: string; title: string }[] = [];
	// Which token figure to show. Passed in rather than read here so the caller decides once for both
	// halves of the row.
	export let tokenSource: 'engine' | 'live' | 'both' = 'both';
	// The window fill with its source, from windowFill. When the engine has a request size the ctx chip
	// already shows the fill, so this chip appears only when the figure had to come from the message
	// list, which is an estimate and has to say so.
	export let windowInfo: { fill: number | null; source: string; window: number | null } | null = null;
	// True when this message has no stored usage block. The row still renders, because the engine
	// chips are read live from the engine log and do not depend on it; this only tells the reader
	// why the token figures are absent rather than zero.
	export let usageMissing = false;

	// The window figure is only meaningful during a turn, when the caller is tracking the
	// message-list estimate. Showing it on a finished message would imply the window is still
	// moving.
	// When the engine reports a request size, the ctx chip (from engineChips) already carries
	// the window fill, so the fallback `window` chip below must not also render: both showed
	// the same fill over the same window (RiRi, 2026-12-31). Only the message-list estimate is
	// shown when no ctx chip exists.
	$: hasCtxChip = engineChips.some((chip) => chip.label === 'ctx');
	$: chips = [...statChips(stats, approximate, tokenSource), ...engineChips];

	// --- Why this row no longer bounces ------------------------------------------------
	//
	// The chips used to be laid out as inline-flex with auto width, so every value change
	// resized a chip: '~9' -> '~42' -> '~1,204' each grew the box by a character, and a value
	// that crossed a digit boundary (999 -> 1,000 is FOUR characters wider, comma included)
	// snapped the whole row outward. Under streaming that happened several times a second,
	// which is the flicker RiRi saw as seizure-bait.
	//
	// Two rules fix it. Every chip is a fixed-width column sized for its widest realistic
	// value, and the row is a flex-wrap container inside a block with a reserved height, so
	// its own box never changes size. tabular-nums keeps digits from moving within a value.
	// The value is allowed to truncate (a number far beyond its column is not a figure
	// anyone is going to read anyway) instead of pushing the layout.
	//
	// The window fill is handled separately below: it is a single chip and it is the only one
	// whose value has an unbounded number of digits (the window), so it gets the same
	// tabular-nums treatment plus a min-width that fits '123,456 / 1,048,576'.
	const CHIP_WIDTHS: Record<string, string> = {
		tok: '5.5rem',
		out: '5.5rem',
		in: '5.5rem',
		cache: '5.5rem',
		'tok/s': '6.5rem',
		prefill: '6.5rem',
		t: '5rem',
		ctx: '9.5rem',
		engine: '7.5rem',
		eta: '5.5rem',
		log: '5rem'
	};
	$: chipWidth = (label: string) => CHIP_WIDTHS[label] ?? '6rem';
</script>

{#if chips.length}
	<!-- Fixed-height row with fixed-width chips. Both are deliberate: the box must not
	     change size while values tick up, which is what made this row flicker under a
	     stream. See the CHIP_WIDTHS block in the script for why. -->
	<div
		class="ex-stats mt-1.5 flex h-[1.375rem] flex-nowrap items-center gap-1.5 overflow-hidden font-mono text-[0.6875rem] leading-none"
		aria-label={approximate ? 'generation stats, estimated' : 'generation stats'}
	>
		{#each chips as chip (chip.label)}
			<span
				class="inline-flex h-full items-center gap-1 overflow-hidden whitespace-nowrap rounded-md bg-white px-1.5 text-gray-500 dark:bg-gray-900 dark:text-gray-400"
				style="width: {chipWidth(chip.label)}"
				title={chip.title}
			>
				<span class="shrink-0 text-gray-400 dark:text-gray-500">{chip.label}</span>
				<span class="min-w-0 truncate tabular-nums text-gray-600 dark:text-gray-300">{chip.value}</span>
			</span>
		{/each}

		{#if approximate && !hasCtxChip && (windowInfo?.fill ?? windowTokens)}
			{@const info = windowInfo ?? { fill: windowTokens ?? null, source: 'estimate', window: null }}
			<span
				class="inline-flex h-full min-w-[10rem] items-center gap-1 overflow-hidden whitespace-nowrap rounded-md bg-white px-1.5 text-gray-500 dark:bg-gray-900 dark:text-gray-400"
				title={info.source === 'estimate'
					? 'Estimated size of the message list sent to the model. Excludes the system prompt and tool schemas.'
					: `Window fill, source ${info.source}. Against the engine's configured window when known`}
			>
				<span class="shrink-0 text-gray-400 dark:text-gray-500">window</span>
				<span class="min-w-0 truncate tabular-nums text-gray-600 dark:text-gray-300">
					{groupDigits(info.fill ?? 0)}{#if info.window} / {groupDigits(info.window)}{/if}
				</span>
			</span>
		{/if}

		<!-- These two sit in a fixed-width slot so toggling them cannot move the row. -->
		<span class="flex h-full w-14 shrink-0 items-center text-gray-400 dark:text-gray-600">
			{#if approximate}
				<span title="Provider has not sent its usage block yet">est</span>
			{:else if usageMissing}
				<!-- Says why the token figures are missing, in the row, where the reader is looking for
				     them. Silence was the actual problem: an absent row is indistinguishable from a
				     broken one. -->
				<span
					title="This message has no stored usage block, so there are no per-turn token figures to show. The engine chips above come from the live engine log and are unaffected."
					>no usage</span
				>
			{/if}
		</span>
	</div>
{/if}