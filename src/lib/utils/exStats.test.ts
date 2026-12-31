import { describe, expect, it } from 'vitest';
import { generationStats } from './exStats';

describe('generationStats derived rate', () => {
	it('derives a turn rate from start/end when the provider reports none', () => {
		// A remote shape (OpenRouter / DeepSeek): token counts only, no timing fields.
		const usage = { input_tokens: 1000, output_tokens: 120, total_tokens: 1120 };
		const timing = { startedAt: 1000, endedAt: 1010 };
		const stats = generationStats(usage, timing);
		expect(stats['tokens_per_second']).toBe(12);
		expect(stats['rate_derived']).toBe(1);
	});

	it('keeps the provider rate when one is present (local engine)', () => {
		const usage = { output_tokens: 200, tokens_per_second: 61.5 };
		const stats = generationStats(usage, { startedAt: 1000, endedAt: 1010 });
		expect(stats['tokens_per_second']).toBe(61.5);
		expect(stats['rate_derived']).toBeUndefined();
	});

	it('does not derive from a zero or missing time span', () => {
		const usage = { output_tokens: 120 };
		expect(generationStats(usage, { startedAt: 1000, endedAt: 1000 })['tokens_per_second']).toBeUndefined();
		expect(generationStats(usage, { startedAt: 1000, endedAt: null })['tokens_per_second']).toBeUndefined();
		expect(generationStats(usage, null)['tokens_per_second']).toBeUndefined();
	});
});
