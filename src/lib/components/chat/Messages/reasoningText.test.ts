import { describe, expect, it } from 'vitest';
import { getReasonedText } from './structuredOutput';

describe('reasoning text from remote shapes', () => {
	it('reads reasoning_details when content is empty', () => {
		const output = [
			{ type: 'reasoning', content: [], reasoning_details: [{ text: 'hidden thought' }] }
		];
		expect(getReasonedText(output)).toBe('hidden thought');
	});

	it('keeps the normal content shape', () => {
		const output = [{ type: 'reasoning', content: [{ type: 'output_text', text: 'normal' }] }];
		expect(getReasonedText(output)).toBe('normal');
	});

	it('is empty when there is no reasoning text at all', () => {
		expect(getReasonedText([{ type: 'reasoning', content: [] }])).toBe('');
	});
});
