import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from orchestrator.ported.queue_core import Queue, init_project


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'queue.sqlite3'
        self.q = Queue(self.path)

    def test_blocked_not_claimable(self):
        self.q.enqueue('a', 'architecture')
        self.assertIsNone(self.q.claim())
        self.assertEqual(self.q.jobs()[0]['status'], 'BLOCKED')

    def test_persistence_and_idempotent_enqueue(self):
        self.assertTrue(self.q.enqueue('a', 'architecture'))
        other = Queue(self.path)
        self.assertFalse(other.enqueue('a', 'architecture'))
        self.assertEqual(len(other.jobs()), 1)
        self.assertEqual(len(other.events()), 1)

    def test_concurrent_claim_single_winner(self):
        self.q.enqueue('a', 'test', blocked=False)
        self.q.enqueue('b', 'test', blocked=False)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.q.claim(), range(2)))
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertEqual(sum(r['status'] == 'RUNNING' for r in self.q.jobs()), 1)

    def test_success_and_audit(self):
        self.q.enqueue('a', 'test', blocked=False)
        run = self.q.claim()
        self.assertEqual(self.q.finish('a', run['run_token'], success=True, detail='fixture outcome'), 'SUCCEEDED')
        self.assertEqual([x['action'] for x in self.q.events()], ['ENQUEUED_READY', 'CLAIMED', 'SUCCEEDED'])

    def test_three_retries_then_failed(self):
        self.q.enqueue('a', 'test', blocked=False, max_retries=3)
        for expected in ['READY', 'READY', 'READY', 'FAILED']:
            run = self.q.claim()
            self.assertEqual(self.q.finish('a', run['run_token'], success=False, detail='fixture failure'), expected)
        self.assertIsNone(self.q.claim())
        self.assertEqual(self.q.jobs()[0]['attempts'], 4)

    def test_wrong_or_stale_token_rejected(self):
        self.q.enqueue('a', 'test', blocked=False)
        first = self.q.claim()
        with self.assertRaises(ValueError):
            self.q.finish('a', 'wrong', success=True, detail='fixture')
        self.q.finish('a', first['run_token'], success=False, detail='fixture')
        second = self.q.claim()
        self.assertNotEqual(first['run_token'], second['run_token'])
        with self.assertRaises(ValueError):
            self.q.finish('a', first['run_token'], success=True, detail='fixture')

    def test_restart_does_not_reclaim_running_job(self):
        self.q.enqueue('a', 'test', blocked=False)
        run = self.q.claim()
        reopened = Queue(self.path)
        self.assertIsNone(reopened.claim())
        with self.assertRaises(ValueError):
            reopened.interrupt('a', run['run_token'], worker_stopped=False, detail='not verified')
        reopened.interrupt('a', run['run_token'], worker_stopped=True, detail='fixture worker stopped')
        self.assertEqual(reopened.jobs()[0]['status'], 'INTERRUPTED')
        self.assertIsNone(reopened.claim())

    def test_init_pending_project(self):
        (self.root / 'state').mkdir()
        (self.root / 'decisions').mkdir()
        state = {'project_id': 'ASRLAB-EQUIPMENT-001', 'current_phase': 'REQUIREMENTS_APPROVAL',
                 'phases': {'requirements_approval': 'PENDING'}, 'implementation_authorized': False,
                 'production_deployment_authorized': False, 'max_concurrent_jobs': 1, 'max_retries': 3}
        decisions = {'project_id': state['project_id'], 'status': 'PENDING_HUMAN_APPROVAL'}
        sp = self.root / 'state' / 'PROJECT_STATE.json'
        dp = self.root / 'decisions' / 'ENGINEERING_DECISIONS.json'
        sp.write_text(json.dumps(state), encoding='utf-8-sig')
        dp.write_text(json.dumps(decisions), encoding='utf-8-sig')
        q = init_project(self.root)
        self.assertEqual(q.jobs()[0]['status'], 'BLOCKED')
        self.assertEqual(len(init_project(self.root).jobs()), 1)
        self.assertEqual(json.loads(sp.read_text(encoding='utf-8-sig')), state)
        state['implementation_authorized'] = True
        sp.write_text(json.dumps(state), encoding='utf-8-sig')
        with self.assertRaises(ValueError):
            init_project(self.root)


if __name__ == '__main__':
    unittest.main()
