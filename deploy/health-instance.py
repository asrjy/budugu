#!/usr/bin/env python3
"""Read only Budugu service and cron health and deliver deduplicated incidents."""
import json
import os
import subprocess
from datetime import datetime,timezone
from pathlib import Path

import requests
from dotenv import dotenv_values


STATE=Path('/var/lib/budugu-backup')
PROFILE=Path('/var/lib/budugu-hermes')
LEDGER=Path('/var/lib/budugu').resolve()


def active(service):
    return subprocess.run(['systemctl','is-active','--quiet',service]).returncode==0


def write_status():
    path=Path('/var/backups/budugu/status.json')
    if not path.exists():
        return
    try:
        backup=json.loads(path.read_text())
    except (ValueError,OSError):
        return
    allowed={name:backup.get(name) for name in ('checked_utc','local_ok','remote_ok','remote_configured')}
    marker=Path('/var/lib/budugu-backup-export/transfer-status.json')
    if marker.is_file():
        try:
            allowed['offsite_verified_utc']=json.loads(marker.read_text()).get('verified_utc')
        except (ValueError,OSError):
            pass
    target=LEDGER/'backup-health.json'
    temporary=target.with_name('.backup-health.tmp')
    temporary.write_text(json.dumps(allowed)+'\n')
    temporary.chmod(0o600)
    owner=LEDGER.stat()
    os.chown(temporary,owner.st_uid,owner.st_gid)
    temporary.replace(target)


def relay(name,healthy,detail,critical=False):
    key=(PROFILE/'bridge.key').read_text().strip()
    r=requests.post('http://127.0.0.1:18769/ledger',
        headers={'Authorization':'Bearer '+key},json={'method':'health_report','name':name,
        'healthy':healthy,'detail':detail,'critical':critical},timeout=20)
    r.raise_for_status()
    if 'error' in r.json():
        raise ValueError('Health report rejected.')


def direct_worker_alert(healthy):
    marker=STATE/'worker-incident.json'
    old=json.loads(marker.read_text()) if marker.exists() else {}
    if old.get('active',False)==(not healthy):
        return
    # Read only the credentials needed to notify the paired owner. Never log them.
    worker=dotenv_values('/etc/budugu/budugu.env')
    gateway=dotenv_values('/etc/budugu/hermes.env')
    owner=gateway.get('TELEGRAM_HOME_CHANNEL') or worker.get('BUDUGU_OWNER_ID')
    token=worker.get('TELEGRAM_BOT_TOKEN')
    if not owner or not token:
        return
    content='Budugu recovery: the tracker worker is running again.' if healthy else 'Budugu needs attention: the tracker worker is unavailable.'
    response=requests.post(f'https://api.telegram.org/bot{token}/sendMessage',json={'chat_id':owner,'text':content},timeout=15)
    if response.ok and response.json().get('ok'):
        marker.write_text(json.dumps({'active':not healthy,'at':datetime.now(timezone.utc).isoformat()}))


def main():
    os.umask(0o077)
    write_status()
    worker=active('budugu.service')
    try:
        direct_worker_alert(worker)
    except (ValueError,OSError,requests.RequestException):
        pass
    if not worker:
        return 1
    try:
        relay('Telegram gateway',active('budugu-hermes.service'),'Hermes Telegram gateway is unavailable.',critical=True)
        jobs=json.loads((PROFILE/'cron/jobs.json').read_text())
        rows=jobs.get('jobs',[]) if isinstance(jobs,dict) else jobs
        failed=[row for row in rows if row.get('enabled') and row.get('last_status') not in (None,'ok','success')]
        relay('scheduled Hermes jobs',not failed,f'{len(failed)} enabled scheduled jobs reported a failure.')
    except (ValueError,OSError,requests.RequestException):
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
