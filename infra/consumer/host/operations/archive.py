"""PostgreSQL archive_command, scheduled base backup and offline restore helper."""
from datetime import datetime, timezone
import gzip
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from cloud import cfg, credentials
import alibabacloud_oss_v2 as oss


def client():
    options = oss.config.load_default()
    options.credentials_provider = oss.credentials.StaticCredentialsProvider(*credentials())
    options.region = cfg['region']
    options.use_internal_endpoint = True
    return oss.Client(options)


def store(key, path):
    api = client()
    request = oss.PutObjectRequest(bucket=cfg["bucket"], key=key, forbid_overwrite=True,
                                   server_side_encryption="AES256")
    try:
        api.put_object_from_file(request, str(path))
    except oss.exceptions.ServiceError as error:
        # Postgres may retry after losing the success response. Never replace a different WAL file.
        if error.status_code != 409:
            raise
        with TemporaryDirectory() as folder:
            existing = Path(folder) / 'existing'
            fetch(key, existing)
            if subprocess.call(['cmp', '-s', path, existing]):
                raise RuntimeError('conflicting archive segment') from None


def fetch(key, path):
    client().get_object_to_file(oss.GetObjectRequest(bucket=cfg['bucket'], key=key), str(path))


def main(action, *args):
    os.umask(0o077)
    with TemporaryDirectory(dir="/var/lib/postgresql") as tmp:
        folder = Path(tmp)
        if action == 'base':
            subprocess.run(['pg_basebackup', '-D', folder, '--format=tar', '--gzip',
                            '--wal-method=fetch', '--no-password'], check=True)
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            store(f'recovery/base/{stamp}.tar.gz', folder / 'base.tar.gz')
            print(stamp)
            return
        if action == 'fetch-base':
            stamp, output = args
            if not re.fullmatch(r'\d{8}T\d{6}Z', stamp) or Path(output).exists():
                raise ValueError('Expected backup name and a new file')
            fetch(f'recovery/base/{stamp}.tar.gz', output)
            return
        name, path = args
        if not re.fullmatch(r'[0-9A-F]{24}(?:\.[0-9A-F]{8}\.backup)?|[0-9A-F]{8}\.history', name):
            raise ValueError('Invalid WAL file')
        key = 'recovery/wal/' + name + '.gz'
        packed = folder / 'wal.gz'
        if action == 'push':
            with open(path, 'rb') as src, packed.open('wb') as out, gzip.GzipFile(
                    fileobj=out, mode='wb', compresslevel=2, mtime=0) as gz:
                shutil.copyfileobj(src, gz)
            store(key, packed)
        elif action == 'pull':
            fetch(key, packed)
            with gzip.open(packed, 'rb') as src, open(path, 'wb') as dst:
                shutil.copyfileobj(src, dst)
        else:
            raise ValueError('Invalid operation')


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        print('PostgreSQL archive failed:', type(exc).__name__, getattr(exc, 'code', ''), file=sys.stderr)
        sys.exit(1)
