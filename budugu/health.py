"""Persistent, deduplicated integration incident tracking."""
import json
import time
from pathlib import Path


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS health_incidents (
        name TEXT PRIMARY KEY, detail TEXT NOT NULL, since REAL NOT NULL,
        checked REAL NOT NULL, notified INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL
    )""")


def record(store, name, healthy, detail, *, critical=False, now=None):
    now = time.time() if now is None else now
    row = store.db.execute('SELECT * FROM health_incidents WHERE name=?',(name,)).fetchone()
    if healthy:
        if row and row['active']:
            if row['notified']:
                store.say(f'Budugu recovery: {name} is working again.')
            store.db.execute('UPDATE health_incidents SET active=0,checked=? WHERE name=?',(now,name))
        return
    since = row['since'] if row and row['active'] else now
    notified = row['notified'] if row and row['active'] else 0
    if not notified and (critical or now-since>=1800):
        store.say(f'Budugu needs attention: {name}. {detail}')
        notified = 1
    store.db.execute("""INSERT INTO health_incidents(name,detail,since,checked,notified,active)
        VALUES (?,?,?,?,?,1) ON CONFLICT(name) DO UPDATE SET detail=excluded.detail,
        since=excluded.since,checked=excluded.checked,notified=excluded.notified,active=1""",
        (name,detail,since,now,notified))


def queue_counts(store, now):
    closed = now.date()
    weeks = [day for day in store.get('weekly_pending_weeks',[]) if day<closed.isoformat()]
    return {'daily_page':len(set(store.get('garmin_page_days',[]))|set(store.get('page_dirty_days',[]))),
            'closed_weeks':len(weeks),
            'garmin_refresh':int(bool(store.get('garmin_refresh_pending',False))),
            'notion_conflicts':store.db.execute('SELECT COUNT(*) FROM projection_state WHERE conflict IS NOT NULL').fetchone()[0]}


def status(store, now, backup_file=None):
    queues = queue_counts(store,now)
    incidents = [dict(row) for row in store.db.execute('SELECT * FROM health_incidents WHERE active=1 ORDER BY since')]
    backup = None
    if backup_file:
        try:
            value = json.loads(Path(backup_file).read_text())
            backup = {name:value.get(name) for name in ('checked_utc','local_ok','remote_ok','remote_configured','offsite_verified_utc')}
        except (OSError,ValueError,TypeError):
            backup = {'local_ok':False,'error':'Backup status unavailable'}
    return {'queues':queues,'incidents':incidents,'backup':backup}


def check(store, now, backup_file=None):
    queues = queue_counts(store,now)
    for name in ('daily_page','closed_weeks','garmin_refresh'):
        count = queues[name]
        record(store,name.replace('_',' '),not count,f'{count} pending items')
    if backup_file:
        try:
            from datetime import datetime
            backup = json.loads(Path(backup_file).read_text())
            at = datetime.fromisoformat(backup['checked_utc'])
            healthy = backup.get('local_ok') is True and (now-at).total_seconds()<36*3600
            record(store,'encrypted backup',healthy,'The latest scheduled backup failed or is stale.',critical=True)
            offsite=backup.get('offsite_verified_utc')
            if offsite:
                fresh=(now-datetime.fromisoformat(offsite)).total_seconds()<48*3600
                record(store,'offsite backup transfer',fresh,'The encrypted Drive transfer has not run for 48 hours.')
        except (OSError,ValueError,TypeError,KeyError):
            record(store,'encrypted backup',False,'Backup status is unavailable.')
