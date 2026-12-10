<script lang="ts">
	import { settings } from '$lib/stores';

	export let token;
	export let done = true;

	$: raw = token?.raw ?? '';
</script>

<!--
  ONE NODE, NOT ONE PER WORD.

  This used to wrap every word in its own <span class="fade-in-token"> while streaming:

      {#each raw.split(' ') as text}
        <span class="fade-in-token">{text}{' '}</span>
      {/each}

  Three things were wrong with that, and together they are why the text looked delayed and
  unnatural rather than smooth.

  1. REBUILT, NOT APPENDED. The list is keyed by index in MarkdownTokens, and the text of the
     current token grows while it streams. So every arriving word re-split the WHOLE token and
     rebuilt every span: a 100-word paragraph creates 100 elements, then rebuilds all of them
     for word 101. Earlier words are destroyed and recreated continuously.

  2. EVERY FADE RESTARTS. Each rebuilt span is a new element, so its 100ms opacity animation
     runs again. That means text which had already settled visibly re-fades, which reads as
     shimmer rather than as new text appearing.

  3. IT LAGS THE ENGINE. A word is not fully opaque until its animation finishes, so the
     visible tail trails the actual stream by the animation duration on every rebuild. That is
     the "I can tell for sure that it's delayed" part, and it is not the engine.

  The honest fix is to stop making per-word elements entirely. The whole point was to soften
  Strata's chunked arrival, and a single element that fades ONCE when the token first appears
  does that without any of the three problems above: it is one animation per token instead of
  one per word per frame, nothing is rebuilt, and there is no per-word stagger to lag behind.

  The setting still works: off means plain text, no animation at all.
-->
{#if done || !($settings?.chatFadeStreamingText ?? true)}
	{raw}
{:else}
	<span class="fade-in-token">{raw}</span>
{/if}
