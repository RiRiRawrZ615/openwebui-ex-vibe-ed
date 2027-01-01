type ContextMessage = {
	content?: unknown;
	output?: unknown[];
	tool_calls?: unknown;
	files?: unknown[];
	usage?: Record<string, unknown>;
	info?: { usage?: Record<string, unknown> };
};

// Calibrated against the model's own vocabulary on 2026-12-07 with the backend's exact
// tokenizer (utils/ex_tokenizer.py): prose and reasoning measured 3.43 chars/token, tool
// JSON 2.56. The old /4 undercounted streamed prose by ~16% against the engine's own count,
// which is why the live tok chip never matched tail-eng. 3.4 is the closest single ratio to
// both measured shapes (the gate's historical constant, and still closer to JSON's 2.56 than
// 4 was). Mirror of estimate_tokens in backend/open_webui/utils/ex_stats.py; change together.
const CHARS_PER_TOKEN = 3.4;

// A base64 data URL is image/audio bytes, not prose. Counting them as characters made one
// attached screenshot read as hundreds of thousands of "tokens" and the context ring report a
// fill larger than the whole window (4.6M/1M). Strip the payload before measuring, the same way
// the files branch already did; the image's real token cost is charged by the engine, not here.
const DATA_URL = /data:[\w/+.;=%-]*;base64,[A-Za-z0-9+/=]+/g;

export const estimateTokens = (value: unknown): number => {
	if (value === null || value === undefined || value === '') return 0;
	if (typeof value !== 'string') {
		try {
			value = JSON.stringify(value);
		} catch {
			value = String(value);
		}
	}
	return Math.max(1, Math.floor(String(value).replace(DATA_URL, '').length / CHARS_PER_TOKEN));
};

export const estimateMessagesTokens = (messages: ContextMessage[]): number =>
	messages.reduce((total, message) => {
		// Structured output already includes the assistant text and tool calls.
		let next = total + 4;
		next += message.output?.length
			? estimateTokens(message.output)
			: estimateTokens(message.content) + estimateTokens(message.tool_calls);
		if (message.files?.length) {
			next += estimateTokens(
				JSON.stringify(message.files).replace(/data:[\w/+.;=%-]*;base64,[A-Za-z0-9+/=]*/g, '')
			);
		}
		return next;
	}, 0);

// Usage objects survive message copies between streaming events. Weak keys let old
// checkpoints disappear when a new usage snapshot or chat replaces them.
const usageCheckpoints = new WeakMap<object, number>();

export const captureUsageCheckpoint = (message: ContextMessage): void => {
	const usage = message.usage ?? message.info?.usage;
	if (usage) usageCheckpoints.set(usage, estimateMessagesTokens([message]));
};

export const estimateUsageGrowth = (message: ContextMessage): number => {
	const usage = message.usage ?? message.info?.usage;
	if (!usage) return 0;
	const tokens = estimateMessagesTokens([message]);
	if (!usageCheckpoints.has(usage)) {
		// shortcut: loaded chats anchor here; persist checkpoints if reloads must retain in-flight estimates.
		usageCheckpoints.set(usage, tokens);
	}
	return Math.max(0, tokens - usageCheckpoints.get(usage)!);
};
