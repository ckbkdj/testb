import unittest
from pathlib import Path


class LiveBatchAliasWorkflowTests(unittest.TestCase):
    def _workflow_text(self) -> str:
        return (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch-alias.yml"
        ).read_text(encoding="utf-8")

    def test_workflow_is_manual_only(self):
        workflow = self._workflow_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("target_success_count:", workflow)
        self.assertIn('default: "200"', workflow)

    def test_workflow_runs_dedicated_alias_batch_script(self):
        workflow = self._workflow_text()
        self.assertIn("uv run python scripts/run_live_batch_alias.py", workflow)
        self.assertIn("name: Live Batch Alias", workflow)

    def test_workflow_uses_tag_email_list_and_verbose_logs(self):
        workflow = self._workflow_text()
        self.assertIn('TAG_EMAIL_LIST: ${{ secrets.TAG_EMAIL_LIST }}', workflow)
        self.assertIn('MAIL_READER_PROVIDER: zoho', workflow)
        self.assertIn('COMPACT_LOGS: "0"', workflow)
        self.assertIn('EMAIL_OTP_RESEND_INTERVAL_SECONDS: "15"', workflow)
        self.assertIn('OAUTH_EMAIL_OTP_FETCH_SLICE_SECONDS: "15"', workflow)

    def test_workflow_keeps_zoho_reader_secrets_and_avoids_duck_or_relay_secrets(self):
        workflow = self._workflow_text()
        self.assertIn('ZOHO_EMAIL: ${{ secrets.ZOHO_EMAIL }}', workflow)
        self.assertIn('ZOHO_AUTH_CODE: ${{ secrets.ZOHO_AUTH_CODE }}', workflow)
        self.assertNotIn('duck_token_list', workflow)
        self.assertNotIn('FIREFOX_RELAY_ACCOUNTS_JSON', workflow)


if __name__ == "__main__":
    unittest.main()
