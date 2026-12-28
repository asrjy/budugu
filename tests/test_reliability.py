import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from budugu.app import Assistant, ZONE
from budugu.ledger import dispatch
from budugu.store import Store
from budugu.weekly import weekly_rows


NOW = datetime(2026,12,19,22,tzinfo=ZONE)
DAY = NOW.date().isoformat()
MEAL = {'type':'meal','name':'Oats with milk','kcal':320,'protein':20,'carbs':40,'fat':8,
        'slot':'breakfast','assumption':'One bowl','sources':[{'url':'https://example.com/label','reference_amount':100}]}


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'state.sqlite'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.db.close())
        self.assistant = Assistant(self.store,None,None,'','')

    def action(self, action, key=None):
        with self.store.db:
            return dispatch(self.assistant, {'method':'apply_action','action':action,'operation_id':key}, NOW)

    def test_retried_write_after_restart_and_distinct_intentional_meal(self):
        first = self.action(MEAL, 'message-1')
        self.store.db.close()
        self.store = Store(self.path)
        self.assistant = Assistant(self.store,None,None,'','')
        self.assertEqual(self.action(MEAL,'message-1'),first)
        self.assertEqual(self.store.totals(DAY)['kcal'],320)
        self.action(MEAL,'message-2')
        self.assertEqual(self.store.totals(DAY)['kcal'],640)
        with self.assertRaises(ValueError):
            self.action({**MEAL,'kcal':50},'message-1')

    def test_meal_edit_provenance_and_undo(self):
        self.action(MEAL)
        entry, = self.store.entries(DAY)
        self.action({'type':'meal','entry_id':entry['id'],'name':'Oats with milk','kcal':350,
                     'protein':22,'carbs':44,'fat':8})
        updated = json.loads(self.store.entries(DAY)[0]['body'])
        self.assertEqual(updated['sources'],MEAL['sources'])
        self.assertEqual(updated['assumption'],'One bowl')
        self.assertEqual(updated['slot'],'breakfast')
        self.action({'type':'undo_change'})
        self.assertEqual(self.store.totals(DAY)['kcal'],320)
        self.assertGreaterEqual(self.store.db.execute('SELECT count(*) FROM change_history').fetchone()[0],3)

    def test_memory_previous_value_and_restore(self):
        self.action({'type':'memory','key':'target','value':'old'})
        self.action({'type':'memory','key':'target','value':'new'})
        self.action({'type':'undo_change'})
        self.assertEqual(self.store.db.execute('SELECT value FROM memory WHERE key=?',('target',)).fetchone()[0],'old')

    def test_three_meals_and_explicit_skip_and_week_excludes_incomplete(self):
        self.action(MEAL)
        data = {DAY:{'Calories Intake':'320','Total Burn (kcal)':'2000'}}
        rows = dict(weekly_rows(self.store,data,{},'0',NOW.date())[1:])
        self.assertEqual(rows['Calorie deficit days'],'No data')
        self.action({'type':'meal_skip','slot':'lunch'})
        self.action({**MEAL,'slot':'dinner'})
        day = dispatch(self.assistant,{'method':'read_entries'},NOW)['days'][0]
        self.assertTrue(day['nutrition_status']['complete'])
        rows = dict(weekly_rows(self.store,data,{},'0',NOW.date())[1:])
        self.assertEqual(rows['Calorie deficit days'],'1 / 1 recorded days')
        self.action({'type':'meal_skip','slot':'lunch','skipped':False})
        self.assertFalse(dispatch(self.assistant,{'method':'read_entries'},NOW)['days'][0]['nutrition_status']['complete'])

    def test_active_rest_with_verified_evidence(self):
        self.action({'type':'track','id':1,'value':'Skipped'})
        readings = {DAY:{'Garmin Steps':8000,'Garmin Step Goal':7000}}
        rows = dict(weekly_rows(self.store,{},readings,'0',NOW.date())[1:])
        self.assertEqual(rows['Active rest days'],'1 / 1 rest days')
        self.action({'type':'track','id':1,'value':'Done'})
        rows = dict(weekly_rows(self.store,{},readings,'1',NOW.date())[1:])
        self.assertEqual(rows['Active rest days'],'0 / 0 rest days')

    def test_active_rest_denominator_counts_only_rest_days(self):
        end = NOW.date()
        workout_dates = {(end-timedelta(days=i)).isoformat() for i in range(5)}
        active = (end-timedelta(days=5)).isoformat()
        readings = {active:{'Garmin Steps':8000,'Garmin Step Goal':7000},
                    DAY:{'Garmin Steps':8000,'Garmin Step Goal':7000}}
        rows = dict(weekly_rows(self.store,{},readings,'5',end,workout_dates=workout_dates)[1:])
        self.assertEqual(rows['Active rest days'],'1 / 2 rest days')
