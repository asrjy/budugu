"""Read Garmin sleep and HRV summaries using the existing personal connection."""
import math
import time
from datetime import timedelta

from .clients import RemoteError
from .integrations import CONNECTIONS


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS recovery_readings (
        day TEXT NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL,
        source TEXT NOT NULL, fetched TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(day,metric)
    )""")


def numeric(value):
    return type(value) in (int,float) and math.isfinite(value) and value>=0


def save(store,day,metric,value,unit,source):
    if not numeric(value):
        return
    store.db.execute("""INSERT INTO recovery_readings(day,metric,value,unit,source) VALUES (?,?,?,?,?)
        ON CONFLICT(day,metric) DO UPDATE SET value=excluded.value,unit=excluded.unit,
        source=excluded.source,fetched=CURRENT_TIMESTAMP""",
        (day,metric,value,unit,source))


def import_sleep(store,rows,allowed_dates):
    if not isinstance(rows,list):
        raise RemoteError('Unexpected Garmin sleep summary response.')
    for row in rows:
        day=row.get('calendarDate')
        if day not in allowed_dates:
            continue
        seconds=row.get('sleepTimeSeconds')
        if numeric(seconds):
            save(store,day,'sleep_minutes',round(seconds/60,1),'min','Garmin sleep summary')
        scores=row.get('sleepScores') or {}
        overall=scores.get('overall') or {}
        save(store,day,'sleep_score',overall.get('value'),'score','Garmin sleep summary')


def import_hrv(store,payload,allowed_dates):
    rows=payload.get('hrvSummaries') if isinstance(payload,dict) else None
    if not isinstance(rows,list):
        raise RemoteError('Unexpected Garmin HRV response.')
    for row in rows:
        day=row.get('calendarDate')
        if day in allowed_dates:
            save(store,day,'hrv',row.get('lastNightAvg'),'ms','Garmin overnight HRV')
            save(store,day,'hrv_weekly',row.get('weeklyAvg'),'ms','Garmin HRV weekly average')


def import_daily(store,payload,allowed_dates):
    rows=payload.get('data') if isinstance(payload,dict) else None
    if not isinstance(rows,list):
        raise RemoteError('Unexpected Garmin daily recovery response.')
    for row in rows:
        day=row.get('calendarDate')
        if day not in allowed_dates:
            continue
        body=row.get('bodyBattery') or {}
        for key,metric in [('minValue','body_battery_min'),('maxValue','body_battery_max'),
                           ('chargedValue','body_battery_charged'),('drainedValue','body_battery_drained')]:
            save(store,day,metric,body.get(key),'points','Garmin daily summary')


def read(store,start,end):
    return [dict(row) for row in store.db.execute('SELECT * FROM recovery_readings WHERE day BETWEEN ? AND ? ORDER BY day DESC,metric',(start,end))]


class RecoverySync:
    def __init__(self,connections):
        self.connections=connections
        self.enabled=connections.credential(CONNECTIONS['garmin']) is not None
        self.retry_after=0

    def tick(self,store,now,force=False):
        if not self.enabled or (not force and (time.monotonic()<self.retry_after or now.hour<8)):
            return
        slot=now.date().isoformat()
        if not force and store.get('recovery_sync_slot')==slot:
            return
        start=(now.date()-timedelta(days=6)).isoformat()
        dates={(now.date()-timedelta(days=i)).isoformat() for i in range(7)}
        query={'startDate':start,'endDate':slot}
        ok=True
        from .health import record
        for name,path,params,handler in (
            ('Garmin sleep','/sleep-service/sleep/dailySleepSummariesByDate',query,import_sleep),
            ('Garmin HRV',f'/hrv-service/hrv/daily/{start}/{slot}',{},import_hrv),
            ('Garmin Body Battery','/usersummary-service/v2/dailysummaries',query,import_daily),
        ):
            try:
                result=self.connections.get('garmin',path,params)
                with store.db:
                    handler(store,result,dates)
                    record(store,name,True,'')
            except (RemoteError,ValueError,TypeError,KeyError):
                ok=False
                with store.db:
                    record(store,name,False,'Recovery data is temporarily unavailable.')
        if ok and now.hour>=8:
            with store.db:
                store.set('recovery_sync_slot',slot)
        elif not ok:
            self.retry_after=time.monotonic()+1800
