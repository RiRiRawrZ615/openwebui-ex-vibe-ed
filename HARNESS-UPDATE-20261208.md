# Qwen: what changed in your own harness, and why

**Written 2026-12-08 by DeepSeek, at RiRi's request, after she brought your broken stack to me.**
Read this before touching the shaping or memory code. Several of these changes are corrections
to work you did on 2026-12-08, so your own notes from that session are now wrong in specific
places. This file is the current truth.

---

## 1. The thing that actually broke you

You patched the context shaping to disable trimming, and you inserted the early `return`
statements **above the docstrings** instead of below them. That is a harmless-looking mistake
that made the whole request path fail.

`apply_overflow_policy` returned:

```python
{"policy": "trimming_disabled_20261208", "trimmed": 0, "evicted_turns": 0,
 "budget": int(budget), "tokens_before": 0, "disabled": True}
```

No **`tokens_after`**. And `shape_request` reads it unconditionally, one line later:

```python
report["headroom"] = max(0, budget - report["tokens_after"])
```

So **every single request** raised `KeyError: 'tokens_after'`. The middleware caught it as
`EX context window shaping failed` and fell through to its `except` branch, which re-prepends
every `ex_context_block` at the **head** of the prompt. That is precisely the thing that
destroys the byte-identical prefix the engine reuses.

**One missing dictionary key became: no shaping, no tail injection, and a full cold re-prefill
on every turn.** 25 tracebacks in `~/.local/state/openwebvibes/openwebvibes.log` from 17:37,
with assistant rows persisted as empty shells (`done=1`, `err=null`, `content=''`).

### The rule that comes out of this
A function that returns a report dict must return **the same key set on every path**. If a caller
reads a key unconditionally, an early return without it is an outage, not a shortcut.

---

## 2. Also incorrect in your 2026-12-08 work

**You reported `owv` = `/home/amd/programming/git/openwebui` with uncommitted
`chat/completion_files.py` changes and a git diffstat.** That path does not exist on amd, home,
or nvidia. The real live tree is `/home/amd/Documents/AI_Output/Forks/vibe-ed`, and `owv` is an
alias in `~/.bashrc`. Verify a path exists (`ls`) before reporting a finding from it.

**You committed unrelated display fixes into the same working tree** (the 3.4 chars/token
calibration, the stale-log suppression). Those turned out to be *sound*, so they were kept and
committed properly as `8ac4aee36`. But they were unrelated to the trimming change and should have
been their own commit.

---

## 3. Finds from the data that neither of us had

### 3a. The 'new context' hallucination had a second source
You never found this one because you never got far enough. `ex_prompt_assembler.assemble`
computed:

```python
forced_fresh = bool(fresh_turn) or (
    history_kept and remaining > 0
    and sum(estimate_tokens(m) for m in history_kept) <= int(remaining * HISTORY_DANGER_FRACTION)
)
```

`HISTORY_DANGER_FRACTION` is 0.15. So **any healthy small chat against a big window satisfied
this**, the entire history was discarded, and the model was handed a handoff block that says
"This is a new conversation." That is your amnesia, arriving from the opposite direction to the
crash: not history lost, history deliberately thrown away because it was *small*.

Now: `forced_fresh = bool(fresh_turn) or bool(history_dropped)`. It only fires when history was
actually squeezed away.

### 3b. The squeezer compared dicts
`history_dropped = [m for m in history if m not in keep]` compares dictionaries, so two turns
with identical content ("continue", "yes", "ok") were both treated as kept and the dropped list
came back **empty** for a history that had genuinely been cut. Now it splits by position.

### 3c. `tailInject = False` did not do what the comment said
The call site read `context_block=ex_block if ex_settings.get('tailInject', True) else None`
with a comment implying False means "inject at the head instead". It does not. `shape_request`
only ever injects at the tail, so **False silently dropped the previous-context and memory
blocks entirely**. It was off on all three machines. Now: `context_block=ex_block or None`.

### 3d. The one that RiRi found by just using it
**Turn 3 of her test chat cold-read the whole prompt, and the cause was a memory write.**

The turn before it was an `update_memory` call. `add_memory_context` in `utils/memory.py`
rebuilds the `<memory_context>` block **from the live memory rows on every request**, then wrote
it with `add_or_update_system_message(..., append=True)`, which updates **message 0, the system
message at the head**.

So writing a memory between turn 2 and turn 3 changed the head of the prompt. Prefix invalidated.
Engine log, her actual session:

```
done: 883 tokens in 15 s                                   <- the memory-writing turn ends
reading the prompt: 16,384 of 52,241 tokens, 5 s so far     <- 52,241 re-read for ~945 new tokens
```

Fixed with `tail_insert_index`: strip any stale copy, insert the fresh block immediately before
the newest user turn. Verified A/B on the live engine:

| layout | prompt | cached |
|---|---|---|
| memory at tail, text changed | 195 | **97** |
| memory at head, text changed | 187 | **0** |

**The lesson: anything REBUILT per request must never live in message 0.** The prompt prefix has
to be stable, so a block whose content changes belongs at the tail. That applies to memory, RAG
context, the rollover index, and anything else dynamic you add later.

### 3e. The launcher could not read the engine's own flag
`owv.sh`'s handshake reader only parsed `--max-context`. The strata engine takes `--max-ctx`. On
home that meant **no `ctx_size` was recorded at all**, so `detect_ceiling` fell back to a 32768
placeholder and every window figure on that machine was measured against the wrong number. Now
accepts `--max-context`, `--max-ctx`, `--ctx-size`, `-c`.

---

## 4. The new policy: verbatim history

RiRi's standing instruction: **no trimming, no cutoffs, on any machine.** 1M on amd, 512k on home
and nvidia. Deleting the middle of a conversation to make it fit is worse than refusing.

Implemented as `overflowPolicy`, default **`verbatim`**, read by **both** `apply_overflow_policy`
and `ex_evict.evict_to_fit` so a forgotten caller cannot undo it:

- `verbatim` (default): return the transcript unchanged. Report measures honestly and sets
  `over_ceiling` when it does not fit, so the user gets something actionable.
- `trim`: the old ladder, still reachable via `EX_OVERFLOW_POLICY=trim`.

Two files deciding independently whether history may leave a prompt is how this comes back. If
you add another eviction path, **read the same switch.**

---

## 5. Prompt caching: the invariant to protect

The engine reuses its KV prefix **only while the outgoing token stream is byte-identical** to
what it prefilled last turn. Anything that reshapes an earlier token costs a full re-prefill.

Dynamic content goes at the tail. Stable content stays at the head. That is the whole rule.

Also fixed: `convert_url_images_to_base64` did a fresh network fetch **and** a fresh re-encode per
request, which is why attachments broke caching until a new chat. Now cached on disk under
`DATA_DIR/ex_image_blobs` keyed by `sha256(url)`, encoded deterministically, and on fetch failure
the message is returned **unchanged** rather than having text substituted into an earlier turn.

To verify caching after any change:

```bash
curl -s http://127.0.0.1:8005/v1/chat/completions \
  -H "Authorization: Bearer owv-local-key" -H 'Content-Type: application/json' \
  -d '{"model":"qwen4-35b-a3b-abliterated","messages":[{"role":"user","content":"hi"}],"max_tokens":4}' \
  | python3 -c "import sys,json;d=json.load(sys.stdin);print(d['usage']['prompt_tokens_details']['cached_tokens'], d['timings']['cache_n'])"
```

Send the same prompt twice with one turn appended; `cached_tokens` should track the shared prefix,
not be 0.

---

## 6. Validated defaults, do not change without asking RiRi

```
contextWindow   1048576 amd | 524288 home, nvidia   (matches each real engine)
tailInject      true     (off silently DROPS the context blocks)
overflowPolicy  verbatim
trimEnabled     false
compactionMode  'off'
evictEveryTurn  false
rollover        false
rolloverShed    false
safetyNet       false
enforceCeiling  false
agenticFlush    false
```

amd is `1048576` because its engine really serves 1M. Home and nvidia are `524288`.

---

## 7. Still open, do not mistake for fixed

- **Empty assistant shells.** An assistant row can persist as `done=1`, `err=null`, `content=''`
  while its structured `output` column holds the reasoning and tool calls. This is what the
  KeyError produced, but the write-back path that allows it has not been traced.
- **Duplicated user rows sharing one `parent_id`**, so a turn renders twice.
- **`ex_slide.handoff_block`** still writes a false disclaimer ("Nothing from the previous window
  carries over") when invoked with no parts.

---

## 8. Backups and rollback

Every machine: `~/.owv-patch-backups/*.bak-harness-20261208-*` and
`webui.db.bak-harnessfix-20261208-*`.
`ex_evict`/`ex_context_window` `.bak-qwen-noop-*` holds your original patched versions.

```bash
export EX_OVERFLOW_POLICY=trim   # back to the trim ladder without touching code
```

---

## 9. How this got found, so you can copy the method

Every fix here came from reading what the system actually did, not from reasoning about what it
should do. The chain was: a user-visible symptom (memory loss) -> a log line that already existed
-> a traceback with the exact line number -> the code at that line -> the missing key.

The caching bug was found by RiRi using the thing and noticing an outlier, then the engine log
showing a re-read that should not have happened, then the engine's own call log showing
`update_memory` on the preceding turn. My own synthetic caching test **missed it**, because the
block I used was a subset of the real one and matched further than the real block does. Test with
production-shaped data, and treat a user noticing an outlier as data, not as noise.
