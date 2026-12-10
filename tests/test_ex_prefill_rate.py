#!/usr/bin/env python3
"""Prefill rate honesty, against the real log shapes.

Why this test exists: the prefill counter on a "[strata] reading the prompt" line is cumulative
for the whole event, conversation-cache hits included, and cache hits are counted instantly at
t=0. Dividing one line's own figures therefore charged cached tokens to the reading clock. On the
real log of 2026-12-10 that printed 2,400-3,100 tok/s on reads the hardware does at ~1,000, and
63% of all prefill lines in 13 MB of log slipped under the old 4000 ceiling and printed.

The fix computes the rate as a windowed delta between two lines of the SAME prefill event
(same "of N" prompt size, no done line in between), and only reports "cached" when the figures
prove cache reuse rather than speed.

Runs on the host with stdlib only. No open_webui imports; the module is pure.

Checks:
  1. partially cached event: the second line reports the delta rate (~1,044), not the average
  2. the first line of an event reports no rate until a delta exists (the 2,730 tok/s lie)
  3. fresh event: consecutive lines give the true read rate (~1,024)
  4. fully cached prefill (whole prompt counted in ~1 s) still reads "cached"
  5. a done line separates events: no delta is computed across turns
  6. two events with the SAME prompt size separated by done do not link
  7. a cache chunk landing inside one line interval (delta over the ceiling) reads "cached"
  8. same-second lines produce no measurement rather than a divide by zero
"""
import importlib.util, sys, tempfile
from pathlib import Path

BACKEND = "/home/amd/Documents/AI_Output/Forks/vibe-ed/backend"
MODULE = f"{BACKEND}/open_webui/utils/ex_engine_log.py"


def load():
    spec = importlib.util.spec_from_file_location("ex_engine_log", MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules["ex_engine_log"] = module
    spec.loader.exec_module(module)
    return module


def read(lines):
    """Write log lines to a temp file and return the parsed status records."""
    mod = load()
    with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as fh:
        fh.write("\n".join(lines) + "\n")
        path = fh.name
    status = mod.read_status(path, max_age=10**9)
    return mod, status


def prefill_rows(status):
    """All prefill records in file order, from the running line and last_prefill together."""
    out = []
    for key in ("status", "last_done", "last_prefill"):
        rec = status.get(key)
        if rec and rec not in out:
            out.append(rec)
    # read_status only exposes running/last_done/last_prefill; for multi-event fixtures we parse
    # the window directly instead (see below), so this helper is only for single-event cases.
    return out


def records_of(mod, lines):
    parsed = [mod.parse_line(line) for line in lines]
    parsed = [r for r in parsed if r]
    mod._attach_prefill_rates(parsed)
    return parsed


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    return bool(cond)


def main():
    mod = load()
    ok = True

    # 1+2. Partially cached event, verbatim from the real log (lines 4343-4344).
    lines = [
        "[strata] reading the prompt: 24,576 of 26,669 tokens, 9 s so far",
        "[strata] reading the prompt: 26,664 of 26,669 tokens, 11 s so far",
    ]
    recs = records_of(mod, lines)
    first, second = recs
    ok &= check("1. partial-cache second line reports delta rate", second["prefill_speed"] == 1044.0,
                f"got {second['prefill_speed']}")
    ok &= check("2. event's first line carries no rate", first["prefill_speed"] is None and not first["prefill_cached"],
                f"got {first['prefill_speed']} cached={first['prefill_cached']}")

    # 3. Fresh event, verbatim shape from the real log (lines 4333-4334).
    lines = [
        "[strata] reading the prompt: 8,192 of 25,910 tokens, 9 s so far",
        "[strata] reading the prompt: 16,384 of 25,910 tokens, 17 s so far",
    ]
    recs = records_of(mod, lines)
    ok &= check("3. fresh event reports true read rate", recs[1]["prefill_speed"] == 1024.0,
                f"got {recs[1]['prefill_speed']}")

    # 4. Fully cached prefill: the whole prompt counted in about a second.
    lines = ["[strata] reading the prompt: 43,320 of 43,324 tokens, 1 s so far"]
    recs = records_of(mod, lines)
    ok &= check("4. fully cached prefill reads cached", recs[0]["prefill_cached"] and recs[0]["prefill_speed"] is None,
                f"got speed={recs[0]['prefill_speed']} cached={recs[0]['prefill_cached']}")

    # 5+6. Event separation by done, including the same-prompt-size trap.
    lines = [
        "[strata] reading the prompt: 8,192 of 26,669 tokens, 9 s so far",
        "[strata] done: 100 tokens in 5 s (20.0 tok/s) (stop, cancel=False)",
        "[strata] reading the prompt: 8,192 of 26,669 tokens, 2 s so far",
    ]
    recs = records_of(mod, lines)
    last = recs[-1]
    ok &= check("5/6. done separates events, same size does not link", last["prefill_speed"] is None,
                f"got {last['prefill_speed']}")

    # 7. A cache chunk finishing inside one interval: 16,384 tokens in 1 s is reuse, not speed.
    lines = [
        "[strata] reading the prompt: 8,192 of 43,000 tokens, 9 s so far",
        "[strata] reading the prompt: 24,576 of 43,000 tokens, 10 s so far",
    ]
    recs = records_of(mod, lines)
    ok &= check("7. cache chunk inside one interval reads cached", recs[1]["prefill_cached"] and recs[1]["prefill_speed"] is None,
                f"got speed={recs[1]['prefill_speed']} cached={recs[1]['prefill_cached']}")

    # 8. Same-second lines: no measurement, no crash.
    lines = [
        "[strata] reading the prompt: 8,192 of 26,669 tokens, 9 s so far",
        "[strata] reading the prompt: 9,000 of 26,669 tokens, 9 s so far",
    ]
    recs = records_of(mod, lines)
    ok &= check("8. same-second lines produce no delta", recs[1]["prefill_speed"] is None,
                f"got {recs[1]['prefill_speed']}")

    print("ALL PASS" if ok else "FAILURES PRESENT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())