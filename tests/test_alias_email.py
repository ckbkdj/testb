import os
import unittest
from unittest import mock

import firetest.providers.address_aliasing as alias_email


class AliasEmailTests(unittest.TestCase):
    def test_load_tag_email_list_parses_json_array_in_order(self):
        with mock.patch.dict(
            os.environ,
            {
                "TAG_EMAIL_LIST": '["lokiwang@zohomail.com", "  LokiWang.Test@gmail.com  "]',
            },
            clear=False,
        ):
            emails = alias_email.load_tag_email_list()

        self.assertEqual(
            emails,
            ["lokiwang@zohomail.com", "lokiwang.test@gmail.com"],
        )

    def test_load_tag_email_list_rejects_missing_env(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "TAG_EMAIL_LIST"):
                alias_email.load_tag_email_list()

    def test_select_base_email_rotates_by_one_based_attempt_index(self):
        base_emails = ["a@zohomail.com", "b@gmail.com"]

        self.assertEqual(alias_email.select_base_email(base_emails, 1), "a@zohomail.com")
        self.assertEqual(alias_email.select_base_email(base_emails, 2), "b@gmail.com")
        self.assertEqual(alias_email.select_base_email(base_emails, 3), "a@zohomail.com")
        self.assertEqual(alias_email.select_base_email(base_emails, 4), "b@gmail.com")

    def test_build_tag_alias_strips_existing_plus_suffix_and_uses_random_tail(self):
        with mock.patch("firetest.providers.address_aliasing.random_alias_suffix", return_value="abc123x"):
            alias = alias_email.build_tag_alias("lokiwang+old@zohomail.com")

        self.assertEqual(alias, "lokiwang+abc123x@zohomail.com")

    def test_build_tag_alias_for_gmail_uses_dot_and_plus_layers(self):
        with mock.patch("firetest.providers.address_aliasing.random_alias_suffix", return_value="abc123x"):
            alias = alias_email.build_tag_alias("llx3453363265@gmail.com")

        self.assertEqual(alias, "llx3453.363265+abc123x@gmail.com")


if __name__ == "__main__":
    unittest.main()
