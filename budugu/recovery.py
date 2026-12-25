"""Read Garmin sleep and HRV summaries using the existing personal connection."""
import math
import time
from datetime import date, timedelta

from .clients import RemoteError
from .integrations import CONNECTIONS

BODY_BATTERY_PATH = '/wellness-service/wellness/bodyBattery/reports/daily'
WAKE_WINDOW_MS = 15 * 60 * 1000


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
    wake_times = {}
    for row in rows:
        day=row.get('calendarDate')
        if day not in allowed_dates:
            continue
        for field, metric in (('sleepTimeSeconds','sleep_minutes'), ('deepSleepSeconds','deep_sleep_minutes'),
                              ('remSleepSeconds','rem_sleep_minutes')):
            seconds=row.get(field)
            if numeric(seconds):
                save(store,day,metric,round(seconds/60,1),'min','Garmin sleep summary')
        scores=row.get('sleepScores') or {}
        overall=scores.get('overall') or {}
        save(store,day,'sleep_score',overall.get('value'),'score','Garmin sleep summary')
        wake = row.get('sleepEndTimestampGMT')
        duration = row.get('sleepTimeSeconds')
        if type(wake) is int and wake > 0 and numeric(duration) and duration > 0:
            wake_times[day] = wake
    return wake_times


def import_wake_battery(store, rows, wake_times):
    if not isinstance(rows, list):
        raise RemoteError('Unexpected Garmin Body Battery report.')
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = row.get('date')
        wake = wake_times.get(day)
        if wake is None:
            continue
        columns = {
            item['bodyBatteryValueDescriptorKey']: item['bodyBatteryValueDescriptorIndex']
            for item in row.get('bodyBatteryValueDescriptorDTOList') or []
            if isinstance(item, dict) and 'bodyBatteryValueDescriptorKey' in item
            and 'bodyBatteryValueDescriptorIndex' in item
        }
        stamp_col = columns.get('timestamp')
        level_col = columns.get('bodyBatteryLevel')
        if any(type(index) is not int or index < 0 for index in (stamp_col, level_col)):
            continue
        candidate = None
        for point in row.get('bodyBatteryValuesArray') or []:
            if not isinstance(point, list) or len(point) <= max(stamp_col, level_col):
                continue
            stamp, level = point[stamp_col], point[level_col]
            if type(stamp) is not int or not numeric(level) or level > 100:
                continue
            distance = abs(stamp - wake)
            preference = (distance, stamp > wake)
            if distance <= WAKE_WINDOW_MS and (candidate is None or preference < candidate[0]):
                candidate = (preference, level)
        if candidate is not None:
            save(store, day, 'body_battery_wake', candidate[1], 'points', 'Garmin sample near sleep end')
        else:
            store.db.execute("DELETE FROM recovery_readings WHERE day=? AND metric='body_battery_wake'", (day,))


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
        backfill = not store.get('recovery_wake_backfilled') and store.get('recovery_wake_attempt_day') != slot
        if not force and store.get('recovery_sync_slot')==slot and not backfill:
            return
        start=(now.date()-timedelta(days=6)).isoformat()
        dates={(now.date()-timedelta(days=i)).isoformat() for i in range(7)}
        query={'startDate':start,'endDate':slot}
        sleep_dates = dates if not backfill else {(now.date()-timedelta(days=i)).isoformat() for i in range(30)}
        sleep_query = {'startDate':min(sleep_dates), 'endDate':slot}
        ok=True
        wake_times = None
        from .health import record
        for name,path,params,handler in (
            ('Garmin sleep','/sleep-service/sleep/dailySleepSummariesByDate',sleep_query,import_sleep),
            ('Garmin HRV',f'/hrv-service/hrv/daily/{start}/{slot}',{},import_hrv),
            ('Garmin Body Battery','/usersummary-service/v2/dailysummaries',query,import_daily),
        ):
            try:
                result=self.connections.get('garmin',path,params)
                with store.db:
                    if handler is import_sleep:
                        wake_times = import_sleep(store, result, sleep_dates)
                    else:
                        handler(store,result,dates)
                    record(store,name,True,'')
            except (RemoteError,ValueError,TypeError,KeyError):
                ok=False
                with store.db:
                    record(store,name,False,'Recovery data is temporarily unavailable.')
        if wake_times is not None:
            self.sync_wake_battery(store, now.date(), sleep_dates, wake_times, backfill)
        if ok and now.hour>=8:
            with store.db:
                store.set('recovery_sync_slot',slot)
        elif not ok:
            self.retry_after=time.monotonic()+1800

    def sync_wake_battery(self, store, today, dates, wake_times, backfill):
        from .health import record
        try:
            start = date.fromisoformat(min(dates))
            while start <= today and wake_times:
                # Keep timestamped samples below the connection response limit.
                end = min(start + timedelta(days=14), today)
                rows = self.connections.get('garmin', BODY_BATTERY_PATH,
                                            {'startDate': start.isoformat(), 'endDate': end.isoformat()})
                with store.db:
                    import_wake_battery(store, rows, wake_times)
                start = end + timedelta(days=1)
        except (RemoteError, ValueError, TypeError, KeyError):
            with store.db:
                record(store, 'Garmin wake Body Battery', False, 'Wake-time Body Battery is temporarily unavailable.')
        else:
            with store.db:
                if backfill and wake_times:
                    store.set('recovery_wake_backfilled', True)
                record(store, 'Garmin wake Body Battery', True, '')
        if backfill:
            with store.db:
                store.set('recovery_wake_attempt_day', today.isoformat())
