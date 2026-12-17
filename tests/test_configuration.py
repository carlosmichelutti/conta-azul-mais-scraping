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

    def test_generation_url_override_does_not_mutate_catalog(self):
        original_url = m.REPORTS['detailed_service_report']['request']['url']
        config = m.get_config(
            'detailed_service_report', {'request': {'url': '/reports/example'}}
        )
        self.assertEqual(config['request']['url'], '/reports/example')
        self.assertEqual(
            m.get_config('detailed_service_report')['request']['url'], original_url
        )


if __name__ == '__main__':
    unittest.main()
