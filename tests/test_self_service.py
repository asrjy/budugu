import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from budugu.integrations import Connections
from budugu.sheets import Workbook
from budugu.store import Store


MONTH = '2026-12'


class WorkbookSelfServiceTests(unittest.TestCase):
    def setUp(self):
        self.workbook = Workbook.__new__(Workbook)
        self.workbook.tabs = Mock(return_value={MONTH:{'sheetId':31,'gridProperties':{
            'columnCount':26,'rowCount':500}}})
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.store.set_tracker(MONTH+'-01',1,'Done')

    def mock_row(self):
        label = {'userEnteredValue':{'stringValue':'Workout'},'formattedValue':'Workout'}
        formula = {'userEnteredValue':{'formulaValue':'=A5'},'formattedValue':'Workout'}
        values = [{}, {}, {}, {}, {}, {}, label, label, label, formula]
        self.workbook.api = Mock(return_value={'sheets':[{'data':[{'rowData':[{'values':values}]}]}]})

    def test_inspection_reads_actual_cells_outside_tracker_columns(self):
        self.mock_row()
        report = self.workbook.inspect(MONTH,5,5)
        self.assertEqual(report['rows'][0]['cells']['G'],'Workout')
        self.assertNotIn('A',report['rows'][0]['cells'])
        self.assertEqual(self.workbook.api.call_args.kwargs['params']['ranges'],"'2026-12'!A5:Z5")

    def test_repair_rebuilds_managed_values_and_only_clears_literal_duplicates(self):
        self.mock_row()
        repaired = self.workbook.repair(self.store,MONTH,5,5,True)
        writes = [request['updateCells'] for request in self.workbook.api.call_args.kwargs['json']['requests']]
        self.assertEqual(repaired['repetitions_cleared'],['G5','H5','I5'])
        self.assertEqual([write['start']['columnIndex'] for write in writes],[0,6,7,8])
        self.assertEqual(writes[0]['rows'][0]['values'][:2],[
            {'userEnteredValue':{'stringValue':'Workout'}}, {'userEnteredValue':{'stringValue':'Done'}},
        ])
        self.assertTrue(all(write['fields']=='userEnteredValue' for write in writes))

    def test_inspection_respects_narrow_tabs(self):
        self.workbook.tabs.return_value[MONTH]['gridProperties']['columnCount'] = 6
        self.workbook.api = Mock(return_value={'sheets':[{'data':[{}]}]})
        self.assertEqual(self.workbook.inspect(MONTH,5,5)['rows'],[])
        self.assertEqual(self.workbook.api.call_args.kwargs['params']['ranges'],"'2026-12'!A5:F5")


class ConnectionTests(unittest.TestCase):
    def test_credential_stays_out_of_results_and_redirects_are_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory,'hevy-api-key').write_text('fixture-key')
            connections = Connections(directory)
            self.assertTrue(connections.list()[0]['configured'])
            response = Mock(status_code=200)
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.iter_content.return_value = [b'{"workout_count":12}']
            with patch('budugu.integrations.requests.get',return_value=response) as get:
                result = connections.get('hevy','/v1/workouts/count',{})
                with self.assertRaises(ValueError):
                    connections.get('hevy','/v1/../../other-host',{})
                self.assertEqual(get.call_count,1)
            self.assertEqual(result,{'workout_count':12})
            self.assertNotIn('fixture-key',json.dumps(connections.list()))
            self.assertEqual(get.call_args.args,('https://api.hevyapp.com/v1/workouts/count',))
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
