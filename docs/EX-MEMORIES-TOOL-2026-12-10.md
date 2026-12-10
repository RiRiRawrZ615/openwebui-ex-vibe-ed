# EX Memories: the empty-search fix

## The bug

`_fts_query` quoted **every** term and joined them with an implied AND:

```
"how" "do" "I" "fix" "the" "thinking" "block" "font"
```

Against the live index (11,490 rows) that returns **zero** hits. The same question with the
stopwords removed returns results:

| query | built by old code | hits |
|---|---|---|
| `thinking block font` | `"thinking" "block" "font"` | 1 |
| `how do I fix the thinking block font` | `"how" "do" "I" "fix" "the" "thinking" "block" "font"` | **0** |
| `what are RiRi's pronouns` | `"what" "are" "RiRi's" "pronouns"` | 1 (by luck) |
| `metroid prime 4 emulator EEEE sound` | all six terms | 1 |

A question is not a keyword list. Requiring every word, stopwords included, meant the more
naturally something was asked the *less* likely anything matched. Empty results were the common
case, which is exactly what was reported.

Second fault: the OR fallback only fired on a **SQL exception**. A strict AND that matches
nothing is not an error, it is a successful query returning no rows, so it never fell through.

## The fix

1. Stopwords dropped, longest (most specific) terms kept first.
2. A term is quoted only when it needs to be, so `RiRi's` is no longer searched literally with
   its apostrophe.
3. The strict form is capped at six terms, so a long question cannot become unsatisfiable.
4. **A zero-row result now retries as OR.** That is the change that matters: the caller gets the
   best partial match instead of `[]`.

Verified against the live index, four real questions that previously returned nothing or one
row:

| query | before | after |
|---|---|---|
| `how do I fix the thinking block font` | 0 | 15 hits |
| `can you remind me about goopi` | 0 | 15 hits |
| `why is streaming slow` | 0 | 14 hits |
| `what are RiRi's pronouns` | 1 | 10 hits |

OR returns many candidates by design; bm25 ranks them, and the top results were checked by hand
to be on-topic (all five top hits for `goopi` are real Goopi memories).

## Tool consolidation

`Termux Bridge`, `Termux Bridge v2` and `Termux Bridge v3` were the same seven tools three
times, all reaching the same phone bridge at `127.0.0.1:8790`:

- `termux_bridge_v3` -> renamed **Machine Bridge** (it is not phone-only)
- `termux_bridge` and `termux_bridge_v2` -> renamed `RETIRED - ...`

Renamed rather than deleted so the source is still recoverable. The picker now shows one bridge
instead of three identical ones.

Tool source backup from before this change: `/tmp/exmem_tool.before.py`.
