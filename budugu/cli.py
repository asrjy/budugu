"""Portable setup, owner pairing, and supervised Hermes/worker launch."""
import argparse
import fcntl
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import sysconfig
import time
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

import requests
import yaml
from dotenv import load_dotenv

from .clients import OpenRouter, RemoteError, Telegram
from .config import bridge_port, local_zone, monthly_budget
from .store import Store


def load_environment(path):
    path = Path(path).expanduser().resolve()
    load_dotenv(path,override=False)
    os.environ['BUDUGU_ENV_FILE'] = str(path)
    for key in ('TELEGRAM_BOT_TOKEN','OPENROUTER_API_KEY'):
        if not os.environ.get(key):
            raise ValueError(f'Set {key} in your environment file.')
    for key in ('BUDUGU_STATE_DIR','BUDUGU_HERMES_HOME','BUDUGU_BUDGET_DB','GOOGLE_APPLICATION_CREDENTIALS'):
        if os.environ.get(key):
            os.environ[key] = str(Path(os.environ[key]).expanduser().resolve())
    state = Path(os.environ.get('BUDUGU_STATE_DIR') or '.budugu-state').resolve()
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    os.environ['BUDUGU_STATE_DIR'] = str(state)
    local_zone()
    monthly_budget()
    bridge_port()
    return state


def hermes_python():
    explicit = os.environ.get('BUDUGU_HERMES_PYTHON')
    candidates = [Path(explicit).expanduser()] if explicit else []
    if not explicit:
        executable = shutil.which('hermes')
        if executable:
            candidates.append(Path(executable).resolve().parent/'python')
        root = Path.home()/'.hermes'/'hermes-agent'
        candidates.extend((root/'venv/bin/python',root/'.venv/bin/python',
                           Path('/usr/local/lib/hermes-agent/venv/bin/python')))
    for candidate in candidates:
        if not candidate.is_file():
            continue
        # Keep the virtual environment's executable path, even when it is a symlink.
        candidate = candidate.absolute()
        result = subprocess.run([str(candidate),'-c',
            'from hermes_cli.main import main; from telegram.ext import Updater; from mcp.server.fastmcp import FastMCP'],
            capture_output=True,timeout=20)
        if result.returncode==0:
            return candidate
    raise ValueError('Install Hermes Agent first, then set BUDUGU_HERMES_PYTHON to its virtualenv Python if needed.')


def asset_directory():
    source = Path(__file__).resolve().parent.parent/'deploy'/'hermes'
    if not source.is_dir():
        source = Path(sysconfig.get_path('data'))/'share'/'budugu'/'hermes'
    if not (source/'gateway.py').is_file():
        raise ValueError('Budugu Hermes assets are missing. Reinstall the package.')
    return source


def profile_directory(state):
    return Path(os.environ.get('BUDUGU_HERMES_HOME') or state/'hermes').resolve()


def configure_profile(state,owner,python):
    home = profile_directory(state)
    runtime = home/'runtime'
    workspace = home/'workspace'
    for directory in (home,runtime,workspace,home/'skills',home/'scripts'):
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    source = asset_directory()
    for name in ('gateway.py','ledger_mcp.py','telegram_commands.py','operation_identity.py'):
        shutil.copyfile(source/name,runtime/name)
    if not (home/'SOUL.md').exists():
        shutil.copyfile(source/'SOUL.md',home/'SOUL.md')
    report = home/'scripts'/'daily_token_report.py'
    if not report.exists():
        shutil.copyfile(source/'scripts'/'daily_token_report.py',report)
        report.chmod(0o700)
    for skill in (source/'skills').glob('*/SKILL.md'):
        target = home/'skills'/skill.parent.name/'SKILL.md'
        if not target.exists():
            target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            shutil.copyfile(skill,target)
    secret_file = home/'bridge.key'
    if not secret_file.exists():
        secret_file.write_text(secrets.token_urlsafe(40)+'\n')
    secret_file.chmod(0o600)
    secret = secret_file.read_text().strip()
    url = f'http://127.0.0.1:{bridge_port()}'
    config_file = home/'config.yaml'
    config = yaml.safe_load(config_file.read_text()) or {} if config_file.exists() else {}
    config.setdefault('model',{}).update(default=OpenRouter.MODEL,provider='custom',base_url=url+'/v1',
                                        api_key=secret,context_length=64000)
    config.setdefault('agent',{}).setdefault('max_turns',24)
    config['agent'].setdefault('reasoning_effort','high')
    config.setdefault('terminal',{}).update(backend='local',cwd=str(workspace))
    config.setdefault('mcp_servers',{})['budugu'] = {
        'command':str(python),'args':[str(runtime/'ledger_mcp.py')],'timeout':55,
        'env':{'HERMES_HOME':str(home),'BUDUGU_BRIDGE_URL':url},
    }
    config.setdefault('platform_toolsets',{})['telegram']=['hermes-telegram','mcp-budugu']
    config.setdefault('auxiliary',{})['vision']={'base_url':url+'/v1','api_key':secret,
                                                'model':OpenRouter.MODEL,'reasoning_effort':'high'}
    config['stt']={'enabled':bool(shutil.which('ffprobe')),'provider':'openai',
                   'openai':{'base_url':url+'/v1','api_key':secret,'model':OpenRouter.TRANSCRIPTION_MODEL}}
    config.setdefault('gateway',{}).setdefault('platforms',{}).setdefault('telegram',{}).setdefault('extra',{})['group_policy']='disabled'
    config_file.write_text(yaml.safe_dump(config,sort_keys=False,allow_unicode=True))
    config_file.chmod(0o600)
    # Keep upstream credentials in the worker. Hermes receives only the private relay key.
    env = os.environ.copy()
    for key in ('OPENROUTER_API_KEY','NOTION_API_KEY','GARMIN_API_KEY','HEVY_API_KEY',
                'GOOGLE_APPLICATION_CREDENTIALS','CREDENTIALS_DIRECTORY','BUDUGU_HERMES_SECRET',
                'BUDUGU_ENV_FILE','BUDUGU_BUDGET_DB'):
        env.pop(key,None)
    env.update(HOME=str(home),HERMES_HOME=str(home),HERMES_TIMEZONE=str(local_zone()),
               TELEGRAM_ALLOWED_USERS=str(owner),TELEGRAM_ALLOWED_CHATS=str(owner),
               TELEGRAM_HOME_CHANNEL=str(owner),OPENAI_BASE_URL=url+'/v1',OPENAI_API_KEY=secret,
               BUDUGU_BRIDGE_URL=url,PYTHONDONTWRITEBYTECODE='1')
    return home,secret,env


def pair_owner(store,telegram):
    configured = os.environ.get('BUDUGU_OWNER_ID','').strip()
    existing = store.get('owner')
    if configured:
        owner = int(configured)
        if owner<=0 or (existing and existing!=owner):
            raise ValueError('The configured owner ID is invalid or differs from the already paired owner.')
        with store.db:
            store.set('owner',owner)
        return owner
    if existing:
        return existing
    bot = telegram.api('getMe')
    code = secrets.token_urlsafe(24)
    print(f'Open @{bot["username"]} in a private Telegram chat and send this one-time message:')
    print(f'/start {code}',flush=True)
    offset = 0
    deadline = time.monotonic()+300
    while time.monotonic()<deadline:
        updates = telegram.api('getUpdates',offset=offset,timeout=10,allowed_updates=['message'])
        for update in updates:
            offset = update['update_id']+1
            msg = update.get('message',{})
            chat = msg.get('chat',{})
            sender = msg.get('from',{}).get('id')
            if chat.get('type')=='private' and sender==chat.get('id') and msg.get('text')==f'/start {code}':
                with store.db:
                    store.set('owner',sender)
                    store.set('offset',offset)
                telegram.api('getUpdates',offset=offset,timeout=0,limit=1)
                return sender
    raise ValueError('Pairing timed out. Run budugu setup again.')


def check_worker():
    subprocess.run([sys.executable,'-m','budugu','--check'],check=True)
    try:
        response = requests.get('https://openrouter.ai/api/v1/key',
                                headers={'Authorization':'Bearer '+os.environ['OPENROUTER_API_KEY']},
                                timeout=(5,10))
    except requests.RequestException as exc:
        raise RemoteError('Could not verify the OpenRouter key.') from exc
    if not response.ok:
        raise ValueError(f'OpenRouter key check returned HTTP {response.status_code}.')


def setup(state,standalone=False):
    # Verify remote credentials before reserving a one-time owner pairing.
    check_worker()
    with (state/'process.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        store = Store(state/'state.sqlite')
        telegram = Telegram(os.environ['TELEGRAM_BOT_TOKEN'])
        try:
            if telegram.api('getWebhookInfo').get('url'):
                raise ValueError('Remove the existing Telegram webhook before pairing.')
            owner = pair_owner(store,telegram)
        finally:
            store.db.close()
            telegram.session.close()
        if not standalone:
            configure_profile(state,owner,hermes_python())
    print('Setup complete. Run budugu start'+(' --standalone' if standalone else '')+'.')


def start(state,standalone=False):
    store = Store(state/'state.sqlite')
    owner = store.get('owner')
    store.db.close()
    if not owner:
        raise ValueError('Run budugu setup to pair the owner first.')
    if standalone:
        return subprocess.call([sys.executable,'-m','budugu'])
    python = hermes_python()
    home,secret,hermes_env = configure_profile(state,owner,python)
    worker_env = {**os.environ,'BUDUGU_HERMES_SECRET':secret,'PYTHONDONTWRITEBYTECODE':'1'}
    children = []
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,stop)
    try:
        worker = subprocess.Popen([sys.executable,'-m','budugu','--worker'],env=worker_env)
        children.append(worker)
        deadline = time.monotonic()+45
        while time.monotonic()<deadline and not stopped:
            if worker.poll() is not None:
                raise ValueError('Worker exited during startup. Check its output.')
            try:
                response = requests.get(f'http://127.0.0.1:{bridge_port()}/v1/models',
                                        headers={'Authorization':'Bearer '+secret},timeout=2)
                if response.ok:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.5)
        else:
            if stopped:
                return 0
            raise ValueError('The private bridge did not start. Check the configured port.')
        gateway = subprocess.Popen([str(python),str(home/'runtime'/'gateway.py')],
                                   env=hermes_env,cwd=home/'workspace')
        children.append(gateway)
        while not stopped and all(child.poll() is None for child in children):
            time.sleep(0.5)
        return 0 if stopped else 1
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=30)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main():
    parser = argparse.ArgumentParser(description='Set up and run your own Budugu instance.')
    parser.add_argument('--env-file',default='.env',help='Path to the private configuration file')
    parser.add_argument('command',choices=('setup','start','check'))
    parser.add_argument('--standalone',action='store_true',help='Use the lightweight Telegram worker without Hermes')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        state = load_environment(args.env_file)
        if args.command=='setup':
            setup(state,args.standalone)
        elif args.command=='check':
            check_worker()
            print('Configuration checks passed.')
        else:
            return start(state,args.standalone)
    except (ValueError,ZoneInfoNotFoundError,RemoteError,BlockingIOError,subprocess.CalledProcessError,TimeoutError) as exc:
        print(f'Budugu: {exc}',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
