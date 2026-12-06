"""Password verification, sessions, and configuration loading (NFR02)."""

import unittest

from medrec import auth
from medrec.config import ConfigError, load_settings
from tests.helpers import PSYCHIATRIST, STAFF, STAFF_PASSWORD, TempAppTestCase


class TestPasswords(unittest.TestCase):
    def test_correct_and_wrong_password(self):
        stored = auth.hash_password("correct horse", iterations=1000)
        self.assertTrue(auth.verify_password("correct horse", stored))
        self.assertFalse(auth.verify_password("wrong horse", stored))
        self.assertFalse(auth.verify_password("", stored))

    def test_hash_is_salted_and_not_plaintext(self):
        first = auth.hash_password("same password", iterations=1000)
        second = auth.hash_password("same password", iterations=1000)
        self.assertNotEqual(first, second)
        self.assertNotIn("same password", first)

    def test_malformed_or_placeholder_hash_never_matches(self):
        for stored in ("", "replace-with-generated-hash", "pbkdf2_sha256:x:y:z", None):
            self.assertFalse(auth.verify_password("anything", stored))


class TestSessions(TempAppTestCase):
    def test_login_returns_user_with_role(self):
        user = auth.require_user(self.conn, self.staff_token())
        self.assertEqual(user, auth.User(STAFF, "staff"))

        user = auth.require_user(self.conn, self.psychiatrist_token())
        self.assertEqual(user, auth.User(PSYCHIATRIST, "psychiatrist"))

    def test_wrong_password_and_unknown_user_are_denied(self):
        with self.assertRaises(auth.AuthError):
            auth.login(self.conn, self.accounts, STAFF, "not-the-password")
        with self.assertRaises(auth.AuthError):
            auth.login(self.conn, self.accounts, "nobody", STAFF_PASSWORD)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

    def test_missing_or_forged_token_is_denied(self):
        for token in (None, "", "forged-token", 12345):
            with self.assertRaises(auth.AuthError):
                auth.require_user(self.conn, token)

    def test_logout_invalidates_token(self):
        token = self.staff_token()
        auth.logout(self.conn, token)
        with self.assertRaises(auth.AuthError):
            auth.require_user(self.conn, token)

    def test_expired_session_is_denied(self):
        token = self.staff_token()
        with self.conn:
            self.conn.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
        with self.assertRaises(auth.AuthError):
            auth.require_user(self.conn, token)

    def test_role_restriction(self):
        token = self.psychiatrist_token()
        with self.assertRaises(auth.AuthError):
            auth.require_user(self.conn, token, allowed_roles=("staff",))

    def test_raw_token_is_not_stored(self):
        token = self.staff_token()
        stored = self.conn.execute("SELECT token_hash FROM sessions").fetchone()[0]
        self.assertNotEqual(stored, token)


class TestConfig(unittest.TestCase):
    def valid_env(self):
        return {
            "MEDREC_STAFF_USERNAME": "staff_demo",
            "MEDREC_STAFF_PASSWORD_HASH": auth.hash_password("a", iterations=1000),
            "MEDREC_PSYCHIATRIST_USERNAME": "psychiatrist_demo",
            "MEDREC_PSYCHIATRIST_PASSWORD_HASH": auth.hash_password("b", iterations=1000),
        }

    def test_valid_configuration(self):
        settings = load_settings(self.valid_env())
        self.assertEqual(settings.accounts["staff_demo"]["role"], "staff")
        self.assertEqual(settings.accounts["psychiatrist_demo"]["role"], "psychiatrist")

    def test_missing_values_or_placeholder_hash_are_rejected(self):
        placeholder = self.valid_env()
        placeholder["MEDREC_STAFF_PASSWORD_HASH"] = "replace-with-generated-hash"
        for env in ({}, placeholder):
            with self.subTest(env="empty" if not env else "placeholder hash"):
                with self.assertRaises(ConfigError):
                    load_settings(env)

    def test_same_username_for_both_roles_is_rejected(self):
        env = self.valid_env()
        env["MEDREC_PSYCHIATRIST_USERNAME"] = "staff_demo"
        with self.assertRaises(ConfigError):
            load_settings(env)


if __name__ == "__main__":
    unittest.main()
