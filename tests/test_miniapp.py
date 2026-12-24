import hmac
import json
import unittest
from datetime import datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from budugu.app import Assistant, ZONE
from budugu.ledger import dispatch
from budugu.miniapp import MiniAppServer, validate_launch
from budugu.personal import save
from budugu.store import Store

NOW = datetime(2026, 12, 24, 18, tzinfo=ZONE)
TOKEN = 'fixture-token'
DAY = NOW.date().isoformat()


def init_data(owner=42, instant=NOW):
    values = {'auth_date': str(int(instant.timestamp())), 'user': json.dumps({'id': owner}),
              'query_id': 'AA_example', 'signature': 'fixture_ed25519_field'}
    check = '\n'.join(f'{key}={value}' for key, value in sorted(values.items()))
    key = hmac.digest(b'WebAppData', TOKEN.encode(), 'sha256')
    values['hash'] = hmac.digest(key, check.encode(), 'sha256').hex()
    return urlencode(values)


class TelegramLaunchTests(unittest.TestCase):
    def test_requires_fresh_signed_data_from_paired_owner(self):
        valid = init_data()
        self.assertTrue(validate_launch(valid, TOKEN, 42, now=NOW.timestamp()))
        for invalid in (valid + '&user=43', valid.replace('AA_example', 'wrong'),
                        init_data(43), init_data(instant=NOW-timedelta(hours=2)),
                        init_data(instant=NOW+timedelta(hours=2)), ''):
            with self.subTest(invalid=invalid):
                self.assertFalse(validate_launch(invalid, TOKEN, 42, now=NOW.timestamp()))

    def test_public_server_only_exposes_dashboard_and_checks_auth_before_forwarding(self):
        requests = []

        def ledger(request):
            requests.append(request)
            return 200, {'data': {'ok': True}}

        server = MiniAppServer(0, TOKEN, 42, ledger)
        self.addCleanup(server.server_close)
        server.start()
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}'
        with urlopen(url + '/budugu/') as response:
            self.assertIn(b'dashboard.js', response.read())
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        headers = {'Content-Type': 'application/json'}
        with self.assertRaises(HTTPError) as rejected:
            urlopen(Request(url + '/budugu/api', b'{"view":"day"}', headers))
        self.assertEqual(rejected.exception.code, 401)
        with self.assertRaises(HTTPError) as unknown:
            urlopen(Request(url + '/ledger', b'{}', headers))
        self.assertEqual(unknown.exception.code, 404)
        self.assertEqual(requests, [])
        headers['Authorization'] = 'tma ' + init_data(instant=datetime.now(ZONE))
        with urlopen(Request(url + '/budugu/api', b'{"view":"day"}', headers)) as response:
            self.assertEqual(json.load(response)['data'], {'ok': True})
        self.assertEqual(requests, [{'method': 'dashboard', 'owner': 42, 'dashboard': {'view': 'day'}}])


class DashboardLedgerTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.store.set('owner', 42)
        self.assistant = Assistant(self.store, None, None, '', '')

    def call(self, view, **body):
        with self.store.db:
            return dispatch(self.assistant, {'method': 'dashboard', 'owner': 42,
                                            'dashboard': {'view': view, **body}}, NOW)

    def write(self, action, operation_id=None, **body):
        return self.call('write', operation_id=operation_id or str(uuid4()), action=action, **body)

    def test_meal_edit_moves_scales_and_retries_once(self):
        self.store.set('notion_tracker', {'layout': 'page'})
        self.store.add(DAY, 'meal', {'slot': 'lunch', 'name': 'Rice', 'kcal': 200, 'protein': 5,
                                     'carbs': 44, 'fat': 1, 'ingredients': [{'amount': 150, 'unit': 'g'}]})
        meal = self.call('day')['meals'][0]
        identity = str(uuid4())
        action = dict(id=meal['id'], revision=meal['revision'], day='2026-12-23', factor=1.5)
        self.write('edit_meal', identity, **action)
        self.write('edit_meal', identity, **action)
        self.assertEqual(self.store.entries(DAY), [])
        updated = self.store.entries(action['day'])[0]
        self.assertEqual(updated['id'], meal['id'])
        self.assertEqual(json.loads(updated['body'])['ingredients'][0]['amount'], 225)
        self.assertEqual(self.store.totals(action['day'])['kcal'], 300)
        self.assertEqual(self.store.get('page_dirty_days'), ['2026-12-23', DAY])
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.write('edit_meal', **action)

    def test_approve_draft_and_mark_skipped(self):
        payload = {'name': 'Eggs', 'slot': 'breakfast', 'day': DAY, 'kcal': 200,
                   'protein': 15, 'carbs': 2, 'fat': 10}
        self.store.pending('meal', payload)
        draft = self.call('day')['drafts'][0]
        self.write('approve_draft', id=draft['id'], revision=draft['revision'])
        self.assertFalse(self.call('day')['drafts'])
        self.write('meal_skip', day=DAY, slot='lunch', skipped=True)
        self.assertEqual(self.call('day')['nutrition']['slots'],
                         {'breakfast': 'logged', 'lunch': 'skipped', 'dinner': 'missing'})
        self.assertNotIn('kcal', self.call('trends')['days'][-1])
        self.write('meal_skip', day=DAY, slot='dinner', skipped=True)
        self.assertEqual(self.call('trends')['days'][-1]['kcal'], 200)

    def test_agenda_completes_commitment_and_checks_schedule_revision(self):
        save(self.store, 'commitment', 'Call someone', {'deadline': DAY}, NOW)
        agenda = self.call('agenda')
        item = agenda['commitments'][0]
        self.write('complete_commitment', id=item['id'], revision=item['revision'])
        self.assertEqual(self.call('agenda')['commitments'], [])
        self.write('meal_checkins', schedule={'lunch': '15:30'}, revision=agenda['checkins_revision'])
        self.assertEqual(self.call('agenda')['meal_checkins'], {'lunch': '15:30'})
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.write('meal_checkins', schedule={}, revision=agenda['checkins_revision'])


if __name__ == '__main__':
    unittest.main()
