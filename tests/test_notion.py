import unittest
from datetime import date
from unittest.mock import Mock

from budugu.notion import CONFIG_KEY, NotionTracker, arrange_table, daily_values, entry_values, month_bounds, property_value
from budugu.store import Store


class NotionTrackerTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)

    def test_daily_totals_preserve_unknown_price_and_missing_habit(self):
        day = date(2026,12,19)
        self.store.add(day.isoformat(),'meal',{'name':'Meal A','kcal':500,'protein':20,'carbs':40,'fat':20})
        self.store.add(day.isoformat(),'meal',{'name':'Free meal','kcal':200,'protein':8,'carbs':30,'fat':5,
                                              'price_inr':0})
        self.store.add(day.isoformat(),'note','Woke up early')
        trackers = {row['id']:row for row in self.store.trackers()}
        values = daily_values(self.store,day,trackers)
        self.assertEqual(values['kcal'],700)
        self.assertEqual(values['price'],0)
        self.assertEqual(values['unknown_price'],1)
        self.assertIsNone(values['tracker:1'])
        self.assertEqual(values['details'],'Woke up early')

    def test_entry_identity_survives_changing_day(self):
        id = self.store.add('2026-12-19','meal',{'name':'Rice','kcal':200,'protein':5,'carbs':40,'fat':3})
        row, = self.store.entries('2026-12-19')
        first = entry_values(row,{})
        self.store.db.execute('UPDATE entries SET day=? WHERE id=?',('2026-12-18',id))
        row, = self.store.entries('2026-12-18')
        second = entry_values(row,{})
        self.assertEqual(first['key'],second['key'])
        self.assertEqual(second['date'],'2026-12-18')
        self.assertEqual(first['kcal'],second['kcal'])

    def test_existing_notion_record_is_not_recreated_when_moved(self):
        client = NotionTracker.__new__(NotionTracker)
        client.api = Mock()
        page = {'id':'fixture-page','properties':{
            'Record ID':{'id':'key','type':'number','number':12},
            'Date':{'id':'date','type':'date','date':{'start':'2026-12-19'}},
        }}
        client.find_page = Mock(return_value=page)
        database = {'fields':{'key':{'id':'key','type':'number'},'date':{'id':'date','type':'date'}}}
        self.assertTrue(client.upsert(database,12,{'key':12,'date':'2026-12-18'}))
        client.api.assert_called_once_with('PATCH','/pages/fixture-page',json={
            'properties':{'date':property_value('date','2026-12-18')},
        })

    def test_table_arrangement_uses_property_names_and_preserves_width(self):
        schema = {'Day':{'id':'a'},'Calories':{'id':'b%3C'},'Day ID':{'id':'c'}}
        config = arrange_table(schema,{'type':'table','configuration':{
            'properties':[{'property_id':'b<','width':120,'visible':True}]}},['Calories','Day'])
        self.assertEqual(config,{'type':'table','properties':[
            {'property_id':'b%3C','visible':True,'width':120},
            {'property_id':'a','visible':True},{'property_id':'c','visible':False},
        ]})

    def test_query_requests_managed_properties_on_current_api_version(self):
        client = NotionTracker.__new__(NotionTracker)
        client.paginate = Mock(return_value=[])
        database = {'source_id':'source','fields':{'key':{'id':'key'},'date':{'id':'date'}}}
        client.query(database)
        client.paginate.assert_called_once_with('POST','/data_sources/source/query',
                                                params={'filter_properties':['key','date']})

    def test_monthly_column_layout_carries_to_new_views(self):
        client = NotionTracker.__new__(NotionTracker)
        client.parent = 'parent'
        view_id = '0eab6512-76bc-4e06-811b-12e60e7419a5'
        database = {'id':'db','source_id':'source','fields':{'date':{'id':'date','type':'date'},
                     'kcal':{'id':'kcal','type':'number'}},'months':['2026-12'],
                     'month_views':{'2026-12':view_id}}
        self.store.set(CONFIG_KEY,{'parent':client.parent,'databases':{'daily':database}})
        client.views = Mock(return_value=[{'id':view_id,'name':'Dec 2026','type':'table'}])
        client.schema = Mock(return_value={'Date':{'id':'date'},'Calories':{'id':'kcal'}})
        client.api = Mock(return_value={'id':'new-view'})
        client.layout(self.store,{'operation':'arrange_columns','dataset':'daily','view_id':view_id,
                                  'columns':['Calories','Date'],'all_months':True})
        config = client.read_config(self.store)
        start,end = month_bounds('2027-01')
        client.ensure_month_view(self.store,config,'daily','2027-01',start,end)
        created = client.api.call_args.kwargs['json']
        self.assertEqual(created['configuration']['properties'],[
            {'property_id':'kcal','visible':True},{'property_id':'date','visible':True}])
        self.assertEqual(created['filter']['and'][0]['date']['on_or_after'],'2027-01-01')
