# Conta Azul Mais Scraper

A standalone Python scraper for Conta Azul Mais. It authenticates through a
persistent Playwright Chromium profile, collects customer reports with Requests,
and transforms them with Polars. Credentials and configuration stay on your machine.

## Setup

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/) and access to
the relevant reports in your own Conta Azul Mais account. The project supports
Python 3.12 or newer and selects Python 3.13 through `.python-version`.
From the cloned repository, run:

```powershell
uv sync --locked
uv run playwright install chromium
Copy-Item .env.example .env
```

`uv sync` creates and manages `.venv`, installs Python when needed, and includes
development dependencies by default. For a runtime-only environment, use
`uv sync --locked --no-dev` and `uv run --no-dev` for subsequent commands.
Commit `pyproject.toml`, `uv.lock` and `.python-version` to keep installations
reproducible. The dependency declarations live in `pyproject.toml`; `uv.lock`
records their resolved versions. Update dependencies with `uv add <package>`,
add development tools with `uv add --dev <package>`, and remove them with
`uv remove <package>`. To update the locked versions deliberately, use
`uv lock --upgrade` and verify the project afterward.

Edit `.env` and set `CONTA_AZUL_MAIS_USER` and `CONTA_AZUL_MAIS_PASS`. Environment
variables already set in the process take precedence over `.env` values.
The file is loaded from the project directory, independently of the working directory.

If Chromium fails to start because its executable is missing, run
`uv run playwright install chromium` again. When using a custom browser cache,
set `PLAYWRIGHT_BROWSERS_PATH` to the same directory when installing and running.

## Run locally

```powershell
uv run python conta_azul_mais_scripts.py --reports customers
uv run python conta_azul_mais_scripts.py --reports customers cash_flow
uv run python conta_azul_mais_scripts.py --reports customers cash_flow --table customers=customer_archive --table cash_flow=monthly_cash_flow
uv run python conta_azul_mais_scripts.py --reports income_statement --report-id income_statement=YOUR_REPORT_ID
uv run python conta_azul_mais_scripts.py --reports all --report-id detailed_service_report=YOUR_SERVICE_REPORT_ID --report-id income_statement=YOUR_INCOME_STATEMENT_ID
uv run python conta_azul_mais_scripts.py --help
```

`--reports` selects the collections. `--report` is an alias, and repeated
report selections are deduplicated. The two generated reports,
`detailed_service_report` and `income_statement`, require their own
`--report-id REPORT=ID` when selected explicitly or through `--reports all`.
Use the identifiers from your account's report-generation requests. Python
callers can pass `config={'request': {'report_id': 'YOUR_REPORT_ID'}}` or
override the full request URL.

Without `--reports`, the script runs the five direct exports and any generated
report supplied with `--report-id`. Use `--table REPORT=TABLE` to set a SQL
destination or processed CSV filename prefix per report. Omitting `--table`
uses the report's default name. The browser opens visibly by
default so you can complete any account authentication steps. A failed job gives
the CLI a nonzero exit status, and the shared HTTP session is closed on exit.

Available report keys:

| Key | Report |
| --- | --- |
| `detailed_service_report` | Detailed services provided |
| `financial_transactions` | Financial transactions |
| `accounts_receivable` | Accounts receivable |
| `cash_flow` | Cash flow |
| `accounts_payable` | Accounts payable |
| `customers` | Customer registrations |
| `income_statement` | Income statement |

Original responses are archived under
`downloads/conta_azul_mais/YYYY-MM-DD/<report>/` before transformation.
Processed reports are written as CSV files under
`downloads/conta_azul_mais/processed/`. Filenames are unique across runs. Change
the processed output location with `--output-dir`.

The persistent browser profile lives in `.local/conta_azul_mais/chrome/`.
`.env`, its local variants, browser profiles, downloads and log files are ignored
by Git. Only the blank `.env.example` template is intended for version control.
Execution logs go to the local console; no external job logging service is used.

## Python usage

```python
from datetime import datetime
from conta_azul_mais_scripts import collect_report, close_session, run_job

try:
    result = run_job('customers')  # Local CSV output by default.
    print(result['status'], result['rows'], result['output'])

    # Only reports with configured date fields accept these arguments directly.
    cash_flow = collect_report(
        'cash_flow', datetime(2026, 1, 1), datetime(2026, 12, 31)
    )
finally:
    close_session()
```

`run_async_job(report_type, **options)` and report-specific wrappers such as
`run_async_customers()` execute jobs in a worker thread. Collection methods
accept request, browser, login, retry, pagination and archive options. Use the
`config` mapping to override report endpoints, filters, source columns or readers.
Requests that switch customer accounts are serialized to protect the shared session.

Function names, parameters, internal configuration keys, normalized output columns,
CLI options, logs, docstrings and tests use English. The Conta Azul product name,
Portuguese export headers, Brazilian date/currency formats, browser locale and API
routes remain as required by the upstream service.

## Optional SQL output

Set `DATABASE_URL` in `.env` for CLI runs, or pass `database_url` to `run_job` or
`save_report` in Python. Add the appropriate SQLAlchemy driver for your database
with `uv add <driver-package>`.
The destination table must already exist and accept the normalized English columns.
The table name defaults to `conta_azul_mais_<report_key>` and can be overridden in
`config['table']`.

SQL output replaces all rows in the selected table. Schema validation, deletion
and batched inserts run in one transaction; failures roll back the refresh on
transactional databases. Raw response archives are still kept locally. Without a
database URL, SQL output is disabled and processed CSV files are saved instead.

## Tests

```powershell
uv sync --locked
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

Python strings use single quotes, with double quotes for docstrings and for
strings nested inside single-quoted strings. Ruff's formatting preferences are
configured in `pyproject.toml`. Apply formatting with `uv run ruff format .`.

The default tests use synthetic data and mocked requests, plus local SQLite
transactions. They do not contact Conta Azul. To include real Chromium tests
against a local mocked page after installing Chromium:

```powershell
$env:SCRAPER_TEST_BROWSER = '1'
uv run pytest -q tests/test_browser.py
```

Live collection depends on the account permissions and current Conta Azul
web interface and internal report endpoints.

