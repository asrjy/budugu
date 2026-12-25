"""Render the canonical ledger into a fresh Notion one-page tracker."""
import json
from datetime import date

from .clients import RemoteError
from . import projection
from .notes import format_note
from .notion_blocks import numeric_amount
from .notion_blocks import (
    DAILY_HEADERS, NUTRITION_HEADERS, NUTRITION_SUMMARY_HEADERS, GARMIN_HEADERS, SUMMARY_HEADERS,
    extra_daily_values, block_batch, cell_colors, daily_row,
    daily_table_cells, heading_day, heading_week_end, page_section_position,
    plain_text, protein_target, table_cells, timestamped_rich_text,
)


LEGACY_MEAL_HEADERS = ['Meal','Calories (kcal)','Protein (g)','Carbs (g)','Fat (g)']
MEAL_HEADERS = [*LEGACY_MEAL_HEADERS,'Fiber (g)']
NOTE_PREFIX = 'Activity and notes'
MEAL_HEADER_VARIANTS = (MEAL_HEADERS, ['Meal','kcal',*MEAL_HEADERS[2:]])


def equivalent_meals(actual,desired):
    if not actual or len(actual)!=len(desired):
        return False
    def norm(rows):
        return [(' '.join(row[0].casefold().split()),*[numeric_amount(value,'kcal' if i==0 else 'g') if value else None
                     for i,value in enumerate(row[1:])]) for row in rows[1:]]
    return norm(actual)==norm(desired)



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
        values = dict(zip(NUTRITION_HEADERS,nutrition))
        values.update(extra_daily_values(store,day))
        if not self.page.garmin.enabled:
            return NUTRITION_SUMMARY_HEADERS,daily_row(values,NUTRITION_SUMMARY_HEADERS)
        values.update({header:value for header,value in zip(GARMIN_HEADERS,self.page.values(store,day))
                       if value is not None})
        return DAILY_HEADERS,daily_row(values)

    def summary_cells(self,store,day,headers,row,existing):
        goal = protein_target(store)
        return daily_table_cells(row,store.get('garmin_step_goal:'+day),goal,existing=existing,headers=headers)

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
        meal_rows = [MEAL_HEADERS,*[[meal['name'],*[f'{meal[key]:g}' if meal.get(key) is not None else ''
                                                  for key in ('kcal','protein','carbs','fat','fiber')]]
                                  for meal in meals]]
        notes = []
        for row in entries:
            value = json.loads(row['body'])
            if row['kind']=='note':
                notes.append(format_note(value))
            elif row['kind']=='track' and row['tracker_id'] in tracker_labels:
                label = tracker_labels[row['tracker_id']]
                if not label.startswith('Garmin '):
                    notes.append(f'{label}: {value}')
        text = NOTE_PREFIX+('\n'+'\n'.join(notes) if notes else '')
        children = list(self.notion.paginate('GET','/blocks/'+toggle+'/children'))
        note = next((b for b in children if b['type']=='paragraph'
                     and plain_text(b['paragraph']['rich_text']).startswith(NOTE_PREFIX)),None)
        observed_note = plain_text(note['paragraph']['rich_text']) if note else None
        if (note or notes) and projection.begin(store,day,'notes',observed_note,text):
            if note and observed_note!=text:
                rich = timestamped_rich_text(note['paragraph']['rich_text']) if format_note(observed_note)==text else None
                paragraph = {'rich_text':rich} if rich else block_batch([{'type':'paragraph','text':text}])[0]['paragraph']
                self.notion.api('PATCH','/blocks/'+note['id'],json={'paragraph':paragraph})
            elif not note:
                self.append(toggle,[{'type':'paragraph','text':text}],{'type':'start'})
            readback = list(self.notion.paginate('GET','/blocks/'+toggle+'/children'))
            if not any(b['type']=='paragraph' and plain_text(b['paragraph']['rich_text'])==text for b in readback):
                raise RemoteError('Could not verify managed notes.')
            projection.verified(store,day,'notes',text)
        previous = None
        current = None
        for child in children:
            if child['type']=='table' and child['table']['table_width'] in (len(MEAL_HEADERS),len(LEGACY_MEAL_HEADERS)):
                rows = self.page.table_rows(child['id'])
                if rows and rows[0][1] in MEAL_HEADER_VARIANTS:
                    if current:
                        raise RemoteError('Multiple managed meal tables found.')
                    current = (child['id'],rows)
                elif rows and rows[0][1]==LEGACY_MEAL_HEADERS:
                    previous = child['id']
        actual = [r[1] for r in current[1]] if current else None
        if current:
            meal_rows[0] = actual[0]
        legacy_equivalent = False
        if previous and not current:
            actual = [r[1] for r in self.page.table_rows(previous)]
            legacy_equivalent = equivalent_meals([r+[''] for r in actual],
                                                  [r[:5]+[''] for r in meal_rows])
        if not current and not meals and not previous:
            return
        if not projection.begin(store,day,'meals',actual,meal_rows,
                                equivalent=legacy_equivalent or equivalent_meals(actual,meal_rows)):
            return
        if current:
            table,rows = current
            if actual!=meal_rows:
                self.sync_rows(table,rows,meal_rows)
        else:
            result = self.append(toggle,[{'type':'table','rows':meal_rows}],
                                 {'type':'after_block','after_block':{'id':previous}} if previous else None)
            table = next((b['id'] for b in result.get('results',[]) if b['type']=='table'),None)
            if not table:
                raise RemoteError('Could not locate the created meal table.')
        observed = [r[1] for r in self.page.table_rows(table)]
        if observed!=meal_rows:
            raise RemoteError('Could not verify the meal table.')
        projection.verified(store,day,'meals',observed)
        if previous:
            self.notion.api('DELETE','/blocks/'+previous)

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
            if block['type']=='table' and block['table']['table_width'] in {len(h) for h in SUMMARY_HEADERS}:
                rows = self.page.table_rows(block['id'])
                if rows and rows[0][1]==headers:
                    summary = (block,rows)
                elif rows and rows[0][1] in SUMMARY_HEADERS:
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
        actual_summary = [r[1] for r in rows]
        desired_summary = [headers,row]
        if projection.begin(store,day,'summary',actual_summary,desired_summary):
            if rows[1][1]!=row or cell_colors(rows[1][2])!=cell_colors(cells):
                self.notion.api('PATCH','/blocks/'+rows[1][0],json={'table_row':{'cells':cells}})
            observed = [r[1] for r in self.page.table_rows(block['id'])]
            if observed!=desired_summary:
                raise RemoteError('Could not verify the updated summary layout.')
            projection.verified(store,day,'summary',observed)
            if previous:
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
