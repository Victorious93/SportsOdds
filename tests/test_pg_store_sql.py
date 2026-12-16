"""SQL translation and connection rules of the PostgreSQL store. No database or driver needed."""
import ssl
import sqlite3
import unittest
from unittest import mock

from sportsodds import pg_store
from sportsodds.pg_store import _rewrite, _sqlite_error, _translate


class TranslateTests(unittest.TestCase):
    def test_placeholders_become_named(self):
        self.assertEqual(_translate("SELECT a FROM t WHERE x = ? AND y = ?"),
                         ("SELECT a FROM t WHERE x = :p1 AND y = :p2", 2))

    def test_quoted_text_is_untouched(self):
        sql, count = _translate("SELECT '?', \"col?\" FROM t WHERE a = 'it''s ?' AND b = ?")
        self.assertEqual(count, 1)
        self.assertEqual(sql, "SELECT '?', \"col?\" FROM t WHERE a = 'it''s ?' AND b = :p1")

    def test_bare_colon_is_refused(self):
        with self.assertRaises(sqlite3.ProgrammingError):
            _translate("SELECT a::text FROM t")

    def test_comments_are_not_placeholders(self):
        sql, count = _translate("SELECT a -- why? see note: x\nFROM t /* is it? a:b */ WHERE x = ?")
        self.assertEqual(count, 1)
        self.assertEqual(sql, "SELECT a -- why? see note: x\nFROM t /* is it? a:b */ WHERE x = :p1")

    def test_trailing_line_comment(self):
        self.assertEqual(_translate("SELECT ? -- last?"), ("SELECT :p1 -- last?", 1))

    def test_dashes_inside_quotes_are_text(self):
        self.assertEqual(_translate("SELECT '--?' WHERE a = ?"), ("SELECT '--?' WHERE a = :p1", 1))

    def test_nested_or_open_block_comment_is_refused(self):
        for bad in ("SELECT 1 /* a /* b */ c */", "SELECT ? /* open"):
            with self.assertRaises(sqlite3.ProgrammingError):
                _translate(bad)


class RewriteTests(unittest.TestCase):
    def test_begin_immediate(self):
        self.assertEqual(_rewrite("BEGIN IMMEDIATE"), ("BEGIN", None))

    def test_insert_or_ignore(self):
        sql, key = _rewrite("INSERT OR IGNORE INTO quota_usage (a) SELECT ?")
        self.assertEqual(sql, "INSERT INTO quota_usage (a) SELECT ? ON CONFLICT DO NOTHING")
        self.assertIsNone(key)

    def test_identity_insert_returns_key(self):
        self.assertEqual(_rewrite("INSERT INTO fetches (a) VALUES (?)"),
                         ("INSERT INTO fetches (a) VALUES (?) RETURNING fetch_id", "fetch_id"))
        self.assertEqual(_rewrite("insert into watches (a) values (?)")[1], "watch_id")
        self.assertIsNone(_rewrite("INSERT INTO observations VALUES (?)")[1])

    def test_module_ddl_is_satisfied_by_the_schema(self):
        no_op = ("SELECT 1 WHERE FALSE", None)
        self.assertEqual(_rewrite("CREATE TABLE IF NOT EXISTS artifact_grants (x TEXT)"), no_op)
        self.assertEqual(_rewrite("""CREATE TRIGGER IF NOT EXISTS bdl_reference_no_update
            BEFORE UPDATE ON bdl_reference_records BEGIN
            SELECT RAISE(ABORT,'reference evidence is immutable'); END"""), no_op)

    def test_unknown_ddl_fails_closed(self):
        for sql in ("CREATE TABLE IF NOT EXISTS worker_jobs (x TEXT)",
                    "CREATE TRIGGER IF NOT EXISTS new_guard BEFORE DELETE ON fetches BEGIN END"):
            with self.assertRaises(sqlite3.ProgrammingError):
                _rewrite(sql)


class ErrorMappingTests(unittest.TestCase):
    def test_codes_map_to_sqlite_classes(self):
        def err(code, message="m"):
            return Exception({"C": code, "M": message, "S": "ERROR"})
        self.assertIsInstance(_sqlite_error(err("23505")), sqlite3.IntegrityError)
        self.assertIsInstance(_sqlite_error(err("23001")), sqlite3.IntegrityError)
        self.assertIsInstance(_sqlite_error(err("42703")), sqlite3.ProgrammingError)
        self.assertIsInstance(_sqlite_error(err("08006")), sqlite3.OperationalError)
        self.assertIsInstance(_sqlite_error(Exception("no detail")), sqlite3.OperationalError)
        self.assertLessEqual(len(str(_sqlite_error(err("XX000", "x" * 999)))), 200)


class ConnectionRuleTests(unittest.TestCase):
    def test_remote_host_requires_verified_tls(self):
        unverified = ssl.create_default_context()
        unverified.check_hostname = False
        unverified.verify_mode = ssl.CERT_NONE
        fake = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"pg8000": fake, "pg8000.native": fake.native}):
            with self.assertRaises(ValueError):
                pg_store.connect(host="db.example.org", ssl_context=unverified, password="x")
            pg_store.connect(host="db.example.org", password="x")
            context = fake.native.Connection.call_args.kwargs["ssl_context"]
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            pg_store.connect(host="127.0.0.1", password="x")
            self.assertIsNone(fake.native.Connection.call_args.kwargs["ssl_context"])
            pg_store.connect(host="/var/run/postgresql", port=5433, password="x")
            self.assertEqual(fake.native.Connection.call_args.kwargs["unix_sock"],
                             "/var/run/postgresql/.s.PGSQL.5433")

    def test_missing_driver_is_explained(self):
        with mock.patch.dict("sys.modules", {"pg8000": None, "pg8000.native": None}):
            with self.assertRaisesRegex(RuntimeError, "requirements-postgres.txt"):
                pg_store.connect(host="127.0.0.1")

    def test_schema_name_is_checked_before_connecting(self):
        with self.assertRaises(ValueError):
            pg_store.PostgresStore(schema="bad; DROP")


if __name__ == "__main__":
    unittest.main()
