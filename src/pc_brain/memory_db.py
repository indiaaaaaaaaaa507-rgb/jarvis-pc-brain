"""Versioned SQLite FTS5 memory with TRUE composite UNIQUE(project_id, category, key) (R06),
clean Connection closing (no WinError 32 leaks), online backup API, and lossless migration guards."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import APP_REGISTRY, GLOBAL_PROJECT_ID, USER_HOME, get_memory_db_path
from .models import ErrorCode

LATEST_SCHEMA_VERSION = 3

DEFAULT_SEEDS: list[tuple[str, str, str, str, str]] = [
    ("app_paths", "installed_apps", "", "apps,chrome,brave,blender,powerpoint,excel,word,vlc,telegram,vscode,paint", "verified_fact"),
    ("workflow", "blender_routing", "For Blender 5.3 work, prefer connected blender MCP first; use pc-brain for viewport/UI steps.", "blender,3d,workflow", "verified_fact"),
    ("workflow", "office_routing", "Office 2021 installed. Use office_inspect_active (COM) and pptx_create_deck (non-overwriting python-pptx).", "office,powerpoint,excel,word,pptx", "verified_fact"),
    ("folder", "user_folders", f"Desktop={USER_HOME / 'Desktop'}, Documents={USER_HOME / 'Documents'}, Downloads={USER_HOME / 'Downloads'}, Scratch={USER_HOME / '.gemini' / 'antigravity' / 'scratch'}.", "folders,desktop,documents,downloads,scratch", "verified_fact"),
]


@contextmanager
def _open_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = db_path or get_memory_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=3000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def backup_sqlite(src_path: Path, dst_path: Path) -> dict[str, Any]:
    """Consistent online SQLite WAL backup using sqlite3.Connection.backup + integrity check."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(src_path), timeout=5.0)
    dst = sqlite3.connect(str(dst_path), timeout=5.0)
    try:
        src.backup(dst)
        chk = dst.execute("PRAGMA integrity_check").fetchone()[0]
        return {"ok": chk == "ok", "integrity": chk, "path": str(dst_path)}
    finally:
        dst.close()
        src.close()


def get_schema_version(db_path: Path | None = None) -> int:
    with _open_conn(db_path) as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
        if not exists:
            old = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'").fetchone()
            return 1 if old else 0
        row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
        return int(row["v"]) if row else 0


def _create_fts_and_triggers(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TRIGGER IF EXISTS memories_ai")
    conn.execute("DROP TRIGGER IF EXISTS memories_ad")
    conn.execute("DROP TRIGGER IF EXISTS memories_au")
    conn.execute("DROP TABLE IF EXISTS memories_fts")
    conn.execute(
        """
        CREATE VIRTUAL TABLE memories_fts USING fts5(
            project_id UNINDEXED, category, key, content, tags,
            content='memories',
            content_rowid='id'
        );
        """
    )
    conn.execute(
        """
        CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memories_fts(rowid, project_id, category, key, content, tags)
            VALUES (new.id, new.project_id, new.category, new.key, new.content, new.tags);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER memories_ad AFTER DELETE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, project_id, category, key, content, tags)
            VALUES('delete', old.id, old.project_id, old.category, old.key, old.content, old.tags);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER memories_au AFTER UPDATE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, project_id, category, key, content, tags)
            VALUES('delete', old.id, old.project_id, old.category, old.key, old.content, old.tags);
            INSERT INTO memories_fts(rowid, project_id, category, key, content, tags)
            VALUES (new.id, new.project_id, new.category, new.key, new.content, new.tags);
        END;
        """
    )
    conn.execute(
        """
        INSERT INTO memories_fts(rowid, project_id, category, key, content, tags)
        SELECT id, project_id, category, key, content, tags FROM memories;
        """
    )


def migrate_up(db_path: Path | None = None) -> int:
    """Idempotent v1 -> v2 -> v3 migrations.

    v3 rebuilds `memories` cleanly to REMOVE legacy UNIQUE(category, key) and enforce
    TRUE UNIQUE(project_id, category, key) with non-null project_id and rebuilt FTS5!
    """
    with _open_conn(db_path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)")
        cur_v = int(conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()["v"])

        if cur_v < 1:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL,
                    UNIQUE(category, key)
                );
                """
            )
            conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (1, ?)", (time.time(),))
            cur_v = 1

        if cur_v < 2:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
            if "project_id" not in cols:
                conn.execute(f"ALTER TABLE memories ADD COLUMN project_id TEXT NOT NULL DEFAULT '{GLOBAL_PROJECT_ID}'")
            if "kind" not in cols:
                conn.execute("ALTER TABLE memories ADD COLUMN kind TEXT NOT NULL DEFAULT 'note'")
            if "source_path" not in cols:
                conn.execute("ALTER TABLE memories ADD COLUMN source_path TEXT NOT NULL DEFAULT ''")
            if "last_verified" not in cols:
                conn.execute("ALTER TABLE memories ADD COLUMN last_verified REAL NOT NULL DEFAULT 0")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    root_path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    branch TEXT NOT NULL DEFAULT 'unknown',
                    dirty INTEGER NOT NULL DEFAULT 0,
                    card_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_files (
                    project_id TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    sha256 TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'file',
                    summary TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (project_id, rel_path)
                );
                """
            )
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS project_files_fts USING fts5(project_id UNINDEXED, rel_path, summary);")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    source_path TEXT NOT NULL DEFAULT '',
                    verified INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    UNIQUE(project_id, key)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    status TEXT NOT NULL,
                    elapsed_ms REAL NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (2, ?)", (time.time(),))
            cur_v = 2

        if cur_v < 3:
            # Rebuild `memories` with UNIQUE(project_id, category, key) — drops legacy UNIQUE(category, key)!
            conn.execute("DROP TABLE IF EXISTS memories_v3")
            conn.execute(
                """
                CREATE TABLE memories_v3 (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'note',
                    source_path TEXT NOT NULL DEFAULT '',
                    last_verified REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    UNIQUE(project_id, category, key)
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
            pid_expr = f"COALESCE(NULLIF(TRIM(project_id), ''), '{GLOBAL_PROJECT_ID}')" if "project_id" in cols else f"'{GLOBAL_PROJECT_ID}'"
            kind_expr = "COALESCE(kind, 'note')" if "kind" in cols else "'note'"
            src_expr = "COALESCE(source_path, '')" if "source_path" in cols else "''"
            lv_expr = "COALESCE(last_verified, 0)" if "last_verified" in cols else "0"
            conn.execute(
                f"""
                INSERT INTO memories_v3(id, project_id, category, key, content, tags, kind, source_path, last_verified, updated_at)
                SELECT id, {pid_expr}, category, key, content, tags, {kind_expr}, {src_expr}, {lv_expr}, updated_at
                FROM memories
                """
            )
            conn.execute("DROP TABLE memories")
            conn.execute("ALTER TABLE memories_v3 RENAME TO memories")
            _create_fts_and_triggers(conn)
            conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (3, ?)", (time.time(),))
            cur_v = 3

        return int(cur_v)


def rollback_to_v1(db_path: Path | None = None) -> dict[str, Any]:
    """Refuse lossy downgrade if two projects share the same (category, key)!"""
    with _open_conn(db_path) as conn:
        dups = conn.execute(
            "SELECT COUNT(*) AS c FROM (SELECT category, key FROM memories GROUP BY category, key HAVING COUNT(*) > 1)"
        ).fetchone()["c"]
        if int(dups) > 0:
            return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "lossy_downgrade_refused_duplicate_project_keys"}
        for obj in ("task_runs", "project_decisions", "project_files_fts", "project_files", "projects"):
            conn.execute(f"DROP TABLE IF EXISTS {obj}")
        conn.execute("DELETE FROM schema_migrations WHERE version > 1")
    return {"ok": True, "version": get_schema_version(db_path)}


def _validate_project_id(project_id: str | None) -> tuple[bool, str]:
    pid = (project_id or "").strip()
    if not pid:
        return False, ""
    if len(pid) > 64 or any(ch in pid for ch in ("\x00", "/", "\\", ";")):
        return False, ""
    return True, pid


def ensure_seeded(db_path: Path | None = None) -> None:
    try:
        migrate_up(db_path)
        with _open_conn(db_path) as conn:
            for category, key, content, tags, kind in DEFAULT_SEEDS:
                val = json.dumps(APP_REGISTRY, ensure_ascii=False) if key == "installed_apps" else content
                conn.execute(
                    """
                    INSERT OR IGNORE INTO memories(project_id, category, key, content, tags, kind, last_verified, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (GLOBAL_PROJECT_ID, category, key, val, tags, kind, time.time(), time.time()),
                )
    except sqlite3.OperationalError:
        pass


def remember(
    key: str,
    content: str,
    category: str = "note",
    tags: str = "",
    project_id: str | None = None,
    kind: str = "note",
    source_path: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_key = (key or "").strip()
    clean_cat = (category or "note").strip().lower()
    clean_content = (content or "").strip()
    from . import security_guard
    if any(security_guard.sensitive(v) for v in (clean_key, clean_content, clean_cat, tags, project_id, source_path)):
        return security_guard.blocked()
    ok_pid, clean_pid = _validate_project_id(project_id if project_id is not None else GLOBAL_PROJECT_ID)
    if not ok_pid:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "invalid_or_empty_project_id"}
    clean_kind = (kind or "note").strip().lower()
    if clean_kind not in ("note", "user_preference", "verified_fact", "decision"):
        clean_kind = "note"
    if not clean_key or not clean_content:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "key_and_content_required"}
    if len(clean_content) > 4000:
        clean_content = clean_content[:4000]
    now = time.time()
    try:
        migrate_up(db_path)
        with _open_conn(db_path) as conn:
            conn.execute(
                """
                INSERT INTO memories(project_id, category, key, content, tags, kind, source_path, last_verified, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, category, key) DO UPDATE SET
                    content=excluded.content,
                    tags=excluded.tags,
                    kind=excluded.kind,
                    source_path=excluded.source_path,
                    last_verified=excluded.last_verified,
                    updated_at=excluded.updated_at
                """,
                (clean_pid, clean_cat, clean_key, clean_content, tags.strip(), clean_kind, source_path[:260], now, now),
            )
            row = conn.execute(
                "SELECT id, project_id, category, key, content, tags, kind, source_path, last_verified, updated_at FROM memories WHERE project_id=? AND category=? AND key=?",
                (clean_pid, clean_cat, clean_key),
            ).fetchone()
        return dict(row) if row else {}
    except sqlite3.OperationalError as exc:
        return {"ok": False, "code": ErrorCode.LOCKED_DB.value, "detail": str(exc)[:100]}


def _fts_query(raw: str) -> str:
    # Quote terms as literals. Operators, quotes and punctuation cannot become FTS syntax.
    tokens = dict.fromkeys(t[:96].replace('"', '""') for t in raw.strip().split()[:24] if any(c.isalnum() for c in t))
    return " OR ".join(f'"{tok}"*' for tok in tokens)


# Small, explicit vocabulary for this PC. A second ranked FTS pass needs no
# model downloads or native extensions. Keep literal identifiers first.
_CONCEPTS = (
    ("ffmpeg", "nvenc", "h264_nvenc", "encoding", "render", "export", "एक्सपोर्ट"),
    ("speedup", "speed", "fast", "benchmark", "latency", "performance", "tez", "तेज", "स्पीड"),
    ("browser", "brave", "chrome", "ब्रेव", "ब्राउज़र", "क्रोम"),
    ("youtube", "यूट्यूब", "gaane", "gane", "songs", "गाने"),
    ("presentation", "slides", "deck", "pptx", "powerpoint", "स्लाइड"),
    ("आवाज़", "voice", "speech", "awaaz", "audio", "microphone"),
    ("cursor", "pointer", "mouse", "माउस", "कर्सर"),
    ("kholo", "launch", "open", "खोलो"),
)


def _related_query(query):
    terms = set(re.findall(r"[\w\u0900-\u097f]+", query.casefold()))
    groups = [group for group in _CONCEPTS if not terms.isdisjoint(group)]
    # Do not expand a specific name into a generic match for a whole category.
    if not groups or len(groups) > 4:
        return ""
    remaining = terms.difference(*groups) - {"video", "वीडियो", "ka", "ki", "ke", "का", "की", "के"}
    clauses = ["(" + _fts_query(" ".join(group)) + ")" for group in groups]
    if remaining:
        extra = _fts_query(" ".join(sorted(remaining)))
        if not extra:
            return ""
        clauses.append("(" + extra + ")")
    return " AND ".join(clauses)


def _fuse(query, literal, related, limit):
    scores, rows = {}, {}
    for hits in (literal, related):
        for rank, row in enumerate(hits, 1):
            idx = row["id"]
            rows[idx] = row
            scores[idx] = scores.get(idx, 0) + 1 / (60 + rank)
    needle = query.casefold().strip()
    order = sorted(rows, key=lambda i: (rows[i]["key"].casefold() != needle, -scores[i]))
    return [dict(rows[i]) for i in order[:limit]]


def recall(
    query: str,
    category: str | None = None,
    project_id: str | None = None,
    include_global: bool = False,
    limit: int = 5,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 30))
    ok_pid, pid = _validate_project_id(project_id if project_id is not None else GLOBAL_PROJECT_ID)
    if not ok_pid:
        return []
    allowed_pids = [pid] + ([GLOBAL_PROJECT_ID] if (include_global and pid != GLOBAL_PROJECT_ID) else [])
    ph = ",".join("?" * len(allowed_pids))
    fts = _fts_query(query)
    if query.strip() and not fts:
        return []
    try:
        migrate_up(db_path)
        with _open_conn(db_path) as conn:
            if not fts:
                params: list[Any] = [*allowed_pids]
                sql = f"SELECT id, project_id, category, key, content, tags, kind, source_path, last_verified, updated_at FROM memories WHERE project_id IN ({ph})"
                if category:
                    sql += " AND category=?"
                    params.append(category.strip().lower())
                sql += " ORDER BY updated_at DESC LIMIT ?"
                params.append(limit)
                return [dict(r) for r in conn.execute(sql, params).fetchall()]
            try:
                params = [fts, *allowed_pids]
                sql = f"""
                    SELECT m.id, m.project_id, m.category, m.key, m.content, m.tags, m.kind, m.source_path, m.last_verified, m.updated_at
                    FROM memories_fts f
                    JOIN memories m ON m.id = f.rowid
                    WHERE memories_fts MATCH ? AND m.project_id IN ({ph})
                """
                if category:
                    sql += " AND m.category=?"
                    params.append(category.strip().lower())
                sql += " ORDER BY bm25(memories_fts), m.id LIMIT ?"
                related = _related_query(query)
                params.append(limit * 3 if related else limit)
                rows = conn.execute(sql, params).fetchall()
                if related:
                    expanded = conn.execute(sql, [related, *params[1:]]).fetchall()
                    if expanded:
                        return _fuse(query, rows, expanded, limit)
                if rows:
                    return [dict(r) for r in rows[:limit]]
            except sqlite3.OperationalError:
                pass
            like = f"%{query.strip()}%"
            params = [*allowed_pids, like, like, like]
            sql = f"SELECT id, project_id, category, key, content, tags, kind, source_path, last_verified, updated_at FROM memories WHERE project_id IN ({ph}) AND (key LIKE ? OR content LIKE ? OR tags LIKE ?)"
            if category:
                sql += " AND category=?"
                params.append(category.strip().lower())
            sql += " ORDER BY updated_at DESC LIMIT ?"
            params.append(limit)
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []


def forget(
    key: str,
    category: str | None = None,
    project_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Scoped delete ONLY: project_id is MANDATORY (prevents cross-project accidental deletion)."""
    ok_pid, pid = _validate_project_id(project_id)
    if not ok_pid:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "project_id_required_for_forget", "deleted": 0}
    try:
        migrate_up(db_path)
        with _open_conn(db_path) as conn:
            sql = "DELETE FROM memories WHERE project_id=? AND key=?"
            params: list[Any] = [pid, key.strip()]
            if category:
                sql += " AND category=?"
                params.append(category.strip().lower())
            deleted = conn.execute(sql, params).rowcount
        return {"ok": True, "code": ErrorCode.OK.value, "project_id": pid, "deleted": int(deleted)}
    except sqlite3.OperationalError as exc:
        return {"ok": False, "code": ErrorCode.LOCKED_DB.value, "detail": str(exc)[:100], "deleted": 0}


def reset_project_memory(project_id: str, db_path: Path | None = None) -> dict[str, Any]:
    ok_pid, pid = _validate_project_id(project_id)
    if not ok_pid or pid == GLOBAL_PROJECT_ID:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "explicit_non_global_project_id_required"}
    migrate_up(db_path)
    with _open_conn(db_path) as conn:
        m = conn.execute("DELETE FROM memories WHERE project_id=?", (pid,)).rowcount
        f = conn.execute("DELETE FROM project_files WHERE project_id=?", (pid,)).rowcount
        conn.execute("DELETE FROM project_files_fts WHERE project_id=?", (pid,))
        d = conn.execute("DELETE FROM project_decisions WHERE project_id=?", (pid,)).rowcount
        p = conn.execute("DELETE FROM projects WHERE project_id=?", (pid,)).rowcount
    return {"ok": True, "code": ErrorCode.OK.value, "memories": m, "files": f, "decisions": d, "projects": p}


def list_memories(category: str | None = None, project_id: str | None = None, limit: int = 30, db_path: Path | None = None) -> list[dict[str, Any]]:
    return recall("", category=category, project_id=project_id, include_global=False, limit=limit, db_path=db_path)
