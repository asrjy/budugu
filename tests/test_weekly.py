import unittest
from datetime import date, datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from budugu.garmin import GarminPageSync
from budugu.notion import rich_text
from budugu.notion_blocks import DAILY_HEADERS, plain_text, table_cells
from budugu.store import Store
from budugu.meal_days import set_skipped
from budugu.weekly import WeeklySummarySync, latest_closed_week, weekly_rows


class WeeklySummaryTests(unittest.TestCase):
    def test_week_closes_after_saturday_at_0015(self):
        zone = ZoneInfo('Asia/Kolkata')
        self.assertEqual(latest_closed_week(datetime(2026,12,19,23,59,tzinfo=zone)),date(2026,12,12))
        self.assertEqual(latest_closed_week(datetime(2026,12,20,0,14,tzinfo=zone)),date(2026,12,12))
        self.assertEqual(latest_closed_week(datetime(2026,12,20,0,15,tzinfo=zone)),date(2026,12,19))

    def test_missing_nutrition_days_are_excluded_and_step_goals_are_date_specific(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        store.db.execute('INSERT INTO memory(key,value) VALUES (?,?)',('protein target','100 g'))
        for day,kcal,protein in (('2026-12-16',2000,100),('2026-12-17',2700,80)):
            for slot in ('breakfast','lunch','dinner'):
                store.add(day,'meal',{'name':slot,'kcal':kcal if slot=='breakfast' else 0,
                    'protein':protein if slot=='breakfast' else 0,'carbs':60,'fat':8,'slot':slot})
        days = {
            '2026-12-16':{'Calories Intake':'2000 kcal','Total Burn (kcal)':'2500','Protein (g)':'100 g'},
            '2026-12-17':{'Calories Intake':'2700 kcal','Total Burn (kcal)':'2500','Protein (g)':'80 g'},
            '2026-12-18':{'Calories Intake':'0 kcal','Total Burn (kcal)':'2500','Protein (g)':'0 g'},
        }
        garmin = {
            '2026-12-16':{'Garmin Steps':6000,'Garmin Step Goal':6000},
            '2026-12-17':{'Garmin Steps':6000,'Garmin Step Goal':7000},
            '2026-12-18':{'Garmin Steps':7500,'Garmin Step Goal':7000},
        }
        values = dict(weekly_rows(store,days,garmin,'3',date(2026,12,19))[1:])
        self.assertEqual(values['Calorie deficit days'],'1 / 2 recorded days')
        self.assertEqual(values['Calorie surplus days'],'1 / 2 recorded days')
        self.assertEqual(values['Step goal days'],'2 / 3 recorded days')
        self.assertEqual(values['Protein goal days'],'1 / 2 recorded days · 100 g/day')
        self.assertEqual(values['Net calorie offset'],'-300 kcal (2 recorded days)')
        self.assertEqual(values['Nutrition days logged'],'2 / 7 days')
        self.assertEqual(values['Active rest days'],'No data')

    def test_weekly_summary_stays_below_sunday_and_above_previous_saturday(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        notion = Mock()
        notion.parent = 'parent'
        notion.paginate.return_value = [
            {'type':'heading_2','id':'sun','heading_2':{'rich_text':rich_text('Sun, 20 Dec 2026')}},
            {'type':'toggle','id':'sunday-notes'},
            {'type':'heading_2','id':'sat','heading_2':{'rich_text':rich_text('Sat, 19 Dec 2026')}},
            {'type':'table','id':'daily','table':{'table_width':12}},
            {'type':'toggle','id':'notes'},
            {'type':'heading_2','id':'older','heading_2':{'rich_text':rich_text('Sat, 12 Dec 2026')}},
        ]
        page = Mock()
        page.heading_day.side_effect = GarminPageSync.heading_day
        row = ['2100 kcal','2500','-400','100 g','250 g','40 g','20 g','7,000','200','20','49','Y']
        page.table_rows.return_value = [('header',DAILY_HEADERS,table_cells(DAILY_HEADERS)),
                                        ('data',row,table_cells(row))]
        garmin = Mock()
        garmin.fetch_daily.return_value = {}
        sync = WeeklySummarySync(notion,garmin,page)
        sync.workout_count = Mock(return_value='3')
        self.assertTrue(sync.render(store,date(2026,12,19)))
        payload = notion.api.call_args.kwargs['json']
        self.assertEqual(payload['position'],{'type':'after_block','after_block':{'id':'sunday-notes'}})
        self.assertEqual(payload['children'][0]['type'],'heading_3')
        table = payload['children'][1]['table']
        self.assertEqual(table['table_width'],2)
        cells = table['children'][1]['table_row']['cells']
        self.assertEqual([plain_text(cell) for cell in cells],['Workouts done','3'])
        self.assertEqual(store.get('weekly_daily_rows'),{'data':'2026-12-19'})

        self.assertEqual(dict(sync.published_rows(store, date(2026, 12, 19)))['Workouts done'], '3')
        notion.paginate.assert_called_once()

    def test_history_recovers_preexisting_published_week_once(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        notion, page = Mock(), Mock()
        notion.parent = 'parent'
        notion.paginate.return_value = [
            {'type': 'heading_3', 'heading_3': {
                'rich_text': rich_text('Weekly summary · 13 Dec 2026 – 19 Dec 2026')}},
            {'type': 'table', 'id': 'older', 'table': {'table_width': 2}},
        ]
        page.table_rows.return_value = [('header', ['Weekly target', 'Value'], []),
                                        ('workouts', ['Workouts done', '5'], [])]
        sync = WeeklySummarySync(notion, Mock(), page)
        for _ in range(2):
            self.assertEqual(sync.published_rows(store, date(2026, 12, 19)), [['Workouts done', '5']])
        page.table_rows.assert_called_once_with('older')
        notion.paginate.assert_called_once()
        notion.api.assert_not_called()

    def test_relocation_verifies_the_copied_summary_before_archiving_only_the_old_pair(self):
        notion = Mock()
        notion.parent = 'parent'
        sunday = {'type':'heading_2','id':'sun','heading_2':{'rich_text':rich_text('Sun, 20 Dec 2026')}}
        saturday = {'type':'heading_2','id':'sat','heading_2':{'rich_text':rich_text('Sat, 19 Dec 2026')}}
        sunday_notes = {'type':'toggle','id':'sunday-notes'}
        saturday_notes = {'type':'toggle','id':'saturday-notes'}
        heading = {'type':'heading_3','id':'old-heading','heading_3':{'rich_text':rich_text('Weekly summary · 13 Dec 2026 – 19 Dec 2026')}}
        table = {'type':'table','id':'old-table','table':{'table_width':2,'has_column_header':True}}
        new_heading = {**heading,'id':'new-heading'}
        new_table = {**table,'id':'new-table'}
        notion.paginate.side_effect = [
            [sunday,sunday_notes,saturday,saturday_notes,heading,table],
            [sunday,sunday_notes,new_heading,new_table,saturday,saturday_notes,heading,table],
        ]
        rows = [('header',['Weekly target','Value'],table_cells(['Weekly target','Value'])),
                ('rest',['Active rest days','2'],table_cells(['Active rest days','2']))]
        page = Mock()
        page.table_rows.return_value = rows
        notion.api.return_value = {'results':[new_heading,new_table]}
        sync = WeeklySummarySync(notion,Mock(),page)
        sync.relocate_existing('2026-12-19')
        calls = notion.api.call_args_list
        self.assertEqual(calls[0].kwargs['json']['position'],
                         {'type':'after_block','after_block':{'id':'sunday-notes'}})
        self.assertEqual(calls[1].args,('DELETE','/blocks/old-table'))
        self.assertEqual(calls[2].args,('DELETE','/blocks/old-heading'))
        self.assertEqual(page.table_rows.call_args.args,('new-table',))
