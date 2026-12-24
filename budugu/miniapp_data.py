"""The dashboard's limited set of operations on the worker's ledger."""
import json
from datetime import date, datetime, timedelta
from uuid import UUID

from .history import digest, run_once
from .ledger import move_entry, run_action
from .meal_days import SLOTS, meal_slot, resolution, set_skipped
from .personal import find, goal_progress

HEALTH_LABELS = {
    'Garmin Steps': 'steps',
    'Garmin Resting HR (bpm)': 'resting_hr',
}
NUTRIENTS = ('kcal', 'protein', 'carbs', 'fat', 'fiber')


def meal_view(row):
    meal = json.loads(row['body'])
    return {
        'id': row['id'],
        'revision': digest(dict(row)),
        'name': meal['name'],
        'slot': meal_slot(meal),
        'assumption': meal.get('assumption'),
        **{key: meal.get(key) for key in NUTRIENTS},
    }


def day_view(store, day, today):
    meals, activities = [], []
    entries = store.db.execute("""
        SELECT entries.*, trackers.label AS tracker_label FROM entries
        LEFT JOIN trackers ON entries.tracker_id = trackers.id
        WHERE day=? ORDER BY entries.id
    """, (day,))
    for row in entries:
        if row['kind'] == 'meal':
            # Use the same row columns as the write-side revision check.
            meals.append(meal_view({k: row[k] for k in row.keys() if k != 'tracker_label'}))
        elif row['kind'] in ('track', 'note'):
            activities.append({'label': row['tracker_label'] or 'Note', 'value': json.loads(row['body'])})
    drafts = store.db.execute("""
        SELECT id, body FROM pending WHERE kind='meal'
        AND created >= datetime('now','-7 days') AND json_extract(body,'$.day')=?
        ORDER BY id
    """, (day,))
    return {
        'day': day, 'nutrition': resolution(store, day, today), 'totals': store.totals(day),
        'meals': meals, 'drafts': [meal_view(row) for row in drafts], 'activities': activities,
        'recovery': [dict(row) for row in store.db.execute(
            "SELECT metric,value,unit FROM recovery_readings WHERE day=? ORDER BY metric", (day,)
        )],
    }


def trend_days(store, today, length):
    start = today - timedelta(days=length - 1)
    days = {
        (start + timedelta(days=i)).isoformat(): {} for i in range(length)
    }
    for day, values in days.items():
        if resolution(store, day)['complete']:
            totals = store.totals(day)
            values.update(kcal=totals['kcal'], protein=totals['protein'])
    for row in store.db.execute("""
        SELECT day, label, body FROM entries JOIN trackers ON tracker_id=trackers.id
        WHERE day BETWEEN ? AND ? AND label IN (?,?)
    """, (start.isoformat(), today.isoformat(), *HEALTH_LABELS)):
        value = json.loads(row['body'])
        if type(value) in (float, int):
            days[row['day']][HEALTH_LABELS[row['label']]] = value
    for row in store.db.execute("""
        SELECT day, metric, value FROM recovery_readings WHERE day BETWEEN ? AND ?
        AND metric IN ('sleep_minutes', 'hrv', 'body_battery_max')
    """, (start.isoformat(), today.isoformat())):
        days[row['day']][row['metric']] = row['value']
    return [{'day': day, **values} for day, values in days.items()]


def local_deadline(value, now):
    if not value or len(value) == 10:
        return value
    deadline = datetime.fromisoformat(value)
    if deadline.tzinfo is not None:
        deadline = deadline.astimezone(now.tzinfo)
    return deadline.isoformat()


def agenda(store, now):
    reminders = store.db.execute('SELECT * FROM reminders ORDER BY due, id')
    commitments = store.db.execute("""
        SELECT id, title, body, updated FROM personal_records WHERE kind='commitment' AND status='open'
        ORDER BY updated DESC, id DESC
    """)
    schedule = store.get('meal_checkin_schedule', {})
    return {
        'reminders': [{**dict(row), 'due': datetime.fromtimestamp(row['due'], now.tzinfo).isoformat()}
                      for row in reminders],
        'commitments': [{'id': row['id'], 'title': row['title'], 'revision': row['updated'],
                         'deadline': local_deadline(json.loads(row['body']).get('deadline'), now)}
                        for row in commitments],
        'goals': [goal_progress(store, record, now) for record in find(store, 'goal', 'active', limit=100)],
        'meal_checkins': schedule,
        'checkins_revision': digest(schedule),
    }


def iso_day(value):
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError('Choose a valid date.')
    return date.fromisoformat(value).isoformat()


def require_row(row, revision):
    if not row or digest(dict(row)) != revision:
        raise ValueError('This entry changed or was removed. Refresh the dashboard and try again.')


def scale_meal(meal, factor):
    for key in NUTRIENTS:
        if meal.get(key) is not None:
            value = round(meal[key] * factor, 1)
            if value > 20_000:
                raise ValueError('The adjusted nutrition exceeds the supported range.')
            meal[key] = value
    for ingredient in meal.get('ingredients', []):
        if type(ingredient.get('amount')) in (int, float):
            ingredient['amount'] = round(ingredient['amount'] * factor, 3)
    original = meal.get('assumption') or ''
    meal['assumption'] = (f'Portion adjusted to {factor:.0%} of the previous entry. ' + original).strip()[:1000]
    return meal


def write(assistant, body, now):
    store = assistant.store
    action = body.get('action')
    if action == 'edit_meal':
        row = store.db.execute("SELECT * FROM entries WHERE id=? AND kind='meal'", (body['id'],)).fetchone()
        require_row(row, body.get('revision'))
        factor = body['factor']
        target = iso_day(body['day'])
        if type(factor) not in (int, float) or not .01 <= factor <= 10:
            raise ValueError('Enter a portion between 1% and 1,000%.')
        if target != row['day']:
            move_entry(store, row['id'], target)
        if factor != 1:
            meal = scale_meal(json.loads(row['body']), factor)
            store.db.execute('UPDATE entries SET body=? WHERE id=?', (json.dumps(meal), row['id']))
            store.touch(target)
        return {'message': 'Meal updated.'}
    if action in ('approve_draft', 'discard_draft'):
        row = store.db.execute("""
            SELECT id,body FROM pending WHERE id=? AND kind='meal' AND created >= datetime('now','-7 days')
        """, (body['id'],)).fetchone()
        require_row(row, body.get('revision'))
        if action == 'approve_draft':
            meal = json.loads(row['body'])
            if meal.get('entry_id') and 'base_revision' not in meal:
                raise ValueError('This older edit draft must be reviewed in chat. You can also discard it here.')
        operation = 'apply' if action == 'approve_draft' else 'drop'
        run_action(assistant, {'type': operation, 'draft_id': row['id']}, now)
        return {'message': 'Meal confirmed.' if operation == 'apply' else 'Draft discarded.'}
    if action == 'meal_skip':
        day = iso_day(body['day'])
        slot = body['slot']
        if slot not in SLOTS or type(body.get('skipped')) is not bool:
            raise ValueError('Choose a meal slot and skip status.')
        set_skipped(store, day, slot, body['skipped'])
        return {'message': 'Meal status updated.'}
    if action == 'complete_commitment':
        row = store.db.execute("""
            SELECT updated FROM personal_records WHERE id=? AND kind='commitment' AND status='open'
        """, (body['id'],)).fetchone()
        if not row or row['updated'] != body.get('revision'):
            raise ValueError('This commitment changed. Refresh the dashboard and try again.')
        run_action(assistant, {'type': 'record_transition', 'id': body['id'], 'status': 'completed'}, now)
        return {'message': 'Commitment completed.'}
    if action == 'meal_checkins':
        if body.get('revision') != digest(store.get('meal_checkin_schedule', {})):
            raise ValueError('Check-in times changed. Refresh the dashboard and try again.')
        run_action(assistant, {'type': 'meal_checkin_schedule', 'schedule': body['schedule']}, now)
        return {'message': 'Check-in times saved.'}
    raise ValueError('Unknown dashboard action.')


def dispatch_dashboard(assistant, request, now):
    store = assistant.store
    if request['owner'] != store.get('owner') or type(request['owner']) is not int:
        raise ValueError('This account is not the paired owner.')
    body = request['dashboard']
    view = body.get('view')
    today = now.date().isoformat()
    if view == 'day':
        day = iso_day(body.get('day') or today)
        return {**day_view(store, day, today), 'today': today}
    if view == 'trends':
        days = body.get('days', 7)
        if type(days) is not int or days not in (7, 30):
            raise ValueError('Choose a 7- or 30-day range.')
        return {'days': trend_days(store, now.date(), days)}
    if view == 'agenda':
        return agenda(store, now)
    if view == 'write':
        identity = body.get('operation_id')
        if not isinstance(identity, str) or str(UUID(identity)) != identity:
            raise ValueError('Invalid dashboard operation ID.')
        return run_once(store.db, f'dashboard:{identity}', body, lambda: write(assistant, body, now))
    raise ValueError('Unknown dashboard view.')
