import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from budugu.notion_blocks import block_batch, page_blocks, DAILY_HEADERS, table_cells, daily_row, daily_table_cells, cell_colors, page_section_position
from budugu.notion import rich_text


ROOT = '00000000-0000-4000-8000-000000000001'
TOGGLE = '00000000-0000-4000-8000-000000000002'
TABLE = '00000000-0000-4000-8000-000000000003'
ROW = '00000000-0000-4000-8000-000000000004'
OTHER = '00000000-0000-4000-8000-000000000005'


class NotionBlockTests(unittest.TestCase):
    def test_append_uses_notions_list_envelope(self):
        notion = SimpleNamespace(parent=ROOT,api=Mock())
        notion.api.return_value = {'block':{},'results':[
            {'id':TOGGLE,'type':'toggle','toggle':{'rich_text':[{'plain_text':'Dec 20'}]}}
        ]}
        result = page_blocks(notion,{'operation':'append','blocks':[{'type':'toggle','text':'Dec 20'}]})
        self.assertEqual(result['blocks'][0]['text'],'Dec 20')
        notion.api.assert_called_once_with('PATCH','/blocks/'+ROOT+'/children',json={
            'children':[{'type':'toggle','toggle':{'rich_text':[{'type':'text','text':{'content':'Dec 20'}}]}}],
            'notifications':{'mode':'silent'},
        })

    def test_table_requires_rows_of_matching_width(self):
        with self.assertRaisesRegex(ValueError,'same number'):
            block_batch([{'type':'table','rows':[['Meal','Calories'],['Lunch']]}])

    def test_daily_append_auto_places_the_new_date_at_top(self):
        notion = SimpleNamespace(parent=ROOT,api=Mock(),paginate=Mock(return_value=[
            {'type':'heading_2','id':OTHER,'heading_2':{'rich_text':rich_text('Sun, 20 Dec 2026')}},
        ]))
        new = {'type':'heading_2','id':TOGGLE,'heading_2':{'rich_text':rich_text('Mon, 21 Dec 2026')}}
        notion.api.return_value = {'results':[new]}
        result = page_blocks(notion,{'operation':'append','blocks':[{'type':'heading_2','text':'Mon, 21 Dec 2026'}]})
        self.assertEqual(result['blocks'][0]['id'],TOGGLE)
        self.assertEqual(notion.api.call_args.kwargs['json']['position'],{'type':'start'})
        with self.assertRaisesRegex(ValueError,'already exists'):
            page_blocks(notion,{'operation':'append','blocks':[{'type':'heading_2','text':'Sun, 20 Dec 2026'}]})

    def test_missing_date_is_inserted_below_its_weekly_summary(self):
        blocks = [
            {'type':'heading_3','id':'weekly','heading_3':{'rich_text':rich_text('Weekly summary · 13 Dec 2026 – 19 Dec 2026')}},
            {'type':'table','id':'weekly-table'},
            {'type':'heading_2','id':'sat','heading_2':{'rich_text':rich_text('Sat, 19 Dec 2026')}},
            {'type':'toggle','id':'sat-notes'},
            {'type':'heading_3','id':'older-week','heading_3':{'rich_text':rich_text('Weekly summary · 06 Dec 2026 – 12 Dec 2026')}},
            {'type':'table','id':'older-week-table'},
            {'type':'heading_2','id':'older','heading_2':{'rich_text':rich_text('Fri, 11 Dec 2026')}},
        ]
        self.assertEqual(page_section_position(blocks,'2026-12-18'),{'type':'after_block','after_block':{'id':'sat-notes'}})
        self.assertEqual(page_section_position(blocks,'2026-12-12'),{'type':'after_block','after_block':{'id':'older-week-table'}})
        self.assertEqual(page_section_position(blocks,'2026-12-20'),{'type':'start'})

    def test_parent_chain_allows_editing_rows_inside_budugu(self):
        notion = SimpleNamespace(parent=ROOT,api=Mock())
        notion.api.side_effect = [
            {'id':ROW,'type':'table_row','parent':{'type':'block_id','block_id':TABLE}},
            {'id':TABLE,'type':'table','parent':{'type':'block_id','block_id':TOGGLE}},
            {'id':TOGGLE,'type':'toggle','parent':{'type':'page_id','page_id':ROOT}},
            {'id':ROW,'type':'table_row','table_row':{'cells':[[{'plain_text':'Lunch'}],[{'plain_text':'420'}]]}},
        ]
        result = page_blocks(notion,{'operation':'update','block_id':ROW,'cells':['Lunch','420']})
        self.assertEqual(result['cells'],['Lunch','420'])
        self.assertEqual(notion.api.call_args.args,('PATCH','/blocks/'+ROW))

    def test_old_nutrition_update_keeps_garmin_columns_in_daily_summary(self):
        notion = SimpleNamespace(parent=ROOT,api=Mock())
        original = ['500 kcal','2,000','-1,500','20 g','50 g','25 g','12 g','5,000','150','24','50','Y']
        updated = ['800 kcal','30 g','70 g','35 g']
        expected = ['800 kcal','2,000','-1,200','30 g','70 g','35 g','12 g','5,000','150','24','50','Y']
        notion.api.side_effect = [
            {'id':ROW,'type':'table_row','parent':{'type':'block_id','block_id':TABLE},
             'table_row':{'cells':table_cells(original)}},
            {'id':TABLE,'type':'table','parent':{'type':'page_id','page_id':ROOT}},
            {'results':[{'id':OTHER,'type':'table_row','table_row':{'cells':table_cells(DAILY_HEADERS)}}]},
            {'id':ROW,'type':'table_row','table_row':{'cells':table_cells(expected)}},
        ]
        result = page_blocks(notion,{'operation':'update','block_id':ROW,'cells':updated})
        self.assertEqual(result['cells'],expected)
        self.assertEqual(notion.api.call_args.kwargs['json']['table_row']['cells'],
                         daily_table_cells(expected))

    def test_daily_colors_use_signed_offset_and_met_goals_only(self):
        row = ['3000 kcal','2,500','+500','100 g','200 g','60 g','7,000','220','25','50']
        cells = daily_table_cells(row,step_goal=7000,protein_goal=100)
        colors = cell_colors(cells)
        self.assertEqual([colors[i][0] for i in (2,3,6)],
                         ['red_background','green_background','green_background'])
        row[2],row[3],row[6] = '0','99.9 g','6,999'
        colors = cell_colors(daily_table_cells(row,step_goal=7000,protein_goal=100,existing=cells))
        self.assertTrue(all(color==['default'] for color in colors))

    def test_daily_offset_is_signed_and_blank_with_missing_data(self):
        for intake,burn,offset in [
            ('2455.5 kcal','2,833','-377.5'),
            ('2947 kcal','2,469','+478'),
            ('2,000 kcal','2,000','0'),
            ('0 kcal','613','-613'),
            ('389 kcal','',''),
        ]:
            with self.subTest(intake=intake,burn=burn):
                row = daily_row(dict(zip(DAILY_HEADERS,[intake,burn,'old offset'])))
                self.assertEqual(row[:3],[intake,burn,offset])

    def test_scope_prevents_editing_another_page(self):
        notion = SimpleNamespace(parent=ROOT,api=Mock())
        notion.api.return_value = {'id':TOGGLE,'type':'toggle','parent':{'type':'page_id','page_id':OTHER}}
        with self.assertRaisesRegex(ValueError,'inside the configured Budugu page'):
            page_blocks(notion,{'operation':'update','block_id':TOGGLE,'text':'change'})
        notion.api.assert_called_once_with('GET','/blocks/'+TOGGLE)

    def test_scope_excludes_database_and_synced_blocks(self):
        for kind in ('child_database','synced_block'):
            with self.subTest(kind=kind):
                notion = SimpleNamespace(parent=ROOT,api=Mock())
                notion.api.return_value = {'id':TABLE,'type':kind,'parent':{'type':'page_id','page_id':ROOT}}
                with self.assertRaises(ValueError):
                    page_blocks(notion,{'operation':'list','block_id':TABLE})
                notion.api.assert_called_once_with('GET','/blocks/'+TABLE)
