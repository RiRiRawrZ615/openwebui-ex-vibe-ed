#!/usr/bin/env python3
"""Static audit: find every place the fork can put words into a chat prompt.

Two failure modes, and they are not the same failure:

  IMPERSONATION  a synthetic role:user message is added to the main chat payload. The
                 model is told the user said something they did not say. If it lands at
                 the tail, it also rewrites the most recently cached prefix.

  PREFIX BREAK   a system message is inserted ahead of the transcript, or carried content
                 changes between two otherwise identical requests. The engine's KV reuse
                 only survives while the outgoing token stream is byte-identical up to the
                 new turn, so anything at the head costs a full re-prefill every turn.

Both are scored here. A call site is only a HIT when it can reach the main chat payload.
Auxiliary prompts (titles, tags, summaries, subagents, automations, timers) build their
own message lists and never touch the chat's, so they are reported separately as SAFE
and named as such, because conflating the two is how a real finding gets buried.

Usage:
    injection_audit.py [tree] [--json]
"""
import json
import re
import sys
from pathlib import Path

# A role assignment that can reach the chat payload.
ROLE_ASSIGN = re.compile(r"\{['\"]role['\"]\s*:\s*['\"](user|system|assistant|tool)['\"]")
MUTATION = re.compile(r"(form_data\[['\"]messages['\"]\]|messages)\s*(\.append|\.insert|\.extend|=)|add_or_update_(system|user)_message|prepend_to_|set_last_user_message")

# Signals that a call site builds its own private prompt instead of touching the chat's.
PRIVATE_CONTEXT = (
    "summary", "title", "tag", "follow_up", "query_generation", "automation", "timer",
    "subagent", "review_prompt", "task_model", "code_interpreter", "image_prompt",
    "autocomplete", "verify", "triage", "classify", "rating",
)

# Signals that carried content is per-request variable: any of these in the built string
# means two identical turns produce different bytes, which breaks prefix reuse.
VOLATILE = re.compile(
    r"(time\.time\(\)|datetime\.now|strftime|isoformat|uuid\.|uuid4|random\.|monotonic"
    r"|perf_counter|\.timestamp\(\)|Date\.now|new Date\(\)|Math\.random|Date\.now)"
)

HEAD_INSERT = re.compile(r"messages\.insert\(0|insert\(0,\s*\{|prepend_to_first_user_message_content|messages\[:0\]")



# ---------------------------------------------------------------------------------------------
# Head accumulation
#
# add_or_update_system_message() defaults to append=False, and append=False does not overwrite:
# it PREPENDS the new text into message 0's existing content. The helper is therefore only safe
# for a value that is identical on every call, because a chat-facing caller that reaches it twice
# in one request pastes the same block in twice, and a caller whose value differs per call grows
# message 0 without bound. Both are head mutations, and the head is the part of the prompt a KV
# cache matches first, so the cost is a full re-prefill rather than a partial one.
#
# The safe form is replace_system_message_content(), which assigns and is therefore idempotent.
# This pass lists the call sites that prepend so they can be checked against that rule by hand.
# ---------------------------------------------------------------------------------------------

HELPER = "add_or_update_system_message("


def find_calls(text, needle):
    """Every call of `needle` as (line, argument source), brace-balanced."""
    out = []
    cursor = 0
    while True:
        at = text.find(needle, cursor)
        if at == -1:
            return out
        open_paren = at + len(needle)
        depth = 1
        i = open_paren
        while i < len(text) and depth:
            if text[i] == "(":
                depth += 1
            elif text[i] == ")":
                depth -= 1
            i += 1
        out.append((text[:at].count("\n") + 1, text[open_paren:i - 1]))
        cursor = at + len(needle)


def owning_function(lines, line_number):
    for cursor in range(line_number - 1, -1, -1):
        found = re.match(r"^(?:async\s+)?def\s+(\w+)", lines[cursor])
        if found:
            return found.group(1)
    return "<module>"


def audit_head_mutations(path, root):
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    rows = []
    # The helper's own definition is not a call site.
    for line, call in find_calls(text, HELPER):
        if re.search(r"def\s+add_or_update_system_message", lines[line - 1]):
            continue
        appends = "append=True" in call
        owner = owning_function(lines, line)
        private = any(token in owner.lower() for token in PRIVATE_CONTEXT)
        rows.append({
            "file": str(path.relative_to(root)),
            "line": line,
            "function": owner,
            "mode": "append to head" if appends else "PREPEND to head (default)",
            "severity": "safe" if private else ("medium" if appends else "high"),
            "text": " ".join(call.split())[:110],
        })
    return rows


def classify_line(lines, index):
    """Which function owns this line, and is that function private or chat-facing."""
    for cursor in range(index, -1, -1):
        for pattern in (r"^(?:async\s+)?def\s+(\w+)", r"^\s*(?:export\s+)?function\s+(\w+)", r"^\s*(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\("):
            found = re.match(pattern, lines[cursor])
            if found:
                return found.group(1)
    return "<module>"


def audit_file(path, root):
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    findings = []

    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith("//"):
            continue
        # Imports and definitions name these helpers without calling them, and a def line that
        # mentions add_or_update_user_message is the definition of the helper itself, not a site
        # that injects anything. Counting either is how this audit would drown in its own noise.
        if stripped.startswith(("import ", "from ")) or stripped.endswith(","):
            continue
        if re.match(r"^(?:async\s+)?def\s+\w+", stripped):
            continue
        if not MUTATION.search(line):
            continue
        role = ROLE_ASSIGN.search(line)
        if not role and "add_or_update_user_message" not in line and "insert(0" not in line:
            continue

        owner = classify_line(lines, index)
        window = "\n".join(lines[index:index + 12])
        primary_role = role.group(1) if role else ("user" if "user_message" in line else "system")

        private = any(token in owner.lower() for token in PRIVATE_CONTEXT)
        volatile = bool(VOLATILE.search(window))
        head = bool(HEAD_INSERT.search(line))

        # Severity: impersonation in a chat-facing function is the worst case, because it both
        # lies about the user and rewrites the tail.
        if primary_role == "user" and not private:
            severity = "high"
            kind = "synthetic user turn in a chat-facing function"
        elif head and not private:
            severity = "high"
            kind = "inserted ahead of the transcript"
        elif primary_role == "system" and not private:
            severity = "medium"
            kind = "system message added to the chat payload"
        else:
            severity = "safe"
            kind = "private/auxiliary prompt"

        if severity != "safe" and volatile:
            severity = "high"
            kind += " + per-request variable content"

        findings.append({
            "file": str(path.relative_to(root)),
            "line": index + 1,
            "function": owner,
            "role": primary_role,
            "severity": severity,
            "kind": kind,
            "volatile": volatile,
            "text": stripped[:150],
        })
    return findings


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    as_json = "--json" in sys.argv
    target = root / "backend" / "open_webui"
    if not target.is_dir():
        print(f"no backend/open_webui under {root}", file=sys.stderr)
        return 2

    findings = []
    heads = []
    for path in sorted(target.rglob("*.py")):
        if any(part in {".venv", "__pycache__", "node_modules"} for part in path.parts):
            continue
        if ".bak" in path.name or path.name.endswith(".py.bak"):
            continue
        findings.extend(audit_file(path, root))
        heads.extend(audit_head_mutations(path, root))

    order = {"high": 0, "medium": 1, "safe": 2}
    findings.sort(key=lambda f: (order[f["severity"]], f["file"], f["line"]))

    if as_json:
        print(json.dumps({"injections": findings, "head_mutations": heads}, indent=1))
        return 0

    counts = {k: sum(1 for f in findings if f["severity"] == k) for k in order}
    print(f"scanned {target}")
    print(f"  HIGH   {counts['high']}")
    print(f"  MEDIUM {counts['medium']}")
    print(f"  SAFE   {counts['safe']}  (auxiliary prompts, cannot reach the chat payload)")
    print()
    for level in ("high", "medium"):
        rows = [f for f in findings if f["severity"] == level]
        if not rows:
            continue
        print(f"--- {level.upper()} ---")
        for f in rows:
            flag = " [VOLATILE]" if f["volatile"] else ""
            print(f"  {f['file']}:{f['line']}  {f['function']}(){flag}")
            print(f"      role={f['role']}  {f['kind']}")
            print(f"      {f['text']}")
        print()
    print()
    print("=== HEAD MUTATIONS (add_or_update_system_message) ===")
    print("append=False PREPENDS, so it is only idempotent when the value never changes.")
    for h in sorted(heads, key=lambda r: ({"high": 0, "medium": 1, "safe": 2}[r["severity"]], r["file"], r["line"])):
        mark = {"high": "PREPEND", "medium": "append ", "safe": "private"}[h["severity"]]
        print(f"  [{mark}] {h['file']}:{h['line']}  {h['function']}()")
        print(f"           {h['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
