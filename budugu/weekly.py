"""Sunday-through-Saturday summaries for Budugu's one-page tracker."""

import json
import logging
import time
from decimal import Decimal
from datetime import datetime, timedelta, time as day_time
from .config import local_zone

from .clients import RemoteError
from .integrations import CONNECTIONS
from .notion_blocks import (
    SUMMARY_HEADERS, WEEKLY_SUMMARY_PREFIX, block_batch, daily_cells_by_header, numeric_amount, plain_text,
    protein_target, table_cells, page_section_position, heading_week_end, cell_colors,
)
from .store import week_end_for_day
from .meal_days import resolution


log = logging.getLogger('budugu.weekly')
ZONE = local_zone()
HEADERS = ['Weekly target','Value']
ACTIVE_REST = 'Active rest days'
ACTIVE_REST_PENDING = 'Awaiting your rule'


def latest_closed_week(now):
    end = week_end_for_day(now.date())-timedelta(days=7)
    if now.date()==end+timedelta(days=1) and now.time()<day_time(0,15):
        end -= timedelta(days=7)
    return end


def weekly_title(end):
    start = end-timedelta(days=6)
    return f'{WEEKLY_SUMMARY_PREFIX}{start:%d %b %Y} – {end:%d %b %Y}'


def days_ratio(hit,available):
    return f'{hit} / {available} recorded days' if available else 'No data'


def weekly_rows(store,days,readings,workouts,end,include_garmin=True,workout_dates=None):
    goal = protein_target(store)
    nutrition_days = deficit = surplus = protein_hits = protein_days = offset_days = step_hits = step_days = 0
    net = 0
    rest = rest_known = 0
    for i in range(7):
        day = (end-timedelta(days=6-i)).isoformat()
        daily = days.get(day,{})
        garmin = readings.get(day,{})
        totals = store.totals(day)
        intake = Decimal(str(totals['kcal']))
        protein = Decimal(str(totals['protein']))
        burn = garmin.get('Garmin Total Burn (kcal)')
        if burn is not None:
            burn = Decimal(str(burn))
        else:
            reading = store.db.execute("SELECT entries.body FROM entries JOIN trackers ON trackers.id=entries.tracker_id WHERE day=? AND trackers.label='Garmin Total Burn (kcal)'",(day,)).fetchone()
            burn = Decimal(str(json.loads(reading[0]))) if reading else numeric_amount(daily.get('Total Burn (kcal)'),'kcal')
        complete = resolution(store,day)['complete']
        if complete and intake is not None:
            nutrition_days += 1
            if burn is not None:
                offset = intake-burn
                net += offset
                offset_days += 1
                deficit += offset<0
                surplus += offset>0
            if protein is not None and goal is not None:
                protein_days += 1
                protein_hits += protein>=goal
        step_count = garmin.get('Garmin Steps')
        if step_count is None:
            step_count = numeric_amount(daily.get('Steps'))
        step_goal = garmin.get('Garmin Step Goal',store.get('garmin_step_goal:'+day))
        steps_known = step_count is not None and step_goal is not None
        if steps_known:
            step_days += 1
            step_hits += step_count>=step_goal
        tracker = {row['label'].lower():json.loads(row['body']) for row in store.db.execute(
            "SELECT trackers.label, entries.body FROM entries JOIN trackers ON trackers.id=entries.tracker_id WHERE day=?",
            (day,))}
        workout_done = tracker.get('workout')=='Done' or (workout_dates is not None and day in workout_dates)
        no_workout = tracker.get('workout')=='Skipped' or (workout_dates is not None and day not in workout_dates)
        mobility = tracker.get('mobility')
        mobility_yes = mobility=='Done'
        mobility_no = mobility=='Skipped'
        if workout_done:
            rest_known += 1
        elif no_workout and (mobility_yes or (steps_known and step_count>=step_goal)):
            rest_known += 1
            rest += 1
        elif no_workout and mobility_no and steps_known:
            rest_known += 1
    net_value = (f'{format(net.normalize(),"+,f") if net else "0"} kcal ({offset_days} recorded days)'
                 if offset_days else 'No data')
    protein_value = (f'{days_ratio(protein_hits,protein_days)} · {goal:g} g/day'
                     if goal is not None else 'Target not set')
    rows = [
        HEADERS,
        ['Workouts done',workouts],
        [ACTIVE_REST,days_ratio(rest,rest_known) if rest_known else 'No data'],
        ['Protein goal days',protein_value],
        ['Nutrition days logged',f'{nutrition_days} / 7 days'],
    ]
    if include_garmin:
        rows[3:3] = [['Calorie deficit days',days_ratio(deficit,offset_days)],
                     ['Calorie surplus days',days_ratio(surplus,offset_days)]]
        rows[-1:-1] = [['Step goal days',days_ratio(step_hits,step_days)],['Net calorie offset',net_value]]
    return rows


def local_weekly_rows(store, end):
    """Use the same targets for weeks without a published summary."""
    start = end - timedelta(days=6)
    readings = {}
    for row in store.db.execute("""
        SELECT day, label, body FROM entries JOIN trackers ON tracker_id=trackers.id
        WHERE day BETWEEN ? AND ? AND label IN ('Garmin Steps','Garmin Total Burn (kcal)')
    """, (start.isoformat(), end.isoformat())):
        readings.setdefault(row['day'], {})[row['label']] = json.loads(row['body'])
    workouts = WeeklySummarySync.workout_days(store, start, end)
    return weekly_rows(store, {}, readings, f'{len(workouts)} logged workout days', end,
                       include_garmin=bool(readings or store.get('garmin_first_day')))[1:]


class WeeklySummarySync:
    def __init__(self,notion,garmin,page):
        self.notion = notion
        self.garmin = garmin
        self.page = page
        self.retry_after = 0

    def published_summary(self, store, end):
        """Read the weekly table and the coach note published after it."""
        key = 'weekly_summary:' + end.isoformat()
        summary = {'rows': store.get(key), 'coach_notes': []}
        try:
            if self.page.uses_blocks(store):
                self.read_weekly_section(store, end, key, summary)
        except RemoteError:
            # Keep the table available when Notion is temporarily unreachable.
            pass
        return summary

    def read_weekly_section(self, store, end, key, summary):
        blocks = iter(self.notion.paginate('GET', '/blocks/' + self.notion.parent + '/children'))
        found = False
        for block in blocks:
            if block['type'].startswith('heading_'):
                if found:
                    return
                found = heading_week_end(block) == end.isoformat()
            elif found and block['type'] == 'table' and block['table']['table_width'] == 2:
                rows = self.page.table_rows(block['id'])
                if not rows or rows[0][1] != HEADERS:
                    continue
                values = [cells for _, cells, _ in rows[1:] if len(cells) == 2]
                if values != summary['rows']:
                    store.set(key, values)
                summary['rows'] = values
                toggle = next(blocks, None)
                if (toggle and toggle['type'] == 'toggle'
                        and plain_text(toggle['toggle'].get('rich_text', [])) == 'Coach · workouts'):
                    children = self.notion.paginate('GET', '/blocks/' + toggle['id'] + '/children')
                    summary['coach_notes'] = [
                        {'type': child['type'], 'text': plain_text(child[child['type']].get('rich_text', []))}
                        for child in children
                        if child['type'] in ('heading_3', 'paragraph', 'bulleted_list_item', 'numbered_list_item')
                    ]
                return

    def relocate_existing(self,end):
        """Move only the managed summary pair, verifying the copy before archiving."""
        path = '/blocks/'+self.notion.parent+'/children'
        blocks = list(self.notion.paginate('GET',path))
        headings = [(i,block) for i,block in enumerate(blocks) if heading_week_end(block)==end]
        sections = []
        excluded = {block['id'] for _,block in headings}
        for index,heading in headings:
            if index+1>=len(blocks):
                continue
            table = blocks[index+1]
            if table['type']!='table' or table.get('table',{}).get('table_width')!=2:
                continue
            rows = self.page.table_rows(table['id'])
            if rows and rows[0][1]==HEADERS:
                sections.append((index,heading,table,rows))
                excluded.add(table['id'])
        if not sections:
            return
        remaining = [block for block in blocks if block['id'] not in excluded]
        position = page_section_position(remaining,end,weekly=True)
        target = len(remaining)
        if position['type']=='start':
            target = 0
        elif position['type']=='after_block':
            anchor = position['after_block']['id']
            target = next(i+1 for i,block in enumerate(remaining) if block['id']==anchor)
        source = sections[0]
        expected = [row[1] for row in source[3]]
        expected_colors = [cell_colors(row[2]) for row in source[3]]
        if any([row[1] for row in section[3]]!=expected
               or [cell_colors(row[2]) for row in section[3]]!=expected_colors for section in sections):
            raise RemoteError(f'Multiple weekly summaries for {end} contain different values.')
        keep = next((section for section in sections
                     if sum(block['id'] not in excluded for block in blocks[:section[0]])==target),None)
        if keep is None:
            _,heading,table,rows = source
            def writable(items):
                return [{key:value for key,value in part.items() if key not in ('plain_text','href')} for part in items]
            children = [
                {'type':'heading_3','heading_3':{'rich_text':writable(heading['heading_3']['rich_text'])}},
                {'type':'table','table':{'table_width':2,
                    'has_column_header':table['table'].get('has_column_header',True),
                    'has_row_header':table['table'].get('has_row_header',False),
                    'children':[{'type':'table_row','table_row':{'cells':[writable(cell) for cell in row[2]]}}
                                for row in rows]}},
            ]
            self.notion.api('PATCH',path,json={'children':children,'position':position,
                                              'notifications':{'mode':'silent'}})
            # Notion can return only part of the appended block list; use the
            # actual page to verify the replacement before touching the original.
            placed = list(self.notion.paginate('GET',path))
            index = next((i for i,block in enumerate(placed)
                          if heading_week_end(block)==end and block['id'] not in excluded),None)
            if (index is None or index+1>=len(placed) or placed[index+1]['type']!='table'
                or placed[index+1]['id'] in excluded):
                raise RemoteError('Could not locate the relocated weekly summary.')
            created = placed[index:index+2]
            readback = self.page.table_rows(created[1]['id'])
            if ([row[1] for row in readback]!=expected
                or [cell_colors(row[2]) for row in readback]!=expected_colors):
                raise RemoteError('Could not verify the relocated weekly summary.')
            keep_ids = {block['id'] for block in created}
            if sum(block['id'] not in (excluded|keep_ids) for block in placed[:index])!=target:
                raise RemoteError('Could not verify the weekly summary position.')
        else:
            keep_ids = {keep[1]['id'],keep[2]['id']}
        # A retry can encounter the verified copy alongside the original.
        for _,heading,table,_ in sections:
            if table['id'] not in keep_ids:
                self.notion.api('DELETE','/blocks/'+table['id'])
        for _,heading in headings:
            if heading['id'] not in keep_ids:
                self.notion.api('DELETE','/blocks/'+heading['id'])

    def ensure_summary_order(self,store):
        if store.get('weekly_summary_position')=='between_weeks':
            return
        path = '/blocks/'+self.notion.parent+'/children'
        ends = sorted({end for block in self.notion.paginate('GET',path)
                       if (end:=heading_week_end(block))},reverse=True)
        for end in ends:
            self.relocate_existing(end)
        with store.db:
            store.set('weekly_summary_position','between_weeks')

    @staticmethod
    def workout_days(store,start,end):
        return {row['day'] for row in store.db.execute("""
            SELECT day FROM entries JOIN trackers ON trackers.id=entries.tracker_id
            WHERE lower(trackers.label)='workout' AND entries.body=? AND day>=? AND day<=?
        """,(json.dumps('Done'),start.isoformat(),end.isoformat()))}

    def workout_count(self,store,start,end):
        logged = self.workout_days(store,start,end)
        self.workout_dates = None
        connections = self.garmin.connections
        if not connections.credential(CONNECTIONS['hevy']):
            return f'{len(logged)} logged workout days'
        workouts = {}
        page = 1
        while True:
            result = connections.get('hevy','/v1/workouts',{'page':page,'pageSize':10})
            rows = result.get('workouts') if isinstance(result,dict) else None
            if not isinstance(rows,list):
                raise RemoteError('Hevy returned an unexpected workout list.')
            oldest = None
            for row in rows:
                try:
                    day = datetime.fromisoformat(row['start_time'].replace('Z','+00:00')).astimezone(ZONE).date()
                    id = row['id']
                except (KeyError,TypeError,ValueError) as exc:
                    raise RemoteError('Hevy returned an unreadable workout date.') from exc
                oldest = day if oldest is None else min(oldest,day)
                if start<=day<=end:
                    workouts[id] = day.isoformat()
            if not rows or oldest<start or page>=result.get('page_count',page):
                break
            page += 1
        self.workout_dates = logged | set(workouts.values())
        # A manual workout on a day without a Hevy session still counts.
        return str(len(workouts)+len(logged-set(workouts.values())))

    def render(self,store,end):
        start = end-timedelta(days=6)
        title = weekly_title(end)
        path = '/blocks/'+self.notion.parent+'/children'
        blocks = list(self.notion.paginate('GET',path))
        headings = [(i,self.page.heading_day(block)) for i,block in enumerate(blocks)]
        headings = [(i,day) for i,day in headings if day]
        daily = {}
        row_ids = {}
        for index,day in headings:
            if not start.isoformat()<=day<=end.isoformat():
                continue
            stop = next((i for i,_ in headings if i>index),len(blocks))
            for block in blocks[index+1:stop]:
                if block['type']!='table' or block.get('table',{}).get('table_width') not in {len(h) for h in SUMMARY_HEADERS}:
                    continue
                rows = self.page.table_rows(block['id'])
                if len(rows)==2 and rows[0][1] in SUMMARY_HEADERS:
                    daily[day] = daily_cells_by_header(rows[0][1],rows[1][1])
                    row_ids[rows[1][0]] = day
                    break
        if not daily and store.get('notion_tracker',{}).get('layout')=='page':
            return True
        complete = True
        readings = {}
        if self.garmin.enabled:
            try:
                readings = self.garmin.fetch_daily(start.isoformat(),end.isoformat())
            except (RemoteError,ValueError) as exc:
                log.warning('Weekly Garmin refresh delayed: %s',exc)
                complete = False
        self.workout_dates = None
        try:
            workouts = self.workout_count(store,start,end)
        except (RemoteError,ValueError) as exc:
            log.warning('Weekly Hevy refresh delayed: %s',exc)
            workouts = f'{len(self.workout_days(store,start,end))} logged workout days'
            complete = False
        rows = weekly_rows(store,daily,readings,workouts,end,include_garmin=self.garmin.enabled,workout_dates=self.workout_dates)
        heading = next((i for i,block in enumerate(blocks)
                        if block['type']=='heading_3'
                        and plain_text(block['heading_3'].get('rich_text',[]))==title),None)
        if heading is None:
            position = page_section_position(blocks,end.isoformat(),weekly=True)
            children = [{'type':'heading_3','text':title},{'type':'table','rows':rows}]
            self.notion.api('PATCH',path,json={'children':block_batch(children),'position':position,
                                               'notifications':{'mode':'silent'}})
        else:
            table = None
            for block in blocks[heading+1:]:
                if block['type'].startswith('heading_'):
                    break
                if block['type']=='table' and block.get('table',{}).get('table_width')==2:
                    existing = self.page.table_rows(block['id'])
                    if existing and existing[0][1]==HEADERS:
                        table = block['id']
                        break
            if table is None:
                position = {'type':'after_block','after_block':{'id':blocks[heading]['id']}}
                self.notion.api('PATCH',path,json={'children':block_batch([{'type':'table','rows':rows}]),
                                                   'position':position,'notifications':{'mode':'silent'}})
            else:
                by_name = {cells[0]:(id,cells[1]) for id,cells,_ in existing[1:] if len(cells)==2}
                new_rows = []
                for name,value in rows[1:]:
                    if name not in by_name:
                        new_rows.append({'type':'table_row','cells':[name,value]})
                        continue
                    id,old = by_name[name]
                    if old!=value:
                        self.notion.api('PATCH','/blocks/'+id,json={'table_row':{'cells':table_cells([name,value])}})
                if new_rows:
                    self.notion.api('PATCH','/blocks/'+table+'/children',json={'children':block_batch(new_rows)})
        with store.db:
            store.set('weekly_summary:' + end.isoformat(), rows[1:])
            known_rows = store.get('weekly_daily_rows',{})
            # Replace row IDs for this week if the day tables were redesigned.
            known_rows = {id:day for id,day in known_rows.items() if not start.isoformat()<=day<=end.isoformat()}
            store.set('weekly_daily_rows',{**known_rows,**row_ids})
        return complete

    def tick(self,store,now):
        if time.monotonic()<self.retry_after or not self.page.uses_blocks(store):
            return
        try:
            self.ensure_summary_order(store)
        except (RemoteError,ValueError) as exc:
            log.warning('Weekly summary placement delayed: %s',exc)
            self.retry_after = time.monotonic()+300
            return
        closed = latest_closed_week(now)
        morning = now.date()>closed+timedelta(days=1) or now.time()>=day_time(8)
        slot = closed.isoformat()+(' morning' if morning else ' night')
        pending = {day for day in store.get('weekly_pending_weeks',[]) if day<=closed.isoformat()}
        if store.get('weekly_summary_slot')!=slot:
            pending.add(closed.isoformat())
        for day in sorted(pending):
            try:
                complete = self.render(store,datetime.fromisoformat(day).date())
                with store.db:
                    weeks = set(store.get('weekly_pending_weeks',[]))
                    if complete:
                        weeks.discard(day)
                    else:
                        weeks.add(day)
                    store.set('weekly_pending_weeks',sorted(weeks))
                    if day==closed.isoformat():
                        store.set('weekly_summary_slot',slot)
                log.info('Updated weekly summary ending %s.',day)
                if not complete:
                    self.retry_after = time.monotonic()+300
            except (RemoteError,ValueError) as exc:
                log.warning('Weekly summary sync delayed: %s',exc)
                self.retry_after = time.monotonic()+300
                return
