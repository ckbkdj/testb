from __future__ import annotations

import os
import time
from pathlib import Path

import firetest.providers.duck_pool as duck_pool
from firetest.paths import PROJECT_ROOT
from firetest.storage.duck_registry import (
    DEFAULT_DUCK_USE_LIST_FILE,
    DEFAULT_PRODUCER_STATE_FILE,
    is_used_duck_email,
    load_producer_state,
    mark_duck_exhausted,
)
from firetest.storage.email_queue import append_email, email_count, list_emails

get_duck = duck_pool
QUEUE_FILE = PROJECT_ROOT / os.getenv("QUEUE_FILE", "email.txt")
EMAIL_POOL_MAX = int(os.getenv("EMAIL_POOL_MAX", "3"))
PRODUCER_POLL_SECONDS = float(os.getenv("PRODUCER_POLL_SECONDS", "3"))
PRODUCER_CREATE_DELAY_SECONDS = float(os.getenv("PRODUCER_CREATE_DELAY_SECONDS", "10"))
DUCK_USE_LIST_FILE = Path(os.getenv("DUCK_USE_LIST_FILE", str(DEFAULT_DUCK_USE_LIST_FILE)))
PRODUCER_STATE_FILE = Path(os.getenv("PRODUCER_STATE_FILE", str(DEFAULT_PRODUCER_STATE_FILE)))
DUCK_POOL_FILE = Path(os.getenv("DUCK_ADDRESS_FILE", str(PROJECT_ROOT / "duckaddress.txt")))
DUCK_REPEAT_THRESHOLD = int(os.getenv("DUCK_REPEAT_THRESHOLD", "3"))


def _log_pool_count(queue_file: Path = QUEUE_FILE) -> None:
    print(f"[email] 褰撳墠 Email 姹犲唴鏁伴噺锛歿email_count(queue_file=queue_file)}")


def _current_source(producer_state_file: Path = PRODUCER_STATE_FILE) -> str:
    return str(load_producer_state(state_file=producer_state_file).get("active_source") or "duck").strip().lower()


def _queue_contains(email: str, queue_file: Path = QUEUE_FILE) -> bool:
    normalized = str(email or "").strip().lower()
    return bool(normalized and normalized in set(list_emails(queue_file=queue_file)))


def _produce_duck_queue_email(
    *,
    queue_file: Path,
    duck_pool_file: Path,
    duck_use_list_file: Path,
) -> bool | None:
    address = get_duck.produce_one_duck_address(
        address_file=str(duck_pool_file),
        stop_count=max(1, DUCK_REPEAT_THRESHOLD),
        delay_seconds=0,
    )
    if not address:
        return None

    get_duck.remove_duck_addresses([address], address_file=str(duck_pool_file))
    if is_used_duck_email(address, use_list_file=duck_use_list_file):
        print(f"[duckmail] 涓㈠純宸茬敤鍦板潃: {address}")
        return False
    if _queue_contains(address, queue_file=queue_file):
        print(f"[duckmail] 涓㈠純闃熷垪閲嶅鍦板潃: {address}")
        return False
    return append_email(address, queue_file=queue_file)


def fill_pool_once(
    queue_file: Path = QUEUE_FILE,
    max_pending: int = EMAIL_POOL_MAX,
    duck_use_list_file: Path = DUCK_USE_LIST_FILE,
    producer_state_file: Path = PRODUCER_STATE_FILE,
    duck_pool_file: Path = DUCK_POOL_FILE,
) -> int:
    appended = False
    while email_count(queue_file=queue_file) < max_pending:
        source = _current_source(producer_state_file=producer_state_file)
        if source == "done":
            break

        if source != "duck":
            print(f"[璋冨害] 蹇界暐宸插仠鐢ㄧ殑鐢熶骇婧? {source}锛岀户缁娇鐢?Duck 鐢熶骇鑰?")

        created: bool | None = False
        try:
            created = _produce_duck_queue_email(
                queue_file=queue_file,
                duck_pool_file=duck_pool_file,
                duck_use_list_file=duck_use_list_file,
            )
        except get_duck.DuckAddressExhaustedError as exc:
            print(f"[duckmail] 鐢熶骇鑰呭仠姝? {exc}")
            mark_duck_exhausted(str(exc), state_file=producer_state_file)
            break

        if created is None:
            break
        if created:
            appended = True
            if email_count(queue_file=queue_file) < max_pending and PRODUCER_CREATE_DELAY_SECONDS > 0:
                time.sleep(PRODUCER_CREATE_DELAY_SECONDS)
    current_count = email_count(queue_file=queue_file)
    if appended:
        _log_pool_count(queue_file=queue_file)
    return current_count


def main() -> None:
    while True:
        if _current_source(producer_state_file=PRODUCER_STATE_FILE) == "done":
            return
        current = email_count(queue_file=QUEUE_FILE)
        if current >= EMAIL_POOL_MAX:
            time.sleep(PRODUCER_POLL_SECONDS)
            continue
        fill_pool_once(
            queue_file=QUEUE_FILE,
            max_pending=EMAIL_POOL_MAX,
            duck_use_list_file=DUCK_USE_LIST_FILE,
            producer_state_file=PRODUCER_STATE_FILE,
            duck_pool_file=DUCK_POOL_FILE,
        )
        time.sleep(PRODUCER_POLL_SECONDS)


fill_email_pool_once = fill_pool_once


if __name__ == "__main__":
    main()
