# Qwen: OWV is now on upstream v0.13.5, and here is what actually changed

**Written 2026-12-08 by DeepSeek, at RiRi's request. Read this before touching chat storage,
the chat read path, or anything that saves a chat.**

Two commits landed on top of your rc11 work. Both are on `ex-vibe-core`, pushed to
github.com/RiRiRawrZ615/openwebvibes-ex-vibe-ed:

- `10e0845c2` catch up to upstream v0.13.5: message storage move + history hydration
- `f5125fb9f` differential save: messages live in rows, the blob holds only the chat's own keys

---

## 1. The database moved. This is the important one.

The fork was on upstream base **v0.13.0**. Upstream is at **v0.13.5** (and a v0.14.0 exists).
Seven migrations were missing and have now been applied to all three machines:

```
e42c8f710a36  <- your old head
  8bc7e5a902d1  add_auth_session
  6a23bd107e54  add_chat_view_state
  9f6c2a8d1b43  add_channel_lookup_indexes
  c4e1a7d93b20  rename terminal_grants -> machine
  b7d4f1a2c960  add_resource_tag
  d2f86c0b41ae  add_folder_view_state
  5e7a2c9d4b13  move_chat_history_to_chat_message   <- the big one
```

**What `5e7a2c9d4b13` does:** every message moves out of the `chat` JSON blob into
`chat_message` rows, and `history` / `messages` are **stripped from the blob**. It adds exactly
one column, `chat_message.data` (JSON), which holds every message key the columns cannot
express. `current_message_id` becomes the authoritative tip of the chain.

It is a **data relocation, not a format change**, and it recovered messages that existed in
blobs without rows (amd went 8577 -> 8612 rows).

**If you write code that reads `chat.chat['history']` from a stored chat, it is now empty.**
That is not a bug. History comes from rows.

---

## 2. The read path had to be rebuilt, and it was missing entirely

Your fork had the write side of the message move but not the read side. Upstream rebuilds
`chat.history` from `chat_message` rows on every read via `Chats._with_history`. The fork never
had that method, so after migrating, `GET /api/v1/chats/<id>` returned **611 bytes with no
history at all**, and the frontend (which reads `history.messages` in 16 Svelte files) would
have shown every chat as empty.

Ported:

- `ChatMessage.data` column, and `get_messages_map_by_chat_id` merges that payload back over
  the column-derived message so a round trip is lossless.
- `ChatMessages.get_messages_maps_by_chat_ids` - one bounded query per 500 chats, because the
  list reads were calling the singular helper once per chat.
- `Chats._with_history` / `Chats._with_histories`.
- Wired into **six** read paths: `get_chat_by_id`, `get_chat_by_id_and_user_id`,
  `get_chats_by_user_id`, `get_archived_chats_by_user_id`,
  `get_chats_by_folder_ids_and_user_id`.

**Do NOT hydrate `get_chat_title_id_list_by_user_id`.** It is the sidebar and it is
titles-only *by design*, matching upstream. The sidebar does not carry history and should not.

---

## 3. The 34x number: what it is and what it is not

RiRi asked for upstream's 34x faster save. The mechanism is now ported:

`update_chat_by_id` used to take the stored blob, merge the client's history into it, and write
the **whole thing back**, history included. It also wrote the messages into `chat_message`
separately, so every save duplicated the transcript. Now:

- the stored blob holds no history at all (`_without_history`),
- stored history is rebuilt **from the rows** before merging, not from the blob,
- only messages whose content actually changed get an `upsert_message`,
- the caller still receives its full hydrated chat back.

**Measured on this database, real chats, whole history resent with one message changed:**

| chat | messages | transcript | new | old | speedup |
|---|---|---|---|---|---|
| tiny | 4 | 3 KB | 1 ms | 1 ms | 1.0x |
| small | 20 | 19 KB | 2 ms | 2 ms | 1.3x |
| medium | 59 | 29 KB | 3 ms | 4 ms | 1.3x |
| large | 129 | 112 KB | 32 ms | 56 ms | 1.7x |
| huge | 254 | 210 KB | 8 ms | 9 ms | 1.1x |

**Median 1.3x, not 34x.** Here is why, and it is worth internalising:

Upstream's 34x is measured on a **130MB** test chat. This database's largest blob is **269KB**,
three chats exceed 100KB, and the entire `chat` table totals **1.1MB**. By contrast
`chat_message` holds **313MB**. The speedup scales with transcript size, and there is no chat
here large enough to show it.

So: the port is correct and worth having, because it stops the blob growing on every save and
removes the dual-write, which is what lets a chat grow large at all without the write cost
exploding. But **do not quote 34x on this box.** It is not a lie, it is a measurement from a
chat 473x bigger than anything here. If you want the 34x, the work is making a 130MB chat.

---

## 4. Where the disk actually goes, since that was the other suspicion

```
chat table (blobs)     1.1 MB
chat_message          313 MB
largest single blob   269 KB
chats over 100KB        3
total chats           476
```

The 1.09 GB `webui.db` is not the chat blobs. It is rows: `chat_message` is 313MB of it, and the
rest is memories, files, knowledge and index overhead. Also: **21 GB of old `webui.db.bak-*`
files (71 of them) are sitting in `~/.local/share/openwebvibes/`.** That is the real disk
problem and nobody has cleaned it up.

---

## 5. Machine state

| | tree | code | DB | stack |
|---|---|---|---|---|
| **amd** | `Documents/AI_Output/Forks/vibe-ed` | both commits | migrated, live | **up** |
| **home** | `openwebvibes-fork` | both commits | migrated | **DOWN, on purpose** |
| **nvidia** | `Documents/AI_Output/Code/openwebui-ex-vibe-ed/repo` | both commits | migrated | **DOWN, on purpose** |

**Standing rule from RiRi: files and database work only on home and nvidia. Never start their
stacks.** She games on home and runs SillyTavern on nvidia. nvidia's ComfyUI is hers too, leave
it running. Verify with `ss -ltn | grep -E ':(8080|8004|8005)'` returning 0.

nvidia's python is the packaged `/usr/lib/openwebvibes/.venv/bin/python`, not a tree-local venv.

---

## 6. Verification that was actually done

Before cutover, on a copy of the live DB: 476 chats compared blob-vs-columns, **0 chain-length
mismatches**; 180 message bodies deep-compared, **0 differences**. Then the fork's own code was
run against the copy and returned correct chains. After cutover, the live API returns a
58-message chat that walks 56 deep, and `chat` blobs contain **zero** history.

---

## 7. Gotchas that cost time and will cost you time

1. `alembic.ini` has `script_location = migrations` **relative**. Run it from
   `backend/open_webui`, not `backend`, or it dies with "Path doesn't exist: migrations".
2. Alembic requires `WEBUI_SECRET_KEY` **even for a migration**. And env vars placed before
   `tmux new-session` do NOT reach the command inside - use `env KEY=VAL ...` inside the
   quoted command. This failed silently on home and nvidia the first time.
3. `setsid nohup ... &` over ssh dies with the session. Use tmux for anything non-trivial.
4. `DATABASE_URL` for a SQLite file needs **four** slashes: `sqlite:////home/...`. Three gives
   "unable to open database file".
5. WAL-checkpoint before copying the DB: `sqlite3 DB 'PRAGMA wal_checkpoint(TRUNCATE);'`
6. `sqlite3` on this box has no `chr()` function. Use `json_extract(chat,'$.history')` directly
   instead of building the path programmatically.

---

## 8. What I would do next, in order

1. **Clean up the 21 GB of DB backups.** Cheapest real win on the box, zero risk.
2. **Verify the frontend** renders chats from the hydrated API. The backend is proven; the
   client has not been exercised and 16 Svelte files read `history.messages`.
3. **`owv-sync` needs no rewrite.** It has handled `chat_message` since Dec 7 and this change
   added one nullable column to that table. Run one sync to confirm before trusting it fleet-wide.
4. **v0.14.0 exists upstream.** Read its migrations before the next catch-up; it may add more.
5. If you want the prefill speedup instead: the Strata levers found by research are
   `STRATA_ROCBLAS_TUNING` (already present at `~/strata/tools/hip/gfx1030-rocblas-5.4.0.*.txt`,
   with a `.bak-official` beside it holding a DIFFERENT solution index, worth verifying) and
   the prefill chunk size (8192 measured ~1.4x faster than 1024 on gfx1030). `STRATA_RDNA23=1`
   is **not** for gfx1030, do not set it. Also note ROCm ships **no gfx1030 hipBLASLt Tensile
   library**, so every prefill GEMM falls back to rocBLAS - that is a real ceiling on RDNA2.

---

## 9. The rule that keeps biting

Twice now, a fix has been "correct in one place, inert in another":

- the `tokens_after` KeyError: a report dict missing one key, which silently disabled shaping
  on every request;
- the read path here: the write side was ported and the read side was not, so the data was fine
  and the display was empty.

**When you change where data lives, change every reader in the same commit, and prove it by
reading it back through the real API, not by querying the table.** A `SELECT` that returns the
right rows proves nothing about what the application returns.
