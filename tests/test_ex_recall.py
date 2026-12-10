#!/usr/bin/env python3
"""Recall: the memory block must contain the facts that matter, every turn.

Why this test exists. The path this replaced concatenated 950 memory rows and sliced the result
to 2000 characters from a list sorted by path. Measured on the live database, the block a turn
actually received was SIX rows, all of them ``user/communication_preferences/style``, and
``user/identity/personal_details`` (which carries the pronouns) was not in it at all. The
symptom reported by the user was wrong pronouns and forgotten facts. The cause was not scoring,
it was that the fact was never sent.

Every check below is one of the ways a selection scheme can fail in the same direction: it can
starve identity, it can let one subject crowd out all others, it can drop a pinned fact to save
space, or it can produce a different block for the same input (which breaks prompt caching).

Runs on stdlib only against the tree. No database, no model, no network: the rows are fixtures,
because a test that needs the live memory table to make its point is not a test.

Usage:
    python3 tests/test_ex_recall.py
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from open_webui.utils.ex_recall import (  # noqa: E402
    build,
    render,
    search_rows,
    tier_for,
    is_pinned,
    family_for,
    TIER_IDENTITY,
    TIER_DURABLE,
    TIER_CONTEXT,
)

PASSED = []
FAILED = []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append((name, detail))
    print(f"  [{'ok  ' if condition else 'FAIL'}] {name}")
    if detail and not condition:
        print(f"         {detail}")


NOW = 1_700_000_000


def row(path, content, age=0):
    return {"path": path, "content": content, "updated_at": NOW - age}


def main():
    print("recall selection suite")
    print()

    # ---------------------------------------------------------------------------------------
    print("TIER ASSIGNMENT")
    check("identity paths are the identity tier", tier_for("user/identity/personal_details") == TIER_IDENTITY)
    check("communication preferences are durable", tier_for("user/communication_preferences/style") == TIER_DURABLE)
    check("project context is the context tier", tier_for("context/owv/harness") == TIER_CONTEXT)
    check("identity is pinned", is_pinned("user/identity/riri_nature"))
    check("an arbitrary context path is not pinned", not is_pinned("context/gaming/metroid"))
    check("family groups a subject, not a single row",
          family_for("user/social/friends/goopa") == family_for("user/social/friends/yuri"))
    check("a different subject is a different family",
          family_for("user/social/friends/goopa") != family_for("context/fleet/machines"))

    # ---------------------------------------------------------------------------------------
    print()
    print("THE REPORTED BUG: THE PRONOUN FACT MUST ARRIVE")
    # This is the exact shape that failed: a huge, early-sorting, attention-grabbing path plus a
    # small identity row that must not be missed.
    rows = [
        row("user/communication_preferences/style", "Avoid sycophancy. " * 400),
        row("user/communication_preferences/tone", "Be casual. " * 200),
        row("user/identity/personal_details", "RiRi (She/Her): 26. Default speaker."),
    ]
    r = build(rows, budget=2000, now=NOW)
    check("the identity row survives a budget that a big row eats",
          "user/identity/personal_details" in r.included_paths,
          f"included: {r.included_paths}")
    check("the fact text is in the block",
          "She/Her" in r.block,
          r.block[:200])
    check("the pinned row is recorded as pinned",
          "user/identity/personal_details" in r.pinned_paths)

    # ---------------------------------------------------------------------------------------
    print()
    print("NO SINGLE SUBJECT MAY CROWD OUT THE REST")
    # The live failure one level down: 15 rows about one friend, written in one batch, all newest
    # first, took the whole durable tier and nothing about any other subject got in.
    rows = [row(f"user/social/friends/person{i}", f"fact about person {i} " * 40, age=i) for i in range(15)]
    rows.append(row("user/preferences/theme", "Prefers navy."))
    rows.append(row("context/owv/harness", "The harness does not tamper with chats."))
    r = build(rows, budget=20000, now=NOW)
    fams = {family_for(p) for p in r.included_paths}
    check("more than one family is represented", len(fams) > 1, f"families: {sorted(fams)}")
    check("the one-subject flood did not take every slot",
          sum(1 for p in r.included_paths if p.startswith("user/social/friends")) <= 3,
          f"friend rows included: {sum(1 for p in r.included_paths if p.startswith('user/social/friends'))}")
    check("an unrelated subject still reached the block",
          any(p.startswith("context/") or p.startswith("user/preferences") for p in r.included_paths),
          f"included: {r.included_paths}")

    # ---------------------------------------------------------------------------------------
    print()
    print("IDENTITY IS CAPPED, NOT UNBOUNDED")
    # user/identity is 28,900 chars across 47 rows in the live table. Sending it whole every turn
    # would starve everything else, which is the same failure wearing a different hat.
    rows = [row(f"user/identity/thing{i}", f"identity detail {i} " * 200) for i in range(40)]
    rows.append(row("context/fleet/machines", "amd, nvidia, home."))
    r = build(rows, budget=12000, now=NOW)
    identity_chars = sum(len(x) for x in r.block.splitlines() if "identity detail" in x)
    check("identity did not consume the whole budget",
          identity_chars < 12000,
          f"identity chars {identity_chars} of 12000")
    check("something outside identity still fits", len(r.included_paths) > 1, f"{r.included_paths[:5]}")

    # ---------------------------------------------------------------------------------------
    print()
    print("DETERMINISM (a block that changes shape breaks the cache)")
    rows = [
        row("user/identity/personal_details", "RiRi (She/Her)."),
        row("user/communication_preferences/style", "Avoid sycophancy."),
        row("context/owv/harness", "No harness control touches a chat."),
        row("context/fleet/machines", "amd, nvidia, home."),
    ]
    a = build(rows, budget=9000, now=NOW)
    b = build(list(reversed(rows)), budget=9000, now=NOW)
    check("reversing the input order produces the same block", a.block == b.block,
          "the block depends on input order, which would break prefix reuse")
    check("building twice is byte-identical", build(rows, budget=9000, now=NOW).block == a.block)

    # ---------------------------------------------------------------------------------------
    print()
    print("DEDUPE AND LABELLING")
    rows = [
        row("user/social/friends/a", "Dan is from Brazil."),
        row("user/social/friends/a", "Dan is from Brazil.", age=10),
        row("user/social/friends/a", "Dan is from Brazil.", age=20),
    ]
    r = build(rows, budget=9000, now=NOW)
    check("identical content is not repeated", r.block.count("Dan is from Brazil") == 1,
          f"appeared {r.block.count('Dan is from Brazil')} times")

    facts = build([row("user/identity/personal_details", "RiRi (She/Her).")], budget=4000, now=NOW)
    out = render(facts, retrieval={"hits": [{"text": "comfyui is on this box ... Rin=RiRi.",
                                             "role": "user", "score": 0.43}]})
    check("facts and recalled passages are labelled differently",
          "[memory: facts]" in out and "recalled passages" in out, out[:200])
    check("a recalled passage is subordinated to a fact",
          out.index("[memory: facts]") < out.index("recalled passages"))
    check("the retrieval caveat says it may be stale",
          "stale" in out.lower() or "out of context" in out.lower())
    check("render with no hits adds no empty section",
          "recalled passages" not in render(facts, retrieval={"hits": []}))

    # ---------------------------------------------------------------------------------------
    print()
    print("EXACT SEARCH (no model, no embedding)")
    rows = [
        row("user/identity/personal_details", "RiRi (She/Her) prefers italics for thinking."),
        row("context/owv/harness", "The prompt cache survives a tail insert."),
        row("context/gaming/metroid", "Metroid Prime 4 has an EEEE sound on emulators."),
    ]
    hits = search_rows(rows, "prompt cache")
    check("search finds the right row first", hits and "prompt cache" in hits[0]["content"],
          f"{[h['content'][:40] for h in hits]}")
    check("search does not match an unrelated row on a shared name",
          all("Metroid" not in h["content"] for h in search_rows(rows, "prompt cache")),
          f"{[h['content'][:40] for h in search_rows(rows, 'prompt cache')]}")
    check("search returns nothing for no terms", search_rows(rows, "a") == [])
    check("search is case-insensitive", search_rows(rows, "RIRI") == search_rows(rows, "riri"))

    # ---------------------------------------------------------------------------------------
    print()
    print("REPORT HONESTY")
    r = build([row("user/identity/personal_details", "RiRi (She/Her).")], budget=9000, now=NOW)
    rep = r.as_report()
    check("the report counts what was included, not what was considered",
          rep["included"] == len(r.included_paths), f"{rep}")
    check("the report exposes dropped rows", "dropped" in rep)
    check("claimed chars match the block", rep["chars"] == len(r.block))

    print()
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    for name, detail in FAILED:
        print(f"  FAILED: {name}")
        if detail:
            print(f"          {detail}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
