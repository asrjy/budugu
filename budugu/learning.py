"""Evidence-backed preferences and dry-run validated reusable tracker workflows."""
import json
from datetime import datetime

from . import personal
from .history import digest


SAFE_SCOPES = {'format','units','food_preference','reminder_style','workflow'}
SAFE_ACTIONS = {'meal','meal_skip','track','note','move_entry','update_note'}


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS learning_evidence (
        scope TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL, evidence_id TEXT NOT NULL,
        evidence TEXT NOT NULL, rejected INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(scope,name,evidence_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS workflow_observations (
        signature TEXT NOT NULL, evidence_id TEXT NOT NULL, title TEXT NOT NULL, evidence TEXT NOT NULL,
        PRIMARY KEY(signature,evidence_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS workflow_validations (
        record_id TEXT PRIMARY KEY, signature TEXT NOT NULL, result TEXT NOT NULL
    )""")


def preference(store, operation, now, evidence_id):
    scope=operation.get('scope')
    name=personal.text(operation['name'],100)
    value=personal.text(operation['value'],2000)
    evidence=personal.text(operation['evidence'],6000)
    explicit=operation.get('explicit') is True
    if scope not in SAFE_SCOPES:
        raise ValueError('This preference needs an explicit owner-approved memory or permission change.')
    title=f'{scope}: {name}'
    existing=next((record for record in personal.find(store,'preference',query=name,limit=None)
                   if record['title']==title),None)
    if not explicit and existing and existing['body']['certainty']=='explicit':
        return {'learned':False,'reason':'The owner already confirmed this preference.'}
    store.db.execute('INSERT OR IGNORE INTO learning_evidence(scope,name,value,evidence_id,evidence) VALUES (?,?,?,?,?)',
                     (scope,name,value,evidence_id,evidence))
    rows=store.db.execute('SELECT value,evidence,rejected FROM learning_evidence WHERE scope=? AND name=?',(scope,name)).fetchall()
    if not explicit and (any(row['rejected'] for row in rows) or len({row['value'] for row in rows})!=1):
        return {'learned':False,'reason':'Conflicting or rejected evidence. Ask the owner before changing this preference.'}
    if not explicit and sum(row['value']==value for row in rows)<3:
        return {'learned':False,'reason':'More distinct evidence is needed.'}
    record=personal.save(store,'preference',title,{'value':value,'evidence':evidence,'certainty':'explicit' if explicit else 'inferred',
                                                  'scope':scope,'name':name},now,existing['id'] if existing else None,status='active')
    return {'learned':True,'record':record}


def forget(store,identity,now):
    record=personal.get(store,identity)
    if record['kind']=='preference':
        body=record['body']
        title_scope, _, title_name = record['title'].partition(': ')
        scope, name = body.get('scope', title_scope), body.get('name', title_name)
        if scope in SAFE_SCOPES and name:
            store.db.execute('UPDATE learning_evidence SET rejected=1 WHERE scope=? AND name=?',(scope,name))
            store.db.execute("""
                INSERT OR IGNORE INTO learning_evidence(scope,name,value,evidence_id,evidence,rejected)
                VALUES (?,?,?,?,?,1)
            """, (scope,name,body['value'],'forgot:'+identity,'Owner asked Budugu to forget this preference.'))
    if record['kind']=='workflow' and record['body'].get('pattern_signature'):
        patterns=set(store.get('rejected_workflow_patterns',[]))
        patterns.add(record['body']['pattern_signature'])
        store.set('rejected_workflow_patterns',sorted(patterns))
    return personal.transition(store,identity,'archived',now)


def substitute(value,inputs):
    if isinstance(value,str) and value.startswith('$') and value[1:] in inputs:
        return inputs[value[1:]]
    if isinstance(value,dict):
        return {key:substitute(item,inputs) for key,item in value.items()}
    if isinstance(value,list):
        return [substitute(item,inputs) for item in value]
    return value


def workflow_actions(body,inputs):
    steps=body.get('steps')
    if not isinstance(steps,list) or not 1<=len(steps)<=20:
        raise ValueError('A workflow needs 1–20 typed actions.')
    actions=[substitute(step,inputs) for step in steps]
    if any(not isinstance(action,dict) or action.get('type') not in SAFE_ACTIONS for action in actions):
        raise ValueError('Workflows may use only bounded tracker actions. No external commands or network writes.')
    return actions


def validate_workflow(store,identity,now):
    from .app import Assistant
    from .ledger import run_action
    from .store import Store
    record=personal.get(store,identity)
    if record['kind']!='workflow':
        raise ValueError('Choose a workflow draft.')
    body=record['body']
    fixtures=body.get('tests')
    if not isinstance(fixtures,list) or not 1<=len(fixtures)<=20:
        raise ValueError('Include at least one representative dry-run test with inputs and expected results.')
    results=[]
    for fixture in fixtures:
        sample=Store(':memory:')
        try:
            at=datetime.fromisoformat(fixture['now']) if fixture.get('now') else now
            assistant=Assistant(sample,None,None,'','')
            for track in fixture.get('trackers',[]):
                sample.db.execute('INSERT OR IGNORE INTO trackers(id,label,kind,position) VALUES (?,?,?,?)',
                                  (track['id'],track['label'],track['kind'],track['id']))
            for action in fixture.get('seed',[]):
                if action.get('type') not in SAFE_ACTIONS:
                    raise ValueError('Unsafe fixture action.')
                run_action(assistant,action,at)
            for action in workflow_actions(body,fixture.get('inputs',{})):
                run_action(assistant,action,at)
            day=fixture.get('day',at.date().isoformat())
            actual={'entry_count':len(sample.entries(day)),'totals':sample.totals(day)}
            from .meal_days import resolution
            actual['slots']=resolution(sample,day)['slots']
            expected=fixture.get('expect')
            if not isinstance(expected,dict) or not expected or not all(key in actual for key in expected):
                raise ValueError('Provide expected entry_count, totals or slots.')
            passed=all(actual[key]==value for key,value in expected.items())
            results.append({'passed':passed,'actual':actual})
        finally:
            sample.db.close()
    signature=digest(body)
    store.db.execute('INSERT INTO workflow_validations VALUES (?,?,?) ON CONFLICT(record_id) DO UPDATE SET signature=excluded.signature,result=excluded.result',
                     (identity,signature,json.dumps(results)))
    return {'passed':all(result['passed'] for result in results),'tests':results}


def validated(store,record):
    row=store.db.execute('SELECT signature,result FROM workflow_validations WHERE record_id=?',(record['id'],)).fetchone()
    return bool(row and row['signature']==digest(record['body']) and all(test['passed'] for test in json.loads(row['result'])))


def execute(assistant,identity,inputs,now):
    from .ledger import run_action
    record=personal.get(assistant.store,identity)
    if record['kind']!='workflow' or record['status']!='active' or not validated(assistant.store,record):
        raise ValueError('Activate a validated workflow before running it.')
    return [run_action(assistant,action,now) for action in workflow_actions(record['body'],inputs)]


def failure(store,operation,now):
    name=personal.text(operation['name'],180)
    existing=next((r for r in personal.find(store,'failure',query=name,limit=100) if r['title']==name),None)
    count=existing['body'].get('count',0) if existing else 0
    body={'count':count+(0 if operation.get('resolved') is True else 1),'evidence':personal.text(operation['evidence'],2000),
          'recovery':operation.get('recovery'),'resolved':operation.get('resolved') is True}
    return personal.save(store,'failure',name,body,now,existing['id'] if existing else None,
                         status='completed' if body['resolved'] else 'open')


def observe_workflow(store,operation,now,evidence_id):
    title=personal.text(operation['title'],240)
    body=operation['body']
    # Validate the shape without executing live actions or requiring new permissions.
    workflow_actions(body,{})
    identity=digest(body.get('steps'))
    if identity in store.get('rejected_workflow_patterns',[]):
        return {'suppressed':True,'reason':'The owner previously rejected this pattern.'}
    store.db.execute('INSERT OR IGNORE INTO workflow_observations VALUES (?,?,?,?)',
                     (identity,evidence_id,title,personal.text(operation['evidence'],2000)))
    count=store.db.execute('SELECT count(*) FROM workflow_observations WHERE signature=?',(identity,)).fetchone()[0]
    existing=next((row for row in personal.find(store,'workflow',query=title,limit=100)
                   if row['body'].get('pattern_signature')==identity),None)
    if existing:
        return {'observations':count,'record':existing}
    if count<3:
        return {'observations':count,'record':None}
    record=personal.save(store,'workflow',title,{**body,'pattern_signature':identity},now)
    validation=validate_workflow(store,record['id'],now)
    # The draft is safe to prepare and test automatically. Activation follows
    # the same typed workflow permission checks as a manually drafted skill.
    return {'observations':count,'record':record,'validation':validation}
