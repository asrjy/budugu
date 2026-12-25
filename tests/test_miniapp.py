import hmac
import json
import unittest
from datetime import datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4
from unittest.mock import Mock

from budugu.app import Assistant, ZONE
from budugu.garmin import GarminSync
from budugu.ledger import dispatch
from budugu.miniapp import MiniAppServer, validate_launch
from budugu.notes import format_note
from budugu.notion import daily_values, entry_values
from budugu.notion_blocks import plain_text, timestamped_rich_text
from budugu.personal import save
from budugu.recovery import import_sleep, import_wake_battery, save as save_reading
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
            self.assertIn("font-src 'self'", response.headers['Content-Security-Policy'])
        with urlopen(url + '/budugu/ubuntu-mono-regular.woff2') as response:
            self.assertEqual(response.headers.get_content_type(), 'font/woff2')
            self.assertEqual(response.read(4), b'wOF2')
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

    def test_today_balance_uses_total_burn_and_trends_require_complete_past_days(self):
        start = NOW.date()
        incomplete, surplus, deficit, balanced = [(start-timedelta(days=i)).isoformat() for i in range(1,5)]
        for tracker, label in enumerate(('Garmin Total Burn (kcal)', 'Garmin Active Burn (kcal)', 'Garmin Steps'), 2):
            self.store.db.execute("INSERT INTO trackers(id,label,kind,position) VALUES (?,?,'number',?)",
                                  (tracker,label,tracker))
        for day, intake in ((DAY,1200),(incomplete,1800),(surplus,2300),(deficit,1800),(balanced,2000)):
            self.store.add(day, 'meal', {'slot':'breakfast', 'name':'Meal', 'kcal':intake,
                                         'protein':25, 'carbs':80, 'fat':35, 'fiber':5})
            self.store.set_tracker(day,2,2000)
            if day != incomplete:
                for slot in ('lunch','dinner'):
                    self.write('meal_skip', day=day, slot=slot, skipped=True)
        self.store.set_tracker(DAY,3,400)
        self.store.set_tracker(DAY,4,6200)
        self.store.set('garmin_step_goal:' + DAY, 8000)
        save_reading(self.store,surplus,'body_battery_wake',65,'points','Garmin sample near sleep end')
        metrics = self.call('day')['metrics']
        self.assertEqual(metrics, {'burn':2000, 'active_burn':400, 'steps':6200,
                                   'step_goal':8000, 'balance':-800})
        days = {row['day']:row for row in self.call('trends')['days']}
        self.assertNotIn('balance', days[DAY])
        self.assertNotIn('balance', days[incomplete])
        self.assertEqual(days[incomplete]['burn'],2000)
        self.assertEqual(days[balanced]['balance'],0)
        self.assertEqual(days[surplus]['balance'],300)
        self.assertEqual(days[deficit]['balance'],-200)
        self.assertEqual(days[surplus]['body_battery_wake'],65)

    def test_refresh_fetches_garmin_today_and_replaces_saved_steps(self):
        connection = Mock()
        connection.get.return_value = {'data':[{'calendarDate':DAY,
            'movement':{'steps':{'value':3210,'goal':7600}},'calories':{'burnedTotal':1700}}]}
        sync = GarminSync(connection, self.store, NOW)
        sync.retry_after = float('inf')
        self.assistant.dashboard_garmin_refresh = lambda now: sync.refresh_for_dashboard(self.store,now)
        self.assertTrue(self.call('refresh')['updated'])
        connection.get.assert_called_once_with('garmin','/usersummary-service/v2/dailysummaries',
                                               {'startDate':DAY,'endDate':DAY})
        result = self.call('day')
        self.assertEqual(result['metrics']['steps'], 3210)
        self.assertEqual(result['metrics']['burn'], 1700)
        self.assertEqual(self.store.get('garmin_page_days'), [DAY])

    def test_legacy_notes_render_with_blank_lines_and_keep_timestamp_ranges(self):
        raw = '620am: Woke at 6:20. 750am–859am: Gym. 10:30 am: Heading home. 15:20: Back.'
        formatted = '620am: Woke at 6:20.\n\n750am–859am: Gym.\n\n10:30 am: Heading home.\n\n15:20: Back.'
        self.store.db.execute("INSERT INTO entries(day,kind,body) VALUES (?,'note',?)",(DAY,json.dumps(raw)))
        self.assertEqual(self.call('day')['activities'][0]['value'], formatted)
        note = self.store.entries(DAY)[0]
        self.assertEqual(entry_values(note, {})['details'], formatted)
        self.assertEqual(daily_values(self.store,NOW.date(),{})['details'], formatted)
        self.assertEqual(dispatch(self.assistant, {'method':'read_entries'}, NOW)['days'][0]['entries'][0]['value'],
                         formatted)
        self.assertEqual(format_note(formatted), formatted)
        self.assertEqual(json.loads(note['body']), raw)

    def test_notion_line_breaks_preserve_bold_and_linked_text_runs(self):
        items = [
            {'type':'text','text':{'content':'6:20 am: Morning. '},'annotations':{'bold':True}},
            {'type':'text','text':{'content':' 7:50–8:59 am: Gym.','link':{'url':'https://example.com'}}},
        ]
        formatted = timestamped_rich_text(items)
        self.assertEqual(plain_text(formatted), '6:20 am: Morning.\n\n7:50–8:59 am: Gym.')
        self.assertEqual(formatted[0]['annotations'], {'bold':True})
        self.assertEqual(formatted[1]['text']['link'], {'url':'https://example.com'})
        self.assertIsNone(timestamped_rich_text(formatted))

    def test_wake_body_battery_uses_nearest_valid_sample_and_rejects_stale_reading(self):
        wake = 1_798_083_000_000
        times = import_sleep(self.store, [{'calendarDate':DAY, 'sleepTimeSeconds':25200,
                            'sleepEndTimestampGMT':wake, 'deepSleepSeconds':4200}], {DAY})
        report = {'date':DAY, 'bodyBatteryValueDescriptorDTOList':[
            {'bodyBatteryValueDescriptorIndex':1,'bodyBatteryValueDescriptorKey':'timestamp'},
            {'bodyBatteryValueDescriptorIndex':0,'bodyBatteryValueDescriptorKey':'bodyBatteryLevel'},
        ], 'bodyBatteryValuesArray':[[62,wake-60_000],[90,wake+300_000],[101,wake],[20,wake-3_600_000]]}
        import_wake_battery(self.store,[report],times)
        readings = {item['metric']:item['value'] for item in self.call('day')['recovery']}
        self.assertEqual(readings, {'body_battery_wake':62,'deep_sleep_minutes':70,'sleep_minutes':420})
        import_wake_battery(self.store,[report],{DAY:wake+3_600_000})
        self.assertNotIn('body_battery_wake', {item['metric'] for item in self.call('day')['recovery']})


if __name__ == '__main__':
    unittest.main()
