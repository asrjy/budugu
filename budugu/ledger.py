import json
from datetime import date, datetime, timedelta

from .app import day_key, short
from .history import read_history, restore_change, run_once
from .meal_days import MEAL_DESCRIPTION_LIMITS, resolution, set_skipped
from .notes import format_note
from .nutrition import NUTRIENTS, meal_from_references
from .nutrition_cache import reference as cached_nutrition_reference
from .projection import conflicts, restore_projection
from . import deniki, deniki_review, personal, learning
from .trends import compare as compare_trends
from .recovery import read as read_recovery
from .commands import render as render_command
from .health import status as health_status, record as health_record
import os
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
            value = json.loads(row['body'])
            entries.append({'id':row['id'],'kind':row['kind'],'value':format_note(value) if row['kind']=='note' else value,
                            'tracker':tracker_names.get(row['tracker_id'])})
        drafts = assistant.db.execute('''SELECT id,body FROM pending WHERE kind='meal'
            AND created >= datetime('now','-7 days') AND json_extract(body,'$.day')=?
            ORDER BY id DESC LIMIT 5''',(day,))
        pending = []
        for row in drafts:
            meal = json.loads(row['body'])
            pending.append({'draft_id':row['id'],'name':meal['name'],'kcal':meal['kcal'],
                            **{key: meal[key] for key in MEAL_DESCRIPTION_LIMITS if meal.get(key)}})
        daily.append({'day':day,'entries':entries,'meal_totals':assistant.store.totals(day),
                      'meal_drafts':pending,'nutrition_status':resolution(assistant.store,day,now.date().isoformat())})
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
            'learned_preferences':personal.find(assistant.store,'preference','active',limit=50),
            'meal_checkin_schedule':assistant.store.get('meal_checkin_schedule',{}),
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


def run_action(assistant, operation, now, *, nutrition_cache_path=None):
    kind = operation['type']
    if kind in ('meal','track','note','move_entry') and 'date' in operation:
        if 'day' in operation and operation['day']!=operation['date']:
            raise ValueError('The day and date disagree. Supply the intended YYYY-MM-DD day.')
        operation = {**operation,'day':operation['date']}
    if kind=='learn_preference':
        evidence_id=assistant.db.execute('SELECT operation_key FROM change_context WHERE id=1').fetchone()[0]
        return learning.preference(assistant.store,operation,now,operation.get('evidence_id') or evidence_id)
    if kind=='observe_workflow':
        evidence_id=assistant.db.execute('SELECT operation_key FROM change_context WHERE id=1').fetchone()[0]
        return learning.observe_workflow(assistant.store,operation,now,operation.get('evidence_id') or evidence_id)
    if kind=='forget_learning':
        return learning.forget(assistant.store,operation['id'],now)
    if kind=='validate_workflow':
        return learning.validate_workflow(assistant.store,operation['id'],now)
    if kind=='execute_workflow':
        return learning.execute(assistant,operation['id'],operation.get('inputs',{}),now)
    if kind=='record_failure':
        return learning.failure(assistant.store,operation,now)
    if kind=='record_save':
        return personal.save(assistant.store,operation['kind'],operation['title'],operation['body'],now,operation.get('id'),operation.get('status'))
    if kind=='record_transition':
        return personal.transition(assistant.store,operation['id'],operation['status'],now,operation.get('confirmed') is True)
    if kind=='record_delete':
        return personal.remove(assistant.store,operation['id'])
    if kind=='meal_checkin_schedule':
        from datetime import time
        schedule=operation['schedule']
        if not isinstance(schedule,dict) or any(slot not in ('breakfast','lunch','dinner') for slot in schedule):
            raise ValueError('Choose valid meal slots and times.')
        for at in schedule.values():
            if time.fromisoformat(at).tzinfo is not None:
                raise ValueError('Use local schedule times.')
        assistant.store.set('meal_checkin_schedule',schedule)
        return {'schedule':schedule}
    if kind=='meal_skip':
        return set_skipped(assistant.store,day_key(operation.get('day',now.date().isoformat())),
                           operation['slot'],operation.get('skipped',True) is True)
    if kind=='restore_projection':
        return restore_projection(assistant.store,day_key(operation['day']),operation['component'])
    if kind=='undo_change':
        return restore_change(assistant.store,operation.get('history_id'),operation.get('expected_latest_id'))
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
                             (json.dumps(format_note(short(operation['value']))),entry_id))
        assistant.store.touch(row['day'])
        return {'updated_entry_id':entry_id,'day':row['day']}
    if kind not in {'meal','track','note','layout','reminder','cancel','memory','forget',
                    'meal_logging','checkins','apply','drop','undo_memory'}:
        raise ValueError('Unsupported tracker action.')
    sourced = kind=='meal' and 'items' in operation
    if sourced:
        if operation.keys() & {*NUTRIENTS,'fiber','sources','ingredients','food_version_id'}:
            raise ValueError('Supply source-backed items or manual nutrition fields, one at a time.')
        calculation = meal_from_references(operation['items'],
                                           lambda identity: personal.get(assistant.store,identity),
                                           lambda source: cached_nutrition_reference(nutrition_cache_path,source))
        operation = {**operation,**calculation,'confidence':operation.get('confidence')}
    cursor = assistant.db.execute('SELECT COALESCE(MAX(id),0) FROM outbox').fetchone()[0]
    if kind in ('apply','drop'):
        assistant.callback(f"{kind}:{int(operation['draft_id'])}",now)
    elif kind=='undo_memory':
        assistant.undo()
    else:
        assistant.action(operation,now,None,None,nutrition_from_sources=sourced)
    rows = list(assistant.db.execute('SELECT body,markup FROM outbox WHERE id>? ORDER BY id',(cursor,)))
    assistant.db.execute('DELETE FROM outbox WHERE id>?',(cursor,))
    result = {'messages':[dict(row) for row in rows]}
    if sourced:
        result['sources'] = calculation['sources']
    return result


def dispatch(assistant, request, now, workbook=None, notion=None, *, nutrition_cache_path=None):
    method = request['method']
    if method=='mealify':
        handled = assistant.mealify.handle(request['update'],now)
        return {'handled':handled,'waiting':assistant.mealify.waiting}
    if method=='dashboard':
        from .miniapp_data import dispatch_dashboard
        return dispatch_dashboard(assistant,request,now)
    if method=='study_card':
        from .study import card_change, request as study_request
        if request['action']=='search':
            return study_request('search',request.get('fields',{}))
        return card_change(assistant.store,request['action'],request.get('fields',{}),
                           request.get('operation_id'),request.get('explicit') is True)
    if method=='command':
        return {'message':render_command(assistant,request['command'],now,request.get('operation_id'),request.get('args',''))}
    if method=='deniki_options':
        return deniki.options(assistant.db)
    if method=='deniki_read':
        return deniki.read_expenses(assistant.db,request.get('start'),request.get('end'),now)
    if method=='deniki_log_expense':
        action = deniki_review.owner_choices(request['expense'],request.get('owner_text'))
        return run_once(assistant.db,request.get('operation_id'),{'type':method,**action},
                        lambda: deniki_review.capture(assistant.store,action,now))
    if method=='deniki_callback':
        return deniki_review.callback(assistant.store,request['data'],now,request.get('message_id'))
    if method=='deniki_category_reply':
        return deniki_review.category_reply(assistant.store,request['message_id'],request['text'],now)
    if method=='refresh_garmin':
        return {'message':assistant.refresh_garmin(now)}
    if method=='read_entries':
        return read_entries(assistant,request.get('start'),request.get('end'),now)
    if method=='read_settings':
        return read_settings(assistant,now)
    if method=='list_deleted':
        rows = assistant.db.execute('SELECT * FROM ledger_trash ORDER BY entry_id DESC LIMIT 30')
        return [{'entry_id':r['entry_id'],'day':r['day'],'label':entry_label(r)} for r in rows]
    if method=='refresh_recovery':
        if not getattr(assistant,'recovery_refresh',None):
            raise ValueError('Garmin recovery import is unavailable.')
        assistant.recovery_refresh(now)
        return {'message':'Garmin recovery refresh attempted. Read recovery readings for available data.'}
    if method=='recovery_readings':
        return read_recovery(assistant.store,day_key(request['start']),day_key(request['end']))
    if method=='trend_analysis':
        return compare_trends(assistant.store,request['start'],request['end'],request.get('metrics'))
    if method=='record_search':
        return personal.find(assistant.store,request.get('kind') or None,request.get('status') or None,request.get('query',''),request.get('limit',30))
    if method=='goal_progress':
        return [personal.goal_progress(assistant.store,item,now) for item in personal.find(assistant.store,'goal','active',limit=100)]
    if method=='food_estimate':
        return personal.food_estimate(assistant.store,request['id'],request['amount'],request['unit'])
    if method=='health_status':
        return health_status(assistant.store,now,os.environ.get('BUDUGU_BACKUP_STATUS'))
    if method=='health_report':
        health_record(assistant.store,short(request['name'],100),request['healthy'] is True,short(request['detail'],300),critical=request.get('critical') is True)
        return {'recorded':True}
    if method=='projection_conflicts':
        return conflicts(assistant.store)
    if method=='read_history':
        return read_history(assistant.store,request.get('limit',20),request.get('entity'),request.get('key'))
    if method=='apply_action':
        return run_once(assistant.db,request.get('operation_id'),request['action'],
                        lambda: run_action(assistant,request['action'],now,nutrition_cache_path=nutrition_cache_path))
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
