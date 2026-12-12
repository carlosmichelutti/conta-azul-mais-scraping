import ast
import io
import logging
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import tempfile

from tests._support import project_logging, m


class TestLogs(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = patch.object(m, 'DOWNLOADS_DIR', Path(temporary.name))
        directory.start()
        self.addCleanup(directory.stop)
        self.output = io.StringIO()
        self.handlers = m.LOGGER.handlers[:]
        self.level = m.LOGGER.level
        m.LOGGER.handlers = []
        with patch('sys.stdout', self.output):
            m.configure_logging()

    def tearDown(self):
        for handler in m.LOGGER.handlers:
            handler.close()
        m.LOGGER.handlers = self.handlers
        m.LOGGER.setLevel(self.level)

    def test_log_format_uses_timezone_without_duplicates_or_line_breaks(self):
        timestamp = datetime(2026, 11, 24, 15, tzinfo=timezone.utc).timestamp()
        with (
            patch('logging.time.time', return_value=timestamp),
            patch('logging.time.time_ns', return_value=int(timestamp * 1_000_000_000)),
            m.logging_context('income_statement', ''),
        ):
            m.configure_logging()
            m.configure_logging()
            m.log_message(None, 'First line\ncontinuation', level=logging.WARNING)
        self.assertEqual(len(m.LOGGER.handlers), 1)
        self.assertEqual(
            self.output.getvalue(),
            '[24/11/2026 12:00:00] [Income statement] [WARNING] First line continuation\n',
        )

    def test_log_context_includes_customer_period_progress_and_cleanup(self):
        customers = [
            {'relationId': 1, 'description': 'Customer A'},
            {'relationId': 2, 'description': 'Customer B'},
        ]
        content = 'Data;Recebimentos (R$)\n24/11/2026;R$ 1.234,56\n'.encode('latin-1')
        with (
            patch.object(m, 'access_customer_account'),
            patch.object(m, 'export_report', return_value=content),
        ):
            data = m.collect_report(
                'cash_flow',
                datetime(2026, 1, 1),
                datetime(2026, 11, 24),
                session=Mock(),
                customers=customers,
            )
        text = self.output.getvalue()
        self.assertEqual(len(data), 2)
        self.assertIn(
            '[Cash flow | Customer: Customer A | 01/01/2026 to 24/11/2026]', text
        )
        self.assertIn(
            '[Cash flow | Customer: Customer B | 01/01/2026 to 24/11/2026]', text
        )
        self.assertIn('Customer 2/2 completed: 1 transformed rows.', text)
        self.assertIn('2 rows from 2 customers.', text)
        m.log_message(None, 'Outside collection.')
        self.assertIn(
            '[Conta Azul Mais] [INFO] Outside collection.', self.output.getvalue()
        )
        for row in text.splitlines():
            self.assertRegex(
                row,
                r'^\[\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\] \[.+\] \[(INFO|WARNING|ERROR)\] .+$',
            )

    def test_transformation_logs_actual_record_counts(self):
        content = b'Nome;DataCriacao\nExample;24/11/2026\n;24/11/2026\n'
        result = m.transform_data(
            content,
            {'relationId': 1, 'description': 'Customer A'},
            m.REPORTS['customers'],
        )
        self.assertEqual(len(result), 1)
        self.assertIn('2 records read.', self.output.getvalue())
        self.assertIn('1 rows processed; 1 records discarded', self.output.getvalue())

    def test_pages_log_received_and_accumulated_counts_without_extra_request(self):
        session = Mock()
        session.request.side_effect = [
            SimpleNamespace(
                status_code=200, json=lambda: {'totalItems': 4, 'items': [1, 2]}
            ),
            SimpleNamespace(
                status_code=200, json=lambda: {'totalItems': 4, 'items': [3, 4]}
            ),
        ]
        m.collect_paginated_data(session, '/sales', page_size=2)
        self.assertEqual(session.request.call_count, 2)
        self.assertIn(
            'query 1/2): 2 records received; 2/4 records accumulated.',
            self.output.getvalue(),
        )
        self.assertIn(
            'query 2/2): 2 records received; 4/4 records accumulated.',
            self.output.getvalue(),
        )

    def test_undated_collection_logs_readable_report_name_and_full_period(self):
        with (
            patch.object(m, 'access_customer_account'),
            patch.object(m, 'export_report', return_value=b'Nome;DataCriacao\n'),
        ):
            m.collect_report(
                'customers',
                session=Mock(),
                customers=[{'relationId': 1, 'description': 'Customer A'}],
            )
        text = self.output.getvalue()
        self.assertIn('[Customers | Customer: Customer A | full period]', text)
        self.assertNotIn('None', text)


class TestScriptConventions(unittest.TestCase):
    def setUp(self):
        self.source = Path(m.__file__).read_text(encoding='utf-8')
        self.tree = ast.parse(self.source)

    def test_production_functions_do_not_define_nested_functions(self):
        for function in ast.walk(self.tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            nested = [
                node.name
                for node in ast.walk(function)
                if node is not function
                and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            self.assertEqual(
                nested, [], msg=f'Nested functions in {function.name}: {nested}'
            )

    def test_docstrings_document_annotations_and_raised_exceptions(self):
        for function in ast.walk(self.tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            with self.subTest(function=function.name):
                doc = ast.get_docstring(function)
                self.assertIsNotNone(doc)
                literal = ast.get_source_segment(self.source, function.body[0])
                self.assertTrue(literal.startswith('"""\n'))
                arguments = function.args.posonlyargs + function.args.args
                if function.args.vararg:
                    arguments += [function.args.vararg]
                arguments += function.args.kwonlyargs
                if function.args.kwarg:
                    arguments += [function.args.kwarg]
                for argument in arguments:
                    annotation = ast.get_source_segment(
                        self.source, argument.annotation
                    )
                    self.assertIn(f'{argument.arg} ({annotation}): ', doc)
                return_type = ast.get_source_segment(self.source, function.returns)
                self.assertIn(f'Returns:\n    {return_type}: ', doc)

                def check(node, handler=None):
                    if node is not function and isinstance(
                        node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
                    ):
                        return
                    if isinstance(node, ast.ExceptHandler):
                        handler = node.type
                    if isinstance(node, ast.Raise):
                        report_type = (
                            node.exc.func
                            if isinstance(node.exc, ast.Call)
                            else node.exc or handler
                        )
                        types = (
                            report_type.elts
                            if isinstance(report_type, ast.Tuple)
                            else [report_type]
                        )
                        for exception in types:
                            name = ast.unparse(exception) if exception else 'Exception'
                            self.assertIn(f'{name}: ', doc)
                    for child in ast.iter_child_nodes(node):
                        check(child, handler)

                check(function)


class TestLoggingConventions(TestScriptConventions):
    def setUp(self):
        self.source = Path(project_logging.__file__).read_text(encoding='utf-8')
        self.tree = ast.parse(self.source)


if __name__ == '__main__':
    unittest.main()
