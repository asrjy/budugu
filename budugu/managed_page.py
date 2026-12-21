"""Render the canonical ledger into a fresh Notion one-page tracker."""
import json
from datetime import date

from .clients import RemoteError
from .notion_blocks import (
    DAILY_HEADERS, NUTRITION_HEADERS, GARMIN_HEADERS, block_batch, cell_colors, daily_row,
    daily_table_cells, heading_day, heading_week_end, numeric_amount, page_section_position,
    plain_text, protein_target, table_cells,
)


MEAL_HEADERS = ['Meal','Calories (kcal)','Protein (g)','Carbs (g)','Fat (g)']
NOTE_PREFIX = 'Activity and notes'


class ManagedPage:
    """A new tracker uses ledger totals and keeps stable daily and meal table IDs."""
    def __init__(self,page):
        self.page = page
        self.notion = page.notion

    def append(self,parent,blocks,position=None):
        body = {'children':block_batch(blocks),'notifications':{'mode':'silent'}}
        if position:
            body['position'] = position
        return self.notion.api('PATCH','/blocks/'+parent+'/children',json=body)

    def daily_section(self,day):
        blocks = list(self.notion.paginate('GET','/blocks/'+self.notion.parent+'/children'))
        start = next((i for i,block in enumerate(blocks) if heading_day(block)==day),None)
        if start is None:
            return blocks,None,[]
        end = next((i for i in range(start+1,len(blocks))
                    if heading_day(blocks[i]) or heading_week_end(blocks[i])),len(blocks))
        return blocks,blocks[start],blocks[start+1:end]

    def desired_summary(self,store,day):
        totals = store.totals(day)
        nutrition = [f'{totals["kcal"]:g} kcal',*[f'{totals[key]:g} g' for key in ('protein','carbs','fat')]]
        if not self.page.garmin.enabled:
            return NUTRITION_HEADERS,nutrition
        values = dict(zip(NUTRITION_HEADERS,nutrition))
        values.update({header:value for header,value in zip(GARMIN_HEADERS,self.page.values(store,day))
                       if value is not None})
        return DAILY_HEADERS,daily_row(values)

    def summary_cells(self,store,day,headers,row,existing):
        goal = protein_target(store)
        if headers==DAILY_HEADERS:
            return daily_table_cells(row,store.get('garmin_step_goal:'+day),goal,existing=existing)
        cells = table_cells(row)
        protein = numeric_amount(row[1],'g')
        if goal is not None and protein is not None and protein>=goal:
            for part in cells[1]:
                part['annotations'] = {'color':'green_background'}
        return cells

    def sync_rows(self,table,existing,desired):
        for index,(row_id,current,_) in enumerate(existing[:len(desired)]):
            if current!=desired[index]:
                self.notion.api('PATCH','/blocks/'+row_id,json={'table_row':{'cells':table_cells(desired[index])}})
        missing = desired[len(existing):]
        if missing:
            self.append(table,[{'type':'table_row','cells':row} for row in missing])
        # Verify the requested rows before archiving rows deleted from the ledger.
        verified = self.page.table_rows(table)
        if [row[1] for row in verified[:len(desired)]]!=desired:
            raise RemoteError('Could not verify the meal table update.')
        for row_id,_,_ in verified[len(desired):]:
            self.notion.api('DELETE','/blocks/'+row_id)

    def sync_notes(self,store,day,toggle):
        entries = store.entries(day)
        tracker_labels = {r['id']:r['label'] for r in store.trackers()}
        meals = [json.loads(r['body']) for r in entries if r['kind']=='meal']
        meal_rows = [MEAL_HEADERS,*[[meal['name'],*[f'{meal[key]:g}' for key in ('kcal','protein','carbs','fat')]]
                                  for meal in meals]]
        notes = []
        for row in entries:
            value = json.loads(row['body'])
            if row['kind']=='note':
                notes.append(str(value))
            elif row['kind']=='track' and row['tracker_id'] in tracker_labels:
                label = tracker_labels[row['tracker_id']]
                if not label.startswith('Garmin '):
                    notes.append(f'{label}: {value}')
        text = NOTE_PREFIX+('\n'+'\n'.join(notes) if notes else '')
        children = list(self.notion.paginate('GET','/blocks/'+toggle+'/children'))
        note = next((b for b in children if b['type']=='paragraph'
                     and plain_text(b['paragraph']['rich_text']).startswith(NOTE_PREFIX)),None)
        if note:
            if plain_text(note['paragraph']['rich_text'])!=text:
                self.notion.api('PATCH','/blocks/'+note['id'],json={'paragraph':block_batch([{'type':'paragraph','text':text}])[0]['paragraph']})
        elif notes:
            self.append(toggle,[{'type':'paragraph','text':text}],{'type':'start'})
        for child in children:
            if child['type']=='table' and child['table']['table_width']==len(MEAL_HEADERS):
                rows = self.page.table_rows(child['id'])
                if rows and rows[0][1]==MEAL_HEADERS:
                    if [row[1] for row in rows]!=meal_rows:
                        self.sync_rows(child['id'],rows,meal_rows)
                    return
        if meals:
            self.append(toggle,[{'type':'table','rows':meal_rows}])

    def render(self,store,day):
        headers,row = self.desired_summary(store,day)
        blocks,heading,section = self.daily_section(day)
        if heading is None:
            title = date.fromisoformat(day).strftime('%a, %d %b %Y')
            self.append(self.notion.parent,[{'type':'heading_2','text':title},
                {'type':'table','rows':[headers,row]},{'type':'toggle','text':'Notes'}],
                page_section_position(blocks,day))
            _,heading,section = self.daily_section(day)
        if heading is None:
            raise RemoteError('Could not locate the newly created daily section.')
        summary = None
        previous = None
        for block in section:
            if block['type']=='table' and block['table']['table_width'] in (len(DAILY_HEADERS),len(NUTRITION_HEADERS)):
                rows = self.page.table_rows(block['id'])
                if rows and rows[0][1]==headers:
                    summary = (block,rows)
                elif rows and rows[0][1] in (DAILY_HEADERS,NUTRITION_HEADERS):
                    previous = block
        if summary is None:
            self.append(self.notion.parent,[{'type':'table','rows':[headers,row]}],
                        {'type':'after_block','after_block':{'id':previous['id'] if previous else heading['id']}})
            # Recover the created ID by reading the page on the next pass.
            raise RemoteError('Daily table created; verifying on the next sync.')
        block,rows = summary
        if len(rows)!=2:
            raise RemoteError(f'The daily summary for {day} needs one data row.')
        cells = self.summary_cells(store,day,headers,row,rows[1][2])
        if rows[1][1]!=row or cell_colors(rows[1][2])!=cell_colors(cells):
            self.notion.api('PATCH','/blocks/'+rows[1][0],json={'table_row':{'cells':cells}})
        if previous:
            verified = self.page.table_rows(block['id'])
            if [r[1] for r in verified]!=[headers,row]:
                raise RemoteError('Could not verify the updated summary layout.')
            self.notion.api('DELETE','/blocks/'+previous['id'])
        toggle = next((b for b in section if b['type']=='toggle'
                       and plain_text(b['toggle']['rich_text'])=='Notes'),None)
        if toggle is None:
            self.append(self.notion.parent,[{'type':'toggle','text':'Notes'}],
                        {'type':'after_block','after_block':{'id':block['id']}})
            _,_,section = self.daily_section(day)
            toggle = next((b for b in section if b['type']=='toggle'
                           and plain_text(b['toggle']['rich_text'])=='Notes'),None)
        if toggle is None:
            raise RemoteError('Could not locate daily Notes.')
        self.sync_notes(store,day,toggle['id'])
