"""Read Fold aggregate snapshots and queue the midnight report."""
import json
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

SOURCES = {'bank': 'Bank accounts', 'credit_card': 'Credit cards'}
USAGE = 'Use /money, /money yesterday, /money week, /money month, /money YYYY-MM-DD, or /money YYYY-MM-DD to YYYY-MM-DD.'


def period(today, query):
    query = query.strip().lower()
    if query in ('', 'today'):
        return today, today, 'today'
    if query == 'yesterday':
        day = today - timedelta(days=1)
        return day, day, 'yesterday'
    if query == 'week':
        return today - timedelta(days=today.weekday()), today, 'this week'
    if query == 'month':
        return today.replace(day=1), today, 'this month'
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2})(?:\s+(?:to\s+)?(\d{4}-\d{2}-\d{2}))?', query)
    if not match:
        raise ValueError()
    first = date.fromisoformat(match[1])
    last = date.fromisoformat(match[2]) if match[2] else first
    if not first <= last <= today or (last-first).days >= 366:
        raise ValueError()
    label = first.isoformat() if last == first else f'{first.isoformat()} to {last.isoformat()}'
    return first, last, label


def load(now, snapshot_path):
    snapshot = json.loads(Path(snapshot_path).read_bytes())
    checked = datetime.fromisoformat(snapshot['checked'])
    if checked.tzinfo is None or not timedelta(0) <= now - checked <= timedelta(minutes=45):
        raise ValueError()
    return checked.astimezone(now.tzinfo), snapshot


def render(now, snapshot_path, query='', *, closed=False):
    try:
        first, last, label = period(now.date(), query)
    except ValueError:
        return USAGE
    if not snapshot_path:
        return 'Fold spending is not connected.'
    try:
        checked, snapshot = load(now, snapshot_path)
        if checked.date() < last or (closed and checked.date() <= last):
            raise ValueError()
        days = snapshot.get('days', {checked.date().isoformat(): snapshot.get('paisa')})
        totals = dict.fromkeys(SOURCES, 0)
        accounts = {source:{} for source in SOURCES}
        for i in range((last-first).days+1):
            key = (first+timedelta(days=i)).isoformat()
            if key not in days:
                return f'Fold history does not cover every date in {label}.'
            for source in SOURCES:
                value = days[key][source]
                if type(value) is not int or value < 0:
                    raise ValueError()
                totals[source] += value
                remaining = value
                for name, amount in days[key].get('accounts', {}).get(source, {}).items():
                    if type(amount) is not int or not 0 <= amount <= remaining:
                        raise ValueError()
                    remaining -= amount
                    accounts[source][name] = accounts[source].get(name, 0) + amount
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return 'Fold spending data is unavailable or out of date.'
    total = sum(totals.values())
    if not total:
        return f'No spending recorded in Fold for {label}.'
    lines = [f'Fold spending · {label} · ₹{Decimal(total) / 100:,.2f}']
    for source, group in SOURCES.items():
        if not totals[source]:
            continue
        named = accounts[source]
        lines.append(f'{group} · ₹{Decimal(totals[source]) / 100:,.2f}')
        for name, amount in sorted(named.items(), key=lambda item: (-item[1], item[0])):
            if amount:
                lines.append(f'  {name} · ₹{Decimal(amount) / 100:,.2f}')
        remainder = totals[source] - sum(named.values())
        if remainder > 0:
            lines.append(f'  Account details unavailable · ₹{Decimal(remainder) / 100:,.2f}')
    lines.append(f'Fold-linked accounts only · as of {checked:%d %b %H:%M}')
    return '\n'.join(lines)


def daily_report(store, now):
    snapshot = os.environ.get('BUDUGU_FOLD_SNAPSHOT')
    today = now.date().isoformat()
    if not snapshot or not store.get('owner') or store.get('fold_midnight_report_day') == today or now.hour != 0:
        return
    try:
        checked, data = load(now, snapshot)
        yesterday = (now.date()-timedelta(days=1)).isoformat()
        ready = checked.date() == now.date() and yesterday in data.get('days', {})
    except (AttributeError, OSError, ValueError, TypeError, KeyError):
        ready = False
    if not ready and now.minute < 5:
        return
    store.say(render(now, snapshot, 'yesterday', closed=True))
    store.set('fold_midnight_report_day', today)
