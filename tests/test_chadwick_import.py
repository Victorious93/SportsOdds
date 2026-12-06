import hashlib
import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from sportsodds import chadwick
from sportsodds.artifacts import ArtifactAdmission,ArtifactGrant
from sportsodds.chadwick_import import (import_register,ShardInput,SnapshotDenied,
    SOURCE_ID,PURPOSE,LICENSE_ID)
from sportsodds.session_policy import Session
from sportsodds.store import Store

NOW=datetime(2026,12,5,tzinfo=timezone.utc)
HEADER=b"key_uuid,key_mlbam,key_retro,key_bbref,key_bbref_minors,key_fangraphs\n"
UID="00000000-0000-4000-8000-000000000001"

class AdmittedRegisterTests(unittest.TestCase):
    def setUp(self):
        self.s=Store()
        self.addCleanup(self.s.close)
        self.s.save_session(Session("s","t",frozenset(),True))
        self.s.save_session(Session("other","t",frozenset(),True))
        self.s.save_session(Session("s2","t2",frozenset(),True))
        self.a=ArtifactAdmission(self.s,clock=lambda:NOW)
        self.grants=[]
        self.shards=[]
        for i,name in enumerate(sorted(chadwick.SHARDS)):
            data=HEADER+(f"{UID},42,retro1,bb1,,123\n".encode() if i==0 else b"")
            g=ArtifactGrant(f"g{i}","t","s",SOURCE_ID,"a"*40,name,PURPOSE,
                hashlib.sha256(data).hexdigest(),1024,LICENSE_ID,"review","reviewer",
                NOW-timedelta(hours=1),NOW-timedelta(days=2),NOW-timedelta(days=1),
                NOW+timedelta(days=1),True)
            self.grants.append(g)
            self.shards.append(ShardInput(g.grant_id,data))

    def approve(self,change=None):
        for i,g in enumerate(self.grants):
            self.a.approve(change(g) if i==0 and change else g)

    def run_import(self,shards=None,tenant="t",session="s",cutoff=NOW):
        return import_register(self.a,tenant,session,
            tuple(self.shards) if shards is None else shards,as_of=cutoff)

    def test_complete_snapshot(self):
        self.approve()
        r=self.run_import()
        self.assertEqual(r.lookup("key_mlbam","42",as_of=NOW),(UID,))
        self.assertEqual((r.tenant_id,r.session_id),("t","s"))
        self.assertEqual(r.acquired_at,NOW-timedelta(hours=1))
        self.assertEqual(r.known_at,NOW)
        self.assertEqual(len(set(r.audit_ids)),16)
        self.assertEqual(r.index.revision,"a"*40)
        with self.assertRaises(ValueError):
            r.lookup("key_mlbam","42",as_of=NOW-timedelta(seconds=1))

    def test_unapproved_or_revoked_never_parses(self):
        with patch.object(chadwick,"build_index") as parser:
            with self.assertRaises(SnapshotDenied):
                self.run_import()
            self.approve()
            self.a.revoke("t","g15")
            with self.assertRaises(SnapshotDenied):
                self.run_import()
            parser.assert_not_called()

    def test_wrong_scope_and_cutoff(self):
        self.approve()
        for tenant,session,at in (("t2","s2",NOW),("t","other",NOW),
            ("t","s",NOW-timedelta(seconds=1)),("t","s",NOW+timedelta(seconds=1))):
            with self.assertRaises(SnapshotDenied):
                self.run_import(tenant=tenant,session=session,cutoff=at)

    def test_wrong_source(self):
        self.approve(lambda g:replace(g,source_id="other"))
        with self.assertRaises(SnapshotDenied):
            self.run_import()

    def test_wrong_license(self):
        self.approve(lambda g:replace(g,license_id="other"))
        with self.assertRaises(SnapshotDenied):
            self.run_import()

    def test_mixed_revision(self):
        self.approve(lambda g:replace(g,revision="b"*40))
        with self.assertRaises(SnapshotDenied):
            self.run_import()

    def test_mixed_coverage(self):
        self.approve(lambda g:replace(g,coverage_start=NOW-timedelta(days=3)))
        with self.assertRaises(SnapshotDenied):
            self.run_import()

    def test_missing_duplicate_tampered_or_mutable_shards(self):
        self.approve()
        shards=tuple(self.shards)
        for bad in (shards[:-1],shards[:-1]+(shards[0],),
            (replace(shards[0],body=b"modified"),)+shards[1:],
            (replace(shards[0],body=bytearray(shards[0].body)),)+shards[1:]):
            with self.assertRaises(SnapshotDenied):
                self.run_import(bad)
