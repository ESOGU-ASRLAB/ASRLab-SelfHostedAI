"""ASRLab workflow v0.1: revised draft, review evidence and approval gate.
No agent invocation, no queue release, no production authority.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from orchestrator.ported.queue_core import Queue

PROJECT = 'ASRLAB-EQUIPMENT-001'
JOB = PROJECT + ':architecture_design'
IDS = [f'FR-{i:03d}' for i in range(1,13)] + [f'NFR-{i:03d}' for i in range(1,7)]
KEYS = {'id','title','requirement','given','when','then'}
# Explicit proposed revisions, authored by the control-layer designer, not the agent.
# Unresolved choices remain visible in the review packet.
REVISIONS = {
'FR-001': ('Equipment registration','Persist equipment with an auto-incrementing integer ID, name, description and operational status.','A valid new equipment payload.','The operator submits it.','Exactly one record is committed and a unique ID is returned.'),
'FR-002': ('Input validation','Validate creation and supplied update fields on the server; provide matching client feedback. Trim name to 1-120 characters, allow description up to 2000 characters, and accept only defined statuses.','A payload with a blank or overlength name, overlength description, or unknown status.','Each invalid payload is submitted, including directly to the API.','Each request is rejected with field-specific errors and no data changes.'),
'FR-003': ('Equipment listing','List all non-deleted equipment in descending integer ID order, including ID, name, description and status.','Three active records and one soft-deleted record exist.','The operator lists equipment.','Exactly the three non-deleted records appear in descending ID order.'),
'FR-004': ('Search and filtering','Search name and description by case-insensitive substring and filter status by exact enum value; exclude soft-deleted records.','Records contain mixed-case names and differing statuses, including a deleted match.','A text query and status filter are applied together.','Only non-deleted records satisfying both filters are returned.'),
'FR-005': ('Equipment record updates','Allow updates of supplied name, description and status fields for non-deleted records, preserving ID and validating supplied fields.','A non-deleted equipment record exists.','A valid partial update is submitted.','Only supplied fields and applicable status timestamp change; ID is unchanged.'),
'FR-006': ('Equipment deletion with confirmation','Require explicit confirmation before soft-deleting equipment by setting deleted_at; preserve associated maintenance history.','Equipment with maintenance history exists.','Deletion is requested without confirmation and then with confirmation.','First request changes nothing; confirmed deletion sets deleted_at, removes equipment from normal queries and preserves maintenance rows.'),
'FR-007': ('Operational status management','Restrict status to ACTIVE, MAINTENANCE or DECOMMISSIONED and record the timestamp of a status change.','A non-deleted equipment record exists.','A valid changed status and then an invalid status are submitted.','Valid status and timestamp persist; invalid status is rejected without mutation.'),
'FR-008': ('Maintenance history management','Store linked maintenance entries with maintenance date, creation timestamp, description, type and result; preserve previous entries and show history chronologically.','Equipment has one maintenance entry.','A second valid entry with a maintenance date is added.','Both entries are retained with their equipment ID, date, creation timestamp, description, type and result, ordered by maintenance date then ID.'),
'FR-009': ('CSV inventory export','Export all non-deleted equipment using Python csv and UTF-8, with ID, name, description and status; mitigate spreadsheet formula interpretation in text fields.','Inventory includes commas, quotes, Unicode and formula-like text.','CSV export is requested.','CSV parses with four expected columns, preserves ordinary text and exports formula-like cells as inert text under the documented mitigation.'),
'FR-010': ('Inventory statistics dashboard','Display total non-deleted equipment, counts by status and count currently in MAINTENANCE.','Inventory contains known counts for all three statuses and one deleted item.','The dashboard requests statistics.','All displayed counts equal the database counts excluding deleted records.'),
'FR-011': ('Data persistence','Persist acknowledged changes in SQLite across application and container restarts using durable storage.','Equipment has been successfully committed.','The application restarts using the same data directory.','Committed records and maintenance history remain available.'),
'FR-012': ('Application error handling','Return consistent API errors, display user-friendly messages, log technical details locally and roll back failed transactions.','A validation failure and a simulated database write failure occur.','The relevant operations are submitted.','Errors are reported without a partial commit; technical details are logged locally without exposing internals to the UI.'),
'NFR-001': ('Application performance','Proposed target: p95 request-to-render latency at most 2 seconds for 100 sequential list/search requests against 1000 records on documented test hardware.','A documented local test setup with 1000 records.','100 sequential list/search operations are measured end to end.','The measured p95 is at most 2 seconds; raw timings and hardware are recorded.'),
'NFR-002': ('Data security and local access','Local-only pilot; keep REST API available on localhost, restrict access to the local machine and avoid external data transmission. Remote access is out of scope.','The application is configured for local operation.','Local UI/API operations and interface exposure are checked.','Local CRUD works; no external interface is exposed and no external data transfer is observed during the test.'),
'NFR-003': ('Reliability and data integrity','Use transactions, foreign keys, integrity checks and verified backup/restore; do not guarantee recovery from every failure.','A committed dataset and a verified backup exist.','An uncommitted operation is interrupted and a backup is restored into a separate test database.','No partial transaction persists, integrity and foreign-key checks pass, and restored records match the backup snapshot.'),
'NFR-004': ('Application usability','Provide clear labels, status feedback, validation and error messages for registration, search, update and export.','A representative operator receives the four task scenarios.','The operator attempts each task without developer intervention.','Each task is assessed against its expected outcome; completion and errors are recorded for human acceptance.'),
'NFR-005': ('Software maintainability','Provide modular source code, documented API contracts and automated tests covering core operations.','The implementation and docs are available for review.','A reviewer inspects module boundaries, API documentation and test results.','Modules, documented endpoints and actual passing core-operation tests are traceable; missing items are reported.'),
'NFR-006': ('Offline and Docker compatibility','Use a preloaded pinned Docker base image, no external package installation and persistent SQLite storage. Validate offline build and runtime separately.','The pinned base image is already available locally.','Build without network access and run local CRUD tests in the container; restart using the same volume.','Build succeeds without fetching dependencies, local CRUD works and committed data persists.')
}
OPEN = [
 'Maintenance type/result allowed values and field lengths require explicit design review.',
 'Maintenance date/time zone and permitted backdating need a policy.',
 'Precise spreadsheet formula mitigation and supported spreadsheet applications need verification.',
 'Local single-user trust model and container loopback publication must be reviewed before architecture approval.',
 'Performance workload mix, backup retention and usability acceptance threshold need confirmation before release.'
]

def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS workflow_review (
        project TEXT PRIMARY KEY, baseline_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED')),
        reviewer TEXT, approved_at TEXT)''')

def queue(control):
    p = control / 'state' / 'SDLC_QUEUE.sqlite3'
    if not p.is_file():
        raise ValueError('Real queue not initialized')
    return Queue(p)

def require_blocked(db):
    row = db.execute('SELECT * FROM jobs WHERE id=?', (JOB,)).fetchone()
    if row is None or row['phase'] != 'architecture_design' or row['status'] != 'BLOCKED' or row['attempts'] != 0:
        raise ValueError('Expected untouched blocked architecture job')

def baseline_path(control):
    return control / 'decisions' / 'REVISED_REQUIREMENTS_DRAFT.json'

def prepare(control, source):
    source = source.resolve()
    expected = (control / 'artifacts' / 'requirements-gpnddaji' / 'REQUIREMENTS.json').resolve()
    if source != expected:
        raise ValueError('Unexpected source artifact')
    state = read(control / 'state' / 'PROJECT_STATE.json')
    decision_path = control / 'decisions' / 'ENGINEERING_DECISIONS.json'
    raw_decisions = decision_path.read_bytes()
    decisions = json.loads(raw_decisions.decode('utf-8-sig'))
    raw = source.read_bytes()
    original = json.loads(raw.decode('utf-8-sig'))
    if (state['project_id'] != PROJECT or state['phases']['requirements_approval'] != 'PENDING'
        or state['implementation_authorized'] is not False or state['production_deployment_authorized'] is not False
        or decisions['project_id'] != PROJECT or decisions['status'] != 'PENDING_HUMAN_APPROVAL'):
        raise ValueError('Unexpected initial state')
    if not isinstance(original,list) or [r['id'] for r in original] != IDS or any(set(r)!=KEYS or any(not isinstance(v,str) or not v.strip() for v in r.values()) for r in original):
        raise ValueError('Unexpected requirement schema')
    entries = decisions['decisions']
    if [d['id'] for d in entries] != [f'DEC-{i:03d}' for i in range(1,16)] or set(r for d in entries for r in d['requirements']) != set(IDS):
        raise ValueError('Unexpected decision coverage')
    packet = {'project_id':PROJECT,'revision':2,'status':'DRAFT','provenance':'Proposed control-layer revisions; not agent-generated or human-approved',
              'source_sha256':digest(raw),'decisions_sha256':digest(raw_decisions),'proposed_decisions':entries,
              'original_requirements':original,'requirements':[dict(zip(('id','title','requirement','given','when','then'),(rid,*REVISIONS[rid]))) for rid in IDS],
              'open_design_questions':OPEN,'software_tests':'NOT_RUN','implementation_authorized':False,'production_deployment_authorized':False}
    encoded = (json.dumps(packet,indent=2,ensure_ascii=False)+'\n').encode('utf-8')
    sha = digest(encoded)
    path = baseline_path(control)
    q = queue(control)
    with q.transaction() as db:
        setup(db); require_blocked(db)
        existing = db.execute('SELECT * FROM workflow_review WHERE project=?',(PROJECT,)).fetchone()
        if existing and existing['baseline_sha256'] != sha:
            raise ValueError('Different baseline already registered; explicit revision workflow needed')
        if path.exists():
            if path.read_bytes()!=encoded: raise ValueError('Existing draft differs; refusing overwrite')
        else:
            with path.open('xb') as f: f.write(encoded)
        if not existing:
            db.execute('INSERT INTO workflow_review(project,baseline_sha256,status) VALUES(?,?,?)',(PROJECT,sha,'PENDING'))
            q.event(db,JOB,'REQUIREMENTS_DRAFT_REGISTERED',sha)
    return status(control)

def status(control):
    q=queue(control)
    with q.transaction() as db:
        setup(db)
        row=db.execute('SELECT * FROM workflow_review WHERE project=?',(PROJECT,)).fetchone()
        job=db.execute('SELECT status,attempts FROM jobs WHERE id=?',(JOB,)).fetchone()
        if row is None: return {'review':'NOT_REGISTERED','architecture_job':dict(job) if job else None}
        path=baseline_path(control)
        intact=path.is_file() and digest(path.read_bytes())==row['baseline_sha256']
        return {'project':PROJECT,'requirements_approval':row['status'],'baseline_sha256':row['baseline_sha256'],'baseline_integrity':intact,'reviewer':row['reviewer'],'approved_at':row['approved_at'],'architecture_job':dict(job) if job else None,'architecture_execution_authorized':False,'implementation_authorized':False,'next_phase':'ARCHITECTURE_RUNNER_INTEGRATION' if row['status']=='APPROVED' and intact else 'REQUIREMENTS_APPROVAL'}

def approve(control, sha, reviewer, confirmed):
    if confirmed is not True or not reviewer.strip() or len(reviewer)>120:
        raise ValueError('Explicit operator confirmation and reviewer required')
    q=queue(control)
    with q.transaction() as db:
        setup(db); require_blocked(db)
        row=db.execute('SELECT * FROM workflow_review WHERE project=?',(PROJECT,)).fetchone()
        if row is None or row['status']!='PENDING' or row['baseline_sha256']!=sha:
            raise ValueError('Pending review and exact baseline hash required')
        raw=baseline_path(control).read_bytes()
        if digest(raw)!=sha: raise ValueError('Baseline changed')
        packet=json.loads(raw)
        if digest((control/'decisions'/'ENGINEERING_DECISIONS.json').read_bytes())!=packet['decisions_sha256'] or digest((control/'artifacts'/'requirements-gpnddaji'/'REQUIREMENTS.json').read_bytes())!=packet['source_sha256']:
            raise ValueError('Source or decisions changed')
        db.execute("UPDATE workflow_review SET status='APPROVED',reviewer=?,approved_at=CURRENT_TIMESTAMP WHERE project=?",(reviewer.strip(),PROJECT))
        q.event(db,JOB,'REQUIREMENTS_APPROVED',sha+'; reviewer='+reviewer.strip())
    return status(control)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['prepare','status','approve'])
    p.add_argument('--control',required=True,type=Path)
    p.add_argument('--source',type=Path)
    p.add_argument('--sha256'); p.add_argument('--reviewer',default=''); p.add_argument('--confirm-reviewed',action='store_true')
    a=p.parse_args(); c=a.control.resolve()
    try:
        if a.command=='prepare': result=prepare(c,a.source or c/'artifacts'/'requirements-gpnddaji'/'REQUIREMENTS.json')
        elif a.command=='approve': result=approve(c,a.sha256,a.reviewer,a.confirm_reviewed)
        else: result=status(c)
        print(json.dumps(result,indent=2)); return 0
    except (OSError,ValueError,KeyError,TypeError) as e:
        print('WORKFLOW_BLOCKED:',e,file=sys.stderr); return 1
if __name__=='__main__': sys.exit(main())
