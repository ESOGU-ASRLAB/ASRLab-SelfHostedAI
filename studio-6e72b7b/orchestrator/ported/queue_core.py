"""ASRLab queue core v0.1. No agent invocation or approval authority."""
import argparse
import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    phase TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN
        ('BLOCKED','READY','RUNNING','SUCCEEDED','FAILED','INTERRUPTED')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    max_retries INTEGER NOT NULL CHECK(max_retries >= 0),
    run_token TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS single_running_job
    ON jobs(status) WHERE status = 'RUNNING';
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id),
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class Queue:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def event(db, job_id, action, detail=''):
        db.execute('INSERT INTO events(job_id,action,detail) VALUES(?,?,?)',
                   (job_id, action, detail))

    def enqueue(self, job_id, phase, *, blocked=True, max_retries=3, detail=''):
        status = 'BLOCKED' if blocked else 'READY'
        with self.transaction() as db:
            old = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if old:
                if (old['phase'], old['max_retries']) != (phase, max_retries):
                    raise ValueError('Existing job definition differs')
                return False
            db.execute('INSERT INTO jobs(id,phase,status,max_retries,detail) VALUES(?,?,?,?,?)',
                       (job_id, phase, status, max_retries, detail))
            self.event(db, job_id, 'ENQUEUED_' + status, detail)
            return True

    def claim(self):
        """Only one running job in this database; no external process is started."""
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM jobs WHERE status='RUNNING'").fetchone():
                return None
            job = db.execute("SELECT * FROM jobs WHERE status='READY' ORDER BY rowid LIMIT 1").fetchone()
            if job is None:
                return None
            token = uuid.uuid4().hex
            db.execute("UPDATE jobs SET status='RUNNING', attempts=attempts+1, run_token=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (token, job['id']))
            self.event(db, job['id'], 'CLAIMED', token)
            return dict(db.execute('SELECT * FROM jobs WHERE id=?', (job['id'],)).fetchone())

    def finish(self, job_id, token, *, success, detail):
        """Trusted caller must supply actual validation evidence; not wired to agents yet."""
        if not isinstance(success, bool) or not isinstance(detail, str) or not detail.strip():
            raise ValueError('Explicit outcome and detail required')
        with self.transaction() as db:
            row = self._active(db, job_id, token)
            if success:
                status = 'SUCCEEDED'
            elif row['attempts'] <= row['max_retries']:
                status = 'READY'
            else:
                status = 'FAILED'
            self._transition(db, job_id, status, detail)
            return status

    @staticmethod
    def _active(db, job_id, token):
        row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not token or row is None or row['status'] != 'RUNNING' or row['run_token'] != token:
            raise ValueError('Job is not running with this token')
        return row

    def _transition(self, db, job_id, status, detail):
        db.execute('UPDATE jobs SET status=?, detail=?, run_token=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=?',
                   (status, detail, job_id))
        self.event(db, job_id, status, detail)

    def interrupt(self, job_id, token, *, worker_stopped, detail):
        """Manual reconciliation only, after confirming the old worker has stopped."""
        if worker_stopped is not True or not isinstance(detail, str) or not detail.strip():
            raise ValueError('Confirm worker stopped and supply evidence detail')
        with self.transaction() as db:
            self._active(db, job_id, token)
            self._transition(db, job_id, 'INTERRUPTED', detail)

    def jobs(self):
        with self.connection() as db:
            return [dict(r) for r in db.execute('SELECT id,phase,status,attempts,max_retries,detail FROM jobs ORDER BY rowid')]

    def events(self):
        with self.connection() as db:
            return [dict(r) for r in db.execute('SELECT * FROM events ORDER BY seq')]


def init_project(control):
    state = json.loads((control / 'state' / 'PROJECT_STATE.json').read_text(encoding='utf-8-sig'))
    decisions = json.loads((control / 'decisions' / 'ENGINEERING_DECISIONS.json').read_text(encoding='utf-8-sig'))
    project = state['project_id']
    if project != 'ASRLAB-EQUIPMENT-001' or project != decisions['project_id']:
        raise ValueError('Unexpected project identity')
    if (state['current_phase'] != 'REQUIREMENTS_APPROVAL' or
            state['phases']['requirements_approval'] != 'PENDING' or
            decisions['status'] != 'PENDING_HUMAN_APPROVAL' or
            state['implementation_authorized'] is not False or
            state['production_deployment_authorized'] is not False or
            state['max_concurrent_jobs'] != 1 or state['max_retries'] != 3):
        raise ValueError('Project state differs from expected pending-approval baseline')
    q = Queue(control / 'state' / 'SDLC_QUEUE.sqlite3')
    q.enqueue(project + ':architecture_design', 'architecture_design', blocked=True,
              max_retries=3, detail='Awaiting approved revised requirements baseline; no execution authorized')
    return q


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['init', 'status', 'audit'])
    p.add_argument('--control', required=True, type=Path)
    args = p.parse_args()
    if args.command == 'init':
        q = init_project(args.control)
    else:
        path = args.control / 'state' / 'SDLC_QUEUE.sqlite3'
        if not path.is_file():
            p.error('Queue database missing; run init first')
        q = Queue(path)
    print(json.dumps(q.events() if args.command == 'audit' else q.jobs(), indent=2))


if __name__ == '__main__':
    main()
