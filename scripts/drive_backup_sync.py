#!/usr/bin/env python3
"""Fetch encrypted recovery points through a restricted SSH key and verify monthly restores."""
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from budugu.backup import NAME, restore_backup, retention


def sync(args):
    drive = Path(args.drive_folder).expanduser()
    if not drive.parent.is_dir():
        raise ValueError('Google Drive is not currently mounted.')
    drive.mkdir(mode=0o700, exist_ok=True)
    private = Path(args.state_dir).expanduser()
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ConnectTimeout=12', '-i', str(Path(args.identity).expanduser()), args.host]
    rows = json.loads(subprocess.check_output(ssh+['list'], timeout=120))
    synced = []
    with tempfile.TemporaryDirectory(prefix='budugu-drive-', dir=private) as directory:
        scratch = Path(directory)
        for row in rows:
            name = row['name']
            if not NAME.fullmatch(name):
                raise ValueError('Invalid export filename.')
            target = drive/name
            if target.is_file() and target.stat().st_size == row['size']:
                with target.open('rb') as source:
                    if hashlib.file_digest(source, 'sha256').hexdigest() == row['sha256']:
                        synced.append(target)
                        continue
            incoming = scratch/name
            with incoming.open('xb') as output:
                subprocess.run(ssh+['fetch '+name], stdout=output, check=True, timeout=600)
            with incoming.open('rb') as source:
                if incoming.stat().st_size != row['size'] or hashlib.file_digest(source, 'sha256').hexdigest() != row['sha256']:
                    raise ValueError('Transferred encrypted backup failed verification.')
            # The Drive mount can be on a separate filesystem. Stage the file
            # within it and rename only after a complete, verified transfer.
            staged = drive/('.'+name+'.part')
            with incoming.open('rb') as source, staged.open('wb') as output:
                for chunk in iter(lambda: source.read(1024*1024), b''):
                    output.write(chunk)
            staged.replace(target)
            synced.append(target)
        if not synced:
            raise ValueError('No encrypted recovery point is available.')
        # Only clean up archives created by the dedicated backup process.
        for name in retention((p.name for p in drive.iterdir() if p.is_file()),ZoneInfo(os.environ.get('BUDUGU_TIMEZONE','Asia/Kolkata'))):
            (drive/name).unlink()
        stamp = datetime.now(timezone.utc).strftime('%Y-%m')
        marker = private/'restore-month'
        if not marker.exists() or marker.read_text().strip() != stamp:
            restored = scratch/'restored'
            restore_backup(max(synced, key=lambda p: p.name), restored, args.gpg_home)
            marker.write_text(stamp+'\n')
        subprocess.run(ssh+['ack '+max(synced, key=lambda p:p.name).name], check=True, timeout=30)
        (private/'sync-status.json').write_text(json.dumps({'verified_utc':datetime.now(timezone.utc).isoformat(),
            'latest':max(synced, key=lambda p:p.name).name, 'monthly_restore':stamp})+'\n')
    print(f'Verified {len(synced)} encrypted recovery points in the Drive folder.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('host','identity','drive-folder','gpg-home','state-dir'):
        parser.add_argument('--'+name, required=True)
    os.umask(0o077)
    sync(parser.parse_args())


if __name__ == '__main__':
    main()
