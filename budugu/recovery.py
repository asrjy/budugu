"""Read Garmin sleep and HRV summaries using the existing personal connection."""
import math
from datetime import date, timedelta

from .clients import RemoteError
from .integrations import CONNECTIONS

BODY_BATTERY_PATH = '/wellness-service/wellness/bodyBattery/reports/daily'
DAILY_SUMMARY_PATH = '/usersummary-service/v2/dailysummaries'
BODY_BATTERY_REFRESH_SECONDS = 300
# The daily report can contain only six samples. Keep the closest one and its timing.
WAKE_WINDOW_MS = 30 * 60 * 1000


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
                candidate = (preference, level, stamp - wake)
        if candidate is not None:
            save(store, day, 'body_battery_wake', candidate[1], 'points', 'Garmin sample near sleep end')
            store.set('garmin_wake_offset:' + day, round(candidate[2] / 60000))
        else:
            store.set('garmin_wake_offset:' + day, None)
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
        if not isinstance(row, dict) or not isinstance(row.get('bodyBattery'), dict):
            continue
        day=row.get('calendarDate')
        if day not in allowed_dates:
            continue
        body = row['bodyBattery']
        latest = body.get('latestValue')
        if numeric(latest) and latest <= 100:
            save(store,day,'body_battery_latest',latest,'points','Garmin daily summary latest value')
        for key,metric in [('minValue','body_battery_min'),('maxValue','body_battery_max'),
                           ('chargedValue','body_battery_charged'),('drainedValue','body_battery_drained')]:
            save(store,day,metric,body.get(key),'points','Garmin daily summary')


def read(store,start,end):
    return [dict(row) for row in store.db.execute('SELECT * FROM recovery_readings WHERE day BETWEEN ? AND ? ORDER BY day DESC,metric',(start,end))]


class RecoverySync:
    def __init__(self,connections):
        self.connections=connections
        self.enabled=connections.credential(CONNECTIONS['garmin']) is not None
        self.retry_after = 0
        self.battery_retry_after = 0

    def refresh_latest_battery(self, store, now):
        """Refresh the last synchronized score when opening Today's dashboard."""
        stamp = now.timestamp()
        if not self.enabled or stamp < self.battery_retry_after:
            return
        day = now.date().isoformat()
        recent = store.db.execute("""SELECT 1 FROM recovery_readings
            WHERE day=? AND metric='body_battery_latest' AND fetched >= datetime(?,'unixepoch')""",
            (day, stamp-BODY_BATTERY_REFRESH_SECONDS)).fetchone()
        if recent:
            return
        self.battery_retry_after = stamp + BODY_BATTERY_REFRESH_SECONDS
        try:
            result = self.connections.get('garmin',DAILY_SUMMARY_PATH,{'startDate':day,'endDate':day})
            if result is not None:
                import_daily(store,result,{day})
        except (RemoteError,ValueError):
            pass  # Keep the last synchronized score while Garmin is unavailable.

    @staticmethod
    def overnight_ready(store, day):
        return store.db.execute("""
            SELECT count(*) FROM recovery_readings WHERE day=? AND
            ((metric IN ('sleep_minutes','hrv') AND value>0) OR metric='body_battery_wake')
        """, (day,)).fetchone()[0] == 3

    def tick(self, store, now, force=False):
        if not self.enabled or (not force and (now.hour < 5 or now.timestamp() < self.retry_after)):
            return
        slot = now.date().isoformat()
        # The morning history import can succeed before the watch uploads last night.
        # Retry just today until all three readings arrive, even with an old sync slot.
        history = force or (now.hour >= 8 and store.get('recovery_sync_slot') != slot)
        if history or not self.overnight_ready(store, slot):
            ok = self.sync(store, now.date(), history=history)
            if ok and history and now.hour >= 8:
                with store.db:
                    store.set('recovery_sync_slot', slot)
        self.retry_after = now.timestamp() + 1800

    def refresh_today(self, store, now):
        # The dashboard already fetched today's daily summary with activity.
        if not self.enabled:
            return False
        ok = self.sync(store, now.date(), history=False, include_daily=False)
        return ok and self.overnight_ready(store, now.date().isoformat())

    def sync(self, store, today, *, history, include_daily=True):
        slot = today.isoformat()
        backfill = (history and store.get('recovery_wake_backfilled') != WAKE_WINDOW_MS
                    and store.get('recovery_wake_attempt_day') != slot)
        dates = {(today - timedelta(days=i)).isoformat() for i in range(7 if history else 1)}
        start = min(dates)
        sleep_dates = dates if not backfill else {(today - timedelta(days=i)).isoformat() for i in range(30)}
        sleep_query = {'startDate': min(sleep_dates), 'endDate': slot}
        ok = True
        wake_times = None
        from .health import record
        sources = [
            ('Garmin sleep', '/sleep-service/sleep/dailySleepSummariesByDate', sleep_query, import_sleep),
            ('Garmin HRV', f'/hrv-service/hrv/daily/{start}/{slot}', {}, import_hrv),
        ]
        if include_daily:
            sources.append(('Garmin Body Battery', DAILY_SUMMARY_PATH,
                            {'startDate': start, 'endDate': slot}, import_daily))
        for name, path, params, handler in sources:
            try:
                result = self.connections.get('garmin', path, params)
                if result is None:  # HTTP 204 before the watch has synced.
                    continue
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
        if wake_times and not self.sync_wake_battery(store, today, sleep_dates, wake_times, backfill):
            ok = False
        return ok

    def sync_wake_battery(self, store, today, dates, wake_times, backfill):
        from .health import record
        ok = True
        try:
            start = date.fromisoformat(min(dates))
            while start <= today and wake_times:
                # Keep timestamped samples below the connection response limit.
                end = min(start + timedelta(days=14), today)
                rows = self.connections.get('garmin', BODY_BATTERY_PATH,
                                            {'startDate': start.isoformat(), 'endDate': end.isoformat()})
                with store.db:
                    import_wake_battery(store, [] if rows is None else rows, wake_times)
                start = end + timedelta(days=1)
        except (RemoteError, ValueError, TypeError, KeyError):
            ok = False
            with store.db:
                record(store, 'Garmin wake Body Battery', False, 'Wake-time Body Battery is temporarily unavailable.')
        else:
            with store.db:
                if backfill and wake_times:
                    store.set('recovery_wake_backfilled', WAKE_WINDOW_MS)
                record(store, 'Garmin wake Body Battery', True, '')
        if backfill:
            with store.db:
                store.set('recovery_wake_attempt_day', today.isoformat())
        return ok
