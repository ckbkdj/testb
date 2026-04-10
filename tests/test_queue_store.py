import tempfile
import unittest
from pathlib import Path

from firetest.storage.email_queue import append_email, email_count, list_emails, peek_first_email, pop_first_email, remove_email


class QueueStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.queue_file = Path(self.temp_dir.name) / "email.txt"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_append_email_ignores_duplicates(self):
        self.assertTrue(append_email("first@mozmail.com", queue_file=self.queue_file))
        self.assertFalse(append_email("first@mozmail.com", queue_file=self.queue_file))
        self.assertEqual(list_emails(queue_file=self.queue_file), ["first@mozmail.com"])

    def test_peek_first_email_does_not_remove_it(self):
        append_email("first@mozmail.com", queue_file=self.queue_file)
        self.assertEqual(peek_first_email(queue_file=self.queue_file), "first@mozmail.com")
        self.assertEqual(email_count(queue_file=self.queue_file), 1)

    def test_remove_email_deletes_only_target_email(self):
        append_email("first@mozmail.com", queue_file=self.queue_file)
        append_email("second@mozmail.com", queue_file=self.queue_file)

        self.assertTrue(remove_email("first@mozmail.com", queue_file=self.queue_file))
        self.assertEqual(list_emails(queue_file=self.queue_file), ["second@mozmail.com"])
        self.assertEqual(email_count(queue_file=self.queue_file), 1)

    def test_pop_first_email_removes_it_from_queue(self):
        append_email("first@mozmail.com", queue_file=self.queue_file)
        append_email("second@mozmail.com", queue_file=self.queue_file)

        self.assertEqual(pop_first_email(queue_file=self.queue_file), "first@mozmail.com")
        self.assertEqual(list_emails(queue_file=self.queue_file), ["second@mozmail.com"])
        self.assertEqual(email_count(queue_file=self.queue_file), 1)


if __name__ == "__main__":
    unittest.main()
