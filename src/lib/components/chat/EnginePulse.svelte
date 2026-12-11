<!-- EnginePulse: the engine phase chip. Rebuilt 2026-12-11 on RiRi request.

One element, no wrapper div, and every layout rule in the scoped style block below so no rule
depends on a generated utility class existing. The old markup was a span carrying a long Tailwind
class list, and an arbitrary max-width in that list emitted no CSS at all, so the cap never
applied and the chip stretched to its container and painted a full-width bar.

Data logic unchanged: poll /ex/engine every 2s, derive one view state, render it.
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
		if (value.live === false) {
			const age = typeof value.age_seconds === 'number' ? value.age_seconds : null;
			return {
				label: 'engine',
				value: 'idle',
				bar: null as number | null,
				tone: 'idle',
				active: false,
				title:
					age !== null
						? `The engine log has not updated for ${age} s, so no phase is reported as current`
						: 'The engine log is not updating, so no phase is reported as current'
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
{#if enabled && view}
  <span class='ex-pulse' class:is-active={view.active} aria-label='engine phase' aria-live='polite' title={view.title}>
    <i class='dot {toneClasses[view.tone] ?? toneClasses.idle}'></i>
    <span class='label'>{view.label}</span>
    {#if view.value}
      <span class='value'>{view.value}</span>
    {/if}
    {#if view.bar !== null}
      <span class='bar' title={String(view.bar)}><i class={toneClasses[view.tone] ?? toneClasses.idle} style='width: {view.bar}%'></i></span>
    {/if}
  </span>
{/if}

<style>
  /* Self contained. No utility classes, so nothing here can be silently dropped. */
  .ex-pulse {
    display: inline-flex;
    width: fit-content;
    max-width: 20rem;
    min-height: 1.5rem;
    align-items: center;
    flex-wrap: nowrap;
    gap: 0.375rem;
    overflow: hidden;
    white-space: nowrap;
    border-radius: 1rem;
    border: 1px solid var(--color-gray-50, #f9fafb);
    background-color: var(--color-white, #ffffff);
    padding: 0.25rem 0.5rem;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.6875rem;
    line-height: 1;
    color: var(--color-gray-500, #6b7280);
  }
  :global(html.dark) .ex-pulse {
    border-color: var(--color-gray-850, #262626);
    background-color: var(--color-gray-900, #171717);
    color: var(--color-gray-400, #9ca3af);
  }
  .ex-pulse .dot {
    display: inline-block;
    height: 0.375rem;
    width: 0.375rem;
    flex: 0 0 auto;
    border-radius: 9999px;
    opacity: 0.5;
  }
  .ex-pulse.is-active .dot {
    opacity: 1;
    animation: ex-pulse-breathe 1.6s ease-in-out infinite;
  }
  .ex-pulse .label {
    flex: 0 0 auto;
    color: var(--color-gray-400, #9ca3af);
  }
  :global(html.dark) .ex-pulse .label {
    color: var(--color-gray-500, #6b7280);
  }
  .ex-pulse .value {
    flex: 0 1 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--color-gray-600, #4b5563);
  }
  :global(html.dark) .ex-pulse .value {
    color: var(--color-gray-300, #d4d4d4);
  }
  .ex-pulse .bar {
    display: block;
    height: 0.25rem;
    width: 2.5rem;
    flex: 0 0 auto;
    overflow: hidden;
    border-radius: 9999px;
    background-color: rgba(0, 0, 0, 0.08);
  }
  :global(html.dark) .ex-pulse .bar {
    background-color: rgba(255, 255, 255, 0.1);
  }
  .ex-pulse .bar > i {
    display: block;
    height: 100%;
    border-radius: 9999px;
  }
  @keyframes ex-pulse-breathe {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.35; }
  }
</style>
