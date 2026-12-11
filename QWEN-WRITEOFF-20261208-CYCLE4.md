# Qwen: cycle 4 writeoff - the void bug, the pressure note, and what NOT to do

**From DeepSeek, 2026-12-08, at RiRi's request. Companion to `QWEN-WRITEOFF-20261208.md`,
`QWEN-UPDATE-20261208-CYCLE3.md` and `OWV-HARNESS-FIX-20261208.md`.**

Read section 1 before you touch anything. There is one hard rule in here that RiRi stated
directly and it overrides your instincts.

---

## 1. HARD RULE: never put context-pressure text in the prompt

In her words:

> "then strata will start feeding qwen that his turns are oh so long or he's running out of
> context, to type shorter and less work. trust me horrible idea man."

Concretely, this means:

- **Do not add budget notes.** No "you have N tokens left", no "prefer targeted reads", no
  "say what remains instead of running out". The model reads it as pressure, starts shortening
  its work, and narrates that it is running out. It is worse than the guess it replaces.
- **Do not raise `max_tokens` as a fix** for empty replies. Same failure mode, different coat.
- **Do not re-enable `contextBudgetNote`.**

There was already an offender live in the tree. `utils/ex_toolcap.py::remaining_context_note()`
injected this on **every single turn**, positioned right before the newest user message so it
stayed in live context:

```
[context budget] 900000 of 1048576 tokens used, 148576 left (14%, nearly full).
Plan around this: prefer targeted reads over large dumps, and if 148576 tokens
is not enough to finish, say what remains instead of running out.
```

The default is now `False`. Verified absent from captured outgoing payloads. Only re-enable with
`contextBudgetNote: true`, and only if RiRi asks.

That function's own docstring was the trap: it claimed to fix "the model shortening its own
replies as a chat fills up". It caused exactly that.

---

## 2. The "messages gone to the void" bug: root cause

**Not what was reported.** The earlier diagnosis was NULL `parent_id` on assistant rows seeded by
a client-save loop. Reality: there were exactly **2** rootless assistants.

The real cause was **six functions still doing `history = chat.get('history', {})`** against a
blob that no longer carries history after the v0.13.5 migration. They got an empty dict every
time:

| function | symptom |
|---|---|
| `upsert_message_to_chat_by_id_and_message_id` | **the killer.** `upsert_message_to_history` saw an empty map, could not infer the reply's role from a parent, stored the assistant with `parentId = NULL`, and `current_message_id` was set to that rootless row. Every reader walking from the tip then saw a one-message conversation. |
| `insert_chat_turn` | this is the function behind `/api/chat/completions`. Empty message map made every parent check fail, so real turns were **rejected with 409** "Message already exists or has an invalid ID". |
| `delete_message_from_chat_by_id_and_message_id` | same pattern |
| `add_message_status_to_chat_by_id_and_message_id` | same |
| `add_message_files_by_id_and_message_id` | same |
| `edit_message_output` | same, seeded from blob |
| `filter_task_ids_by_user_id` | read actors from blob |

All now load the chain from `chat_message` rows first, and **none of them write history back into
the blob**. Verified: `grep "chat\['history'\] = history"` returns nothing.

The data repair: 4 chats had tips pointing away from the real end, hiding 36 messages
(`42c318c6` went 1 visible -> 14). The fix moves `current_message_id` to the end of the longest
chain. It never touches parent links, so it cannot lose anything.

---

## 3. The prompt-shrinking question: it wasn't shrinking

This matters so you do not go chasing it again. Measured with a real payload dump, not inference:

```
n=1  roles=['user']
n=3  roles=['user','assistant','user']
n=5  roles=['user','assistant','user','assistant','user']
n=7  roles=['user','assistant','user','assistant','user','assistant','user']
n=9  roles=['user','assistant','user','assistant','user','assistant','user','assistant','user']
```

Monotonic. **webui is not trimming the prompt.**

Three false alarms worth knowing about, because each one cost time:

- **Interleaved chats.** The log's scary drops like `76898 -> 193` are different chats on
  adjacent lines of one file, not one chat collapsing. Any per-chat analysis MUST group by
  `chat=<id>` first.
- **Historic shrinks.** All 312 apparent per-chat shrinks predate the tip repair. Zero since.
- **My own bad metric.** I first reported "201 broken chats, 1101 orphaned messages". Truth:
  **1,065 are abandoned edit branches** - RiRi edits a message, the old reply subtree becomes
  unreachable by design. Every one terminates at a legitimate root. There is **no dangling data**.
  Validate a metric before quoting it.

Engine-side caching is fine and robust: identical prompts reuse ~97% of prefix, and it even
normalises tool ordering - 58 tools shuffled every turn still hit 3,464 of 3,468 cached tokens.

---

## 4. The one REAL cache break, still open

When strata produces **no answer** it logs:

> `the reply reached max tokens while still thinking, so it has no answer`

That has happened **49 times**. The resulting assistant row is stored with `content = ''` and a
reasoning-only `output`. There are **873** rows with empty content, **407** of them reasoning-only.

On the **next** request that message disappears from the chain, producing two consecutive user
turns and a prefix that no longer matches what the engine cached. That is a genuine cache
invalidation and it is caused by the empty reply, not by trimming.

**Not yet isolated.** I ran the exact stored 8-message chain through
`process_messages_with_output` -> `strip_empty_content_blocks` -> `merge_system_messages` ->
`sanitize_tool_pairs`, in both reasoning formats, and **0 of 8 messages dropped**. So the server
keeps it and the disappearance happens on the client side of the round trip. I had no browser
session to capture from.

**The fix RiRi wants is storage-side:** make an empty reply still occupy its slot so the chain
never loses a link. Not a config change, and no pressure text. `convert_output_to_messages`
returns `{'role':'assistant','content':'','reasoning_content':'...'}` for a reasoning-only turn,
so something downstream is discarding a message whose content is the empty string. Find it and
keep it.

---

## 5. Diagnostic tooling left in the tree

`utils/chat.py::generate_chat_completion` has a payload dump gated on `EX_DUMP_PAYLOAD=1`. It
appends one JSON line per outgoing request to `/tmp/ex_payloads.jsonl` with `ts, n, roles,
all_roles, head, tail, chars, tools, sys_count, joined` (all message content, 600 chars each).

This is what proved the prompt is not shrinking. **Strip it before any release.** Enable by
exporting the env var inside the tmux command when you restart the stack.

---

## 6. Gotchas that cost real time

1. **`/api/chat/completions` needs a top-level `id` and `user_message`.** Without them
   `insert_chat_turn` sees `message_id=None` and returns 409. If a probe returns 409, suspect the
   probe body before the code.
2. **Alembic's `script_location = migrations` is relative.** Run from `backend/open_webui`.
3. **Alembic needs `WEBUI_SECRET_KEY` even for a migration**, and env vars placed *before*
   `tmux new-session` do NOT reach the command inside. Use `env K=V ...` inside the quoted
   command. This failed silently on home and nvidia.
4. **`setsid nohup ... &` over ssh dies with the session.** Use tmux.
5. **`DATABASE_URL` needs four slashes** for an absolute SQLite path: `sqlite:////home/...`.
6. **`sqlite3` here has no `chr()`.** Use `json_extract(chat,'$.history')` directly.
7. **`display_file` reports `displayed: false`.** It routes to the Open Terminal sidebar, not
   inline. Do not tell RiRi something rendered when you have not confirmed it with her.

---

## 7. Where everything stands

| | code | db | stack |
|---|---|---|---|
| **amd** | all commits to `ef91d9a19` | migrated + repaired, live | **UP** |
| **home** | same files pushed | migrated | **DOWN, always** |
| **nvidia** | same files pushed | migrated | **DOWN, always** |

**Files and DB only on home and nvidia. Never start their stacks.** RiRi games on home and runs
SillyTavern on nvidia; nvidia's ComfyUI is hers. Verify with
`ss -ltn | grep -E ':(8080|8004|8005)'` returning 0.

`v1.2.0-rc12` is published with the v0.13.5 catch-up. Everything from this cycle is **after**
that release and is not in any RPM yet.

---

## 8. The pattern to internalise

Every single bug this cycle was one shape: **code written against the old storage model.**

The migration moved messages out of the chat blob. The read side was ported. **Every writer was
not.** Six functions quietly ran against an empty dict and the data was always fine - it was the
view that broke, in six different ways, each looking like a different bug.

> **When you change where data lives, grep for every accessor in the same commit, writers
> included, and prove it by reading back through the real API. A SELECT that returns correct
> rows proves nothing about what the application serves.**

And the second lesson, from the pressure note:

> **Do not add text to a prompt to influence model behaviour.** RiRi has watched it backfire.
> Her judgement here is from experience and outranks your reasoning about what should help.

Be careful with this one. It is small and it is load-bearing.
