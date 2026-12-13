<script lang="ts">
	import { decode } from 'html-entities';
	import { v4 as uuidv4 } from 'uuid';

	import { getContext } from 'svelte';
	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	import dayjs from '$lib/dayjs';
	import duration from 'dayjs/plugin/duration';
	import relativeTime from 'dayjs/plugin/relativeTime';

	dayjs.extend(duration);
	dayjs.extend(relativeTime);

	import { slide, fade } from 'svelte/transition';
	import { quintOut } from 'svelte/easing';

	import ChevronUp from '../icons/ChevronUp.svelte';
	import ChevronDown from '../icons/ChevronDown.svelte';
	import Spinner from './Spinner.svelte';

	export let open = false;

	export let className = '';
	export let buttonClassName =
		'w-fit py-1 text-[0.9375rem] text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 transition';

	export let id = '';
	export let title = null;
	export let attributes = null;
	export let chevronClassName = 'size-3';
	export let chevronStrokeWidth = '2.75';

	export let chevron = false;
	export let grow = false;

	export let disabled = false;
	export let messageDone = false;
	export let hide = false;
	// Opt-in for the thought surfaces (RiRi, 2026-12-13): render the expanded body as a panel
	// floating ABOVE the header instead of in flow below it. In flow, every streamed token grew
	// the body and shoved the chips underneath down with it. Anchored above the header with its
	// bottom edge fixed, the panel grows upward as content streams in and nothing below moves.
	export let growUp = false;
	// Shows the spinner + shimmer while the thing inside is active, independent of the legacy
	// attributes.done sentinel. Used by the 'Thoughts (N)' group header, which passes no
	// attributes and so could never spin before.
	export let active = false;

	// Keeps a scrollable panel pinned to its bottom edge while content streams in, unless the
	// reader has scrolled up to look at older content. New lines appear at the fixed bottom;
	// older lines ride upward out of view. This is the 'grow the box bottom up' behaviour.
	function stickToBottom(node: HTMLElement) {
		let userScrolledUp = false;
		const onScroll = () => {
			const gap = node.scrollHeight - node.scrollTop - node.clientHeight;
			userScrolledUp = gap > 48;
		};
		const stick = () => {
			if (!userScrolledUp) node.scrollTop = node.scrollHeight;
		};
		node.addEventListener('scroll', onScroll, { passive: true });
		const mo = new MutationObserver(stick);
		mo.observe(node, { childList: true, subtree: true, characterData: true });
		stick();
		return {
			destroy() {
				mo.disconnect();
				node.removeEventListener('scroll', onScroll);
			}
		};
	}

	export let onChange: Function = () => {};

	const toggleOpen = () => {
		if (disabled) {
			return;
		}

		open = !open;
		onChange(open);
	};

	const collapsibleId = uuidv4();
</script>

<div {id} class={className} class:relative={growUp}>
	{#if title !== null}
		<button
			type="button"
			class="{buttonClassName} block text-start disabled:cursor-default"
			aria-expanded={open}
			{disabled}
			on:click={toggleOpen}
		>
			<div
				class=" w-full flex items-center justify-between gap-2 {active ||
				(attributes?.done && attributes?.done !== 'true' && !messageDone)
					? 'shimmer'
					: ''}
			"
			>
				{#if active || (attributes?.done && attributes?.done !== 'true' && !messageDone)}
					<div>
						<Spinner className="size-4" />
					</div>
				{/if}

				<div class="">
					{#if attributes?.type === 'reasoning'}
						{#if (attributes?.done === 'true' || messageDone) && attributes?.duration}
							{#if attributes.duration < 1}
								{$i18n.t('Thought for less than a second')}
							{:else if attributes.duration < 60}
								{$i18n.t('Thought for {{DURATION}} seconds', {
									DURATION: attributes.duration
								})}
							{:else}
								{$i18n.t('Thought for {{DURATION}}', {
									DURATION: dayjs
										.duration(attributes.duration, 'seconds')
										.locale($i18n.language)
										.humanize()
								})}
							{/if}
						{:else if attributes?.done === 'true' || messageDone}
							{$i18n.t('Thought')}
						{:else}
							{$i18n.t('Thinking...')}
						{/if}
					{:else if attributes?.type === 'code_interpreter'}
						{#if attributes?.done === 'true' || messageDone}
							{$i18n.t('Analyzed')}
						{:else}
							{$i18n.t('Analyzing...')}
						{/if}
					{:else}
						{title}
					{/if}
				</div>

				{#if !disabled}
					<div class="flex self-center translate-y-[1px]">
						{#if open}
							<ChevronUp strokeWidth={chevronStrokeWidth} className={chevronClassName} />
						{:else}
							<ChevronDown strokeWidth={chevronStrokeWidth} className={chevronClassName} />
						{/if}
					</div>
				{/if}
			</div>
		</button>
	{:else}
		<!-- svelte-ignore a11y-no-static-element-interactions -->
		<!-- svelte-ignore a11y-click-events-have-key-events -->
		<div
			class="{buttonClassName} cursor-pointer"
			on:click={(e) => {
				e.stopPropagation();
				toggleOpen();
			}}
		>
			<div>
				<div class="flex items-start justify-between">
					<slot {open} />

					{#if chevron}
						<div class="flex self-start translate-y-1">
							{#if open}
								<ChevronUp strokeWidth={chevronStrokeWidth} className={chevronClassName} />
							{:else}
								<ChevronDown strokeWidth={chevronStrokeWidth} className={chevronClassName} />
							{/if}
						</div>
					{/if}
				</div>

				{#if grow}
					{#if open && !hide}
						<div
							transition:slide={{ duration: 300, easing: quintOut, axis: 'y' }}
							on:click={(e) => {
								e.stopPropagation();
							}}
						>
							<slot name="content" />
						</div>
					{/if}
				{/if}
			</div>
		</div>
	{/if}

	{#if growUp}
		{#if open && !hide}
			<!-- Floating panel: bottom edge fixed just above the header, grows upward as content
			     streams in, internal scroll capped at 40vh with bottom-stick. Fade only, no height
			     animation: the old slide pushed everything below the block on every frame. -->
			<div
				use:stickToBottom
				in:fade={{ duration: 120 }}
				out:fade={{ duration: 80 }}
				class="absolute bottom-full left-0 right-0 z-20 mb-1 max-h-[40vh] overflow-y-auto overflow-x-hidden rounded-2xl border border-gray-200/80 dark:border-gray-800 bg-white dark:bg-gray-900 px-3 py-2 shadow-lg"
			>
				<slot name="content" />
			</div>
		{/if}
	{:else if !grow}
		{#if open && !hide}
			<div transition:slide={{ duration: 300, easing: quintOut, axis: 'y' }}>
				<slot name="content" />
			</div>
		{/if}
	{/if}
</div>
