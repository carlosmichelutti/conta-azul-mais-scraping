import ast
import io
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import polars as pl
import requests
import xlsxwriter

from tests._support import m


CUSTOMER = {'relationId': 123, 'description': '  Test customer  '}


def make_excel(columns, rows):
    file = io.BytesIO()
    with xlsxwriter.Workbook(file, {'in_memory': True}) as workbook:
        worksheet = workbook.add_worksheet()
        worksheet.write_row(0, 0, columns)
        for index, row in enumerate(rows, start=1):
            for column, value in enumerate(row):
                if isinstance(value, datetime):
                    format = workbook.add_format({'num_format': 'dd/mm/yyyy'})
                    worksheet.write_datetime(index, column, value, format)
                elif value is not None:
                    worksheet.write(index, column, value)
    return file.getvalue()


def json_response(content):
    response = requests.Response()
    response.status_code = 200
    response._content = content
    return response


class TestPolarsTransformations(unittest.TestCase):
    def test_every_report_has_its_own_transformer(self):
        self.assertEqual(set(m.TRANSFORMERS), set(m.REPORTS))
        self.assertEqual(len(set(m.TRANSFORMERS.values())), len(m.REPORTS))
        for report_type, transform in m.TRANSFORMERS.items():
            self.assertEqual(transform.__name__, f'transform_{report_type}')

    def test_scraper_does_not_use_pandas_conversions(self):
        tree = ast.parse(Path(m.__file__).read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertFalse(any(alias.name == 'pandas' for alias in node.names))
            if isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or '').startswith('pandas'))
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, ('to_pandas', 'to_sql', 'write_database'))

    def test_empty_csv_with_header_preserves_schema(self):
        data = m.transform_customers(b'Nome;DataCriacao\n', CUSTOMER)
        self.assertEqual(data.height, 0)
        self.assertEqual(data.columns, list(m.REPORTS['customers']['columns'].values()))

    def test_excel_preserves_native_dates_and_filters_missing_due_dates(self):
        content = make_excel(
            [
                'Data de vencimento',
                'Nome do fornecedor',
                'Identificador do fornecedor',
                'Data prevista',
            ],
            [
                [datetime(2026, 12, 6), '  Supplier  ', 7, datetime(2026, 12, 8)],
                [None, 'Skip', None, None],
            ],
        )
        data = m.transform_accounts_payable(content, CUSTOMER)
        self.assertEqual(data.height, 1)
        row = data.row(0, named=True)
        self.assertEqual(row['due_date'], datetime(2026, 12, 6))
        self.assertEqual(row['expected_date'], datetime(2026, 12, 8))
        self.assertEqual(row['supplier_name'], 'SUPPLIER')
        self.assertEqual(row['supplier_identifier'], 7)

    def test_cash_flow_handles_latin1_currency_and_nulls(self):
        content = 'Data;Recebimentos (R$);Pagamentos (R$)\n06/12/2026;R$ 1.234,56;-25,70\n07/12/2026;;\n'.encode(
            'latin-1'
        )
        data = m.transform_cash_flow(content, CUSTOMER)
        self.assertEqual(data['receipts'].to_list(), [1234.56, 0.0])
        self.assertEqual(data['payments'].to_list(), [-25.7, 0.0])
        self.assertEqual(data['outgoing_transfer'].to_list(), [0.0, 0.0])
        self.assertEqual(
            data['customer_name'].to_list(), ['TEST CUSTOMER', 'TEST CUSTOMER']
        )


class TestRawArchive(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.timestamp = datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)

    def test_csv_preserves_exact_bytes_columns_and_encoding(self):
        content = b'Nome;Observa\xe7\xf5es\r\nCliente;  text original  \r\n'
        file = m.save_raw_file(
            content,
            'customers',
            CUSTOMER,
            format='csv',
            downloads_dir=self.root,
            collected_at=self.timestamp,
        )
        self.assertEqual(file.parent, self.root / '2026-12-06' / 'customers')
        self.assertEqual(file.suffix, '.csv')
        self.assertEqual(file.read_bytes(), content)
        self.assertFalse(list(self.root.rglob('*.part')))

    def test_excel_preserves_original_workbook(self):
        content = make_excel(
            ['Original name', 'Original value'], [['Customer', 123.45]]
        )
        file = m.save_raw_file(
            content,
            'accounts_payable',
            CUSTOMER,
            format='excel',
            downloads_dir=self.root,
        )
        self.assertEqual(file.suffix, '.xlsx')
        self.assertEqual(file.read_bytes(), content)
        self.assertEqual(
            pl.read_excel(file).columns, ['Original name', 'Original value']
        )

    def test_detects_original_xls_extension(self):
        content = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1original-file'
        file = m.save_raw_file(
            content,
            'accounts_receivable',
            CUSTOMER,
            format='excel',
            downloads_dir=self.root,
        )
        self.assertEqual(file.suffix, '.xls')
        self.assertEqual(file.read_bytes(), content)

    def test_reruns_and_customers_do_not_overwrite_files(self):
        files = [
            m.save_raw_file(
                content,
                'income_statement',
                customer,
                format='csv',
                downloads_dir=self.root,
                collected_at=self.timestamp,
            )
            for content, customer in (
                (b'first', CUSTOMER),
                (b'second', CUSTOMER),
                (b'third', {'relationId': 456, 'description': 'Other customer'}),
            )
        ]
        self.assertEqual(len(set(files)), 3)
        self.assertEqual(
            [file.read_bytes() for file in files], [b'first', b'second', b'third']
        )

    def test_report_remains_archived_when_transformation_fails(self):
        content = b'Nome;DataCriacao\nCliente;invalid-date\n'
        with (
            patch.object(m, 'access_customer_account'),
            patch.object(m, 'export_report', return_value=content),
        ):
            with self.assertRaises(pl.exceptions.InvalidOperationError):
                m.collect_report(
                    'customers',
                    session=Mock(),
                    customers=[CUSTOMER],
                    downloads_dir=self.root,
                )
        files = list(self.root.rglob('*.csv'))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), content)

    def test_generation_archives_original_csv_before_transformation(self):
        content = b'competenceDate,negotiatorName\n2026-12-06,Cliente\n'
        with (
            patch.object(m, 'access_customer_account'),
            patch.object(m, 'request_report_generation', return_value='process'),
            patch.object(
                m, 'poll_report_generation', return_value='https://download/file'
            ),
            patch.object(m, 'download_report', return_value=content),
        ):
            result = m.collect_report(
                'income_statement',
                config={'request': {'report_id': 'test-income-statement'}},
                session=Mock(),
                customers=[CUSTOMER],
                downloads_dir=self.root,
            )
        self.assertIsInstance(result, pl.DataFrame)
        self.assertEqual(result.height, 1)
        self.assertEqual(next(self.root.rglob('*.csv')).read_bytes(), content)
        self.assertIn('accrual_date', result.columns)

    def test_pagination_archives_each_json_response_without_reformatting(self):
        pages = [
            b'{ "totalItems": 2, "items": [{ "id": "a", "customer": {"name": "A"} }] }',
            b'{\n"totalItems": 2, "items": [{"id": "b", "customer": {"id": 2}}]\n}',
        ]
        session = Mock()
        session.request.side_effect = [json_response(page) for page in pages]
        data = m.collect_paginated_data(
            session,
            '/reports',
            report_type='customers',
            customer=CUSTOMER,
            downloads_dir=self.root,
            page_size=1,
        )
        files = sorted(
            self.root.rglob('*.json'), key=lambda path: path.name.split('_page_')[-1]
        )
        self.assertEqual([file.read_bytes() for file in files], pages)
        self.assertEqual(len(data), 2)
        self.assertEqual(
            [record['customer'] for record in data], [{'name': 'A'}, {'id': 2}]
        )
        self.assertEqual(session.request.call_count, 2)

    def test_unknown_report_cannot_write_outside_archive_root(self):
        with self.assertRaises(ValueError):
            m.save_raw_file(
                b'content',
                '../outside',
                CUSTOMER,
                format='csv',
                downloads_dir=self.root,
            )
        self.assertEqual(list(self.root.iterdir()), [])

    def test_write_failure_removes_partial_file(self):
        with patch.object(Path, 'replace', side_effect=OSError('Simulated failure')):
            with self.assertRaises(OSError):
                m.save_raw_file(
                    b'content',
                    'customers',
                    CUSTOMER,
                    format='csv',
                    downloads_dir=self.root,
                )
        self.assertFalse(list(self.root.rglob('*.part')))
        self.assertFalse(list(self.root.rglob('*.csv')))


if __name__ == '__main__':
    unittest.main()
