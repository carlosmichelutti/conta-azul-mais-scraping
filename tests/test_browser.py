import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from tests._support import m


class TestPlaywrightBrowser(unittest.TestCase):
    def test_missing_chromium_reports_the_cause_without_retrying(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'state_directory', return_value=Path(temporary)),
            patch.dict(os.environ, {'CHROMIUM_PATH': ''}),
            patch.object(m, 'sync_playwright') as start,
            patch.object(m, 'sleep') as sleep,
            patch.object(m, 'close_session'),
        ):
            launch = start.return_value.__enter__.return_value.chromium.launch_persistent_context
            launch.side_effect = m.PlaywrightError(
                "BrowserType.launch_persistent_context: Executable doesn't exist at test-chromium"
            )
            result = m.run_job('customers')

        launch.assert_called_once()
        sleep.assert_not_called()
        self.assertEqual(result['status'], 0)
        self.assertIn('test-chromium', result['message'])
        self.assertIn('uv run playwright install chromium', result['message'])

    def test_state_directory_is_inside_project(self):
        self.assertEqual(
            m.state_directory(),
            Path(m.__file__).resolve().parent / '.local' / 'conta_azul_mais',
        )

    def test_browser_uses_local_profile_and_closes_context_and_runtime(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'state_directory', return_value=Path(temporary)),
            patch.object(m, 'sync_playwright') as start,
            patch.dict(os.environ, {'CHROMIUM_PATH': ''}),
        ):
            runtime = start.return_value.__enter__.return_value
            context = runtime.chromium.launch_persistent_context.return_value
            with m.manage_browser() as browser:
                self.assertIs(browser, context)
                context.close.assert_not_called()
                self.assertTrue((Path(temporary) / 'chrome').is_dir())
            options = runtime.chromium.launch_persistent_context.call_args.kwargs
            self.assertEqual(
                options['user_data_dir'], str((Path(temporary) / 'chrome').resolve())
            )
            self.assertIsNone(options['executable_path'])
            self.assertEqual(options['channel'], 'chromium')
            self.assertFalse(options['headless'])
            self.assertTrue(options['no_viewport'])
            self.assertIsNone(options['permissions'])
            self.assertEqual(options['timeout'], 30000)
            self.assertIn('--disable-notifications', options['args'])
            self.assertIn('--start-maximized', options['args'])
            self.assertEqual(options['timezone_id'], 'America/Sao_Paulo')
            context.close.assert_called_once_with()
            start.return_value.__exit__.assert_called_once()

    def test_accepts_explicit_profile_executable_and_permissions(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'sync_playwright') as start,
        ):
            with m.manage_browser(
                user_data_dir=temporary,
                chromium_path='chromium-test.exe',
                headless=True,
                permissions=['clipboard-read'],
                timeout=7,
            ):
                pass
            options = start.return_value.__enter__.return_value.chromium.launch_persistent_context.call_args.kwargs
            self.assertEqual(options['user_data_dir'], str(Path(temporary).resolve()))
            self.assertEqual(options['executable_path'], 'chromium-test.exe')
            self.assertEqual(options['permissions'], ['clipboard-read'])
            self.assertEqual(options['timeout'], 7000)
            self.assertTrue(options['headless'])

    def test_block_failure_closes_context_and_runtime(self):
        error = RuntimeError('Login failure')
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'sync_playwright') as start,
        ):
            with self.assertRaises(RuntimeError) as caught:
                with m.manage_browser(user_data_dir=temporary):
                    raise error
            self.assertIs(caught.exception, error)
            start.return_value.__enter__.return_value.chromium.launch_persistent_context.return_value.close.assert_called_once_with()
            start.return_value.__exit__.assert_called_once()

    def test_startup_failure_closes_runtime(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'sync_playwright') as start,
        ):
            start.return_value.__enter__.return_value.chromium.launch_persistent_context.side_effect = RuntimeError(
                'Profile in use'
            )
            with self.assertRaises(RuntimeError):
                with m.manage_browser(user_data_dir=temporary):
                    self.fail('Must not enter the block when startup fails.')
            start.return_value.__exit__.assert_called_once()

    def test_invalid_timeout_does_not_start_runtime(self):
        with patch.object(m, 'sync_playwright') as start:
            with self.assertRaises(ValueError):
                with m.manage_browser(timeout=0):
                    self.fail('Must not start the browser with an invalid timeout.')
            start.assert_not_called()

    def test_transfer_preserves_cookie_attributes(self):
        page = Mock()
        page.url = m.BASE_URL + '/#/inicio'
        page.context.cookies.return_value = [
            {
                'name': 'auth-token-accountancy',
                'value': 'test-token',
                'domain': '.contaazul.com',
                'path': '/',
                'secure': True,
                'httpOnly': True,
                'sameSite': 'Lax',
                'expires': 2000000000,
            }
        ]
        with requests.Session() as session:
            m.log_in(page, session)
            cookie = next(iter(session.cookies))
            self.assertEqual(cookie.domain, '.contaazul.com')
            self.assertEqual(cookie.path, '/')
            self.assertEqual(cookie.expires, 2000000000)
            self.assertTrue(cookie.secure)
            self.assertEqual(cookie.get_nonstandard_attr('HttpOnly'), True)
            self.assertEqual(cookie.get_nonstandard_attr('SameSite'), 'Lax')
            page.locator.assert_not_called()

    def test_http_session_reuse_does_not_reopen_browser(self):
        m.close_session()
        try:
            with (
                patch.object(m, 'create_session') as create,
                patch.object(m, 'manage_browser') as open_mock,
                patch.object(m, 'log_in') as authenticate,
                patch.object(m, 'is_session_active', return_value=True),
            ):
                browser = open_mock.return_value.__enter__.return_value
                page = Mock()
                browser.pages = [page]
                first = m.get_session()
                second = m.get_session()
                self.assertIs(first, second)
                self.assertIs(first, create.return_value)
                open_mock.assert_called_once_with()
                authenticate.assert_called_once_with(page, create.return_value)
                open_mock.return_value.__exit__.assert_called_once()
        finally:
            m.close_session()


class TestManualBrowser(unittest.TestCase):
    def test_direct_call_opens_immediately_without_repl_output(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'sync_playwright') as start,
        ):
            runtime = start.return_value.__enter__.return_value
            context = runtime.chromium.launch_persistent_context.return_value
            try:
                result = m.open_browser(user_data_dir=temporary)
                self.assertIsNone(result)
                runtime.chromium.launch_persistent_context.assert_called_once()
                self.assertFalse(
                    runtime.chromium.launch_persistent_context.call_args.kwargs[
                        'headless'
                    ]
                )
                context.close.assert_not_called()
                start.return_value.__exit__.assert_not_called()
            finally:
                m.close_browser()
            context.close.assert_called_once_with()
            start.return_value.__exit__.assert_called_once()
            self.assertEqual(m._manual_browsers, {})

    def test_optional_context_supports_page_interaction_and_explicit_close(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'sync_playwright') as start,
        ):
            context = start.return_value.__enter__.return_value.chromium.launch_persistent_context.return_value
            try:
                result = m.open_browser(user_data_dir=temporary, return_context=True)
                self.assertIs(result, context)
            finally:
                m.close_browser(context)
            m.close_browser(context)
            context.close.assert_called_once_with()
            start.return_value.__exit__.assert_called_once()

    def test_direct_startup_failure_leaves_no_runtime_or_registry_entry(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'sync_playwright') as start,
        ):
            start.return_value.__enter__.return_value.chromium.launch_persistent_context.side_effect = RuntimeError(
                'Profile in use'
            )
            with self.assertRaises(RuntimeError):
                m.open_browser(user_data_dir=temporary)
            start.return_value.__exit__.assert_called_once()
            self.assertEqual(m._manual_browsers, {})

    def test_context_close_failure_still_closes_runtime(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(m, 'sync_playwright') as start,
        ):
            context = m.open_browser(user_data_dir=temporary, return_context=True)
            context.close.side_effect = RuntimeError('Close failure')
            with self.assertRaisesRegex(RuntimeError, 'Close failure'):
                m.close_browser(context)
            start.return_value.__exit__.assert_called_once()
            self.assertEqual(m._manual_browsers, {})

    def test_invalid_direct_timeout_does_not_open_browser(self):
        with patch.object(m, 'sync_playwright') as start:
            with self.assertRaises(ValueError):
                m.open_browser(timeout=0)
            start.assert_not_called()
            self.assertEqual(m._manual_browsers, {})


@unittest.skipUnless(
    os.getenv('SCRAPER_TEST_BROWSER') == '1',
    'Optional local Chromium test; does not access Conta Azul.',
)
class TestRealPersistentProfile(unittest.TestCase):
    def test_direct_call_allows_interaction_before_closing(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {'CHROMIUM_PATH': ''}),
        ):
            browser = m.open_browser(
                user_data_dir=temporary, headless=True, return_context=True
            )
            try:
                page = browser.pages[0] if browser.pages else browser.new_page()
                page.set_content('<title>Interactive test</title><input id="test">')
                page.locator('#test').fill('working')
                self.assertEqual(page.title(), 'Interactive test')
                self.assertEqual(page.locator('#test').input_value(), 'working')
            finally:
                m.close_browser(browser)
            m.close_browser(browser)

    @staticmethod
    def serve_page(route):
        route.fulfill(
            status=200,
            content_type='text/html; charset=utf-8',
            body=(
                '<!doctype html><html><body>\n'
                '<form onsubmit="event.preventDefault();\n'
                'localStorage.setItem(&quot;test-profile&quot;, &quot;persisted&quot;);\n'
                'document.cookie=&quot;auth-token-accountancy=token-local; Max-Age=3600; path=/&quot;;\n'
                'location.hash=&quot;/inicio&quot;;">\n'
                '<input type="email">\n'
                '<div type="password"><input type="password"></div>\n'
                '<button type="submit">Sign in</button>\n'
                '</form>\n'
                '<script>\n'
                'if (document.cookie.includes("auth-token-accountancy=token-local")) {\n'
                '    location.hash="/inicio";\n'
                '}\n'
                '</script>\n'
                '</body></html>'
            ),
        )

    def test_login_and_reopen_reuse_cookies_and_storage(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {'CHROMIUM_PATH': ''}),
        ):
            with m.manage_browser(user_data_dir=temporary, headless=True) as context:
                context.route('**/*', self.serve_page)
                page = context.pages[0] if context.pages else context.new_page()
                with requests.Session() as session:
                    m.log_in(
                        page,
                        session,
                        user='test@example.test',
                        password='local-test-password',
                        base_url='http://conta-azul.test',
                        timeout=5,
                        login_timeout=5,
                        attempts=1,
                    )
                    self.assertEqual(
                        session.cookies['auth-token-accountancy'], 'token-local'
                    )
                    self.assertEqual(
                        page.locator('input[type="password"]').input_value(),
                        'local-test-password',
                    )
            self.assertTrue((Path(temporary) / 'Default' / 'Preferences').is_file())
            with m.manage_browser(user_data_dir=temporary, headless=True) as context:
                context.route('**/*', self.serve_page)
                page = context.pages[0] if context.pages else context.new_page()
                with requests.Session() as session:
                    m.log_in(
                        page,
                        session,
                        user='',
                        password='',
                        base_url='http://conta-azul.test',
                        timeout=5,
                        login_timeout=5,
                        attempts=1,
                    )
                    self.assertEqual(
                        session.cookies['auth-token-accountancy'], 'token-local'
                    )
                    self.assertEqual(
                        page.evaluate('localStorage.getItem("test-profile")'),
                        'persisted',
                    )
                    self.assertEqual(
                        page.locator('input[type="password"]').input_value(), ''
                    )


if __name__ == '__main__':
    unittest.main()
