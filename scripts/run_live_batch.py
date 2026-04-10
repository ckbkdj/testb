from __future__ import annotations

import os
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import firetest.providers.firefox_relay_pool as firefox_relay
import firetest.legacy.register_legacy as legacy
import firetest.orchestration.email_pool_producer as producer
from firetest.support.compact_console import compact_console_contract
from firetest.orchestration.email_queue_consumer import ConsumerStats, _log_global_stats, consume_claimed_email
from firetest.storage.email_queue import email_count, list_emails, pop_first_email, remove_email

SCHEDULER_POLL_SECONDS = float(os.getenv("BATCH_SCHEDULER_POLL_SECONDS", "0.5"))
BATCH_HEARTBEAT_SECONDS = float(os.getenv("BATCH_HEARTBEAT_SECONDS", "30"))
CONSUMER_DISPATCH_INTERVAL_SECONDS = float(os.getenv("CONSUMER_DISPATCH_INTERVAL_SECONDS", "15"))


def _as_bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _uses_duck_only_mail_provider() -> bool:
    return str(os.getenv("MAIL_PROVIDER", "duckmail") or "duckmail").strip().lower() == "duckmail"


def _duck_fill_until_exhausted_mode(fill_until_exhausted: bool | None = None) -> bool:
    if fill_until_exhausted is not None:
        return bool(fill_until_exhausted)
    return _uses_duck_only_mail_provider()


def _is_duck_email(email: str) -> bool:
    return str(email or "").strip().lower().endswith("@duck.com")


def _scheduler_log(message: str) -> None:
    with legacy._print_lock:
        print(message)


def _scheduler_debug_log(message: str) -> None:
    _scheduler_log(f"[调度-debug] {message}")


def _stats_snapshot(stats: ConsumerStats) -> tuple[int, int]:
    if hasattr(stats, "snapshot"):
        return stats.snapshot()
    return stats.succeeded, stats.failed


def _record_failure(stats: ConsumerStats) -> None:
    if hasattr(stats, "record_failure"):
        stats.record_failure()
        return
    stats.failed += 1


def _duck_producer_done_info() -> tuple[bool, str]:
    try:
        state = producer.load_producer_state(state_file=producer.PRODUCER_STATE_FILE)
    except Exception as error:
        return False, f"duck_state_unreadable:{error}"

    source = str(state.get("active_source") or "").strip().lower()
    reason = str(state.get("producer_exit_reason") or "").strip() or "duck_exhausted"
    return source == "done", reason


def _final_batch_exit_code(
    *,
    fill_until_exhausted: bool,
    exit_code: int,
) -> int:
    if fill_until_exhausted and exit_code == 10:
        return 0
    return exit_code


def _should_fail_fast_zero_success(
    *,
    succeeded: int,
    failed: int,
    attempts_started: int,
    in_flight_emails: set[str],
    exit_code: int,
    threshold: int,
) -> bool:
    return (
        not exit_code
        and succeeded == 0
        and failed >= threshold
        and attempts_started >= threshold
        and not in_flight_emails
    )


@dataclass
class BatchRunResult:
    exit_code: int
    stats: ConsumerStats


@dataclass
class _BatchRuntimeState:
    attempts_started: int = 0
    in_flight: dict[str, Future] = field(default_factory=dict)
    exit_code: int = 0
    exit_reason: str = ""
    consumer_started: bool = False
    lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def snapshot(self) -> tuple[int, set[str], int, str, bool]:
        with self.lock:
            return (
                self.attempts_started,
                set(self.in_flight.keys()),
                self.exit_code,
                self.exit_reason,
                self.consumer_started,
            )

    def current_futures(self) -> list[Future]:
        with self.lock:
            return list(self.in_flight.values())

    def mark_consumer_started(self) -> bool:
        with self.lock:
            if self.consumer_started:
                return False
            self.consumer_started = True
            return True

    def register_future(self, email: str, future: Future) -> None:
        normalized_email = str(email or "").strip().lower()
        with self.lock:
            self.in_flight[normalized_email] = future
            self.attempts_started += 1

    def pop_done_futures(self) -> list[tuple[str, Future]]:
        done: list[tuple[str, Future]] = []
        with self.lock:
            for email, future in list(self.in_flight.items()):
                if not future.done():
                    continue
                done.append((email, future))
                self.in_flight.pop(email, None)
        return done

    def set_exit(self, code: int, reason: str = "") -> None:
        with self.lock:
            if self.exit_code:
                return
            self.exit_code = int(code)
            self.exit_reason = str(reason or "").strip()

    def clear_exit(self) -> None:
        with self.lock:
            self.exit_code = 0
            self.exit_reason = ""

    def reset_consumer_started(self) -> None:
        with self.lock:
            self.consumer_started = False


def _cleanup_pending_emails(queue_file: Path) -> None:
    for email in list_emails(queue_file=queue_file):
        if not _is_duck_email(email):
            firefox_relay.delete_address(email)
        remove_email(email, queue_file=queue_file)


def _ensure_relay_capacity(
    *,
    required_slots: int,
    email_pool_max: int,
    recycle_relay_if_full: bool,
    protected_emails: set[str] | None = None,
) -> tuple[bool, str]:
    if _uses_duck_only_mail_provider():
        return True, ""
    if required_slots <= 0:
        return True, ""

    protected = {
        str(email or "").strip().lower()
        for email in (protected_emails or set())
        if str(email or "").strip()
    }
    relay_addresses = firefox_relay.list_addresses() or []
    available_slots = max(email_pool_max - len(relay_addresses), 0)
    shortfall = max(required_slots - available_slots, 0)
    if shortfall <= 0:
        return True, ""

    if not recycle_relay_if_full:
        return True, ""

    victims: list[str] = []
    for item in relay_addresses:
        email = str(item.get("full_address") or "").strip().lower()
        if email and email not in protected:
            victims.append(email)

    if not victims:
        return True, ""

    for victim in victims[: min(len(victims), shortfall)]:
        if not firefox_relay.delete_address(victim):
            return False, f"回收旧地址失败:{victim}"

    return True, ""


def _run_worker(
    email: str,
    *,
    worker_consume: Callable[..., bool],
    stats: ConsumerStats,
    queue_file: Path,
) -> bool:
    try:
        return bool(worker_consume(email, stats=stats, queue_file=queue_file))
    except Exception as error:
        tag = str(email or "").split("@", 1)[0]
        _scheduler_log(f"[{tag}]    ❌注册失败:{error}")
        _record_failure(stats)
        if not _is_duck_email(email):
            firefox_relay.delete_address(email)
        remove_email(email, queue_file=queue_file)
        _log_global_stats(stats, queue_file=queue_file)
        return False


def _drain_completed_futures(state: _BatchRuntimeState) -> None:
    for email, future in state.pop_done_futures():
        try:
            future.result()
        except Exception as error:
            tag = str(email or "").split("@", 1)[0]
            _scheduler_log(f"[{tag}]    ❌注册失败:{error}")


def _wait_for_tick(state: _BatchRuntimeState, poll_seconds: float) -> None:
    futures = state.current_futures()
    if futures:
        wait(futures, timeout=poll_seconds, return_when=FIRST_COMPLETED)
        return
    time.sleep(poll_seconds)


def _wait_for_next_consumer_slot(
    *,
    stop_event: Event,
    last_dispatch_monotonic: float | None,
    consumer_dispatch_interval_seconds: float,
    scheduler_poll_seconds: float,
) -> bool:
    if consumer_dispatch_interval_seconds <= 0 or last_dispatch_monotonic is None:
        return True

    while not stop_event.is_set():
        elapsed = time.monotonic() - last_dispatch_monotonic
        remaining = consumer_dispatch_interval_seconds - elapsed
        if remaining <= 0:
            return True
        sleep_seconds = remaining
        if scheduler_poll_seconds > 0:
            sleep_seconds = min(remaining, scheduler_poll_seconds)
        time.sleep(sleep_seconds)
    return False


def _compute_target_pending(
    *,
    stats: ConsumerStats,
    state: _BatchRuntimeState,
    queue_file: Path,
    target_success_count: int,
    max_total_attempts: int,
    email_pool_max: int,
) -> tuple[int, int, int, set[str]]:
    succeeded, _failed = _stats_snapshot(stats)
    attempts_started, in_flight_emails, _exit_code, _exit_reason, _consumer_started = state.snapshot()
    remaining_attempt_budget = max(max_total_attempts - attempts_started, 0)
    current_queue = email_count(queue_file=queue_file)
    remaining_goal_budget = max(target_success_count - succeeded, 0)
    if remaining_attempt_budget <= 0 or remaining_goal_budget <= 0:
        target_pending = 0
    else:
        target_pending = min(email_pool_max, remaining_attempt_budget)
    return current_queue, target_pending, remaining_attempt_budget, set(in_flight_emails)


def _retry_fill_after_rate_limit_drain(
    *,
    state: _BatchRuntimeState,
    stats: ConsumerStats,
    queue_file: Path,
    target_success_count: int,
    max_total_attempts: int,
    email_pool_max: int,
    recycle_relay_if_full: bool,
) -> tuple[bool, int, str]:
    current_queue, target_pending, _remaining_attempt_budget, in_flight_emails = _compute_target_pending(
        stats=stats,
        state=state,
        queue_file=queue_file,
        target_success_count=target_success_count,
        max_total_attempts=max_total_attempts,
        email_pool_max=email_pool_max,
    )
    if current_queue > 0:
        return True, 0, ""
    if target_pending <= 0:
        return False, 7, "Firefox Relay 全部账号均已限频:全部账号均已限频"

    firefox_relay.reload_accounts_from_env()

    protected_emails = set(list_emails(queue_file=queue_file)) | set(in_flight_emails)
    required_slots = max(target_pending - current_queue, 0)
    ok, reason = _ensure_relay_capacity(
        required_slots=required_slots,
        email_pool_max=email_pool_max,
        recycle_relay_if_full=recycle_relay_if_full,
        protected_emails=protected_emails,
    )
    if not ok:
        _scheduler_log(f"[调度] {reason}")
        return False, 2, reason

    try:
        refreshed_count = producer.fill_pool_once(queue_file=queue_file, max_pending=target_pending)
    except firefox_relay.FirefoxRelayRateLimitedError as error:
        return False, 7, f"Firefox Relay 全部账号均已限频:{error}"
    except firefox_relay.FirefoxRelayPausedError as error:
        reason = f"Firefox Relay 账号持续暂停:{error}"
        _scheduler_log(f"[调度] {reason}，终止本次批量任务。")
        return False, 6, reason
    except firefox_relay.FirefoxRelayAuthError as error:
        reason = f"Firefox Relay 账号池不可用:{error}"
        _scheduler_log(f"[调度] {reason}，终止本次批量任务。")
        return False, 6, reason
    except Exception as error:
        reason = f"生产邮箱失败:{error}"
        _scheduler_log(f"[调度] {reason}")
        return False, 5, reason

    return refreshed_count > 0, 0 if refreshed_count > 0 else 7, (
        "" if refreshed_count > 0 else "Firefox Relay 全部账号均已限频:全部账号均已限频"
    )


def _producer_monitor(
    *,
    state: _BatchRuntimeState,
    stop_event: Event,
    stats: ConsumerStats,
    queue_file: Path,
    target_success_count: int,
    max_total_attempts: int,
    email_pool_max: int,
    refill_threshold: int,
    recycle_relay_if_full: bool,
    scheduler_poll_seconds: float,
    fail_fast_zero_success_attempts: int,
    fill_until_exhausted: bool,
) -> None:
    producer_exit_reason = "stop_event"
    try:
        while not stop_event.is_set():
            _drain_completed_futures(state)
            succeeded, failed = _stats_snapshot(stats)
            attempts_started, in_flight_emails, exit_code, _exit_reason, _consumer_started = state.snapshot()
            if exit_code:
                producer_exit_reason = _exit_reason or f"exit_code_{exit_code}"
                break
            if (not fill_until_exhausted) and _should_fail_fast_zero_success(
                succeeded=succeeded,
                failed=failed,
                attempts_started=attempts_started,
                in_flight_emails=in_flight_emails,
                exit_code=exit_code,
                threshold=fail_fast_zero_success_attempts,
            ):
                state.set_exit(9, "首波执行零成功")
                producer_exit_reason = "首波执行零成功"
                break
            if (not fill_until_exhausted) and succeeded == 0 and attempts_started >= fail_fast_zero_success_attempts:
                time.sleep(scheduler_poll_seconds)
                continue

            if fill_until_exhausted:
                duck_done, duck_reason = _duck_producer_done_info()
                _scheduler_debug_log(
                    "Producer 状态检查: "
                    f"duck_done={duck_done} "
                    f"duck_reason={duck_reason or '-'} "
                    f"queue={current_queue if 'current_queue' in locals() else email_count(queue_file=queue_file)} "
                    f"in_flight={len(in_flight_emails)}"
                )
                if duck_done:
                    _scheduler_log("[调度] Duck 生产者已确认所有 token 均已耗尽，停止继续补池，等待当前队列消费完成。")
                    state.set_exit(10, duck_reason or "duck_exhausted")
                    producer_exit_reason = duck_reason or "duck_exhausted"
                    break

            remaining_attempt_budget = max(max_total_attempts - attempts_started, 0)
            remaining_goal_budget = max(target_success_count - succeeded, 0)
            current_queue = email_count(queue_file=queue_file)
            if fill_until_exhausted:
                target_pending = email_pool_max
            elif remaining_attempt_budget <= 0 or remaining_goal_budget <= 0:
                target_pending = 0
            else:
                target_pending = min(email_pool_max, remaining_attempt_budget)

            if current_queue < refill_threshold and target_pending > current_queue:
                _scheduler_debug_log(
                    "Producer 准备补池: "
                    f"queue={current_queue} "
                    f"target_pending={target_pending} "
                    f"refill_threshold={refill_threshold} "
                    f"in_flight={len(in_flight_emails)} "
                    f"attempts_started={attempts_started} "
                    f"succeeded={succeeded} "
                    f"failed={failed}"
                )
                protected_emails = set(list_emails(queue_file=queue_file)) | set(in_flight_emails)
                required_slots = max(target_pending - current_queue, 0)
                ok, reason = _ensure_relay_capacity(
                    required_slots=required_slots,
                    email_pool_max=email_pool_max,
                    recycle_relay_if_full=recycle_relay_if_full,
                    protected_emails=protected_emails,
                )
                if not ok:
                    _scheduler_log(f"[调度] {reason}")
                    state.set_exit(2, reason)
                    break
                try:
                    new_queue = producer.fill_pool_once(queue_file=queue_file, max_pending=target_pending)
                    _scheduler_debug_log(
                        "Producer 补池完成: "
                        f"queue={new_queue} "
                        f"target_pending={target_pending} "
                        f"producer_source={producer.load_producer_state(state_file=producer.PRODUCER_STATE_FILE).get('active_source', '')}"
                    )
                except firefox_relay.FirefoxRelayRateLimitedError as error:
                    reason = f"Firefox Relay 全部账号均已限频:{error}"
                    if not getattr(error, "already_logged", False):
                        _scheduler_log("[调度] Firefox Relay 全部账号均已限频，待当前队列消费完成后退出。")
                    state.set_exit(7, reason)
                    producer_exit_reason = reason
                    break
                except firefox_relay.FirefoxRelayPausedError as error:
                    reason = f"Firefox Relay 账号持续暂停:{error}"
                    _scheduler_log(f"[调度] {reason}，终止本次批量任务。")
                    state.set_exit(6, reason)
                    producer_exit_reason = reason
                    break
                except firefox_relay.FirefoxRelayAuthError as error:
                    reason = f"Firefox Relay 账号池不可用:{error}"
                    _scheduler_log(f"[调度] {reason}，终止本次批量任务。")
                    state.set_exit(6, reason)
                    producer_exit_reason = reason
                    break
                except Exception as error:
                    reason = f"生产邮箱失败:{error}"
                    _scheduler_log(f"[调度] {reason}")
                    state.set_exit(5, reason)
                    producer_exit_reason = reason
                    break

                if fill_until_exhausted:
                    duck_done, duck_reason = _duck_producer_done_info()
                    if duck_done:
                        _scheduler_log("[调度] Duck 生产者已确认所有 token 均已耗尽，停止继续补池，等待当前队列消费完成。")
                        state.set_exit(10, duck_reason or "duck_exhausted")
                        producer_exit_reason = duck_reason or "duck_exhausted"
                        break

            if (not fill_until_exhausted) and (remaining_attempt_budget <= 0 or remaining_goal_budget <= 0):
                time.sleep(scheduler_poll_seconds)
                continue

            time.sleep(scheduler_poll_seconds)
    finally:
        _scheduler_log(f"[调度] 当前生产者已退出（原因: {producer_exit_reason}）")


def _consumer_monitor(
    *,
    state: _BatchRuntimeState,
    stop_event: Event,
    executor: ThreadPoolExecutor,
    stats: ConsumerStats,
    queue_file: Path,
    target_success_count: int,
    max_total_attempts: int,
    worker_limit: int,
    worker_consume: Callable[..., bool],
    scheduler_poll_seconds: float,
    consumer_dispatch_interval_seconds: float,
    fail_fast_zero_success_attempts: int,
    fill_until_exhausted: bool,
) -> None:
    last_dispatch_monotonic: float | None = None
    while not stop_event.is_set():
        _drain_completed_futures(state)
        succeeded, failed = _stats_snapshot(stats)
        attempts_started, in_flight_emails, exit_code, _exit_reason, consumer_started = state.snapshot()
        if (not fill_until_exhausted) and _should_fail_fast_zero_success(
            succeeded=succeeded,
            failed=failed,
            attempts_started=attempts_started,
            in_flight_emails=in_flight_emails,
            exit_code=exit_code,
            threshold=fail_fast_zero_success_attempts,
        ):
            state.set_exit(9, "首波执行零成功")
            break

        current_queue = email_count(queue_file=queue_file)
        if exit_code and not in_flight_emails and current_queue == 0:
            break
        if current_queue > 0 and not consumer_started and state.mark_consumer_started():
            _scheduler_log("[调度] 当前 Email 池内数量 >0, 启动消费者。")

        in_flight_count = len(in_flight_emails)
        drain_mode = bool(exit_code)
        if drain_mode:
            available_workers = max(worker_limit - in_flight_count, 0)
        elif fill_until_exhausted:
            available_workers = max(worker_limit - in_flight_count, 0)
        else:
            remaining_attempt_budget = max(max_total_attempts - attempts_started, 0)
            remaining_goal_budget = max(target_success_count - (succeeded + in_flight_count), 0)
            available_workers = min(
                max(worker_limit - in_flight_count, 0),
                remaining_attempt_budget,
                remaining_goal_budget,
            )
            if succeeded == 0 and attempts_started >= fail_fast_zero_success_attempts:
                available_workers = 0

        dispatched = False
        while available_workers > 0 and not stop_event.is_set():
            if email_count(queue_file=queue_file) <= 0:
                break
            if not _wait_for_next_consumer_slot(
                stop_event=stop_event,
                last_dispatch_monotonic=last_dispatch_monotonic,
                consumer_dispatch_interval_seconds=consumer_dispatch_interval_seconds,
                scheduler_poll_seconds=scheduler_poll_seconds,
            ):
                break
            email = pop_first_email(queue_file=queue_file)
            if not email:
                break
            future = executor.submit(
                _run_worker,
                email,
                worker_consume=worker_consume,
                stats=stats,
                queue_file=queue_file,
            )
            state.register_future(email, future)
            last_dispatch_monotonic = time.monotonic()
            available_workers -= 1
            dispatched = True

        if not dispatched:
            _wait_for_tick(state, scheduler_poll_seconds)


def run_batch(
    *,
    target_success_count: int,
    max_total_attempts: int,
    queue_file: Path,
    stats: ConsumerStats | None = None,
    email_pool_max: int = 5,
    refill_threshold: int = 3,
    recycle_relay_if_full: bool = True,
    max_workers: int | None = None,
    worker_consume: Callable[..., bool] = consume_claimed_email,
    scheduler_poll_seconds: float = SCHEDULER_POLL_SECONDS,
    consumer_dispatch_interval_seconds: float = CONSUMER_DISPATCH_INTERVAL_SECONDS,
    fill_until_exhausted: bool | None = None,
) -> BatchRunResult:
    os.environ.setdefault("MAIL_PROVIDER", "duckmail")
    stats = stats or ConsumerStats()
    with compact_console_contract():
        fill_until_exhausted = _duck_fill_until_exhausted_mode(fill_until_exhausted)
        email_pool_max = max(1, int(email_pool_max))
        refill_threshold = max(1, min(int(refill_threshold), email_pool_max))
        worker_limit = max(1, min(int(max_workers or email_pool_max), email_pool_max))
        fail_fast_zero_success_attempts = max(1, min(worker_limit, target_success_count, max_total_attempts))
        state = _BatchRuntimeState()
        stop_event = Event()
        heartbeat_seconds = max(0.0, BATCH_HEARTBEAT_SECONDS)
        last_heartbeat = time.monotonic()

        if fill_until_exhausted:
            _scheduler_log("[调度] Duck 填充模式已启用：忽略 TARGET_SUCCESS_COUNT / MAX_TOTAL_ATTEMPTS，直到所有 token 仅返回已使用地址。")

        try:
            with ThreadPoolExecutor(max_workers=worker_limit) as executor:
                def _start_monitors(current_stop_event: Event) -> tuple[Thread, Thread]:
                    producer_thread = Thread(
                        target=_producer_monitor,
                        kwargs={
                            "state": state,
                            "stop_event": current_stop_event,
                            "stats": stats,
                            "queue_file": queue_file,
                            "target_success_count": target_success_count,
                            "max_total_attempts": max_total_attempts,
                            "email_pool_max": email_pool_max,
                            "refill_threshold": refill_threshold,
                            "recycle_relay_if_full": recycle_relay_if_full,
                            "scheduler_poll_seconds": scheduler_poll_seconds,
                            "fail_fast_zero_success_attempts": fail_fast_zero_success_attempts,
                            "fill_until_exhausted": fill_until_exhausted,
                        },
                        name="live-batch-producer",
                        daemon=True,
                    )
                    consumer_thread = Thread(
                        target=_consumer_monitor,
                        kwargs={
                            "state": state,
                            "stop_event": current_stop_event,
                            "executor": executor,
                            "stats": stats,
                            "queue_file": queue_file,
                            "target_success_count": target_success_count,
                            "max_total_attempts": max_total_attempts,
                            "worker_limit": worker_limit,
                            "worker_consume": worker_consume,
                            "scheduler_poll_seconds": scheduler_poll_seconds,
                            "consumer_dispatch_interval_seconds": consumer_dispatch_interval_seconds,
                            "fail_fast_zero_success_attempts": fail_fast_zero_success_attempts,
                            "fill_until_exhausted": fill_until_exhausted,
                        },
                        name="live-batch-consumer",
                        daemon=True,
                    )
                    producer_thread.start()
                    consumer_thread.start()
                    return producer_thread, consumer_thread

                producer_thread, consumer_thread = _start_monitors(stop_event)

                while True:
                    _drain_completed_futures(state)
                    succeeded, _failed = _stats_snapshot(stats)
                    attempts_started, in_flight_emails, exit_code, _exit_reason, _consumer_started = state.snapshot()
                    current_queue = email_count(queue_file=queue_file)

                    if (not fill_until_exhausted) and exit_code == 7 and not in_flight_emails and current_queue == 0:
                        stop_event.set()
                        producer_thread.join()
                        consumer_thread.join()
                        state.clear_exit()
                        recovered, recovery_exit_code, recovery_reason = _retry_fill_after_rate_limit_drain(
                            state=state,
                            stats=stats,
                            queue_file=queue_file,
                            target_success_count=target_success_count,
                            max_total_attempts=max_total_attempts,
                            email_pool_max=email_pool_max,
                            recycle_relay_if_full=recycle_relay_if_full,
                        )
                        if recovered and email_count(queue_file=queue_file) > 0:
                            state.reset_consumer_started()
                            stop_event = Event()
                            producer_thread, consumer_thread = _start_monitors(stop_event)
                            continue
                        state.set_exit(recovery_exit_code or 7, recovery_reason or "Firefox Relay 全部账号均已限频")
                        stop_event.set()
                        break

                    if (not fill_until_exhausted) and exit_code == 9 and not in_flight_emails:
                        stop_event.set()
                        break

                    if exit_code and not in_flight_emails and current_queue == 0:
                        stop_event.set()
                        break

                    if (
                        not fill_until_exhausted
                        and not exit_code
                        and succeeded == 0
                        and _failed >= fail_fast_zero_success_attempts
                        and attempts_started >= fail_fast_zero_success_attempts
                        and not in_flight_emails
                    ):
                        state.set_exit(9, "首波执行零成功")
                        stop_event.set()
                        break

                    if (not fill_until_exhausted) and succeeded >= target_success_count and not in_flight_emails:
                        _scheduler_log(f"[调度] 已达到目标成功数：{target_success_count}，停止继续生产。")
                        stop_event.set()
                        break

                    if (not fill_until_exhausted) and attempts_started >= max_total_attempts and not in_flight_emails:
                        if succeeded < target_success_count:
                            _scheduler_log(f"[调度] 已达到最大尝试次数：{max_total_attempts}")
                            state.set_exit(8, f"已达到最大尝试次数：{max_total_attempts}")
                        stop_event.set()
                        break

                    if heartbeat_seconds and time.monotonic() - last_heartbeat >= heartbeat_seconds:
                        _log_global_stats(stats, queue_file=queue_file)
                        _scheduler_debug_log(
                            "主循环心跳: "
                            f"queue={current_queue} "
                            f"in_flight={len(in_flight_emails)} "
                            f"attempts_started={attempts_started} "
                            f"succeeded={succeeded} "
                            f"failed={_failed} "
                            f"exit_code={exit_code or 0} "
                            f"consumer_started={_consumer_started}"
                        )
                        if fill_until_exhausted:
                            duck_done, duck_reason = _duck_producer_done_info()
                            _scheduler_debug_log(
                                f"Duck producer 心跳: done={duck_done} reason={duck_reason or '-'}"
                            )
                        last_heartbeat = time.monotonic()

                    time.sleep(scheduler_poll_seconds)

                producer_thread.join()
                consumer_thread.join()

                while state.current_futures():
                    _wait_for_tick(state, scheduler_poll_seconds)
                    _drain_completed_futures(state)
        finally:
            _cleanup_pending_emails(queue_file)
            if state.consumer_started:
                _scheduler_log("[调度] Email 池已空，消费者已退出（原因: queue_drained）")

        succeeded, _failed = _stats_snapshot(stats)
        _attempts_started, _in_flight_emails, exit_code, _exit_reason, _consumer_started = state.snapshot()
        if fill_until_exhausted and exit_code == 10:
            _scheduler_log("[调度] Duck 填充模式已完成：所有 token 均已耗尽，且队列已消费完毕。")
        if not exit_code and not fill_until_exhausted and succeeded < target_success_count:
            exit_code = 8
        exit_code = _final_batch_exit_code(
            fill_until_exhausted=fill_until_exhausted,
            exit_code=exit_code,
        )
        return BatchRunResult(exit_code=exit_code, stats=stats)


def main() -> int:
    target_success_count = int(os.getenv("TARGET_SUCCESS_COUNT", "200"))
    max_total_attempts = int(os.getenv("MAX_TOTAL_ATTEMPTS", str(max(target_success_count, 1) + 60)))
    email_pool_max = int(os.getenv("EMAIL_POOL_MAX", "3"))
    refill_threshold = int(os.getenv("EMAIL_POOL_REFILL_THRESHOLD", "3"))
    max_workers = int(os.getenv("MAX_BATCH_WORKERS", str(email_pool_max)))
    recycle_relay_if_full = _as_bool(os.getenv("RECYCLE_RELAY_IF_FULL", "true"))

    queue_file = Path(tempfile.gettempdir()) / f"firetest-live-batch-{os.getpid()}.txt"
    if queue_file.exists():
        queue_file.unlink()

    try:
        result = run_batch(
            target_success_count=target_success_count,
            max_total_attempts=max_total_attempts,
            queue_file=queue_file,
            stats=ConsumerStats(),
            email_pool_max=email_pool_max,
            refill_threshold=refill_threshold,
            recycle_relay_if_full=recycle_relay_if_full,
            max_workers=max_workers,
        )
        return result.exit_code
    finally:
        queue_file.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
