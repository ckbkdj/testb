import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import firetest.providers.duck_pool as get_duck


class FakeResponse:
    def __init__(self, address: str):
        self._address = address

    def raise_for_status(self):
        return None

    def json(self):
        return {"address": self._address}


class GetDuckFallbackTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.pool_file = Path(self.temp_dir.name) / "duckaddress.txt"
        self.pool_file.write_text("", encoding="utf-8")
        self.state_file = self.pool_file.with_name("duck_state.json")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_load_duck_bearers_reads_duck_token_list_first(self):
        with mock.patch.dict(
            "os.environ",
            {"duck_token_list": '["token-1", "token-2"]', "DUCK_EMAIL_BEARERS": "legacy-token"},
            clear=False,
        ):
            bearers = get_duck.load_duck_bearers()

        self.assertEqual(bearers, ["token-1", "token-2"])

    def test_produce_one_duck_address_keeps_using_same_token_until_duplicate_threshold(self):
        self.state_file.write_text(
            json.dumps(
                {
                    "bearers": {
                        get_duck._bearer_state_key("token-1"): {
                            "repeat_count": 0,
                        }
                    },
                    "recent_api_addresses": {
                        "dup@duck.com": "2026-04-06T00:00:00",
                        "dup-two@duck.com": "2026-04-06T00:00:01",
                    },
                    "active_bearer_index": 0,
                }
            ),
            encoding="utf-8",
        )

        responses = {
            "token-1": [FakeResponse("dup"), FakeResponse("dup-two"), FakeResponse("fresh-one")],
            "token-2": [FakeResponse("fresh-two")],
        }

        def fake_post(url, headers=None, timeout=None, impersonate=None):
            del url, timeout, impersonate
            auth = (headers or {}).get("Authorization", "")
            token = auth.replace("Bearer ", "")
            return responses[token].pop(0)

        fake_curl_module = types.ModuleType("curl_cffi")
        fake_curl_module.requests = types.SimpleNamespace(post=fake_post)

        with mock.patch.dict(sys.modules, {"curl_cffi": fake_curl_module}):
            added = get_duck.produce_one_duck_address(
                address_file=str(self.pool_file),
                bearer=["token-1", "token-2"],
                stop_count=3,
                delay_seconds=0,
            )

        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(added, "fresh-one@duck.com")
        self.assertEqual(state["active_bearer_index"], 0)
        self.assertEqual(len(responses["token-2"]), 1, "未达到连续 3 次重复前，不应切换到下一个 bearer")
        self.assertIn("fresh-one@duck.com", self.pool_file.read_text(encoding="utf-8"))

    def test_produce_one_duck_address_switches_after_three_duplicate_hits(self):
        self.state_file.write_text(
            json.dumps(
                {
                    "bearers": {
                        get_duck._bearer_state_key("token-1"): {
                            "last_seen": "dup@duck.com",
                            "repeat_count": 2,
                        }
                    },
                    "recent_api_addresses": {"dup@duck.com": "2026-04-06T00:00:00"},
                    "active_bearer_index": 0,
                }
            ),
            encoding="utf-8",
        )

        responses = {
            "token-1": [FakeResponse("dup")],
            "token-2": [FakeResponse("fresh-two")],
        }

        def fake_post(url, headers=None, timeout=None, impersonate=None):
            del url, timeout, impersonate
            auth = (headers or {}).get("Authorization", "")
            token = auth.replace("Bearer ", "")
            return responses[token].pop(0)

        fake_curl_module = types.ModuleType("curl_cffi")
        fake_curl_module.requests = types.SimpleNamespace(post=fake_post)

        with mock.patch.dict(sys.modules, {"curl_cffi": fake_curl_module}):
            added = get_duck.produce_one_duck_address(
                address_file=str(self.pool_file),
                bearer=["token-1", "token-2"],
                stop_count=3,
                delay_seconds=0,
            )

        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(added, "fresh-two@duck.com")
        self.assertEqual(state["active_bearer_index"], 1)
        self.assertIn("fresh-two@duck.com", self.pool_file.read_text(encoding="utf-8"))

    def test_produce_one_duck_address_raises_exhausted_after_last_token_three_duplicates(self):
        self.state_file.write_text(
            json.dumps(
                {
                    "bearers": {
                        get_duck._bearer_state_key("token-1"): {
                            "last_seen": "dup@duck.com",
                            "repeat_count": 2,
                        },
                        get_duck._bearer_state_key("token-2"): {
                            "last_seen": "dup@duck.com",
                            "repeat_count": 2,
                        },
                    },
                    "recent_api_addresses": {"dup@duck.com": "2026-04-06T00:00:00"},
                    "active_bearer_index": 0,
                }
            ),
            encoding="utf-8",
        )

        responses = {
            "token-1": [FakeResponse("dup")],
            "token-2": [FakeResponse("dup")],
        }

        def fake_post(url, headers=None, timeout=None, impersonate=None):
            del url, timeout, impersonate
            auth = (headers or {}).get("Authorization", "")
            token = auth.replace("Bearer ", "")
            return responses[token].pop(0)

        fake_curl_module = types.ModuleType("curl_cffi")
        fake_curl_module.requests = types.SimpleNamespace(post=fake_post)

        with mock.patch.dict(sys.modules, {"curl_cffi": fake_curl_module}):
            with self.assertRaises(get_duck.DuckAddressExhaustedError):
                get_duck.produce_one_duck_address(
                    address_file=str(self.pool_file),
                    bearer=["token-1", "token-2"],
                    stop_count=3,
                    delay_seconds=0,
                )

    def test_produce_one_duck_address_wraps_to_zero_index_before_declaring_exhausted(self):
        self.state_file.write_text(
            json.dumps(
                {
                    "bearers": {
                        get_duck._bearer_state_key("token-1"): {
                            "last_seen": "dup@duck.com",
                            "repeat_count": 2,
                        },
                        get_duck._bearer_state_key("token-2"): {
                            "last_seen": "dup@duck.com",
                            "repeat_count": 2,
                        },
                        get_duck._bearer_state_key("token-3"): {
                            "last_seen": "dup@duck.com",
                            "repeat_count": 0,
                        },
                    },
                    "recent_api_addresses": {"dup@duck.com": "2026-04-06T00:00:00"},
                    "active_bearer_index": 2,
                }
            ),
            encoding="utf-8",
        )

        responses = {
            "token-1": [FakeResponse("dup")],
            "token-2": [FakeResponse("dup")],
            "token-3": [FakeResponse("dup"), FakeResponse("dup"), FakeResponse("dup")],
        }
        token_calls: list[str] = []

        def fake_post(url, headers=None, timeout=None, impersonate=None):
            del url, timeout, impersonate
            auth = (headers or {}).get("Authorization", "")
            token = auth.replace("Bearer ", "")
            token_calls.append(token)
            try:
                return responses[token].pop(0)
            except IndexError as exc:
                raise KeyboardInterrupt(f"请求陷入错误轮询，重复命中了 {token}") from exc

        fake_curl_module = types.ModuleType("curl_cffi")
        fake_curl_module.requests = types.SimpleNamespace(post=fake_post)

        with mock.patch.dict(sys.modules, {"curl_cffi": fake_curl_module}):
            with self.assertRaises(get_duck.DuckAddressExhaustedError):
                get_duck.produce_one_duck_address(
                    address_file=str(self.pool_file),
                    bearer=["token-1", "token-2", "token-3"],
                    stop_count=3,
                    delay_seconds=0,
                )

        self.assertEqual(
            token_calls,
            ["token-3", "token-3", "token-3", "token-1", "token-2"],
            "当 active_bearer_index 从 2 切回 0 时，必须继续检查 token-1/token-2，而不是卡在原 token",
        )


if __name__ == "__main__":
    unittest.main()
