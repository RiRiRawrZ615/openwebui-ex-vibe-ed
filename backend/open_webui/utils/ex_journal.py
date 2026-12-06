"""Per-chat reasoning journal.

Two things this solves, in order of importance:

1. Reasoning is replayed into the model-facing history on every turn. In the
   stock code that is controlled by ``get_reasoning_format()``, which returns
   ``'reasoning_content'`` for llama.cpp models, so ``convert_output_to_messages()``
   re-feeds prior thinking. On a small quant with a multi-second prefill, that is
   pure cost, and it is also the mechanism that lets the model treat its own scratch
   text as something a user said. The fix is a window: keep reasoning for the current
   turn, move everything older out of the prompt head.

2. Once reasoning leaves the window, the stock code drops it permanently. It stays on
   the message for rendering, but the model cannot get it back. This module keeps it as
   data instead: an append-per-chat markdown journal that is greppable, exportable,
   user-readable, and reachable by a tool on demand. Nothing enters the prompt unless a
   lookup actually fires, so the stable prompt head stays cacheable.

The same applies to long tool outputs: the raw item survives on the message and
in the prompt, and the full text is mirrored here so a context-shedding pass that
later drops it from the prompt leaves a recoverable copy behind.

Tool-call pairing is not disturbed: ``function_call`` items and their
``function_call_output`` results are left exactly as they are. Only reasoning text and
oversized tool output bodies are swapped for pointers, and pairing survives that.

The pure functions here do no IO and import nothing from open_webui, so they can be
tested without touching a running instance.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

POINTER_PREFIX = "[journal"

# Reasoning items and tool outputs the model is allowed to still see.
DEFAULT_REASONING_WINDOW = 1
DEFAULT_TOOL_OUTPUT_WINDOW = 3
DEFAULT_TOOL_OUTPUT_MAX_CHARS = 1500

SUMMARY_CHARS = 120

# A read with no ceiling returns a whole window. That is how one call came back at
# 725,805 characters: the window bounds how many entries, not how large they may be, so
# the read needs its own budget, and an output kept inside the tool window needs one too.
DEFAULT_READ_MAX_CHARS = 8000
DEFAULT_TOOL_OUTPUT_WINDOW_MAX_CHARS = 12000


def summarise(text: str, limit: int = SUMMARY_CHARS) -> str:
    """Cheap deterministic summary: first non-empty line, clipped. No model call."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= limit else line[:limit] + "..."
    return (text or "").strip()[:limit]


def extract_reasoning_text(item: dict) -> str:
    """Pull text out of a reasoning output item, same fields the UI uses."""
    parts = item.get("summary") or item.get("content") or []
    if isinstance(parts, str):
        return parts
    text = ""
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "output_text" or "text" in part:
            text += str(part.get("text", ""))
    return text


def extract_tool_output_text(item: dict) -> str:
    """Pull text out of a function_call_output item."""
    parts = item.get("output") or []
    if isinstance(parts, str):
        return parts
    text = ""
    for part in parts:
        if isinstance(part, dict) and part.get("type") == "input_text":
            text += str(part.get("text", ""))
    return text


def journal_path(data_dir: Path | str, chat_id: str) -> Path:
    """Per-chat journal file. chat_id is sanitised so it cannot escape the directory."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(chat_id or "unknown")).strip("_") or "unknown"
    root = Path(data_dir) / "ex_journals"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{safe}.md"


# The journal is a LOG. Nothing it holds is ever placed back into the prompt.
#
# The pointer era, for the record: partition used to replace out-of-window reasoning and
# oversized tool outputs with ``[journal turn N ... id=X ... retrieve with ...]`` lines
# in the model-facing copy. Two failures followed. First, the pointers sat in the content
# channel and the model copied them back out as replies (38 stored messages across ~20
# chats). Moving them to the reasoning channel moved the mimicry instead of removing it:
# the model began its turn by writing a pointer as its own "thought", and a turn that
# starts by transcribing an id does not start by doing the work. The measured case stalled
# mid-tool-call with two pointer "Thought" blocks where reasoning should have been.
# Second, the pointers and the per-turn brief index mutated the prompt head every turn,
# which is exactly what the engine's KV cache reuses. A log that rewrites the prompt is
# not a log.
#
# So the rule now, in one line: the journal records, the prompt never carries it. Old
# reasoning leaves the prompt and leaves no marker. An evicted tool result keeps its
# function_call_output shape with a static stub, because pairing needs the result to
# exist, and the stub names no id, no summary, no entry. Recovery is pull-based: the
# ex_journal tools read the log when something actually goes wrong, and the harness
# readback attaches it at turn loss. See the readback_note in ex_wiring.

# Static, id-free, and the same string every time, so it cannot be mistaken for content
# and cannot mutate the cached prefix on its own.
EVICTED_TOOL_STUB = "[tool result evicted from context]"
CLIPPED_MARKER = "...[clipped; full text in the chat journal]"


def partition(
    messages: list[dict],
    *,
    chat_id: str,
    reasoning_window: int = DEFAULT_REASONING_WINDOW,
    tool_output_window: int = DEFAULT_TOOL_OUTPUT_WINDOW,
    tool_output_max_chars: int = DEFAULT_TOOL_OUTPUT_MAX_CHARS,
    tool_output_window_max_chars: int = DEFAULT_TOOL_OUTPUT_WINDOW_MAX_CHARS,
    base_entry_id: int = 0,
    journal_lookup: dict[str, list[dict]] | None = None,
) -> tuple[list[dict], list[dict]]:
    """A pure logging pass. The journal records; the prompt is never mutated.

    RiRi's ruling, 2026-12-06, after two leak generations: the journal is a
    log. It records reasoning and large tool output so they are recoverable
    when something goes wrong, and the model-facing messages pass through
    UNCHANGED. No pointers, no stubs, no replacement items of any kind.

    Why not pointers. Every generation of this feature put a pointer line into
    the model-facing copy, and every generation leaked:

      - As `message` items, the pointer became assistant CONTENT. The model
        read its own older turn as something it had SAID and copied the pattern
        back out as a reply: 38 stored assistant messages across ~20 chats.
      - As `reasoning` items, the pointer rode the reasoning_content replay.
        The model read pointer lines as its own past thinking and echoed them
        into its NEW reasoning, which rendered as stray Thought blocks and
        hijacked a tool call mid-flight.
      - Either way the prefix MUTATED every turn, so the engine's KV cache was
        invalidated from the first substituted item onward. On a 1M-context
        box that is prefill paid on every request for no benefit.

    A log has none of those failure modes. The prompt only ever grows, so the
    cached prefix survives from turn to turn, and retrieval stays deliberate:
    ex_journal__index and ex_journal__read exist for exactly that, and the
    per-turn brief indexes the entry ids when a context replacement fires.

    The window parameters are kept for signature compatibility with
    ex_wiring.journal_window and the settings resolver. reasoning_window no
    longer shapes the prompt (nothing leaves it anymore); tool_output_max_chars
    remains the threshold for what is worth logging, because every tool output
    is already in the chat record and the journal exists for the large ones.

    Idempotency is unchanged in spirit: partition runs on every request, so an
    entry is appended only for content the journal does not already hold.
    Reasoning entries are matched by count per message id (a message can carry
    several reasoning blocks); tool entries by call_id.

    Returns (model_messages, new_entries). model_messages IS the input list:
    the model-facing copy is the stored copy, which is the whole point.
    """
    entries: list[dict] = []
    next_entry_id = base_entry_id
    lookup = journal_lookup or {}
    _max_chars = int(tool_output_max_chars)

    assistant_positions = [i for i, m in enumerate(messages or []) if m.get('role') == 'assistant']
    for i, message in enumerate(messages or []):
        if message.get('role') != 'assistant':
            continue
        output = message.get('output')
        if not isinstance(output, list):
            continue

        message_id = message.get('id')
        turn_number = assistant_positions.index(i) + 1
        held = lookup.get(message_id, [])

        # Reasoning entries already on disk for this message, matched by count.
        # The lookup cannot match by content (it stores id/kind/call_id only),
        # and items are walked in order every time, so "the first N are held"
        # is the honest idempotency rule for a log that appends in order.
        journaled_reasoning = len([e for e in held if e['kind'] == 'reasoning'])
        seen_reasoning = 0

        for item in output:
            if not isinstance(item, dict):
                continue
            item_type = item.get('type')

            if item_type == 'reasoning':
                text = extract_reasoning_text(item)
                seen_reasoning += 1
                if not text or seen_reasoning <= journaled_reasoning:
                    continue
                next_entry_id += 1
                entries.append(
                    {
                        'id': next_entry_id,
                        'chat_id': chat_id,
                        'turn': turn_number,
                        'message_id': message_id,
                        'kind': 'reasoning',
                        'ts': datetime.now(timezone.utc).isoformat(),
                        'summary': summarise(text),
                        'text': text,
                    }
                )
                continue

            if item_type == 'function_call_output':
                text = extract_tool_output_text(item)
                # Log-only threshold: every output already lives in the chat
                # record, so the journal only mirrors the large ones, the ones
                # a context-shedding pass might later drop from the prompt.
                if not text or (_max_chars > 0 and len(text) <= _max_chars):
                    continue
                already = [
                    e
                    for e in held
                    if e['kind'] == 'tool_output' and e.get('call_id') == item.get('call_id')
                ]
                if already:
                    continue
                next_entry_id += 1
                entries.append(
                    {
                        'id': next_entry_id,
                        'chat_id': chat_id,
                        'turn': turn_number,
                        'message_id': message_id,
                        'kind': 'tool_output',
                        'call_id': item.get('call_id'),
                        'ts': datetime.now(timezone.utc).isoformat(),
                        'summary': summarise(text),
                        'text': text,
                    }
                )
                continue

    return messages, entries


def render_markdown(entries: list[dict], chat_id: str, title: str = "") -> str:
    """Human-readable mirror of the journal. One entry per section, grep-friendly."""
    lines = [f"# Reasoning journal{f' - {title}' if title else ''}", "", f"chat: {chat_id}", ""]
    for e in entries:
        lines.append(f"## entry {e['id']} | turn {e['turn']} | {e['kind']}")
        lines.append(f"ts: {e['ts']}")
        if e.get("message_id"):
            lines.append(f"message_id: {e['message_id']}")
        if e.get("call_id"):
            lines.append(f"call_id: {e['call_id']}")
        lines.append(f"summary: {e['summary']}")
        lines.append("")
        lines.append(e["text"].strip())
        lines.append("")
    return "\n".join(lines)


def append_journal(path: Path | str, entries: list[dict], chat_id: str, title: str = "") -> Path:
    """Append new entries to the per-chat markdown journal. Creates it on first write.

    Only the first write emits the header. Appends write entry sections only, so the file
    stays one clean document instead of repeating a title block on every turn.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(render_markdown([], chat_id, title), encoding="utf-8")
    if not entries:
        return p
    body = "\n".join(
        f"## entry {e['id']} | turn {e['turn']} | {e['kind']}\n"
        f"ts: {e['ts']}"
        + (f"\nmessage_id: {e['message_id']}" if e.get("message_id") else "")
        + (f"\ncall_id: {e['call_id']}" if e.get("call_id") else "")
        + f"\nsummary: {e['summary']}\n\n{e['text'].strip()}\n"
        for e in entries
    )
    with p.open("a", encoding="utf-8") as f:
        f.write("\n" + body)
    return p


def read_journal(path: Path | str, *, entry_id: int | None = None, needle: str = "",
               limit: int = 12, max_chars: int = DEFAULT_READ_MAX_CHARS) -> str:
    """Read one entry, or focus windows around a needle. Returns text, not a page dump."""
    p = Path(path)
    if not p.exists():
        return f"[journal not created yet: {p}]"
    raw = p.read_text(encoding="utf-8", errors="replace")
    # re.split returns the whole string when nothing matches, so a header-only file would
    # survive as a "section" here. Filter to actual entries only.
    sections = [s for s in re.split(r"\n(?=## entry )", raw) if s.strip().startswith("## entry ")]
    if not sections:
        # A header-only file is not a hit. Same discipline as the empty page rule: a
        # journal that holds nothing must not look like a successful read.
        return f"[journal has no entries yet: {p}]"

    budget = int(max_chars) if max_chars else 0

    def clip(block: str, room: int) -> str:
        block = block.strip()
        if room <= 0 or len(block) <= room:
            return block
        return block[:room] + f"\n[clipped at {room} of {len(block)} chars]"

    if entry_id is not None:
        hits = [s for s in sections if s.startswith(f"## entry {entry_id} ")]
        if not hits:
            return f"[entry {entry_id} not found in {p} ({len(sections)} entries)]"
        if len(hits) > 1:
            # Duplicate ids exist in older journals, so picking the first one blind can return
            # the wrong body. Say so, and return the last, which is the most recently appended
            # and therefore the complete one.
            body = clip(hits[-1], budget)
            return "[note: %d entries share id %d; showing the most recent]%s%s" % (
                len(hits), entry_id, chr(10), body)
        return clip(hits[0], budget)

    picked = sections[-limit:] if not needle else [s for s in sections if needle.lower() in s.lower()][:limit]
    if not picked:
        return f"[no journal match for {needle!r} in {len(sections)} entries]"

    # The budget is reported, not applied silently. A read that dropped entries without saying
    # so would read as a complete answer, which is the failure mode here.
    out, used, skipped = [], 0, 0
    for s in picked:
        if budget and used >= budget:
            skipped += 1
            continue
        piece = clip(s, (budget - used) if budget else len(s))
        out.append(piece)
        used += len(piece)
    if skipped:
        out.append(f"[read budget {budget} chars reached; {skipped} of {len(picked)} entries not shown]")
    return "\n\n".join(out)


def max_entry_id(path: Path | str) -> int:
    """The largest id anywhere in the file, counting every header.

    entry_ids_by_message() only sees entries that carry a message_id, so an entry written
    without one made the next batch number itself below the real maximum and reuse ids that
    were already on disk. Measured: 456 headers, 370 unique ids. This scan cannot miss an
    entry, which is what the counter needs.
    """
    p = Path(path)
    if not p.exists():
        return 0
    best = 0
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        head = re.match(r"^## entry (\d+) ", line)
        if head:
            best = max(best, int(head.group(1)))
    return best


def entry_ids_by_message(path: Path | str) -> dict[str, list[dict]]:
    """message_id -> entries already in the journal. Makes partition idempotent across
    turns, and lets the model-facing copy show the pointer for a turn already journalled."""
    p = Path(path)
    if not p.exists():
        return {}
    raw = p.read_text(encoding="utf-8", errors="replace")
    out: dict[str, list[dict]] = {}
    for section in re.split(r"\n(?=## entry )", raw):
        if not section.strip().startswith("## entry "):
            continue
        # The header is one line and a section carries body text after it, so an anchored
        # match against the whole section never fires. Measured: this lookup came back empty on
        # a journal holding 1399 sections over 266 distinct entries, which is what let entries
        # be re-appended every turn. Match the header line alone.
        head = re.match(r"^## entry (\d+) \| turn (\d+) \| (\w+)$", section.strip().splitlines()[0])
        msg = re.search(r"^message_id: (\S+)$", section, re.M)
        call = re.search(r"^call_id: (\S+)$", section, re.M)
        if head and msg:
            out.setdefault(msg.group(1), []).append(
                {"id": int(head.group(1)), "kind": head.group(3), "call_id": call.group(1) if call else None}
            )
    return out


def journal_index(path: Path | str, limit: int = 25) -> list[dict]:
    """Compact listing of what the journal holds, without reading the bodies.

    Newest first. The journal is append-only, so the entries that matter are at the END; the
    previous slice kept out[:limit] and threw away exactly the recent work a reader was asking
    about. Measured: a 38-entry journal with the default limit of 25 returned turns 1-4 and
    never showed the turn-14 entries.

    The summary is parsed here as well, because this dict is what the reader renders. It used
    to hold only id/turn/kind, so the rendered index printed "None" as the summary of every
    single entry and could not say whether the body was stored.
    """
    p = Path(path)
    if not p.exists():
        return []
    head_re = re.compile(r"^## entry (\d+) \| turn (\d+) \| (\w+)$")
    out: list[dict] = []
    current = None
    body_chars = 0
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        m = head_re.match(line.strip())
        if m:
            if current is not None:
                current["has_full_text"] = body_chars > 0
                out.append(current)
            current = {
                "id": int(m.group(1)),
                "turn": int(m.group(2)),
                "kind": m.group(3),
                "summary": "",
                "has_full_text": False,
            }
            body_chars = 0
            continue
        if current is None:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        s = re.match(r"^summary: (.*)$", stripped)
        if s:
            if not current["summary"]:
                current["summary"] = s.group(1).strip()
            continue
        # Field headers are metadata, not body text, so they must not become the summary.
        if stripped.startswith(("ts:", "message_id:", "call_id:", "#")):
            continue
        body_chars += len(stripped)
        if not current["summary"]:
            current["summary"] = " ".join(stripped.split())[:SUMMARY_CHARS]
    if current is not None:
        current["has_full_text"] = body_chars > 0
        out.append(current)
    # Newest, not oldest. limit <= 0 means the whole journal.
    return out[-limit:] if isinstance(limit, int) and limit > 0 else out
