<script lang="ts">
	import { commentSurface, contentHash } from '$lib/components/comments/anchors';
	import { getContext } from 'svelte';
	import Collapsible from '$lib/components/common/Collapsible.svelte';
	import Image from '$lib/components/common/Image.svelte';
	import ToolCallDisplay from '$lib/components/common/ToolCallDisplay.svelte';
	import ToolOutputFile from './ToolOutputFile.svelte';

	// Open-state persistence for the thinking Collapsibles. Svelte reassigns exported props
	// from the parent on every parent re-render, so a rebuilt token (a new thought landing)
	// used to overwrite the user's expanded state and snap the block closed. The open flags
	// live here now, keyed by message+token, and Collapsible binds to them.
	const openStates: Record<string, boolean> = {};
	import { resolveChatMessageToolCall } from '$lib/apis/chats';
	import { settings } from '$lib/stores';
	import { resolveExSettings } from '$lib/utils/exSettings';
	import { toast } from 'svelte-sonner';

	import Markdown from './Markdown.svelte';
	import ConsecutiveDetailsGroup from './Markdown/ConsecutiveDetailsGroup.svelte';
	import ContextCompactionLabel from './ContextCompactionLabel.svelte';
	import {
		buildOutputDisplayItems,
		setThinkingDisplayMode,
		type OutputDetailToken,
		type OutputDisplayItem,
		type OutputItem
	} from './structuredOutput';

	export let id = '';
	export let chatId = '';
	export let messageId = '';
	export let output: OutputItem[] = [];
	export let done = true;
	export let model = null;
	export let save = false;
	export let preview = false;
	export let commentToolbarId: string | undefined = undefined;
	export let compactPreview = false;
	export let renderMarkdown = true;

	// Set before the display items are built, so the formatter sees the mode. Reading it here rather
	// than threading it through ContentRenderer keeps the change to the two files that own it.
	setThinkingDisplayMode(resolveExSettings($settings).thinkingDisplay);
	export let editCodeBlock = true;
	export let topPadding = false;
	export let allowEmbeds = false;
	export let sourceIds: string[] = [];
	export let formatMessageContent: (content: string) => string = (content) => content;
	export let onSave: any = () => {};
	export let onSourceClick: any = () => {};
	export let onTaskClick: any = () => {};
	export let onUpdate: any = () => {};
	export let onPreview: any = () => {};
	export let onToolCallResolved: any = () => {};

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const getDetailTitle = (detailToken: OutputDetailToken): any => detailToken.summary;
	const getDetailAttributes = (detailToken: OutputDetailToken): any => detailToken.attributes;
	let resolvingCallId = '';

	const resolveToolCall = async (callId: string, approved: boolean) => {
		if (!chatId || !messageId || !callId || resolvingCallId) {
			return;
		}

		resolvingCallId = callId;
		try {
			const res = await resolveChatMessageToolCall(
				localStorage.token,
				chatId,
				messageId,
				callId,
				approved ? 'approve' : 'reject'
			);
			onToolCallResolved(res);
		} catch (err) {
			toast.error(String(err));
		} finally {
			resolvingCallId = '';
		}
	};

	$: detailButtonClassName = `py-0.5 ${
		compactPreview ? 'text-xs' : 'text-[0.9375rem]'
	} text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 transition`;

	$: displayItems = buildOutputDisplayItems(output) as OutputDisplayItem[];

	// 'expand' mode marks each reasoning token with open=true; the Collapsible binds to openStates,
	// so the flag has to be seeded into the map the first time a token is seen or the setting would
	// have no visible effect (RiRi, 2027-01-01).
	$: displayItems.forEach((d) => {
		const token = (d as { token?: { open?: boolean } }).token;
		if (!token?.open) return;
		const key = `reason-${messageId}-${d.id}`;
		if (openStates[key] === undefined) openStates[key] = true;
	});
</script>

{#each displayItems as displayItem, displayIndex (displayItem.id)}
	{@const prevIsMessage = displayIndex > 0 && displayItems[displayIndex - 1]?.type === 'message'}
	{#if displayItem.type === 'message'}
		{#if renderMarkdown}
			<div
				class="markdown-prose rounded-3xl bg-gray-200 dark:bg-gray-900 px-3 py-2 {prevIsMessage ? 'mt-2' : ''}"
				use:commentSurface={{
					resource_type: 'chat',
					resource_id: chatId,
					target_type: 'chat_message',
					target_id: messageId,
					surface_id: displayItem.id,
					content_hash: contentHash(displayItem.text),
					enabled: done && !compactPreview && !!chatId,
					toolbar_id: commentToolbarId
				}}
			>
				<Markdown
					id={`${id}-${displayItem.id}`}
					{chatId}
					{messageId}
					content={formatMessageContent(displayItem.text)}
					{model}
					{save}
					{preview}
					{compactPreview}
					{done}
					{allowEmbeds}
					{editCodeBlock}
					{topPadding}
					{sourceIds}
					{onSourceClick}
					{onTaskClick}
					{onToolCallResolved}
					{onSave}
					{onUpdate}
					{onPreview}
				/>
			</div>
		{:else}
			<div
				class="whitespace-pre-wrap text-[0.9375rem] rounded-3xl bg-gray-200 dark:bg-gray-900 px-3 py-2 {prevIsMessage ? 'mt-2' : ''}"
				use:commentSurface={{
					resource_type: 'chat',
					resource_id: chatId,
					target_type: 'chat_message',
					target_id: messageId,
					surface_id: displayItem.id,
					content_hash: contentHash(displayItem.text),
					enabled: done && !compactPreview && !!chatId,
					toolbar_id: commentToolbarId
				}}
			>
				{displayItem.text}
			</div>
		{/if}
	{:else if displayItem.type === 'image'}
		<Image src={displayItem.src} alt={$i18n.t('Generated Image')} />
	{:else if displayItem.type === 'reasoning'}
		<!-- Thinking, in the flow. Collapsed by default; the header shows the duration. -->
		<Collapsible
			id={`${id}-${displayItem.id}`}
			title={displayItem.token.summary}
			attributes={displayItem.token.attributes}
			messageDone={done}
			bind:open={openStates[`reason-${messageId}-${displayItem.id}`]}
			className="mb-1.5"
			buttonClassName="w-fit py-0.5 text-xs text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 transition"
			chevronClassName="size-2.5"
			chevronStrokeWidth="3"
			chevron={true}
		>
			<!-- Thinking is deliberately NOT the same type as the answer.
			     The body used to inherit .markdown-prose, which is !text-[0.9375rem] with relaxed
			     leading, so a reasoning block rendered LARGER and looser than the reply it was
			     reasoning about. That is backwards: it draws the eye to the working and away from
			     the answer. Now it is one step down in size, italic, and quieter in colour, so it
			     reads as margin notes rather than as the main voice.
			     Size is 0.875rem against the answer's 0.9375rem, and the italic is scoped to the
			     prose paragraphs rather than the container, because italics would otherwise hit
			     code blocks and math too. -->
			<!-- A BOX, not a left rule.
			     The left rule was doubled. Reasoning routinely contains "> " blockquotes, and
			     .markdown-prose-sm gives every blockquote its own border-s-2, so the wrapper's
			     rule and the quote's rule appeared side by side as two parallel bars with a gap
			     between them. A boxed surface has no competing edge to collide with, so the same
			     nesting reads correctly, and it recedes through the background rather than a line.
			     The box is inset (mx-0.5) so it does not fight the reply's own text column, and it
			     sits on a translucent surface so it works in both light and dark without a hard
			     border colour that would need checking against the theme. -->
			<div
				slot="content"
				class="markdown-prose-sm thinking-prose mt-1.5 mb-2 mx-0.5 rounded-lg bg-gray-50/60 px-3 py-2 text-gray-500 dark:bg-white/[0.03] dark:text-gray-400"
			>
				<!-- The class goes on THIS wrapper, not on <Markdown>. Markdown.svelte declares no
				     class prop and forwards no rest props, so a class passed to it is silently
				     dropped. The answer does the same thing: ContentRenderer wraps it in a
				     markdown-prose div. Passing the class to the component was the first attempt
				     at this fix and it rendered nothing at all. -->
				<Markdown
					id={`${id}-${displayItem.id}-md`}
					{chatId}
					{messageId}
					content={displayItem.token.text}
					{model}
					{save}
					{preview}
					{compactPreview}
					{done}
					{allowEmbeds}
					{editCodeBlock}
					{topPadding}
					{sourceIds}
					{onSourceClick}
					{onTaskClick}
					{onToolCallResolved}
					{onSave}
					{onUpdate}
					{onPreview}
				/>
			</div>
		</Collapsible>
{:else if displayItem.type === 'reasoning_group'}
	<Collapsible
		id={`${id}-${displayItem.id}`}
		title={`Thoughts (${displayItem.tokens.length})`}
		attributes={null}
		messageDone={done}
		active={!done && displayItem.tokens.some((t) => t?.attributes?.done === 'false')}
		bind:open={openStates[`group-${messageId}-${displayItem.id}`]}
		className="mb-1.5"
		buttonClassName="w-fit py-0.5 text-xs text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 transition"
		chevronClassName="size-2.5"
		chevronStrokeWidth="3"
		chevron={true}
	>
		<div slot="content" class="ms-1 ps-3 flex flex-col gap-1 border-s-2 border-gray-200/60 dark:border-gray-800">
			{#each displayItem.tokens as token, tokenIndex (token.attributes?.id ?? tokenIndex)}
				<Collapsible
					id={`${id}-${displayItem.id}-${tokenIndex}`}
					title={token.summary}
					attributes={token.attributes}
					messageDone={done}
					bind:open={openStates[`thought-${messageId}-${displayItem.id}-${token.attributes?.id ?? tokenIndex}`]}
					className="w-full"
					buttonClassName="w-fit py-0.5 text-xs text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 transition"
					chevronClassName="size-2.5"
					chevronStrokeWidth="3"
					chevron={true}
				>
					<div
						slot="content"
						class="markdown-prose-sm thinking-prose mt-1.5 mb-2 mx-0.5 rounded-lg bg-gray-50/60 px-3 py-2 text-gray-500 dark:bg-white/[0.03] dark:text-gray-400"
					>
						<Markdown
							id={`${id}-${displayItem.id}-${tokenIndex}-md`}
							{chatId}
							{messageId}
							content={token.text}
							{model}
							{save}
							{preview}
							{compactPreview}
							{done}
							{allowEmbeds}
							{editCodeBlock}
							{topPadding}
							{sourceIds}
							{onSourceClick}
							{onTaskClick}
							{onToolCallResolved}
							{onSave}
							{onUpdate}
							{onPreview}
						/>
					</div>
				</Collapsible>
			{/each}
		</div>
	</Collapsible>
	{:else if displayItem.type === 'detail_group'}
		<ConsecutiveDetailsGroup
			id={`${id}-${displayItem.id}`}
			tokens={displayItem.tokens}
			messageDone={done}
			{compactPreview}
			{allowEmbeds}
			resolvable={!!chatId && !!messageId && save}
			{resolvingCallId}
			onResolve={resolveToolCall}
		>
			<div slot="content">
				{#each displayItem.tokens as detailToken, detailIndex}
					{#if detailToken.attributes?.type === 'tool_calls'}
						<ToolCallDisplay
							id={`${id}-${displayItem.id}-${detailIndex}-tool-call`}
							attributes={detailToken.attributes}
							resultContent={detailToken.text}
							grouped={true}
							resolvable={!!chatId && !!messageId && save}
							resolving={resolvingCallId === detailToken.attributes?.id}
							onResolve={(approved) => resolveToolCall(detailToken.attributes?.id ?? '', approved)}
							open={$settings?.expandDetails ?? false}
							className="w-full"
							buttonClassName={detailButtonClassName}
						/>
					{:else if detailToken.text?.length > 0}
						<Collapsible
							title={getDetailTitle(detailToken)}
							open={$settings?.expandDetails ?? false}
							attributes={getDetailAttributes(detailToken)}
							messageDone={done}
							className="w-full"
							buttonClassName={detailButtonClassName}
						>
							<div class="mb-1.5" slot="content">
								<div class="markdown-prose">
									<Markdown
										id={`${id}-${displayItem.id}-${detailIndex}-detail`}
										{chatId}
										{messageId}
										content={detailToken.text}
										{done}
										{allowEmbeds}
										{save}
										{preview}
										{compactPreview}
										{editCodeBlock}
										{onToolCallResolved}
									/>
								</div>
							</div>
						</Collapsible>
					{:else}
						<Collapsible
							title={getDetailTitle(detailToken)}
							open={false}
							disabled={true}
							attributes={getDetailAttributes(detailToken)}
							messageDone={done}
							className="w-full"
							buttonClassName={detailButtonClassName}
						/>
					{/if}
				{/each}
			</div>
		</ConsecutiveDetailsGroup>
	{:else if displayItem.type === 'file'}
		{#if displayItem.item?.displayed || $settings?.terminalFileDisplay === 'inline'}
			<ToolOutputFile item={displayItem.item} {chatId} />
		{/if}
	{:else if displayItem.type === 'context_compaction'}
		<ContextCompactionLabel summary={displayItem.summary} {compactPreview} />
	{:else}
		{@const detailToken = displayItem.token}
		{#if detailToken.attributes?.type === 'tool_calls'}
			<ToolCallDisplay
				id={`${id}-${displayItem.id}-tool-call`}
				attributes={detailToken.attributes}
				resultContent={detailToken.text}
				{allowEmbeds}
				resolvable={!!chatId && !!messageId && save}
				resolving={resolvingCallId === detailToken.attributes?.id}
				onResolve={(approved) => resolveToolCall(detailToken.attributes?.id ?? '', approved)}
				open={$settings?.expandDetails ?? false}
				className="w-full space-y-2"
				buttonClassName={detailButtonClassName}
			/>
		{:else if detailToken.text?.length > 0}
			<Collapsible
				title={getDetailTitle(detailToken)}
				open={$settings?.expandDetails ?? false}
				attributes={getDetailAttributes(detailToken)}
				messageDone={done}
				className="w-full space-y-2"
				buttonClassName={detailButtonClassName}
			>
				<div class="mb-1.5" slot="content">
					<div class="markdown-prose">
						<Markdown
							id={`${id}-${displayItem.id}-detail`}
							{chatId}
							{messageId}
							content={detailToken.text}
							{done}
							{allowEmbeds}
							{save}
							{preview}
							{compactPreview}
							{editCodeBlock}
							{onToolCallResolved}
						/>
					</div>
				</div>
			</Collapsible>
		{:else}
			<Collapsible
				title={getDetailTitle(detailToken)}
				open={false}
				disabled={true}
				attributes={getDetailAttributes(detailToken)}
				messageDone={done}
				className="w-full space-y-2"
				buttonClassName={detailButtonClassName}
			/>
		{/if}
	{/if}
{/each}
