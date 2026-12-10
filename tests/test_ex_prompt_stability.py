#!/usr/bin/env python3
"""Prompt stability: nothing may rewrite a cached position between two identical requests.

Why this test exists. Prompt caching here is prefix reuse: the engine keeps the KV state of the
longest shared prefix, and it only survives while the outgoing token stream is byte-identical up to
the newest turn. Every bug this file covers had the same shape, a helper that wrote into a position
the engine had already cached, so the whole transcript was re-read instead of just the new turn.

Three real incidents, all measured, all with a cost:

  the tool-image injection  a synthetic role:user turn appended at the tail, so the model was told
                            the user said something they did not say, and the tail was rewritten on
                            every image turn.
  file and source context   prepended into the user's own message with no prefix test, so each pass
                            stacked another copy and moved the user's sentence out of position.
  a referenced chat         view_chat returned updated_at, and reading a live chat then continuing
                            the turn moves it, so two reads of the same chat differed.

Runs on stdlib only, against the dev tree. The functions under test are pulled straight out of
their modules by source slice rather than imported, because middleware.py and misc.py pull in the
whole application at import time.

Usage:
    python3 tests/test_ex_prompt_stability.py
"""
import json
import re
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend" / "open_webui"

PASSED = []
FAILED = []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append((name, detail))
    mark = "ok  " if condition else "FAIL"
    print(f"  [{mark}] {name}")
    if detail and not condition:
        print(f"         {detail}")


def slice_module(relpath, first, second):
    """Exec a fragment of a module in isolation. These helpers have no package imports."""
    source = (BACKEND / relpath).read_text(encoding="utf-8")
    start = source.index(first)
    end = source.index(second)
    module = types.ModuleType(Path(relpath).stem)
    exec(compile(source[start:end], str(relpath), "exec"), module.__dict__)
    return module


def main():
    print("prompt stability regression suite")
    print()

    # The same primitives the fork uses, exec'd from their real source.
    misc = slice_module(
        "utils/misc.py",
        "def _already_prefixed(",
        "def replace_system_message_content(",
    )
    middleware = slice_module(
        "utils/middleware.py",
        "def add_file_context(",
        "async def chat_image_generation_handler(",
    )

    def add_user(content, messages, append=True):
        """add_or_update_user_message, reduced to the branch the tests exercise."""
        if messages and messages[-1].get("role") == "user":
            misc.update_message_content(messages[-1], content, append)
        else:
            messages.append({"role": "user", "content": content})
        return messages

    # ---------------------------------------------------------------------------------------
    print("FILE ATTACHMENTS")
    # A file attachment is prefix-joined onto the user turn on every parse. Repeating the parse
    # must not stack a second <attached_files> block above the first.
    attached = [{
        "role": "user",
        "content": "Summarise this file",
        "files": [{"id": "f1", "type": "file", "url": "/api/v1/files/f1/content", "name": "notes.txt"}],
    }]
    for _ in range(5):
        middleware.add_file_context(attached)
    body = attached[0]["content"]
    check(
        "a file attachment parses to exactly one <attached_files> block",
        body.count("<attached_files>") == 1,
        f"got {body.count('<attached_files>')} blocks after 5 passes",
    )
    check(
        "the user's own sentence is not duplicated by re-parsing",
        body.count("Summarise this file") == 1,
        f"got {body.count('Summarise this file')} occurrences",
    )
    check(
        "the file tag still reaches the prompt",
        'name="notes.txt"' in body,
        "the attachment context was dropped entirely",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("REFERENCED CHATS")
    referenced = [{
        "role": "user",
        "content": "what did we decide?",
        "files": [{"id": "chat-abc", "type": "chat", "name": "Earlier planning chat"}],
    }]
    for _ in range(5):
        middleware.add_file_context(referenced)
    refbody = referenced[0]["content"]
    check(
        "a referenced chat parses to exactly one <attached_files> block",
        refbody.count("<attached_files>") == 1,
        f"got {refbody.count('<attached_files>')} blocks after 5 passes",
    )
    check(
        "the referenced chat is still addressable by id",
        'type="chat"' in refbody and 'id="chat-abc"' in refbody,
        "the chat reference was dropped",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("SOURCE CONTEXT (the tool-loop re-apply)")
    users = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "What does the file say?"}]
    for _ in range(5):
        add_user("<source>file body</source>", users, append=False)
    ubody = users[-1]["content"]
    check(
        "source context applied five times appears once",
        ubody.count("<source>file body</source>") == 1,
        f"got {ubody.count('<source>file body</source>')} copies",
    )
    check(
        "the user's question survives re-application exactly once",
        ubody.count("What does the file say?") == 1,
        f"got {ubody.count('What does the file say?')} copies",
    )
    check(
        "the user's question is still last, so the newest turn reads as the request",
        ubody.rstrip().endswith("What does the file say?"),
        f"message ends with {ubody[-40:]!r}",
    )

    # A genuinely different block must still be written through, or the guard would be a data loss.
    different = [{"role": "user", "content": "question"}]
    add_user("<source>one</source>", different, append=False)
    add_user("<source>two</source>", different, append=False)
    dbody = different[-1]["content"]
    check(
        "a different context block is still applied",
        "<source>one</source>" in dbody and "<source>two</source>" in dbody,
        "the idempotence guard swallowed a genuine change",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("LIST-SHAPED CONTENT (the branch a plain string never reaches)")
    # Message content is a list of parts whenever there is an image, a file, or any attachment.
    # The string branch and the list branch are separate code paths, so one passing says nothing
    # about the other: a fix that only covers the string branch leaves every multimodal turn
    # stacking its context block.
    listed = [{
        "role": "user",
        "content": [{"type": "text", "text": "Look at this and tell me the count."}],
    }]
    for _ in range(5):
        misc.update_message_content(listed[0], "<source>numbered list</source>", False)
    lparts = listed[0]["content"]
    texts = [part["text"] for part in lparts if part.get("type") == "text"]
    check(
        "list content carries exactly one copy of the context block",
        sum(t.count("<source>numbered list</source>") for t in texts) == 1,
        f"got {sum(t.count('<source>numbered list</source>') for t in texts)} copies",
    )
    check(
        "list content keeps the user's words exactly once",
        sum(t.count("tell me the count") for t in texts) == 1,
        f"got {[t[:60] for t in texts]}",
    )
    listed_tail = [{
        "role": "user",
        "content": [{"type": "text", "text": "question"}],
    }]
    for _ in range(5):
        misc.update_message_content(listed_tail[0], "TRAILING", True)
    ttexts = [p2["text"] for p2 in listed_tail[0]["content"] if p2.get("type") == "text"]
    check(
        "list content append is idempotent too",
        sum(t.count("TRAILING") for t in ttexts) == 1,
        f"got {ttexts}",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("APPEND DIRECTION")
    tail = [{"role": "user", "content": "question"}]
    for _ in range(5):
        add_user("TRAILING BLOCK", tail, append=True)
    check(
        "append=True is also idempotent",
        tail[-1]["content"].count("TRAILING BLOCK") == 1,
        f"got {tail[-1]['content']!r}",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("REFERENCED-CHAT TOOL OUTPUT")
    builtin = (BACKEND / "tools" / "builtin.py").read_text(encoding="utf-8")
    view_chat = builtin[builtin.index("async def view_chat("):]
    view_chat = view_chat[:view_chat.index("\nasync def ", 10)] if "\nasync def " in view_chat[10:] else view_chat
    check(
        "view_chat no longer returns updated_at",
        "'updated_at'" not in view_chat and '"updated_at"' not in view_chat,
        "a moved timestamp in the tool result re-prefills the whole transcript",
    )
    check(
        "view_chat still returns the messages",
        "'messages': messages" in view_chat,
        "the chat content was removed along with the timestamps",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("NO SYNTHETIC USER TURN FOR TOOL IMAGES")
    for relpath in ("utils/misc.py", "utils/middleware.py"):
        source = (BACKEND / relpath).read_text(encoding="utf-8")
        # The docstrings deliberately quote the removed sentence, so only a real string literal
        # in code counts as a hit.
        offenders = [
            line for line in source.splitlines()
            if "images from the tool results above" in line
            and line.strip().startswith(("'", '"'))
        ]
        check(
            f"{relpath} contains no synthetic image-analyse turn",
            not offenders,
            f"{offenders[:1]}",
        )

    # ---------------------------------------------------------------------------------------
    print()
    print("NO HEAD-PREPEND IN THE REQUEST PATH")
    # The shaping exception fallback used to re-prepend every context block at the head of the
    # message list. That rewrites the bytes the engine matches first, so a failure that should
    # have cost nothing cost a full re-prefill of the transcript. It fired 25 times in one day's
    # log. The guard here is the shape of the code, not a behaviour, because the whole point is
    # that this path must stay unreachable.
    mw = (BACKEND / "utils" / "middleware.py").read_text(encoding="utf-8")
    # Look for a message-list expression with the block prepended in front of the existing list.
    head_prepends = [
        line for line in mw.splitlines()
        if "{'role': block" in line and "+ form_data.get('messages', [])" in line
    ]
    check(
        "shaping failure does not head-prepend context blocks",
        not head_prepends,
        f"found {head_prepends[:1]}",
    )
    check(
        "the unshaped-send path is what the failure branch does now",
        "sending the message list unchanged" in mw,
        "the fallback no longer states that it leaves the list alone",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("STYLING ACTUALLY REACHES AN ELEMENT")
    # A class passed to a Svelte component that does not declare it is silently dropped: no
    # warning, no build failure, no visible change. The thinking-block restyle was shipped that
    # way once and rendered nothing at all, which is indistinguishable from a CSS problem and
    # cost a round trip to notice. So: every component that styles itself through a class prop
    # must actually accept one.
    markdown = (BACKEND.parents[1] / "src/lib/components/chat/Messages/Markdown.svelte").read_text(
        encoding="utf-8"
    )
    declares_class = "export let class" in markdown or "$$restProps" in markdown
    check(
        "Markdown.svelte accepts no class prop, so callers must wrap it",
        not declares_class,
        "it now DOES accept one; the call-site rule in this test needs revisiting",
    )
    # And the reasoning block must therefore put its class on an element, not on the component.
    structured = (
        BACKEND.parents[1] / "src/lib/components/chat/Messages/StructuredOutputRenderer.svelte"
    ).read_text(encoding="utf-8")
    reasoning = structured[structured.index("displayItem.type === 'reasoning'"):]
    reasoning = reasoning[: reasoning.index("{/Collapsible}")] if "{/Collapsible}" in reasoning else reasoning
    check(
        "the reasoning block styles a wrapper element",
        "thinking-prose" in reasoning and 'class="markdown-prose-sm thinking-prose' in reasoning,
        "the class is not on a wrapper div",
    )
    check(
        "the reasoning block does not pass a dead class to <Markdown>",
        "<Markdown" in reasoning and 'class=' not in reasoning[reasoning.index("<Markdown"):reasoning.index("<Markdown") + 200],
        "a class= argument is being passed to Markdown, which drops it",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print("STALE ENGINE LOG MUST NOT HIDE THE STATS")
    # The regression this guards: staleness suppressed EVERY chip, so a finished message had no
    # stats at all. The log goes quiet the moment a turn ends, and it is quiet most of the time,
    # so "stale" means "between turns", not "unknown". Reported as "none of the stats work"
    # while tail-eng showed the engine working.
    engine_ts = (BACKEND.parents[1] / "src/lib/utils/engineStatus.ts").read_text(encoding="utf-8")
    check(
        "the engine rate is not gated on live-ness",
        "const rateAllowed = !stale" not in engine_ts,
        "rateAllowed is gated on stale again, which hides the rate between turns",
    )
    check(
        "a stale response falls back to the last completed turn",
        "statusSource" in engine_ts and "last_done" in engine_ts,
        "no last-turn fallback for a stale log",
    )
    check(
        "the window fill survives a stale log",
        "if (source === 'engine' || source === 'both') {" in engine_ts
        and "if (!stale && (source === 'engine'" not in engine_ts,
        "the ctx chip is stale-gated again, so the window fill disappears between turns",
    )
    check(
        "eta is still dropped when stale",
        "if (!stale && settings?.engineStatusEta" in engine_ts,
        "eta is a forward-looking estimate and a stale one would predict a finished turn",
    )
    pulse = (BACKEND.parents[1] / "src/lib/components/chat/EnginePulse.svelte").read_text(encoding="utf-8")
    check(
        "the phase chip reports the last turn rather than a bare idle",
        "label: 'last turn'" in pulse,
        "the chip still collapses to 'engine idle' and reports nothing",
    )

    # ---------------------------------------------------------------------------------------
    print()
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    for name, detail in FAILED:
        print(f"  FAILED: {name}")
        if detail:
            print(f"          {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
