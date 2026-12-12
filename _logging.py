import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import struct_time
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo('America/Sao_Paulo')

LOGGER = logging.getLogger('conta_azul_mais.scraper')
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False
_log_context = ContextVar('conta_azul_mais_log_context', default=None)

REPORTS = {}


def configure_log_catalog(reports: dict) -> None:
    """
    Share report metadata with the logger without importing scraper dependencies.

    Args:
        reports (dict): Report catalog used to label logs.

    Returns:
        None: Store the catalog for subsequent log messages.
    """
    global REPORTS
    REPORTS = reports


def log_time(timestamp: float) -> struct_time:
    """
    Convert a Unix log timestamp to the configured Sao Paulo timezone.

    Args:
        timestamp (float): Unix timestamp of the log record.

    Returns:
        struct_time: Local time used by the log formatter.
    """
    return datetime.fromtimestamp(timestamp, TIMEZONE).timetuple()


def configure_logging(
    level: int | str = logging.INFO, path: str | Path | None = None
) -> logging.Logger:
    """
    Configure console logging and an optional rotating UTF-8 log file without duplicate handlers.

    Args:
        level (int | str): Minimum log severity.
        path (str | Path | None): Optional UTF-8 log file; None logs only to the console.

    Returns:
        logging.Logger: Project logger without duplicate handlers or root logger changes.
    """
    LOGGER.setLevel(level)
    LOGGER.propagate = False
    logging.getLogger('fastexcel.types.dtype').setLevel(logging.ERROR)
    format = logging.Formatter(
        '[%(asctime)s] [%(identification)s] [%(levelname)s] %(message)s',
        datefmt='%d/%m/%Y %H:%M:%S',
        defaults={'identification': 'Conta Azul Mais'},
    )
    format.converter = log_time
    if not any(
        getattr(handler, '_scraper_console', False) for handler in LOGGER.handlers
    ):
        handler = logging.StreamHandler(sys.stdout)
        handler._scraper_console = True
        handler.setFormatter(format)
        LOGGER.addHandler(handler)
    if path is not None:
        destination = Path(path).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not any(
            getattr(handler, 'baseFilename', None) == str(destination)
            for handler in LOGGER.handlers
        ):
            handler = RotatingFileHandler(
                destination, maxBytes=10 * 1024 * 1024, backupCount=3, encoding='utf-8'
            )
            handler.setFormatter(format)
            LOGGER.addHandler(handler)
    return LOGGER


@contextmanager
def logging_context(report_type: str, reference: str) -> Iterator[None]:
    """
    Temporarily associate the report and period with job logs, restoring context on exit.

    Args:
        report_type (str): Report key in REPORTS.
        reference (str): Period or identifier; an empty value uses the job context.

    Returns:
        Iterator[None]: Context restoring previous report identification when the job ends.
    """
    token = _log_context.set({'report_type': report_type, 'reference': reference})
    try:
        yield
    finally:
        _log_context.reset(token)


def log_message(
    report_type: str | None,
    message: str,
    reference: str = '',
    level: int = logging.INFO,
    separator: bool = False,
) -> None:
    """
    Log a message with report, period, timestamp and severity.

    Args:
        report_type (str | None): Report key in REPORTS.
        message (str): Progress or result message.
        reference (str): Period or identifier; an empty value uses the job context.
        level (int): Minimum log severity.
        separator (bool): Append a full-width separator and a blank line to the console message.

    Returns:
        None: Forward the message to the configured handlers.
    """
    if not LOGGER.handlers:
        configure_logging()
    context = _log_context.get() or {}
    report_type = report_type if report_type is not None else context.get('report_type')
    reference = reference or context.get('reference', '')
    name = REPORTS.get(report_type, {}).get('name', report_type or 'Conta Azul Mais')
    identification = f'{name} | {reference}' if reference else name
    identification = ' '.join(identification.splitlines())
    message = ' '.join(message.splitlines())
    extra = {
        'identification': identification,
        'report': report_type,
        'period': reference,
    }
    if separator:
        record = LOGGER.makeRecord(
            LOGGER.name, level, __file__, 0, message, (), None, extra=extra
        )
        console = next(
            (
                handler
                for handler in LOGGER.handlers
                if getattr(handler, '_scraper_console', False)
            ),
            LOGGER.handlers[0],
        )
        message = f'{message}\n{"-" * len(console.format(record))}\n'
    LOGGER.log(level, message, extra=extra)


def log_query(report_type: str, unit: dict, message: str) -> None:
    """
    Log query progress using the customer and period actually requested.

    Args:
        report_type (str): Report key in REPORTS.
        unit (dict): Customer, dates and reference for the current query.
        message (str): Progress or result message.

    Returns:
        None: Emit the message with available customer and period information.
    """
    references = []
    customer = unit.get('customer')
    if customer:
        references.append(f'Customer: {customer["description"].strip()}')
    references.append(
        unit.get('reference') or describe_period(unit.get('start'), unit.get('end'))
    )
    log_message(report_type, message, ' | '.join(references))


def describe_error(error: Exception) -> str:
    """
    Describe an exception using the first line of its original cause.

    Args:
        error (Exception): Exception raised during execution.

    Returns:
        str: First line of the original cause, or the exception type name.
    """
    rows = str(getattr(error, 'orig', error)).splitlines()
    return rows[0] if rows and rows[0] else type(error).__name__


def describe_period(start: datetime | None, end: datetime | None) -> str:
    """
    Format a date range or describe a collection without date limits.

    Args:
        start (datetime | None): Start date, or None for no lower bound.
        end (datetime | None): End date, or None for no upper bound.

    Returns:
        str: DD/MM/YYYY date range or a description of an unbounded period.
    """
    if start is not None and end is not None:
        return f'{start:%d/%m/%Y} to {end:%d/%m/%Y}'
    if start is not None:
        return f'from {start:%d/%m/%Y}'
    if end is not None:
        return f'until {end:%d/%m/%Y}'
    return 'full period'
