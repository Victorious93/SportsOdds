import hashlib
import unittest
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from unittest.mock import patch

from sportsodds import chadwick as c

AT = datetime(2026, 12, 5, tzinfo=timezone.utc)
REV = "a" * 40
HEADER = b"key_uuid,key_mlbam,key_retro,key_bbref,key_bbref_minors,key_fangraphs\n"
U1 = "00000000-0000-4000-8000-000000000001"
U2 = "10000000-0000-4000-8000-000000000002"


def asset(name, data):
    return c.Artifact(name, hashlib.sha256(data).hexdigest(), data)


def snapshot(rows=None):
    if rows is None:
        rows = { "people-0.csv": f"{U1},42,retro1,bb1,,123\n".encode(),
                 "people-1.csv": f"{U2},43,retro2,bb2,,124\n".encode() }
    return tuple(asset(n, HEADER + rows.get(n, b"")) for n in sorted(c.SHARDS))


class ChadwickTests(unittest.TestCase):
    def test_exact_lookup_and_provenance(self):
        idx = c.build_index(REV, AT, snapshot())
        self.assertEqual(idx.lookup("key_mlbam", "42", as_of=AT), (U1,))
        self.assertEqual(idx.lookup("key_bbref", "bb1", as_of=AT), (U1,))
        self.assertEqual(idx.lookup("key_fangraphs", "42", as_of=AT), ())
        self.assertEqual(idx.lookup("key_mlbam", "999", as_of=AT), ())
        self.assertEqual(idx.rows, 2)
        self.assertEqual(len(idx.digests), 16)
        self.assertIn(REV, idx.source_ref)
        self.assertIn("ODC-BY", c.ATTRIBUTION)
        with self.assertRaises(TypeError):
            idx.matches[("key_mlbam", "42")] = (U2,)

    def test_ambiguous_is_not_auto_resolved(self):
        idx = c.build_index(REV, AT, snapshot({
            "people-0.csv": f"{U1},42,,,,\n".encode(),
            "people-1.csv": f"{U2},42,,,,\n".encode()}))
        self.assertEqual(idx.lookup("key_mlbam", "42", as_of=AT), (U1, U2))

    def test_cutoff_and_query_validation(self):
        idx = c.build_index(REV, AT, snapshot())
        for namespace, value, cutoff in [
            ("key_mlbam", "42", AT - timedelta(seconds=1)),
            ("key_mlbam", "42", AT.replace(tzinfo=None)),
            ("balldontlie", "42", AT),
            ("key_mlbam", "042", AT), ("key_mlbam", "0", AT),
            ("key_mlbam", "-1", AT), ("key_bbref", "", AT)]:
            with self.subTest(namespace=namespace, value=value, cutoff=cutoff):
                with self.assertRaises(ValueError):
                    idx.lookup(namespace, value, as_of=cutoff)

    def test_manifest_requirements(self):
        data = snapshot()
        for artifacts in (data[:-1], data[:-1] + (data[0],),
                          (replace(data[0], sha256="0"*64),) + data[1:]):
            with self.assertRaises(ValueError):
                c.build_index(REV, AT, artifacts)
        with self.assertRaises(ValueError):
            c.build_index("main", AT, data)
        with self.assertRaises(ValueError):
            c.build_index(REV, AT.replace(tzinfo=None), data)

    def test_schema_invalid_row_and_duplicate_uuid(self):
        for row in (b"bad-uuid,42,,,,\n", f"{U1},0,,,,\n".encode(),
                    f"{U1},42,,,,,extra\n".encode(), f"{U1},42\n".encode(),
                    f"{U1},42,,,,\n{U1},43,,,,\n".encode()):
            with self.subTest(row=row):
                with self.assertRaises(ValueError):
                    c.build_index(REV, AT, snapshot({"people-0.csv":row}))
        data = snapshot()
        for header in (b"key_uuid\n", HEADER.rstrip(b"\n")+b",key_uuid\n"):
            with self.assertRaises(ValueError):
                c.build_index(REV, AT, (asset(data[0].filename, header),)+data[1:])

    def test_limits_and_empty(self):
        with patch.object(c, "MAX_SHARD_BYTES", 5):
            with self.assertRaises(ValueError):
                c.build_index(REV, AT, snapshot())
        with patch.object(c, "MAX_TOTAL_ROWS", 1):
            with self.assertRaises(ValueError):
                c.build_index(REV, AT, snapshot())
        with patch.object(c, "MAX_SHARD_ROWS", 0):
            with self.assertRaises(ValueError):
                c.build_index(REV, AT, snapshot())
        with self.assertRaises(ValueError):
            c.build_index(REV, AT, snapshot({}))
