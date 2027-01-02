import calendar
import json
import sqlite3
from datetime import date, datetime, timedelta

from .history import install as install_history
from .personal import install as install_personal
from .projection import install as install_projection
from .health import install as install_health
from .recovery import install as install_recovery
from .learning import install as install_learning
from .notes import format_note
from .study import install as install_study
from .deniki import install as install_deniki


def week_end_for_day(day):
    """The Saturday ending the Sunday-through-Saturday week."""
    return day+timedelta(days=(5-day.weekday())%7)


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS memory (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS preference_history (
                id INTEGER PRIMARY KEY, key TEXT NOT NULL, previous TEXT, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS observations (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, hits INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trackers (
                id INTEGER PRIMARY KEY, label TEXT NOT NULL COLLATE NOCASE UNIQUE,
                kind TEXT NOT NULL, position INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1
            );
            INSERT OR IGNORE INTO trackers (id,label,kind,position) VALUES (1,'Workout','yes/no',1);
            CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL,
                tracker_id INTEGER, body TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ledger_trash (
                entry_id INTEGER PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL,
                tracker_id INTEGER, body TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS entry_day ON entries(day);
            CREATE UNIQUE INDEX IF NOT EXISTS unique_tracker_day ON entries(day,tracker_id)
              WHERE tracker_id IS NOT NULL;
            CREATE TABLE IF NOT EXISTS pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, body TEXT NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY, title TEXT NOT NULL, due INTEGER NOT NULL, repeat TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS checkins (
                day TEXT PRIMARY KEY, random_at TEXT NOT NULL, random_sent INTEGER NOT NULL DEFAULT 0,
                evening_sent INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS dirty_months (month TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS recent (id INTEGER PRIMARY KEY, role TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY, body TEXT NOT NULL, markup TEXT
            );
        ''')
        install_personal(self.db)
        install_history(self.db)
        install_projection(self.db)
        install_health(self.db)
        install_recovery(self.db)
        install_learning(self.db)
        install_study(self.db)
        install_deniki(self.db)
        self.db.commit()

    def get(self, key, default=None):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return json.loads(row['value']) if row else default

    def set(self, key, value):
        self.db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, json.dumps(value)))

    def say(self, body, buttons=None):
        self.db.execute('INSERT INTO outbox (body,markup) VALUES (?,?)',
                        (body[:4000], json.dumps({'inline_keyboard': buttons}) if buttons else None))

    def remember_turn(self, role, body):
        self.db.execute('INSERT INTO recent (role,body) VALUES (?,?)', (role, body[:1600]))
        self.db.execute('DELETE FROM recent WHERE id NOT IN (SELECT id FROM recent ORDER BY id DESC LIMIT 12)')

    def touch(self, day):
        self.db.execute('INSERT OR IGNORE INTO dirty_months VALUES (?)', (day[:7],))
        if len(day)==10:
            self.touch_week(day)
            if self.get('notion_tracker',{}).get('layout')=='page':
                pending = self.get('page_dirty_days',[])
                if day not in pending:
                    self.set('page_dirty_days',sorted([*pending,day]))
            elif self.get('garmin_first_day'):
                pending = self.get('garmin_page_days',[])
                if day not in pending:
                    self.set('garmin_page_days',sorted([*pending,day]))

    def touch_week(self,day):
        week = week_end_for_day(date.fromisoformat(day)).isoformat()
        pending = self.get('weekly_pending_weeks',[])
        if week not in pending:
            self.set('weekly_pending_weeks',sorted([*pending,week]))

    def trackers(self):
        return list(self.db.execute('SELECT * FROM trackers WHERE active=1 ORDER BY position,id'))

    def entries(self, day):
        return list(self.db.execute('SELECT * FROM entries WHERE day=? ORDER BY id', (day,)))

    def add(self, day, kind, body):
        if kind == 'note':
            body = format_note(body)
        entry = self.db.execute('''INSERT INTO entries (id,day,kind,body)
            VALUES ((SELECT MAX(id)+1 FROM (SELECT COALESCE(MAX(id),0) AS id FROM entries
                    UNION ALL SELECT COALESCE(MAX(entry_id),0) FROM ledger_trash)),?,?,?)''',
            (day,kind,json.dumps(body)))
        self.touch(day)
        return entry.lastrowid

    def set_tracker(self, day, tracker, value):
        self.db.execute('''INSERT INTO entries (id,day,kind,tracker_id,body) VALUES
            ((SELECT MAX(id)+1 FROM (SELECT COALESCE(MAX(id),0) AS id FROM entries
              UNION ALL SELECT COALESCE(MAX(entry_id),0) FROM ledger_trash)),?,'track',?,?)
            ON CONFLICT(day,tracker_id) WHERE tracker_id IS NOT NULL DO UPDATE SET body=excluded.body''',
            (day,tracker,json.dumps(value)))
        self.touch(day)

    def pending(self, kind, data):
        return self.db.execute('INSERT INTO pending (kind,body) VALUES (?,?)',
                               (kind, json.dumps(data))).lastrowid

    def totals(self, day):
        meals = [json.loads(row['body']) for row in self.entries(day) if row['kind']=='meal']
        totals = {key: round(sum(meal[key] for meal in meals), 1) for key in ('kcal','protein','carbs','fat')}
        if meals and all(meal.get('fiber') is not None for meal in meals):
            totals['fiber'] = round(sum(meal['fiber'] for meal in meals),1)
        return totals

    def fill_missing(self, day, missing):
        observed = {row['tracker_id'] for row in self.entries(day) if row['kind']=='track'}
        return [row for row in self.trackers() if row['id'] not in observed and row['kind']==missing]


def next_due(current, repeat, zone):
    if repeat == 'once':
        return None
    if repeat.startswith('monthly:'):
        year, month = current.year, current.month
        month += 1
        if month > 12:
            year, month = year+1, 1
        day = min(int(repeat.split(':')[1]), calendar.monthrange(year,month)[1])
        return datetime.combine(date(year,month,day),current.time(),tzinfo=zone)
    if repeat == 'daily':
        return current + timedelta(days=1)
    if repeat == 'weekdays':
        current += timedelta(days=1)
        while current.weekday() >= 5:
            current += timedelta(days=1)
        return current
    return current + timedelta(days=7)
