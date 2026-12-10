<!-- EnginePulse: the always-on phase chip.

Reads the strata log through /ex/engine on its own timer and cares about nothing else. No message
state, no content gate, no done flag. That is the whole point: the per-message stats row answers
"how did this reply arrive", and it can only speak once there is a reply to describe, so it is
silent during prefill and thinking, which are exactly the phases where watching matters most.
This chip answers "what is the engine doing right now", and that question has an answer even
when the screen has no new text yet, or no chat open at all.

It renders at all times while the engine status setting is on: prefill with its reading progress and
its read rate, thinking with its token budget, answering with the engine's own rate, tool calls with
the tool name, and a dim idle state between turns.

PLACEMENT. This sits INSIDE the composer's bottom bar, in the left cluster with the attachment and
tool buttons, so it occupies a slot in a row the layout already builds. It used to be a block of its
own stacked above the composer, which is why it floated a screen-gap away from every other chip: the
composer's bottom bar is absolutely positioned over the message list, so a sibling above it is not
part of that row at all.

STALENESS. A stale log is reported as stale rather than as a live phase (the 585 incident rule, same
as engineStatus.ts), but the age is in the tooltip and not on the chip. "engine log 37 s old" spent
chip width on a figure that only matters when the file is genuinely dead, and the dim grey idle dot
says the same thing at a glance.

THE DONE STATE. After a turn the chip shows the last turn's engine figures at a reduced weight,
because "the engine is finished, and here is how that went" is a real state. What it does not do is
keep pulsing, which is what made it look like work was still happening.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { settings } from '$lib/stores';
	import { getExEngineStatus, type EngineStatusLine, type EngineStatusResponse } from '$lib/apis/ex';
	import { resolveExSettings } from '$lib/utils/exSettings';
	import { groupDigits } from '$lib/utils/exStats';

	const POLL_MS = 2000;

	let value: EngineStatusResponse | null = null;
	let stopped = false;
	let timer: ReturnType<typeof setInterval> | null = null;

	// Gated on the same setting as the rest of the engine readout. When it is off the route
	// answers 403 and this component stops polling and renders nothing.
	$: exSettings = resolveExSettings($settings);
	$: enabled = exSettings.engineStatus !== false;

	function fraction(line: EngineStatusLine | null | undefined): number | null {
		const tokens = line?.tokens ?? line?.prompt_tokens;
		const budget = line?.budget;
		if (!tokens || !budget || budget <= 0) return null;
		return Math.min(100, Math.max(0, Math.round((tokens / budget) * 100)));
	}

	function figure(n: number | null | undefined): string {
		return typeof n === 'number' ? groupDigits(n) : '0';
	}

	async function poll() {
		if (stopped || !enabled) return;
		// A hidden tab does not need a live phase. The interval keeps running; the fetch is skipped.
		if (typeof document !== 'undefined' && document.hidden) return;
		try {
			const res = await getExEngineStatus(localStorage.token);
			if (res && !('error' in res)) {
				value = res as EngineStatusResponse;
			} else {
				// A structured error (403 when the setting is off) is not transient: stop the loop.
				stopped = true;
				if (timer) {
					clearInterval(timer);
					timer = null;
				}
			}
		} catch {
			// A network blip keeps the last known state. Nothing here invents a measurement.
		}
	}

	onMount(() => {
		poll();
		timer = setInterval(poll, POLL_MS);
		return () => {
			stopped = true;
			if (timer) clearInterval(timer);
		};
	});

	// One derived view state for the whole chip: label, value, progress, tone, tooltip.
	$: view = (() => {
		if (!value) return null;
		// A STALE LOG IS BETWEEN TURNS, WHICH IS A REAL STATE WITH REAL FIGURES.
		//
		// This used to collapse to a bare "engine idle" and report nothing, which was reported as
		// "none of the stats work". The log goes quiet the moment a turn ends, and it is quiet most
		// of the time, so the chip spent most of its life telling the user nothing while tail-eng
		// showed the engine working perfectly.
		//
		// The last completed turn is known: its token count, its rate and its duration are all in
		// last_done. Showing them, labelled as the last turn, is honest and useful. The 585 rule is
		// kept where it matters: this is never presented as a CURRENT phase, the tone stays dim, and
		// the age is in the tooltip.
		if (value.live === false) {
			const age = typeof value.age_seconds === 'number' ? value.age_seconds : null;
			const done = value.last_done;
			const tok = typeof done?.tokens === 'number' ? done.tokens : null;
			const sp = typeof done?.speed === 'number' ? done.speed : null;
			const secs = typeof done?.elapsed === 'number' ? done.elapsed : null;
			const parts: string[] = [];
			if (tok !== null) parts.push(`${figure(tok)} tok`);
			if (sp !== null) parts.push(`${sp} tok/s`);
			if (secs !== null) parts.push(`${secs} s`);
			return {
				label: 'last turn',
				value: parts.join(' · '),
				bar: null as number | null,
				tone: 'done',
				active: false,
				title:
					done?.line ??
					(age !== null
						? `The engine is between turns. The log has not updated for ${age} s.`
						: 'The engine is between turns.')
			};
		}
		const s = value.status;
		const phase = s?.phase;
		if (phase === 'reading the prompt') {
			// The line being read is the current one. last_prefill is the fallback for the case where
			// the tail window has already rolled past the prefill lines of a fast read.
			const pf = s?.prompt_tokens ? s : (value.last_prefill ?? s);
			// A prefill line carries no tok/s field, so the rate is the backend's division of the two
			// figures the line does carry. Shown because a prefill with no rate reads as a stall: the
			// chip sat there saying "reading 210,841/210,845" with nothing moving while the engine was
			// in fact reading at 2,000+ tokens a second.
			const rate = s?.prefill_speed ?? pf?.prefill_speed ?? null;
			return {
				label: 'prefill',
				value: pf?.tokens
					? rate
						? `${figure(pf.tokens)}/${figure(pf.budget)} ${rate} tok/s`
						: `${figure(pf.tokens)}/${figure(pf.budget)}`
					: 'reading',
				bar: fraction(pf),
				tone: 'prefill',
				active: true,
				title: pf?.line ?? 'The engine is reading the prompt'
			};
		}
		if (phase === 'thinking') {
			return {
				label: 'thinking',
				value: s?.tokens ? `${figure(s.tokens)}/${figure(s.budget)}` : '',
				bar: fraction(s),
				tone: 'thinking',
				active: true,
				title: s?.line ?? 'The engine is thinking'
			};
		}
		if (phase === 'answering') {
			return {
				label: 'answering',
				value: s?.speed ? `${s.speed} tok/s` : s?.tokens ? `${figure(s.tokens)} tok` : '',
				bar: null,
				tone: 'answer',
				active: true,
				title: s?.line ?? 'The engine is writing the answer'
			};
		}
		if (phase === 'writing a tool call') {
			return {
				label: 'tool',
				value: s?.tool || 'writing',
				bar: null,
				tone: 'tool',
				active: true,
				title: s?.line ?? 'The engine is writing a tool call'
			};
		}
		// done, or no line parsed yet: the engine is between turns. Shown dim rather than hidden,
		// because the chip exists to be watched at all times. Once a turn has finished the last
		// turn's figures stay on the chip at idle weight, so it reads as "finished, and here is how
		// it went" instead of looking identical to a chip that never started.
		const done = value.last_done;
		const doneTokens = typeof done?.tokens === 'number' ? done.tokens : null;
		const doneSpeed = typeof done?.speed === 'number' ? done.speed : null;
		const doneElapsed = typeof done?.elapsed === 'number' ? done.elapsed : null;
		return {
			label: 'engine',
			value: doneTokens !== null && doneSpeed !== null ? `done ${figure(doneTokens)} tok ${doneSpeed} tok/s` : 'idle',
			bar: null as number | null,
			tone: 'done',
			active: false,
			title:
				done?.line ??
				(doneElapsed !== null ? `Last turn finished in ${doneElapsed} s` : 'Engine is between turns')
		};
	})();

	const toneClasses: Record<string, string> = {
		prefill: 'bg-sky-400',
		thinking: 'bg-violet-400',
		answer: 'bg-emerald-400',
		tool: 'bg-amber-400',
		done: 'bg-emerald-400/60',
		idle: 'bg-gray-400 dark:bg-gray-500'
	};
</script>

<!--
  No wrapper div. This component is mounted inside the composer's bottom bar, which is a flex row
  that already handles spacing, so a block-level container here is what produced the gap: the chip
  was pushed onto a line of its own and the composer row positioned itself above it. As a plain
  inline element it inherits the row's alignment and sits with the attachment and tool buttons.
-->
{#if enabled && view}
	<!-- Right-aligned and allowed to wrap the value, so a narrow phone shortens the TEXT rather
	     than clipping the whole chip. The previous version sat in the composer's attachment row
	     with max-w-[22rem], so the row gave it less width than it asked for and it rendered as
	     "engine i..." with the value cut off and no way to read it. -->
	<div class="flex justify-end">
	<span
		class="ex-pulse inline-flex min-h-[1.5rem] max-w-full flex-wrap items-center justify-end gap-1.5 px-1 py-0.5 font-mono text-[0.6875rem] leading-none text-gray-500 dark:text-gray-400"
		aria-label="engine phase"
		aria-live="polite"
		title={view.title}
	>
		<span
			class="h-1.5 w-1.5 shrink-0 rounded-full {toneClasses[view.tone] ??
				toneClasses.idle} {view.active ? 'animate-pulse' : 'opacity-50'}"
		></span>
		<span class="shrink-0 text-gray-400 dark:text-gray-500">{view.label}</span>
		{#if view.value}
			<span class="truncate text-gray-600 dark:text-gray-300">{view.value}</span>
		{/if}
		{#if view.bar !== null}
			<span
				class="h-1 w-10 shrink-0 overflow-hidden rounded-full bg-gray-200/70 dark:bg-white/10"
				title={`${view.bar}%`}
			>
				<span
					class="block h-full rounded-full {toneClasses[view.tone] ?? toneClasses.idle}"
					style="width: {view.bar}%"
				></span>
			</span>
		{/if}
	</span>
	</div>
{/if}