import importlib.util
import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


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


if __name__=='__main__':
    unittest.main()
