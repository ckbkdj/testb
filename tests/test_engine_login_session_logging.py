import io
import os
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

from firetest.runtime.registration_engine import RegistrationEngine
from firetest.runtime.mailbox_services import MailboxSession


class EngineLoginSessionLoggingTests(unittest.TestCase):
    def test_registration_otp_resends_every_fifteen_seconds_until_code_arrives(self):
        fake_register_client = types.SimpleNamespace(tag='1')
        fake_mailbox = MailboxSession(
            email='resend15@anonaddy.me',
            password='',
            token='',
            provider='addymail',
        )
        fetch_timeouts: list[int] = []

        def fake_wait_for_verification_code(timeout, stage='register'):
            fetch_timeouts.append((timeout, stage))
            if len(fetch_timeouts) == 1:
                return None
            return '135790'

        fake_mailbox_service = types.SimpleNamespace(
            create_mailbox=lambda: fake_mailbox,
            wait_for_verification_code=fake_wait_for_verification_code,
        )

        class FakeRegistrar:
            send_otp_calls = 0

            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = types.SimpleNamespace(cookies={"login_session": "ready"})

            def step0_init_oauth_session(self, email):
                del email
                return True

            def step2_register_user(self, email, password):
                del email, password
                return True

            def step3_send_otp(self):
                type(self).send_otp_calls += 1
                return True

            def step4_validate_otp(self, otp_code):
                return otp_code == '135790'

            def step5_create_account(self, first_name, last_name, birthdate):
                del first_name, last_name, birthdate
                return True

        fake_sentinel = types.SimpleNamespace(
            get_all_sentinel_tokens=lambda **kwargs: {},
            set_browser_log_prefix=lambda prefix='': None,
        )

        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=None,
            output_file='registered_accounts.txt',
            mailbox_email='resend15@anonaddy.me',
            provider='addymail',
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = os.path.join(temp_dir, 'debug.log')
            output = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {'COMPACT_LOGS': '1', 'DEBUG_LOG_FILE': debug_file},
                clear=False,
            ), \
                 mock.patch('firetest.runtime.registration_engine.legacy.ChatGPTRegister', return_value=fake_register_client), \
                 mock.patch('firetest.runtime.registration_engine.build_mailbox_service', return_value=fake_mailbox_service), \
                 mock.patch.dict('sys.modules', {'firetest.browser.sentinel_browser': fake_sentinel}, clear=False), \
                 mock.patch('firetest.auth.protocol_keygen.ProtocolRegistrar', FakeRegistrar), \
                 mock.patch('firetest.auth.protocol_keygen.save_account', lambda *args, **kwargs: None), \
                 mock.patch('firetest.runtime.registration_engine.legacy._generate_password', return_value='Password123!'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_name', return_value='John Smith'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_birthdate', return_value='2000-01-01'), \
                 mock.patch('firetest.runtime.registration_engine.legacy.ENABLE_OAUTH', False), \
                 mock.patch('firetest.runtime.registration_engine.time.sleep', return_value=None), \
                 redirect_stdout(output):
                result = engine.run()
            debug_text = ""
            if os.path.exists(debug_file):
                with open(debug_file, encoding='utf-8') as handle:
                    debug_text = handle.read()

        rendered = output.getvalue()
        self.assertTrue(result.success)
        self.assertEqual(fetch_timeouts, [(15, 'register'), (15, 'register')])
        self.assertEqual(FakeRegistrar.send_otp_calls, 2)
        self.assertIn('[注册OTP] 15s 未到件，重发验证码', rendered + debug_text)

    def test_authorize_continue_failure_after_login_session_keeps_login_session_success_log(self):
        fake_register_client = types.SimpleNamespace(tag='1')
        fake_mailbox = MailboxSession(
            email='k5zyg1lc6@mozmail.com',
            password='',
            token='',
            provider='firefox_relay',
        )
        fake_mailbox_service = types.SimpleNamespace(
            create_mailbox=lambda: fake_mailbox,
            wait_for_verification_code=lambda timeout, stage='register': None,
        )

        class FakeRegistrar:
            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = types.SimpleNamespace(cookies={})

            def step0_init_oauth_session(self, email):
                del email
                self.session.cookies["login_session"] = "ready"
                print("  浏览器兜底: ✅ 已获取 login_session (cookies=24, final_url=https://auth.openai.com/create-account)")
                print("  ❌ 邮箱提交失败: HTTP 403")
                return False

        fake_sentinel = types.SimpleNamespace(
            get_all_sentinel_tokens=lambda **kwargs: {},
            set_browser_log_prefix=lambda prefix='': None,
        )

        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=None,
            output_file='registered_accounts.txt',
            mailbox_email='k5zyg1lc6@mozmail.com',
            provider='firefox_relay',
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = os.path.join(temp_dir, 'debug.log')
            output = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {'COMPACT_LOGS': '1', 'DEBUG_LOG_FILE': debug_file},
                clear=False,
            ), \
                 mock.patch('firetest.runtime.registration_engine.legacy.ChatGPTRegister', return_value=fake_register_client), \
                 mock.patch('firetest.runtime.registration_engine.build_mailbox_service', return_value=fake_mailbox_service), \
                 mock.patch.dict('sys.modules', {'firetest.browser.sentinel_browser': fake_sentinel}, clear=False), \
                 mock.patch('firetest.auth.protocol_keygen.ProtocolRegistrar', FakeRegistrar), \
                 mock.patch('firetest.auth.protocol_keygen.save_account', lambda *args, **kwargs: None), \
                 mock.patch('firetest.runtime.registration_engine.legacy._generate_password', return_value='Password123!'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_name', return_value='John Smith'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_birthdate', return_value='2000-01-01'), \
                 redirect_stdout(output):
                result = engine.run()

        rendered = output.getvalue()
        self.assertFalse(result.success)
        self.assertIn('[k5zyg1lc6]    ✅login_session 已获取', rendered)
        self.assertIn('[k5zyg1lc6]    ❌注册失败:邮箱提交失败: HTTP 403', rendered)
        self.assertIn('[k5zyg1lc6]    ❌Oauth token 获取失败:注册未成功', rendered)

    def test_authorize_continue_failure_prefers_final_http_403_over_prior_oauth2_noise(self):
        fake_register_client = types.SimpleNamespace(tag='1')
        fake_mailbox = MailboxSession(
            email='8dbrrexx2@mozmail.com',
            password='',
            token='',
            provider='firefox_relay',
        )
        fake_mailbox_service = types.SimpleNamespace(
            create_mailbox=lambda: fake_mailbox,
            wait_for_verification_code=lambda timeout, stage='register': None,
        )

        class FakeRegistrar:
            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = types.SimpleNamespace(cookies={})

            def step0_init_oauth_session(self, email):
                del email
                print("  步骤0a: 403")
                print("  login_session: ❌ 未获取")
                print("  ⚠️ 未获得 login_session cookie，尝试 /api/oauth/oauth2/auth ...")
                print("  oauth2/auth: 403")
                print("  oauth2/auth 后 login_session: ❌ 未获取")
                print("  ⚠️ HTTP 路径仍未获得 login_session，尝试浏览器兜底...")
                self.session.cookies["login_session"] = "ready"
                print("  浏览器兜底: ✅ 已获取 login_session (cookies=24, final_url=https://auth.openai.com/create-account)")
                print("  ❌ 邮箱提交失败: HTTP 403")
                return False

        fake_sentinel = types.SimpleNamespace(
            get_all_sentinel_tokens=lambda **kwargs: {},
            set_browser_log_prefix=lambda prefix='': None,
        )

        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=None,
            output_file='registered_accounts.txt',
            mailbox_email='8dbrrexx2@mozmail.com',
            provider='firefox_relay',
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = os.path.join(temp_dir, 'debug.log')
            output = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {'COMPACT_LOGS': '1', 'DEBUG_LOG_FILE': debug_file},
                clear=False,
            ), \
                 mock.patch('firetest.runtime.registration_engine.legacy.ChatGPTRegister', return_value=fake_register_client), \
                 mock.patch('firetest.runtime.registration_engine.build_mailbox_service', return_value=fake_mailbox_service), \
                 mock.patch.dict('sys.modules', {'firetest.browser.sentinel_browser': fake_sentinel}, clear=False), \
                 mock.patch('firetest.auth.protocol_keygen.ProtocolRegistrar', FakeRegistrar), \
                 mock.patch('firetest.auth.protocol_keygen.save_account', lambda *args, **kwargs: None), \
                 mock.patch('firetest.runtime.registration_engine.legacy._generate_password', return_value='Password123!'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_name', return_value='John Smith'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_birthdate', return_value='2000-01-01'), \
                 redirect_stdout(output):
                result = engine.run()

        rendered = output.getvalue()
        self.assertFalse(result.success)
        self.assertIn('[8dbrrexx2]    ✅login_session 已获取', rendered)
        self.assertIn('[8dbrrexx2]    ❌注册失败:邮箱提交失败: HTTP 403', rendered)
        self.assertNotIn('[8dbrrexx2]    ❌注册失败:oauth2/auth 后 login_session: ❌ 未获取', rendered)
        self.assertIn('[8dbrrexx2]    ❌Oauth token 获取失败:注册未成功', rendered)

    def test_login_session_bootstrap_phase_is_serialized_across_concurrent_engines(self):
        fake_mailbox_service = types.SimpleNamespace(
            wait_for_verification_code=lambda timeout, stage='register': None,
        )

        def fake_create_mailbox(self, register_client, provider):
            del register_client, provider
            return fake_mailbox_service, MailboxSession(
                email=self.mailbox_email,
                password='',
                token='',
                provider='duckmail',
            ), 'duckmail'

        phase_state = {
            'current': 0,
            'max': 0,
        }
        phase_lock = threading.Lock()

        class _PhaseTracker:
            def __enter__(self):
                with phase_lock:
                    phase_state['current'] += 1
                    phase_state['max'] = max(phase_state['max'], phase_state['current'])
                return self

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                with phase_lock:
                    phase_state['current'] -= 1
                return False

        def fake_get_all_sentinel_tokens(**kwargs):
            del kwargs
            with _PhaseTracker():
                time.sleep(0.05)
            return {'authorize_continue': '{"token":"ok"}'}

        class FakeRegistrar:
            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = types.SimpleNamespace(cookies={})

            def step0_init_oauth_session(self, email):
                del email
                with _PhaseTracker():
                    self.session.cookies['login_session'] = 'ready'
                    time.sleep(0.05)
                return False

        fake_sentinel = types.SimpleNamespace(
            get_all_sentinel_tokens=fake_get_all_sentinel_tokens,
            set_browser_log_prefix=lambda prefix='': None,
        )

        start_event = threading.Event()
        results = []
        errors = []

        def run_engine(email):
            try:
                engine = RegistrationEngine(
                    idx=1,
                    total=1,
                    proxy=None,
                    output_file='registered_accounts.txt',
                    mailbox_email=email,
                    provider='duckmail',
                )
                start_event.wait(timeout=2)
                results.append(engine.run())
            except Exception as exc:  # pragma: no cover - test should not hit this path
                errors.append(exc)

        threads = [
            threading.Thread(target=run_engine, args=('first@duck.com',)),
            threading.Thread(target=run_engine, args=('second@duck.com',)),
        ]

        output = io.StringIO()
        with mock.patch('firetest.runtime.registration_engine.legacy.ChatGPTRegister', side_effect=lambda *args, **kwargs: types.SimpleNamespace(tag='1')), \
             mock.patch.object(RegistrationEngine, '_create_mailbox_with_fallback', fake_create_mailbox), \
             mock.patch.dict('sys.modules', {'firetest.browser.sentinel_browser': fake_sentinel}, clear=False), \
             mock.patch('firetest.auth.protocol_keygen.ProtocolRegistrar', FakeRegistrar), \
             redirect_stdout(output):
            for thread in threads:
                thread.start()
            start_event.set()
            for thread in threads:
                thread.join(timeout=5)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not result.success for result in results))
        self.assertEqual(
            phase_state['max'],
            1,
            'step0 敏感阶段必须串行，避免 batch 中多个独立消费者同时打 auth.openai.com 导致 403',
        )

    def test_login_session_success_is_printed_in_compact_mode_before_registration_failure(self):
        fake_register_client = types.SimpleNamespace(tag='1')
        fake_mailbox = MailboxSession(
            email='quietrelay@mozmail.com',
            password='',
            token='',
            provider='firefox_relay',
        )
        fake_mailbox_service = types.SimpleNamespace(
            create_mailbox=lambda: fake_mailbox,
            wait_for_verification_code=lambda timeout, stage='register': None,
        )

        class FakeRegistrar:
            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = object()

            def step0_init_oauth_session(self, email):
                del email
                return True

            def step2_register_user(self, email, password):
                del email, password
                return False

        fake_sentinel = types.SimpleNamespace(
            get_all_sentinel_tokens=lambda **kwargs: {},
            set_browser_log_prefix=lambda prefix='': None,
        )

        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=None,
            output_file='registered_accounts.txt',
            mailbox_email='quietrelay@mozmail.com',
            provider='firefox_relay',
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = os.path.join(temp_dir, 'debug.log')
            output = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {'COMPACT_LOGS': '1', 'DEBUG_LOG_FILE': debug_file},
                clear=False,
            ), \
                 mock.patch('firetest.runtime.registration_engine.legacy.ChatGPTRegister', return_value=fake_register_client), \
                 mock.patch('firetest.runtime.registration_engine.build_mailbox_service', return_value=fake_mailbox_service), \
                 mock.patch.dict('sys.modules', {'firetest.browser.sentinel_browser': fake_sentinel}, clear=False), \
                 mock.patch('firetest.auth.protocol_keygen.ProtocolRegistrar', FakeRegistrar), \
                 mock.patch('firetest.auth.protocol_keygen.save_account', lambda *args, **kwargs: None), \
                 mock.patch('firetest.runtime.registration_engine.legacy._generate_password', return_value='Password123!'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_name', return_value='John Smith'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_birthdate', return_value='2000-01-01'), \
                 redirect_stdout(output):
                result = engine.run()

        rendered = output.getvalue()
        self.assertFalse(result.success)
        self.assertIn('[quietrelay]    ✅login_session 已获取', rendered)
        self.assertIn('[quietrelay]    ❌注册失败:步骤2 注册用户失败', rendered)
        self.assertIn('[quietrelay]    ❌Oauth token 获取失败:注册未成功', rendered)

    def test_registration_debug_log_contains_step_level_markers_after_step0(self):
        fake_register_client = types.SimpleNamespace(tag='1')
        fake_mailbox = MailboxSession(
            email='regtrace01@duck.com',
            password='',
            token='',
            provider='duckmail',
        )
        fake_mailbox_service = types.SimpleNamespace(
            create_mailbox=lambda: fake_mailbox,
            wait_for_verification_code=lambda timeout, stage='register': '246810',
        )

        class FakeRegistrar:
            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = types.SimpleNamespace(cookies={"login_session": "ready"})

            def step0_init_oauth_session(self, email):
                del email
                return True

            def step2_register_user(self, email, password):
                del email, password
                return True

            def step3_send_otp(self):
                return True

            def step4_validate_otp(self, otp_code):
                del otp_code
                return False

        fake_sentinel = types.SimpleNamespace(
            get_all_sentinel_tokens=lambda **kwargs: {},
            set_browser_log_prefix=lambda prefix='': None,
        )

        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=None,
            output_file='registered_accounts.txt',
            mailbox_email='regtrace01@duck.com',
            provider='duckmail',
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            debug_file = os.path.join(temp_dir, 'debug.log')
            output = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {'COMPACT_LOGS': '1', 'DEBUG_LOG_FILE': debug_file},
                clear=False,
            ), \
                 mock.patch('firetest.runtime.registration_engine.legacy.ChatGPTRegister', return_value=fake_register_client), \
                 mock.patch('firetest.runtime.registration_engine.build_mailbox_service', return_value=fake_mailbox_service), \
                 mock.patch.dict('sys.modules', {'firetest.browser.sentinel_browser': fake_sentinel}, clear=False), \
                 mock.patch('firetest.auth.protocol_keygen.ProtocolRegistrar', FakeRegistrar), \
                 mock.patch('firetest.auth.protocol_keygen.save_account', lambda *args, **kwargs: None), \
                 mock.patch('firetest.runtime.registration_engine.legacy._generate_password', return_value='Password123!'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_name', return_value='John Smith'), \
                 mock.patch('firetest.runtime.registration_engine.legacy._random_birthdate', return_value='2000-01-01'), \
                 mock.patch('firetest.runtime.registration_engine.legacy.ENABLE_OAUTH', False), \
                 mock.patch('firetest.runtime.registration_engine.time.sleep', return_value=None), \
                 redirect_stdout(output):
                result = engine.run()

            with open(debug_file, encoding='utf-8') as handle:
                debug_text = handle.read()

        rendered = output.getvalue()
        self.assertFalse(result.success)
        self.assertIn('[regtrace01]    ❌注册失败:步骤4 验证邮箱 OTP 失败', rendered)
        self.assertIn('[regtrace01] [注册调试] 开始步骤2: 提交注册用户名密码', debug_text)
        self.assertIn('[regtrace01] [注册调试] 步骤2完成: step2_register_user -> True', debug_text)
        self.assertIn('[regtrace01] [注册调试] 开始步骤3: 发送注册验证码', debug_text)
        self.assertIn('[regtrace01] [注册调试] 步骤3完成: 已触发验证码发送，开始等待注册验证码邮件', debug_text)
        self.assertIn('[regtrace01] [注册调试] 开始步骤4: 校验注册验证码', debug_text)
        self.assertIn('[regtrace01] [注册调试] 步骤4结果: step4_validate_otp -> False', debug_text)

    def test_login_session_failure_logs_browser_mode_message_not_fallback(self):
        fake_register_client = types.SimpleNamespace(tag='1')
        fake_mailbox = MailboxSession(
            email='agmm242ju@mozmail.com',
            password='',
            token='',
            provider='firefox_relay',
        )
        fake_mailbox_service = types.SimpleNamespace(
            create_mailbox=lambda: fake_mailbox,
            wait_for_verification_code=lambda timeout, stage='register': None,
        )

        class FakeRegistrar:
            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = object()

            def step0_init_oauth_session(self, email):
                del email
                raise Exception('浏览器获取 login_session 失败: browser bootstrap session not ready for signup (cookies=24, final_url=https://auth.openai.com/create-account)')

        fake_sentinel = types.SimpleNamespace(
            get_all_sentinel_tokens=lambda **kwargs: {},
            set_browser_log_prefix=lambda prefix='': None,
        )

        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=None,
            output_file='registered_accounts.txt',
            mailbox_email='agmm242ju@mozmail.com',
            provider='firefox_relay',
        )

        output = io.StringIO()
        with mock.patch('firetest.runtime.registration_engine.legacy.ChatGPTRegister', return_value=fake_register_client), \
             mock.patch('firetest.runtime.registration_engine.build_mailbox_service', return_value=fake_mailbox_service), \
             mock.patch.dict('sys.modules', {'firetest.browser.sentinel_browser': fake_sentinel}, clear=False), \
             mock.patch('firetest.auth.protocol_keygen.ProtocolRegistrar', FakeRegistrar), \
             mock.patch('firetest.auth.protocol_keygen.save_account', lambda *args, **kwargs: None), \
             mock.patch('firetest.runtime.registration_engine.legacy._generate_password', return_value='Password123!'), \
             mock.patch('firetest.runtime.registration_engine.legacy._random_name', return_value='John Smith'), \
             mock.patch('firetest.runtime.registration_engine.legacy._random_birthdate', return_value='2000-01-01'), \
             redirect_stdout(output):
            result = engine.run()

        rendered = output.getvalue()
        self.assertFalse(result.success)
        self.assertIn('[agmm242ju]    ❌login_session 未获取:浏览器获取 login_session 失败', rendered)
        self.assertNotIn('浏览器兜底失败', rendered)
        self.assertNotIn('[agmm242ju]    ❌注册失败:浏览器兜底失败', rendered)


if __name__ == '__main__':
    unittest.main()
