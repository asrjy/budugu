import argparse
import fcntl
import json
import logging
import os
import signal
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
import requests

# Load the selected environment before shared modules resolve the time zone.
load_dotenv(os.environ.get('BUDUGU_ENV_FILE'),override=False)

from .app import Assistant, ZONE
from .bridge import Bridge
from .clients import BudgetExceeded, OpenRouter, RemoteError, Telegram
from .garmin import GarminSync, GarminPageSync
from .integrations import Connections
from .weekly import WeeklySummarySync
from .sheets import Workbook
from .notion import NotionTracker, CONFIG_KEY
from .store import Store
from .history import run_once
from .personal import tick as tick_personal
from .budget_forecast import check as check_budget
from .recovery import RecoverySync
from .meal_days import checkins as meal_checkins
from .health import check as check_health
from . import insights, study
from .deniki import DenikiServer


log = logging.getLogger('budugu')


def run():
    parser = argparse.ArgumentParser(description='Run Budugu or validate its integrations.')
    parser.add_argument('--check',action='store_true',help='Verify Telegram and configured trackers without polling')
    parser.add_argument('--sync-once',action='store_true',help='Sync the current month without polling')
    parser.add_argument('--worker',action='store_true',help='Run reminders and the private Hermes bridge')
    args = parser.parse_args()
    token = os.environ['TELEGRAM_BOT_TOKEN']
    api_key = os.environ['OPENROUTER_API_KEY']
    spreadsheet = os.environ.get('BUDUGU_SPREADSHEET_ID','')
    state = Path(os.environ.get('BUDUGU_STATE_DIR','.budugu-state'))
    credentials = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')
    if not credentials and os.environ.get('CREDENTIALS_DIRECTORY'):
        candidate = Path(os.environ['CREDENTIALS_DIRECTORY'])/'google-service-account.json'
        credentials = str(candidate) if candidate.is_file() else None
    if bool(spreadsheet)!=bool(credentials):
        raise SystemExit('Configure both a spreadsheet ID and Google service-account credentials, or omit both.')
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock = (state/'process.lock').open('w')
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('Budugu is already running with this state directory.')
    store = Store(state/'state.sqlite')
    tg = Telegram(token)
    budget_path = Path(os.environ.get('BUDUGU_BUDGET_DB') or state/'budget.sqlite')
    budget_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    model = OpenRouter(api_key,budget_path)
    workbook = Workbook(spreadsheet,credentials) if spreadsheet else None
    notion = None
    notion_parent = os.environ.get('NOTION_PARENT_PAGE')
    notion_token = os.environ.get('NOTION_API_KEY')
    if not notion_token and os.environ.get('CREDENTIALS_DIRECTORY'):
        notion_key = Path(os.environ['CREDENTIALS_DIRECTORY'])/'notion-token'
        if notion_key.is_file():
            notion_token = notion_key.read_text().strip()
    if notion_parent and notion_token:
        notion = NotionTracker(notion_token,notion_parent)
        config = notion.read_config(store)
        if not config and not args.check:
            layout = os.environ.get('BUDUGU_NOTION_LAYOUT','page')
            if layout=='page':
                parent = notion.api('GET','/pages/'+notion.parent)
                with store.db:
                    store.set(CONFIG_KEY,{'parent':notion.parent,'url':parent['url'],
                                          'databases':{},'layout':'page'})
                    store.set('page_dirty_days',[row[0] for row in store.db.execute('SELECT DISTINCT day FROM entries ORDER BY day')])
            elif layout=='database':
                notion.setup(store)
            else:
                raise SystemExit('BUDUGU_NOTION_LAYOUT must be page or database.')
        elif config and config.get('layout')!='page' and set(config.get('databases',{}))!= {'daily','entries'} and not args.check:
            notion.setup(store)
    elif notion_parent or notion_token:
        raise SystemExit('Configure both Notion credentials and the parent page.')
    pairing = os.environ.get('BUDUGU_PAIR_CODE','')
    bot = tg.api('getMe')
    if tg.api('getWebhookInfo').get('url'):
        raise SystemExit('The Telegram bot already has an active webhook.')
    if args.check:
        if notion:
            notion.api('GET','/pages/'+notion.parent)
        elif workbook:
            workbook.api('GET',params={'fields':'spreadsheetId'})
        log.info('Verified bot @%s and configured tracker access.',bot['username'])
        return
    if not store.get('owner') and (args.worker or len(pairing)<20):
        raise SystemExit('Run budugu setup to pair an owner, or configure a pairing code of at least 20 characters in standalone mode.')
    deniki = None
    if os.environ.get('BUDUGU_DENIKI_PORT') and not args.sync_once:
        try:
            port = int(os.environ['BUDUGU_DENIKI_PORT'])
            if not 1024 <= port <= 65535:
                raise ValueError('BUDUGU_DENIKI_PORT must be between 1024 and 65535.')
            deniki = DenikiServer(port, state/'state.sqlite', ZONE)
            deniki.start()
        except (ValueError, OSError) as exc:
            raise SystemExit(f'Could not start Deniki sync. {exc}') from exc
    assistant = Assistant(store,tg,model,pairing,spreadsheet,
                          tracker_url=store.get(CONFIG_KEY,{}).get('url') if notion else None,
                          tracker_backend='notion' if notion else 'sheets' if workbook else 'local')
    bridge = None
    miniapp = None
    garmin = None
    garmin_page = None
    weekly = None
    if args.worker:
        bridge = Bridge(os.environ['BUDUGU_HERMES_SECRET'],api_key,budget_path,
                        os.environ.get('CREDENTIALS_DIRECTORY'))
        dashboard_url = os.environ.get('BUDUGU_MINIAPP_URL')
        if dashboard_url:
            from .miniapp import MiniAppServer, validate_url
            try:
                validate_url(dashboard_url)
                port = int(os.environ.get('BUDUGU_MINIAPP_PORT','18772'))
                if not 1024 <= port <= 65535:
                    raise ValueError('BUDUGU_MINIAPP_PORT must be between 1024 and 65535.')
                miniapp = MiniAppServer(port,token,store.get('owner'),bridge.request_ledger)
            except (ValueError,OSError) as exc:
                raise SystemExit(f'Could not start Budugu dashboard. {exc}') from exc
            miniapp.start()
            try:
                tg.api('setChatMenuButton',chat_id=store.get('owner'),
                       menu_button={'type':'web_app','text':'Dashboard','web_app':{'url':dashboard_url}})
            except RemoteError as exc:
                log.warning('Could not register Telegram dashboard menu: %s',exc)
        bridge.start()
    connections = bridge.connections if bridge else Connections(os.environ.get('CREDENTIALS_DIRECTORY'))
    garmin = GarminSync(connections,store,datetime.now(ZONE))
    recovery = RecoverySync(connections)
    assistant.recovery_refresh = lambda now: recovery.tick(store,now,force=True)
    if notion:
        garmin_page = GarminPageSync(notion,garmin)
        weekly = WeeklySummarySync(notion,garmin,garmin_page)
        assistant.dashboard_weekly = weekly.published_summary
    assistant.garmin_refresh = lambda now: garmin.refresh_now(store,now,garmin_page)
    assistant.dashboard_garmin_refresh = lambda now: garmin.refresh_for_dashboard(store,now,recovery)
    if not bridge and garmin.enabled:
        try:
            commands = [command for command in tg.api('getMyCommands') if command['command']!='garmin']
            commands.insert(0,{'command':'garmin','description':'Refresh Garmin and tracker (no AI)'})
            tg.api('setMyCommands',commands=commands[:100])
        except RemoteError as exc:
            log.warning('Could not register Garmin command: %s',exc)
    running = True

    def stop(_signum,_frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    log.info('Budugu started for @%s.',bot['username'])
    if bridge:
        log.info('Tracker worker ready for Hermes.')
    sync_after = 0
    projection_audit_after = 0
    projection_audit_index = 0
    sync_retry = 5
    outgoing_after = 0
    outgoing_retry = 5
    study_retry_after = 0
    health_after = 0
    personal_after = 0
    budget_after = 0
    def retry_sync():
        nonlocal sync_after
        sync_after = 0
        for component in (garmin,garmin_page,weekly):
            if component:
                component.retry_after = 0
    assistant.retry_sync = retry_sync
    while running:
        now = datetime.now(ZONE)
        month = now.strftime('%Y-%m')
        with store.db:
            months = store.get('months',[])
            if month not in months:
                store.touch(month)
            assistant.scheduled(now)
            if time.monotonic()>=personal_after:
                tick_personal(store,now)
                meal_checkins(store,now)
                study.tick(store,now)
                insights.tick(store,now)
                personal_after = time.monotonic()+30
            if time.monotonic()>=budget_after:
                check_budget(store,model,now)
                budget_after = time.monotonic()+3600
            if time.monotonic()>=health_after:
                check_health(store,now,os.environ.get("BUDUGU_BACKUP_STATUS"))
                health_after = time.monotonic()+60
            store.db.execute("DELETE FROM pending WHERE created < datetime('now','-7 days')")
        if garmin:
            garmin.tick(store,now)
        recovery.tick(store,now)
        if garmin_page:
            garmin_page.tick(store)
        if weekly:
            weekly.tick(store,now)
        if (notion or workbook) and time.monotonic()>=sync_after and not (garmin_page and garmin_page.uses_blocks(store)):
            if time.monotonic()>=projection_audit_after:
                with store.db:
                    months=store.get('months',[]) or [month]
                    store.touch(months[projection_audit_index%len(months)])
                projection_audit_index+=1
                projection_audit_after=time.monotonic()+1800
            dirty = store.db.execute('SELECT month FROM dirty_months ORDER BY month LIMIT 1').fetchone()
            if dirty:
                pending_month = dirty['month']
                try:
                    if notion:
                        complete = notion.sync(store,pending_month,max_updates=None if args.sync_once else 10)
                    else:
                        workbook.sync(store,pending_month)
                        complete = True
                    if complete:
                        with store.db:
                            known = store.get('months',[])
                            store.set('months',sorted(set([*known,pending_month])))
                            store.db.execute('DELETE FROM dirty_months WHERE month=?',(pending_month,))
                        log.info('Synced %s month %s.',assistant.tracker_backend,pending_month)
                    sync_retry = 5
                except (RemoteError,requests.RequestException) as exc:
                    safe_error = str(exc) if isinstance(exc,RemoteError) else type(exc).__name__
                    log.warning('Tracker sync delayed: %s',safe_error)
                    sync_after = time.monotonic()+sync_retry
                    sync_retry = min(sync_retry*2,300)
                    if args.sync_once:
                        raise SystemExit('Could not sync workbook.')
        if args.sync_once:
            return
        owner = store.get('owner')
        if owner and time.monotonic()>=outgoing_after:
            for row in list(store.db.execute('SELECT * FROM outbox ORDER BY id LIMIT 12')):
                try:
                    if row['study_delivery']:
                        if time.monotonic() < study_retry_after:
                            continue
                        message = study.delivery(store,row['study_delivery'],datetime.now(ZONE))
                        if message:
                            tg.api('sendMessage',chat_id=owner,**message)
                    else:
                        markup = json.loads(row['markup']) if row['markup'] else None
                        deniki_card = markup and any(button.get('callback_data','').startswith('dn:')
                                                    for buttons in markup.get('inline_keyboard', []) for button in buttons)
                        tg.api('sendMessage',chat_id=owner,text=row['body'],
                               **({'reply_markup':markup} if markup and (not bridge or deniki_card) else {}))
                    with store.db:
                        store.db.execute('DELETE FROM outbox WHERE id=?',(row['id'],))
                    outgoing_retry = 5
                except (RemoteError, ValueError) as exc:
                    log.warning('%s',exc)
                    if row['study_delivery']:
                        study_retry_after = time.monotonic()+30
                        continue
                    outgoing_after = time.monotonic()+outgoing_retry
                    outgoing_retry = min(outgoing_retry*2,300)
                    break
        if bridge:
            bridge.process_one(assistant,workbook,notion)
            continue
        try:
            updates = tg.api('getUpdates',offset=store.get('offset',0),timeout=6,
                             allowed_updates=['message','callback_query'],limit=20)
        except RemoteError as exc:
            if '409' in str(exc):
                log.error('Telegram reports another active consumer for this token.')
                raise SystemExit(2)
            log.warning('%s',exc)
            time.sleep(5)
            continue
        for update in updates:
            offset = update['update_id']+1
            try:
                with store.db:
                    run_once(store.db,f"telegram:{update['update_id']}",update,
                             lambda: assistant.update(update,datetime.now(ZONE)))
                    store.set('offset',offset)
            except (BudgetExceeded,RemoteError,ValueError,KeyError,TypeError) as exc:
                log.warning('Update failed: %s',type(exc).__name__)
                incoming = update.get('message') or (update.get('callback_query') or {}).get('message') or {}
                with store.db:
                    store.set('offset',offset)
                    if incoming.get('chat',{}).get('id')==store.get('owner'):
                        if isinstance(exc,BudgetExceeded):
                            store.say('AI calls are paused for the budget or credit balance. /today, /memory, and scheduled reminders still work.')
                        elif isinstance(exc,ValueError):
                            store.say('I could not apply that. '+str(exc)[:180])
                        else:
                            store.say('I could not complete that request. Try again in a moment.')
    if miniapp:
        miniapp.shutdown()
        miniapp.server_close()
    if deniki:
        deniki.shutdown()
        deniki.server_close()
    if bridge:
        bridge.shutdown()
        bridge.server_close()


if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
    try:
        run()
    except (KeyError,RemoteError,requests.RequestException) as exc:
        logging.error('Startup failed: %s',type(exc).__name__)
        raise SystemExit(1) from None
