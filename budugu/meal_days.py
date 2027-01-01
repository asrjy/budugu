"""Meal-slot resolution and completeness, derived from durable records."""
import json
import re


SLOTS = ('breakfast', 'lunch', 'dinner')
MEAL_SLOTS = (*SLOTS, 'snack')
MEAL_DESCRIPTION_LIMITS = {'summary': 120, 'note': 1000}


def meal_descriptions(fields):
    descriptions = {}
    for key, limit in MEAL_DESCRIPTION_LIMITS.items():
        if key not in fields:
            continue
        value = fields[key]
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise ValueError(f'Enter a meal {key} of at most {limit} characters.')
        descriptions[key] = ' '.join(value.split()) if key == 'summary' else value.strip()
    return descriptions


def meal_slot(meal):
    if meal.get('slot') in MEAL_SLOTS:
        return meal['slot']
    # Historical entries only count when their name actually identifies the slot.
    match = re.match(r'^(breakfast|lunch|dinner|snack)(?:\b|:)', meal.get('name', '').strip(), re.I)
    return match[1].lower() if match else None


def resolution(store, day, today=None):
    resolved = {slot: 'missing' for slot in SLOTS}
    for row in store.db.execute('SELECT slot FROM meal_skips WHERE day=?', (day,)):
        if row['slot'] in resolved:
            resolved[row['slot']] = 'skipped'
    for row in store.entries(day):
        if row['kind'] == 'meal':
            slot = meal_slot(json.loads(row['body']))
            if slot in resolved:
                resolved[slot] = 'logged'
    complete = all(value != 'missing' for value in resolved.values())
    return {'slots': resolved, 'complete': complete,
            'status': 'complete' if complete else 'open' if today and day >= today else 'incomplete'}


def set_skipped(store, day, slot, skipped=True):
    if slot not in SLOTS:
        raise ValueError('Choose breakfast, lunch or dinner.')
    key = f'{day}:{slot}'
    if skipped:
        if resolution(store, day)['slots'][slot] == 'logged':
            raise ValueError('A meal is already logged in this slot. Correct or remove it first.')
        store.db.execute('INSERT OR IGNORE INTO meal_skips(key,day,slot) VALUES (?,?,?)', (key, day, slot))
    else:
        store.db.execute('DELETE FROM meal_skips WHERE key=?', (key,))
    store.touch(day)
    return resolution(store, day)


def checkins(store,now):
    """Send only the configured, still-unresolved meal prompts."""
    from datetime import datetime,time
    schedule=store.get('meal_checkin_schedule',{})
    if not isinstance(schedule,dict):
        return
    key=now.date().isoformat()
    state=resolution(store,key,key)
    for slot,at in schedule.items():
        if slot not in SLOTS or state['slots'][slot]!='missing':
            continue
        due=datetime.combine(now.date(),time.fromisoformat(at),tzinfo=now.tzinfo)
        if not 0<=(now-due).total_seconds()<=2*3600:
            continue
        occurrence=f'{key}:{slot}'
        if store.db.execute('INSERT OR IGNORE INTO personal_runs VALUES (?,?,?)',
            ('meal-checkin',occurrence,'{"sent":true}')).rowcount:
            store.say(f"Have you had {slot}? Tell me what you ate, or say you skipped {slot}.")
