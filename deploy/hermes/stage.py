import json
import os
import secrets
import signal
import sqlite3
from pathlib import Path

from dotenv import dotenv_values

from budugu.app import Assistant
from budugu.bridge import Bridge
from budugu.clients import OpenRouter
from budugu.store import Store


ETC = Path('/etc/budugu')
HOME = Path('/var/lib/budugu-hermes')
HERMES_PYTHON = '/usr/local/lib/hermes-agent/venv/bin/python'
MODEL = 'deepseek/deepseek-v4.1-flash-1214'


def configure():
    user_id = sqlite3.connect('file:/var/lib/budugu/state.sqlite?mode=ro',uri=True).execute(
        "SELECT value FROM settings WHERE key='owner'").fetchone()
    if not user_id or not isinstance(owner := json.loads(user_id[0]),int) or owner<=0:
        raise SystemExit('Existing Telegram pairing is required.')
    token = dotenv_values(ETC/'budugu.env')['TELEGRAM_BOT_TOKEN']
    existing = ETC/'hermes-bridge.env'
    secret = dotenv_values(existing).get('BUDUGU_HERMES_SECRET') if existing.exists() else None
    secret = secret or secrets.token_urlsafe(40)
    existing.write_text(f'BUDUGU_HERMES_SECRET={secret}\n')
    (ETC/'hermes.env').write_text(f'TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_ALLOWED_USERS={owner}\n'
                                  f'TELEGRAM_HOME_CHANNEL={owner}\nTELEGRAM_ALLOWED_CHATS={owner}\nHERMES_TIMEZONE=Asia/Kolkata\n')
    url = 'http://127.0.0.1:18769/v1'
    config = {
        'model': {'default':MODEL,'provider':'custom','base_url':url,'api_key':secret,'context_length':64000},
        'agent': {'max_turns':24,'reasoning_effort':'high'},
        'terminal': {'backend':'local','cwd':str(HOME/'workspace'),'timeout':120},
        'mcp_servers':{'budugu':{'command':HERMES_PYTHON,
            'args':['/opt/budugu/hermes/ledger_mcp.py'],'timeout':55,
            'env':{'HOME':str(HOME),'HERMES_HOME':str(HOME)}}},
        'platform_toolsets':{'telegram':['hermes-telegram','mcp-budugu']},
        'auxiliary':{'vision':{'base_url':url,'api_key':secret,'model':MODEL,'reasoning_effort':'high'}},
        'stt':{'enabled':True,'provider':'openai',
               'openai':{'base_url':url,'api_key':secret,'model':OpenRouter.TRANSCRIPTION_MODEL}},
        'gateway':{'platforms':{'telegram':{'extra':{'group_policy':'disabled'}}}},
    }
    (HOME/'config.yaml').write_text(json.dumps(config,indent=2)+'\n')
    (HOME/'bridge.key').write_text(secret+'\n')
    env = HOME/'.env'
    env.write_text(f'OPENAI_BASE_URL={url}\nOPENAI_API_KEY={secret}\nHERMES_TIMEZONE=Asia/Kolkata\n')
    print('Isolated Hermes configuration prepared for the paired owner.')


def canary():
    key = dotenv_values(ETC/'budugu.env')['OPENROUTER_API_KEY']
    secret = dotenv_values(ETC/'hermes-bridge.env')['BUDUGU_HERMES_SECRET']
    bridge = Bridge(secret,key,Path('/var/lib/budugu/budget.sqlite'))
    store = Store(':memory:')
    checksum = os.environ['BUDUGU_CANARY_ID']
    assistant = Assistant(store,None,None,'',checksum)
    running = True

    def stop(*_args):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM,stop)
    bridge.start()
    while running:
        bridge.process_one(assistant)
    bridge.shutdown()
    bridge.server_close()


if __name__=='__main__':
    import sys
    if len(sys.argv)>1 and sys.argv[1]=='canary':
        canary()
    else:
        configure()
