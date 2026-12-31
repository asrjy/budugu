"""Look for repeatable associations in completed dates with paired observations."""
import json
from collections import defaultdict
from datetime import date, timedelta
from statistics import median

from .history import digest
from .meal_days import resolution


WINDOW_DAYS = 90
OUTCOMES = {
    'sleep_minutes': ('sleep duration', 'min', 30),
    'hrv': ('overnight HRV', 'ms', 5),
    'body_battery_wake': ('Body Battery at wake-up', 'points', 8),
}


def compare_groups(title, key, pairs, labels, outcome, split):
    """Require overlap, a meaningful gap and consistent ordering in both halves."""
    name, unit, minimum_gap = OUTCOMES[outcome]
    strengths = []
    direction = 0
    for recent in (False, True):
        high = [value for day, group, value in pairs if (day >= split) == recent and group]
        low = [value for day, group, value in pairs if (day >= split) == recent and not group]
        if min(len(high), len(low)) < 4:
            return None
        gap = median(high) - median(low)
        if abs(gap) < minimum_gap or (direction and direction * gap < 0):
            return None
        direction = 1 if gap > 0 else -1
        # Fraction of cross-group pairs ordered in the observed direction, with half credit for ties.
        ordered = sum((a - b) * direction > 0 for a in high for b in low)
        tied = sum(a == b for a in high for b in low)
        strength = (ordered + tied / 2) / (len(high) * len(low))
        if strength < .70:
            return None
        strengths.append(strength)
    groups = []
    for flag, label in zip((True, False), labels):
        values = [value for _, group, value in pairs if group == flag]
        groups.append({'label': label, 'value': round(median(values), 1), 'days': len(values)})
    if direction * (groups[0]['value'] - groups[1]['value']) < minimum_gap:
        return None
    return {'key': key, 'title': title, 'metric': name, 'unit': unit, 'groups': groups,
            'days': len(pairs), 'direction': direction, 'strength': round(min(strengths), 3)}


def report(store, today):
    start, end = today - timedelta(days=WINDOW_DAYS), today - timedelta(days=1)
    split = today - timedelta(days=WINDOW_DAYS // 2)
    readings = defaultdict(dict)
    for row in store.db.execute("""
        SELECT day, metric, value FROM recovery_readings WHERE day BETWEEN ? AND ?
        AND metric IN ('sleep_minutes', 'hrv', 'body_battery_wake')
    """, (start.isoformat(), end.isoformat())):
        if row['metric'] != 'sleep_minutes' or row['value'] > 0:
            readings[row['metric']][row['day']] = row['value']

    enabled = store.get('insight_alerts', True)
    result = {'start': start.isoformat(), 'end': end.isoformat(), 'findings': [],
              'alerts': enabled, 'revision': digest(enabled)}
    if not any(len(values) >= 24 for values in readings.values()):
        return result

    days = [start + timedelta(days=offset) for offset in range(WINDOW_DAYS)]
    nutrition = {}
    if len(readings['sleep_minutes']) >= 24 or len(readings['hrv']) >= 24:
        for day in days:
            previous = (day - timedelta(days=1)).isoformat()
            if (day.isoformat() in readings['sleep_minutes'] or day.isoformat() in readings['hrv']) and resolution(store, previous)['complete']:
                nutrition[day.isoformat()] = store.totals(previous)

    habits = defaultdict(dict)
    for row in store.db.execute("""
        SELECT day, trackers.id, body FROM entries JOIN trackers ON tracker_id=trackers.id
        WHERE day BETWEEN ? AND ? AND entries.kind='track' AND trackers.kind='yes/no' AND trackers.active=1
    """, ((start - timedelta(days=1)).isoformat(), (end - timedelta(days=1)).isoformat())):
        value = json.loads(row['body'])
        if value in ('Done', 'Skipped'):
            following = (date.fromisoformat(row['day']) + timedelta(days=1)).isoformat()
            habits[row['id']][following] = value == 'Done'

    candidates = []

    def add(key, title, predictor, outcome, *, labels=None, threshold_label=None):
        values = readings[outcome]
        pairs = [(day, predictor[day.isoformat()], values[day.isoformat()])
                 for day in days if day.isoformat() in predictor and day.isoformat() in values]
        if len(pairs) < 24:
            return
        if threshold_label:
            # One fixed threshold across both halves makes the comparison reproducible.
            cut = median([x for _, x, _ in pairs])
            label, unit = threshold_label
            labels = (f'{label} ≥ {cut:g} {unit}', f'{label} < {cut:g} {unit}')
            pairs = [(day, x >= cut, y) for day, x, y in pairs]
        finding = compare_groups(title, key, pairs, labels, outcome, split)
        if finding:
            candidates.append(finding)

    add('sleep_wake', 'Sleep duration and Body Battery at wake-up',
        readings['sleep_minutes'], 'body_battery_wake', threshold_label=('Sleep', 'min'))
    add('intake_sleep', 'Logged intake and next morning’s sleep duration',
        {day: total['kcal'] for day, total in nutrition.items()}, 'sleep_minutes', threshold_label=('Intake', 'kcal'))
    add('protein_hrv', 'Logged protein and next morning’s HRV',
        {day: total['protein'] for day, total in nutrition.items()}, 'hrv', threshold_label=('Protein', 'g'))
    for tracker in store.trackers():
        identity, label = tracker['id'], tracker['label']
        if label.casefold() == 'workout':
            groups = ('Workout logged', 'Workout marked skipped')
            add(f'habit:{identity}:hrv', 'Workout and next morning’s HRV', habits[identity], 'hrv', labels=groups)
        else:
            groups = (f'{label} marked done', f'{label} marked skipped')
        add(f'habit:{identity}:sleep', f'{label} and next morning’s sleep duration',
            habits[identity], 'sleep_minutes', labels=groups)
    result['findings'] = sorted(candidates, key=lambda item: (-item['strength'], -item['days'], item['key']))
    return result


def describe(finding):
    groups = ' · '.join(
        f"{group['label']} — {group['value']:g} {finding['unit']} ({group['days']} days)"
        for group in finding['groups']
    )
    return f"{finding['title']}\n{groups}"


def tick(store, now):
    """Send at most one new finding per week. Keep the full report in Trends."""
    if not store.get('owner') or not store.get('insight_alerts', True) or now.hour < 12:
        return
    today = now.date()
    state = store.get('insight_delivery', {})
    if state.get('checked') == today.isoformat():
        return
    last = state.get('sent')
    if last and (today - date.fromisoformat(last)).days < 7:
        return
    seen = state.get('seen', {})
    findings = report(store, today)['findings']
    new = [item for item in findings if seen.get(item['key']) != item['direction']]
    if new:
        store.say('Budugu insight\n' + describe(new[0]) +
                  '\nThese medians show a pattern that held in both halves of the last 90 days. '
                  'This is an association. See Trends → Insights for the full comparison.')
        state['sent'] = today.isoformat()
        state['seen'] = {**seen, **{item['key']: item['direction'] for item in findings}}
    store.set('insight_delivery', {**state, 'checked': today.isoformat()})
