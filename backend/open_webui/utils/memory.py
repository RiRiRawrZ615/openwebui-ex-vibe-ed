from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from fastapi import HTTPException
from open_webui.models.config import Config
from open_webui.models.memories import Memories
from open_webui.utils.access_control import has_permission
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.ex_context_window import detect_ceiling, tail_insert_index
from open_webui.utils.misc import add_or_update_system_message, get_content_from_message

# Share of the engine window the injected memory block may occupy. 0.045 of 1048576 is 47185
# tokens, comfortably under the 150000-char ceiling; of 524288 it is 23592 tokens, so the block
# shrinks on the smaller machines instead of taxing them at the big machine rate. One token per
# ~3.3 chars measured with the model own tokenizer, so the char budget is the share times 3.3.
MEMORY_WINDOW_SHARE = 0.045

log = logging.getLogger(__name__)

MEMORY_CONTEXT_OPEN = '<memory_context>'
MEMORY_CONTEXT_CLOSE = '</memory_context>'

# Per-chat pinning of the rendered recall block (2026-12-13).
#
# The block is rebuilt from the live memory rows on every request. Tail insertion (below)
# keeps the block out of the system prompt, but CONTENT churn still busts the engine's
# prompt cache: measured 2026-12-08 (update_memory -> next turn re-read 52,241 tokens) and
# again 2026-12-13 (add_memory mid-turn -> 356,342-token cold read, ~3 minutes, on the next
# user message). The engine's conversation cache is effectively all-or-nothing per request:
# a hit restores the whole prefix in 1-2 s, a miss recomputes it at ~1.6-2K tokens/s.
#
# Pinning the rendered bytes per chat makes the block stable for the chat's lifetime:
# memories written mid-chat reach the model through the tool result itself and through
# search_memories, and are auto-injected from the next chat onward. Keyed by chat_id,
# process-lifetime, bounded by the number of chats a process sees. A chat with no id,
# or the first request of a chat, falls through to the live build exactly as before.
_PINNED_MEMORY_BLOCKS: dict[str, str] = {}

# Append-only delta for memories written after a chat's block was pinned. The pinned base
# freezes the recall block's bytes; new rows must NOT re-render it (interior byte changes
# cost a full cold read). Instead each batch of rows written after the pin ships once as a
# small system block appended at the TRUE tail of the message list, which the engine's
# prefix cache tolerates. Rows are tracked by id so nothing ships twice per chat per
# process. Deltas are never rewritten or removed; they age in place until the chat ends.
MEMORY_DELTA_OPEN = '<memory_delta>'
MEMORY_DELTA_CLOSE = '</memory_delta>'
MEMORY_DELTA_BUDGET_CHARS = 4000
_PINNED_MEMORY_DELTAS: dict[str, dict] = {}


def clean_memory_content(content: str | None) -> str:
    value = (content or '').strip()
    if not value:
        raise HTTPException(status_code=400, detail='Memory content cannot be empty')
    return value


def clean_memory_path(path: str | None) -> str | None:
    value = re.sub(r'/+', '/', (path or '').strip().strip('/'))
    if not value:
        return None
    parts = value.split('/')
    if any(part in {'', '.', '..'} for part in parts) or any(ord(char) < 32 for char in value):
        raise HTTPException(status_code=400, detail='Invalid memory path')
    return value


def memory_vector_text(content: str, path: str | None = None) -> str:
    path = clean_memory_path(path)
    return f'{path}\n{content}' if path else content


def memory_label(memory) -> str:
    return f'{memory.path}: {memory.content}' if memory.path else memory.content


def _path_parts(path: str | None) -> list[str]:
    return [part for part in (path or '').split('/') if part]


def _parent_path(path: str | None) -> str | None:
    parts = _path_parts(path)
    return '/'.join(parts[:-1]) if len(parts) > 1 else None


def _path_rank(memory_path: str | None, lookup_path: str | None) -> tuple | None:
    if not lookup_path:
        return None

    memory_path = clean_memory_path(memory_path)
    lookup_path = clean_memory_path(lookup_path)
    if not memory_path or not lookup_path:
        return None

    if memory_path == lookup_path:
        return (0, 0)
    if memory_path.startswith(f'{lookup_path}/'):
        return (1, len(_path_parts(memory_path)) - len(_path_parts(lookup_path)))
    if lookup_path.startswith(f'{memory_path}/'):
        return (2, len(_path_parts(lookup_path)) - len(_path_parts(memory_path)))
    if _parent_path(memory_path) and _parent_path(memory_path) == _parent_path(lookup_path):
        return (3, 0)

    memory_parts = set(_path_parts(memory_path))
    lookup_parts = set(_path_parts(lookup_path))
    shared = len(memory_parts & lookup_parts)
    if shared:
        return (4, -shared)
    if _path_parts(memory_path)[-1:] == _path_parts(lookup_path)[-1:]:
        return (5, 0)

    return None


STOPWORDS = frozenset("a an and are as at be but by for from has have how i in is it its of on or that the their them then there these they this to was were what when where which who why will with you your".split())


def _memory_terms(text):
    """Content words of a query, lowercased, deduplicated, order preserved."""
    seen = []
    for raw in (text or "").lower().split():
        word = "".join(c for c in raw if c.isalnum() or c in "-_.")
        if len(word) >= 3 and word not in STOPWORDS and word not in seen:
            seen.append(word)
    return seen


def _memory_score(memory, terms):
    """Relevance of one memory to the query terms."""
    if not terms:
        return 0.0
    content = (memory.content or "").lower()
    path = (memory.path or "").lower()
    score = 0.0
    for term in terms:
        hits = content.count(term)
        if hits:
            score += 1.0 + min(hits - 1, 3) * 0.25
        if term in path:
            score += 0.75
    return score


def _memory_matches_query(memory, query):
    terms = _memory_terms(query)
    if not terms:
        return True
    return _memory_score(memory, terms) > 0


def search_memory_rows(
    memories: list,
    *,
    query: str | None = None,
    path: str | None = None,
    memory_id: str | None = None,
    memory_type: str = 'all',
    limit: int = 20,
) -> list:
    rows = list(memories or [])
    if memory_id:
        rows = [memory for memory in rows if memory.id == memory_id]
    if memory_type != 'all':
        rows = [memory for memory in rows if memory.type == memory_type]

    query = (query or '').strip()
    lookup_path = clean_memory_path(path)
    if lookup_path:
        basename = _path_parts(lookup_path)[-1] if _path_parts(lookup_path) else lookup_path

        def related(memory) -> bool:
            rank = _path_rank(memory.path, lookup_path)
            if rank is not None:
                return True
            haystack = f'{memory.path or ""}\n{memory.content or ""}'.lower()
            return lookup_path.lower() in haystack or basename.lower() in haystack

        rows = [memory for memory in rows if related(memory)]

    if query:
        rows = [memory for memory in rows if _memory_matches_query(memory, query)]

    _qterms = _memory_terms(query)
    def sort_key(memory):
        rank = _path_rank(memory.path, lookup_path) if lookup_path else None
        tier = rank if rank is not None else (9, 0)
        score = _memory_score(memory, _qterms)
        return tier, -score, -(memory.updated_at or 0), memory.id or ''

    return sorted(rows, key=sort_key)[: max(1, min(limit or 20, 100))]


def list_memory_path_groups(
    memories: list,
    *,
    query: str = '',
    memory_type: str = 'all',
    limit: int = 100,
) -> dict:
    rows = [
        memory
        for memory in (memories or [])
        if (memory_type == 'all' or memory.type == memory_type) and _memory_matches_query(memory, query)
    ]
    grouped: dict[tuple[str | None, str], dict] = {}
    for memory in rows:
        key = (memory.path, memory.type)
        group = grouped.setdefault(
            key,
            {
                'path': memory.path,
                'type': memory.type,
                'count': 0,
                'updated_at': 0,
                'children': [],
            },
        )
        group['count'] += 1
        group['updated_at'] = max(group['updated_at'], memory.updated_at or 0)

    paths = [path for path, _ in grouped if path]
    for group in grouped.values():
        path = group['path']
        if not path:
            continue
        prefix = f'{path}/'
        children = []
        for candidate in paths:
            if not candidate.startswith(prefix):
                continue
            remainder = candidate[len(prefix) :]
            child = f'{prefix}{remainder.split("/", 1)[0]}'
            if child not in children:
                children.append(child)
        group['children'] = children[:20]

    groups = sorted(grouped.values(), key=lambda item: item['updated_at'], reverse=True)
    return {'paths': groups[: max(1, min(limit or 100, 500))], 'count': len(groups)}


def read_memory_path_rows(
    memories: list,
    *,
    path: str,
    memory_type: str = 'all',
    include_children: bool = True,
    limit: int = 50,
) -> dict:
    lookup_path = clean_memory_path(path)
    if not lookup_path:
        raise HTTPException(status_code=400, detail='Memory path is required')

    rows = [memory for memory in (memories or []) if memory_type == 'all' or memory.type == memory_type]
    path_set = {memory.path for memory in rows if memory.path}
    parents = [
        '/'.join(_path_parts(lookup_path)[:idx])
        for idx in range(1, len(_path_parts(lookup_path)))
        if '/'.join(_path_parts(lookup_path)[:idx]) in path_set
    ]
    children = sorted(
        {
            f'{lookup_path}/{memory.path[len(lookup_path) + 1 :].split("/", 1)[0]}'
            for memory in rows
            if memory.path and memory.path.startswith(f'{lookup_path}/')
        }
    )

    def selected(memory) -> bool:
        if memory.path == lookup_path:
            return True
        if memory.path in parents:
            return True
        return bool(include_children and memory.path and memory.path.startswith(f'{lookup_path}/'))

    selected_rows = [memory for memory in rows if selected(memory)]

    def sort_key(memory):
        if memory.path == lookup_path:
            return (0, 0, -(memory.updated_at or 0), memory.id or '')
        if memory.path and memory.path.startswith(f'{lookup_path}/'):
            return (1, len(_path_parts(memory.path)), -(memory.updated_at or 0), memory.id or '')
        return (2, -len(_path_parts(memory.path)), -(memory.updated_at or 0), memory.id or '')

    return {
        'path': lookup_path,
        'parents': parents,
        'children': children[:50],
        'memories': sorted(selected_rows, key=sort_key)[: max(1, min(limit or 50, 100))],
    }


def memory_path_hints(query: str, memories: list, limit: int = 6) -> list[str]:
    lowered = (query or '').lower()
    if not lowered:
        return []

    hints: list[str] = []
    for memory in sorted(memories or [], key=lambda item: (item.path or '', item.content or '', item.id or '')):
        path = memory.path
        if not path or path in hints:
            continue
        parts = _path_parts(path)
        last = parts[-1] if parts else path
        if path.lower() in lowered or last.lower() in lowered:
            hints.append(path)
        elif any(len(part) >= 3 and part.lower() in lowered for part in parts):
            hints.append(path)
        if len(hints) >= limit:
            break
    return hints


def validate_memory_operations(form_data) -> list[dict]:
    if not form_data.operations:
        raise HTTPException(status_code=400, detail='No memory operations provided')

    operations = []
    for operation in form_data.operations:
        op = operation.model_dump()
        action = op.get('action')

        if action == 'add':
            op['content'] = clean_memory_content(op.get('content'))
            op['type'] = Memories.normalize_memory_type(op.get('type'))
            op['path'] = clean_memory_path(op.get('path'))
        elif action == 'replace':
            if not op.get('id'):
                raise HTTPException(status_code=400, detail='Memory id is required for replace')
            op['content'] = clean_memory_content(op.get('content'))
            if op.get('type') is not None:
                op['type'] = Memories.normalize_memory_type(op.get('type'))
            op['path'] = clean_memory_path(op.get('path'))
        elif action == 'move':
            if not op.get('id'):
                raise HTTPException(status_code=400, detail='Memory id is required for move')
            op['path'] = clean_memory_path(op.get('path'))
        elif action == 'remove':
            if not op.get('id'):
                raise HTTPException(status_code=400, detail='Memory id is required for remove')
        else:
            raise HTTPException(status_code=400, detail=f'Unsupported memory operation: {action}')

        operations.append(op)

    return operations


def model_allows_memory(model: dict | None) -> bool:
    return ((model or {}).get('info', {}).get('meta', {}).get('capabilities') or {}).get('memory', True)




async def add_memory_context(request, form_data: dict, user, model: dict | None = None, chat_id: str = ''):
    if not model_allows_memory(model):
        return form_data

    user_messages = []
    for message in reversed(form_data.get('messages', [])):
        if message.get('role') != 'user':
            continue

        content = get_content_from_message(message)
        if isinstance(content, str) and content.strip():
            user_messages.append(content.strip())

        if len(user_messages) >= 7:
            break

    query = '\n\n'.join(reversed(user_messages))[-4000:]
    if not query:
        return form_data

    all_memories = await Memories.get_memories_by_user_id(user.id)
    results = None
    try:
        from open_webui.routers.memories import QueryMemoryForm, query_memory

        results = await query_memory(request, QueryMemoryForm(content=query, k=8), user)
    except Exception as e:
        log.debug(e)

    # SELECTION USED TO HAPPEN HERE, AND IT IS GONE ON PURPOSE.
    #
    # This block built three sections by concatenating rows and then slicing the result, and it
    # also called the vector store to append "nearest passages". Both fed a string that the old
    # render sliced to 2000 chars. Measured, that produced six rows about communication style and
    # never reached user/identity/personal_details.
    #
    # ex_recall.build now does the selection by tier with per-row and per-subject caps, and the
    # vector store is not consulted here at all. That removes a sentence-transformers encode and
    # a chromadb query from EVERY turn, which is the throughput half of the fix: retrieval was
    # doing per-turn work to produce passages that competes with the facts for the same budget.
    #
    # The vector store is not gone. It is still the right tool for "find the passage where we
    # discussed X", which is a question the model asks deliberately through a tool. It is the
    # wrong tool for "who is the user", which is a question with a known answer that should be
    # looked up, not searched.

    # THE BUDGET IS A BUDGET NOW, NOT A TRUNCATION POINT.
    #
    # This used to read memories.user_char_limit (2000) and slice two concatenated blobs to it.
    # Measured on the live table, that produced a block of SIX rows, all of them
    # user/communication_preferences/style, because the list was sorted by path and that path
    # sorts early. user/identity/personal_details, which holds the pronouns, was in none of it.
    # The user-visible result was wrong pronouns and forgotten facts, and the cause was not
    # ranking: the row was never sent.
    #
    # The selection lives in ex_recall now, which spends the budget by tier with per-row and
    # per-subject caps. 28000 chars is about 8.2k tokens at the fork's calibration, and it is
    # tail-inserted where it is largely cached.
    try:
        configured_budget = int(config.get('memories.recall_budget_chars') or 28000)
    except Exception:
        configured_budget = 28000

    # THE BUDGET IS CAPPED BY THE WINDOW, BECAUSE THE WINDOW DIFFERS PER MACHINE.
    #
    # amd runs 1048576, nvidia and home run 524288. A flat budget is therefore not one policy, it
    # is three: the same 150000 chars is 4.3% of amd and 8.5% of the other two. The share is what
    # should be constant, so the block is capped at a share of the detected window and the
    # configured number is the ceiling, not the entitlement.
    #
    # The floor matters more than the cap. detect_ceiling reports 32768 when the handshake has no
    # ctx_size, which is not a small window, it is an UNKNOWN one. home is in exactly that state
    # right now while its engine reports 524288. Treating an unknown ceiling as narrow would starve
    # the block on a machine that has plenty of room, so a no-handshake reading raises the floor
    # instead of lowering the budget.
    _window, _window_source = detect_ceiling()
    if _window_source == 'handshake':
        window_cap = max(28000, int(_window * MEMORY_WINDOW_SHARE))
        recall_budget = min(configured_budget, window_cap)
    else:
        recall_budget = configured_budget

    messages = form_data['messages']

    # Position: the block is rebuilt from the live memory rows on every request, so it MUST NOT sit
    # in the system message at the head. Rewriting the head invalidates the byte identical prefix the
    # engine reuses and forces a full re-prefill of the whole transcript.
    #
    # Measured 2026-12-08 on the 1M engine. A turn where the model called update_memory changed two
    # memory rows, and the very next turn re-read all 52,241 prompt tokens from scratch at roughly
    # 5 seconds per 8,192 tokens, when only about 945 tokens had actually been added to the prompt.
    # Every other turn in that session cached normally.
    #
    # So: strip any copy left in message 0 (older chats carry one there) and place the fresh block at
    # the tail, immediately before the newest user turn. That is the only position where a change to
    # the block invalidates the newest turn and itself, rather than the whole conversation.
    if messages and messages[0].get('role') == 'system':
        head = messages[0].get('content', '')
        if isinstance(head, str) and MEMORY_CONTEXT_OPEN in head:
            start = head.find(MEMORY_CONTEXT_OPEN)
            end = head.find(MEMORY_CONTEXT_CLOSE, start)
            if end != -1:
                messages[0]['content'] = (head[:start] + head[end + len(MEMORY_CONTEXT_CLOSE) :]).strip()
    # A block left at the tail by the previous turn is replaced, not stacked. Checked by marker
    # rather than by prefix, because the marker is what a later pass finds.
    messages[:] = [
        message
        for message in messages
        if MEMORY_CONTEXT_OPEN not in str(message.get('content', ''))
    ]

    # Selection by tier, not by slicing a concatenation. See ex_recall for the measurements.
    #
    # Per-chat pinning: once a chat has a rendered block, its bytes are frozen for the chat's
    # lifetime so a memory write mid-chat cannot change the prompt's interior and force a full
    # cold read on the next turn (see _PINNED_MEMORY_BLOCKS). The pinned path also skips the
    # per-turn selection work entirely.
    # The completion body does not reliably carry chat_id (verified 2026-12-13: the frontend
    # sends it on socket join/leave events, not in this payload), so the caller passes it from
    # its metadata. Reading only form_data made the pin a silent no-op and every memory write
    # kept busting the prompt cache. The form_data lookups stay as a fallback.
    chat_id = chat_id or str(form_data.get('chat_id') or (form_data.get('metadata') or {}).get('chat_id') or '')
    pinned_block = _PINNED_MEMORY_BLOCKS.get(chat_id) if chat_id else None
    if pinned_block:
        memory_context = pinned_block
    else:
        from open_webui.utils.ex_recall import build as recall_build

        # `all_memories` is already loaded above for the section grouping. Recall needs the raw rows.
        recall_rows = [
            {
                'path': getattr(memory, 'path', None),
                'content': getattr(memory, 'content', '') or '',
                'updated_at': getattr(memory, 'updated_at', 0) or 0,
            }
            for memory in (all_memories or [])
        ]
        recall = recall_build(recall_rows, budget=recall_budget)
        if not recall.block:
            return form_data

        rendered = recall.block
        memory_context = f'{MEMORY_CONTEXT_OPEN}\n{rendered}\n{MEMORY_CONTEXT_CLOSE}'
        if chat_id:
            _PINNED_MEMORY_BLOCKS[chat_id] = memory_context
            # Everything that exists at pin time is covered by the base (or deliberately
            # below its budget); rows created OR edited after this seed ship as deltas.
            _PINNED_MEMORY_DELTAS[chat_id] = {
                str(getattr(memory, 'id', '')): hash(getattr(memory, 'content', '') or '')
                for memory in (all_memories or [])
                if getattr(memory, 'id', None)
            }
            log.info('memory recall block pinned for chat %s (%d chars)', chat_id, len(memory_context))
    # Tail insertion, before the newest user turn. See the note above: a head write here is what made
    # a memory update cost a full cold read on the next turn.
    messages.insert(tail_insert_index(messages), {'role': 'system', 'content': memory_context})

    # Append-only delta: memories written after this chat's block was pinned (RiRi,
    # 2026-12-13: the pin must not blind a chat to its own new memories, or the model
    # re-adds them and concludes there is a bug). Tail appends are the one prompt change
    # the engine's prefix cache tolerates, so new rows go out here, never by re-rendering
    # the frozen base.
    if chat_id:
        covered = _PINNED_MEMORY_DELTAS.setdefault(chat_id, {})
        changed_rows: list[tuple[Any, bool]] = []
        for row in all_memories or []:
            rid = str(getattr(row, 'id', '') or '')
            if not rid:
                continue
            fingerprint = hash(getattr(row, 'content', '') or '')
            if rid not in covered:
                changed_rows.append((row, False))
            elif covered[rid] != fingerprint:
                # A replaced/edited row (replace_memory_content, revise, update_memory):
                # ship the new text as an UPDATED delta line instead of letting the frozen
                # block go stale silently.
                changed_rows.append((row, True))
        if changed_rows:
            lines: list[str] = []
            used = 0
            for row, is_update in sorted(
                changed_rows, key=lambda pair: getattr(pair[0], 'updated_at', 0) or 0
            ):
                marker = ' (UPDATED, supersedes any earlier text)' if is_update else ''
                line = (
                    f"- [{getattr(row, 'path', None) or 'note'}]{marker} "
                    f"{(getattr(row, 'content', '') or '').strip()}"
                )
                if used + len(line) > MEMORY_DELTA_BUDGET_CHARS:
                    lines.append('- (delta truncated; use search_memories for the rest)')
                    break
                lines.append(line)
                used += len(line)
            # Mark every new row covered, including any past the truncation point: the
            # truncation notice is this batch's one and only delivery, and re-shipping the
            # same rows on every later request would grow the tail without information.
            for row, _upd in changed_rows:
                covered[str(getattr(row, 'id', ''))] = hash(getattr(row, 'content', '') or '')
            if lines:
                messages.append(
                    {
                        'role': 'system',
                        'content': (
                            f'{MEMORY_DELTA_OPEN}\n'
                            'Memories added or updated during this chat (the frozen block '
                            'above was rendered when this chat started):\n'
                            + '\n'.join(lines)
                            + f'\n{MEMORY_DELTA_CLOSE}'
                        ),
                    }
                )
                log.info('memory delta appended for chat %s: %d line(s)', chat_id, len(lines))

    form_data['messages'] = messages
    return form_data


async def review_memory_after_turn(
    *,
    request,
    user,
    model: dict | None,
    metadata: dict,
    form_data: dict,
    assistant_message: dict,
    messages: list[dict],
) -> None:
    if not model_allows_memory(model):
        return

    features = metadata.get('features') or {}
    if not features.get('memory'):
        return

    assistant_content = get_content_from_message(assistant_message)
    if not isinstance(assistant_content, str) or not assistant_content.strip():
        return

    config = await Config.get_many(
        'memories.enable',
        'memories.background_review.enable',
        'memories.review_interval_turns',
        'user.permissions',
    )
    if not config.get('memories.enable') or not config.get('memories.background_review.enable'):
        return

    try:
        interval = max(1, int(config.get('memories.review_interval_turns', 10)))
    except Exception:
        interval = 10

    user_turns = len([message for message in messages if message.get('role') == 'user'])
    if user_turns == 0 or user_turns % interval != 0:
        return

    # features is client-supplied; re-check the permission the memory routes enforce.
    if user.role != 'admin' and not await has_permission(user.id, 'features.memories', config.get('user.permissions')):
        return

    task = asyncio.create_task(
        _review_memory(
            request=request,
            user=user,
            model=model,
            metadata=metadata,
            form_data=form_data,
            assistant_message=assistant_message,
            messages=messages,
        )
    )

    def log_failure(done_task):
        try:
            done_task.result()
        except Exception as e:
            log.debug('Memory review failed: %s', e)

    task.add_done_callback(log_failure)


async def _review_memory(
    *,
    request,
    user,
    model: dict | None,
    metadata: dict,
    form_data: dict,
    assistant_message: dict,
    messages: list[dict],
) -> None:
    existing_memories = await Memories.get_memories_by_user_id(user.id)
    existing_lines = [
        f'- id={memory.id} type={memory.type} path={memory.path or ""} content={memory.content}'
        for memory in (existing_memories or [])[:80]
    ]

    assistant_content = get_content_from_message(assistant_message)
    if not isinstance(assistant_content, str):
        assistant_content = ''

    transcript_lines = []
    for message in messages[-16:]:
        role = message.get('role', '')
        content = message.get('content', '')
        if not isinstance(content, str):
            content = get_content_from_message(message)
        content = content.strip()
        if role not in {'user', 'assistant'} or not content:
            continue
        if len(content) > 1600:
            content = f'{content[:1000]}\n...(truncated)...\n{content[-400:]}'
        transcript_lines.append(f'{role}: {content}')

    if assistant_content.strip():
        assistant_final = assistant_content.strip()
        if len(assistant_final) > 1600:
            assistant_final = f'{assistant_final[:1000]}\n...(truncated)...\n{assistant_final[-400:]}'
        transcript_lines.append(f'assistant_final: {assistant_final}')

    model_id = model.get('id') if isinstance(model, dict) else form_data.get('model')
    operations = await _generate_memory_operations(
        request=request,
        user=user,
        model_id=model_id,
        metadata=metadata,
        existing_text='\n'.join(existing_lines) if existing_lines else '(none)',
        transcript='\n\n'.join(transcript_lines),
    )
    if operations:
        from open_webui.routers.memories import UpdateMemoriesForm, update_memories

        await update_memories(request, UpdateMemoriesForm(operations=operations, source='background_review'), user)


async def _generate_memory_operations(
    *,
    request,
    user,
    model_id: str,
    metadata: dict,
    existing_text: str,
    transcript: str,
) -> list[dict[str, Any]]:
    from open_webui.utils.chat import generate_chat_completion

    review_prompt = f"""Review the completed conversation turn and decide whether long-term memory should change.

Memory types:
- user: durable facts, preferences, or instructions about the user.
- context: other durable context that may help future chats for this user account.

Rules:
- Save enduring details that can improve future conversations.
- Do not save one-off activity, meals, temporary mood, routine daily events, or other short-lived details unless the user explicitly asks to remember them.
- Do not save secrets, credentials, transient task steps, or unsupported guesses.
- Use path when there is a clear path for the memory.
- Leave path empty when there is no clear place for the memory.
- Prefer replace/move/remove over duplicate add when an existing memory should change.
- Do not invent type, status, trait, score, importance, or stability schemas.
- Return only JSON in this shape:
  {{"operations":[
    {{"action":"add","type":"user|context","path":"...","content":"..."}},
    {{"action":"replace","id":"...","type":"user|context","path":"...","content":"..."}},
    {{"action":"move","id":"...","path":"..."}},
    {{"action":"remove","id":"..."}}
  ]}}
- Use an empty operations array if nothing should be remembered.

Existing memories:
{existing_text}

Conversation:
{transcript}
"""

    response = await generate_chat_completion(
        request,
        form_data={
            'model': model_id,
            'messages': [
                {
                    'role': 'system',
                    # LICENSE covers this Open WebUI system identifier.
                    # Do not alter, remove, obscure, or replace it except as LICENSE permits:
                    # https://docs.openwebui.com/license.
                    'content': "You are Open WebUI's private memory reviewer. Return only valid JSON.",
                },
                {'role': 'user', 'content': review_prompt},
            ],
            'stream': False,
            'metadata': {
                'task': 'memory_review',
                'chat_id': metadata.get('chat_id'),
                'message_id': metadata.get('message_id'),
            },
        },
        user=user,
    )

    if not isinstance(response, dict) or not response.get('choices'):
        return []

    response_message = response.get('choices', [{}])[0].get('message', {})
    content = response_message.get('content') or response_message.get('reasoning_content') or ''
    start = content.find('{')
    end = content.rfind('}')
    if start == -1 or end == -1 or end < start:
        return []

    try:
        parsed = JSONCodec.loads(content[start : end + 1])
    except Exception:
        return []

    operations = parsed.get('operations') if isinstance(parsed, dict) else None
    return operations if isinstance(operations, list) else []
