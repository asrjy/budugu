import calendar
import json
import re
from datetime import date

from .clients import RemoteError
from .notes import format_note


DEFAULT = {'style':'compact'}
FIELDS = {'kcal':'Calories','protein':'Protein (g)','carbs':'Carbs (g)',
          'fat':'Fat (g)','price_inr':'Price (₹)'}
GOALS = {'start_weight':'Starting weight (kg)','goal_weight':'Goal weight (kg)',
         'calories':'Calories per day','protein':'Protein per day (g)'}
THEMES = ('green','blue','purple','slate')
SETTING = 'workbook_layout'
MONTH = re.compile(r'\d{4}-(0[1-9]|1[0-2])')


def validate(layout):
    if not isinstance(layout,dict) or layout.get('style') not in ('compact','daily_columns'):
        raise ValueError('Choose the compact or daily_columns style.')
    if layout['style']=='compact':
        if set(layout)!= {'style'}:
            raise ValueError('The compact style uses its original columns and colors.')
        return DEFAULT.copy()
    if layout.keys()-{'style','title','columns','theme','goals'}:
        raise ValueError('Use only style, title, columns, theme, and goals.')
    title = layout.get('title','Nutrition tracker')
    theme = layout.get('theme','green')
    columns = layout.get('columns',list(FIELDS))
    goals = layout.get('goals',{})
    if not isinstance(title,str) or not title.strip() or len(title)>65 or '\n' in title:
        raise ValueError('Use a single title of up to 65 characters.')
    if theme not in THEMES:
        raise ValueError('Choose green, blue, purple, or slate.')
    if not isinstance(columns,list) or not columns or any(
        not isinstance(key,str) or key not in FIELDS for key in columns
    ) or len(set(columns))!=len(columns):
        raise ValueError('Choose distinct columns from kcal, protein, carbs, fat, and price_inr.')
    if not isinstance(goals,dict) or goals.keys()-GOALS.keys():
        raise ValueError('Goals can include start_weight, goal_weight, calories, and protein.')
    for key,value in goals.items():
        maximum = 10000 if key=='calories' else 700
        if type(value) not in (int,float) or not 0<value<=maximum:
            raise ValueError(f'Use a positive number for {key}.')
    return {'style':'daily_columns','title':title.strip(),'columns':columns,'theme':theme,'goals':goals}


def width_for(month,layout):
    if layout['style']=='compact':
        return 6
    year,number = map(int,month.split('-'))
    return 2+calendar.monthrange(year,number)[1]*(1+len(layout['columns']))


def daily_blocks(store, month, layout):
    year,number = map(int,month.split('-'))
    columns,goals = layout['columns'],layout['goals']
    width = len(columns)+1
    active = {row['id']:row['label'] for row in store.trackers()}
    archived = {row['id']:row['label'] for row in store.db.execute('SELECT id,label FROM trackers WHERE active=0')}
    dashboard = [['Goal','Value']]
    dashboard.extend([label,goals[key]] for key,label in GOALS.items() if key in goals)
    days = []
    for n in range(1,calendar.monthrange(year,number)[1]+1):
        day = date(year,number,n)
        meals,tracked,notes = [],{},[]
        for row in store.entries(day.isoformat()):
            value = json.loads(row['body'])
            if row['kind']=='meal':
                meals.append(value)
            elif row['kind']=='track':
                tracked[row['tracker_id']] = value
            elif row['kind']=='note':
                notes.append(['Note',format_note(value)])
        totals = store.totals(day.isoformat()) if meals else {}
        prices = [meal['price_inr'] for meal in meals if meal.get('price_inr') is not None]
        if prices:
            total = round(sum(prices),2)
            approximate = any(meal.get('price_estimated') for meal in meals)
            if approximate or len(prices)!=len(meals):
                total = f'{"~" if approximate else ""}₹{total:g}'
                if len(prices)!=len(meals):
                    total += ' known'
            totals['price_inr'] = total
        remaining = {
            key:round(goals[goal]-totals[key],1) for key,goal in (('kcal','calories'),('protein','protein'))
            if key in totals and goal in goals
        }
        block = [[day.strftime('%a, %d %b')],['Food',*(FIELDS[key] for key in columns)],
                 ['Daily total',*(totals.get(key) for key in columns)],
                 ['Remaining',*(remaining.get(key) for key in columns)]]
        for meal in meals:
            price = meal.get('price_inr')
            if price is not None and meal.get('price_estimated'):
                price = f'~₹{price:g}'
            block.append([meal['name'],*(price if key=='price_inr' else meal.get(key) for key in columns)])
        block.extend([label,tracked.get(key)] for key,label in active.items())
        block.extend([archived[key]+' (archived)',value] for key,value in tracked.items() if key in archived)
        block.extend(notes)
        days.append(block)
    return dashboard,days,width


def daily_rows(store, month, layout):
    dashboard,days,width = daily_blocks(store,month,layout)
    height = max(len(dashboard)+1,*(len(block) for block in days))
    rows = []
    for index in range(height):
        if index==0:
            left = [layout['title'],date.fromisoformat(month+'-01').strftime('%B %Y')]
        else:
            left = dashboard[index-1] if index<=len(dashboard) else [None]*2
        row = list(left)
        for block in days:
            cells = block[index] if index<len(block) else []
            row.extend(cells+[None]*(width-len(cells)))
        style = 'title' if index==0 else 'columns' if index==1 else 'day' if index==2 else 'body'
        rows.append((style,row))
    return rows


def affected_months(store, fallback):
    months = set(store.get('months',[]))
    months.update(row[0] for row in store.db.execute('SELECT month FROM dirty_months'))
    months.update(row[0] for row in store.db.execute('SELECT DISTINCT substr(day,1,7) FROM entries'))
    months.add(fallback)
    return sorted(months)


def workbook_layout(assistant, workbook, request, now):
    store = assistant.store
    active = store.get(SETTING,DEFAULT)
    today = now.strftime('%Y-%m')
    operation = request['operation']
    if operation=='show':
        pending = list(r[0] for r in store.db.execute('SELECT month FROM dirty_months ORDER BY month'))
        return {'layout':active,'previous_layout':store.get('previous_workbook_layout'),
                'months_waiting_to_sync':pending}
    if operation=='preview':
        proposed = validate(request.get('layout'))
        month = request.get('month') or today
        if not isinstance(month,str) or not MONTH.fullmatch(month):
            raise ValueError('Use a preview month in YYYY-MM format.')
        months = affected_months(store,today)
        if proposed==active:
            return {'layout':active,'message':'This is already the active workbook layout.'}
        conflicts = workbook.layout_conflicts(months,proposed)
        if conflicts:
            return {'conflicts':conflicts,'message':'The layout would overlap cells outside the managed columns.'}
        if proposed['style']=='daily_columns':
            dashboard,days,_ = daily_blocks(store,month,proposed)
            days = sorted(days,key=lambda rows: -len(rows))[:2]
            sample = {'goals':dashboard[1:],'days':[block[:11] for block in days]}
        else:
            from .sheets import month_rows
            sample = {'rows':[values for _,values in month_rows(store,month,proposed)[:14]]}
        store.db.execute("DELETE FROM pending WHERE kind='workbook_layout'")
        draft = store.pending('workbook_layout',{'before':active,'after':proposed})
        return {'draft_id':draft,'preview_month':month,'layout':proposed,'sample':sample,'affected_months':months,
                'message':'Preview only. Ask the owner to approve this draft before applying.'}
    if operation not in ('apply','discard'):
        raise ValueError('Choose show, preview, apply, or discard.')
    draft = store.db.execute("""SELECT body FROM pending WHERE kind='workbook_layout' AND id=?
        AND created>=datetime('now','-7 days')""",(request.get('draft_id'),)).fetchone()
    if not draft:
        raise ValueError('That layout preview expired or was superseded. Request a new preview.')
    if operation=='discard':
        store.db.execute('DELETE FROM pending WHERE id=?',(request['draft_id'],))
        return {'message':'Layout preview discarded.'}
    change = json.loads(draft['body'])
    if change['before']!=active:
        raise ValueError('The workbook layout changed. Request a new preview.')
    months = affected_months(store,today)
    if conflicts := workbook.layout_conflicts(months,change['after']):
        raise RemoteError(f'The redesign overlaps existing cells on {", ".join(conflicts)}. Move those cells and re-preview.')
    store.set('previous_workbook_layout',active)
    store.set(SETTING,change['after'])
    store.db.execute('DELETE FROM pending WHERE id=?',(request['draft_id'],))
    for month in months:
        store.touch(month)
    return {'layout':change['after'],'months_queued':months,'message':'Layout saved. The month tabs are queued to refresh.'}
