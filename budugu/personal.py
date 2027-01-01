"""Persistent commitments, knowledge, goals, recipes and approved rules."""
from __future__ import annotations

import json
import math
import re
import uuid
from datetime import date, datetime, time, timedelta

from .meal_days import resolution
from .nutrition import NUTRIENTS, reference_totals, unit_ratio


KINDS = {'commitment','knowledge','goal','automation','food','preference','workflow','failure'}
STATUSES = {'open','active','paused','completed','archived','draft'}
METRICS = {'calories','protein','fiber','steps','workout_days','mobility_days','completed_meals','open_commitments','sleep_minutes','sleep_score','hrv','resting_hr'}
OPERATORS = {'lt':lambda a,b:a<b,'lte':lambda a,b:a<=b,'gt':lambda a,b:a>b,
             'gte':lambda a,b:a>=b,'eq':lambda a,b:a==b}


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS personal_records (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
            status TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS personal_kind_status ON personal_records(kind,status,updated);
        CREATE TABLE IF NOT EXISTS personal_runs (
            record_id TEXT NOT NULL, occurrence TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY(record_id,occurrence)
        );
    """)


def text(value, maximum=500):
    if not isinstance(value,str) or not value.strip() or len(value)>maximum:
        raise ValueError(f'Supply nonempty text of at most {maximum} characters.')
    return value.strip()


def number(value, *, positive=False):
    if type(value) not in (int,float) or not math.isfinite(value) or (positive and value<=0):
        raise ValueError('Supply a valid numeric value.')
    return value


def as_record(row):
    return {**dict(row),'body':json.loads(row['body'])}


def get(store, identity):
    row = store.db.execute('SELECT * FROM personal_records WHERE id=?',(identity,)).fetchone()
    if not row:
        raise ValueError('That saved record does not exist.')
    return as_record(row)


def find(store, kind=None, status=None, query='', limit=30):
    if kind and kind not in KINDS:
        raise ValueError('Unknown personal record type.')
    rows = store.db.execute("""SELECT * FROM personal_records
        WHERE (? IS NULL OR kind=?) AND (? IS NULL OR status=?)
        AND (? IS NOT NULL OR status<>'archived')
        ORDER BY updated DESC,id DESC""",(kind,kind,status,status,status))
    terms = [term.casefold() for term in re.findall(r'\S+',query)[:12]]
    if limit is not None:
        limit = min(max(int(limit), 1), 100)
    result = []
    superseded=set()
    if kind=='food' and status in (None,'active'):
        superseded={record[0] for record in store.db.execute(
            "SELECT json_extract(body,'$.supersedes') FROM personal_records WHERE kind='food' AND status='active' AND json_extract(body,'$.supersedes') IS NOT NULL")}
    for row in rows:
        if row['id'] in superseded:
            continue
        if all(term in (row['title']+' '+row['body']).casefold() for term in terms):
            result.append(as_record(row))
            if limit is not None and len(result) >= limit:
                break
    return result


def validate_date(value):
    if value:
        try:
            datetime.fromisoformat(value)
        except (ValueError,TypeError) as exc:
            raise ValueError('Use an exact local date or ISO date and time.') from exc


def validate_rule(body):
    condition = body.get('condition')
    schedule = body.get('schedule')
    action = body.get('action')
    if not all(isinstance(value,dict) for value in (condition,schedule,action)):
        raise ValueError('Supply a condition, schedule and approved action.')
    if condition.get('metric') not in METRICS or condition.get('operator') not in OPERATORS:
        raise ValueError('Use a supported metric and comparison operator.')
    number(condition.get('target'))
    if condition.get('period','day') not in ('day','week','month','previous_week','previous_month'):
        raise ValueError('Choose a daily, weekly or monthly period.')
    try:
        at = time.fromisoformat(schedule['time'])
        if at.tzinfo is not None:
            raise ValueError()
    except (ValueError,TypeError,KeyError) as exc:
        raise ValueError('Specify a local schedule time as HH:MM.') from exc
    days = schedule.get('weekdays',list(range(7)))
    if not isinstance(days,list) or not days or any(type(day) is not int or not 0<=day<=6 for day in days):
        raise ValueError('Weekdays must be integers 0 (Monday) to 6 (Sunday).')
    if action.get('type')=='notify':
        text(action.get('message'),700)
    elif action.get('type')=='log_note':
        text(action.get('message'),500)
    else:
        raise ValueError('Supported automatic actions are notify and log_note.')


def validate(kind, body):
    if not isinstance(body,dict) or len(json.dumps(body,allow_nan=False))>50_000:
        raise ValueError('Supply a reasonably sized structured record.')
    if kind=='commitment':
        for name in ('deadline','next_review'):
            validate_date(body.get(name))
    elif kind=='goal':
        metric = body.get('metric','custom')
        if metric not in METRICS|{'custom','qualitative'}:
            raise ValueError('Unknown goal measurement.')
        if metric!='qualitative':
            number(body.get('target'),positive=True)
        if body.get('period','week') not in ('day','week','month','previous_week','previous_month'):
            raise ValueError('Choose a valid goal period.')
        if 'progress' in body:
            number(body['progress'])
        validate_date(body.get('next_review'))
    elif kind=='automation':
        validate_rule(body)
    elif kind=='food':
        number(body.get('amount'),positive=True)
        text(body.get('unit'),20)
        for field in (*NUTRIENTS,'fiber'):
            if field=='fiber' and body.get(field) is None:
                continue
            if number(body.get(field))<0:
                raise ValueError('Nutrient values cannot be negative.')
    elif kind=='knowledge':
        if not any(body.get(name) for name in ('text','url','attachment','summary')):
            raise ValueError('Supply knowledge content or a source reference.')
    elif kind=='preference':
        text(body.get('value'),2000)
        text(body.get('evidence'),6000)
        if body.get('certainty') not in ('explicit','inferred'):
            raise ValueError('State whether the preference is explicit or inferred.')


def save(store, kind, title, body, now, identity=None, status=None):
    if kind not in KINDS:
        raise ValueError('Unknown personal record type.')
    if not isinstance(body,dict):
        raise ValueError('Supply a reasonably sized structured record.')
    title = text(title,240)
    prior = get(store,identity) if identity else None
    if prior and prior['kind']!=kind:
        raise ValueError('A record type cannot be changed.')
    if prior and kind=='food':
        # Food references are immutable. Preserve historical meal provenance.
        previous = prior['body']
        amount = body.get('amount',previous['amount'])
        unit = text(body.get('unit',previous['unit']),20)
        if amount!=previous['amount'] or unit.casefold()!=previous['unit'].strip().casefold():
            if not all(field in body for field in NUTRIENTS):
                raise ValueError('Supply the calories and all three macros for a changed serving basis.')
            body = {'fiber':None,**body}
        body = {**previous,**body,'supersedes':prior['id']}
        prior = None
        identity = None
    if prior:
        body = {**prior['body'],**body}
    validate(kind,body)
    status = status or (prior['status'] if prior else 'draft' if kind in ('automation','workflow') else 'open' if kind=='commitment' else 'active')
    if status not in STATUSES:
        raise ValueError('Unknown record status.')
    if kind=='automation':
        if not prior or body!=prior['body']:
            status = 'draft'
        elif status=='active' and prior['status']!='active':
            raise ValueError('Approve the reviewed automation before enabling it.')
    if kind=='workflow' and (not prior or body!=prior['body']):
        status = 'draft'
    identity = identity or uuid.uuid4().hex
    created = prior['created'] if prior else now.isoformat()
    store.db.execute("""INSERT INTO personal_records(id,kind,title,body,status,created,updated)
        VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,
        body=excluded.body,status=excluded.status,updated=excluded.updated""",
        (identity,kind,title,json.dumps(body,ensure_ascii=False,allow_nan=False),status,created,now.isoformat()))
    return get(store,identity)


def transition(store,identity,status,now,confirmed=False):
    record = get(store,identity)
    if status not in STATUSES:
        raise ValueError('Unknown record status.')
    if record['kind']=='automation' and status=='active' and not confirmed:
        raise ValueError('Review and confirm this automation before enabling it.')
    if record['kind']=='workflow' and status=='active':
        from .learning import validated
        if not validated(store,record) or not confirmed:
            raise ValueError('Validate and confirm the workflow before enabling it.')
    store.db.execute('UPDATE personal_records SET status=?,updated=? WHERE id=?',(status,now.isoformat(),identity))
    return get(store,identity)


def remove(store,identity):
    record = get(store,identity)
    store.db.execute('DELETE FROM personal_records WHERE id=?',(identity,))
    return {'deleted':record['id'],'kind':record['kind']}


def dates_for_period(now,period):
    end = now.date() if isinstance(now,datetime) else now
    if period=='day':
        start=end
    elif period in ('week','previous_week'):
        start=end-timedelta(days=(end.weekday()+1)%7)
        if period=='previous_week':
            end=start-timedelta(days=1)
            start=end-timedelta(days=6)
    else:
        start=end.replace(day=1)
        if period=='previous_month':
            end=start-timedelta(days=1)
            start=end.replace(day=1)
    return [start+timedelta(days=i) for i in range((end-start).days+1)]


def metric(store,name,days):
    if name=='open_commitments':
        count=store.db.execute("SELECT count(*) FROM personal_records WHERE kind='commitment' AND status='open'").fetchone()[0]
        return {'value':count,'available':1,'expected':1}
    values=[]
    for day in days:
        key=day.isoformat()
        if name in ('calories','protein','fiber'):
            if not resolution(store,key)['complete']:
                continue
            totals=store.totals(key)
            value=totals.get('kcal' if name=='calories' else name)
            if value is not None:
                values.append(value)
        elif name in ('sleep_minutes','sleep_score','hrv'):
            row=store.db.execute('SELECT value FROM recovery_readings WHERE day=? AND metric=?',(key,name)).fetchone()
            if row:
                values.append(row[0])
        elif name=='completed_meals':
            values.append(sum(value!='missing' for value in resolution(store,key)['slots'].values()))
        else:
            label={'steps':'Garmin Steps','workout_days':'Workout','mobility_days':'Mobility','sleep_minutes':'Garmin Sleep (min)','sleep_score':'Garmin Sleep Score','hrv':'Garmin HRV (ms)','resting_hr':'Garmin Resting HR (bpm)'}.get(name)
            row=store.db.execute("""SELECT entries.body FROM entries JOIN trackers ON trackers.id=entries.tracker_id
                WHERE entries.day=? AND lower(trackers.label)=lower(?)""",(key,label)).fetchone()
            if row:
                value=json.loads(row['body'])
                if name in ('steps','sleep_minutes','sleep_score','hrv','resting_hr') and type(value) in (float,int):
                    values.append(value)
                elif value in ('Done','Skipped'):
                    values.append(int(value=='Done'))
    aggregate=(sum(values) if name.endswith('_days') or name=='completed_meals' else sum(values)/len(values)) if values else None
    return {'value':round(aggregate,2) if aggregate is not None else None,'available':len(values),'expected':len(days)}


def goal_progress(store,record,now):
    body=record['body']
    name=body.get('metric','custom')
    if name in METRICS:
        data=metric(store,name,dates_for_period(now,body.get('period','week')))
    elif name=='qualitative':
        data={'value':body.get('progress_note'),'available':None,'expected':None}
    else:
        data={'value':body.get('progress'),'available':None,'expected':None}
    return {'id':record['id'],'title':record['title'],'target':body.get('target'),
            'unit':body.get('unit',''),'metric':name,**data}


def food_estimate(store,identity,amount,unit):
    item=get(store,identity)
    if item['kind']!='food':
        raise ValueError('Choose a saved food or recipe.')
    body=item['body']
    amount = number(amount,positive=True)
    scale = amount*float(unit_ratio(unit,body['unit']))/body['amount']
    nutrients = reference_totals([{'food':item['title'],'amount':amount,'unit':unit,'reference':body}])
    ingredients=[]
    for recipe_item in body.get('ingredients',[]):
        item_copy=dict(recipe_item)
        if type(item_copy.get('amount')) in (int,float):
            item_copy['amount']=round(item_copy['amount']*scale,3)
        ingredients.append(item_copy)
    return {'name':item['title'],'amount':amount,'unit':unit,'food_version_id':identity,
            'sources':body.get('sources',[]),'ingredients':ingredients,**nutrients}


def due(value,now):
    if not value:
        return False
    at=datetime.fromisoformat(value)
    at=at.replace(tzinfo=now.tzinfo) if at.tzinfo is None else at.astimezone(now.tzinfo)
    # Date-only commitments receive their reminder in the evening.
    if len(value)==10:
        at=datetime.combine(at.date(),time(18),tzinfo=now.tzinfo)
    return now>=at


def once(store,identity,occurrence,result):
    return store.db.execute('INSERT OR IGNORE INTO personal_runs VALUES (?,?,?)',
        (identity,occurrence,json.dumps(result))).rowcount==1


def tick(store, now):
    for record in find(store,'commitment','open',limit=100):
        body=record['body']
        triggered=[]
        for field in ('deadline','next_review'):
            at=body.get(field)
            if due(at,now) and once(store,record['id'],f'{field}:{at}',{'due':at}):
                triggered.append(at)
        if triggered:
            store.say(f"Commitment due: {record['title']} ({triggered[0]}).")
    for goal in find(store,'goal','active',limit=100):
        at=goal['body'].get('next_review')
        if due(at,now) and once(store,goal['id'],f'review:{at}',{'review':at}):
            progress=goal_progress(store,goal,now)
            if progress['value'] is None:
                store.say(f"Goal review: {goal['title']}. What progress should I record?")
            elif progress['target'] is not None:
                if progress['available'] is None or progress['available']>=progress['expected']*.6:
                    store.say(f"Goal review: {goal['title']} · {progress['value']} / {progress['target']} {progress['unit']}.")
            else:
                store.say(f"Goal review: {goal['title']} · {progress['value']}")
    for rule in find(store,'automation','active',limit=100):
        body=rule['body']
        schedule=body['schedule']
        if now.weekday() not in schedule.get('weekdays',list(range(7))) or now.time()<time.fromisoformat(schedule['time']):
            continue
        occurrence=now.date().isoformat()
        if store.db.execute('SELECT 1 FROM personal_runs WHERE record_id=? AND occurrence=?',(rule['id'],occurrence)).fetchone():
            continue
        condition=body['condition']
        sample=metric(store,condition['metric'],dates_for_period(now,condition.get('period','day')))
        # Do not interpret missing data as failure to meet a numeric target.
        if sample['value'] is None or sample['available']<sample['expected']:
            continue
        matched=OPERATORS[condition['operator']](sample['value'],condition['target'])
        if not matched:
            continue
        if once(store,rule['id'],occurrence,sample):
            action=body['action']
            if action['type']=='notify':
                store.say(action['message'])
            else:
                store.add(now.date().isoformat(),'note',action['message'])
