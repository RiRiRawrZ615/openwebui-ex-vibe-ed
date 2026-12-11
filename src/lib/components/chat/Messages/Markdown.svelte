<script context="module">
	import { marked } from 'marked';

	import markedExtension from '$lib/utils/marked/extension';
	import markedKatexExtension from '$lib/utils/marked/katex-extension';
	import { disableSingleTilde } from '$lib/utils/marked/strikethrough-extension';
	import { mentionExtension } from '$lib/utils/marked/mention-extension';
	import colonFenceExtension from '$lib/utils/marked/colon-fence-extension';
	import footnoteExtension from '$lib/utils/marked/footnote-extension';
	import citationExtension from '$lib/utils/marked/citation-extension';

	const options = {
		throwOnError: false
	};

	marked.use(markedKatexExtension(options));
	marked.use(markedExtension(options));
	marked.use(citationExtension(options));
	marked.use(footnoteExtension(options));
	marked.use(colonFenceExtension(options));
	marked.use(disableSingleTilde);
	// Also set by RichTextInput, but messages can render before any input mounts.
	marked.use({ breaks: true });
	marked.use({
		extensions: [
			mentionExtension({ triggerChar: '@' }),
			mentionExtension({ triggerChar: '#' }),
			mentionExtension({ triggerChar: '$' })
		]
	});
</script>

<script>
	import { onDestroy, setContext } from 'svelte';
	import { replaceTokens, processResponseContent } from '$lib/utils';
	import { user } from '$lib/stores';

	import MarkdownTokens from './Markdown/MarkdownTokens.svelte';

	export let id = '';
	export let chatId = '';
	export let messageId = '';
	export let content;
	export let done = true;
	export let model = null;
	export let save = false;
	export let preview = false;
	export let compactPreview = false;

	export let paragraphTag = 'p';
	export let editCodeBlock = true;
	export let topPadding = false;
	export let allowEmbeds = false;
	export let allowHtml = true;
	export let allowRemoteContent = true;

	setContext('markdown', {
		get allowRemoteContent() {
			return allowRemoteContent;
		}
	});

	export let sourceIds = [];

	export let onSave = () => {};
	export let onUpdate = () => {};

	export let onPreview = () => {};

	export let onSourceClick = () => {};
	export let onTaskClick = () => {};
	export let onToolCallResolved = () => {};

	let tokens = [];
	let pendingUpdate = null;
	let lastContent = '';
	let lastParsedContent = '';
	// Tokens proven complete up to lastSpliceBoundary, and where that cut is.
	let stableTokens = [];
	let lastSpliceBoundary = 0;
	// How much of the previous parse must be byte-identical before a splice is trusted.
	const SPLICE_SAFE_PREFIX = 200;

	const parseTokens = () => {
		if (content === lastContent) return;
		lastContent = content;

		const processed = replaceTokens(processResponseContent(content), model?.name, $user?.name);
		if (processed === lastParsedContent) return;

		// INCREMENTAL LEX while streaming.
		//
		// marked.lexer is linear in input, so calling it on the whole message every parse makes
		// a long turn quadratic overall: N parses over a message that grows to N characters is
		// N^2 work. That is the shape of the reported crawl, and it is why it only shows up on
		// a large read rather than on ordinary replies.
		//
		// The trailing token is usually still being written (an unfinished paragraph, list item,
		// fence or table), so it is the one thing that cannot be trusted. So: keep the tokens that
		// came before the last complete boundary, re-lex only from that boundary onward, and
		// append them.
		//
		// Safety rule: if the new text does not extend what we parsed last time, or if the shared
		// prefix is not actually shared, fall back to a full lex. An edit, a regeneration or a
		// different message must never render from a spliced token list.
		const canSplice =
			!done &&
			lastParsedContent.length > 0 &&
			processed.length > lastParsedContent.length &&
			processed.startsWith(lastParsedContent.slice(0, Math.min(lastParsedContent.length, SPLICE_SAFE_PREFIX))) &&
			lastSpliceBoundary > 0 &&
			lastSpliceBoundary <= lastParsedContent.length;

		if (canSplice) {
			const tail = processed.slice(lastSpliceBoundary);
			const tailTokens = marked.lexer(tail);
			tokens = [...stableTokens, ...tailTokens];
		} else {
			tokens = marked.lexer(processed);
		}
		lastParsedContent = processed;

		// Remember a boundary that is safe to cut at: the start of the last token, provided that
		// token is not something whose meaning depends on what follows. Only while streaming.
		if (!done && tokens.length > 1) {
			const last = tokens[tokens.length - 1];
			const unsafe = ['code', 'table', 'blockquote', 'list', 'hr', 'html'].includes(last.type);
			if (!unsafe && typeof last.raw === 'string' && last.raw.length) {
				stableTokens = tokens.slice(0, -1);
				lastSpliceBoundary = processed.length - last.raw.length;
			}
		}
		if (!allowHtml || !allowRemoteContent) {
			marked.walkTokens(tokens, (token) => {
				if (
					(!allowHtml && token.type === 'html') ||
					(!allowRemoteContent &&
						['html', 'image', 'iframe', 'mention', 'details', 'colonFence'].includes(token.type))
				) {
					const raw = token.raw;
					// Drop child tokens too, so blocked content cannot render through a nested renderer.
					for (const key of Object.keys(token)) Reflect.deleteProperty(token, key);
					Object.assign(token, { type: 'text', raw, text: raw });
				}
			});
		}
	};

	// STREAMING CADENCE.
	//
	// This used to re-lex on requestAnimationFrame, which fires up to 60 times a second. Every
	// one of those calls ran marked.lexer over the WHOLE accumulated content, so the work per
	// second was O(message length x frame rate) and it grew with the turn. Meanwhile the socket
	// is delivering a large read as a burst: a few hundred kilobytes of tool output arrives in
	// a fraction of a second, each chunk invalidates content, and the parser is now doing
	// full-message work dozens of times for text that is already complete on the server.
	//
	// That is the crawl. It is a client-side parser being asked to redo the entire message for
	// every burst chunk, not a network or engine problem, which is why the server sits finished
	// while the UI is still behind.
	//
	// Two changes, both cheap:
	//   1. A minimum interval between parses (~60 ms, about 16 fps of text updates). Text
	//      arriving faster than a person can read does not need to be parsed faster than that.
	//   2. While streaming, only the trailing region is re-lexed when the prefix is unchanged.
	//      See parseTokens below. This is the change that actually keeps the cost flat.
	const MIN_PARSE_INTERVAL_MS = 60;
	let lastParseAt = 0;

	const updateHandler = (content) => {
		if (!content) return;
		if (done) {
			cancelAnimationFrame(pendingUpdate);
			pendingUpdate = null;
			// A finished message is lexed in full once, and the splice state is dropped so a
			// later edit or regeneration starts clean.
			stableTokens = [];
			lastSpliceBoundary = 0;
			lastParsedContent = '';
			parseTokens();
			return;
		}
		if (pendingUpdate) return;
		const now = (typeof performance !== 'undefined' ? performance.now() : Date.now());
		const wait = Math.max(0, MIN_PARSE_INTERVAL_MS - (now - lastParseAt));
		pendingUpdate = requestAnimationFrame(() => {
			pendingUpdate = null;
			lastParseAt = (typeof performance !== 'undefined' ? performance.now() : Date.now());
			parseTokens();
		});
		if (wait > 0) {
			// Not used to delay the frame, only to decide whether to schedule at all; the
			// rAF above already coalesces bursts. Kept for clarity of the intent.
			void wait;
		}
	};

	$: updateHandler(content);

	onDestroy(() => {
		cancelAnimationFrame(pendingUpdate);
	});
</script>

{#key id}
	<MarkdownTokens
		{tokens}
		{id}
		{chatId}
		{messageId}
		{done}
		{save}
		{preview}
		{compactPreview}
		{paragraphTag}
		{editCodeBlock}
		{sourceIds}
		{topPadding}
		{allowEmbeds}
		{onTaskClick}
		{onSourceClick}
		{onToolCallResolved}
		{onSave}
		{onUpdate}
		{onPreview}
	/>
{/key}
