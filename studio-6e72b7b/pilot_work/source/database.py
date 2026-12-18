import sqlite3, pathlib, json, sys

def connect(path=pathlib.Path(':memory:')):
    conn = sqlite3.connect(str(path))
    conn.execute('PRAGMA journal_mode=wal')
    conn.execute('PRAGMA synchronous=FULL')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn

def initialize(path=pathlib.Path('database.db')):
    p = pathlib.Path(path)
    if not p.exists():
        with connect(p) as c:
            c.executescript(open('DATABASE_SCHEMA.sql').read())
            c.commit()

def now():
    with connect() as c:
        return c.execute('SELECT datetime(\'now\')').fetchone()[0]

def snapshot(path=pathlib.Path('snapshot.db'), destination=None):
    src = connect(path)
    dst = destination or pathlib.Path('snapshot_backup.db')
    if dst.exists():
        raise FileExistsError(f'{dst} exists')
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.backup(dst)
    with connect(dst) as c:
        c.execute('PRAGMA integrity_check')
        c.execute('PRAGMA foreign_keys=ON')
    return str(dst)

def restore(snapshot_path, destination=None):
    src = connect(snapshot_path)
    dst = destination or pathlib.Path('restored.db')
    if dst.exists():
        raise FileExistsError(f'{dst} exists')
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.backup(dst)
    with connect(dst) as c:
        c.execute('PRAGMA integrity_check')
        c.execute('PRAGMA foreign_keys=ON')
    return str(dst)
