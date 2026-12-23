import json
import unittest
from datetime import datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from budugu.garmin import GarminSync, GarminPageSync, DAILY_HEADERS, LEGACY_DAILY_HEADERS
from budugu.clients import RemoteError
from budugu.notion import rich_text
from budugu.notion_blocks import table_cells, cell_colors, plain_text
from budugu.store import Store


class GarminSyncTests(unittest.TestCase):
    def test_manual_refresh_bypasses_retry_and_updates_page(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        now = datetime(2026,12,23,18,0,tzinfo=ZoneInfo('Asia/Kolkata'))
        connections = Mock()
        connections.credential.return_value = 'configured'
        connections.get.return_value = {'data':[{'calendarDate':'2026-12-23',
            'movement':{'steps':{'value':8000,'goal':7000}},
            'calories':{'burnedTotal':2200,'burnedActive':350}}]}
        sync = GarminSync(connections,store,now)
        sync.retry_after = float('inf')
        page = Mock()
        page.uses_blocks.return_value = True
        result = sync.refresh_now(store,now,page)
        self.assertIn('Steps: 8,000',result)
        self.assertIn('Notion updated.',result)
        page.sync_day.assert_called_once_with(store,'2026-12-23')
        self.assertFalse(store.get('garmin_refresh_pending'))
        self.assertEqual(store.get('garmin_step_goal:2026-12-23'),7000)

        page.sync_day.side_effect = RemoteError('fixture unavailable')
        result = sync.refresh_now(store,now,page)
        self.assertIn('synchronization is queued',result)
        self.assertIn('2026-12-23',store.get('garmin_page_days'))

    def test_import_on_start_log_and_next_day_with_stable_entries(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        zone = ZoneInfo('Asia/Kolkata')
        now = datetime(2026,12,20,10,tzinfo=zone)
        connections = Mock()
        connections.credential.return_value = 'configured'

        def summary(date,steps):
            return {'calendarDate':date,'includesWellnessData':True,
                    'movement':{'steps':{'value':steps,'goal':6000 if date=='2026-12-19' else 7000}},
                    'calories':{'burnedTotal':2400,'burnedActive':150}}

        connections.get.return_value = {'data':[summary('2026-12-19',5000),summary('2026-12-20',100)]}
        sync = GarminSync(connections,store,now)
        sync.tick(store,now)
        self.assertEqual(connections.get.call_args.args[-1],
                         {'startDate':'2026-12-19','endDate':'2026-12-20'})
        steps = store.get('garmin_tracker_ids')['Garmin Steps']
        self.assertEqual(store.get('garmin_step_goal:2026-12-19'),6000)
        self.assertEqual(store.get('garmin_step_goal:2026-12-20'),7000)
        self.assertNotIn('Garmin Step Goal',store.get('garmin_tracker_ids'))
        first = store.db.execute('SELECT id,body FROM entries WHERE day=? AND tracker_id=?',
                                 ('2026-12-20',steps)).fetchone()
        self.assertEqual(json.loads(first['body']),100)
        sync.tick(store,now)
        self.assertEqual(connections.get.call_count,1)
        with store.db:
            store.add('2026-12-20','note','Test note')
        connections.get.return_value = {'data':[summary('2026-12-20',200)]}
        sync.tick(store,now)
        self.assertEqual(connections.get.call_args.args[-1],
                         {'startDate':'2026-12-20','endDate':'2026-12-20'})
        second = store.db.execute('SELECT id,body FROM entries WHERE day=? AND tracker_id=?',
                                  ('2026-12-20',steps)).fetchone()
        self.assertEqual((second['id'],json.loads(second['body'])),(first['id'],200))
        self.assertFalse(store.get('garmin_refresh_pending'))
        next_day = datetime(2026,12,21,0,15,tzinfo=zone)
        sync.tick(store,next_day)
        self.assertEqual(connections.get.call_count,3)
        self.assertEqual(connections.get.call_args.args[-1],
                         {'startDate':'2026-12-20','endDate':'2026-12-20'})
        self.assertNotIn('Garmin Resting HR (bpm)',store.get('garmin_tracker_ids'))

    def test_page_render_widens_and_verifies_table_before_archiving_old_blocks(self):
        notion = Mock()
        notion.parent = 'parent'
        heading = {'type':'heading_2','id':'heading',
                   'heading_2':{'rich_text':rich_text('Sun, 20 Dec 2026')}}
        table = {'type':'table','id':'meals'}
        notes = {'type':'toggle','id':'notes'}
        existing = {'type':'paragraph','id':'garmin',
                    'paragraph':{'rich_text':rich_text('Garmin · Steps 200')}}
        notion.paginate.return_value = [heading,table,existing,notes]
        sync = GarminPageSync(notion,Mock())
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        sync.values = Mock(return_value=['200','1,500','0','25','50'])
        nutrition = ['389 kcal','24 g','43 g','15 g']
        previous = nutrition+['200','1,500','0','25','50']
        desired = ['389 kcal','1,500','-1,111','24 g','43 g','15 g','','200','0','25','50','']
        sync.table_rows = Mock(side_effect=[
            [('header',LEGACY_DAILY_HEADERS,table_cells(LEGACY_DAILY_HEADERS)),('values',previous,table_cells(previous))],
            [('new-header',DAILY_HEADERS,table_cells(DAILY_HEADERS)),('new-values',desired,table_cells(desired))],
        ])
        notion.api.return_value = {'results':[{'type':'table','id':'expanded'}]}
        sync.render(store,'2026-12-20')
        calls = notion.api.call_args_list
        self.assertEqual(calls[0].kwargs['json']['position'],
                         {'type':'after_block','after_block':{'id':'meals'}})
        self.assertEqual(calls[1].args,('DELETE','/blocks/meals'))
        self.assertEqual(calls[2].args,('DELETE','/blocks/garmin'))
        self.assertEqual(sync.table_rows.call_args.args,('expanded',))

        notion.api.reset_mock()
        notion.paginate.return_value = [heading,{'type':'table','id':'expanded'},notes]
        sync.table_rows = Mock(return_value=[('new-header',DAILY_HEADERS,table_cells(DAILY_HEADERS)),
                                            ('new-values',desired,table_cells(desired))])
        sync.values.return_value = ['400','1,600','10','25','50']
        sync.render(store,'2026-12-20')
        self.assertEqual(notion.api.call_args.args,('PATCH','/blocks/new-values'))
        cells = notion.api.call_args.kwargs['json']['table_row']['cells']
        self.assertEqual([plain_text(cell) for cell in cells],
                         ['389 kcal','1,600','-1,211','24 g','43 g','15 g','','400','10','25','50',''])

    def test_page_render_applies_colors_even_when_values_have_not_changed(self):
        notion = Mock()
        notion.parent = 'parent'
        notion.paginate.return_value = [
            {'type':'heading_2','id':'heading','heading_2':{'rich_text':rich_text('Sun, 20 Dec 2026')}},
            {'type':'table','id':'table'},
        ]
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        store.set('garmin_step_goal:2026-12-20',7000)
        store.db.execute('INSERT INTO memory(key,value) VALUES (?,?)',('protein target','100 g'))
        sync = GarminPageSync(notion,Mock())
        sync.values = Mock(return_value=['7,000','2,500','220','25','50'])
        row = ['2300 kcal','2,500','-200','100 g','200 g','60 g','','7,000','220','25','50','']
        sync.table_rows = Mock(return_value=[('header',DAILY_HEADERS,table_cells(DAILY_HEADERS)),
                                            ('data',row,table_cells(row))])
        sync.render(store,'2026-12-20')
        colors = cell_colors(notion.api.call_args.kwargs['json']['table_row']['cells'])
        self.assertEqual([colors[i][0] for i in (2,3,7)],['green_background']*3)
        self.assertTrue(all(colors[i]==['default'] for i in (0,1,4,5,8,9,10)))

    def test_new_day_is_prepended_without_recreating_existing_blocks(self):
        notion = Mock()
        notion.parent = 'parent'
        notion.paginate.return_value = [
            {'type':'heading_2','id':'today','heading_2':{'rich_text':rich_text('Sun, 20 Dec 2026')}},
            {'type':'table','id':'today-table'},
            {'type':'toggle','id':'today-notes'},
            {'type':'heading_2','id':'yesterday','heading_2':{'rich_text':rich_text('Sat, 19 Dec 2026')}},
        ]
        sync = GarminPageSync(notion,Mock())
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        sync.values = Mock(return_value=['100','400','0','20','50'])
        sync.render(store,'2026-12-21')
        notion.api.assert_called_once()
        payload = notion.api.call_args.kwargs['json']
        self.assertEqual(payload['position'],{'type':'start'})
        self.assertEqual([child['type'] for child in payload['children']],['heading_2','table','toggle'])
