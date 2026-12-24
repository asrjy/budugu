import unittest
from datetime import datetime
from unittest.mock import Mock

from budugu.app import Assistant, ZONE
from budugu.ledger import dispatch
from budugu.sheets import WIDTH_METADATA, Workbook, month_rows
from budugu.store import Store
from budugu.workbook_layout import DEFAULT, SETTING, width_for


NOW = datetime(2026,12,17,10,tzinfo=ZONE)
MONTH = '2026-12'
LAYOUT = {'style':'daily_columns','columns':['protein','kcal','price_inr'],
          'theme':'blue','goals':{'calories':2100,'protein':100,'start_weight':92,'goal_weight':79}}
MEAL = {'type':'meal','day':MONTH+'-01','name':'Lunch','kcal':480,'protein':20,'carbs':50,'fat':12}


class WorkbookLayoutTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.assistant = Assistant(self.store,None,None,'','fixture')
        self.workbook = Workbook.__new__(Workbook)
        self.tab = {'sheetId':31,'gridProperties':{'rowCount':500,'columnCount':26}}
        self.workbook.tabs = Mock(return_value={MONTH:self.tab})
        self.workbook.api = Mock(return_value={'sheets':[{
            'properties':{'title':MONTH},'data':[{'rowData':[]}],
        }]})

    def request(self, operation, **fields):
        with self.store.db:
            return dispatch(self.assistant,{'method':'workbook_layout','operation':operation,**fields},NOW,self.workbook)

    def add_meal(self, **fields):
        with self.store.db:
            return dispatch(self.assistant,{'method':'apply_action','action':{**MEAL,**fields}},NOW)

    def test_preview_and_apply_reflow_all_months_without_changing_entries(self):
        self.add_meal()
        self.add_meal(name='Free dinner',price_inr=0)
        self.add_meal(name='Snack',price_inr=40,price_estimated=True)
        self.store.add('2026-11-05','note','An older note')
        self.store.set_tracker(MONTH+'-01',1,'Done')
        self.store.db.execute('DELETE FROM dirty_months')
        before = list(self.store.db.execute('SELECT * FROM entries ORDER BY id'))
        old_rows = month_rows(self.store,MONTH)
        draft = self.request('preview',layout=LAYOUT)
        self.assertEqual(self.request('show')['layout'],DEFAULT)
        self.assertEqual(month_rows(self.store,MONTH),old_rows)
        first = draft['sample']['days'][0]
        self.assertEqual(first[1],['Food','Protein (g)','Calories','Price (₹)'])
        self.assertEqual(first[2],['Daily total',60.0,1440.0,'~₹40 known'])
        self.assertEqual(first[3],['Remaining',40.0,660.0,None])
        self.assertEqual(first[4],['Lunch',20.0,480.0,None])
        self.assertEqual(first[5][-1],0)
        self.assertIn(['Workout','Done'],first)
        self.assertTrue(all(call.args==('GET',) for call in self.workbook.api.call_args_list))
        applied = self.request('apply',draft_id=draft['draft_id'])
        self.assertEqual(applied['months_queued'],['2026-11',MONTH])
        self.assertEqual(list(self.store.db.execute('SELECT * FROM entries ORDER BY id')),before)
        self.assertEqual(month_rows(self.store,'2027-01')[1][1][2:6],
                         ['Food','Protein (g)','Calories','Price (₹)'])
        previous = self.request('show')['previous_layout']
        self.assertEqual(previous,DEFAULT)
        rollback = self.request('preview',layout=previous)
        self.request('apply',draft_id=rollback['draft_id'])
        self.assertEqual(month_rows(self.store,MONTH),old_rows)

    def test_expansion_stops_at_manual_content(self):
        self.workbook.api.return_value['sheets'][0]['data'][0]['rowData'] = [
            {'values':[{'userEnteredValue':{'formulaValue':'=1+1'}}]},
        ]
        self.assertEqual(self.request('preview',layout=LAYOUT)['conflicts'],[MONTH])
        self.assertEqual(self.request('show')['layout'],DEFAULT)
        self.assertEqual(self.workbook.api.call_args.kwargs['params']['ranges'],["'2026-12'!G1:Z500"])

    def test_sync_records_managed_columns_atomically_with_values(self):
        config = self.request('preview',layout=LAYOUT)['layout']
        self.store.set(SETTING,config)
        live_rows=[]
        def api(method,path=None,**kwargs):
            nonlocal live_rows
            if method=='POST':
                for request in kwargs['json']['requests']:
                    if 'updateCells' in request:
                        live_rows=request['updateCells']['rows']
                return {}
            ranges=kwargs.get('params',{}).get('ranges','')
            return {'sheets':[{'properties':{'title':MONTH},'data':[{'rowData':live_rows if isinstance(ranges,str) and '!A1:' in ranges else []}]}]}
        self.workbook.api.side_effect=api
        def last_post():
            return next(call.kwargs['json']['requests'] for call in reversed(self.workbook.api.call_args_list) if call.args[0]=='POST')
        self.workbook.sync(self.store,MONTH)
        requests = last_post()
        wide = width_for(MONTH,config)
        self.assertEqual(requests[1]['updateCells']['range']['endColumnIndex'],wide)
        self.assertEqual(requests[-1]['createDeveloperMetadata']['developerMetadata']['metadataValue'],str(wide))
        self.tab['metadata'] = [{'metadataKey':WIDTH_METADATA,'metadataValue':str(wide),'metadataId':77}]
        self.store.set(SETTING,DEFAULT)
        self.workbook.sync(self.store,MONTH)
        requests = last_post()
        self.assertEqual(requests[1]['updateCells']['range']['endColumnIndex'],wide)
        self.assertEqual(len(requests[1]['updateCells']['rows'][0]['values']),6)
        self.assertEqual(requests[-1]['updateDeveloperMetadata']['developerMetadata'],{'metadataValue':'6'})

    def test_meal_price_survives_regular_correction(self):
        self.add_meal(price_inr=125,price_estimated=True)
        entry, = self.store.entries(MONTH+'-01')
        self.add_meal(entry_id=entry['id'],name='Corrected lunch',protein=21)
        record = dispatch(self.assistant,{'method':'read_entries','start':MONTH+'-01'},NOW)['days'][0]['entries'][0]
        self.assertEqual((record['value']['price_inr'],record['value']['price_estimated']),(125,True))
