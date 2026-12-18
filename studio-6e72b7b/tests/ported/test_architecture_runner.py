import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from orchestrator.ported.architecture_runner import (PROJECT, JOB, MODEL, GROUPS, IDS, digest,
                                 get_queue, preflight, run, validate, InvalidDraft, query_guard)
from orchestrator.ported.queue_core import Queue

class ArchitectureTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.c=self.root/'control'; self.w=self.root/'architect'
        for p in [self.c/'state',self.c/'decisions',self.c/'artifacts/requirements-gpnddaji',self.w]: p.mkdir(parents=True)
        (self.w/'AGENTS.md').write_text('test')
        self.source=self.c/'artifacts/requirements-gpnddaji/REQUIREMENTS.json'; self.source.write_bytes(b'[]')
        self.decisions=self.c/'decisions/ENGINEERING_DECISIONS.json'; self.decisions.write_bytes(b'{}')
        self.draft=self.c/'decisions/REVISED_REQUIREMENTS_DRAFT.json'
        packet={'project_id':PROJECT,'revision':2,'implementation_authorized':False,'production_deployment_authorized':False,'software_tests':'NOT_RUN','decisions_sha256':digest(b'{}'),'source_sha256':digest(b'[]'),'requirements':[{'id':rid,'requirement':'test'} for rid in IDS],'proposed_decisions':[],'open_design_questions':[]}
        self.draft.write_text(json.dumps(packet),encoding='utf-8')
        (self.c/'state/PROJECT_STATE.json').write_text(json.dumps({'project_id':PROJECT,'implementation_authorized':False,'production_deployment_authorized':False,'max_concurrent_jobs':1}))
        self.q=Queue(self.c/'state/SDLC_QUEUE.sqlite3'); self.q.enqueue(JOB,'architecture_design')
        with self.q.transaction() as db:
            db.execute('CREATE TABLE workflow_review(project TEXT PRIMARY KEY,baseline_sha256 TEXT,status TEXT,reviewer TEXT,approved_at TEXT)')
            db.execute('INSERT INTO workflow_review VALUES(?,?,?,?,?)',(PROJECT,digest(self.draft.read_bytes()),'PENDING',None,None))
        self.calls=0
    def approve(self):
        with self.q.transaction() as db: db.execute("UPDATE workflow_review SET status='APPROVED',reviewer='test',approved_at=CURRENT_TIMESTAMP")
    def fake(self,prompt,session):
        self.calls+=1
        token,group,*repair=session.split('draft-',1)[1].split('-'); suffix='_repair1' if repair else ''
        data=[{'id':rid,'component':'test','design':'test','verification':'planned','open_questions':'None'} for rid in GROUPS[group]]
        if group=='queries':
            data[0]['design']='deleted_at IS NULL; include all statuses'
            data[1]['design']='deleted_at IS NULL AND (name match OR description match)'
            data[2]['design']='leading apostrophe transformation; verify in target application'
        (self.w/f'ARCH_{token}_{group}{suffix}.json').write_text(json.dumps(data))
        meta={'aborted':False,'stopReason':'stop','systemPromptReport':{'sessionKey':session,'sandbox':{'sandboxed':True}},'agentMeta':{'terminalReceipt':{'runId':'test','effective':{'provider':'ollama','model':MODEL},'successfulToolNames':['read','write']}},'executionTrace':{'fallbackUsed':False},'toolSummary':{'failures':0,'tools':['read','write']}}
        return SimpleNamespace(returncode=0,stdout=json.dumps({'status':'ok','runId':'test','result':{'meta':meta}}).encode(),stderr=b'')
    def test_pending_blocks(self):
        self.assertEqual(preflight(self.c)['architecture_job']['status'],'BLOCKED')
        self.assertRaises(ValueError,run,self.c,self.w,self.fake); self.assertEqual(self.calls,0)
    def test_success_and_idempotent(self):
        self.approve(); self.assertEqual(run(self.c,self.w,self.fake),0); self.assertEqual(self.calls,6)
        self.assertEqual(self.q.jobs()[0]['status'],'SUCCEEDED'); self.assertEqual(run(self.c,self.w,self.fake),0); self.assertEqual(self.calls,6)
        draft=json.loads(next((self.c/'logs').glob('*/ARCHITECTURE_DRAFT.json')).read_text()); self.assertEqual([x['id'] for x in draft['designs']],IDS); self.assertFalse(draft['implementation_authorized'])
    def test_tampered_draft(self):
        self.approve(); self.draft.write_text('{}'); self.assertRaises(ValueError,run,self.c,self.w,self.fake); self.assertEqual(self.calls,0)
    def test_changed_source(self):
        self.approve(); self.source.write_text('[1]'); self.assertRaises(ValueError,run,self.c,self.w,self.fake)
    def test_changed_decisions(self):
        self.approve(); self.decisions.write_text('{"x":1}'); self.assertRaises(ValueError,run,self.c,self.w,self.fake)
    def test_invalid_output(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s); next(self.w.glob('ARCH_*.json')).write_text('[]'); return r
        self.assertEqual(run(self.c,self.w,bad),1); self.assertEqual(self.q.jobs()[0]['status'],'READY'); self.assertEqual(self.calls,1)
    def test_timeout_stays_running(self):
        self.approve()
        def bad(p,s): raise TimeoutError('test')
        self.assertEqual(run(self.c,self.w,bad),2); self.assertEqual(self.q.jobs()[0]['status'],'RUNNING'); self.assertRaises(ValueError,run,self.c,self.w,self.fake)
    def test_invalid_receipt_stays_running(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s); r.stdout=b'{}'; return r
        self.assertEqual(run(self.c,self.w,bad),2); self.assertEqual(self.q.jobs()[0]['status'],'RUNNING')
    def test_duplicate_json_keys(self):
        self.assertRaises(InvalidDraft,validate,b'[{"id":"FR-001","id":"FR-002"}]',['FR-001'])
    def test_baseline_changed_during_run(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s); self.source.write_text('[1]'); return r
        self.assertEqual(run(self.c,self.w,bad),2); self.assertEqual(self.calls,1); self.assertEqual(self.q.jobs()[0]['status'],'RUNNING')

    def test_resume_after_failed_group(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s)
            if s.endswith('-lifecycle'):
                token=s.split('draft-',1)[1].rsplit('-',1)[0]
                (self.w/f'ARCH_{token}_lifecycle.json').write_text('[]')
            return r
        self.assertEqual(run(self.c,self.w,bad),1)
        self.assertEqual(self.calls,2)
        self.assertEqual(run(self.c,self.w,self.fake),0)
        self.assertEqual(self.calls,7)
        self.assertEqual(self.q.jobs()[0]['attempts'],2)

    def test_tampered_checkpoint_blocks(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s)
            if s.endswith('-lifecycle'):
                token=s.split('draft-',1)[1].rsplit('-',1)[0]
                (self.w/f'ARCH_{token}_lifecycle.json').write_text('[]')
            return r
        self.assertEqual(run(self.c,self.w,bad),1)
        next((self.c/'logs').glob('*/identity.json')).write_text('[]')
        self.assertEqual(run(self.c,self.w,self.fake),2)
        self.assertEqual(self.calls,2)
        self.assertEqual(self.q.jobs()[0]['status'],'RUNNING')

    def test_tool_failure_rejected(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s); log=json.loads(r.stdout)
            log['result']['meta']['toolSummary']['failures']=1
            r.stdout=json.dumps(log).encode()
            return r
        self.assertEqual(run(self.c,self.w,bad),1)
        self.assertEqual(self.q.jobs()[0]['status'],'READY')
        self.assertEqual(self.calls,1)
        self.assertFalse(any(e['action']=='ARCHITECTURE_GROUP_VALIDATED_V02' for e in self.q.events()))

    def test_group_partition(self):
        self.assertEqual(len(GROUPS),6)
        self.assertTrue(all(len(v)==3 for v in GROUPS.values()))
        self.assertEqual(sorted(rid for v in GROUPS.values() for rid in v),sorted(IDS))

    def test_targeted_repair_preserves_evidence_and_budget(self):
        self.approve()
        def repair(p,s):
            r=self.fake(p,s)
            if s.endswith('-queries'):
                token=s.split('draft-',1)[1].split('-')[0]
                f=self.w/f'ARCH_{token}_queries.json'
                d=json.loads(f.read_text()); d[0]['open_questions']=None; f.write_text(json.dumps(d))
            if s.endswith('-queries-repair1'):
                self.assertIn('open_questions must be a string',p.read_text())
            return r
        self.assertEqual(run(self.c,self.w,repair,repair_per_group=1),0)
        self.assertEqual(self.calls,7)
        self.assertEqual(self.q.jobs()[0]['attempts'],1)
        self.assertEqual(len(list((self.c/'logs').glob('*/queries-repair1.candidate.json'))),1)
        self.assertEqual(len(list((self.c/'logs').glob('*/queries.initial.stdout.json'))),1)
        self.assertEqual(sum(e['action']=='ARCHITECTURE_REPAIR_AUTHORIZED_V03' for e in self.q.events()),1)

    def test_repair_limit(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s)
            token,group,*repair=s.split('draft-',1)[1].split('-')
            suffix='_repair1' if repair else ''
            (self.w/f'ARCH_{token}_{group}{suffix}.json').write_text('[]')
            return r
        self.assertEqual(run(self.c,self.w,bad,repair_per_group=1),1)
        self.assertEqual(self.calls,2)
        self.assertEqual(self.q.jobs()[0]['attempts'],1)

    def test_semantic_query_guard_known_errors(self):
        d=[{'id':rid,'design':v} for rid,v in zip(GROUPS['queries'],['deleted_at IS NULL','deleted_at IS NULL AND (name OR description)','leading apostrophe'])]
        query_guard(d)
        for i,bad in [(0,"status != 'DECOMMISSIONED'"),(1,'deleted_at IS NULL AND name AND description'),(2,"prefix with '='")]:
            v=[dict(x) for x in d]; v[i]['design']=bad
            self.assertRaises(InvalidDraft,query_guard,v)

    def test_extra_tool_rejected_without_repair(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s); log=json.loads(r.stdout)
            log['result']['meta']['toolSummary']['tools'].append('exec')
            r.stdout=json.dumps(log).encode(); return r
        self.assertEqual(run(self.c,self.w,bad,repair_per_group=1),1)
        self.assertEqual(self.calls,1)

    def test_old_checkpoint_and_last_attempt_preserved(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s)
            if s.endswith('-queries'):
                token=s.split('draft-',1)[1].split('-')[0]
                (self.w/f'ARCH_{token}_queries.json').write_text('[]')
            return r
        self.assertEqual(run(self.c,self.w,bad),1)
        # Simulate old v0.2 event format and two earlier failed parent attempts.
        with self.q.transaction() as db:
            for e in db.execute("SELECT seq,detail FROM events WHERE action='ARCHITECTURE_GROUP_VALIDATED_V02'").fetchall():
                rec=json.loads(e['detail']); rec.pop('session',None)
                db.execute('UPDATE events SET detail=? WHERE seq=?',(json.dumps(rec),e['seq']))
            db.execute('UPDATE jobs SET attempts=3 WHERE id=?',(JOB,))
        self.assertEqual(run(self.c,self.w,self.fake,repair_per_group=1),0)
        self.assertEqual(self.q.jobs()[0]['attempts'],4)
        self.assertEqual(self.calls,7)

    def test_repair_timeout_no_retry(self):
        self.approve()
        def bad(p,s):
            if s.endswith('-repair1'): raise TimeoutError('repair timeout')
            r=self.fake(p,s); next(self.w.glob('ARCH_*.json')).write_text('[]'); return r
        self.assertEqual(run(self.c,self.w,bad,repair_per_group=1),2)
        self.assertEqual(self.q.jobs()[0]['status'],'RUNNING')

    def test_repaired_checkpoint_restored_after_later_failure(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s)
            if s.endswith('-identity') or '-lifecycle' in s:
                token,group,*repair=s.split('draft-',1)[1].split('-')
                suffix='_repair1' if repair else ''
                (self.w/f'ARCH_{token}_{group}{suffix}.json').write_text('[]')
            return r
        self.assertEqual(run(self.c,self.w,bad,repair_per_group=1),1)
        self.assertEqual(preflight(self.c)['verified_checkpoints'],['identity'])
        self.assertEqual(self.q.jobs()[0]['attempts'],1)
        self.assertEqual(run(self.c,self.w,self.fake),0)
        self.assertEqual(self.calls,9)

    def test_preflight_checks_tampered_checkpoint_without_claim(self):
        self.approve()
        def bad(p,s):
            r=self.fake(p,s)
            if s.endswith('-lifecycle'):
                token=s.split('draft-',1)[1].split('-')[0]
                (self.w/f'ARCH_{token}_lifecycle.json').write_text('[]')
            return r
        self.assertEqual(run(self.c,self.w,bad),1)
        self.assertEqual(preflight(self.c)['verified_checkpoints'],['identity'])
        next((self.c/'logs').glob('*/identity.json')).write_text('[]')
        self.assertRaises(ValueError,preflight,self.c)
        self.assertEqual(self.q.jobs()[0]['attempts'],1)
        self.assertEqual(self.q.jobs()[0]['status'],'READY')

if __name__=='__main__': unittest.main()
