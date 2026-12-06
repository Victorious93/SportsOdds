"""Durable reference cursor progress in the same SQLite database as imports.

Only trusted server code creates and resumes checkpoints. Claims are not
automatically stolen: a crashed worker requires explicit operator recovery.
"""
import hashlib
import json
import re
import secrets
from dataclasses import dataclass

MAX_TOTAL_PAGES = 1000

class CheckpointBusy(RuntimeError):
    pass

@dataclass(frozen=True)
class Progress:
    fetch_ids: tuple[int, ...]
    rows: int
    next_cursor: int | None
    state: str
    seen: frozenset[int | None]

class Checkpoint:
    def __init__(self, store, run_id, binding):
        if not isinstance(run_id,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",run_id):
            raise ValueError("invalid checkpoint ID")
        self.store = store
        self.run_id = run_id
        self.binding = hashlib.sha256(json.dumps(binding,sort_keys=True,
            separators=(",",":")).encode()).hexdigest()
        self._token = None

    def __enter__(self):
        db = self.store.db
        token = secrets.token_hex(32)
        with self.store._tx():
            db.execute("""CREATE TABLE IF NOT EXISTS reference_checkpoints (
                run_id TEXT PRIMARY KEY, binding TEXT NOT NULL, claim TEXT,
                next_cursor INTEGER, state TEXT NOT NULL
                CHECK(state IN ('active','complete','cursor_loop','total_limit')))""")
            db.execute("""CREATE TABLE IF NOT EXISTS reference_checkpoint_pages (
                run_id TEXT NOT NULL REFERENCES reference_checkpoints(run_id),
                page_number INTEGER NOT NULL, input_cursor INTEGER,
                fetch_id INTEGER NOT NULL UNIQUE REFERENCES fetches(fetch_id),
                row_count INTEGER NOT NULL CHECK(row_count>=0),
                PRIMARY KEY(run_id,page_number))""")
            db.execute("""INSERT OR IGNORE INTO reference_checkpoints
                (run_id,binding,state) VALUES (?,?,'active')""",(self.run_id,self.binding))
            row = db.execute("SELECT binding,claim FROM reference_checkpoints WHERE run_id=?",
                             (self.run_id,)).fetchone()
            if row[0] != self.binding:
                raise ValueError("checkpoint binding mismatch")
            if row[1] is not None:
                raise CheckpointBusy("checkpoint already claimed; do not automatically steal")
            db.execute("UPDATE reference_checkpoints SET claim=? WHERE run_id=?",
                       (token,self.run_id))
        self._token = token
        return self

    def __exit__(self, *args):
        with self.store._tx():
            self.store.db.execute("UPDATE reference_checkpoints SET claim=NULL WHERE run_id=? AND claim=?",
                                  (self.run_id,self._token))
        self._token = None

    def progress(self):
        db = self.store.db
        row = db.execute("""SELECT next_cursor,state FROM reference_checkpoints
            WHERE run_id=? AND binding=? AND claim=?""",(self.run_id,self.binding,self._token)).fetchone()
        if row is None:
            raise CheckpointBusy("checkpoint claim lost")
        pages = db.execute("""SELECT fetch_id,row_count,input_cursor FROM reference_checkpoint_pages
            WHERE run_id=? ORDER BY page_number""",(self.run_id,)).fetchall()
        return Progress(tuple(p[0] for p in pages),sum(p[1] for p in pages),row[0],row[1],
                        frozenset(p[2] for p in pages)|{None})

    def record(self, input_cursor, page):
        """Called only inside the import transaction; rolls back with page."""
        db = self.store.db
        if not db.in_transaction:
            raise RuntimeError("checkpoint record requires import transaction")
        p = self.progress()
        if p.state != "active" or p.next_cursor != input_cursor:
            raise ValueError("checkpoint cursor changed")
        if page.next_cursor is None:
            state = "complete"
        elif page.next_cursor in p.seen or page.next_cursor == input_cursor:
            state = "cursor_loop"
        elif len(p.fetch_ids)+1 >= MAX_TOTAL_PAGES:
            state = "total_limit"
        else:
            state = "active"
        db.execute("INSERT INTO reference_checkpoint_pages VALUES (?,?,?,?,?)",
                   (self.run_id,len(p.fetch_ids)+1,input_cursor,page.fetch_id,page.count))
        cur = db.execute("""UPDATE reference_checkpoints SET next_cursor=?,state=?
            WHERE run_id=? AND binding=? AND claim=?""",
            (page.next_cursor,state,self.run_id,self.binding,self._token))
        if cur.rowcount != 1:
            raise CheckpointBusy("checkpoint claim lost")
