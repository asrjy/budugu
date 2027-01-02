import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import requests

from budugu import deniki, deniki_review
from budugu.app import Assistant
from budugu.ledger import dispatch
from budugu.store import Store


class DenikiTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.db = self.store.db
        self.now = datetime(2027, 1, 2, 21, 0, tzinfo=ZoneInfo('Asia/Kolkata'))
        self.credential = 'a' * 43
        self.catalog = {'sources': [{'id': 'bank', 'name': 'Everyday bank'}],
                        'categories': [{'id': 'food', 'name': 'Food'}],
                        'default_source': 'bank'}

    def pair(self):
        with patch.dict(os.environ, {'BUDUGU_DENIKI_PORT': '18774'}):
            code = deniki.command(self.store, 'pair', self.now).splitlines()[-1]
        self.body = {'code': code, 'ledger_id': 'phone-ledger', 'credential': self.credential}
        return deniki.pair(self.db, self.body, self.now)

    def sync(self, now=None, *, snapshot_id='version-1', expenses=None, receipts=()):
        now = now or self.now
        body = {'observed_at': deniki.milliseconds(now), 'snapshot_id': snapshot_id, 'receipts': list(receipts)}
        if expenses is not None:
            body['snapshot'] = {'catalog': self.catalog, 'expenses': expenses}
        with self.db:
            return deniki.synchronize(self.db, self.credential, body, now)

    def expense(self, now=None):
        return {'id': 'expense-1', 'occurred_at': deniki.milliseconds(now or self.now),
                'amount_paise': 45000, 'payee': 'Ratnadeep', 'source': 'Everyday bank',
                'category': 'Food', 'note': 'Junk food', 'tags': ['snack']}

    def test_pairing_scope_retries_and_revocation(self):
        date_info = self.pair()
        self.assertEqual(date_info, {'first_day': '2027-01-02', 'zone': 'Asia/Kolkata'})
        self.assertEqual(deniki.pair(self.db, self.body, self.now + timedelta(minutes=11)), date_info)
        with self.assertRaises(PermissionError):
            deniki.pair(self.db, {**self.body, 'credential': 'b' * 43}, self.now)
        replacement_code = deniki.pairing_code(self.db, self.now)
        with self.assertRaises(PermissionError):
            deniki.pair(self.db, {**self.body, 'ledger_id': 'other-ledger', 'code': replacement_code}, self.now)
        deniki.command(self.store, 'disconnect', self.now)
        with self.assertRaises(PermissionError):
            self.sync(expenses=[])

    def test_snapshot_mirrors_edits_and_trash_without_importing_old_dates(self):
        self.pair()
        self.assertEqual(self.sync(), {'needs_snapshot': True})
        self.sync(expenses=[self.expense()])
        report = deniki.read_expenses(self.db, '', '', self.now)
        self.assertEqual((report['count'], report['amount_paise']), (1, 45000))
        self.assertEqual(report['expenses'][0]['tags'], ['snack'])
        with self.assertRaises(ValueError):
            self.sync(snapshot_id='old', expenses=[self.expense(self.now - timedelta(days=1))])
        self.assertEqual(deniki.read_expenses(self.db, '', '', self.now)['count'], 1)
        self.sync(snapshot_id='v2', expenses=[{**self.expense(), 'amount_paise': 45015}])
        self.assertEqual(deniki.read_expenses(self.db, '', '', self.now)['amount_paise'], 45015)
        self.sync(snapshot_id='v3', expenses=[])
        self.assertEqual(deniki.read_expenses(self.db, '', '', self.now)['count'], 0)

    def test_telegram_write_retries_and_phone_confirmation(self):
        self.pair()
        self.sync(expenses=[])
        assistant = Assistant(self.store, None, None, '', '')
        payload = {'method': 'deniki_log_expense', 'operation_id': 'telegram:1:expense',
                   'owner_text': 'I spent 450 at Ratnadeep, category Food, paid with Everyday bank',
                   'expense': {'payee': 'Ratnadeep', 'amount_paise': 45000, 'category': 'food', 'note': 'Junk food'}}
        first = dispatch(assistant, payload, self.now)
        self.assertEqual(first['status'], 'queued')
        self.assertEqual(dispatch(assistant, payload, self.now), first)
        self.assertIsNone(self.db.execute('SELECT body FROM outbox').fetchone())
        orders = self.sync()['requests']
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['source_id'], 'bank')
        receipt = {'id': first['id'], 'saved': True}
        self.assertEqual(self.sync(receipts=[receipt])['requests'], [])
        self.sync(receipts=[receipt])
        self.assertEqual([row['body'] for row in self.db.execute('SELECT body FROM outbox')],
                         ['Saved in Deniki. ₹450.00 at Ratnadeep.'])

    def press(self, card, label):
        data = next(button['callback_data'] for row in card['buttons'] for button in row if button['text'] == label)
        self.assertLessEqual(len(data.encode()), 64)
        return deniki_review.callback(self.store, data, self.now, message_id=123)

    def last_card(self):
        import json
        row = self.db.execute('SELECT body,markup FROM outbox ORDER BY id DESC LIMIT 1').fetchone()
        return {'text': row['body'], 'buttons': json.loads(row['markup'])['inline_keyboard']}

    def test_default_and_old_payee_catalog_use_exact_spelling_without_backfill(self):
        self.pair()
        self.catalog['payees'] = ['Ratnadeep']
        self.sync(expenses=[])
        result = deniki_review.capture(self.store, {'payee': '  RATNADEEP ', 'amount_paise': 8900,
                                                   'category': 'Food', 'note': 'groceries'}, self.now)
        self.assertEqual(result['status'], 'review')
        self.assertEqual(self.sync()['requests'], [])
        card = self.press(self.last_card(), 'Everyday bank (default)')
        self.assertIn('Everyday bank (Deniki default)', self.press(card, 'Save to Deniki')['text'])
        request = self.sync()['requests'][0]
        self.assertEqual((request['payee'], request['note'], request['source_id']), ('Ratnadeep', 'groceries', 'bank'))
        self.assertEqual(deniki.read_expenses(self.db, '', '', self.now)['count'], 0)

    def test_typo_missing_source_and_category_tag_review_and_double_tap(self):
        self.pair()
        self.catalog.update(default_source=None, payees=['Ratnadeep'], tag_writes=True,
                            tags=[{'id': 'work', 'name': 'Work'}])
        self.sync(expenses=[])
        result = deniki_review.capture(self.store, {'payee': 'Ratandeep', 'amount_paise': 8900,
                                                    'tags': ['work', 'weekly shop'], 'note': 'groceries'}, self.now)
        self.assertEqual(result['status'], 'review')
        self.assertEqual(self.sync()['requests'], [])
        card = self.press(self.last_card(), 'Food')
        card = self.press(card, 'Everyday bank')
        card = self.press(card, 'Ratnadeep')
        card = self.press(card, 'Create tag')
        self.assertIn('Tags · Work, weekly shop', card['text'])
        done = self.press(card, 'Save to Deniki')
        self.assertEqual(self.press(card, 'Save to Deniki'), done)
        request, = self.sync()['requests']
        self.assertEqual(request['payee'], 'Ratnadeep')
        self.assertEqual(request['tag_ids'], ['work'])
        self.assertEqual(request['new_tags'], ['weekly shop'])
        self.assertEqual(request['amount_paise'], 8900)

    def test_matching_amount_merchant_and_day_require_save_another(self):
        self.pair()
        self.sync(expenses=[self.expense()])
        draft = {'payee': 'Ratnadeep', 'amount_paise': 45000, 'category': 'Food', 'source': 'Everyday bank'}
        result = deniki_review.capture(self.store, draft, self.now)
        self.assertEqual(result['status'], 'review')
        self.assertIn('already logged or queued', self.last_card()['text'])
        self.assertEqual(self.sync()['requests'], [])
        self.press(self.last_card(), 'Cancel')
        self.assertEqual(self.sync()['requests'], [])
        deniki_review.capture(self.store, draft, self.now)
        self.press(self.last_card(), 'Save another')
        self.assertEqual(len(self.sync()['requests']), 1)

    def test_only_owner_labeled_fields_bypass_pickers_and_new_category_is_saved_with_expense(self):
        self.pair()
        self.catalog['category_writes'] = True
        self.sync(expenses=[])
        assistant = Assistant(self.store, None, None, '', '')
        result = dispatch(assistant, {'method': 'deniki_log_expense', 'owner_text': 'i spent 89 at ratnadeep for groceries',
                                     'expense': {'amount_paise': 8900, 'payee': 'Ratnadeep', 'note': 'groceries',
                                                 'category': 'Food', 'source': 'Everyday bank'}}, self.now)
        self.assertEqual(result['status'], 'review')
        card = self.last_card()
        self.assertIn('Pick a category to continue.', card['text'])
        self.assertEqual(self.sync()['requests'], [])
        prompt = self.press(card, 'New category…')
        self.assertTrue(prompt['text'].endswith(deniki_review.CATEGORY_PROMPT))
        self.assertIn('error', deniki_review.category_reply(self.store, 999, 'Household supplies', self.now))
        card = deniki_review.category_reply(self.store, 123, '  Household  supplies ', self.now)
        self.assertIn('Pick the payment source.', card['text'])
        self.assertEqual(self.sync()['requests'], [])
        card = self.press(card, 'Everyday bank (default)')
        self.assertEqual(self.sync()['requests'], [])
        self.press(card, 'Save to Deniki')
        request, = self.sync()['requests']
        self.assertEqual((request['category_id'], request['new_category'], request['source_id']),
                         ('', 'Household supplies', 'bank'))

    def test_new_category_reply_reuses_an_existing_category(self):
        self.pair()
        self.catalog['category_writes'] = True
        self.sync(expenses=[])
        deniki_review.capture(self.store, {'payee': 'Shop', 'amount_paise': 8900, 'source': 'Everyday bank'}, self.now)
        self.press(self.last_card(), 'New category…')
        card = deniki_review.category_reply(self.store, 123, 'food', self.now)
        self.press(card, 'Save to Deniki')
        request, = self.sync()['requests']
        self.assertEqual((request['category_id'], request['new_category']), ('food', ''))

    def test_reminders_require_live_same_day_empty_ledger_and_no_pending_expense(self):
        self.pair()
        deniki.command(self.store, 'remind 21:00', self.now)
        self.sync(self.now - timedelta(minutes=31), expenses=[])
        deniki.remind(self.store, self.now)
        self.assertIsNone(self.db.execute('SELECT body FROM outbox').fetchone())
        self.sync()
        queued = deniki.queue_expense(self.db, {'payee': 'Ratnadeep', 'amount_paise': 45000,
                                                'category': 'Food', 'source': 'Everyday bank'}, self.now)
        deniki.remind(self.store, self.now)
        self.assertIsNone(self.db.execute('SELECT body FROM outbox').fetchone())
        self.sync(receipts=[{'id': queued['id'], 'saved': False, 'error': 'Choose an active source.'}])
        self.assertIn('could not save', self.db.execute('SELECT body FROM outbox').fetchone()[0])
        deniki.remind(self.store, self.now)
        deniki.remind(self.store, self.now)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM outbox WHERE body LIKE 'You haven%'").fetchone()[0], 1)

    def test_http_rejects_unauthorized_phone_and_keeps_listener_private(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite'
            store = Store(path)
            try:
                server = deniki.DenikiServer(0, path, self.now.tzinfo)
                server.start()
                try:
                    address, port = server.server_address
                    self.assertEqual(address, '127.0.0.1')
                    base = f'http://{address}:{port}/v1/deniki'
                    now = datetime.now(self.now.tzinfo)
                    with store.db:
                        code = deniki.pairing_code(store.db, now)
                    denied = requests.post(base + '/sync', json={}, timeout=5)
                    self.assertEqual(denied.status_code, 403)
                    paired = requests.post(base + '/pair', json={
                        'code': code, 'ledger_id': 'phone-ledger', 'credential': self.credential}, timeout=5)
                    self.assertEqual(paired.status_code, 200, paired.text)
                    synced = requests.post(base + '/sync', headers={'Authorization': f'Bearer {self.credential}'}, json={
                        'observed_at': deniki.milliseconds(now), 'snapshot_id': 'v1',
                        'snapshot': {'catalog': self.catalog, 'expenses': []}}, timeout=5)
                    self.assertEqual(synced.json(), {'requests': []})
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                store.db.close()
