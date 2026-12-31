"""Durable, payload-free checkpoints for browser batches across both hosts."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager

from .config import get_data_dir
from .browser_session import Interrupted


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@contextmanager
def checkpoint(request_id, tasks):
    """Never replay incomplete work. No query, field text, URLs, or labels go to disk."""
    key, plan = digest(request_id), digest([vars(t) for t in tasks])
    conn = None
    try:
        # Separate from memory.db. Use a rollback journal even on older SQLite runtimes.
        conn = sqlite3.connect(get_data_dir() / "browser_runs.sqlite3", timeout=.25)
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("""CREATE TABLE IF NOT EXISTS runs (
            request TEXT PRIMARY KEY, plan TEXT NOT NULL, state TEXT NOT NULL,
            step INTEGER NOT NULL, verified INTEGER NOT NULL, updated INTEGER NOT NULL)""")
        now = int(time.time())
        with conn:
            conn.execute("DELETE FROM runs WHERE updated < ? AND state = 'done'",
                         (now - 7 * 86400,))
            found = conn.execute("SELECT plan,state,step,verified FROM runs WHERE request=?", (key,)).fetchone()
            if found:
                if found[0] != plan:
                    raise Interrupted("INVALID_INPUT", "Request ID belongs to another batch.")
                raise Interrupted("DUPLICATE_BLOCKED",
                                  f"Prior batch {found[1]} at step {found[2]}, {found[3]} verified. No replay.")
            conn.execute("INSERT INTO runs VALUES (?,?,'pending',0,0,?)", (key, plan, now))

        def record(state, index, verified):
            with conn:
                conn.execute("UPDATE runs SET state=?,step=?,verified=?,updated=? WHERE request=?",
                             (state, index, verified, int(time.time()), key))
        try:
            yield record
        except Interrupted:
            with conn:
                conn.execute("UPDATE runs SET state='stopped' WHERE request=?", (key,))
            raise
    except (sqlite3.Error, OSError):
        raise Interrupted("LEDGER_UNAVAILABLE", "Could not checkpoint batch. Inspect progress before retrying.") from None
    finally:
        if conn is not None:
            conn.close()
