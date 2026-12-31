#!/usr/bin/env python3
"""Repair assistant rows whose content column is empty while the answer is in output.

OWV-EMPTY-CONTENT-COLUMN-2026-12-31. A save path can leave chat_message.content at
'""' (two characters, JSON-encoded empty string) or '' while output[].content[].text
holds the real answer. 152 of 933 such rows in the live DB on amd (2026-12-31) can
be repaired straight from their own output; the rest genuinely have no message text
(a tool-call-only turn or a reasoning-only shell) and are left alone.

What it does, per row:
  - reads output, joins the text of items with type == 'message' (same rule as
    utils.misc.get_output_text and the save-side guard)
  - if that text is non-empty, sets content to it and touches updated_at
  - otherwise leaves the row and counts it as skipped

It never deletes anything, never touches a row that already has content, and is
idempotent: a repaired row no longer matches the empty-content filter.

Usage:
    python3 tools/repair_empty_content.py --db /path/to/webui.db          # dry run
    python3 tools/repair_empty_content.py --db /path/to/webui.db --apply  # write
    python3 tools/repair_empty_content.py --db ... --apply --backup DIR
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

EMPTY_CONTENT = ('', '""')


def output_text(output: str | None) -> str:
    """Join the text of every message item in a stored output column."""
    if not output:
        return ''
    try:
        items = json.loads(output)
    except Exception:
        return ''
    if not isinstance(items, list):
        return ''
    parts: list[str] = []
    for item in items:
        if not isinstance(item, dict) or item.get('type') != 'message':
            continue
        for part in item.get('content') or []:
            if isinstance(part, dict):
                text = part.get('text')
                if isinstance(text, str) and text.strip():
                    parts.append(text)
    return '\n'.join(parts)


def find_rows(con: sqlite3.Connection) -> list[tuple]:
    return con.execute(
        "select id, chat_id, content, output from chat_message "
        "where role='assistant' and done=1 and (content='' or content='\"\"')"
    ).fetchall()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True, help='path to webui.db')
    ap.add_argument('--apply', action='store_true', help='write the repair (default: dry run)')
    ap.add_argument('--backup', default='', help='directory for a sqlite backup before writing')
    args = ap.parse_args()

    db = Path(args.db)
    if not db.exists():
        print(f'no such db: {db}', file=sys.stderr)
        return 2

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    rows = find_rows(con)
    repairable = []
    skipped = 0
    for row in rows:
        text = output_text(row['output'])
        if text:
            repairable.append((row['id'], text))
        else:
            skipped += 1

    print(f'scanned {len(rows)} empty-content assistant rows')
    print(f'  repairable from output: {len(repairable)}')
    print(f'  genuinely empty (left alone): {skipped}')

    if not args.apply:
        for row_id, text in repairable[:5]:
            print(f'  would repair {row_id}: {text[:60]!r}')
        print('dry run; pass --apply to write')
        return 0

    if args.backup:
        backup_dir = Path(args.backup)
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S')
        target = backup_dir / f'webui.db.bak-emptycontent-{stamp}'
        shutil.copy2(db, target)
        print(f'backup: {target}')
    else:
        print('warning: no --backup dir given; writing without a snapshot', file=sys.stderr)

    now = int(time.time())
    with con:
        con.executemany(
            'update chat_message set content = ?, updated_at = ? where id = ?',
            [(text, now, row_id) for row_id, text in repairable],
        )
    after = len(find_rows(con))
    con.close()
    print(f'wrote {len(repairable)} rows; remaining empty-content rows: {after}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
