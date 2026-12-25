"""Operations on content blocks within the configured Budugu page."""
import json
import re
from datetime import date, datetime
from decimal import Decimal

from .clients import RemoteError
from .notion import page_id, rich_text
from .store import week_end_for_day


TEXT_TYPES = {'paragraph','toggle','heading_1','heading_2','heading_3',
              'bulleted_list_item','numbered_list_item','quote'}
NESTED_TEXT_TYPES = {'toggle','paragraph','bulleted_list_item','numbered_list_item','quote'}
EDITABLE_TYPES = TEXT_TYPES | {'table','table_row','divider'}
BOUNDARIES = {'child_page','child_database','synced_block'}
NUTRITION_HEADERS = ['Calories Intake','Protein (g)','Carbs (g)','Fat (g)']
GARMIN_HEADERS = ['Steps','Total Burn (kcal)','Active (kcal)','Avg Stress','Avg Resting HR (bpm)']
LEGACY_NUTRITION_HEADERS = ['Calories',*NUTRITION_HEADERS[1:]]
LEGACY_DAILY_HEADERS = LEGACY_NUTRITION_HEADERS+GARMIN_HEADERS
OFFSET_HEADER = 'Offset (kcal)'
WEEKLY_SUMMARY_PREFIX = 'Weekly summary · '
PREVIOUS_DAILY_HEADERS = [NUTRITION_HEADERS[0],GARMIN_HEADERS[1],OFFSET_HEADER,
                          *NUTRITION_HEADERS[1:],GARMIN_HEADERS[0],*GARMIN_HEADERS[2:]]
FIBER_HEADER = 'Fiber (g)'
MOBILITY_HEADER = 'Mobility'
NUTRITION_SUMMARY_HEADERS = [*NUTRITION_HEADERS,FIBER_HEADER,MOBILITY_HEADER]
DAILY_HEADERS = [*PREVIOUS_DAILY_HEADERS[:6],FIBER_HEADER,*PREVIOUS_DAILY_HEADERS[6:],MOBILITY_HEADER]
SUMMARY_HEADERS = (LEGACY_NUTRITION_HEADERS,LEGACY_DAILY_HEADERS,NUTRITION_HEADERS,
                   PREVIOUS_DAILY_HEADERS,NUTRITION_SUMMARY_HEADERS,DAILY_HEADERS)
SUMMARY_HEADERS_BY_WIDTH = {len(headers):headers for headers in SUMMARY_HEADERS}


def daily_cells_by_header(headers,cells):
    return {NUTRITION_HEADERS[0] if header=='Calories' else header:cell
            for header,cell in zip(headers,cells)}


def numeric_amount(value,unit=''):
    if not isinstance(value,str):
        return None
    pattern = r'\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*'+(f'(?:{re.escape(unit)})?' if unit else '')+r'\s*'
    match = re.fullmatch(pattern,value,re.IGNORECASE)
    return Decimal(match.group(1).replace(',','')) if match else None


def protein_target(store):
    if store is None:
        return None
    row = store.db.execute('SELECT value FROM memory WHERE key=?',('protein target',)).fetchone()
    text = re.sub(r'\s*(?:/day|per day|daily)\s*$','',row['value'],flags=re.IGNORECASE) if row else ''
    target = numeric_amount(text,'g')
    return target if target is not None and target>0 else None


def daily_row(values,headers=DAILY_HEADERS):
    intake = numeric_amount(values.get(NUTRITION_HEADERS[0]),'kcal')
    burn = numeric_amount(values.get(GARMIN_HEADERS[1]),'kcal')
    offset = ''
    if intake is not None and burn is not None:
        difference = intake-burn
        offset = format(difference.normalize(),'+,f') if difference else '0'
    return [offset if header==OFFSET_HEADER else values.get(NUTRITION_HEADERS[0] if header=='Calories' else header,'')
            for header in headers]


def extra_daily_values(store,day):
    totals = store.totals(day)
    fiber = f'{totals["fiber"]:g} g' if 'fiber' in totals else ''
    mobility = store.db.execute('''SELECT entries.body FROM entries JOIN trackers
        ON trackers.id=entries.tracker_id WHERE entries.day=? AND trackers.label=?
        AND trackers.kind='yes/no' ''',(day,'Mobility')).fetchone()
    status = {'Done':'Y','Skipped':'N'}.get(json.loads(mobility['body']),'') if mobility else ''
    return {FIBER_HEADER:fiber,MOBILITY_HEADER:status}


def scoped_block(notion, target):
    """Resolve a block only if its ancestry leads to Budugu's page."""
    id = page_id(target) if target else notion.parent
    if id==notion.parent:
        return id,None
    first = None
    seen = set()
    while id not in seen:
        seen.add(id)
        block = notion.api('GET','/blocks/'+id)
        if block['type'] in BOUNDARIES or block.get('in_trash') or block.get('archived'):
            break
        if first is None:
            first = block
        parent = block.get('parent',{})
        match parent.get('type'):
            case 'page_id':
                if parent.get('page_id')==notion.parent:
                    return first['id'],first
                break
            case 'block_id':
                id = parent['block_id']
                if id==notion.parent:
                    return first['id'],first
            case _:
                break
    raise ValueError('Choose a content block inside the configured Budugu page.')


def text_value(value):
    if not isinstance(value,str):
        raise ValueError('Block text and table cells must be strings.')
    if len(value)>200_000:
        raise ValueError('Text exceeds the Notion rich-text block limit.')
    return rich_text(value)


def table_cells(cells):
    if not isinstance(cells,list) or not cells:
        raise ValueError('Provide a non-empty list of table cells.')
    return [text_value(value) for value in cells]


def daily_table_cells(row,step_goal=None,protein_goal=None,existing=None,preserve_unknown=False,headers=None):
    """Apply subtle highlights to the three managed data cells."""
    cells = table_cells(row)
    if existing and len(existing)==len(cells):
        for i,previous in enumerate(existing):
            if plain_text(previous)==row[i]:
                cells[i] = [{key:value for key,value in part.items() if key not in ('plain_text','href')}
                            for part in previous]
            elif len(previous)==1 and cells[i] and previous[0].get('annotations'):
                cells[i][0]['annotations'] = dict(previous[0]['annotations'])
    headers = headers or SUMMARY_HEADERS_BY_WIDTH[len(row)]
    values = daily_cells_by_header(headers,row)
    offset = numeric_amount(values.get(OFFSET_HEADER),'kcal')
    colors = {OFFSET_HEADER: 'green_background' if offset is not None and offset<0
              else 'red_background' if offset is not None and offset>0 else 'default'}
    for header,goal,unit in ((GARMIN_HEADERS[0],step_goal,''),(NUTRITION_HEADERS[1],protein_goal,'g')):
        if header not in headers:
            continue
        index = headers.index(header)
        if (goal is None and preserve_unknown and existing and len(existing)==len(row)
            and plain_text(existing[index])==row[index]):
            continue
        actual = numeric_amount(values.get(header),unit)
        colors[header] = ('green_background' if actual is not None and goal is not None
                          and actual>=goal else 'default')
    for header,color in colors.items():
        if header not in headers:
            continue
        for part in cells[headers.index(header)]:
            if color!='default' or part.get('annotations',{}).get('color','default')!='default':
                part['annotations'] = {**part.get('annotations',{}),'color':color}
    return cells


def cell_colors(cells):
    return [[part.get('annotations',{}).get('color','default') for part in cell] for cell in cells]


def highlight_daily_tables(blocks,step_goal=None,protein_goal=None):
    for block in blocks:
        if block['type']!='table':
            continue
        rows = block['table']['children']
        headers = [plain_text(cell) for cell in rows[0]['table_row']['cells']]
        if len(rows)==2 and headers in SUMMARY_HEADERS:
            row = rows[1]['table_row']
            row['cells'] = daily_table_cells([plain_text(cell) for cell in row['cells']],
                                            step_goal,protein_goal,headers=headers)


def block_payload(block, nested=False):
    if not isinstance(block,dict):
        raise ValueError('Provide each block as an object with a type.')
    kind = block.get('type')
    if kind in TEXT_TYPES:
        if block.keys()-{'type','text','children'}:
            raise ValueError('Text blocks take type, text, and optional children.')
        payload = {'rich_text':text_value(block.get('text',''))}
        if 'children' in block:
            if nested or kind not in NESTED_TEXT_TYPES:
                raise ValueError('Append nested content to its parent in a separate call.')
            payload['children'] = block_batch(block['children'],nested=True)
    elif kind=='table':
        if block.keys()-{'type','rows','header'} or type(block.get('header',True)) is not bool:
            raise ValueError('Tables take type, rows, and an optional boolean header.')
        if nested:
            raise ValueError('Create the outer block, then append the table to it in a separate call.')
        rows = block.get('rows')
        if not isinstance(rows,list) or not 1<=len(rows)<=100:
            raise ValueError('Provide 1–100 table rows, including a header row if needed.')
        daily = len(rows)==2 and rows[0] in SUMMARY_HEADERS and isinstance(rows[1],list) and len(rows[1])==len(rows[0])
        if daily:
            rows = [rows[0],daily_row(daily_cells_by_header(rows[0],rows[1]),rows[0])]
        cells = [table_cells(row) for row in rows]
        if daily:
            cells[1] = daily_table_cells(rows[1],headers=rows[0])
        width = len(cells[0])
        if any(len(row)!=width for row in cells):
            raise ValueError('All table rows must have the same number of cells.')
        payload = {'table_width':width,'has_column_header':block.get('header',True),
                   'children':[{'type':'table_row','table_row':{'cells':row}} for row in cells]}
    elif kind=='table_row':
        if block.keys()-{'type','cells'}:
            raise ValueError('Table rows take type and cells.')
        payload = {'cells':table_cells(block.get('cells'))}
    elif kind=='divider':
        if block.keys()-{'type'}:
            raise ValueError('Dividers take only type.')
        payload = {}
    else:
        raise ValueError('Use paragraph, toggle, heading_1–3, list item, quote, divider, table, or table_row.')
    return {'type':kind,kind:payload}


def block_batch(blocks, nested=False):
    if not isinstance(blocks,list) or not 1<=len(blocks)<=100:
        raise ValueError('Provide 1–100 content blocks per call.')
    return [block_payload(block,nested) for block in blocks]


def plain_text(items):
    return ''.join(item.get('plain_text',item.get('text',{}).get('content','')) for item in items)


def timestamped_rich_text(items):
    """Add note line breaks while preserving text annotations and links."""
    from .notes import INLINE_TIMESTAMP

    if any(item.get('type') != 'text' for item in items):
        return None
    segments = [item['text']['content'] for item in items]
    edits = list(INLINE_TIMESTAMP.finditer(''.join(segments)))
    if not edits:
        return None
    output = []
    start = 0
    for item, segment in zip(items, segments):
        end = start + len(segment)
        cursor = start
        parts = []
        for edit in edits:
            if edit.start() < end and edit.end() > start:
                parts.append(segment[cursor-start:max(edit.start(), start)-start])
                if edit.start() >= start:
                    parts.append('\n\n')
                cursor = min(edit.end(), end)
        parts.append(segment[cursor-start:])
        content = ''.join(parts)
        for offset in range(0, len(content), 2000):
            writable = {'type':'text', 'text':{**item['text'],'content':content[offset:offset+2000]}}
            if 'annotations' in item:
                writable['annotations'] = item['annotations']
            output.append(writable)
        start = end
    return output


def heading_day(block):
    kind = block['type']
    if kind not in ('heading_1','heading_2','heading_3'):
        return None
    text = plain_text(block[kind].get('rich_text',[]))
    try:
        return datetime.strptime(text,'%a, %d %b %Y').date().isoformat()
    except ValueError:
        return None


def heading_week_end(block):
    if block['type']!='heading_3':
        return None
    text = plain_text(block['heading_3'].get('rich_text',[]))
    if not text.startswith(WEEKLY_SUMMARY_PREFIX):
        return None
    try:
        return datetime.strptime(text.rsplit(' – ',1)[1],'%d %b %Y').date().isoformat()
    except (IndexError,ValueError):
        return None


def page_section_position(blocks,day,weekly=False):
    """Insert newest-first days and place completed summaries between weeks."""
    week = week_end_for_day(date.fromisoformat(day)).isoformat()
    for index,block in enumerate(blocks):
        heading = heading_day(block)
        summary = heading_week_end(block)
        older_day = heading is not None and (heading<=day if weekly else heading<day)
        older_summary = summary is not None and summary<week
        if older_day or older_summary:
            if index==0:
                return {'type':'start'}
            return {'type':'after_block','after_block':{'id':blocks[index-1]['id']}}
    return {'type':'end'}


def summarize(block):
    kind = block['type']
    value = block.get(kind,{})
    result = {'id':block['id'],'type':kind,'has_children':block.get('has_children',False)}
    if kind in TEXT_TYPES:
        result['text'] = plain_text(value.get('rich_text',[]))
    elif kind=='table':
        result['width'] = value['table_width']
        result['header'] = value.get('has_column_header',False)
    elif kind=='table_row':
        result['cells'] = [plain_text(cell) for cell in value['cells']]
    elif 'title' in value:
        result['title'] = value['title']
    return result


def page_blocks(notion, request, store=None):
    operation = request['operation']
    if operation=='append':
        children = block_batch(request['blocks'])
        highlight_daily_tables(children,protein_goal=protein_target(store))
    id,block = scoped_block(notion,request.get('block_id'))
    path = '/blocks/'+id
    if operation=='list':
        size = request.get('page_size',50)
        if type(size) is not int or not 1<=size<=100:
            raise ValueError('Choose a page size from 1 to 100.')
        params = {'page_size':size}
        if request.get('cursor'):
            params['start_cursor'] = request['cursor']
        result = notion.api('GET',path+'/children',params=params)
        return {'parent_id':id,'blocks':[summarize(item) for item in result['results']],
                'next_cursor':result.get('next_cursor')}
    if operation=='append':
        # An anchor is read in this parent before using it in a write.
        body = {'children':children,'notifications':{'mode':'silent'}}
        at_start = request.get('at_start',False)
        if type(at_start) is not bool or (at_start and request.get('after_block_id')):
            raise ValueError('Choose either at_start or an after_block_id.')
        if request.get('after_block_id'):
            anchor_id = page_id(request['after_block_id'])
            anchor = notion.api('GET','/blocks/'+anchor_id)
            parent = anchor.get('parent',{})
            if parent.get(parent.get('type'))!=id or anchor.get('in_trash'):
                raise ValueError('Choose an anchor block directly inside the destination.')
            body['position'] = {'type':'after_block','after_block':{'id':anchor_id}}
        elif id==notion.parent and (day:=heading_day(children[0])) and sum(
            heading_day(item) is not None for item in children
        )==1:
            existing = list(notion.paginate('GET',path+'/children'))
            if any(heading_day(item)==day for item in existing):
                raise ValueError('That date already exists. Read and update its existing section.')
            body['position'] = {'type':'start'} if at_start else page_section_position(existing,day)
            if store is not None:
                highlight_daily_tables(children,store.get('garmin_step_goal:'+day),protein_target(store))
        elif at_start:
            body['position'] = {'type':'start'}
        result = notion.api('PATCH',path+'/children',json=body)
        if 'results' not in result:
            raise RemoteError('Notion did not return the new block IDs. Read the destination before retrying.')
        return {'parent_id':id,'blocks':[summarize(item) for item in result['results']]}
    if block is None or block['type'] not in EDITABLE_TYPES:
        raise ValueError('Choose an editable content block inside the Budugu page.')
    kind = block['type']
    if operation=='update':
        if sum(request.get(key) is not None for key in ('text','cells','header'))!=1:
            raise ValueError('Supply one edit to text, cells, or the header setting.')
        if kind in TEXT_TYPES and request.get('text') is not None:
            value = {'rich_text':text_value(request['text'])}
        elif kind=='table_row' and request.get('cells') is not None:
            cells = request['cells']
            current = block.get('table_row',{}).get('cells',[])
            daily = False
            # Accept existing nutrition-only and historical summary payloads.
            if isinstance(cells,list) and len(cells) in SUMMARY_HEADERS_BY_WIDTH and len(current) in SUMMARY_HEADERS_BY_WIDTH:
                parent = block['parent'].get('block_id')
                if parent:
                    rows = notion.api('GET','/blocks/'+parent+'/children',params={'page_size':1})['results']
                    if rows and rows[0]['type']=='table_row' and rows[0]['id']!=id:
                        headers = [plain_text(cell) for cell in rows[0]['table_row']['cells']]
                        if headers in SUMMARY_HEADERS:
                            values = daily_cells_by_header(headers,[plain_text(cell) for cell in current])
                            incoming = headers if len(cells)==len(headers) else SUMMARY_HEADERS_BY_WIDTH[len(cells)]
                            values.update(daily_cells_by_header(incoming,cells))
                            cells = daily_row(values,headers)
                            daily = True
            value = {'cells':daily_table_cells(cells,protein_goal=protein_target(store),
                                               existing=current,preserve_unknown=True,headers=headers)
                     if daily else table_cells(cells)}
        elif kind=='table' and type(request.get('header')) is bool:
            value = {'has_column_header':request['header']}
        else:
            raise ValueError('Supply text, table row cells, or a table header setting for the selected block.')
        response = notion.api('PATCH',path,json={kind:value})
        return summarize(response)
    if operation=='archive':
        if request.get('confirmed') is not True:
            raise ValueError('Confirm the specific block with the owner before archiving it.')
        response = notion.api('DELETE',path)
        return {'id':response['id'],'in_trash':response.get('in_trash',response.get('archived',False))}
    raise ValueError('Choose list, append, update, or archive.')
