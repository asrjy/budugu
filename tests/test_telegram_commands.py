import importlib.util
import json
import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


path = Path(__file__).resolve().parents[1]/'deploy/hermes/telegram_commands.py'
spec = importlib.util.spec_from_file_location('telegram_commands',path)
commands = importlib.util.module_from_spec(spec)
spec.loader.exec_module(commands)


class TelegramCommandTests(unittest.TestCase):
    def test_only_paired_private_owner_can_refresh(self):
        private = SimpleNamespace(chat=SimpleNamespace(id=42,type='private'),
                                  from_user=SimpleNamespace(id=42))
        with patch.dict(os.environ,{'TELEGRAM_ALLOWED_USERS':'42','TELEGRAM_HOME_CHANNEL':'42'},clear=True):
            self.assertTrue(commands.owner_message(private))
            private.from_user.id = 41
            self.assertFalse(commands.owner_message(private))
            private.from_user.id = 42
            private.chat.type = 'group'
            self.assertFalse(commands.owner_message(private))
        with patch.dict(os.environ,{},clear=True):
            private.chat.type = 'private'
            self.assertFalse(commands.owner_message(private))

    def test_refresh_only_calls_private_ledger_route(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home/'bridge.key').write_text('fixture')
            with patch.dict(os.environ,{'HERMES_HOME':str(home),'BUDUGU_BRIDGE_URL':'http://127.0.0.1:18770'},clear=True):
                with patch.object(commands,'urlopen',return_value=BytesIO(json.dumps(
                    {'data':{'message':'Notion updated.'}}).encode())) as request:
                    self.assertEqual(commands.request_garmin_refresh(),'Notion updated.')
                    self.assertEqual(request.call_args.args[0].full_url,'http://127.0.0.1:18770/ledger')
                    self.assertEqual(json.loads(request.call_args.args[0].data),{'method':'refresh_garmin'})


class DenikiTelegramTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_owner_can_use_expense_buttons_and_card_is_edited(self):
        class HandlerStop(Exception):
            pass

        class TelegramError(Exception):
            pass

        modules = {
            'telegram': SimpleNamespace(InlineKeyboardMarkup=SimpleNamespace(de_json=lambda markup, bot: markup)),
            'telegram.ext': SimpleNamespace(ApplicationHandlerStop=HandlerStop),
            'telegram.error': SimpleNamespace(TelegramError=TelegramError),
        }
        query = SimpleNamespace(data='dn:fixture', answer=AsyncMock(), edit_message_text=AsyncMock())
        user = SimpleNamespace(id=41)
        message = SimpleNamespace(chat=SimpleNamespace(id=42, type='private'), message_id=77, reply_text=AsyncMock())
        update = SimpleNamespace(callback_query=query, effective_message=message, effective_user=user)
        context = SimpleNamespace(bot=None)
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {
            'TELEGRAM_ALLOWED_USERS': '42', 'TELEGRAM_HOME_CHANNEL': '42',
        }), patch.object(commands, 'request_ledger', return_value={'data': {'text': 'Queued for Deniki.', 'buttons': []}}) as ledger:
            with self.assertRaises(HandlerStop):
                await commands.deniki_button(update, context)
            ledger.assert_not_called()
            user.id = 42
            with self.assertRaises(HandlerStop):
                await commands.deniki_button(update, context)
            ledger.assert_called_once_with({'method': 'deniki_callback', 'data': 'dn:fixture', 'message_id': 77})
            query.edit_message_text.assert_awaited_once_with('Queued for Deniki.', reply_markup={'inline_keyboard': []})

    async def test_reply_to_deniki_prompt_is_routed_to_worker(self):
        class HandlerStop(Exception):
            pass

        class TelegramError(Exception):
            pass

        modules = {
            'telegram': SimpleNamespace(InlineKeyboardMarkup=SimpleNamespace(de_json=lambda markup, bot: markup)),
            'telegram.ext': SimpleNamespace(ApplicationHandlerStop=HandlerStop),
            'telegram.error': SimpleNamespace(TelegramError=TelegramError),
        }
        user = SimpleNamespace(id=42)
        bot = SimpleNamespace(id=101)
        parent = SimpleNamespace(message_id=77, from_user=bot, text=commands.CATEGORY_PROMPT, edit_text=AsyncMock())
        message = SimpleNamespace(chat=SimpleNamespace(id=42, type='private'), text='Household supplies',
                                  reply_to_message=parent, reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message, effective_user=user)
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {
            'TELEGRAM_ALLOWED_USERS': '42', 'TELEGRAM_HOME_CHANNEL': '42',
        }), patch.object(commands, 'request_ledger', return_value={'data': {'text': 'Pick the source.', 'buttons': []}}) as ledger:
            with self.assertRaises(HandlerStop):
                await commands.deniki_category_reply(update, SimpleNamespace(bot=bot))
            ledger.assert_called_once_with({'method': 'deniki_category_reply', 'message_id': 77, 'text': 'Household supplies'})
            parent.edit_text.assert_awaited_once_with('Pick the source.', reply_markup={'inline_keyboard': []})


if __name__=='__main__':
    unittest.main()
