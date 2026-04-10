import sys
import types
import unittest
from contextlib import redirect_stdout
from io import StringIO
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

from firetest.runtime.mailbox_services import build_mailbox_service
import firetest.legacy.register_legacy as legacy


class FakeRegisterClient:
    def __init__(self):
        self._preset_firefox_relay_address = "gap-regulate-haunt@mozmail.com"

    def create_firefox_relay_email(self):
        return self._preset_firefox_relay_address, "", ""


class FirefoxRelayProviderTests(unittest.TestCase):
    def test_build_mailbox_service_supports_firefox_relay(self):
        service = build_mailbox_service(FakeRegisterClient(), "firefox_relay")
        mailbox = service.create_mailbox()

        self.assertEqual(mailbox.email, "gap-regulate-haunt@mozmail.com")
        self.assertEqual(mailbox.provider, "firefox_relay")

    @mock.patch("firetest.providers.readers.qq_mail_reader.fetch_verification_code_for_recipient", return_value="123456")
    def test_legacy_wait_for_verification_email_uses_qq_reader_for_firefox_relay(self, fetch_code):
        register = legacy.ChatGPTRegister(proxy=None, tag="relay-test")

        with mock.patch.dict("os.environ", {"MAIL_READER_PROVIDER": "qq"}, clear=False):
            code = register.wait_for_verification_email(
                "",
                timeout=10,
                email="gap-regulate-haunt@mozmail.com",
                provider="firefox_relay",
                stage="register",
            )

        self.assertEqual(code, "123456")
        fetch_code.assert_called_once_with(
            "gap-regulate-haunt@mozmail.com",
            poll_timeout_seconds=10,
        )

    @mock.patch("firetest.providers.readers.zoho_mail_reader.fetch_verification_code_for_recipient", return_value="654321")
    def test_legacy_wait_for_verification_email_uses_zoho_reader_when_configured(self, fetch_code):
        register = legacy.ChatGPTRegister(proxy=None, tag="relay-test")

        with mock.patch.dict("os.environ", {"MAIL_READER_PROVIDER": "zoho"}, clear=False):
            code = register.wait_for_verification_email(
                "",
                timeout=10,
                email="gap-regulate-haunt@mozmail.com",
                provider="firefox_relay",
                stage="register",
            )

        self.assertEqual(code, "654321")
        fetch_code.assert_called_once_with(
            "gap-regulate-haunt@mozmail.com",
            poll_timeout_seconds=10,
        )

    @mock.patch("firetest.legacy.register_legacy.time.sleep", return_value=None)
    @mock.patch("firetest.legacy.register_legacy.time.time", side_effect=[0, 0.1, 0.1, 2.0])
    @mock.patch("firetest.providers.readers.zoho_mail_reader.fetch_verification_code_for_recipient", return_value="246810")
    def test_legacy_wait_for_verification_email_uses_mail_reader_for_duckmail(self, fetch_code, _time, _sleep):
        register = legacy.ChatGPTRegister(proxy=None, tag="duck-test")

        with mock.patch.dict("os.environ", {"MAIL_READER_PROVIDER": "zoho"}, clear=False):
            code = register.wait_for_verification_email(
                "goal-bring-curler@duck.com",
                timeout=1,
                email="goal-bring-curler@duck.com",
                provider="duckmail",
                stage="register",
            )

        self.assertEqual(code, "246810")
        fetch_code.assert_called_once_with(
            "goal-bring-curler@duck.com",
            poll_timeout_seconds=1,
        )

    @mock.patch("firetest.providers.readers.zoho_mail_reader.fetch_verification_code_for_recipient", side_effect=["111111", "222222"])
    def test_legacy_wait_for_verification_email_logs_same_target_email_for_register_and_oauth(self, fetch_code):
        register = legacy.ChatGPTRegister(proxy=None, tag="duck-test")
        output = StringIO()

        with mock.patch.dict("os.environ", {"MAIL_READER_PROVIDER": "zoho"}, clear=False), \
             redirect_stdout(output):
            register_code = register.wait_for_verification_email(
                "same-target@duck.com",
                timeout=10,
                email="same-target@duck.com",
                provider="duckmail",
                stage="register",
            )
            oauth_code = register.wait_for_verification_email(
                "same-target@duck.com",
                timeout=10,
                email="same-target@duck.com",
                provider="duckmail",
                stage="oauth",
            )

        self.assertEqual(register_code, "111111")
        self.assertEqual(oauth_code, "222222")
        self.assertEqual(
            fetch_code.call_args_list,
            [
                mock.call("same-target@duck.com", poll_timeout_seconds=10),
                mock.call("same-target@duck.com", poll_timeout_seconds=10),
            ],
        )
        rendered = output.getvalue()
        self.assertIn("[注册OTP] 目标邮箱: same-target@duck.com", rendered)
        self.assertIn("[OAuth OTP] 目标邮箱: same-target@duck.com", rendered)

    @mock.patch("firetest.legacy.register_legacy.time.sleep", return_value=None)
    @mock.patch("firetest.providers.readers.zoho_mail_reader.fetch_verification_code_for_recipient", side_effect=[None, None, "135790"])
    def test_legacy_wait_for_verification_email_retries_mail_reader_in_30s_slices_for_duckmail(self, fetch_code, _sleep):
        register = legacy.ChatGPTRegister(proxy=None, tag="duck-test")
        output = StringIO()
        moments = iter([0, 0, 30, 33, 60, 63, 63, 63])

        def fake_time():
            try:
                return next(moments)
            except StopIteration:
                return 999

        with mock.patch.dict("os.environ", {"MAIL_READER_PROVIDER": "zoho"}, clear=False), \
             mock.patch("firetest.legacy.register_legacy.time.time", side_effect=fake_time), \
             redirect_stdout(output):
            code = register.wait_for_verification_email(
                "slice-retry@duck.com",
                timeout=65,
                email="slice-retry@duck.com",
                provider="duckmail",
                stage="register",
        )

        self.assertEqual(code, "135790")
        self.assertGreaterEqual(len(fetch_code.call_args_list), 2)
        timeouts = [call.kwargs["poll_timeout_seconds"] for call in fetch_code.call_args_list]
        self.assertEqual(timeouts[0], 30)
        self.assertTrue(all(timeout <= 30 for timeout in timeouts))
        self.assertTrue(any(timeout < 30 for timeout in timeouts[1:]))


if __name__ == "__main__":
    unittest.main()
