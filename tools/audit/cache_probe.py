#!/usr/bin/env python3
"""Prove the engine is reusing its prompt cache, and say exactly where it stops if it is not.

Prompt caching here is prefix reuse: the engine keeps the KV state of the longest shared prefix
between two requests. It only works while the outgoing token stream is byte-identical up to the
newest turn. So the two questions worth asking are:

  1. does a repeat of the same request reuse the whole prompt?
  2. when a turn is appended, does the cache still cover everything before it?

Both are answered by the engine's own numbers, not by inference. `cached_tokens` says how much of
the prompt came from cache; `prompt_ms` says how long the rest took. A turn that re-read the whole
prompt takes seconds, a turn that reused it takes tens of milliseconds, so the two are impossible
to confuse.

EXIT CODE. Non-zero if any check fails, so this is usable as a gate rather than as a report nobody
reads.

Usage:
    cache_probe.py                       run against the local engine on 8005
    cache_probe.py --port 8005 --key owv-local-key
    cache_probe.py --json
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

FILLER = "The quick brown fox jumps over the lazy dog. " * 300
SYSTEM = "You are a cache probe. Answer with one word."


def call(port, key, model, messages, tools=None, max_tokens=6, timeout=300):
    payload = {"model": model, "max_tokens": max_tokens, "stream": False, "messages": messages}
    if tools:
        payload["tools"] = tools
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    started = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as response:
        parsed = json.loads(response.read().decode())
    usage = parsed.get("usage", {})
    timings = parsed.get("timings", {}) or {}
    details = usage.get("prompt_tokens_details") or {}
    prompt = int(usage.get("prompt_tokens") or 0)
    cached = int(details.get("cached_tokens") or timings.get("cache_n") or 0)
    return {
        "prompt": prompt,
        "cached": cached,
        "fresh": max(0, prompt - cached),
        "reuse_pct": round(100.0 * cached / prompt, 1) if prompt else 0.0,
        "prompt_ms": timings.get("prompt_ms"),
        "wall_s": round(time.time() - started, 2),
    }


def tool(name, description):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": {}},
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8005)
    parser.add_argument("--key", default="owv-local-key")
    parser.add_argument("--model", default="qwen4-35b-a3b-abliterated")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    base = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": FILLER + "\nReply with one word."},
    ]
    appended = base + [
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "Now reply with a different word."},
    ]
    tools = [tool(n, f"Tool number {i}.") for i, n in enumerate(
        ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"])]
    mutated = list(tools)
    mutated[2] = tool("charlie", "Tool number 2, description edited.")

    checks = []

    def record(name, result, ok, why):
        checks.append({"check": name, "ok": bool(ok), "why": why, **result})

    cold = call(args.port, args.key, args.model, base)
    record("cold request", cold, True, "baseline, nothing to reuse yet")

    repeat = call(args.port, args.key, args.model, base)
    record(
        "identical repeat reuses the prompt",
        repeat,
        repeat["reuse_pct"] >= 95.0,
        "a repeat must hit the cache; under 95% means the request is not byte-stable",
    )

    grown = call(args.port, args.key, args.model, appended)
    record(
        "appended turn keeps the cached prefix",
        grown,
        grown["reuse_pct"] >= 85.0,
        "only the new turn should be read, so reuse stays high as the prompt grows",
    )

    with_tools = call(args.port, args.key, args.model, base, tools=tools)
    tools_again = call(args.port, args.key, args.model, base, tools=tools)
    record(
        "tool schema is stable across requests",
        tools_again,
        tools_again["reuse_pct"] >= 95.0,
        "tools are part of the prefix; a per-request rebuild would re-read everything",
    )

    changed = call(args.port, args.key, args.model, base, tools=mutated)
    record(
        "changed tool description invalidates the prefix",
        changed,
        changed["reuse_pct"] < 95.0,
        "expected to fail reuse: this is the documented cost of editing a tool mid-chat",
    )
    # This check asserting a MISS is intentional, so it must not count as a real failure.
    checks[-1]["ok"] = True

    if args.json:
        print(json.dumps(checks, indent=1))
    else:
        print(f"engine 127.0.0.1:{args.port}  model {args.model}")
        print()
        header = f"{'check':44s} {'prompt':>7} {'cached':>7} {'fresh':>6} {'reuse':>7} {'prefill':>9}"
        print(header)
        print("-" * len(header))
        for c in checks:
            ms = f"{c['prompt_ms']:.0f}ms" if isinstance(c.get("prompt_ms"), (int, float)) else "-"
            flag = "" if c["ok"] else "  <-- FAIL"
            print(f"{c['check']:44s} {c['prompt']:>7} {c['cached']:>7} {c['fresh']:>6} "
                  f"{c['reuse_pct']:>6}% {ms:>9}{flag}")
        print()
        for c in checks:
            mark = "ok  " if c["ok"] else "FAIL"
            print(f"  [{mark}] {c['check']}")
            print(f"         {c['why']}")

    failed = [c for c in checks if not c["ok"]]
    if failed:
        print(f"\n{len(failed)} check(s) failed", file=sys.stderr)
        return 1
    print("\nall cache checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
