# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.4.1", "keyring>=25,<26"]
# ///
"""Read Fold on the Mac and output only aggregate spending in paisa."""
import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

sys.path.insert(0, os.environ.get('BUDUGU_FOLD_SCRIPTS', os.path.expanduser('~/Documents/Dev/money')))
from fold_balance import Client, SERVER_URL, call_fold_tool, fold_auth

INDIA = ZoneInfo('Asia/Kolkata')


async def snapshot(now):
    day = now.date()
    totals = {'bank': 0, 'credit_card': 0}
    filters = {'sources': list(totals), 'type': 'debit', 'exclude_non_cashflow': True,
               'limit': 100, 'start_date': (day - timedelta(days=1)).isoformat(),
               'end_date': (day + timedelta(days=1)).isoformat()}
    ids, cursors = set(), set()
    async with Client(SERVER_URL, auth=fold_auth()) as client:
        while True:
            page = await call_fold_tool(client, 'list_transactions', filters)
            for row in page['transactions'] or []:
                if row['id'] in ids or row['split_type'] == 'CHILD' or row['excluded_from_cash_flow']:
                    continue
                stamp = datetime.fromisoformat(row['date'])
                if stamp.tzinfo is None:
                    raise ValueError('Missing transaction time zone')
                if stamp.astimezone(INDIA).date() != day or row['type'].lower() != 'debit':
                    continue
                if row['currency'].upper() != 'INR':
                    raise ValueError('Unsupported currency')
                amount = Decimal(str(row['amount']))
                totals[row['source']] += int((abs(amount) * 100).quantize(Decimal('1')))
                ids.add(row['id'])
            cursor = page['next_cursor']
            if not cursor:
                break
            if cursor in cursors:
                raise ValueError('Repeated Fold page')
            cursors.add(cursor)
            filters['cursor'] = cursor
    return {'checked': now.astimezone(UTC).isoformat(), 'paisa': totals}


if __name__ == '__main__':
    try:
        print(json.dumps(asyncio.run(asyncio.wait_for(snapshot(datetime.now(INDIA)), timeout=40))))
    except Exception:
        sys.exit('Fold snapshot refresh failed.')
