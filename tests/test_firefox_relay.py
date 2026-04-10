import importlib
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

import firetest.providers.firefox_relay_pool as firefox_relay


class FirefoxRelayTests(unittest.TestCase):
    def tearDown(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FIREFOX_RELAY_ACCOUNTS_JSON", None)
        importlib.reload(firefox_relay)

    @mock.patch("firetest.providers.firefox_relay_pool.requests.post")
    def test_create_address_returns_full_address(self, post):
        post.return_value.status_code = 201
        post.return_value.json.return_value = {"full_address": "gap-regulate-haunt@mozmail.com"}

        self.assertEqual(
            firefox_relay.create_address(),
            "gap-regulate-haunt@mozmail.com",
        )

    @mock.patch("firetest.providers.firefox_relay_pool.requests.post")
    def test_create_address_raises_retryable_pause_error(self, post):
        post.return_value.status_code = 403
        post.return_value.json.return_value = {
            "detail": "Your account is on pause.",
            "error_code": "account_is_paused",
        }

        with self.assertRaises(firefox_relay.FirefoxRelayPausedError):
            firefox_relay.create_address()

    @mock.patch("firetest.providers.firefox_relay_pool.requests.post")
    def test_create_address_switches_to_next_account_when_current_account_paused(self, post):
        with mock.patch.dict(
            os.environ,
            {
                "FIREFOX_RELAY_ACCOUNTS_JSON": """
                [
                  {"name": "relay-1", "session_id": "sess-1", "csrf_token": "csrf-1"},
                  {"name": "relay-2", "session_id": "sess-2", "csrf_token": "csrf-2"}
                ]
                """,
            },
            clear=False,
        ):
            importlib.reload(firefox_relay)

        first = mock.Mock(status_code=403)
        first.json.return_value = {"detail": "Your account is on pause.", "error_code": "account_is_paused"}
        second = mock.Mock(status_code=201)
        second.json.return_value = {"full_address": "second-account@mozmail.com"}
        post.side_effect = [first, second]

        self.assertEqual(firefox_relay.create_address(), "second-account@mozmail.com")
        self.assertEqual(firefox_relay.get_active_account_index(), 1)
        first_headers = post.call_args_list[0].kwargs["headers"]
        second_headers = post.call_args_list[1].kwargs["headers"]
        self.assertIn("sessionid=sess-1", first_headers["Cookie"])
        self.assertIn("sessionid=sess-2", second_headers["Cookie"])

    @mock.patch("firetest.providers.firefox_relay_pool.requests.post")
    def test_create_address_switches_to_next_account_when_current_account_hits_free_tier_limit(self, post):
        with mock.patch.dict(
            os.environ,
            {
                "FIREFOX_RELAY_ACCOUNTS_JSON": """
                [
                  {"name": "relay-1", "session_id": "sess-1", "csrf_token": "csrf-1"},
                  {"name": "relay-2", "session_id": "sess-2", "csrf_token": "csrf-2"}
                ]
                """,
            },
            clear=False,
        ):
            importlib.reload(firefox_relay)

        full = mock.Mock(status_code=403)
        full.json.return_value = {"error_code": "free_tier_limit"}
        second = mock.Mock(status_code=201)
        second.json.return_value = {"full_address": "relay-two@mozmail.com"}
        post.side_effect = [full, second]

        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(firefox_relay.create_address(), "relay-two@mozmail.com")
        self.assertEqual(firefox_relay.get_active_account_index(), 1)
        self.assertIn("[调度] Firefox Relay 切换账号: relay-1 -> relay-2", output.getvalue())

    @mock.patch("firetest.providers.firefox_relay_pool.requests.post")
    def test_create_address_logs_when_all_accounts_are_rate_limited(self, post):
        with mock.patch.dict(
            os.environ,
            {
                "FIREFOX_RELAY_ACCOUNTS_JSON": """
                [
                  {"name": "relay-1", "session_id": "sess-1", "csrf_token": "csrf-1"},
                  {"name": "relay-2", "session_id": "sess-2", "csrf_token": "csrf-2"}
                ]
                """,
            },
            clear=False,
        ):
            importlib.reload(firefox_relay)

        first = mock.Mock(status_code=403)
        first.json.return_value = {"error_code": "free_tier_limit"}
        second = mock.Mock(status_code=403)
        second.json.return_value = {"error_code": "free_tier_limit"}
        post.side_effect = [first, second]

        output = io.StringIO()
        with redirect_stdout(output):
            with self.assertRaises(firefox_relay.FirefoxRelayRateLimitedError):
                firefox_relay.create_address()

        rendered = output.getvalue()
        self.assertIn("[调度] Firefox Relay 切换账号: relay-1 -> relay-2", rendered)
        self.assertIn("[调度] Firefox Relay 全部账号均已限频", rendered)

    @mock.patch("firetest.providers.firefox_relay_pool.requests.delete")
    @mock.patch("firetest.providers.firefox_relay_pool.requests.get")
    def test_delete_address_deletes_matching_relay_id(self, get, delete):
        hit = mock.Mock(status_code=200)
        hit.json.return_value = [{"id": "42", "full_address": "gap-regulate-haunt@mozmail.com"}]
        get.return_value = hit

        self.assertTrue(firefox_relay.delete_address("gap-regulate-haunt@mozmail.com"))
        delete.assert_called_once()

    @mock.patch("firetest.providers.firefox_relay_pool.requests.get")
    def test_delete_address_returns_false_when_address_missing(self, get):
        miss = mock.Mock(status_code=200)
        miss.json.return_value = []
        get.return_value = miss
        self.assertFalse(firefox_relay.delete_address("missing@mozmail.com"))

    @mock.patch("firetest.providers.firefox_relay_pool.requests.delete")
    @mock.patch("firetest.providers.firefox_relay_pool.requests.get")
    def test_delete_address_searches_all_accounts_when_owner_unspecified(self, get, delete):
        with mock.patch.dict(
            os.environ,
            {
                "FIREFOX_RELAY_ACCOUNTS_JSON": """
                [
                  {"name": "relay-1", "session_id": "sess-1", "csrf_token": "csrf-1"},
                  {"name": "relay-2", "session_id": "sess-2", "csrf_token": "csrf-2"}
                ]
                """,
            },
            clear=False,
        ):
            importlib.reload(firefox_relay)

        miss = mock.Mock(status_code=200)
        miss.json.return_value = []
        hit = mock.Mock(status_code=200)
        hit.json.return_value = [{"id": "84", "full_address": "relay-two@mozmail.com"}]
        get.side_effect = [miss, hit]

        self.assertTrue(firefox_relay.delete_address("relay-two@mozmail.com"))
        self.assertEqual(get.call_count, 2)
        delete.assert_called_once()
        delete_headers = delete.call_args.kwargs["headers"]
        self.assertIn("sessionid=sess-2", delete_headers["Cookie"])


if __name__ == "__main__":
    unittest.main()
