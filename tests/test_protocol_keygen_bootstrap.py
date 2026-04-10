import sys
import types
import unittest
from unittest import mock

import requests

import firetest.auth.protocol_keygen as protocol_keygen


class BrowserBootstrapReadyTests(unittest.TestCase):
    def test_session_cookies_for_playwright_preserves_domain_and_path_variants(self):
        session = requests.Session()
        session.cookies.set('cf_clearance', 'root-cookie', domain='auth.openai.com', path='/')
        session.cookies.set('cf_clearance', 'api-cookie', domain='auth.openai.com', path='/api')
        session.cookies.set('cf_clearance', 'parent-cookie', domain='.auth.openai.com', path='/')

        cookies = protocol_keygen._session_cookies_for_playwright(session)
        normalized = {
            (
                item.get('name'),
                item.get('domain'),
                item.get('path'),
                item.get('value'),
            )
            for item in cookies
        }

        self.assertIn(('cf_clearance', 'auth.openai.com', '/', 'root-cookie'), normalized)
        self.assertIn(('cf_clearance', 'auth.openai.com', '/api', 'api-cookie'), normalized)
        self.assertIn(('cf_clearance', '.auth.openai.com', '/', 'parent-cookie'), normalized)

    def test_submit_authorize_continue_via_browser_retries_with_clean_context_after_imported_cookies_stay_blocked(self):
        session = requests.Session()
        session.cookies.set('login_session', 'cookie-login', domain='auth.openai.com')
        session.cookies.set('cf_clearance', 'cookie-clear', domain='auth.openai.com')
        captured = {'contexts': []}

        class FakePage:
            def __init__(self, context, mode):
                self.context = context
                self.mode = mode
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = 'https://auth.openai.com/create-account' if self.mode == 'clean' else url

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_load_state(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

            def title(self):
                return 'Create account' if self.mode == 'clean' else 'Just a moment...'

            def evaluate(self, script, payload):
                del script, payload
                if self.mode == 'clean':
                    return {
                        'ok': True,
                        'status': 200,
                        'text': '{"page":{"type":"create_account_password"}}',
                        'pageType': 'create_account_password',
                    }
                return {
                    'ok': False,
                    'status': 403,
                    'text': '<!DOCTYPE html><title>Just a moment...</title>',
                    'pageType': '',
                }

        class FakeContext:
            def __init__(self, mode):
                self.mode = mode
                self.added_cookies = []
                self.page = FakePage(self, mode)

            def add_cookies(self, cookies):
                self.added_cookies.extend(cookies)

            def new_page(self):
                return self.page

            def cookies(self):
                return [
                    {
                        'name': 'login_session',
                        'value': 'cookie-login',
                        'domain': 'auth.openai.com',
                        'path': '/',
                    },
                    {
                        'name': 'cf_clearance',
                        'value': 'cookie-clear',
                        'domain': 'auth.openai.com',
                        'path': '/',
                    },
                ]

        class FakeBrowser:
            def new_context(self, **kwargs):
                del kwargs
                mode = 'imported' if not captured['contexts'] else 'clean'
                context = FakeContext(mode)
                captured['contexts'].append(context)
                return context

            def close(self):
                return None

        class FakeChromium:
            def launch(self, **kwargs):
                del kwargs
                return FakeBrowser()

        class FakePlaywright:
            def __init__(self):
                self.chromium = FakeChromium()

        class FakePlaywrightManager:
            def __enter__(self):
                return FakePlaywright()

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

        playwright_pkg = types.ModuleType('playwright')
        playwright_sync_api = types.ModuleType('playwright.sync_api')
        playwright_sync_api.sync_playwright = lambda: FakePlaywrightManager()
        playwright_pkg.sync_api = playwright_sync_api

        readiness_results = iter(
            [
                {
                    'ready': False,
                    'final_url': 'https://auth.openai.com/cdn-cgi/challenge-platform/h/g',
                    'final_title': 'Just a moment...',
                },
                {
                    'ready': True,
                    'final_url': 'https://auth.openai.com/create-account',
                    'final_title': 'Create account',
                },
            ]
        )

        sentinel_results = iter(
            [
                {
                    'flows': {
                        'authorize_continue': {
                            'token': {
                                'p': 'clean-token',
                                't': '',
                                'c': 'challenge',
                                'id': 'id',
                                'flow': 'authorize_continue',
                            },
                            'soToken': None,
                        }
                    }
                }
            ]
        )

        with mock.patch.dict(
            sys.modules,
            {
                'playwright': playwright_pkg,
                'playwright.sync_api': playwright_sync_api,
            },
        ):
            with mock.patch(
                'firetest.auth.protocol_keygen._wait_for_browser_page_ready',
                side_effect=lambda *args, **kwargs: next(readiness_results),
            ), mock.patch(
                'firetest.auth.protocol_keygen._collect_sentinel_artifacts_in_browser_context',
                side_effect=lambda *args, **kwargs: next(sentinel_results),
            ):
                result = protocol_keygen._submit_authorize_continue_via_browser(
                    session,
                    'user@example.com',
                    sentinel_token='{"token":"browser-ok"}',
                    device_id='did-123',
                    authorize_url='https://auth.openai.com/oauth/authorize?client_id=test',
                )

        self.assertTrue(result['success'])
        self.assertEqual(len(captured['contexts']), 2)
        self.assertGreater(len(captured['contexts'][0].added_cookies), 0)
        self.assertEqual(
            captured['contexts'][1].added_cookies,
            [{'name': 'oai-did', 'value': 'did-123', 'url': 'https://auth.openai.com'}],
        )

    def test_submit_authorize_continue_via_browser_reuses_existing_session_cookies_with_authorize_url(self):
        session = requests.Session()
        session.cookies.set('login_session', 'cookie-login', domain='auth.openai.com')
        session.cookies.set('cf_clearance', 'cookie-clear', domain='auth.openai.com')
        captured = {}

        class FakePage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = 'https://auth.openai.com/create-account'

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_load_state(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

            def title(self):
                return 'Create account'

            def evaluate(self, script, payload):
                del script, payload
                return {
                    'ok': True,
                    'status': 200,
                    'text': '{"page":{"type":"create_account_password"}}',
                    'pageType': 'create_account_password',
                }

        class FakeContext:
            def __init__(self):
                self.page = FakePage()
                self.added_cookies = []

            def add_cookies(self, cookies):
                self.added_cookies.extend(cookies)

            def new_page(self):
                return self.page

            def cookies(self):
                return [
                    {'name': 'login_session', 'value': 'cookie-login', 'domain': 'auth.openai.com', 'path': '/'},
                    {'name': 'cf_clearance', 'value': 'cookie-clear', 'domain': 'auth.openai.com', 'path': '/'},
                ]

        class FakeBrowser:
            def __init__(self):
                self.context = FakeContext()

            def new_context(self, **kwargs):
                del kwargs
                return self.context

            def close(self):
                return None

        class FakeChromium:
            def launch(self, **kwargs):
                del kwargs
                browser = FakeBrowser()
                captured['browser'] = browser
                return browser

        class FakePlaywright:
            def __init__(self):
                self.chromium = FakeChromium()

        class FakePlaywrightManager:
            def __enter__(self):
                return FakePlaywright()

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

        playwright_pkg = types.ModuleType('playwright')
        playwright_sync_api = types.ModuleType('playwright.sync_api')
        playwright_sync_api.sync_playwright = lambda: FakePlaywrightManager()
        playwright_pkg.sync_api = playwright_sync_api

        with mock.patch.dict(
            sys.modules,
            {
                'playwright': playwright_pkg,
                'playwright.sync_api': playwright_sync_api,
            },
        ):
            result = protocol_keygen._submit_authorize_continue_via_browser(
                session,
                'user@example.com',
                sentinel_token='{"token":"browser-ok"}',
                device_id='did-123',
                authorize_url='https://auth.openai.com/oauth/authorize?client_id=test',
            )

        self.assertTrue(result['success'])
        context = captured['browser'].context
        added_cookie_names = {item.get('name') for item in context.added_cookies}
        self.assertIn('login_session', added_cookie_names)
        self.assertIn('cf_clearance', added_cookie_names)

    def test_ready_for_signup_accepts_create_account_url_when_auth_session_exists(self):
        session = requests.Session()
        session.cookies.set('login_session', 'cookie', domain='auth.openai.com')

        with mock.patch('firetest.auth.protocol_keygen._decode_oauth_session_cookie', return_value={'workspaces': []}):
            ready = protocol_keygen._browser_bootstrap_ready_for_signup(
                session,
                'https://auth.openai.com/create-account',
            )

        self.assertTrue(ready)

    def test_ready_for_signup_rejects_authorize_url_even_when_auth_session_exists(self):
        session = requests.Session()
        session.cookies.set('login_session', 'cookie', domain='auth.openai.com')

        with mock.patch('firetest.auth.protocol_keygen._decode_oauth_session_cookie', return_value={'workspaces': []}):
            ready = protocol_keygen._browser_bootstrap_ready_for_signup(
                session,
                'https://auth.openai.com/oauth/authorize?client_id=test',
            )

        self.assertFalse(ready)

    def test_ready_for_signup_rejects_when_login_session_missing(self):
        session = requests.Session()

        with mock.patch('firetest.auth.protocol_keygen._decode_oauth_session_cookie', return_value={'workspaces': []}):
            ready = protocol_keygen._browser_bootstrap_ready_for_signup(
                session,
                'https://auth.openai.com/create-account',
            )

        self.assertFalse(ready)

    def test_browser_bootstrap_exports_cookies_and_accepts_create_account_final_url(self):
        session = requests.Session()
        authorize_url = 'https://auth.openai.com/oauth/authorize?client_id=test'

        class FakePage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = 'https://auth.openai.com/create-account'

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_load_state(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

        class FakeContext:
            def __init__(self):
                self.page = FakePage()

            def add_cookies(self, cookies):
                del cookies

            def new_page(self):
                return self.page

            def cookies(self):
                return [
                    {
                        'name': 'login_session',
                        'value': 'cookie',
                        'domain': 'auth.openai.com',
                    }
                ]

        class FakeBrowser:
            def __init__(self):
                self.context = FakeContext()

            def new_context(self, **kwargs):
                del kwargs
                return self.context

            def close(self):
                return None

        class FakeChromium:
            def launch(self, **kwargs):
                del kwargs
                return FakeBrowser()

        class FakePlaywright:
            def __init__(self):
                self.chromium = FakeChromium()

        class FakePlaywrightManager:
            def __enter__(self):
                return FakePlaywright()

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

        playwright_pkg = types.ModuleType('playwright')
        playwright_sync_api = types.ModuleType('playwright.sync_api')
        playwright_sync_api.sync_playwright = lambda: FakePlaywrightManager()
        playwright_pkg.sync_api = playwright_sync_api

        with mock.patch.dict(
            sys.modules,
            {
                'playwright': playwright_pkg,
                'playwright.sync_api': playwright_sync_api,
            },
        ):
            with mock.patch(
                'firetest.auth.protocol_keygen._decode_oauth_session_cookie',
                return_value={'workspaces': []},
            ):
                result = protocol_keygen._bootstrap_login_session_via_browser(
                    session,
                    authorize_url,
                )

        self.assertTrue(result['success'])
        self.assertEqual(result['final_url'], 'https://auth.openai.com/create-account')
        self.assertEqual(result['cookie_count'], 1)
        self.assertEqual(session.cookies.get('login_session'), 'cookie')

    def test_browser_bootstrap_collects_sentinel_tokens_from_same_context_without_helper(self):
        session = requests.Session()
        authorize_url = 'https://auth.openai.com/oauth/authorize?client_id=test'

        class FakeAuthorizePage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = 'https://auth.openai.com/create-account'

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_load_state(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

        class FakeSentinelPage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = url

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

            def evaluate(self, script, flows):
                del script
                return {
                    'frameUrl': self.url,
                    'flows': {
                        flow: {
                            'token': {
                                'p': f'token-{flow}',
                                't': '',
                                'c': f'challenge-{flow}',
                                'id': f'id-{flow}',
                                'flow': flow,
                            },
                            'soToken': None,
                        }
                        for flow in flows
                    },
                }

            def close(self):
                return None

        class FakeContext:
            def __init__(self):
                self.pages = [FakeAuthorizePage(), FakeSentinelPage()]

            def add_cookies(self, cookies):
                del cookies

            def new_page(self):
                return self.pages.pop(0)

            def cookies(self):
                return [
                    {
                        'name': 'login_session',
                        'value': 'cookie',
                        'domain': 'auth.openai.com',
                    }
                ]

        class FakeBrowser:
            def __init__(self):
                self.context = FakeContext()

            def new_context(self, **kwargs):
                del kwargs
                return self.context

            def close(self):
                return None

        class FakeChromium:
            def launch(self, **kwargs):
                del kwargs
                return FakeBrowser()

        class FakePlaywright:
            def __init__(self):
                self.chromium = FakeChromium()

        class FakePlaywrightManager:
            def __enter__(self):
                return FakePlaywright()

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

        playwright_pkg = types.ModuleType('playwright')
        playwright_sync_api = types.ModuleType('playwright.sync_api')
        playwright_sync_api.sync_playwright = lambda: FakePlaywrightManager()
        playwright_pkg.sync_api = playwright_sync_api
        fake_sentinel_browser = types.ModuleType('firetest.browser.sentinel_browser')

        with mock.patch.dict(
            sys.modules,
            {
                'playwright': playwright_pkg,
                'playwright.sync_api': playwright_sync_api,
                'firetest.browser.sentinel_browser': fake_sentinel_browser,
            },
        ):
            with mock.patch(
                'firetest.auth.protocol_keygen._decode_oauth_session_cookie',
                return_value={'workspaces': []},
            ):
                result = protocol_keygen._bootstrap_login_session_via_browser(
                    session,
                    authorize_url,
                )

        self.assertTrue(result['success'])
        self.assertEqual(
            result['browser_tokens']['authorize_continue'],
            '{"p":"token-authorize_continue","t":"","c":"challenge-authorize_continue","id":"id-authorize_continue","flow":"authorize_continue"}',
        )

    def test_browser_bootstrap_reuses_prefetched_helper_tokens_without_extra_helper_browser(self):
        session = requests.Session()
        authorize_url = 'https://auth.openai.com/oauth/authorize?client_id=test'

        class FakeAuthorizePage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = 'https://auth.openai.com/create-account'

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_load_state(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

        class FakeSentinelPage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = url

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

            def evaluate(self, script, flows):
                del script
                return {
                    'frameUrl': self.url,
                    'flows': {
                        flow: {
                            'token': {
                                'p': f'same-context-{flow}',
                                't': '',
                                'c': f'challenge-{flow}',
                                'id': f'id-{flow}',
                                'flow': flow,
                            },
                            'soToken': None,
                        }
                        for flow in flows
                    },
                }

            def close(self):
                return None

        class FakeContext:
            def __init__(self):
                self.pages = [FakeAuthorizePage(), FakeSentinelPage()]

            def add_cookies(self, cookies):
                del cookies

            def new_page(self):
                return self.pages.pop(0)

            def cookies(self):
                return [
                    {
                        'name': 'login_session',
                        'value': 'cookie',
                        'domain': 'auth.openai.com',
                    }
                ]

        class FakeBrowser:
            def __init__(self):
                self.context = FakeContext()

            def new_context(self, **kwargs):
                del kwargs
                return self.context

            def close(self):
                return None

        class FakeChromium:
            def launch(self, **kwargs):
                del kwargs
                return FakeBrowser()

        class FakePlaywright:
            def __init__(self):
                self.chromium = FakeChromium()

        class FakePlaywrightManager:
            def __enter__(self):
                return FakePlaywright()

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

        playwright_pkg = types.ModuleType('playwright')
        playwright_sync_api = types.ModuleType('playwright.sync_api')
        playwright_sync_api.sync_playwright = lambda: FakePlaywrightManager()
        playwright_pkg.sync_api = playwright_sync_api

        fake_sentinel_browser = types.ModuleType('firetest.browser.sentinel_browser')
        def _unexpected_helper(**kwargs):
            raise AssertionError('helper browser should be skipped when prefetched tokens already exist')
        fake_sentinel_browser.get_all_sentinel_artifacts = _unexpected_helper
        fake_sentinel_browser.FRAME_URL = protocol_keygen.FRAME_URL if hasattr(protocol_keygen, 'FRAME_URL') else (
            'https://sentinel.openai.com/backend-api/sentinel/frame.html?sv=20260219f9f6'
        )

        with mock.patch.dict(
            sys.modules,
            {
                'playwright': playwright_pkg,
                'playwright.sync_api': playwright_sync_api,
                'firetest.browser.sentinel_browser': fake_sentinel_browser,
            },
        ):
            with mock.patch(
                'firetest.auth.protocol_keygen._decode_oauth_session_cookie',
                return_value={'workspaces': []},
            ):
                result = protocol_keygen._bootstrap_login_session_via_browser(
                    session,
                    authorize_url,
                    prefetched_browser_tokens={
                        'authorize_continue': '{"p":"prefetch-authorize_continue","t":"","c":"prefetch-challenge","id":"prefetch-id","flow":"authorize_continue"}',
                    },
                )

        self.assertTrue(result['success'])
        self.assertEqual(
            result['helper_browser_tokens']['authorize_continue'],
            '{"p":"prefetch-authorize_continue","t":"","c":"prefetch-challenge","id":"prefetch-id","flow":"authorize_continue"}',
        )
        self.assertEqual(
            result['browser_tokens']['authorize_continue'],
            '{"p":"same-context-authorize_continue","t":"","c":"challenge-authorize_continue","id":"id-authorize_continue","flow":"authorize_continue"}',
        )

    def test_browser_bootstrap_preserves_helper_tokens_for_authorize_continue_fallback(self):
        session = requests.Session()
        authorize_url = 'https://auth.openai.com/oauth/authorize?client_id=test'

        class FakeAuthorizePage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = 'https://auth.openai.com/create-account'

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_load_state(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

        class FakeSentinelPage:
            def __init__(self):
                self.url = ''

            def goto(self, url, **kwargs):
                del kwargs
                self.url = url

            def wait_for_function(self, *args, **kwargs):
                del args, kwargs

            def wait_for_timeout(self, *args, **kwargs):
                del args, kwargs

            def evaluate(self, script, flows):
                del script
                return {
                    'frameUrl': self.url,
                    'flows': {
                        flow: {
                            'token': {
                                'p': f'same-context-{flow}',
                                't': '',
                                'c': f'challenge-{flow}',
                                'id': f'id-{flow}',
                                'flow': flow,
                            },
                            'soToken': None,
                        }
                        for flow in flows
                    },
                }

            def close(self):
                return None

        class FakeContext:
            def __init__(self):
                self.pages = [FakeAuthorizePage(), FakeSentinelPage()]

            def add_cookies(self, cookies):
                del cookies

            def new_page(self):
                return self.pages.pop(0)

            def cookies(self):
                return [
                    {
                        'name': 'login_session',
                        'value': 'cookie',
                        'domain': 'auth.openai.com',
                    }
                ]

        class FakeBrowser:
            def __init__(self):
                self.context = FakeContext()

            def new_context(self, **kwargs):
                del kwargs
                return self.context

            def close(self):
                return None

        class FakeChromium:
            def launch(self, **kwargs):
                del kwargs
                return FakeBrowser()

        class FakePlaywright:
            def __init__(self):
                self.chromium = FakeChromium()

        class FakePlaywrightManager:
            def __enter__(self):
                return FakePlaywright()

            def __exit__(self, exc_type, exc, tb):
                del exc_type, exc, tb
                return False

        playwright_pkg = types.ModuleType('playwright')
        playwright_sync_api = types.ModuleType('playwright.sync_api')
        playwright_sync_api.sync_playwright = lambda: FakePlaywrightManager()
        playwright_pkg.sync_api = playwright_sync_api

        helper_artifacts = {
            'flows': {
                'authorize_continue': {
                    'token': {
                        'p': 'helper-authorize_continue',
                        't': '',
                        'c': 'helper-challenge',
                        'id': 'helper-id',
                        'flow': 'authorize_continue',
                    },
                    'soToken': None,
                }
            }
        }

        fake_sentinel_browser = types.ModuleType('firetest.browser.sentinel_browser')
        fake_sentinel_browser.get_all_sentinel_artifacts = lambda **kwargs: helper_artifacts
        fake_sentinel_browser.FRAME_URL = protocol_keygen.FRAME_URL if hasattr(protocol_keygen, 'FRAME_URL') else (
            'https://sentinel.openai.com/backend-api/sentinel/frame.html?sv=20260219f9f6'
        )

        with mock.patch.dict(
            sys.modules,
            {
                'playwright': playwright_pkg,
                'playwright.sync_api': playwright_sync_api,
                'firetest.browser.sentinel_browser': fake_sentinel_browser,
            },
        ):
            with mock.patch(
                'firetest.auth.protocol_keygen._decode_oauth_session_cookie',
                return_value={'workspaces': []},
            ):
                result = protocol_keygen._bootstrap_login_session_via_browser(
                    session,
                    authorize_url,
                )

        self.assertTrue(result['success'])
        self.assertEqual(
            result['helper_browser_tokens']['authorize_continue'],
            '{"p":"helper-authorize_continue","t":"","c":"helper-challenge","id":"helper-id","flow":"authorize_continue"}',
        )
        self.assertEqual(
            result['browser_tokens']['authorize_continue'],
            '{"p":"same-context-authorize_continue","t":"","c":"challenge-authorize_continue","id":"id-authorize_continue","flow":"authorize_continue"}',
        )


if __name__ == '__main__':
    unittest.main()
