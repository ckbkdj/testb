import importlib.util
import io
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

fake_curl_cffi = types.ModuleType("curl_cffi")
try:
    from curl_cffi import requests as real_requests
except Exception:
    class _FakeSession:
        def __init__(self, *args, **kwargs):
            self.headers = {}
            self.proxies = {}
            self.cookies = types.SimpleNamespace(set=lambda *a, **k: None)

    real_requests = types.SimpleNamespace(Session=_FakeSession)

fake_curl_cffi.requests = real_requests
sys.modules.setdefault("curl_cffi", fake_curl_cffi)

from firetest.orchestration.email_queue_consumer import ConsumerStats
from firetest.storage.email_queue import append_email, email_count, list_emails


class LiveBatchScriptTests(unittest.TestCase):
    def _load_module(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / 'scripts' / 'run_live_batch.py'
        module_name = f'run_live_batch_{time.time_ns()}'
        spec = importlib.util.spec_from_file_location(module_name, script_path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    def test_run_batch_refills_when_pool_below_threshold_and_consumes_concurrently(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'

        refill_calls = []
        seeded = {'done': False}
        active = {'current': 0, 'max': 0}
        active_lock = threading.Lock()

        def fake_fill_pool_once(*, queue_file, max_pending):
            refill_calls.append(max_pending)
            while email_count(queue_file=queue_file) < max_pending:
                append_email(f'user-{len(refill_calls)}-{email_count(queue_file=queue_file)}@mozmail.com', queue_file=queue_file)
            return email_count(queue_file=queue_file)

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del queue_file
            with active_lock:
                active['current'] += 1
                active['max'] = max(active['max'], active['current'])
            time.sleep(0.05)
            with stats.lock:
                stats.succeeded += 1
            with active_lock:
                active['current'] -= 1
            return True

        output = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {
                'COMPACT_LOGS': '1',
                'DEBUG_LOG_FILE': str(Path(temp_dir.name) / 'debug.log'),
            },
            clear=False,
        ), \
             mock.patch.object(module.producer, 'fill_pool_once', side_effect=fake_fill_pool_once), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True), \
             redirect_stdout(output):
            result = module.run_batch(
                target_success_count=5,
                max_total_attempts=5,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=5,
                refill_threshold=3,
                recycle_relay_if_full=True,
                worker_consume=fake_worker,
                consumer_dispatch_interval_seconds=0.0,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stats.succeeded, 5)
        self.assertGreater(active['max'], 1)
        self.assertLessEqual(active['max'], 5)
        self.assertEqual(list_emails(queue_file=queue_file), [])
        self.assertTrue(refill_calls)
        rendered = output.getvalue()
        self.assertIn('[调度] 当前 Email 池内数量 >0, 启动消费者。', rendered)
        self.assertIn('[调度] 当前生产者已退出', rendered)

    def test_consumer_can_start_while_producer_is_still_refilling(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'

        append_email('seed-1@mozmail.com', queue_file=queue_file)
        append_email('seed-2@mozmail.com', queue_file=queue_file)

        producer_busy = threading.Event()
        consumer_started_during_refill = threading.Event()
        refill_calls = []

        def fake_fill_pool_once(*, queue_file, max_pending):
            refill_calls.append(max_pending)
            producer_busy.set()
            time.sleep(0.1)
            while email_count(queue_file=queue_file) < max_pending:
                append_email(
                    f'refill-{len(refill_calls)}-{email_count(queue_file=queue_file)}@mozmail.com',
                    queue_file=queue_file,
                )
            producer_busy.clear()
            return email_count(queue_file=queue_file)

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del email, queue_file
            if producer_busy.is_set():
                consumer_started_during_refill.set()
            with stats.lock:
                stats.succeeded += 1
            time.sleep(0.02)
            return True

        with mock.patch.object(module.producer, 'fill_pool_once', side_effect=fake_fill_pool_once), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True):
            result = module.run_batch(
                target_success_count=4,
                max_total_attempts=6,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=5,
                refill_threshold=3,
                recycle_relay_if_full=True,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.01,
                consumer_dispatch_interval_seconds=0.0,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 0)
        self.assertTrue(refill_calls)
        self.assertTrue(
            consumer_started_during_refill.is_set(),
            '消费者应在生产者补池尚未结束时就开始消费，避免串行阻塞',
        )

    def test_run_batch_throttles_consumer_dispatches(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        append_email('seed-1@mozmail.com', queue_file=queue_file)
        append_email('seed-2@mozmail.com', queue_file=queue_file)
        append_email('seed-3@mozmail.com', queue_file=queue_file)

        fake_clock = {'now': 100.0}
        sleep_calls = []
        real_sleep = time.sleep

        def fake_monotonic():
            return fake_clock['now']

        def fake_sleep(seconds):
            sleep_calls.append(seconds)
            fake_clock['now'] += seconds
            return None

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del email, queue_file
            with stats.lock:
                stats.succeeded += 1
            real_sleep(0.02)
            return True

        with mock.patch.object(module.producer, 'fill_pool_once', return_value=0), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True), \
             mock.patch.object(module.time, 'monotonic', side_effect=fake_monotonic), \
             mock.patch.object(module.time, 'sleep', side_effect=fake_sleep):
            result = module.run_batch(
                target_success_count=3,
                max_total_attempts=3,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=5,
                refill_threshold=3,
                recycle_relay_if_full=True,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.0,
                consumer_dispatch_interval_seconds=0.2,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 0)
        self.assertGreaterEqual(sleep_calls.count(0.2), 2)

    def test_run_batch_spaces_consumer_dispatches_across_loops(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        append_email('seed-1@mozmail.com', queue_file=queue_file)
        append_email('seed-2@mozmail.com', queue_file=queue_file)

        fake_clock = {'now': 100.0}
        sleep_calls = []
        real_sleep = time.sleep

        def fake_monotonic():
            return fake_clock['now']

        def fake_sleep(seconds):
            sleep_calls.append(seconds)
            fake_clock['now'] += seconds
            return None

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del email, queue_file
            with stats.lock:
                stats.succeeded += 1
            real_sleep(0.02)
            return True

        with mock.patch.object(module.producer, 'fill_pool_once', return_value=0), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True), \
             mock.patch.object(module.time, 'monotonic', side_effect=fake_monotonic), \
             mock.patch.object(module.time, 'sleep', side_effect=fake_sleep):
            result = module.run_batch(
                target_success_count=2,
                max_total_attempts=2,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=2,
                refill_threshold=3,
                recycle_relay_if_full=True,
                max_workers=1,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.0,
                consumer_dispatch_interval_seconds=0.2,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 0)
        self.assertGreaterEqual(sleep_calls.count(0.2), 1)

    def test_compute_target_pending_refills_queue_back_to_pool_max_even_with_inflight_workers(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        append_email('queued-1@mozmail.com', queue_file=queue_file)
        append_email('queued-2@mozmail.com', queue_file=queue_file)

        state = module._BatchRuntimeState()
        with state.lock:
            state.attempts_started = 2
            state.in_flight = {
                'inflight-1@mozmail.com': mock.Mock(),
                'inflight-2@mozmail.com': mock.Mock(),
            }

        current_queue, target_pending, remaining_attempt_budget, in_flight_emails = module._compute_target_pending(
            stats=ConsumerStats(),
            state=state,
            queue_file=queue_file,
            target_success_count=500,
            max_total_attempts=650,
            email_pool_max=3,
        )

        self.assertEqual(current_queue, 2)
        self.assertEqual(target_pending, 3)
        self.assertEqual(remaining_attempt_budget, 648)
        self.assertEqual(len(in_flight_emails), 2)

    def test_run_batch_drains_existing_queue_before_failing_when_firefox_relay_is_paused(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        append_email('already-queued@mozmail.com', queue_file=queue_file)

        def fake_fill_pool_once(*, queue_file, max_pending):
            del queue_file, max_pending
            raise module.firefox_relay.FirefoxRelayPausedError('Your account is on pause.')

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del email, queue_file
            with stats.lock:
                stats.succeeded += 1
            time.sleep(0.01)
            return True

        output = io.StringIO()
        with mock.patch.object(module.producer, 'fill_pool_once', side_effect=fake_fill_pool_once), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True), \
             redirect_stdout(output):
            result = module.run_batch(
                target_success_count=2,
                max_total_attempts=2,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=5,
                refill_threshold=3,
                recycle_relay_if_full=True,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.01,
                consumer_dispatch_interval_seconds=0.0,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 6)
        self.assertEqual(result.stats.succeeded, 1)
        self.assertEqual(list_emails(queue_file=queue_file), [])
        rendered = output.getvalue()
        self.assertIn('Firefox Relay 账号持续暂停', rendered)
        self.assertNotIn('后重试生产', rendered)

    def test_run_batch_drains_existing_queue_before_exiting_when_all_relay_accounts_are_rate_limited(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        append_email('already-queued@mozmail.com', queue_file=queue_file)

        def fake_fill_pool_once(*, queue_file, max_pending):
            del queue_file, max_pending
            raise module.firefox_relay.FirefoxRelayRateLimitedError('全部账号均已限频')

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del email, queue_file
            with stats.lock:
                stats.succeeded += 1
            return True

        output = io.StringIO()
        with mock.patch.object(module.producer, 'fill_pool_once', side_effect=fake_fill_pool_once), \
             mock.patch.object(module.firefox_relay, 'reload_accounts_from_env', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True), \
             redirect_stdout(output):
            result = module.run_batch(
                target_success_count=2,
                max_total_attempts=2,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=5,
                refill_threshold=3,
                recycle_relay_if_full=True,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.01,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 7)
        self.assertEqual(result.stats.succeeded, 1)
        self.assertEqual(list_emails(queue_file=queue_file), [])
        rendered = output.getvalue()
        self.assertIn('Firefox Relay 全部账号均已限频', rendered)
        self.assertIn('[调度] Email 池已空，消费者已退出', rendered)

    def test_run_batch_retries_fill_after_rate_limit_drain_and_resumes_consumers(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        append_email('already-queued@mozmail.com', queue_file=queue_file)

        fill_calls = {'count': 0}

        def fake_fill_pool_once(*, queue_file, max_pending):
            fill_calls['count'] += 1
            if fill_calls['count'] == 1:
                raise module.firefox_relay.FirefoxRelayRateLimitedError('全部账号均已限频')
            append_email('recovered@mozmail.com', queue_file=queue_file)
            return email_count(queue_file=queue_file)

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del email, queue_file
            with stats.lock:
                stats.succeeded += 1
            return True

        output = io.StringIO()
        with mock.patch.object(module.producer, 'fill_pool_once', side_effect=fake_fill_pool_once), \
             mock.patch.object(module.firefox_relay, 'reload_accounts_from_env', return_value=[]) as reload_accounts, \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True), \
             redirect_stdout(output):
            result = module.run_batch(
                target_success_count=2,
                max_total_attempts=3,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=5,
                refill_threshold=3,
                recycle_relay_if_full=True,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.01,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stats.succeeded, 2)
        self.assertEqual(list_emails(queue_file=queue_file), [])
        self.assertGreaterEqual(fill_calls['count'], 2)
        reload_accounts.assert_called_once()
        rendered = output.getvalue()
        self.assertGreaterEqual(rendered.count('[调度] 当前 Email 池内数量 >0, 启动消费者。'), 2)
        self.assertIn('[调度] Email 池已空，消费者已退出', rendered)

    def test_ensure_relay_capacity_waits_instead_of_failing_when_all_slots_are_temporarily_protected(self):
        module = self._load_module()
        relay_addresses = [
            {"id": str(index), "full_address": f"user-{index}@mozmail.com"}
            for index in range(5)
        ]
        protected = {item["full_address"] for item in relay_addresses}

        with mock.patch.object(module.firefox_relay, 'list_addresses', return_value=relay_addresses), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True) as delete_address:
            ok, reason = module._ensure_relay_capacity(
                required_slots=2,
                email_pool_max=5,
                recycle_relay_if_full=True,
                protected_emails=protected,
            )

        self.assertTrue(ok)
        self.assertEqual(reason, "")
        delete_address.assert_not_called()

    def test_run_batch_fails_fast_when_first_wave_has_zero_successes(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        for idx in range(5):
            append_email(f'fail-{idx}@mozmail.com', queue_file=queue_file)

        attempted = []

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            attempted.append(email)
            del queue_file
            with stats.lock:
                stats.failed += 1
            time.sleep(0.01)
            return False

        with mock.patch.object(module.producer, 'fill_pool_once', return_value=5), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True):
            result = module.run_batch(
                target_success_count=10,
                max_total_attempts=20,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=5,
                refill_threshold=3,
                recycle_relay_if_full=True,
                max_workers=2,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.01,
                consumer_dispatch_interval_seconds=0.0,
                fill_until_exhausted=False,
            )

        self.assertEqual(result.exit_code, 9)
        self.assertEqual(result.stats.succeeded, 0)
        self.assertEqual(result.stats.failed, 2)
        self.assertEqual(len(attempted), 2)
        self.assertEqual(list_emails(queue_file=queue_file), [])

    def test_run_batch_duck_fill_mode_waits_for_producer_exhaustion_before_exiting(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'

        producer_done = {'value': False}
        fill_calls = {'count': 0}

        def fake_fill_pool_once(*, queue_file, max_pending):
            del max_pending
            fill_calls['count'] += 1
            if fill_calls['count'] == 1:
                append_email('first@duck.com', queue_file=queue_file)
                append_email('second@duck.com', queue_file=queue_file)
                producer_done['value'] = True
            return email_count(queue_file=queue_file)

        def fake_done_info():
            if producer_done['value']:
                return True, 'all_duck_tokens_repeated'
            return False, ''

        def fake_worker(email, *, stats, queue_file, **_kwargs):
            del email, queue_file
            with stats.lock:
                stats.succeeded += 1
            time.sleep(0.01)
            return True

        output = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {
                'COMPACT_LOGS': '1',
                'DEBUG_LOG_FILE': str(Path(temp_dir.name) / 'debug.log'),
            },
            clear=False,
        ), \
             mock.patch.object(module, '_duck_producer_done_info', side_effect=fake_done_info), \
             mock.patch.object(module.producer, 'fill_pool_once', side_effect=fake_fill_pool_once), \
             mock.patch.object(module.firefox_relay, 'delete_address', return_value=True), \
             mock.patch.object(module.firefox_relay, 'list_addresses', return_value=[]), \
             redirect_stdout(output):
            result = module.run_batch(
                target_success_count=1,
                max_total_attempts=1,
                queue_file=queue_file,
                stats=ConsumerStats(),
                email_pool_max=2,
                refill_threshold=2,
                worker_consume=fake_worker,
                scheduler_poll_seconds=0.01,
                consumer_dispatch_interval_seconds=0.0,
                fill_until_exhausted=True,
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stats.succeeded, 2)
        self.assertEqual(list_emails(queue_file=queue_file), [])
        self.assertEqual(fill_calls['count'], 1)
        rendered = output.getvalue()
        self.assertIn('Duck 填充模式已启用', rendered)
        self.assertIn('Duck 生产者已确认所有 token 均已耗尽', rendered)
        self.assertIn('当前生产者已退出（原因: all_duck_tokens_repeated）', rendered)
        self.assertIn('Duck 填充模式已完成', rendered)


    def test_ensure_relay_capacity_is_skipped_in_duck_mode(self):
        module = self._load_module()

        with mock.patch.dict(os.environ, {'MAIL_PROVIDER': 'duckmail'}, clear=False),              mock.patch.object(module.firefox_relay, 'list_addresses', side_effect=AssertionError('should not query relay')):
            ok, reason = module._ensure_relay_capacity(
                required_slots=3,
                email_pool_max=3,
                recycle_relay_if_full=True,
                protected_emails=set(),
            )

        self.assertTrue(ok)
        self.assertEqual(reason, '')

    def test_cleanup_pending_emails_does_not_delete_duck_addresses(self):
        module = self._load_module()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        queue_file = Path(temp_dir.name) / 'email.txt'
        append_email('one@duck.com', queue_file=queue_file)
        append_email('two@duck.com', queue_file=queue_file)

        with mock.patch.object(module.firefox_relay, 'delete_address', side_effect=AssertionError('duck email should not delete relay alias')):
            module._cleanup_pending_emails(queue_file)

        self.assertEqual(list_emails(queue_file=queue_file), [])



if __name__ == '__main__':
    unittest.main()
