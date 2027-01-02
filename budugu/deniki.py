"""Keep a copy of the paired Android ledger and deliver expense requests."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

from .history import run_once


MAX_PAISE = 999_999_999_999
MAX_BODY = 16 * 1024 * 1024
FRESHNESS = timedelta(minutes=30)


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS deniki_connection (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            ledger_id TEXT NOT NULL,
            first_day TEXT NOT NULL,
            credential TEXT,
            observed_at INTEGER,
            snapshot TEXT,
            catalog TEXT
        );
        CREATE TABLE IF NOT EXISTS deniki_pairing (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            code TEXT NOT NULL,
            expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deniki_expenses (
            id TEXT PRIMARY KEY,
            occurred_at INTEGER NOT NULL,
            amount_paise INTEGER NOT NULL,
            payee TEXT NOT NULL,
            source TEXT NOT NULL,
            category TEXT NOT NULL,
            note TEXT NOT NULL,
            tags TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS deniki_expense_time ON deniki_expenses(occurred_at);
        CREATE TABLE IF NOT EXISTS deniki_requests (
            id TEXT PRIMARY KEY,
            occurred_at INTEGER NOT NULL,
            amount_paise INTEGER NOT NULL,
            payee TEXT NOT NULL,
            source_id TEXT NOT NULL,
            category_id TEXT NOT NULL,
            note TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued'
        );
        CREATE INDEX IF NOT EXISTS deniki_requests_status ON deniki_requests(status);
        CREATE TABLE IF NOT EXISTS deniki_drafts (
            id TEXT PRIMARY KEY,
            created INTEGER NOT NULL,
            content TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
        );
    """)
    columns = {row[1] for row in db.execute('PRAGMA table_info(deniki_requests)')}
    for name, default in (('tag_ids', '[]'), ('new_tags', '[]'), ('new_category', '')):
        if name not in columns:
            db.execute(f"ALTER TABLE deniki_requests ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def connection(db):
    return db.execute('SELECT * FROM deniki_connection WHERE id=1').fetchone()


def milliseconds(instant):
    return int(instant.timestamp() * 1000)


def day_start(day, zone):
    return milliseconds(datetime.combine(day, time.min, zone))


def money(paise):
    return f'₹{Decimal(paise) / 100:,.2f}'


def field(value, limit, *, optional=False):
    if not isinstance(value, str) or len(value) > limit or (not optional and not value.strip()):
        raise ValueError('Invalid Deniki text field.')
    return value


def paise(value):
    if type(value) is not int or not 0 < value <= MAX_PAISE:
        raise ValueError('Enter a positive amount with up to two decimal places.')
    return value


def pairing_code(db, now):
    code = secrets.token_urlsafe(18)
    db.execute('INSERT OR REPLACE INTO deniki_pairing VALUES (1,?,?)',
               (fingerprint(code), int(now.timestamp()) + 600))
    return code


def pair(db, body, now):
    ledger_id = field(body['ledger_id'], 80)
    credential = field(body['credential'], 100)
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', credential):
        raise ValueError('Invalid device credential.')
    digest = fingerprint(credential)
    linked = connection(db)
    if not (linked and linked['ledger_id'] == ledger_id and linked['credential']
            and hmac.compare_digest(linked['credential'], digest)):
        pairing = db.execute('SELECT * FROM deniki_pairing WHERE id=1').fetchone()
        code = fingerprint(field(body['code'], 100))
        if not pairing or pairing['expires'] <= now.timestamp() or not hmac.compare_digest(pairing['code'], code):
            raise PermissionError('Use a current pairing code from /deniki pair.')
        if linked and linked['ledger_id'] != ledger_id:
            raise PermissionError('This Budugu is paired with a different Deniki ledger.')
        db.execute("""INSERT INTO deniki_connection(id,ledger_id,first_day,credential) VALUES (1,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET credential=excluded.credential, observed_at=NULL""",
                   (ledger_id, now.date().isoformat(), digest))
        db.execute('DELETE FROM deniki_pairing')
    return {'first_day': connection(db)['first_day'], 'zone': str(now.tzinfo)}


def catalog_rows(items):
    if not isinstance(items, list):
        raise ValueError('Invalid Deniki catalog.')
    result = {}
    for item in items:
        key = field(item['id'], 100)
        if key in result:
            raise ValueError('Duplicate Deniki catalog ID.')
        result[key] = field(item['name'], 1000)
    return result


def replace_snapshot(db, rows, catalog, cutoff, digest):
    sources = catalog_rows(catalog['sources'])
    categories = catalog_rows(catalog['categories'])
    if catalog['default_source'] is not None and catalog['default_source'] not in sources:
        raise ValueError('Invalid Deniki default source.')
    parsed = {}
    if not isinstance(rows, list):
        raise ValueError('Invalid Deniki snapshot.')
    for row in rows:
        key = field(row['id'], 100)
        occurred = row['occurred_at']
        if key in parsed or type(occurred) is not int or not cutoff <= occurred < 253402300800000:
            raise ValueError('Invalid Deniki entry identity or time.')
        tags = row['tags']
        if not isinstance(tags, list):
            raise ValueError('Invalid Deniki tags.')
        parsed[key] = (key, occurred, paise(row['amount_paise']), field(row['payee'], 5000),
                       field(row['source'], 1000, optional=True), field(row['category'], 1000, optional=True),
                       field(row['note'], 10000, optional=True), json.dumps([field(tag, 100) for tag in tags]))
    db.execute('DELETE FROM deniki_expenses')
    db.executemany('INSERT INTO deniki_expenses VALUES (?,?,?,?,?,?,?,?)', parsed.values())
    payees = catalog.get('payees', [])
    if not isinstance(payees, list):
        raise ValueError('Invalid Deniki payees.')
    catalog = {'sources': sources, 'categories': categories, 'default_source': catalog['default_source'],
               'tags': catalog_rows(catalog.get('tags', [])), 'payees': [field(p, 5000) for p in payees],
               'tag_writes': catalog.get('tag_writes') is True, 'category_writes': catalog.get('category_writes') is True}
    db.execute('UPDATE deniki_connection SET snapshot=?, catalog=? WHERE id=1', (digest, json.dumps(catalog)))


def authorized_connection(db, credential):
    linked = connection(db)
    if not (linked and linked['credential'] and hmac.compare_digest(linked['credential'], fingerprint(credential))):
        raise PermissionError('Pair Deniki with Budugu to sync.')
    return linked


def synchronize(db, credential, body, now):
    linked = authorized_connection(db, credential)
    observed = body['observed_at']
    observed_now = milliseconds(now)
    if type(observed) is not int or not observed_now - 300_000 <= observed <= observed_now + 300_000:
        raise ValueError('Check that the phone clock is set automatically.')
    observed = min(observed, observed_now)
    if linked['observed_at'] is not None and observed < linked['observed_at']:
        raise ValueError('A newer Deniki snapshot has already arrived.')
    digest = field(body['snapshot_id'], 64)
    if digest != linked['snapshot']:
        if 'snapshot' not in body:
            return {'needs_snapshot': True}
        snapshot = body['snapshot']
        cutoff = day_start(date.fromisoformat(linked['first_day']), now.tzinfo)
        replace_snapshot(db, snapshot['expenses'], snapshot['catalog'], cutoff, digest)
    db.execute('UPDATE deniki_connection SET observed_at=? WHERE id=1', (observed,))
    receipts = body.get('receipts', [])
    if not isinstance(receipts, list) or len(receipts) > 20:
        raise ValueError('Invalid Deniki receipts.')
    for receipt in receipts:
        accept_receipt(db, receipt)
    catalog = json.loads(connection(db)['catalog'])
    requests = [{**dict(row), 'tag_ids': json.loads(row['tag_ids']), 'new_tags': json.loads(row['new_tags'])} for row in db.execute(
        """SELECT id,occurred_at,amount_paise,payee,source_id,category_id,note,tag_ids,new_tags,new_category
           FROM deniki_requests WHERE status='queued' AND (? OR (tag_ids='[]' AND new_tags='[]'))
           AND (? OR new_category='') ORDER BY rowid LIMIT 20""",
        (catalog.get('tag_writes', False), catalog.get('category_writes', False)))]
    return {'requests': requests}


def accept_receipt(db, receipt):
    key = field(receipt['id'], 100)
    saved = receipt['saved']
    if type(saved) is not bool:
        raise ValueError('Invalid Deniki receipt.')
    error = '' if saved else field(receipt['error'], 240)
    row = db.execute("SELECT * FROM deniki_requests WHERE id=? AND status='queued'", (key,)).fetchone()
    if row:
        db.execute('UPDATE deniki_requests SET status=? WHERE id=?', ('saved' if saved else 'rejected', key))
        label = f"{money(row['amount_paise'])} at {row['payee']}"
        reply = f'Saved in Deniki. {label}.' if saved else f'Deniki could not save {label}. {error}'
        db.execute('INSERT INTO outbox(body) VALUES (?)', (reply,))


def current_catalog(db):
    linked = connection(db)
    if not linked or not linked['credential']:
        raise ValueError('Connect Deniki with /deniki pair first.')
    if not linked['catalog']:
        raise ValueError('Open Deniki and sync once to load its sources and categories.')
    return json.loads(linked['catalog'])


def options(db):
    catalog = current_catalog(db)
    return {'sources': list(catalog['sources'].values()), 'categories': list(catalog['categories'].values()),
            'default_source': catalog['sources'].get(catalog['default_source']),
            'tags': list(catalog.get('tags', {}).values()), 'tag_writes': catalog.get('tag_writes', False),
            'category_writes': catalog.get('category_writes', False)}


def select_option(items, name, label):
    if name:
        for key, value in items.items():
            if value.casefold() == name.strip().casefold():
                return key
    choices = ', '.join(items.values())[:350]
    raise ValueError(f'Choose an active Deniki {label}. {choices}' if choices else f'Add a {label} in Deniki and sync first.')


def queue_expense(db, action, now, *, request_id=None):
    catalog = current_catalog(db)
    amount = paise(action['amount_paise'])
    payee = field(action['payee'], 240).strip()
    note = field(action.get('note', ''), 1000, optional=True).strip()
    source = field(action.get('source') or '', 1000, optional=True)
    category = field(action.get('category') or '', 1000, optional=True)
    source_id = select_option(catalog['sources'], source, 'source')
    new_category = field(action.get('new_category') or '', 80, optional=True).strip()
    if new_category and not catalog.get('category_writes'):
        raise ValueError('Update Deniki and sync to create categories from Telegram.')
    category_id = '' if new_category else select_option(catalog['categories'], category, 'category')
    day = date.fromisoformat(action.get('day') or now.date().isoformat())
    first = date.fromisoformat(connection(db)['first_day'])
    if not first <= day <= now.date():
        raise ValueError(f'Choose an expense date from {first} through today.')
    occurred = now if day == now.date() else datetime.combine(day, time(12), now.tzinfo)
    tags, new_tags = action.get('tag_ids', []), action.get('new_tags', [])
    if (tags or new_tags) and not catalog.get('tag_writes'):
        raise ValueError('Update Deniki and sync to add tags from Telegram.')
    if any(key not in catalog.get('tags', {}) for key in tags):
        raise ValueError('A selected tag is no longer active in Deniki.')
    key = request_id or str(uuid4())
    db.execute('''INSERT INTO deniki_requests(id,occurred_at,amount_paise,payee,source_id,category_id,note,tag_ids,new_tags,new_category)
                  VALUES (?,?,?,?,?,?,?,?,?,?)''',
               (key, milliseconds(occurred), amount, payee, source_id, category_id, note,
                json.dumps(tags), json.dumps(new_tags), new_category))
    return {'status': 'queued', 'id': key, 'message': f'Queued for Deniki. {money(amount)} at {payee}.'}


def read_expenses(db, start, end, now, limit=100):
    first = date.fromisoformat(start or now.date().isoformat())
    last = date.fromisoformat(end or first.isoformat())
    if not 0 <= (last - first).days <= 366:
        raise ValueError('Choose a spending period of up to 367 days.')
    linked = connection(db)
    if not linked or linked['observed_at'] is None:
        return {'status': 'unavailable', 'message': 'Deniki has no recent sync. Open Deniki and sync to check.', 'expenses': []}
    observed = datetime.fromtimestamp(linked['observed_at'] / 1000, now.tzinfo)
    covered_from = date.fromisoformat(linked['first_day'])
    start_ms = day_start(max(first, covered_from), now.tzinfo)
    end_ms = day_start(last + timedelta(days=1), now.tzinfo)
    where = 'WHERE occurred_at>=? AND occurred_at<?'
    bounds = (start_ms, end_ms)
    count, total = db.execute(f'SELECT COUNT(*),COALESCE(SUM(amount_paise),0) FROM deniki_expenses {where}', bounds).fetchone()
    rows = db.execute(f'SELECT * FROM deniki_expenses {where} ORDER BY occurred_at DESC,id LIMIT ?', (*bounds, limit))
    return {'status': 'ok', 'first_day': covered_from.isoformat(), 'synced_at': observed.isoformat(),
            'stale': now - observed > FRESHNESS, 'count': count, 'amount_paise': total,
            'expenses': [{**dict(row), 'tags': json.loads(row['tags']),
                          'day': datetime.fromtimestamp(row['occurred_at'] / 1000, now.tzinfo).date().isoformat()} for row in rows]}


def command(store, args, now, operation_id=None):
    text = args.strip().lower()
    if text == 'pair':
        if not os.environ.get('BUDUGU_DENIKI_PORT'):
            return 'The Deniki sync endpoint is disabled on this Budugu instance.'
        # A pairing code is ephemeral. Keep the plaintext out of operation history.
        return f'Deniki pairing code, valid for 10 minutes\n{pairing_code(store.db, now)}'
    if text == 'disconnect':
        def disconnect():
            store.db.execute('UPDATE deniki_connection SET credential=NULL, observed_at=NULL WHERE id=1')
            store.db.execute('DELETE FROM deniki_pairing')
            return 'Deniki device access revoked.'
        return run_once(store.db, operation_id, {'type': 'deniki_disconnect'}, disconnect)
    if text.startswith('remind '):
        value = text.removeprefix('remind ').strip()
        if value != 'off' and not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value):
            return 'Use /deniki remind HH:MM or /deniki remind off.'
        def set_reminder():
            store.set('deniki_reminder', None if value == 'off' else value)
            return 'Deniki reminders are off.' if value == 'off' else f'Deniki checks for missing expenses at {value} ({now.tzinfo}).'
        return run_once(store.db, operation_id, {'type': 'deniki_remind', 'time': value}, set_reminder)
    today = now.date()
    periods = {'': (today, today), 'today': (today, today),
               'yesterday': (today - timedelta(days=1), today - timedelta(days=1)),
               'week': (today - timedelta(days=today.weekday()), today),
               'month': (today.replace(day=1), today)}
    if text in periods:
        first, last = periods[text]
    else:
        try:
            first = last = date.fromisoformat(text)
        except ValueError:
            return 'Use /deniki [today|yesterday|week|month|YYYY-MM-DD], /deniki pair, /deniki disconnect or /deniki remind HH:MM.'
    data = read_expenses(store.db, first.isoformat(), last.isoformat(), now, limit=12)
    if data['status'] != 'ok':
        return data['message']
    if last.isoformat() < data['first_day']:
        return f"Deniki history starts on {data['first_day']}."
    label = f'{first:%d %b}' if first == last else f'{first:%d %b}–{last:%d %b}'
    lines = [f"Deniki · {label} · {money(data['amount_paise'])} across {data['count']} expenses"]
    if first.isoformat() < data['first_day']:
        lines.append(f"Coverage starts {data['first_day']}.")
    lines.extend(f"{r['day']} · {money(r['amount_paise'])} · {r['payee'][:100]} · {r['category'][:60]}" for r in data['expenses'])
    if data['count'] > len(data['expenses']):
        lines.append('Showing the latest 12 expenses.')
    synced = datetime.fromisoformat(data['synced_at'])
    lines.append(f"Last synced {synced:%d %b %H:%M}" + (' · sync out of date' if data['stale'] else ''))
    return '\n'.join(lines)


def remind(store, now):
    at = store.get('deniki_reminder')
    linked = connection(store.db)
    today = now.date()
    if not at or not linked or not linked['credential'] or not linked['observed_at']:
        return
    due = datetime.combine(today, time.fromisoformat(at), now.tzinfo)
    observed = datetime.fromtimestamp(linked['observed_at'] / 1000, now.tzinfo)
    if not due <= observed <= now or now - observed > FRESHNESS or store.get('deniki_reminded') == today.isoformat():
        return
    bounds = (day_start(today, now.tzinfo), day_start(today + timedelta(days=1), now.tzinfo))
    active = store.db.execute('SELECT 1 FROM deniki_expenses WHERE occurred_at>=? AND occurred_at<? LIMIT 1', bounds).fetchone()
    pending = store.db.execute("SELECT 1 FROM deniki_requests WHERE status='queued' AND occurred_at>=? AND occurred_at<? LIMIT 1", bounds).fetchone()
    if not active and not pending:
        store.say('You haven’t logged any expenses in Deniki today.')
        store.set('deniki_reminded', today.isoformat())


class DenikiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, db_path, zone):
        self.db_path = db_path
        self.zone = zone
        super().__init__(('127.0.0.1', port), DenikiHandler)

    def start(self):
        Thread(target=self.serve_forever, daemon=True).start()


class DenikiHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, result):
        data = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def do_POST(self):
        if self.path not in ('/v1/deniki/pair', '/v1/deniki/sync'):
            return self.reply(404, {'error': 'Unknown Deniki endpoint.'})
        try:
            pairing = self.path.endswith('/pair')
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= (4096 if pairing else MAX_BODY):
                return self.reply(413, {'error': 'Deniki request size is out of range.'})
            scheme, _, token = self.headers.get('Authorization', '').partition(' ')
            if not pairing and (scheme != 'Bearer' or len(token) != 43):
                raise PermissionError('Pair Deniki with Budugu to sync.')
            self.connection.settimeout(15)
            with closing(sqlite3.connect(self.server.db_path, timeout=8)) as db, db:
                db.row_factory = sqlite3.Row
                if not pairing:
                    authorized_connection(db, token)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('Expected a Deniki JSON object.')
                db.execute('BEGIN IMMEDIATE')
                now = datetime.now(self.server.zone)
                result = pair(db, body, now) if pairing else synchronize(db, token, body, now)
        except PermissionError as exc:
            return self.reply(403, {'error': str(exc)})
        except (ValueError, KeyError, TypeError, OverflowError, OSError, RecursionError):
            return self.reply(400, {'error': 'Invalid Deniki request. Check the connection and phone clock.'})
        except sqlite3.Error:
            return self.reply(503, {'error': 'Deniki sync is temporarily unavailable.'})
        return self.reply(200, result)
