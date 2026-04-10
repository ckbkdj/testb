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
from types import SimpleNamespace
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


class RunLiveBatchZohoAliasScriptTests(unittest.TestCase):
    def _load_module(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / "scripts" / "run_live_batch_zoho_alias.py"
        spec = importlib.util.spec_from_file_location("run_live_batch_zoho_alias_test", script_path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    def test_script_can_import_repo_modules_when_loaded_from_scripts_dir(self):
        repo_root = Path(__file__).resolve().parent.parent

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
runpy.run_path(str(scripts_dir / 'run_live_batch_zoho_alias.py'), run_name='live_batch_zoho_alias_import_test')
print('IMPORT_OK')
'''
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )

        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout:\n{result.stdout}\n\nstderr:\n{result.stderr}",
        )
        self.assertIn("IMPORT_OK", result.stdout)

    def test_default_max_total_attempts_adds_thirty_percent_padding(self):
        module = self._load_module()

        self.assertEqual(module._default_max_total_attempts(200), 260)
        self.assertEqual(module._default_max_total_attempts(1), 2)

    def test_main_runs_direct_alias_batch_until_target_success_count_is_met(self):
        module = self._load_module()
        output = io.StringIO()
        aliases = [
            "lokiwang+probe@zohomail.com",
            "lokiwang+a1@zohomail.com",
            "lokiwang+a2@zohomail.com",
            "lokiwang+a3@zohomail.com",
        ]
        results = [
            SimpleNamespace(success=False, email=aliases[1], error_message="邮箱提交失败: HTTP 403", token_json_path=""),
            SimpleNamespace(success=True, email=aliases[2], error_message="", token_json_path="/tmp/a2.json"),
            SimpleNamespace(success=True, email=aliases[3], error_message="", token_json_path="/tmp/a3.json"),
        ]
        engine_instances = []

        def fake_engine_factory(**kwargs):
            engine = mock.Mock()
            engine.run.return_value = results[len(engine_instances)]
            engine_instances.append((kwargs, engine))
            return engine

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "ZOHO_EMAIL": "lokiwang@zohomail.com",
                    "ZOHO_AUTH_CODE": "secret",
                    "TARGET_SUCCESS_COUNT": "2",
                    "MAX_TOTAL_ATTEMPTS": "3",
                    "MAX_BATCH_WORKERS": "1",
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), mock.patch.object(
                module,
                "_build_zoho_alias",
                side_effect=aliases,
            ), mock.patch.object(
                module,
                "_preflight_zoho_imap",
                return_value=None,
            ) as preflight_mock, mock.patch.object(
                module,
                "RegistrationEngine",
                side_effect=fake_engine_factory,
            ), mock.patch.object(
                module,
                "_upload_token_json_with_retry",
                return_value=(True, ""),
            ), redirect_stdout(output):
                exit_code = module.main()

        rendered = output.getvalue()
        self.assertEqual(exit_code, 0)
        preflight_mock.assert_called_once()
        self.assertEqual(len(engine_instances), 3)
        self.assertEqual([item[0]["mailbox_email"] for item in engine_instances], aliases[1:])
        self.assertTrue(all(item[0]["provider"] == "zoho_alias" for item in engine_instances))
        self.assertIn("开始执行 Zoho Alias direct batch", rendered)
        self.assertIn("目标成功数: 2", rendered)
        self.assertIn("已成功：2", rendered)

    def test_main_returns_preflight_failure_when_zoho_connection_fails(self):
        module = self._load_module()
        output = io.StringIO()

        with mock.patch.dict(
            os.environ,
            {
                "ZOHO_EMAIL": "lokiwang@zohomail.com",
                "ZOHO_AUTH_CODE": "secret",
                "TARGET_SUCCESS_COUNT": "2",
            },
            clear=False,
        ), mock.patch.object(
            module,
            "_build_zoho_alias",
            return_value="lokiwang+abc123x@zohomail.com",
        ), mock.patch.object(
            module,
            "_preflight_zoho_imap",
            side_effect=RuntimeError("imap login failed"),
        ), redirect_stdout(output):
            exit_code = module.main()

        rendered = output.getvalue()
        self.assertEqual(exit_code, 11)
        self.assertIn("Zoho IMAP 预检失败", rendered)
        self.assertNotIn("Traceback", rendered)

    def test_main_emits_realtime_progress_heartbeat_while_waiting_for_workers(self):
        module = self._load_module()
        output = io.StringIO()
        fake_future = mock.Mock()
        fake_future.result.return_value = SimpleNamespace(
            idx=1,
            email="lokiwang+abc123x@zohomail.com",
            success=True,
            reason="",
        )

        class _FakeExecutor:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def submit(self, fn, **kwargs):
                return fake_future

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "ZOHO_EMAIL": "lokiwang@zohomail.com",
                    "ZOHO_AUTH_CODE": "secret",
                    "TARGET_SUCCESS_COUNT": "1",
                    "MAX_TOTAL_ATTEMPTS": "1",
                    "MAX_BATCH_WORKERS": "1",
                    "BATCH_PROGRESS_HEARTBEAT_SECONDS": "30",
                    "COMPACT_LOGS": "1",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), mock.patch.object(
                module,
                "_build_zoho_alias",
                side_effect=["lokiwang+probe@zohomail.com", "lokiwang+abc123x@zohomail.com"],
            ), mock.patch.object(
                module,
                "_preflight_zoho_imap",
                return_value=None,
            ), mock.patch.object(
                module,
                "ThreadPoolExecutor",
                _FakeExecutor,
            ), mock.patch.object(
                module,
                "wait",
                side_effect=[
                    (set(), {fake_future}),
                    ({fake_future}, set()),
                ],
            ), redirect_stdout(output):
                exit_code = module.main()

        rendered = output.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("[实时进度] 已成功：0  已失败：0  已启动：1/1  进行中：1", rendered)
        self.assertIn("Zoho Alias direct batch 已完成", rendered)


if __name__ == "__main__":
    unittest.main()
