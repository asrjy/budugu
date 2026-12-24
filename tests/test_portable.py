import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

from budugu.cli import configure_profile, pair_owner
from budugu.clients import OpenRouter, BudgetExceeded
from budugu.config import local_zone
from budugu.managed_page import ManagedPage, MEAL_HEADERS
from budugu.notion import rich_text
from budugu.notion_blocks import NUTRITION_SUMMARY_HEADERS, table_cells, plain_text
from budugu.store import Store
from budugu.weekly import weekly_rows


class PortableSetupTests(unittest.TestCase):
    def test_profile_is_private_and_preserves_owner_skills(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            'TELEGRAM_BOT_TOKEN': 'test-bot', 'OPENROUTER_API_KEY': 'test-router',
            'NOTION_API_KEY': 'test-notion', 'GARMIN_API_KEY': 'test-garmin',
            'BUDUGU_BRIDGE_PORT': '18770', 'BUDUGU_TIMEZONE': 'UTC',
        }, clear=True):
            state = Path(directory)
            home, secret, env = configure_profile(state, 42, Path(sys.executable))
            config = yaml.safe_load((home/'config.yaml').read_text())
            self.assertEqual(config['model']['base_url'], 'http://127.0.0.1:18770/v1')
            self.assertEqual(config['model']['api_key'], secret)
            self.assertEqual(env['TELEGRAM_ALLOWED_USERS'], '42')
            self.assertEqual(env['HERMES_TIMEZONE'], 'UTC')
            self.assertNotIn('OPENROUTER_API_KEY', env)
            self.assertNotIn('NOTION_API_KEY', env)
            self.assertNotIn('GARMIN_API_KEY', env)
            self.assertEqual((home/'bridge.key').stat().st_mode & 0o777, 0o600)
            skill = home/'skills'/'budugu-tracker'/'SKILL.md'
            self.assertTrue(skill.is_file())
            skill.write_text('owner customization')
            _, next_secret, _ = configure_profile(state, 42, Path(sys.executable))
            self.assertEqual(next_secret, secret)
            self.assertEqual(skill.read_text(), 'owner customization')

    def test_explicit_owner_pairing_cannot_replace_existing_owner(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        telegram = Mock()
        with patch.dict(os.environ, {'BUDUGU_OWNER_ID':'42'}, clear=True):
            self.assertEqual(pair_owner(store,telegram),42)
            self.assertEqual(pair_owner(store,telegram),42)
        with patch.dict(os.environ, {'BUDUGU_OWNER_ID':'43'}, clear=True):
            with self.assertRaises(ValueError):
                pair_owner(store,telegram)
        telegram.api.assert_not_called()

    def test_custom_timezone_and_budget(self):
        with patch.dict(os.environ, {'BUDUGU_TIMEZONE':'UTC','BUDUGU_MONTHLY_BUDGET_USD':'1.50'},clear=True):
            self.assertEqual(str(local_zone()),'UTC')
            model = OpenRouter('test-key',':memory:')
            self.addCleanup(model.db.close)
            self.addCleanup(model.session.close)
            self.assertEqual(model.limit,1_500_000)
            model.reserve('2026-12',1_400_000)
            with self.assertRaises(BudgetExceeded):
                model.reserve('2026-12',100_001)


class ManagedPageTests(unittest.TestCase):
    def test_fresh_notion_page_without_a_watch(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        day = '2026-12-20'
        store.set('notion_tracker',{'layout':'page'})
        store.add(day,'meal',{'name':'Breakfast','kcal':420,'protein':28,'carbs':43,'fat':15,'fiber':7})
        store.add(day,'note','Woke at 08:15')
        store.db.execute("INSERT INTO trackers (id,label,kind,position) VALUES (99,'Mobility','yes/no',2)")
        store.set_tracker(day,99,'Done')
        self.assertEqual(store.get('page_dirty_days'),[day])

        page = Mock()
        page.garmin.enabled = False
        page.notion.parent = 'parent'
        heading = {'type':'heading_2','id':'heading','heading_2':{'rich_text':rich_text('Sun, 20 Dec 2026')}}
        table = {'type':'table','id':'summary','table':{'table_width':6}}
        notes = {'type':'toggle','id':'notes','toggle':{'rich_text':rich_text('Notes')}}
        page.notion.paginate.side_effect = [[],[heading,table,notes],[],
            [{'type':'paragraph','id':'managed-note','paragraph':{'rich_text':rich_text('Activity and notes\nWoke at 08:15\nMobility: Done')}}]]
        page.notion.api.return_value = {'results':[{'type':'table','id':'meal-table'}]}
        row = ['420 kcal','28 g','43 g','15 g','7 g','Y']
        meal_row = ['Breakfast','420','28','43','15','7']
        page.table_rows.side_effect = lambda id: ([('mh',MEAL_HEADERS,table_cells(MEAL_HEADERS)),('mr',meal_row,table_cells(meal_row))]
            if id=='meal-table' else [('header',NUTRITION_SUMMARY_HEADERS,table_cells(NUTRITION_SUMMARY_HEADERS)),('data',row,table_cells(row))])
        ManagedPage(page).render(store,day)
        calls = page.notion.api.call_args_list
        created = calls[0].kwargs['json']['children']
        self.assertEqual(created[1]['table']['table_width'],6)
        self.assertEqual([plain_text(cell) for cell in created[1]['table']['children'][1]['table_row']['cells']],row)
        meal_table = calls[-1].kwargs['json']['children'][0]['table']
        self.assertEqual([plain_text(cell) for cell in meal_table['children'][0]['table_row']['cells']],MEAL_HEADERS)
        self.assertEqual([plain_text(cell) for cell in meal_table['children'][1]['table_row']['cells']],
                         ['Breakfast','420','28','43','15','7'])
        page.values.assert_not_called()

    def test_weekly_rows_without_device(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        values = dict(weekly_rows(store,{}, {},'2',date(2026,12,19),include_garmin=False)[1:])
        self.assertEqual(values['Workouts done'],'2')
        self.assertNotIn('Step goal days',values)
        self.assertNotIn('Calorie deficit days',values)


if __name__ == '__main__':
    unittest.main()
