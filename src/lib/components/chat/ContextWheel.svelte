<!-- Context window wheel, for the composer's bottom bar.

Mounted to the right of the terminal icon. It is the total context window as a ring that
fills as the conversation grows, the way the llama.cpp web UI and similar do it, instead of
a numeric chip in the stats row where the number was easy to miss and had to be read.

The numbers are not lost: they are in the same Tooltip the rest of the bar uses, readable on
hover and, through the button's title, on long press on a phone.

Filled share is the same figure the row carried before (percent of the configured window),
so nothing about the underlying measurement changed. Only where it is shown did.
-->
<script lang="ts">
	import { createEventDispatcher } from 'svelte';

	const dispatch = createEventDispatcher();

	export let percent = 0;
	export let tokens = '';
	export let window = '';
	export let title = '';
	// Show the short '68k/1M' text beside the ring. The ring itself stays when this is off.
	export let showCompact = true;

	const R = 8;
	const CIRC = 2 * Math.PI * R;

	$: pct = Math.max(0, Math.min(100, Math.round(percent ?? 0)));
	$: dash = (pct / 100) * CIRC;
	// A ring that is nearly full reads as a warning, the same way the old chip did when the
	// window got tight. No colour at all below the halfway point so the bar stays quiet.
	$: tone =
		pct >= 90 ? 'text-red-500' : pct >= 75 ? 'text-amber-500' : 'text-gray-400 dark:text-gray-500';
	$: label = title || `${pct}% ${tokens}${window ? `/${window}` : ''}`;
	// Short line beside the ring: used/total in the abbreviated form (68k/1M). The exact
	// figures live in the panel the ring opens, so this stays a glanceable summary.
	$: compact = window ? `${tokens}/${window}` : tokens;
</script>

<button
	type="button"
	class="group flex items-center gap-0.5 rounded-full p-[0.375rem] text-gray-600 transition-colors duration-150 hover:bg-gray-50 dark:text-gray-300 dark:hover:bg-gray-800"
	title={label}
	aria-label={label}
	on:click={() => dispatch('click')}
>
	<svg viewBox="0 0 24 24" class="size-[1.125rem] -rotate-90" aria-hidden="true">
		<circle cx="12" cy="12" r={R} fill="none" stroke="currentColor" stroke-width="2.5" class="opacity-15" />
		<circle
			cx="12"
			cy="12"
			r={R}
			fill="none"
			stroke="currentColor"
			stroke-width="2.5"
			stroke-linecap="round"
			stroke-dasharray="{dash} {CIRC}"
			class={tone}
		/>
	</svg>
	{#if showCompact}
		<span class="ml-1 font-mono text-[0.6875rem] leading-none tabular-nums {tone}">{compact}</span>
	{/if}
</button>
