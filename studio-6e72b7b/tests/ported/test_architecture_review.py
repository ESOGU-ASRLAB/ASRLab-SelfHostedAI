import contextlib
import io
import json
import sqlite3
import unittest
from orchestrator.ported import architecture_review as rev
from orchestrator.ported import architecture_runner as ar
import test_architecture_runner as fixtures

class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.ArchitectureTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.f.approve()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ar.run(self.f.c,self.f.w,self.f.fake),0)
        self.c=self.f.c; self.q=self.f.q
        self.src=next((self.c/'logs').glob('*/ARCHITECTURE_DRAFT.json'))
        self.sha=ar.digest(self.src.read_bytes())
    def prepare(self): return rev.manage(self.c,self.sha,'prepare')
    def test_prepare_preserves_original_and_job(self):
        before=self.q.jobs(); self.assertEqual(self.prepare()['architecture_approval'],'PENDING')
        self.assertEqual(before,self.q.jobs()); self.assertEqual(ar.digest(self.src.read_bytes()),self.sha)
        obj=json.loads(rev.location(self.c).read_bytes()); self.assertEqual([x['id'] for x in obj['designs']],ar.IDS)
        self.assertEqual(obj['software_tests'],'NOT_RUN'); self.assertFalse(obj['implementation_authorized'])
    def test_idempotent(self):
        a=self.prepare(); n=len(self.q.events()); self.assertEqual(a,self.prepare()); self.assertEqual(n,len(self.q.events()))
    def test_wrong_source_hash(self):
        with self.assertRaises(ValueError): rev.manage(self.c,'0'*64,'prepare')
    def test_source_tamper(self):
        self.src.write_bytes(b'{}')
        with self.assertRaises(ValueError): self.prepare()
    def test_checkpoint_tamper(self):
        (self.src.parent/'identity.json').write_bytes(b'[]')
        with self.assertRaises(ValueError): self.prepare()
    def test_baseline_tamper(self):
        self.f.draft.write_bytes(b'{}')
        with self.assertRaises(ValueError): self.prepare()
    def test_unapproved_blocks(self):
        with self.q.transaction() as db: db.execute("UPDATE workflow_review SET status='PENDING'")
        with self.assertRaises(ValueError): self.prepare()
    def test_review_tamper(self):
        self.prepare(); rev.location(self.c).write_bytes(b'{}')
        with self.assertRaises(ValueError): rev.manage(self.c,self.sha,'status')
    def test_approval_requires_confirmation_and_hash(self):
        a=self.prepare(); sha=a['revision_sha256']
        with self.assertRaises(ValueError): rev.manage(self.c,self.sha,'approve',sha,'reviewer',False)
        with self.assertRaises(ValueError): rev.manage(self.c,self.sha,'approve','0'*64,'reviewer',True)
    def test_approval_does_not_release(self):
        a=self.prepare(); before=self.q.jobs(); b=rev.manage(self.c,self.sha,'approve',a['revision_sha256'],'reviewer',True)
        self.assertEqual(b['architecture_approval'],'APPROVED'); self.assertFalse(b['implementation_authorized']); self.assertFalse(b['production_deployment_authorized']); self.assertEqual(self.q.jobs(),before)
        self.assertEqual(rev.manage(self.c,self.sha,'status'),b)
    def test_proposed_ddl(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('PRAGMA foreign_keys=ON'); db.executescript(rev.SCHEMA)
            db.execute("INSERT INTO equipment(name,status,created_at,updated_at,status_changed_at) VALUES('x','DECOMMISSIONED','t','t','t')")
            db.execute("INSERT INTO maintenance(equipment_id,maintenance_date,created_at,description,type,result) VALUES(1,'2026-01-01','t','d','m','r')")
            self.assertEqual(db.execute('SELECT count(*) FROM equipment WHERE deleted_at IS NULL').fetchone()[0],1)
            db.execute("UPDATE equipment SET deleted_at='t' WHERE id=1")
            self.assertEqual(db.execute('SELECT count(*) FROM maintenance').fetchone()[0],1)
            with self.assertRaises(sqlite3.IntegrityError): db.execute("UPDATE equipment SET status='INVALID'")
            with self.assertRaises(sqlite3.IntegrityError): db.execute('DELETE FROM equipment WHERE id=1')

if __name__=='__main__': unittest.main()
