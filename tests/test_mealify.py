import json
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from PIL import Image

from budugu.app import Assistant, ZONE
from budugu.ledger import dispatch
from budugu.mealify_card import render_card
from budugu.store import Store


NOW = datetime(2026,12,28,12,tzinfo=ZONE)
OWNER = 42
MEAL = {'name':'Vegetable curry and roti','kcal':540,'protein':21,'carbs':72.5,'fat':18}
PHOTOS = [{'file_id':'small','width':160,'height':120},{'file_id':'large','width':1024,'height':768}]


class MealifyTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.store.set('owner',OWNER)
        self.telegram = Mock()
        self.telegram.api.return_value = {'message_id':73}
        photo = BytesIO()
        Image.new('RGB',(860,640),'#c75a32').save(photo,'JPEG')
        self.telegram.download_photo.return_value = ('photos/photo.jpg',photo.getvalue())
        self.model = Mock()
        self.assistant = Assistant(self.store,self.telegram,self.model,'',None)
        self.meal = self.store.add('2026-12-28','meal',MEAL)
        self.store.add('2026-12-27','meal',{**MEAL,'name':'Greek yogurt','kcal':170,'slot':'breakfast'})
        self.store.pending('meal',{**MEAL,'name':'Pending sandwich'})

    @staticmethod
    def message(**fields):
        return {'from':{'id':OWNER},'chat':{'id':OWNER,'type':'private'},'message_id':12,**fields}

    def relay(self, update,now=NOW):
        return dispatch(self.assistant,{'method':'mealify','update':update},now)

    def test_caption_and_number_render_latest_saved_amounts(self):
        state = self.relay({'message':self.message(caption='/mealify curry and roti',photo=PHOTOS)})
        self.assertEqual(state,{'handled':True,'waiting':'choice'})
        prompt = self.telegram.api.call_args.kwargs
        self.assertIn('1. Vegetable curry and roti',prompt['text'])
        self.assertNotIn('Greek yogurt',prompt['text'])
        self.assertEqual(prompt['reply_markup']['inline_keyboard'][0][0]['callback_data'],'mealify:1')

        corrected = {**MEAL,'kcal':550,'fiber':0}
        self.store.db.execute('UPDATE entries SET body=? WHERE id=?',(json.dumps(corrected),self.meal))
        before = self.store.totals('2026-12-28')
        with patch('budugu.mealify_card.render_card',wraps=render_card) as render:
            state = self.relay({'message':self.message(text='1')})
            self.assertEqual(render.call_args.args[1],corrected)
        self.assertEqual(state,{'handled':True,'waiting':''})
        self.telegram.download_photo.assert_called_once_with('large',8_000_000)
        chat,content,reply_to = self.telegram.send_photo.call_args.args
        self.assertEqual((chat,reply_to),(OWNER,12))
        with Image.open(BytesIO(content)) as card:
            self.assertEqual((card.format,card.size),('JPEG',(1080,1080)))
            self.assertGreater(card.getpixel((540,435))[0],160)
            self.assertLess(card.getpixel((540,1075))[0],35)
        self.assertEqual(self.store.totals('2026-12-28'),before)
        self.model.call.assert_not_called()

    def test_standalone_command_then_photo_and_stale_or_valid_button(self):
        self.assistant.update({'message':self.message(text='/mealify yesterday')},NOW)
        self.assertEqual(self.assistant.mealify.waiting,'photo')
        self.assistant.update({'message':self.message(photo=PHOTOS)},NOW)
        prompt = self.telegram.api.call_args.kwargs['text']
        self.assertIn('Greek yogurt',prompt)
        self.assertNotIn('Vegetable curry',prompt)
        self.assertNotIn('Pending sandwich',prompt)
        callback = {'id':'callback','from':{'id':OWNER},'data':'mealify:1','message':self.message(message_id=72)}
        self.assistant.update({'callback_query':callback},NOW)
        self.telegram.send_photo.assert_not_called()
        callback['message']['message_id'] = 73
        self.assistant.update({'callback_query':callback},NOW)
        self.telegram.send_photo.assert_called_once()
        self.assistant.update({'callback_query':callback},NOW)
        self.telegram.send_photo.assert_called_once()
        self.model.call.assert_not_called()

    def test_expiry_cancellation_and_private_scope(self):
        strangers = self.message(caption='/mealify',photo=PHOTOS,**{'from':{'id':OWNER+1}})
        self.assertFalse(self.relay({'message':strangers})['handled'])
        self.telegram.api.assert_not_called()
        photo = self.message(photo=PHOTOS)
        self.assertFalse(self.relay({'message':photo})['handled'])
        self.relay({'message':self.message(text='/mealify',reply_to_message=photo)})
        self.assertFalse(self.relay({'message':self.message(text='1')},NOW+timedelta(minutes=16))['handled'])
        self.relay({'message':self.message(text='/mealify')})
        self.relay({'message':self.message(text='/mealify cancel')})
        self.assertFalse(self.relay({'message':photo})['handled'])
        self.telegram.download_photo.assert_not_called()

    def test_removed_meal_does_not_render_a_different_entry(self):
        self.relay({'message':self.message(caption=f'/mealify #{self.meal}',photo=PHOTOS)})
        self.store.db.execute('DELETE FROM entries WHERE id=?',(self.meal,))
        self.relay({'message':self.message(text='1')})
        self.assertIn('was removed',self.telegram.api.call_args.kwargs['text'])
        self.telegram.download_photo.assert_not_called()

    def test_bad_photo_can_be_replaced(self):
        self.telegram.download_photo.return_value = ('photos/photo.jpg',b'not a photo')
        self.relay({'message':self.message(caption='/mealify',photo=PHOTOS)})
        state = self.relay({'message':self.message(text='1')})
        self.assertEqual(state,{'handled':True,'waiting':''})
        self.assertIn('Send it as a Telegram photo',self.telegram.api.call_args.kwargs['text'])
        self.telegram.send_photo.assert_not_called()


if __name__=='__main__':
    unittest.main()
