import unittest
from pathlib import Path


class LiveBatchZohoAliasWorkflowTests(unittest.TestCase):
    def _workflow_text(self) -> str:
        return (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch-zoho-alias.yml"
        ).read_text(encoding="utf-8")

    def test_workflow_is_manual_only(self):
        workflow = self._workflow_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("target_success_count:", workflow)
        self.assertIn('default: "200"', workflow)

    def test_workflow_runs_dedicated_zoho_alias_batch_script(self):
        workflow = self._workflow_text()
        self.assertIn("uv run python scripts/run_live_batch_zoho_alias.py", workflow)
        self.assertIn("name: Live Batch Zoho Alias", workflow)

    def test_workflow_uses_zoho_mail_reader_and_fifteen_second_resend(self):
        workflow = self._workflow_text()
        self.assertIn('COMPACT_LOGS: "0"', workflow)
        self.assertIn('MAIL_READER_PROVIDER: zoho', workflow)
        self.assertIn('EMAIL_OTP_RESEND_INTERVAL_SECONDS: "15"', workflow)
        self.assertIn('OAUTH_EMAIL_OTP_FETCH_SLICE_SECONDS: "15"', workflow)

    def test_workflow_does_not_require_duck_or_relay_pool_secrets(self):
        workflow = self._workflow_text()
        self.assertNotIn('duck_token_list', workflow)
        self.assertNotIn('FIREFOX_RELAY_ACCOUNTS_JSON', workflow)
        self.assertNotIn('EMAIL_POOL_MAX', workflow)
        self.assertNotIn('EMAIL_POOL_REFILL_THRESHOLD', workflow)


if __name__ == "__main__":
    unittest.main()
