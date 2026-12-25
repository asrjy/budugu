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
from pathlib import Path

from mcp import Client
from mcp.types import TextContent
from mcp.client.oauth import BrowserAuth, FileOAuthStore, ServerSettings

SERVER_URL = 'https://mcp.fold.money/mcp'


def fold_auth():
    directory = os.environ.get('BUDUGU_FOLD_OAUTH_DIR')
    if not directory:
        sys.path.insert(0, os.environ.get('BUDUGU_FOLD_SCRIPTS', os.path.expanduser('~/Documents/Dev/money')))
        from fold_balance import fold_auth as mac_auth
        return mac_auth()

    async def prompt(url):
        if '--authorize' not in sys.argv:
            raise RuntimeError('Fold needs reauthorization.')
        print(url, file=sys.stderr, flush=True)

    root = Path(directory)
    store = FileOAuthStore(root/'tokens', encryption_key=(root/'key').read_text().strip())
    return BrowserAuth('Budugu VM', store=store, redirect_uri='http://127.0.0.1:8769/{issuer_hash}/callback',
                       server_settings={SERVER_URL: ServerSettings(scopes=['mcp:read','offline_access'])},
                       open_url=prompt)


async def call_fold_tool(client, name, arguments):
    result = await client.call_tool(name, arguments)
    if result.is_error:
        raise RuntimeError('Fold rejected its read request.')
    if isinstance(result.structured_content, dict):
        return result.structured_content
    if len(result.content) == 1 and isinstance(result.content[0], TextContent):
        return json.loads(result.content[0].text)
    raise RuntimeError('Unreadable Fold response.')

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
        print(json.dumps(asyncio.run(asyncio.wait_for(snapshot(datetime.now(INDIA)), timeout=300 if "--authorize" in sys.argv else 40))))
    except Exception:
        sys.exit('Fold snapshot refresh failed.')
