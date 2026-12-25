import calendar
import json
import re
from datetime import date

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials

from .clients import RemoteError
from . import projection
from .notes import format_note
from .workbook_layout import DEFAULT, MONTH, SETTING, daily_rows, width_for


METRICS = ('kcal','protein','carbs','fat')
WIDTH_METADATA = 'budugu_managed_columns'
MAX_WIDTH = 188
PALETTES = {
    'green':((.12,.22,.17),(.18,.32,.24),(.88,.94,.89)),
    'blue':((.14,.23,.37),(.21,.36,.55),(.86,.93,.98)),
    'purple':((.24,.17,.35),(.39,.27,.52),(.93,.89,.97)),
    'slate':((.16,.21,.26),(.27,.34,.41),(.89,.92,.95)),
}


def metric_cells(meal):
    return [meal[key] for key in METRICS]


def month_rows(store, month, layout=None):
    layout = store.get(SETTING,DEFAULT) if layout is None else layout
    if layout['style']=='daily_columns':
        return daily_rows(store,month,layout)
    year, number = map(int, month.split('-'))
    trackers = store.trackers()
    archived = {row['id']:row['label'] for row in store.db.execute('SELECT id,label FROM trackers WHERE active=0')}
    rows = [('title', [date(year,number,1).strftime('%B %Y')]),
            ('columns', ['Activity', 'Details', 'Calories', 'Protein (g)', 'Carbs (g)', 'Fat (g)'])]
    for day in range(1, calendar.monthrange(year,number)[1]+1):
        current = date(year,number,day)
        items = store.entries(current.isoformat())
        totals = metric_cells(store.totals(current.isoformat())) if any(row['kind']=='meal' for row in items) else []
        rows.append(('day', [current.strftime('%a, %d %b'), 'Daily total', *totals]))
        logged = {}
        for row in items:
            payload = json.loads(row['body'])
            if row['kind']=='meal':
                rows.append(('body', ['Meal', payload['name'], *metric_cells(payload)]))
            elif row['kind']=='track':
                logged[row['tracker_id']] = payload
        if not totals:
            rows.append(('body', ['Meals']))
        for tracker in trackers:
            rows.append(('body', [tracker['label'], logged.get(tracker['id'])]))
        for tracker_id,value in logged.items():
            if tracker_id in archived:
                rows.append(('body', [archived[tracker_id]+' (archived)', value]))
        for row in items:
            if row['kind']=='note':
                rows.append(('body',['Note',format_note(json.loads(row['body']))]))
    return rows


def column_label(number):
    label = ''
    while number:
        number,letter = divmod(number-1,26)
        label = chr(65+letter)+label
    return label


def column_number(label):
    if not isinstance(label,str) or not re.fullmatch(r'[A-Z]{1,3}',label.upper()):
        raise ValueError('Use column letters such as A or AA.')
    result = 0
    for letter in label.upper():
        result = result*26+ord(letter)-64
    return result


def managed_columns(tab):
    for item in tab.get('metadata',[]):
        if item['metadataKey']==WIDTH_METADATA:
            width = int(item['metadataValue'])
            if not 6<=width<=MAX_WIDTH:
                raise RemoteError('The worksheet has invalid Budugu layout metadata.')
            return width,item['metadataId']
    return 6,None


class Workbook:
    def __init__(self, spreadsheet, credential_path):
        self.url = 'https://sheets.googleapis.com/v4/spreadsheets/' + spreadsheet
        self.session = AuthorizedSession(Credentials.from_service_account_file(
            credential_path, scopes=['https://www.googleapis.com/auth/spreadsheets']))

    def api(self, method, suffix='', **kwargs):
        response = self.session.request(method, self.url+suffix, timeout=15, **kwargs)
        if not response.ok:
            raise RemoteError(f'Google Sheets returned {response.status_code}')
        return response.json()

    def tabs(self):
        metadata = self.api('GET', params={'fields':
            'sheets(properties(sheetId,title,gridProperties),developerMetadata(metadataId,metadataKey,metadataValue))'})
        return {item['properties']['title']:{**item['properties'],'metadata':item.get('developerMetadata',[])}
                for item in metadata['sheets']}

    def layout_conflicts(self, months, layout, tabs=None):
        tabs = self.tabs() if tabs is None else tabs
        expansions = {}
        for month in months:
            current = tabs.get(month)
            if current is None:
                continue
            previous,_ = managed_columns(current)
            grid = current['gridProperties']
            end = min(width_for(month,layout),grid['columnCount'])
            if end>previous:
                expansions[month] = (previous,end,grid['rowCount'])
        if not expansions:
            return []
        data = self.api('GET',params={
            'ranges':[f"'{month}'!{column_label(previous+1)}1:{column_label(end)}{height}"
                      for month,(previous,end,height) in expansions.items()],
            'includeGridData':'true',
            'fields':'sheets(properties(title),data(rowData(values(userEnteredValue,note)),startColumn),merges)',
        })
        conflicts = []
        for sheet in data['sheets']:
            month = sheet['properties']['title']
            start,end,_ = expansions[month]
            values = (cell for grid in sheet.get('data',[]) for row in grid.get('rowData',[])
                      for cell in row.get('values',[]))
            if any(value.get('userEnteredValue') or value.get('note') for value in values) or any(
                merge.get('startColumnIndex',0)<end and merge.get('endColumnIndex',0)>start
                for merge in sheet.get('merges',[])
            ):
                conflicts.append(month)
        return sorted(conflicts)

    def read_rows(self, month, first, last, start_col=1, end_col=26, tab=None):
        if not isinstance(month,str) or not MONTH.fullmatch(month):
            raise ValueError('Use a monthly tab name in YYYY-MM format.')
        if type(first) is not int or type(last) is not int or not 1 <= first <= last < first+40:
            raise ValueError('Choose up to 40 consecutive sheet rows.')
        if tab is None:
            tab = self.tabs().get(month)
        if tab is None:
            raise ValueError(f'There is no live {month} tab.')
        grid = tab['gridProperties']
        if last>grid['rowCount']:
            raise ValueError(f'The tab has {grid["rowCount"]} rows.')
        end_col = min(end_col,grid['columnCount'])
        if start_col>end_col:
            raise ValueError('Those columns extend past the tab.')
        response = self.api('GET',params={
            'ranges':f"'{month}'!{column_label(start_col)}{first}:{column_label(end_col)}{last}",
            'includeGridData':'true',
            'fields':'sheets(data(rowData(values(userEnteredValue,formattedValue))))',
        })
        grid_data = response['sheets'][0].get('data') or [{}]
        data = grid_data[0].get('rowData',[])
        return tab['sheetId'],[row.get('values',[]) for row in data]

    def inspect(self, month, first, last, first_column='A', last_column='Z'):
        start,end = column_number(first_column),column_number(last_column)
        if not 0<=end-start<26:
            raise ValueError('Choose up to 26 consecutive columns.')
        _, rows = self.read_rows(month,first,last,start,end)
        return {'tab':month,'rows':[
            {'row':first+offset,'cells':{column_label(start+column):cell['formattedValue']
                for column,cell in enumerate(row) if 'formattedValue' in cell}}
            for offset,row in enumerate(rows)
        ]}

    def repair(self, store, month, first, last, clear_repetitions):
        tab = self.tabs().get(month)
        if tab is None:
            raise ValueError(f'There is no live {month} tab.')
        layout = store.get(SETTING,DEFAULT)
        width = width_for(month,layout)
        current_width,metadata = managed_columns(tab)
        if current_width!=width or ((width>6 or metadata is not None) and store.db.execute(
            'SELECT 1 FROM dirty_months WHERE month=?',(month,)
        ).fetchone()):
            raise ValueError('This month is waiting to sync the tracker layout. Check it after syncing.')
        sheet_id, live_rows = self.read_rows(month,first,last,1,max(26,width),tab)
        canonical = month_rows(store,month,layout)
        if last>len(canonical):
            raise ValueError('These rows extend past the generated month layout.')

        def row_update(row, column, values):
            return {'updateCells':{'start':{'sheetId':sheet_id,'rowIndex':row,'columnIndex':column},
                                   'rows':[{'values':values}],'fields':'userEnteredValue'}}

        requests = []
        cleared = []
        for offset, (style,values) in enumerate(canonical[first-1:last]):
            index = first-1+offset
            expected = [cell(values[k] if k<len(values) else None,style).get('userEnteredValue') for k in range(width)]
            before = live_rows[offset] if offset<len(live_rows) else []
            current = [before[k].get('userEnteredValue') if k<len(before) else None for k in range(width)]
            if expected!=current:
                requests.append(row_update(index,0,[{'userEnteredValue':v} if v else {} for v in expected]))
            if clear_repetitions and width==6 and style=='body':
                # Clean repeated copies of the first column after A:F, keeping other cells and formulas.
                label = {'stringValue':values[0]}
                repeated = [k for k in range(6,len(before)) if before[k].get('userEnteredValue')==label]
                if len(repeated)>=3:
                    for k in repeated:
                        requests.append(row_update(index,k,[{}]))
                        cleared.append(f'{column_label(k+1)}{index+1}')
        if requests:
            self.api('POST',':batchUpdate',json={'requests':requests})
        return {'tab':month,'first_row':first,'last_row':last,'updated':bool(requests),
                'repetitions_cleared':cleared}

    def managed_values(self, month, height, width):
        response=self.api('GET',params={'ranges':f"'{month}'!A1:{column_label(width)}{height}",
            'includeGridData':'true','fields':'sheets(data(rowData(values(userEnteredValue))))'})
        data=response['sheets'][0].get('data') or [{}]
        rows=[[item.get('userEnteredValue') for item in row.get('values',[])] for row in data[0].get('rowData',[])]
        return trim_values(rows)

    def sync(self, store, month):
        tabs = self.tabs()
        layout = store.get(SETTING,DEFAULT)
        rows = month_rows(store,month,layout)
        width = width_for(month,layout)
        theme = layout.get('theme','green')
        current = tabs.get(month)
        if current is None:
            height = max(500 if width==6 else 50,len(rows))
            properties = {'title':month,'gridProperties':{'rowCount':height,'columnCount':width,'frozenRowCount':2}}
            reply = self.api('POST', ':batchUpdate', json={'requests':[{'addSheet':{'properties':properties}}]})
            current = reply['replies'][0]['addSheet']['properties']
        elif self.layout_conflicts([month],layout,tabs):
            raise RemoteError(f'The layout for {month} overlaps existing cells outside the managed columns.')
        sheet_id = current['sheetId']
        previous,metadata = managed_columns(current)
        row_count = max(current['gridProperties']['rowCount'],len(rows))
        column_count = max(current['gridProperties']['columnCount'],width,previous)
        desired=trim_values([[cell(values[i] if i<len(values) else None,style,theme).get('userEnteredValue')
                              for i in range(width)] for style,values in rows])
        component=f'sheet:{month}'
        height=current['gridProperties']['rowCount']
        observed=self.managed_values(month,height,min(current['gridProperties']['columnCount'],max(width,previous)))
        if not projection.begin(store,month+'-01',component,observed,desired,equivalent=not observed):
            return
        grid = {'rowCount':row_count,'columnCount':column_count,'frozenRowCount':2,'hideGridlines':True}
        if width>6 or metadata is not None:
            grid['frozenColumnCount'] = 2 if width>6 else 0
        requests = [{'updateSheetProperties': {'properties': {'sheetId':sheet_id,
                     'gridProperties':grid},'fields':f'gridProperties({",".join(grid)})'}},
                    {'updateCells': {'range':{'sheetId':sheet_id,'startRowIndex':0,'endRowIndex':row_count,
                                              'startColumnIndex':0,'endColumnIndex':max(width,previous)},
                                     'rows':[{'values': [cell(values[i] if i<len(values) else None,style,theme)
                                                         for i in range(width)]} for style,values in rows],
                                     'fields':'userEnteredValue,userEnteredFormat'}}]
        if width==6:
            column_sizes = [(0,1,146),(1,2,360),(2,6,102)]
        else:
            stride = 1+len(layout['columns'])
            column_sizes = [(0,1,170),(1,2,95),(2,width,103)]
            column_sizes.extend((index,index+1,205) for index in range(2,width,stride))
        for start,end,pixels in column_sizes:
            requests.append({'updateDimensionProperties':{'range':{'sheetId':sheet_id,'dimension':'COLUMNS',
                'startIndex':start,'endIndex':end},'properties':{'pixelSize':pixels},'fields':'pixelSize'}})
        if metadata is None and width!=6:
            requests.append({'createDeveloperMetadata':{'developerMetadata':{'metadataKey':WIDTH_METADATA,
                'metadataValue':str(width),'location':{'sheetId':sheet_id},'visibility':'DOCUMENT'}}})
        elif metadata is not None and width!=previous:
            requests.append({'updateDeveloperMetadata':{
                'dataFilters':[{'developerMetadataLookup':{'metadataId':metadata}}],
                'developerMetadata':{'metadataValue':str(width)},'fields':'metadataValue'}})
        self.api('POST', ':batchUpdate', json={'requests':requests})
        readback=self.managed_values(month,row_count,max(width,previous))
        if readback!=desired:
            raise RemoteError('Could not verify the managed sheet values.')
        projection.verified(store,month+'-01',component,readback)


def trim_values(rows):
    result=[list(row) for row in rows]
    for row in result:
        while row and row[-1] is None:
            row.pop()
    while result and not result[-1]:
        result.pop()
    return result


def cell(value, style, theme='green'):
    color = dict(zip(('title','columns','day'),PALETTES[theme])).get(style)
    formatting = {'textFormat':{'fontFamily':'Arial','fontSize':14 if style=='title' else 10,
                                 'bold':style!='body'},'verticalAlignment':'MIDDLE','wrapStrategy':'WRAP'}
    if color:
        formatting['backgroundColorStyle'] = {'rgbColor':dict(zip(('red','green','blue'),color))}
    if style in ('title','columns'):
        formatting['textFormat']['foregroundColorStyle'] = {'rgbColor':{'red':1,'green':1,'blue':1}}
    result = {'userEnteredFormat':formatting}
    if value is not None:
        key = 'numberValue' if isinstance(value,(float,int)) and not isinstance(value,bool) else 'stringValue'
        result['userEnteredValue'] = {key: value if key=='numberValue' else str(value)}
    return result
