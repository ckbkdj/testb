import unittest
from pathlib import Path


class LiveSmokeZohoAliasWorkflowTests(unittest.TestCase):
    def _workflow_text(self) -> str:
        return (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-smoke-zoho-alias.yml"
        ).read_text(encoding="utf-8")

    def test_workflow_is_manual_only(self):
        workflow = self._workflow_text()
        self.assertIn("workflow_dispatch:", workflow)

    def test_workflow_runs_dedicated_zoho_alias_script(self):
        workflow = self._workflow_text()
        self.assertIn("uv run python scripts/run_live_smoke_zoho_alias.py", workflow)
        self.assertIn("name: Live Smoke Zoho Alias", workflow)

    def test_workflow_enables_verbose_mail_reader_and_registration_logs(self):
        workflow = self._workflow_text()
        self.assertIn('COMPACT_LOGS: "0"', workflow)
        self.assertIn('REGISTRATION_DEBUG_LOGS: "1"', workflow)
        self.assertIn('MAIL_READER_DEBUG: "1"', workflow)
        self.assertIn('MAIL_READER_PROVIDER: zoho', workflow)

    def test_workflow_uses_fifteen_second_resend_and_oauth_fetch_slice(self):
        workflow = self._workflow_text()
        self.assertIn('EMAIL_OTP_RESEND_INTERVAL_SECONDS: "15"', workflow)
        self.assertIn('OAUTH_EMAIL_OTP_FETCH_SLICE_SECONDS: "15"', workflow)

    def test_workflow_does_not_require_duck_or_relay_secrets(self):
        workflow = self._workflow_text()
        self.assertNotIn('duck_token_list', workflow)
        self.assertNotIn('FIREFOX_RELAY_ACCOUNTS_JSON', workflow)


if __name__ == "__main__":
    unittest.main()
