from __future__ import annotations

import collections.abc
import hashlib
import ipaddress
import logging
import os
import re
import threading
import time
import uuid
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional, Sequence, Union

import aiohttp
import mimeparse
from open_webui.env import CHAT_STREAM_RESPONSE_CHUNK_MAX_BUFFER_SIZE
from open_webui.utils.json_codec import JSONCodec

log = logging.getLogger(__name__)
SURROGATE_RE = re.compile('[\ud800-\udfff]')


def deep_update(d, u):
    for k, v in u.items():
        if isinstance(v, collections.abc.Mapping):
            d[k] = deep_update(d.get(k, {}), v)
        else:
            d[k] = v
    return d


def merge_model_params(base: dict, override: dict) -> dict:
    params = {**base, **override}
    base_custom = base.get('custom_params')
    override_custom = override.get('custom_params')
    if isinstance(base_custom, dict) and (override_custom is None or isinstance(override_custom, dict)):
        params['custom_params'] = {**base_custom, **(override_custom or {})}
    return params


def get_response_error_detail(response: object) -> str:
    status_code = getattr(response, 'status_code', None)
    fallback = f'Provider returned HTTP {status_code}' if status_code else 'Provider returned an error'

    try:
        body = response.body
        if not isinstance(body, str):
            body = body.decode('utf-8', 'replace')
    except Exception:
        return fallback

    try:
        detail = JSONCodec.loads(body)
    except JSONCodec.JSONDecodeError:
        return body.strip() or fallback

    while isinstance(detail, dict):
        next_detail = None
        for key in ('error', 'message', 'detail'):
            if key in detail:
                next_detail = detail[key]
                break
        if next_detail is None:
            return str(detail)
        detail = next_detail

    return detail if isinstance(detail, str) else str(detail)


def _strip_filter_entry(entry):
    # Compose list-form env syntax passes surrounding quotes through verbatim
    return (entry or '').strip().strip('"\'').strip()


def get_allow_block_lists(filter_list):
    allow_list = []
    block_list = []

    for raw_entry in filter_list or []:
        entry = _strip_filter_entry(raw_entry)
        is_blocked = entry.startswith('!')
        if is_blocked:
            entry = _strip_filter_entry(entry[1:])
        if not entry:
            continue
        if is_blocked:
            block_list.append(entry)
        else:
            allow_list.append(entry)

    return allow_list, block_list


def is_string_allowed(string: Union[str, Sequence[str]], filter_list: list[str] | None = None) -> bool:
    """
    Checks if a string is allowed based on the provided filter list.
    :param string: The string or sequence of strings to check (e.g., domain or hostname).
    :param filter_list: List of allowed/blocked strings. Strings starting with "!" are blocked.
    :return: True if the string or sequence of strings is allowed, False otherwise.
    """
    if not filter_list:
        return True

    allow_list, block_list = get_allow_block_lists(filter_list)
    strings = [string] if isinstance(string, str) else list(string)

    # If allow list is non-empty, require domain to match one of them
    if allow_list:
        if not any(s.endswith(allowed) for s in strings for allowed in allow_list):
            return False

    # Block list always removes matches
    if any(s.endswith(blocked) for s in strings for blocked in block_list):
        return False

    return True


@lru_cache(maxsize=512)
def as_network(pattern: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    """A filter entry read as an address range, or None when the entry names a host instead.

    Surrounding whitespace and a trailing dot are stripped here rather than by each caller,
    since ip_network rejects both and the callers do not normalise the same way.
    """
    try:
        return ipaddress.ip_network((pattern or '').strip().lower().rstrip('.'), strict=False)
    except ValueError:
        return None


def _host_matches_pattern(host: str, pattern: str) -> bool:
    """Match a hostname against a filter entry on DNS label boundaries.

    `pattern` matches `host` when equal or a parent domain of it, so `corp.com`
    matches `api.corp.com` but not `evilcorp.com`. Avoids the raw-suffix confusion
    of a plain endswith.

    An entry that names an address or a CIDR range is matched by containment instead, so
    `10.0.0.0/8` covers `10.1.2.3` and an address matches any spelling of itself in its own family.
    """
    host = (host or '').strip().lower().rstrip('.')
    pattern = (pattern or '').strip().lower().rstrip('.')
    if not host or not pattern:
        return False
    network = as_network(pattern)
    if network is not None:
        try:
            return ipaddress.ip_address(host) in network
        except ValueError:
            return False  # a hostname is never inside an address range
    return host == pattern or host.endswith('.' + pattern)


def is_host_allowed(host: Union[str, Sequence[str]], filter_list: list[str] | None = None) -> bool:
    """Allow/block a hostname (or list of hostnames / resolved IPs) against a
    WEB_FETCH_FILTER_LIST-style filter, matching on label boundaries.

    Pass a parsed hostname, never a full URL: matching against a URL lets a path
    component defeat the filter (e.g. ``https://blocked.example/x`` ends with ``/x``,
    not the blocked host). Entries prefixed with ``!`` are blocked; the rest form an allowlist.
    An entry naming an address or a CIDR range is matched by containment instead.
    """
    if not filter_list:
        return True

    allow_list, _ = get_allow_block_lists(filter_list)
    hosts = [host] if isinstance(host, str) else list(host or [])

    if allow_list:
        if not any(_host_matches_pattern(h, allowed) for h in hosts for allowed in allow_list):
            return False

    return not is_host_blocked(hosts, filter_list)


def is_host_blocked(host: Union[str, Sequence[str]], filter_list: list[str] | None = None) -> bool:
    """Whether a host or resolved address matches a block entry, ignoring any allow entries."""
    _, block_list = get_allow_block_lists(filter_list)
    hosts = [host] if isinstance(host, str) else list(host or [])
    return any(_host_matches_pattern(h, blocked) for h in hosts for blocked in block_list)


def get_message_list(messages_map, message_id):
    """
    Reconstructs a list of messages in order up to the specified message_id.

    :param message_id: ID of the message to reconstruct the chain
    :param messages: Message history dict containing all messages
    :return: List of ordered messages starting from the root to the given message
    """

    # No history, no archaeology. An empty map gets an empty list.
    if not messages_map:
        return []  # Return empty list instead of None to prevent iteration errors

    # Find the message by its id
    current_message = messages_map.get(message_id)

    if not current_message:
        return []  # Return empty list instead of None to prevent iteration errors

    # Follow parentId back through the conversation family tree.
    message_list = []
    visited_message_ids = set()

    # Track the map keys, not the messages' own 'id' field: a message may omit it
    while current_message and message_id not in visited_message_ids:
        visited_message_ids.add(message_id)
        message_list.append(current_message)

        message_id = current_message.get('parentId')
        current_message = messages_map.get(message_id) if message_id else None

    message_list.reverse()
    return message_list


def get_messages_content(messages: list[dict]) -> str:
    return '\n'.join([f'{message["role"].upper()}: {get_content_from_message(message)}' for message in messages])


def get_last_user_message_item(messages: list[dict]) -> dict | None:
    for message in reversed(messages):
        if message['role'] == 'user':
            return message
    return None


def get_content_from_message(message: dict) -> str | None:
    content = message.get('content')
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get('type') == 'text':
                return item.get('text')
    elif content:
        return content

    output_text = get_output_text(message.get('output'))
    return output_text or (content if isinstance(content, str) else None)


def get_output_text(output: list | None) -> str:
    if not isinstance(output, list):
        return ''

    texts = []
    for item in output:
        if not isinstance(item, dict) or item.get('type') != 'message':
            continue

        parts = item.get('content') or []
        if not isinstance(parts, list):
            continue

        text = ''.join(
            str(part.get('text')) for part in parts if isinstance(part, dict) and part.get('text') is not None
        )
        # isspace() avoids the full-string copy strip() would make
        if text and not text.isspace():
            texts.append(text)

    return '\n'.join(texts)


def get_paired_tool_call_ids(messages: list[dict]) -> list[set[str]]:
    """Tool call ids answered within each message's assistant-plus-tool-results block."""
    paired_ids_by_message = [set() for _ in messages]
    for index, message in enumerate(messages):
        if message.get('role') != 'assistant' or not message.get('tool_calls'):
            continue

        block_end = index + 1
        while block_end < len(messages) and messages[block_end].get('role') == 'tool':
            block_end += 1

        requested_ids = {tool_call.get('id') for tool_call in message['tool_calls'] if tool_call.get('id')}
        completed_ids = {tool_message.get('tool_call_id') for tool_message in messages[index + 1 : block_end]}
        paired_ids = requested_ids & completed_ids
        for block_index in range(index, block_end):
            paired_ids_by_message[block_index] = paired_ids

    return paired_ids_by_message


def reconcile_tool_pairs(messages: list[dict]) -> list[dict]:
    """Drop unpaired tool_use / tool_result from a reconstructed conversation.

    Stored output can be incomplete — a tool result may be missing (e.g. the
    knowledge base was updated mid-chat, or the call was interrupted), or a
    tool call may be missing while its result survived.  Strict providers
    (Anthropic, AWS Bedrock Converse) reject either direction of mismatch.

    Well-formed output is unaffected: every id pairs, so nothing is stripped.
    """
    paired_ids_by_message = get_paired_tool_call_ids(messages)

    reconciled_messages = []
    for message, paired_ids in zip(messages, paired_ids_by_message):
        role = message.get('role')

        # Orphan tool result: not claimed by the assistant heading its tool block.
        if role == 'tool' and message.get('tool_call_id') not in paired_ids:
            continue

        # Non-assistant or no tool_calls — pass through unchanged.
        if role != 'assistant' or not message.get('tool_calls'):
            reconciled_messages.append(message)
            continue

        # Keep only tool_calls whose id received an adjacent tool-role response.
        valid_tool_calls = [tool_call for tool_call in message['tool_calls'] if tool_call.get('id') in paired_ids]

        if valid_tool_calls:
            reconciled_messages.append({**message, 'tool_calls': valid_tool_calls})
            continue

        # All tool_calls were orphans — keep the message only if it
        # carries meaningful text or reasoning content.
        content = get_content_from_message(message) or ''
        has_meaningful_content = content.strip() if isinstance(content, str) else content
        if has_meaningful_content or message.get('reasoning_content'):
            reconciled_messages.append({key: value for key, value in message.items() if key != 'tool_calls'})

    return reconciled_messages


def get_reasoning_details(payload: dict):
    if not isinstance(payload, dict):
        return None

    provider_fields = payload.get('provider_specific_fields') or {}
    provider_details = provider_fields.get('reasoning_details') if isinstance(provider_fields, dict) else None
    return payload.get('reasoning_details') or provider_details


def get_provider_function(item: dict) -> dict:
    """Restore the model's call when OWUI displays and executes a resolved target instead."""
    function = item.get('provider_function')
    if not isinstance(function, dict):
        function = item
    arguments = function.get('arguments', '{}')
    return {
        'name': function.get('name', ''),
        'arguments': arguments if isinstance(arguments, str) else JSONCodec.dumps(arguments),
    }


def _tool_output_storage_caps() -> tuple[int, int]:
    """(max_text_chars, tail_chars) for stored tool outputs, env-overridable."""
    try:
        max_total = int(os.environ.get('OWV_TOOL_OUTPUT_MAX', '32768'))
    except (TypeError, ValueError):
        max_total = 32768
    try:
        tail = int(os.environ.get('OWV_TOOL_OUTPUT_TAIL', '8192'))
    except (TypeError, ValueError):
        tail = 8192
    max_total = max(max_total, 1024)
    tail = max(0, min(tail, max_total))
    return max_total, tail


def _persist_tool_image_copy(data_uri, store_dir):
    """Write a tool-result image's ORIGINAL bytes to a cache dir, return (path, mime).

    Stored rows then carry a pointer instead of megabytes of base64, and engine
    replay rehydrates the exact bytes synchronously from disk (see
    rehydrate_output_images_for_engine). No re-encode, no quality loss. None on
    any failure, so callers fall back to their old behavior.
    """
    if store_dir is None or not isinstance(data_uri, str) or ',' not in data_uri:
        return None
    try:
        import base64 as _b64

        header, _, b64_data = data_uri.partition(',')
        if not header.startswith('data:') or not b64_data:
            return None
        mime = header[5:].split(';')[0] or 'image/png'
        raw = _b64.b64decode(b64_data)
        digest = hashlib.sha256(raw).hexdigest()[:16]
        ext = {
            'image/jpeg': '.jpg',
            'image/jpg': '.jpg',
            'image/png': '.png',
            'image/webp': '.webp',
            'image/gif': '.gif',
        }.get(mime, '.img')
        from pathlib import Path as _Path

        directory = _Path(store_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f'{digest}{ext}'
        if not path.is_file():
            tmp = path.with_name(path.name + '.tmp')
            tmp.write_bytes(raw)
            tmp.replace(path)
        return str(path), mime
    except Exception:
        return None


def rehydrate_output_images_for_engine(output):
    """Turn stored pointer parts back into data URIs for the engine request.

    The save-side cap stores image parts as {'image_file': <path>, 'image_mime': ...}
    pointers so rows stay small. The engine's native vision needs real bytes, so on
    every replay the pointer is read back synchronously and inlined as a data URI.
    Data-URI parts pass through untouched (in-flight turns), so nothing here can
    degrade pixels or break the live path.
    """
    if not output or not isinstance(output, list):
        return output
    import base64 as _b64

    changed = False
    out = []
    for item in output:
        if not isinstance(item, dict) or item.get('type') != 'function_call_output':
            out.append(item)
            continue
        parts = item.get('output')
        if not isinstance(parts, list):
            out.append(item)
            continue
        new_parts = []
        item_changed = False
        for part in parts:
            if isinstance(part, dict) and part.get('type') == 'input_image':
                url = part.get('image_url')
                fpath = part.get('image_file')
                if isinstance(url, str) and url.startswith('data:'):
                    new_parts.append(part)
                    continue
                if fpath:
                    try:
                        with open(fpath, 'rb') as f:
                            raw = f.read()
                        mime = part.get('image_mime') or 'image/png'
                        new_parts.append(
                            {
                                **part,
                                'image_url': f'data:{mime};base64,{_b64.b64encode(raw).decode()}',
                            }
                        )
                        item_changed = True
                        continue
                    except Exception:
                        pass
                new_parts.append(part)
            else:
                new_parts.append(part)
        if item_changed:
            out.append({**item, 'output': new_parts})
            changed = True
        else:
            out.append(item)
    return out if changed else output


def cap_output_items_for_storage(output, *, strip_images: bool = True, image_store_dir=None):
    """Return a storage-safe copy of an OR-aligned output list.

    WHY: chat 56b767c8 (2026-12-12) overflowed its context because three turns
    stored ~5MB of function_call_output: a 2MB double-JSON-encoded rsync log and
    two read_file results carrying full base64 image data URIs (1.4MB + 0.57MB).
    Stored rows are replayed on every continuation, so one fat tool result costs
    the whole chat.

    POLICY (prompt-cache safe):
      - Applied ONLY at persistence time (and defensively when replaying legacy
        rows). Deterministic, write-once: a capped item is capped forever, so
        the rendered prefix never changes between requests and the engine's KV
        prefix cache stays valid. Nothing rewrites prior turns.
      - The in-flight turn keeps its uncapped list: middleware holds its own
        copy, so the live model still sees the full tool result and current
        images mid-task. Only the stored copy is trimmed.
      - Text over the cap keeps head + tail (the result lives at the end) with
        a marker between. Defaults: 32768 chars total, 8192 tail.
      - input_image parts carrying a data: URI become POINTER parts in the stored
        copy when image_store_dir is given: the original bytes are written once to
        the cache dir and the row carries {image_file, image_mime}, so replay can
        rehydrate exact bytes for native vision (rehydrate_output_images_for_engine).
        Without a store dir they become a text note (legacy). The live-turn copy
        always keeps the real data URI; the UI display copy lives in 'files'.
        Non-data URLs (http/path) are kept.
      - strip_images=False is the legacy-replay mode: text capped, images left
        alone, so old vision chats keep working.

    Returns the input list unchanged (same object) when nothing needed trimming,
    so callers can use identity to skip work.
    """
    if not output or not isinstance(output, list):
        return output
    max_total, tail_chars = _tool_output_storage_caps()
    head_chars = max_total - tail_chars

    def _cap_text(text):
        """Cap one raw string field; returns (text, changed)."""
        if not isinstance(text, str) or len(text) <= max_total:
            return text, False
        removed = len(text) - head_chars - tail_chars
        return (
            text[:head_chars]
            + f'\n\n[... {removed} chars truncated in stored history ...]\n\n'
            + (text[-tail_chars:] if tail_chars else ''),
            True,
        )

    capped = []
    changed = False
    for item in output:
        if not isinstance(item, dict):
            capped.append(item)
            continue
        # Write-tool arguments and reasoning blocks are the other two unbounded
        # text carriers in stored rows (the 2026-12-13 residual scan found 342
        # fat rows made mostly of them). Same cap, same marker, same rules.
        if item.get('type') == 'function_call':
            new_args, arg_changed = _cap_text(item.get('arguments'))
            if arg_changed:
                capped.append({**item, 'arguments': new_args})
                changed = True
            else:
                capped.append(item)
            continue
        if item.get('type') == 'reasoning':
            content = item.get('content')
            if isinstance(content, str):
                new_text, r_changed = _cap_text(content)
                if r_changed:
                    capped.append({**item, 'content': new_text})
                    changed = True
                else:
                    capped.append(item)
                continue
            if isinstance(content, list):
                new_parts = []
                r_changed = False
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get('text'), str):
                        new_text, p_changed = _cap_text(part['text'])
                        if p_changed:
                            new_parts.append({**part, 'text': new_text})
                            r_changed = True
                            continue
                    new_parts.append(part)
                if r_changed:
                    capped.append({**item, 'content': new_parts})
                    changed = True
                else:
                    capped.append(item)
                continue
        if item.get('type') != 'function_call_output':
            capped.append(item)
            continue
        parts = item.get('output')
        if not isinstance(parts, list):
            capped.append(item)
            continue
        new_parts = []
        item_changed = False
        for part in parts:
            if isinstance(part, dict) and part.get('type') == 'input_text':
                text = part.get('text') or ''
                if len(text) > max_total:
                    removed = len(text) - head_chars - tail_chars
                    text = (
                        text[:head_chars]
                        + f'\n\n[... {removed} chars truncated in stored history ...]\n\n'
                        + (text[-tail_chars:] if tail_chars else '')
                    )
                    new_parts.append({**part, 'text': text})
                    item_changed = True
                    continue
                new_parts.append(part)
            elif strip_images and isinstance(part, dict) and part.get('type') == 'input_image':
                url = part.get('image_url')
                if isinstance(url, str) and url.startswith('data:'):
                    stored = _persist_tool_image_copy(url, image_store_dir)
                    if stored:
                        abs_path, mime = stored
                        new_parts.append(
                            {
                                'type': 'input_image',
                                'image_url': '',
                                'image_file': abs_path,
                                'image_mime': mime,
                            }
                        )
                    else:
                        new_parts.append(
                            {'type': 'input_text', 'text': '[image omitted from stored history]'}
                        )
                    item_changed = True
                    continue
                new_parts.append(part)
            else:
                new_parts.append(part)
        # The display 'files' copy used to carry the same full data URI; nothing
        # renders it anymore (the tool-card image block was removed), so blank it in
        # the stored copy too. The live-turn copy is untouched.
        files_val = item.get('files')
        files_out = files_val
        files_changed = False
        if isinstance(files_val, list):
            new_files = []
            f_changed = False
            for f in files_val:
                if isinstance(f, dict) and isinstance(f.get('url'), str) and f['url'].startswith('data:'):
                    new_files.append({**f, 'url': ''})
                    f_changed = True
                else:
                    new_files.append(f)
            if f_changed:
                files_out = new_files
                files_changed = True
        if item_changed or files_changed:
            new_item = {**item}
            if item_changed:
                new_item['output'] = new_parts
            if files_changed:
                new_item['files'] = files_out
            capped.append(new_item)
            changed = True
        else:
            capped.append(item)
    return capped if changed else output


def convert_output_to_messages(
    output: list,
    raw: bool = False,
    reasoning_format: str | None = None,
    flatten_tool_images: bool = False,
) -> list[dict]:
    """
    Convert OR-aligned output items to OpenAI Chat Completion-format messages.

    This reconstructs the full conversation from the stored Responses API-native
    output items, including assistant messages with tool_calls arrays and tool
    role messages.

    Args:
        output: List of OR-aligned output items (Responses API format).
        raw: If True, include code interpreter blocks for LLM re-processing
             follow-ups.
        reasoning_format: How to include reasoning blocks in the output:
            - None: skip reasoning (default, safe for strict providers).
            - ``'thinking'``: set as ``thinking`` top-level field
              (for native Ollama).
            - ``'think_tags'``: wrap in ``<think>`` tags inside content
              (for legacy providers that expect reasoning as tagged content).
            - ``'reasoning_content'``: set as ``reasoning_content`` top-level field
              (for llama.cpp, which routes it via the chat template).
        flatten_tool_images: Move tool output images into a following user
            message for Chat Completions providers.
    """
    if not output or not isinstance(output, list):
        return []

    messages = []
    pending_tool_calls = []
    pending_content = []
    pending_reasoning = []  # Only populated for top-level structured reasoning fields.
    pending_reasoning_details = []
    pending_tool_image_urls = []
    pending_tool_outputs = []

    def flush_pending():
        nonlocal pending_content, pending_tool_calls, pending_reasoning, pending_reasoning_details
        if not pending_content and not pending_tool_calls and not pending_reasoning and not pending_reasoning_details:
            return

        message = {
            'role': 'assistant',
            'content': '\n'.join(pending_content) if pending_content else '',
            **({'tool_calls': pending_tool_calls} if pending_tool_calls else {}),
        }

        if pending_reasoning:
            if reasoning_format == 'thinking':
                message['thinking'] = '\n'.join(pending_reasoning)
            else:
                message['reasoning_content'] = '\n'.join(pending_reasoning)
        elif pending_tool_calls and reasoning_format == 'reasoning_content':
            # upstream #33950: DeepSeek rejects a tool call turn without reasoning_content
            message['reasoning_content'] = ''

        if pending_reasoning_details:
            message['reasoning_details'] = pending_reasoning_details

        messages.append(message)
        pending_content = []
        pending_tool_calls = []
        pending_reasoning = []
        pending_reasoning_details = []

    def flush_tool_images():
        """Attach tool-result images to the tool call that produced them.

        THIS USED TO MANUFACTURE A USER TURN, and that is the bug. It built a NEW ``role: user``
        message whose text was the fixed sentence "Here are the images from the tool results above.
        Please analyze them." and appended it to the request. Three separate things were wrong:

          1. It put words in the user's mouth. The model is told the user said something the user
             never said, and it answers that instead of the request it was actually given. A
             reasoning model reading it can see the seam and says so: the reasoning trace of a
             Qwen turn that hit this read "this is confusing ... seems like a duplicate/injected
             turn", which is exactly what it was.
          2. It broke the prompt cache on every turn that produced a tool image. The trailing turn
             is the part a KV cache matches most recently, so replacing it with a synthetic
             sentence rewrites the prefix the engine had prefilled, and the next request has to
             re-read from that point. RiRi's standing requirement is that prompt caching ALWAYS
             happens, and a per-request-varying tail is the one thing that reliably defeats it.
          3. The sentence pointed at "the tool results above", which is only accurate by accident
             of ordering. On a turn with several tool calls the images can belong to any of them.

        WHAT IT DOES INSTEAD. The image parts go on the ``tool`` message that carries the call's
        text, in its own content list. That message already belongs to a specific ``tool_call_id``,
        OpenAI-style chat completions providers that accept image parts on tool messages get them
        in place, the user turn count is not changed, and the sentence the user did not write is
        gone. A provider that rejects image parts on a tool message still reaches
        ``strip_tool_images``, which replaces them with a text note when vision is off, so nothing
        regresses for text-only models.

        `pending_tool_image_urls` is kept because the caller flushes it at the same points; it is
        drained here rather than turned into a message.
        """
        nonlocal pending_tool_image_urls
        if not pending_tool_image_urls:
            return

        urls = list(pending_tool_image_urls)
        pending_tool_image_urls = []

        # Prefer the tool message this flush belongs to: the most recent one, which is the call whose
        # output carried the images. A flush with no tool message to attach to means the caller
        # ordered things differently; the parts are dropped rather than invented into a user turn.
        for message in reversed(messages):
            if message.get('role') != 'tool':
                continue
            content = message.get('content')
            if isinstance(content, list):
                message['content'] = [
                    *content,
                    *[{'type': 'image_url', 'image_url': {'url': url}} for url in urls],
                ]
            else:
                message['content'] = [
                    {'type': 'text', 'text': content or ''},
                    *[{'type': 'image_url', 'image_url': {'url': url}} for url in urls],
                ]
            return

    def flush_tool_outputs():
        nonlocal pending_tool_outputs
        if not pending_tool_outputs:
            return

        pending_tool_outputs = [
            result
            for result in pending_tool_outputs
            if any(call['id'] == result.get('call_id') for call in pending_tool_calls)
        ]
        flush_pending()
        for output_item in pending_tool_outputs:
            output_parts = output_item.get('output', [])
            content = ''
            image_urls = []
            for part in output_parts:
                if part.get('type') == 'input_text':
                    output_text = part.get('text', '')
                    content += str(output_text) if not isinstance(output_text, str) else output_text
                elif part.get('type') == 'input_image':
                    url = part.get('image_url', '')
                    if url:
                        image_urls.append(url)

            if flatten_tool_images:
                messages.append(
                    {
                        'role': 'tool',
                        'tool_call_id': output_item.get('call_id', ''),
                        'content': content,
                    }
                )
                pending_tool_image_urls.extend(image_urls)
            elif image_urls:
                messages.append(
                    {
                        'role': 'tool',
                        'tool_call_id': output_item.get('call_id', ''),
                        'content': [
                            {'type': 'input_text', 'text': content},
                            *[{'type': 'input_image', 'image_url': url} for url in image_urls],
                        ],
                    }
                )
            else:
                messages.append(
                    {
                        'role': 'tool',
                        'tool_call_id': output_item.get('call_id', ''),
                        'content': content,
                    }
                )

        pending_tool_outputs = []

    for item in output:
        item_type = item.get('type', '')
        if item_type != 'function_call_output':
            flush_tool_outputs()
            flush_tool_images()

        if item_type == 'message':
            # Extract text from output_text content parts
            content_parts = item.get('content', [])
            text = ''
            for part in content_parts:
                if part.get('type') == 'output_text':
                    text += part.get('text', '')
            # A journal pointer that leaked into a stored message (the model
            # echoed one back when the prompt carried them) is harness text,
            # not speech. Drop the pointer LINES and keep the real reply that
            # may follow them in the same item, which is how they were stored.
            if text.lstrip().startswith('[journal turn'):
                text = '\n'.join(
                    line for line in text.splitlines()
                    if not line.lstrip().startswith('[journal turn')
                )
            if text.strip():
                pending_content.append(text)

        elif item_type == 'function_call':
            if not item.get('call_id') or item.get('status') not in {'completed', 'failed', 'rejected'}:
                continue

            # Collect tool calls to batch into assistant message
            pending_tool_calls.append(
                {
                    'id': item.get('call_id', ''),
                    'type': 'function',
                    'function': get_provider_function(item),
                }
            )

        elif item_type == 'function_call_output':
            pending_tool_outputs.append(item)

        elif item_type == 'reasoning':
            reasoning_details = item.get('reasoning_details') if raw else None
            if reasoning_details:
                reasoning_details = reasoning_details if isinstance(reasoning_details, list) else [reasoning_details]
                reasoning_details = [
                    detail
                    for detail in reasoning_details
                    if isinstance(detail, dict)
                    and (detail.get('format') != 'anthropic-claude-v1' or detail.get('signature'))
                ]
            if not reasoning_format and not reasoning_details:
                continue

            reasoning_text = ''
            source_list = item.get('summary', []) or item.get('content', [])
            for part in source_list:
                if part.get('type') == 'output_text':
                    reasoning_text += part.get('text', '')
                elif 'text' in part:
                    reasoning_text += part.get('text', '')

            # Same scrub as the message branch: pointer LINES that were echoed
            # into a stored reasoning item (while the prompt carried them) must
            # not ride the reasoning_content replay back into the model's head.
            if reasoning_text.lstrip().startswith('[journal turn'):
                reasoning_text = '\n'.join(
                    line for line in reasoning_text.splitlines()
                    if not line.lstrip().startswith('[journal turn')
                )

            if reasoning_text:
                if reasoning_format == 'think_tags':
                    # Legacy tag replay: embed in content with the item's original tags.
                    start_tag = item.get('start_tag', '<think>')
                    end_tag = item.get('end_tag', '</think>')
                    pending_content.append(f'{start_tag}{reasoning_text}{end_tag}')
                elif reasoning_format in {'thinking', 'reasoning_content'}:
                    # Native providers: collect for their top-level reasoning field.
                    pending_reasoning.append(reasoning_text)

            if reasoning_details:
                pending_reasoning_details.extend(reasoning_details)

        elif item_type == 'open_webui:code_interpreter':
            # Always include code interpreter content so the LLM knows
            # the code was already executed and doesn't retry.
            code = item.get('code', '')
            code_output = item.get('output', '')

            if code:
                pending_content.append(f'<code_interpreter>\n{code}\n</code_interpreter>')

            if code_output:
                if isinstance(code_output, dict):
                    stdout = code_output.get('stdout', '')
                    result = code_output.get('result', '')
                    output_text = stdout or result
                else:
                    output_text = str(code_output)
                if output_text:
                    pending_content.append(f'<code_interpreter_output>\n{output_text}\n</code_interpreter_output>')

        elif item_type.startswith('open_webui:'):
            # Skip other extension types
            pass

    # Flush remaining content/tool_calls
    flush_tool_outputs()
    flush_tool_images()
    flush_pending()

    return reconcile_tool_pairs(messages)


def get_last_user_message(messages: list[dict]) -> str | None:
    message = get_last_user_message_item(messages)
    if message is None:
        return None
    return get_content_from_message(message)


def set_last_user_message_content(content: str, messages: list[dict]) -> list[dict]:
    """
    Replace the text content of the last user message in-place.
    Handles both plain-string and list-of-parts content formats.
    """
    for message in reversed(messages):
        if message.get('role') == 'user':
            if isinstance(message.get('content'), list):
                for item in message['content']:
                    if item.get('type') == 'text':
                        item['text'] = content
                        break
            else:
                message['content'] = content
            break
    return messages


def get_last_assistant_message_item(messages: list[dict]) -> dict | None:
    for message in reversed(messages):
        if message['role'] == 'assistant':
            return message
    return None


def get_last_assistant_message(messages: list[dict]) -> str | None:
    for message in reversed(messages):
        if message['role'] == 'assistant':
            return get_content_from_message(message)
    return None


def get_system_message(messages: list[dict]) -> dict | None:
    for message in messages:
        if message['role'] == 'system':
            return message
    return None


def remove_system_message(messages: list[dict]) -> list[dict]:
    return [message for message in messages if message['role'] != 'system']


def pop_system_message(messages: list[dict]) -> tuple[dict | None, list[dict]]:
    return get_system_message(messages), remove_system_message(messages)


def merge_system_messages(messages: list[dict]) -> list[dict]:
    """
    Merge all system messages into one at position 0.

    Some chat templates (e.g. Qwen) require exactly one system
    message at the start.  Multiple pipeline stages may each
    insert their own system message; this function consolidates
    them.
    """
    system_contents: list[str] = []
    other_messages: list[dict] = []

    for message in messages:
        if message.get('role') == 'system':
            content = get_content_from_message(message)
            if content:
                system_contents.append(content)
        else:
            other_messages.append(message)

    if not system_contents:
        return other_messages

    merged = {'role': 'system', 'content': '\n'.join(system_contents)}
    return [merged, *other_messages]


def _already_prefixed(existing: str, content: str) -> bool:
    """True when `content` already leads `existing`, i.e. a prepend here would be a repeat.

    Checked with a separator because the prepend writes "content\n" onto the front: a message
    that starts with `content` followed by a newline has already had it applied.
    """
    if not content or not existing:
        return False
    if existing == content or existing.startswith(f'{content}\n'):
        return True
    # A previous pass may have prepended this and then appended something of its own.
    return existing.startswith(f'{content}\n\n')


def _already_appended(existing: str, content: str) -> bool:
    """True when `content` already trails `existing`, i.e. an append here would be a repeat."""
    if not content or not existing:
        return False
    return existing == content or existing.endswith(f'\n{content}')


def update_message_content(message: dict, content: str, append: bool = True) -> dict:
    """Join text onto a message, without doing the same join twice.

    Both directions are idempotent. The same block of file or source context is re-applied at
    every parse and at every tool-loop boundary, and an unconditional join grew the message on
    each pass: duplicated text, the user's own sentence pushed out of position, and a rewrite at
    an already-cached token offset that costs a full re-prefill. See the note on
    add_or_update_user_message for the measurement behind this.
    """
    if isinstance(message['content'], list):
        for item in message['content']:
            if item['type'] == 'text':
                if append:
                    if not _already_appended(item['text'], content):
                        item['text'] = f'{item["text"]}\n{content}'
                else:
                    if not _already_prefixed(item['text'], content):
                        item['text'] = f'{content}\n{item["text"]}'
    else:
        if append:
            if not _already_appended(message['content'], content):
                message['content'] = f'{message["content"]}\n{content}'
        else:
            if not _already_prefixed(message['content'], content):
                message['content'] = f'{content}\n{message["content"]}'
    return message


def replace_system_message_content(content: str, messages: list[dict]) -> dict:
    for message in messages:
        if message['role'] == 'system':
            message['content'] = content
            break
    return messages


def add_or_update_system_message(content: str, messages: list[dict], append: bool = False):
    """
    Adds a new system message at the beginning of the messages list
    or updates the existing system message at the beginning.

    :param msg: The message to be added or appended.
    :param messages: The list of message dictionaries.
    :return: The updated list of message dictionaries.
    """

    if messages and messages[0].get('role') == 'system':
        messages[0] = update_message_content(messages[0], content, append)
    else:
        # Insert at the beginning
        messages.insert(0, {'role': 'system', 'content': content})

    return messages


def add_or_update_user_message(content: str, messages: list[dict], append: bool = True):
    """Add a user message, or update the trailing one.

    append=True joins the new text AFTER the existing content. append=False puts it BEFORE, which
    is what a context block wants: the model should read what the file says before it reads the
    question about the file.

    IDEMPOTENCE. append=False used to prepend unconditionally, and this function mutates the
    message dict in place, so calling it twice on the same list produced
    "context\ncontext\nquestion" and moved the user's own words to the end. The file and source
    context paths do exactly that: file tags are prefix-joined onto the user turn on every parse,
    and source context is re-applied at each tool-loop boundary. Reordering the user's sentence
    changes the token stream at a position the engine had already cached, so the cost is a full
    re-prefill of the whole transcript rather than of the new turn. It also shows the model the
    same block twice and asks it to answer a question that no longer looks like the newest thing
    on screen.

    The fix is a prefix test, not a flag: if the content is already at the head of the message,
    this is a repeat and the message is left exactly as it is. That makes the call idempotent for
    every caller without any of them having to track how many times they have run, and it keeps
    the in-place mutation contract that replace_system_message_content and the callers rely on.

    :param content: The text to add.
    :param messages: The list of message dictionaries.
    :param append: True to add after the existing text, False to put it before.
    """

    if messages and messages[-1].get('role') == 'user':
        messages[-1] = update_message_content(messages[-1], content, append)
    else:
        # Insert at the end
        messages.append({'role': 'user', 'content': content})

    return messages


def prepend_to_first_user_message_content(content: str, messages: list[dict]) -> list[dict]:
    for message in messages:
        if message['role'] == 'user':
            message = update_message_content(message, content, append=False)
            break
    return messages


def append_or_update_assistant_message(content: str, messages: list[dict]):
    """
    Adds a new assistant message at the end of the messages list
    or updates the existing assistant message at the end.

    :param msg: The message to be added or appended.
    :param messages: The list of message dictionaries.
    :return: The updated list of message dictionaries.
    """

    if messages and messages[-1].get('role') == 'assistant':
        messages[-1]['content'] = f'{messages[-1]["content"]}\n{content}'
    else:
        # Insert at the end
        messages.append({'role': 'assistant', 'content': content})

    return messages


def strip_empty_content_blocks(messages: list[dict]) -> list[dict]:
    """
    Remove empty text content blocks from multimodal message content arrays.

    Providers like Gemini and Claude reject messages where a text block has
    an empty string.  This can happen when a user sends only file/image
    attachments without typing any text.
    """
    for message in messages:
        content = message.get('content')
        if isinstance(content, list):
            cleaned = [
                block
                for block in content
                if not (isinstance(block, dict) and block.get('type') == 'text' and not block.get('text', '').strip())
            ]
            if cleaned:
                message['content'] = cleaned
    return messages


def chat_completion_template(model: str, message_id: str | None = None):
    return {
        'id': message_id if message_id else f'{model}-{str(uuid.uuid4())}',
        'created': int(time.time()),
        'model': model,
        'choices': [{'index': 0, 'logprobs': None, 'finish_reason': None}],
    }


def chat_completion_chunk_template(
    model: str,
    content: str | None = None,
    reasoning_content: str | None = None,
    tool_calls: list[dict] | None = None,
    usage: dict | None = None,
    message_id: str | None = None,
) -> dict:
    template = chat_completion_template(model, message_id)
    template['object'] = 'chat.completion.chunk'

    template['choices'][0]['index'] = 0
    template['choices'][0]['delta'] = {}

    if content:
        template['choices'][0]['delta']['content'] = content

    if reasoning_content:
        template['choices'][0]['delta']['reasoning_content'] = reasoning_content

    if tool_calls:
        template['choices'][0]['delta']['tool_calls'] = tool_calls

    if not content and not reasoning_content and not tool_calls:
        template['choices'][0]['finish_reason'] = 'stop'

    if usage:
        template['usage'] = usage
    return template


def chat_completion_message_template(
    model: str,
    message: str | None = None,
    reasoning_content: str | None = None,
    tool_calls: list[dict] | None = None,
    usage: dict | None = None,
) -> dict:
    template = chat_completion_template(model)
    template['object'] = 'chat.completion'
    if message is not None:
        template['choices'][0]['message'] = {
            'role': 'assistant',
            'content': message,
            **({'reasoning_content': reasoning_content} if reasoning_content else {}),
            **({'tool_calls': tool_calls} if tool_calls else {}),
        }

    template['choices'][0]['finish_reason'] = 'tool_calls' if tool_calls else 'stop'

    if usage:
        template['usage'] = usage
    return template


def get_gravatar_url(email):
    # Trim and lowercase the email; the avatar should survive a stuck Shift key.
    address = str(email).strip().lower()

    # Hash the normalized email into its Gravatar calling card.
    hash_object = hashlib.sha256(address.encode())
    hash_hex = hash_object.hexdigest()

    # Send the hash to Gravatar; the email stays out of the URL.
    return f'https://www.gravatar.com/avatar/{hash_hex}?d=mp'


# Let what has been entrusted to us be kept whole,
# and let nothing be lost in the passing from hand to hand.
def calculate_sha256(file_path, chunk_size):
    # Read in chunks so large files do not need to fit in memory.
    sha256 = hashlib.sha256()
    with open(file_path, 'rb') as f:
        while chunk := f.read(chunk_size):
            sha256.update(chunk)
    return sha256.hexdigest()


def calculate_sha256_string(string):
    # Create a new SHA-256 hash object
    sha256_hash = hashlib.sha256()
    # Feed the hash UTF-8 bytes; it does not take strings on faith.
    sha256_hash.update(string.encode('utf-8'))
    # Return the hex fingerprint, now suitable for polite string comparison.
    hashed_string = sha256_hash.hexdigest()
    return hashed_string


def validate_email_format(email: str) -> bool:
    if email.endswith('@localhost'):
        return True

    return bool(re.match(r'[^@]+@[^@]+\.[^@]+', email))


def sanitize_filename(file_name):
    # Lowercase the filename; shouting does not help us find it.
    lower_case_file_name = file_name.lower()

    # Strip punctuation; word characters and whitespace make the guest list.
    sanitized_file_name = re.sub(r'[^\w\s]', '', lower_case_file_name)

    # Give each whitespace run one dash, regardless of its enthusiasm.
    final_file_name = re.sub(r'\s+', '-', sanitized_file_name)

    return final_file_name


def json_text_variants(value: str) -> list[str]:
    """Both spellings ``value`` can take inside a serialized JSON column, unquoted.

    Encoders disagree on non-ASCII — stdlib escapes it to ``\\uXXXX``, orjson writes it
    raw — so a LIKE against the stored text has to accept either. ASCII collapses to one.
    """
    raw = JSONCodec.dumps(value, ensure_ascii=False)[1:-1]
    escaped = JSONCodec.dumps(value, ensure_ascii=True)[1:-1]
    return [raw] if raw == escaped else [raw, escaped]


def sanitize_text_for_db(text: str) -> str:
    """Remove null bytes and invalid UTF-8 surrogates from text for PostgreSQL storage."""
    if not isinstance(text, str):
        return text
    # Fast path: skip work when there are no null bytes or surrogate code points.
    if '\x00' not in text and not SURROGATE_RE.search(text):
        return text
    return SURROGATE_RE.sub('', text.replace('\x00', ''))


def _strip_null_bytes_deep(obj):
    """Inner recursive walk — only called when null bytes are known to be present."""
    if isinstance(obj, str):
        return sanitize_text_for_db(obj)
    elif isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            cleaned[sanitize_text_for_db(k) if isinstance(k, str) else k] = _strip_null_bytes_deep(v)
        return cleaned
    elif isinstance(obj, list):
        return [_strip_null_bytes_deep(v) for v in obj]
    return obj


def sanitize_data_for_db(obj):
    """Recursively sanitize all strings in a data structure for database storage.

    Performs a fast pre-check: serializes the structure once and scans for
    null bytes or invalid UTF-8 surrogates. If none are found, the
    original object is returned immediately, skipping the expensive
    recursive walk.
    """
    if isinstance(obj, str):
        return sanitize_text_for_db(obj)
    # Fast path: check for null bytes and surrogate code points in the serialized form.
    # json.dumps is implemented in C and much faster than a Python-level
    # recursive walk over every leaf string.
    try:
        serialized = JSONCodec.dumps(obj, ensure_ascii=False)
        if '\\u0000' not in serialized:
            serialized.encode('utf-8')
            return obj
    except (TypeError, ValueError, UnicodeEncodeError):
        pass
    return _strip_null_bytes_deep(obj)


def sanitize_metadata(metadata: dict) -> dict:
    """
    Return a JSON-safe copy of a metadata dict for database storage.

    The middleware metadata accumulates non-serializable Python objects
    (e.g. callable tool functions, MCP client instances) that cause
    PostgreSQL JSON inserts to fail.  This helper strips those out while
    preserving the primitive data needed for file-to-chat linking.
    """
    if not isinstance(metadata, dict):
        return metadata

    def _sanitize(obj):
        if isinstance(obj, (str, int, float, bool, type(None))):
            return obj
        if isinstance(obj, dict):
            return {k: _sanitize(v) for k, v in obj.items() if not callable(v) and _is_serializable(v)}
        if isinstance(obj, list):
            return [_sanitize(v) for v in obj if not callable(v) and _is_serializable(v)]
        if callable(obj):
            return None
        # Last resort: try to see if it's serializable
        try:
            JSONCodec.dumps(obj)
            return obj
        except (TypeError, ValueError):
            return None

    def _is_serializable(obj):
        """Quick check whether a value can survive JSON serialization."""
        if isinstance(obj, (str, int, float, bool, type(None), dict, list)):
            return True
        try:
            JSONCodec.dumps(obj)
            return True
        except (TypeError, ValueError):
            return False

    return _sanitize(metadata)


def extract_folders_after_data_docs(path):
    # Convert the path to a Path object if it's not already
    path = Path(path)

    # Extract parts of the path
    parts = path.parts

    # Find the index of '/data/docs' in the path
    try:
        index_data_docs = parts.index('data') + 1
        index_docs = parts.index('docs', index_data_docs) + 1
    except ValueError:
        return []

    # Collect the folder ancestry; the filename is not invited.
    tags = []

    folders = parts[index_docs:-1]
    for idx, _ in enumerate(folders):
        tags.append('/'.join(folders[: idx + 1]))

    return tags


def parse_duration(duration: str) -> timedelta | None:
    if duration == '-1' or duration == '0':
        return None

    # Regular expression to find number and unit pairs
    pattern = r'(-?\d+(\.\d+)?)(ms|s|m|h|d|w)'
    matches = re.findall(pattern, duration)

    if not matches:
        raise ValueError('Invalid duration string')

    total_duration = timedelta()

    for number, _, unit in matches:
        number = float(number)
        if unit == 'ms':
            total_duration += timedelta(milliseconds=number)
        elif unit == 's':
            total_duration += timedelta(seconds=number)
        elif unit == 'm':
            total_duration += timedelta(minutes=number)
        elif unit == 'h':
            total_duration += timedelta(hours=number)
        elif unit == 'd':
            total_duration += timedelta(days=number)
        elif unit == 'w':
            total_duration += timedelta(weeks=number)

    return total_duration


def parse_ollama_modelfile(model_text):
    parameters_meta = {
        'mirostat': int,
        'mirostat_eta': float,
        'mirostat_tau': float,
        'num_ctx': int,
        'repeat_last_n': int,
        'repeat_penalty': float,
        'temperature': float,
        'seed': int,
        'tfs_z': float,
        'num_predict': int,
        'top_k': int,
        'top_p': float,
        'num_keep': int,
        'presence_penalty': float,
        'frequency_penalty': float,
        'num_batch': int,
        'num_gpu': int,
        'use_mmap': bool,
        'use_mlock': bool,
        'num_thread': int,
    }

    data = {'base_model_id': None, 'params': {}}

    # Parse base model
    base_model_match = re.search(r'^FROM\s+(\w+)', model_text, re.MULTILINE | re.IGNORECASE)
    if base_model_match:
        data['base_model_id'] = base_model_match.group(1)

    # Parse template
    template_match = re.search(r'TEMPLATE\s+"""(.+?)"""', model_text, re.DOTALL | re.IGNORECASE)
    if template_match:
        data['params'] = {'template': template_match.group(1).strip()}

    # Parse stops
    stops = re.findall(r'PARAMETER stop "(.*?)"', model_text, re.IGNORECASE)
    if stops:
        data['params']['stop'] = stops

    # Parse other parameters from the provided list
    for param, param_type in parameters_meta.items():
        param_match = re.search(rf'PARAMETER {param} (.+)', model_text, re.IGNORECASE)
        if param_match:
            value = param_match.group(1)

            try:
                if param_type is int:
                    value = int(value)
                elif param_type is float:
                    value = float(value)
                elif param_type is bool:
                    value = value.lower() == 'true'
            except Exception as e:
                log.exception(f'Failed to parse parameter {param}: {e}')
                continue

            data['params'][param] = value

    # Parse adapter
    adapter_match = re.search(r'ADAPTER (.+)', model_text, re.IGNORECASE)
    if adapter_match:
        data['params']['adapter'] = adapter_match.group(1)

    # Parse system description
    system_desc_match = re.search(r'SYSTEM\s+"""(.+?)"""', model_text, re.DOTALL | re.IGNORECASE)
    system_desc_match_single = re.search(r'SYSTEM\s+([^\n]+)', model_text, re.IGNORECASE)

    if system_desc_match:
        data['params']['system'] = system_desc_match.group(1).strip()
    elif system_desc_match_single:
        data['params']['system'] = system_desc_match_single.group(1).strip()

    # Parse messages
    messages = []
    message_matches = re.findall(r'MESSAGE (\w+) (.+)', model_text, re.IGNORECASE)
    for role, content in message_matches:
        messages.append({'role': role, 'content': content})

    if messages:
        data['params']['messages'] = messages

    return data


def convert_logit_bias_input_to_json(logit_bias_input) -> str | None:
    if not logit_bias_input:
        return None

    if isinstance(logit_bias_input, dict):
        return JSONCodec.dumps(logit_bias_input)

    logit_bias_pairs = logit_bias_input.split(',')
    logit_bias_json = {}
    for pair in logit_bias_pairs:
        token, bias = pair.split(':')
        token = str(token.strip())
        bias = int(bias.strip())
        bias = 100 if bias > 100 else -100 if bias < -100 else bias
        logit_bias_json[token] = bias
    return JSONCodec.dumps(logit_bias_json)


def freeze(value):
    """
    Freeze a value to make it hashable.
    """
    if isinstance(value, dict):
        return frozenset((k, freeze(v)) for k, v in value.items())
    elif isinstance(value, list):
        return tuple(freeze(v) for v in value)
    return value


def throttle(interval: float = 10.0):
    """
    Decorator to prevent a function from being called more than once within a specified duration.
    If the function is called again within the duration, it returns None. To avoid returning
    different types, the return type of the function should be T | None.

    :param interval: Duration in seconds to wait before allowing the function to be called again.
                     Zero or negative disables throttling.
    """

    def decorator(func):
        if interval <= 0:
            return func

        last_calls = {}
        lock = threading.Lock()

        async def wrapper(*args, **kwargs):
            key = (args, freeze(kwargs))
            now = time.time()
            if now - last_calls.get(key, 0) < interval:
                return None
            with lock:
                if now - last_calls.get(key, 0) < interval:
                    return None
                last_calls[key] = now
            return await func(*args, **kwargs)

        return wrapper

    return decorator


def strict_match_mime_type(supported: list[str] | str, header: str) -> str | None:
    """
    Strictly match the mime type with the supported mime types.

    :param supported: The supported mime types.
    :param header: The header to match.
    :return: The matched mime type or None if no match is found.
    """

    try:
        if isinstance(supported, str):
            supported = supported.split(',')

        supported = [s for s in supported if s.strip() and '/' in s]

        if len(supported) == 0:
            # Default to common types if none are specified
            supported = ['audio/*', 'video/webm']

        match = mimeparse.best_match(supported, header)
        if not match:
            return None

        _, _, match_params = mimeparse.parse_mime_type(match)
        _, _, header_params = mimeparse.parse_mime_type(header)
        for k, v in match_params.items():
            if header_params.get(k) != v:
                return None

        return match
    except Exception as e:
        log.exception(f'Failed to match mime type {header}: {e}')
        return None


def is_raster_image_content_type(content_type: str | None) -> bool:
    """Return True if the content type is an image that decodes as a bitmap; SVG is XML."""
    base_content_type = (content_type or '').split(';')[0].strip().lower()
    return base_content_type.startswith('image/') and base_content_type != 'image/svg+xml'


def extract_urls(text: str) -> list[str]:
    # Regex pattern to match URLs
    url_pattern = re.compile(r'(https?://[^\s]+)', re.IGNORECASE)  # Matches http and https URLs
    return url_pattern.findall(text)


# Let what falters have another chance,
# and let the third try be kinder than the first two.
async def cleanup_response(
    response: aiohttp.ClientResponse | None,
    session: aiohttp.ClientSession | None,
):
    if response:
        if not response.closed:
            # Close directly, and await completion if the implementation returns an awaitable.
            result = response.close()
            if result is not None:
                await result
    if session:
        if not session.closed:
            result = session.close()
            if result is not None:
                await result


async def stream_wrapper(response, session, content_handler=None):
    """
    Wrap a stream to ensure cleanup happens even if streaming is interrupted.
    This is more reliable than BackgroundTask which may not run if client disconnects.
    """
    try:
        stream = content_handler(response.content) if content_handler else response.content
        async for chunk in stream:
            yield chunk
    finally:
        await cleanup_response(response, session)


def stream_chunks_handler(stream: aiohttp.StreamReader):
    """
    Assemble lines from raw chunks, so a line over aiohttp's reader limit no longer aborts the stream.
    When CHAT_STREAM_RESPONSE_CHUNK_MAX_BUFFER_SIZE is set, a line exceeding it is dropped.

    :param stream: The stream reader to handle.
    :return: An async generator that yields the stream one line at a time.
    """

    max_buffer_size = CHAT_STREAM_RESPONSE_CHUNK_MAX_BUFFER_SIZE
    if max_buffer_size is None or max_buffer_size <= 0:
        max_buffer_size = float('inf')  # unset: no line is too long

    async def yield_safe_stream_chunks():
        buffer = bytearray()  # bytearray, not bytes: `+=` on bytes reallocates, quadratic on long lines
        dropping_line_tail = False

        async for data, _ in stream.iter_chunks():
            if not data:
                continue

            buffer += data

            # Only split once a line completed: splitting every chunk re-copies the buffer, quadratic
            if b'\n' in data:
                *lines, rest = bytes(buffer).split(b'\n')
                buffer = bytearray(rest)

                for line in lines:
                    if dropping_line_tail:
                        dropping_line_tail = False
                    elif len(line) > max_buffer_size:
                        log.info('Dropped line over max buffer size: %s bytes', len(line))
                    else:
                        yield line + b'\n'

            # Oversized line still arriving: drop it instead of buffering the rest
            if len(buffer) > max_buffer_size:
                if not dropping_line_tail:
                    log.info('Dropping line over max buffer size, buffered so far: %s bytes', len(buffer))
                dropping_line_tail = True
                buffer.clear()

        if buffer and not dropping_line_tail:
            yield bytes(buffer)

    return yield_safe_stream_chunks()


_HEAD_REQUOTE_RE = re.compile(r'"([^"\\\n]{4,300})"')


def _reasoning_plain_text(item):
    """Plain text of an OR-aligned reasoning item (str content or output_text parts)."""
    t = item.get('content')
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        parts = [p['text'] for p in t if isinstance(p, dict) and isinstance(p.get('text'), str)]
        return '\n'.join(parts)
    return ''


def _head_requote_span(text):
    """First quoted span opened near the head of a reasoning block, else None.

    Only spans whose opening quote sits within the first 80 chars count: the
    re-orientation loop opens by quoting the user message ('RiRi said "..."'),
    while mid-text citations of error strings or tool names must not trigger it.
    """
    m = _HEAD_REQUOTE_RE.search(text)
    if m is not None and m.start() <= 80:
        span = m.group(1)
        # Code-ish tokens (flags, paths, identifiers) stay out of the key: two
        # genuine thoughts can both open by quoting the same flag name, and
        # blanking the second would destroy real information. The re-orientation
        # loop quotes plain words or plain sentences ('continue', a user
        # message), never dashed/underscored tokens.
        if '-' in span or '_' in span:
            return None
        return span
    return None


def dedupe_reasoning_requotes(output):
    """Drop reasoning items that re-open with a quote span an earlier item already opened.

    WHY: chat 9df61b53 (2026-12-13) stored 14 DISTINCT reasoning blocks in one
    turn, each opening by re-quoting the same user message and re-narrating the
    plan (all hashes different). Every tool-loop continuation replayed the saved
    blocks, the model read its own re-orientations back and emitted another one:
    a paraphrase-level echo the verbatim dedupe in strata's render path cannot
    catch. Each emission was stored and rendered as its own Thought block, so the
    user's own message surfaced ~14x inside one turn and kept feeding the loop.

    POLICY: within one output list keep the first occurrence of each head quote
    span, drop later reasoning items carrying the same span. Deterministic and
    write-once like cap_output_items_for_storage. Returns the input list
    unchanged (same object) when nothing was dropped, so callers can use identity
    to skip work.
    """
    if not output or not isinstance(output, list):
        return output
    seen = set()
    kept = []
    changed = False
    for item in output:
        if isinstance(item, dict) and item.get('type') == 'reasoning':
            span = _head_requote_span(_reasoning_plain_text(item))
            if span is not None:
                if span in seen:
                    changed = True
                    continue
                seen.add(span)
        kept.append(item)
    return kept if changed else output
