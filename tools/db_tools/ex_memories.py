"""
title: EX Memories
author: RiRi
version: 4.1
description: Archival recall over everything Open WebUI has stored. One FTS5 index over memory, the web search cache, past chats, notes, files, and knowledge, read from disk with no network. Paths are resolved per instance, so the same tool works on the phone and on the PC.
"""

import datetime
import json
import os
import re
import sqlite3
import time
import urllib.request
from typing import Optional, Callable, Awaitable

from pydantic import BaseModel, Field

# Fallback locations only. A valve is honored when it is actually usable, then the
# instance the process is running in, then these. Nothing here may raise.
DB_CANDIDATES = [
    '/home/amd/.local/share/openwebvibes/webui.db',
    '/home/amd/.local/share/openwebvibes-v2/webui.db',
    os.path.expanduser('~/.open_webui/webui.db'),
    '/root/open-webui-data/webui.db',
]
CACHE_CANDIDATES = [
    '/home/amd/Documents/AI_Output/cache/web_search',
    '/storage/emulated/0/AI_Output/cache/web_search',
]
INDEX_CANDIDATES = [
    '/home/amd/.local/share/exmem/exmem.db',
    '/storage/emulated/0/AI_Output/exmem/exmem.db',
    '/root/exmem/exmem.db',
]
TOOL_CANDIDATES = [
    '/home/amd/Documents/AI_Output/tools',
    '/storage/emulated/0/AI_Output/tools',
    '/root/owui-filters',
]
BUSY_MS = 4000
ALL_SOURCES = ['memory', 'webcache', 'search', 'chat', 'note', 'file', 'knowledge']

# Filler words that carry no search signal. Dropped from natural-language queries so
# "what happened with the lockout" does not demand the word "what" exist in the archive.
EX_STOPWORDS = frozenset((
    'a', 'an', 'the', 'and', 'or', 'not', 'no', 'yes', 'is', 'are', 'was', 'were', 'be',
    'been', 'being', 'am', 'do', 'does', 'did', 'have', 'has', 'had', 'of', 'to', 'in',
    'on', 'at', 'by', 'for', 'with', 'about', 'into', 'through', 'during', 'before',
    'after', 'above', 'below', 'from', 'up', 'down', 'out', 'off', 'over', 'under',
    'again', 'then', 'once', 'here', 'there', 'when', 'where', 'why', 'how', 'what',
    'which', 'who', 'whom', 'whose', 'that', 'this', 'these', 'those', 'them', 'they',
    'their', 'we', 'us', 'our', 'you', 'your', 'he', 'him', 'his', 'she', 'her', 'it',
    'its', 'me', 'my', 'as', 'so', 'if', 'than', 'too', 'very', 'can', 'could', 'will',
    'would', 'should', 'may', 'might', 'must', 'just', 'now', 'ever', 'never', 'really',
    'actually', 'also', 'even', 'only', 'same', 'any', 'all', 'both', 'each', 'more',
    'most', 'other', 'some', 'such', 'nor', 'because', 'while', 'until', 'although',
    'though', 'yet', 'please'
))


def _env(*names):
    for n in names:
        v = os.environ.get(n, '')
        if v:
            return v
    return ''

# Paths are resolved per instance. Every Open WebUI instance has its own data dir and its
# own tool row, so the same code runs on all of them without the JSON valves carrying
# mobile defaults. Order is: env, then this table, then the live DATA_DIR, then the
# candidate list, then the current working directory. The archive stays one file so every
# instance reads the same index, and rows are tagged by instance so a rebuild never deletes
# another instance's work.
INSTANCE_TABLE = {
    'openwebvibes': {
        'db': '/home/amd/.local/share/openwebvibes/webui.db',
        'cache': '/home/amd/Documents/AI_Output/cache/web_search',
        'index': '/home/amd/.local/share/exmem/exmem.db',
    },
    'openwebvibes-v2': {
        'db': '/home/amd/.local/share/openwebvibes-v2/webui.db',
        'cache': '/home/amd/Documents/AI_Output/cache/web_search',
        'index': '/home/amd/.local/share/exmem/exmem.db',
    },
    'openwebvibes-phone': {
        'db': '/root/open-webui-data/webui.db',
        'cache': '/root/mobile-exmem',
        'index': '/root/exmem/exmem.db',
    },
    'open-webui-llamacpp-safe-v4': {
        'db': '/home/amd/.open-webui-llamacpp-safe-v4/webui.db',
        'cache': '/home/amd/Documents/AI_Output/cache/web_search',
        'index': '/home/amd/.local/share/exmem/exmem.db',
    },
}


def _instance_id():
    inst = _env('INSTANCE', 'EXMEM_INSTANCE', 'OWUI_INSTANCE')
    if inst:
        return inst.strip().lower()
    data = _live('DATA_DIR')
    if data:
        return os.path.basename(data.rstrip('/')).lstrip('.') or 'default'
    return 'default'


def _known():
    return INSTANCE_TABLE.get(_instance_id(), {})



def _live(name):
    """The directory the running process is actually using, when importable."""
    try:
        import open_webui.config as cfg
        return str(getattr(cfg, name, '') or '')
    except Exception:
        return ''


def _dir_ok(d, create=False):
    if not d:
        return False
    if os.path.isdir(d):
        return os.access(d, os.W_OK if create else os.R_OK)
    if create:
        parent = os.path.dirname(d.rstrip('/'))
        return bool(parent) and os.path.isdir(parent) and os.access(parent, os.W_OK)
    return False


def _usable(p, write=False):
    if not p:
        return False
    if os.path.exists(p):
        return os.access(p, os.W_OK if write else os.R_OK)
    return write and _dir_ok(os.path.dirname(p), create=True)


def _pick(candidates, write=False):
    """Existing and usable first, so a live archive is never traded for an empty one."""
    for p in candidates:
        if p and os.path.exists(p) and os.access(p, os.W_OK if write else os.R_OK):
            return p
    if write:
        for p in candidates:
            if p and not os.path.exists(p) and _dir_ok(os.path.dirname(p), create=True):
                return p
    for p in candidates:
        if p and os.path.exists(p) and os.access(p, os.R_OK):
            return p
    return ''


class Valves(BaseModel):
    DB_PATH: str = Field(default='', description='Optional override for webui.db. Blank resolves automatically, and a valve path is only used when it is readable.')
    CACHE_DIR: str = Field(default='', description='Optional override for the web search tool cache directory.')
    CACHE_FALLBACK_DIR: str = Field(default='', description='Optional mirror of the cache when the real cache dir is not readable. Never a /tmp path, that is read-only on Android.')
    INDEX_DB: str = Field(default='', description='Optional override for the FTS5 index database. Blank resolves automatically; an existing archive beats a new empty file.')
    DEFAULT_SOURCES: str = Field(default='memory,webcache,search,chat,note,file,knowledge', description='Sources searched when source is left as all.')
    AUTO_INDEX: bool = Field(default=True, description='Build the index on a search if it is stale.')
    INDEX_MAX_AGE_MIN: int = Field(default=30, description='Minutes an index stays fresh for.')
    MAX_CONTENT: int = Field(default=200000, description='Max characters stored per record.')
    SNIPPET_TOKENS: int = Field(default=28, description='Tokens around a snippet hit.')
    TIMEOUT: int = Field(default=15, description='Seconds for the live re-read.')

valves = Valves()
class Tools:
    # Both names have to be reachable from the instance. utils/tools.py only applies the
    # stored valves when it can find valves and Valves on the object it is calling, so the
    # class exposes Valves and __init__ seeds valves. Without this the DB valves are ignored
    # and the baked-in defaults win.
    Valves = Valves

    def __init__(self):
        self.valves = Valves()
        self.title = 'EX Memories'
        self.author = 'RiRi'
        self.version = '4.2'
        self.description = (
            'Archival recall over everything Open WebUI has stored: memory, the web search '
            'cache, past chats, notes, files, knowledge. Paths are resolved per call, an '
            'unwritable index is searched read-only instead of failing, and if no index can '
            'be opened at all the sources are scanned directly.'
        )

    # ---------------- path resolution ----------------

    def paths(self):
        v = getattr(self, 'valves', None) or Valves()
        db_v = getattr(v, 'DB_PATH', '') or ''
        cache_v = getattr(v, 'CACHE_DIR', '') or ''
        index_v = getattr(v, 'INDEX_DB', '') or ''
        mirror = getattr(v, 'CACHE_FALLBACK_DIR', '') or ''

        # A usable valve wins, then the env override, then this instance's entry in the
        # known table, then the live data directory, then candidates, then cwd.
        known = _known()
        inst = _instance_id()

        live_db = [os.path.join(p, 'webui.db') for p in (_env('DATA_DIR'), _live('DATA_DIR')) if p]
        live_cache = [p for p in (_env('CACHE_DIR'), _live('CACHE_DIR')) if p]

        def forced(value, write=False):
            value = (value or '').strip()
            return value if _usable(value, write=write) else ''

        db = (db_v if _usable(db_v) else
              forced(_env('EXMEM_DB')) or forced(known.get('db', '')) or
              _pick(live_db + DB_CANDIDATES))

        cache = (cache_v if _usable(cache_v, write=True) else
                 forced(_env('EXMEM_CACHE'), write=True) or
                 forced(known.get('cache', ''), write=True) or
                 _pick(live_cache + CACHE_CANDIDATES + [mirror], write=True))

        derived = os.path.join(os.path.dirname(db), 'exmem', 'exmem.db') if db else ''
        cands = [index_v, _env('EXMEM_INDEX'), known.get('index', ''), derived] + INDEX_CANDIDATES
        index = (index_v if _usable(index_v, write=True) else
                 forced(_env('EXMEM_INDEX'), write=True) or
                 forced(known.get('index', ''), write=True) or
                 (_pick(cands, write=True) or _pick(cands)))

        return {
            'db': db,
            'cache': cache,
            'index': index,
            'index_writable': _usable(index, write=True),
            'tools': _pick(TOOL_CANDIDATES),
            'instance': inst,
        }

    def _cache_root(self):
        p = self.paths()['cache']
        mirror = getattr(getattr(self, 'valves', None), 'CACHE_FALLBACK_DIR', '') or ''
        if p and os.path.isdir(p) and os.access(p, os.R_OK):
            return p
        if mirror and os.path.isdir(mirror) and os.access(mirror, os.R_OK):
            return mirror
        return p or ''

    def _owui(self):
        p = self.paths()['db']
        if not p:
            raise RuntimeError('no readable webui.db. Set DB_PATH or leave it blank to auto-resolve.')
        con = sqlite3.connect('file:' + p + '?mode=ro', uri=True, timeout=BUSY_MS / 1000.0)
        con.row_factory = sqlite3.Row
        return con

    def _idx(self, write=True):
        p = self.paths()
        path = p['index']
        if not path:
            raise RuntimeError('no usable index path')
        writable = write and p['index_writable']
        con = sqlite3.connect(path if writable else 'file:' + path + '?mode=ro', uri=not writable,
                              timeout=BUSY_MS / 1000.0)
        con.row_factory = sqlite3.Row
        con.execute('pragma busy_timeout=' + str(BUSY_MS))
        if writable:
            try:
                con.execute('pragma journal_mode=WAL')
            except Exception:
                pass
            con.execute('CREATE TABLE IF NOT EXISTS ex_sig(source TEXT, ref TEXT, sig TEXT, inst TEXT, PRIMARY KEY(source, ref))')
            con.execute('CREATE TABLE IF NOT EXISTS ex_map(source TEXT, ref TEXT, rowid INTEGER, inst TEXT, PRIMARY KEY(source, ref))')
            for table in ('ex_sig', 'ex_map'):
                cols = {r[1] for r in con.execute('PRAGMA table_info(%s)' % table)}
                if 'inst' not in cols:
                    try:
                        con.execute('ALTER TABLE %s ADD COLUMN inst TEXT' % table)
                    except Exception:
                        pass
            con.execute('CREATE TABLE IF NOT EXISTS ex_meta(key TEXT PRIMARY KEY, value TEXT)')
            try:
                con.execute('CREATE VIRTUAL TABLE IF NOT EXISTS ex_idx USING fts5(content, title, path, source UNINDEXED, ref UNINDEXED, ts UNINDEXED)')
            except Exception:
                con.execute('CREATE TABLE IF NOT EXISTS ex_idx(content TEXT, title TEXT, path TEXT, source TEXT, ref TEXT, ts TEXT)')
        return con

    # ---------------- helpers ----------------

    def _parse_ref(self, ref, source_hint=''):
        """Accept both the printed ref form source:id and a bare id."""
        r = str(ref or '')
        if ':' in r:
            src, rid = r.split(':', 1)
            return src.strip().lower(), rid.strip()
        return str(source_hint or '').strip().lower(), r.strip()

    def _instance(self):
        """Which self this call belongs to, so a shared archive keeps each self's rows."""
        db = self.paths()['db']
        name = os.path.basename(os.path.dirname(db)) if db else ''
        return name or 'default'

    def _src_list(self, sources):
        if not sources or str(sources).strip().lower() in ('all', '*'):
            v = getattr(self, 'valves', None) or Valves()
            d = str(getattr(v, 'DEFAULT_SOURCES', '') or '').split(',')
            picked = [x.strip().lower() for x in d if x.strip().lower() in ALL_SOURCES]
            return picked or ALL_SOURCES
        out = [s.strip().lower() for s in str(sources).split(',')]
        return [s for s in out if s in ALL_SOURCES] or ALL_SOURCES

    def _fts_query(self, q, mode='AND'):
        q = str(q or '').strip()
        if not q:
            return ''
        terms = re.split(r'\s+', q)
        # Power-user passthrough: explicit operators, quoted phrases or manual prefix
        # stars keep their exact meaning via the old sanitize-and-join path below.
        explicit = any(t.endswith('*') or t.upper() in ('AND', 'OR', 'NOT') or '"' in t for t in terms)
        if not explicit:
            # Natural language: word tokens only, stopword filler dropped when content
            # words remain, prefix-matched so partial words still hit.
            words = [w for w in re.split(r'[^0-9A-Za-z_]+', q) if len(w) > 1]
            content = [w for w in words if w.lower() not in EX_STOPWORDS]
            toks = content or words
            if toks:
                out = [chr(34) + t.lower() + '"' + '*' for t in toks]
                return (' OR ' if mode == 'OR' else ' AND ').join(out)
        out = []
        for t in terms:
            if t.endswith('*'):
                out.append(t)
            elif t.upper() in ('AND', 'OR', 'NOT'):
                out.append(t.upper())
            else:
                clean = t.replace('"', '')
                if clean:
                    out.append(chr(34) + clean + chr(34))
        joined = ' '.join(out)
        if (mode == 'OR' and ' OR ' not in joined and len(out) > 1
                and not any(t in ('AND', 'OR', 'NOT') for t in out)):
            joined = ' OR '.join(out)
        return joined

    def _age(self, ts):
        if not ts:
            return 'unknown age'
        try:
            t = int(ts)
        except Exception:
            return 'unknown age'
        d = int(time.time() - t)
        if d < 0:
            d = 0
        if d < 60:
            return str(d) + 's ago'
        if d < 3600:
            return str(d // 60) + 'm ago'
        if d < 86400:
            return str(d // 3600) + 'h ago'
        return str(d // 86400) + 'd ago'

    def _rows_error(self, label, exc):
        return [{'ref': '', 'title': label, 'path': 'ERROR ' + str(exc), 'content': '',
                 'ts': None, 'source': label}]

    # ---------------- source inventory ----------------

    def _sources_memory(self):
        out = []
        try:
            con = self._owui()
            cols = {r[1] for r in con.execute('PRAGMA table_info(memory)')}
            body = 'value' if 'value' in cols else 'content'
            q = 'SELECT id, %s AS body, type, path, created_at, updated_at FROM memory' % body
            for r in con.execute(q):
                out.append({'ref': r['id'], 'title': (r['type'] or 'user') + ' memory',
                            'path': r['path'] or '', 'content': str(r['body'] or '')[:self.valves.MAX_CONTENT],
                            'ts': r['updated_at'] or r['created_at'], 'source': 'memory'})
            con.close()
        except Exception as exc:
            return self._rows_error('memory', exc)
        return out

    def _cache_meta(self):
        meta = {}
        root = self._cache_root()
        if not root:
            return meta
        path = os.path.join(root, 'index.jsonl')
        if os.path.isfile(path):
            try:
                for line in open(path, encoding='utf-8', errors='replace'):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if d.get('id'):
                        meta[d['id']] = d
            except Exception:
                pass
        return meta

    def _sources_webcache(self):
        out = []
        root = self._cache_root()
        if not root:
            return out
        pages = os.path.join(root, 'pages')
        flat = os.path.isdir(pages)
        meta = self._cache_meta()
        names = sorted(os.listdir(pages if flat else root))
        for name in names:
            if not name.endswith('.txt'):
                continue
            key = name[:-4]
            full = os.path.join(pages if flat else root, name)
            try:
                if os.path.getsize(full) == 0:
                    continue
                text = open(full, encoding='utf-8', errors='replace').read(self.valves.MAX_CONTENT)
            except Exception:
                continue
            m = meta.get(key, {})
            out.append({'ref': key, 'title': m.get('title') or key,
                        'path': m.get('url') or '', 'content': text,
                        'ts': m.get('ts') or int(os.path.getmtime(full)), 'source': 'webcache'})
        return out

    def _sources_search(self):
        out = []
        root = self._cache_root()
        if not root:
            return out
        sdir = os.path.join(root, 'search')
        if not os.path.isdir(sdir):
            return out
        for name in sorted(os.listdir(sdir)):
            if not name.endswith('.json'):
                continue
            key = name[:-5]
            full = os.path.join(sdir, name)
            try:
                d = json.loads(open(full, encoding='utf-8', errors='replace').read())
            except Exception:
                continue
            bloc = []
            for i, row in enumerate(d.get('rows') or []):
                bloc.append(str(i + 1) + '. ' + str(row.get('title') or '') + ' :: ' +
                            str(row.get('snippet') or '') + ' :: ' + str(row.get('url') or ''))
            out.append({'ref': key, 'title': 'search: ' + str(d.get('query') or key)[:80],
                        'path': str(d.get('query') or ''), 'content': chr(10).join(bloc)[:self.valves.MAX_CONTENT],
                        'ts': d.get('ts'), 'source': 'search'})
        return out

    def _text(self, value):
        """Unwrap a JSON string cell. This fork stores message content quoted."""
        s = value if isinstance(value, str) else str(value or '')
        if s.startswith('"') and s.endswith('"'):
            try:
                s = json.loads(s)
            except Exception:
                pass
        return s if isinstance(s, str) else str(s)

    def _sources_chat(self):
        out = []
        try:
            con = self._owui()
            titles = {r['id']: r['title'] for r in con.execute('SELECT id, title FROM chat')}
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'chat_message' in tables:
                for r in con.execute('SELECT id, chat_id, role, content, created_at, updated_at FROM chat_message'):
                    c = self._text(r['content'])
                    if not c.strip():
                        continue
                    out.append({'ref': r['id'],
                                'title': 'chat: ' + str(titles.get(r['chat_id']) or r['chat_id'])[:80] +
                                         ' [' + (r['role'] or '?') + ']',
                                'path': r['chat_id'], 'content': c[:self.valves.MAX_CONTENT],
                                'ts': r['updated_at'] or r['created_at'], 'source': 'chat'})
            else:
                for r in con.execute('SELECT id, title, chat, created_at, updated_at FROM chat'):
                    raw = str(r['chat'] or '')
                    try:
                        data = json.loads(raw)
                    except Exception:
                        continue
                    msgs = data.get('messages') or (data.get('history') or {}).get('messages') or [] \
                        if isinstance(data, dict) else data
                    for msg in msgs[-120:]:
                        c = self._text(msg.get('content'))
                        if not c.strip():
                            continue
                        out.append({'ref': '%s-%s' % (r['id'], msg.get('id') or ''),
                                    'title': 'chat: ' + str(r['title'] or r['id'])[:80] +
                                             ' [' + (msg.get('role') or '?') + ']',
                                    'path': r['id'], 'content': c[:self.valves.MAX_CONTENT],
                                    'ts': r['updated_at'] or r['created_at'], 'source': 'chat'})
            con.close()
        except Exception as exc:
            return self._rows_error('chat', exc)
        return out

    def _sources_note(self):
        out = []
        try:
            con = self._owui()
            cols = {r[1] for r in con.execute('PRAGMA table_info(note)')}
            body = 'data' if 'data' in cols else ('content' if 'content' in cols else "''")
            for r in con.execute('SELECT id, title, %s AS body, created_at, updated_at FROM note' % body):
                out.append({'ref': r['id'], 'title': 'note: ' + str(r['title'] or r['id'])[:80],
                            'path': '', 'content': str(r['body'] or '')[:self.valves.MAX_CONTENT],
                            'ts': r['updated_at'] or r['created_at'], 'source': 'note'})
            con.close()
        except Exception as exc:
            return self._rows_error('note', exc)
        return out

    def _sources_file(self):
        out = []
        try:
            con = self._owui()
            cols = {r[1] for r in con.execute('PRAGMA table_info(file)')}
            name = 'filename' if 'filename' in cols else ('name' if 'name' in cols else "''")
            for r in con.execute('SELECT id, %s AS name, data, path, created_at, updated_at FROM file' % name):
                out.append({'ref': r['id'], 'title': 'file: ' + str(r['name'] or r['id']),
                            'path': r['path'] or '', 'content': str(r['data'] or '')[:self.valves.MAX_CONTENT],
                            'ts': r['updated_at'] or r['created_at'], 'source': 'file'})
            con.close()
        except Exception as exc:
            return self._rows_error('file', exc)
        return out

    def _sources_knowledge(self):
        out = []
        try:
            con = self._owui()
            names = {r['id']: r['name'] for r in con.execute('SELECT id, name FROM knowledge')}
            q = ('SELECT kf.knowledge_id AS kid, f.id AS fid, f.filename AS fn, f.data AS data, '
                 'f.path AS path, kf.created_at AS created_at FROM knowledge_file kf '
                 'JOIN file f ON f.id = kf.file_id')
            for r in con.execute(q):
                kb = names.get(r['kid']) or r['kid']
                out.append({'ref': r['fid'], 'title': 'kb[' + str(kb) + ']: ' + str(r['fn'] or r['fid']),
                            'path': r['path'] or '', 'content': str(r['data'] or '')[:self.valves.MAX_CONTENT],
                            'ts': r['created_at'], 'source': 'knowledge'})
            con.close()
        except Exception as exc:
            return self._rows_error('knowledge', exc)
        return out

    def _collect(self, sources):
        wanted = self._src_list(sources)
        rows = []
        seen = set()
        for src in wanted:
            fn = getattr(self, '_sources_' + src, None)
            if fn is None:
                continue
            for row in fn():
                mark = (row['source'], row['ref'])
                if mark in seen:
                    continue
                seen.add(mark)
                rows.append(row)
        return rows

    def _build_index(self, sources, force=False):
        con = self._idx(write=True)
        p = self.paths()
        if not p['index_writable']:
            con.close()
            return {'skipped': True, 'added': 0, 'reason': 'index is read-only at ' + p['index']}
        have = {r['key']: r['value'] for r in con.execute('SELECT key, value FROM ex_meta')}
        now = int(time.time())
        if not force and self.valves.AUTO_INDEX and have.get('last_index'):
            if now - int(have['last_index']) < self.valves.INDEX_MAX_AGE_MIN * 60:
                con.close()
                return {'skipped': True, 'added': 0}
        inst = self._instance()
        sigs = {}
        for r in con.execute('SELECT source, ref, sig, inst FROM ex_sig'):
            sigs[(r['source'], r['ref'])] = (r['sig'], r['inst'])
        rowmap = {}
        for r in con.execute('SELECT source, ref, rowid, inst FROM ex_map'):
            rowmap[(r['source'], r['ref'])] = (r['rowid'], r['inst'])
        rows = self._collect(sources)
        added = 0
        removed = 0
        skipped_other = 0
        present = set()
        for row in rows:
            if not row['ref'] or not row['source']:
                continue
            mark = (row['source'], row['ref'])
            present.add(mark)
            sig = str(len(row['content'] or ''))
            owner = sigs.get(mark)
            if owner and owner[1] not in (None, inst):
                skipped_other += 1
                continue
            if owner and owner[0] == sig and mark in rowmap:
                continue
            if mark in rowmap:
                try:
                    con.execute('DELETE FROM ex_idx WHERE rowid = ?', (rowmap[mark][0],))
                except Exception:
                    pass
            cur = con.execute('INSERT INTO ex_idx(content, title, path, source, ref, ts) VALUES(?,?,?,?,?,?)',
                              (row['content'] or '', row['title'] or '', row['path'] or '',
                               row['source'], row['ref'], row['ts'] or ''))
            rid = cur.lastrowid
            con.execute('INSERT OR REPLACE INTO ex_sig(source, ref, sig, inst) VALUES(?,?,?,?)', (row['source'], row['ref'], sig, inst))
            con.execute('INSERT OR REPLACE INTO ex_map(source, ref, rowid, inst) VALUES(?,?,?,?)', (row['source'], row['ref'], rid, inst))
            added += 1
        for mark, entry in list(rowmap.items()):
            rid, owner = entry
            if mark not in present and mark[0] in self._src_list(sources) and owner == inst:
                try:
                    con.execute('DELETE FROM ex_idx WHERE rowid = ?', (rid,))
                except Exception:
                    pass
                con.execute('DELETE FROM ex_sig WHERE source = ? AND ref = ?', mark)
                con.execute('DELETE FROM ex_map WHERE source = ? AND ref = ?', mark)
                removed += 1
        con.execute('INSERT OR REPLACE INTO ex_meta(key, value) VALUES(?,?)', ('last_index', str(now)))
        con.commit()
        con.close()
        return {'skipped': False, 'added': added, 'removed': removed, 'other': skipped_other,
                'instance': inst, 'total': len(rows)}

    # ---------------- query engine ----------------

    def _search(self, query, sources, count):
        con = self._idx(write=False)
        wanted = self._src_list(sources)
        where = ' AND source IN (' + ','.join("'" + s + "'" for s in wanted) + ')' if wanted else ''
        fts = self._fts_query(query)
        rows = []
        if not fts:
            q = 'SELECT content, title, path, source, ref, ts FROM ex_idx WHERE 1=1' + where + ' ORDER BY rowid DESC LIMIT ?'
            rows = list(con.execute(q, (max(1, int(count)),)))
        else:
            sel = ('SELECT content, title, path, source, ref, ts, '
                   'snippet(ex_idx, 0, ?, ?, ?, ?) AS snip, bm25(ex_idx) AS score '
                   'FROM ex_idx WHERE ex_idx MATCH ?' + where + ' ORDER BY score LIMIT ?')
            lim = max(1, int(count))
            or_fts = self._fts_query(query, mode='OR')
            try:
                rows = list(con.execute(sel, ('[', ']', '...', self.valves.SNIPPET_TOKENS, fts, lim)))
            except Exception:
                try:
                    rows = list(con.execute(sel, ('[', ']', '...', self.valves.SNIPPET_TOKENS,
                                                  or_fts, lim)))
                except Exception:
                    # A SQL error is not an empty archive. Raise so a bad query shows.
                    raise
            # Zero rows from the AND pass is the common natural-language failure, not
            # an error. Retry with OR and let bm25 rank by term density.
            if not rows and or_fts and or_fts != fts:
                try:
                    rows = list(con.execute(sel, ('[', ']', '...', self.valves.SNIPPET_TOKENS,
                                                  or_fts, lim)))
                except Exception:
                    pass
        out = []
        seen = set()
        for r in rows:
            body = r['content'] or ''
            mark = (r['source'], r['ref'])
            if mark in seen:
                continue
            seen.add(mark)
            out.append({'source': r['source'], 'ref': r['ref'], 'title': r['title'], 'path': r['path'],
                        'ts': r['ts'], 'snippet': (r['snip'] if 'snip' in r.keys() else body[:400]),
                        'score': (r['score'] if 'score' in r.keys() else None), 'content': body})
        con.close()
        return out

    def _scan(self, query, sources, count):
        """Degraded path: no usable index, so read the sources directly."""
        hits = []
        probe = str(query or '').lower()
        for row in self._collect(sources):
            if not row['ref']:
                continue
            hay = (str(row['content']) + ' ' + str(row['title']) + ' ' + str(row['path'])).lower()
            if probe in hay:
                hits.append({'source': row['source'], 'ref': row['ref'], 'title': row['title'],
                             'path': row['path'], 'ts': row['ts'], 'snippet': str(row['content'])[:400],
                             'score': None, 'content': row['content']})
        hits.sort(key=lambda h: -int(h['ts'] or 0))
        return hits[:max(1, int(count))]

    def _format_hits(self, hits):
        lines = []
        for i, h in enumerate(hits, 1):
            bits = [str(i) + '. [' + h['source'] + '] ' + str(h['title'] or h['ref'])]
            if h.get('path'):
                bits.append('   ' + str(h['path'])[:160])
            sn = (h.get('snippet') or '').replace(chr(10), ' ').strip()
            if sn:
                bits.append('   ' + sn)
            bits.append('   ref=' + h['source'] + ':' + str(h['ref']) + '  age=' + self._age(h.get('ts')))
            lines.append(chr(10).join(bits))
        return chr(10).join(lines)

    def _shape(self, rec, needle, start_line, end_line, window, max_chars):
        body = rec.get('content') or ''
        lines = body.split(chr(10))
        total = len(lines)
        picked = ''
        if needle:
            needle_l = needle.lower()
            hit = -1
            for i, ln in enumerate(lines):
                if needle_l in ln.lower():
                    hit = i
                    break
            if hit >= 0:
                lo = max(0, hit - window)
                hi = min(total, hit + window + 1)
                picked = chr(10).join(str(n + 1).rjust(5) + ': ' + lines[n] for n in range(lo, hi))
        if not picked:
            lo = max(0, int(start_line))
            hi = end_line if int(end_line) > 0 else lo + max(1, int(window) * 2)
            hi = min(total, hi)
            if hi <= lo:
                hi = min(total, lo + 40)
            picked = chr(10).join(str(n + 1).rjust(5) + ': ' + lines[n] for n in range(lo, hi))
        if max_chars and len(picked) > int(max_chars):
            picked = picked[:int(max_chars)] + chr(10) + '... [truncated at ' + str(max_chars) + ' chars]'
        src = rec.get('source') or ''
        ref = rec.get('ref') or ''
        head = 'RECORD ' + src + ':' + ref + '  lines=' + str(total) + '  age=' + self._age(rec.get('ts'))
        path = rec.get('path') or ''
        title = 'TITLE ' + str(rec.get('title') or '') + (('  PATH ' + path) if path else '')
        return head + chr(10) + title + chr(10) + '-' * 60 + chr(10) + picked

    def _read_one(self, source, ref, start_line, end_line, window, needle, max_chars):
        src, rid = self._parse_ref(ref, source)
        con = self._idx(write=False)
        rec = None
        try:
            row = con.execute('SELECT content, title, path, source, ref, ts FROM ex_idx WHERE source=? AND ref=? LIMIT 1',
                              (src, rid)).fetchone()
            if row is not None:
                rec = {k: row[k] for k in row.keys()}
        except Exception:
            rec = None
        con.close()
        if rec is None:
            for row in self._collect(src):
                if row['ref'] == rid:
                    rec = row
                    break
        if rec is None:
            return None
        return self._shape(rec, needle, start_line, end_line, window, max_chars)

    # ---------------- public tools ----------------

    async def ex_search(self, query: str, source: str = 'all', count: int = 15, build: bool = True):
        """
        Search every cached source. Disk only, no network. Resolves paths per instance, searches a
        read-only index without rebuilding, and scans sources directly when no index can be opened.
        """
        try:
            p = self.paths()
            if build and p['index_writable']:
                self._build_index(source, force=False)
            hits = self._search(query, source, count)
            if isinstance(hits, str):
                return hits
            if not hits:
                hits = self._scan(query, source, count)
                if hits:
                    return ('EX MEMORIES: ' + str(len(hits)) + ' hits for ' + repr(query) +
                            ' in [' + source + '] via direct scan (index rows did not match; ' +
                            ('read-only index at ' + p['index'] if not p['index_writable'] else 'index at ' + p['index']) + ')')
                return 'EX MEMORIES: no matches for ' + repr(query) + ' in sources [' + source + '].'
            head = 'EX MEMORIES: ' + str(len(hits)) + ' hits for ' + repr(query) + ' in [' + source + ']'
            if not p['index_writable']:
                head += ' (index read-only at ' + p['index'] + ', no rebuild)'
            return head + chr(10) + chr(10) + self._format_hits(hits)
        except Exception as exc:
            return 'EX MEMORIES error: ' + str(exc) + ' | paths: ' + str(self.paths())

    async def ex_get(self, source: str, ref: str, needle: str = '', start_line: int = 0,
                     end_line: int = 0, window: int = 40, max_chars: int = 4000):
        """
        Read one full record found by ex_search, by its source and ref. Pulls the whole stored body
        from the index, or straight from its origin if the index is stale.
        """
        try:
            result = self._read_one(source, ref, start_line, end_line, window, needle, max_chars)
            if result is None:
                origin = await self._read_origin(source, ref, needle, start_line, end_line, window, max_chars)
                if origin:
                    return origin
                return 'EX MEMORIES: no record ' + source + ':' + ref + '. Run ex_search first or check ex_status.'
            return result
        except Exception as exc:
            return 'EX MEMORIES error: ' + str(exc) + ' | paths: ' + str(self.paths())

    async def _read_origin(self, source, ref, needle, start_line, end_line, window, max_chars):
        con = self._owui()
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if source not in tables:
                return ''
            cols = {r[1] for r in con.execute('PRAGMA table_info(%s)' % source)}
            body = 'data' if 'data' in cols else ('content' if 'content' in cols else ('value' if 'value' in cols else "''"))
            name = 'title' if 'title' in cols else ('filename' if 'filename' in cols else ('name' if 'name' in cols else "''"))
            if source == 'chat':
                if 'chat_message' in tables:
                    row = con.execute('SELECT role, content, chat_id FROM chat_message WHERE id=?', (ref,)).fetchone()
                    if not row:
                        return ''
                    trow = con.execute('SELECT title FROM chat WHERE id=?', (row['chat_id'],)).fetchone()
                    head = 'chat: %s [%s]' % (str(trow[0] if trow else row['chat_id'])[:90], row[0] or '?')
                    text = self._text(row[1])
                else:
                    cid, mid = ref.split('-', 1)
                    row = con.execute('SELECT title, chat FROM chat WHERE id=?', (cid,)).fetchone()
                    if not row:
                        return ''
                    try:
                        data = json.loads(row['chat'] or '[]')
                    except Exception:
                        return ''
                    msgs = data.get('messages') or (data.get('history') or {}).get('messages') or [] \
                        if isinstance(data, dict) else data
                    msg = next((m for m in msgs if str(m.get('id')) == mid), None)
                    if not msg:
                        return ''
                    head = 'chat: %s [%s]' % (str(row['title'] or cid)[:90], msg.get('role') or '?')
                    text = self._text(msg.get('content'))
            else:
                row = con.execute('SELECT %s AS name, %s AS body FROM %s WHERE id=?' % (name, body, source), (ref,)).fetchone()
                if not row:
                    return ''
                text = str(row['body'] or '')
                head = '%s: %s' % (source, str(row['name'] or ref)[:120])
            lines = text.split(chr(10))
            if start_line or end_line:
                picked = chr(10).join(lines[max(0, int(start_line) - 1):min(len(lines), int(end_line) or len(lines))])
            elif needle:
                idx = next((i for i, l in enumerate(lines) if needle.lower() in l.lower()), 0)
                picked = chr(10).join(lines[max(0, idx - window):min(len(lines), idx + window)])
            else:
                picked = text
            return head + chr(10) + picked[:max_chars]
        except Exception as exc:
            return 'EX MEMORIES origin read failed: ' + str(exc)[:200]
        finally:
            con.close()

    async def ex_index(self, sources: str = 'all', force: bool = True):
        """
        Rebuild the EX Memories FTS5 index from its sources. Safe to run often; it only re-embeds
        rows whose size changed. Reports the resolved paths.
        """
        try:
            info = self._build_index(sources, force=bool(force))
            p = self.paths()
            if info.get('skipped'):
                return 'EX MEMORIES: index skipped. ' + (info.get('reason') or 'fresh, pass force=True to rebuild anyway.')
            return ('EX MEMORIES index rebuilt: added=' + str(info.get('added')) +
                    ' removed=' + str(info.get('removed')) +
                    ' kept_from_other_instance=' + str(info.get('other')) +
                    ' instance=' + str(info.get('instance')) +
                    ' scanned=' + str(info.get('total')) + ' sources=[' + sources + ']')
        except Exception as exc:
            return 'EX MEMORIES error: ' + str(exc) + ' | paths: ' + str(self.paths())

    async def ex_status(self):
        """
        Report what EX Memories can see: per source record counts, index size and age, and the
        paths it actually resolved, with the mode the index is running in.
        """
        p = self.paths()
        lines = ['EX MEMORIES status']
        for src in ALL_SOURCES:
            recs = self._collect(src)
            real = [r for r in recs if r['ref']]
            err = recs[0]['path'] if recs and str(recs[0].get('path', '')).startswith('ERROR') else ''
            lines.append('  ' + src.ljust(10) + ' records=' + str(len(real)) + (' ' + err if err else ''))
        try:
            con = self._idx(write=False)
            total = con.execute('SELECT count(*) FROM ex_idx').fetchone()[0]
            meta = {r['key']: r['value'] for r in con.execute('SELECT key, value FROM ex_meta')}
            con.close()
            lines.append('  index      rows=' + str(total) + ' mode=' + ('read-write' if p['index_writable'] else 'read-only'))
            lines.append('  indexed    ' + (self._age(int(meta['last_index'])) if meta.get('last_index') else 'never'))
        except Exception as exc:
            lines.append('  index      unusable: ' + str(exc)[:120])
        lines.append('  db=' + p['db'])
        lines.append('  cache=' + p['cache'])
        lines.append('  indexdb=' + p['index'])
        return chr(10).join(lines)

    async def ex_read_web(self, ref: str, query: str = '', max_chars: int = 4000,
                          __event_emitter__: Optional[Callable[[dict], Awaitable[None]]] = None):
        """
        Re-read a cached web page from its live url and return focus windows around query. The only
        part that touches the network, and only when the stored copy is empty or too short. Uses the
        Web Search tool when its module is reachable, otherwise fetches directly.
        """
        try:
            p = self.paths()
            tools_dir = p['tools']
            if tools_dir:
                import sys
                if tools_dir not in sys.path:
                    sys.path.append(tools_dir)
            try:
                import importlib
                mod = importlib.import_module('web_search_cache_40')
                ws = mod.Tools()
                url = ref
                if not str(ref).lower().startswith('http'):
                    url = (self._cache_meta().get(ref) or {}).get('url') or ref
                out = await ws.fetch_url(url=url, query=query, max_chars=int(max_chars))
                if out:
                    return out
            except Exception:
                pass
            root = self._cache_root()
            body = ''
            for candidate in (os.path.join(root, 'pages', ref + '.txt'), os.path.join(root, ref + '.txt')):
                if root and os.path.isfile(candidate):
                    try:
                        body = open(candidate, encoding='utf-8', errors='replace').read()
                    except Exception:
                        body = ''
                    break
            url = (self._cache_meta().get(ref) or {}).get('url') or ref
            if body and len(body) > 6000:
                return 'EX MEMORIES (cached)\n' + self._focus(body, query, max_chars)
            if not str(url).lower().startswith('http'):
                return 'EX MEMORIES: nothing cached for ' + str(ref)
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 EX Memories'})
            raw = urllib.request.urlopen(req, timeout=int(getattr(self.valves, 'TIMEOUT', 15) or 15)).read().decode('utf-8', 'replace')
            text = re.sub(r'<script.*?</script>', ' ', raw, flags=re.S | re.I)
            text = re.sub(r'<style.*?</style>', ' ', text, flags=re.S | re.I)
            text = re.sub(r'<[^>]+>', ' ', text)
            text = re.sub(r'\s+', ' ', text).strip()
            return 'EX MEMORIES live fetch\n' + self._focus(text, query, max_chars)
        except Exception as exc:
            return 'EX MEMORIES: live re-read unavailable (' + str(exc)[:200] + '). Use ex_get on the cached copy instead.'

    def _focus(self, text, query, max_chars):
        if not query:
            return str(text)[:max_chars]
        text = str(text)
        low = text.lower()
        probe = query.lower()
        windows = []
        pos = 0
        while len(windows) < 4:
            idx = low.find(probe, pos)
            if idx < 0:
                break
            a = max(0, idx - 400)
            b = min(len(text), idx + 900)
            windows.append(text[a:b])
            pos = b
        return (chr(10) + '---' + chr(10)).join(windows) or text[:max_chars]

    def knowledge_guidance(self) -> str:
        """Explain how EX Memories relates to native Memory and Knowledge Bases."""
        p = self.paths()
        return (
            'EX Memories is an archival recall layer, not a replacement for the native stores. '
            'Native Memory (add_memory, search_memories) holds durable facts and preferences and is '
            'what you write to. Knowledge Bases hold curated long-form source material and do their '
            'own semantic search. EX Memories indexes both, plus the web search cache, past chats, '
            'notes, and uploaded files, so you can ask what was already seen without re-fetching. '
            'Search it first, read the hit with ex_get, and only fall back to the live web when the '
            'stored copy is empty. This is separate from the fork per-chat retrieval memory. '
            'Resolved paths: db=' + p['db'] + ' cache=' + p['cache'] + ' index=' + p['index'] +
            ' (' + ('read-write' if p['index_writable'] else 'read-only') + ')'
        )

