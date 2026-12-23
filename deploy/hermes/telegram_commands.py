"""Register Budugu's deterministic private-chat commands ahead of Hermes."""

import asyncio
import json
import logging
import os
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


log = logging.getLogger('budugu.telegram_commands')
GARMIN_COMMAND = ('garmin','Refresh Garmin and Notion (no AI)')


def owner_message(message):
    if message is None or message.chat.type!='private' or message.from_user is None:
        return False
    sender = str(message.from_user.id)
    allowed = {value.strip() for value in os.environ.get('TELEGRAM_ALLOWED_USERS','').split(',')}
    owner = os.environ.get('TELEGRAM_HOME_CHANNEL','').strip()
    return str(message.chat.id)==sender and sender in allowed and (not owner or sender==owner)


def request_garmin_refresh():
    try:
        home = Path(os.environ.get('HERMES_HOME',Path.home()))
        secret = (home/'bridge.key').read_text().strip()
        url = os.environ.get('BUDUGU_BRIDGE_URL','http://127.0.0.1:18769').rstrip('/')
        request = Request(url+'/ledger',data=b'{"method":"refresh_garmin"}',
                          headers={'Content-Type':'application/json','Authorization':'Bearer '+secret})
        with urlopen(request,timeout=55) as response:
            payload = json.load(response)
        if isinstance(payload.get('error'),str):
            return payload['error']
        message = payload['data']['message']
        if not isinstance(message,str):
            raise ValueError('Invalid refresh response.')
        return message
    except (OSError,URLError,ValueError,KeyError,TypeError,AttributeError):
        return 'Garmin refresh did not finish in time. Check the tracker and try /garmin again.'


async def refresh_garmin_command(update,context):
    from telegram.ext import ApplicationHandlerStop

    message = update.effective_message
    if owner_message(message):
        progress = None
        try:
            progress = await message.reply_text('Refreshing Garmin…')
        except Exception as exc:
            log.warning('Garmin progress message failed: %s',type(exc).__name__)
        result = await asyncio.to_thread(request_garmin_refresh)
        try:
            if progress is not None:
                await progress.edit_text(result)
            else:
                await message.reply_text(result)
        except Exception as exc:
            log.warning('Garmin command delivery failed: %s',type(exc).__name__)
    # This command is fully handled here, including unauthorized requests.
    raise ApplicationHandlerStop


def install_telegram_commands():
    from telegram.ext import Application, CommandHandler
    from hermes_cli import commands

    initialize = Application.initialize
    menu_commands = commands.telegram_menu_commands

    async def initialize_with_budugu(self,*args,**kwargs):
        result = await initialize(self,*args,**kwargs)
        group = -100
        if not any(handler.callback is refresh_garmin_command for handler in self.handlers.get(group,[])):
            self.add_handler(CommandHandler(GARMIN_COMMAND[0],refresh_garmin_command,block=True),group=group)
        return result

    def menu_with_budugu(*args,**kwargs):
        menu,hidden_count = menu_commands(*args,**kwargs)
        return [GARMIN_COMMAND,*[item for item in menu if item[0]!=GARMIN_COMMAND[0]]],hidden_count

    Application.initialize = initialize_with_budugu
    commands.telegram_menu_commands = menu_with_budugu
