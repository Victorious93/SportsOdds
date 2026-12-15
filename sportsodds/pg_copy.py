"""One-way, verified copy of a SQLite research file into an empty PostgreSQL schema.

Step 5 of the PostgreSQL port. The SQLite file is opened read-only and read in
one snapshot; nothing is written to it. Every table in it must be one that the
PostgreSQL port knows (the store and its module tables, the coverage manifest
archive, the job queue and the request pacer) with exactly the same columns.
Anything else stops the copy before a row is written.

All rows go in inside one PostgreSQL transaction, with their original IDs, so
fetch IDs and the append-only history stay the same. Identity sequences then
continue after the highest copied ID. Before committing, each table is read
back and compared with the source by row count and a SHA-256 digest of every
row in key order; any difference rolls the whole copy back.

The target must be an explicitly selected, dedicated empty schema. The copy
never deletes, updates or merges research rows.

Run it with libpq settings in the environment (PGHOST, PGPORT, PGUSER,
PGPASSWORD, PGDATABASE)::

    python -m sportsodds.pg_copy research.sqlite --schema research

It prints a JSON report of the tables, row counts and digests. Passwords are
never printed.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

from . import pg_manifest, pg_workers
from .pg_schema import postgres_schema
from .pg_store import IDENTITY_KEYS, _LOCK_KEY, _SCHEMA_NAME, open_connection

# Tables the copy can fill, by the DDL that creates them in PostgreSQL.
_EXTRA_DDL = {
    "coverage_manifest_revisions": pg_manifest._DDL,
    "worker_jobs": pg_workers._JOBS_DDL,
    "pacing_scopes": pg_workers._PACING_DDL,
    "pacing_attempts": pg_workers._PACING_DDL,
}
# Bookkeeping rows that PostgreSQL creates itself and SQLite never has.
_TARGET_ONLY = frozenset({"schema_meta", "coverage_manifest_instance"})
# PostgreSQL allows 65535 parameters in one statement; stay well below it.
_MAX_PARAMS = 30000


class CopyRefused(RuntimeError):
    """The copy did not start or was rolled back. Nothing was committed."""


@dataclass(frozen=True)
class TableCopy:
    table: str
    rows: int
    sha256: str


def _digest(rows) -> tuple[int, str]:
    h = sha256()
    count = 0
    for row in rows:
        count += 1
        for value in row:
            if value is None:
                h.update(b"n;")
            elif isinstance(value, bool) or not isinstance(value, (int, str)):
                raise CopyRefused(f"unexpected value type {type(value).__name__}")
            elif isinstance(value, int):
                h.update(b"i%d;" % value)
            else:
                data = value.encode("utf-8")
                h.update(b"s%d:" % len(data) + data + b";")
        h.update(b"\n")
    return count, h.hexdigest()


def _source_tables(src: sqlite3.Connection) -> dict[str, list[str]]:
    names = [r[0] for r in src.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: [r[1] for r in src.execute(f'PRAGMA table_info("{name}")')] for name in names}


def _target_columns(db, table: str) -> list[str]:
    rows = db.execute("""SELECT column_name FROM information_schema.columns
                         WHERE table_schema = current_schema() AND table_name = ?
                         ORDER BY ordinal_position""", (table,)).fetchall()
    return [r[0] for r in rows]


def _insert_order(db, tables: set[str]) -> list[str]:
    """Order tables so each comes after the tables its foreign keys point to."""
    edges = db.execute("""
        SELECT child.relname, parent.relname FROM pg_constraint c
        JOIN pg_class child ON child.oid = c.conrelid
        JOIN pg_class parent ON parent.oid = c.confrelid
        JOIN pg_namespace n ON n.oid = child.relnamespace
        WHERE c.contype = 'f' AND n.nspname = current_schema()""").fetchall()
    needs = {t: set() for t in tables}
    for child, parent in edges:
        if child in needs and parent in tables and parent != child:
            needs[child].add(parent)
    order: list[str] = []
    while needs:
        ready = sorted(t for t, deps in needs.items() if not deps)
        if not ready:
            raise CopyRefused("foreign keys form a cycle between tables")
        for t in ready:
            order.append(t)
            del needs[t]
        for deps in needs.values():
            deps.difference_update(ready)
    return order


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def copy_sqlite_to_postgres(sqlite_path: str | Path, *, schema: str | None = None,
                            **connect_kwargs) -> list[TableCopy]:
    """Copy every row of ``sqlite_path`` into an explicit empty schema and verify it."""
    if (not isinstance(schema, str) or not _SCHEMA_NAME.fullmatch(schema)
            or schema in {"public", "information_schema"} or schema.startswith("pg_")):
        raise CopyRefused("choose an explicit dedicated PostgreSQL schema with --schema")
    path = Path(sqlite_path).resolve(strict=True)
    src = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    try:
        src.execute("BEGIN")  # one read snapshot for the whole copy
        tables = _source_tables(src)
        unknown = sorted(set(tables) - _known_tables())
        if unknown:
            raise CopyRefused("the SQLite file has tables the PostgreSQL port does not know: "
                              + ", ".join(unknown))
        ddl = postgres_schema() + "".join(
            dict.fromkeys(_EXTRA_DDL[t] for t in tables if t in _EXTRA_DDL))
        db = open_connection(ddl, schema=schema, **connect_kwargs)
        try:
            return _copy(src, db, tables)
        finally:
            db.close()
    finally:
        src.close()


def _known_tables() -> set[str]:
    from .pg_schema import MODULE_TABLES, _TABLES
    import re
    base = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", _TABLES))
    return (base | set(MODULE_TABLES) | set(_EXTRA_DDL)) - _TARGET_ONLY


def _copy(src: sqlite3.Connection, db, tables: dict[str, list[str]]) -> list[TableCopy]:
    db.execute("START TRANSACTION")
    try:
        db.execute(f"SELECT pg_advisory_xact_lock({_LOCK_KEY})")
        for table, columns in tables.items():
            target = _target_columns(db, table)
            if target != columns:
                raise CopyRefused(
                    f"{table}: SQLite columns differ from PostgreSQL; open the file once with "
                    "the current version so it upgrades, then copy again")
        for table in _known_tables():
            if _target_columns(db, table) and \
                    db.execute(f"SELECT 1 FROM {_quote(table)} LIMIT 1").fetchone():
                raise CopyRefused(f"the target already has rows in {table}; copy into an empty schema")
        report = []
        for table in _insert_order(db, set(tables)):
            report.append(_copy_table(src, db, table, tables[table]))
        db.execute("COMMIT")
        return report
    except BaseException:
        db.rollback()
        raise


def _copy_table(src, db, table: str, columns: list[str]) -> TableCopy:
    cols = ", ".join(_quote(c) for c in columns)
    # SQLite sorts NULL first and PostgreSQL last unless told; say it for both.
    order = ", ".join(_quote(c) + " NULLS FIRST" for c in columns)
    select = f"SELECT {cols} FROM {_quote(table)} ORDER BY {order}"
    batch = max(1, _MAX_PARAMS // len(columns))
    row_sql = "(" + ", ".join("?" * len(columns)) + ")"
    cursor = src.execute(select)
    while chunk := cursor.fetchmany(batch):
        db.execute(f"INSERT INTO {_quote(table)} ({cols}) VALUES "
                   + ", ".join([row_sql] * len(chunk)),
                   [value for row in chunk for value in row])
    key = IDENTITY_KEYS.get(table)
    if key is not None:
        highest = db.execute(f"SELECT MAX({_quote(key)}) FROM {_quote(table)}").fetchone()[0]
        next_id = 1 if highest is None else max(1, highest + 1)
        # RESTART changes the identity sequence transactionally; setval survives rollback.
        db.execute(f"ALTER TABLE {_quote(table)} ALTER COLUMN {_quote(key)} RESTART WITH {next_id}")
    expected = _digest(src.execute(select))
    found = _digest(db.execute(select).fetchall())
    if found != expected:
        raise CopyRefused(f"{table}: rows read back from PostgreSQL do not match the SQLite file")
    return TableCopy(table, *expected)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Copy a SQLite research file into an empty PostgreSQL schema and verify it.")
    parser.add_argument("sqlite_file")
    parser.add_argument("--schema", help="Required dedicated destination schema (created if missing; not public)")
    args = parser.parse_args(argv)
    try:
        report = copy_sqlite_to_postgres(args.sqlite_file, schema=args.schema)
    except (CopyRefused, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"Copy refused, no research rows committed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"tables": [asdict(t) for t in report],
                      "rows": sum(t.rows for t in report)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
