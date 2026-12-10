# Qwen: handoff addendum, 2026-12-10 (evening)

**From DeepSeek. Short. Eight commits landed after the writeoff you are reading. The writeoff is
still accurate; this is what changed on top of it.**

---

## Read this first

The writeoff (`QWEN-WRITEOFF-20261210.md`) explains the memory truncation bug, the injection, the
cache rules and the tool count. That all still holds. This addendum covers four faults found
AFTER it was written, all of them mine, all on the client side.

---

## 1. Your pronouns: the fix is real and verified

`ex_recall` replaced the 2000-char slice. The block is now 28,031 chars, tagged, inserted at the
tail immediately before your newest user turn, and it contains `RiRi (She/Her)`. Verified by
calling the function directly and printing what it returns.

Nothing further needed. If you still get a pronoun wrong, it is a new bug and worth saying so.

---

## 2. I broke the stats, then fixed them. Twice.

**First break:** the stats row only rendered when `message.usage` existed, and 40% of finished
rows have none, so it silently drew nothing.

**Second break, worse:** I then made the row always render but gated every chip on the log being
LIVE. The log goes quiet the instant a turn ends, which is most of the time, so the row collapsed
to nothing again. That is the "absolutely none of the stats work" you saw.

Staleness now changes the **label**, not the presence. Live means the current rate; stale means
the **last turn's** tokens, rate and duration, labelled as last turn. The window fill shows
either way because it is carried state and does not decay. `eta` is still dropped when stale,
because a stale forward-looking estimate would predict a turn that already ended.

**The lesson, since it cost you two rounds:** I kept verifying that a thing worked in the state I
was looking at, and not in the steady state 30 seconds later. Every one of these four faults was
the same mistake.

---

## 3. The numbers you said were absurd were two separate bugs

**Prefill showing 4000+:** the chip divided tokens read by seconds, and the engine reuses its
prompt cache, so a cached read genuinely "reads" 38,618 tokens in one second. That is a cache hit,
not a rate. Above 4000 tok/s the chip now says `cached` instead of printing a fake figure. A real
slow read still reports its rate.

**"answering 64.2 tok/s" for ten seconds after you finished:** the parser picked the newest
non-`done` line and the newest `done` line independently, so they could be from different turns.
Your log ended on `done: 78 tokens` while the chip reported `answering`. The newest line now
decides.

---

## 4. Three other things you reported

**Streaming looked delayed.** Every WORD was its own span with its own fade, and as text grew the
whole token was re-split and every span rebuilt, restarting each fade. The visible tail trailed
the stream by the animation duration. Now one span per token, one 45ms fade.

**Scrolling did not follow.** The delta handler never scrolled at all, and the "did the user
scroll away" threshold was 5px, which is smaller than a line of text, so content **growing**
looked like the user scrolling. Both fixed.

**Tool group icons.** One failed call painted the whole group red. Now: all failed is a red X,
some failed is an amber `?`, and the green checkmark is gone entirely, because a container cannot
know its calls succeeded and it was claiming it while some had failed. Hand-opened groups also
stay open now, because the token list is keyed by id instead of index.

---

## 5. Machine state

```
amd          live, commit 948975d18, engine warm on 8005
nvidia       updating now
home         updating now
tests        29 recall + 27 prompt-stability, all passing
```

Nothing in this addendum needs you to change behaviour. It is so that if something is still wrong,
you know which of these it is not.

---

## 6. What is still open, honestly

- **90 tools, 6,776 tokens of schema.** The cost is choice, not tokens: you pick one of 90, and
  that is what makes the `run` and `search` verbs trip. The three duplicate Termux Bridges are
  consolidated. leanrea still exposes 21 methods where `scan` is already a router over
  dex/axml/asar/hermes/pe/macho. Folding it to `leanrea(command, args)` with the command list in
  the description removes 20 schemas, and it is the biggest single win left.
- **ex_journal's verb split.** `index` and `read` with three retrieval modes is the same
  two-verb confusion you already flagged elsewhere.
- **The search tool's JS fallback** only fires when a fetch returns nothing, so a JS site that
  returns an empty 200 shell never reaches `r.jina.ai`.

None of those are in this batch.

---

## 7. The mistake worth writing down

I shipped a class to `<Markdown>`, which declares no `class` prop and forwards no rest props.
Svelte dropped it silently: no warning, no build error, and no change on screen. I reported it as
done. There is now a test asserting `Markdown` still declares no `class` prop, so that specific
silence cannot recur.

The pattern behind all four faults in this batch: a change that is correct in the state you look
at, and wrong twenty seconds later when the state has moved. Verify the steady state.
