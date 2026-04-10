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


class RunLiveSmokeZohoAliasScriptTests(unittest.TestCase):
    def _load_module(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / "scripts" / "run_live_smoke_zoho_alias.py"
        spec = importlib.util.spec_from_file_location("run_live_smoke_zoho_alias_test", script_path)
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
runpy.run_path(str(scripts_dir / 'run_live_smoke_zoho_alias.py'), run_name='live_smoke_zoho_alias_import_test')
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

    def test_build_zoho_alias_strips_existing_plus_suffix_and_uses_random_tail(self):
        module = self._load_module()

        with mock.patch.object(module.secrets, "choice", side_effect=list("abc123x")):
            alias = module._build_zoho_alias("lokiwang+old@zohomail.com")

        self.assertEqual(alias, "lokiwang+abc123x@zohomail.com")

    def test_main_runs_engine_directly_without_producer_or_consumer(self):
        module = self._load_module()
        output = io.StringIO()
        alias = "lokiwang+abc123x@zohomail.com"
        fake_result = SimpleNamespace(
            success=True,
            email=alias,
            oauth_ok=True,
            error_message="",
            token_json_path="/tmp/fake-token.json",
        )
        fake_engine = mock.Mock()
        fake_engine.run.return_value = fake_result

        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.dict(
                os.environ,
                {
                    "ZOHO_EMAIL": "lokiwang@zohomail.com",
                    "ZOHO_AUTH_CODE": "secret",
                    "COMPACT_LOGS": "0",
                    "DEBUG_LOG_FILE": str(Path(temp_dir) / "debug.log"),
                },
                clear=False,
            ), mock.patch.object(
                module,
                "_build_zoho_alias",
                return_value=alias,
            ), mock.patch.object(
                module,
                "_preflight_zoho_imap",
                return_value=None,
            ) as preflight_mock, mock.patch.object(
                module,
                "RegistrationEngine",
                return_value=fake_engine,
            ) as engine_cls, redirect_stdout(output):
                exit_code = module.main()

        rendered = output.getvalue()
        self.assertEqual(exit_code, 0)
        preflight_mock.assert_called_once_with(alias)
        engine_cls.assert_called_once()
        engine_kwargs = engine_cls.call_args.kwargs
        self.assertEqual(engine_kwargs["mailbox_email"], alias)
        self.assertEqual(engine_kwargs["provider"], "zoho_alias")
        self.assertIn("别名邮箱生成成功", rendered)
        self.assertIn(alias, rendered)
        self.assertIn("Zoho IMAP 预检成功", rendered)
        self.assertIn("Zoho Alias smoke 成功", rendered)

    def test_main_returns_preflight_failure_when_zoho_connection_fails(self):
        module = self._load_module()
        output = io.StringIO()
        alias = "lokiwang+abc123x@zohomail.com"

        with mock.patch.dict(
            os.environ,
            {
                "ZOHO_EMAIL": "lokiwang@zohomail.com",
                "ZOHO_AUTH_CODE": "secret",
                "COMPACT_LOGS": "0",
            },
            clear=False,
        ), mock.patch.object(
            module,
            "_build_zoho_alias",
            return_value=alias,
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


if __name__ == "__main__":
    unittest.main()
