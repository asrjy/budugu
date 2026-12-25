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
    def test_zero_and_stale_are_distinct_and_daily_message_is_queued_once(self):
        now = datetime(2026, 12, 25, 23, 46, tzinfo=ZoneInfo('Asia/Kolkata'))
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'snapshot.json'
            file.write_text(json.dumps({'checked': now.isoformat(), 'paisa': {'bank': 0, 'credit_card': 0}}))
            self.assertEqual(render(now, file), 'No spending recorded today in Fold.')
            self.assertIn('out of date', render(now + timedelta(minutes=46), file))
            store = Store(':memory:')
            self.addCleanup(store.db.close)
            store.set('owner', 42)
            with patch.dict('os.environ', {'BUDUGU_FOLD_SNAPSHOT': str(file)}):
                daily_report(store, now)
                daily_report(store, now)
            self.assertEqual(store.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 1)
            file.write_text(json.dumps({'checked': now.isoformat(), 'paisa': {'bank': 5050, 'credit_card': 0}}))
            message = render(now, file)
            self.assertIn('₹50.50', message)
            self.assertNotIn('Credit cards', message)
