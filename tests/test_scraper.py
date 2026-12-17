import asyncio
import importlib.util
import inspect
import io
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
import polars as pl
import tempfile
import requests

from tests._support import m


CUSTOMER = {'relationId': 123, 'description': '  Test customer  '}


def response(status=200, data=None, content=b'worksheet'):
    return SimpleNamespace(status_code=status, content=content, json=lambda: data)


class TestConfigurationAndTransformation(unittest.TestCase):
    def test_import_has_no_external_side_effects(self):
        spec = importlib.util.spec_from_file_location('scraper_import_test', m.__file__)
        module = importlib.util.module_from_spec(spec)
        with (
            patch('requests.Session') as session,
            patch('playwright.sync_api.sync_playwright') as browser,
        ):
            spec.loader.exec_module(module)
            session.assert_not_called()
            browser.assert_not_called()

    def test_reads_real_csv_and_excel(self):
        for report_type, data in (
            (
                'customers',
                pd.DataFrame({'Nome': [' example '], 'DataCriacao': ['24/11/2026']}),
            ),
            (
                'financial_transactions',
                pd.DataFrame({'Data movimento': ['24/11/2026']}),
            ),
            (
                'cash_flow',
                pd.DataFrame(
                    {'Data': ['24/11/2026'], 'Recebimentos (R$)': ['R$ 1.234,56']}
                ),
            ),
        ):
            with self.subTest(report_type=report_type):
                config = m.REPORTS[report_type]
                file = io.BytesIO()
                if config['format'] == 'excel':
                    data.to_excel(file, index=False)
                    content = file.getvalue()
                else:
                    content = data.to_csv(
                        index=False, sep=config['reader']['sep']
                    ).encode(config['reader'].get('encoding', 'utf-8'))
                result = m.transform_data(content, CUSTOMER, config)
                self.assertEqual(len(result), 1)
                self.assertEqual(
                    result.row(0, named=True)['customer_name'], 'TEST CUSTOMER'
                )

    def test_parses_excel_dates_and_numeric_values(self):
        data = datetime(2026, 11, 24)
        self.assertEqual(m.parse_date(data, '%d/%m/%Y'), data)
        self.assertEqual(m.parse_currency(1234.56), 1234.56)
        self.assertEqual(m.parse_currency('R$ 1.234,56'), 1234.56)
        self.assertIsNone(m.parse_date(None, '%d/%m/%Y'))

    def test_configuration_overrides_preserve_defaults(self):
        config = m.get_config(
            'accounts_receivable', {'request': {'json': {'quickFilter': 'OVERDUE'}}}
        )
        self.assertEqual(config['request']['json']['type'], 'REVENUE')
        self.assertEqual(config['request']['json']['quickFilter'], 'OVERDUE')
        self.assertEqual(
            m.REPORTS['accounts_receivable']['request']['json']['quickFilter'], 'ALL'
        )

    def test_resolves_dynamic_period(self):
        config = m.get_config('cash_flow')
        request = m.report_parameters(
            config, datetime(2026, 1, 1), datetime(2026, 11, 24)
        )
        self.assertEqual(
            request['json'], {'startDate': '2026-01-01', 'endDate': '2026-11-24'}
        )
        self.assertEqual(m.report_parameters(config)['json']['startDate'], '2020-01-01')
        with self.assertRaises(ValueError):
            m.report_parameters(config, datetime(2026, 12, 1), datetime(2026, 1, 1))

    def test_exposes_async_entry_points_and_table_names(self):
        entry_points = [f'run_async_{report_type}' for report_type in m.REPORTS]
        self.assertEqual(len(entry_points), 7)
        for name in entry_points:
            self.assertTrue(inspect.iscoroutinefunction(getattr(m, name)))
        for report_type, config in m.REPORTS.items():
            self.assertEqual(config['table'], 'conta_azul_mais_' + report_type)


class TestHTTP(unittest.TestCase):
    def test_customer_access_uses_relation_url_and_updates_authorization(self):
        with requests.Session() as session:
            session.headers['X-Authorization'] = 'previous-token'
            with patch.object(
                session,
                'request',
                return_value=response(data={'token': 'token-current'}),
            ) as request:
                m.access_customer_account(session, CUSTOMER, timeout=7)
            request.assert_called_once_with(
                'POST',
                'https://services.contaazul.com/accountancy/rest/relation/123/login',
                params={'isCaMaisPlan': 'false'},
                json=None,
                headers={
                    'Accept': 'application/json',
                    'Origin': 'https://mais.contaazul.com',
                    'Referer': 'https://mais.contaazul.com/',
                },
                timeout=7,
            )
            self.assertEqual(session.headers['X-Authorization'], 'token-current')
            self.assertNotIn('redirect_token', session.cookies)

    def test_customer_access_replaces_tokens_between_relations(self):
        with requests.Session() as session:
            session.cookies.set('redirect_token', 'old-token', domain='.contaazul.com')
            session.cookies.set('redirect_token', 'other-token', path='/accountancy')
            session.cookies.set('auth-token-accountancy', 'office-token')

            def login(*args, **kwargs):
                self.assertNotIn('X-Authorization', session.headers)
                self.assertNotIn('redirect_token', session.cookies)
                self.assertEqual(
                    session.cookies['auth-token-accountancy'], 'office-token'
                )
                relation_id = args[1].split('/')[-2]
                return response(data={'token': f'token-{relation_id}'})

            with patch.object(session, 'request', side_effect=login):
                for relation_id in (123, 456):
                    m.access_customer_account(
                        session, {**CUSTOMER, 'relationId': relation_id}
                    )
                    self.assertEqual(
                        session.headers['X-Authorization'], f'token-{relation_id}'
                    )

    def test_customer_access_without_token_clears_authorization(self):
        for data in (
            {},
            {'token': None},
            {'token': ''},
            {'token': '  '},
            {'token': 123},
            [],
            None,
        ):
            with self.subTest(data=data), requests.Session() as session:
                session.headers['X-Authorization'] = 'previous-token'
                session.cookies.set('redirect_token', 'old-token')
                with patch.object(session, 'request', return_value=response(data=data)):
                    with self.assertRaisesRegex(PermissionError, 'valid token'):
                        m.access_customer_account(session, CUSTOMER)
                self.assertNotIn('X-Authorization', session.headers)

    def test_customer_access_with_html_clears_authorization(self):
        with requests.Session() as session:
            session.headers['X-Authorization'] = 'previous-token'
            return_type = Mock(status_code=200)
            return_type.json.side_effect = ValueError('HTML instead of JSON')
            with patch.object(session, 'request', return_value=return_type):
                with self.assertRaisesRegex(PermissionError, 'valid JSON'):
                    m.access_customer_account(session, CUSTOMER)
            self.assertNotIn('X-Authorization', session.headers)

    def test_customer_access_failure_clears_previous_authorization(self):
        with requests.Session() as session:
            session.headers['X-Authorization'] = 'previous-token'
            session.cookies.set('redirect_token', 'old-token')
            with patch.object(
                session, 'request', return_value=response(403)
            ) as request:
                with self.assertRaises(PermissionError):
                    m.access_customer_account(session, CUSTOMER)
            request.assert_called_once()
            self.assertNotIn('X-Authorization', session.headers)

    def test_forwards_http_parameters_and_timeout(self):
        session = Mock()
        session.request.return_value = response()
        self.assertEqual(
            m.export_report(
                session,
                '/export',
                method='POST',
                params={'a': 1},
                json={'b': 2},
                timeout=7,
            ),
            b'worksheet',
        )
        call = session.request.call_args
        self.assertEqual(call.args, ('POST', m.API_BASE_URL + '/export'))
        self.assertEqual(call.kwargs['json'], {'b': 2})
        self.assertEqual(call.kwargs['params'], {'a': 1})
        self.assertEqual(call.kwargs['timeout'], 7)

    @patch.object(m, 'sleep')
    def test_rate_limit_respects_attempt_limit(self, sleep_mock):
        session = Mock()
        session.request.return_value = response(429)
        with self.assertRaises(requests.HTTPError):
            m.export_report(session, '/export', attempts=2, rate_limit_interval=0.5)
        self.assertEqual(session.request.call_count, 2)
        sleep_mock.assert_called_once_with(0.5)

    def test_authentication_failure_does_not_retry_request(self):
        session = Mock()
        session.request.return_value = response(401)
        with self.assertRaises(PermissionError):
            m.export_report(session, '/export')
        session.request.assert_called_once()

    @patch.object(m, 'sleep')
    def test_polls_pending_generation_until_success(self, sleep_mock):
        session = Mock()
        session.request.side_effect = [
            response(200, {'status': 'PENDING'}),
            response(200, {'status': 'SUCCESS', 'url': 'https://download/file'}),
        ]
        url = m.poll_report_generation(session, 'abc', poll_interval=0.5)
        self.assertEqual(url, 'https://download/file')
        sleep_mock.assert_called_once_with(0.5)

    def test_generation_terminal_failure_is_raised(self):
        session = Mock()
        session.request.return_value = response(200, {'status': 'FAILED'})
        with self.assertRaises(RuntimeError):
            m.poll_report_generation(session, 'abc')
        session.request.assert_called_once()

    @patch.object(m, 'monotonic', side_effect=[0, 0, 4, 5])
    @patch.object(m, 'sleep')
    def test_respects_total_generation_timeout(self, sleep_mock, clock_mock):
        session = Mock()
        session.request.return_value = response(200, {'status': 'PENDING'})
        with self.assertRaises(TimeoutError):
            m.poll_report_generation(session, 'abc', generation_timeout=5)
        self.assertEqual(session.request.call_args.kwargs['timeout'], 5)
        sleep_mock.assert_called_once_with(1)

    def test_supports_generic_generation_requests(self):
        session = Mock()
        session.request.return_value = response(202, {'processId': 'abc'})
        self.assertEqual(
            m.request_report_generation(session, '/generate', params={'date': 7}), 'abc'
        )

    def test_pagination_preserves_filters_without_extra_page(self):
        session = Mock()
        session.request.side_effect = [
            response(200, {'totalItems': 4, 'items': [1, 2]}),
            response(200, {'totalItems': 4, 'items': [3, 4]}),
        ]
        self.assertEqual(
            m.collect_paginated_data(
                session, '/sales', page_size=2, params={'filter': 'x'}
            ),
            [1, 2, 3, 4],
        )
        self.assertEqual(session.request.call_count, 2)
        self.assertEqual(
            session.request.call_args.kwargs['params'],
            {'filter': 'x', 'page': 2, 'page_size': 2},
        )

    def test_handles_empty_and_incomplete_pagination(self):
        session = Mock()
        session.request.return_value = response(200, {'totalItems': 0, 'items': []})
        self.assertEqual(m.collect_paginated_data(session, '/sales'), [])
        session.request.return_value = response(200, {'totalItems': 10, 'items': []})
        with self.assertRaises(ValueError):
            m.collect_paginated_data(session, '/sales')

    def test_download_isolates_authentication(self):
        with patch.object(m, 'create_session') as create:
            session = create.return_value.__enter__.return_value
            session.request.return_value = response()
            self.assertEqual(m.download_report('https://download/file'), b'worksheet')
            create.return_value.__exit__.assert_called_once()

    def test_accountancy_requests_clear_customer_authorization(self):
        for operation in (m.is_session_active, m.collect_customers):
            with (
                self.subTest(operation=operation.__name__),
                requests.Session() as session,
            ):
                session.headers['X-Authorization'] = 'customer-token'
                session.cookies.set('redirect_token', 'customer-token')
                session.cookies.set('auth-token-accountancy', 'office-token')

                def request(*args, **kwargs):
                    self.assertNotIn('X-Authorization', session.headers)
                    self.assertNotIn('redirect_token', session.cookies)
                    self.assertEqual(
                        session.cookies['auth-token-accountancy'], 'office-token'
                    )
                    return response(200, {'items': []})

                with patch.object(session, 'request', side_effect=request) as send:
                    operation(session)
                send.assert_called_once()

    def test_paginates_customer_relations(self):
        with requests.Session() as session:
            session.cookies.set('auth-token-accountancy', 'test-token')
            with patch.object(
                session,
                'request',
                side_effect=[
                    response(200, {'items': [CUSTOMER]}),
                    response(200, {'items': []}),
                ],
            ) as send:
                self.assertEqual(
                    m.collect_customers(session, params={'pageSize': 1}), [CUSTOMER]
                )
            self.assertEqual(send.call_count, 2)


class TestExecution(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = patch.object(m, 'DOWNLOADS_DIR', Path(temporary.name))
        directory.start()
        self.addCleanup(directory.stop)

    def test_no_customers_cancels_refresh(self):
        with self.assertRaises(ValueError):
            m.collect_report('customers', session=Mock(), customers=[])

    def test_supports_configured_collection_modes(self):
        for report_type, function in [
            ('customers', 'export_report'),
            ('income_statement', 'download_report'),
        ]:
            with (
                self.subTest(report_type=report_type),
                patch.object(m, 'access_customer_account'),
                patch.object(m, function, return_value=b'date') as collect,
                patch.object(
                    m, 'transform_data', return_value=pl.DataFrame({'a': [1]})
                ),
                patch.object(
                    m, 'request_report_generation', return_value='abc'
                ) as request,
                patch.object(
                    m, 'poll_report_generation', return_value='https://download'
                ) as poll,
            ):
                result = m.collect_report(
                    report_type,
                    config=(
                        {'request': {'report_id': 'test-income-statement'}}
                        if report_type == 'income_statement'
                        else None
                    ),
                    session=Mock(),
                    customers=[CUSTOMER],
                    timeout=7,
                    generation_timeout=17,
                )
                self.assertEqual(len(result), 1)
                collect.assert_called_once()
                if report_type == 'income_statement':
                    request.assert_called_once()
                    self.assertTrue(
                        request.call_args.kwargs['url'].endswith(
                            '/test-income-statement'
                        )
                    )
                    self.assertEqual(poll.call_args.kwargs['generation_timeout'], 17)

    def test_session_failure_closes_browser(self):
        m.close_session()
        with (
            patch.object(m, 'create_session') as create,
            patch.object(m, 'manage_browser') as open_mock,
            patch.object(m, 'log_in', side_effect=RuntimeError('failure')),
        ):
            browser = open_mock.return_value.__enter__.return_value
            browser.pages = [Mock()]
            with self.assertRaises(RuntimeError):
                m.get_session()
            open_mock.return_value.__exit__.assert_called_once()
            create.return_value.close.assert_called_once()
            self.assertIsNone(m._session)

    def test_login_reuses_authenticated_profile(self):
        page = Mock()
        page.url = m.BASE_URL + '/#/inicio'
        page.context.cookies.return_value = [
            {
                'name': 'auth-token-accountancy',
                'value': 'token',
                'domain': '.contaazul.com',
                'path': '/',
            }
        ]
        with requests.Session() as session:
            m.log_in(page, session)
            self.assertEqual(session.cookies['auth-token-accountancy'], 'token')
            page.locator.assert_not_called()

    def test_login_fills_password_as_text(self):
        page = Mock()
        page.url = 'https://accountancy.contaazul.com/login'
        page.context.cookies.return_value = [
            {'name': 'auth-token-accountancy', 'value': 'token'}
        ]
        email, password_field, button = Mock(), Mock(), Mock()
        page.locator.side_effect = [email, password_field, button]
        with requests.Session() as session:
            result = m.log_in(
                page, session, user='test-user', password='test-password', attempts=1
            )
            self.assertIs(result, session)
            self.assertEqual(session.cookies['auth-token-accountancy'], 'token')
        email.fill.assert_called_once_with('test-user', timeout=30000)
        password_field.fill.assert_called_once_with('test-password', timeout=30000)
        button.click.assert_called_once_with(timeout=30000)
        page.wait_for_url.assert_called_once()
        page.reload.assert_not_called()

    @patch.object(m, 'sleep')
    def test_login_retry_preserves_configured_password(self, sleep_mock):
        page = Mock()
        page.url = 'https://accountancy.contaazul.com/login'
        page.context.cookies.return_value = []
        email, password_field, button = Mock(), Mock(), Mock()
        button.click.side_effect = [RuntimeError('Temporary submission failure'), None]
        page.locator.side_effect = [
            email,
            password_field,
            button,
            email,
            password_field,
            button,
        ]
        with patch.object(m, 'conta_azul_mais_pass', 'configured-test-password'):
            with requests.Session() as session:
                m.log_in(page, session, user='test-user', attempts=2, interval=3)
        self.assertEqual(password_field.fill.call_count, 2)
        for call in password_field.fill.call_args_list:
            self.assertEqual(call.args, ('configured-test-password',))
        page.reload.assert_called_once_with(
            wait_until='domcontentloaded', timeout=30000
        )
        sleep_mock.assert_called_once_with(3)

    @patch.object(m, 'sleep')
    def test_login_retries_after_page_reload(self, sleep_mock):
        page = Mock()
        page.url = m.BASE_URL + '/#/inicio'
        page.context.cookies.side_effect = [
            RuntimeError('Temporary failure'),
            [{'name': 'auth-token-accountancy', 'value': 'token'}],
        ]
        with requests.Session() as session:
            self.assertIs(m.log_in(page, session, attempts=2, interval=3), session)
            self.assertEqual(session.cookies['auth-token-accountancy'], 'token')
        page.reload.assert_called_once_with(
            wait_until='domcontentloaded', timeout=30000
        )
        sleep_mock.assert_called_once_with(3)
        self.assertEqual(page.context.cookies.call_count, 2)
        page.goto.assert_called_once_with(
            m.BASE_URL, wait_until='domcontentloaded', timeout=30000
        )

    @patch.object(m, 'sleep')
    def test_login_propagates_last_failure_after_attempt_limit(self, sleep_mock):
        page = Mock()
        page.url = m.BASE_URL + '/#/inicio'
        error = RuntimeError('Persistent failure')
        page.context.cookies.side_effect = error
        with self.assertRaises(RuntimeError) as caught:
            m.log_in(page, Mock(), attempts=2, interval=3)
        self.assertIs(caught.exception, error)
        self.assertEqual(page.reload.call_count, 2)
        self.assertEqual(page.context.cookies.call_count, 2)
        sleep_mock.assert_called_once_with(3)

    @patch.object(m, 'sleep')
    def test_login_denied_does_not_retry(self, sleep_mock):
        page = Mock()
        page.url = m.BASE_URL + '/#/inicio'
        page.context.cookies.side_effect = PermissionError('Access denied')
        with self.assertRaises(PermissionError):
            m.log_in(page, Mock(), attempts=3)
        page.reload.assert_called_once_with(
            wait_until='domcontentloaded', timeout=30000
        )
        page.context.cookies.assert_called_once_with()
        sleep_mock.assert_not_called()

    def test_async_job_keeps_loop_responsive_and_forwards_parameters(self):
        async def scenario():
            started = threading.Event()
            release = threading.Event()
            main_thread = threading.get_ident()

            def work(*args, **kwargs):
                self.assertNotEqual(threading.get_ident(), main_thread)
                self.assertEqual(args[0], 'customers')
                self.assertEqual(kwargs['timeout'], 7)
                started.set()
                if not release.wait(5):
                    raise TimeoutError('The event loop was blocked.')
                return {'status': 1}

            with patch.object(m, 'run_job', side_effect=work):
                task = asyncio.create_task(m.run_async_customers(timeout=7))
                try:
                    async with asyncio.timeout(4):
                        while not started.is_set():
                            await asyncio.sleep(0.001)
                finally:
                    release.set()
                self.assertEqual(await task, {'status': 1})

        asyncio.run(scenario())

    def test_concurrent_collections_serialize_shared_session(self):
        entered = threading.Event()
        release = threading.Event()
        second_started = threading.Event()
        order = []

        def access(session, customer, **options):
            order.append(customer['relationId'])
            if customer['relationId'] == 1:
                entered.set()
                if not release.wait(4):
                    raise TimeoutError('Lock test exceeded its deadline.')

        def run_second():
            second_started.set()
            return m.collect_report(
                'customers',
                session=Mock(),
                customers=[{'relationId': 2, 'description': 'B'}],
            )

        with (
            patch.object(m, 'access_customer_account', side_effect=access),
            patch.object(m, 'export_report', return_value=b''),
            patch.object(m, 'transform_data', return_value=pl.DataFrame({'a': [1]})),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(
                m.collect_report,
                'customers',
                session=Mock(),
                customers=[{'relationId': 1, 'description': 'A'}],
            )
            self.assertTrue(entered.wait(3))
            second = pool.submit(run_second)
            try:
                self.assertTrue(second_started.wait(3))
                self.assertEqual(order, [1])
            finally:
                release.set()
            first.result(timeout=4)
            second.result(timeout=4)
            self.assertEqual(order, [1, 2])


if __name__ == '__main__':
    unittest.main()
