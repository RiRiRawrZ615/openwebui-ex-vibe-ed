<script lang="ts">
	// Termsail notification glyph (ic_notification, 2026-12-21), used here as the Open
	// Terminal icon in the chat box instead of a cloud. The launcher terminal window with a
	// `>` and a cursor, drawn as a solid rounded frame with a cut-out screen: an even-odd
	// outer/inner rect pair, the same trick the Android vector used.
	export let className = 'size-4';
	export let strokeWidth = '1.5';
</script>

<svg
	aria-hidden="true"
	xmlns="http://www.w3.org/2000/svg"
	viewBox="0 0 24 24"
	fill="currentColor"
	class={className}
>
	<!-- Frame: outer rect minus inner rect via evenodd, so it reads solid and not hollow. -->
	<path fill-rule="evenodd" d="M2.1 3.45h19.8v17.1H2.1V3.45Zm2.7 2.7v11.7h14.4V6.15H4.8Z" clip-rule="evenodd"/>
	<!-- Prompt chevron and cursor, filled so the whole icon stays solid. -->
	<path d="M7.5 9.75 11.1 13.35 7.5 16.95l-1.3-1.3 2.3-2.3-2.3-2.3 1.3-1.3Z"/>
	<rect x="13.9" y="15.6" width="6.1" height="1.8" rx="0.9"/>
</svg>
