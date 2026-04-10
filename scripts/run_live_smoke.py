from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import firetest.orchestration.email_pool_producer as producer
from firetest.support.compact_console import compact_console_contract
from firetest.orchestration.email_queue_consumer import ConsumerStats, consume_next_email
from firetest.storage.duck_registry import mark_relay_exhausted
from firetest.storage.email_queue import list_emails


def _as_bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _log(message: str) -> None:
    print(f"[live-smoke] {message}")


def main() -> int:
    with compact_console_contract():
        os.environ.setdefault("MAIL_PROVIDER", "duckmail")

        queue_file = Path(tempfile.gettempdir()) / f"firetest-live-smoke-{os.getpid()}.txt"
        producer_state_file = Path(tempfile.gettempdir()) / f"firetest-live-smoke-{os.getpid()}-producer_state.json"
        duck_use_list_file = Path(tempfile.gettempdir()) / f"firetest-live-smoke-{os.getpid()}-duck_use_list.txt"
        duck_pool_file = Path(tempfile.gettempdir()) / f"firetest-live-smoke-{os.getpid()}-duckaddress.txt"
        duck_state_file = duck_pool_file.with_name("duck_state.json")
        if queue_file.exists():
            queue_file.unlink()
        producer_state_file.unlink(missing_ok=True)
        duck_use_list_file.unlink(missing_ok=True)
        duck_pool_file.unlink(missing_ok=True)
        duck_state_file.unlink(missing_ok=True)

        try:
            # Relay 地址生产已整体停用，smoke 固定验证 Duck 生产 + Zoho 收信链路。
            mark_relay_exhausted(state_file=producer_state_file)
            producer.fill_pool_once(
                queue_file=queue_file,
                max_pending=1,
                duck_use_list_file=duck_use_list_file,
                producer_state_file=producer_state_file,
                duck_pool_file=duck_pool_file,
            )
            emails = list_emails(queue_file=queue_file)
            if not emails:
                _log("producer 未能创建新的 duck 地址")
                return 5

            created_email = emails[0]
            _log(f"本次真实跑使用地址: {created_email}")

            stats = ConsumerStats()
            processed = consume_next_email(
                queue_file=queue_file,
                duck_use_list_file=duck_use_list_file,
                stats=stats,
            )
            if not processed:
                _log("consumer 未消费队列中的地址")
                return 6

            _log(f"真实跑结果: success={stats.succeeded}, failed={stats.failed}")
            if stats.succeeded == 1 and stats.failed == 0:
                _log("真实跑成功")
                return 0
            _log("真实跑失败")
            return 7
        finally:
            try:
                queue_file.unlink(missing_ok=True)
            except Exception:
                pass
            for path in (producer_state_file, duck_use_list_file, duck_pool_file, duck_state_file):
                try:
                    path.unlink(missing_ok=True)
                except Exception:
                    pass


if __name__ == "__main__":
    raise SystemExit(main())
