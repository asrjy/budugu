"""Import Garmin Connect's daily measurements into the tracker."""

import json
import logging
import math
import time
from datetime import date, timedelta

from .clients import RemoteError
from .integrations import CONNECTIONS
from .managed_page import ManagedPage
from .recovery import DAILY_SUMMARY_PATH as DAILY_PATH, import_daily
from .notion_blocks import (
    block_batch, plain_text, daily_table_cells, cell_colors, daily_cells_by_header, daily_row, protein_target,
    highlight_daily_tables, heading_day, page_section_position,
    NUTRITION_HEADERS, GARMIN_HEADERS, DAILY_HEADERS, LEGACY_NUTRITION_HEADERS, LEGACY_DAILY_HEADERS,
    SUMMARY_HEADERS, extra_daily_values,
)


log = logging.getLogger('budugu.garmin')
STEP_GOAL = 'Garmin Step Goal'
REFRESH_MESSAGES = {
    'disconnected': 'Garmin is not connected to this Budugu instance.',
    'unreachable': 'Garmin could not be reached.',
    'empty': 'Garmin has no readings for today yet.',
    'updated': 'Today’s Garmin activity readings refreshed.',
}
METRICS = {
    'Garmin Steps': (('movement','steps','value'),1),
    'Garmin Total Burn (kcal)': (('calories','burnedTotal'),1),
    'Garmin Active Burn (kcal)': (('calories','burnedActive'),1),
    'Garmin Avg Stress': (('stress','avgLevel'),1),
    'Garmin Resting HR (bpm)': (('heartRate','restingValue'),1),
}


def measurements(summary):
    values = {}
    if summary.get('includesWellnessData') is False:
        return values
    for label,(path,scale) in METRICS.items():
        value = summary
        for key in path:
            value = value.get(key) if isinstance(value,dict) else None
        if type(value) in (int,float) and math.isfinite(value) and value>=0:
            values[label] = round(value*scale,3)
    movement = summary.get('movement')
    steps = movement.get('steps') if isinstance(movement,dict) else None
    goal = steps.get('goal') if isinstance(steps,dict) else None
    if type(goal) in (int,float) and math.isfinite(goal) and goal>0:
        values[STEP_GOAL] = goal
    return values


def dashboard_readings(store, day):
    activity = list(store.db.execute("""
        SELECT label, body FROM entries JOIN trackers ON entries.tracker_id=trackers.id
        WHERE day=? AND label LIKE 'Garmin %' ORDER BY label
    """, (day,)))
    recovery = list(store.db.execute("""
        SELECT metric, value FROM recovery_readings WHERE day=? ORDER BY metric
    """, (day,)))
    return activity, recovery, store.get('garmin_step_goal:' + day), store.get('garmin_wake_offset:' + day)


class GarminSync:
    def __init__(self, connections, store, now):
        self.connections = connections
        self.enabled = connections.credential(CONNECTIONS['garmin']) is not None
        self.retry_after = 0
        if not self.enabled:
            return
        # Track every actual entry mutation, including direct SQL edits and restores.
        # Garmin's own updates clear this flag in the same transaction as the import.
        for operation in ('INSERT','UPDATE','DELETE'):
            store.db.execute(f"""CREATE TRIGGER IF NOT EXISTS garmin_refresh_{operation.lower()}
                AFTER {operation} ON entries BEGIN
                    INSERT INTO settings(key,value) VALUES ('garmin_refresh_pending','true')
                        ON CONFLICT(key) DO UPDATE SET value='true';
                END""")
        with store.db:
            if not store.get('garmin_first_day'):
                store.set('garmin_first_day',(now.date()-timedelta(days=1)).isoformat())
                store.set('garmin_refresh_pending',True)
            if store.get('garmin_page_days') is None:
                days = store.db.execute("""SELECT DISTINCT day FROM entries JOIN trackers
                    ON trackers.id=entries.tracker_id WHERE trackers.label LIKE 'Garmin %'""")
                store.set('garmin_page_days',[row['day'] for row in days])
            tracker_ids = store.get('garmin_tracker_ids',{})
            for label in ('Garmin Resting Burn (kcal)','Garmin Step Distance (km)'):
                if label in tracker_ids:
                    store.db.execute('UPDATE trackers SET active=0 WHERE id=? AND active=1',
                                     (tracker_ids[label],))

    def fetch_summaries(self, start, end):
        result = self.connections.get('garmin',DAILY_PATH,{'startDate':start,'endDate':end})
        rows = result.get('data') if isinstance(result,dict) else None
        if result is None:
            rows = []
        if not isinstance(rows,list):
            raise RemoteError('Garmin returned an unexpected daily summary.')
        return [row for row in rows if isinstance(row,dict) and isinstance(row.get('calendarDate'),str)
                and start<=row['calendarDate']<=end]

    def fetch_daily(self, start, end):
        return {row['calendarDate']: measurements(row) for row in self.fetch_summaries(start, end)}

    def import_values(self, store, day, values, tracker_ids):
        for label,value in values.items():
            if label==STEP_GOAL:
                key = 'garmin_step_goal:'+day
                if store.get(key)!=value:
                    store.set(key,value)
                    store.touch_week(day)
                continue
            if label not in tracker_ids:
                row = store.db.execute('SELECT id,kind FROM trackers WHERE label=?',(label,)).fetchone()
                if row and row['kind']!='number':
                    raise ValueError(f'{label} must be a number tracker.')
                if row:
                    tracker_ids[label] = row['id']
                else:
                    tracker_ids[label] = store.db.execute('''INSERT INTO trackers(label,kind,position)
                        VALUES (?,'number',(SELECT COALESCE(MAX(position),0)+1 FROM trackers))''',
                        (label,)).lastrowid
            tracker = tracker_ids[label]
            active = store.db.execute('SELECT active FROM trackers WHERE id=?',(tracker,)).fetchone()
            if not active or not active['active']:
                continue
            current = store.db.execute('SELECT body FROM entries WHERE day=? AND tracker_id=?',
                                       (day,tracker)).fetchone()
            if not current or json.loads(current['body'])!=value:
                store.set_tracker(day,tracker,value)

    def import_readings(self,store,readings):
        tracker_ids = store.get('garmin_tracker_ids',{})
        for day,values in readings.items():
            self.import_values(store,day,values,tracker_ids)
        store.set('garmin_tracker_ids',tracker_ids)
        page_days = set(store.get('garmin_page_days',[]))
        page_days.update(day for day,values in readings.items() if values)
        store.set('garmin_page_days',sorted(page_days))

    def refresh_measurements(self, store, day):
        """Import current Garmin measurements and queue any tracker projections."""
        if not self.enabled:
            return 'disconnected', {}
        try:
            summaries = self.fetch_summaries(day, day)
        except (RemoteError,ValueError) as exc:
            log.warning('Manual Garmin refresh failed: %s',exc)
            with store.db:
                store.set('garmin_refresh_pending',True)
            self.retry_after = time.monotonic()+1800
            return 'unreachable', {}
        values = measurements(summaries[-1]) if summaries else {}
        with store.db:
            import_daily(store, {'data': summaries}, {day})
            if not values:
                return 'empty', {}
            self.import_readings(store,{day:values})
            store.touch(day)
            store.set('garmin_refresh_pending',False)
        self.retry_after = 0
        return 'updated', values

    def refresh_for_dashboard(self, store, now, recovery):
        day = now.date().isoformat()
        before = dashboard_readings(store, day)
        status, _ = self.refresh_measurements(store, day)
        recovery.refresh_today(store, now)
        if dashboard_readings(store, day) != before:
            return {'updated': True, 'message': 'Garmin stats updated.'}
        return {'updated': False, 'message': '' if status == 'updated' else REFRESH_MESSAGES[status]}

    def refresh_now(self,store,now,page=None):
        """Fetch today's readings on demand and synchronize the daily page."""
        day = now.date().isoformat()
        status, values = self.refresh_measurements(store, day)
        if status != 'updated':
            guidance = {
                'unreachable': ' Try /garmin again later.',
                'empty': ' Sync your watch in Garmin Connect and try /garmin again.',
            }
            return REFRESH_MESSAGES[status] + guidance.get(status, '')
        status = 'Readings saved to your tracker.'
        if page:
            status = 'Garmin refreshed. Notion synchronization is queued.'
            try:
                if page.uses_blocks(store):
                    page.sync_day(store,day)
                    status = 'Notion updated.'
            except (RemoteError,ValueError) as exc:
                log.warning('Manual Notion refresh delayed: %s',exc)
        labels = {
            'Garmin Steps':'Steps',
            'Garmin Total Burn (kcal)':'Total burn (kcal)',
            'Garmin Active Burn (kcal)':'Active (kcal)',
            'Garmin Avg Stress':'Avg stress',
            'Garmin Resting HR (bpm)':'Resting HR (bpm)',
            STEP_GOAL:'Step goal',
        }
        lines = [f'Garmin · {now:%d %b, %H:%M} ({now.tzinfo})',
                 *[f'{label}: {values[key]:,.0f}' for key,label in labels.items() if key in values],
                 status]
        return '\n'.join(lines)

    def tick(self, store, now):
        if not self.enabled or time.monotonic()<self.retry_after:
            return
        today = now.date().isoformat()
        yesterday = (now.date()-timedelta(days=1)).isoformat()
        minute = now.strftime('%H:%M')
        slot = today+(' morning' if minute>='08:00' else ' night')
        nightly = minute>='00:15' and store.get('garmin_last_slot')!=slot
        pending = store.get('garmin_refresh_pending',False)
        if not nightly and not pending:
            return
        start = today
        if nightly:
            start = max(store.get('garmin_first_day'),
                        (now.date()-timedelta(days=3 if minute>='08:00' else 1)).isoformat())
        end = today if pending else yesterday
        try:
            readings = self.fetch_daily(start,end)
            with store.db:
                self.import_readings(store,readings)
                if nightly and readings.get(yesterday):
                    store.set('garmin_last_slot',slot)
                store.set('garmin_refresh_pending',bool(pending and not readings.get(today)))
            if (nightly and not readings.get(yesterday)) or (pending and not readings.get(today)):
                log.info('Garmin data is not yet available for a requested day; will retry.')
                self.retry_after = time.monotonic()+1800
            else:
                log.info('Refreshed Garmin daily summaries for %s through %s.',start,end)
        except (RemoteError,ValueError) as exc:
            log.warning('Garmin refresh delayed: %s',exc)
            self.retry_after = time.monotonic()+1800


class GarminPageSync:
    """Render measurements in the owner's date-heading layout when databases are archived."""
    PREFIX = 'Garmin · '

    def __init__(self, notion, garmin):
        self.notion = notion
        self.garmin = garmin
        self.retry_after = 0
        self.layout_check_after = 0
        self.block_layout = None
        self.managed_page = ManagedPage(self)
        self.audit_after = 0
        self.audit_index = 0

    def uses_blocks(self,store):
        if self.notion.read_config(store).get('layout')=='page':
            return True
        if time.monotonic()>=self.layout_check_after:
            config = self.notion.read_config(store)
            databases = config.get('databases',{})
            try:
                self.block_layout = bool(databases) and all(
                    self.notion.api('GET','/databases/'+db['id']).get('in_trash',False)
                    for db in databases.values())
                self.layout_check_after = time.monotonic()+300
            except RemoteError as exc:
                log.warning('Could not confirm the Notion tracker layout: %s',exc)
                self.layout_check_after = time.monotonic()+60
        return self.block_layout is True

    heading_day = staticmethod(heading_day)

    def values(self,store,day):
        tracker_ids = store.get('garmin_tracker_ids',{})
        values = []
        for label in METRICS:
            row = store.db.execute('SELECT body FROM entries WHERE day=? AND tracker_id=?',
                                   (day,tracker_ids.get(label))).fetchone()
            values.append(f'{json.loads(row["body"]):,.0f}' if row else None)
        return values

    def migrate_layout(self,store):
        """Backfill goals for existing dates and refresh styling when the protein target changes."""
        version = store.get('garmin_table_layout')
        target = protein_target(store)
        target_value = format(target,'f') if target is not None else None
        if version==5 and store.get('garmin_highlight_protein_goal')==target_value:
            return
        path = '/blocks/'+self.notion.parent+'/children'
        days = sorted({day for block in self.notion.paginate('GET',path)
                       if (day := self.heading_day(block))})
        tracker_ids = store.get('garmin_tracker_ids',{})
        if days and version not in (3,4,5) and self.garmin.enabled:
            start = date.fromisoformat(days[0])
            last = date.fromisoformat(days[-1])
            day_set = set(days)
            while start<=last:
                end = min(start+timedelta(days=27),last)
                readings = self.garmin.fetch_daily(start.isoformat(),end.isoformat())
                with store.db:
                    for day,values in readings.items():
                        if day in day_set:
                            self.garmin.import_values(store,day,values,tracker_ids)
                    store.set('garmin_tracker_ids',tracker_ids)
                start = end+timedelta(days=1)
        with store.db:
            if days:
                store.set('garmin_first_day',min(days[0],store.get('garmin_first_day',days[0])))
            for day in days:
                store.touch_week(day)
            store.set('garmin_page_days',sorted(set(days)|set(store.get('garmin_page_days',[]))))
            store.set('garmin_table_layout',5)
            store.set('garmin_highlight_protein_goal',target_value)
            # The ordinary daily import will refresh today again after the migration.
            store.set('garmin_refresh_pending',True)

    def table_rows(self,block_id):
        rows = list(self.notion.paginate('GET','/blocks/'+block_id+'/children'))
        return [(row['id'],[plain_text(cell) for cell in row['table_row']['cells']],row['table_row']['cells'])
                for row in rows if row['type']=='table_row']

    def append(self,path,position,children,step_goal,protein_goal):
        payload = block_batch(children)
        highlight_daily_tables(payload,step_goal,protein_goal)
        return self.notion.api('PATCH',path,json={'children':payload,'position':position,
                                               'notifications':{'mode':'silent'}})

    def render(self,store,day):
        notion = self.notion
        path = '/blocks/'+notion.parent+'/children'
        blocks = list(notion.paginate('GET',path))
        headings = [(index,self.heading_day(block)) for index,block in enumerate(blocks)]
        headings = [(index,value) for index,value in headings if value]
        start = next((index for index,value in headings if value==day),None)
        values = self.values(store,day)
        step_goal = store.get('garmin_step_goal:'+day)
        protein_goal = protein_target(store)
        totals = store.totals(day)
        nutrition = [f'{totals["kcal"]:g} kcal',*[f'{totals[key]:g} g' for key in ('protein','carbs','fat')]]
        cells = dict(zip(NUTRITION_HEADERS,nutrition))
        if start is None:
            title = date.fromisoformat(day).strftime('%a, %d %b %Y')
            cells.update({header:value for header,value in zip(GARMIN_HEADERS,values) if value is not None})
            cells.update(extra_daily_values(store,day))
            row = daily_row(cells)
            children = [
                {'type':'heading_2','text':title},
                {'type':'table','rows':[DAILY_HEADERS,row]},
                {'type':'toggle','text':'Notes'},
            ]
            position = page_section_position(blocks,day)
            self.append(path,position,children,step_goal,protein_goal)
            store.touch_week(day)
            return

        end = next((index for index,_ in headings if index>start),len(blocks))
        daily = blocks[start+1:end]
        legacy = current = None
        legacy_line = []
        for block in daily:
            if block['type']=='paragraph' and plain_text(block['paragraph'].get('rich_text',[])).startswith(self.PREFIX):
                legacy_line.append(block['id'])
            if block['type']!='table':
                continue
            rows = self.table_rows(block['id'])
            if not rows or rows[0][1] not in SUMMARY_HEADERS:
                continue
            if len(rows)!=2 or len(rows[1][1])!=len(rows[0][1]):
                raise RemoteError(f'The daily table for {day} does not have one complete data row.')
            table = (block['id'],rows[1],rows[0][1])
            if rows[0][1]!=DAILY_HEADERS:
                if legacy:
                    raise RemoteError(f'Multiple nutrition tables found for {day}.')
                legacy = table
            else:
                if current:
                    raise RemoteError(f'Multiple daily summary tables found for {day}.')
                current = table
        if legacy:
            cells.update(daily_cells_by_header(legacy[2],legacy[1][1]))
        if current:
            cells.update(daily_cells_by_header(current[2],current[1][1]))
        cells.update({header:value for header,value in zip(GARMIN_HEADERS,values) if value is not None})
        cells.update(extra_daily_values(store,day))
        row = daily_row(cells)
        if current is None:
            anchor = legacy[0] if legacy else blocks[start]['id']
            result = self.append(path,{'type':'after_block','after_block':{'id':anchor}},
                                 [{'type':'table','rows':[DAILY_HEADERS,row]}],step_goal,protein_goal)
            created = next((block['id'] for block in result.get('results',[]) if block['type']=='table'),None)
            if not created:
                raise RemoteError('Notion did not return the new daily table ID.')
            table_id = created
            store.touch_week(day)
        else:
            table_id,row_data,_ = current
            desired = daily_table_cells(row,step_goal,protein_goal,existing=row_data[2])
            if row_data[1]!=row or cell_colors(row_data[2])!=cell_colors(desired):
                notion.api('PATCH','/blocks/'+row_data[0],json={'table_row':{'cells':desired}})
                if row_data[1]!=row:
                    store.touch_week(day)
        # Keep the old data accessible until the replacement has been read back.
        if current is None or legacy or legacy_line:
            verified = [cells for _,cells,_ in self.table_rows(table_id)]
            if verified!=[DAILY_HEADERS,row]:
                raise RemoteError(f'Could not verify the widened table for {day}.')
            if legacy:
                notion.api('DELETE','/blocks/'+legacy[0])
            for block_id in legacy_line:
                notion.api('DELETE','/blocks/'+block_id)

    def sync_day(self,store,day):
        managed = self.notion.read_config(store).get('layout')=='page'
        if managed:
            self.managed_page.render(store,day)
        else:
            self.render(store,day)
        with store.db:
            remaining = store.get('garmin_page_days',[])
            store.set('garmin_page_days',[value for value in remaining if value!=day])
            if managed:
                store.set('page_dirty_days',[value for value in store.get('page_dirty_days',[]) if value!=day])

    def tick(self,store):
        if time.monotonic()<self.retry_after:
            return
        if not self.uses_blocks(store):
            if self.block_layout is False and store.get('garmin_page_days',[]):
                with store.db:
                    store.set('garmin_page_days',[])
            return
        try:
            self.migrate_layout(store)
        except (RemoteError,ValueError) as exc:
            log.warning('Garmin daily table migration delayed: %s',exc)
            self.retry_after = time.monotonic()+60
            return
        managed = self.notion.read_config(store).get('layout')=='page'
        days = sorted(set(store.get('garmin_page_days',[]))|
                      (set(store.get('page_dirty_days',[])) if managed else set()))
        if managed and not days and time.monotonic()>=self.audit_after:
            # Scan a rotating historic date even without a local write, so
            # direct Notion edits are noticed eventually.
            known = [row[0] for row in store.db.execute('SELECT DISTINCT day FROM entries ORDER BY day DESC')]
            if known:
                chosen = known[self.audit_index % len(known)]
                self.audit_index += 1
                days = sorted({known[0],chosen})
            self.audit_after = time.monotonic()+1800
        for day in days:
            try:
                self.sync_day(store,day)
            except RemoteError as exc:
                log.warning('Garmin Notion page update delayed: %s',exc)
                self.retry_after = time.monotonic()+60
                return
            log.info('Updated Garmin measurements on the Notion page for %s.',day)
        if managed and store.get('projection_initial_review') and not store.get('page_dirty_days',[]) and not store.get('garmin_page_days',[]):
            with store.db:
                store.set('projection_initial_review',False)
