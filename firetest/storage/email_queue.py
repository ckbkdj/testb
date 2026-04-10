from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, TextIO

from firetest.paths import PROJECT_ROOT

DEFAULT_QUEUE_FILE = PROJECT_ROOT / "email.txt"


@contextmanager
def _locked_queue_file(queue_file: Path = DEFAULT_QUEUE_FILE) -> Iterator[TextIO]:
    queue_file = Path(queue_file)
    queue_file.parent.mkdir(parents=True, exist_ok=True)
    queue_file.touch(exist_ok=True)
    with queue_file.open("r+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield handle
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_emails(handle: TextIO) -> list[str]:
    handle.seek(0)
    return [line.strip() for line in handle.readlines() if line.strip()]


def _rewrite_emails(handle: TextIO, emails: list[str]) -> None:
    handle.seek(0)
    handle.truncate()
    if emails:
        handle.write("\n".join(emails) + "\n")
    handle.flush()


def list_emails(queue_file: Path = DEFAULT_QUEUE_FILE) -> list[str]:
    with _locked_queue_file(queue_file) as handle:
        return _read_emails(handle)


def email_count(queue_file: Path = DEFAULT_QUEUE_FILE) -> int:
    return len(list_emails(queue_file=queue_file))


def append_email(email: str, queue_file: Path = DEFAULT_QUEUE_FILE) -> bool:
    normalized = str(email or "").strip().lower()
    if not normalized:
        return False
    with _locked_queue_file(queue_file) as handle:
        emails = _read_emails(handle)
        if normalized in emails:
            return False
        emails.append(normalized)
        _rewrite_emails(handle, emails)
        return True


def peek_first_email(queue_file: Path = DEFAULT_QUEUE_FILE) -> str | None:
    with _locked_queue_file(queue_file) as handle:
        emails = _read_emails(handle)
        return emails[0] if emails else None


def pop_first_email(queue_file: Path = DEFAULT_QUEUE_FILE) -> str | None:
    with _locked_queue_file(queue_file) as handle:
        emails = _read_emails(handle)
        if not emails:
            return None
        first = emails.pop(0)
        _rewrite_emails(handle, emails)
        return first


def remove_email(email: str, queue_file: Path = DEFAULT_QUEUE_FILE) -> bool:
    normalized = str(email or "").strip().lower()
    if not normalized:
        return False
    with _locked_queue_file(queue_file) as handle:
        emails = _read_emails(handle)
        filtered = [item for item in emails if item != normalized]
        if len(filtered) == len(emails):
            return False
        _rewrite_emails(handle, filtered)
        return True
