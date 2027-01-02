import json
import os
import uuid
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from mcp.server.fastmcp import FastMCP


mcp = FastMCP('Budugu tracker')


def call(method, **arguments):
    if method in ('apply_action','deniki_log_expense'):
        arguments['operation_id'] = arguments.get('operation_id') or uuid.uuid4().hex
    payload = json.dumps({'method':method,**arguments}).encode()
    bridge_url = os.environ.get('BUDUGU_BRIDGE_URL','http://127.0.0.1:18769').rstrip('/')
    request = Request(bridge_url+'/ledger',data=payload,headers={
        'Content-Type':'application/json','Authorization':'Bearer '+(Path(os.environ.get('HERMES_HOME',Path.home()))/'bridge.key').read_text().strip(),
    })
    try:
        with urlopen(request,timeout=50) as response:
            return json.load(response)
    except URLError:
        return {'error':'The Budugu tracker is temporarily unavailable. Read it before retrying a write.'}


@mcp.tool()
def read_entries(start: str = '', end: str = '') -> dict:
    """Find entries and meal totals by inclusive YYYY-MM-DD dates in the configured local time zone. Omit dates for today."""
    return call('read_entries',start=start,end=end)


@mcp.tool()
def read_settings() -> dict:
    """Get local time, active tracker backend and URL, tracker IDs, memory, reminders and preferences."""
    return call('read_settings')


@mcp.tool()
def deniki_options() -> dict:
    """Read Deniki's active spending categories, payment sources, and explicit default source."""
    return call('deniki_options')


@mcp.tool()
def deniki_read(start: str = '', end: str = '') -> dict:
    """Read synced Deniki expenses and exact totals for an inclusive date range. Defaults to today."""
    return call('deniki_read',start=start,end=end)


@mcp.tool()
def deniki_log_expense(amount_paise: int, payee: str, category: str = '', source: str = '', note: str = '',
                       day: str = '', operation_id: str = '', tags: list[str] | None = None,
                       review: bool = False, owner_text: str = '') -> dict:
    """Capture a Deniki expense. Use integer paise (450 INR is 45000 paise).

    Pass the payee as supplied. The gateway supplies owner_text so the worker can read explicit
    category and source labels or show their pickers. Pass explicit tag names only. Omit day for today.
    Optional review shows the Telegram card even for a complete expense.
    The result indicates whether it was queued or sent for review.
    """
    return call('deniki_log_expense',operation_id=operation_id,owner_text=owner_text,expense={
        'amount_paise':amount_paise,'payee':payee,'category':category,'source':source,'note':note,'day':day,
        'tags':tags or [],'review':review,
    })


@mcp.tool()
def list_deleted() -> dict:
    """List recently deleted tracker entries and their IDs for restoration."""
    return call('list_deleted')


@mcp.tool()
def apply_action(action: dict, operation_id: str = '') -> dict:
    """Apply a single operation to the tracker. Read the budugu-tracker skill for each action's fields.

    For meals, prefer the typed log_meal tool. Use day (YYYY-MM-DD) for past dates.
    Supports meal, track, note, update_note, delete_entry, restore_entry, layout,
    move_entry, reminder, cancel, memory, forget, undo_memory, meal_logging, checkins, apply and drop.
    """
    return call('apply_action',action=action,operation_id=operation_id)


@mcp.tool()
def log_meal(name: str, kcal: float | None = None, protein: float | None = None,
             carbs: float | None = None, fat: float | None = None,
             day: str = '', entry_id: int | None = None, assumption: str = '',
             price_inr: float | None = None, price_estimated: bool | None = None,
             preview: bool = False, fiber: float | None = None, slot: str = '',
             sources: list[dict] | None = None, ingredients: list[dict] | None = None,
             confidence: str = '', food_version_id: str = '', operation_id: str = '', occurrence: int = 1,
             summary: str | None = None, note: str | None = None, items: list[dict] | None = None) -> dict:
    """Calculate and log a meal from items, or log supplied totals in kcal and grams.

    Prefer items with amount, unit, and either fdc_id from a USDA search or a saved
    food_version_id. For a label use food, amount, unit, source {name, url}, and
    reference {amount, unit, kcal, protein, carbs, fat, optional fiber} on the label's basis.
    For items, omit all manual nutrition fields. Otherwise pass kcal, protein, carbs and fat.

    Use day=YYYY-MM-DD for a meal eaten on a previous or future date. Omit day
    for today or to preserve an existing meal's date when editing through entry_id.
    To change only an existing entry's date, use move_entry. Set preview for an
    estimate without logging. The owner's automatic/confirm preference applies.

    Aim for a 2–5 word dish name. Use summary (up to 120 characters) for the main
    components and note (up to 1000 characters) for portions or preparation details.
    Omit these fields to keep them on a correction, or pass empty text to clear them.
    """
    action = {'type':'meal','name':name,'assumption':assumption,'preview':preview}
    for key,value in [('kcal',kcal),('protein',protein),('carbs',carbs),('fat',fat),('items',items),
                      ('entry_id',entry_id),('price_inr',price_inr),('price_estimated',price_estimated),
                      ('fiber',fiber),('sources',sources),('ingredients',ingredients)]:
        if value is not None:
            action[key] = value
    if summary is not None:
        action['summary'] = summary
    if note is not None:
        action['note'] = note
    if day:
        action['day'] = day
    if slot:
        action['slot'] = slot
    if confidence:
        action['confidence'] = confidence
    if food_version_id:
        action['food_version_id'] = food_version_id
    return call('apply_action',action=action,operation_id=operation_id)


@mcp.tool()
def move_entry(entry_id: int, day: str, operation_id: str = '') -> dict:
    """Move an existing meal, note, or habit record to an explicit YYYY-MM-DD day.

    Preserves the entry ID and values, and refreshes both affected month tabs.
    Locate the entry with read_entries first. Can be retried without duplicating it.
    """
    return call('apply_action',action={'type':'move_entry','entry_id':entry_id,'day':day},operation_id=operation_id)


@mcp.tool()
def meal_skip(slot: str, day: str = '', skipped: bool = True, operation_id: str = '') -> dict:
    """Resolve an explicitly skipped breakfast, lunch or dinner. Silence is never a skip."""
    action = {'type':'meal_skip','slot':slot,'skipped':skipped}
    if day:
        action['day'] = day
    return call('apply_action',action=action,operation_id=operation_id)


@mcp.tool()
def read_history(limit: int = 20, entity: str = '', key: str = '') -> dict:
    """Inspect managed record changes with exact previous and current values."""
    return call('read_history',limit=limit,entity=entity or None,key=key or None)


@mcp.tool()
def undo_change(history_id: int | None = None, expected_latest_id: int | None = None, operation_id: str = '') -> dict:
    """Reverse the latest supported change or an identified historical change. Refuses conflicts."""
    return call('apply_action',action={'type':'undo_change','history_id':history_id,'expected_latest_id':expected_latest_id},operation_id=operation_id)


@mcp.tool()
def projection_conflicts() -> dict:
    """Read preserved discrepancies between managed Notion content and the canonical ledger."""
    return call('projection_conflicts')


@mcp.tool()
def resolve_projection(day: str, component: str, operation_id: str = '') -> dict:
    """After owner authorization, queue restoration of the ledger projection for a conflicting summary, meals or notes component.
    For importing a manual correction, first apply the verified changes to the appropriate typed ledger entries, then restore the projection.
    """
    return call('apply_action',action={'type':'restore_projection','day':day,'component':component},operation_id=operation_id)


@mcp.tool()
def save_record(kind: str, title: str, body: dict, id: str = '', status: str = '',
                operation_id: str = '') -> dict:
    """Create or change a commitment, knowledge item, goal, food reference, automation draft or workflow draft.
    Read the personal-assistant skill for schemas. Food updates create immutable versions.
    """
    action={'type':'record_save','kind':kind,'title':title,'body':body}
    if id:
        action['id']=id
    if status:
        action['status']=status
    return call('apply_action',action=action,operation_id=operation_id)


@mcp.tool()
def find_records(kind: str = '', status: str = '', query: str = '', limit: int = 30) -> dict:
    """Find saved personal records or active learned preferences from any conversation."""
    return call('record_search',kind=kind,status=status,query=query,limit=limit)


@mcp.tool()
def change_record_status(id: str, status: str, confirmed: bool = False, operation_id: str = '') -> dict:
    """Complete, pause, archive or resume a saved record. Automation activation requires owner confirmation;
    a workflow must first pass dry-run validation.
    """
    return call('apply_action',action={'type':'record_transition','id':id,'status':status,'confirmed':confirmed},operation_id=operation_id)


@mcp.tool()
def delete_record(id: str, operation_id: str = '') -> dict:
    """Delete an owner-selected saved record; its previous version is retained in change history."""
    return call('apply_action',action={'type':'record_delete','id':id},operation_id=operation_id)


@mcp.tool()
def goal_progress() -> dict:
    """Read progress on active goals, with known measurement coverage."""
    return call('goal_progress')


@mcp.tool()
def estimate_saved_food(id: str, amount: float, unit: str) -> dict:
    """Scale a verified food or recipe version in its saved unit, retaining nutritional sources."""
    return call('food_estimate',id=id,amount=amount,unit=unit)


@mcp.tool()
def trend_analysis(start: str, end: str, metrics: list[str] | None = None) -> dict:
    """Compare a period to the preceding equally long period. Returns only meaningful changes with sufficient coverage.
    Use exact inclusive dates for 7, 30, 90 days or a custom period.
    """
    return call('trend_analysis',start=start,end=end,metrics=metrics)


@mcp.tool()
def refresh_recovery() -> dict:
    """Import available recent Garmin recovery values now, without paid inference."""
    return call('refresh_recovery')


@mcp.tool()
def recovery_readings(start: str, end: str) -> dict:
    """Read imported Garmin sleep, HRV and Body Battery values with timestamps and units."""
    return call('recovery_readings',start=start,end=end)


@mcp.tool()
def learn_preference(scope: str, name: str, value: str, evidence: str, explicit: bool = False,
                     operation_id: str = '', evidence_id: str = '') -> dict:
    """Record explicit corrections or distinct evidence of safe preferences. Repeated consistent evidence is needed for inference."""
    return call('apply_action',action={'type':'learn_preference','scope':scope,'name':name,'value':value,'evidence':evidence,'explicit':explicit,'evidence_id':evidence_id},operation_id=operation_id)


@mcp.tool()
def forget_learning(id: str, operation_id: str = '') -> dict:
    """Archive an unwanted learned preference or workflow and suppress repeated inference from rejected evidence."""
    return call('apply_action',action={'type':'forget_learning','id':id},operation_id=operation_id)


@mcp.tool()
def observe_workflow(title: str, body: dict, evidence: str, operation_id: str = '', evidence_id: str = '') -> dict:
    """Record a successful repeated workflow pattern. Three distinct observations can prepare and dry-run a reusable draft."""
    return call('apply_action',action={'type':'observe_workflow','title':title,'body':body,'evidence':evidence,
                'evidence_id':evidence_id},operation_id=operation_id)


@mcp.tool()
def validate_workflow(id: str, operation_id: str = '') -> dict:
    """Execute a workflow's sample cases in isolated in-memory test state with no network writes."""
    return call('apply_action',action={'type':'validate_workflow','id':id},operation_id=operation_id)


@mcp.tool()
def execute_workflow(id: str, inputs: dict, operation_id: str = '') -> dict:
    """Run an active, dry-run validated workflow for the owner's current authorized request."""
    return call('apply_action',action={'type':'execute_workflow','id':id,'inputs':inputs},operation_id=operation_id)


@mcp.tool()
def record_failure(name: str, evidence: str, recovery: str = '', resolved: bool = False, operation_id: str = '') -> dict:
    """Keep concise redacted failure evidence and the verified recovery procedure when available."""
    return call('apply_action',action={'type':'record_failure','name':name,'evidence':evidence,'recovery':recovery,'resolved':resolved},operation_id=operation_id)


@mcp.tool()
def notion_show_layout(dataset: str = 'daily') -> dict:
    """Inspect actual Notion database properties, view IDs, configuration, and sync status.

    Choose daily for totals, habits and notes or entries for individual records.
    Read this before editing a view, and use the returned property names and IDs.
    """
    return call('notion_layout',operation='show',dataset=dataset)


@mcp.tool()
def notion_create_view(dataset: str, name: str, view_type: str = 'table',
                       filter: dict | None = None, sorts: list[dict] | None = None,
                       configuration: dict | None = None) -> dict:
    """Create a Notion database view on daily or entries, with actual Notion API filters and sorts.

    For current layout inspect notion_show_layout. View types include table, board,
    calendar, list, timeline, gallery, chart and dashboard where supported.
    Configuration uses Notion's view API schema.
    """
    return call('notion_layout',operation='create_view',dataset=dataset,name=name,view_type=view_type,
                filter=filter,sorts=sorts,configuration=configuration)


@mcp.tool()
def notion_update_view(dataset: str, view_id: str, name: str | None = None,
                       filter: dict | None = None, sorts: list[dict] | None = None,
                       configuration: dict | None = None, quick_filters: dict | None = None,
                       all_months: bool = False) -> dict:
    """Edit an existing Notion view's name, filter, sort, or presentation configuration.

    Inspect the view first. all_months applies table configuration and sorting to all current
    and future monthly views. For table column order and visibility use notion_arrange_columns.
    """
    return call('notion_layout',operation='update_view',dataset=dataset,view_id=view_id,name=name,filter=filter,
                sorts=sorts,configuration=configuration,quick_filters=quick_filters,all_months=all_months)


@mcp.tool()
def notion_arrange_columns(dataset: str, view_id: str, columns: list[str], all_months: bool = True) -> dict:
    """Set the exact visible table columns in the given order, using their current property names.

    By default the same presentation applies to all past and future month views.
    Set all_months false for a single view. Other columns are hidden in affected views.
    """
    return call('notion_layout',operation='arrange_columns',dataset=dataset,view_id=view_id,columns=columns,
                all_months=all_months)


@mcp.tool()
def notion_update_properties(dataset: str, properties: dict) -> dict:
    """Add custom Notion properties or rename existing fields using Notion's data-source schema.

    For tracked habits or values, use the tracker layout action so daily summaries sync the new field.
    Managed properties can be renamed; use views to hide them. Example for a custom field:
    {"Reflection":{"rich_text":{}}}. Use the property ID and {"name":"New name"} to rename.
    """
    return call('notion_layout',operation='update_properties',dataset=dataset,properties=properties)


@mcp.tool()
def notion_read_records(dataset: str = 'daily', start: str = '', end: str = '') -> dict:
    """Read actual Notion records for up to 31 days. Defaults to today in IST.

    Use this to verify tracker changes reached Notion, and read_entries for canonical records.
    """
    return call('notion_records',dataset=dataset,start=start,end=end)


@mcp.tool()
def notion_list_blocks(parent_id: str = '', cursor: str = '', page_size: int = 50) -> dict:
    """Read direct content blocks on the Budugu Notion page. Omit parent_id for the page itself.

    Use returned block IDs for nested toggles or tables, and next_cursor for the next batch.
    This reads page content. The layout tools manage database views separately.
    """
    return call('notion_page_blocks',operation='list',block_id=parent_id,cursor=cursor,page_size=page_size)


@mcp.tool()
def notion_append_blocks(blocks: list[dict], parent_id: str = '', after_block_id: str = '',
                         at_start: bool = False) -> dict:
    """Add content to the Budugu Notion page or an existing content block within it.

    Omit parent_id for the page. A single new daily section is automatically placed
    newest-first. Use at_start=True to prepend other content, or after_block_id
    to insert after a specified block. Otherwise content is appended at the end.
    Supply e.g. {"type":"toggle","text":"December 20"} or
    {"type":"paragraph","text":"Daily total: 1800 kcal"}. For a table use
    {"type":"table","rows":[["Meal","Calories"],["Lunch","500"]],"header":true}.
    Add a table to an existing date toggle with a second call using its ID.
    Check the destination before retrying after an interrupted write.
    """
    return call('notion_page_blocks',operation='append',block_id=parent_id,blocks=blocks,
                after_block_id=after_block_id,at_start=at_start)


@mcp.tool()
def notion_update_block(block_id: str, text: str | None = None,
                        cells: list[str] | None = None, header: bool | None = None) -> dict:
    """Edit text on a content block, cells on an existing table row, or the table header setting.

    Read the block and use its actual ID. An empty string clears text. Keep each table row
    the same width as its table. For the ten-column daily summary read the row first.
    Send four nutrition cells (intake, protein, carbs, fat) to preserve Garmin values,
    or all ten cells in the table's displayed order. The calorie offset and its highlights
    are calculated automatically, and goal highlights are maintained by the worker.
    Update children separately from the parent toggle.
    """
    return call('notion_page_blocks',operation='update',block_id=block_id,text=text,cells=cells,header=header)


@mcp.tool()
def notion_archive_block(block_id: str, confirmed: bool = False) -> dict:
    """Move a specific Budugu page content block to Notion's trash after owner confirmation.

    List blocks first and confirm the exact block with the owner. Archiving a toggle
    also archives its nested content. This tool works on page content blocks only.
    """
    return call('notion_page_blocks',operation='archive',block_id=block_id,confirmed=confirmed)


@mcp.tool()
def inspect_workbook(first_row: int, last_row: int = 0, month: str = '',
                     first_column: str = 'A', last_column: str = 'Z') -> dict:
    """Read actual Google Sheets cells. Choose up to 40 rows and 26 columns.

    Omit the month for the current tab and the last row for a single row. Use this
    for sheet discrepancies, unexpected cells, and verifying writes after sync.
    """
    return call('inspect_workbook',month=month,first_row=first_row,last_row=last_row or first_row,
                first_column=first_column,last_column=last_column)


@mcp.tool()
def repair_workbook(first_row: int, last_row: int = 0, month: str = '',
                    clear_repetitions: bool = False) -> dict:
    """Restore managed cells to the tracker values in a verified row or span.

    Use after inspecting the live cells. Set clear_repetitions if the owner wants
    to remove stray copies of a row label in G to Z on the compact layout.
    """
    return call('repair_workbook',month=month,first_row=first_row,last_row=last_row or first_row,
                clear_repetitions=clear_repetitions)


@mcp.tool()
def workbook_layout(operation: str, layout: dict | None = None, month: str = '', draft_id: int = 0) -> dict:
    """Show, preview, apply, or discard a redesign of all tracker month tabs.

    For preview, read the workbook-design skill for the accepted layout fields and choose a
    sample month. Show the owner the returned preview. Apply requires the draft_id and an
    explicit owner approval of that specific preview. Use show for sync status.
    """
    return call('workbook_layout',operation=operation,layout=layout,month=month,draft_id=draft_id)


@mcp.tool()
def list_connections() -> dict:
    """List configured external APIs and their available methods."""
    return call('list_connections')


@mcp.tool()
def get_connected_api(connection: str, path: str, query: dict | None = None) -> dict:
    """Fetch data using a configured API credential. Example: hevy, /v1/workouts/count.

    For Garmin use /usersummary-service/v2/dailysummaries with startDate and endDate
    (local YYYY-MM-DD, inclusive). Other documented Garmin Personal API GET paths
    are supported. Pass query parameters separately. Results come from the live API.
    """
    return call('get_connected_api',connection=connection,path=path,query=query or {})


@mcp.tool()
def get_openrouter_usage() -> dict:
    """Get actual USD spending for the configured OpenRouter key.

    Daily/weekly/monthly figures use OpenRouter's UTC periods. The remaining
    allowance is the key's own limit, when set, rather than the account balance.
    """
    return call('get_openrouter_usage')


@mcp.tool()
def search_web(query: str, domains: list[str] | None = None) -> dict:
    """Search the live web through OpenRouter and return an answer with actual source URLs.

    Use this for web questions and to look up nutrition facts before estimating meals.
    For nutrition, include the exact food, brand or cooked/raw form and the serving basis.
    Optionally restrict the search to at most five domain names.
    """
    return call('search_web',query=query,domains=domains or [])


@mcp.tool()
def lookup_food_nutrition(food: str | list[str], refresh: bool = False, compact: bool = False) -> dict:
    """Search USDA for one or up to six generic foods. Include the cooked or raw form.

    Use compact=true for meal calculations and pass selected fdc_ids to log_meal.
    Full matches contain nutrient values per 100 g. Use search_web for brands or unmatched foods.
    """
    return call('lookup_food_nutrition',food=food,refresh=refresh,compact=compact)


@mcp.tool()
def calculate_portions(items: list[dict]) -> dict:
    """Scale and add source nutrition values for a meal. This tool performs arithmetic only.

    Each item has food, amount, reference_amount, unit (g, ml, serving, or piece),
    kcal, protein, carbs, fat, and optional fiber in grams. Nutrients are the values at reference_amount.
    Supply reference_unit when the source's unit differs; only compatible mass or
    volume units can be converted. For a meal preview or write, prefer log_meal with items.
    """
    return call('calculate_portions',items=items)


@mcp.tool()
def study_plan(action: str = '', value: str = '', operation_id: str = '') -> dict:
    """Get the Spaced Sets plan or act on the user's explicit learning preference.

    Empty action reads the plan. Setup value is 'WEEKDAY WEEKEND' minutes. Time
    value is minutes for today. Focus, pause, and resume take an existing source
    name. Later takes HH:MM in the user's local time. New offers an unseen card
    from the library. Skip ends prompts today. Prefer the web link for review.
    """
    allowed = {'', 'setup', 'time', 'focus', 'pause', 'resume', 'later', 'new', 'skip'}
    if action not in allowed:
        return {'error':'Unknown study command.'}
    return call('command',command='study',args=f'{action} {value}'.strip(),
                operation_id=operation_id or uuid.uuid4().hex)


@mcp.tool()
def study_card(action: str, fields: dict, explicit: bool = False, operation_id: str = '') -> dict:
    """Search, create, or edit owner study cards. Set explicit only for a direct user request.

    Search fields use query. Create accepts title, optional url, source and notes.
    Edit requires card_id and version from search. Send only changed fields.
    Use append_note or append_reference to preserve existing material. Ask about
    ambiguous targets. When proposing a change return the draft and approval
    command to the owner. Never grade or change due dates.
    """
    return call('study_card',action=action,fields=fields,explicit=explicit,
                operation_id=operation_id or uuid.uuid4().hex)


if __name__=='__main__':
    mcp.run(transport='stdio')
