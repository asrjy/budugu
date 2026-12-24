#!/usr/bin/env python3
"""Forced SSH command: read only encrypted Budugu recovery archives."""
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime,timezone
from pathlib import Path

ROOT = Path('/var/backups/budugu')
NAME = re.compile(r'^budugu-\d{8}T\d{6}Z-[a-f0-9]{8}\.tar\.gz\.gpg$')


def files():
    return sorted(p for p in ROOT.iterdir() if NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink())


def digest(p):
    with p.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def main():
    command = os.environ.get('SSH_ORIGINAL_COMMAND', '')
    if command == 'list':
        print(json.dumps([{'name': p.name, 'size': p.stat().st_size, 'sha256': digest(p)} for p in files()]))
        return 0
    verb, _, name = command.partition(' ')
    if verb == 'ack' and NAME.fullmatch(name) and (ROOT/name).is_file():
        marker=Path('/var/lib/budugu-backup-export/transfer-status.json')
        temporary=marker.with_suffix('.tmp')
        temporary.write_text(json.dumps({'archive':name,'verified_utc':datetime.now(timezone.utc).isoformat()}))
        temporary.replace(marker)
        return 0
    if verb == 'fetch' and NAME.fullmatch(name):
        path = ROOT/name
        if path.is_file() and not path.is_symlink():
            with path.open('rb') as source:
                shutil.copyfileobj(source, sys.stdout.buffer)
            return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
