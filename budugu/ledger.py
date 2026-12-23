import json
from datetime import date, datetime, timedelta

from .app import day_key, short
from .notion_blocks import page_blocks
from .workbook_layout import workbook_layout


def read_entries(assistant, start, end, now):
    start_day = date.fromisoformat(start or now.date().isoformat())
    end_day = date.fromisoformat(end or start_day.isoformat())
    if not 0 <= (end_day-start_day).days < 31:
        raise ValueError('Choose up to 31 consecutive dates.')
    tracker_names = {row['id']: row['label'] for row in assistant.store.trackers()}
    daily = []
    for offset in range((end_day-start_day).days+1):
        day = (start_day+timedelta(days=offset)).isoformat()
        entries = []
        for row in assistant.store.entries(day):
            entries.append({'id':row['id'],'kind':row['kind'],'value':json.loads(row['body']),
                            'tracker':tracker_names.get(row['tracker_id'])})
        drafts = assistant.db.execute('''SELECT id,body FROM pending WHERE kind='meal'
            AND created >= datetime('now','-7 days') AND json_extract(body,'$.day')=?
            ORDER BY id DESC LIMIT 5''',(day,))
        pending = []
        for row in drafts:
            meal = json.loads(row['body'])
            pending.append({'draft_id':row['id'],'name':meal['name'],'kcal':meal['kcal']})
        daily.append({'day':day,'entries':entries,'meal_totals':assistant.store.totals(day),
                      'meal_drafts':pending})
    return {'time_zone':str(now.tzinfo),'days':daily}


def read_settings(assistant, now):
    rows = assistant.db.execute('SELECT * FROM reminders ORDER BY due LIMIT 100')
    reminders = [{**dict(row), 'due':datetime.fromtimestamp(row['due'],now.tzinfo).isoformat()}
                 for row in rows]
    memories = dict(assistant.db.execute('SELECT key,value FROM memory ORDER BY key LIMIT 100'))
    window = assistant.store.get('random_window',['12:00','19:00'])
    return {'local_now':now.isoformat(),'sheet_url':assistant.tracker_url,
            'tracker_url':assistant.tracker_url,'tracker_backend':assistant.tracker_backend,
            'legacy_sheet_url':f'https://docs.google.com/spreadsheets/d/{assistant.spreadsheet_id}/edit' if assistant.spreadsheet_id else None,
            'notion_layout':assistant.store.get('notion_tracker',{}).get('layout'),
            'trackers':[dict(row) for row in assistant.store.trackers()],'memory':memories,'reminders':reminders,
            'meal_logging':assistant.store.get('meal_logging','auto'),'last_checkin':assistant.store.get('last_checkin'),
            'checkins':{'enabled':assistant.store.get('checkins_enabled',True),'random_window':window,
                        'evening':assistant.store.get('evening','21:00')}}


def delete_entry(store, entry_id):
    row = store.db.execute('SELECT * FROM entries WHERE id=?',(entry_id,)).fetchone()
    if not row:
        raise ValueError('That entry was already removed or could not be found.')
    store.db.execute('INSERT INTO ledger_trash(entry_id,day,kind,tracker_id,body) VALUES (?,?,?,?,?)',
                     tuple(row))
    store.db.execute('DELETE FROM entries WHERE id=?',(entry_id,))
    store.touch(row['day'])
    return {'deleted_entry_id':entry_id,'day':row['day'],'label':entry_label(row)}


def restore_entry(store, entry_id):
    row = store.db.execute('SELECT * FROM ledger_trash WHERE entry_id=?',(entry_id,)).fetchone()
    if not row:
        raise ValueError('No deleted entry was found with that ID.')
    if store.db.execute('SELECT 1 FROM entries WHERE day=? AND tracker_id=?',
                        (row['day'],row['tracker_id'])).fetchone():
        raise ValueError('A newer value already fills that tracker on this date.')
    store.db.execute('INSERT INTO entries(id,day,kind,tracker_id,body) VALUES (?,?,?,?,?)',tuple(row))
    store.db.execute('DELETE FROM ledger_trash WHERE entry_id=?',(entry_id,))
    store.touch(row['day'])
    return {'restored_entry_id':entry_id,'day':row['day'],'label':entry_label(row)}


def move_entry(store, entry_id, day):
    day = day_key(day)
    row = store.db.execute('SELECT * FROM entries WHERE id=?',(entry_id,)).fetchone()
    if not row:
        raise ValueError('That entry could not be found.')
    previous = row['day']
    if previous!=day:
        if row['tracker_id'] is not None and store.db.execute(
            'SELECT 1 FROM entries WHERE day=? AND tracker_id=?',(day,row['tracker_id'])
        ).fetchone():
            raise ValueError('This tracker already has a value on the destination date.')
        store.db.execute('UPDATE entries SET day=? WHERE id=?',(day,entry_id))
        store.touch(previous)
        store.touch(day)
    return {'moved_entry_id':entry_id,'previous_day':previous,'day':day,'label':entry_label(row)}


def entry_label(row):
    value = json.loads(row['body'])
    return value['name'] if row['kind']=='meal' else str(value)


def run_action(assistant, operation, now):
    kind = operation['type']
    if kind in ('meal','track','note','move_entry') and 'date' in operation:
        if 'day' in operation and operation['day']!=operation['date']:
            raise ValueError('The day and date disagree. Supply the intended YYYY-MM-DD day.')
        operation = {**operation,'day':operation['date']}
    if kind=='move_entry':
        return move_entry(assistant.store,int(operation['entry_id']),operation['day'])
    if kind in ('delete_entry','restore_entry'):
        entry_id = int(operation['entry_id'])
        handler = delete_entry if kind=='delete_entry' else restore_entry
        return handler(assistant.store,entry_id)
    if kind=='update_note':
        entry_id = int(operation['entry_id'])
        row = assistant.db.execute("SELECT day FROM entries WHERE id=? AND kind='note'",(entry_id,)).fetchone()
        if not row:
            raise ValueError('That note was not found.')
        assistant.db.execute('UPDATE entries SET body=? WHERE id=?',
                             (json.dumps(short(operation['value'])),entry_id))
        assistant.store.touch(row['day'])
        return {'updated_entry_id':entry_id,'day':row['day']}
    if kind not in {'meal','track','note','layout','reminder','cancel','memory','forget',
                    'meal_logging','checkins','apply','drop','undo_memory'}:
        raise ValueError('Unsupported tracker action.')
    cursor = assistant.db.execute('SELECT COALESCE(MAX(id),0) FROM outbox').fetchone()[0]
    if kind in ('apply','drop'):
        assistant.callback(f"{kind}:{int(operation['draft_id'])}",now)
    elif kind=='undo_memory':
        assistant.undo()
    else:
        assistant.action(operation,now,None,None)
    rows = list(assistant.db.execute('SELECT body,markup FROM outbox WHERE id>? ORDER BY id',(cursor,)))
    assistant.db.execute('DELETE FROM outbox WHERE id>?',(cursor,))
    return {'messages':[dict(row) for row in rows]}


def dispatch(assistant, request, now, workbook=None, notion=None):
    method = request['method']
    if method=='refresh_garmin':
        return {'message':assistant.refresh_garmin(now)}
    if method=='read_entries':
        return read_entries(assistant,request.get('start'),request.get('end'),now)
    if method=='read_settings':
        return read_settings(assistant,now)
    if method=='list_deleted':
        rows = assistant.db.execute('SELECT * FROM ledger_trash ORDER BY entry_id DESC LIMIT 30')
        return [{'entry_id':r['entry_id'],'day':r['day'],'label':entry_label(r)} for r in rows]
    if method=='apply_action':
        return run_action(assistant,request['action'],now)
    if method in ('notion_layout','notion_records','notion_page_blocks'):
        if notion is None:
            raise ValueError('Notion is not configured for this tracker.')
        if method=='notion_layout':
            return notion.layout(assistant.store,request)
        if method=='notion_page_blocks':
            result = page_blocks(notion,request,assistant.store)
            if request['operation']!='list' and assistant.store.get('garmin_first_day'):
                assistant.store.set('garmin_refresh_pending',True)
                day = assistant.store.get('weekly_daily_rows',{}).get(result.get('id'))
                if day:
                    assistant.store.touch_week(day)
            return result
        return notion.records(assistant.store,request['dataset'],request.get('start') or now.date().isoformat(),
                              request.get('end') or '')
    if method in ('inspect_workbook','repair_workbook','workbook_layout'):
        if workbook is None:
            raise ValueError('The live workbook is unavailable in this session.')
        if method=='workbook_layout':
            if notion is not None:
                raise ValueError('The active tracker uses Notion. Use notion_layout to manage its database views.')
            return workbook_layout(assistant,workbook,request,now)
        month = request.get('month') or now.strftime('%Y-%m')
        first = request['first_row']
        last = request['last_row']
        if method=='inspect_workbook':
            return workbook.inspect(month,first,last,request.get('first_column','A'),request.get('last_column','Z'))
        return workbook.repair(assistant.store,month,first,last,request.get('clear_repetitions') is True)
    raise ValueError('Unknown tracker tool.')
