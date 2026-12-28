"""Private Telegram flow for choosing an existing meal and sharing its photo."""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from textwrap import shorten

from .meal_days import meal_slot


COMMAND = re.compile(r'^(?:/mealify(?:@\w+)?|mealify)(?=$|[\s:])[\s:]*',re.I)
NUMBER = re.compile(r'[0-9]{1,3}')
PREFIX = 'mealify:'
TTL = timedelta(minutes=15)
CHOICES = 6


@dataclass
class Draft:
    expires: datetime
    hint: str = ''
    photo_id: str = ''
    source_message: int = 0
    menu_message: int = 0
    entry_ids: tuple[int,...] = ()


def meal_options(db, hint, today):
    query = "SELECT id,day,body FROM entries WHERE kind='meal'"
    order = ' ORDER BY day DESC,id DESC'
    hint = hint.casefold()
    search = False
    if re.fullmatch(r'#[0-9]{1,18}',hint):
        rows = db.execute(query+' AND id=?',(int(hint[1:]),))
    elif hint in ('today','yesterday') or re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',hint):
        named_days = {'today':today,'yesterday':today-timedelta(days=1)}
        day = named_days[hint] if hint in named_days else date.fromisoformat(hint)
        rows = db.execute(query+' AND day=?'+order+' LIMIT ?',(day.isoformat(),CHOICES))
    else:
        search = bool(hint)
        rows = db.execute(query+order+' LIMIT ?', (80 if hint else CHOICES,))
    meals = [(row['id'],row['day'],json.loads(row['body'])) for row in rows]
    if not search:
        return meals,False
    words = set(re.findall(r'\w+',hint)) - {'a','and','the','with'}
    matches = []
    for entry in meals:
        meal = entry[2]
        name = f"{meal_slot(meal) or ''} {meal['name']}".casefold()
        if words.issubset(re.findall(r'\w+',name)):
            matches.append(entry)
    return (matches or meals)[:CHOICES],not matches and bool(meals)


class Mealify:
    def __init__(self, store, telegram):
        self.store = store
        self.tg = telegram
        self.draft = None

    @property
    def waiting(self):
        if self.draft:
            return 'choice' if self.draft.entry_ids else 'photo'
        return ''

    def say(self, text, **fields):
        return self.tg.api('sendMessage',chat_id=self.store.get('owner'),text=text,**fields)

    def handle(self, update, now):
        callback = update.get('callback_query')
        message = (callback or {}).get('message') or update.get('message') or {}
        owner = self.store.get('owner')
        chat = message.get('chat',{})
        if not owner or chat.get('type')!='private' or chat.get('id')!=owner or (callback or message).get('from',{}).get('id')!=owner:
            return False
        if self.draft and now>=self.draft.expires:
            self.draft = None
        if callback:
            data = callback.get('data','')
            if not data.startswith(PREFIX):
                return False
            choice = data.removeprefix(PREFIX)
            if self.draft and self.draft.menu_message==message['message_id'] and NUMBER.fullmatch(choice):
                self.select(int(choice))
            else:
                self.say('That Mealify menu has expired. Send a photo with /mealify to start again.')
            return True

        caption = (message.get('caption') or message.get('text') or '').strip()
        command = COMMAND.match(caption)
        reply = message.get('reply_to_message') or {}
        if command:
            hint = caption[command.end():].strip()[:160]
            if hint.casefold()=='cancel':
                self.draft = None
                self.say('Mealify cancelled.')
            else:
                photo_message = message if message.get('photo') else reply
                if photo_message.get('photo'):
                    self.choose(photo_message,hint,now)
                else:
                    self.say('Send the meal photo. I’ll show you logged meals to choose from.',
                             reply_markup={'force_reply':True,'input_field_placeholder':'Send a meal photo'})
                    self.draft = Draft(now+TTL,hint=hint)
            return True
        if self.waiting=='photo' and message.get('photo') and not caption.startswith('/'):
            self.choose(message,self.draft.hint or caption[:160],now)
            return True
        if self.waiting=='choice' and not message.get('photo') and NUMBER.fullmatch(caption):
            if reply and reply.get('message_id')!=self.draft.menu_message:
                return False
            self.select(int(caption))
            return True
        return False

    def choose(self, message, hint, now):
        try:
            options,fallback = meal_options(self.store.db,hint,now.date())
        except ValueError:
            self.say('Use a valid date in YYYY-MM-DD format with /mealify.')
            return
        if not options:
            self.draft = None
            self.say('No logged meals match. Reply to the photo with /mealify or /mealify YYYY-MM-DD to try a different day.')
            return
        title = 'No exact match. Choose from your recent logged meals.' if fallback else 'Which logged meal is in the photo?'
        lines = []
        for i,(_,day,meal) in enumerate(options,1):
            when = date.fromisoformat(day)
            name = shorten(meal['name'],width=100,placeholder='…')
            lines.append(f"{i}. {name} · {when:%d %b} · {meal['kcal']:g} kcal")
        buttons = [{'text':str(i),'callback_data':f'{PREFIX}{i}'} for i in range(1,len(lines)+1)]
        photo_id = max(message['photo'],key=lambda size:size['width']*size['height'])['file_id']
        source = message['message_id']
        menu = self.say(title+'\n\n'+'\n'.join(lines)+'\n\nTap a number or reply with it.',
                        reply_markup={'inline_keyboard':[buttons]},
                        reply_parameters={'message_id':source,'allow_sending_without_reply':True})
        self.draft = Draft(now+TTL,photo_id=photo_id,source_message=source,menu_message=menu['message_id'],
                           entry_ids=tuple(entry_id for entry_id,_,_ in options))

    def select(self, number):
        draft = self.draft
        if not 1<=number<=len(draft.entry_ids):
            self.say(f'Choose a meal from 1 to {len(draft.entry_ids)}.')
            return
        row = self.store.db.execute("SELECT body FROM entries WHERE kind='meal' AND id=?",
                                    (draft.entry_ids[number-1],)).fetchone()
        if row is None:
            self.say('That meal was removed. Choose another number or start again with /mealify.')
            return
        from .mealify_card import render_card

        try:
            _,content = self.tg.download_photo(draft.photo_id,8_000_000)
            card = render_card(content,json.loads(row['body']))
        except ValueError as exc:
            self.draft = None
            self.say(str(exc))
            return
        self.tg.send_photo(self.store.get('owner'),card,draft.source_message)
        self.draft = None
