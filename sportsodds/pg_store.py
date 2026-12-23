"""PostgreSQL backend for the research store (step 3 of the PostgreSQL port).

``PostgresStore`` is ``Store`` running on PostgreSQL through pg8000, an
optional, hash-pinned extra (``requirements-postgres.txt``). The base package
stays stdlib-only: this module imports pg8000 only when a store is opened.

``Store`` is written against the sqlite3 API. Rather than fork its ~1,000
lines, ``PostgresStore`` keeps every method and swaps the connection for a
small adapter that accepts the same calls:

* ``?`` placeholders become pg8000 named parameters (string literals and
  quoted identifiers are left alone);
* ``INSERT OR IGNORE`` becomes ``INSERT ... ON CONFLICT DO NOTHING`` and
  ``BEGIN IMMEDIATE`` becomes ``BEGIN`` (plus an advisory lock when the
  connection has a ``write_lock`` key, as ``pg_workers`` and ``pg_manifest``
  use); with ``pinned_reads``, a plain ``BEGIN`` starts a read-only snapshot;
* with ``row_factory`` set, rows also read by column name, like ``sqlite3.Row``;
* an ``INSERT`` into a table with an identity row ID gets ``RETURNING`` so
  ``lastrowid`` works as it does in SQLite;
* the reference, artifacts, checkpoints and nflverse_schedule modules create their tables and
  SQLite triggers on first use; ``pg_schema`` creates them up front, so those
  statements become no-ops, and any other ``CREATE ... IF NOT EXISTS`` fails;
* PostgreSQL errors are raised as the matching ``sqlite3`` exception classes
  (constraint and trigger violations as ``IntegrityError``), so existing
  ``except`` clauses keep working. Messages are kept short and carry no
  parameters.

The schema comes from ``pg_schema`` and is applied under an advisory lock on
every open, so concurrent opens are safe. Quota reservation stays a single
conditional ``UPDATE``: under READ COMMITTED, PostgreSQL re-checks the limit
against the newest row after waiting on its lock, so concurrent reservations
cannot overspend.

Connections: a Unix socket or loopback host may run without TLS. Any other
host requires TLS with certificate and host name verification. Passwords are
taken from the caller or ``PGPASSWORD`` and never logged or stored.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
import ipaddress
import os
import re
import sqlite3
import ssl
from typing import Any

from .pg_schema import MODULE_IMMUTABLE, MODULE_TABLES, postgres_schema
from .store import Store

# Tables whose primary key is an identity row ID, mapped to that column.
IDENTITY_KEYS = {"fetches": "fetch_id", "news_items": "item_id", "watches": "watch_id",
                 "evaluations": "evaluation_id", "artifact_admission_audit": "audit_id",
                 "coverage_manifest_revisions": "revision_id"}
# SQLite trigger names the modules create, each provided by pg_schema's
# equivalent trigger on the same table.
_MODULE_TRIGGERS = {
    "bdl_reference_no_update": "bdl_reference_records",
    "bdl_reference_no_delete": "bdl_reference_records",
    "artifact_audit_no_update": "artifact_admission_audit",
    "artifact_audit_no_delete": "artifact_admission_audit",
    "nflverse_reschedules_no_update": "nflverse_reschedules",
    "nflverse_reschedules_no_delete": "nflverse_reschedules",
}
assert set(_MODULE_TRIGGERS.values()) == set(MODULE_IMMUTABLE)
_CREATE = re.compile(r"\s*CREATE\s+(TABLE|TRIGGER)\s+IF\s+NOT\s+EXISTS\s+(\w+)", re.I)
_NO_OP = "SELECT 1 WHERE FALSE"
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_INSERT = re.compile(r"\s*INSERT\s+(OR\s+IGNORE\s+)?INTO\s+(\w+)", re.I)
_LOCK_KEY = 0x50_4F_44_44  # arbitrary constant for the schema advisory lock


def _translate(sql: str) -> tuple[str, int]:
    """Replace ``?`` outside quotes and comments with ``:pN``. Returns (sql, placeholder count).

    SQLite treats ``-- ...`` and ``/* ... */`` as whitespace, so a ``?`` or ``:``
    there is not a placeholder; comments are copied through unchanged. PostgreSQL
    nests block comments and SQLite does not, so a nested or unterminated block
    comment is refused rather than guessed at.
    """
    out, count, i, n = [], 0, 0, len(sql)
    while i < n:
        ch = sql[i]
        if sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end < 0 else end
            out.append(sql[i:end])
            i = end
            continue
        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0 or "/*" in sql[i + 2:end]:
                raise sqlite3.ProgrammingError("unsupported block comment in store SQL")
            out.append(sql[i:end + 2])
            i = end + 2
            continue
        if ch in ("'", '"'):
            end = i + 1
            while end < n:
                if sql[end] == ch:
                    if end + 1 < n and sql[end + 1] == ch:  # doubled quote escape
                        end += 2
                        continue
                    break
                end += 1
            out.append(sql[i:end + 1])
            i = end + 1
            continue
        if ch == "?":
            count += 1
            out.append(f":p{count}")
        elif ch == ":":
            # A literal colon would be read as a pg8000 parameter; Store SQL has none.
            raise sqlite3.ProgrammingError("unsupported ':' in store SQL")
        else:
            out.append(ch)
        i += 1
    return "".join(out), count


def _rewrite(sql: str) -> tuple[str, str | None]:
    """Apply the SQLite-to-PostgreSQL rewrites. Returns (sql, identity column or None)."""
    stripped = sql.strip().rstrip(";")
    if re.fullmatch(r"BEGIN\s+IMMEDIATE", stripped, re.I):
        return "BEGIN", None
    create = _CREATE.match(stripped)
    if create is not None:
        # Store modules create their tables and SQLite triggers on first use.
        # pg_schema already provides them, translated, so the statement is
        # satisfied. Anything it does not provide fails closed rather than
        # being created with SQLite types or left without its trigger.
        kind, name = create.group(1).upper(), create.group(2).lower()
        if (kind == "TABLE" and name in MODULE_TABLES) or \
                (kind == "TRIGGER" and name in _MODULE_TRIGGERS):
            return _NO_OP, None
        raise sqlite3.ProgrammingError(f"no PostgreSQL schema for {kind.lower()} {name}")
    match = _INSERT.match(stripped)
    if match is None:
        return stripped, None
    if match.group(1):
        stripped = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", stripped, count=1,
                          flags=re.I) + " ON CONFLICT DO NOTHING"
    key = IDENTITY_KEYS.get(match.group(2).lower())
    if key is not None and not re.search(r"\bRETURNING\b", stripped, re.I):
        stripped += f" RETURNING {key}"
        return stripped, key
    return stripped, None


def _sqlite_error(exc: Exception) -> sqlite3.Error:
    """Map a pg8000 error to the sqlite3 class Store callers already handle."""
    detail = exc.args[0] if exc.args and isinstance(exc.args[0], Mapping) else {}
    code = str(detail.get("C", ""))
    message = str(detail.get("M", "database error"))[:200]
    if code.startswith("23"):
        return sqlite3.IntegrityError(message)
    if code.startswith("42"):
        return sqlite3.ProgrammingError(message)
    return sqlite3.OperationalError(message)


class _Row(tuple):
    """A tuple that also reads by column name, like ``sqlite3.Row``."""

    def __new__(cls, values, index: dict[str, int]):
        row = super().__new__(cls, values)
        row._index = index
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                key = self._index[key]
            except KeyError:
                raise IndexError("No item with that key") from None
        return super().__getitem__(key)

    def keys(self) -> list[str]:
        return list(self._index)


class _Cursor:
    """The part of sqlite3.Cursor that Store uses."""

    def __init__(self, rows: list, rowcount: int, lastrowid: int | None, columns,
                 named: bool = False):
        self._rows = [tuple(r) for r in rows]
        if named and columns:
            index = {c["name"]: i for i, c in enumerate(columns)}
            self._rows = [_Row(r, index) for r in self._rows]
        self._pos = 0
        self.rowcount = rowcount
        self.lastrowid = lastrowid
        self.description = None if not columns else tuple(
            (c["name"], None, None, None, None, None, None) for c in columns)

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self) -> list:
        rows = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rows

    def __iter__(self) -> Iterator[tuple]:
        while (row := self.fetchone()) is not None:
            yield row


class _Connection:
    """Accepts the sqlite3.Connection calls that Store makes, on pg8000.

    ``row_factory = sqlite3.Row`` makes rows readable by column name. With
    ``write_lock`` set, ``BEGIN IMMEDIATE`` also takes that transaction-scoped
    advisory lock, so writers on the same tables run one at a time, as they
    do under SQLite's write lock. With ``pinned_reads``, a plain ``BEGIN``
    starts a read-only REPEATABLE READ transaction, so every read in it sees
    one snapshot, as reads in a SQLite deferred transaction do.
    """

    def __init__(self, native, *, write_lock: int | None = None, pinned_reads: bool = False):
        self._native = native
        self._in_tx = False
        self._write_lock = write_lock
        self._pinned_reads = pinned_reads
        self.row_factory = None

    @property
    def in_transaction(self) -> bool:
        return self._in_tx

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _Cursor:
        immediate = re.fullmatch(r"\s*BEGIN\s+IMMEDIATE\s*;?\s*", sql, re.I) is not None
        if immediate and self._write_lock is not None:
            cursor = self.execute("START TRANSACTION")
            try:
                self.execute(f"SELECT pg_advisory_xact_lock({int(self._write_lock)})")
            except BaseException:
                self.rollback()
                raise
            return cursor
        if self._pinned_reads and re.fullmatch(r"\s*BEGIN\s*;?\s*", sql, re.I):
            sql = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
        rewritten, identity = _rewrite(sql)
        statement, count = _translate(rewritten)
        params = tuple(params)
        if count != len(params):
            raise sqlite3.ProgrammingError("placeholder count does not match parameters")
        verb = statement.split(None, 1)[0].upper() if statement else ""
        try:
            rows = self._native.run(statement, **{f"p{i + 1}": v for i, v in enumerate(params)}) \
                if params else self._native.run(statement)
        except Exception as exc:  # pg8000 raises its own hierarchy
            if verb in ("ROLLBACK", "COMMIT"):
                self._in_tx = False
            raise _sqlite_error(exc) from None
        if verb in ("BEGIN", "START"):
            self._in_tx = True
        elif verb in ("COMMIT", "ROLLBACK", "END"):
            self._in_tx = False
        rows = rows or []
        lastrowid = rows[0][0] if identity and rows else None
        rowcount = self._native.row_count
        return _Cursor([] if identity else rows,
                       -1 if rowcount is None else rowcount, lastrowid,
                       None if identity else self._native.columns,
                       named=self.row_factory is not None)

    def executemany(self, sql: str, seq_of_params) -> _Cursor:
        total = 0
        for params in seq_of_params:
            cur = self.execute(sql, params)
            total += max(cur.rowcount, 0)
        return _Cursor([], total, None, None)

    def commit(self) -> None:
        if self._in_tx:
            self.execute("COMMIT")

    def rollback(self) -> None:
        if self._in_tx:
            self.execute("ROLLBACK")

    def executescript(self, script: str) -> None:
        try:
            self._native.run(script)
        except Exception as exc:
            raise _sqlite_error(exc) from None

    def close(self) -> None:
        try:
            self._native.close()
        except Exception:
            pass


def _is_local(host: str) -> bool:
    if host.startswith("/") or host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def connect(*, host: str | None = None, port: int | None = None, user: str | None = None,
            database: str | None = None, password: str | None = None,
            ssl_context: ssl.SSLContext | None = None, timeout: float = 10):
    """Open a pg8000 native connection from arguments or libpq environment variables."""
    try:
        import pg8000.native
    except ImportError:
        raise RuntimeError("Install requirements-postgres.txt to use the PostgreSQL store") from None
    host = host or os.environ.get("PGHOST") or "localhost"
    port = int(port or os.environ.get("PGPORT") or 5432)
    user = user or os.environ.get("PGUSER") or "postgres"
    database = database or os.environ.get("PGDATABASE") or user
    if password is None:
        password = os.environ.get("PGPASSWORD")
    kwargs: dict[str, Any] = {"user": user, "database": database, "password": password,
                              "timeout": timeout, "application_name": "sportsodds"}
    if host.startswith("/"):
        kwargs["unix_sock"] = f"{host.rstrip('/')}/.s.PGSQL.{port}"
    else:
        kwargs.update(host=host, port=port)
        if ssl_context is None and not _is_local(host):
            ssl_context = ssl.create_default_context()  # verifies certificate and host name
        kwargs["ssl_context"] = ssl_context
    if ssl_context is not None and not (ssl_context.verify_mode == ssl.CERT_REQUIRED
                                        and ssl_context.check_hostname):
        raise ValueError("A remote PostgreSQL connection must verify the server certificate")
    try:
        return pg8000.native.Connection(**kwargs)
    except Exception as exc:
        raise sqlite3.OperationalError("PostgreSQL connection failed") from exc


def open_connection(ddl: str | None, *, schema: str | None = None,
                    write_lock: int | None = None, pinned_reads: bool = False,
                    **connect_kwargs) -> _Connection:
    """Connect, select ``schema`` (created if needed) and apply ``ddl`` under a lock.

    With ``ddl=None`` the connection only reads: nothing is created, and every
    transaction on it is read-only.
    """
    if schema is not None and not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError("Use a lower-case PostgreSQL schema name")
    db = _Connection(connect(**connect_kwargs), write_lock=write_lock,
                     pinned_reads=pinned_reads)
    if ddl is None:
        try:
            if schema is not None:
                db.execute(f"SET search_path TO {schema}")
            db.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        except BaseException:
            db.close()
            raise
        return db
    try:
        if schema is not None:
            db.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            db.execute(f"SET search_path TO {schema}")
        db.execute("START TRANSACTION")
        db.execute(f"SELECT pg_advisory_xact_lock({_LOCK_KEY})")
        db.executescript(ddl)
        db.commit()
    except BaseException:
        db.rollback()
        db.close()
        raise
    return db


class PostgresStore(Store):
    """``Store`` on PostgreSQL. Same methods, same append-only and quota rules."""

    def __init__(self, *, schema: str | None = None, **connect_kwargs):
        self.db = open_connection(postgres_schema(), schema=schema, **connect_kwargs)
