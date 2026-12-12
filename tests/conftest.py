import pytest


@pytest.fixture(autouse=True)
def report_identifiers(monkeypatch):
    monkeypatch.setenv('CONTA_AZUL_SERVICE_REPORT_ID', 'test-service-report')
    monkeypatch.setenv('CONTA_AZUL_INCOME_STATEMENT_REPORT_ID', 'test-income-statement')
    monkeypatch.delenv('DATABASE_URL', raising=False)
