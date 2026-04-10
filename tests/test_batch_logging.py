import io
import importlib.util
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from firetest.runtime.registration_engine import _capture_stage_output
from firetest.orchestration.email_queue_consumer import ConsumerStats
from firetest.storage.email_queue import append_email
from firetest.support.compact_console import compact_console_contract


class BatchLoggingTests(unittest.TestCase):
    def _load_live_batch_module(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / 'scripts' / 'run_live_batch.py'
        spec = importlib.util.spec_from_file_location('run_live_batch_test_batch_logging', script_path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    def test_capture_stage_output_suppresses_raw_console_logs_in_compact_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = Path(temp_dir) / "debug.log"
            stdout_buffer = io.StringIO()
            stderr_buffer = io.StringIO()

            with mock.patch.dict(
                os.environ,
                {
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(debug_file),
                    "GITHUB_ACTIONS": "1",
                },
                clear=False,
            ):
                with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
                    with _capture_stage_output() as captured:
                        print("raw browser log")
                        print("raw error log", file=sys.stderr)

            self.assertEqual(stdout_buffer.getvalue(), "")
            self.assertEqual(stderr_buffer.getvalue(), "")
            self.assertIn("raw browser log", captured.getvalue())
            self.assertIn("raw error log", captured.getvalue())
            self.assertTrue(debug_file.exists())
            debug_text = debug_file.read_text(encoding="utf-8")
            self.assertIn("raw browser log", debug_text)
            self.assertIn("raw error log", debug_text)

    def test_run_batch_compact_console_suppresses_non_contract_lines(self):
        module = self._load_live_batch_module()
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_file = Path(temp_dir) / "email.txt"
            debug_file = Path(temp_dir) / "debug.log"
            append_email("noisy@mozmail.com", queue_file=queue_file)

            def fake_worker(email, *, stats, queue_file, **_kwargs):
                del queue_file
                tag = email.split("@", 1)[0]
                print("✅ 跟踪获取到 code（长度: 90）")
                print("Access Token 长度: 1908")
                print(f"[{tag}]    ✅login_session 已获取")
                with stats.lock:
                    stats.succeeded += 1
                return True

            stdout_buffer = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(debug_file),
                },
                clear=False,
            ), \
                 mock.patch.object(module.producer, "fill_pool_once", return_value=0), \
                 mock.patch.object(module.firefox_relay, "delete_address", return_value=True), \
                 mock.patch.object(module.firefox_relay, "list_addresses", return_value=[]), \
                 redirect_stdout(stdout_buffer):
                result = module.run_batch(
                    target_success_count=1,
                    max_total_attempts=1,
                    queue_file=queue_file,
                    stats=ConsumerStats(),
                    email_pool_max=1,
                    refill_threshold=1,
                    recycle_relay_if_full=True,
                    worker_consume=fake_worker,
                    scheduler_poll_seconds=0.01,
                    fill_until_exhausted=False,
                )

            self.assertEqual(result.exit_code, 0)
            rendered = stdout_buffer.getvalue()
            self.assertIn("[调度] 当前 Email 池内数量 >0, 启动消费者。", rendered)
            self.assertIn("[noisy]    ✅login_session 已获取", rendered)
            self.assertNotIn("跟踪获取到 code", rendered)
            self.assertNotIn("Access Token 长度", rendered)
            self.assertTrue(debug_file.exists())
            debug_text = debug_file.read_text(encoding="utf-8")
            self.assertIn("✅ 跟踪获取到 code（长度: 90）", debug_text)
            self.assertIn("Access Token 长度: 1908", debug_text)

    def test_compact_console_allows_firefox_relay_scheduler_logs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = Path(temp_dir) / "debug.log"
            stdout_buffer = io.StringIO()

            with mock.patch.dict(
                os.environ,
                {
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(debug_file),
                },
                clear=False,
            ):
                with redirect_stdout(stdout_buffer):
                    with compact_console_contract():
                        print("[调度] Firefox Relay 切换账号: relay-1 -> relay-2（当前账号已限频）")
                        print("[调度] Firefox Relay 全部账号均已限频")
                        print("[调度] 噪音日志，不应显示")

            rendered = stdout_buffer.getvalue()
            self.assertIn("[调度] Firefox Relay 切换账号: relay-1 -> relay-2（当前账号已限频）", rendered)
            self.assertIn("[调度] Firefox Relay 全部账号均已限频", rendered)
            self.assertNotIn("[调度] 噪音日志，不应显示", rendered)

    def test_compact_stage_capture_does_not_swallow_other_thread_console_logs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = Path(temp_dir) / "debug.log"
            stdout_buffer = io.StringIO()
            capture_started = threading.Event()

            def worker():
                with _capture_stage_output():
                    capture_started.set()
                    time.sleep(0.1)
                    print("worker raw stage log")

            with mock.patch.dict(
                os.environ,
                {
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(debug_file),
                },
                clear=False,
            ):
                with redirect_stdout(stdout_buffer):
                    with compact_console_contract():
                        thread = threading.Thread(target=worker)
                        thread.start()
                        self.assertTrue(capture_started.wait(timeout=1))
                        print("[调度] 当前生产者已退出")
                        thread.join()

            rendered = stdout_buffer.getvalue()
            self.assertIn("[调度] 当前生产者已退出", rendered)
            debug_text = debug_file.read_text(encoding="utf-8")
            self.assertIn("worker raw stage log", debug_text)
            self.assertNotIn("[调度] 当前生产者已退出", debug_text)


if __name__ == "__main__":
    unittest.main()
