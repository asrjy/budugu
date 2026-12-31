"""Inspect and manage the facts and learned preferences used by the ledger."""
import json

from . import learning, personal
from .history import digest


def view(store):
    facts = store.db.execute("""
        SELECT m.*, h.created, h.operation_key, h.current
        FROM memory AS m
        LEFT JOIN change_history AS h ON h.id = (
            SELECT id FROM change_history WHERE entity='memory' AND entity_key=m.key
            ORDER BY id DESC LIMIT 1
        )
        ORDER BY m.key
    """)
    items = []
    for row in facts:
        fact = {'key': row['key'], 'value': row['value']}
        recorded = row['current'] and json.loads(row['current']) == fact
        operation = (row['operation_key'] or '') if recorded else ''
        source = 'Source unavailable'
        if operation.startswith('dashboard:'):
            source = 'Dashboard correction'
        elif operation.startswith(('telegram:', 'telegram-command:')):
            source = 'Telegram'
        elif operation.startswith('hermes:'):
            source = 'Hermes assistant'
        elif recorded:
            source = 'Saved in the ledger'
        items.append({
            'kind': 'fact', 'id': fact['key'], 'title': fact['key'], 'value': fact['value'],
            'source': source, 'updated': row['created'].replace(' ', 'T') + 'Z' if recorded else None,
            'revision': digest(fact), 'evidence': [],
        })
    for record in personal.find(store, 'preference', 'active', limit=None):
        body = record['body']
        evidence = [row['evidence'] for row in store.db.execute("""
            SELECT evidence FROM learning_evidence
            WHERE scope=? AND name=? AND value=? AND rejected=0 ORDER BY rowid DESC LIMIT 4
        """, (body.get('scope'), body.get('name'), body['value']))]
        if body['certainty'] == 'explicit':
            evidence = [body['evidence']]
        elif body['evidence'] not in evidence:
            evidence.insert(0, body['evidence'])
        items.append({
            'kind': 'preference', 'id': record['id'], 'title': record['title'],
            'value': body['value'], 'source': 'Owner confirmed' if body['certainty'] == 'explicit' else 'Inferred',
            'updated': record['updated'], 'revision': digest(record), 'evidence': list(dict.fromkeys(evidence)),
        })
    return {'items': items}


def change(assistant, request, now):
    store = assistant.store
    kind, identity = request['kind'], request['id']
    correct = request['action'] == 'correct_memory'
    if kind == 'fact':
        row = store.db.execute('SELECT * FROM memory WHERE key=?', (identity,)).fetchone()
        if not row or digest(dict(row)) != request.get('revision'):
            raise ValueError('This memory changed. Refresh and try again.')
        if correct:
            assistant.memory(identity, personal.text(request['value'], 500), notify=False)
        else:
            assistant.forget(identity, notify=False)
    elif kind == 'preference':
        record = personal.get(store, identity)
        if (record['kind'] != 'preference' or record['status'] != 'active'
                or digest(record) != request.get('revision')):
            raise ValueError('This memory changed. Refresh and try again.')
        if correct:
            personal.save(store, 'preference', record['title'], {
                'value': personal.text(request['value'], 2000),
                'evidence': 'You corrected this preference in the dashboard.',
                'certainty': 'explicit',
            }, now, identity=identity)
        else:
            learning.forget(store, identity, now)
    else:
        raise ValueError('Choose a saved fact or learned preference.')
    return {'message': 'Memory corrected.' if correct else 'Removed from active memory.'}
