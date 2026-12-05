import tests.isolation  # noqa: F401  # scratch-home guard; keep above agent_comms imports

import unittest


class ConstantsTest(unittest.TestCase):
    def test_codex_0_171_0_generic_terminal_instruction(self):
        from agent_comms.codex_auth_refresh import classify_refresh_failure

        terminal = "Your access token could not be refreshed. Please log out and sign in again."
        self.assertEqual(classify_refresh_failure(terminal), "sign_in_required")
        self.assertIsNone(classify_refresh_failure("Failed to refresh token: 503"))

    def test_classify_only_unambiguous_terminal_messages(self):
        from agent_comms.codex_auth_constants import (
            REFRESH_TOKEN_EXPIRED_MESSAGE as expired,
            REFRESH_TOKEN_INVALIDATED_MESSAGE as revoked,
            REFRESH_TOKEN_REUSED_MESSAGE as reused,
        )
        from agent_comms.codex_auth_refresh import classify_refresh_failure

        self.assertEqual(reused, "Your access token could not be refreshed because your refresh token was already used. Please log out and sign in again.")
        for output, reason in (
            (expired, "expired"),
            (revoked, "revoked"),
            (reused, "reused"),
            (expired + revoked, None),
            (expired + reused, None),
            ("noise", None),
            (None, None),
        ):
            with self.subTest(output=output):
                self.assertEqual(classify_refresh_failure(output), reason)
