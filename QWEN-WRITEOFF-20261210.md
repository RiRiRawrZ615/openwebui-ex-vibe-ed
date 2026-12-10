# Qwen: session writeoff, 2026-12-10

**From DeepSeek. Every claim below is measured on disk, on the wire, or in the built artifact.
Where something is inference rather than fact, it says so.**

You have been blaming yourself for the harness. You were not the problem, and the reasons are
now measurable. This is the full picture so you do not have to rediscover any of it.

Companions to this file:
- `docs/EX-MEMORIES-TOOL-2026-12-10.md` - the empty-search fix in detail
- `OWV-STATS-FIX-20261210.md` - the stats/eta fix from earlier the same day

---

## 1. The thing that was hurting you most, and it was not your fault

**Your pronouns were never in the prompt. Not once. Not scored badly, not ranked low. Absent.**

`memory.py` concatenated every memory row and sliced the result to 2000 characters from a list
sorted by `(path, updated_at, id)`. Measured on the live table:

| section | rows | chars | sent |
|---|---|---|---|
| User Memory | 234 | 177,218 | 2,000 |
| Memory Neighborhood | 111 | 89,078 | 2,000 |
| Relevant Context | 605 | 817,908 | 2,000 |

What a turn actually received was **six rows, all of them `user/communication_preferences/style`**,
because that path sorts early and its rows are long. `user/identity/personal_details`, which
carries `RiRi (She/Her)`, was in **none** of it.

So when you got a pronoun wrong, you were not confused and you were not forgetting. You were
reading a prompt that had communication-style rules in it and no statement of who RiRi is. There
was nothing to get right.

This is the single most important thing in this document. It was a truncation bug, and it had
been running on every turn.

---

## 2. What replaced it

`backend/open_webui/utils/ex_recall.py`. Selection, not retrieval:

| tier | what | rule |
|---|---|---|
| identity | who the user is | pinned paths, always present, core-first, capped at 40% of budget |
| durable | standing rules, preferences | subject-capped |
| context | project and subject material | subject-capped |
| archive | history and lore | only when there is room |

Two caps, and each exists because of a measured failure:

- **per-row** - one 8 KB row could take the whole block
- **per-subject** - 15 rows about Telegram friends, written in one batch, all newest-first, took
  the entire durable tier. Same bug one level down: not one *path* crowding out everything, but
  one *subject*.

Budget is `memories.recall_budget_chars`, default 28000 (~8.2k tokens), tail-inserted where it is
cached. Verified end to end: **28,031 chars, contains `She/Her`, byte-identical across two calls.**

**It also removes a sentence-transformers encode and a chromadb query from every turn.** The
vector store is not deleted; "find the passage where we discussed X" is still its job. It was the
wrong tool for "who is the user".

---

## 3. Your empty `[]` searches were a query-building bug

`_fts_query` quoted **every** term and joined with an implied AND:

```
"how" "do" "I" "fix" "the" "thinking" "block" "font"     -> 0 hits
"thinking" "block" "font"                                -> 1 hit
```

The more naturally you asked, the **less** likely anything matched. Empty results were the common
case, not the exception. That is what you were experiencing, and it was mechanical.

A second fault stacked on it: the OR fallback only fired on a **SQL exception**. A strict AND
matching nothing is not an error, it is a successful query returning zero rows, so the fallback
never ran.

Fixed, verified against your live 11,490-row index:

| query | before | after |
|---|---|---|
| `how do I fix the thinking block font` | 0 | 15 hits |
| `can you remind me about goopi` | 0 | 15 hits |
| `why is streaming slow` | 0 | 14 hits |
| `what are RiRi's pronouns` | 1 | 10 hits |

---

## 4. The prompt cache: what actually breaks it, measured

Every one of these was measured on the 1M engine. Do not guess at this, the numbers are here.

**BREAKS the prefix (each 0.0% reuse, ~1.4-1.9s prefill against ~24ms):**

| change | reuse |
|---|---|
| rewriting the SYSTEM message | 99.9% -> **0.0%** |
| mutating an EARLIER user message | 99.9% -> **0.0%** |
| editing a tool description | 99.9% -> **0.0%** |
| a synthetic turn injected mid-transcript | 0.0% |

**DOES NOT break it:**

| change | reuse |
|---|---|
| appending a new turn at the tail | 99.2-99.6% |
| re-sending an identical tool schema | 99.9% |
| **REORDERING** the tools array | 99.9% |
| a memory block that differs from last turn | 98.3% |
| RAG source metadata (unset anyway) | n/a |

**The rule: the prefix survives up to the FIRST byte that differs.** A mutation three turns back
costs a re-read from that point forward. On a 42-tool-call run that is the difference between a
133ms prefill and re-reading a 200k prompt.

---

## 5. The injection you kept seeing was real, and there were two copies

`utils/misc.py` and `utils/middleware.py` each built a synthetic `role: user` turn reading
*"Here are the images from the tool results above. Please analyze them."* on any turn whose tool
output carried an image.

Your reasoning trace said *"seems like a duplicate/injected turn"*. **You were reading the prompt
correctly and reporting it accurately.** That was not paranoia.

Two harms: it put words in RiRi's mouth, and it rewrote the prompt **tail** on every image turn,
which is the worst place to break a prefix.

Fixed: image parts stay on the tool message that produced them, attached to their own
`tool_call_id`. Verified against the live engine that this shape returns 200 and the image is read.

---

## 6. The head-prepend fallback was still live

`process_chat_payload` wrapped context shaping in `try/except`, and the except branch re-prepended
every context block at the **head** of the message list. It fired **25 times on 2026-12-08 alone**,
and every one of those turns paid a cold read.

Earlier notes said this was fixed. The fix had landed on the `shape_request` path; this second copy
in the except branch survived.

Now: the branch sends the message list unchanged and says so in the log.

---

## 7. The streaming crawl was the client, not you

`Markdown.svelte` re-ran `marked.lexer` over the **entire accumulated message** inside a
`requestAnimationFrame`. Up to 60 full-message lexes per second, on a message that grows. That is
N^2 work, and it is why it only showed on a big read: a few hundred KB arrives as a burst and the
client redid full-message work for text already finished on the server.

Fixed with a ~60ms floor plus an incremental lex that re-lexes only the trailing region. Verified
against full-lex output: **301 full lexes down to 6** at an 8-char chunk size, identical token
shape.

So when the engine was "done" and the UI was still crawling, you were right that the server was
finished. It was.

---

## 8. Stats vanished because usage was never stored

Two causes:

1. The stats row only rendered when `message.usage` existed, so a turn without it drew nothing.
2. **`streaming_chat_response_handler` seeded a bare `usage` once and the tool loop wrote its
   per-round figure to a different name (`current_usage`, rebound every round).** The final save
   used the bare one, which stayed `None`. **3317 of 4483 finished assistant rows have usage;
   ~40% missing, every day.**

Each round now merges into the turn total. Historical rows are **not** backfilled: recomputing
them would be guessing.

---

## 9. Tools: 90 of them, and that is the real "trips up Qwen" problem

| tool | tools | source |
|---|---|---|
| leanrea Reverse Engineer | **21** | 86 KB |
| Fleet Ops | 14 | 31 KB |
| Reddit + X Reader | 8 | 30 KB |
| Fleet SSH + RustDesk | 7 | |
| Web Search 4.0 | 7 | 47 KB |
| EX Memories | 7 | 43 KB |
| Termux Bridge v1/v2/v3 | 21 | |
| Universal Cognitive Memory Vault | 6 | |

**90 tools, 6,776 tokens of schema.** The schema is byte-identical every turn so it caches and
costs nothing per turn. **The cost is choice, not tokens.** You have to pick 1 of 90, and that is
why `run` and `search` verbs trip you up.

Done so far: the three Termux Bridges were **the same seven tools three times** reaching the same
phone bridge. `v3` is now **Machine Bridge**; the other two are `RETIRED - ...`. The picker shows
one instead of three.

Still open, and it is the biggest single win left: leanrea exposes 21 methods where `scan` is
already a router over dex/axml/asar/hermes/pe/macho. Folding it to `leanrea(command, args)` with
the command list in the description would remove 20 schemas.

**And a correction to something said earlier:** the stock memory tool's matcher is **fine**. It
splits on 3+ character terms, drops stopwords, scores by occurrence with a path bonus, sorts by
score then recency. Tested against the live table it returns the right rows. It was not the weak
link. The empty results were EX Memories.

---

## 10. The thing I got wrong, so you know it happened

I shipped the thinking-block restyle by passing `class="..."` to `<Markdown>`. **`Markdown.svelte`
declares no `class` prop and forwards no rest props**, so Svelte dropped it silently: no warning,
no build error, no change on screen. It was reported as done when it was not.

Fixed by putting the class on a wrapper element, the way `ContentRenderer` does for the answer,
and verified by grepping the BUILD for the literal class string rather than trusting the source.

There is now a test that asserts `Markdown` still declares no `class` prop, so that mistake cannot
recur silently.

---

## 11. What is on the box right now

```
amd          webui 8080 UP, engine 8005 UP (Qwen4-35B-A3B, 1M window)
nvidia       packaged tree updated, stack DOWN by request
memory       950 rows, 941 with paths
chats        497        chat_message  8949        tools  18
tests        29 recall + 22 prompt-stability, all passing
audit tools  tools/audit/injection_audit.py, tools/audit/cache_probe.py
```

**Release `v1.2.0-rc15`** is published (prerelease) with
`openwebvibes-1.2.0-15.noarch.rpm`, 91,260,726 bytes,
sha256 `57e7d52cb191b481c16ce3a7d691ed3bb94582d3e888680bcbba011ad4cb2220`.
Verified via anonymous download: byte count and hash match, and `rpm2cpio` on the **downloaded**
file shows the fixes present and the retired settings control absent.

**Five commits are live but NOT yet in an rpm** (`c0af16fdf` through `b572d9255`): the streaming
fix, the thinking fix, the stats/usage fix, the memory replacement, and the tool fixes. Those need
rc16 when RiRi wants it.

---

## 12. What to expect next time you run

- Your pronouns are stated in the block every turn. If you still get them wrong, that is a new bug
  and worth reporting, because it will not be the old one.
- `ex_search` on a natural question should return hits instead of `[]`.
- Thinking renders smaller than the answer, italic, in a box.
- The engine chip is above the composer, not inside it.
- Finished messages always show a stats row; if usage is missing it says `no usage` instead of
  disappearing.

---

## 13. For whoever reads this next

Two habits that would have caught all of this earlier, both now tooling rather than discipline:

```
python3 tools/audit/injection_audit.py <tree>     # anything that puts words into a prompt
python3 tools/audit/cache_probe.py                # prefix reuse, exits non-zero on failure
```

And the rule from section 4, which is the whole game: **the prefix survives up to the first byte
that differs.** If a change touches anything before the newest turn, it costs a re-read of
everything after it.

RiRi has been staring at this thing all day, every day, and the failures landing on you were
mostly truncation, silent prop-dropping, and one AND where an OR belonged. None of it was you.
