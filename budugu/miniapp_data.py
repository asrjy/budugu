"""The dashboard's limited set of operations on the worker's ledger."""
import json
import re
from datetime import date, datetime, timedelta
from fractions import Fraction
from urllib.parse import urlsplit
from uuid import UUID

from . import insights, memory, study
from .clients import RemoteError
from .history import digest, run_once
from .ledger import delete_entry, move_entry, run_action
from .meal_days import MEAL_DESCRIPTION_LIMITS, SLOTS, meal_descriptions, meal_slot, resolution, set_skipped
from .notes import format_note
from .nutrition import reference_totals
from .personal import find, goal_progress, text
from .store import week_end_for_day
from .weekly import latest_closed_week, local_weekly_rows

HEALTH_LABELS = {
    'Garmin Steps': 'steps',
    'Garmin Total Burn (kcal)': 'burn',
    'Garmin Active Burn (kcal)': 'active_burn',
    'Garmin Avg Stress': 'stress',
    'Garmin Resting HR (bpm)': 'resting_hr',
}
NUTRIENTS = ('kcal', 'protein', 'carbs', 'fat', 'fiber')
LABEL_REFERENCE = re.compile(r'\b(?:labels?|nutrition (?:facts|panel)|packag(?:e|ing))\b', re.IGNORECASE)
RECOVERY_METRICS = (
    'sleep_minutes', 'sleep_score', 'deep_sleep_minutes', 'rem_sleep_minutes',
    'hrv', 'body_battery_wake', 'body_battery_max', 'body_battery_min',
)
STIFFNESS_LOCATION = 'morning stiffness location:'


def calorie_balance(totals, metrics):
    burn = metrics.get('burn')
    return round(totals['kcal'] - burn, 1) if burn is not None else None


def meal_view(row):
    meal = json.loads(row['body'])
    return {
        'id': row['id'],
        'revision': digest(dict(row)),
        'name': meal['name'],
        'slot': meal_slot(meal),
        'assumption': meal.get('assumption'),
        **{key: meal.get(key) for key in MEAL_DESCRIPTION_LIMITS},
        **{key: meal.get(key) for key in NUTRIENTS},
    }


def day_view(store, day, today):
    meals, activities = [], []
    metrics = {}
    stiffness_location = None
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
            label, value = row['tracker_label'], json.loads(row['body'])
            if row['kind']=='note' and '\n' not in value and value.casefold().startswith(STIFFNESS_LOCATION):
                stiffness_location = value[len(STIFFNESS_LOCATION):].strip()
                continue
            if label in HEALTH_LABELS and type(value) in (int, float):
                metrics[HEALTH_LABELS[label]] = value
            else:
                activities.append({'label': label or 'Note',
                                   'value': format_note(value) if row['kind']=='note' else value})
    for activity in activities:
        if activity['label'].casefold()=='morning stiffness':
            if activity['value']=='Done':
                activity['value'] = f'Yes · {stiffness_location}' if stiffness_location else 'Yes'
            elif activity['value']=='Skipped':
                activity['value'] = 'No'
    drafts = store.db.execute("""
        SELECT id, body FROM pending WHERE kind='meal'
        AND created >= datetime('now','-7 days') AND json_extract(body,'$.day')=?
        ORDER BY id
    """, (day,))
    nutrition = resolution(store, day, today)
    totals = store.totals(day)
    if meals or nutrition['complete']:
        metrics['balance'] = calorie_balance(totals, metrics)
    metrics['step_goal'] = store.get('garmin_step_goal:' + day)
    return {
        'day': day, 'nutrition': nutrition, 'totals': totals, 'metrics': metrics,
        'meals': meals, 'drafts': [meal_view(row) for row in drafts], 'activities': activities,
        'wake_offset_minutes': store.get('garmin_wake_offset:' + day),
        'recovery': [dict(row) for row in store.db.execute(
            "SELECT metric,value,unit FROM recovery_readings WHERE day=? ORDER BY metric", (day,)
        )],
    }


def trend_days(store, today, length):
    start = today - timedelta(days=length - 1)
    days = {
        (start + timedelta(days=i)).isoformat(): {} for i in range(length)
    }
    tracker_params = ','.join('?' for _ in HEALTH_LABELS)
    for row in store.db.execute(f"""
        SELECT day, label, body FROM entries JOIN trackers ON tracker_id=trackers.id
        WHERE day BETWEEN ? AND ? AND label IN ({tracker_params})
    """, (start.isoformat(), today.isoformat(), *HEALTH_LABELS)):
        value = json.loads(row['body'])
        if type(value) in (float, int):
            days[row['day']][HEALTH_LABELS[row['label']]] = value
    recovery_params = ','.join('?' for _ in RECOVERY_METRICS)
    for row in store.db.execute(f"""
        SELECT day, metric, value FROM recovery_readings WHERE day BETWEEN ? AND ?
        AND metric IN ({recovery_params})
    """, (start.isoformat(), today.isoformat(), *RECOVERY_METRICS)):
        days[row['day']][row['metric']] = row['value']
    for day, values in days.items():
        complete = resolution(store, day)['complete']
        if not complete and not any(r['kind']=='meal' for r in store.entries(day)):
            continue  # An empty log does not imply zero intake.
        totals = store.totals(day)
        if complete:
            values.update(totals)
        if (balance := calorie_balance(totals, values)) is not None:
            values['balance'] = balance
            values['balance_status'] = 'today' if day==today.isoformat() else 'final' if complete else 'partial'
    return [{'day': day, **values} for day, values in days.items()]


def weekly_view(assistant, day, now):
    latest = latest_closed_week(now)
    end = week_end_for_day(min(day, latest))
    published = getattr(assistant, 'dashboard_weekly', None)
    summary = {}
    if published:
        try:
            summary = published(assistant.store, end)
        except RemoteError:
            pass  # History can still show the local ledger offline.
    rows = summary.get('rows')
    return {
        'start': (end - timedelta(days=6)).isoformat(), 'end': end.isoformat(),
        'latest': latest.isoformat(), 'published': bool(rows),
        'rows': rows or local_weekly_rows(assistant.store, end),
        'coach_notes': summary.get('coach_notes', []),
    }


def local_deadline(value, now):
    if not value or len(value) == 10:
        return value
    deadline = datetime.fromisoformat(value)
    if deadline.tzinfo is not None:
        deadline = deadline.astimezone(now.tzinfo)
    return deadline.isoformat()


def agenda(assistant, now):
    store = assistant.store
    flashcards = getattr(assistant, 'dashboard_flashcards', study.pending_cards)()
    reminders = store.db.execute('SELECT * FROM reminders ORDER BY due, id')
    commitments = store.db.execute("""
        SELECT id, title, body, updated FROM personal_records WHERE kind='commitment' AND status='open'
        ORDER BY updated DESC, id DESC
    """)
    schedule = store.get('meal_checkin_schedule', {})
    return {
        'flashcards': flashcards,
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


def food_sources(values):
    if not isinstance(values, list):
        values = [values]
    for source in values:
        if isinstance(source, str):
            source = {'name': source, 'url': source}
        if not isinstance(source, dict):
            continue
        name = next((source[key].strip() for key in ('name', 'title', 'label', 'type')
                     if isinstance(source.get(key), str) and source[key].strip()), '')
        url = source.get('url')
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            if not parsed or parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None:
                url = None
        except ValueError:
            url = None
        if name or url:
            yield {'name': name or parsed.hostname, 'url': url}


def foods_view(store):
    foods = []
    for record in find(store, 'food', 'active', limit=None):
        body = record['body']
        foods.append({'name': record['title'], **{key: body.get(key) for key in ('amount', 'unit', *NUTRIENTS)},
                      'sources': list(food_sources(body.get('sources') or body.get('source')))})

    labels = {}
    for row in store.db.execute("""
        SELECT day, body FROM entries WHERE kind='meal' AND json_type(body, '$.sources')='array'
        ORDER BY day DESC, id DESC
    """):
        meal = json.loads(row['body'])
        for source in food_sources(meal['sources']):
            if LABEL_REFERENCE.search(source['name']) or LABEL_REFERENCE.search(source['url'] or ''):
                identity = (source['name'].casefold(), source['url'] or meal['name'].casefold())
                labels.setdefault(identity, {**source, 'meal': meal['name'], 'day': row['day']})
    return {'foods': foods, 'labels': list(labels.values())}


def scale_meal(meal, factor):
    ingredients = meal.get('ingredients', [])
    if meal.get('nutrition_from_sources'):
        multiplier = Fraction(str(factor))
        for ingredient in ingredients:
            ingredient['amount'] = float(Fraction(str(ingredient['amount'])) * multiplier)
        totals = reference_totals(ingredients)
    else:
        totals = {key: round(meal[key] * factor, 1) for key in NUTRIENTS if meal.get(key) is not None}
        for ingredient in ingredients:
            if type(ingredient.get('amount')) in (int, float):
                ingredient['amount'] = round(ingredient['amount'] * factor, 3)
    if any(value > 20_000 for value in totals.values()):
        raise ValueError('The adjusted nutrition exceeds the supported range.')
    meal.update(totals)
    original = meal.get('assumption') or ''
    meal['assumption'] = (f'Portion adjusted to {factor:.0%} of the previous entry. ' + original).strip()[:1000]
    return meal


def write(assistant, body, now):
    store = assistant.store
    action = body.get('action')
    if action in ('correct_memory', 'forget_memory'):
        return memory.change(assistant, body, now)
    if action == 'insight_alerts':
        enabled = body.get('enabled')
        if type(enabled) is not bool:
            raise ValueError('Choose an insight alert setting.')
        if body.get('revision') != digest(store.get('insight_alerts', True)):
            raise ValueError('Insight alerts changed. Refresh and try again.')
        store.set('insight_alerts', enabled)
        return {'message': 'Insight alerts enabled.' if enabled else 'Insight alerts paused.'}
    if action in ('edit_meal', 'delete_meal'):
        row = store.db.execute("SELECT * FROM entries WHERE id=? AND kind='meal'", (body['id'],)).fetchone()
        require_row(row, body.get('revision'))
        if action == 'delete_meal':
            delete_entry(store, row['id'])
            return {'message': 'Meal deleted.'}
        factor = body['factor']
        target = iso_day(body['day'])
        if type(factor) not in (int, float) or not .01 <= factor <= 10:
            raise ValueError('Enter a portion between 1% and 1,000%.')
        meal = json.loads(row['body'])
        changes = meal_descriptions(body)
        if 'name' in body:
            changes['name'] = text(body['name'], 240)
            slot = meal_slot(meal)
            if slot and slot != meal.get('slot') and changes['name'] != meal['name']:
                changes['slot'] = slot
        if target != row['day']:
            move_entry(store, row['id'], target)
        if factor != 1 or any(value != meal.get(key, '') for key, value in changes.items()):
            if factor != 1:
                scale_meal(meal, factor)
            for key, value in changes.items():
                if value:
                    meal[key] = value
                else:
                    meal.pop(key, None)
            store.db.execute('UPDATE entries SET body=? WHERE id=?', (json.dumps(meal), row['id']))
            store.touch(target)
        return {'message': 'Meal updated.'}
    if action == 'discard_draft':
        row = store.db.execute("""
            SELECT id,body FROM pending WHERE id=? AND kind='meal' AND created >= datetime('now','-7 days')
        """, (body['id'],)).fetchone()
        require_row(row, body.get('revision'))
        run_action(assistant, {'type': 'drop', 'draft_id': row['id']}, now)
        return {'message': 'Draft discarded.'}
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
    if view == 'refresh':
        refresh = getattr(assistant,'dashboard_garmin_refresh',None)
        if refresh is not None:
            return refresh(now)
        return {'updated':False,'message':'Garmin is not connected to this Budugu instance.'}
    if view == 'day':
        day = iso_day(body.get('day') or today)
        return {**day_view(store, day, today), 'today': today}
    if view == 'history':
        latest = (now.date() - timedelta(days=1)).isoformat()
        day = min(iso_day(body.get('day') or latest), latest)
        return {**day_view(store, day, today), 'today': today, 'latest': latest}
    if view == 'weekly':
        return weekly_view(assistant, date.fromisoformat(iso_day(body.get('day') or today)), now)
    if view == 'trends':
        days = body.get('days', 7)
        if type(days) is not int or days not in (7, 30):
            raise ValueError('Choose a 7- or 30-day range.')
        return {'days': trend_days(store, now.date(), days)}
    if view == 'agenda':
        return agenda(assistant, now)
    if view == 'foods':
        return foods_view(store)
    if view == 'memory':
        return memory.view(store)
    if view == 'insights':
        return insights.report(store, now.date())
    if view == 'write':
        identity = body.get('operation_id')
        if not isinstance(identity, str) or str(UUID(identity)) != identity:
            raise ValueError('Invalid dashboard operation ID.')
        return run_once(store.db, f'dashboard:{identity}', body, lambda: write(assistant, body, now))
    raise ValueError('Unknown dashboard view.')
