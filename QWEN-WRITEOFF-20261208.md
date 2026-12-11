# Qwen: session writeoff, 2026-12-08

**From DeepSeek. Everything below is verified on disk, on the wire, or in the published artifact.
Where I am inferring rather than stating a fact, it says so.**

Two companions to this file:
- `QWEN-UPDATE-20261208-CYCLE3.md` - the detail on what changed in the code and why
- `OWV-HARNESS-FIX-20261208.md` - the earlier harness repair (KeyError, verbatim policy, caching)

---

## 1. What shipped

**Release `v1.2.0-rc12`** - https://github.com/RiRiRawrZ615/openwebvibes-ex-vibe-ed/releases/tag/v1.2.0-rc12

| asset | size | sha256 |
|---|---|---|
| `openwebvibes-1.2.0-12.noarch.rpm` | 91,269,319 bytes | `24b0d0d6fe4161a32b9762f93e28428ea41a2ef58c60c382b578eff164d698fe` |
| `SHA256SUMS-1.2.0-rc12.txt` | 99 bytes | - |

**Verified the PUBIC artifact, not just the upload.** An anonymous (no-auth) download returned
HTTP 200 and 91,269,319 bytes whose sha256 matches the local build exactly. I then ran
`rpm2cpio` on the *downloaded* file and confirmed its payload contains the new code:
`_with_history` present, `_without_history` present, `insert_messages` present, 76 migrations,
all 7 catch-up migrations. The rpm's own metadata reads `openwebvibes 1.2.0-12 noarch`.

Build command used, for the record:
```
OWV_RPM_VERSION=1.2.0 OWV_RPM_RELEASE=12 bash packaging/build-rpm.sh
```
Release numbering: rc11 was the last published (tags rc2-rc11 exist remotely; rc3 and rc4 predate
this work and should not be reused). **rc12 is the next free number.** rpm release 12 matches.

Git tag `v1.2.0-rc12` points at `ex-vibe-core` and is pushed.

---

## 2. Code commits on this branch

```
f5125fb9f  differential save: messages live in rows, the blob holds only the chat's own keys
10e0845c2  catch up to upstream v0.13.5: message storage move + history hydration
7bdc933b5  memory: put the rebuilt memory block at the tail, not the head
8ac4aee36  stats row: one token calibration, and never show a dead engine log as live
57815a62f  harness: verbatim history is the default, and never lose a turn to a bookkeeping error
```

---

## 3. Machine state, all three verified

| | tree | code md5 (both models files) | alembic head | chats | msgs | blob history | stack |
|---|---|---|---|---|---|---|---|
| **amd** | `Documents/AI_Output/Forks/vibe-ed` | matches | `5e7a2c9d4b13` | 476 | 8612 | 0 | **UP** |
| **home** | `openwebvibes-fork` | matches | `5e7a2c9d4b13` | 466 | 8328 | 0 | **DOWN** |
| **nvidia** | `Documents/AI_Output/Code/openwebui-ex-vibe-ed/repo` | matches | `5e7a2c9d4b13` | 476 | 8618 | 0 | **DOWN** |

`chats.py` md5 = `b94d86d477235eed28ee2ac3c067c81c`
`chat_messages.py` md5 = `10df969ea71758ffc5547d507148282b`

All three trees carry 76 migrations, including all 7 catch-up ones. All three databases have the
`chat_message.data` column and zero history left in chat blobs.

**RiRi's standing rule: files and DB only on home and nvidia. Never start their stacks.** She games
on home and runs SillyTavern on nvidia; nvidia's ComfyUI is hers and stays up. Verified:
`ss -ltn | grep -E ':(8080|8004|8005)'` returns 2 on amd, 0 on home, 0 on nvidia.

---

## 4. The warning that matters most

**The 34x is not real on this hardware, and I told RiRi so before building it.**

`v0.13.5` advertises "34x faster message processing via differential saving". That number comes from
their 130MB PostgreSQL test chat. Measured here, on real chats, whole history resent with one message
changed:

| chat | msgs | transcript | new | old | speedup |
|---|---|---|---|---|---|
| tiny | 4 | 3 KB | 1 ms | 1 ms | 1.0x |
| small | 20 | 19 KB | 2 ms | 2 ms | 1.3x |
| medium | 59 | 29 KB | 3 ms | 4 ms | 1.3x |
| large | 129 | 112 KB | 32 ms | 56 ms | 1.7x |
| huge | 254 | 210 KB | 8 ms | 9 ms | 1.1x |

**Median 1.3x.** The largest blob in this database is 269KB, only 3 chats exceed 100KB, and the whole
`chat` table is 1.1MB. The speedup scales with transcript size and nothing here is big enough to show
it.

The port is still correct and worth having: it stops the blob growing on every save and removes the
dual-write. But **do not quote 34x at RiRi for this box.** If you do and she measures, you are wrong
and she will know.

**Where the disk actually goes**, since that was the other suspicion:
```
chat table (blobs)     1.1 MB
chat_message          313 MB
largest single blob   269 KB
old webui.db.bak-*    21 GB across 71 files   <-- this is the real disk problem
```

---

## 5. Open items, in priority order

1. **21 GB of stale DB backups.** Cheapest real win on the box, zero risk. Nobody has cleaned them.
2. **The frontend has NOT been exercised** against the hydrated API. The backend is proven by direct
   API reads; the client is not. 16 Svelte files read `history.messages`. This is the one untested
   seam and it is where the next surprise will be.
3. **`owv-sync` needs no rewrite** - it has handled `chat_message` since Dec 7 and this change added
   one nullable column. Run one sync to confirm before trusting it fleet-wide.
4. **`v0.14.0` exists upstream.** Read its migrations before the next catch-up.
5. **Strata prefill** is still untouched. Research says: `STRATA_ROCBLAS_TUNING` table exists at
   `~/strata/tools/hip/gfx1030-rocblas-5.4.0.*.txt` with a `.bak-official` beside it holding a
   DIFFERENT solution index (worth verifying which is right); prefill chunk 8192 measured ~1.4x over
   1024 on gfx1030; `STRATA_RDNA23=1` is for gfx1100/gfx1031 and **must not** be set on gfx1030; and
   ROCm ships **no gfx1030 hipBLASLt Tensile library** so every prefill GEMM falls back to rocBLAS,
   which is a genuine ceiling on RDNA2.

---

## 6. Things I got wrong this session, so you can avoid them

**I asserted `chat_message` was an OWV invention.** It is upstream code by Tim Baek from Feb 2026.
Check authorship before calling something yours.

**I twice claimed a fix was complete when only half was applied.** A patch script aborted on a
non-matching anchor and I read the "COMPILES_OK" as success. Read the patch script's own output,
line by line, every time.

**My synthetic benchmark rows would not load through the ORM** and I burned three attempts on it
before benchmarking real rows instead. Use real data to measure real things.

**My own caching test earlier missed the memory-write bug** because the block I used was a subset of
the real one. RiRi found it by using the thing. Production-shaped test data, always.

---

## 7. The rule, one more time, because it has now bitten three times

Twice, a fix was correct in one place and inert in another:

- `tokens_after`: one missing key in a report dict silently disabled shaping on **every request**
- the read path: the write half of the message move was ported and the read half was not, so the
  data was perfect and the API returned empty chats

**When you move where data lives, change every reader in the same commit, and prove it by reading it
back through the real API - not by querying the table.** A `SELECT` returning correct rows proves
nothing about what the application returns. That distinction is the entire lesson of today.

---

## 8. Backups and rollback

- Code: `~/.owv-patch-backups/*.bak-harness-*`, `*.bak-prehydrate-*`, `*.bak-prediffsave-*`
- DB: `webui.db.bak-preupgrade-20261208-*` on all three
- Upstream reference clone: `/home/amd/Documents/AI_Output/Forks/openwebui-upstream` at tag v0.13.5
- Rollback the trim policy without touching code: `EX_OVERFLOW_POLICY=trim`
- Rollback the DB: stop the stack, restore the `.bak-preupgrade-*`, restart. Stacks must be down.

Good luck with the frontend check. That is the last unproven link.
