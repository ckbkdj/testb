from __future__ import annotations

import argparse
import imaplib
import os
import re
import time
from dataclasses import dataclass, replace
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses
from html import unescape

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - optional local convenience only
    def load_dotenv(*args, **kwargs):
        return False


@dataclass(frozen=True)
class MailConfig:
    email: str
    auth_code: str
    imap_server: str
    imap_port: int
    target_to: str
    folder: str
    poll_interval_seconds: int
    poll_timeout_seconds: int


def _mail_reader_debug_enabled() -> bool:
    return str(os.getenv("MAIL_READER_DEBUG", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _mail_reader_log(message: str) -> None:
    if not _mail_reader_debug_enabled():
        return
    print(f"[mail-reader] {message}")


def _env_text(name: str, default: str) -> str:
    value = os.getenv(name, "")
    normalized = str(value or "").strip()
    return normalized or default


def _env_int(name: str, default: int) -> int:
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return int(default)
    return int(raw)


def load_config(
    *,
    env_prefix: str,
    default_imap_server: str,
    default_imap_port: int = 993,
    require_target_to: bool = True,
) -> MailConfig:
    load_dotenv()

    normalized_prefix = str(env_prefix or "").strip().upper()
    if not normalized_prefix:
        raise ValueError("env_prefix is required")

    email = os.getenv(f"{normalized_prefix}_EMAIL", "").strip()
    auth_code = os.getenv(f"{normalized_prefix}_AUTH_CODE", "").strip()
    target_to = os.getenv("TARGET_TO", "").strip()

    required_values = {
        f"{normalized_prefix}_EMAIL": email,
        f"{normalized_prefix}_AUTH_CODE": auth_code,
    }
    if require_target_to:
        required_values["TARGET_TO"] = target_to

    missing = [name for name, value in required_values.items() if not value]
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

    return MailConfig(
        email=email,
        auth_code=auth_code,
        imap_server=_env_text(f"{normalized_prefix}_IMAP_SERVER", default_imap_server),
        imap_port=_env_int(f"{normalized_prefix}_IMAP_PORT", default_imap_port),
        target_to=target_to,
        folder=_env_text("MAIL_FOLDER", "INBOX"),
        poll_interval_seconds=_env_int("POLL_INTERVAL_SECONDS", 5),
        poll_timeout_seconds=_env_int("POLL_TIMEOUT_SECONDS", 120),
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--to", dest="to", default=None)
    parser.add_argument("--full", action="store_true")
    return parser.parse_args(argv)


def apply_cli_overrides(config: MailConfig, args: argparse.Namespace) -> MailConfig:
    if args.to:
        return replace(config, target_to=args.to.strip())
    return config


def decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    return str(make_header(decode_header(value)))


def message_matches_target_to(message: Message, target_to: str) -> bool:
    normalized_target = target_to.strip().lower()
    candidate_headers = [
        message.get("To", ""),
        message.get("Delivered-To", ""),
        message.get("X-Original-To", ""),
        message.get("Envelope-To", ""),
        message.get("X-Envelope-To", ""),
        message.get("Original-Recipient", ""),
        message.get("Resent-To", ""),
        message.get("Cc", ""),
    ]
    addresses = getaddresses(candidate_headers)
    return any(address.strip().lower() == normalized_target for _, address in addresses)


def message_matches_target(message: Message, target_to: str) -> bool:
    normalized_target = target_to.strip().lower()
    if not normalized_target:
        return False
    if message_matches_target_to(message, normalized_target):
        return True
    body = extract_body_text(message)
    if normalized_target in body.lower():
        return True
    try:
        raw_text = message.as_string()
    except Exception:
        raw_text = ""
    return normalized_target in raw_text.lower()


def html_to_text(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    text = unescape(text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_body_text(message: Message) -> str:
    if message.is_multipart():
        html_fallback = ""
        for part in message.walk():
            if part.get_content_disposition() == "attachment":
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="replace").strip()
            if part.get_content_type() == "text/plain":
                return text
            if part.get_content_type() == "text/html" and not html_fallback:
                html_fallback = html_to_text(text)
        return html_fallback

    payload = message.get_payload(decode=True)
    if not payload:
        return ""
    charset = message.get_content_charset() or "utf-8"
    text = payload.decode(charset, errors="replace").strip()
    if message.get_content_type() == "text/html":
        return html_to_text(text)
    return text


def extract_verification_code(text: str) -> str | None:
    if not text:
        return None
    patterns = [
        r"Verification code:?\s*(\d{6})",
        r"code is\s*(\d{6})",
        r"验证码[:：]?\s*(\d{6})",
        r"代码[:：]?\s*(\d{6})",
        r"(?<![#&])\b(\d{6})\b",
    ]
    for pattern in patterns:
        matches = re.findall(pattern, text, re.IGNORECASE)
        for code in matches:
            if code == "177010":
                continue
            return code
    return None


def fetch_unread_ids(client: imaplib.IMAP4_SSL) -> list[bytes]:
    status, data = client.search(None, "UNSEEN")
    if status != "OK":
        raise RuntimeError("Failed to search unread messages")
    return data[0].split() if data and data[0] else []


def fetch_message(client: imaplib.IMAP4_SSL, message_id: bytes) -> Message | None:
    # 使用 BODY.PEEK[] 读取完整邮件，避免仅因扫描未读列表就隐式打上 \Seen。
    status, data = client.fetch(message_id, "(BODY.PEEK[])")
    if status != "OK" or not data:
        return None
    for item in data:
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        raw_message = item[1]
        if isinstance(raw_message, bytes):
            return message_from_bytes(raw_message)
    return None


def mark_message_as_seen(client: imaplib.IMAP4_SSL, message_id: bytes) -> None:
    status, _ = client.store(message_id, "+FLAGS", "\\Seen")
    if status != "OK":
        raise RuntimeError(f"Failed to mark message {message_id.decode()} as read")


def format_message_output(message: Message) -> str:
    return (
        f"Subject: {decode_mime_header(message.get('Subject'))}\n"
        f"From: {decode_mime_header(message.get('From'))}\n"
        f"To: {decode_mime_header(message.get('To'))}\n"
        f"Date: {decode_mime_header(message.get('Date'))}\n\n"
        f"{extract_body_text(message)}"
    )


def process_latest_matching_unread_message(
    client: imaplib.IMAP4_SSL,
    target_to: str,
) -> str:
    unread_ids = fetch_unread_ids(client)
    for message_id in reversed(unread_ids):
        message = fetch_message(client, message_id)
        if message is None:
            continue
        if not message_matches_target(message, target_to):
            continue
        output = format_message_output(message)
        mark_message_as_seen(client, message_id)
        return output
    return f"No unread email found for target: {target_to}"


def poll_for_matching_unread_message(
    client: imaplib.IMAP4_SSL,
    target_to: str,
    poll_interval_seconds: int,
    poll_timeout_seconds: int,
    sleep_func=time.sleep,
    now_func=time.monotonic,
) -> str:
    deadline = now_func() + poll_timeout_seconds
    while True:
        output = process_latest_matching_unread_message(client, target_to)
        if not output.startswith("No unread email found for target: "):
            return output
        if now_func() >= deadline:
            return (
                f"No unread email found for target: {target_to} "
                f"within {poll_timeout_seconds} seconds"
            )
        sleep_func(poll_interval_seconds)


def poll_for_matching_verification_code(
    client: imaplib.IMAP4_SSL,
    target_to: str,
    poll_interval_seconds: int,
    poll_timeout_seconds: int,
    sleep_func=time.sleep,
    now_func=time.monotonic,
) -> str | None:
    deadline = now_func() + poll_timeout_seconds
    while True:
        unread_ids = fetch_unread_ids(client)
        _mail_reader_log(f"本轮扫描未读邮件数: {len(unread_ids)}")
        for message_id in reversed(unread_ids):
            message = fetch_message(client, message_id)
            if message is None or not message_matches_target(message, target_to):
                continue
            _mail_reader_log(f"目标邮箱命中: message_id={message_id.decode(errors='ignore')}")
            text = extract_body_text(message)
            subject = decode_mime_header(message.get("Subject"))
            code = extract_verification_code(f"{subject}\n{text}")
            if code:
                # 只有真正消费到验证码时才显式标记已读，避免把别名正文命中但无验证码的邮件提前消费掉。
                mark_message_as_seen(client, message_id)
                _mail_reader_log(f"验证码提取成功: {code}")
                return code
            _mail_reader_log(f"目标邮件未提取到验证码: message_id={message_id.decode(errors='ignore')}")
        if now_func() >= deadline:
            _mail_reader_log(f"轮询超时: target={target_to} timeout={poll_timeout_seconds}s")
            return None
        sleep_func(poll_interval_seconds)


def fetch_verification_code_for_recipient(
    target_to: str,
    *,
    env_prefix: str,
    default_imap_server: str,
    default_imap_port: int = 993,
    poll_interval_seconds: int | None = None,
    poll_timeout_seconds: int | None = None,
    login_failure_label: str = "IMAP mailbox",
) -> str | None:
    config = load_config(
        env_prefix=env_prefix,
        default_imap_server=default_imap_server,
        default_imap_port=default_imap_port,
        require_target_to=False,
    )
    config = replace(
        config,
        target_to=target_to.strip(),
        poll_interval_seconds=poll_interval_seconds or config.poll_interval_seconds,
        poll_timeout_seconds=poll_timeout_seconds or config.poll_timeout_seconds,
    )
    _mail_reader_log(
        "准备连接 IMAP: "
        f"server={config.imap_server} port={config.imap_port} "
        f"folder={config.folder} target={config.target_to}"
    )
    with imaplib.IMAP4_SSL(config.imap_server, config.imap_port) as client:
        login_status, _ = client.login(config.email, config.auth_code)
        if login_status != "OK":
            raise RuntimeError(f"Failed to log in to {login_failure_label}")
        _mail_reader_log(f"IMAP 登录成功: {login_failure_label}")
        select_status, _ = client.select(config.folder)
        if select_status != "OK":
            raise RuntimeError(f"Failed to select folder: {config.folder}")
        _mail_reader_log(f"邮箱文件夹选择成功: {config.folder}")
        return poll_for_matching_verification_code(
            client,
            config.target_to,
            poll_interval_seconds=config.poll_interval_seconds,
            poll_timeout_seconds=config.poll_timeout_seconds,
        )


def main(
    argv: list[str] | None = None,
    *,
    env_prefix: str,
    default_imap_server: str,
    default_imap_port: int = 993,
    login_failure_label: str = "IMAP mailbox",
) -> None:
    args = parse_args(argv)
    config = apply_cli_overrides(
        load_config(
            env_prefix=env_prefix,
            default_imap_server=default_imap_server,
            default_imap_port=default_imap_port,
            require_target_to=args.to is None,
        ),
        args,
    )
    with imaplib.IMAP4_SSL(config.imap_server, config.imap_port) as client:
        login_status, _ = client.login(config.email, config.auth_code)
        if login_status != "OK":
            raise RuntimeError(f"Failed to log in to {login_failure_label}")

        select_status, _ = client.select(config.folder)
        if select_status != "OK":
            raise RuntimeError(f"Failed to select folder: {config.folder}")

        if args.full:
            print(
                poll_for_matching_unread_message(
                    client,
                    config.target_to,
                    poll_interval_seconds=config.poll_interval_seconds,
                    poll_timeout_seconds=config.poll_timeout_seconds,
                )
            )
            return

        code = poll_for_matching_verification_code(
            client,
            config.target_to,
            poll_interval_seconds=config.poll_interval_seconds,
            poll_timeout_seconds=config.poll_timeout_seconds,
        )
        if not code:
            raise SystemExit(
                f"No verification code found for target: {config.target_to} "
                f"within {config.poll_timeout_seconds} seconds"
            )
        print(code)
