"""ASRLab Architecture Runner v0.3: approved requirements -> structural design draft."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from orchestrator.ported.queue_core import Queue

PROJECT = 'ASRLAB-EQUIPMENT-001'
JOB = PROJECT + ':architecture_design'
MODEL = 'nemotron-3.5-lightning:30b-a3b-q4_K_M'
GROUPS = {
    'identity': ['FR-001','FR-002','FR-005'],
    'lifecycle': ['FR-006','FR-007','FR-008'],
    'queries': ['FR-003','FR-004','FR-009'],
    'application': ['FR-010','FR-012','NFR-004'],
    'persistence': ['FR-011','NFR-002','NFR-003'],
    'quality': ['NFR-001','NFR-005','NFR-006'],
}
CHECKPOINT_EVENT = 'ARCHITECTURE_GROUP_VALIDATED_V02'

IDS = [f'FR-{i:03d}' for i in range(1,13)] + [f'NFR-{i:03d}' for i in range(1,7)]
KEYS = {'id','component','design','verification','open_questions'}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read_json(raw):
    def unique(pairs):
        d = {}
        for k,v in pairs:
            if k in d:
                raise ValueError('Duplicate JSON key: '+k)
            d[k] = v
        return d
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique)


def baseline(control, db, require_approved=True):
    row = db.execute('SELECT * FROM workflow_review WHERE project=?',(PROJECT,)).fetchone()
    if not row:
        raise ValueError('Requirements draft not registered')
    raw = (control/'decisions'/'REVISED_REQUIREMENTS_DRAFT.json').read_bytes()
    sha = digest(raw)
    if sha != row['baseline_sha256']:
        raise ValueError('Draft SHA-256 mismatch')
    packet = read_json(raw)
    if (packet['project_id'] != PROJECT or packet['revision'] != 2 or
        packet['implementation_authorized'] is not False or packet['production_deployment_authorized'] is not False or
        packet['software_tests'] != 'NOT_RUN'):
        raise ValueError('Unexpected baseline or authorization flags')
    if digest((control/'decisions'/'ENGINEERING_DECISIONS.json').read_bytes()) != packet['decisions_sha256']:
        raise ValueError('Decision register changed')
    if digest((control/'artifacts'/'requirements-gpnddaji'/'REQUIREMENTS.json').read_bytes()) != packet['source_sha256']:
        raise ValueError('Original source changed')
    state = read_json((control/'state'/'PROJECT_STATE.json').read_bytes())
    if (state['project_id'] != PROJECT or state['implementation_authorized'] is not False or
        state['production_deployment_authorized'] is not False or state['max_concurrent_jobs'] != 1):
        raise ValueError('Unexpected project state')
    if [x['id'] for x in packet['requirements']] != IDS:
        raise ValueError('Unexpected requirement IDs')
    if require_approved and (row['status'] != 'APPROVED' or not row['reviewer'] or not row['approved_at']):
        raise ValueError('Explicit human approval of this exact baseline is required')
    return packet, sha, row['status']


def get_queue(control):
    path = control/'state'/'SDLC_QUEUE.sqlite3'
    if not path.is_file():
        raise ValueError('Existing project queue missing')
    return Queue(path)


def preflight(control):
    q = get_queue(control)
    with q.transaction() as db:
        _,sha,approval = baseline(control,db,False)
        job = db.execute('SELECT status,attempts,max_retries FROM jobs WHERE id=?',(JOB,)).fetchone()
        if not job:
            raise ValueError('Architecture job missing')
        report={'baseline_sha256':sha,'baseline_integrity':True,'requirements_approval':approval,
                'architecture_job':dict(job),'implementation_authorized':False,
                'production_deployment_authorized':False,'architecture_approval':'PENDING',
                'note':'Architecture success means structural draft only; semantic review required'}
    report['verified_checkpoints']=[]
    if approval=='APPROVED':
        for group,ids in GROUPS.items():
            if restore_checkpoint(q,control,sha,None,group,ids) is not None:
                report['verified_checkpoints'].append(group)
    report['remaining_parent_attempts']=max(0,job['max_retries']+1-job['attempts'])
    return report


def claim(q,control):
    with q.transaction() as db:
        packet,sha,_ = baseline(control,db)
        jobs = db.execute('SELECT * FROM jobs').fetchall()
        if len(jobs)!=1 or jobs[0]['id']!=JOB or jobs[0]['phase']!='architecture_design':
            raise ValueError('Unexpected project queue contents')
        job = jobs[0]
        if job['status']=='SUCCEEDED':
            return None,packet,sha
        if job['status'] not in ('BLOCKED','READY') or job['attempts']>job['max_retries']:
            raise ValueError('Architecture job cannot be claimed; inspect queue and reconcile if needed')
        token=uuid.uuid4().hex
        if job['status']=='BLOCKED':
            q.event(db,JOB,'ARCHITECTURE_DRAFT_AUTHORIZED',sha)
        db.execute("UPDATE jobs SET status='RUNNING',attempts=attempts+1,run_token=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(token,JOB))
        q.event(db,JOB,'CLAIMED',token)
        return dict(db.execute('SELECT * FROM jobs WHERE id=?',(JOB,)).fetchone()),packet,sha


def invoke(prompt, session):
    exe = shutil.which('openclaw.cmd' if sys.platform=='win32' else 'openclaw')
    if not exe:
        raise RuntimeError('OpenClaw CLI not found')
    if sys.platform=='win32' and any(c in str(prompt)+exe for c in '&|<>^%!\r\n"'):
        raise ValueError('Unsupported shell metacharacter in path')
    return subprocess.run([exe,'agent','--agent','architect','--session-key',session,
                           '--message-file',str(prompt),'--timeout','600','--json'],
                          capture_output=True,timeout=720,check=False)


def receipt(result, session, strict_tools=False):
    if result.returncode!=0:
        raise RuntimeError('CLI failed; gateway state may be uncertain')
    log=read_json(result.stdout)
    m=log['result']['meta']; r=m['agentMeta']['terminalReceipt']; effective=r['effective']
    if not (log['status']=='ok' and m['aborted'] is False and m['stopReason']=='stop' and
            log['runId']==r['runId'] and m['systemPromptReport']['sessionKey']==session and
            effective['provider']=='ollama' and effective['model']==MODEL and
            m['executionTrace']['fallbackUsed'] is False and m['systemPromptReport']['sandbox']['sandboxed'] is True):
        raise RuntimeError('Unverified terminal receipt; reconcile manually')
    missing = {'read','write'} - set(r['successfulToolNames'])
    summary = m['toolSummary']
    if strict_tools and (set(summary['tools']) != {'read','write'} or set(r['successfulToolNames']) != {'read','write'}):
        raise InvalidDraft('Unexpected tool usage; expected read/write only')
    if missing or summary['failures'] != 0 or summary.get('unresolvedError'):
        raise InvalidDraft(f"Missing tools={sorted(missing)}; tool failures={summary['failures']}; unresolved={summary.get('unresolvedError')}")


class InvalidDraft(ValueError):
    pass


def schema_errors(item):
    if not isinstance(item,dict): return 'Expected object'
    errors=[]
    if set(item)!=KEYS:
        errors.append('missing='+str(sorted(KEYS-set(item)))+' extra='+str(sorted(set(item)-KEYS)))
    for k in sorted(KEYS & set(item)):
        v=item[k]
        if not isinstance(v,str): errors.append(k+' must be a string, got '+type(v).__name__)
        elif not v.strip() or len(v)>4000: errors.append(k+' must contain 1..4000 characters')
    return '; '.join(errors)

QUERY_RULES = """FR-003: use deleted_at IS NULL; include DECOMMISSIONED records unless soft-deleted.
FR-004: use deleted_at IS NULL AND (name match OR description match) AND optional exact status filter; parameterize values and treat substring search literally, including wildcard characters. Include DECOMMISSIONED records unless filtered explicitly or deleted. Specify Unicode case handling.
FR-009: use Python csv, UTF-8 and four columns. For potentially formula-like text (including leading whitespace/control characters), propose a leading apostrophe text transformation, NOT adding an equals sign or relying on CSV quoting alone. Document target spreadsheet applications and planned verification; exclude soft-deleted rows. Preserve ordinary text. Never claim spreadsheet behavior already tested."""

def query_guard(data):
    # Narrow lexical checks, not proof of semantic correctness. Human review remains mandatory.
    d={x['id']:x for x in data}
    for rid in ('FR-003','FR-004'):
        text=d[rid]['design']
        if not re.search(r'deleted_at\s+IS\s+NULL',text,re.I):
            raise InvalidDraft(rid+': design must explicitly use deleted_at IS NULL')
        if re.search(r"status\s*(?:!=|<>)\s*['\"]DECOMMISSIONED",text,re.I):
            raise InvalidDraft(rid+': do not exclude records merely because of DECOMMISSIONED status')
    if not re.search(r'\bOR\b',d['FR-004']['design'],re.I):
        raise InvalidDraft('FR-004: explicitly specify OR between name and description matches')
    t=d['FR-009']['design']
    if 'apostrophe' not in t.lower() or re.search(r"(?:prefix|prepend|adding)[^.]{0,45}(?:with|by)\s*['\"]=['\"]",t,re.I):
        raise InvalidDraft('FR-009: specify leading apostrophe text transformation; never prefix equals')


def audit_repair(q,control,sha,token,group,error):
    with q.transaction() as db:
        _,actual,_=baseline(control,db)
        if actual!=sha: raise ValueError('Baseline changed before repair')
        q._active(db,JOB,token)
        q.event(db,JOB,'ARCHITECTURE_REPAIR_AUTHORIZED_V03',json.dumps({'group':group,'token':token,'error':str(error)[:1000],'baseline':sha},sort_keys=True))

def validate(raw, ids):
    try:
        data=read_json(raw)
        if not isinstance(data,list) or len(data)!=len(ids):
            raise ValueError('Incorrect array size')
        errors=[f'item {i+1}: '+schema_errors(item) for i,item in enumerate(data) if schema_errors(item)]
        if errors: raise ValueError('Invalid architecture item schema: '+'; '.join(errors))
        if [x['id'] for x in data]!=ids:
            raise ValueError('Incorrect requirement coverage/order')
        return data
    except (ValueError,TypeError,UnicodeError) as e:
        raise InvalidDraft(str(e)) from e


def check_baseline(q,control,sha):
    with q.transaction() as db:
        _,actual,_=baseline(control,db)
        if sha!=actual:
            raise ValueError('Baseline changed during run')


def checkpoint(q, control, sha, token, group, raw, stdout, session=None):
    with q.transaction() as db:
        _,actual,_ = baseline(control,db)
        if sha != actual:
            raise ValueError('Baseline changed before checkpoint')
        q._active(db,JOB,token)
        q.event(db, JOB, CHECKPOINT_EVENT, json.dumps({
            'baseline':sha, 'token':token, 'group':group,
            'output_sha256':digest(raw), 'receipt_sha256':digest(stdout),
            'session':session or f'agent:architect:draft-{token}-{group}'
        },sort_keys=True))


def restore_checkpoint(q, control, sha, token, group, ids):
    # The host audit event is the commit marker. Mere files are not checkpoints.
    with q.transaction() as db:
        _,actual,_ = baseline(control,db)
        if sha != actual:
            raise ValueError('Baseline changed during checkpoint lookup')
        if token is not None: q._active(db,JOB,token)
        events=db.execute('SELECT detail FROM events WHERE job_id=? AND action=? ORDER BY seq DESC',
                          (JOB,CHECKPOINT_EVENT)).fetchall()
    for event in events:
        rec=read_json(event['detail'].encode('utf-8'))
        if rec['baseline']!=sha or rec['group']!=group:
            continue
        old=rec['token']
        if not re.fullmatch(r'[0-9a-f]{32}',old):
            raise ValueError('Invalid checkpoint origin')
        origin=control/'logs'/('architecture-'+old)
        raw=(origin/(group+'.json')).read_bytes()
        stdout=(origin/(group+'.stdout.json')).read_bytes()
        if digest(raw)!=rec['output_sha256'] or digest(stdout)!=rec['receipt_sha256']:
            raise ValueError('Checkpoint evidence hash mismatch: '+group)
        try:
            session=rec.get('session',f'agent:architect:draft-{old}-{group}')
            if session not in (f'agent:architect:draft-{old}-{group}',f'agent:architect:draft-{old}-{group}-repair1'):
                raise ValueError('Invalid checkpoint session')
            receipt(subprocess.CompletedProcess([],0,stdout,b''),session)
            data=validate(raw,ids)
        except InvalidDraft as exc:
            raise RuntimeError('Invalid committed checkpoint: '+group) from exc
        return raw,data,old
    return None


def run(control,workspace,call=invoke,repair_per_group=0):
    if repair_per_group not in (0,1): raise ValueError('Only 0 or 1 repair per group allowed')
    control=Path(control).resolve(); workspace=Path(workspace).resolve()
    if not (workspace/'AGENTS.md').is_file() or workspace.name!='architect':
        raise ValueError('Expected architect workspace')
    if workspace==control or workspace in control.parents or control in workspace.parents:
        raise ValueError('Control and workspace must be separate')
    q=get_queue(control); job,packet,sha=claim(q,control)
    if job is None:
        print('Already structurally completed; inspect stored evidence and review manually.'); return 0
    token=job['run_token']; ev=control/'logs'/('architecture-'+token)
    try:
        ev.mkdir(parents=True,exist_ok=False)
        all_items=[]
        manifest={}
        origins={}
        for group,ids in GROUPS.items():
            check_baseline(q,control,sha)
            restored=restore_checkpoint(q,control,sha,token,group,ids)
            if restored is not None:
                raw,data,old=restored
                (ev/(group+'.json')).write_bytes(raw)
                manifest[group+'.json']=digest(raw)
                origins[group]=old
                all_items.extend(data)
                print('REUSED_CHECKPOINT:',group,flush=True)
                continue
            print('START:',group,flush=True)
            name=f'ARCH_{token}_{group}.json'; out=workspace/name
            if out.exists() or out.is_symlink(): raise RuntimeError('Unexpected output exists')
            subset=[x for rid in ids for x in packet['requirements'] if x['id']==rid]
            prompt=ev/(group+'.txt')
            decisions=[d for d in packet['proposed_decisions'] if set(d['requirements']) & set(ids)]
            context=json.dumps({'requirements':subset,'relevant_decisions':decisions},ensure_ascii=False,separators=(',',':'))
            prompt.write_text(f'''ASRLab architecture draft. Design only, no implementation.
Use write ONCE to create /workspace/{name}. Then read that exact file ONCE. Return ARCH_DRAFT_COMPLETE only if successful. If unable, report failure. No other files or tools; no exec, edit, patch, searches or external network.
Output raw JSON array, exactly {len(ids)} objects, IDs in this order: {', '.join(ids)}.
Each object has exactly these string keys: id, component, design, verification, open_questions. No Markdown fences. Keep each design and verification concise, concrete and testable; verification is PLANNED only. Open questions are unresolved decisions or None.
Shared constraints: Python standard library, SQLite, REST on localhost, HTML/CSS/JS, no external packages, offline Docker, durable storage, soft deletion preserves maintenance history, status ACTIVE/MAINTENANCE/DECOMMISSIONED. Keep IDs immutable. Exclude deleted rows from normal queries. Keep design consistent with these constraints; do not approve architecture or implementation.
Approved requirements hash: {sha}
Input data:
{context}
''',encoding='utf-8')
            original_prompt=prompt.read_text(encoding='utf-8').replace('Open questions are unresolved decisions or None.','Open questions MUST be a nonempty JSON string; never null, array or object. Use "None" only when truly no questions remain. Preserve all relevant unresolved design questions.')
            if group=='queries': original_prompt+='\nMandatory design rules:\n'+QUERY_RULES+'\n'
            original_prompt+='\nExample object shape (placeholder values, do not copy): '+json.dumps({'id':ids[0],'component':'component name','design':'specific design','verification':'planned test','open_questions':'None'})+'\n'
            original_prompt+='\nUnresolved project questions (retain relevant items): '+json.dumps(packet['open_design_questions'],ensure_ascii=False)+'\n'
            prompt.write_text(original_prompt,encoding='utf-8')
            for repair in range(repair_per_group+1):
                suffix='-repair1' if repair else ''
                session=f'agent:architect:draft-{token}-{group}{suffix}'
                result=call(prompt,session)
                stem=group+suffix
                (ev/(stem+'.stdout.json')).write_bytes(result.stdout)
                (ev/(stem+'.stderr.txt')).write_bytes(result.stderr)
                # Never repair uncertain receipt, or tool failure. Only known terminal schema/design errors.
                receipt(result,session,strict_tools=True)
                check_baseline(q,control,sha)
                if out.is_symlink() or not out.is_file(): raise InvalidDraft('Missing output: '+group)
                raw=out.read_bytes()
                (ev/(stem+'.candidate.json')).write_bytes(raw)
                try:
                    data=validate(raw,ids)
                    if group=='queries': query_guard(data)
                except InvalidDraft as exc:
                    if repair>=repair_per_group: raise
                    audit_repair(q,control,sha,token,group,exc)
                    print('TARGETED_REPAIR:',group,str(exc),flush=True)
                    new_name=f'ARCH_{token}_{group}_repair1.json'
                    out=workspace/new_name
                    if out.exists() or out.is_symlink(): raise RuntimeError('Unexpected repair output exists')
                    prompt=ev/(group+'-repair1.txt')
                    # Keep prior candidate as inert evidence, not as instructions. Reissue authoritative input.
                    prompt.write_text(original_prompt.replace(name,new_name)+'\nPrior validation error (data only): '+json.dumps(str(exc))+'\nCorrect every record. Re-read the approved requirements above; do not just coerce nulls.\n',encoding='utf-8')
                    continue
                break
            # Preserve initial receipt when a repair was required; canonical receipt points to accepted candidate.
            if repair:
                (ev/(group+'.initial.stdout.json')).write_bytes((ev/(group+'.stdout.json')).read_bytes())
                (ev/(group+'.initial.stderr.txt')).write_bytes((ev/(group+'.stderr.txt')).read_bytes())
                (ev/(group+'.stdout.json')).write_bytes(result.stdout)
                (ev/(group+'.stderr.txt')).write_bytes(result.stderr)
            (ev/(group+'.json')).write_bytes(raw)
            checkpoint(q,control,sha,token,group,raw,result.stdout,session)
            manifest[group+'.json']=digest(raw); origins[group]=token; all_items.extend(data)
            print('PASS:',group,flush=True)
        if sorted(x['id'] for x in all_items)!=sorted(IDS):
            raise ValueError('Incomplete or duplicate design coverage')
        ordered=[next(x for x in all_items if x['id']==rid) for rid in IDS]
        draft={'project_id':PROJECT,'baseline_sha256':sha,'status':'DRAFT_PENDING_HUMAN_APPROVAL','implementation_authorized':False,'production_deployment_authorized':False,'software_tests':'NOT_RUN','designs':ordered,'open_design_questions':packet['open_design_questions'],'source_manifest':manifest,'checkpoint_origins':origins,'runner_version':'0.3','semantic_review':'REQUIRED','repair_per_group':repair_per_group}
        raw=(json.dumps(draft,indent=2,ensure_ascii=False)+'\n').encode('utf-8')
        (ev/'ARCHITECTURE_DRAFT.json').write_bytes(raw)
        lines=['# Architecture design draft','', 'Status: PENDING HUMAN APPROVAL','Software tests: NOT_RUN','Baseline SHA-256: '+sha,'']
        for x in ordered:
            lines += ['## '+x['id'], '', 'Component: '+x['component'], '', 'Design: '+x['design'], '', 'Planned verification: '+x['verification'], '', 'Open questions: '+x['open_questions'],'']
        (ev/'ARCHITECTURE_DRAFT.md').write_text('\n'.join(lines),encoding='utf-8')
        with q.transaction() as db:
            _,actual,_=baseline(control,db)
            if sha!=actual: raise ValueError('Baseline changed before commit')
            q._active(db,JOB,token)
            q._transition(db,JOB,'SUCCEEDED','Structural draft only; semantic approval pending; evidence='+ev.name+'; sha256='+digest(raw))
        print(json.dumps({'status':'SUCCEEDED','architecture_approval':'PENDING','design_count':18,'evidence':str(ev),'implementation_authorized':False},indent=2)); return 0
    except InvalidDraft as e:
        try:
            check_baseline(q,control,sha)
            status=q.finish(JOB,token,success=False,detail=str(e)+'; evidence='+ev.name)
            print('DRAFT_VALIDATION_FAILED:',status,str(e),file=sys.stderr); return 1
        except Exception as inner:
            print('RECONCILIATION_REQUIRED:',inner,file=sys.stderr); return 2
    except Exception as e:
        print('RECONCILIATION_REQUIRED:',type(e).__name__,str(e),file=sys.stderr); return 2


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['preflight','run']); p.add_argument('--control',required=True,type=Path)
    p.add_argument('--workspace',type=Path); p.add_argument('--execute-approved-draft',action='store_true')
    p.add_argument('--repair-per-group',type=int,choices=[0,1],default=0)
    a=p.parse_args(); c=a.control.resolve()
    try:
        if a.command=='preflight': print(json.dumps(preflight(c),indent=2)); return 0
        if not a.execute_approved_draft or not a.workspace: raise ValueError('Explicit --execute-approved-draft and --workspace required')
        return run(c,a.workspace,repair_per_group=a.repair_per_group)
    except Exception as e:
        print('ARCHITECTURE_BLOCKED:',e,file=sys.stderr); return 1

if __name__=='__main__': sys.exit(main())
