"""Start the dashboard against an in-memory sample ledger on localhost."""
import argparse
import hmac
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from threading import Thread
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from budugu.app import Assistant, ZONE
from budugu.bridge import Bridge
from budugu.miniapp import MiniAppServer
from budugu.personal import save
from budugu.recovery import save as save_reading
from budugu.store import Store

OWNER = 42
TOKEN = 'sample-dashboard-token'


def seed(store, now):
    with store.db:
        store.set('owner', OWNER)
        store.set('meal_checkin_schedule', {'breakfast': '10:30', 'lunch': '15:00', 'dinner': '21:30'})
        labels = ('Garmin Steps', 'Garmin Total Burn (kcal)', 'Garmin Active Burn (kcal)',
                  'Garmin Resting HR (bpm)', 'Garmin Avg Stress')
        store.db.executemany("INSERT INTO trackers(id,label,kind,position) VALUES (?,?,'number',?)",
                             [(i,label,i) for i,label in enumerate(labels,2)])
        for offset in range(22):
            day = (now.date() - timedelta(days=offset)).isoformat()
            if offset not in (0, 4, 13):
                for index, (slot, name) in enumerate(zip(('breakfast', 'lunch', 'dinner'),
                          ('Oats with yogurt', 'Chicken rice bowl', 'Chana and roti'))):
                    store.add(day, 'meal', {'slot': slot, 'name': name, 'kcal': 425 + index * 100 + 48 * (offset % 6),
                                            'protein': 25 + index * 5, 'carbs': 55, 'fat': 10, 'fiber': 8})
            if offset not in (3, 12):
                values = (6200 + (offset * 1247) % 5200, 1748 + (offset * 281) % 680,
                          412 + (offset * 78) % 320, 51 + offset % 6, 27 + offset % 9)
                for tracker, value in enumerate(values,2):
                    store.set_tracker(day, tracker, value)
                store.set('garmin_step_goal:' + day, 8000)
            if offset not in (2, 11):
                save_reading(store, day, 'sleep_minutes', 380 + (offset * 23) % 94, 'min', 'Garmin sample')
                save_reading(store, day, 'deep_sleep_minutes', 75 + offset % 28, 'min', 'Garmin sample')
                save_reading(store, day, 'rem_sleep_minutes', 95 + offset % 23, 'min', 'Garmin sample')
                save_reading(store, day, 'sleep_score', 78 + offset * 7 % 20, 'points', 'Garmin sample')
                save_reading(store, day, 'hrv', 48 + (offset * 7) % 21, 'ms', 'Garmin sample')
                save_reading(store, day, 'body_battery_max', 86 + offset % 10, 'points', 'Garmin sample')
                save_reading(store, day, 'body_battery_min', 13 + offset % 19, 'points', 'Garmin sample')
                if offset != 5:
                    store.set('garmin_wake_offset:' + day, 18 if offset == 0 else -4)
                    save_reading(store, day, 'body_battery_wake', 72 + offset * 5 % 23, 'points', 'Garmin sample')
        today = now.date().isoformat()
        yogurt_source = {'name': 'Yogurt nutrition label', 'url': 'https://example.org/yogurt-label'}
        save(store, 'food', 'Plain Greek yogurt', {'amount': 150, 'unit': 'g', 'kcal': 100,
                    'protein': 15, 'carbs': 7, 'fat': 1, 'sources': [yogurt_source]}, now)
        store.add(today, 'meal', {'name': 'Oats with banana and whey', 'slot': 'breakfast', 'kcal': 482,
                                  'protein': 32, 'carbs': 64, 'fat': 12, 'fiber': 8,
                                  'sources': [{'name': 'Whey package label', 'url': 'https://example.org/whey-label'}]})
        store.add(today, 'meal', {'name': 'Chicken rice bowl', 'slot': 'lunch', 'kcal': 680, 'protein': 46,
                                  'carbs': 71, 'fat': 24, 'fiber': 6})
        store.pending('meal', {'name': 'Paneer and roasted vegetables', 'day': today, 'slot': 'dinner',
                               'kcal': 512, 'protein': 32, 'carbs': 31, 'fat': 28, 'fiber': 9})
        store.add(today, 'note', '620am: Morning stretch. 7:50am–8:59am: Gym session. 10:30am: Walk home.')
        save(store, 'commitment', 'Book a haircut', {'deadline': today}, now)
        save(store, 'commitment', 'Review the weekend plan', {}, now)
        save(store, 'goal', 'Daily step goal', {'metric': 'steps', 'target': 8000, 'unit': 'steps', 'period': 'day'}, now)
        store.db.execute("INSERT INTO reminders(title,due,repeat) VALUES (?,?,?)",
                         ('Water the plants', int((now + timedelta(days=1)).timestamp()), 'weekly'))


def launch_data(now):
    fields = {'auth_date': str(int(now.timestamp())), 'user': json.dumps({'id': OWNER})}
    check = '\n'.join(f'{key}={value}' for key, value in sorted(fields.items()))
    secret = hmac.digest(b'WebAppData', TOKEN.encode(), 'sha256')
    return urlencode({**fields, 'hash': hmac.digest(secret, check.encode(), 'sha256').hex()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18772)
    port = parser.parse_args().port
    now = datetime.now(ZONE)
    store = Store(':memory:')
    seed(store, now)
    assistant = Assistant(store, None, None, '', '')

    def sample_refresh(at):
        day = at.date().isoformat()
        reading = store.get('preview_steps', 6200) + 120
        store.set_tracker(day, 2, reading)
        store.set('preview_steps', reading)
        return {'updated': True, 'message': 'Garmin stats updated.'}

    assistant.dashboard_garmin_refresh = sample_refresh
    assistant.dashboard_flashcards = lambda: {
        'status': 'ready', 'due': 5, 'unseen': 2, 'url': 'https://example.org/today',
        'all_url': 'https://example.org/?all=1', 'items': [
            {'title': 'Binary search', 'source': 'Algorithms', 'low': 5, 'high': 8, 'unseen': False},
            {'title': 'Cache eviction', 'source': 'Systems', 'low': 8, 'high': 12, 'unseen': True},
        ],
    }
    bridge = Bridge('sample bridge', '', ':memory:', port=0)
    dashboard = MiniAppServer(port, TOKEN, OWNER, bridge.request_ledger)
    Thread(target=dashboard.serve_forever, daemon=True).start()
    print(f'http://127.0.0.1:{dashboard.server_port}/budugu/#demo={quote(launch_data(now), safe="")}', flush=True)
    try:
        while True:
            bridge.process_one(assistant)
    except KeyboardInterrupt:
        pass
    finally:
        dashboard.shutdown()
        dashboard.server_close()
        bridge.server_close()
        store.db.close()


if __name__ == '__main__':
    main()
