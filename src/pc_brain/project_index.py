"""Scoped, secret-excluding, reparse-safe incremental workspace indexer using structured rg --json (R08)."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import RG_EXE, get_allowed_user_roots, is_reparse_point, resolve_safe_path
from .memory_db import _open_conn, migrate_up
from .models import ErrorCode

_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_EXCLUDE_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build", ".next", ".cache", ".ssh", ".aws", ".gnupg"}
)
DEFAULT_EXCLUDE_GLOBS = (
    ".env", ".env.*", "*.key", "*.pem", "*.pfx", "*.sqlite*", "*.db",
    "cookies*", "login data*", "credentials*.json", "*.mp4", "*.mov", "*.mkv",
    "*.avi", "*.wav", "*.mp3", "*.png", "*.jpg", "*.jpeg", "*.blend*",
)
MANIFEST_NAMES = frozenset({"pyproject.toml", "package.json", "cargo.toml", "requirements.txt", "go.mod", "readme.md", "makefile"})


def make_project_id(root: Path) -> str:
    return hashlib.sha1(str(root.resolve()).lower().encode("utf-8")).hexdigest()[:12]


def _load_gitignore(root: Path) -> list[str]:
    gi = root / ".gitignore"
    if not gi.exists():
        return []
    out = []
    try:
        for ln in gi.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = ln.strip()
            if s and not s.startswith("#") and not s.startswith("!"):
                out.append(s.rstrip("/"))
    except OSError:
        pass
    return out


def _is_excluded(rel: str, name: str, gi_patterns: list[str]) -> bool:
    nl = name.lower()
    rl = rel.replace("\\", "/").lower()
    for pat in DEFAULT_EXCLUDE_GLOBS:
        if fnmatch.fnmatch(nl, pat) or fnmatch.fnmatch(rl, pat):
            return True
    for pat in gi_patterns:
        pl = pat.lower()
        if fnmatch.fnmatch(nl, pl) or fnmatch.fnmatch(rl, pl) or f"/{pl}/" in f"/{rl}/":
            return True
    return False


def _git_status(root: Path) -> tuple[str, bool]:
    if not (root / ".git").exists():
        return "unknown", False
    branch, dirty = "unknown", False
    try:
        b = subprocess.run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"], shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2.0, creationflags=_NO_WIN)
        if b.returncode == 0 and b.stdout.strip():
            branch = b.stdout.strip()[:60]
        s = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2.0, creationflags=_NO_WIN)
        if s.returncode == 0:
            dirty = bool(s.stdout.strip())
    except Exception:
        pass
    return branch, dirty


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError:
        return ""


def _summarize_file(path: Path) -> str:
    if path.suffix.lower() not in (".py", ".js", ".ts", ".md", ".toml", ".json", ".txt", ".yaml", ".yml"):
        return ""
    try:
        txt = path.read_text(encoding="utf-8", errors="ignore")[:600]
        return " ".join(ln.strip() for ln in txt.splitlines() if ln.strip())[:200]
    except OSError:
        return ""


def _detect_stack_and_entries(rel_files: list[str]) -> tuple[list[str], list[str], list[str]]:
    ls = {f.replace("\\", "/").lower() for f in rel_files}
    stack: list[str] = []
    if any(f.endswith(".py") for f in ls) or "pyproject.toml" in ls:
        stack.append("python")
    if "package.json" in ls or any(f.endswith((".js", ".ts", ".tsx")) for f in ls):
        stack.append("node/js")
    if "cargo.toml" in ls:
        stack.append("rust")
    if "go.mod" in ls:
        stack.append("go")
    entries = [f for f in rel_files if Path(f).name.lower() in ("main.py", "app.py", "mcp_server.py", "index.js", "index.ts", "cli.py")][:6]
    tests = [f for f in rel_files if "test" in Path(f).name.lower() and f.endswith((".py", ".js", ".ts"))][:6]
    return stack or ["unknown"], entries, tests


def _decode_rg_field(obj: dict[str, Any] | None) -> str:
    if not obj:
        return ""
    if "text" in obj:
        return str(obj["text"])
    if "bytes" in obj:
        try:
            return base64.b64decode(obj["bytes"]).decode("utf-8", errors="replace")
        except Exception:
            return ""
    return ""


def run_rg_json(query: str, root: Path, limit: int = 10, literal: bool = True, glob: str | None = None, timeout_s: float = 4.0) -> dict[str, Any]:
    """Run ripgrep with `--json` (zero drive-colon parsing bugs, handles UTF-8, spaces, Hindi, leading dashes)."""
    if not RG_EXE:
        return {"ok": False, "code": ErrorCode.NOT_FOUND.value, "matches": []}
    cmd = [
        RG_EXE, "--json", "--ignore-case", "--max-count", "3",
        "--glob", "!.env*", "--glob", "!*.key", "--glob", "!*.pem", "--glob", "!*.pfx",
    ]
    if literal:
        cmd.append("--fixed-strings")
    if glob:
        cmd.extend(["--glob", glob])
    cmd.extend(["--", query, str(root)])
    try:
        proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s, creationflags=_NO_WIN)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": ErrorCode.TIMEOUT.value, "matches": []}
    except Exception as exc:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": str(exc)[:120], "matches": []}

    # rg exit codes: 0 = match found, 1 = no match, >=2 = error
    if proc.returncode >= 2:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": (proc.stderr or "")[:160], "matches": []}

    matches: list[dict[str, Any]] = []
    for raw_line in proc.stdout.splitlines():
        if len(matches) >= limit:
            break
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            ev = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") != "match":
            continue
        data = ev.get("data") or {}
        path_str = _decode_rg_field(data.get("path"))
        line_text = _decode_rg_field(data.get("lines")).rstrip("\r\n")
        line_no = int(data.get("line_number") or 0)
        try:
            rel = str(Path(path_str).resolve().relative_to(root.resolve())).replace("\\", "/")
        except Exception:
            continue
        submatches = data.get("submatches") or []
        byte_start = int(submatches[0].get("start", 0)) if submatches else 0
        matches.append({"rel_path": rel, "line": line_no, "byte_offset": byte_start, "snippet": line_text[:160]})
    return {"ok": True, "code": ErrorCode.OK.value, "matches": matches}


def index_project(
    root_path: str,
    max_files: int = 500,
    allowed_roots: list[Path] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    ok_p, root, reason = resolve_safe_path(root_path, allowed_roots=allowed_roots if allowed_roots is not None else get_allowed_user_roots(), must_exist=True)
    if not ok_p or root is None or not root.is_dir():
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value if ("denied" in reason or "outside" in reason) else ErrorCode.NOT_FOUND.value, "detail": reason}

    pid = make_project_id(root)
    gi_patterns = _load_gitignore(root)
    branch, dirty = _git_status(root)
    now = time.time()

    migrate_up(db_path)
    with _open_conn(db_path) as conn:
        prev_rows = {
            r["rel_path"]: (r["size_bytes"], r["mtime_ns"], r["sha256"])
            for r in conn.execute("SELECT rel_path, size_bytes, mtime_ns, sha256 FROM project_files WHERE project_id=?", (pid,)).fetchall()
        }
        seen: set[str] = set()
        added = updated = unchanged = 0
        for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False):
            kept_dirs = []
            for d in dirnames:
                dp = Path(dirpath) / d
                if d in DEFAULT_EXCLUDE_DIRS or d.startswith(".git") or is_reparse_point(dp):
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs
            for fname in filenames:
                if len(seen) >= max_files:
                    break
                fpath = Path(dirpath) / fname
                if is_reparse_point(fpath):
                    continue
                rel = str(fpath.relative_to(root)).replace("\\", "/")
                if _is_excluded(rel, fname, gi_patterns):
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                seen.add(rel)
                prev = prev_rows.get(rel)
                if prev and prev[0] == st.st_size and prev[1] == st.st_mtime_ns:
                    unchanged += 1
                    continue
                digest = _sha256_file(fpath)
                summary = _summarize_file(fpath)
                kind = "manifest" if fname.lower() in MANIFEST_NAMES else ("test" if "test" in fname.lower() else "file")
                conn.execute(
                    """
                    INSERT INTO project_files(project_id, rel_path, size_bytes, mtime_ns, sha256, kind, summary, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(project_id, rel_path) DO UPDATE SET
                        size_bytes=excluded.size_bytes, mtime_ns=excluded.mtime_ns, sha256=excluded.sha256,
                        kind=excluded.kind, summary=excluded.summary, updated_at=excluded.updated_at
                    """,
                    (pid, rel, int(st.st_size), int(st.st_mtime_ns), digest, kind, summary, now),
                )
                conn.execute("DELETE FROM project_files_fts WHERE project_id=? AND rel_path=?", (pid, rel))
                conn.execute("INSERT INTO project_files_fts(project_id, rel_path, summary) VALUES (?, ?, ?)", (pid, rel, summary))
                if prev:
                    updated += 1
                else:
                    added += 1

        removed_rels = set(prev_rows.keys()) - seen
        for rr in removed_rels:
            conn.execute("DELETE FROM project_files WHERE project_id=? AND rel_path=?", (pid, rr))
            conn.execute("DELETE FROM project_files_fts WHERE project_id=? AND rel_path=?", (pid, rr))

        rel_list = sorted(seen)
        stack, entries, tests = _detect_stack_and_entries(rel_list)
        card = {
            "project_id": pid,
            "name": root.name,
            "goal": "unknown",
            "status": "indexed",
            "stack": stack,
            "branch": branch,
            "dirty": dirty,
            "entry_points": entries,
            "test_files": tests,
            "test_commands": ["pytest"] if tests and "python" in stack else ["unknown"],
            "file_count": len(rel_list),
            "relevant_files": rel_list[:10],
            "risks": [],
            "open_questions": [],
            "last_verified": now,
            "next_action": "unknown",
            "confidence": "file_scan_only",
        }
        conn.execute(
            """
            INSERT INTO projects(project_id, root_path, name, branch, dirty, card_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id) DO UPDATE SET
                branch=excluded.branch, dirty=excluded.dirty, card_json=excluded.card_json, updated_at=excluded.updated_at
            """,
            (pid, str(root), root.name, branch, int(dirty), json.dumps(card, ensure_ascii=False), now),
        )

    return {"ok": True, "code": ErrorCode.OK.value, "project_id": pid, "added": added, "updated": updated, "removed": len(removed_rels), "unchanged": unchanged, "card": card}


def retrieve_project(
    root_path: str,
    query: str,
    limit: int = 5,
    literal: bool = True,
    allowed_roots: list[Path] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    ok_p, root, reason = resolve_safe_path(root_path, allowed_roots=allowed_roots if allowed_roots is not None else get_allowed_user_roots(), must_exist=True)
    if not ok_p or root is None:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": reason}
    pid = make_project_id(root)
    q = (query or "").strip()
    lim = max(1, min(int(limit), 10))
    results: list[dict[str, Any]] = []
    seen_rels: set[str] = set()

    migrate_up(db_path)
    with _open_conn(db_path) as conn:
        exact = conn.execute(
            "SELECT rel_path, summary FROM project_files WHERE project_id=? AND lower(rel_path) LIKE ? LIMIT ?",
            (pid, f"%{q.lower()}%", lim),
        ).fetchall()
        for r in exact:
            results.append({"source": "filename", "rel_path": r["rel_path"], "snippet": r["summary"][:140], "project_id": pid})
            seen_rels.add(r["rel_path"])

    if len(results) < lim and q:
        rg_res = run_rg_json(q, root, limit=lim, literal=literal)
        if rg_res.get("ok"):
            for m in rg_res["matches"]:
                if m["rel_path"] not in seen_rels and len(results) < lim:
                    results.append({"source": "ripgrep", **m, "project_id": pid})
                    seen_rels.add(m["rel_path"])

    with _open_conn(db_path) as conn:
        if len(results) < lim and q:
            toks = [t.replace('"', "").replace("*", "") for t in q.split() if t.strip()]
            fts_q = " OR ".join(f'"{t}"*' for t in toks if t)
            if fts_q:
                try:
                    rows = conn.execute(
                        "SELECT rel_path, summary FROM project_files_fts WHERE project_id=? AND project_files_fts MATCH ? ORDER BY bm25(project_files_fts) LIMIT ?",
                        (pid, fts_q, lim),
                    ).fetchall()
                    for r in rows:
                        if r["rel_path"] not in seen_rels and len(results) < lim:
                            results.append({"source": "fts5", "rel_path": r["rel_path"], "snippet": r["summary"][:140], "project_id": pid})
                            seen_rels.add(r["rel_path"])
                except Exception:
                    pass
        decs = conn.execute("SELECT key, decision, source_path, verified FROM project_decisions WHERE project_id=? ORDER BY updated_at DESC LIMIT 3", (pid,)).fetchall()

    return {"ok": True, "code": ErrorCode.OK.value, "project_id": pid, "count": len(results), "results": results[:lim], "decisions": [dict(d) for d in decs]}
