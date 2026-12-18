"""Trusted control-layer architecture revision and approval; never releases implementation."""
import argparse
import json
import re
import sys
from pathlib import Path
from orchestrator.ported import architecture_runner as ar

PROPOSALS = {
'FR-001': ('Use the equipment schema in the contract, with database-generated integer ID, status default ACTIVE, and UTC timestamps.', 'Create two records; assert distinct IDs, required fields and database constraints.'),
'FR-002': ('Trim name; require 1–120 characters; description is a string of at most 2000 characters; validate status enum on POST and supplied PATCH fields. Reject unknown fields and invalid types. Mirror checks in UI.', 'Exercise blank/oversize names, oversize description, invalid types, status and unknown fields; assert 400 and no mutation.'),
'FR-003': ('List every row where deleted_at IS NULL, including DECOMMISSIONED, ordered by id descending.', 'Seed all three statuses and a deleted row; assert all nondeleted rows in correct order.'),
'FR-004': ('Use bound SQL parameters to select nondeleted rows and optional exact status; apply Python Unicode casefold literal substring matching to name OR description. No SQL wildcard interpretation; deterministic descending ID order. Turkish locale-specific equivalence not promised.', 'Test name-only, description-only, mixed case, literal percent/underscore, Unicode, status combination and deleted match.'),
'FR-005': ('PATCH supplied name, description or status only; reject deleted records and immutable/unknown fields. Update updated_at on mutation and status_changed_at only when status actually changes.', 'Test partial update, same-status update, changed status, invalid fields and deleted record; compare stored values.'),
'FR-006': ('DELETE requires JSON confirm=true; without confirmation return 400 and do not mutate. Set deleted_at only for a nondeleted row in a transaction; preserve status and maintenance FK rows. Explicit history endpoint can read deleted equipment.', 'Compare entire row before/after unconfirmed request; confirm deletion; verify normal listing excludes row and history remains.'),
'FR-007': ('Restrict status to ACTIVE, MAINTENANCE, DECOMMISSIONED using server validation and SQL CHECK. Use dedicated status_changed_at field initialized at creation. Never use status as deletion marker.', 'Verify enum constraints, transitions, same-value updates, and rejection without mutation.'),
'FR-008': ('Append-only maintenance records with restricted foreign key, date and UTC creation timestamp. Proposed policy: ISO calendar date, past dates permitted, future dates rejected against UTC date; type/result trimmed free text 1–120 and 1–1000 chars, description 1–2000 chars. No edit/delete in pilot; reject additions to deleted equipment.', 'Add two entries; check all fields, FK, stable date/id ordering, invalid dates/lengths, retained history after deletion.'),
'FR-009': ('Use csv.writer, UTF-8, fixed four columns and nondeleted rows. Proposed conservative transformation: prefix apostrophe to text starting with =,+,-,@ (including after leading whitespace), leading control characters or fullwidth formula markers. Preserve ordinary text. Verify supported spreadsheet import modes separately; no universal safety guarantee.', 'Parse exported CSV with csv.reader; verify ordinary text and transformed risk cases; manually verify inert cells in explicitly supported spreadsheet versions before release.'),
'FR-010': ('Return total_non_deleted, counts_by_status for all three enum members (including zeros), maintenance_count equal to MAINTENANCE count, excluding deleted rows.', 'Seed known counts including a deleted row; verify all fields and zero counts.'),
'FR-011': ('SQLite file and sidecar files reside in persistent data directory; WAL, synchronous=FULL, foreign_keys=ON on each connection, transactions for writes. Soft delete only via deleted_at. No hard delete.', 'Restart with identical data volume; verify equipment and maintenance rows, timestamps, and deleted state persist.'),
'FR-012': ('Uniform JSON error envelope with stable code/message/optional field errors; log technical details locally without request bodies or secrets. Roll back failed mutations. No traceback in HTTP responses.', 'Inject validation and write failure; check response, logs and no partial commit.'),
'NFR-001': ('Proposed workload: 50 list and 50 search operations alternating against 1000 seeded records; browser request start through rendered result, nearest-rank p95 <=2 s, document hardware, browser and data fixture. Record raw timings.', 'Collect 100 browser timings; compute p95 as sorted sample index 94; report pass/fail without substituting API-only timing.'),
'NFR-002': ('Python standard-library HTTP server for local pilot only. Same-origin static UI and API, no CORS, validate Host and any Origin against configured loopback address, reject cross-site mutations and non-JSON mutation bodies. No external calls. Host process binds loopback; container networking per deployment contract. Local OS account trust assumption; no remote service or production use.', 'Verify loopback CRUD, reject unexpected Host/Origin and cross-site mutation, inspect host port binding and verify no external data transfer in defined runtime test.'),
'NFR-003': ('Use sqlite3.Connection.backup to new snapshot, integrity_check and foreign_key_check, restore into separate test DB; compare snapshot contents. Proposed retention: 7 daily verified snapshots; separate operator-managed storage, no promise of zero data loss.', 'Interrupt uncommitted transaction and verify rollback separately; restore a verified snapshot into new DB; compare rows and integrity checks.'),
'NFR-004': ('Four human scenarios: register, search, update, export. Proposed pilot acceptance: all four completed correctly by representative operator without developer intervention; record errors and completion, no time guarantee.', 'Record observed outcome per scenario; human acceptance required, not simulated by LLM.'),
'NFR-005': ('Use modular app, validation, repository, service, HTTP and static UI boundaries, documented API, stdlib unittest with traceability for all core functions. No external dependencies.', 'Review source boundaries and API; run independent tests and record exit codes and requirement mapping.'),
'NFR-006': ('Preloaded digest-pinned Python image; no dependency download; offline build and runtime separately. Persistent volume, nonroot, read-only root where compatible, no Docker socket or privileged mode. Separate isolated application container from agent sandbox. Proposed deployment uses dedicated internal bridge and host loopback-only port mapping, verified on target Docker; no external egress. If unsupported, fail gate rather than broaden exposure.', 'Verify image digest/local availability, offline build, loopback access, blocked external egress, nonroot and mount properties; restart with same volume and compare data.'),
}
SCHEMA = """CREATE TABLE equipment (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 120),
 description TEXT NOT NULL DEFAULT '' CHECK(length(description)<=2000),
 status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','MAINTENANCE','DECOMMISSIONED')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, status_changed_at TEXT NOT NULL,
 deleted_at TEXT
);
CREATE TABLE maintenance (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE RESTRICT,
 maintenance_date TEXT NOT NULL, created_at TEXT NOT NULL,
 description TEXT NOT NULL CHECK(length(description) BETWEEN 1 AND 2000),
 type TEXT NOT NULL CHECK(length(type) BETWEEN 1 AND 120),
 result TEXT NOT NULL CHECK(length(result) BETWEEN 1 AND 1000)
);
CREATE INDEX maintenance_order ON maintenance(equipment_id,maintenance_date,id);
"""
CONTRACT = {
 'schema_sql': SCHEMA,
 'api': [
 ['GET','/api/equipment','200 array; optional q and status filters'],
 ['POST','/api/equipment','201 created object; name required, description/status optional'],
 ['GET','/api/equipment/{id}','200 object or 404'],
 ['PATCH','/api/equipment/{id}','200 updated object or 400/404; nonempty partial JSON'],
 ['DELETE','/api/equipment/{id}','204 confirmed soft deletion; 400 absent/invalid confirmation; 404 deleted/missing'],
 ['GET','/api/equipment/{id}/maintenance','200 ordered array, including history of deleted equipment; 404 missing'],
 ['POST','/api/equipment/{id}/maintenance','201 appended entry; 400 invalid fields; 404 deleted/missing'],
 ['GET','/api/equipment/export.csv','200 CSV attachment; exact path routed before ID routes'],
 ['GET','/api/dashboard/stats','200 statistics object']],
 'modules':['app.py','validation.py','repository.py','service.py','http_api.py','static/','tests/','docs/API.md','Dockerfile'],
 'error_contract':{'error':{'code':'stable_machine_code','message':'safe user message','fields':{}}},
 'timestamp_policy':'UTC ISO 8601 with Z; maintenance_date is YYYY-MM-DD; proposed date/length/retention rules require human acceptance.',
 'deployment':'Agent sandbox network none remains unchanged. Application container listens on its container interface; dedicated internal bridge with 127.0.0.1 host publication, only if target runtime verifies local access and no egress. Host-native mode listens on 127.0.0.1. No remote access, no production authorization.',
 'release_pending':['Actual spreadsheet application verification','Pinned base image digest and availability','Docker runtime networking evidence','Human usability acceptance','Performance measurements','Backup/restore evidence'],
}

def encode(obj):
    return (json.dumps(obj,indent=2,ensure_ascii=False,sort_keys=True)+'\n').encode('utf-8')

def source(control, expected):
    if not re.fullmatch('[0-9a-f]{64}',expected): raise ValueError('Exact source SHA-256 required')
    q=ar.get_queue(control)
    with q.transaction() as db:
        packet,sha,_=ar.baseline(control,db)
        job=db.execute('SELECT * FROM jobs WHERE id=?',(ar.JOB,)).fetchone()
        if not job or job['status']!='SUCCEEDED' or job['run_token'] is not None: raise ValueError('Completed architecture job required')
        if db.execute("SELECT 1 FROM jobs WHERE status='RUNNING'").fetchone(): raise ValueError('Running project job')
        m=re.fullmatch(r'Structural draft only; semantic approval pending; evidence=architecture-([0-9a-f]{32}); sha256=([0-9a-f]{64})',job['detail'])
        if not m or m[2]!=expected: raise ValueError('Source hash does not match job')
        event=db.execute("SELECT detail FROM events WHERE job_id=? AND action='SUCCEEDED' ORDER BY seq DESC LIMIT 1",(ar.JOB,)).fetchone()
        if not event or event['detail']!=job['detail']: raise ValueError('Success audit missing or inconsistent')
        token=m[1]
    ev=control/'logs'/('architecture-'+token)
    raw=(ev/'ARCHITECTURE_DRAFT.json').read_bytes()
    if ar.digest(raw)!=expected: raise ValueError('Source draft changed')
    draft=ar.read_json(raw)
    if draft['baseline_sha256']!=sha or draft['project_id']!=ar.PROJECT or draft['implementation_authorized'] is not False or draft['production_deployment_authorized'] is not False or draft['software_tests']!='NOT_RUN': raise ValueError('Invalid draft metadata')
    all_items=[]; manifest={}; origins={}
    for group,ids in ar.GROUPS.items():
        cp=ar.restore_checkpoint(q,control,sha,None,group,ids)
        if cp is None: raise ValueError('Missing checkpoint '+group)
        data,items,origin=cp
        manifest[group+'.json']=ar.digest(data); origins[group]=origin; all_items.extend(items)
        if (ev/(group+'.json')).read_bytes()!=data: raise ValueError('Consolidated checkpoint changed '+group)
    if draft['source_manifest']!=manifest or draft['checkpoint_origins']!=origins or draft['designs']!=[next(x for x in all_items if x['id']==rid) for rid in ar.IDS]: raise ValueError('Consolidated design differs from checkpoints')
    return q,sha,draft,packet

def revision(control, expected):
    q,sha,draft,packet=source(control,expected)
    obj={'project_id':ar.PROJECT,'revision':2,'status':'PROPOSED_PENDING_HUMAN_APPROVAL','source_draft_sha256':expected,'baseline_sha256':sha,'provenance':'Control-layer human-review proposal; original agent outputs preserved; not agent generated or approved','implementation_authorized':False,'production_deployment_authorized':False,'software_tests':'NOT_RUN','designs':[{'id':r['id'],'component':r['component'],'original_design':r['design'],'design':PROPOSALS[r['id']][0],'verification':PROPOSALS[r['id']][1]} for r in draft['designs']],'open_design_questions':packet['open_design_questions'],'contract':CONTRACT}
    return q,encode(obj)

def location(control): return control/'decisions'/'ARCHITECTURE_REVISED_DRAFT.json'

def setup(db):
    db.execute("CREATE TABLE IF NOT EXISTS architecture_review (project TEXT PRIMARY KEY, source_sha TEXT NOT NULL, revision_sha TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED')), reviewer TEXT, approved_at TEXT)")

def report(row):
    return {'project':ar.PROJECT,'architecture_approval':row['status'],'source_sha256':row['source_sha'],'revision_sha256':row['revision_sha'],'reviewer':row['reviewer'],'approved_at':row['approved_at'],'implementation_authorized':False,'production_deployment_authorized':False,'note':'Approval record only; developer release not implemented'}

def manage(control,expected,command,revision_sha=None,reviewer=None,confirmed=False):
    q,raw=revision(control,expected); sha=ar.digest(raw); path=location(control)
    with q.transaction() as db:
        ar.baseline(control,db); setup(db)
        row=db.execute('SELECT * FROM architecture_review WHERE project=?',(ar.PROJECT,)).fetchone()
        if row and (row['source_sha']!=expected or row['revision_sha']!=sha): raise ValueError('Different review already registered')
        if path.exists() and path.read_bytes()!=raw: raise ValueError('Revision changed; refuse overwrite')
        if command=='prepare':
            if not path.exists():
                with path.open('xb') as f: f.write(raw)
            if not row:
                db.execute("INSERT INTO architecture_review VALUES(?,?,?,'PENDING',NULL,NULL)",(ar.PROJECT,expected,sha))
                q.event(db,ar.JOB,'ARCHITECTURE_REVISION_REGISTERED',sha)
        else:
            if not row or not path.is_file(): raise ValueError('Prepare review first')
            if command=='approve':
                if not confirmed or not reviewer or not reviewer.strip() or len(reviewer)>120 or revision_sha!=sha or row['status']!='PENDING': raise ValueError('Explicit reviewer confirmation and exact pending revision hash required')
                db.execute("UPDATE architecture_review SET status='APPROVED',reviewer=?,approved_at=CURRENT_TIMESTAMP WHERE project=?",(reviewer.strip(),ar.PROJECT))
                q.event(db,ar.JOB,'ARCHITECTURE_REVISION_APPROVED',sha+'; reviewer='+reviewer.strip())
        return report(db.execute('SELECT * FROM architecture_review WHERE project=?',(ar.PROJECT,)).fetchone())

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('command',choices=['prepare','status','approve']); p.add_argument('--control',type=Path,required=True); p.add_argument('--source-sha256',required=True); p.add_argument('--revision-sha256'); p.add_argument('--reviewer'); p.add_argument('--confirm-reviewed',action='store_true'); a=p.parse_args()
    try: print(json.dumps(manage(a.control.resolve(),a.source_sha256.lower(),a.command,a.revision_sha256,a.reviewer,a.confirm_reviewed),indent=2)); return 0
    except Exception as e: print('REVIEW_BLOCKED:',type(e).__name__,str(e),file=sys.stderr); return 1
if __name__=='__main__': sys.exit(main())
