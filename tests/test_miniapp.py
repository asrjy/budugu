import hmac
import json
import unittest
from datetime import datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4
from unittest.mock import Mock, patch

from budugu.app import Assistant, ZONE
from budugu.clients import RemoteError
from budugu.garmin import GarminSync
from budugu.insights import tick as tick_insights
from budugu.ledger import dispatch
from budugu.miniapp import MiniAppServer, validate_launch
from budugu.notes import format_note
from budugu.notion import daily_values, entry_values, rich_text
from budugu.notion_blocks import plain_text, timestamped_rich_text
from budugu.personal import save
from budugu.recovery import BODY_BATTERY_PATH, WAKE_WINDOW_MS, RecoverySync, import_sleep, import_wake_battery, save as save_reading
from budugu.store import Store
from budugu.weekly import WeeklySummarySync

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
        with urlopen(url + '/budugu/jetbrains-mono.woff2') as response:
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

    def test_memory_correction_updates_the_fact_used_by_chat(self):
        self.store.db.execute("INSERT INTO memory VALUES ('usual shake', 'One scoop')")
        self.store.db.execute("DELETE FROM change_history WHERE entity='memory'")
        fact = self.call('memory')['items'][0]
        self.assertIsNone(fact['updated'])
        self.write('correct_memory', kind=fact['kind'], id=fact['id'],
                   revision=fact['revision'], value='Two scoops')
        settings = dispatch(self.assistant, {'method': 'read_settings'}, NOW)
        self.assertEqual(settings['memory']['usual shake'], 'Two scoops')
        updated = self.call('memory')['items'][0]
        self.assertEqual(updated['source'], 'Dashboard correction')
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.write('forget_memory', kind=fact['kind'], id=fact['id'], revision=fact['revision'])

    def test_memory_shows_learning_evidence_and_forgets_the_preference(self):
        operation = {'type': 'learn_preference', 'scope': 'units', 'name': 'distance', 'value': 'km'}
        for evidence in ('Used km in a run log', 'Asked for km in a walk summary', 'Preferred km in a route'):
            dispatch(self.assistant, {'method': 'apply_action', 'action': {**operation, 'evidence': evidence}}, NOW)
        item = self.call('memory')['items'][0]
        self.assertEqual(item['source'], 'Inferred')
        self.assertIn('Asked for km in a walk summary', item['evidence'])
        self.write('correct_memory', kind=item['kind'], id=item['id'], revision=item['revision'], value='miles')
        item = self.call('memory')['items'][0]
        self.assertEqual((item['source'], item['value']), ('Owner confirmed', 'miles'))
        self.write('forget_memory', kind=item['kind'], id=item['id'], revision=item['revision'])
        result = dispatch(self.assistant, {'method': 'apply_action', 'action': {
            **operation, 'evidence': 'Used km again',
        }}, NOW)
        self.assertFalse(result['learned'])
        self.assertEqual(self.call('memory')['items'], [])
        self.assertEqual(dispatch(self.assistant, {'method': 'read_settings'}, NOW)['learned_preferences'], [])

    def test_insights_match_previous_day_workouts_to_the_correct_night(self):
        self.store.db.execute("INSERT INTO trackers VALUES (2,'Mobility','yes/no',2,1)")
        for offset in range(1, 91):
            day = NOW.date() - timedelta(days=offset)
            if offset % 3:
                self.store.set_tracker((day - timedelta(days=1)).isoformat(), 1,
                                       'Done' if offset % 3 == 1 else 'Skipped')
            # There is no contrast within each half for this habit.
            self.store.set_tracker((day - timedelta(days=1)).isoformat(), 2,
                                   'Done' if offset < 45 else 'Skipped')
            save_reading(self.store, day.isoformat(), 'sleep_minutes',
                         {0: 590, 1: 465, 2: 420}[offset % 3], 'min', 'fixture')
        report = self.call('insights')
        self.assertEqual(len(report['findings']), 1)
        finding = report['findings'][0]
        self.assertEqual(finding['title'], 'Workout and next morning’s sleep duration')
        self.assertEqual(finding['groups'], [
            {'label': 'Workout logged', 'value': 465, 'days': 30},
            {'label': 'Workout marked skipped', 'value': 420, 'days': 30},
        ])

    def test_insights_only_use_complete_nutrition_days_and_send_a_new_pattern_once(self):
        for offset in range(1, 91):
            day = NOW.date() - timedelta(days=offset)
            previous = (day - timedelta(days=1)).isoformat()
            kcal, sleep = {0: (3000, 800), 1: (2100, 390), 2: (1700, 450)}[offset % 3]
            self.store.add(previous, 'meal', {'slot': 'lunch', 'name': 'Fixture meal',
                                             'kcal': kcal, 'protein': 100, 'carbs': 200, 'fat': 45})
            if offset % 3:
                for slot in ('breakfast', 'dinner'):
                    self.write('meal_skip', day=previous, slot=slot, skipped=True)
            save_reading(self.store, day.isoformat(), 'sleep_minutes', sleep, 'min', 'fixture')
        save_reading(self.store, DAY, 'sleep_minutes', 900, 'min', 'today is still open')
        report = self.call('insights')
        self.assertEqual(report['findings'][0]['groups'], [
            {'label': 'Intake ≥ 1900 kcal', 'value': 390, 'days': 30},
            {'label': 'Intake < 1900 kcal', 'value': 450, 'days': 30},
        ])
        paused_command = dispatch(self.assistant, {
            'method': 'command', 'command': 'insights', 'args': 'pause', 'operation_id': 'telegram-command:1:insights',
        }, NOW)
        self.assertEqual(paused_command['message'], 'Insight alerts paused.')
        tick_insights(self.store, NOW)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)
        paused = self.call('insights')
        self.write('insight_alerts', enabled=True, revision=paused['revision'])
        tick_insights(self.store, NOW)
        tick_insights(self.store, NOW)
        tick_insights(self.store, NOW + timedelta(days=7))
        messages = self.store.db.execute('SELECT body FROM outbox').fetchall()
        self.assertEqual(len(messages), 1)
        self.assertIn('Logged intake and next morning’s sleep duration', messages[0]['body'])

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

    def test_meal_rename_preserves_nutrition_and_source_details(self):
        self.store.set('notion_tracker', {'layout': 'page'})
        original = {'name': 'Breakfast: Strawberry yogurt, granola and half a sliced banana',
                    'kcal': 160, 'protein': 10, 'carbs': 16, 'fat': 6,
                    'sources': [{'name': 'Container nutrition label'}], 'ingredients': [{'food': 'Yogurt', 'amount': 150}],
                    'food_version_id': 'fixture-reference'}
        self.store.add(DAY, 'meal', original)
        meal = self.call('day')['meals'][0]
        change = dict(id=meal['id'], revision=meal['revision'], day=DAY, factor=1)
        for bad_name in ('   ', 'x' * 241):
            with self.subTest(name_length=len(bad_name)), self.assertRaisesRegex(ValueError, 'nonempty text'):
                self.write('edit_meal', **change, name=bad_name)
        self.store.set('page_dirty_days', [])
        self.write('edit_meal', **change, name='  Strawberry yogurt  ', summary='  Yogurt with granola and banana.  ',
                   note='Half a banana.\nTwo spoonfuls of granola.')
        updated = self.store.entries(DAY)[0]
        self.assertEqual(updated['id'], meal['id'])
        self.assertEqual(json.loads(updated['body']), {**original, 'name': 'Strawberry yogurt', 'slot': 'breakfast',
                         'summary': 'Yogurt with granola and banana.', 'note': 'Half a banana.\nTwo spoonfuls of granola.'})
        self.assertEqual(self.store.get('page_dirty_days'), [DAY])
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.write('edit_meal', **change, name='Stale edit')
        meal = self.call('day')['meals'][0]
        self.assertEqual(meal['summary'], 'Yogurt with granola and banana.')
        self.assertEqual(meal['note'], 'Half a banana.\nTwo spoonfuls of granola.')
        self.write('edit_meal', **{**change, 'revision': meal['revision']}, note=' ')
        cleared = self.call('day')['meals'][0]
        self.assertIsNone(cleared['note'])
        self.assertEqual(cleared['summary'], meal['summary'])

    def test_foods_view_shows_current_references_and_latest_label_use(self):
        macros = {'amount': 150, 'unit': 'g', 'kcal': 160, 'protein': 10, 'carbs': 16, 'fat': 6}
        label_url = 'https://example.com/yogurt'
        label = {'title': 'Yogurt package nutrition label', 'url': label_url}
        original = save(self.store, 'food', 'Old yogurt', {**macros, 'sources': [label]}, NOW)
        save(self.store, 'food', 'Strawberry yogurt', {'kcal': 165}, NOW, identity=original['id'])
        save(self.store, 'food', 'Archived yogurt', macros, NOW, status='archived')
        yesterday = (NOW.date() - timedelta(days=1)).isoformat()
        self.store.add(yesterday, 'meal', {'name': 'Yesterday’s yogurt', 'sources': [label]})
        self.store.add(DAY, 'meal', {'name': 'Yogurt and oats', 'sources': [label, {'name': 'USDA reference'}]})
        self.store.add(DAY, 'meal', {'name': 'Crackers', 'sources': [{'name': 'Box label', 'url': 'javascript:void(0)'}]})
        foods = self.call('foods')
        self.assertEqual(foods['foods'], [{**macros, 'name': 'Strawberry yogurt', 'kcal': 165, 'fiber': None,
                                           'sources': [{'name': label['title'], 'url': label_url}]}])
        self.assertEqual(foods['labels'], [
            {'name': 'Box label', 'url': None, 'meal': 'Crackers', 'day': DAY},
            {'name': label['title'], 'url': label_url, 'meal': 'Yogurt and oats', 'day': DAY},
        ])

    def test_delete_meal_rejects_stale_revisions_and_can_be_restored_in_chat(self):
        self.store.set('notion_tracker', {'layout': 'page'})
        day = (NOW.date() - timedelta(days=1)).isoformat()
        self.store.add(day, 'meal', {'slot': 'lunch', 'name': 'Rice', 'kcal': 200, 'protein': 5,
                                     'carbs': 44, 'fat': 1})
        meal = self.call('history')['meals'][0]
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.write('delete_meal', id=meal['id'], revision='stale')
        self.store.set('page_dirty_days', [])
        identity = str(uuid4())
        action = dict(id=meal['id'], revision=meal['revision'])
        receipt = self.write('delete_meal', identity, **action)
        self.assertEqual(self.write('delete_meal', identity, **action), receipt)
        self.assertEqual(self.call('history')['meals'], [])
        self.assertEqual(self.store.totals(day)['kcal'], 0)
        self.assertEqual(self.call('history')['nutrition']['slots']['lunch'], 'missing')
        self.assertEqual(self.store.get('page_dirty_days'), [day])
        dispatch(self.assistant, {'method': 'apply_action',
                 'action': {'type': 'restore_entry', 'entry_id': meal['id']}}, NOW)
        self.assertEqual(self.call('history')['meals'], [meal])

    def test_meal_drafts_can_only_be_logged_through_chat(self):
        payload = {'name': 'Eggs', 'slot': 'breakfast', 'day': DAY, 'kcal': 200,
                   'protein': 15, 'carbs': 2, 'fat': 10, 'summary': 'Eggs on toast.', 'note': 'Two poached eggs.'}
        self.store.pending('meal', payload)
        draft = self.call('day')['drafts'][0]
        with self.assertRaisesRegex(ValueError, 'Unknown dashboard action'):
            self.write('approve_draft', id=draft['id'], revision=draft['revision'])
        self.assertEqual(self.call('day')['meals'], [])
        dispatch(self.assistant, {'method': 'apply_action',
                 'action': {'type': 'apply', 'draft_id': draft['id']}}, NOW)
        self.assertFalse(self.call('day')['drafts'])
        meal = self.call('day')['meals'][0]
        for key in ('summary', 'note'):
            self.assertEqual(draft[key], payload[key])
            self.assertEqual(meal[key], payload[key])
        self.store.pending('meal', payload)
        draft = self.call('day')['drafts'][0]
        self.write('discard_draft', id=draft['id'], revision=draft['revision'])
        self.assertFalse(self.call('day')['drafts'])
        self.write('meal_skip', day=DAY, slot='lunch', skipped=True)
        self.assertEqual(self.call('day')['nutrition']['slots'],
                         {'breakfast': 'logged', 'lunch': 'skipped', 'dinner': 'missing'})
        self.assertNotIn('kcal', self.call('trends')['days'][-1])
        self.write('meal_skip', day=DAY, slot='dinner', skipped=True)
        self.assertEqual(self.call('trends')['days'][-1]['kcal'], 200)

    def test_daily_history_starts_at_yesterday_and_excludes_today_and_future_dates(self):
        yesterday = (NOW.date() - timedelta(days=1)).isoformat()
        future = (NOW.date() + timedelta(days=1)).isoformat()
        for selection in ('', DAY, future):
            with self.subTest(selection=selection):
                history = self.call('history', day=selection)
                self.assertEqual((history['day'], history['latest'], history['today']), (yesterday, yesterday, DAY))
        older = '2026-12-01'
        self.assertEqual(self.call('history', day=older)['day'], older)
        self.assertEqual(self.call('day')['day'], DAY)

    def test_weekly_history_uses_latest_closed_week_or_selected_past_week(self):
        published = Mock(return_value={'rows': [['Workouts done', '4']]})
        self.assistant.dashboard_weekly = published
        latest = self.call('weekly')
        self.assertEqual((latest['start'], latest['end'], latest['latest']),
                         ('2026-12-13', '2026-12-19', '2026-12-19'))
        self.assertTrue(latest['published'])
        self.assertEqual(dict(latest['rows'])['Workouts done'], '4')
        published.side_effect = RemoteError('offline')
        self.store.db.execute("INSERT INTO trackers(id,label,kind,position) VALUES (2,'Garmin Steps','number',2)")
        self.store.set_tracker('2026-12-06', 2, 8800)
        self.store.set('garmin_step_goal:2026-12-06', 8000)
        past = self.call('weekly', day='2026-12-06')
        self.assertEqual((past['start'], past['end']), ('2026-12-06', '2026-12-12'))
        self.assertFalse(past['published'])
        self.assertEqual(dict(past['rows'])['Step goal days'], '1 / 1 recorded days')

    def test_weekly_history_returns_notion_blocks_in_order_and_reads_current_rows(self):
        notion, page = Mock(), Mock()
        notion.parent = 'parent'
        heading = {'type': 'heading_3', 'heading_3': {'rich_text': rich_text(
            'Weekly summary · 13 Dec 2026 – 19 Dec 2026')}}
        table = {'type': 'table', 'id': 'weekly', 'table': {'table_width': 2}}
        toggle = {'type': 'toggle', 'id': 'coach', 'toggle': {
            'rich_text': rich_text('Coach · workouts')}}
        bullet = {'type': 'bulleted_list_item', 'bulleted_list_item': {
            'rich_text': rich_text('Add a second leg day.')}}
        coach_heading = {'type': 'heading_3', 'heading_3': {'rich_text': rich_text('Next week')}}
        action = {'type': 'numbered_list_item', 'numbered_list_item': {'rich_text': rich_text('Add hip thrusts.')}}
        page.table_rows.return_value = [('header', ['Weekly target', 'Value'], []),
                                        ('workouts', ['Workouts done', '5'], [])]
        notion.paginate.side_effect = [[heading, table, toggle], [bullet, coach_heading, action]]
        self.store.set('weekly_summary:2026-12-19', [['Workouts done', '4']])
        sync = WeeklySummarySync(notion, Mock(), page)
        self.assistant.dashboard_weekly = sync.published_summary
        result = self.call('weekly')
        self.assertEqual(result['rows'], [['Workouts done', '5']])
        self.assertEqual(result['coach_notes'], [
            {'type': 'bulleted_list_item', 'text': 'Add a second leg day.'},
            {'type': 'heading_3', 'text': 'Next week'},
            {'type': 'numbered_list_item', 'text': 'Add hip thrusts.'},
        ])
        self.assertTrue(result['published'])

        # The current week can have a table before the coach note is written.
        notion.paginate.side_effect = [[heading, table, {'type': 'heading_2'}, toggle]]
        self.assertEqual(self.call('weekly')['coach_notes'], [])

        # Cached totals remain available if Notion cannot load the note.
        notion.paginate.side_effect = RemoteError('offline')
        result = self.call('weekly')
        self.assertTrue(result['published'])
        self.assertEqual(result['coach_notes'], [])

    @patch('budugu.study.configuration', return_value=('https://example.org', 'fixture'))
    @patch('budugu.study.request')
    def test_agenda_shows_pending_plan_without_private_study_state(self, request, configuration):
        request.return_value = {
            'configured': True, 'done': False, 'due': 4, 'unseen': 2,
            'url': 'https://example.org/today', 'all_url': 'https://example.org/?all=1',
            'active': {'nonce': 'private'}, 'items': [
                {'title': 'Graph traversal', 'source': 'Algorithms', 'low': 5, 'high': 10, 'id': 9},
            ],
        }
        plan = self.call('agenda')['flashcards']
        request.assert_called_once_with('plan')
        self.assertEqual(plan['due'], 4)
        self.assertEqual(plan['items'], [{'title': 'Graph traversal', 'source': 'Algorithms',
                                          'low': 5, 'high': 10, 'unseen': False}])
        self.assertNotIn('active', plan)
        request.return_value['done'] = True
        self.assertEqual(self.call('agenda')['flashcards']['items'], [])
        request.side_effect = RemoteError('offline')
        save(self.store, 'commitment', 'Call someone', {'deadline': DAY}, NOW)
        agenda = self.call('agenda')
        self.assertEqual(agenda['flashcards']['status'], 'unavailable')
        self.assertEqual(agenda['commitments'][0]['title'], 'Call someone')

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

    def test_balance_uses_total_burn_and_marks_partial_past_days(self):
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
        self.assertEqual(days[DAY]['balance'], -800)
        self.assertEqual(days[DAY]['balance_status'], 'today')
        self.assertEqual(days[incomplete]['balance'], -200)
        self.assertEqual(days[incomplete]['balance_status'], 'partial')
        self.assertNotIn('kcal', days[incomplete])
        self.assertEqual(days[incomplete]['burn'],2000)
        self.assertEqual(days[balanced]['balance'],0)
        self.assertEqual(days[surplus]['balance'],300)
        self.assertEqual(days[surplus]['balance_status'], 'final')
        self.assertEqual(days[deficit]['balance'],-200)
        self.assertEqual(days[surplus]['body_battery_wake'],65)

    def test_morning_stiffness_combines_status_and_reported_location(self):
        self.store.db.execute("INSERT INTO trackers(id,label,kind,position) VALUES (2,'Morning Stiffness','yes/no',2)")
        self.store.set_tracker(DAY,2,'Done')
        self.store.add(DAY,'note','Morning stiffness location: lower back and hips')
        self.assertEqual(self.call('day')['activities'],[{'label':'Morning Stiffness','value':'Yes · lower back and hips'}])
        self.store.set_tracker(DAY,2,'Skipped')
        self.assertEqual(self.call('day')['activities'],[{'label':'Morning Stiffness','value':'No'}])

    def test_live_balance_includes_partial_intake_but_does_not_assume_zero_when_missing(self):
        self.store.db.execute("""INSERT INTO trackers(id,label,kind,position)
            VALUES (2,'Garmin Total Burn (kcal)','number',2)""")
        self.store.set_tracker(DAY, 2, 1000)
        self.assertNotIn('balance', self.call('trends')['days'][-1])
        self.store.add(DAY, 'meal', {'slot': 'snack', 'name': 'Toast', 'kcal': 120,
                                     'protein': 4, 'carbs': 20, 'fat': 3})
        for length in (7, 30):
            today = self.call('trends', days=length)['days'][-1]
            self.assertEqual(today['balance'], self.call('day')['metrics']['balance'])
            self.assertEqual(today['balance'], -880)
            self.assertNotIn('kcal', today)

    def test_late_watch_sync_populates_today_on_home_and_trends(self):
        wake = int(NOW.replace(hour=9).timestamp() * 1000)
        connection = Mock()
        ready = False

        def get(service, path, params):
            if path.startswith('/sleep-service/'):
                return [{'calendarDate': DAY, 'sleepTimeSeconds': 25200,
                         'sleepEndTimestampGMT': wake}] if ready else []
            if path.startswith('/hrv-service/'):
                return {'hrvSummaries': [{'calendarDate': DAY, 'lastNightAvg': 54}] if ready else []}
            if path == BODY_BATTERY_PATH:
                return [{'date': DAY, 'bodyBatteryValueDescriptorDTOList': [
                    {'bodyBatteryValueDescriptorIndex': 0, 'bodyBatteryValueDescriptorKey': 'timestamp'},
                    {'bodyBatteryValueDescriptorIndex': 1, 'bodyBatteryValueDescriptorKey': 'bodyBatteryLevel'},
                ], 'bodyBatteryValuesArray': [[wake, 82]]}]
            return {'data': [{'calendarDate': DAY, 'bodyBattery': {'maxValue': 85}}]}

        connection.get.side_effect = get
        sync = RecoverySync(connection)
        self.store.set('recovery_wake_backfilled', WAKE_WINDOW_MS)
        sync.tick(self.store, NOW.replace(hour=8))
        ready = True
        connection.get.reset_mock()
        sync.tick(self.store, NOW.replace(hour=8, minute=10))
        connection.get.assert_not_called()
        sync.tick(self.store, NOW)
        self.assertEqual(connection.get.call_args_list[0].args[-1], {'startDate': DAY, 'endDate': DAY})
        connection.get.reset_mock()
        sync.tick(self.store, NOW + timedelta(hours=1))
        connection.get.assert_not_called()
        home = {r['metric']: r['value'] for r in self.call('day')['recovery']}
        trends = self.call('trends')['days'][-1]
        for readings in (home, trends):
            with self.subTest(readings=readings):
                self.assertEqual(readings['body_battery_max'], 85)
                self.assertEqual([readings.get(k) for k in ('sleep_minutes', 'hrv', 'body_battery_wake')],
                                 [420, 54, 82])

    def test_recovery_checks_early_and_refresh_can_bypass_wait_for_late_readings(self):
        connection = Mock()
        recovery = RecoverySync(connection)
        early = NOW.replace(hour=6)
        connection.get.return_value = None
        recovery.tick(self.store, early)
        self.assertEqual(connection.get.call_count, 3)
        self.assertIsNone(self.store.get('recovery_sync_slot'))
        wake = int(early.timestamp() * 1000)
        connection.get.side_effect = [
            [{'calendarDate': DAY, 'sleepEndTimestampGMT': wake, 'sleepTimeSeconds': 25200}],
            {'hrvSummaries': [{'calendarDate': DAY, 'lastNightAvg': 60}]},
            [{'date': DAY, 'bodyBatteryValueDescriptorDTOList': [
                {'bodyBatteryValueDescriptorIndex': 0, 'bodyBatteryValueDescriptorKey': 'timestamp'},
                {'bodyBatteryValueDescriptorIndex': 1, 'bodyBatteryValueDescriptorKey': 'bodyBatteryLevel'},
            ], 'bodyBatteryValuesArray': [[wake, 80]]}],
        ]
        self.assertTrue(recovery.refresh_today(self.store, early + timedelta(minutes=5)))
        self.assertEqual(self.call('trends')['days'][-1]['body_battery_wake'], 80)
        connection.get.side_effect = [[], {'hrvSummaries': []}, {'data': []}]
        recovery.tick(self.store, NOW.replace(hour=8))
        self.assertEqual(self.store.get('recovery_sync_slot'), DAY)
        self.assertEqual(connection.get.call_args.args[-1], {'startDate': '2026-12-18', 'endDate': DAY})

    def test_refresh_fetches_garmin_today_and_replaces_saved_steps(self):
        connection = Mock()
        connection.get.return_value = {'data':[{'calendarDate':DAY, 'bodyBattery': {'latestValue': 28, 'maxValue': 89},
            'movement':{'steps':{'value':3210,'goal':7600}},'calories':{'burnedTotal':1700}}]}
        sync = GarminSync(connection, self.store, NOW)
        sync.retry_after = float('inf')
        recovery = RecoverySync(connection)
        self.assistant.dashboard_garmin_refresh = lambda now: sync.refresh_for_dashboard(self.store,now,recovery)
        readings = [connection.get.return_value, [{'calendarDate': DAY, 'sleepTimeSeconds': 24000}],
                    {'hrvSummaries': [{'calendarDate': DAY, 'lastNightAvg': 47}]}]
        connection.get.side_effect = readings * 2
        save_reading(self.store, DAY, 'body_battery_wake', 85, 'points', 'Garmin sample near sleep end')
        self.call('day')
        self.call('history')
        connection.get.assert_not_called()
        self.assertEqual(self.call('refresh'), {'updated': True, 'message': 'Garmin stats updated.'})
        self.assertEqual(connection.get.call_args_list[0].args, ('garmin','/usersummary-service/v2/dailysummaries',
                                                                {'startDate':DAY,'endDate':DAY}))
        result = self.call('day')
        self.assertEqual({r['metric']: r['value'] for r in result['recovery']},
                         {'sleep_minutes': 400, 'hrv': 47, 'body_battery_latest': 28,
                          'body_battery_wake': 85, 'body_battery_max': 89})
        self.assertEqual(result['metrics']['steps'], 3210)
        self.assertEqual(result['metrics']['burn'], 1700)
        self.assertEqual(self.store.get('garmin_page_days'), [DAY])
        self.assertEqual(self.call('refresh'), {'updated': False, 'message': ''})
        connection.get.side_effect = RemoteError('offline')
        self.assertEqual(self.call('refresh'), {'updated': False, 'message': 'Garmin could not be reached.'})
        self.assertEqual(self.call('day'), result)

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

    def test_sparse_garmin_report_shows_offset_for_sample_after_waking(self):
        wake = int(NOW.replace(hour=8).timestamp() * 1000)
        report = {'date': DAY, 'bodyBatteryValueDescriptorDTOList': [
            {'bodyBatteryValueDescriptorIndex': 0, 'bodyBatteryValueDescriptorKey': 'timestamp'},
            {'bodyBatteryValueDescriptorIndex': 1, 'bodyBatteryValueDescriptorKey': 'bodyBatteryLevel'},
        ], 'bodyBatteryValuesArray': [[wake - 129 * 60000, 52], [wake + 18 * 60000, 76]]}
        import_wake_battery(self.store, [report], {DAY: wake})
        self.assertEqual(self.call('trends')['days'][-1]['body_battery_wake'], 76)
        self.assertEqual(self.call('day')['wake_offset_minutes'], 18)
        import_wake_battery(self.store, [report], {DAY: wake - 13 * 60000})
        self.assertNotIn('body_battery_wake', self.call('trends')['days'][-1])
        self.assertIsNone(self.call('day')['wake_offset_minutes'])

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
