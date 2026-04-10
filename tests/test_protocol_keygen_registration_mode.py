import unittest
from unittest import mock

import firetest.auth.protocol_keygen as protocol_keygen


class ProtocolRegistrarRegistrationModeTests(unittest.TestCase):
    def test_step2_register_user_uses_fresh_http_sentinel_even_when_browser_token_exists(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain='', path='/'):
                del domain, path
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.post_calls = []

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                return FakeResponse(200, url=url, text='{"page":{"type":"email_otp"}}')

        fake_session = FakeSession()
        fake_session.cookies.set('login_session', 'login-cookie', domain='auth.openai.com')
        fake_session.cookies.set('oai-did', 'did-123', domain='auth.openai.com')

        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(
                browser_tokens={'username_password_create': '{"token":"browser-reg"}'},
                session_init_mode='browser',
            )

        registrar.device_id = 'did-123'

        with mock.patch(
            'firetest.auth.protocol_keygen.build_sentinel_token',
            return_value='{"token":"fresh-reg"}',
        ) as build_sentinel_mock:
            ok = registrar.step2_register_user('user@example.com', 'pass-123')

        self.assertTrue(ok)
        self.assertEqual(len(fake_session.post_calls), 1)
        self.assertEqual(
            fake_session.post_calls[0][1]['headers']['openai-sentinel-token'],
            '{"token":"fresh-reg"}',
        )
        build_sentinel_mock.assert_called_once()

    def test_step2_register_user_returns_false_on_failed_to_create_account_without_browser_fallback(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain='', path='/'):
                del domain, path
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.post_calls = []

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                return FakeResponse(
                    403,
                    url=url,
                    text='<!DOCTYPE html><html><head><title>Just a moment...</title></head></html>',
                )

        fake_session = FakeSession()
        fake_session.cookies.set('login_session', 'login-cookie', domain='auth.openai.com')
        fake_session.cookies.set('oai-did', 'did-123', domain='auth.openai.com')

        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(
                browser_tokens={},
                session_init_mode='browser',
            )

        registrar.device_id = 'did-123'

        with mock.patch(
            'firetest.auth.protocol_keygen.build_sentinel_token',
            return_value='{"token":"fresh-reg-cloudflare"}',
        ) as build_sentinel_mock, mock.patch(
            'firetest.auth.protocol_keygen._submit_user_register_via_browser',
            side_effect=AssertionError('browser register fallback should not run'),
            create=True,
        ):
            ok = registrar.step2_register_user('user@example.com', 'pass-123')

        self.assertFalse(ok)
        self.assertEqual(len(fake_session.post_calls), 1)
        self.assertEqual(
            fake_session.post_calls[0][1]['headers']['openai-sentinel-token'],
            '{"token":"fresh-reg-cloudflare"}',
        )
        build_sentinel_mock.assert_called_once()

    def test_registration_step0_still_prefers_http_bootstrap_in_browser_mode(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain=''):
                del domain
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.get_calls = []
                self.post_calls = []

            def get(self, url, **kwargs):
                self.get_calls.append((url, kwargs))
                if url.startswith('https://auth.openai.com/oauth/authorize'):
                    self.cookies['login_session'] = 'http-cookie'
                    return FakeResponse(200, url='https://auth.openai.com/create-account', text='<html></html>')
                raise AssertionError(f'unexpected GET: {url}')

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                return FakeResponse(200, url=url, json_data={'page': {'type': 'create_account_password'}})

        fake_session = FakeSession()
        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(
                browser_tokens={'authorize_continue': '{"token":"browser-ok"}'},
                session_init_mode='browser',
            )
        registrar.device_id = 'did-123'

        with mock.patch('firetest.auth.protocol_keygen.generate_pkce', return_value=('verifier-123', 'challenge-123')):
            with mock.patch('firetest.auth.protocol_keygen.secrets.token_urlsafe', return_value='state-123'):
                with mock.patch(
                    'firetest.auth.protocol_keygen._bootstrap_login_session_via_browser',
                    side_effect=AssertionError('browser bootstrap should not run when HTTP already has login_session'),
                ):
                    ok = registrar.step0_init_oauth_session('user@example.com')

        self.assertTrue(ok)
        self.assertEqual(len(fake_session.get_calls), 1)
        self.assertEqual(len(fake_session.post_calls), 1)
        post_url, post_kwargs = fake_session.post_calls[0]
        self.assertEqual(post_url, 'https://auth.openai.com/api/accounts/authorize/continue')
        self.assertEqual(post_kwargs['headers']['openai-sentinel-token'], '{"token":"browser-ok"}')

    def test_registration_step0_retries_oauth2_auth_before_browser_bootstrap(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain=''):
                del domain
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.get_calls = []
                self.post_calls = []

            def get(self, url, **kwargs):
                self.get_calls.append((url, kwargs))
                if url.startswith('https://auth.openai.com/oauth/authorize'):
                    return FakeResponse(403, url='https://auth.openai.com/api/oauth/oauth2/auth', text='<!DOCTYPE html>blocked')
                if url == 'https://auth.openai.com/api/oauth/oauth2/auth':
                    self.cookies['login_session'] = 'oauth2-cookie'
                    return FakeResponse(200, url='https://auth.openai.com/log-in', text='<html></html>')
                raise AssertionError(f'unexpected GET: {url}')

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                return FakeResponse(200, url=url, json_data={'page': {'type': 'password'}})

        fake_session = FakeSession()
        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(
                browser_tokens={'authorize_continue': '{"token":"browser-ok"}'},
                session_init_mode='browser',
            )

        with mock.patch('firetest.auth.protocol_keygen.generate_pkce', return_value=('verifier-123', 'challenge-123')):
            with mock.patch('firetest.auth.protocol_keygen.secrets.token_urlsafe', return_value='state-123'):
                with mock.patch(
                    'firetest.auth.protocol_keygen._bootstrap_login_session_via_browser',
                    side_effect=AssertionError('browser bootstrap should not run after oauth2/auth success'),
                ):
                    ok = registrar.step0_init_oauth_session('user@example.com')

        self.assertTrue(ok)
        self.assertEqual(fake_session.get_calls[1][0], 'https://auth.openai.com/api/oauth/oauth2/auth')
        self.assertEqual(len(fake_session.post_calls), 1)

    def test_registration_step0_reuses_browser_authorize_continue_token_when_http_bootstrap_blocked(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain=''):
                del domain
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.get_calls = []
                self.post_calls = []

            def get(self, url, **kwargs):
                self.get_calls.append((url, kwargs))
                return FakeResponse(
                    403,
                    url='https://auth.openai.com/api/oauth/oauth2/auth',
                    text='<!DOCTYPE html><title>Just a moment...</title>',
                )

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                return FakeResponse(200, url=url, json_data={'page': {'type': 'password'}})

        def fake_browser_bootstrap(session, authorize_url, *, user_agent, proxy, timeout_ms, signup_email=None, prefetched_browser_tokens=None):
            self.assertIn('/oauth/authorize?', authorize_url)
            self.assertEqual(signup_email, 'user@example.com')
            self.assertIsInstance(prefetched_browser_tokens, dict)
            session.cookies.set('login_session', 'login-cookie', domain='auth.openai.com')
            return {
                'success': True,
                'final_url': 'https://auth.openai.com/u/signup/identifier',
                'cookie_count': 1,
                'browser_tokens': {
                    'authorize_continue': '{"token":"browser-ok"}',
                },
                'auth_session': {'workspaces': []},
                'sentinel_artifacts': {'flows': {}},
            }

        fake_session = FakeSession()
        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(
                browser_tokens={'authorize_continue': '{"token":"ok"}'},
                session_init_mode='browser',
            )

        with mock.patch('firetest.auth.protocol_keygen.generate_pkce', return_value=('verifier-123', 'challenge-123')):
            with mock.patch('firetest.auth.protocol_keygen.secrets.token_urlsafe', return_value='state-123'):
                with mock.patch(
                    'firetest.auth.protocol_keygen._bootstrap_login_session_via_browser',
                    side_effect=fake_browser_bootstrap,
                    create=True,
                ) as bootstrap_mock, mock.patch(
                    'firetest.auth.protocol_keygen.build_sentinel_token',
                    return_value='{"token":"fresh-http-ok"}',
                ) as build_token_mock:
                    ok = registrar.step0_init_oauth_session('user@example.com')

        self.assertTrue(ok)
        bootstrap_mock.assert_called_once()
        build_token_mock.assert_not_called()
        self.assertEqual(len(fake_session.post_calls), 1)
        self.assertEqual(fake_session.post_calls[0][1]['headers']['openai-sentinel-token'], '{"token":"browser-ok"}')

    def test_registration_step0_does_not_retry_authorize_continue_after_403(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain=''):
                del domain
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.get_calls = []
                self.post_calls = []

            def get(self, url, **kwargs):
                self.get_calls.append((url, kwargs))
                self.cookies['login_session'] = 'http-cookie'
                return FakeResponse(200, url='https://auth.openai.com/create-account', text='<html></html>')

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                return FakeResponse(403, url=url, text='blocked')

        fake_session = FakeSession()
        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(
                browser_tokens={'authorize_continue': '{"token":"browser-ok"}'},
                session_init_mode='browser',
            )

        with mock.patch('firetest.auth.protocol_keygen.generate_pkce', return_value=('verifier-123', 'challenge-123')):
            with mock.patch('firetest.auth.protocol_keygen.secrets.token_urlsafe', return_value='state-123'):
                with mock.patch(
                    'firetest.auth.protocol_keygen._bootstrap_login_session_via_browser',
                    side_effect=AssertionError('browser bootstrap should not run'),
                ), mock.patch(
                    'firetest.auth.protocol_keygen.build_sentinel_token',
                    return_value='{"token":"http-ok"}',
                ) as build_token_mock:
                    ok = registrar.step0_init_oauth_session('user@example.com')

        self.assertFalse(ok)
        build_token_mock.assert_not_called()
        self.assertEqual(len(fake_session.post_calls), 1)
        self.assertEqual(fake_session.post_calls[0][1]['headers']['openai-sentinel-token'], '{"token":"browser-ok"}')

    def test_registration_step0_retries_once_with_helper_browser_token_after_browser_bootstrap_403(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain=''):
                del domain
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.get_calls = []
                self.post_calls = []

            def get(self, url, **kwargs):
                self.get_calls.append((url, kwargs))
                return FakeResponse(
                    403,
                    url='https://auth.openai.com/api/oauth/oauth2/auth',
                    text='<!DOCTYPE html><title>Just a moment...</title>',
                )

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                token = kwargs['headers'].get('openai-sentinel-token')
                if token == '{"token":"browser-cache"}':
                    return FakeResponse(403, url=url, text='<!DOCTYPE html><title>Just a moment...</title>')
                if token == '{"token":"browser-helper"}':
                    return FakeResponse(200, url=url, json_data={'page': {'type': 'create_account_password'}})
                raise AssertionError(f'unexpected token: {token}')

        def fake_browser_bootstrap(session, authorize_url, *, user_agent, proxy, timeout_ms, signup_email=None, prefetched_browser_tokens=None):
            del authorize_url, user_agent, proxy, timeout_ms, signup_email, prefetched_browser_tokens
            session.cookies.set('login_session', 'login-cookie', domain='auth.openai.com')
            return {
                'success': True,
                'final_url': 'https://auth.openai.com/create-account',
                'cookie_count': 2,
                'browser_tokens': {
                    'authorize_continue': '{"token":"browser-cache"}',
                },
                'helper_browser_tokens': {
                    'authorize_continue': '{"token":"browser-helper"}',
                },
                'auth_session': {'workspaces': []},
                'sentinel_artifacts': {'flows': {}},
            }

        fake_session = FakeSession()
        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(
                browser_tokens={'authorize_continue': '{"token":"prefetch"}'},
                session_init_mode='browser',
            )

        with mock.patch('firetest.auth.protocol_keygen.generate_pkce', return_value=('verifier-123', 'challenge-123')):
            with mock.patch('firetest.auth.protocol_keygen.secrets.token_urlsafe', return_value='state-123'):
                with mock.patch(
                    'firetest.auth.protocol_keygen._bootstrap_login_session_via_browser',
                    side_effect=fake_browser_bootstrap,
                    create=True,
                ) as bootstrap_mock, mock.patch(
                    'firetest.auth.protocol_keygen.build_sentinel_token',
                    return_value='{"token":"fresh-http-ok"}',
                ) as build_token_mock:
                    ok = registrar.step0_init_oauth_session('user@example.com')

        self.assertTrue(ok)
        bootstrap_mock.assert_called_once()
        build_token_mock.assert_not_called()
        self.assertEqual(len(fake_session.post_calls), 2)
        self.assertEqual(
            fake_session.post_calls[0][1]['headers']['openai-sentinel-token'],
            '{"token":"browser-cache"}',
        )
        self.assertEqual(
            fake_session.post_calls[1][1]['headers']['openai-sentinel-token'],
            '{"token":"browser-helper"}',
        )

    def test_registration_step0_accepts_same_context_browser_submit_from_bootstrap(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain=''):
                del domain
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text=''):
                self.status_code = status_code
                self.url = url
                self.text = text
                self.headers = {}

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.get_calls = []
                self.post_calls = []

            def get(self, url, **kwargs):
                self.get_calls.append((url, kwargs))
                return FakeResponse(
                    403,
                    url='https://auth.openai.com/api/oauth/oauth2/auth',
                    text='<!DOCTYPE html><title>Just a moment...</title>',
                )

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                raise AssertionError('step0 should not post again when bootstrap already submitted authorize/continue')

        def fake_browser_bootstrap(session, authorize_url, *, user_agent, proxy, timeout_ms, signup_email=None, prefetched_browser_tokens=None):
            del authorize_url, user_agent, proxy, timeout_ms, prefetched_browser_tokens
            session.cookies.set('login_session', 'login-cookie', domain='auth.openai.com')
            return {
                'success': True,
                'final_url': 'https://auth.openai.com/create-account/password',
                'cookie_count': 24,
                'browser_tokens': {
                    'authorize_continue': '{"token":"browser-cache"}',
                    'username_password_create': '{"token":"browser-reg"}',
                },
                'authorize_continue_success': True,
                'authorize_continue_page_type': 'create_account_password',
                'auth_session': {'workspaces': []},
                'sentinel_artifacts': {'flows': {}},
            }

        fake_session = FakeSession()
        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(browser_tokens={})
        registrar.device_id = 'did-123'

        with mock.patch('firetest.auth.protocol_keygen.generate_pkce', return_value=('verifier-123', 'challenge-123')):
            with mock.patch('firetest.auth.protocol_keygen.secrets.token_urlsafe', return_value='state-123'):
                with mock.patch(
                    'firetest.auth.protocol_keygen._bootstrap_login_session_via_browser',
                    side_effect=fake_browser_bootstrap,
                    create=True,
                ) as bootstrap_mock:
                    ok = registrar.step0_init_oauth_session('user@example.com')

        self.assertTrue(ok)
        self.assertEqual(bootstrap_mock.call_args.kwargs.get('signup_email'), 'user@example.com')
        self.assertEqual(fake_session.post_calls, [])
        self.assertEqual(
            registrar._browser_tokens.get('username_password_create'),
            '{"token":"browser-reg"}',
        )

    def test_registration_step0_falls_back_to_browser_context_submit_after_http_403s(self):
        class FakeCookies(dict):
            def __init__(self):
                super().__init__()
                self.jar = []

            def set(self, name, value, domain='', path='/'):
                del domain, path
                self[name] = value

        class FakeResponse:
            def __init__(self, status_code, *, url='', text='', json_data=None):
                self.status_code = status_code
                self.url = url
                self.text = text
                self._json_data = json_data
                self.headers = {}
                self.content = text.encode('utf-8') if isinstance(text, str) else b''

            def json(self):
                if self._json_data is None:
                    raise ValueError('no json')
                return self._json_data

        class FakeSession:
            def __init__(self):
                self.cookies = FakeCookies()
                self.get_calls = []
                self.post_calls = []

            def get(self, url, **kwargs):
                self.get_calls.append((url, kwargs))
                return FakeResponse(
                    403,
                    url='https://auth.openai.com/api/oauth/oauth2/auth',
                    text='<!DOCTYPE html><title>Just a moment...</title>',
                )

            def post(self, url, **kwargs):
                self.post_calls.append((url, kwargs))
                return FakeResponse(403, url=url, text='{"error":"challenge_failed"}')

        def fake_browser_bootstrap(session, authorize_url, *, user_agent, proxy, timeout_ms, signup_email=None, prefetched_browser_tokens=None):
            del authorize_url, user_agent, proxy, timeout_ms, signup_email, prefetched_browser_tokens
            session.cookies.set('login_session', 'login-cookie', domain='auth.openai.com')
            return {
                'success': True,
                'final_url': 'https://auth.openai.com/create-account',
                'cookie_count': 24,
                'browser_tokens': {},
                'auth_session': {'workspaces': []},
                'sentinel_artifacts': {'flows': {}},
            }

        fake_session = FakeSession()
        with mock.patch('firetest.auth.protocol_keygen.create_session', return_value=fake_session):
            registrar = protocol_keygen.ProtocolRegistrar(browser_tokens={})
        registrar.device_id = 'did-123'

        with mock.patch('firetest.auth.protocol_keygen.generate_pkce', return_value=('verifier-123', 'challenge-123')):
            with mock.patch('firetest.auth.protocol_keygen.secrets.token_urlsafe', return_value='state-123'):
                with mock.patch(
                    'firetest.auth.protocol_keygen._bootstrap_login_session_via_browser',
                    side_effect=fake_browser_bootstrap,
                    create=True,
                ):
                    with mock.patch(
                        'firetest.auth.protocol_keygen.build_sentinel_token',
                        side_effect=['{"token":"protocol-ac-1"}', '{"token":"protocol-ac-2"}'],
                    ):
                        with mock.patch(
                            'firetest.auth.protocol_keygen._submit_authorize_continue_via_browser',
                            return_value={
                                'success': True,
                                'status_code': 200,
                                'page_type': 'password',
                                'body_preview': '{"page":{"type":"password"}}',
                                'final_url': 'https://auth.openai.com/create-account/password',
                                'cookie_count': 24,
                            },
                            create=True,
                        ) as browser_submit_mock:
                            ok = registrar.step0_init_oauth_session('user@example.com')

        self.assertTrue(ok)
        self.assertEqual(len(fake_session.post_calls), 2)
        browser_submit_mock.assert_called_once()
        self.assertEqual(
            browser_submit_mock.call_args.kwargs['sentinel_token'],
            '{"token":"protocol-ac-2"}',
        )


if __name__ == '__main__':
    unittest.main()
