from dataclasses import replace
import unittest

from identity_mock import Caller, Claims, MockOIDC


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.caller = Caller("42", "refs/heads/main", "prod", "core@abc", "rev", "1/1")
        self.roles = {op: "example-" + op for op in ("publish", "plan", "apply", "deploy")}
        self.oidc = MockOIDC("222222222222", "us-east-1", self.roles)
        self.claims = Claims(self.caller, "222222222222", "us-east-1", "example-plan", "plan", "id", 10, 20)

    def test_bound_claims(self):
        for field in vars(self.caller):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.oidc.assume(replace(self.claims, caller=replace(self.caller, **{field: "other"})),
                                 self.caller, "plan", 12)
        for field in ("issuer", "audience", "account", "region", "role", "operation"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.oidc.assume(replace(self.claims, **{field: "other"}), self.caller, "plan", 12)
        with self.assertRaises(ValueError):
            MockOIDC("222222222222", "us-east-1", {**self.roles, "plan": "example-apply"})

    def test_time_and_replay(self):
        for now in (9, 20):
            with self.assertRaises(ValueError):
                self.oidc.assume(self.claims, self.caller, "plan", now)
        self.assertEqual(self.oidc.assume(self.claims, self.caller, "plan", 10),
                         ("222222222222", "example-plan"))
        with self.assertRaises(ValueError):
            self.oidc.assume(self.claims, self.caller, "plan", 11)
