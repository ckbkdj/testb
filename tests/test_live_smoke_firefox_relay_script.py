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


class RunLiveSmokeFirefoxRelayScriptTests(unittest.TestCase):
    def _load_module(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / "scripts" / "run_live_smoke_firefox_relay.py"
        spec = importlib.util.spec_from_file_location("run_live_smoke_firefox_relay_test", script_path)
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
runpy.run_path(str(scripts_dir / 'run_live_smoke_firefox_relay.py'), run_name='live_smoke_firefox_relay_import_test')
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

    def test_main_runs_firefox_relay_smoke_and_deletes_address(self):
        module = self._load_module()
        output = io.StringIO()

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "ZOHO_EMAIL": "lokiwang@zohomail.com",
                    "ZOHO_AUTH_CODE": "secret",
                    "FIREFOX_RELAY_WARMUP_SECONDS": "45",
                    "COMPACT_LOGS": "0",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), mock.patch.object(
                module.firefox_relay,
                "reload_accounts_from_env",
                return_value=[],
            ), mock.patch.object(
                module.firefox_relay,
                "ensure_config",
                return_value=None,
            ), mock.patch.object(
                module.firefox_relay,
                "create_address",
                return_value="gap-regulate-haunt@mozmail.com",
            ), mock.patch.object(
                module,
                "_preflight_zoho_imap",
                return_value=None,
            ), mock.patch.object(
                module,
                "RegistrationEngine",
            ) as engine_cls, mock.patch.object(
                module,
                "_upload_token_json_with_retry",
                return_value=(True, ""),
            ), mock.patch.object(
                module.time,
                "sleep",
            ) as sleep_mock, mock.patch.object(
                module.firefox_relay,
                "delete_address",
                return_value=True,
            ) as delete_mock, redirect_stdout(output):
                engine_cls.return_value.run.return_value = SimpleNamespace(
                    success=True,
                    email="gap-regulate-haunt@mozmail.com",
                    oauth_ok=True,
                    error_message="",
                    token_json_path="/tmp/relay.json",
                )
                exit_code = module.main()

        rendered = output.getvalue()
        self.assertEqual(exit_code, 0)
        engine_kwargs = engine_cls.call_args.kwargs
        self.assertEqual(engine_kwargs["provider"], "firefox_relay")
        self.assertEqual(engine_kwargs["mailbox_email"], "gap-regulate-haunt@mozmail.com")
        sleep_mock.assert_called_once_with(45.0)
        delete_mock.assert_called_once_with("gap-regulate-haunt@mozmail.com")
        self.assertIn("Firefox Relay 地址创建成功", rendered)
        self.assertIn("✅CPA 上传成功", rendered)

    def test_main_returns_error_when_relay_config_missing(self):
        module = self._load_module()
        output = io.StringIO()

        with mock.patch.dict(
            os.environ,
            {
                "ZOHO_EMAIL": "lokiwang@zohomail.com",
                "ZOHO_AUTH_CODE": "secret",
            },
            clear=False,
        ), mock.patch.object(
            module.firefox_relay,
            "reload_accounts_from_env",
            return_value=[],
        ), mock.patch.object(
            module.firefox_relay,
            "ensure_config",
            side_effect=RuntimeError("relay token missing"),
        ), redirect_stdout(output):
            exit_code = module.main()

        self.assertEqual(exit_code, 13)
        self.assertIn("Firefox Relay 配置无效", output.getvalue())


if __name__ == "__main__":
    unittest.main()
