from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

import firetest.providers.firefox_relay_pool as firefox_relay
import firetest.legacy.register_legacy as legacy
from firetest.paths import PROJECT_ROOT
from firetest.runtime.registration_engine import RegistrationEngine, _capture_stage_output, _extract_stage_failure_reason
from firetest.storage.duck_registry import DEFAULT_DUCK_USE_LIST_FILE, add_used_duck_email, is_used_duck_email
from firetest.storage.email_queue import email_count, pop_first_email, remove_email

QUEUE_FILE = PROJECT_ROOT / os.getenv("QUEUE_FILE", "email.txt")
CPA_UPLOAD_MAX_ATTEMPTS = int(os.getenv("CPA_UPLOAD_MAX_ATTEMPTS", "3"))
CPA_UPLOAD_RETRY_SECONDS = float(os.getenv("CPA_UPLOAD_RETRY_SECONDS", "2"))
DUCK_USE_LIST_FILE = Path(os.getenv("DUCK_USE_LIST_FILE", str(DEFAULT_DUCK_USE_LIST_FILE)))


@dataclass
class ConsumerStats:
    succeeded: int = 0
    failed: int = 0
    lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def record_success(self) -> None:
        with self.lock:
            self.succeeded += 1

    def record_failure(self) -> None:
        with self.lock:
            self.failed += 1

    def snapshot(self) -> tuple[int, int]:
        with self.lock:
            return self.succeeded, self.failed


def _log_global_stats(stats: ConsumerStats, queue_file: Path = QUEUE_FILE) -> None:
    succeeded, failed = stats.snapshot()
    print(f"[email] 褰撳墠 Email 姹犲唴鏁伴噺锛歿email_count(queue_file=queue_file)}")
    print(f"[account] 宸叉垚鍔燂細{succeeded}  宸插け璐ワ細{failed}")


def _upload_token_json_with_retry(
    token_json_path: str,
    max_attempts: int = CPA_UPLOAD_MAX_ATTEMPTS,
    retry_seconds: float = CPA_UPLOAD_RETRY_SECONDS,
) -> tuple[bool, str]:
    last_reason = "CPA 涓婁紶澶辫触"
    for attempt in range(1, max_attempts + 1):
        with _capture_stage_output() as buffer:
            ok = legacy._upload_token_json(token_json_path)
        if ok:
            return True, ""
        output = buffer.getvalue()
        last_reason = _extract_stage_failure_reason(output, "CPA 涓婁紶澶辫触")
        if attempt < max_attempts:
            time.sleep(retry_seconds)
    return False, last_reason


def _is_duck_email(email: str) -> bool:
    return str(email or "").strip().lower().endswith("@duck.com")


def _registration_provider_for_email(email: str) -> str:
    return "duckmail" if _is_duck_email(email) else "firefox_relay"


def _finalize_email(
    email: str,
    *,
    queue_file: Path = QUEUE_FILE,
    duck_use_list_file: Path = DUCK_USE_LIST_FILE,
) -> None:
    if _is_duck_email(email):
        add_used_duck_email(email, use_list_file=duck_use_list_file)
    else:
        firefox_relay.delete_address(email)
    remove_email(email, queue_file=queue_file)


def _normalize_failure_reason(reason: str, fallback: str = "鏈煡閿欒") -> str:
    return _extract_stage_failure_reason("", str(reason or fallback))


def consume_claimed_email(
    email: str,
    *,
    queue_file: Path = QUEUE_FILE,
    duck_use_list_file: Path = DUCK_USE_LIST_FILE,
    stats: ConsumerStats | None = None,
    proxy: str | None = None,
    output_file: str | None = None,
    upload_retry_seconds: float = CPA_UPLOAD_RETRY_SECONDS,
) -> bool:
    normalized_email = str(email or "").strip().lower()
    if not normalized_email:
        return False

    stats = stats or ConsumerStats()
    if _is_duck_email(normalized_email) and is_used_duck_email(normalized_email, use_list_file=duck_use_list_file):
        print(f"[duckmail] 涓㈠純宸茬敤鍦板潃: {normalized_email}")
        _log_global_stats(stats, queue_file=queue_file)
        return True

    engine = RegistrationEngine(
        idx=1,
        total=1,
        proxy=proxy if proxy is not None else legacy.DEFAULT_PROXY,
        output_file=output_file if output_file is not None else legacy.DEFAULT_OUTPUT_FILE,
        mailbox_email=normalized_email,
        provider=_registration_provider_for_email(normalized_email),
    )
    result = engine.run()
    active_email = str(result.email or normalized_email).strip().lower()
    tag = active_email.split("@", 1)[0]

    if not result.success:
        print(f"[{tag}]    鉂孋PA 涓婁紶澶辫触:{_normalize_failure_reason(result.error_message, '鍓嶇疆闃舵澶辫触')}")
        stats.record_failure()
        _finalize_email(active_email, queue_file=queue_file, duck_use_list_file=duck_use_list_file)
        _log_global_stats(stats, queue_file=queue_file)
        return True

    upload_ok, upload_reason = _upload_token_json_with_retry(
        result.token_json_path,
        max_attempts=CPA_UPLOAD_MAX_ATTEMPTS,
        retry_seconds=upload_retry_seconds,
    )
    if upload_ok:
        print(f"[{tag}]    鉁匔PA 涓婁紶鎴愬姛")
        stats.record_success()
    else:
        print(f"[{tag}]    鉂孋PA 涓婁紶澶辫触:{_normalize_failure_reason(upload_reason, 'CPA 涓婁紶澶辫触')}")
        stats.record_failure()

    _finalize_email(active_email, queue_file=queue_file, duck_use_list_file=duck_use_list_file)
    _log_global_stats(stats, queue_file=queue_file)
    return True


def consume_next_email(
    queue_file: Path = QUEUE_FILE,
    duck_use_list_file: Path = DUCK_USE_LIST_FILE,
    stats: ConsumerStats | None = None,
    proxy: str | None = None,
    output_file: str | None = None,
    upload_retry_seconds: float = CPA_UPLOAD_RETRY_SECONDS,
) -> bool:
    stats = stats or ConsumerStats()
    email = pop_first_email(queue_file=queue_file)
    if not email:
        return False

    return consume_claimed_email(
        email,
        queue_file=queue_file,
        duck_use_list_file=duck_use_list_file,
        stats=stats,
        proxy=proxy,
        output_file=output_file,
        upload_retry_seconds=upload_retry_seconds,
    )


def main() -> None:
    stats = ConsumerStats()
    while consume_next_email(queue_file=QUEUE_FILE, stats=stats):
        pass


consume_next_claimed_email = consume_claimed_email


if __name__ == "__main__":
    main()

