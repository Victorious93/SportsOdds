import hashlib
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from pathlib import Path
from sportsodds.artifacts import ArtifactAdmission,ArtifactGrant
from sportsodds.session_policy import Session
from sportsodds.store import Store

NOW=datetime(2026,12,5,tzinfo=timezone.utc)
BODY=b"synthetic fixture"
class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=str(Path(self.temp.name)/"data.db")
        self.s=Store(self.path)
        self.addCleanup(lambda:self.s.close())
        self.s.save_session(Session("s","t",frozenset(),True))
        self.s.save_session(Session("other","t",frozenset(),True))
        self.s.save_session(Session("s2","t2",frozenset(),True))
        self.now=NOW
        self.a=ArtifactAdmission(self.s,clock=lambda:self.now)
        self.g=ArtifactGrant("grant","t","s","source","rev1","fixture.csv","identity",
            hashlib.sha256(BODY).hexdigest(),1024,"fixture-license","review1","reviewer",
            NOW-timedelta(hours=1),NOW-timedelta(days=2),NOW-timedelta(days=1),
            NOW+timedelta(days=1),True)

    def admit(self,body=BODY,tenant="t",session="s",purpose="identity",cutoff=NOW):
        return self.a.admit(tenant,session,"grant",purpose,body,as_of=cutoff)

    def test_approval_and_admission_survive_restart(self):
        self.a.approve(self.g)
        self.a.approve(self.g)
        self.s.close()
        self.s=Store(self.path)
        self.a=ArtifactAdmission(self.s,clock=lambda:self.now)
        r=self.admit()
        self.assertTrue(r.allowed)
        self.assertEqual(r.body,BODY)
        self.assertEqual(r.grant,self.g)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM artifact_grants").fetchone()[0],1)

    def test_default_deny_scope_and_purpose(self):
        self.assertFalse(self.admit().allowed)
        self.a.approve(self.g)
        for r in (self.admit(tenant="t2",session="s2"),
                  self.admit(session="other"),self.admit(purpose="training")):
            self.assertEqual(r.reason,"access_denied")
            self.assertIsNone(r.body)

    def test_digest_size_and_mutability(self):
        self.a.approve(self.g)
        self.assertEqual(self.admit(b"changed").reason,"digest_mismatch")
        for data in (b"",bytearray(BODY),b"x"*1025):
            self.assertEqual(self.admit(data).reason,"invalid_payload_size_or_type")

    def test_cutoff_and_expiry(self):
        self.a.approve(self.g)
        for cutoff in (NOW-timedelta(seconds=1),NOW+timedelta(seconds=1)):
            self.assertEqual(self.admit(cutoff=cutoff).reason,"approval_not_current_at_cutoff")
        self.now=NOW+timedelta(days=1)
        self.assertFalse(self.admit().allowed)

    def test_revocation_and_session_disable(self):
        self.a.approve(self.g)
        self.assertFalse(self.a.revoke("t2","grant"))
        self.assertTrue(self.a.revoke("t","grant"))
        self.assertEqual(self.admit().reason,"revoked")
        with self.assertRaises(ValueError):
            self.a.approve(self.g)
        self.a.approve(replace(self.g,grant_id="new"))
        self.s.save_session(Session("s","t",frozenset(),False))
        self.assertFalse(self.a.admit("t","s","new","identity",BODY,as_of=NOW).allowed)

    def test_conflicting_revision_and_invalid_approval(self):
        self.a.approve(self.g)
        for g in (replace(self.g,purpose="different"),replace(self.g,grant_id="other",sha256="0"*64),
                  replace(self.g,grant_id="bad",rights_verified=False),
                  replace(self.g,grant_id="bad",coverage_end=NOW+timedelta(days=1)),
                  replace(self.g,grant_id="bad",max_bytes=True),
                  replace(self.g,grant_id="bad",revision="../path")):
            with self.assertRaises(ValueError):
                self.a.approve(g)

    def test_audit_append_only(self):
        self.a.approve(self.g)
        self.admit()
        self.admit(b"changed")
        self.assertEqual(self.s.db.execute("SELECT outcome,reason FROM artifact_admission_audit ORDER BY audit_id").fetchall(),
            [("allowed","admitted"),("denied","digest_mismatch")])
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.db.execute("DELETE FROM artifact_admission_audit")
