"""Engine status read from the log the launcher already writes.

The engine prints one line per second while a turn is running, and that line already carries what
the stats row needs:

    [strata] thinking: 1220 of budget 126258 (max 126258) tokens, 47.2 tok/s, 263 s
    [strata] writing a tool call: run_command: 932 of max 116842 tokens, 48.4 tok/s, 22 s
    [strata] reading the prompt: 145,289 of 145,294 tokens, 2 s so far
    [strata] done: 979 tokens in 23 s (48.8 tok/s) (stop, cancel=False)

Why the log instead of the frontend estimate: the live row's rate is a windowed arrival measurement
over the last ten seconds and says nothing until the first chunk lands. The engine line is the
engine's own number, it updates continuously, and it is the only place that knows how full the
window is during a turn. The ETA is arithmetic on that line, so it costs no model call.

Labels matter. A figure taken from the log is reported as the engine's, never as the measured one.
They are not the same measurement, and on a turn with tool calls they can differ by a lot.

Pure module. stdlib only, no open_webui imports, no network, no database, and it never opens the
engine: it reads a file the launcher writes.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

# Tail window rather than the whole file. The log grows across a session and a per-turn read of the
# full file would be the context bomb this module exists to avoid.
DEFAULT_LINES = 400

# Numbers in the log are sometimes grouped with commas ("145,289 of 145,294 tokens"), so the number
# pattern accepts both shapes.
NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"

# The word after "of" is not always there. A prefill line reads "of 145,294 tokens", so the label is
# optional and the number is what carries the budget.
BUDGET = re.compile(rf"of\s+(?:budget|max|gen max)?\s*({NUM})")
SPEED = re.compile(rf"({NUM}) tok/s")
NO_SPEED = re.compile(r"\(no speed\)")
# Two shapes carry the elapsed time: "tokens, 47.2 tok/s, 263 s" on a running line and "406 tokens in
# 12 s" on a completed one. A pattern that only accepted the comma form dropped elapsed for every
# finished turn.
ELAPSED = re.compile(rf"(?:[ ,]|in)\s+({NUM})\s+s(?:\b|$)")
DONE_TOKENS = re.compile(rf"^({NUM}) tokens in")

PHASES = ("thinking", "answering", "writing a tool call", "reading the prompt", "done")

# The engine's per-request summary line. Not prefixed with [strata], and since the wiring stopped
# piping the tmux pane into a file it is the only line the log actually carries. It also knows more
# than a pane line does: the whole prompt size, how much of it the prompt cache reused, and the
# prefill and decode rates kept apart. Eight groups, in order.
SERVE_PROMPT = re.compile(
    rf"prompt\s+({NUM})\s+tokens\s*=\s*({NUM})\s+reused\s*\+\s*({NUM})\s+read\s+in\s+({NUM})\s*ms"
    rf"\s*\(\s*({NUM})\s*tok/s\s*\)\s*,\s*({NUM})\s+generated\s+in\s+({NUM})\s*ms"
    rf"\s*\(\s*({NUM})\s*tok/s\s*\)"
)


def normalise_number(text: str) -> int | float | None:
    text = str(text or "").replace(",", "")
    if not text:
        return None
    try:
        return float(text) if "." in text else int(text)
    except ValueError:
        return None


def parse_line(line: str) -> dict | None:
    """One log line to a status record. Anything the shape does not carry is left as None rather
    than inferred: a cancelled turn prints (no speed), and an ETA from a missing speed would be a
    fabricated number."""
    line = str(line or "").strip()

    # Summary line first. Without this branch read_status found nothing in 400 lines and the row
    # went dark while the log was still being written, because every line in it failed the
    # "[strata] " test below.
    serve = SERVE_PROMPT.search(line)
    if serve:
        (prompt_total, reused, read, prefill_ms, prefill_tps,
         generated, gen_ms, decode_tps) = (normalise_number(g) for g in serve.groups())
        return {
            "phase": "answering",
            "tool": "",
            "tokens": generated,
            # The full prompt is the window figure. reused and read answer a different question,
            # how much of it the prompt cache still had to compute, so they get their own fields.
            "prompt_tokens": prompt_total,
            "budget": None,
            # Decode rate, not the prefill rate that SPEED.search would have found first.
            "speed": decode_tps,
            "no_speed": decode_tps is None,
            "elapsed": round(gen_ms / 1000.0, 1) if gen_ms else None,
            "prompt_reused": reused,
            "prompt_read": read,
            "prefill_ms": prefill_ms,
            "prefill_speed": prefill_tps,
            "line": line,
        }

    if not line.startswith("[strata] "):
        return None

    rest = line[len("[strata] "):]
    phase, _, body = rest.partition(":")
    phase = phase.strip().lower()
    if phase not in PHASES:
        return None

    tool = ""
    if phase == "writing a tool call":
        tool, _, body = body.partition(":")
        tool = tool.strip()

    tokens = None
    match = DONE_TOKENS.match(body.strip()) if phase == "done" else re.match(rf"^({NUM})", body.strip())
    if match:
        tokens = normalise_number(match.group(1))

    budget_match = BUDGET.search(body)
    budget = normalise_number(budget_match.group(1)) if budget_match else None

    speed_match = SPEED.search(body)
    speed = normalise_number(speed_match.group(1)) if speed_match else None
    no_speed = bool(NO_SPEED.search(body))

    elapsed_match = ELAPSED.search(body)
    elapsed = normalise_number(elapsed_match.group(1)) if elapsed_match else None

    if tokens is None and budget is None and speed is None:
        return None

    # On a prefill line the number is the size of the request the engine is reading, which is the
    # only figure that says how full the window is. On a thinking or answering line the same number
    # means tokens produced in this turn. Both were landing in the same field, so the row showed a
    # per-turn count as if it were the window fill and the fraction moved in the wrong direction.
    prompt_tokens = tokens if phase == "reading the prompt" else None

    # A prefill line carries no "tok/s" field at all, it counts tokens read and seconds so far, so
    # SPEED never matches it and the chip had no rate to show for the one phase where a rate is the
    # only thing that tells you the read is moving. The average here is two engine figures divided,
    # not a measurement of its own, and callers label it that way.
    prefill_speed = None
    if prompt_tokens and elapsed:
        try:
            prefill_speed = round(prompt_tokens / float(elapsed), 1)
        except (TypeError, ValueError, ZeroDivisionError):
            prefill_speed = None

    return {
        "phase": phase,
        "tool": tool,
        "tokens": tokens,
        "prompt_tokens": prompt_tokens,
        "budget": budget,
        "speed": speed,
        "no_speed": no_speed,
        "elapsed": elapsed,
        "prefill_speed": prefill_speed,
        "line": line,
    }


def tail(path: Path, max_lines: int = DEFAULT_LINES) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    limit = max(1, int(max_lines or DEFAULT_LINES))
    return lines[-limit:]


def read_status(path: Path | str, max_lines: int = DEFAULT_LINES, max_age: int = 30) -> dict:
    """The most recent running line, plus the last completed turn.

    Reported as the engine's own figures. Nothing here is presented as a measured arrival rate, and
    the age of the file is part of the answer because a log that stopped updating is not live
    evidence of what the engine is doing now.
    """
    log_path = Path(path)
    lines = tail(log_path, max_lines)
    records = [parse_line(line) for line in lines]
    records = [record for record in records if record]

    running = None
    last_done = None
    for record in reversed(records):
        if record["phase"] == "done":
            if last_done is None:
                last_done = record
        elif running is None:
            running = record
        if running and last_done:
            break

    # The last request size the engine reported. A turn that is still generating has no request size
    # of its own, so the window fill has to come from the most recent prefill reading plus what this
    # turn has produced. Without this the row falls back to a per-turn count and reads as though the
    # window emptied at the start of every turn.
    last_prefill = None
    for record in reversed(records):
        if record.get("prompt_tokens"):
            last_prefill = record
            break

    age = None
    try:
        age = max(0, int(time.time() - log_path.stat().st_mtime))
    except OSError:
        age = None

    return {
        "source": "engine log",
        "last_prefill": last_prefill,
        "path": str(log_path),
        "live": age is not None and age <= int(max_age or 30),
        "age_seconds": age,
        "status": running,
        "last_done": last_done,
        "lines_read": len(lines),
    }


def eta(status: dict | None, settings: dict) -> dict | None:
    """Seconds left in the phase the engine is in, from the engine's own speed.

    WHAT THIS USED TO DO, AND WHY IT WAS WRONG. The old form was (budget - tokens) / speed on every
    phase. On a thinking or answering line that arithmetic is defensible: budget is the generation
    budget for this phase and tokens is how much of it is spent, so the remainder really is work
    still to come.

    On a prefill line it was nonsense, and prefill is a line this row shows all the time. The number
    on that line is the size of the PROMPT being read, not tokens produced, and the budget on it is
    the same prompt size, so budget - tokens is the last few thousand tokens of the read. Divided by
    a speed the line does not carry it fell through to whatever speed happened to be there, and
    divided by a speed it sometimes did carry it produced the small nonsense figure. Either way the
    chip was arithmetic on two numbers that do not describe remaining work.

    The real broken number, seen on a turn producing 2,841 thinking tokens with a 98,304 budget:
    the row read eta 1419.8 s. No such figure comes out of that turn. 1419.8 s at the 67 tok/s the
    engine was actually running is 95,127 tokens of remaining work, which is the whole remaining
    budget, so the sum was treating the budget as time-to-spend rather than budget-as-cap. A 98,304
    cap is not a target: the engine stops when the turn is finished, not when the cap is reached.
    Presenting "time to exhaust the maximum" as an estimate of when the answer will be done is the
    single most misleading number the row ever printed.

    TWO RULES INSTEAD.
      1. Prefill: eta is the estimate for the phase actually running, which the per-second prefill
         lines do carry, because they report tokens read of a known prompt size and seconds so far.
         The prompt cache also means most turns barely prefilled at all, so this is a phase rate,
         not a turn estimate.
      2. Thinking and answering: no eta. The budget is a cap, not an expected output, so there is
         nothing here to divide. The engine reports the real elapsed seconds on every line and that
         is what the chip shows.
    Nothing is estimated across a turn boundary, because the engine does not know how many tokens
    the turn will use before it has written them.
    """
    if not settings.get("engineStatusEta") or not status:
        return None

    phase = status.get("phase")
    if phase == "done":
        return None

    tokens = status.get("tokens")
    budget = status.get("budget")
    elapsed = status.get("elapsed")

    if phase == "reading the prompt":
        # The speed the engine's own prefill line implies: tokens read over seconds spent reading.
        # It is the one phase where remaining work is genuinely known, because the size of the
        # prompt is printed on the line.
        speed = status.get("prefill_speed")
        if not tokens or not budget or not speed:
            return None
        remaining = float(budget) - float(tokens)
        if remaining <= 0:
            return None
        return {
            "remaining_tokens": int(remaining),
            "seconds": round(remaining / float(speed), 1),
            "based_on": "prefill rate, tokens read over seconds read",
            "phase": "prefill",
        }

    # A generation budget is a ceiling, not a target. Time-to-exhaust-the-cap is not an estimate of
    # when the reply lands, so this returns nothing rather than a confident wrong figure.
    if elapsed:
        return {
            "remaining_tokens": None,
            "seconds": None,
            "elapsed_seconds": elapsed,
            "based_on": f"no eta during {phase}: the budget is a cap, not an expected length",
            "phase": phase if phase in ("thinking", "answering", "writing a tool call") else None,
        }
    return None


def resolve_log_path(settings: dict, data_dir: str = "") -> Path:
    """The launcher writes the engine log; a configured path wins over the default, and the default
    is the file the launcher actually uses rather than a path invented here."""
    configured = str(settings.get("engineLogPath") or "").strip()
    if configured:
        return Path(os.path.expanduser(configured))
    # The instance's own state dir, passed by the launcher. Without this the dev instance reads the
    # log of whichever instance wrote to the shared state dir, and the figures shown in the dev row
    # are that instance's turn, not the one being looked at.
    env_path = str(os.environ.get("OWV_ENGINE_LOG") or "").strip()
    if env_path:
        return Path(os.path.expanduser(env_path))
    if data_dir:
        state = Path(os.environ.get("XDG_STATE_HOME") or (Path(data_dir).parent if data_dir else Path.home()))
        candidate = state / "openwebvibes" / "engine.log"
        if candidate.exists():
            return candidate
    return Path.home() / "Documents" / "engine.log"