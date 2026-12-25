import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from budugu.money import daily_report, render
from budugu.store import Store


class MoneyTests(unittest.TestCase):
    def test_ranges_and_waiting_for_midnight_refresh(self):
        now = datetime(2026, 12, 25, 0, 1, tzinfo=ZoneInfo('Asia/Kolkata'))
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'snapshot.json'
            store = Store(':memory:')
            self.addCleanup(store.db.close)
            store.set('owner', 42)
            data = {'checked': (now-timedelta(minutes=2)).isoformat(), 'days': {
                '2026-12-24': {'bank': 5050, 'credit_card': 0,
                               'accounts': {'bank': {'Example Bank': 4000}}},
                '2026-12-25': {'bank': 0, 'credit_card': 0}}}
            file.write_text(json.dumps(data))
            with patch.dict('os.environ', {'BUDUGU_FOLD_SNAPSHOT': str(file)}):
                daily_report(store, now)
                self.assertEqual(store.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)
                data['checked'] = now.isoformat()
                file.write_text(json.dumps(data))
                daily_report(store, now)
                daily_report(store, now)
            messages = list(store.db.execute('SELECT body FROM outbox'))
            self.assertEqual(len(messages), 1)
            self.assertIn('₹50.50', messages[0][0])
            self.assertIn('Example Bank · ₹40.00', messages[0][0])
            self.assertIn('Account details unavailable · ₹10.50', messages[0][0])
            self.assertNotIn('Credit cards', messages[0][0])
            self.assertIn('No spending', render(now, file))
            self.assertIn('₹50.50', render(now, file, '2026-12-24 to 2026-12-25'))
            self.assertIn('does not cover', render(now, file, 'month'))
            self.assertIn('out of date', render(now+timedelta(minutes=46), file))

    def test_fold_breakdown_and_backfill(self):
        import asyncio
        from scripts import fold_snapshot as fold

        now = datetime(2026, 12, 25, 0, 1, tzinfo=fold.INDIA)
        row = dict(id='1', account_id='a', source='bank', type='debit', currency='INR',
                   amount='1.25', date='2026-12-24T18:29:59Z', split_type=None,
                   excluded_from_cash_flow=False)

        async def call(client, name, filters):
            if name == 'list_bank_accounts':
                return {'accounts': [dict(id=i, bank_name='Bank') for i in ('a', 'b')]}
            if name == 'list_credit_cards':
                return {'credit_cards': []}
            if filters['sources'] == ['credit_card']:
                self.assertNotIn('cursor', filters)
                return dict(transactions=[dict(row, id='3', source='credit_card', account_id='c')],
                            next_cursor=None)
            if 'cursor' not in filters:
                return dict(transactions=[row], next_cursor='next')
            return dict(transactions=[row, dict(row, id='2', account_id='b'),
                                      dict(row, id='4', date='2026-12-24T18:30:00Z')],
                        next_cursor=None)

        with patch.object(fold, 'fold_client'), patch.object(fold, 'call_fold_tool', call):
            data = asyncio.run(fold.snapshot(now, {'2026-06-01': {}, '2024-01-01': {}}, backfill=True))
        self.assertEqual(len(data['days']), 91)
        self.assertIn('2026-06-01', data['days'])
        yesterday = data['days']['2026-12-24']
        self.assertEqual(yesterday['bank'], 250)
        self.assertEqual(len(yesterday['accounts']['bank']), 2)
        self.assertEqual(data['paisa']['bank'], 125)
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'snapshot.json'
            file.write_text(json.dumps(data))
            report = render(now, file, 'yesterday')
            self.assertIn('₹3.75', report)
            self.assertIn('Unknown card #', report)
            yesterday['bank'] = 100
            file.write_text(json.dumps(data))
            self.assertIn('unavailable', render(now, file, 'yesterday'))
