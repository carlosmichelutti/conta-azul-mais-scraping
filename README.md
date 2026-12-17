# Conta Azul Mais Report Scraper

This project collects seven reports from the companies linked to an accounting firm's Conta Azul Mais account. To run it, use an account with permission to access those companies and export the reports you need.

Playwright opens Chromium to sign in to the portal. The scraper transfers the session cookies to Requests, calls Conta Azul services for each company, and archives the original files. Polars standardizes the data and combines the results of each report into a local CSV. You can also write the processed data to a SQL database.

## Table of contents

- [Installation and credentials](#installation-and-credentials)
- [Running the scraper](#running-the-scraper)
- [Authentication and HTTP session](#authentication-and-http-session)
- [Project structure and generated files](#project-structure-and-generated-files)
- [Report catalog](#report-catalog)
- [Python usage](#python-usage)
- [Optional SQL output](#optional-sql-output)
- [Logs and troubleshooting](#logs-and-troubleshooting)
- [Tests](#tests)

## Installation and credentials

### 1. Install uv

On Windows, run this command in PowerShell with WinGet available. [Official uv installation guide](https://docs.astral.sh/uv/getting-started/installation/).

```powershell
winget install --id astral-sh.uv --exact
```

Open a new terminal and confirm the installation with `uv --version`. The project supports Python **3.12 or later** and uses **3.13** by default, as specified in `.python-version`. uv can download that version automatically.

### 2. Set up the environment and browser

Run the commands below from the cloned repository root, where `pyproject.toml` and `uv.lock` are located. uv creates `.venv/` and installs the versions pinned in the lockfile, including the development tools. The second command installs the Chromium binary. [Syncing with uv](https://docs.astral.sh/uv/concepts/projects/sync/) · [Installing browsers with Playwright](https://playwright.dev/python/docs/browsers#install-browsers).

```powershell
uv sync --locked
uv run --locked playwright install chromium
```

### 3. Configure the `.env` file

On first setup, copy `.env.example` and open the new file in an editor. If you already have a `.env`, edit the existing file.

```powershell
Copy-Item .env.example .env
notepad .env
```

Replace the example values with the email address and password for your Conta Azul Mais account.

```dotenv
CONTA_AZUL_MAIS_USER=your-email@example.com
CONTA_AZUL_MAIS_PASS=your-password
```

| Variable | Purpose |
| --- | --- |
| `CONTA_AZUL_MAIS_USER` | Email address used when the portal prompts you to sign in. |
| `CONTA_AZUL_MAIS_PASS` | Password for that account. |
| `CHROMIUM_PATH` | Optional path to a different Chromium executable. Leave it blank to use the Chromium binary installed by Playwright. |
| `DATABASE_URL` | Optional SQLAlchemy URL for the CLI. Leave it blank to generate local CSV files. |

The script loads the `.env` file next to `_load_env.py`, even when launched from another directory. Environment variables already set in the process take precedence. Git ignores `.env` and its local variants. Keep credentials out of commits and use placeholder values in `.env.example`.

## Running the scraper

Run the scraper from the repository root. Start with `customers` on your first run to verify your sign-in, permissions, and output paths. Chromium opens in a visible window by default. Complete any verification that the portal requests in that window.

```powershell
uv run --locked python conta_azul_mais_scripts.py --reports customers
```

Select multiple reports by separating their keys with spaces, or use `all` to run the full catalog.

```powershell
uv run --locked python conta_azul_mais_scripts.py --reports customers cash_flow
uv run --locked python conta_azul_mais_scripts.py --reports all
uv run --locked python conta_azul_mais_scripts.py --help
```

Running the script without arguments also collects all seven reports in sequence. `--report` is an alias for `--reports`, and the CLI runs each selected key once. If a job fails after exhausting its attempts, the CLI continues with the other selected reports and exits with status code `1`. It closes the shared HTTP session at the end. In PowerShell, check the exit code with `$LASTEXITCODE`.

| Option | Purpose |
| --- | --- |
| `--timeout SECONDS` | Timeout for HTTP requests and session validation. Defaults to 90 seconds. |
| `--generation-timeout SECONDS` | Time allowed for polling reports that Conta Azul generates in the background. Defaults to 300 seconds. |
| `--output-dir PATH` | Changes the directory for processed CSV files. Raw files still go to the default archive. |
| `--table REPORT=TABLE` | Sets the processed CSV filename prefix or the SQL destination for a selected report. Use it once per report. Use ASCII letters, digits, and underscores, starting with a letter or underscore. |
| `--database-url URL` | Overrides the database URL for this run. To keep the URL out of your command history, set `DATABASE_URL` in `.env`. |

The catalog below describes the default scope. To change dates, filters, or the companies included in a report, use the [Python interface](#python-usage).

## Authentication and HTTP session

1. Playwright opens `https://mais.contaazul.com` with a persistent browser profile. If the profile is already signed in and the portal reaches `/#/inicio`, the scraper reuses that login. If the form appears, the scraper fills in the credentials and waits for the portal to reach its home page.
2. The scraper copies the cookies from the browser context to a `requests.Session`. It preserves each cookie's name, value, domain, path, expiration, `Secure` flag, and `HttpOnly` and `SameSite` metadata. The browser closes and its profile stays on disk for the next run. The HTTP session holds the cookies in memory. Browser local storage stays in the profile.
3. The scraper validates the HTTP session with `GET /accountancy/rest/logged/user` on `https://services.contaazul.com`, with redirects disabled. HTTP 200 confirms the login. Each report validates the shared session before reusing it during the same run. If validation fails, the scraper opens the browser to sign in again.
4. The scraper lists the companies linked to the accounting firm with `GET /camais-acc-customers/v1/customers`. The request sends the value of the `auth-token-accountancy` cookie in the `Accountancy-Token` header. The default filters are `orderBy=DESCRIPTION`, `purchaseType=ALL`, `onlyRenewalScheduleKeysOff=false`, and `account_status=ACTIVE`. Pagination starts at `page=0` with `pageSize=1000` and stops when a page contains fewer records than requested.
5. For each company, the scraper sends `POST /accountancy/rest/relation/{relationId}/login` with `isCaMaisPlan=false` and uses the returned token in the `X-Authorization` header to request that company's reports. It removes this header and the `redirect_token` cookie before switching companies, validating the session, or listing the firm's linked companies. When the service returns a download URL for a generated report, the scraper downloads it in a separate session without the company cookies or token.

The scraper switches companies one at a time within a process because each switch changes the authorization on the shared session. Use separate browser profiles for simultaneous runs. When switching accounts in `.env`, start with a fresh profile so the portal prompts you to sign in to the new account. You can rename the `chrome/` directory while the browser is closed or choose a different profile in Python with `browser_options={'user_data_dir': 'path/to/profile'}`.

## Project structure and generated files

| Path | Purpose |
| --- | --- |
| [conta_azul_mais_scripts.py](conta_azul_mais_scripts.py) | CLI, `REPORTS` catalog, authentication, requests, raw archive, transformations, and output destinations. |
| [_load_env.py](_load_env.py) · [.env.example](.env.example) | Environment variable loading and configuration template tracked in Git. |
| [_logging.py](_logging.py) | Logs with São Paulo timestamps, report context, and optional file output. |
| [pyproject.toml](pyproject.toml) · [uv.lock](uv.lock) · [.python-version](.python-version) | Dependencies, resolved versions, development tools, and the default Python version. |
| [tests/](tests/) | Tests for configuration, the CLI, the browser, HTTP, transformations, files, logs, and SQL output. |
| `.venv/` | Local Python environment created by uv. |
| `.local/conta_azul_mais/chrome/` | Persistent browser profile created when Chromium first opens. It may contain an authenticated session. |
| `downloads/conta_azul_mais/` | Raw archive organized by date and report, plus the default processed output in `processed/`. |
| `logs/` | Optional directory created when you configure a log file at this location. |
| `__pycache__/` · `.pytest_cache/` · `.ruff_cache/` | Local caches for Python, pytest, and Ruff. |

The directories are created as needed. Git ignores the output files, browser profile, and `*.log` files in their default locations.

```text
downloads/conta_azul_mais/
├── YYYY-MM-DD/
│   ├── detailed_service_report/    # Detailed services report CSV
│   ├── financial_transactions/     # Financial transactions Excel file
│   ├── accounts_receivable/        # Accounts receivable Excel file
│   ├── accounts_payable/           # Accounts payable Excel file
│   ├── income_statement/           # Income statement CSV
│   ├── cash_flow/                  # Cash flow CSV
│   └── customers/                  # Customer records CSV
└── processed/                      # One consolidated CSV per completed report
```

The scraper saves the original response bytes **before processing**. The daily directory uses the date when collection started in `America/Sao_Paulo`. Each raw filename includes the company identifier, a sanitized company name, a timestamp, and a unique suffix. Excel files use the `.xlsx` or `.xls` extension when the scraper recognizes the corresponding file signature.

The processed CSV combines records from all companies queried for that report. The terminal logs the paths of the raw and processed files. Rerunning a report generates new filenames and preserves earlier files. Use `downloads_dir` in Python to change the archive root and `--output-dir` to move the processed CSV files. A collection or transformation failure can leave raw files on disk for troubleshooting.

## Report catalog

Use the key in each section with `--reports`. When the scraper sends no date bounds, the reporting period depends on what Conta Azul makes available to the account.

The scraper adds `customer_id` and `customer_name` using the identifier and name of the **company linked to the accounting firm**. Buyer and supplier details have their own report fields. Polars keeps the columns in the order defined in the catalog, renames headers to English, and fills missing source columns with null values. If the catalog marks a field as required, the scraper drops rows with null values in that field before converting values. It trims whitespace from both ends of the names specified below and converts them to uppercase. This rule applies to `customer_name` in every report.

### Detailed report of services provided

**Key** `detailed_service_report`

- **Source and filters.** `GET /contaazul-reports/v1/reports/generation/sales/8e24dd33-19b7-4f35-9176-012ac0869229`. Sends `date_filter_type=negotiationEmission` to use the sale issue date, with no explicit date bounds in the catalog. The scraper keeps the item types returned by Conta Azul.
- **Processing.** Waits for generation and downloads a comma-separated CSV. Drops rows with a null `sale_number` and parses `sale_date` as `YYYY-MM-DD`. Keeps sale and buyer details, Brazilian tax IDs (CPF/CNPJ), the invoice or provisional service receipt (RPS), the product or service, the salesperson, and amounts. Monetary values follow the CSV reader's parsing rules.

### Financial transactions

**Key** `financial_transactions`

- **Source and filters.** `POST /finance-pro-reports/v1/financial-statement-view/export`. Sends `quickFilter="ALL"` with null values for `search`, `dateFrom`, and `dateTo`.
- **Processing.** Reads the Excel file with Calamine and drops rows with a null `transaction_date`. Converts the transaction, accrual, original due, and expected dates from `DD/MM/YYYY` strings or native Excel dates. Normalizes the supplier or customer name and converts the corresponding identifier to an integer, using zero when it is missing. Keeps the bank account, transaction type, amounts, balance, charges, and up to two categories.

### Accounts receivable

**Key** `accounts_receivable`

- **Source and filters.** `POST /finance-pro-reports/v1/installment-view/export`. Sends `type="REVENUE"`, `quickFilter="ALL"`, and an empty search term. `dueDateFrom` and `dueDateTo` filter by due date and default to null.
- **Processing.** Reads the Excel file and drops rows with a null `due_date`. Converts the accrual, due, expected, and last payment dates from `DD/MM/YYYY` strings or native Excel dates. Normalizes the installment customer's name and converts the identifier to an integer, using zero when it is missing. Keeps the original, received, and outstanding amounts, charges, bank account, and up to two categories and two cost centers.

### Accounts payable

**Key** `accounts_payable`

- **Source and filters.** `POST /finance-pro-reports/v1/installment-view/export`. Sends `type="EXPENSE"`, `quickFilter="ALL"`, and an empty search term. The due date bounds `dueDateFrom` and `dueDateTo` default to null.
- **Processing.** Reads the Excel file and drops rows with a null `due_date`. Converts the accrual, due, expected, and last payment dates from `DD/MM/YYYY` strings or native Excel dates. Normalizes the supplier name and converts the identifier to an integer, using zero when it is missing. Keeps the original, paid, and outstanding amounts, charges, bank account, first category, and first cost center.

### Income statement

**Key** `income_statement`

- **Source and filters.** `GET /contaazul-reports/v1/reports/generation/finance_dre/e5fb0c84-2cd9-11ef-847d-cf7c91459d4e`. Sends `date_filter_type=competenceDate` to use the accrual date, with no explicit date bounds in the catalog.
- **Processing.** Waits for generation and downloads a comma-separated UTF-8 CSV that uses a period as the decimal separator. Parses the accrual, due, and settlement dates as `YYYY-MM-DD`. Drops rows with a null `accrual_date`, including summary rows that lack one. Keeps financial event details, amounts, categories and their levels, cost center, account, recurrence, and the flag for summary rows.

### Cash flow

**Key** `cash_flow`

- **Source and filters.** `POST /finance-pro-reports/v1/daily-cash-flow/export`. Sends `startDate` and `endDate` as `YYYY-MM-DD`, defaulting to **January 1, 2020** through the current date on the machine running the scraper. Check this range on your first run because it can span several years.
- **Processing.** Reads a semicolon-separated Latin-1 CSV. Parses dates as `DD/MM/YYYY` and keeps rows with missing dates. For receipts, payments, incoming and outgoing transfers, and closing balances, it removes `R$` and thousands separators, converts the decimal comma, and fills missing values with zero.

### Customers

**Key** `customers`

- **Source and filters.** `GET /app/person-registration/v1/persons/export`. Sends `type="CUSTOMER"`, `fileType="CSV"`, `status="total"`, `search_term=""`, and the `Accept-Encoding: identity` header. Exports each company's customer records across the statuses available in the export, with no date filter. The active status filter applies to the accounting firm's list of linked companies.
- **Processing.** Reads a semicolon-separated CSV. Drops rows with a null `name`, normalizes the name, and parses the record creation date and the founding date or birthday as `DD/MM/YYYY`. Keeps legal names, document identifiers, customer codes, statuses, contact details, and addresses.

For the two reports generated in the background, the first request returns a `processId`. The scraper polls `/contaazul-reports/v1/reports/generation/result/{process_id}` and downloads the file from the returned URL once the status reaches `SUCCESS`.

## Python usage

`collect_report()` returns a Polars DataFrame and archives the raw data. `run_job()` also writes the processed result and returns `status` (`1` for success or `0` for job failure), `message`, `rows`, and `output` (the CSV path when applicable). Close the session in `finally` after running your reports.

```python
from datetime import datetime

from conta_azul_mais_scripts import close_session, collect_report, run_job

try:
    result = run_job(
        'cash_flow',
        start_date=datetime(2025, 1, 1),
        end_date=datetime(2025, 1, 31),
    )
    print(result)

    financial_transactions = collect_report(
        'financial_transactions',
        config={
            'request': {'json': {'dateFrom': '2025-01-01', 'dateTo': '2025-01-31'}},
        },
    )
    print(financial_transactions.shape)
finally:
    close_session()
```

- **Dates and filters.** In the default catalog, only `cash_flow` accepts `start_date` and `end_date` directly. For other reports, pass the parameters supported by the endpoint in `config['request']['params']` for the query string or `config['request']['json']` for the JSON body. The scraper merges your configuration with the catalog. If you also set `startDate` or `endDate` in the JSON configuration for `cash_flow`, those values take precedence in the request.
- **Companies.** Pass `customer_params={...}` to adjust the filters for the firm's list of linked companies or `customers=[...]` to select companies explicitly. Each item in `customers` needs a `relationId` and `description`.
- **Asynchronous execution.** `run_async_job(report_type, **options)` runs the job in a worker thread. The scraper still switches companies one at a time within the process.
- **Reprocessing raw files.** To process a specific export again, read it with `Path(...).read_bytes()` and call `TRANSFORMERS[report_key](file_bytes, company, get_config(report_key))`. Include the original company's `relationId` and `description`, and use any reader settings that were applied during collection. A daily directory can contain files from multiple runs with different filters. Use the logs to identify which files belong to the same run.

## Optional SQL output

To use SQL from the CLI, set `DATABASE_URL` in `.env` and install the driver for your database. In Python, pass `database_url` explicitly to `run_job()` or `save_report()`. The destination table must already exist and accept the report's normalized columns. The database account needs permission to read the schema, delete existing rows, and insert new data.

SQL output **replaces every row in the destination table**, including when the report was filtered by date or company. The scraper validates the columns before deleting rows, then runs `DELETE` and batch inserts in the same transaction. On a transactional database, an insert failure rolls back the operation. A successful report with zero rows can leave the table empty. The raw archive stays on disk.

## Logs and troubleshooting

The terminal logs use São Paulo time and show the report, company and date range when available, progress, row counts, and file paths. If you pass filters directly in `config['request']` for a report without a configured date range, the log may display `full period`. Check the caller's configuration for the actual filters.

To write logs to a file, call `configure_logging(path='logs/conta_azul_mais.log')` before running a job in Python. The UTF-8 log rotates at 10 MiB and keeps up to three backups.

| Issue | Behavior and resolution |
| --- | --- |
| Chromium is missing or its path is invalid | The job reports the error and stops retrying. Run `uv run --locked playwright install chromium` or correct `CHROMIUM_PATH`. If you use `PLAYWRIGHT_BROWSERS_PATH`, use the same value for installation and execution. |
| Chromium cannot open the profile | Close other instances using the same directory and check the folder permissions. If the profile is invalid, rename the `chrome/` directory while the browser is closed and sign in again. |
| Missing credentials, expired login, or portal timeout | Check `.env`, environment variables already set in the terminal, and any verification prompts in the browser. If the portal's login form has changed, check the selectors in `log_in()`. To allow more time for sign-in in Python, pass `login_options={'login_timeout': 180}`. The default is 100 seconds after form submission. |
| Session validation fails, HTTP 401/403, or invalid token | Verify that the account can access the company and the report. HTTP 401/403 stops the HTTP attempt with `PermissionError`. On `PermissionError`, the job closes its shared session and can sign in again on the next attempt. If you supply `session` in Python, the caller is responsible for renewing it. |
| HTTP 429, unstable network, or HTTP timeout | For most requests, the scraper waits 60 seconds between attempts after HTTP 429. Other HTTP failures use a 10-second interval. Polling for report generation has its own deadline and retry interval. If the problem persists, check network access, run fewer reports at a time, or adjust `--timeout` for slow requests. |
| Report generation is slow, fails, or returns no URL | Increase `--generation-timeout` for a slow report. The scraper polls every 30 seconds while the report is pending. `FAILED`, `FAILURE`, `ERROR`, `CANCELED`, `CANCELLED`, or a success response with no URL all end the attempt. Try exporting the same report in the portal before rerunning it. |
| The company list is empty | The scraper stops before writing any processed output. Check for active company links, verify that the account can access them, and review any custom filters. |
| Invalid CSV or Excel file, changed columns, or unexpected date format | Use the raw file path in the log to inspect the export. Compare the delimiter, encoding, headers, and date formats with `REPORTS`. Invalid date values can stop processing. Missing headers become null values and can result in zero rows if the corresponding fields are required. |
| Writing to disk fails | Check disk space and permissions in both the raw archive and processed CSV directories. The scraper logs the paths of raw files it saved before the failure. |
| SQL output fails | Check the URL, driver, permissions, table, and output column compatibility. The scraper validates the columns before running `DELETE`. If an insert fails within the transaction, fix the cause before rerunning the report. |

Standard requests and output writes default to **3 attempts**, with **10 seconds** between attempts for ordinary failures. The full job also allows up to **3 attempts**, with **20 seconds** between attempts. Each job retry restarts collection for that report and may leave additional raw files.

## Tests

With development dependencies installed, run the following commands from the repository root.

```powershell
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
```

The default suite uses mocked responses, synthetic data, and a local SQLite database. To include tests that open Chromium against a local test page, install the browser and run the commands below.

```powershell
$env:SCRAPER_TEST_BROWSER = '1'
uv run --locked pytest -q tests/test_browser.py
Remove-Item Env:SCRAPER_TEST_BROWSER
```
