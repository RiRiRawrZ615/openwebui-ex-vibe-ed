#!/usr/bin/env python3
"""Audit guards for the EX settings resolver and the context gate.

Why this file exists: three separate defects on 2026-12-03 had one shape between them.
A setting was read with settings.get() somewhere in the request path but was ABSENT from
DEFAULTS, and resolve_ex_settings drops any key it does not recognise. So a stored value was
silently discarded and the call site fell through to its own `or` literal.

  retryGate      stored True, resolved None  -> the tightened gate retry could never fire
  maxIterations  stored 40,   resolved None  -> retry cap ignored
  evictStateless stored False, resolved None -> part of the per-turn eviction gate ignored
  trimEnabled    resolved correctly, but no code path READ it, so turning trimming off
                 still stubbed every tool result once the prompt crossed the budget

stdlib only, no pytest. Exit code is the test result.
"""
import ast
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent.parent / 'backend'
UTILS = BASE / 'open_webui' / 'utils'
sys.path.insert(0, str(BASE))

SETTINGS_NAMES = {'settings', 'ex_settings', 'ex_set', 's'}
FAILS = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (('  ' + detail) if detail else ''))
    if not ok:
        FAILS.append(name)


def load_defaults():
    tree = ast.parse((UTILS / 'ex_settings.py').read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, 'id', '') == 'DEFAULTS' for t in node.targets):
            if isinstance(node.value, ast.Dict):
                return {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
    return set()


def is_settings_obj(node):
    if isinstance(node, ast.Name) and node.id in SETTINGS_NAMES:
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id == 'resolve_ex_settings'
    return False


def keys_read():
    used = {}
    files = list(UTILS.glob('ex_*.py')) + [UTILS / 'middleware.py']
    for f in files:
        if '.bak' in f.name:
            continue
        try:
            tree = ast.parse(f.read_text())
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == 'get' and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                        and is_settings_obj(node.func.value):
                    used.setdefault(arg.value, set()).add(f.name)
    return used


defaults = load_defaults()
used = keys_read()
orchestration = {'ex', 'ui'}

missing = {k: v for k, v in used.items() if k not in defaults and k not in orchestration}
check('every setting read is declared in DEFAULTS',
      not missing,
      '' if not missing else 'missing: ' + ', '.join(sorted(missing)))

# The specific keys that were silently dropped.
for key in ('retryGate', 'maxIterations', 'evictStateless', 'compactionMode',
            'contextSlide', 'slideFraction', 'safetyNet'):
    check('DEFAULTS declares %s' % key, key in defaults)

# ---------------------------------------------------------------- behaviour
from open_webui.utils.ex_settings import resolve_ex_settings
from open_webui.utils.ex_context_window import apply_overflow_policy


class U:
    def __init__(self, ex):
        self.settings = {'ui': {'ex': ex}}


ex = {'retryGate': True, 'maxIterations': 40, 'evictStateless': False}
resolved = resolve_ex_settings(U(ex), None)
for key, want in (('retryGate', True), ('maxIterations', 40), ('evictStateless', False)):
    check('resolver carries stored %s through' % key, resolved.get(key) == want,
          'got %r want %r' % (resolved.get(key), want))


def tool_msgs(n=12):
    out = []
    for i in range(n):
        out.append({'role': 'assistant', 'content': 'c',
                    'tool_calls': [{'id': 'c%d' % i, 'function': {'name': 'x', 'arguments': '{}'}}]})
        out.append({'role': 'tool', 'tool_call_id': 'c%d' % i, 'content': 'R' * 40000})
    return out


def stubbed(msgs):
    return sum(1 for m in msgs if m.get('role') == 'tool' and 'trimmed' in str(m.get('content')))


msgs = tool_msgs()
off, rep_off = apply_overflow_policy(msgs, budget=5000, keep_tool_turns=3,
                                     settings={'trimEnabled': False})
on, rep_on = apply_overflow_policy(msgs, budget=5000, keep_tool_turns=3,
                                   settings={'trimEnabled': True})
check('trimEnabled false leaves every tool result intact', stubbed(off) == 0,
      'stubbed %d of 12' % stubbed(off))
check('trimEnabled false reports trim_disabled', rep_off.get('trim_disabled') is True)
check('trimEnabled true still trims when over budget', stubbed(on) > 0,
      'stubbed %d of 12' % stubbed(on))

# A prompt already inside budget must never be touched either way.
small = [{'role': 'user', 'content': 'hello'}, {'role': 'assistant', 'content': 'hi'}]
out_small, rep_small = apply_overflow_policy(small, budget=100000, keep_tool_turns=3,
                                             settings={'trimEnabled': True})
check('prompt inside budget is left alone', out_small == small and not rep_small.get('trimmed'))

# The budget note must not split a tool pair.
from open_webui.utils.ex_context_window import tail_insert_index
pair = [
    {'role': 'user', 'content': 'go'},
    {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'a1', 'function': {'name': 'x', 'arguments': '{}'}}]},
    {'role': 'tool', 'tool_call_id': 'a1', 'content': 'r'},
]
idx = tail_insert_index(pair)
check('budget note lands before the newest user turn', idx == 0, 'index %d' % idx)
check('budget note never lands between call and result', idx < 1)

print()
if FAILS:
    print('FAILED %d check(s): %s' % (len(FAILS), ', '.join(FAILS)))
    sys.exit(1)
print('ALL CHECKS PASSED')