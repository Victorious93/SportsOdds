"""Static parity between the SQLite store schema and the PostgreSQL translation.

Runs without PostgreSQL. The live checks (triggers, idempotence, collation as
the server reports it) are in pg_tests/ and run in the postgres-schema CI job.
"""
from pathlib import Path
import re
import unittest

from sportsodds.pg_schema import (APPEND_ONLY, MODULE_IMMUTABLE, MODULE_TABLES, SCHEMA_VERSION,
                                  postgres_schema)
from sportsodds.store import Store

# Store modules that create their own tables on first use.
_MODULES = ("reference", "artifacts", "checkpoints", "nflverse_schedule")
_PACKAGE = Path(__file__).resolve().parents[1] / "sportsodds"


def module_ddl() -> tuple[list[str], dict[str, str]]:
    """Read the modules' own SQLite DDL from their source.

    Returns the CREATE TABLE statements and {table: message} for their
    immutability triggers, so the parity checks follow any change there.
    """
    tables, immutable = [], {}
    for name in _MODULES:
        source = (_PACKAGE / f"{name}.py").read_text(encoding="utf-8")
        tables += re.findall(r'"""(CREATE TABLE IF NOT EXISTS \w+ \(.*?\))"""', source, re.S)
        for table, message in re.findall(
                r"ON (\w+) BEGIN\s+SELECT RAISE\(ABORT,'([^']+)'\)", source):
            immutable[table] = message
    return tables, immutable


def sqlite_store_with_module_tables() -> Store:
    store = Store()
    for statement in module_ddl()[0]:
        store.db.execute(statement)
    return store


def pg_tables(ddl: str) -> dict[str, list[tuple[str, str]]]:
    """Map table -> [(column, rest of definition)] for the generated DDL."""
    tables = {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", ddl, re.S):
        cols = []
        for line in body.strip("\n").splitlines():
            match = re.match(r"    (\w+) (.*)", line)
            if match and match.group(1) not in ("PRIMARY", "FOREIGN", "CHECK"):
                cols.append((match.group(1), match.group(2)))
        tables[name] = cols
    return tables


class SchemaParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ddl = postgres_schema()
        cls.pg = pg_tables(cls.ddl)
        store = sqlite_store_with_module_tables()
        try:
            names = [r[0] for r in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
            cls.sqlite = {name: list(store.db.execute(f"PRAGMA table_info({name})"))
                          for name in names}
            cls.sqlite_triggers = {r[0] for r in store.db.execute(
                "SELECT tbl_name FROM sqlite_master WHERE type = 'trigger'")}
        finally:
            store.close()

    def test_same_tables(self):
        self.assertEqual(set(self.pg) - {"schema_meta"}, set(self.sqlite))

    def test_same_columns_in_order(self):
        for table, columns in self.sqlite.items():
            self.assertEqual([c[1] for c in columns], [c for c, _ in self.pg[table]], table)

    def test_types_and_nullability_match(self):
        for table, columns in self.sqlite.items():
            pg = dict(self.pg[table])
            for _cid, name, kind, notnull, _default, pk in columns:
                definition = pg[name]
                if kind == "TEXT":
                    self.assertTrue(definition.startswith('TEXT COLLATE "C"'), (table, name))
                else:
                    self.assertEqual(kind, "INTEGER", (table, name))
                    self.assertRegex(definition, r"^(INTEGER|BIGINT)\b", (table, name))
                # SQLite NOT NULL stays NOT NULL; a single-column key stays the key.
                if notnull:
                    self.assertIn("NOT NULL", definition, (table, name))
                elif pk == 1 and sum(1 for c in columns if c[5]) == 1:
                    self.assertIn("PRIMARY KEY", definition, (table, name))

    def test_every_text_column_uses_byte_order(self):
        for table, columns in self.pg.items():
            for name, definition in columns:
                if definition.startswith("TEXT"):
                    self.assertIn('COLLATE "C"', definition, (table, name))

    def test_module_tables_are_listed(self):
        tables = {re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", t).group(1)
                  for t in module_ddl()[0]}
        self.assertEqual(tables, set(MODULE_TABLES))

    def test_module_triggers_match_sqlite(self):
        immutable = module_ddl()[1]
        self.assertEqual(immutable, MODULE_IMMUTABLE)
        for table, message in immutable.items():
            self.assertIn(f"{table}_immutable BEFORE UPDATE OR DELETE ON {table}", self.ddl)
            self.assertIn(f"sportsodds_immutable('{message}')", self.ddl)
            self.assertIn(f"{table}_no_truncate BEFORE TRUNCATE ON {table}", self.ddl)

    def test_row_ids_are_identities(self):
        for table, column in (("fetches", "fetch_id"), ("news_items", "item_id"),
                              ("watches", "watch_id"), ("evaluations", "evaluation_id"),
                              ("artifact_admission_audit", "audit_id")):
            self.assertIn("GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", dict(self.pg[table])[column])

    def test_append_only_tables_match_sqlite_triggers(self):
        self.assertEqual(set(APPEND_ONLY) | {"watches"}, self.sqlite_triggers)
        for table in APPEND_ONLY:
            self.assertIn(f"{table}_append_only BEFORE UPDATE OR DELETE ON {table}", self.ddl)
            self.assertIn(f"{table}_no_truncate BEFORE TRUNCATE ON {table}", self.ddl)
        self.assertIn("watches_remove_once BEFORE UPDATE ON watches", self.ddl)
        self.assertIn("watches_no_truncate BEFORE TRUNCATE ON watches", self.ddl)

    def test_version_is_recorded_and_guarded(self):
        self.assertIn(f"VALUES (TRUE, {SCHEMA_VERSION})", self.ddl)
        self.assertIn(f"version > {SCHEMA_VERSION}", self.ddl)


if __name__ == "__main__":
    unittest.main()
