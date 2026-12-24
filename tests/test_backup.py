import io
import json
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta
from contextlib import closing
from pathlib import Path

from budugu.backup import collect, create_backup, extract_archive, retention, restore_backup, verify_tree


class BackupTests(unittest.TestCase):
    def test_retention_keeps_periods_and_ignores_unrelated_files(self):
        end = datetime(2026, 12, 23, 1)
        names = [f'budugu-{end-timedelta(days=i):%Y%m%dT%H%M%SZ}-00000000.tar.gz.gpg' for i in range(100)]
        deleted = retention([*names, 'unrelated.gpg', 'budugu-20269999T000000Z-00000000.tar.gz.gpg'])
        self.assertFalse(deleted.intersection(names[:7]))
        self.assertNotIn('unrelated.gpg', deleted)
        kept = [name for name in names if name not in deleted]
        self.assertGreaterEqual(len(kept), 7)
        self.assertLessEqual(len(kept), 14)
        self.assertTrue(any('202610' in name for name in kept))

    def test_snapshot_wal_database_and_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'source'
            source.mkdir()
            with closing(sqlite3.connect(source/'state.sqlite')) as db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('CREATE TABLE entries (name TEXT)')
                db.execute('INSERT INTO entries VALUES (?)', ('meal',))
                db.commit()
                (source/'preferences.json').write_text('{"mode":"auto"}')
                (source/'process.lock').touch()
                (source/'poetry.lock').write_text('private dependency versions')
                (source/'outside').symlink_to(root)
                (source/'cache').mkdir()
                (source/'cache'/'large').write_text('cache')
                staging = root/'staging'
                staging.mkdir()
                manifest = collect({'state': source}, staging, ['state/cache'])
                (staging/'manifest.json').write_text(json.dumps(manifest))
                verify_tree(staging)
                self.assertEqual(set(manifest['files']), {'data/state/state.sqlite', 'data/state/preferences.json', 'data/state/poetry.lock'})
                self.assertEqual(manifest['skipped_symlinks'], ['state/outside'])
                with closing(sqlite3.connect(staging/'data/state/state.sqlite')) as restored:
                    self.assertEqual(restored.execute('SELECT name FROM entries').fetchall(), [('meal',)])

    def test_unsafe_tar_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/'malicious.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                entry = tarfile.TarInfo('../outside')
                entry.size = 4
                tar.addfile(entry, io.BytesIO(b'evil'))
            with self.assertRaises(ValueError):
                extract_archive(archive, root/'restored')
            self.assertFalse((root.parent/'outside').exists())

    @unittest.skipUnless(shutil.which('gpg'), 'GPG is required for encrypted backups')
    def test_encrypted_roundtrip_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'source'
            source.mkdir()
            (source/'private.txt').write_text('private example')
            home = root/'keys'
            home.mkdir(mode=0o700)
            subprocess.run(['gpg', '--homedir', str(home), '--batch', '--pinentry-mode', 'loopback',
                            '--passphrase', '', '--quick-generate-key', 'Budugu Test', 'rsa2048', 'encr', '0'],
                           check=True, capture_output=True)
            archive = create_backup({'data': source}, root/'backups', home, 'Budugu Test')
            restored = root/'restored'
            restore_backup(archive, restored, home)
            self.assertEqual((restored/'data/data/private.txt').read_text(), 'private example')
            (restored/'data/data/private.txt').write_text('modified')
            with self.assertRaises(ValueError):
                verify_tree(restored)
