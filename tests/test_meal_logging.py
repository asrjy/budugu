import json
import unittest
from datetime import datetime
from unittest.mock import Mock

from budugu.app import Assistant, ZONE
from budugu.store import Store


NOW = datetime(2026, 12, 16, 12, tzinfo=ZONE)
DAY = NOW.date().isoformat()
OWNER = 42
RICE_AND_DAL = {
    'type': 'meal', 'day': DAY, 'name': 'Rice and dal', 'kcal': 420,
    'protein': 15, 'carbs': 75, 'fat': 7,
}


class MealLoggingTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.store.set('owner', OWNER)
        self.telegram = Mock()
        self.model = Mock()
        self.assistant = Assistant(self.store, self.telegram, self.model, '', 'test-sheet')

    def send(self, text, actions=None, photo=False):
        if actions is not None:
            self.model.call.return_value = {'reply': '', 'actions': actions}
        message = {'chat': {'type': 'private', 'id': OWNER}, 'from': {'id': OWNER}, 'text': text}
        if photo:
            message['photo'] = [{'file_id': 'test-photo', 'width': 650, 'height': 480}]
            self.telegram.photo.return_value = 'test-image'
        with self.store.db:
            self.assistant.update({'message': message}, NOW)
        rows = list(self.store.db.execute('SELECT body,markup FROM outbox ORDER BY id'))
        with self.store.db:
            self.store.db.execute('DELETE FROM outbox')
        return rows

    def test_photo_logs_immediately_and_appears_in_today(self):
        self.send('Lunch', [RICE_AND_DAL], photo=True)
        self.assertEqual(self.store.totals(DAY)['kcal'], 420)
        self.model.call.reset_mock()
        message, = self.send('/today')
        self.assertIn('420 kcal', message['body'])
        self.assertIn('Rice and dal', message['body'])
        self.model.call.assert_not_called()

    def test_today_surfaces_unconfirmed_meals_without_counting_them(self):
        meal = {key: value for key, value in RICE_AND_DAL.items() if key != 'type'}
        pending = self.store.pending('meal', meal)
        other_day = self.store.pending('meal', {**meal, 'day': '2026-12-15', 'name': 'Other day'})
        messages = self.send('/today')
        body = '\n'.join(row['body'] for row in messages)
        self.assertIn('Rice and dal', body)
        self.assertIn('awaiting confirmation', body.lower())
        self.assertNotIn('Other day', body)
        markup = ' '.join(row['markup'] or '' for row in messages)
        self.assertIn(f'apply:{pending}', markup)
        self.assertNotIn(f'apply:{other_day}', markup)
        self.assertEqual(self.store.totals(DAY)['kcal'], 0)
        self.model.call.assert_not_called()

    def test_chat_can_switch_confirmation_on_and_off(self):
        self.send('Ask me before logging meals', [{'type': 'meal_logging', 'mode': 'confirm'}])
        estimate, = self.send('Lunch', [RICE_AND_DAL])
        pending = list(self.store.db.execute("SELECT id FROM pending WHERE kind='meal'"))
        draft, = pending
        self.assertIn(f"apply:{draft['id']}", estimate['markup'])
        self.assertEqual(self.store.totals(DAY)['kcal'], 0)
        self.send('Log my meals automatically from now on', [{'type': 'meal_logging', 'mode': 'auto'}])
        self.send('Dinner', [{**RICE_AND_DAL, 'kcal': 650}])
        self.assertEqual(self.store.totals(DAY)['kcal'], 650)
        self.assertEqual(len(list(self.store.db.execute('SELECT id FROM pending'))), 1)

    def test_meal_correction_updates_entry_without_adding_another(self):
        description = {'summary': 'Rice with yellow dal.', 'note': 'One bowl of rice and two ladles of dal.'}
        reply, = self.send('Lunch', [{**RICE_AND_DAL, **description}])
        self.assertIn(description['summary'], reply['body'])
        self.assertIn(description['note'], reply['body'])
        entry, = self.store.entries(DAY)
        self.send('Correction, that lunch was 350 kcal', [{**RICE_AND_DAL, 'kcal': 350, 'entry_id': entry['id']}])
        latest, = self.store.entries(DAY)
        self.assertEqual(latest['id'], entry['id'])
        meal = json.loads(latest['body'])
        self.assertEqual({key: meal[key] for key in description}, description)
        self.assertEqual(self.store.totals(DAY)['kcal'], 350)

    def test_explicit_estimate_only_stays_out_of_the_log(self):
        reply, = self.send('Estimate this without logging it', [{**RICE_AND_DAL, 'preview': True}], photo=True)
        self.assertIn('420 kcal', reply['body'])
        self.assertIsNone(reply['markup'])
        self.assertEqual(self.store.entries(DAY), [])
        self.assertEqual(list(self.store.db.execute('SELECT id FROM pending')), [])

    def test_chat_can_change_existing_checkin_settings(self):
        self.send('Move the evening check-in to 8 pm', [{'type': 'checkins', 'setting': '20:00'}])
        self.assertEqual(self.store.get('evening'), '20:00')
        self.send('Pause check-ins', [{'type': 'checkins', 'setting': 'off'}])
        self.assertFalse(self.store.get('checkins_enabled'))
