#!/usr/bin/env python3
"""Make a private, consistent pre-rollout backup on the existing Hermes volume.

This does not restart Hermes, read a provider credential or export private data.
It is a rollback checkpoint for the existing instance, not an independent audit
backup for another instance. Its files follow the existing volume's backup policy.
"""

from datetime import datetime, timezone
import inspect
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import time


def backup(home):
    original_umask = os.umask(0o077)
    target = None
    try:
        source = home / 'state.db'
        if not stat.S_ISREG(source.lstat().st_mode):
            raise ValueError('Expected regular database')
        directory = home / 'operator-backups'
        if directory.exists():
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError('Expected operator-owned private backup directory')
        else:
            directory.mkdir(mode=0o700)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        target = directory / ('native-oidc-' + stamp + '-' + secrets.token_hex(4))
        target.mkdir(mode=0o700)
        destination = target / 'state.db'
        deadline = time.monotonic() + 30

        def progress(_status, _remaining, _total):
            if time.monotonic() > deadline:
                raise TimeoutError('Snapshot deadline')

        read = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        try:
            names = {row[0] for row in read.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if not {'sessions', 'messages'} <= names:
                raise ValueError('Missing conversation tables')
            bytes_needed = read.execute('PRAGMA page_count').fetchone()[0] * read.execute('PRAGMA page_size').fetchone()[0]
            if shutil.disk_usage(home).free < bytes_needed + 64 * 1024 * 1024:
                raise ValueError('Insufficient backup space')
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            write = sqlite3.connect(destination)
            try:
                read.backup(write, pages=256, progress=progress, sleep=0.05)
                write.execute('PRAGMA journal_mode=DELETE')
                if write.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise ValueError('Snapshot integrity failure')
                write.commit()
            finally:
                write.close()
        finally:
            read.close()
        for name in ('config.yaml', 'SOUL.md'):
            current = home / name
            if current.exists():
                if not stat.S_ISREG(current.lstat().st_mode):
                    raise ValueError('Expected regular configuration file')
                fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'wb') as output:
                    output.write(current.read_bytes())
                    output.flush()
                    os.fsync(output.fileno())
        with destination.open('rb') as file:
            os.fsync(file.fileno())
        return target
    except BaseException:
        if target is not None:
            shutil.rmtree(target)
        raise
    finally:
        os.umask(original_umask)


def main():
    program = '''from datetime import datetime,timezone
import json,os,pathlib,secrets,shutil,sqlite3,stat,sys,time
from pathlib import Path
''' + inspect.getsource(backup) + '''
try:
    home=Path(os.environ['HERMES_HOME'])
    if home != Path('/opt/data'): raise ValueError('Unexpected home')
    destination=backup(home)
    print(json.dumps({'ok':True,'backup':str(destination)}))
except Exception:
    print('Failed to create a verified private rollback checkpoint')
    sys.exit(1)
'''
    result = subprocess.run(['kubectl', '-n', 'hermes', 'exec', 'hermes', '-c', 'hermes', '--',
                             '/opt/hermes/.venv/bin/python', '-c', program], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError('Private checkpoint failed')
    saved = json.loads(result.stdout)
    if saved.get('ok') is not True:
        raise ValueError('Private checkpoint not verified')
    print('Created verified private rollback checkpoint:', saved['backup'])


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        print('FAIL: private rollback checkpoint; no restart performed')
        raise SystemExit(1)
