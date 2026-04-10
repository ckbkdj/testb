import unittest
from email.message import EmailMessage

from firetest.providers.readers.qq_mail_reader import message_matches_target, process_latest_matching_unread_message


class FakeIMAPClient:
    def __init__(self, messages):
        self.messages = messages
        self.seen = []

    def search(self, charset, criteria):
        return "OK", [b" ".join(self.messages.keys())]

    def fetch(self, message_id, query):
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


class QQMailReaderTests(unittest.TestCase):
    def test_matches_when_to_header_contains_target_email(self):
        msg = build_message("test@test.com", "hello")
        self.assertTrue(message_matches_target(msg, "test@test.com"))

    def test_matches_when_body_contains_target_email_even_if_to_differs(self):
        msg = build_message("other@example.com", "验证码发送给 test@test.com，请查收")
        self.assertTrue(message_matches_target(msg, "test@test.com"))

    def test_process_latest_unread_returns_latest_body_match_and_marks_seen(self):
        older = build_message("nobody@example.com", "older mail")
        latest = build_message("nobody@example.com", "latest mentions test@test.com here")
        client = FakeIMAPClient({b"1": older, b"2": latest})

        output = process_latest_matching_unread_message(client, "test@test.com")

        self.assertIn("latest mentions test@test.com here", output)
        self.assertEqual(client.seen, [(b"2", "+FLAGS", "\\Seen")])


if __name__ == "__main__":
    unittest.main()
