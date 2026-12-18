import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from orchestrator.ported.agent_runner import run, Queue, MODEL

class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.control = Path(self.tmp.name)/'control'
        self.workspace = Path(self.tmp.name)/'workspace'
        self.workspace.mkdir()
        (self.workspace/'AGENTS.md').write_text('Smoke test')
        self.calls = 0

    def fake(self, prompt, session, *, bad=False, missing=False, fallback=False, toolfail=0):
        self.calls += 1
        token = session.rsplit('-',1)[1]
        if not missing:
            (self.workspace/f'RUNNER_SMOKE_{token}.txt').write_text('wrong' if bad else f'ASRLAB_RUNNER_READY_{token}')
        data = {'status':'ok','runId':'r','result':{'meta':{
            'aborted':False,'stopReason':'stop', 'agentMeta':{'terminalReceipt':{
            'runId':'r','effective':{'provider':'ollama','model':MODEL},'successfulToolNames':['read','write']}},
            'systemPromptReport':{'sessionKey':session,'sandbox':{'sandboxed':True}},
            'executionTrace':{'fallbackUsed':fallback},'toolSummary':{'failures':toolfail}}}}
        return subprocess.CompletedProcess([],0,json.dumps(data).encode(),b'')

    def status(self):
        return Queue(self.control/'state'/'RUNNER_SMOKE.sqlite3').jobs()[0]['status']

    def test_success_idempotent(self):
        self.assertEqual(run(self.control,self.workspace,self.fake),0)
        self.assertEqual(self.status(),'SUCCEEDED')
        self.assertEqual(run(self.control,self.workspace,self.fake),0)
        self.assertEqual(self.calls,1)

    def test_missing_file(self):
        self.assertEqual(run(self.control,self.workspace,lambda p,s:self.fake(p,s,missing=True)),1)
        self.assertEqual(self.status(),'READY')

    def test_bad_content_retry_limit(self):
        for _ in range(4):
            self.assertEqual(run(self.control,self.workspace,lambda p,s:self.fake(p,s,bad=True)),1)
        self.assertEqual(self.status(),'FAILED')
        self.assertEqual(self.calls,4)
        self.assertEqual(run(self.control,self.workspace,self.fake),1)
        self.assertEqual(self.calls,4)

    def test_tool_failure(self):
        self.assertEqual(run(self.control,self.workspace,lambda p,s:self.fake(p,s,toolfail=1)),1)
        self.assertEqual(self.status(),'READY')

    def test_fallback_blocks(self):
        self.assertEqual(run(self.control,self.workspace,lambda p,s:self.fake(p,s,fallback=True)),2)
        self.assertEqual(self.status(),'RUNNING')
        self.assertEqual(run(self.control,self.workspace,self.fake),1)
        self.assertEqual(self.calls,1)

    def test_timeout_blocks(self):
        def timeout(p,s): raise subprocess.TimeoutExpired('openclaw',720)
        self.assertEqual(run(self.control,self.workspace,timeout),2)
        self.assertEqual(self.status(),'RUNNING')

    def test_invalid_json_blocks(self):
        self.assertEqual(run(self.control,self.workspace,lambda p,s:subprocess.CompletedProcess([],0,b'not json',b'')),2)
        self.assertEqual(self.status(),'RUNNING')

    def test_real_queue_untouched(self):
        real=Queue(self.control/'state'/'SDLC_QUEUE.sqlite3')
        real.enqueue('real','architecture_design',blocked=True)
        self.assertEqual(run(self.control,self.workspace,self.fake),0)
        self.assertEqual(real.jobs()[0]['status'],'BLOCKED')
        self.assertEqual(len(real.events()),1)

if __name__=='__main__': unittest.main()
