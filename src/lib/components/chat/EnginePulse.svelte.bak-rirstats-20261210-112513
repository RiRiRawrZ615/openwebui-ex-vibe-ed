<!-- EnginePulse: the always-on phase chip.

Reads the strata log through /ex/engine on its own timer and cares about nothing else. No message
state, no content gate, no done flag. That is the whole point: the per-message stats row answers
"how did this reply arrive", and it can only speak once there is a reply to describe, so it is
silent during prefill and thinking, which are exactly the phases where watching matters most.
This chip answers "what is the engine doing right now", and that question has an answer even
when the screen has no new text yet, or no chat open at all.

It renders at all times while the engine status setting is on: prefill with its reading progress,
thinking with its token budget, answering with the engine's own rate, tool calls with the tool
name, and a dim idle state between turns. A stale log is reported as stale instead of being
rendered as a live phase (the 585 incident rule, same as engineStatus.ts).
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
				label: 'engine log',
				value: age !== null ? `${age} s old` : 'stale',
				bar: null as number | null,
				tone: 'idle',
				active: false,
				title:
					age !== null
						? `The log has not updated for ${age} s, so no phase can be reported as current`
						: 'The log is not updating, so no phase can be reported as current'
			};
		}
		const s = value.status;
		const phase = s?.phase;
		if (phase === 'reading the prompt') {
			const pf = value.last_prefill ?? s;
			return {
				label: 'prefill',
				value: pf?.tokens ? `${figure(pf.tokens)}/${figure(pf.budget)}` : 'reading',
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
		// because the chip exists to be watched at all times.
		return {
			label: 'engine',
			value: 'idle',
			bar: null as number | null,
			tone: 'idle',
			active: false,
			title: value.last_done?.line ?? 'Engine is between turns'
		};
	})();

	const toneClasses: Record<string, string> = {
		prefill: 'bg-sky-400',
		thinking: 'bg-violet-400',
		answer: 'bg-emerald-400',
		tool: 'bg-amber-400',
		idle: 'bg-gray-400 dark:bg-gray-500'
	};
</script>

{#if enabled && view}
	<div class="ex-pulse flex justify-end px-4 pb-1" aria-label="engine phase" aria-live="polite">
		<span
			class="inline-flex items-center gap-1.5 rounded-md border border-gray-200/60 bg-gray-100/50 px-1.5 py-1 font-mono text-[0.6875rem] leading-none text-gray-500 dark:border-white/[0.06] dark:bg-white/[0.03] dark:text-gray-400"
			title={view.title}
		>
			<span
				class="h-1.5 w-1.5 shrink-0 rounded-full {toneClasses[view.tone] ??
					toneClasses.idle} {view.active ? 'animate-pulse' : 'opacity-50'}"
			></span>
			<span class="text-gray-400 dark:text-gray-500">{view.label}</span>
			{#if view.value}
				<span class="text-gray-600 dark:text-gray-300">{view.value}</span>
			{/if}
			{#if view.bar !== null}
				<span
					class="h-1 w-10 overflow-hidden rounded-full bg-gray-200/70 dark:bg-white/10"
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