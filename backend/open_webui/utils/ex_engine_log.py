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

# Above this, a "prefill rate" is cache reuse rather than a read speed. Measured fresh reads on
# this box run 900-1,200 tok/s between consecutive log lines; a cached prefill reports 16,000+ in
# one line interval because the tokens were already in the KV cache. Applied to the WINDOWED delta
# rate in _attach_prefill_rates, and to the single-line average only for the fully-cached case.
# See parse_line.
PREFILL_RATE_CEILING = 4000.0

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

    # PREFILL RATE, AND WHY ONE LINE CAN NEVER CARRY IT.
    #
    # A prefill line counts tokens read of a known prompt size and seconds so far. Dividing the
    # two on a single line is what put "absurd 4000+ toks" on the chip, and it is not a rate at
    # all:
    #
    #     reading the prompt: 38,618 of 38,619 tokens, 1 s so far   -> 38,618 tok/s
    #     reading the prompt: 40,214 of 40,218 tokens, 2 s so far   -> 20,107 tok/s
    #
    # The engine reuses its prompt cache, so a turn whose prefix is already cached genuinely does
    # "read" 38,618 tokens in one second. That is a cache hit, and calling it a rate makes the chip
    # claim a speed the hardware does not have.
    #
    # LOWERING THE CEILING DOES NOT FIX IT EITHER. The counter on the line is cumulative for the
    # WHOLE event, cache-hit tokens included, and it was measured on the real log (2026-12-10):
    #
    #     reading the prompt: 24,576 of 26,669 tokens, 9 s so far   -> 2,730 tok/s
    #     reading the prompt: 26,664 of 26,669 tokens, 11 s so far  -> 2,424 tok/s
    #
    # A fresh event on this box reads 8,192 tokens per 7-9 s (~1,000 tok/s), so 24,576 tokens in
    # 9 s is impossible: ~24k of those tokens were conversation-cache hits counted instantly at
    # t=0, and the division charges them to the 9 seconds. The true rate is only visible BETWEEN
    # two lines: (26,664 - 24,576) tokens over (11 - 9) s = 1,044 tok/s. That is what
    # _attach_prefill_rates computes in read_status, once it can see neighbouring lines. The
    # single-line values below stay as a parse-level record of what the line itself says; the
    # ceiling marks the fully-cached case (the whole prompt counted in about a second), and
    # anything else is left for the windowed pass to decide honestly.
    prefill_speed = None
    prefill_cached = False
    if prompt_tokens and elapsed:
        try:
            rate = float(prompt_tokens) / float(elapsed)
            if rate > PREFILL_RATE_CEILING:
                # Not a measurement of the engine's read speed, a measurement of cache reuse.
                prefill_cached = True
            else:
                prefill_speed = round(rate, 1)
        except (TypeError, ValueError, ZeroDivisionError):
            prefill_speed = None

    return {
        "phase": phase,
        "tool": tool,
        "tokens": tokens,
        "prompt_tokens": prompt_tokens,
        # The "of N tokens" half of a prefill line: the whole prompt being read. Two lines of one
        # prefill event share it; a different event has a different prompt and a different N.
        "prompt_total": budget if phase == "reading the prompt" else None,
        "budget": budget,
        "speed": speed,
        "no_speed": no_speed,
        "elapsed": elapsed,
        "prefill_speed": prefill_speed,
        "prefill_cached": prefill_cached,
        "line": line,
    }


def tail(path: Path, max_lines: int = DEFAULT_LINES) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    limit = max(1, int(max_lines or DEFAULT_LINES))
    return lines[-limit:]


def _line_index(records: list[dict], target: dict) -> int:
    """Position of a record in the file order. Used to decide which of two is newer."""
    for index, record in enumerate(records):
        if record is target:
            return index
    return -1


def _prefill_event_prev(records: list[dict], index: int) -> dict | None:
    """The prefill line that belongs to the SAME event as records[index], or None.

    One line of a prefill event can never carry its own rate (see parse_line), so the rate has to
    come from two lines of one event. "One event" is decided here, structurally: same "of N"
    prompt size, and no `done` line in between. A `done` always closes a turn, and a different
    prompt size always means a different request, so either one ends the search. Other phase
    lines are skipped: an event's lines are printed at batch boundaries and nothing else runs
    between them.
    """
    record = records[index]
    total = record.get("prompt_total")
    if record.get("phase") != "reading the prompt" or total is None:
        return None
    for j in range(index - 1, -1, -1):
        other = records[j]
        if other.get("phase") == "done":
            return None
        if other.get("phase") != "reading the prompt":
            continue
        if other.get("prompt_total") != total:
            # A previous event's line. Linking across events would divide one request's tokens
            # by another request's clock.
            return None
        if other.get("elapsed") is not None and record.get("elapsed") is not None:
            if float(other["elapsed"]) < float(record["elapsed"]):
                return other
    return None


def _attach_prefill_rates(records: list[dict]) -> None:
    """Replace the single-line prefill figures with the windowed delta rate, in place.

    The rate of a prefill event is (tokens now - tokens at the previous line of the same event)
    over (seconds now - seconds at that line). Measured on the real log, that is ~1,000 tok/s on
    a fresh read and the honest figure on a partially cached one, where the single-line division
    printed 2,400-3,100 tok/s by charging conversation-cache hits to the reading clock.

    The first line of an event has no previous line, so it gets no rate, with one exception the
    row already relied on: if the whole prompt was counted in about a second (single-line rate
    above PREFILL_RATE_CEILING) that is a fully cached prefill and the chip says "cached".
    Anything else on a first line stays silent until the second line arrives, a second to a few
    seconds later. Silence for a few seconds beats a number the hardware did not do.
    """
    for index, record in enumerate(records):
        if record.get("phase") != "reading the prompt":
            continue
        prev = _prefill_event_prev(records, index)
        if prev is None:
            if not record.get("prefill_cached"):
                # First line of an event, not provably cached: no rate until a delta exists.
                record["prefill_speed"] = None
            continue
        try:
            dt = float(record["elapsed"]) - float(prev["elapsed"])
            dtok = int(record["prompt_tokens"]) - int(prev["prompt_tokens"])
        except (TypeError, ValueError):
            continue
        if dt <= 0 or dtok < 0:
            # Same-second lines, or a counter that went backwards. No measurement to make.
            continue
        rate = dtok / dt
        if rate > PREFILL_RATE_CEILING:
            # A cache chunk finished inside this interval (cache hits are counted instantly,
            # so a 16k-token hit lands as one line-to-line jump). That is reuse, not speed.
            record["prefill_cached"] = True
            record["prefill_speed"] = None
        else:
            record["prefill_cached"] = False
            record["prefill_speed"] = round(rate, 1)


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
    # The prefill rate needs neighbouring lines to be a measurement instead of an average that
    # charges cache hits to the reading clock. Done once here, over the whole window.
    _attach_prefill_rates(records)

    # THE NEWEST LINE WINS, AND A FINISHED TURN IS NOT RUNNING.
    #
    # The old loop took the newest non-done line as `running` and the newest done line as
    # `last_done`, independently. Those can be from different turns, and the result was reported
    # as the current phase:
    #
    #     ... answering: 46 of max 131072 tokens, 64.2 tok/s, 12 s
    #     ... done: 78 tokens in 13 s (64.0 tok/s)
    #
    # That file ends on `done`, and the chip still showed "answering 64.2 tok/s" for as long as the
    # poll cache lived, because `answering` was the newest non-done line in the window. Reported as
    # "showed answering 64.2 tok/s for like 10 seconds after the model was done".
    #
    # The fix is to walk newest-first ONCE and let the first record decide. If the newest line is
    # `done`, the engine is between turns and there is no running phase; the previous turn's figures
    # are last_done, which is what the stale path already renders.
    running = None
    last_done = None
    for record in reversed(records):
        if last_done is None:
            # The first `done` we meet going backwards is the most recent completed turn.
            if record["phase"] == "done":
                last_done = record
                # A done line that is newer than every running line means nothing is running.
                break
        if running is None:
            running = record

    # If a completed turn is newer than the running line, there is no live phase. Comparing age
    # rather than list position, because the two were selected independently above.
    if running is not None and last_done is not None:
        if _line_index(records, last_done) > _line_index(records, running):
            running = None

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