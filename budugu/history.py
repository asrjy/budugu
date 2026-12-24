"""Durable change history and idempotent tracker operations."""
import hashlib
import json
import uuid


# Schema names are fixed by this module. Never interpolate user-controlled SQL.
ENTITIES = {
    'entries': ('id', ('id', 'day', 'kind', 'tracker_id', 'body')),
    'memory': ('key', ('key', 'value')),
    'settings': ('key', ('key','value')),
    'trackers': ('id', ('id', 'label', 'kind', 'position', 'active')),
    'reminders': ('id', ('id', 'title', 'due', 'repeat')),
    'meal_skips': ('key', ('key', 'day', 'slot')),
    'personal_records': ('id', ('id','kind','title','body','status','created','updated')),
}


def install(db, entities=None):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS operation_receipts (
            key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, result TEXT
        );
        CREATE TABLE IF NOT EXISTS change_context (
            id INTEGER PRIMARY KEY CHECK(id=1), operation_key TEXT
        );
        INSERT OR IGNORE INTO change_context(id) VALUES (1);
        CREATE TABLE IF NOT EXISTS change_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT NOT NULL,
            entity_key TEXT NOT NULL, previous TEXT, current TEXT,
            operation_key TEXT, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS change_entity ON change_history(entity,entity_key,id);
        CREATE TABLE IF NOT EXISTS meal_skips (
            key TEXT PRIMARY KEY, day TEXT NOT NULL, slot TEXT NOT NULL,
            UNIQUE(day,slot)
        );
    """)
    for table, (key, columns) in (entities or ENTITIES).items():
        def row(prefix):
            return 'json_object('+','.join(f"'{column}',{prefix}.{column}" for column in columns)+')'
        for event, old, new, identity, condition in (
            ('INSERT', 'NULL', row('NEW'), 'NEW', ''),
            ('UPDATE', row('OLD'), row('NEW'), 'NEW', f'WHEN {row("OLD")} IS NOT {row("NEW")}'),
            ('DELETE', row('OLD'), 'NULL', 'OLD', ''),
        ):
            if table=='settings':
                selected=f"{identity}.key IN ('meal_logging','checkins_enabled','random_window','evening','meal_checkin_schedule','workbook_layout')"
                condition += (' AND ' if condition else 'WHEN ')+selected
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS audit_{table}_{event.lower()}
                AFTER {event} ON {table} {condition} BEGIN
                INSERT INTO change_history(entity,entity_key,previous,current,operation_key)
                VALUES ('{table}', CAST({identity}.{key} AS TEXT), {old}, {new},
                        (SELECT operation_key FROM change_context WHERE id=1));
                END""")
    db.commit()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def run_once(db, key, operation, execute):
    """Claim the operation and commit its result with the caller's transaction."""
    key = key or uuid.uuid4().hex
    if not isinstance(key, str) or not 1 <= len(key) <= 200:
        raise ValueError('Invalid operation identity.')
    signature = digest(operation)
    db.execute('SAVEPOINT budugu_operation')
    try:
        inserted = db.execute('INSERT OR IGNORE INTO operation_receipts(key,request_hash) VALUES (?,?)',
                              (key, signature)).rowcount
        if not inserted:
            existing = db.execute('SELECT request_hash,result FROM operation_receipts WHERE key=?', (key,)).fetchone()
            if existing['request_hash'] != signature or existing['result'] is None:
                raise ValueError('This operation identity belongs to a different or unfinished action.')
            result = json.loads(existing['result'])
        else:
            previous = db.execute('SELECT operation_key FROM change_context WHERE id=1').fetchone()[0]
            db.execute('UPDATE change_context SET operation_key=? WHERE id=1', (key,))
            result = execute()
            db.execute('UPDATE change_context SET operation_key=? WHERE id=1', (previous,))
            db.execute('UPDATE operation_receipts SET result=? WHERE key=?', (json.dumps(result), key))
        db.execute('RELEASE budugu_operation')
        return result
    except BaseException:
        db.execute('ROLLBACK TO budugu_operation')
        db.execute('RELEASE budugu_operation')
        raise


def read_history(store, limit=20, entity=None, key=None):
    rows = store.db.execute('''SELECT * FROM change_history
        WHERE (? IS NULL OR entity=?) AND (? IS NULL OR entity_key=?)
        ORDER BY id DESC LIMIT ?''', (entity, entity, key, key, min(max(int(limit), 1), 100)))
    return [{**dict(row), 'previous': json.loads(row['previous']) if row['previous'] else None,
             'current': json.loads(row['current']) if row['current'] else None} for row in rows]


def restore_change(store, history_id=None, expected_latest_id=None):
    db = store.db
    if history_id is None:
        row = db.execute('SELECT * FROM change_history WHERE operation_key IS NOT NULL ORDER BY id DESC LIMIT 1').fetchone()
    else:
        row = db.execute('SELECT * FROM change_history WHERE id=?', (int(history_id),)).fetchone()
    if not row:
        raise ValueError('No supported change found to undo.')
    table = row['entity']
    key, columns = ENTITIES.get(table, (None, ()))
    if not key:
        raise ValueError('This change cannot be restored through the tracker.')
    current = db.execute(f'SELECT * FROM {table} WHERE {key}=?', (row['entity_key'],)).fetchone()
    current = dict(current) if current else None
    expected = json.loads(row['current']) if row['current'] else None
    previous = json.loads(row['previous']) if row['previous'] else None
    if current != expected:
        latest=db.execute('SELECT id,current FROM change_history WHERE entity=? AND entity_key=? ORDER BY id DESC LIMIT 1',
                          (table,row['entity_key'])).fetchone()
        if not latest or expected_latest_id!=latest['id'] or current!=(json.loads(latest['current']) if latest['current'] else None):
            raise ValueError('A newer change exists. Review its history and confirm the current history ID before restoring an older version.')
    if previous is None:
        if table=='trackers' and db.execute('SELECT 1 FROM entries WHERE tracker_id=?',(row['entity_key'],)).fetchone():
            raise ValueError('This tracker has recorded values. Archive the tracker to preserve those records.')
        if table == 'entries' and current:
            db.execute('INSERT OR REPLACE INTO ledger_trash(entry_id,day,kind,tracker_id,body) VALUES (?,?,?,?,?)',
                       tuple(current[c] for c in columns))
        db.execute(f'DELETE FROM {table} WHERE {key}=?', (row['entity_key'],))
    else:
        if table == 'entries' and previous.get('tracker_id') is not None:
            other = db.execute('SELECT id FROM entries WHERE day=? AND tracker_id=? AND id<>?',
                               (previous['day'], previous['tracker_id'], previous['id'])).fetchone()
            if other:
                raise ValueError('A newer entry fills that tracker on the intended date.')
        placeholders = ','.join('?' for _ in columns)
        updates = ','.join(f'{column}=excluded.{column}' for column in columns if column != key)
        db.execute(f'INSERT INTO {table}({",".join(columns)}) VALUES ({placeholders}) '
                   f'ON CONFLICT({key}) DO UPDATE SET {updates}', tuple(previous[c] for c in columns))
        if table == 'entries':
            db.execute('DELETE FROM ledger_trash WHERE entry_id=?', (previous['id'],))
    if table=='trackers' or (table=='settings' and row['entity_key']=='workbook_layout'):
        for day in db.execute('SELECT DISTINCT day FROM entries'):
            store.touch(day[0])
    for state in (previous, current):
        if state and state.get('day'):
            store.touch(state['day'])
    return {'restored_history_id': row['id'], 'entity': table, 'entity_key': row['entity_key']}
