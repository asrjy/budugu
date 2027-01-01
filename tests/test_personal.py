import json
import unittest
from datetime import datetime,timedelta

from budugu.app import Assistant,ZONE
from budugu.ledger import dispatch
from budugu.personal import tick
from budugu.meal_days import checkins
from budugu.recovery import import_sleep,import_hrv
from budugu.store import Store
from budugu.projection import begin,verified,conflicts,restore_projection
from budugu.health import record
from budugu.trends import compare


NOW=datetime(2026,12,24,18,0,tzinfo=ZONE)


class PersonalTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.assistant=Assistant(self.store,None,None,'','')

    def act(self,operation,**data):
        with self.store.db:
            return dispatch(self.assistant,{'method':'apply_action','action':{'type':operation,**data}},NOW)

    def save(self,kind,title,body,**kwargs):
        return self.act('record_save',kind=kind,title=title,body=body,**kwargs)

    def test_due_commitment_and_rule_fires_once(self):
        self.save('commitment','Renew passport',{'deadline':'2026-11-01','context':'Old commitment'})
        rule=self.save('automation','Reminder',{'condition':{'metric':'open_commitments','operator':'gte','target':1},
            'schedule':{'time':'17:00'},'action':{'type':'notify','message':'Check commitments'}})
        self.assertEqual(rule['status'],'draft')
        tick(self.store,NOW)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM outbox').fetchone()[0],1)
        with self.assertRaises(ValueError):
            self.act('record_transition',id=rule['id'],status='active')
        self.act('record_transition',id=rule['id'],status='active',confirmed=True)
        tick(self.store,NOW);tick(self.store,NOW)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM outbox').fetchone()[0],2)

    def test_food_versions_preserve_original_and_scale_sources(self):
        item=self.save('food','Oats',{'amount':100,'unit':'g','kcal':380,'protein':10,'carbs':60,'fat':8,'sources':[{'url':'label'}]})
        newer=self.save('food','Oats',{'kcal':390},id=item['id'])
        self.assertNotEqual(item['id'],newer['id'])
        got=dispatch(self.assistant,{'method':'food_estimate','id':item['id'],'amount':50,'unit':'g'},NOW)
        self.assertEqual(got['kcal'],190)
        self.assertNotIn('fiber',got)
        self.assertEqual(got['sources'],[{'url':'label'}])

    def test_changing_saved_food_serving_requires_nutrition_on_the_new_basis(self):
        values = {'kcal':380,'protein':10,'carbs':60,'fat':8}
        original = self.save('food','Oats',{'amount':100,'unit':'g','fiber':5,**values})
        with self.assertRaisesRegex(ValueError,'changed serving basis'):
            self.save('food','Oats',{'amount':50},id=original['id'])
        updated = self.save('food','Oats',{'amount':50,**{key:value/2 for key,value in values.items()}},id=original['id'])
        self.assertIsNone(updated['body']['fiber'])
        self.assertEqual(updated['body']['kcal'],190)

    def test_adaptive_reminder_skips_resolved_slots(self):
        self.store.set('meal_checkin_schedule',{'breakfast':'18:00','lunch':'18:00'})
        self.act('meal_skip',slot='breakfast')
        checkins(self.store,NOW); checkins(self.store,NOW)
        rows=list(self.store.db.execute('SELECT body FROM outbox'))
        self.assertEqual(len(rows),1)
        self.assertIn('lunch',rows[0][0])

    def test_learning_workflow_dry_run_and_activation(self):
        body={'steps':[{'type':'note','value':'$note'}],
              'tests':[{'inputs':{'note':'fixture'},'expect':{'entry_count':1}}]}
        wf=self.save('workflow','Note template',body)
        with self.assertRaises(ValueError):
            self.act('record_transition',id=wf['id'],status='active',confirmed=True)
        self.assertTrue(self.act('validate_workflow',id=wf['id'])['passed'])
        self.assertEqual(len(self.store.entries(NOW.date().isoformat())),0)
        self.act('record_transition',id=wf['id'],status='active',confirmed=True)
        self.act('execute_workflow',id=wf['id'],inputs={'note':'actual'})
        self.assertEqual(len(self.store.entries(NOW.date().isoformat())),1)

    def test_inferred_preference_requires_evidence(self):
        for i in range(3):
            result=self.act('learn_preference',scope='units',name='distance',value='km',evidence=f'example {i}')
        self.assertTrue(result['learned'])
        self.act('forget_learning',id=result['record']['id'])
        self.assertFalse(self.act('learn_preference',scope='units',name='distance',value='km',evidence='again')['learned'])

    def test_reconciliation_preserves_conflict_and_retry(self):
        day=NOW.date().isoformat()
        self.assertTrue(begin(self.store,day,'meals',None,[['Meal'],['a']]))
        verified(self.store,day,'meals',[['Meal'],['a']])
        self.assertFalse(begin(self.store,day,'meals',[['Meal'],['manual']],[['Meal'],['b']]))
        self.assertEqual(len(conflicts(self.store)),1)
        self.act('restore_projection',day=day,component='meals')
        self.assertTrue(begin(self.store,day,'meals',[['Meal'],['manual']],[['Meal'],['b']]))
        self.assertFalse(begin(self.store,day,'meals',[['Meal'],['another edit']],[['Meal'],['b']]))

    def test_health_deduplicates_and_recovers(self):
        record(self.store,'provider',False,'test',now=0)
        record(self.store,'provider',False,'test',now=1799)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM outbox').fetchone()[0],0)
        record(self.store,'provider',False,'test',now=1800)
        record(self.store,'provider',False,'test',now=1900)
        record(self.store,'provider',True,'',now=2000)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM outbox').fetchone()[0],2)

    def test_recovery_and_sparse_trends(self):
        day=NOW.date().isoformat()
        import_sleep(self.store,[{'calendarDate':day,'sleepTimeSeconds':25200,'sleepScores':{'overall':{'value':80}}}],{day})
        import_hrv(self.store,{'hrvSummaries':[{'calendarDate':day,'lastNightAvg':35}]},{day})
        self.assertEqual(self.store.db.execute('SELECT value FROM recovery_readings WHERE metric=?',('sleep_minutes',)).fetchone()[0],420)
        result=compare(self.store,(NOW.date()-timedelta(days=6)).isoformat(),day,['sleep_minutes'])
        self.assertEqual(result['meaningful_changes'],[])

    def test_workflow_pattern_has_distinct_evidence_and_rejection(self):
        body={'steps':[{'type':'note','value':'$note'}],
              'tests':[{'inputs':{'note':'fixture'},'expect':{'entry_count':1}}]}
        for i in range(3):
            result=self.act('observe_workflow',title='Repeat note',body=body,evidence=f'event {i}')
        self.assertTrue(result['validation']['passed'])
        self.assertEqual(result['record']['status'],'draft')
        self.act('forget_learning',id=result['record']['id'])
        self.assertTrue(self.act('observe_workflow',title='Repeat note',body=body,evidence='event 4')['suppressed'])
