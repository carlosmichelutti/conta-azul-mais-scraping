import io
import unittest
from unittest.mock import Mock, patch

from tests._support import m


SERVICE_ID = ['--report-id', 'detailed_service_report=test-service']
INCOME_ID = ['--report-id', 'income_statement=test-income']


class TestCLI(unittest.TestCase):
    def test_reports_all_runs_catalog_in_order(self):
        with (
            patch.object(m, 'run_job', return_value={'status': 1}) as run,
            patch.object(m, 'close_session') as close,
            patch.object(m, 'log_message') as log,
        ):
            m.main(['--reports', 'all', *SERVICE_ID, *INCOME_ID])
        self.assertEqual([call.args[0] for call in run.call_args_list], list(m.REPORTS))
        log.assert_called_once()
        message = log.call_args.args[1]
        self.assertIn(f'({len(m.REPORTS)})', message)
        for report_type in m.REPORTS:
            self.assertIn(f'{m.REPORT_NAMES[report_type]} ({report_type})', message)
        close.assert_called_once_with()

    def test_space_separated_selection_logs_before_execution(self):
        events = Mock()
        with (
            patch.object(m, 'run_job', return_value={'status': 1}) as run,
            patch.object(m, 'close_session'),
            patch.object(m, 'log_message') as log,
        ):
            events.attach_mock(log, 'log')
            events.attach_mock(run, 'run')
            m.main(
                [
                    '--reports',
                    'customers',
                    'income_statement',
                    *INCOME_ID,
                    '--table',
                    'customers=customer_archive',
                    '--timeout',
                    '7',
                    '--generation-timeout',
                    '17',
                ]
            )
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            ['customers', 'income_statement'],
        )
        self.assertEqual(events.mock_calls[0][0], 'log')
        self.assertIn(
            '(2): Customers (customers); Income statement (income_statement).',
            log.call_args.args[1],
        )
        for call in run.call_args_list:
            config = (
                {'table': 'customer_archive'}
                if call.args[0] == 'customers'
                else {'request': {'report_id': 'test-income'}}
            )
            self.assertEqual(
                call.kwargs,
                {
                    'timeout': 7,
                    'generation_timeout': 17,
                    'output_dir': None,
                    'database_url': None,
                    'config': config,
                },
            )

    def test_no_selection_runs_direct_exports(self):
        with (
            patch.object(m, 'run_job', return_value={'status': 1}) as run,
            patch.object(m, 'close_session'),
            patch.object(m, 'log_message'),
        ):
            m.main([])
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [key for key, config in m.REPORTS.items() if config['mode'] == 'export'],
        )

    def test_repeated_report_option_is_supported(self):
        with (
            patch.object(m, 'run_job', return_value={'status': 1}) as run,
            patch.object(m, 'close_session'),
            patch.object(m, 'log_message'),
        ):
            m.main(
                ['--report', 'customers', '--report', 'income_statement', *INCOME_ID]
            )
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            ['customers', 'income_statement'],
        )

    def test_repeated_selections_do_not_duplicate_reports(self):
        with (
            patch.object(m, 'run_job', return_value={'status': 1}) as run,
            patch.object(m, 'close_session'),
            patch.object(m, 'log_message'),
        ):
            m.main(
                [
                    '--reports',
                    'income_statement',
                    'customers',
                    'income_statement',
                    '--reports',
                    'customers',
                    *INCOME_ID,
                ]
            )
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            ['income_statement', 'customers'],
        )

    def test_all_with_other_reports_runs_each_once(self):
        with (
            patch.object(m, 'run_job', return_value={'status': 1}) as run,
            patch.object(m, 'close_session'),
            patch.object(m, 'log_message'),
        ):
            m.main(
                [
                    '--reports',
                    'customers',
                    'all',
                    'income_statement',
                    *SERVICE_ID,
                    *INCOME_ID,
                ]
            )
        self.assertEqual([call.args[0] for call in run.call_args_list], list(m.REPORTS))

    def test_all_includes_new_catalog_entries(self):
        with (
            patch.dict(m.REPORTS, {'new_report': {}}),
            patch.object(m, 'run_job', return_value={'status': 1}) as run,
            patch.object(m, 'close_session'),
            patch.object(m, 'log_message') as log,
        ):
            m.main(['--reports', 'all', *SERVICE_ID, *INCOME_ID])
            self.assertEqual(
                [call.args[0] for call in run.call_args_list], list(m.REPORTS)
            )
        self.assertIn('new_report (new_report)', log.call_args.args[1])

    def test_invalid_or_empty_selection_does_not_run_jobs(self):
        for arguments in (
            ['--reports', 'unknown'],
            ['--reports'],
            ['--reports', 'income_statement'],
            [
                '--reports',
                'income_statement',
                '--report-id',
                'income_statement=../invalid',
            ],
            ['--reports', 'customers', '--table', 'customers=../invalid'],
        ):
            with (
                self.subTest(arguments=arguments),
                patch.object(m, 'run_job', return_value={'status': 1}) as run,
                patch.object(m, 'log_message') as log,
                patch('sys.stderr', io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as output:
                    m.main(arguments)
            self.assertEqual(output.exception.code, 2)
            run.assert_not_called()
            log.assert_not_called()

    def test_execution_failure_still_closes_session(self):
        with (
            patch.object(m, 'run_job', side_effect=RuntimeError('Simulated failure')),
            patch.object(m, 'close_session') as close,
            patch.object(m, 'log_message'),
        ):
            with self.assertRaises(RuntimeError):
                m.main(['--reports', 'customers'])
        close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
