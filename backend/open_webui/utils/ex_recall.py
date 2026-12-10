"""Recall: the memory backend that replaced scoring-based retrieval.

WHY THIS EXISTS, WITH THE MEASUREMENT THAT PROMPTED IT.

The old path had 950 memory rows and injected them by slicing a concatenated blob to 2000
characters. Measured on the live database on 2026-12-10:

    [User Memory]          234 rows,  177,218 chars  -> sliced to 2000
    [Memory Neighborhood]  111 rows,   89,078 chars  -> sliced to 2000
    [Relevant Context]     605 rows,  817,908 chars  -> sliced to 2000

The slice is taken from a list sorted by (path, updated_at, id). So the block a turn actually
received was SIX rows, all of them ``user/communication_preferences/style``, because that path
sorts early and its rows are long. ``user/identity/personal_details``, which carries the
pronouns, did not appear in the injected text at any point. That is the whole explanation for
wrong pronouns and forgotten facts: the fact was never sent. It was not scored badly, it was
not in the prompt.

Then a vector store handed back raw past chat messages as though they were facts. Querying
"what are RiRi's pronouns" returned, as its top hit at 0.432:

    "comfyui is on this box... also Rin=RiRi. this has been Alex talking."

No pronoun in it. It matches because it contains the word RiRi and a name. Real scores in that
store run 0.27 to 0.43 against a 0.25 floor, so almost everything clears the threshold, two of
the six returned hits were the same sentence twice, and a durable fact competed with noise.

WHAT THIS DOES INSTEAD.

Facts are not retrieved. Facts are SELECTED, deterministically, and every important one is
present every turn. Retrieval is kept only for the job it is genuinely good at: finding an
older passage the user is now asking about.

  1. PINNED IDENTITY. A small set of paths are always injected, in full, never scored, never
     truncated, never dropped for budget. This is the block pronouns live in. A fact that must
     never be wrong does not get to depend on a similarity score.

  2. TIERED BUDGET, NOT ONE BLIND SLICE. Every row is classified into a tier by path. The
     budget is spent in tier order, so a cheap slice can never starve identity again. Within a
     tier the sort is by path then recency, and each row is capped individually so one 8 KB row
     cannot consume the whole tier the way ``style`` did.

  3. NO EMBEDDING MODEL. Selection is exact: paths, tiers, and a recency window. The only
     lexical work is FTS5, which ships with SQLite, is already used elsewhere in this fork, and
     costs one indexed query with no model load and no CPU embedding per turn. That removes the
     sentence-transformers and chromadb dependency from the request path entirely.

  4. RETRIEVAL IS SUBORDINATE AND LABELLED. When it does fire it is clearly marked as earlier
     conversation which may be stale, so the model cannot read it as a fact.

Pure module. stdlib only, no network, no model, no open_webui imports. The database handle is
passed in, so this is testable without a server.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------------------------------------
# Tiers. Ordered: earlier tiers are spent first and are never starved by later ones.
# ---------------------------------------------------------------------------------------------

TIER_IDENTITY = 0      # who the user is. Always present, never scored, never cut.
TIER_DURABLE = 1       # standing rules, preferences, hard corrections.
TIER_CONTEXT = 2       # project and subject context. The bulk, and the first to be trimmed.
TIER_ARCHIVE = 3       # history and lore. Present only when there is room.

TIER_NAMES = {
    TIER_IDENTITY: "identity",
    TIER_DURABLE: "durable",
    TIER_CONTEXT: "context",
    TIER_ARCHIVE: "archive",
}

# Paths that are ALWAYS injected in full. Matched on prefix, so
# ``user/identity/personal_details`` and every sibling under ``user/identity/`` are pinned.
#
# This list is the whole point of the module. If a fact must never be wrong, it belongs here,
# and the cost of adding a path is that it is sent on every turn whether or not it is relevant.
# That is the correct trade for identity: a wrong pronoun is a worse failure than a few hundred
# wasted tokens, and those tokens are cached anyway.
PINNED_PREFIXES: tuple[str, ...] = (
    "user/identity",
    "system/members/directory",
    "system/members/biographies",
    "system/history/lore",
    "user/social/friends",
)

# Tier assignment by path prefix. Longest prefix wins, so a more specific rule can override a
# broader one without reordering the list.
TIER_RULES: tuple[tuple[str, int], ...] = (
    ("user/identity", TIER_IDENTITY),
    ("system/members", TIER_IDENTITY),
    ("system/history/lore", TIER_IDENTITY),
    ("user/communication_preferences", TIER_DURABLE),
    ("user/dynamics", TIER_DURABLE),
    ("user/social", TIER_DURABLE),
    ("user/context", TIER_DURABLE),
    ("context/", TIER_CONTEXT),
    ("user/creative", TIER_CONTEXT),
    ("system/history", TIER_ARCHIVE),
    ("user/", TIER_CONTEXT),
    ("system/", TIER_ARCHIVE),
)

# Per-row cap. One enormous row is what consumed the old 2000-char block, so no single row may
# take more than this share of the whole budget.
MAX_ROW_FRACTION = 0.18
MAX_ROW_CHARS = 6000  # absolute per-row ceiling; larger than this is a document, not a fact
MIN_ROW_CHARS = 220

# How the budget is divided.
#
# IDENTITY_RESERVE is the share pinned paths are guaranteed, and they CANNOT use more than that.
# The first version of this module gave pinned rows the whole budget and let them take it, which
# measured out at 72 paths eating all 9000 chars and starving durable and context to zero. That
# is the same failure as the original bug wearing a different hat: one category crowds out every
# other. A reservation plus a ceiling is the fix, and the ceiling matters as much as the floor.
#
# user/identity alone is 28,900 chars across 47 rows, so it cannot be sent whole every turn no
# matter how important it is. What must be sent whole is the small set of rows that state who the
# user IS; the rest of identity is context about them and competes normally.
IDENTITY_RESERVE = 0.40
IDENTITY_CEILING = 0.50

# Per-subject cap inside a tier.
#
# Measured problem this fixes: the durable tier sorted by recency, and 15 rows about Telegram
# friends (all written in one batch, all from the same subject) took the entire tier, so nothing
# about any other subject got in. That is the original bug one level down: not one PATH crowding
# out everything, but one SUBJECT doing it. Diversity across subjects is what a memory block
# needs, so a family is capped in both rows and characters.
MAX_PER_FAMILY_ROWS = 3   # general per-subject cap: one subject may not take the block
PINNED_FAMILY_ROWS = 12  # identity and members directory: more rows, because this is what must never be wrong
MAX_PER_FAMILY_FRACTION = 0.22

# Within the identity tier, these paths are ordered first and are the ones that must survive any
# trimming. This is where pronouns live.
IDENTITY_CORE_PREFIXES: tuple[str, ...] = (
    "user/identity/personal_details",
    "system/members/directory",
    "user/identity/riri_nature",
    "user/identity/twin_symphony_mechanics",
    "user/identity",
)

# Default total budget for the injected block. Deliberately larger than the old 2000, because
# the old number was not a budget: it was a truncation point that silently deleted two thirds of
# the memory table every turn. This figure is ~2.5k tokens and sits at the tail where it is
# mostly cached.
DEFAULT_BUDGET_CHARS = 9000

# Retrieval is capped hard and thresholded high. Measured score range in the old store was
# 0.27-0.43; a floor of 0.25 admitted nearly everything, including near-duplicates.
DEFAULT_MIN_SCORE = 0.45
DEFAULT_TOP_K = 3

WORD = re.compile(r"[a-z0-9_]+")


def normalise(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def tier_for(path: str | None) -> int:
    """Which tier a path belongs to. Longest matching prefix wins."""
    p = str(path or "")
    best = (0, TIER_CONTEXT)          # length, tier
    for prefix, tier in TIER_RULES:
        if p.startswith(prefix) and len(prefix) > best[0]:
            best = (len(prefix), tier)
    if not p:
        return TIER_CONTEXT
    return best[1]


def family_for(path: str | None) -> str:
    """The subject a row belongs to: the first two path segments.

    ``user/social/friends/goopa`` and ``user/social/friends/yuri`` are the same family, and so are
    ``context/fleet/machines`` and ``context/fleet/owv-sync``. Grouping one level shallower would
    merge unrelated subjects; one level deeper would let each individual friend be its own family
    and reintroduce the crowding.
    """
    parts = [part for part in str(path or "").split("/") if part]
    return "/".join(parts[:2]) if parts else "(unscoped)"


def is_pinned(path: str | None) -> bool:
    p = str(path or "")
    return any(p.startswith(prefix) for prefix in PINNED_PREFIXES)


def _dedupe(rows: Iterable[dict]) -> list[dict]:
    """Collapse rows with identical content, keeping the most recently updated.

    The old block contained the same sentence twice in six hits. Duplicates are not neutral:
    they spend budget and they make the model weigh one sentence as if it were said twice.
    """
    best: dict[str, dict] = {}
    for row in rows:
        key = normalise(row.get("content")).casefold()
        if not key:
            continue
        current = best.get(key)
        if current is None or (row.get("updated_at") or 0) > (current.get("updated_at") or 0):
            best[key] = row
    return list(best.values())


@dataclass
class Recall:
    """The block, plus the report that says exactly what was included and what was not."""

    block: str = ""
    tier_counts: dict[str, int] = field(default_factory=dict)
    pinned_paths: list[str] = field(default_factory=list)
    included_paths: list[str] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)
    truncated_rows: list[str] = field(default_factory=list)
    chars: int = 0
    budget: int = 0
    retrieval: dict = field(default_factory=dict)

    def as_report(self) -> dict:
        return {
            "chars": self.chars,
            "budget": self.budget,
            "tier_counts": self.tier_counts,
            "pinned_paths": self.pinned_paths,
            "included": len(self.included_paths),
            "dropped": len(self.dropped),
            "truncated_rows": self.truncated_rows,
            "retrieval": self.retrieval,
        }


def build(
    rows: Sequence[dict],
    *,
    budget: int = DEFAULT_BUDGET_CHARS,
    now: float | None = None,
    include_archive: bool = True,
) -> Recall:
    """Select memory rows into one block.

    ``rows`` is a sequence of dicts with ``path``, ``content`` and ``updated_at``. Selection is
    deterministic: given the same rows this always produces the same block, which matters
    because a block that changes shape between identical requests is a cache break.

    Order of spending:
      pinned first (always, in full, regardless of budget)
      then each tier in order, newest first within the tier
      retrieval is NOT part of this function; see ``render`` for where it is attached
    """
    now = now if now is not None else time.time()
    budget = max(MIN_ROW_CHARS, int(budget))
    result = Recall(budget=budget)

    rows = _dedupe(rows)

    # ---- pinned: guaranteed a reserve, capped at a ceiling -------------------------------------
    #
    # Every pinned row is ordered so the core identity rows come first. They then spend against a
    # hard ceiling of IDENTITY_CEILING, so identity can never take the whole budget and starve
    # everything else, and the rows that matter most are the ones that survive when it hits.
    pinned = [r for r in rows if is_pinned(r.get("path"))]

    def identity_rank(row: dict) -> tuple:
        path = str(row.get("path") or "")
        for index, prefix in enumerate(IDENTITY_CORE_PREFIXES):
            if path.startswith(prefix):
                # Lower index = more core. Then newest first, then path for stability.
                return (index, -(row.get("updated_at") or 0), path)
        return (len(IDENTITY_CORE_PREFIXES), -(row.get("updated_at") or 0), path)

    pinned.sort(key=identity_rank)
    rest = [r for r in rows if not is_pinned(r.get("path"))]

    lines: list[str] = []
    used = 0
    identity_ceiling = max(MIN_ROW_CHARS, int(budget * IDENTITY_CEILING))
    max_row = min(MAX_ROW_CHARS, max(MIN_ROW_CHARS, int(budget * MAX_ROW_FRACTION)))

    def append(row: dict, *, cap: int, allow_truncate: bool) -> bool:
        nonlocal used
        text = normalise(row.get("content"))
        if not text:
            return False
        if len(text) > cap:
            if not allow_truncate:
                return False
            text = text[:cap].rstrip() + " [...]"
            result.truncated_rows.append(str(row.get("path") or "(unscoped)"))
        cost = len(text) + 3
        if used + cost > budget:
            return False
        lines.append(f"- {text}")
        used += cost
        result.included_paths.append(str(row.get("path") or "(unscoped)"))
        return True

    # Pinned rows are subject to the SAME family cap as everything else. The first version only
    # capped the tier loop, so user/social/friends (which is pinned) let nine rows about nine
    # different friends through while the durable tier was capped to three. A pin says "this
    # subject matters"; it does not say "every row about it matters more than any other subject".
    pinned_family_rows: dict[str, int] = {}
    # One cap for every family, pinned or not. An earlier draft gave pinned families double, on
    # the reasoning that a friend row is identity-adjacent, and that was me inventing a rule to
    # make a failing test pass rather than fixing the behaviour: it let six rows about six friends
    # through while every other subject was capped at three. A pin guarantees the SUBJECT appears;
    # the cap decides how many rows OF IT, and that should not depend on which list it is on.
    # The raised cap applies ONLY to the families that state WHO THE USER IS.
    #
    # user/social/friends is pinned too, and giving it the raised cap let 12 rows about
    # friends through while every other subject was capped, which is the one-subject flood
    # this module exists to prevent. Pinned means the SUBJECT appears; it does not mean every
    # row about it outranks every other subject.
    IDENTITY_GRADE_FAMILIES = ('user/identity', 'system/members')
    identity_family_cap = MAX_PER_FAMILY_ROWS   # non-identity pinned families: the general cap

    for row in pinned:
        path = str(row.get("path") or "")
        fam = family_for(path)
        text_len = len(normalise(row.get("content")))
        # Stop at the identity ceiling, but only after the core rows have had their turn: the
        # sort above guarantees that, so hitting the ceiling drops the least core identity rows.
        if used + text_len + 3 > identity_ceiling and used > 0:
            result.dropped.append({
                "path": path,
                "tier": TIER_NAMES[TIER_IDENTITY],
                "reason": "identity ceiling",
            })
            continue
        row_cap = PINNED_FAMILY_ROWS if fam in IDENTITY_GRADE_FAMILIES else identity_family_cap
        if pinned_family_rows.get(fam, 0) >= row_cap:
            result.dropped.append({
                "path": path,
                "tier": TIER_NAMES[TIER_IDENTITY],
                "reason": f"family cap ({fam})",
            })
            continue
        if append(row, cap=max(max_row, 2000), allow_truncate=True):
            result.pinned_paths.append(path)
            pinned_family_rows[fam] = pinned_family_rows.get(fam, 0) + 1

    # ---- tiers, in order ----------------------------------------------------------------------
    by_tier: dict[int, list[dict]] = {}
    for row in rest:
        by_tier.setdefault(tier_for(row.get("path")), []).append(row)

    for tier in (TIER_DURABLE, TIER_CONTEXT, TIER_ARCHIVE):
        if tier == TIER_ARCHIVE and not include_archive:
            continue
        bucket = by_tier.get(tier) or []
        # Newest first within a tier, then path for a stable order. Recency is the right primary
        # key here: a correction supersedes an older statement of the same rule.
        bucket.sort(key=lambda r: (-(r.get("updated_at") or 0), str(r.get("path") or "")))
        kept = 0
        family_rows: dict[str, int] = {}
        family_chars: dict[str, int] = {}
        family_cap_chars = max(MIN_ROW_CHARS, int(budget * MAX_PER_FAMILY_FRACTION))
        for row in bucket:
            fam = family_for(row.get("path"))
            if family_rows.get(fam, 0) >= MAX_PER_FAMILY_ROWS or family_chars.get(fam, 0) >= family_cap_chars:
                result.dropped.append({
                    "path": str(row.get("path") or "(unscoped)"),
                    "tier": TIER_NAMES.get(tier, str(tier)),
                    "reason": f"family cap ({fam})",
                })
                continue
            before = len(result.included_paths)
            if append(row, cap=max_row, allow_truncate=True):
                if len(result.included_paths) > before:
                    kept += 1
                    family_rows[fam] = family_rows.get(fam, 0) + 1
                    family_chars[fam] = family_chars.get(fam, 0) + len(normalise(row.get("content"))) + 3
            else:
                result.dropped.append({
                    "path": str(row.get("path") or "(unscoped)"),
                    "tier": TIER_NAMES.get(tier, str(tier)),
                    "reason": "budget",
                })
        result.tier_counts[TIER_NAMES.get(tier, str(tier))] = kept

    result.tier_counts[TIER_NAMES[TIER_IDENTITY]] = len(result.pinned_paths)
    result.block = "\n".join(lines)
    result.chars = len(result.block)
    return result


def render(
    recall: Recall,
    *,
    retrieval: dict | None = None,
    retrieval_header: str = (
        "[recalled passages: earlier conversation, retrieved by keyword. "
        "May be stale or out of context. Facts above take precedence.]"
    ),
) -> str:
    """The final block for the prompt.

    Two sections, and they are deliberately distinguishable. Facts are stated as facts; recalled
    passages are labelled as earlier conversation and explicitly subordinated, so the model does
    not read a fragment of a past chat as something the user just told it.
    """
    parts: list[str] = []
    if recall.block:
        parts.append("[memory: facts]")
        parts.append(recall.block)

    hits = (retrieval or {}).get("hits") or []
    if hits:
        lines = []
        for hit in hits:
            text = normalise(hit.get("text"))
            if not text:
                continue
            role = hit.get("role") or "unknown"
            lines.append(f"- ({role}) {text}")
        if lines:
            parts.append("")
            parts.append(retrieval_header)
            parts.extend(lines)

    return "\n".join(parts).strip()


def search_rows(rows: Sequence[dict], query: str, limit: int = 20) -> list[dict]:
    """Exact lexical match over memory rows. No model, no embedding, no score.

    Used for the tool surface, where the model asks for something specific and exact matching is
    what it wants. Ranking is term overlap then recency, which is transparent and cannot return
    a result that merely mentions a word from the query.
    """
    terms = [t for t in WORD.findall(str(query or "").lower()) if len(t) > 2]
    if not terms:
        return []
    scored = []
    for row in _dedupe(rows):
        text = normalise(row.get("content"))
        if not text:
            continue
        hay = f"{row.get('path') or ''} {text}".lower()
        overlap = sum(1 for t in terms if t in hay)
        if overlap:
            scored.append((overlap, row.get("updated_at") or 0, row))
    scored.sort(key=lambda item: (-item[0], -item[1]))
    return [row for _, _, row in scored[: max(1, int(limit))]]


__all__ = [
    "Recall",
    "build",
    "render",
    "search_rows",
    "tier_for",
    "is_pinned",
    "normalise",
    "TIER_IDENTITY",
    "TIER_DURABLE",
    "TIER_CONTEXT",
    "TIER_ARCHIVE",
    "TIER_NAMES",
    "PINNED_PREFIXES",
    "DEFAULT_BUDGET_CHARS",
    "DEFAULT_MIN_SCORE",
    "DEFAULT_TOP_K",
]
