import io
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

fake_curl_cffi = types.ModuleType("curl_cffi")
try:
    from curl_cffi import requests as real_requests
except Exception:
    class _FakeSession:
        def __init__(self, *args, **kwargs):
            self.headers = {}
            self.proxies = {}
            self.cookies = types.SimpleNamespace(set=lambda *a, **k: None)

    real_requests = types.SimpleNamespace(Session=_FakeSession)

fake_curl_cffi.requests = real_requests
sys.modules.setdefault("curl_cffi", fake_curl_cffi)

from firetest.orchestration.email_queue_consumer import ConsumerStats, consume_next_email
from firetest.storage.duck_registry import list_used_duck_emails
from firetest.storage.email_queue import append_email, list_emails


@dataclass
class DummyResult:
    success: bool
    email: str
    error_message: str = ""
    token_json_path: str = ""


class ConsumerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.queue_file = self.base / "email.txt"
        self.use_list_file = self.base / "duck_use_list.txt"

    def tearDown(self):
        self.temp_dir.cleanup()

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_registration_failure_removes_email_and_counts_failure(self, engine_cls, delete_address):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=False,
            email="gap-regulate-haunt@mozmail.com",
            error_message="注册失败: unsupported_email",
        )
        stats = ConsumerStats()

        self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))
        self.assertEqual(list_emails(queue_file=self.queue_file), [])
        self.assertEqual(stats.failed, 1)
        delete_address.assert_called_once_with("gap-regulate-haunt@mozmail.com")

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_registration_failure_logs_cpa_failure_line(self, engine_cls, delete_address):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=False,
            email="gap-regulate-haunt@mozmail.com",
            error_message="注册失败: unsupported_email",
        )
        stats = ConsumerStats()

        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))

        rendered = output.getvalue()
        self.assertIn("[gap-regulate-haunt]    ❌CPA 上传失败:unsupported_email", rendered)
        self.assertIn("[email] 当前 Email 池内数量：0", rendered)
        self.assertIn("[account] 已成功：0  已失败：1", rendered)
        delete_address.assert_called_once_with("gap-regulate-haunt@mozmail.com")

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_consume_next_email_claims_email_before_processing(self, engine_cls, delete_address):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        stats = ConsumerStats()

        def fake_run():
            self.assertEqual(list_emails(queue_file=self.queue_file), [])
            return DummyResult(
                success=False,
                email="gap-regulate-haunt@mozmail.com",
                error_message="注册失败: unsupported_email",
            )

        engine_cls.return_value.run.side_effect = fake_run

        self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))
        self.assertEqual(list_emails(queue_file=self.queue_file), [])
        self.assertEqual(stats.failed, 1)
        delete_address.assert_called_once_with("gap-regulate-haunt@mozmail.com")

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_oauth_failure_removes_email_and_counts_failure(self, engine_cls, delete_address):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=False,
            email="gap-regulate-haunt@mozmail.com",
            error_message="OAuth Token 获取失败: add-phone",
            token_json_path="/tmp/gap-regulate-haunt@mozmail.com.json",
        )
        stats = ConsumerStats()

        self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))
        self.assertEqual(list_emails(queue_file=self.queue_file), [])
        self.assertEqual(stats.failed, 1)
        delete_address.assert_called_once_with("gap-regulate-haunt@mozmail.com")

    @mock.patch("firetest.orchestration.email_queue_consumer.legacy._upload_token_json", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_cpa_success_removes_email_and_counts_success(self, engine_cls, delete_address, upload_token_json):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=True,
            email="gap-regulate-haunt@mozmail.com",
            token_json_path="/tmp/gap-regulate-haunt@mozmail.com.json",
        )
        stats = ConsumerStats()

        self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))
        self.assertEqual(list_emails(queue_file=self.queue_file), [])
        self.assertEqual(stats.succeeded, 1)
        upload_token_json.assert_called_once_with("/tmp/gap-regulate-haunt@mozmail.com.json")
        delete_address.assert_called_once_with("gap-regulate-haunt@mozmail.com")

    @mock.patch("firetest.orchestration.email_queue_consumer.legacy._upload_token_json", side_effect=[False, False, False])
    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_cpa_three_failures_removes_email_and_counts_failure(self, engine_cls, delete_address, upload_token_json):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=True,
            email="gap-regulate-haunt@mozmail.com",
            token_json_path="/tmp/gap-regulate-haunt@mozmail.com.json",
        )
        stats = ConsumerStats()

        self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, upload_retry_seconds=0, duck_use_list_file=self.use_list_file))
        self.assertEqual(list_emails(queue_file=self.queue_file), [])
        self.assertEqual(stats.failed, 1)
        self.assertEqual(upload_token_json.call_count, 3)
        delete_address.assert_called_once_with("gap-regulate-haunt@mozmail.com")

    @mock.patch("firetest.orchestration.email_queue_consumer.legacy._upload_token_json", side_effect=[False, False, False])
    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_cpa_three_failures_use_compact_failure_log_contract(self, engine_cls, delete_address, upload_token_json):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=True,
            email="gap-regulate-haunt@mozmail.com",
            token_json_path="/tmp/gap-regulate-haunt@mozmail.com.json",
        )
        stats = ConsumerStats()

        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, upload_retry_seconds=0, duck_use_list_file=self.use_list_file))

        rendered = output.getvalue()
        self.assertIn("[gap-regulate-haunt]    ❌CPA 上传失败:", rendered)
        self.assertNotIn("重试三次后，CPA上传失败", rendered)
        self.assertEqual(upload_token_json.call_count, 3)
        delete_address.assert_called_once_with("gap-regulate-haunt@mozmail.com")

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.legacy._upload_token_json", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_duck_email_success_adds_to_used_list_without_relay_delete(self, engine_cls, upload_token_json, delete_address):
        append_email("fresh@duck.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=True,
            email="fresh@duck.com",
            token_json_path="/tmp/fresh@duck.com.json",
        )
        stats = ConsumerStats()

        self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))

        self.assertEqual(list_used_duck_emails(use_list_file=self.use_list_file), ["fresh@duck.com"])
        self.assertEqual(stats.succeeded, 1)
        delete_address.assert_not_called()
        upload_token_json.assert_called_once_with("/tmp/fresh@duck.com.json")

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_duck_email_failure_adds_to_used_list_without_relay_delete(self, engine_cls, delete_address):
        append_email("failed@duck.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=False,
            email="failed@duck.com",
            error_message="注册失败: duplicate",
        )
        stats = ConsumerStats()

        self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))

        self.assertEqual(list_used_duck_emails(use_list_file=self.use_list_file), ["failed@duck.com"])
        self.assertEqual(stats.failed, 1)
        delete_address.assert_not_called()

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_duck_email_uses_duckmail_provider_for_registration(self, engine_cls, delete_address):
        append_email("fresh@duck.com", queue_file=self.queue_file)
        engine_cls.return_value.run.return_value = DummyResult(
            success=False,
            email="fresh@duck.com",
            error_message="注册失败: timeout",
        )

        self.assertTrue(consume_next_email(queue_file=self.queue_file, duck_use_list_file=self.use_list_file))

        self.assertEqual(engine_cls.call_args.kwargs["provider"], "duckmail")
        self.assertEqual(engine_cls.call_args.kwargs["mailbox_email"], "fresh@duck.com")
        delete_address.assert_not_called()

    @mock.patch("firetest.orchestration.email_queue_consumer.firefox_relay.delete_address", return_value=True)
    @mock.patch("firetest.orchestration.email_queue_consumer.RegistrationEngine")
    def test_duck_email_already_in_used_list_is_dropped_before_engine_run(self, engine_cls, delete_address):
        self.use_list_file.write_text("dup@duck.com\n", encoding="utf-8")
        append_email("dup@duck.com", queue_file=self.queue_file)
        stats = ConsumerStats()

        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(consume_next_email(queue_file=self.queue_file, stats=stats, duck_use_list_file=self.use_list_file))

        self.assertEqual(list_emails(queue_file=self.queue_file), [])
        self.assertEqual(stats.snapshot(), (0, 0))
        engine_cls.return_value.run.assert_not_called()
        delete_address.assert_not_called()
        self.assertIn("[duckmail] 丢弃已用地址: dup@duck.com", output.getvalue())


if __name__ == "__main__":
    unittest.main()
