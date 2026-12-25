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
