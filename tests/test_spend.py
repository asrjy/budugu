import importlib.util
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from budugu.clients import RemoteError
from budugu.spend import openrouter_key_usage


class SpendTests(unittest.TestCase):
    def test_returns_only_provider_spend_and_utc_periods(self):
        response = Mock()
        response.json.return_value = {'data': {
            'usage_daily': .06, 'usage_weekly': .42, 'usage_monthly': 1.21, 'usage': 2.89,
            'limit': 10, 'limit_remaining': 8.79, 'limit_reset': 'monthly',
            'label': 'private label',
        }}
        with patch('budugu.spend.requests.get',return_value=response) as get:
            data = openrouter_key_usage('test-key')
        self.assertEqual(data['usage_daily'],.06)
        self.assertEqual(data['usage_monthly'],1.21)
        self.assertEqual(data['period_timezone'],'UTC')
        self.assertEqual(data['currency'],'USD')
        self.assertNotIn('label',data)
        self.assertEqual(get.call_args.args[0],'https://openrouter.ai/api/v1/key')

    def test_missing_usage_does_not_report_zero(self):
        response = Mock()
        response.json.return_value = {'data':{'usage_daily':None}}
        with patch('budugu.spend.requests.get',return_value=response):
            with self.assertRaises(RemoteError):
                openrouter_key_usage('test-key')

    def test_report_formats_provider_dollars(self):
        path = Path(__file__).resolve().parents[1]/'deploy/hermes/scripts/daily_token_report.py'
        spec = importlib.util.spec_from_file_location('daily_token_report',path)
        report = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(report)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home/'bridge.key').write_text('test-relay')
            payload = {'data':{'usage_daily':.0625,'usage_monthly':1.22,'limit_remaining':8.78}}
            with patch.object(report,'urlopen',return_value=BytesIO(json.dumps(payload).encode())):
                lines = report.spend_lines(home)
        self.assertIn('$0.0625',lines[0])
        self.assertIn('UTC',lines[0])
        self.assertIn('$1.2200',lines[0])
        self.assertIn('$8.7800',lines[1])


if __name__=='__main__':
    unittest.main()
