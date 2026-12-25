"""Sync Budugu's ledger to property-based Notion databases."""
import calendar
import json
import re
import time
from datetime import date, timedelta
from urllib.parse import unquote, urlsplit
from uuid import UUID

import requests

from .clients import RemoteError
from . import projection
from .notes import format_note
from .sheets import METRICS


API_VERSION = '2026-12-01'
CONFIG_KEY = 'notion_tracker'
NAMES = {'daily':'Budugu Daily Tracker','entries':'Budugu Entries'}
METRIC_SCHEMA = {
    'kcal':('Calories','number'), 'protein':('Protein (g)','number'),
    'carbs':('Carbs (g)','number'), 'fat':('Fat (g)','number'),
}
SCHEMAS = {
    'daily':{
        'title':('Day','title'),'key':('Day ID','rich_text'),'date':('Date','date'),
        **METRIC_SCHEMA, 'meal_count':('Meals','number'),'price':('Known cost (₹)','number'),
        'unknown_price':('Meals without price','number'),'estimated_price':('Estimated prices','number'),
        'details':('Daily notes','rich_text'),
    },
    'entries':{
        'title':('Entry','title'),'key':('Record ID','number'),'date':('Date','date'),
        'kind':('Type','select'), **METRIC_SCHEMA, 'price':('Price (₹)','number'),
        'price_estimated':('Price estimated','checkbox'),
        'details':('Details','rich_text'),'tracker':('Tracker','rich_text'),
    },
}


class NotionError(RemoteError):
    def __init__(self, status, code, message):
        self.status = status
        super().__init__(f'Notion HTTP {status} ({code}): {message}')


def page_id(value):
    if not isinstance(value,str):
        raise ValueError('Provide a Notion page URL or ID.')
    match = re.search(r'([a-fA-F0-9]{32}|[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12})$',
                      urlsplit(value.strip()).path.rstrip('/'))
    if not match:
        raise ValueError('The Notion page URL does not contain a valid page ID.')
    return str(UUID(match.group(1)))


def rich_text(value):
    return [{'type':'text','text':{'content':value[start:start+2000]}}
            for start in range(0,len(value),2000)]


def definition(kind):
    return {kind:{}}


def property_value(kind, value):
    if kind in ('title','rich_text'):
        return {kind:rich_text(str(value)) if value is not None else []}
    if kind=='select':
        return {kind:{'name':str(value)} if value is not None else None}
    if kind=='date':
        return {kind:{'start':value} if value is not None else None}
    return {kind:value}


def scalar(prop):
    kind = prop.get('type')
    value = prop.get(kind)
    if kind in ('title','rich_text'):
        return ''.join(part.get('plain_text',part.get('text',{}).get('content','')) for part in value or [])
    if kind=='select':
        return value.get('name') if value else None
    if kind=='date':
        return value.get('start') if value else None
    return value


def month_bounds(month):
    start = date.fromisoformat(month+'-01')
    end = start+timedelta(days=calendar.monthrange(start.year,start.month)[1])
    return start,end


def date_filter(property_id, start, end):
    return {'and':[
        {'property':property_id,'date':{'on_or_after':start.isoformat()}},
        {'property':property_id,'date':{'before':end.isoformat()}},
    ]}


class NotionTracker:
    def __init__(self, token, parent):
        self.parent = page_id(parent)
        self.session = requests.Session()
        self.session.headers.update({'Authorization':'Bearer '+token,'Notion-Version':API_VERSION,
                                     'Content-Type':'application/json'})
        self.next_request = 0

    def api(self, method, path, **kwargs):
        for attempt in range(3):
            delay = self.next_request-time.monotonic()
            if delay>0:
                time.sleep(delay)
            self.next_request = time.monotonic()+0.36
            try:
                response = self.session.request(method,'https://api.notion.com/v1'+path,
                                                timeout=(5,15),allow_redirects=False,**kwargs)
            except requests.RequestException as exc:
                raise RemoteError('Notion could not be reached.') from exc
            if response.status_code==429 and attempt<2:
                try:
                    retry = float(response.headers.get('Retry-After','1'))
                except ValueError:
                    retry = 1
                self.next_request = time.monotonic()+max(0.36,min(retry,5))
                continue
            try:
                data = response.json()
            except ValueError as exc:
                raise RemoteError(f'Notion returned HTTP {response.status_code} with an unreadable response.') from exc
            if not response.ok:
                code = data.get('code','unknown error')
                message = data.get('message','')
                # The upstream message is especially useful for validating view schemas.
                message = re.sub(r'(?:secret_|ntn_)[A-Za-z0-9_-]+','<REDACTED>',str(message))
                raise NotionError(response.status_code,code,message[:220])
            return data

    def paginate(self, method, path, params=None, **query):
        payload = {'page_size':100,**query}
        while True:
            args = {'json':payload,'params':params} if method=='POST' else {'params':payload}
            data = self.api(method,path,**args)
            yield from data['results']
            if not data.get('has_more'):
                return
            if not data.get('next_cursor'):
                raise RemoteError('Notion returned an incomplete paginated result.')
            payload['start_cursor'] = data['next_cursor']

    def read_config(self, store):
        config = store.get(CONFIG_KEY,{})
        if config and config.get('parent')!=self.parent:
            raise ValueError('The configured Notion parent differs from the imported tracker.')
        return config

    def setup(self, store):
        config = self.read_config(store)
        if not config:
            parent = self.api('GET','/pages/'+self.parent)
            config = {'parent':self.parent,'url':parent['url'],'databases':{},'layout':'database'}
            with store.db:
                store.set(CONFIG_KEY,config)
        for dataset,name in NAMES.items():
            if dataset in config['databases']:
                continue
            # Recover a successful create if a previous response was lost.
            children = list(self.paginate('GET',f'/blocks/{self.parent}/children'))
            matches = [item['id'] for item in children if item.get('type')=='child_database'
                       and item.get('child_database',{}).get('title')==name]
            if len(matches)>1:
                raise RemoteError(f'More than one {name} database exists under the Budugu page.')
            if matches:
                database = self.api('GET','/databases/'+matches[0])
            else:
                fields = {label:definition(kind) for label,kind in SCHEMAS[dataset].values()}
                database = self.api('POST','/databases',json={
                    'parent':{'type':'page_id','page_id':self.parent},
                    'title':rich_text(name),'is_inline':True,'initial_data_source':{'properties':fields},
                })
            if len(database.get('data_sources',[]))!=1:
                raise RemoteError(f'{name} must contain one data source.')
            source_id = database['data_sources'][0]['id']
            schema = self.api('GET','/data_sources/'+source_id)['properties']
            mapped = {}
            for key,(label,kind) in SCHEMAS[dataset].items():
                if label not in schema or schema[label]['type']!=kind:
                    raise RemoteError(f'{name} is missing its expected {label} property.')
                mapped[key] = {'id':schema[label]['id'],'type':kind,'name':label}
            config['databases'][dataset] = {'id':database['id'],'source_id':source_id,
                                            'url':database['url'],'fields':mapped,'months':[]}
            with store.db:
                store.set(CONFIG_KEY,config)
        return config

    def schema(self, database):
        schema = self.api('GET','/data_sources/'+database['source_id'])['properties']
        by_id = {field['id']:{**field,'name':name} for name,field in schema.items()}
        for field in database['fields'].values():
            actual = by_id.get(field['id'])
            if actual is None or actual['type']!=field['type']:
                raise RemoteError(f'Notion managed property {field["name"]} is missing or has a different type.')
        return schema

    def ensure_tracker_fields(self, store, config):
        daily = config['databases']['daily']
        existing = self.schema(daily)
        added = {}
        for tracker in store.db.execute('SELECT id,label,kind FROM trackers ORDER BY position,id'):
            key = 'tracker:'+str(tracker['id'])
            if key in daily['fields']:
                field = daily['fields'][key]
                previous = field.get('tracker_label',field['name'])
                if previous!=tracker['label']:
                    name = tracker['label']
                    if name in existing and existing[name]['id']!=field['id']:
                        name = f'{name} (tracker {tracker["id"]})'
                    added[field['id']] = {'name':name}
                    field['name'] = name
                field['tracker_label'] = tracker['label']
                continue
            name = tracker['label']
            kind = {'yes/no':'select','number':'number','text':'rich_text'}[tracker['kind']]
            used = {field['name'] for field in daily['fields'].values()}
            if name in used or (name in existing and existing[name]['type']!=kind):
                name = f'{name} (tracker {tracker["id"]})'
            if name in existing:
                if existing[name]['type']!=kind:
                    raise RemoteError(f'Notion tracker property {name} has a different type.')
            else:
                added[name] = definition(kind)
            daily['fields'][key] = {'name':name,'type':kind,'tracker_label':tracker['label']}
        waiting = [field for field in daily['fields'].values() if 'id' not in field]
        if added:
            self.api('PATCH','/data_sources/'+daily['source_id'],json={'properties':added})
            existing = self.api('GET','/data_sources/'+daily['source_id'])['properties']
        if waiting or added:
            for field in waiting:
                field['id'] = existing[field['name']]['id']
            with store.db:
                store.set(CONFIG_KEY,config)

    def query(self, database, property_ids=None, **filters):
        # The 2026-12-01 API returns only title unless it is asked for specific properties.
        ids = property_ids or [field['id'] for field in database['fields'].values()]
        return list(self.paginate('POST',f'/data_sources/{database["source_id"]}/query',
                                  params={'filter_properties':ids},**filters))

    def pages_by_key(self, database, pages):
        key_id = database['fields']['key']['id']
        records = {}
        for page in pages:
            props = {item['id']:item for item in page['properties'].values()}
            key = scalar(props.get(key_id,{}))
            if key is None or key=='':
                continue
            if key in records:
                raise RemoteError('Notion contains duplicate Budugu record IDs.')
            records[key] = page
        return records

    def find_page(self, database, key):
        field = database['fields']['key']
        pages = self.query(database,filter={'property':field['id'],field['type']:{'equals':key}})
        return self.pages_by_key(database,pages).get(key)

    def upsert(self, database, key, values, page=None, guard=None):
        page = page or self.find_page(database,key)
        fields = database['fields']
        links = database.setdefault('pages',{})
        if page is None and str(key) in links:
            try:
                candidate = self.api('GET','/pages/'+links[str(key)],
                                     params={'filter_properties':[field['id'] for field in fields.values()]})
            except NotionError as exc:
                if exc.status!=404:
                    raise
            else:
                if candidate.get('parent',{}).get('data_source_id')==database['source_id'] and self.pages_by_key(database,[candidate]).get(key):
                    page = candidate
        expected = {fields[name]['id']:property_value(fields[name]['type'],value)
                    for name,value in values.items()}
        if guard:
            store,day,component=guard
            def snapshot(item):
                if item is None:
                    return None
                by_id={prop['id']:prop for prop in item['properties'].values()}
                return {'values':{name:scalar(by_id.get(fields[name]['id'],{})) for name in values},
                        'archived':bool(item.get('in_trash') or item.get('archived'))}
            desired={'values':{name:scalar({'type':fields[name]['type'],**property_value(fields[name]['type'],value)})
                               for name,value in values.items()},'archived':False}
            observed=snapshot(page)
            if not projection.begin(store,day,component,observed,desired):
                return False
        if page is None:
            created = self.api('POST','/pages',json={
                'parent':{'data_source_id':database['source_id']},'properties':expected})
            links[str(key)] = created['id']
            if guard:
                observed=snapshot(self.api('GET','/pages/'+created['id']))
                if observed!=desired:
                    raise RemoteError('Could not verify created Notion record.')
                projection.verified(store,day,component,observed)
            return True
        links[str(key)] = page['id']
        actual = {prop['id']:prop for prop in page['properties'].values()}
        changes = {id:value for id,value in expected.items()
                   if scalar(actual.get(id,{}))!=scalar({'type':next(iter(value)),**value})}
        body = {'properties':changes} if changes else {}
        if page.get('in_trash') or page.get('archived'):
            body['in_trash'] = False
        if body:
            self.api('PATCH','/pages/'+page['id'],json=body)
        if guard:
            observed=snapshot(self.api('GET','/pages/'+page['id'])) if body else snapshot(page)
            if observed!=desired:
                raise RemoteError('Could not verify updated Notion record.')
            projection.verified(store,day,component,observed)
        return bool(body)

    def sync(self, store, month, max_updates=None):
        start,end = month_bounds(month)
        config = self.setup(store)
        self.ensure_tracker_fields(store,config)
        trackers = {row['id']:row for row in store.db.execute('SELECT * FROM trackers')}
        entries = config['databases']['entries']
        daily = config['databases']['daily']
        self.schema(entries)
        updates = 0
        for dataset,database in (('entries',entries),('daily',daily)):
            current = self.pages_by_key(database,self.query(
                database,filter=date_filter(database['fields']['date']['id'],start,end)))
            if dataset=='entries':
                desired = {row['id']:entry_values(row,trackers) for row in store.db.execute(
                    'SELECT * FROM entries WHERE day>=? AND day<? ORDER BY id',(start.isoformat(),end.isoformat()))}
            else:
                desired = {day.isoformat():daily_values(store,day,trackers)
                           for day in (start+timedelta(days=n) for n in range((end-start).days))}
            for key,values in desired.items():
                if max_updates is not None and updates>=max_updates:
                    with store.db:
                        store.set(CONFIG_KEY,config)
                    return False
                component=f'notion_db:{dataset}:{key}'
                prior=store.db.execute('SELECT day FROM projection_state WHERE component=? LIMIT 1',(component,)).fetchone()
                day=prior[0] if prior else values['date']
                updates += self.upsert(database,key,values,current.get(key),guard=(store,day,component))
            if dataset=='entries':
                for key,page in current.items():
                    if key not in desired and store.db.execute(
                        'SELECT 1 FROM ledger_trash WHERE entry_id=?',(key,)
                    ).fetchone() and not store.db.execute('SELECT 1 FROM entries WHERE id=?',(key,)).fetchone():
                        component=f'notion_db:{dataset}:{key}'
                        prior=store.db.execute('SELECT day FROM projection_state WHERE component=? LIMIT 1',(component,)).fetchone()
                        day=prior[0] if prior else month+'-01'
                        fields=database['fields']
                        by_id={prop['id']:prop for prop in page['properties'].values()}
                        values={name:scalar(by_id.get(field['id'],{})) for name,field in fields.items()}
                        known=projection.get_state(store,day,component)['verified']
                        if known:
                            values={name:values.get(name) for name in known['values']}
                        observed={'values':values,'archived':bool(page.get('in_trash') or page.get('archived'))}
                        wanted={**observed,'archived':True}
                        if projection.begin(store,day,component,observed,wanted):
                            self.api('PATCH','/pages/'+page['id'],json={'in_trash':True})
                            verified_page=self.api('GET','/pages/'+page['id'])
                            if not (verified_page.get('in_trash') or verified_page.get('archived')):
                                raise RemoteError('Could not verify archived Notion entry.')
                            projection.verified(store,day,component,wanted)
            self.ensure_month_view(store,config,dataset,month,start,end)
            with store.db:
                store.set(CONFIG_KEY,config)
        return True

    def views(self, database):
        return [view if 'name' in view else self.api('GET','/views/'+view['id'])
                for view in self.paginate('GET','/views',database_id=database['id'])]

    def ensure_month_view(self, store, config, dataset, month, start, end):
        database = config['databases'][dataset]
        month_ids = database.setdefault('month_views',{})
        if month in month_ids:
            return
        name = start.strftime('%b %Y')
        for view in self.views(database):
            if view.get('name')==name:
                month_ids[month] = view['id']
                break
        else:
            if month in database['months']:
                return
            view = self.api('POST','/views',json={
                'database_id':database['id'],'data_source_id':database['source_id'],
                'name':name,'type':'table',
                'filter':date_filter(database['fields']['date']['id'],start,end),
                'sorts':[{'property':database['fields']['date']['id'],'direction':'ascending'}],
                'configuration':{'type':'table','properties':[
                    {'property_id':field['id'],'visible':key!='key'}
                    for key,field in database['fields'].items()
                ]},
                **database.get('month_template',{}),
            })
            month_ids[month] = view['id']
        if month not in database['months']:
            database['months'].append(month)
        with store.db:
            store.set(CONFIG_KEY,config)

    def configured_database(self, store, dataset):
        if dataset not in NAMES:
            raise ValueError('Choose daily or entries.')
        database = self.read_config(store).get('databases',{}).get(dataset)
        if not database:
            raise ValueError('The Notion tracker has not been imported yet.')
        return database

    def layout(self, store, request):
        dataset = request.get('dataset','daily')
        self.configured_database(store,dataset)
        config = self.read_config(store)
        database = config['databases'][dataset]
        action = request['operation']
        if action=='show':
            return {'url':database['url'],'properties':self.schema(database),'views':self.views(database),
                    'months_waiting_to_sync':[row[0] for row in store.db.execute('SELECT month FROM dirty_months')]}
        if action=='create_view':
            view = {'database_id':database['id'],'data_source_id':database['source_id'],
                    'name':request['name'],'type':request['view_type']}
            view.update({key:request[key] for key in ('filter','sorts','configuration','quick_filters','position')
                         if request.get(key) is not None})
            return self.api('POST','/views',json=view)
        if action in ('update_view','arrange_columns'):
            view_id = page_id(request['view_id'])
            views = self.views(database)
            view = next((view for view in views if view['id']==view_id),None)
            if view is None:
                raise ValueError('Choose a view from this tracker database.')
            if action=='arrange_columns':
                changes = {'configuration':arrange_table(self.schema(database),view,request['columns'])}
            else:
                changes = {key:request[key] for key in ('name','filter','sorts','configuration','quick_filters','position')
                           if key in request and request[key] is not None}
            if not changes:
                raise ValueError('Provide the view settings to update.')
            if not request.get('all_months'):
                return self.api('PATCH','/views/'+view_id,json=changes)
            template = {key:changes[key] for key in ('configuration','sorts') if key in changes}
            if not template or ('configuration' in template and template['configuration'].get('type')!='table'):
                raise ValueError('Apply table configuration or sorting to all month views.')
            month_ids = database.setdefault('month_views',{})
            for month in database['months']:
                name = month_bounds(month)[0].strftime('%b %Y')
                match = next((item['id'] for item in views if item.get('name')==name),None)
                if month not in month_ids and match:
                    month_ids[month] = match
            result = self.api('PATCH','/views/'+view_id,json=changes)
            applied = [view_id]
            for other in views:
                if other['id'] in month_ids.values() and other['id']!=view_id:
                    self.api('PATCH','/views/'+other['id'],json=template)
                    applied.append(other['id'])
            database.setdefault('month_template',{}).update(template)
            store.set(CONFIG_KEY,config)
            return {'view':result,'updated_view_ids':applied,'applies_to_future_months':True}
        if action=='update_properties':
            schema = self.schema(database)
            changes = request.get('properties')
            if not isinstance(changes,dict) or not changes:
                raise ValueError('Supply Notion property definitions.')
            managed = {unquote(field['id']) for field in database['fields'].values()}
            for key,value in changes.items():
                current_id = schema.get(key,{}).get('id',key)
                if unquote(current_id) in managed and (not isinstance(value,dict) or set(value)!= {'name'}):
                    raise ValueError('Managed properties can be renamed or hidden in views. Use tracker actions to change stored data fields.')
            return self.api('PATCH','/data_sources/'+database['source_id'],json={'properties':changes})
        raise ValueError('Choose show, create_view, update_view, arrange_columns, or update_properties.')

    def records(self, store, dataset, start, end):
        database = self.configured_database(store,dataset)
        first,last = date.fromisoformat(start),date.fromisoformat(end or start)
        if not 0<=(last-first).days<31:
            raise ValueError('Choose up to 31 consecutive dates.')
        pages = self.query(database,property_ids=[prop['id'] for prop in self.schema(database).values()],
                           filter=date_filter(database['fields']['date']['id'],first,last+timedelta(days=1)))
        records = [{'page_id':page['id'],'url':page['url'],
                    'properties':{name:scalar(prop) for name,prop in page['properties'].items()}}
                   for page in pages]
        return {'dataset':dataset,'records':records[:100],'total':len(records)}


def entry_values(row, trackers):
    item = json.loads(row['body'])
    kind = row['kind']
    values = {'key':row['id'],'date':row['day'],
              'kind':{'meal':'Meal','track':'Tracker','note':'Note'}[kind],
              **dict.fromkeys(METRICS), 'price':None,'price_estimated':False,
              'details':None,'tracker':None}
    if kind=='meal':
        values.update(title=item['name'],**{key:item[key] for key in METRICS},
                      price=item.get('price_inr'),price_estimated=item.get('price_estimated',False))
    elif kind=='track':
        label = trackers[row['tracker_id']]['label']
        values.update(title=label,tracker=label,details=str(item))
    else:
        values.update(title='Note',details=format_note(item))
    return values


def arrange_table(schema, view, columns):
    if view.get('type')!='table':
        raise ValueError('Column arrangement is supported for table views.')
    if not isinstance(columns,list) or not columns or any(not isinstance(name,str) for name in columns):
        raise ValueError('Provide the visible property names in the desired order.')
    if len(set(columns))!=len(columns) or any(name not in schema for name in columns):
        raise ValueError('Use distinct property names from the database schema.')
    original = view.get('configuration') or {}
    previous = {unquote(prop['property_id']):prop for prop in original.get('properties',[])}
    visible = set(columns)
    order = columns+[name for name in schema if name not in visible]
    properties = []
    for name in order:
        id = schema[name]['id']
        prior = previous.get(unquote(id),{})
        prop = {key:prior[key] for key in ('width','wrap') if prior.get(key) is not None}
        properties.append({'property_id':id,'visible':name in visible,**prop})
    retained = {key:original[key] for key in ('group_by','subtasks','wrap_cells','frozen_column_index','show_vertical_lines')
                if original.get(key) is not None}
    return {'type':'table','properties':properties,**retained}


def daily_values(store, day, trackers):
    key = day.isoformat()
    rows = store.entries(key)
    meals = [json.loads(row['body']) for row in rows if row['kind']=='meal']
    totals = store.totals(key)
    prices = [meal['price_inr'] for meal in meals if meal.get('price_inr') is not None]
    values = {'title':day.strftime('%a, %d %b %Y'),'key':key,'date':key,
              **({metric:totals[metric] for metric in METRICS} if meals else dict.fromkeys(METRICS)),
              'meal_count':len(meals),'price':round(sum(prices),2) if prices else None,
              'unknown_price':len(meals)-len(prices),'estimated_price':sum(bool(meal.get('price_estimated')) for meal in meals),
              'details':'\n'.join(format_note(json.loads(row['body'])) for row in rows if row['kind']=='note')}
    tracked = {row['tracker_id']:json.loads(row['body']) for row in rows if row['kind']=='track'}
    values.update({f'tracker:{id}':tracked.get(id) for id in trackers})
    return values
