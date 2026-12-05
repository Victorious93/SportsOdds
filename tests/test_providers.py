import unittest
from sportsodds.policy import ProviderBudget
from sportsodds.providers import CATALOG, Decision, Kind, preflight

class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.budget = ProviderBudget(True, True, 10, 8)

    def check(self, provider="balldontlie", kind=Kind.SPORTS, **kwargs):
        return preflight(provider, kind, self.budget, **kwargs)

    def test_catalog(self):
        for key in ("balldontlie", "the_odds_api", "opticodds", "gemini",
                    "deepseek", "droidcommand", "victorbots", "victorlinux"):
            self.assertIn(key, CATALOG)
        with self.assertRaises(TypeError):
            CATALOG["fake"] = CATALOG["balldontlie"]

    def test_statmuse_is_optional_and_fail_closed(self):
        self.assertEqual(CATALOG["statmuse"].name, "StatMuse")
        self.assertEqual(self.check("statmuse"), Decision.UNVERIFIED_OPERATION)
        self.assertEqual(self.check("statmuse", operation_terms_verified=True), Decision.UNKNOWN_COST)
        self.assertEqual(preflight("statmuse", Kind.SPORTS, ProviderBudget(),
            operation_terms_verified=True, units=1), Decision.BUDGET_DENIED)
        self.assertEqual(self.check("statmuse", Kind.AI), Decision.WRONG_KIND)

    def test_unknown_and_wrong_kind(self):
        self.assertEqual(self.check("fake"), Decision.UNKNOWN_PROVIDER)
        self.assertEqual(self.check(kind=Kind.AI), Decision.WRONG_KIND)
        self.assertEqual(self.check(kind="sports"), Decision.WRONG_KIND)

    def test_unknown_terms_and_cost(self):
        self.assertEqual(self.check(), Decision.UNVERIFIED_OPERATION)
        for n in (None, 0, -1, True, 1.5):
            self.assertEqual(self.check(operation_terms_verified=True, units=n), Decision.UNKNOWN_COST)

    def test_budget(self):
        self.assertEqual(self.check(operation_terms_verified=True, units=3), Decision.BUDGET_DENIED)
        self.assertEqual(self.check(operation_terms_verified=True, units=2), Decision.PREFLIGHT_OK)

    def test_local_is_not_automatic_authorization(self):
        self.assertEqual(preflight("ollama", Kind.AI, ProviderBudget(),
            operation_terms_verified=True, units=1), Decision.BUDGET_DENIED)

if __name__ == "__main__":
    unittest.main()
