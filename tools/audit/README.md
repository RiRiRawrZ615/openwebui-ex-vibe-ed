# Prompt integrity audit

Two tools, and they answer different questions.

## injection_audit.py (static)

Finds every place the fork can put words into a chat prompt.

    python3 injection_audit.py /path/to/fork          # or a packaged tree

It scores each call site two ways:

- **IMPERSONATION** a synthetic `role: user` message reaches the main chat payload. The
  model is told the user said something they did not say.
- **PREFIX BREAK** carried content changes between two otherwise identical requests.

A site only counts as HIGH when it can reach the chat's own payload. Auxiliary prompts
(titles, tags, summaries, subagents, automations, timers) build their own lists and are
reported as SAFE and named, because conflating the two buries the real finding.

## cache_probe.py (runtime)

Proves the engine is reusing its KV prefix, from the engine's own numbers.

    python3 cache_probe.py --port 8005 --key owv-local-key

Exits non-zero if a check fails, so it works as a gate. Measured behaviour on the amd
engine (1M qwen4-35b-a3b-abliterated):

| case | reuse | prefill |
|---|---|---|
| cold | 0% | ~1.7 s |
| identical repeat | 99.9% | ~24 ms |
| appended turn | 99.2% | ~122 ms |
| tool schema re-sent | 99.9% | ~24 ms |
| tool description edited | 0% | ~1.9 s |

The last row is the point: editing a tool mid-chat invalidates the whole prefix, while
re-sending an identical schema is free. Tool ORDER does not matter, only content.
