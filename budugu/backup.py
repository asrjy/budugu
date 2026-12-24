"""Encrypted, verifiable instance backups. No Telegram or model calls."""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from zoneinfo import ZoneInfo


NAME = re.compile(r'^budugu-(\d{8}T\d{6}Z)-[a-f0-9]{8}\.tar\.gz\.gpg$')
SQLITE_HEADER = b'SQLite format 3\x00'
MANIFEST = 'manifest.json'


def digest(path, algorithm='sha256'):
    result = hashlib.new(algorithm)
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def command(args, timeout=300):
    # Do not print subprocess output: provider diagnostics can contain private paths.
    result = subprocess.run(args, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f'{Path(args[0]).name} failed (exit {result.returncode}).')
    return result.stdout


def snapshot_database(source, destination):
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True, timeout=30)) as original:
        with closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)
            if copy.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('SQLite snapshot failed its integrity check.')
    shutil.copymode(source, destination)


def snapshot_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open('rb') as handle:
        is_database = handle.read(len(SQLITE_HEADER)) == SQLITE_HEADER
    if is_database:
        snapshot_database(source, destination)
    else:
        # Cron and profile files can be changed by a running assistant. Retry a
        # changing file so an archive never contains a torn copy of that file.
        for _ in range(3):
            before = source.stat()
            shutil.copy2(source, destination)
            after = source.stat()
            if (before.st_mtime_ns, before.st_size, before.st_ino) == (
                after.st_mtime_ns, after.st_size, after.st_ino
            ):
                break
        else:
            raise ValueError('A backup source is changing during capture. Retry the backup.')
    return {'sha256': digest(destination), 'size': destination.stat().st_size,
            'sqlite': is_database}


def excluded(relative, patterns):
    name = PurePosixPath(relative).name
    return (name.endswith(('-wal', '-shm', '-journal', '.pyc'))
            or name in ('__pycache__', 'process.lock', 'gateway.lock', 'auth.lock',
                        'gateway.pid', 'kanban.db.init.lock')
            or any(fnmatch.fnmatchcase(relative, pattern) for pattern in patterns))


def collect(sources, staging, patterns=()):
    files = {}
    skipped_links = []
    for label, path in sources.items():
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', label):
            raise ValueError('Backup source labels must be simple directory names.')
        root = Path(path).expanduser().resolve(strict=True)
        target = staging/'data'/label
        if root.is_file():
            relative = f'data/{label}/{root.name}'
            files[relative] = snapshot_file(root, staging/relative)
            continue
        if not root.is_dir():
            raise ValueError('Backup sources must be regular files or directories.')
        if staging.is_relative_to(root):
            raise ValueError('Backup staging must be outside the source directory.')
        target.mkdir(parents=True, exist_ok=True)
        for directory, folders, names in os.walk(root, followlinks=False):
            for name in list(folders):
                item = Path(directory)/name
                relative = f'{label}/{item.relative_to(root).as_posix()}'
                if item.is_symlink():
                    skipped_links.append(relative)
                    folders.remove(name)
                elif excluded(relative, patterns):
                    folders.remove(name)
                else:
                    (target/item.relative_to(root)).mkdir(parents=True, exist_ok=True)
            for name in names:
                item = Path(directory)/name
                relative = f'{label}/{item.relative_to(root).as_posix()}'
                if excluded(relative, patterns):
                    continue
                if item.is_symlink():
                    skipped_links.append(relative)
                    continue
                if item.is_file():
                    destination = staging/'data'/relative
                    files[f'data/{relative}'] = snapshot_file(item, destination)
    return {'version': 1, 'created_utc': datetime.now(timezone.utc).isoformat(),
            'files': files, 'skipped_symlinks': skipped_links}


def verify_tree(root):
    manifest = json.loads((root/MANIFEST).read_text())
    if manifest.get('version') != 1 or not isinstance(manifest.get('files'), dict):
        raise ValueError('Unsupported backup manifest.')
    actual = {p.relative_to(root).as_posix() for p in (root/'data').rglob('*') if p.is_file()}
    if actual != set(manifest['files']):
        raise ValueError('Backup manifest does not match the extracted file list.')
    for relative, expected in manifest['files'].items():
        path = root/relative
        if path.stat().st_size != expected['size'] or digest(path) != expected['sha256']:
            raise ValueError('Backup file failed its integrity check.')
        if expected.get('sqlite'):
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
                if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise ValueError('Restored SQLite database is corrupt.')
    return manifest


def extract_archive(archive, destination):
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tarfile.open(archive, 'r:gz') as tar:
        seen = set()
        for member in tar:
            relative = PurePosixPath(member.name)
            if (relative.is_absolute() or '..' in relative.parts or not relative.parts
                    or relative.parts[0] not in ('data', MANIFEST)
                    or relative in seen or not (member.isdir() or member.isfile())):
                raise ValueError('Unsafe backup archive member.')
            seen.add(relative)
            target = destination.joinpath(*relative.parts)
            if member.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            else:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tar.extractfile(member) as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o700 if member.mode & 0o100 else 0o600)
    return verify_tree(destination)


def gpg_arguments(home):
    return ['gpg', '--homedir', str(Path(home).expanduser()), '--batch', '--no-tty']


def create_backup(sources, output_dir, gpg_home, recipient, patterns=()):
    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = f'budugu-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{os.urandom(4).hex()}.tar.gz.gpg'
    with tempfile.TemporaryDirectory(prefix='.budugu-backup-', dir=output_dir) as directory:
        temporary = Path(directory)
        staging = temporary/'staging'
        staging.mkdir(mode=0o700)
        manifest = collect(sources, staging, patterns)
        (staging/MANIFEST).write_text(json.dumps(manifest, indent=2))
        archive = temporary/'snapshot.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            tar.add(staging/MANIFEST, arcname=MANIFEST)
            tar.add(staging/'data', arcname='data')
        extract_archive(archive, temporary/'verify')
        encrypted = temporary/name
        command(gpg_arguments(gpg_home)+['--trust-model', 'always', '--recipient', recipient,
                                       '--output', str(encrypted), '--encrypt', str(archive)])
        encrypted.chmod(0o600)
        encrypted.replace(output_dir/name)
    return output_dir/name


def restore_backup(archive, destination, gpg_home):
    destination = Path(destination).expanduser().resolve()
    if destination.exists():
        raise ValueError('Restore destination must be a new directory.')
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.budugu-restore-', dir=destination.parent) as directory:
        temporary = Path(directory)
        decrypted = temporary/'snapshot.tar.gz'
        command(gpg_arguments(gpg_home)+['--output', str(decrypted), '--decrypt', str(archive)])
        manifest = extract_archive(decrypted, temporary/'restored')
        if destination.exists():
            raise ValueError('Restore destination already exists.')
        (temporary/'restored').rename(destination)
    return manifest


def retention(names, zone=None):
    """Newest archive in seven daily, four weekly and three monthly periods."""
    zone = zone or ZoneInfo(os.environ.get('BUDUGU_TIMEZONE','UTC'))
    candidates = []
    for name in names:
        match = NAME.fullmatch(name)
        if match:
            try:
                candidates.append((datetime.strptime(match[1], '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc).astimezone(zone), name))
            except ValueError:
                continue
    keep = set()
    for key, count in ((lambda dt: dt.date(), 7),
                       (lambda dt: dt.isocalendar()[:2], 4),
                       (lambda dt: (dt.year, dt.month), 3)):
        periods = set()
        for stamp, name in sorted(candidates, reverse=True):
            period = key(stamp)
            if period not in periods and len(periods) < count:
                periods.add(period)
                keep.add(name)
    return {name for _, name in candidates} - keep


def remote_arguments(config):
    return ['rclone', '--config', str(Path(config).expanduser())]


def upload_backup(archive, remote, config):
    if not re.fullmatch(r'[\w-]+:[^/][^:]*', remote) or '..' in PurePosixPath(remote.split(':', 1)[1]).parts:
        raise ValueError('Use a dedicated backup subfolder, such as drive:Budugu-backups.')
    remote = remote.rstrip('/')
    args = remote_arguments(config)
    command(args+['copyto', str(archive), f'{remote}/{archive.name}', '--checksum'], timeout=900)
    objects = json.loads(command(args+['lsjson', remote, '--files-only', '--hash']))
    found = next((row for row in objects if row.get('Name') == archive.name), None)
    if (not found or found.get('Size') != archive.stat().st_size
            or found.get('Hashes', {}).get('MD5', '').lower() != digest(archive, 'md5')):
        raise ValueError('Uploaded backup failed its size or checksum verification.')
    for name in sorted(retention(row.get('Name', '') for row in objects)):
        command(args+['deletefile', f'{remote}/{name}'])


def status_write(path, result):
    if path:
        path = Path(path)
        temporary = path.with_name(path.name+'.tmp')
        temporary.write_text(json.dumps(result)+'\n')
        temporary.replace(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    create = sub.add_parser('create')
    create.add_argument('--source', action='append', required=True, metavar='LABEL=PATH')
    create.add_argument('--exclude', action='append', default=[])
    create.add_argument('--output-dir', required=True)
    create.add_argument('--gpg-home', required=True)
    create.add_argument('--recipient', required=True)
    create.add_argument('--remote')
    create.add_argument('--rclone-config')
    create.add_argument('--status-file')
    restore = sub.add_parser('restore')
    restore.add_argument('archive')
    restore.add_argument('destination')
    restore.add_argument('--gpg-home', required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    result = {'checked_utc': datetime.now(timezone.utc).isoformat(), 'local_ok': False, 'remote_ok': False}
    try:
        if args.operation == 'restore':
            manifest = restore_backup(Path(args.archive).resolve(), args.destination, args.gpg_home)
            print(f'Safely restored and verified {len(manifest["files"])} files in an isolated directory.')
            return 0
        if bool(args.remote) != bool(args.rclone_config):
            raise ValueError('Remote and rclone configuration must be supplied together.')
        sources = dict(value.split('=', 1) for value in args.source)
        if len(sources) != len(args.source):
            raise ValueError('Backup source labels must be unique.')
        archive = create_backup(sources, args.output_dir, args.gpg_home, args.recipient, args.exclude)
        result.update(local_ok=True, size=archive.stat().st_size, archive=archive.name,
                      remote_configured=bool(args.remote))
        if args.remote:
            upload_backup(archive, args.remote, args.rclone_config)
            result['remote_ok'] = True
        for name in retention(path.name for path in archive.parent.iterdir() if path.is_file()):
            (archive.parent/name).unlink()
        print(f'Created verified encrypted backup ({archive.stat().st_size:,} bytes).'+
              (' Remote upload verified.' if args.remote else ''))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError, tarfile.TarError, KeyError) as error:
        result['error'] = type(error).__name__
        print(f'Backup operation failed ({type(error).__name__}).', file=sys.stderr)
        return 1
    finally:
        if args.operation == 'create':
            status_write(args.status_file, result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
