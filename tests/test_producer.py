import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import firetest.providers.duck_pool as get_duck
import firetest.orchestration.email_pool_producer as producer
from firetest.storage.duck_registry import load_producer_state, mark_relay_exhausted
from firetest.orchestration.email_pool_producer import fill_pool_once
from firetest.storage.email_queue import list_emails


class ProducerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.queue_file = self.base / "email.txt"
        self.use_list_file = self.base / "duck_use_list.txt"
        self.state_file = self.base / "producer_state.json"
        self.duck_pool_file = self.base / "duckaddress.txt"

    def tearDown(self):
        self.temp_dir.cleanup()

    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.remove_duck_addresses")
    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.produce_one_duck_address")
    def test_fill_pool_once_uses_duck_by_default(self, produce_one, remove_duck_addresses):
        produce_one.side_effect = [
            "one@duck.com",
            "two@duck.com",
            "three@duck.com",
        ]

        count = fill_pool_once(
            queue_file=self.queue_file,
            max_pending=2,
            duck_use_list_file=self.use_list_file,
            producer_state_file=self.state_file,
            duck_pool_file=self.duck_pool_file,
        )

        self.assertEqual(count, 2)
        self.assertEqual(list_emails(queue_file=self.queue_file), ["one@duck.com", "two@duck.com"])
        self.assertEqual(remove_duck_addresses.call_count, 2)

    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.produce_one_duck_address", return_value=None)
    def test_fill_pool_once_stops_when_duck_returns_none(self, produce_one):
        count = fill_pool_once(
            queue_file=self.queue_file,
            max_pending=5,
            duck_use_list_file=self.use_list_file,
            producer_state_file=self.state_file,
            duck_pool_file=self.duck_pool_file,
        )

        self.assertEqual(count, 0)
        produce_one.assert_called_once()

    @mock.patch("firetest.orchestration.email_pool_producer.time.sleep")
    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.remove_duck_addresses")
    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.produce_one_duck_address")
    def test_fill_pool_once_waits_between_created_addresses(self, produce_one, remove_duck_addresses, sleep_mock):
        del remove_duck_addresses
        produce_one.side_effect = [
            "one@duck.com",
            "two@duck.com",
            "three@duck.com",
        ]

        with mock.patch.object(producer, "PRODUCER_CREATE_DELAY_SECONDS", 10.0):
            count = fill_pool_once(
                queue_file=self.queue_file,
                max_pending=3,
                duck_use_list_file=self.use_list_file,
                producer_state_file=self.state_file,
                duck_pool_file=self.duck_pool_file,
            )

        self.assertEqual(count, 3)
        self.assertEqual(
            sleep_mock.call_args_list,
            [mock.call(10.0), mock.call(10.0)],
        )

    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.remove_duck_addresses")
    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.produce_one_duck_address")
    def test_fill_pool_once_migrates_legacy_relay_state_to_duck(self, produce_one, remove_duck_addresses):
        self.state_file.write_text(
            '{"active_source":"relay","relay_exhausted":false,"duck_exhausted":false}\n',
            encoding="utf-8",
        )
        produce_one.return_value = "duck-one@duck.com"

        count = fill_pool_once(
            queue_file=self.queue_file,
            max_pending=1,
            duck_use_list_file=self.use_list_file,
            producer_state_file=self.state_file,
            duck_pool_file=self.duck_pool_file,
        )

        self.assertEqual(count, 1)
        self.assertEqual(list_emails(queue_file=self.queue_file), ["duck-one@duck.com"])
        self.assertEqual(load_producer_state(self.state_file)["active_source"], "duck")
        remove_duck_addresses.assert_called_once_with(["duck-one@duck.com"], address_file=str(self.duck_pool_file))

    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.remove_duck_addresses")
    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.produce_one_duck_address")
    def test_fill_pool_once_skips_used_duck_addresses(self, produce_one, remove_duck_addresses):
        mark_relay_exhausted(state_file=self.state_file)
        self.use_list_file.write_text("used@duck.com\n", encoding="utf-8")
        produce_one.side_effect = ["used@duck.com", "fresh@duck.com"]

        count = fill_pool_once(
            queue_file=self.queue_file,
            max_pending=1,
            duck_use_list_file=self.use_list_file,
            producer_state_file=self.state_file,
            duck_pool_file=self.duck_pool_file,
        )

        self.assertEqual(count, 1)
        self.assertEqual(list_emails(queue_file=self.queue_file), ["fresh@duck.com"])
        self.assertEqual(remove_duck_addresses.call_count, 2)

    @mock.patch("firetest.orchestration.email_pool_producer.get_duck.produce_one_duck_address", side_effect=get_duck.DuckAddressExhaustedError("all dup"))
    def test_fill_pool_once_marks_done_when_duck_tokens_are_exhausted(self, _produce_one):
        mark_relay_exhausted(state_file=self.state_file)

        count = fill_pool_once(
            queue_file=self.queue_file,
            max_pending=1,
            duck_use_list_file=self.use_list_file,
            producer_state_file=self.state_file,
            duck_pool_file=self.duck_pool_file,
        )

        self.assertEqual(count, 0)
        state = load_producer_state(self.state_file)
        self.assertEqual(state["active_source"], "done")
        self.assertTrue(state["duck_exhausted"])

    def test_producer_create_delay_defaults_to_ten_seconds(self):
        original_value = os.environ.get("PRODUCER_CREATE_DELAY_SECONDS")
        try:
            os.environ.pop("PRODUCER_CREATE_DELAY_SECONDS", None)
            reloaded = importlib.reload(producer)
            self.assertEqual(reloaded.PRODUCER_CREATE_DELAY_SECONDS, 10.0)
        finally:
            if original_value is None:
                os.environ.pop("PRODUCER_CREATE_DELAY_SECONDS", None)
            else:
                os.environ["PRODUCER_CREATE_DELAY_SECONDS"] = original_value
            importlib.reload(producer)


if __name__ == "__main__":
    unittest.main()
