import unittest
from dataclasses import replace
from sportsodds.session_policy import (
    AccessTier, ConnectionType, Profile, Result, Session, authorize, quota_key,
)

class SessionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.profile = Profile("p1", "owner1", "gemini", ConnectionType.API,
                               AccessTier.FREE, "vault:1", "billing:1",
                               True, True, frozenset({"chat"}))
        self.session = Session("s1", "owner1", frozenset({"p1"}), True)

    def test_explicit_grant(self):
        self.assertEqual(authorize(self.session,self.profile,"chat"),Result.PREFLIGHT_OK)
        self.assertEqual(authorize(replace(self.session,enabled=False),self.profile,"chat"),Result.DENIED)
        self.assertEqual(authorize(self.session,replace(self.profile,enabled=False),"chat"),Result.DENIED)

    def test_tenant_and_profile_isolation(self):
        for s in (replace(self.session,tenant_id="other"),replace(self.session,profile_ids=frozenset())):
            self.assertEqual(authorize(s,self.profile,"chat"),Result.DENIED)

    def test_terms_operations_and_paid(self):
        self.assertEqual(authorize(self.session,replace(self.profile,terms_verified=False),"chat"),Result.TERMS_UNVERIFIED)
        self.assertEqual(authorize(self.session,self.profile,"execute"),Result.OPERATION_DENIED)
        self.assertEqual(authorize(self.session,replace(self.profile,tier=AccessTier.PAID),"chat"),Result.SPENDING_DISABLED)

    def test_shared_quota(self):
        other=replace(self.profile,profile_id="p2",tenant_id="owner2",credential_ref="vault:2")
        self.assertEqual(quota_key(self.profile),quota_key(other))
        self.assertNotEqual(quota_key(self.profile),quota_key(replace(other,quota_subject="billing:2")))

    def test_mcp_and_fleet(self):
        mcp=replace(self.profile,provider_id="custom",connection_type=ConnectionType.MCP)
        self.assertEqual(authorize(self.session,mcp,"chat"),Result.PREFLIGHT_OK)
        self.assertEqual(authorize(self.session,mcp,"shell"),Result.OPERATION_DENIED)
        fleet=replace(self.profile,provider_id="victorbots",connection_type=ConnectionType.FLEET)
        self.assertEqual(authorize(self.session,fleet,"chat"),Result.PREFLIGHT_OK)
        self.assertEqual(authorize(self.session,replace(fleet,provider_id="gemini"),"chat"),Result.DENIED)

    def test_unknown_provider_or_missing_reference(self):
        for p in (replace(self.profile,provider_id="fake"),replace(self.profile,credential_ref=""),replace(self.profile,quota_subject="")):
            self.assertEqual(authorize(self.session,p,"chat"),Result.DENIED)
