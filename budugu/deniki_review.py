"""Validate expense proposals and render Telegram choices for uncertain fields."""

import json
import re
from datetime import date, timedelta
from difflib import SequenceMatcher
from uuid import UUID, uuid4

from . import deniki


PAGE_SIZE = 8
CATEGORY_PROMPT = 'Reply to this message with the new category name.'


def normalized(value):
    return ' '.join(value.casefold().split())


def explicit_label(text, prefix):
    match = re.search(prefix + r'(?:"([^"\n]+)"|“([^”\n]+)”|([^\n,;.!?]+))',
                      text if isinstance(text, str) else '', re.IGNORECASE)
    if not match:
        return ''
    quoted, curly, plain = match.groups()
    label = quoted or curly or re.split(r'\s+(?:and\s+)?(?:category\b|source\b|paid\s+(?:with|from|using)\b|tag(?:ged|s| it)?\b|review before saving\b)',
                                        plain or '', maxsplit=1, flags=re.IGNORECASE)[0]
    label = ' '.join(label.split())
    return label if len(label) <= 80 else ''


def owner_choices(action, text):
    """Only explicit labels in the owner's message may bypass the two pickers."""
    return {**action,
            'category': explicit_label(text, r'\bcategory(?:\s*[:=]\s*|\s+(?:is\s+)?)'),
            'source': explicit_label(text, r'\b(?:source(?:\s*[:=]\s*|\s+(?:is\s+)?)|paid\s+(?:with|from|using)\s+)')}


def matching_id(items, name):
    key = normalized(name)
    return next((identity for identity, label in items.items() if normalized(label) == key), None)


def payee_choices(db, catalog, entered):
    key = normalized(entered)
    names = {}
    synced = db.execute('SELECT payee FROM deniki_expenses GROUP BY payee ORDER BY MAX(occurred_at) DESC')
    for name in [*catalog.get('payees', []), *(row[0] for row in synced)]:
        names.setdefault(normalized(name), name)
    if key in names:
        return names[key], []
    matches = []
    for candidate, name in names.items():
        if min(len(key), len(candidate)) >= 5 and abs(len(key) - len(candidate)) <= 2:
            ratio = SequenceMatcher(None, key, candidate, autojunk=False).ratio()
            if ratio >= .80:
                matches.append((ratio, name))
    return entered, [name for _, name in sorted(matches, key=lambda r: (-r[0], r[1].casefold()))[:3]]


def duplicate(db, draft, now):
    start = deniki.day_start(date.fromisoformat(draft['day']), now.tzinfo)
    end = deniki.day_start(date.fromisoformat(draft['day']) + timedelta(days=1), now.tzinfo)
    bounds = (draft['amount_paise'], start, end)
    rows = db.execute('''SELECT payee FROM deniki_expenses WHERE amount_paise=? AND occurred_at>=? AND occurred_at<?
                         UNION ALL
                         SELECT payee FROM deniki_requests WHERE status='queued' AND amount_paise=?
                         AND occurred_at>=? AND occurred_at<?''', (*bounds, *bounds))
    return any(normalized(row[0]) == normalized(draft['payee']) for row in rows)


def queue(db, draft, catalog, now, request_id=None):
    new_category = draft.get('new_category', '')
    action = {
        'amount_paise': draft['amount_paise'], 'payee': draft['payee'], 'day': draft['day'], 'note': draft['note'],
        'source': catalog['sources'][draft['source']], 'category': catalog['categories'].get(draft['category'], ''),
        'new_category': new_category,
        'tag_ids': draft['tags'], 'new_tags': draft['new_tags'],
    }
    result = deniki.queue_expense(db, action, now, request_id=request_id)
    source = action['source']
    if draft['source'] == catalog['default_source']:
        source += ' (Deniki default)'
    labels = [catalog['tags'][identity] for identity in draft['tags']] + draft['new_tags']
    summary = [new_category or action['category'], source, *labels]
    return {**result, 'message': result['message'] + '\n' + ' · '.join(summary)}


def has_category(draft, catalog):
    return draft['category'] in catalog['categories'] or bool(draft.get('new_category') and catalog.get('category_writes'))


def ready(draft, catalog):
    return (not draft['payee_choices'] and draft['source'] in catalog['sources'] and
            has_category(draft, catalog) and not draft['unconfirmed_tags'] and
            all(key in catalog.get('tags', {}) for key in draft['tags']))


def open_panel(draft, catalog, panel):
    items = catalog.get(panel, {})
    default = catalog.get('default_source') if panel == 'sources' else None
    choices = sorted(items, key=lambda key: (key != default, items[key].casefold()))
    draft.update(panel=panel, page=0, choices=choices, category_message_id=None)


def next_panel(draft, catalog):
    if not has_category(draft, catalog):
        open_panel(draft, catalog, 'categories')
    elif draft['source'] not in catalog['sources']:
        open_panel(draft, catalog, 'sources')
    else:
        open_panel(draft, catalog, '')


def capture(store, action, now):
    db = store.db
    catalog = deniki.current_catalog(db)
    day = date.fromisoformat(action.get('day') or now.date().isoformat())
    first = date.fromisoformat(deniki.connection(db)['first_day'])
    if not first <= day <= now.date():
        raise ValueError(f'Choose an expense date from {first} through today.')
    payee = deniki.field(action['payee'], 240).strip()
    payee, choices = payee_choices(db, catalog, payee)
    source = (action.get('source') or '').strip()
    category = (action.get('category') or '').strip()
    category_id = matching_id(catalog['categories'], category)
    tags = action.get('tags') or []
    if not isinstance(tags, list) or len(tags) > 20:
        raise ValueError('Choose up to 20 tags.')
    if tags and not catalog.get('tag_writes'):
        raise ValueError('Update Deniki and sync to add tags from Telegram.')
    requested_tags = {}
    for value in tags:
        name = ' '.join(deniki.field(value, 160).split())
        deniki.field(name, 40)
        requested_tags.setdefault(normalized(name), name)
    selected, unconfirmed = [], []
    for name in requested_tags.values():
        identity = matching_id(catalog.get('tags', {}), name)
        (selected if identity else unconfirmed).append(identity or name)
    draft = {
        'amount_paise': deniki.paise(action['amount_paise']), 'payee': payee, 'payee_choices': choices,
        'day': day.isoformat(), 'note': deniki.field(action.get('note') or '', 1000, optional=True).strip(),
        'source': matching_id(catalog['sources'], source), 'category': category_id,
        'suggested_category': category if category and not category_id else '', 'new_category': '',
        'tags': selected, 'unconfirmed_tags': unconfirmed, 'new_tags': [], 'version': 0,
        'panel': '', 'page': 0, 'choices': [], 'explicit_choices': True,
    }
    if not action.get('review') and ready(draft, catalog) and not duplicate(db, draft, now):
        return queue(db, draft, catalog, now)
    next_panel(draft, catalog)
    key = str(uuid4())
    db.execute('DELETE FROM deniki_drafts WHERE created<?', (int((now - timedelta(days=7)).timestamp()),))
    db.execute('INSERT INTO deniki_drafts(id,created,content) VALUES (?,?,?)',
               (key, int(now.timestamp()), json.dumps(draft, ensure_ascii=False)))
    text, buttons = card(db, key, draft, catalog, now)
    store.say(text, buttons)
    return {'status': 'review', 'id': key, 'message': 'I sent an expense draft with buttons to review it.'}


def card(db, key, draft, catalog, now):
    rows = []
    short_id = key.replace('-', '')

    def button(label, action, index=None):
        data = f'dn:{short_id}:{draft["version"]}:{action}'
        return {'text': label[:48], 'callback_data': data if index is None else f'{data}:{index}'}

    def line(label, value):
        return f'{label} · {value}'

    active_tags = catalog.get('tags', {})
    tags = [active_tags[identity] for identity in draft['tags'] if identity in active_tags] + draft['new_tags']
    source = catalog['sources'].get(draft['source'], 'Choose source')
    if draft['source'] and draft['source'] == catalog['default_source']:
        source += ' (Deniki default)'
    category = catalog['categories'].get(draft['category'])
    if draft.get('new_category'):
        category = f'{draft["new_category"]} (new)'
    lines = [f'{deniki.money(draft["amount_paise"])} at {draft["payee"]}', line('Date', draft['day']),
             line('Source', source), line('Category', category or 'Choose category')]
    if draft['note']:
        lines.append(line('Note', draft['note']))
    if tags:
        lines.append(line('Tags', ', '.join(tags)))
    if any(identity not in active_tags for identity in draft['tags']):
        lines.append('A tag was retired in Deniki. Review Tags to refresh the selection.')
    panel = draft['panel']
    if panel == 'category_name':
        lines.append(CATEGORY_PROMPT)
        rows.append([button('Back to categories', 'categories')])
    elif panel:
        items = catalog.get(panel, {})
        if panel == 'categories':
            lines.append('Pick a category to continue.')
        elif panel == 'sources':
            lines.append('Pick the payment source.')
        first = draft['page'] * PAGE_SIZE
        for index, identity in enumerate(draft['choices'][first:first + PAGE_SIZE], first):
            if identity in items:
                mark = '✓ ' if identity in draft['tags'] else ''
                label = items[identity]
                if panel == 'sources' and identity == catalog.get('default_source'):
                    label += ' (default)'
                rows.append([button(mark + label, 'pick', index)])
        if panel == 'categories' and catalog.get('category_writes'):
            if draft.get('suggested_category'):
                rows.append([button(f'Create “{draft["suggested_category"]}”', 'suggested')])
            rows.append([button('New category…', 'newname')])
        elif not items:
            lines.append(f'Add {panel} in Deniki, then sync.')
        navigation = []
        if first > 0:
            navigation.append(button('‹ Previous', 'prev'))
        if first + PAGE_SIZE < len(draft['choices']):
            navigation.append(button('Next ›', 'next'))
        if navigation:
            rows.append(navigation)
        rows.append([button('Back to expense', 'back')])
    elif draft['payee_choices']:
        lines.append('Did you mean an existing payee?')
        rows.extend([button(name, 'payee', index)] for index, name in enumerate(draft['payee_choices']))
        rows.append([button('Keep typed name', 'keep')])
    elif draft['unconfirmed_tags']:
        tag = draft['unconfirmed_tags'][0]
        lines.append(f'Create the Deniki tag “{tag}”?')
        rows.append([button('Create tag', 'create'), button('Skip tag', 'skip')])
    else:
        selectors = [button('Source', 'sources'), button('Category', 'categories')]
        if catalog.get('tag_writes'):
            selectors.append(button('Tags', 'tags'))
        rows.append(selectors)
        if ready(draft, catalog):
            repeated = duplicate(db, draft, now)
            if repeated:
                lines.append('A payment with this payee, date and amount is already logged or queued.')
            rows.append([button('Save another' if repeated else 'Save to Deniki', 'again' if repeated else 'save')])
    rows.append([button('Cancel', 'cancel')])
    return '\n'.join(lines), rows


def callback(store, data, now, message_id=None):
    match = re.fullmatch(r'dn:([0-9a-f]{32}):([0-9]{1,8}):([a-z]+)(?::([0-9]{1,5}))?', data)
    if not match:
        return {'text': 'That expense button is unavailable.', 'buttons': []}
    identity, version, action, index = match.groups()
    key = str(UUID(hex=identity))
    db = store.db
    row = db.execute('SELECT * FROM deniki_drafts WHERE id=? AND created>=?',
                     (key, int((now - timedelta(days=7)).timestamp()))).fetchone()
    if not row:
        return {'text': 'This Deniki draft expired. Send the expense again to start a new draft.', 'buttons': []}
    draft = json.loads(row['content'])
    if row['status'] != 'open':
        return {'text': draft['message'], 'buttons': []}
    if action == 'cancel' and int(version) == draft['version']:
        return finish(db, key, 'cancelled', 'Deniki draft cancelled.')
    catalog = deniki.current_catalog(db)
    if not draft.get('explicit_choices'):
        draft.update(explicit_choices=True, category=None, source=None)
        next_panel(draft, catalog)
        update_draft(db, key, draft)
        text, buttons = card(db, key, draft, catalog, now)
        return {'text': text, 'buttons': buttons}
    if int(version) == draft['version']:
        message = change(db, key, draft, catalog, action, int(index) if index else None, now, message_id)
        if message:
            return message
        update_draft(db, key, draft)
    text, buttons = card(db, key, draft, catalog, now)
    return {'text': text, 'buttons': buttons}


def update_draft(db, key, draft):
    draft['version'] += 1
    db.execute('UPDATE deniki_drafts SET content=? WHERE id=?', (json.dumps(draft, ensure_ascii=False), key))


def set_category_name(draft, catalog, name):
    deniki.field(name, 80)
    identity = matching_id(catalog['categories'], name)
    draft.update(category=identity, suggested_category='', new_category='' if identity else name)
    next_panel(draft, catalog)


def category_reply(store, message_id, text, now):
    row = store.db.execute('''SELECT id, content FROM deniki_drafts WHERE status='open' AND created>=?
                             AND json_extract(content,'$.category_message_id')=?''',
                           (int((now - timedelta(days=7)).timestamp()), message_id)).fetchone()
    if not row:
        return {'error': 'That category prompt is no longer active. Reopen the category picker.'}
    draft = json.loads(row['content'])
    catalog = deniki.current_catalog(store.db)
    if not catalog.get('category_writes'):
        return {'error': 'Update Deniki and sync to create categories from Telegram.'}
    name = ' '.join(text.split())
    if not 0 < len(name.encode('utf-16-le')) // 2 <= 80:
        return {'error': 'Reply with a category name of 1–80 characters.'}
    set_category_name(draft, catalog, name)
    update_draft(store.db, row['id'], draft)
    body, buttons = card(store.db, row['id'], draft, catalog, now)
    return {'text': body, 'buttons': buttons}


def finish(db, key, status, message):
    db.execute('UPDATE deniki_drafts SET status=?,content=? WHERE id=?',
               (status, json.dumps({'message': message}, ensure_ascii=False), key))
    return {'text': message, 'buttons': []}


def change(db, key, draft, catalog, action, index, now, message_id):
    panel = draft['panel']
    if action in ('sources', 'categories', 'tags'):
        if action == 'tags':
            draft['tags'] = [identity for identity in draft['tags'] if identity in catalog.get('tags', {})]
        open_panel(draft, catalog, action)
    elif action == 'back':
        open_panel(draft, catalog, '')
    elif action == 'newname' and panel == 'categories' and catalog.get('category_writes') and message_id:
        draft.update(panel='category_name', category_message_id=message_id)
    elif action == 'suggested' and panel == 'categories' and catalog.get('category_writes') and draft.get('suggested_category'):
        set_category_name(draft, catalog, draft['suggested_category'])
    elif panel and action in ('prev', 'next'):
        pages = max(0, (len(draft['choices']) - 1) // PAGE_SIZE)
        draft['page'] = max(0, min(pages, draft['page'] + (1 if action == 'next' else -1)))
    elif panel and action == 'pick' and index is not None and index < len(draft['choices']):
        choice = draft['choices'][index]
        if choice in catalog.get(panel, {}):
            if panel == 'tags':
                if choice in draft['tags']:
                    draft['tags'].remove(choice)
                elif len(draft['tags']) + len(draft['new_tags']) < 20:
                    draft['tags'].append(choice)
            else:
                draft['source' if panel == 'sources' else 'category'] = choice
                if panel == 'categories':
                    draft.update(new_category='', suggested_category='')
                next_panel(draft, catalog)
    elif action == 'payee' and index is not None and index < len(draft['payee_choices']):
        draft['payee'] = draft['payee_choices'][index]
        draft['payee_choices'] = []
    elif action == 'keep':
        draft['payee_choices'] = []
    elif action in ('create', 'skip') and draft['unconfirmed_tags']:
        tag = draft['unconfirmed_tags'].pop(0)
        if action == 'create':
            draft['new_tags'].append(tag)
    elif action in ('save', 'again') and not panel and ready(draft, catalog):
        if action == 'again' or not duplicate(db, draft, now):
            queued = queue(db, draft, catalog, now, request_id=key)
            return finish(db, key, 'queued', queued['message'])
    return None
