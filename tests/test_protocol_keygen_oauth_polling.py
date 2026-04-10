import sys
import types
import unittest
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

import firetest.auth.protocol_keygen as protocol_keygen


class OAuthOtpPollingTests(unittest.TestCase):
    def test_oauth_otp_fetch_timeout_caps_each_poll_window_to_fifteen_seconds(self):
        timeout = protocol_keygen._oauth_otp_fetch_timeout(
            start_time=100.0,
            total_timeout_seconds=300,
            slice_seconds=15,
            now_func=lambda: 101.0,
        )

        self.assertEqual(timeout, 15)

    def test_oauth_otp_fetch_timeout_uses_remaining_seconds_near_deadline(self):
        timeout = protocol_keygen._oauth_otp_fetch_timeout(
            start_time=100.0,
            total_timeout_seconds=300,
            slice_seconds=15,
            now_func=lambda: 391.0,
        )

        self.assertEqual(timeout, 9)

    def test_oauth_otp_resends_email_after_each_empty_fifteen_second_fetch_window(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain=""):
                del domain
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, headers=None, url="", text="", json_data=None):
                self.status_code = status_code
                self.headers = headers or {}
                self.url = url
                self.text = text
                self._json_data = json_data

            def json(self):
                if self._json_data is None:
                    raise ValueError("no json")
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.calls = []

            def get(self, url, **kwargs):
                snapshot = dict(kwargs)
                if isinstance(snapshot.get("headers"), dict):
                    snapshot["headers"] = dict(snapshot["headers"])
                self.calls.append(("GET", url, snapshot))
                if url.startswith("https://auth.openai.com/oauth/authorize"):
                    self.cookies["login_session"] = "login-cookie"
                    return FakeResponse(200, url="https://auth.openai.com/log-in", text="<html></html>")
                if url == "https://auth.openai.com/api/accounts/email-otp/send":
                    return FakeResponse(200, url=url, text="ok")
                if url == "https://auth.openai.com/email-verification":
                    return FakeResponse(200, url=url, text="<html>email verification</html>")
                if url == "https://auth.openai.com/sign-in-with-chatgpt/codex/consent":
                    return FakeResponse(
                        302,
                        url=url,
                        headers={
                            "Location": "http://localhost:1455/auth/callback?code=code-otp&state=state-123",
                        },
                    )
                raise AssertionError(f"unexpected GET: {url}")

            def post(self, url, **kwargs):
                snapshot = dict(kwargs)
                if isinstance(snapshot.get("headers"), dict):
                    snapshot["headers"] = dict(snapshot["headers"])
                self.calls.append(("POST", url, snapshot))
                if url == "https://auth.openai.com/api/accounts/authorize/continue":
                    return FakeResponse(
                        200,
                        url=url,
                        json_data={"continue_url": "/log-in/password", "page": {"type": "password"}},
                    )
                if url == "https://auth.openai.com/api/accounts/password/verify":
                    return FakeResponse(
                        200,
                        url=url,
                        json_data={
                            "continue_url": "/email-verification",
                            "page": {"type": "email_otp_verification"},
                        },
                    )
                if url == "https://auth.openai.com/api/accounts/email-otp/validate":
                    return FakeResponse(
                        200,
                        url=url,
                        json_data={
                            "continue_url": "/sign-in-with-chatgpt/codex/consent",
                            "page": {"type": "consent"},
                        },
                    )
                raise AssertionError(f"unexpected POST: {url}")

        fake_session = FakeSession()
        send_url = "https://auth.openai.com/api/accounts/email-otp/send"
        otp_fetcher_calls = []

        def otp_fetcher(timeout):
            otp_fetcher_calls.append(timeout)
            send_count = sum(1 for method, url, _ in fake_session.calls if method == "GET" and url == send_url)
            if len(otp_fetcher_calls) == 1:
                self.assertEqual(send_count, 0)
                return None
            self.assertEqual(send_count, 1)
            return "654321"

        with mock.patch("firetest.auth.protocol_keygen.generate_pkce", return_value=("verifier-123", "challenge-123")):
            with mock.patch("firetest.auth.protocol_keygen.secrets.token_urlsafe", return_value="state-123"):
                with mock.patch("firetest.auth.protocol_keygen.create_session", return_value=fake_session):
                    with mock.patch(
                        "firetest.auth.protocol_keygen.build_sentinel_token",
                        side_effect=[
                            '{"flow":"authorize_continue","c":"http-ac"}',
                            '{"flow":"password_verify","c":"http-pwd"}',
                            '{"flow":"email_otp_validate","c":"http-otp"}',
                        ],
                    ):
                        with mock.patch("firetest.auth.protocol_keygen.codex_exchange_code", return_value={"access_token": "token-otp"}):
                            tokens = protocol_keygen.perform_codex_oauth_login_http(
                                "user@example.com",
                                "Password-1!",
                                cf_token="mail-token",
                                otp_fetcher=otp_fetcher,
                                provider="duckmail",
                            )

        self.assertEqual(tokens, {"access_token": "token-otp"})
        self.assertEqual(otp_fetcher_calls, [15, 15])
        self.assertEqual(
            sum(1 for method, url, _ in fake_session.calls if method == "GET" and url == send_url),
            1,
        )


if __name__ == "__main__":
    unittest.main()
