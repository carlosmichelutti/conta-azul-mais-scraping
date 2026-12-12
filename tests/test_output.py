import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import polars as pl
from sqlalchemy import (
    Column,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    event,
    select,
)

from tests._support import m


class TestLocalOutput(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_job_defaults_to_local_csv_and_reports_output_path(self):
        data = pl.DataFrame({'customer_id': [1], 'customer_name': ['EXAMPLE']})
        with (
            patch.object(m, 'collect_report', return_value=data),
            patch.object(m, 'create_engine') as database,
        ):
            result = m.run_job('customers', output_dir=self.root)
        database.assert_not_called()
        self.assertEqual(result['status'], 1)
        self.assertEqual(result['rows'], 1)
        self.assertEqual(pl.read_csv(result['output']).to_dicts(), data.to_dicts())

    def test_failed_collection_does_not_write_output(self):
        with (
            patch.object(
                m, 'collect_report', side_effect=RuntimeError('collection failed')
            ),
            patch.object(m, 'save_report') as save,
        ):
            result = m.run_job('customers', output_dir=self.root, job_attempts=1)
        self.assertEqual(result['status'], 0)
        save.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_empty_and_repeated_exports_keep_headers_and_unique_paths(self):
        data = pl.DataFrame(
            schema={'customer_id': pl.Int64, 'customer_name': pl.String}
        )
        paths = [m.save_report(data, 'report', output_dir=self.root) for _ in range(2)]
        self.assertNotEqual(*paths)
        self.assertEqual(pl.read_csv(paths[0]).columns, data.columns)
        self.assertEqual(pl.read_csv(paths[0]).height, 0)

    def test_failed_publish_removes_partial_csv(self):
        with patch.object(Path, 'replace', side_effect=OSError('disk failure')):
            with self.assertRaises(OSError):
                m.save_report(
                    pl.DataFrame({'id': [1]}),
                    'report',
                    output_dir=self.root,
                    attempts=1,
                )
        self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_table_name_cannot_escape_output_directory(self):
        with self.assertRaises(ValueError):
            m.save_report(pl.DataFrame(), '../outside', output_dir=self.root)
        self.assertEqual(list(self.root.iterdir()), [])


class TestSQLRefresh(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.url = f'sqlite:///{Path(directory.name) / "database.sqlite"}'
        self.engine = create_engine(self.url)
        self.addCleanup(self.engine.dispose)
        self.table = Table(
            'report',
            MetaData(),
            Column('id', Integer, primary_key=True),
            Column('name', String),
            Column('value', Float),
            Column('date', DateTime),
        )
        self.table.metadata.create_all(self.engine)
        with self.engine.begin() as connection:
            connection.execute(
                self.table.insert(), {'id': -1, 'name': 'Previous output'}
            )

    def read_rows(self):
        with self.engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(self.table).order_by(self.table.c.id)
                ).mappings()
            ]

    def test_refresh_preserves_nulls_dates_values_and_batches(self):
        batches = []

        def record_batch(
            connection, cursor, statement, parameters, context, executemany
        ):
            if statement.startswith('INSERT INTO'):
                batches.append(len(parameters) if executemany else 1)

        event.listen(self.engine, 'before_cursor_execute', record_batch)
        data = pl.DataFrame(
            {
                'id': range(25_001),
                'name': [None] * 25_001,
                'value': [1.25] * 25_001,
                'date': [datetime(2026, 12, 1)] * 25_001,
            }
        )
        with patch.object(m, 'create_engine', return_value=self.engine):
            m.save_report(data, 'report', self.url)
        self.assertEqual(batches, [10_000, 10_000, 5_001])
        self.assertEqual(self.read_rows(), data.to_dicts())

    def test_second_batch_failure_restores_previous_output(self):
        calls = []

        def fail_second_batch(
            connection, cursor, statement, parameters, context, executemany
        ):
            if statement.startswith('INSERT INTO'):
                calls.append(statement)
                if len(calls) == 2:
                    raise RuntimeError('second batch failed')

        event.listen(self.engine, 'before_cursor_execute', fail_second_batch)
        with patch.object(m, 'create_engine', return_value=self.engine):
            with self.assertRaises(RuntimeError):
                m.save_report(
                    pl.DataFrame({'id': range(10_001)}), 'report', self.url, attempts=1
                )
        self.assertEqual([row['id'] for row in self.read_rows()], [-1])

    def test_retry_does_not_duplicate_rows(self):
        calls = []

        def fail_once(connection, cursor, statement, parameters, context, executemany):
            if statement.startswith('INSERT INTO'):
                calls.append(statement)
                if len(calls) == 2:
                    raise RuntimeError('transient failure')

        event.listen(self.engine, 'before_cursor_execute', fail_once)
        with patch.object(m, 'create_engine', return_value=self.engine):
            m.save_report(
                pl.DataFrame({'id': range(10_001)}),
                'report',
                self.url,
                attempts=2,
                interval=0,
            )
        self.assertEqual(len(self.read_rows()), 10_001)

    def test_schema_failure_preserves_previous_output(self):
        with patch.object(m, 'create_engine', return_value=self.engine):
            with self.assertRaisesRegex(ValueError, 'Columns missing'):
                m.save_report(pl.DataFrame({'unknown': [1]}), 'report', self.url)
        self.assertEqual([row['id'] for row in self.read_rows()], [-1])

    def test_empty_refresh_removes_previous_rows(self):
        with patch.object(m, 'create_engine', return_value=self.engine):
            m.save_report(pl.DataFrame(schema={'id': pl.Int64}), 'report', self.url)
        self.assertEqual(self.read_rows(), [])

    def test_database_failures_do_not_log_connection_details(self):
        with (
            patch.object(
                m,
                'create_engine',
                side_effect=RuntimeError('private connection details'),
            ),
            patch.object(m, 'log_message') as log,
        ):
            with self.assertRaises(RuntimeError):
                m.save_report(pl.DataFrame({'id': [1]}), 'report', self.url, attempts=1)
        self.assertNotIn('private connection details', str(log.call_args_list))


if __name__ == '__main__':
    unittest.main()
