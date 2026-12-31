"""Read and change tracker state without requesting inference."""
import os
import json
from datetime import datetime, timedelta

from .history import restore_change, run_once
from .health import status as health_status
from .meal_days import resolution
from .personal import find, goal_progress
from .spend import openrouter_key_usage
from .clients import RemoteError
from .budget_forecast import forecast
from .notes import format_note


COMMANDS = ('today','week','spend','status','undo','reminders','sync','goals','commitments','money','study','insights')


def render(assistant, command, now, operation_id=None, args=''):
    store=assistant.store
    day=now.date()
    if command=='study':
        from .study import render as render_study
        return render_study(store,args,now,operation_id)
    if command == 'insights':
        from .insights import describe, report
        setting = args.strip().lower()
        if setting in ('pause', 'resume'):
            def set_alerts():
                store.set('insight_alerts', setting == 'resume')
                return 'Insight alerts paused.' if setting == 'pause' else 'Insight alerts enabled.'
            return run_once(store.db, operation_id, {'type': 'insight_alerts', 'setting': setting}, set_alerts)
        if setting:
            return 'Use /insights to see patterns, /insights pause to stop Telegram alerts, or /insights resume to turn them back on.'
        findings = report(store, day)['findings']
        if not findings:
            return 'No consistent pattern with enough recorded data in the last 90 days.'
        details = '\n\n'.join(describe(item) for item in findings[:4])
        return (f"Insights · last 90 completed days\n\n{details}\n\n"
                "Each comparison shows group medians and the number of matched days. Associations only.")
    if command=='money':
        from .money import render as money_summary
        return money_summary(now, os.environ.get('BUDUGU_FOLD_SNAPSHOT'), args, store=store)
    if command=='today':
        key=day.isoformat()
        result=resolution(store,key,key)
        lines=[f'Today, {day:%d %b}',f"Nutrition: {result['status']}",' · '.join(f'{k}: {v}' for k,v in result['slots'].items())]
        labels={row['id']:row['label'] for row in store.trackers()}
        for row in store.entries(key):
            value=json.loads(row['body'])
            if row['kind']=='meal':
                lines.append(f"#{row['id']} {value['name']} · {value['kcal']:g} kcal")
            elif row['kind']=='track':
                lines.append(f"{labels.get(row['tracker_id'],'Tracker')}: {value}")
            elif row['kind']=='note':
                lines.append(format_note(value))
        totals=store.totals(key)
        pending=store.db.execute("SELECT count(*) FROM pending WHERE kind='meal' AND json_extract(body,'$.day')=?",(key,)).fetchone()[0]
        if pending:
            lines.append(f'Awaiting meal confirmation: {pending}')
        total_line=(f"Logged: {totals['kcal']:g} kcal · {totals['protein']:g} g protein · "
                    f"{totals['carbs']:g} g carbs · {totals['fat']:g} g fat")
        if 'fiber' in totals:
            total_line+=f" · {totals['fiber']:g} g fiber"
        lines.append(total_line)
        burn=store.db.execute("SELECT entries.body FROM entries JOIN trackers ON trackers.id=entries.tracker_id WHERE day=? AND trackers.label='Garmin Total Burn (kcal)'",(key,)).fetchone()
        if burn:
            value=json.loads(burn[0])
            lines.append(f"Intake minus recorded burn: {totals['kcal']-value:+g} kcal"+(" (partial day)" if not result['complete'] else ""))
        return '\n'.join(lines)
    if command=='week':
        start=day-timedelta(days=(day.weekday()+1)%7)
        days=[start+timedelta(days=i) for i in range((day-start).days+1)]
        lines=[f'Week {start:%d %b} – {day:%d %b}']
        complete=[d for d in days if resolution(store,d.isoformat())['complete']]
        lines.append(f'Complete nutrition days: {len(complete)}/{len(days)}')
        if complete:
            totals=[store.totals(d.isoformat()) for d in complete]
            lines.append(f"Average logged intake: {sum(t['kcal'] for t in totals)/len(totals):.0f} kcal")
            lines.append(f"Average protein: {sum(t['protein'] for t in totals)/len(totals):.1f} g")
            offsets=[]
            for d,total in zip(complete,totals):
                row=store.db.execute("SELECT entries.body FROM entries JOIN trackers ON trackers.id=entries.tracker_id WHERE day=? AND trackers.label='Garmin Total Burn (kcal)'",(d.isoformat(),)).fetchone()
                if row:
                    offsets.append(total['kcal']-json.loads(row[0]))
            if offsets:
                lines.append(f"Confirmed deficit days: {sum(value<0 for value in offsets)}/{len(offsets)} · net offset {sum(offsets):+g} kcal")
        steps=hits=0
        for d in days:
            key=d.isoformat()
            row=store.db.execute("SELECT entries.body FROM entries JOIN trackers ON trackers.id=entries.tracker_id WHERE day=? AND trackers.label='Garmin Steps'",(key,)).fetchone()
            goal=store.get('garmin_step_goal:'+key)
            if row and goal is not None:
                steps+=1
                hits+=json.loads(row[0])>=goal
        if steps:
            lines.append(f"Step goal: {hits}/{steps} measured days")
        for d in days:
            key=d.isoformat()
            total=store.totals(key)
            lines.append(f"{d:%a %d}: {total['kcal']:g} kcal · {resolution(store,key,day.isoformat())['status']}")
        return '\n'.join(lines)
    if command=='spend':
        model=assistant.model
        month=now.strftime('%Y-%m')
        used=model.used(month)/1_000_000
        cap=getattr(model,'limit',8_000_000)/1_000_000
        lines=[f'Local relay ({month}): ${used:.4f} / ${cap:g}',f'Local remaining: ${max(0,cap-used):.4f}']
        projected=forecast(model,now)['projected']
        if projected is not None:
            lines.append(f'Projected local month: ${projected:.2f}')
        try:
            upstream=openrouter_key_usage(model.key)
            lines.extend([f"OpenRouter today (UTC): ${upstream['usage_daily']:.4f}",
                          f"OpenRouter month (UTC): ${upstream['usage_monthly']:.4f}"])
            if upstream['limit_remaining'] is not None:
                lines.append(f"Provider key remaining: ${upstream['limit_remaining']:.4f}")
        except RemoteError:
            lines.append('Provider spend is temporarily unavailable.')
        return '\n'.join(lines)
    if command=='status':
        result=health_status(store,now,os.environ.get('BUDUGU_BACKUP_STATUS'))
        lines=['Budugu worker responding.']
        lines.extend(f"{name.replace('_',' ')}: {count}" for name,count in result['queues'].items())
        if result['backup']:
            lines.append('Last encrypted backup: '+('OK' if result['backup'].get('local_ok') else 'needs attention'))
            if result['backup'].get('checked_utc'):
                lines.append(f"Backup checked (UTC): {result['backup']['checked_utc']}")
            if result['backup'].get('offsite_verified_utc'):
                lines.append(f"Encrypted Drive transfer verified (UTC): {result['backup']['offsite_verified_utc']}")
        lines.extend(f"{item['name']}: {item['detail']}" for item in result['incidents'])
        return '\n'.join(lines)
    if command=='undo':
        result=run_once(store.db,operation_id,{'type':'undo_change'},lambda:restore_change(store))
        return f"Restored {result['entity']} record {result['entity_key']}."
    if command=='reminders':
        rows=store.db.execute('SELECT * FROM reminders ORDER BY due LIMIT 100')
        lines=[f"#{row['id']} · {datetime.fromtimestamp(row['due'],now.tzinfo):%d %b %H:%M} · {row['title']}" for row in rows]
        lines.extend(f"{slot.capitalize()} check-in · {at} local" for slot,at in store.get('meal_checkin_schedule',{}).items())
        lines.extend(f"{item['title']} · conditional at {item['body']['schedule']['time']} local" for item in find(store,'automation','active',limit=100))
        return '\n'.join(lines) or 'No scheduled reminders.'
    if command=='sync':
        # The loop retries all pending days/months, including historical days.
        if not store.get('page_dirty_days',[]) and not store.get('garmin_page_days',[]):
            store.touch(day.isoformat())
        if store.get('garmin_first_day'):
            store.set('garmin_refresh_pending',True)
        if getattr(assistant,'retry_sync',None):
            assistant.retry_sync()
        return 'Tracker synchronization queued. Use /status to check pending items.'
    if command=='goals':
        rows=find(store,'goal','active',limit=100)
        lines=[]
        for item in rows:
            progress=goal_progress(store,item,now)
            value=progress['value'] if progress['value'] is not None else 'No data'
            target=f" / {progress['target']} {progress['unit']}" if progress['target'] is not None else ""
            coverage=f" ({progress['available']}/{progress['expected']} measured days)" if progress['available'] is not None else ""
            lines.append(f"{item['title']}: {value}{target}{coverage}")
        return '\n'.join(lines) or 'No active personal goals.'
    if command=='commitments':
        return '\n'.join(f"{item['title']} · {item['body'].get('deadline','No deadline')}" for item in find(store,'commitment','open',limit=100)) or 'No outstanding commitments.'
    raise ValueError('Unknown deterministic command.')
