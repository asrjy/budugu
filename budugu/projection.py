"""Track the observed remote projection and prevent silent overwrites of external edits."""
import json


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS projection_state (
        day TEXT NOT NULL, component TEXT NOT NULL, verified TEXT, pending TEXT, conflict TEXT,
        PRIMARY KEY(day,component)
    )""")


def get_state(store, day, component):
    row = store.db.execute('SELECT * FROM projection_state WHERE day=? AND component=?',(day,component)).fetchone()
    return {key:json.loads(row[key]) if row and row[key] is not None else None
            for key in ('verified','pending','conflict')}


def save_state(store, day, component, state):
    store.db.execute("""INSERT INTO projection_state(day,component,verified,pending,conflict) VALUES (?,?,?,?,?)
        ON CONFLICT(day,component) DO UPDATE SET verified=excluded.verified,pending=excluded.pending,conflict=excluded.conflict""",
        (day,component,*[json.dumps(state[name]) if state.get(name) is not None else None
                         for name in ('verified','pending','conflict')]))


def possible_partial(actual, before, desired):
    if actual in (before,desired):
        return True
    if not all(isinstance(value,list) for value in (actual,before,desired)):
        return False
    if not min(len(before),len(desired))<=len(actual)<=max(len(before),len(desired)):
        return False
    for index,row in enumerate(actual):
        choices = [value[index] for value in (before,desired) if index<len(value)]
        if row not in choices:
            return False
    return True


def begin(store, day, component, actual, desired, *, equivalent=False):
    """Persist a write intent before touching a remote block. Return False for external conflicts."""
    state = get_state(store,day,component)
    if actual==desired:
        verified(store,day,component,actual)
        return True
    known = state['verified']
    plan = state['pending']
    safe = (actual is None and known is None and plan is None
            or actual==known and known is not None
            or plan is not None and possible_partial(actual,plan['before'],plan['desired'])
            or known is None and plan is None and equivalent)
    if not safe:
        conflict = {'observed':actual,'desired':desired}
        old = state.get('conflict')
        if old is None and not store.get('projection_initial_review',False):
            store.say(f'Tracker {component} for {day} differs from the ledger. I preserved both. Ask me to show or resolve the discrepancy.')
        state['conflict'] = conflict
        with store.db:
            save_state(store,day,component,state)
        return False
    if state.get('conflict') and actual!=known:
        return False
    with store.db:
        save_state(store,day,component,{'verified':known,'pending':{'before':actual,'desired':desired},'conflict':None})
    return True


def verified(store, day, component, actual):
    with store.db:
        save_state(store,day,component,{'verified':actual,'pending':None,'conflict':None})


def conflicts(store):
    rows = store.db.execute('SELECT day,component,conflict FROM projection_state WHERE conflict IS NOT NULL ORDER BY day DESC,component')
    return [{'day':row['day'],'component':row['component'],**json.loads(row['conflict'])} for row in rows]


def restore_projection(store,day,component):
    state = get_state(store,day,component)
    if state['conflict'] is None:
        raise ValueError('That projection has no unresolved conflict.')
    # The next pass must still see the same remotely observed values. A newer
    # edit is a new conflict and requires a fresh decision.
    save_state(store,day,component,{'verified':state['conflict']['observed'],'pending':None,'conflict':None})
    store.touch(day)
    if component.startswith('notion_db:entries:'):
        entry=store.db.execute('SELECT day FROM entries WHERE id=?',(component.rsplit(':',1)[-1],)).fetchone()
        if entry:
            store.touch(entry[0])
    return {'queued':True,'day':day,'component':component}
