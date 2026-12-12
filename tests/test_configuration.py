import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import _load_env
from tests._support import m, project_logging


class TestConfiguration(unittest.TestCase):
    def test_environment_file_is_resolved_from_project_directory(self):
        spec = importlib.util.spec_from_file_location(
            'environment_import_test', _load_env.__file__
        )
        module = importlib.util.module_from_spec(spec)
        with (
            patch('dotenv.load_dotenv') as load,
            patch.dict(
                os.environ,
                {
                    'CONTA_AZUL_MAIS_USER': 'test@example.test',
                    'CONTA_AZUL_MAIS_PASS': 'synthetic-password',
                },
            ),
        ):
            spec.loader.exec_module(module)
        load.assert_called_once_with(Path(_load_env.__file__).resolve().parent / '.env')
        self.assertEqual(module.conta_azul_mais_user, 'test@example.test')
        self.assertEqual(module.conta_azul_mais_pass, 'synthetic-password')

    def test_scraper_uses_local_logging_module(self):
        self.assertIs(m.log_message, project_logging.log_message)
        self.assertIs(m.LOGGER, project_logging.LOGGER)
        self.assertEqual(m.LOGGER.name, 'conta_azul_mais.scraper')
        self.assertFalse(m.LOGGER.propagate)

    def test_missing_report_identifier_has_actionable_error(self):
        with patch.dict(os.environ, {'CONTA_AZUL_SERVICE_REPORT_ID': ''}):
            with self.assertRaisesRegex(ValueError, 'CONTA_AZUL_SERVICE_REPORT_ID'):
                m.get_config('detailed_service_report')

    def test_report_identifier_is_resolved_without_mutating_catalog(self):
        with patch.dict(os.environ, {'CONTA_AZUL_SERVICE_REPORT_ID': 'example-report'}):
            config = m.get_config('detailed_service_report')
        self.assertTrue(config['request']['url'].endswith('/example-report'))
        self.assertNotIn('report_id_env', config['request'])
        self.assertIn(
            '{report_id}', m.REPORTS['detailed_service_report']['request']['url']
        )

    def test_explicit_generation_url_does_not_require_identifier(self):
        with patch.dict(os.environ, {'CONTA_AZUL_SERVICE_REPORT_ID': ''}):
            config = m.get_config(
                'detailed_service_report', {'request': {'url': '/reports/example'}}
            )
        self.assertEqual(config['request']['url'], '/reports/example')

    def test_report_identifier_cannot_change_api_path(self):
        with patch.dict(
            os.environ, {'CONTA_AZUL_SERVICE_REPORT_ID': '../another-path'}
        ):
            with self.assertRaises(ValueError):
                m.get_config('detailed_service_report')


if __name__ == '__main__':
    unittest.main()
