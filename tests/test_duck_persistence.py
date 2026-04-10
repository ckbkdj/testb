import tempfile
import unittest
from pathlib import Path

from firetest.storage.duck_registry import (
    add_used_duck_email,
    is_used_duck_email,
    list_used_duck_emails,
    load_producer_state,
    mark_duck_exhausted,
    mark_relay_exhausted,
)


class DuckPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.use_list = self.base / "duck_use_list.txt"
        self.state_file = self.base / "producer_state.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_add_used_duck_email_normalizes_and_deduplicates(self):
        self.assertTrue(add_used_duck_email("Alpha@Duck.com", use_list_file=self.use_list))
        self.assertFalse(add_used_duck_email("alpha@duck.com", use_list_file=self.use_list))
        self.assertEqual(list_used_duck_emails(use_list_file=self.use_list), ["alpha@duck.com"])

    def test_is_used_duck_email_checks_saved_file(self):
        add_used_duck_email("alpha@duck.com", use_list_file=self.use_list)
        self.assertTrue(is_used_duck_email("alpha@duck.com", use_list_file=self.use_list))
        self.assertFalse(is_used_duck_email("beta@duck.com", use_list_file=self.use_list))

    def test_load_producer_state_defaults_to_duck(self):
        state = load_producer_state(state_file=self.state_file)
        self.assertEqual(state["active_source"], "duck")
        self.assertTrue(state["relay_exhausted"])
        self.assertFalse(state["duck_exhausted"])

    def test_mark_relay_exhausted_switches_source_to_duck(self):
        state = mark_relay_exhausted(state_file=self.state_file)
        self.assertTrue(state["relay_exhausted"])
        self.assertEqual(state["active_source"], "duck")

    def test_load_producer_state_migrates_legacy_relay_state_to_duck(self):
        self.state_file.write_text(
            '{"active_source":"relay","relay_exhausted":false,"duck_exhausted":false}\n',
            encoding="utf-8",
        )

        state = load_producer_state(state_file=self.state_file)

        self.assertEqual(state["active_source"], "duck")
        self.assertTrue(state["relay_exhausted"])

    def test_mark_duck_exhausted_switches_source_to_done(self):
        state = mark_duck_exhausted("all_duck_tokens_repeated", state_file=self.state_file)
        self.assertTrue(state["duck_exhausted"])
        self.assertEqual(state["active_source"], "done")
        self.assertEqual(state["producer_exit_reason"], "all_duck_tokens_repeated")


if __name__ == "__main__":
    unittest.main()
