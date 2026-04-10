import unittest
from email.message import EmailMessage
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

from firetest.providers.readers.imap_reader import (
    fetch_message,
    fetch_verification_code_for_recipient,
    load_config,
    message_matches_target,
    poll_for_matching_verification_code,
    process_latest_matching_unread_message,
)


class FakeIMAPClient:
    def __init__(self, messages):
        self.messages = messages
        self.seen = []
        self.fetch_queries = []

    def search(self, charset, criteria):
        return "OK", [b" ".join(self.messages.keys())]

    def fetch(self, message_id, query):
        self.fetch_queries.append((message_id, query))
        message = self.messages[message_id]
        return "OK", [(None, message.as_bytes())]

    def store(self, message_id, flags_action, flags_value):
        self.seen.append((message_id, flags_action, flags_value))
        return "OK", []


def build_message(to_addr: str, body: str, subject: str = "Test") -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = "sender@example.com"
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = "Sat, 05 Apr 2026 15:00:00 +0800"
    msg.set_content(body)
    return msg


class ImapMailReaderTests(unittest.TestCase):
    def test_load_config_uses_defaults_when_optional_env_values_are_blank(self):
        with mock.patch.dict(
            "os.environ",
            {
                "ZOHO_EMAIL": "lokiwang@zohomail.com",
                "ZOHO_AUTH_CODE": "secret",
                "ZOHO_IMAP_SERVER": "",
                "ZOHO_IMAP_PORT": "",
                "MAIL_FOLDER": "",
                "POLL_INTERVAL_SECONDS": "",
                "POLL_TIMEOUT_SECONDS": "",
            },
            clear=False,
        ):
            config = load_config(
                env_prefix="ZOHO",
                default_imap_server="imap.zoho.com",
                default_imap_port=993,
                require_target_to=False,
            )

        self.assertEqual(config.imap_server, "imap.zoho.com")
        self.assertEqual(config.imap_port, 993)
        self.assertEqual(config.folder, "INBOX")
        self.assertEqual(config.poll_interval_seconds, 5)
        self.assertEqual(config.poll_timeout_seconds, 120)

    def test_matches_when_to_header_contains_target_email(self):
        msg = build_message("test@test.com", "hello")
        self.assertTrue(message_matches_target(msg, "test@test.com"))

    def test_matches_when_body_contains_target_email_even_if_to_differs(self):
        msg = build_message("other@example.com", "验证码发送给 test@test.com，请查收")
        self.assertTrue(message_matches_target(msg, "test@test.com"))

    def test_matches_when_delivered_to_header_contains_target_email(self):
        msg = build_message("other@example.com", "hello")
        msg["Delivered-To"] = "test@test.com"
        self.assertTrue(message_matches_target(msg, "test@test.com"))

    def test_matches_when_only_raw_html_contains_target_email(self):
        msg = EmailMessage()
        msg["From"] = "sender@example.com"
        msg["To"] = "other@example.com"
        msg["Subject"] = "Test"
        msg["Date"] = "Sat, 05 Apr 2026 15:00:00 +0800"
        msg.set_content("plain text without target")
        msg.add_alternative('<html><body><a href="mailto:test@test.com">click</a></body></html>', subtype="html")
        self.assertTrue(message_matches_target(msg, "test@test.com"))

    def test_process_latest_unread_returns_latest_body_match_and_marks_seen(self):
        older = build_message("nobody@example.com", "older mail")
        latest = build_message("nobody@example.com", "latest mentions test@test.com here")
        client = FakeIMAPClient({b"1": older, b"2": latest})

        output = process_latest_matching_unread_message(client, "test@test.com")

        self.assertIn("latest mentions test@test.com here", output)
        self.assertEqual(client.seen, [(b"2", "+FLAGS", "\\Seen")])

    def test_fetch_message_uses_body_peek_to_avoid_implicit_seen_side_effects(self):
        client = FakeIMAPClient({b"1": build_message("target@test.com", "Verification code: 123456")})

        message = fetch_message(client, b"1")

        self.assertIsNotNone(message)
        self.assertEqual(client.fetch_queries, [(b"1", "(BODY.PEEK[])")])

    def test_poll_for_matching_verification_code_keeps_non_target_messages_unseen(self):
        client = FakeIMAPClient({b"1": build_message("other@example.com", "Verification code: 123456")})

        code = poll_for_matching_verification_code(
            client,
            "target@test.com",
            poll_interval_seconds=0,
            poll_timeout_seconds=0,
            now_func=mock.Mock(side_effect=[0, 0]),
        )

        self.assertIsNone(code)
        self.assertEqual(client.seen, [])

    def test_poll_for_matching_verification_code_keeps_target_message_unseen_when_no_code_found(self):
        client = FakeIMAPClient({b"1": build_message("target@test.com", "body without verification code")})

        code = poll_for_matching_verification_code(
            client,
            "target@test.com",
            poll_interval_seconds=0,
            poll_timeout_seconds=0,
            now_func=mock.Mock(side_effect=[0, 0]),
        )

        self.assertIsNone(code)
        self.assertEqual(client.seen, [])

    def test_poll_for_matching_verification_code_marks_seen_only_after_code_is_consumed(self):
        client = FakeIMAPClient({b"1": build_message("target@test.com", "Verification code: 123456")})

        code = poll_for_matching_verification_code(
            client,
            "target@test.com",
            poll_interval_seconds=0,
            poll_timeout_seconds=0,
            now_func=mock.Mock(return_value=0),
        )

        self.assertEqual(code, "123456")
        self.assertEqual(client.seen, [(b"1", "+FLAGS", "\\Seen")])

    def test_fetch_verification_code_for_recipient_emits_debug_logs_when_enabled(self):
        client = FakeIMAPClient({b"1": build_message("target@test.com", "Verification code: 123456")})
        login_calls = []
        select_calls = []

        class FakeIMAPContext:
            def __init__(self, server, port):
                self.server = server
                self.port = port

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

            def login(self, email, auth_code):
                login_calls.append((email, auth_code))
                return "OK", []

            def select(self, folder):
                select_calls.append(folder)
                return "OK", []

            def search(self, charset, criteria):
                return client.search(charset, criteria)

            def fetch(self, message_id, query):
                return client.fetch(message_id, query)

            def store(self, message_id, flags_action, flags_value):
                return client.store(message_id, flags_action, flags_value)

        stdout = StringIO()
        with mock.patch.dict(
            "os.environ",
            {
                "ZOHO_EMAIL": "lokiwang@zohomail.com",
                "ZOHO_AUTH_CODE": "secret",
                "MAIL_READER_DEBUG": "1",
            },
            clear=False,
        ), mock.patch("firetest.providers.readers.imap_reader.imaplib.IMAP4_SSL", side_effect=FakeIMAPContext), redirect_stdout(stdout):
            code = fetch_verification_code_for_recipient(
                "target@test.com",
                env_prefix="ZOHO",
                default_imap_server="imap.zoho.com",
                default_imap_port=993,
                poll_interval_seconds=0,
                poll_timeout_seconds=0,
                login_failure_label="Zoho Mail IMAP",
            )

        rendered = stdout.getvalue()
        self.assertEqual(code, "123456")
        self.assertEqual(login_calls, [("lokiwang@zohomail.com", "secret")])
        self.assertEqual(select_calls, ["INBOX"])
        self.assertIn("准备连接 IMAP", rendered)
        self.assertIn("IMAP 登录成功", rendered)
        self.assertIn("目标邮箱命中", rendered)
        self.assertIn("验证码提取成功", rendered)


if __name__ == "__main__":
    unittest.main()
