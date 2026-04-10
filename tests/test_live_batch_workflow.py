import unittest
from pathlib import Path


class LiveBatchWorkflowConfigTests(unittest.TestCase):
    def test_live_batch_workflow_runs_every_two_hours(self):
        workflow = (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch.yml"
        ).read_text(encoding="utf-8")

        self.assertIn("- cron: '0 */2 * * *'", workflow)

    def test_live_batch_workflow_uses_pool_max_three(self):
        workflow = (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch.yml"
        ).read_text(encoding="utf-8")

        self.assertIn('EMAIL_POOL_MAX: "3"', workflow)

    def test_live_batch_workflow_uses_refill_threshold_three(self):
        workflow = (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch.yml"
        ).read_text(encoding="utf-8")

        self.assertIn('EMAIL_POOL_REFILL_THRESHOLD: "3"', workflow)

    def test_live_batch_workflow_uses_ten_second_producer_delay(self):
        workflow = (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch.yml"
        ).read_text(encoding="utf-8")

        self.assertIn('PRODUCER_CREATE_DELAY_SECONDS: "10"', workflow)

    def test_live_batch_workflow_sets_fifteen_second_otp_resend_interval(self):
        workflow = (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch.yml"
        ).read_text(encoding="utf-8")

        self.assertIn('EMAIL_OTP_RESEND_INTERVAL_SECONDS: "15"', workflow)
        self.assertIn('OAUTH_EMAIL_OTP_FETCH_SLICE_SECONDS: "15"', workflow)

    def test_live_batch_workflow_uses_fifteen_second_consumer_interval(self):
        workflow = (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "live-batch.yml"
        ).read_text(encoding="utf-8")

        self.assertIn('CONSUMER_DISPATCH_INTERVAL_SECONDS: "15"', workflow)


if __name__ == "__main__":
    unittest.main()
