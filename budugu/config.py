"""Runtime configuration shared by the worker and portable launcher."""
import os
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo


def local_zone():
    return ZoneInfo(os.environ.get('BUDUGU_TIMEZONE','Asia/Kolkata'))


def monthly_budget(default=8_000_000):
    value = os.environ.get('BUDUGU_MONTHLY_BUDGET_USD')
    if not value:
        return default
    try:
        amount = Decimal(value)
        if not amount.is_finite() or amount<Decimal('0.000001'):
            raise ValueError()
        return int(amount*1_000_000)
    except (InvalidOperation,ValueError) as exc:
        raise ValueError('BUDUGU_MONTHLY_BUDGET_USD must be a positive dollar amount.') from exc


def bridge_port(default=18769):
    port = int(os.environ.get('BUDUGU_BRIDGE_PORT',default))
    if not 1024<=port<=65535:
        raise ValueError('BUDUGU_BRIDGE_PORT must be between 1024 and 65535.')
    return port
