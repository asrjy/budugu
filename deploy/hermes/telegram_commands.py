"""Register Budugu's deterministic private-chat commands ahead of Hermes."""

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


log = logging.getLogger('budugu.telegram_commands')
GARMIN_COMMAND = ('garmin','Refresh Garmin and Notion (no AI)')
MEALIFY_COMMAND = ('mealify','Make a share card for a logged meal')
COMMANDS = (GARMIN_COMMAND,('today','Today’s tracker'),('week','Weekly tracker summary'),
    ('spend','Actual AI spending and allowance'),('status','Budugu and integration health'),
    ('undo','Undo the latest supported change'),('reminders','Upcoming reminders'),
    ('sync','Queue tracker synchronization'),('goals','Active personal goals'),
    ('commitments','Outstanding commitments'),('study','Study plan and available time'),
    ('insights','Patterns in sleep, recovery and daily habits'),
    ('deniki','Deniki spending and sync'),
    MEALIFY_COMMAND)
MEALIFY_REQUEST = re.compile(r'^\s*(?:/mealify(?:@\w+)?|mealify)(?=$|[\s:])',re.I)
MEALIFY_NUMBER = re.compile(r'^\s*[0-9]{1,3}\s*$')
CATEGORY_PROMPT = 'Reply to this message with the new category name.'


def owner_message(message, user=None):
    if message is None or message.chat.type!='private':
        return False
    user = user or message.from_user
    if user is None:
        return False
    sender = str(user.id)
    allowed = {value.strip() for value in os.environ.get('TELEGRAM_ALLOWED_USERS','').split(',')}
    owner = os.environ.get('TELEGRAM_HOME_CHANNEL','').strip()
    return str(message.chat.id)==sender and sender in allowed and (not owner or sender==owner)


def request_ledger(payload):
    home = Path(os.environ.get('HERMES_HOME',Path.home()))
    secret = (home/'bridge.key').read_text().strip()
    url = os.environ.get('BUDUGU_BRIDGE_URL','http://127.0.0.1:18769').rstrip('/')
    request = Request(url+'/ledger',data=json.dumps(payload).encode(),
                      headers={'Content-Type':'application/json','Authorization':'Bearer '+secret})
    with urlopen(request,timeout=55) as response:
        return json.load(response)


def request_command(command,operation_id=None,args=''):
    try:
        payload = {'method':'refresh_garmin'} if command=='garmin' else {'method':'command','command':command,'operation_id':operation_id}
        if command in ('study','insights','deniki'):
            payload['args'] = args
        payload = request_ledger(payload)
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


async def mealify_update(update,context):
    from telegram.error import TelegramError
    from telegram.ext import ApplicationHandlerStop

    message = update.effective_message
    callback = update.callback_query
    if not owner_message(message,update.effective_user):
        if callback or MEALIFY_REQUEST.match((getattr(message,'caption',None) or getattr(message,'text',None) or '')):
            raise ApplicationHandlerStop
        return
    waiting = context.chat_data.get('mealify')
    text = message.caption or message.text or ''
    if not (callback or MEALIFY_REQUEST.match(text) or
            (waiting=='photo' and message.photo) or (waiting=='choice' and MEALIFY_NUMBER.fullmatch(text))):
        return
    if callback:
        try:
            await callback.answer()
        except TelegramError as exc:
            log.warning('Mealify callback acknowledgement failed: %s',type(exc).__name__)
    try:
        result = await asyncio.to_thread(request_ledger,{'method':'mealify','update':update.to_dict()})
        state = result['data']
        context.chat_data['mealify'] = state['waiting']
        if not state['handled']:
            return
    except (OSError,ValueError,KeyError,TypeError) as exc:
        log.warning('Mealify request failed: %s',type(exc).__name__)
        await message.reply_text('Mealify could not finish. Please try again in a moment.')
    raise ApplicationHandlerStop


async def deniki_button(update,context):
    from telegram import InlineKeyboardMarkup
    from telegram.error import TelegramError
    from telegram.ext import ApplicationHandlerStop

    query = update.callback_query
    if not owner_message(update.effective_message,update.effective_user):
        raise ApplicationHandlerStop
    try:
        await query.answer()
    except TelegramError:
        pass
    try:
        result = await asyncio.to_thread(request_ledger,{'method':'deniki_callback','data':query.data,
                                                        'message_id':update.effective_message.message_id})
        if result.get('error'):
            await update.effective_message.reply_text(result['error'])
        else:
            state = result['data']
            markup = InlineKeyboardMarkup.de_json({'inline_keyboard':state['buttons']},context.bot)
            await query.edit_message_text(state['text'],reply_markup=markup)
    except TelegramError:
        log.info('Deniki card was already updated or no longer available.')
    except (OSError, ValueError, KeyError, TypeError):
        try:
            await update.effective_message.reply_text('Could not refresh the Deniki draft. Tap the button again.')
        except TelegramError:
            pass
    raise ApplicationHandlerStop


async def deniki_category_reply(update,context):
    from telegram import InlineKeyboardMarkup
    from telegram.error import TelegramError
    from telegram.ext import ApplicationHandlerStop

    message = update.effective_message
    if not owner_message(message,update.effective_user):
        return
    parent = message.reply_to_message
    if not (parent and parent.from_user and parent.from_user.id==context.bot.id
            and (parent.text or '').endswith(CATEGORY_PROMPT)):
        return
    try:
        response = await asyncio.to_thread(request_ledger,{'method':'deniki_category_reply',
                                           'message_id':parent.message_id,'text':message.text})
        result = response.get('data',response)
        if result.get('error'):
            await message.reply_text(result['error'])
        else:
            markup = InlineKeyboardMarkup.de_json({'inline_keyboard':result['buttons']},context.bot)
            await parent.edit_text(result['text'],reply_markup=markup)
    except (OSError, ValueError, KeyError, TypeError, TelegramError):
        try:
            await message.reply_text('Could not update the category. Reopen the draft and try again.')
        except TelegramError:
            pass
    raise ApplicationHandlerStop


def install_telegram_commands():
    from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
    from hermes_cli import commands

    initialize = Application.initialize
    menu_commands = commands.telegram_menu_commands

    async def initialize_with_budugu(self,*args,**kwargs):
        result = await initialize(self,*args,**kwargs)
        group = -100
        if not any(handler.callback is refresh_garmin_command for handler in self.handlers.get(group,[])):
            self.add_handler(CommandHandler(GARMIN_COMMAND[0],refresh_garmin_command,block=True),group=group)
            for command,_ in COMMANDS[1:]:
                if command!=MEALIFY_COMMAND[0]:
                    self.add_handler(CommandHandler(command,deterministic_command,block=True),group=group)
            self.add_handler(CallbackQueryHandler(mealify_update,pattern=r'^mealify:',block=True),group=group)
            self.add_handler(CallbackQueryHandler(deniki_button,pattern=r'^dn:',block=True),group=group)
            self.add_handler(MessageHandler(filters.REPLY & filters.TEXT & ~filters.COMMAND,deniki_category_reply,
                                            block=True),group=group-1)
            self.add_handler(MessageHandler(filters.PHOTO | filters.Regex(MEALIFY_REQUEST) |
                                            filters.Regex(MEALIFY_NUMBER),mealify_update,block=True),group=group)
        return result

    def menu_with_budugu(*args,**kwargs):
        menu,hidden_count = menu_commands(*args,**kwargs)
        return [*COMMANDS,*[item for item in menu if item[0] not in dict(COMMANDS)]],hidden_count

    Application.initialize = initialize_with_budugu
    commands.telegram_menu_commands = menu_with_budugu
