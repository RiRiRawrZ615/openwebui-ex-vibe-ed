<script lang="ts">
	import { decode } from 'html-entities';
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { fade } from 'svelte/transition';

	import ChevronUp from '$lib/components/icons/ChevronUp.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Sparkles from '$lib/components/icons/Sparkles.svelte';
	import CheckCircle from '$lib/components/icons/CheckCircle.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import FullHeightIframe from '$lib/components/common/FullHeightIframe.svelte';
	import MCPApp, { type MCPAppEmbed } from '$lib/components/chat/Messages/MCPApp.svelte';

	import { settings } from '$lib/stores';

	const i18n = getContext<Writable<i18nType>>('i18n');

	export let id = '';
	export let tokens: Array<{
		summary?: string;
		text?: string;
		attributes?: {
			type?: string;
			name?: string;
			done?: string;
			id?: string;
			status?: string;
			duration?: string;
			embeds?: string;
			arguments?: string;
		};
	}> = [];

	export let messageDone = true;
	// Prose that sat between tool calls in this run. It is absorbed here rather than being
	// left to break the run (which produced a stack of one-call rows), and it is rendered
	// inside the expanded panel so the narration the model wrote is never lost.
	export let absorbed: Array<{ type?: string; text?: string }> = [];
	export let allowEmbeds = false;
	// Survives this component's remounts, which is the whole point of it. Keyed by group id.
	const groupOpenState = new Map<string, boolean>();

	export let compactPreview = false;
	export let resolvable = false;
	export let resolvingCallId = '';
	export let onResolve: (callId: string, approved: boolean) => void = () => {};

	// Keeps a scrollable panel pinned to its bottom edge while content streams in, unless the
	// reader has scrolled up to look at older content (RiRi, 2026-12-13: 'grow the box bottom
	// up'). New lines appear at the fixed bottom; older lines ride upward out of view.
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

	// MANUAL EXPANSION STICKS.
	//
	// `open` used to be a plain let seeded from the setting, and the component is keyed by token
	// INDEX in MarkdownTokens. A detail group is a container that absorbs tool calls as they
	// arrive, so every arriving call rebuilds the token and remounts this component, which reset
	// `open` back to the setting. Opening a group to read one call and then watching it snap shut
	// when the next call landed is that reset.
	//
	// So the expanded state is remembered outside the component lifetime, in a module-level map
	// keyed by the group's id. The component keeps its own `open` for reactivity, but it seeds from
	// the map and writes back on every toggle, so a remount restores what the user chose.
	//
	// Setting an explicit false is remembered too: a user who collapsed a group does not want it
	// reopening on the next call. Only "never touched" falls through to the setting.
	let open = groupOpenState.has(id)
		? groupOpenState.get(id)
		: ($settings?.expandDetails ?? false);

	$: groupOpenState.set(id, open);

	// A group whose calls are all finished does not need to stay open on its own, but a group the
	// user opened by hand stays open regardless. That is the distinction the map preserves.

	function parseJSONString(str: string) {
		try {
			return parseJSONString(JSON.parse(str));
		} catch (e) {
			return str;
		}
	}

	function isToolResultError(value: unknown): boolean {
		if (typeof value === 'string') {
			const text = value.trim().toLowerCase();
			if (
				text.startsWith('error:') ||
				text.startsWith('exception:') ||
				text.startsWith('traceback') ||
				text.startsWith('http error!')
			) {
				return true;
			}
		}

		let parsed = value;
		while (typeof parsed === 'string') {
			try {
				parsed = JSON.parse(parsed);
			} catch {
				break;
			}
		}
		if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return false;

		const result = parsed as Record<string, unknown>;
		const error = result.error;
		if (
			(typeof error === 'string' && error.trim().length > 0) ||
			(typeof error === 'object' && error !== null)
		) {
			return true;
		}

		const status = typeof result.status === 'string' ? result.status.trim().toLowerCase() : '';
		if (status === 'error' || status === 'failed') return true;

		const message = result.message;
		return (
			(result.success === false || result.ok === false) &&
			((typeof message === 'string' && message.trim().length > 0) ||
				(typeof message === 'object' && message !== null))
		);
	}

	$: toolCallCount = tokens.filter((t) => t?.attributes?.type === 'tool_calls').length;
	$: reasoningCount = tokens.filter((t) => t?.attributes?.type === 'reasoning').length;
	$: pendingToolTokens = tokens.filter(
		(t) => t?.attributes?.type === 'tool_calls' && t?.attributes?.status === 'pending'
	);
	$: hasActiveDetails = tokens.some((token) => {
		const attributes = token?.attributes;
		if (attributes?.type === 'tool_calls') {
			return (
				attributes.status !== 'rejected' &&
				attributes.status !== 'failed' &&
				attributes.status !== 'incomplete' &&
				attributes.done !== 'true'
			);
		}
		return !messageDone && attributes?.done && attributes.done !== 'true';
	});
	$: hasRejected = tokens.some(
		(t) => t?.attributes?.type === 'tool_calls' && t?.attributes?.status === 'rejected'
	);
	// ERROR IS COUNTED, NOT JUST DETECTED.
	//
	// hasError used to be a plain .some(), so ONE tool call failing painted the whole collapsed
	// group with a red X and read as "the run failed". A turn with 40 calls where one had a bad
	// argument is a normal, recoverable event, and reporting it identically to a total failure is
	// what made the icon untrustworthy.
	//
	// So the counts are tracked and the icon is proportional:
	//   all calls failed      -> red X          (something really did go wrong)
	//   some calls failed     -> amber ?        (worth a look, not a failure)
	//   none failed           -> no icon at all (see below)
	$: callTokens = tokens.filter((t) => t?.attributes?.type === 'tool_calls');
	$: errorCount = callTokens.filter(
		(t) =>
			t?.attributes?.status === 'failed' ||
			(t?.attributes?.done === 'true' && isToolResultError(decode(t?.text ?? '')))
	).length;
	$: toolCallTotal = callTokens.length;
	$: hasError = toolCallTotal > 0 && errorCount >= toolCallTotal;
	$: hasSomeErrors = errorCount > 0 && errorCount < toolCallTotal;

	$: codeInterpreterCount = tokens.filter((t) => t?.attributes?.type === 'code_interpreter').length;

	// Collect all embeds from tool_calls tokens
	$: allEmbeds = (() => {
		if (!allowEmbeds) return [];

		const result: Array<{ name: string; embed: string | MCPAppEmbed; args: string }> = [];
		for (const t of tokens) {
			if (t?.attributes?.type !== 'tool_calls') continue;
			const raw = decode(t.attributes?.embeds ?? '');
			try {
				const parsed = parseJSONString(raw);
				if (Array.isArray(parsed) && parsed.length > 0) {
					for (const embed of parsed) {
						result.push({
							name: t.attributes?.name ?? '',
							embed,
							args: decode(t.attributes?.arguments ?? '')
						});
					}
				}
			} catch {}
		}
		return result;
	})();

	$: summaryText = (() => {
		const parts = [];

		if (toolCallCount > 0) {
			// Group by tool name and show counts
			const nameCounts: Record<string, number> = {};
			tokens
				.filter((t) => t?.attributes?.type === 'tool_calls')
				.forEach((t) => {
					const name = t?.attributes?.name ?? 'tool';
					nameCounts[name] = (nameCounts[name] || 0) + 1;
				});

			const toolParts = Object.entries(nameCounts).map(([name, count]) =>
				count > 1 ? `${count} ${name}` : name
			);
			parts.push(...toolParts);
		}

		if (codeInterpreterCount > 0) {
			if (codeInterpreterCount === 1) {
				parts.push($i18n.t('Ran {{COUNT}} analysis', { COUNT: codeInterpreterCount }));
			} else {
				parts.push($i18n.t('Ran {{COUNT}} analyses', { COUNT: codeInterpreterCount }));
			}
		}

		const detail = parts.join(', ');
		return detail;
	})();

	$: prefixText = hasActiveDetails ? $i18n.t('Exploring') : $i18n.t('Explored');
</script>

<!-- Tool activity, presented as a card in the same shape as the Tasks panel: a bordered
     rounded container whose header carries the summary and a chevron on the far right, and
     whose body holds the individual calls. Collapsed by default, because the transcript the
     user reads is the prose; the transcript of how it was produced is reference material. -->
<div {id} class="relative my-2 w-full min-w-0 rounded-2xl bg-white dark:bg-gray-900">
	<div class="flex w-full min-w-0 items-center gap-2 px-3.5 py-2">
		<div
			role="button"
			tabindex="0"
			class="flex-1 min-w-0 text-left {compactPreview
				? 'text-xs'
				: 'text-[0.8125rem]'} text-gray-600 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200 transition cursor-pointer"
			aria-label={$i18n.t('Toggle details')}
			aria-expanded={open}
			on:click={() => {
				open = !open;
			}}
			on:keydown={(event) => {
				if (event.key === 'Enter' || event.key === ' ') {
					event.preventDefault();
					open = !open;
				}
			}}
		>
			<div class="flex items-center gap-1.5 min-w-0">
				<!-- Status icon -->
				{#if hasActiveDetails}
					<div>
						<Spinner className="size-4" />
					</div>
				{:else if hasRejected}
					<div class="text-red-400 dark:text-red-500" title="A tool call was refused">
						<XMark className="size-4" strokeWidth="2.5" />
					</div>
				{:else if hasError}
					<!-- Every call in this group failed. -->
					<div class="text-red-500 dark:text-red-400" title="All {toolCallTotal} tool calls failed">
						<XMark className="size-4" strokeWidth="2.5" />
					</div>
				{:else if hasSomeErrors}
					<!-- Some failed, which is recoverable and common. A question mark is honest: it
					     says "look if you want", not "this run broke". -->
					<div
						class="text-amber-500 dark:text-amber-400"
						title="{errorCount} of {toolCallTotal} tool calls failed"
					>
						<span class="font-medium">?</span>
					</div>
				{:else if hasActiveDetails === false && toolCallCount > 0}
					<!-- NO CHECKMARK.
					     A green tick on a collapsed group claims "these calls succeeded", but the group
					     is a container, not a call: it cannot know that, and it was saying it while
					     some calls inside had failed. A finished group that had no failures simply
					     carries no icon. The only states worth a mark are the ones the reader needs to
					     act on: running, refused, all-failed, some-failed. -->
					<div></div>
				{:else}
					<div class="text-gray-400 dark:text-gray-500">
						<Sparkles className="size-3.5" />
					</div>
				{/if}

				<!-- Summary text -->
				<div class="flex-1 line-clamp-1">
					<span class="text-gray-600 dark:text-gray-300 {hasActiveDetails ? 'shimmer' : ''}"
						>{prefixText}</span
					>
					{#if summaryText}
						<span class="text-gray-400 dark:text-gray-500">{summaryText}</span>
					{/if}
				</div>

				{#if resolvable && pendingToolTokens.length === 1 && pendingToolTokens[0]?.attributes?.name !== 'ask_user'}
					{@const pendingCallId = pendingToolTokens[0]?.attributes?.id ?? ''}
					<span class="flex gap-1 shrink-0">
						<button
							type="button"
							class="tool-call-allow-button text-[0.6875rem] px-2.5 py-0.5 rounded-md text-gray-600 dark:text-gray-300 bg-gray-100 dark:bg-white/8 hover:bg-gray-200 dark:hover:bg-white/12 transition-colors duration-100 disabled:opacity-50"
							disabled={!pendingCallId || resolvingCallId === pendingCallId}
							on:click|stopPropagation={() => onResolve(pendingCallId, true)}
						>
							{$i18n.t('Allow')}
						</button>
						<button
							type="button"
							class="tool-call-deny-button text-[0.6875rem] px-2 py-0.5 rounded-md text-gray-400 dark:text-gray-500 hover:text-gray-600 dark:hover:text-gray-300 transition-colors duration-100 disabled:opacity-50"
							disabled={!pendingCallId || resolvingCallId === pendingCallId}
							on:click|stopPropagation={() => onResolve(pendingCallId, false)}
						>
							{$i18n.t('Deny')}
						</button>
					</span>
				{:else}
					<!-- Chevron -->
					<div class="flex shrink-0 self-center text-gray-400 dark:text-gray-500">
						{#if open}
							<ChevronUp strokeWidth="3.5" className="size-3" />
						{:else}
							<ChevronDown strokeWidth="3.5" className="size-3" />
						{/if}
					</div>
				{/if}
			</div>
		</div>
	</div>

	{#if !open && resolvable && pendingToolTokens.length > 1}
		<div class="mt-1 space-y-0.5">
			{#each pendingToolTokens as token}
				{@const pendingCallId = token?.attributes?.id ?? ''}
				<div class="flex items-center gap-2 py-1 px-1">
					<span class="text-xs text-gray-500 dark:text-gray-400 flex-1 min-w-0 line-clamp-1">
						{token?.attributes?.name ?? $i18n.t('tool')}
					</span>
					{#if token?.attributes?.name !== 'ask_user'}
						<span class="flex gap-1 shrink-0">
							<button
								type="button"
								class="tool-call-allow-button text-[0.6875rem] px-2.5 py-0.5 rounded-md text-gray-600 dark:text-gray-300 bg-gray-100 dark:bg-white/8 hover:bg-gray-200 dark:hover:bg-white/12 transition-colors duration-100 disabled:opacity-50"
								disabled={!pendingCallId || resolvingCallId === pendingCallId}
								on:click={() => onResolve(pendingCallId, true)}
							>
								{$i18n.t('Allow')}
							</button>
							<button
								type="button"
								class="tool-call-deny-button text-[0.6875rem] px-2 py-0.5 rounded-md text-gray-400 dark:text-gray-500 hover:text-gray-600 dark:hover:text-gray-300 transition-colors duration-100 disabled:opacity-50"
								disabled={!pendingCallId || resolvingCallId === pendingCallId}
								on:click={() => onResolve(pendingCallId, false)}
							>
								{$i18n.t('Deny')}
							</button>
						</span>
					{/if}
				</div>
			{/each}
		</div>
	{/if}

	{#if open}
		<!-- Floating panel, bottom edge anchored just above this card so the chips underneath
		     never move: as tokens stream in the panel grows UPWARD instead of pushing them down
		     (RiRi, 2026-12-13). Fade only; the old height slide re-laid out everything below on
		     every frame. -->
		<div
			use:stickToBottom
			in:fade={{ duration: 120 }}
			out:fade={{ duration: 80 }}
			class="absolute bottom-full left-0 right-0 z-20 mb-1 max-h-[40vh] overflow-y-auto overflow-x-hidden rounded-2xl border border-gray-200/80 dark:border-gray-800 bg-white dark:bg-gray-900 px-3.5 py-2 shadow-lg space-y-0.5"
		>
			{#if absorbed.length > 0}
				<!-- Narration that sat between the calls in this run, shown in the order it was
				     written so the run reads as a transcript rather than a bare call list. -->
				<div class="mb-1.5 space-y-1">
					{#each absorbed as prose, proseIdx}
						{#if prose?.text?.trim()}
							<p
								class="text-xs text-gray-500 dark:text-gray-400 px-1 whitespace-pre-wrap break-words"
							>
								{prose.text.trim()}
							</p>
						{/if}
					{/each}
				</div>
			{/if}
			<div class="mb-1">
				<slot name="content" />
			</div>
		</div>
	{/if}

	{#if allEmbeds.length > 0}
		{#each allEmbeds as embedItem, idx}
			<div id={`${id}-embed-${idx}`}>
				{#if typeof embedItem.embed === 'object' && embedItem.embed?.type === 'mcp_app'}
					{#key embedItem.embed}<MCPApp app={embedItem.embed} />{/key}
				{:else if typeof embedItem.embed === 'string'}
					<FullHeightIframe
						src={embedItem.embed}
						args={embedItem.args}
						allowScripts={true}
						allowForms={$settings?.iframeSandboxAllowForms ?? false}
						allowSameOrigin={$settings?.iframeSandboxAllowSameOrigin ?? false}
						allowPopups={true}
					/>
				{/if}
			</div>
		{/each}
	{/if}
</div>
