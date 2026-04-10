import io
import os
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

from firetest.runtime.registration_engine import RegistrationEngine
from firetest.runtime.mailbox_services import MailboxSession


class EngineMailboxLoggingTests(unittest.TestCase):
    def test_compact_mode_suppresses_provider_queue_log_from_console(self):
        fake_register_client = types.SimpleNamespace(tag='1')
        fake_mailbox = MailboxSession(
            email='quietrelay@mozmail.com',
            password='',
            token='',
            provider='firefox_relay',
        )

        def fake_create_mailbox():
            print('[1] [firefox_relay] 使用队列地址: quietrelay@mozmail.com')
            return fake_mailbox

        fake_mailbox_service = types.SimpleNamespace(
            create_mailbox=fake_create_mailbox,
            wait_for_verification_code=lambda timeout, stage='register': None,
        )

        class FakeRegistrar:
            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.session = object()

            def step0_init_oauth_session(self, email):
                del email
                raise Exception('浏览器获取 login_session 失败: browser bootstrap session not ready for signup')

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
            self.assertNotIn('[1] [firefox_relay] 使用队列地址:', rendered)
            with open(debug_file, 'r', encoding='utf-8') as handle:
                debug_text = handle.read()
            self.assertIn('[1] [firefox_relay] 使用队列地址: quietrelay@mozmail.com', debug_text)


if __name__ == '__main__':
    unittest.main()
