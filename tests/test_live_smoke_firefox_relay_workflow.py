import unittest
from pathlib import Path


class LiveSmokeFirefoxRelayWorkflowTests(unittest.TestCase):
    def _workflow_text(self) -> str:
        return (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-smoke-firefox-relay.yml"
        ).read_text(encoding="utf-8")

    def test_workflow_is_manual_only(self):
        workflow = self._workflow_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("recycle_relay_if_full:", workflow)

    def test_workflow_runs_dedicated_firefox_relay_smoke_script(self):
        workflow = self._workflow_text()
        self.assertIn("uv run python scripts/run_live_smoke_firefox_relay.py", workflow)
        self.assertIn("name: Live Smoke Firefox Relay", workflow)

    def test_workflow_uses_relay_and_zoho_secrets_only(self):
        workflow = self._workflow_text()
        self.assertIn('FIREFOX_RELAY_ACCOUNTS_JSON: ${{ secrets.FIREFOX_RELAY_ACCOUNTS_JSON }}', workflow)
        self.assertIn('MAIL_READER_PROVIDER: zoho', workflow)
        self.assertIn('FIREFOX_RELAY_WARMUP_SECONDS: "45"', workflow)
        self.assertIn('ZOHO_EMAIL: ${{ secrets.ZOHO_EMAIL }}', workflow)
        self.assertIn('UPLOAD_API_URL: ${{ secrets.UPLOAD_API_URL }}', workflow)
        self.assertNotIn('duck_token_list', workflow)
        self.assertNotIn('TAG_EMAIL_LIST', workflow)


if __name__ == "__main__":
    unittest.main()
