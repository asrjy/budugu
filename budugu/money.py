"""Read aggregate Fold spending snapshots and queue the daily report."""
import json
import os
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

SOURCES = {'bank': 'Bank accounts', 'credit_card': 'Credit cards'}


def render(now, snapshot_path):
    if not snapshot_path:
        return 'Fold spending is not connected.'
    try:
        snapshot = json.loads(Path(snapshot_path).read_bytes())
        checked = datetime.fromisoformat(snapshot['checked'])
        if checked.tzinfo is None:
            raise ValueError()
        if checked.astimezone(now.tzinfo).date() != now.date() or not timedelta(0) <= now - checked <= timedelta(minutes=45):
            return 'Today’s Fold spending data is unavailable or out of date.'
        totals = {key: snapshot['paisa'][key] for key in SOURCES}
        if any(type(value) is not int or value < 0 for value in totals.values()):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        return 'Today’s Fold spending data is unavailable.'
    total = sum(totals.values())
    if not total:
        return 'No spending recorded today in Fold.'
    lines = [f'Spent today · ₹{Decimal(total) / 100:,.2f}']
    lines.extend(f'{label} · ₹{Decimal(totals[key]) / 100:,.2f}'
                 for key, label in SOURCES.items() if totals[key])
    lines.append(f'Fold-linked accounts only · as of {checked.astimezone(now.tzinfo):%H:%M}')
    return '\n'.join(lines)


def daily_report(store, now):
    snapshot = os.environ.get('BUDUGU_FOLD_SNAPSHOT')
    day = now.date().isoformat()
    if not snapshot or not store.get('owner') or store.get('fold_report_day') == day:
        return
    if now.time() < time.fromisoformat(os.environ.get('BUDUGU_FOLD_REPORT_TIME', '23:45')):
        return
    store.say(render(now, snapshot))
    store.set('fold_report_day', day)
