from __future__ import annotations

from firetest.providers.readers.imap_reader import (
    MailConfig,
    apply_cli_overrides,
    decode_mime_header,
    extract_body_text,
    extract_verification_code,
    fetch_message,
    fetch_unread_ids,
    format_message_output,
    html_to_text,
    main as _main,
    mark_message_as_seen,
    message_matches_target,
    message_matches_target_to,
    parse_args,
    poll_for_matching_unread_message,
    poll_for_matching_verification_code,
    process_latest_matching_unread_message,
)
from firetest.providers.readers.imap_reader import fetch_verification_code_for_recipient as _fetch_verification_code_for_recipient
from firetest.providers.readers.imap_reader import load_config as _load_config


def load_config(require_target_to: bool = True) -> MailConfig:
    return _load_config(
        env_prefix="ZOHO",
        default_imap_server="imap.zoho.com",
        default_imap_port=993,
        require_target_to=require_target_to,
    )


def fetch_verification_code_for_recipient(
    target_to: str,
    *,
    poll_interval_seconds: int | None = None,
    poll_timeout_seconds: int | None = None,
) -> str | None:
    return _fetch_verification_code_for_recipient(
        target_to,
        env_prefix="ZOHO",
        default_imap_server="imap.zoho.com",
        default_imap_port=993,
        poll_interval_seconds=poll_interval_seconds,
        poll_timeout_seconds=poll_timeout_seconds,
        login_failure_label="Zoho Mail IMAP",
    )


def main(argv: list[str] | None = None) -> None:
    _main(
        argv,
        env_prefix="ZOHO",
        default_imap_server="imap.zoho.com",
        default_imap_port=993,
        login_failure_label="Zoho Mail IMAP",
    )


if __name__ == "__main__":
    main()
