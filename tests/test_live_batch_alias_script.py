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


class RunLiveBatchAliasScriptTests(unittest.TestCase):
    def _load_module(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / "scripts" / "run_live_batch_alias.py"
        spec = importlib.util.spec_from_file_location("run_live_batch_alias_test", script_path)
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
runpy.run_path(str(scripts_dir / 'run_live_batch_alias.py'), run_name='live_batch_alias_import_test')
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

    def test_main_requires_tag_email_list_secret(self):
        module = self._load_module()
        output = io.StringIO()

        with mock.patch.dict(
            os.environ,
            {
                "ZOHO_EMAIL": "lokiwang@zohomail.com",
                "ZOHO_AUTH_CODE": "secret",
            },
            clear=True,
        ), redirect_stdout(output):
            exit_code = module.main()

        self.assertEqual(exit_code, 10)
        self.assertIn("TAG_EMAIL_LIST", output.getvalue())

    def test_main_rotates_base_emails_from_tag_email_list(self):
        module = self._load_module()
        output = io.StringIO()
        results = [
            SimpleNamespace(success=False, email="lokiwang+a1@zohomail.com", error_message="邮箱提交失败: HTTP 403", token_json_path=""),
            SimpleNamespace(success=True, email="lokiwang.test+b2@gmail.com", error_message="", token_json_path="/tmp/b2.json"),
            SimpleNamespace(success=True, email="lokiwang+c3@zohomail.com", error_message="", token_json_path="/tmp/c3.json"),
        ]
        engine_instances = []
        build_alias_inputs = []
        built_aliases = [
            "lokiwang+probe@zohomail.com",
            "lokiwang+a1@zohomail.com",
            "lokiwang.test+b2@gmail.com",
            "lokiwang+c3@zohomail.com",
        ]

        def fake_engine_factory(**kwargs):
            engine = mock.Mock()
            engine.run.return_value = results[len(engine_instances)]
            engine_instances.append((kwargs, engine))
            return engine

        def fake_build_tag_alias(base_email):
            build_alias_inputs.append(base_email)
            return built_aliases[len(build_alias_inputs) - 1]

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "ZOHO_EMAIL": "lokiwang@zohomail.com",
                    "ZOHO_AUTH_CODE": "secret",
                    "TAG_EMAIL_LIST": '["lokiwang@zohomail.com","lokiwang.test@gmail.com"]',
                    "TARGET_SUCCESS_COUNT": "2",
                    "MAX_TOTAL_ATTEMPTS": "3",
                    "MAX_BATCH_WORKERS": "1",
                    "COMPACT_LOGS": "0",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), mock.patch.object(
                module,
                "build_tag_alias",
                side_effect=fake_build_tag_alias,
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
        preflight_mock.assert_called_once_with("lokiwang+probe@zohomail.com")
        self.assertEqual(build_alias_inputs, [
            "lokiwang@zohomail.com",
            "lokiwang@zohomail.com",
            "lokiwang.test@gmail.com",
            "lokiwang@zohomail.com",
        ])
        self.assertEqual(
            [item[0]["mailbox_email"] for item in engine_instances],
            built_aliases[1:],
        )
        self.assertTrue(all(item[0]["provider"] == "zoho_alias" for item in engine_instances))
        self.assertIn("开始执行 Alias direct batch", rendered)
        self.assertIn("[轮询策略] [strict-round-robin]", rendered)
        self.assertIn("[轮询槽位] [1/2] [基邮箱] lokiwang@zohomail.com", rendered)
        self.assertIn("[轮询槽位] [2/2] [基邮箱] lokiwang.test@gmail.com", rendered)
        self.assertIn("[注册地址] [2/3] lokiwang.test+b2@gmail.com", rendered)
        self.assertIn("[收件后端] [1/3] [provider=zoho_alias] [reader=zoho]", rendered)
        self.assertIn("已成功：2", rendered)

    def test_main_emits_realtime_progress_heartbeat_while_waiting_for_workers(self):
        module = self._load_module()
        output = io.StringIO()
        fake_future = mock.Mock()
        fake_future.result.return_value = SimpleNamespace(
            idx=1,
            email="lokiwang.test3+abc123x@gmail.com",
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
                    "TAG_EMAIL_LIST": '["lokiwang.test3@gmail.com"]',
                    "TARGET_SUCCESS_COUNT": "1",
                    "MAX_TOTAL_ATTEMPTS": "1",
                    "MAX_BATCH_WORKERS": "1",
                    "BATCH_PROGRESS_HEARTBEAT_SECONDS": "30",
                    "COMPACT_LOGS": "0",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), mock.patch.object(
                module,
                "build_tag_alias",
                side_effect=["lokiwang.test3+probe@gmail.com", "lokiwang.test3+abc123x@gmail.com"],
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
        self.assertIn("Alias direct batch 已完成", rendered)


if __name__ == "__main__":
    unittest.main()
