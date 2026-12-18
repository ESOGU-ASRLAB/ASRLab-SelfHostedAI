import json
import tempfile
import unittest
from pathlib import Path
from orchestrator.ported.workflow import (prepare, status, approve, baseline_path, queue, PROJECT, JOB, IDS, KEYS)
from orchestrator.ported.queue_core import Queue

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.c=Path(self.tmp.name)
        for name in ('state','decisions','artifacts/requirements-gpnddaji'):
            (self.c/name).mkdir(parents=True)
        self.s=self.c/'artifacts/requirements-gpnddaji/REQUIREMENTS.json'
        self.d=self.c/'decisions/ENGINEERING_DECISIONS.json'
        self.write(self.s,[dict({k:'draft' for k in KEYS},id=rid) for rid in IDS])
        self.write(self.d,{'project_id':PROJECT,'status':'PENDING_HUMAN_APPROVAL','decisions':[{'id':f'DEC-{i:03d}','requirements':IDS if i==1 else [IDS[i-1]],'decision':'fixture'} for i in range(1,16)]})
        self.write(self.c/'state/PROJECT_STATE.json',{'project_id':PROJECT,'phases':{'requirements_approval':'PENDING'},'implementation_authorized':False,'production_deployment_authorized':False})
        self.q=Queue(self.c/'state/SDLC_QUEUE.sqlite3'); self.q.enqueue(JOB,'architecture_design')
    def write(self,p,d): p.write_text(json.dumps(d),encoding='utf-8')
    def prep(self): return prepare(self.c,self.s)
    def test_prepare_and_blocked(self):
        before=self.s.read_bytes(); result=self.prep(); self.assertEqual(result['requirements_approval'],'PENDING'); self.assertTrue(result['baseline_integrity']); self.assertEqual(self.s.read_bytes(),before); self.assertEqual(len(json.loads(baseline_path(self.c).read_bytes())['requirements']),18); self.assertIsNone(self.q.claim())
    def test_idempotent(self):
        a=self.prep(); b=self.prep(); self.assertEqual(a,b); self.assertEqual(len(self.q.events()),2)
    def test_approval_requires_confirmation(self):
        a=self.prep(); self.assertRaises(ValueError,approve,self.c,a['baseline_sha256'],'operator',False); self.assertEqual(status(self.c)['requirements_approval'],'PENDING')
    def test_wrong_hash(self):
        self.prep(); self.assertRaises(ValueError,approve,self.c,'0'*64,'operator',True)
    def test_tampered_draft(self):
        a=self.prep(); baseline_path(self.c).write_text('{}'); self.assertRaises(ValueError,approve,self.c,a['baseline_sha256'],'operator',True); self.assertFalse(status(self.c)['baseline_integrity'])
    def test_changed_source(self):
        a=self.prep(); self.s.write_text('[]'); self.assertRaises(ValueError,approve,self.c,a['baseline_sha256'],'operator',True)
    def test_changed_decisions(self):
        a=self.prep(); self.d.write_text('{}'); self.assertRaises(ValueError,approve,self.c,a['baseline_sha256'],'operator',True)
    def test_approval_persists_without_release(self):
        a=self.prep(); b=approve(self.c,a['baseline_sha256'],'operator',True); self.assertEqual(b['requirements_approval'],'APPROVED'); self.assertEqual(status(self.c),b); self.assertIsNone(self.q.claim()); self.assertFalse(b['implementation_authorized']); self.assertEqual(self.q.events()[-1]['action'],'REQUIREMENTS_APPROVED'); self.assertRaises(ValueError,approve,self.c,a['baseline_sha256'],'operator',True)
    def test_bad_requirements(self):
        self.write(self.s,[]); self.assertRaises(ValueError,self.prep); self.assertFalse(baseline_path(self.c).exists())
    def test_different_revision_refused(self):
        self.prep(); a=json.loads(self.d.read_text()); a['decisions'][0]['decision']='changed'; self.write(self.d,a); self.assertRaises(ValueError,self.prep)

if __name__=='__main__': unittest.main()
