import unittest
from datetime import datetime

from budugu.app import Assistant, ZONE
from budugu.ledger import dispatch
from budugu.sheets import month_rows
from budugu.store import Store
from budugu.notion_blocks import extra_daily_values


NOW = datetime(2026,12,16,20,tzinfo=ZONE)
DAY = NOW.date().isoformat()
MEAL = {'type':'meal','day':DAY,'name':'Lunch','kcal':320,'protein':20,'carbs':40,'fat':8}


class HermesLedgerTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.assistant = Assistant(self.store,None,None,'','fixture')

    def apply(self, **operation):
        with self.store.db:
            return dispatch(self.assistant,{'method':'apply_action','action':operation},NOW)

    def test_delete_restores_exact_entry_and_updates_month(self):
        self.apply(**MEAL)
        entry, = self.store.entries(DAY)
        entry_id = entry['id']
        self.assertTrue(any('Lunch' in values for _,values in month_rows(self.store,DAY[:7])))
        self.apply(type='delete_entry',entry_id=entry_id)
        self.assertEqual(self.store.totals(DAY)['kcal'],0)
        self.assertFalse(any('Lunch' in values for _,values in month_rows(self.store,DAY[:7])))
        self.assertEqual(dispatch(self.assistant,{'method':'list_deleted'},NOW)[0]['entry_id'],entry_id)
        self.apply(type='track',id=1,day=DAY,value='Done')
        self.apply(type='note',day=DAY,value='Another record')
        self.apply(type='restore_entry',entry_id=entry_id)
        self.assertEqual(self.store.totals(DAY)['kcal'],320)
        self.assertEqual(len(self.store.entries(DAY)),3)
        self.assertEqual(self.store.entries(DAY)[0]['id'],entry_id)

    def test_actions_return_feedback_without_duplicating_telegram_outbox(self):
        self.store.say('Previously queued reminder')
        messages = self.apply(**MEAL)['messages']
        self.assertIn('Logged meal',messages[0]['body'])
        rows = list(self.store.db.execute('SELECT body FROM outbox'))
        self.assertEqual([row['body'] for row in rows],['Previously queued reminder'])

    def test_garmin_command_dispatches_without_model(self):
        self.assistant.garmin_refresh = lambda now: 'Garmin refreshed.'
        self.assertEqual(dispatch(self.assistant,{'method':'refresh_garmin'},NOW),
                         {'message':'Garmin refreshed.'})
        self.assistant.command('/garmin',NOW)
        self.assertEqual(self.store.db.execute('SELECT body FROM outbox').fetchone()[0],
                         'Garmin refreshed.')

    def test_fiber_and_mobility_summary_tracks_corrections_and_missing_data(self):
        self.store.db.execute("INSERT INTO trackers (id,label,kind,position) VALUES (99,'Mobility','yes/no',2)")
        self.apply(**MEAL,fiber=7.5)
        entry = self.store.entries(DAY)[0]['id']
        self.assertEqual(extra_daily_values(self.store,DAY),{'Fiber (g)':'7.5 g','Mobility':''})
        self.apply(**MEAL,entry_id=entry)
        self.assertEqual(self.store.totals(DAY)['fiber'],7.5)
        self.apply(type='track',day=DAY,id=99,value='Done')
        self.assertEqual(extra_daily_values(self.store,DAY)['Mobility'],'Y')
        self.apply(type='track',day=DAY,id=99,value='Skipped')
        self.assertEqual(extra_daily_values(self.store,DAY)['Mobility'],'N')
        self.apply(**MEAL)
        self.assertEqual(extra_daily_values(self.store,DAY)['Fiber (g)'],'')
        with self.assertRaises(ValueError):
            self.apply(**MEAL,fiber=-1)

    def test_existing_tracker_state_is_visible_through_bridge(self):
        self.apply(type='memory',key='protein target',value='120 g')
        self.apply(type='reminder',at='2026-12-17T08:00',repeat='daily',title='Workout')
        self.apply(type='meal_logging',mode='confirm')
        values = dispatch(self.assistant,{'method':'read_settings'},NOW)
        self.assertEqual(values['memory']['protein target'],'120 g')
        self.assertEqual(values['reminders'][0]['title'],'Workout')
        self.assertEqual(values['meal_logging'],'confirm')
        self.assertTrue(values['sheet_url'].endswith('/fixture/edit'))

    def test_date_alias_places_meal_on_requested_day(self):
        previous = '2026-12-15'
        operation = {key:value for key,value in MEAL.items() if key!='day'}
        self.apply(**operation,date=previous)
        self.assertEqual(self.store.totals(previous)['kcal'],320)
        self.assertEqual(self.store.totals(DAY)['kcal'],0)

    def test_move_entry_preserves_data_and_refreshes_both_months(self):
        target = '2026-11-30'
        self.apply(**MEAL,price_inr=80)
        original, = self.store.entries(DAY)
        self.store.db.execute('DELETE FROM dirty_months')
        result = self.apply(type='move_entry',entry_id=original['id'],day=target)
        moved, = self.store.entries(target)
        self.assertEqual((moved['id'],moved['body']),(original['id'],original['body']))
        self.assertEqual(self.store.entries(DAY),[])
        self.assertEqual(result['day'],target)
        self.assertEqual([row['month'] for row in self.store.db.execute('SELECT * FROM dirty_months ORDER BY month')],
                         ['2026-11','2026-12'])
        self.apply(type='move_entry',entry_id=original['id'],day=target)
        self.assertEqual(len(self.store.entries(target)),1)

    def test_move_does_not_overwrite_existing_tracker(self):
        previous = '2026-12-15'
        self.apply(type='track',day=DAY,id=1,value='Done')
        self.apply(type='track',day=previous,id=1,value='Skipped')
        entry, = self.store.entries(DAY)
        with self.assertRaisesRegex(ValueError,'already'):
            self.apply(type='move_entry',entry_id=entry['id'],day=previous)
        self.assertEqual(len(self.store.entries(DAY)),1)
        self.assertEqual(len(self.store.entries(previous)),1)

    def test_explicit_different_day_on_meal_edit_points_to_move(self):
        self.apply(**MEAL)
        entry, = self.store.entries(DAY)
        with self.assertRaisesRegex(ValueError,'move_entry'):
            self.apply(**{**MEAL,'day':'2026-12-15','entry_id':entry['id']})
        self.assertEqual(self.store.totals(DAY)['kcal'],320)
