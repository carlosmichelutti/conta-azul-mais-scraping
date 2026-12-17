import argparse
import atexit
import asyncio
import io
import json
import logging
import os
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from copy import deepcopy
from datetime import date, datetime
from math import isnan
from numbers import Real
from pathlib import Path
from threading import RLock
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import polars as pl
import requests
from playwright.sync_api import BrowserContext, Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from sqlalchemy import MetaData, Table, create_engine


if __package__:
    from ._load_env import conta_azul_mais_pass, conta_azul_mais_user
    from ._logging import (
        LOGGER as LOGGER,
        TIMEZONE,
        configure_log_catalog,
        configure_logging as configure_logging,
        logging_context,
        describe_error,
        describe_period,
        log_query,
        log_message,
    )
else:
    from _load_env import conta_azul_mais_pass, conta_azul_mais_user
    from _logging import (
        LOGGER as LOGGER,
        TIMEZONE,
        configure_log_catalog,
        configure_logging as configure_logging,
        logging_context,
        describe_error,
        describe_period,
        log_query,
        log_message,
    )

BASE_URL = 'https://mais.contaazul.com'
API_BASE_URL = 'https://services.contaazul.com'
RESULT_URL = (
    API_BASE_URL + '/contaazul-reports/v1/reports/generation/result/{process_id}'
)
USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36'
)
_session = None
_manual_browsers: dict[BrowserContext, AbstractContextManager[BrowserContext]] = {}
_execution_lock = RLock()
DOWNLOADS_DIR = Path(__file__).resolve().parent / 'downloads' / 'conta_azul_mais'
NULL_VALUES = [
    '',
    '#N/A',
    '#N/A N/A',
    '#NA',
    '-1.#IND',
    '-1.#QNAN',
    '-NaN',
    '-nan',
    '1.#IND',
    '1.#QNAN',
    '<NA>',
    'N/A',
    'NA',
    'NULL',
    'NaN',
    'None',
    'n/a',
    'nan',
    'null',
]


REPORT_NAMES = {
    'detailed_service_report': 'Detailed service report',
    'financial_transactions': 'Financial transactions',
    'accounts_receivable': 'Accounts receivable',
    'accounts_payable': 'Accounts payable',
    'income_statement': 'Income statement',
    'cash_flow': 'Cash flow',
    'customers': 'Customers',
}


REPORTS = {
    'detailed_service_report': {
        'table': 'conta_azul_mais_detailed_service_report',
        'mode': 'generation',
        'request': {
            'method': 'GET',
            'url': '/contaazul-reports/v1/reports/generation/sales/{report_id}',
            'params': {'date_filter_type': 'negotiationEmission'},
        },
        'format': 'csv',
        'reader': {'sep': ','},
        'columns': {
            'customer_id': 'customer_id',
            'customer_name': 'customer_name',
            'negotiationNumber': 'sale_number',
            'customerRegistryName': 'customer_registered_name',
            'customerRegistryCpfCnpj': 'cpf_cnpj',
            'invoiceNumber': 'invoice_or_rps',
            'invoiceStatus': 'invoice_status',
            'negotiationEmission': 'sale_date',
            'negotiationItemName': 'product_or_service_name',
            'negotiationItemGrossValue': 'gross_value',
            'negotiationItemDiscountValue': 'sale_discount',
            'negotiationItemNetValue': 'net_value',
            'financeItemPaidValue': 'financial_net_value',
            'customerCityName': 'customer_city',
            'negotiationItemType': 'item_type',
            'negotiationType': 'negotiation_type',
            'sellerName': 'seller',
        },
        'required': ['sale_number'],
        'dates': {'sale_date': '%Y-%m-%d'},
        'text_columns': ['customer_name'],
    },
    'financial_transactions': {
        'table': 'conta_azul_mais_financial_transactions',
        'mode': 'export',
        'request': {
            'method': 'POST',
            'url': '/finance-pro-reports/v1/financial-statement-view/export',
            'json': {
                'dateFrom': None,
                'dateTo': None,
                'quickFilter': 'ALL',
                'search': None,
            },
        },
        'format': 'excel',
        'reader': {},
        'columns': {
            'customer_id': 'customer_id',
            'customer_name': 'customer_name',
            'Data movimento': 'transaction_date',
            'Identificador do fornecedor/cliente': 'supplier_or_customer_identifier',
            'Nome do fornecedor/cliente': 'supplier_or_customer_name',
            'Recorrência': 'recurrence',
            'Descrição': 'description',
            'Agendado': 'scheduled',
            'Tipo da operação': 'operation_type',
            'Conta bancária': 'bank_account',
            'Forma de pgto/recbto': 'payment_or_receipt_method',
            'Valor (R$)': 'value',
            'Saldo conta (R$)': 'account_balance',
            'Situação': 'status',
            'Valor original (R$)': 'original_value',
            'Juros (R$)': 'interest',
            'Multa (R$)': 'penalty',
            'Desconto (R$)': 'discount',
            'Taxas (R$)': 'fees',
            'Data de competência': 'accrual_date',
            'Data original de vencimento': 'original_due_date',
            'Data prevista': 'expected_date',
            'Observações': 'notes',
            'Categoria 1': 'category_1',
            'Valor na Categoria 1': 'category_1_value',
            'Categoria 2': 'category_2',
            'Valor na Categoria 2': 'category_2_value',
        },
        'required': ['transaction_date'],
        'text_columns': ['supplier_or_customer_name', 'customer_name'],
        'dates': {
            'original_due_date': '%d/%m/%Y',
            'accrual_date': '%d/%m/%Y',
            'transaction_date': '%d/%m/%Y',
            'expected_date': '%d/%m/%Y',
        },
        'integers': ['supplier_or_customer_identifier'],
    },
    'accounts_receivable': {
        'table': 'conta_azul_mais_accounts_receivable',
        'mode': 'export',
        'request': {
            'method': 'POST',
            'url': '/finance-pro-reports/v1/installment-view/export',
            'json': {
                'dueDateFrom': None,
                'dueDateTo': None,
                'quickFilter': 'ALL',
                'search': '',
                'type': 'REVENUE',
            },
        },
        'format': 'excel',
        'reader': {},
        'columns': {
            'customer_id': 'customer_id',
            'customer_name': 'customer_name',
            'Identificador do cliente': 'customer_identifier',
            'Nome do cliente': 'customer_display_name',
            'Código referência': 'reference_code',
            'Data de competência': 'accrual_date',
            'Data de vencimento': 'due_date',
            'Data prevista': 'expected_date',
            'Recorrência': 'recurrence',
            'Descrição': 'description',
            'Agendado': 'scheduled',
            'Valor original da parcela (R$)': 'original_installment_value',
            'Forma de recebimento': 'receipt_method',
            'Valor recebido da parcela (R$)': 'received_installment_value',
            'Juros realizado (R$)': 'actual_interest',
            'Multa realizado (R$)': 'actual_penalty',
            'Desconto realizado (R$)': 'actual_discount',
            'Valor total recebido da parcela (R$)': 'total_received_installment_value',
            'Valor da parcela em aberto (R$)': 'outstanding_installment_value',
            'Juros previsto (R$)': 'expected_interest',
            'Multa previsto (R$)': 'expected_penalty',
            'Desconto previsto (R$)': 'expected_discount',
            'Valor total da parcela em aberto (R$)': 'total_outstanding_installment_value',
            'Conta bancária': 'bank_account',
            'Data do último pagamento': 'last_payment_date',
            'Observações': 'notes',
            'Categoria 1': 'category_1',
            'Valor na Categoria 1': 'category_1_value',
            'Centro de Custo 1': 'cost_center_1',
            'Valor no Centro de Custo 1': 'cost_center_1_value',
            'Categoria 2': 'category_2',
            'Valor na Categoria 2': 'category_2_value',
            'Centro de Custo 2': 'cost_center_2',
            'Valor no Centro de Custo 2': 'cost_center_2_value',
        },
        'required': ['due_date'],
        'dates': {
            'last_payment_date': '%d/%m/%Y',
            'accrual_date': '%d/%m/%Y',
            'due_date': '%d/%m/%Y',
            'expected_date': '%d/%m/%Y',
        },
        'text_columns': ['customer_display_name', 'customer_name'],
        'integers': ['customer_identifier'],
    },
    'accounts_payable': {
        'table': 'conta_azul_mais_accounts_payable',
        'mode': 'export',
        'request': {
            'method': 'POST',
            'url': '/finance-pro-reports/v1/installment-view/export',
            'json': {
                'dueDateFrom': None,
                'dueDateTo': None,
                'quickFilter': 'ALL',
                'search': '',
                'type': 'EXPENSE',
            },
        },
        'format': 'excel',
        'reader': {},
        'columns': {
            'customer_id': 'customer_id',
            'customer_name': 'customer_name',
            'Identificador do fornecedor': 'supplier_identifier',
            'Nome do fornecedor': 'supplier_name',
            'Código referência': 'reference_code',
            'Data de competência': 'accrual_date',
            'Data de vencimento': 'due_date',
            'Data prevista': 'expected_date',
            'Recorrência': 'recurrence',
            'Descrição': 'description',
            'Agendado': 'scheduled',
            'Valor original da parcela (R$)': 'original_installment_value',
            'Forma de pagamento': 'payment_method',
            'Valor pago da parcela (R$)': 'paid_installment_value',
            'Juros realizado (R$)': 'actual_interest',
            'Multa realizado (R$)': 'actual_penalty',
            'Desconto realizado (R$)': 'actual_discount',
            'Valor total pago da parcela (R$)': 'total_paid_installment_value',
            'Valor da parcela em aberto (R$)': 'outstanding_installment_value',
            'Juros previsto (R$)': 'expected_interest',
            'Multa previsto (R$)': 'expected_penalty',
            'Desconto previsto (R$)': 'expected_discount',
            'Valor total da parcela em aberto (R$)': 'total_outstanding_installment_value',
            'Conta bancária': 'bank_account',
            'Data do último pagamento': 'last_payment_date',
            'Observações': 'notes',
            'Categoria 1': 'category_1',
            'Valor na Categoria 1': 'category_1_value',
            'Centro de Custo 1': 'cost_center_1',
            'Valor no Centro de Custo 1': 'cost_center_1_value',
        },
        'required': ['due_date'],
        'dates': {
            'last_payment_date': '%d/%m/%Y',
            'accrual_date': '%d/%m/%Y',
            'due_date': '%d/%m/%Y',
            'expected_date': '%d/%m/%Y',
        },
        'text_columns': ['supplier_name', 'customer_name'],
        'integers': ['supplier_identifier'],
    },
    'income_statement': {
        'table': 'conta_azul_mais_income_statement',
        'mode': 'generation',
        'request': {
            'method': 'GET',
            'url': '/contaazul-reports/v1/reports/generation/finance_dre/{report_id}',
            'params': {'date_filter_type': 'competenceDate'},
        },
        'format': 'csv',
        'reader': {'sep': ',', 'encoding': 'utf-8', 'decimal': '.'},
        'columns': {
            'customer_id': 'customer_id',
            'customer_name': 'customer_name',
            'competenceDate': 'accrual_date',
            'negotiatorName': 'negotiator_name',
            'financialEventType': 'financial_event_type',
            'origin': 'source',
            'financialEventDescription': 'financial_event_description',
            'dueDate': 'due_date',
            'installmentValue': 'installment_value',
            'absoluteInstallmentValue': 'absolute_installment_value',
            'installmentPaidValue': 'paid_installment_value',
            'costCenterName': 'cost_center_name',
            'categoryName': 'category_name',
            'categoryParentName': 'parent_category_name',
            'categoryFirstLevelName': 'first_level_category_name',
            'acquittanceDate': 'payment_date',
            'installmentFinancialAccountName': 'installment_account_name',
            'isRecurrent': 'recurrent',
            'expectedAcquittanceValue': 'expected_payment_value',
            'absoluteExpectedAcquittanceValue': 'absolute_expected_payment_value',
            'firstLevelIncomeStatementDescription': 'first_level_income_statement_description',
            'secondLevelIncomeStatementDescription': 'second_level_income_statement_description',
            'isTotalizer': 'is_totalizer',
            'firstIncomeStatementCategoryTotalValue': 'first_level_income_statement_category_total',
        },
        'required': ['accrual_date'],
        'text_columns': ['customer_name'],
        'dates': {
            'accrual_date': '%Y-%m-%d',
            'due_date': '%Y-%m-%d',
            'payment_date': '%Y-%m-%d',
        },
    },
    'cash_flow': {
        'table': 'conta_azul_mais_cash_flow',
        'mode': 'export',
        'request': {
            'method': 'POST',
            'url': '/finance-pro-reports/v1/daily-cash-flow/export',
            'json': {},
        },
        'format': 'csv',
        'reader': {'sep': ';', 'encoding': 'latin-1'},
        'columns': {
            'customer_id': 'customer_id',
            'customer_name': 'customer_name',
            'Data': 'date',
            'Recebimentos (R$)': 'receipts',
            'Pagamentos (R$)': 'payments',
            'Transf. Entrada (R$)': 'incoming_transfer',
            'Transf. Saída (R$)': 'outgoing_transfer',
            'Saldo Final (R$)': 'closing_balance',
        },
        'currency_columns': [
            'incoming_transfer',
            'outgoing_transfer',
            'receipts',
            'closing_balance',
            'payments',
        ],
        'text_columns': ['customer_name'],
        'dates': {'date': '%d/%m/%Y'},
        'period': {
            'destination': 'json',
            'start': 'startDate',
            'end': 'endDate',
            'default_start': '2020-01-01',
        },
    },
    'customers': {
        'table': 'conta_azul_mais_customers',
        'mode': 'export',
        'request': {
            'method': 'GET',
            'url': '/app/person-registration/v1/persons/export',
            'headers': {'Accept-Encoding': 'identity'},
            'params': {
                'search_term': '',
                'type': 'CUSTOMER',
                'fileType': 'CSV',
                'status': 'total',
            },
        },
        'format': 'csv',
        'reader': {'sep': ';'},
        'columns': {
            'customer_id': 'customer_id',
            'customer_name': 'customer_name',
            'Nome': 'name',
            'Razão Social': 'legal_name',
            'CNPJ': 'cnpj',
            'CPF': 'cpf',
            'ID Estrangeiro': 'foreign_id',
            'DataCriacao': 'created_at',
            'Observações': 'notes',
            'Status': 'status',
            'Código': 'code',
            'Inscrição Estadual': 'state_tax_registration',
            'Email principal': 'primary_email',
            'Telefone principal': 'primary_phone',
            'Data fundação/Aniversário': 'foundation_date_or_birthday',
            'CEP': 'postal_code',
            'Estado': 'state',
            'Cidade': 'city',
            'Endereço': 'address',
            'Número': 'number',
            'Bairro': 'neighborhood',
            'Complemento': 'address_complement',
            'Nome Contato': 'contact_name',
            'E-mail Contato': 'contact_email',
        },
        'required': ['name'],
        'dates': {'foundation_date_or_birthday': '%d/%m/%Y', 'created_at': '%d/%m/%Y'},
        'text_columns': ['customer_name', 'name'],
    },
}


configure_log_catalog(
    {report_type: {'name': REPORT_NAMES[report_type]} for report_type in REPORT_NAMES}
)


def merge_config(base: Mapping, overrides: Mapping) -> dict:
    """
    Copy and merge nested mappings without changing the inputs.

    Args:
        base (Mapping): Original configuration to copy.
        overrides (Mapping): Values that replace or extend the defaults.

    Returns:
        dict: A deep copy with nested overrides applied.
    """
    result = deepcopy(dict(base))
    for key, value in overrides.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), Mapping):
            result[key] = merge_config(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def get_config(report_type: str, config: Mapping | None = None) -> dict:
    """
    Resolve a report and apply endpoint, filter, reader and transformation overrides.

    Args:
        report_type (str): Report key in REPORTS.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        dict: Independent report configuration with its generation URL resolved.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    if report_type not in REPORTS:
        raise ValueError(
            f'Unknown report: {report_type}. Choices: {", ".join(REPORTS)}'
        )
    configuration = merge_config(REPORTS[report_type], config or {})
    request = configuration['request']
    report_id = request.pop('report_id', None)
    if '{report_id}' in request['url']:
        if not report_id:
            raise ValueError(
                f'{report_type} requires --report-id {report_type}=ID '
                'or a generation URL override in Python.'
            )
        if not isinstance(report_id, str) or not re.fullmatch(
            r'[A-Za-z0-9_-]+', report_id
        ):
            raise ValueError(
                f'Invalid report identifier for {report_type}. '
                'Use letters, digits, hyphens or underscores.'
            )
        request['url'] = request['url'].replace('{report_id}', report_id)
    return configuration


def retry_operation(
    operation: Callable[[], Any],
    *,
    description: str,
    attempts: int = 3,
    interval: float = 10,
) -> Any:
    """
    Retry an operation a bounded number of times and propagate the last failure.

    Args:
        operation (Callable[[], Any]): Callable to execute.
        description (str): Step description used in logs.
        attempts (int): Maximum number of attempts.
        interval (float): Delay between attempts, in seconds.

    Returns:
        Any: Result of the first successful attempt.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
        PermissionError: If authentication is denied; no further attempt is made.
        Exception: Propagate the final failure after all attempts are exhausted.
    """
    if attempts < 1 or interval < 0:
        raise ValueError('Use attempts >= 1 and interval >= 0.')
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except PermissionError:
            log_message(
                None,
                f'{description}: access denied; operation stopped.',
                level=logging.ERROR,
            )
            raise
        except Exception as error:
            if attempt == attempts:
                log_message(
                    None,
                    f'{description}: failure on attempt {attempt}/{attempts}: {error}.',
                    level=logging.ERROR,
                )
                raise
            log_message(
                None,
                f'{description}: attempt {attempt}/{attempts} failed: {error}. Next attempt in {interval}s.',
                level=logging.WARNING,
            )
            sleep(interval)


def create_session() -> requests.Session:
    """
    Create an unauthenticated HTTP session with the configured User-Agent.

    Returns:
        requests.Session: Unauthenticated session with User-Agent configured.
    """
    session = requests.Session()
    session.headers.update({'User-Agent': USER_AGENT})
    return session


def request_report(
    session: requests.Session,
    url: str,
    *,
    method: str = 'GET',
    params: Mapping | None = None,
    json: Any = None,
    headers: Mapping | None = None,
    expected_statuses: tuple[int, ...] = (200,),
    timeout: float = 90,
    attempts: int = 3,
    interval: float = 10,
    rate_limit_interval: float = 60,
    **options: Any,
) -> requests.Response:
    """
    Request a report with bounded retries, including HTTP 429 responses.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        url (str): Absolute URL or relative API resource path.
        method (str): HTTP request method.
        params (Mapping | None): Query string filters; None keeps the defaults.
        json (Any): JSON request body.
        headers (Mapping | None): Additional headers; None keeps the session headers.
        expected_statuses (tuple[int, ...]): Accepted HTTP status codes.
        timeout (float): Request, navigation or startup timeout, in seconds.
        attempts (int): Maximum number of attempts.
        interval (float): Delay between attempts, in seconds.
        rate_limit_interval (float): Delay after HTTP 429, in seconds.
        options (Any): Additional request options.

    Returns:
        requests.Response: HTTP response with an accepted status code.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
        PermissionError: If the session expires or access is denied.
        requests.HTTPError: If the service returns an unexpected HTTP status.
        requests.RequestException: If an HTTP failure persists after the last attempt.
    """
    if timeout <= 0 or attempts < 1 or min(interval, rate_limit_interval) < 0:
        raise ValueError(
            'Timeout and attempts must be positive; intervals must be >= 0.'
        )
    if not url.startswith(('https://', 'http://')):
        url = API_BASE_URL + '/' + url.lstrip('/')
    for attempt in range(1, attempts + 1):
        delay = interval
        try:
            response = session.request(
                method,
                url,
                params=params,
                json=json,
                headers=headers,
                timeout=timeout,
                **options,
            )
            if response.status_code in expected_statuses:
                return response
            if response.status_code in (401, 403):
                raise PermissionError(
                    'The Conta Azul session expired or cannot access the resource.'
                )
            if response.status_code == 429:
                delay = rate_limit_interval
            raise requests.HTTPError(
                f'Conta Azul returned HTTP {response.status_code}.'
            )
        except PermissionError:
            log_message(
                None,
                'Request stopped because the session expired or access was denied.',
                level=logging.ERROR,
            )
            raise
        except requests.RequestException as error:
            if attempt == attempts:
                log_message(
                    None,
                    f'Request failed on attempt {attempt}/{attempts}: {error}.',
                    level=logging.ERROR,
                )
                raise
            log_message(
                None,
                f'Request: attempt {attempt}/{attempts} failed: {error}. Next attempt in {delay}s.',
                level=logging.WARNING,
            )
            sleep(delay)


def state_directory() -> Path:
    """
    Return the local directory reserved for the persistent browser profile.

    Returns:
        Path: Profile root inside the project .local directory.
    """
    return Path(__file__).resolve().parent / '.local' / 'conta_azul_mais'


class BrowserExecutableError(RuntimeError):
    """The configured Chromium executable is unavailable."""


@contextmanager
def manage_browser(
    *,
    user_data_dir: str | Path | None = None,
    chromium_path: str | None = None,
    headless: bool = False,
    permissions: list[str] | None = None,
    timeout: float = 30,
) -> Iterator[BrowserContext]:
    """
    Open a persistent Playwright Chromium context and close it on exit, including failures.

    Args:
        user_data_dir (str | Path | None): Persistent profile directory; None uses the local project profile.
        chromium_path (str | None): Executable path; None uses CHROMIUM_PATH or Playwright Chromium.
        headless (bool): Whether to run the browser without a visible window.
        permissions (list[str] | None): Additional browser permissions; None keeps the profile defaults.
        timeout (float): Request, navigation or startup timeout, in seconds.

    Returns:
        Iterator[BrowserContext]: Persistent context, closed when the managed block exits.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
        BrowserExecutableError: If the Chromium executable is missing.
        PlaywrightError: If Chromium fails to start for another reason.
    """
    if timeout <= 0:
        raise ValueError('Browser startup timeout must be positive.')
    profile = (
        Path(user_data_dir).expanduser()
        if user_data_dir is not None
        else state_directory() / 'chrome'
    )
    profile = profile.resolve()
    profile.mkdir(parents=True, exist_ok=True)
    path = chromium_path or os.getenv('CHROMIUM_PATH') or None
    log_message(
        None, f'Opening Playwright Chromium with persistent profile at {profile}.'
    )
    with sync_playwright() as playwright:
        try:
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile),
                executable_path=path,
                channel='chromium' if path is None else None,
                headless=headless,
                no_viewport=True,
                locale='pt-BR',
                timezone_id='America/Sao_Paulo',
                permissions=permissions,
                timeout=timeout * 1000,
                args=[
                    '--disable-component-extensions-with-background-pages',
                    '--disable-background-networking',
                    '--disable-notifications',
                    '--start-maximized',
                    '--disable-logging',
                ],
                ignore_default_args=['--enable-logging'],
            )
        except PlaywrightError as error:
            detail = describe_error(error)
            if "executable doesn't exist" in detail.lower():
                remedy = (
                    'Check the configured Chromium executable path'
                    if path
                    else 'Install Chromium with `uv run playwright install chromium`'
                )
                raise BrowserExecutableError(f'{detail}. {remedy}') from error
            log_message(
                None, f'Chromium failed to start: {detail}', level=logging.ERROR
            )
            raise
        try:
            yield context
        finally:
            context.close()
            log_message(
                None, 'Browser closed; persistent profile retained for the next run.'
            )


def open_browser(
    *,
    user_data_dir: str | Path | None = None,
    chromium_path: str | None = None,
    headless: bool = False,
    permissions: list[str] | None = None,
    timeout: float = 30,
    return_context: bool = False,
) -> BrowserContext | None:
    """
    Open Chromium immediately and keep its runtime alive for interactive use.

    Args:
        user_data_dir (str | Path | None): Persistent profile directory; None uses the local project profile.
        chromium_path (str | None): Executable path; None uses CHROMIUM_PATH or Playwright Chromium.
        headless (bool): Whether to run the browser without a visible window.
        permissions (list[str] | None): Additional browser permissions; None keeps the profile defaults.
        timeout (float): Request, navigation or startup timeout, in seconds.
        return_context (bool): Whether to return the browser context for programmatic use.

    Returns:
        BrowserContext | None: Browser context when requested; otherwise None.
    """
    manager = manage_browser(
        user_data_dir=user_data_dir,
        chromium_path=chromium_path,
        headless=headless,
        permissions=permissions,
        timeout=timeout,
    )
    browser = manager.__enter__()
    _manual_browsers[browser] = manager
    return browser if return_context else None


def close_browser(browser: BrowserContext | None = None) -> None:
    """
    Close manually opened browser contexts and their Playwright runtimes.

    Args:
        browser (BrowserContext | None): Browser context to close; None closes all manually opened contexts.

    Returns:
        None: Close the selected runtimes while retaining their persistent profiles.
    """
    contexts = [browser] if browser is not None else list(_manual_browsers)
    with ExitStack() as cleanup:
        for context in contexts:
            manager = _manual_browsers.pop(context, None)
            if manager is not None:
                cleanup.push(manager)


atexit.register(close_browser)


def log_in(
    page: Page,
    session: requests.Session,
    user: str | None = None,
    password: str | None = None,
    *,
    timeout: float = 30,
    login_timeout: float = 100,
    attempts: int = 3,
    interval: float = 10,
    base_url: str = BASE_URL,
) -> requests.Session:
    """
    Authenticate with Playwright and transfer its cookies to the HTTP session.

    Args:
        page (Page): Browser page, or JSON page number when archiving a paginated response.
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        user (str | None): Login name; None uses CONTA_AZUL_MAIS_USER.
        password (str | None): Login password; None uses CONTA_AZUL_MAIS_PASS.
        timeout (float): Request, navigation or startup timeout, in seconds.
        login_timeout (float): Maximum time to complete login, in seconds.
        attempts (int): Maximum number of attempts.
        interval (float): Delay between attempts, in seconds.
        base_url (str): Conta Azul Mais landing URL.

    Returns:
        requests.Session: HTTP session with authentication cookies transferred from the browser.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
        PermissionError: If authentication is denied; no further attempt is made.
        Exception: Propagate authentication failure after the final attempt.
    """
    if min(timeout, login_timeout) <= 0:
        raise ValueError('Login timeouts must be positive.')
    if attempts < 1 or interval < 0:
        raise ValueError('Use attempts >= 1 and interval >= 0.')
    user = conta_azul_mais_user if user is None else user
    password = conta_azul_mais_pass if password is None else password
    start = base_url.rstrip('/') + '/#/inicio'
    log_message(None, 'Starting Conta Azul Mais authentication with Playwright.')
    page.goto(base_url, wait_until='domcontentloaded', timeout=timeout * 1000)
    for attempt in range(1, attempts + 1):
        try:
            try:
                if not page.url.startswith(start):
                    page.wait_for_function(
                        'start => location.href.startsWith(start) || document.querySelector(\'input[type="email"]\') !== null',
                        arg=start,
                        timeout=timeout * 1000,
                    )
                if not page.url.startswith(start):
                    if not user or not password:
                        raise ValueError(
                            'Set Conta Azul Mais credentials before logging in.'
                        )
                    page.locator('input[type="email"]').fill(
                        user, timeout=timeout * 1000
                    )
                    page.locator('div[type="password"] input').fill(
                        password, timeout=timeout * 1000
                    )
                    page.locator('button[type="submit"]').click(timeout=timeout * 1000)
                    page.wait_for_url(
                        re.compile('^' + re.escape(start)),
                        wait_until='domcontentloaded',
                        timeout=login_timeout * 1000,
                    )
                for cookie in page.context.cookies():
                    session.cookies.set(
                        cookie['name'],
                        cookie['value'],
                        domain=cookie.get('domain', ''),
                        path=cookie.get('path', '/'),
                        secure=cookie.get('secure', False),
                        expires=int(cookie['expires'])
                        if cookie.get('expires', -1) > 0
                        else None,
                        rest={
                            'HttpOnly': cookie.get('httpOnly', False),
                            'SameSite': cookie.get('sameSite'),
                        },
                    )
                log_message(
                    None,
                    'Authentication completed and cookies transferred to the HTTP session.',
                )
                return session
            except Exception:
                page.reload(wait_until='domcontentloaded', timeout=timeout * 1000)
                raise
        except PermissionError:
            log_message(
                None,
                'Conta Azul Mais login: access denied; operation stopped.',
                level=logging.ERROR,
            )
            raise
        except Exception as error:
            detail = describe_error(error)
            if attempt == attempts:
                log_message(
                    None,
                    f'Conta Azul Mais login: failure on attempt {attempt}/{attempts}: {detail}.',
                    level=logging.ERROR,
                )
                raise
            log_message(
                None,
                f'Login Conta Azul Mais: attempt {attempt}/{attempts} failed: {detail}. '
                f'Nova attempt em {interval}s.',
                level=logging.WARNING,
            )
            sleep(interval)


def clear_customer_authorization(session: requests.Session) -> None:
    """
    Clear the selected customer's authorization while preserving the office login.

    Args:
        session (requests.Session): HTTP session that may hold customer authorization.

    Returns:
        None: Remove the customer authorization header and redirect cookies if present.
    """
    session.headers.pop('X-Authorization', None)
    for cookie in list(session.cookies):
        if cookie.name == 'redirect_token':
            session.cookies.clear(cookie.domain, cookie.path, cookie.name)


def is_session_active(session: requests.Session, timeout: float = 90) -> bool:
    """
    Check whether the session is authenticated without following redirects.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        timeout (float): Request, navigation or startup timeout, in seconds.

    Returns:
        bool: True when the session check returns HTTP 200.
    """
    clear_customer_authorization(session)
    response = session.get(
        API_BASE_URL + '/accountancy/rest/logged/user',
        allow_redirects=False,
        timeout=timeout,
    )
    return response.status_code == 200


def close_session() -> None:
    """
    Close the shared session after any collection in progress finishes.

    Returns:
        None: Close and clear the shared session if one exists.
    """
    global _session
    with _execution_lock:
        if _session is not None:
            _session.close()
            _session = None


def get_session(
    *,
    timeout: float = 90,
    login_options: Mapping | None = None,
    browser_options: Mapping | None = None,
) -> requests.Session:
    """
    Validate or renew the shared session and close the browser even when authentication fails.

    Args:
        timeout (float): Request, navigation or startup timeout, in seconds.
        login_options (Mapping | None): Authentication options; None keeps the defaults.
        browser_options (Mapping | None): Browser options; None keeps the defaults.

    Returns:
        requests.Session: Shared session with validated authentication.

    Raises:
        PermissionError: If authentication expires or access is denied.
        BaseException: Propagate authentication failure after closing the new session.
    """
    global _session
    with _execution_lock:
        if _session is not None and is_session_active(_session, timeout):
            log_message(None, 'Existing session validated; reusing authentication.')
            return _session
        close_session()
        session = create_session()
        try:
            with manage_browser(**(browser_options or {})) as browser:
                page = browser.pages[0] if browser.pages else browser.new_page()
                log_in(page, session, **(login_options or {}))
            if not is_session_active(session, timeout):
                raise PermissionError('Could not validate the session after login.')
        except BaseException:
            session.close()
            raise
        _session = session
        return session


def collect_customers(
    session: requests.Session, *, params: Mapping | None = None, **options: Any
) -> list[dict]:
    """
    List all active customer relations, following every result page.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        params (Mapping | None): Query string filters; None keeps the defaults.
        options (Any): Additional request options.

    Returns:
        list[dict]: Active customer relations from all result pages.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    filters = merge_config(
        {
            'orderBy': 'DESCRIPTION',
            'purchaseType': 'ALL',
            'onlyRenewalScheduleKeysOff': False,
            'account_status': 'ACTIVE',
            'pageSize': 1000,
            'page': 0,
        },
        params or {},
    )
    if filters['pageSize'] < 1:
        raise ValueError('pageSize must be positive.')
    clear_customer_authorization(session)
    customers = []
    log_message(None, 'Listing customers linked to the account.')
    while True:
        response = request_report(
            session,
            '/camais-acc-customers/v1/customers',
            params=filters,
            headers={'Accountancy-Token': session.cookies['auth-token-accountancy']},
            **options,
        ).json()
        items = response['items']
        customers.extend(items)
        log_message(
            None,
            f'Customer page {filters["page"]}: {len(items)} records received; '
            f'{len(customers)} customers accumulated.',
        )
        if len(items) < filters['pageSize']:
            log_message(
                None,
                f'Customer listing completed: {len(customers)} relations received.',
            )
            return customers
        filters['page'] += 1


def access_customer_account(
    session: requests.Session, customer: Mapping, **options: Any
) -> None:
    """
    Select a customer relation and use its JSON token for Conta Azul Pro requests.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        customer (Mapping): Customer relation with relationId and description.
        options (Any): Additional request options.

    Returns:
        None: Update the session authorization token for the selected customer.

    Raises:
        PermissionError: If authentication expires or access is denied.
    """

    log_message(
        None, f'Selecting access to customer {customer["description"].strip()}.'
    )
    clear_customer_authorization(session)
    response = request_report(
        session,
        API_BASE_URL + f'/accountancy/rest/relation/{customer["relationId"]}/login',
        method='POST',
        params={'isCaMaisPlan': 'false'},
        headers={
            'Accept': 'application/json',
            'Origin': BASE_URL,
            'Referer': BASE_URL + '/',
        },
        **options,
    )
    try:
        data = response.json()
    except ValueError:
        raise PermissionError(
            'Conta Azul did not return valid JSON for the customer.'
        ) from None
    token = data.get('token') if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise PermissionError(
            'Conta Azul did not return a valid token for the customer.'
        )
    session.headers['X-Authorization'] = token.strip()


def export_report(session: requests.Session, url: str, **options: Any) -> bytes:
    """
    Export a report using the configured method, filters, body and timeout.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        url (str): Absolute URL or relative API resource path.
        options (Any): Additional request options.

    Returns:
        bytes: Original downloaded report content.
    """
    log_message(None, 'Requesting report export.')
    content = request_report(session, url, **options).content
    log_message(
        None,
        f'Export received: {len(content)} bytes; '
        f'record count will be available after reading.',
    )
    return content


def request_report_generation(
    session: requests.Session,
    url: str,
    *,
    id_field: str = 'processId',
    expected_statuses: tuple[int, ...] = (202,),
    **options: Any,
) -> str:
    """
    Request report generation and return its process identifier.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        url (str): Absolute URL or relative API resource path.
        id_field (str): Response key containing the generation identifier.
        expected_statuses (tuple[int, ...]): Accepted HTTP status codes.
        options (Any): Additional request options.

    Returns:
        str: Identifier of the requested report generation.
    """
    log_message(None, 'Requesting report generation.')
    response = request_report(
        session, url, expected_statuses=expected_statuses, **options
    ).json()
    log_message(None, f'Generation requested. Identifier: {response[id_field]}.')
    return response[id_field]


def poll_report_generation(
    session: requests.Session,
    process_id: str,
    *,
    url: str = RESULT_URL,
    generation_timeout: float = 300,
    poll_interval: float = 30,
    timeout: float = 90,
    attempts: int = 3,
    interval: float = 10,
    status_field: str = 'status',
    success_status: str = 'SUCCESS',
    failure_statuses: tuple[str, ...] = (
        'FAILED',
        'FAILURE',
        'ERROR',
        'CANCELED',
        'CANCELLED',
    ),
    download_field: str = 'url',
    **options: Any,
) -> str:
    """
    Poll until a download is available, a terminal failure occurs or the deadline expires.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        process_id (str): Report generation identifier.
        url (str): Absolute URL or relative API resource path.
        generation_timeout (float): Total generation deadline, in seconds.
        poll_interval (float): Delay between generation status checks, in seconds.
        timeout (float): Request, navigation or startup timeout, in seconds.
        attempts (int): Maximum number of attempts.
        interval (float): Delay between attempts, in seconds.
        status_field (str): Response key containing the generation state.
        success_status (str): State indicating successful generation.
        failure_statuses (tuple[str, ...]): Terminal failure states.
        download_field (str): Response key containing the generated download URL.
        options (Any): Additional request options.

    Returns:
        str: Download URL of the completed report.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
        PermissionError: If authentication expires or access is denied.
        TimeoutError: If generation exceeds the configured deadline.
        RuntimeError: If generation reaches a terminal failure state.
        requests.RequestException: If status requests fail after all attempts.
    """
    if (
        min(generation_timeout, timeout, poll_interval) <= 0
        or attempts < 1
        or interval < 0
    ):
        raise ValueError(
            'Use positive deadlines and poll intervals, attempts >= 1 and interval >= 0.'
        )
    limit = monotonic() + generation_timeout
    failures = 0
    queries = 0
    log_message(
        None, f'Waiting for generation {process_id}; deadline: {generation_timeout}s.'
    )
    while True:
        remaining = limit - monotonic()
        if remaining <= 0:
            log_message(
                None,
                f'Generation deadline exceeded after {queries} queries.',
                level=logging.ERROR,
            )
            raise TimeoutError(
                f'Report {process_id} was not generated within {generation_timeout}s.'
            )
        try:
            queries += 1
            log_message(None, f'Checking generation {process_id}; query {queries}.')
            response = request_report(
                session,
                url.format(process_id=process_id),
                timeout=min(timeout, remaining),
                attempts=1,
                expected_statuses=(200, 202),
                **options,
            )
            result = response.json() if response.status_code == 200 else {}
        except PermissionError:
            raise
        except (requests.RequestException, ValueError) as error:
            failures += 1
            if failures >= attempts:
                log_message(
                    None,
                    f'Generation polling failed after {failures}/{attempts} failures: {error}.',
                    level=logging.ERROR,
                )
                raise
            log_message(
                None,
                f'Generation polling: failure {failures}/{attempts}: {error}. '
                f'Nova attempt em until {interval}s.',
                level=logging.WARNING,
            )
            sleep(min(interval, max(0, limit - monotonic())))
            continue
        status = result.get(status_field)
        if status in failure_statuses:
            log_message(
                None,
                f'Generation {process_id} ended with status {status}.',
                level=logging.ERROR,
            )
            raise RuntimeError(f'Generation {process_id} ended with status {status}.')
        if status == success_status:
            if not result.get(download_field):
                log_message(
                    None,
                    'Generation completed without a download address.',
                    level=logging.ERROR,
                )
                raise ValueError('Generation completed without a download URL.')
            log_message(
                None, f'Generation completed after {queries} polls; download available.'
            )
            return result[download_field]
        log_message(
            None,
            f'Generation {process_id} pending ({status}); query {queries}. '
            'Waiting for the next poll.',
        )
        sleep(min(poll_interval, max(0, limit - monotonic())))


def download_report(
    url: str, *, session: requests.Session | None = None, **options: Any
) -> bytes:
    """
    Download a report using an isolated session without account tokens by default.

    Args:
        url (str): Absolute URL or relative API resource path.
        session (requests.Session | None): HTTP session to use; None uses the default for this operation.
        options (Any): Additional request options.

    Returns:
        bytes: Original downloaded report content.
    """
    log_message(None, 'Starting report download.')
    if session is not None:
        content = request_report(session, url, **options).content
    else:
        with create_session() as download:
            content = request_report(download, url, **options).content
    log_message(None, f'Download completed: {len(content)} bytes received.')
    return content


def save_raw_file(
    content: bytes,
    report_type: str,
    customer: Mapping,
    *,
    format: str,
    downloads_dir: str | Path | None = None,
    collected_at: datetime | None = None,
    page: int | None = None,
) -> Path:
    """
    Preserve the original bytes in a daily folder before transforming the report.

    Args:
        content (bytes): Exact original response bytes.
        report_type (str): Report key in REPORTS.
        customer (Mapping): Customer relation with relationId and description.
        format (str): Report file format or strptime date pattern, as applicable.
        downloads_dir (str | Path | None): Archive root; None uses downloads/conta_azul_mais.
        collected_at (datetime | None): Reference timestamp; None uses the current time in the project timezone.
        page (int | None): Browser page, or JSON page number when archiving a paginated response.

    Returns:
        Path: Original file in YYYY-MM-DD/report, identified by customer and run.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    if report_type not in REPORTS:
        raise ValueError(f'Unknown report for archiving: {report_type}')
    if format == 'json':
        extension = '.json'
    elif content.startswith(b'PK\x03\x04'):
        extension = '.xlsx'
    elif content.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
        extension = '.xls'
    elif format == 'csv':
        extension = '.csv'
    elif format == 'excel':
        extension = '.xlsx'
    else:
        raise ValueError(f'Unknown file format: {format}')
    timestamp = collected_at or datetime.now(TIMEZONE)
    timestamp = (
        timestamp.replace(tzinfo=TIMEZONE)
        if timestamp.tzinfo is None
        else timestamp.astimezone(TIMEZONE)
    )
    directory = (
        Path(downloads_dir or DOWNLOADS_DIR).resolve()
        / timestamp.strftime('%Y-%m-%d')
        / report_type
    )
    directory.mkdir(parents=True, exist_ok=True)
    identifier = re.sub(r'[^a-zA-Z0-9_-]', '_', str(customer['relationId']))[:36]
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', str(customer['description']).strip())[:24]
    page_name = f'_page_{page:05d}' if page is not None else ''
    file = (
        directory
        / f'{identifier}_{name}_{timestamp:%H%M%S_%f}_{uuid4().hex[:8]}{page_name}{extension}'
    )
    temporary = file.with_suffix(file.suffix + '.part')
    try:
        temporary.write_bytes(content)
        temporary.replace(file)
    finally:
        temporary.unlink(missing_ok=True)
    log_message(None, f'Original file preserved: {file}. Bytes: {len(content)}.')
    return file


def collect_paginated_data(
    session: requests.Session,
    url: str,
    *,
    method: str = 'POST',
    params: Mapping | None = None,
    page_size: int = 100,
    first_page: int = 1,
    page_field: str = 'page',
    size_field: str = 'page_size',
    total_field: str = 'totalItems',
    items_field: str = 'items',
    report_type: str | None = None,
    customer: Mapping | None = None,
    downloads_dir: str | Path | None = None,
    collected_at: datetime | None = None,
    **options: Any,
) -> list[dict]:
    """
    Collect complete result pages without requesting an extra page for exact multiples.

    Args:
        session (requests.Session): HTTP session to use; None uses the default for this operation.
        url (str): Absolute URL or relative API resource path.
        method (str): HTTP request method.
        params (Mapping | None): Query string filters; None keeps the defaults.
        page_size (int): Maximum records requested per page.
        first_page (int): First page index.
        page_field (str): Request parameter containing the page number.
        size_field (str): Request parameter containing the page size.
        total_field (str): Response key containing the record count.
        items_field (str): Response key containing page records.
        report_type (str | None): Report key in REPORTS.
        customer (Mapping | None): Customer relation with relationId and description.
        downloads_dir (str | Path | None): Archive root; None uses downloads/conta_azul_mais.
        collected_at (datetime | None): Reference timestamp; None uses the current time in the project timezone.
        options (Any): Additional request options.

    Returns:
        list[dict]: Combined records from all requested pages.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    if page_size < 1:
        raise ValueError('page_size must be positive.')
    if report_type is not None and customer is None:
        raise ValueError('Provide a customer to archive report pages.')
    data = []
    page = first_page
    total = None
    while total is None or len(data) < total:
        filters = dict(params or {})
        filters.update({page_field: page, size_field: page_size})
        log_message(
            None, f'Requesting page {page}; limit of {page_size} records per page.'
        )
        resposta_http = request_report(
            session, url, method=method, params=filters, **options
        )
        if report_type is not None:
            save_raw_file(
                resposta_http.content,
                report_type,
                customer,
                format='json',
                downloads_dir=downloads_dir,
                collected_at=collected_at,
                page=page,
            )
        response = resposta_http.json()
        total = response[total_field]
        items = response[items_field]
        if not items and len(data) < total:
            raise ValueError(
                f'Incomplete pagination: page {page} empty out of {total} records.'
            )
        data.extend(items)
        pages = (total + page_size - 1) // page_size
        log_message(
            None,
            f'Page {page} (query {page - first_page + 1}/{max(1, pages)}): {len(items)} records received; '
            f'{len(data)}/{total} records accumulated.',
        )
        page += 1
    return data


def parse_date(value: Any, format: str) -> datetime | None:
    """
    Parse a textual date or preserve a date already decoded by the Excel reader.

    Args:
        value (Any): Value received for conversion.
        format (str): Report file format or strptime date pattern, as applicable.

    Returns:
        datetime | None: Parsed date, or None for a missing value.
    """
    if (
        value is None
        or (isinstance(value, Real) and isnan(float(value)))
        or value == ''
    ):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    size = 19 if '%H' in format else 10
    return datetime.strptime(str(value)[:size], format)


def parse_currency(value: Any) -> float:
    """
    Parse Brazilian currency strings or numeric spreadsheet values; missing values become zero.

    Args:
        value (Any): Value received for conversion.

    Returns:
        float: Converted value, or zero for missing data.
    """
    if (
        value is None
        or (isinstance(value, Real) and isnan(float(value)))
        or value == ''
    ):
        return 0.0
    if isinstance(value, str):
        value = value.replace('R$', '').replace('.', '').replace(',', '.').strip()
    return float(value)


def serialize_json(value: Any) -> str:
    """
    Serialize nested report objects while preserving their original keys.

    Args:
        value (Any): Value received for conversion.

    Returns:
        str: Serialized object, or '{}' for an empty or missing object.
    """
    if isinstance(value, pl.Series):
        value = value.to_list()
    return json.dumps(value) if isinstance(value, (dict, list)) and value else '{}'


def parse_boolean(value: Any) -> int:
    """
    Convert a truthy flag to an integer; false or missing values become zero.

    Args:
        value (Any): Value received for conversion.

    Returns:
        int: One for true values; zero for false or missing values.
    """
    return 1 if value else 0


def read_report(data: bytes | list, config: Mapping) -> pl.DataFrame:
    """
    Read original CSV, Excel or JSON report content directly into Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        config (Mapping): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Original report rows with upstream column names preserved.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    reader = dict(config.get('reader', {}))
    format = config['format']
    if format == 'csv':
        if 'sep' in reader:
            reader['separator'] = reader.pop('sep')
        if 'decimal' in reader:
            reader['decimal_comma'] = reader.pop('decimal') == ','
        reader.setdefault('infer_schema_length', None)
        reader.setdefault('null_values', NULL_VALUES)
        dataframe = pl.read_csv(io.BytesIO(data), **reader)
    elif format == 'excel':
        reader.setdefault('engine', 'calamine')
        reader.setdefault('infer_schema_length', None)
        reader.setdefault('drop_empty_rows', False)
        reader.setdefault('drop_empty_cols', False)
        reader.setdefault('raise_if_empty', False)
        dataframe = pl.read_excel(io.BytesIO(data), **reader)
        if not isinstance(dataframe, pl.DataFrame):
            raise ValueError('Select only one worksheet for the report.')
        dataframe = dataframe.with_columns(pl.col(pl.String).replace(NULL_VALUES, None))
    elif format == 'json':
        json_columns = {
            source
            for source in config['columns']
            if config['columns'][source] in config.get('json', [])
        }
        names = list(dict.fromkeys(column for record in data for column in record))
        dataframe = pl.DataFrame(
            [
                pl.Series(
                    name,
                    [record.get(name) for record in data],
                    dtype=pl.Object if name in json_columns else None,
                    strict=False,
                )
                for name in names
            ]
        )
    else:
        raise ValueError(f'Unknown report format: {format}')
    return dataframe.with_columns(pl.col(pl.Float32, pl.Float64).fill_nan(None))


def transform_data(
    data: bytes | list, customer: Mapping, config: Mapping
) -> pl.DataFrame:
    """
    Apply the configured schema, filters and conversions to the report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    dataframe = read_report(data, config)
    received = dataframe.height
    log_message(None, f'Starting transformation: {received} records read.')
    columns = config['columns']
    if received:
        dataframe = dataframe.with_columns(
            pl.lit(customer['relationId']).alias('customer_id'),
            pl.lit(customer['description']).alias('customer_name'),
        )
        dataframe = dataframe.select(
            [
                pl.col(source).alias(columns[source])
                if source in dataframe.columns
                else pl.lit(None).alias(columns[source])
                for source in columns
            ]
        )
    else:
        dataframe = pl.DataFrame(schema={name: pl.Null for name in columns.values()})
    if config.get('required'):
        dataframe = dataframe.drop_nulls(config['required'])
    expressions = []
    for column, format in config.get('dates', {}).items():
        expression = pl.col(column)
        report_type = dataframe.schema[column]
        if report_type == pl.Date or isinstance(report_type, pl.Datetime):
            expression = expression.cast(pl.Datetime('us'))
        else:
            size = 19 if '%H' in format else 10
            expression = (
                expression.cast(pl.String)
                .str.slice(0, size)
                .replace('', None)
                .str.strptime(pl.Datetime('us'), format=format, strict=True)
            )
        expressions.append(expression.alias(column))
    for column in config.get('text_columns', []):
        text = pl.col(column).cast(pl.String)
        expressions.append(
            pl.when(text.is_null() | (text == ''))
            .then(None)
            .otherwise(text.str.strip_chars().str.to_uppercase())
            .alias(column)
        )
    for column in config.get('integers', []):
        expressions.append(pl.col(column).fill_null(0).cast(pl.Int64).alias(column))
    for column in config.get('json', []):
        expressions.append(
            pl.col(column)
            .map_elements(serialize_json, return_dtype=pl.String, skip_nulls=False)
            .alias(column)
        )
    for column in config.get('booleans', []):
        expressions.append(
            pl.col(column)
            .map_elements(parse_boolean, return_dtype=pl.Int64, skip_nulls=False)
            .alias(column)
        )
    for column in config.get('currency_columns', []):
        value = pl.col(column)
        if dataframe.schema[column].is_numeric():
            value = value.cast(pl.Float64).fill_null(0)
        else:
            value = (
                value.cast(pl.String)
                .str.replace_all('R$', '', literal=True)
                .str.replace_all('.', '', literal=True)
                .str.replace_all(',', '.', literal=True)
                .str.strip_chars()
                .replace('', None)
                .fill_null('0')
                .cast(pl.Float64)
            )
        expressions.append(value.alias(column))
    dataframe = dataframe.with_columns(expressions)
    log_message(
        None,
        f'Transformation completed: {dataframe.height} rows processed; '
        f'{received - dataframe.height} records discarded by filters.',
    )
    return dataframe


def transform_detailed_service_report(
    data: bytes | list, customer: Mapping, config: Mapping | None = None
) -> pl.DataFrame:
    """
    Transform the detailed service report report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    return transform_data(
        data, customer, REPORTS['detailed_service_report'] if config is None else config
    )


def transform_financial_transactions(
    data: bytes | list, customer: Mapping, config: Mapping | None = None
) -> pl.DataFrame:
    """
    Transform the financial transactions report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    return transform_data(
        data, customer, REPORTS['financial_transactions'] if config is None else config
    )


def transform_accounts_receivable(
    data: bytes | list, customer: Mapping, config: Mapping | None = None
) -> pl.DataFrame:
    """
    Transform the accounts receivable report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    return transform_data(
        data, customer, REPORTS['accounts_receivable'] if config is None else config
    )


def transform_accounts_payable(
    data: bytes | list, customer: Mapping, config: Mapping | None = None
) -> pl.DataFrame:
    """
    Transform the accounts payable report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    return transform_data(
        data, customer, REPORTS['accounts_payable'] if config is None else config
    )


def transform_income_statement(
    data: bytes | list, customer: Mapping, config: Mapping | None = None
) -> pl.DataFrame:
    """
    Transform the income statement report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    return transform_data(
        data, customer, REPORTS['income_statement'] if config is None else config
    )


def transform_cash_flow(
    data: bytes | list, customer: Mapping, config: Mapping | None = None
) -> pl.DataFrame:
    """
    Transform the cash flow report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    return transform_data(
        data, customer, REPORTS['cash_flow'] if config is None else config
    )


def transform_customers(
    data: bytes | list, customer: Mapping, config: Mapping | None = None
) -> pl.DataFrame:
    """
    Transform the customers report with Polars.

    Args:
        data (bytes | list): Original report bytes or JSON records.
        customer (Mapping): Customer relation with relationId and description.
        config (Mapping | None): Request, reader, column and transformation configuration.

    Returns:
        pl.DataFrame: Report data with the configured schema and destination column order.
    """
    return transform_data(
        data, customer, REPORTS['customers'] if config is None else config
    )


TRANSFORMERS = {
    'detailed_service_report': transform_detailed_service_report,
    'financial_transactions': transform_financial_transactions,
    'accounts_receivable': transform_accounts_receivable,
    'accounts_payable': transform_accounts_payable,
    'income_statement': transform_income_statement,
    'cash_flow': transform_cash_flow,
    'customers': transform_customers,
}


def report_parameters(
    config: Mapping,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> dict:
    """
    Resolve configured date fields while preserving the remaining request filters.

    Args:
        config (Mapping): Request, reader, column and transformation configuration.
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.

    Returns:
        dict: Resolved configuration, request parameters or job result.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    request = deepcopy(dict(config['request']))
    period = config.get('period')
    if period:
        start = start_date or datetime.fromisoformat(period['default_start'])
        end = end_date or datetime.today()
        if start > end:
            raise ValueError('start_date must be earlier than or equal to end_date.')
        destination = period.get('destination', 'json')
        format = period.get('format', '%Y-%m-%d')
        request[destination] = merge_config(
            {
                period['start']: start.strftime(format),
                period['end']: end.strftime(format),
            },
            request.get(destination, {}),
        )
    elif start_date is not None or end_date is not None:
        raise ValueError('For this report, provide dates in config["request"].')
    return request


def validate_table(table: str) -> None:
    """
    Restrict SQL table names to simple identifiers.

    Args:
        table (str): Simple destination table identifier.

    Returns:
        None: Complete when the destination table identifier is valid.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', table):
        raise ValueError(f'Invalid table name: {table!r}')


def save_report(
    dataframe: pl.DataFrame,
    table: str,
    database_url: str | None = None,
    *,
    output_dir: str | Path | None = None,
    attempts: int = 3,
    interval: float = 10,
    context: str | None = None,
) -> Path | None:
    """
    Save a processed CSV locally, or refresh an explicitly configured SQL table.

    SQL output validates the schema before deleting existing rows. Deletion and
    inserts share one transaction, so an insertion failure preserves prior data.

    Args:
        dataframe (pl.DataFrame): Transformed report rows.
        table (str): Simple output filename prefix or existing SQL table name.
        database_url (str | None): SQLAlchemy URL; None saves a local CSV.
        output_dir (str | Path | None): CSV directory; None uses downloads/conta_azul_mais/processed.
        attempts (int): Maximum write attempts.
        interval (float): Delay between attempts, in seconds.
        context (str | None): Optional label for database progress logs.

    Returns:
        Path | None: CSV path for local output; None for SQL output.

    Raises:
        ValueError: If the table, retry limits or destination schema are invalid.
        PermissionError: If access to the output is denied.
        Exception: Propagate write failures after exhausting retries.
    """
    validate_table(table)
    if attempts < 1 or interval < 0:
        raise ValueError('Use attempts >= 1 and interval >= 0.')
    for attempt in range(1, attempts + 1):
        try:
            if database_url is None:
                directory = Path(output_dir or DOWNLOADS_DIR / 'processed').resolve()
                directory.mkdir(parents=True, exist_ok=True)
                file = (
                    directory
                    / f'{table}_{datetime.now(TIMEZONE):%Y%m%d_%H%M%S_%f}_{uuid4().hex[:8]}.csv'
                )
                temporary = file.with_suffix('.csv.part')
                try:
                    dataframe.write_csv(temporary)
                    temporary.replace(file)
                finally:
                    temporary.unlink(missing_ok=True)
                log_message(
                    None, f'Processed report saved: {file}. Rows: {dataframe.height}.'
                )
                return file
            engine = create_engine(database_url)
            try:
                with engine.begin() as connection:
                    destination = Table(table, MetaData(), autoload_with=connection)
                    unknown_columns = set(dataframe.columns) - set(
                        destination.columns.keys()
                    )
                    if unknown_columns:
                        raise ValueError(
                            f'Columns missing from destination: {sorted(unknown_columns)}.'
                        )
                    connection.execute(destination.delete())
                    for offset in range(0, dataframe.height, 10_000):
                        connection.execute(
                            destination.insert(),
                            dataframe.slice(offset, 10_000).to_dicts(),
                        )
                log_message(
                    None,
                    f'SQL refresh committed: {context or table}. Rows: {dataframe.height}.',
                )
                return None
            finally:
                engine.dispose()
        except (PermissionError, ValueError):
            raise
        except Exception as error:
            log_message(
                None,
                f'Output attempt {attempt}/{attempts} failed: {type(error).__name__}.',
                level=logging.ERROR,
            )
            if attempt == attempts:
                raise
            sleep(interval)
    return None


def collect_report(
    report_type: str,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    *,
    config: Mapping | None = None,
    session: requests.Session | None = None,
    customers: list[dict] | None = None,
    timeout: float = 90,
    attempts: int = 3,
    interval: float = 10,
    rate_limit_interval: float = 60,
    generation_timeout: float = 300,
    poll_interval: float = 30,
    page_size: int = 100,
    login_options: Mapping | None = None,
    browser_options: Mapping | None = None,
    customer_params: Mapping | None = None,
    downloads_dir: str | Path | None = None,
    collected_at: datetime | None = None,
) -> pl.DataFrame:
    """
    Select customers, collect their reports and consolidate transformed data in memory.

    Args:
        report_type (str): Report key in REPORTS.
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        config (Mapping | None): Request, reader, column and transformation configuration.
        session (requests.Session | None): HTTP session to use; None uses the default for this operation.
        customers (list[dict] | None): Customer relations to collect; None lists active customers.
        timeout (float): Request, navigation or startup timeout, in seconds.
        attempts (int): Maximum number of attempts.
        interval (float): Delay between attempts, in seconds.
        rate_limit_interval (float): Delay after HTTP 429, in seconds.
        generation_timeout (float): Total generation deadline, in seconds.
        poll_interval (float): Delay between generation status checks, in seconds.
        page_size (int): Maximum records requested per page.
        login_options (Mapping | None): Authentication options; None keeps the defaults.
        browser_options (Mapping | None): Browser options; None keeps the defaults.
        customer_params (Mapping | None): Additional customer list filters; None keeps the defaults.
        downloads_dir (str | Path | None): Archive root; None uses downloads/conta_azul_mais.
        collected_at (datetime | None): Reference timestamp; None uses the current time in the project timezone.

    Returns:
        pl.DataFrame: Transformed and consolidated customer rows, without writing processed output.

    Raises:
        ValueError: If configuration, limits, required fields or report content are invalid.
    """
    with logging_context(report_type, describe_period(start_date, end_date)):
        collected_at = collected_at or datetime.now(TIMEZONE)
        configuration = get_config(report_type, config)
        request = report_parameters(configuration, start_date, end_date)
        log_start, log_end = None, None
        reference = describe_period(log_start, log_end)
        if configuration.get('period'):
            period = configuration['period']
            filters = request[period.get('destination', 'json')]
            format = period.get('format', '%Y-%m-%d')
            try:
                log_start = datetime.strptime(filters[period['start']], format)
                log_end = datetime.strptime(filters[period['end']], format)
                reference = describe_period(log_start, log_end)
            except (TypeError, ValueError):
                reference = f'{filters[period["start"]]} to {filters[period["end"]]}'
        log_message(report_type, 'Starting report collection.', reference)
        options = dict(
            timeout=timeout,
            attempts=attempts,
            interval=interval,
            rate_limit_interval=rate_limit_interval,
        )
        with _execution_lock, logging_context(report_type, reference):
            session = (
                session
                if session is not None
                else get_session(
                    timeout=timeout,
                    login_options=login_options,
                    browser_options=browser_options,
                )
            )
            relations = (
                customers
                if customers is not None
                else collect_customers(session, params=customer_params, **options)
            )
            if not relations:
                log_message(
                    None,
                    'No customers available; full refresh cancelled to preserve existing output.',
                    level=logging.ERROR,
                )
                raise ValueError(
                    'No customers found; full refresh cancelled to preserve existing output.'
                )
            log_message(None, f'Expected customers: {len(relations)}.')
            frames = []
            for index, customer in enumerate(relations, start=1):
                unit = {
                    'customer': customer,
                    'start': log_start,
                    'end': log_end,
                    'reference': reference,
                }
                with logging_context(
                    report_type,
                    f'Customer: {customer["description"].strip()} | {reference}',
                ):
                    log_query(
                        report_type,
                        unit,
                        f'Starting customer {index}/{len(relations)}.',
                    )
                    access_customer_account(session, customer, **options)
                    arguments = merge_config(options, request)
                    mode = configuration['mode']
                    if mode == 'generation':
                        process_id = request_report_generation(session, **arguments)
                        poll_options = merge_config(
                            dict(
                                options,
                                generation_timeout=generation_timeout,
                                poll_interval=poll_interval,
                            ),
                            configuration.get('query', {}),
                        )
                        url = poll_report_generation(
                            session, process_id, **poll_options
                        )
                        data = download_report(url, **options)
                    elif mode == 'paginated':
                        data = collect_paginated_data(
                            session,
                            page_size=page_size,
                            report_type=report_type,
                            customer=customer,
                            downloads_dir=downloads_dir,
                            collected_at=collected_at,
                            **arguments,
                        )
                    elif mode == 'export':
                        data = export_report(session, **arguments)
                    else:
                        raise ValueError(f'Unknown collection mode: {mode}')
                    if mode != 'paginated':
                        save_raw_file(
                            data,
                            report_type,
                            customer,
                            format=configuration['format'],
                            downloads_dir=downloads_dir,
                            collected_at=collected_at,
                        )
                    frames.append(
                        TRANSFORMERS[report_type](data, customer, configuration)
                    )
                    log_query(
                        report_type,
                        unit,
                        f'Customer {index}/{len(relations)} completed: {len(frames[-1])} transformed rows.',
                    )
            combined = pl.concat(frames, how='diagonal_relaxed')
            log_message(
                None,
                f'Collection and transformation completed: {len(combined)} rows from {len(relations)} customers.',
            )
            return combined


def run_job(
    report_type: str,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    *,
    database_url: str | None = None,
    output_dir: str | Path | None = None,
    config: Mapping | None = None,
    job_attempts: int = 3,
    job_interval: float = 20,
    **parameters: Any,
) -> dict:
    """
    Collect a report, save its output and log the result locally.

    Args:
        report_type (str): Report key in REPORTS.
        start_date (datetime | None): Collection start; None uses report defaults.
        end_date (datetime | None): Collection end; None uses report defaults.
        database_url (str | None): Optional SQLAlchemy URL; None saves a local CSV.
        output_dir (str | Path | None): Processed CSV output directory.
        config (Mapping | None): Report configuration overrides.
        job_attempts (int): Maximum attempts for the complete job.
        job_interval (float): Delay between job attempts, in seconds.
        parameters (Any): Additional collection and retry options.

    Returns:
        dict: Status, message, row count and local output path when applicable.

    Raises:
        ValueError: If the report, table name or job retry limits are invalid.
    """
    with logging_context(report_type, describe_period(start_date, end_date)):
        if job_attempts < 1 or job_interval < 0:
            raise ValueError('Use job_attempts >= 1 and job_interval >= 0.')
        configuration = get_config(report_type, config)
        table = configuration['table']
        validate_table(table)
        job = f'conta_azul_mais:{table}'
        start = monotonic()
        log_message(None, f'Starting job: {job}.')
        status, rows, output, detail = 0, 0, None, ''
        with _execution_lock:
            for attempt in range(1, job_attempts + 1):
                try:
                    dataframe = collect_report(
                        report_type,
                        start_date,
                        end_date,
                        config=configuration,
                        **parameters,
                    )
                    output = save_report(
                        dataframe,
                        table,
                        database_url,
                        output_dir=output_dir,
                        attempts=parameters.get('attempts', 3),
                        interval=parameters.get('interval', 10),
                        context=f'{REPORT_NAMES.get(report_type, report_type)} | {describe_period(start_date, end_date)}',
                    )
                except Exception as error:
                    detail = (
                        describe_error(error)
                        if isinstance(error, BrowserExecutableError)
                        else type(error).__name__
                    )
                    if (
                        isinstance(error, PermissionError)
                        and parameters.get('session') is None
                    ):
                        close_session()
                    log_message(
                        None,
                        f'Job {job}: attempt {attempt}/{job_attempts} failed: {detail}.',
                        level=logging.ERROR,
                    )
                    if isinstance(error, BrowserExecutableError):
                        break
                    if attempt < job_attempts:
                        sleep(job_interval)
                else:
                    status, rows = 1, len(dataframe)
                    break
        message = (
            f'Job {job} completed successfully.'
            if status
            else f'Job {job} failed: {detail}.'
        )
        message += f' Finished in {monotonic() - start:.2f} seconds at {datetime.now(TIMEZONE):%d/%m/%Y %H:%M:%S}.'
        log_message(
            None,
            message,
            level=logging.INFO if status else logging.ERROR,
            separator=True,
        )
        return {
            'status': status,
            'message': message,
            'rows': rows,
            'output': str(output) if output else None,
        }


async def run_async_job(
    report_type: str,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run a job in a worker thread without blocking the asynchronous event loop.

    Args:
        report_type (str): Report key in REPORTS.
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await asyncio.to_thread(
        run_job, report_type, start_date, end_date, **parameters
    )


async def run_async_detailed_service_report(
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run the detailed service report collection asynchronously.

    Args:
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await run_async_job(
        'detailed_service_report', start_date, end_date, **parameters
    )


async def run_async_financial_transactions(
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run the financial transactions collection asynchronously.

    Args:
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await run_async_job(
        'financial_transactions', start_date, end_date, **parameters
    )


async def run_async_accounts_receivable(
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run the accounts receivable collection asynchronously.

    Args:
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await run_async_job(
        'accounts_receivable', start_date, end_date, **parameters
    )


async def run_async_cash_flow(
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run the cash flow collection asynchronously.

    Args:
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await run_async_job('cash_flow', start_date, end_date, **parameters)


async def run_async_accounts_payable(
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run the accounts payable collection asynchronously.

    Args:
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await run_async_job('accounts_payable', start_date, end_date, **parameters)


async def run_async_customers(
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run the customers collection asynchronously.

    Args:
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await run_async_job('customers', start_date, end_date, **parameters)


async def run_async_income_statement(
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    **parameters: Any,
) -> dict:
    """
    Run the income statement collection asynchronously.

    Args:
        start_date (datetime | None): Collection start; None uses the configured default.
        end_date (datetime | None): Collection end; None uses the configured default.
        parameters (Any): Additional collection options.

    Returns:
        dict: Job status, final message, row count and local output path when applicable.
    """
    return await run_async_job('income_statement', start_date, end_date, **parameters)


def main(arguments: list[str] | None = None) -> None:
    """
    Run selected reports or default to reports with all required inputs.

    Args:
        arguments (list[str] | None): CLI arguments; None uses the process arguments.

    Returns:
        None: Run selected reports and close the shared session.

    Raises:
        SystemExit: If arguments are invalid or any selected job fails.
    """
    parser = argparse.ArgumentParser(description='Conta Azul Mais report scraper')
    parser.add_argument(
        '--reports',
        '--report',
        dest='reports',
        action='extend',
        nargs='+',
        choices=['all', *REPORTS],
        help='Space-separated report keys, or all for the full catalog. Defaults to configured reports.',
    )
    parser.add_argument(
        '--report-id',
        action='append',
        default=[],
        metavar='REPORT=ID',
        help='Identifier for a generated report. Repeat for multiple reports.',
    )
    parser.add_argument(
        '--table',
        action='append',
        default=[],
        metavar='REPORT=TABLE',
        help='Override the destination table or CSV filename prefix for a report.',
    )
    parser.add_argument('--timeout', type=float, default=90)
    parser.add_argument('--generation-timeout', type=float, default=300)
    parser.add_argument(
        '--output-dir', type=Path, help='Directory for processed CSV reports.'
    )
    parser.add_argument(
        '--database-url',
        default=os.getenv('DATABASE_URL') or None,
        help='Optional SQLAlchemy URL; defaults to DATABASE_URL from .env.',
    )
    options = parser.parse_args(arguments)
    generated = {
        report_type
        for report_type, config in REPORTS.items()
        if '{report_id}' in config.get('request', {}).get('url', '')
    }
    report_ids = {}
    tables = {}
    for flag, values, allowed, overrides in (
        ('--report-id', options.report_id, generated, report_ids),
        ('--table', options.table, REPORTS, tables),
    ):
        for entry in values:
            report_type, separator, value = entry.partition('=')
            if not separator or not value or report_type not in allowed:
                parser.error(
                    f'{flag} requires a valid report key and value joined by =.'
                )
            if report_type in overrides:
                parser.error(f'{flag} was specified more than once for {report_type}.')
            overrides[report_type] = value
    if not options.reports:
        reports = [
            report_type
            for report_type in REPORTS
            if report_type not in generated or report_type in report_ids
        ]
    elif 'all' in options.reports:
        reports = list(REPORTS)
    else:
        reports = list(dict.fromkeys(options.reports))
    unselected = (report_ids.keys() | tables.keys()) - set(reports)
    if unselected:
        parser.error(
            f'Options supplied for reports not selected: {", ".join(sorted(unselected))}.'
        )
    configs = {}
    for report_type in reports:
        config = {}
        try:
            if report_type in generated:
                config['request'] = {'report_id': report_ids.get(report_type)}
                get_config(report_type, config)
            if report_type in tables:
                validate_table(tables[report_type])
                config['table'] = tables[report_type]
        except ValueError as error:
            parser.error(str(error))
        if config:
            configs[report_type] = config
    report_names = '; '.join(
        f'{REPORT_NAMES.get(report_type, report_type)} ({report_type})'
        for report_type in reports
    )
    log_message(
        None, f'Reports selected for this run ({len(reports)}): {report_names}.'
    )
    failed = False
    try:
        for report_type in reports:
            result = run_job(
                report_type,
                timeout=options.timeout,
                generation_timeout=options.generation_timeout,
                output_dir=options.output_dir,
                database_url=options.database_url,
                **({'config': configs[report_type]} if report_type in configs else {}),
            )
            failed = not result['status'] or failed
    finally:
        close_session()
    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
