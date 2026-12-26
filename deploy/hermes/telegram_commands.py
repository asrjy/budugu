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
COMMANDS = (GARMIN_COMMAND,('today','Today’s tracker'),('week','Weekly tracker summary'),
    ('spend','Actual AI spending and allowance'),('status','Budugu and integration health'),
    ('undo','Undo the latest supported change'),('reminders','Upcoming reminders'),
    ('sync','Queue tracker synchronization'),('goals','Active personal goals'),
    ('commitments','Outstanding commitments'),('money','Today’s Fold spending'),('study','Study plan and available time'))


def owner_message(message):
    if message is None or message.chat.type!='private' or message.from_user is None:
        return False
    sender = str(message.from_user.id)
    allowed = {value.strip() for value in os.environ.get('TELEGRAM_ALLOWED_USERS','').split(',')}
    owner = os.environ.get('TELEGRAM_HOME_CHANNEL','').strip()
    return str(message.chat.id)==sender and sender in allowed and (not owner or sender==owner)


def request_command(command,operation_id=None,args=''):
    try:
        home = Path(os.environ.get('HERMES_HOME',Path.home()))
        secret = (home/'bridge.key').read_text().strip()
        url = os.environ.get('BUDUGU_BRIDGE_URL','http://127.0.0.1:18769').rstrip('/')
        payload = {'method':'refresh_garmin'} if command=='garmin' else {'method':'command','command':command,'operation_id':operation_id}
        if command in ('money','study'):
            payload['args'] = args
        request = Request(url+'/ledger',data=json.dumps(payload).encode(),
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
        return f'/{command} did not finish in time. Check the tracker before retrying.'


def request_garmin_refresh():
    return request_command('garmin')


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



async def deterministic_command(update,context):
    from telegram.ext import ApplicationHandlerStop
    message=update.effective_message
    if owner_message(message):
        command=message.text.split()[0].split('@')[0][1:].lower()
        operation_id=f'telegram-command:{getattr(update,"update_id",message.message_id)}:{command}'
        result=await asyncio.to_thread(request_command,command,operation_id,message.text.partition(' ')[2])
        try:
            for offset in range(0,len(result),3900):
                await message.reply_text(result[offset:offset+3900])
        except Exception as exc:
            log.warning('Command delivery failed: %s',type(exc).__name__)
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
            for command,_ in COMMANDS[1:]:
                self.add_handler(CommandHandler(command,deterministic_command,block=True),group=group)
        return result

    def menu_with_budugu(*args,**kwargs):
        menu,hidden_count = menu_commands(*args,**kwargs)
        return [*COMMANDS,*[item for item in menu if item[0] not in dict(COMMANDS)]],hidden_count

    Application.initialize = initialize_with_budugu
    commands.telegram_menu_commands = menu_with_budugu
