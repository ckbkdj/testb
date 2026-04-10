import importlib.util
import io
import os
import subprocess
import sys
import tempfile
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
from firetest.storage.email_queue import append_email


class RunLiveSmokeScriptImportTest(unittest.TestCase):
    def _load_module(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / 'scripts' / 'run_live_smoke.py'
        spec = importlib.util.spec_from_file_location('run_live_smoke_test', script_path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    def test_script_can_import_repo_modules_when_loaded_from_scripts_dir(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / 'scripts' / 'run_live_smoke.py'

        code = r'''
import runpy
import sys
import types
from pathlib import Path

repo_root = Path.cwd().resolve()
scripts_dir = repo_root / 'scripts'
filtered = []
for entry in sys.path[1:]:
    candidate = Path(entry or '.').resolve()
    if candidate == repo_root:
        continue
    filtered.append(entry)
sys.path[:] = [str(scripts_dir), *filtered]
fake_curl_cffi = types.ModuleType("curl_cffi")
fake_curl_cffi.requests = types.SimpleNamespace(Session=object)
sys.modules.setdefault("curl_cffi", fake_curl_cffi)
runpy.run_path(str(scripts_dir / 'run_live_smoke.py'), run_name='live_smoke_import_test')
print('IMPORT_OK')
'''
        result = subprocess.run(
            [sys.executable, '-c', code],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )

        self.assertEqual(
            result.returncode,
            0,
            msg=f'stdout:\n{result.stdout}\n\nstderr:\n{result.stderr}',
        )
        self.assertIn('IMPORT_OK', result.stdout)

    def test_main_compact_console_suppresses_live_smoke_noise(self):
        module = self._load_module()

        def fake_fill_pool_once(*, queue_file, max_pending, **_kwargs):
            del max_pending
            print("🆕 生成成功：smoke-noise")
            append_email("smoke-user@duck.com", queue_file=queue_file)
            print("[email] 当前 Email 池内数量：1")
            return 1

        def fake_consume_next_email(*, queue_file, stats, **_kwargs):
            del queue_file
            print("[smoke-user]    ✅login_session 已获取")
            print("[smoke-user]    ✅注册成功")
            print("[smoke-user]    ✅Oauth token 获取成功")
            print("[smoke-user]    ✅CPA 上传成功")
            stats.record_success()
            print("[email] 当前 Email 池内数量：0")
            print("[account] 已成功：1  已失败：0")
            return True

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), \
                 mock.patch.object(module.producer, "fill_pool_once", side_effect=fake_fill_pool_once), \
                 mock.patch.object(module, "consume_next_email", side_effect=fake_consume_next_email), \
                 redirect_stdout(output):
                exit_code = module.main()

        rendered = output.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("[email] 当前 Email 池内数量：1", rendered)
        self.assertIn("[smoke-user]    ✅login_session 已获取", rendered)
        self.assertIn("[smoke-user]    ✅CPA 上传成功", rendered)
        self.assertIn("[account] 已成功：1  已失败：0", rendered)
        self.assertNotIn("[live-smoke]", rendered)
        self.assertNotIn("🆕 生成成功", rendered)

    def test_main_exits_cleanly_when_producer_does_not_create_duck_address(self):
        module = self._load_module()
        output = io.StringIO()

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), \
                 mock.patch.object(
                     module.producer,
                     "fill_pool_once",
                     return_value=0,
                 ), \
                 redirect_stdout(output):
                exit_code = module.main()

        rendered = output.getvalue()
        self.assertEqual(exit_code, 5)
        self.assertNotIn("Traceback", rendered)

    def test_main_always_initializes_duck_state_without_relay_probe(self):
        module = self._load_module()
        output = io.StringIO()
        mark_calls = []
        fill_calls = []
        consume_calls = []

        def fake_mark_relay_exhausted(*, state_file):
            mark_calls.append(Path(state_file))
            return {}

        def fake_fill_pool_once(*, queue_file, max_pending, duck_use_list_file, producer_state_file, duck_pool_file):
            del max_pending
            fill_calls.append(
                {
                    "queue_file": Path(queue_file),
                    "duck_use_list_file": Path(duck_use_list_file),
                    "producer_state_file": Path(producer_state_file),
                    "duck_pool_file": Path(duck_pool_file),
                }
            )
            append_email("forced-duck@duck.com", queue_file=queue_file)
            return 1

        def fake_consume_next_email(*, queue_file, duck_use_list_file, stats):
            consume_calls.append(
                {
                    "queue_file": Path(queue_file),
                    "duck_use_list_file": Path(duck_use_list_file),
                }
            )
            stats.record_success()
            return True

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), \
                 mock.patch.object(module, "mark_relay_exhausted", side_effect=fake_mark_relay_exhausted), \
                 mock.patch.object(module.producer, "fill_pool_once", side_effect=fake_fill_pool_once), \
                 mock.patch.object(module, "consume_next_email", side_effect=fake_consume_next_email), \
                 redirect_stdout(output):
                exit_code = module.main()

        self.assertEqual(exit_code, 0)
        self.assertEqual(len(mark_calls), 1)
        self.assertEqual(len(fill_calls), 1)
        self.assertEqual(len(consume_calls), 1)
        self.assertEqual(fill_calls[0]["producer_state_file"], mark_calls[0])
        self.assertEqual(fill_calls[0]["duck_use_list_file"], consume_calls[0]["duck_use_list_file"])
        self.assertTrue(str(fill_calls[0]["duck_pool_file"]).endswith("duckaddress.txt"))


if __name__ == '__main__':
    unittest.main()
