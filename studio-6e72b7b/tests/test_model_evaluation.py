from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import unittest

from benchmarks.model_evaluation import (TASKS, complete_function_candidate, make_candidate, next_unit,
    record, summary, transaction_review)
from benchmarks.model_transport import gateway_output, openclaw_call, request_policy
from orchestrator.runner import Uncertain


class LocalEvaluationTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("ASRLAB_TEST_OPENCLAW_WIRE") == "1", "Requires the local OpenClaw CLI")
    def test_real_cli_with_synthetic_ollama_stream(self):
        tag="qwen2.5-coder:7b"
        expected="literal \\n def fixture"

        def backend(path, body=None):
            if path == "/api/show":
                return {"details":{},"model_info":{},"capabilities":["completion"]}
            if path == "/api/version":
                return {"version":"0.40.19"}
            return {"models":[]}

        @contextmanager
        def stream(body):
            base={"model":tag,"created_at":"2026-12-03T00:00:00Z"}
            parts=[{**base,"message":{"role":"assistant","content":expected},"done":False},
                   {**base,"message":{"role":"assistant","content":""},"done":True,"done_reason":"stop",
                    "prompt_eval_count":4,"eval_count":2,"eval_duration":1000}]
            yield iter((json.dumps(part)+"\n").encode() for part in parts)

        with tempfile.TemporaryDirectory() as temp:
            reply, provider=openclaw_call(Path(temp),tag,"synthetic prompt",backend,stream)
            self.assertEqual(reply,expected)
            self.assertEqual(provider["eval_count"],2)

    def test_policy_preserves_exact_prompt_and_budget(self):
        body={"model":"tag","messages":[{"role":"user","content":"line \\n literal"}],
              "options":{"num_ctx":16384,"num_predict":2048},"tools":[]}
        request_policy(body,"tag","line \\n literal")
        for other in ({**body,"model":"other"},{**body,"tools":[{}]},{**body,"options":{}},
                      {**body,"messages":[{"role":"system","content":"other"}]}):
            with self.assertRaises(ValueError):
                request_policy(other,"tag","line \\n literal")
        envelope={"ok":True,"transport":"local","provider":"ollama","model":"tag","attempts":[],
                  "outputs":[{"text":"\\n def original"}]}
        self.assertEqual(gateway_output(envelope,"tag"),"\\n def original")
        with self.assertRaises(Uncertain):
            gateway_output({**envelope,"attempts":["fallback"]},"tag")

    def test_failure_of_first_unit_leaves_others_eligible(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp)
            for key in TASKS:
                for i in range(1,5):
                    row=run/key/f"{i:02d}"
                    self.assertEqual(next_unit(run),(key,i))
                    record(row/"started.json",{"started_at":"2026-12-03T00:00:00+00:00"})
                    record(row/"result.json",{"status":"FAIL","category":"formatting"})
            self.assertIsNone(next_unit(run))
            result=summary(run)
            self.assertEqual((result["calls"],result["tasks_attempted"],result["accepted"]),(12,3,0))
            self.assertEqual(result["status"],"COMPLETE")
            self.assertEqual(result["failure_categories"]["formatting"],12)

    def test_pending_or_uncertain_stops_more_calls(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp)
            row=run/"register/01"
            record(row/"started.json",{})
            with self.assertRaisesRegex(ValueError,"review or reconciliation"):
                next_unit(run)
            record(row/"result.json",{"status":"UNCERTAIN"})
            with self.assertRaises(Uncertain):
                next_unit(run)

    def test_complete_function_variant_has_strict_extraction(self):
        task=TASKS["register"]
        source='def create(db, fields, stamp):\n    return dict(db.execute("SELECT * FROM equipment WHERE id=?", (1,)).fetchone())'
        self.assertEqual(complete_function_candidate(source,task), (source+"\n").encode())
        for raw in (source+"\nfoo()", "import os\n"+source, source.replace("stamp)", "other)")):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                complete_function_candidate(raw,task)

    def test_preserves_original_format_and_rejects_bad_transaction_ownership(self):
        unit=TASKS["register"]
        for raw in ("def create(db, fields, stamp):\n    return None","db.commit()\nreturn None",
                    "with db:\n    pass\nreturn None"):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                transaction_review(make_candidate(raw,unit)[1])
        with self.assertRaises(SyntaxError):
            make_candidate(r'return \"escaped\"',unit)
        transaction_review(make_candidate('return dict(db.execute("SELECT * FROM equipment WHERE id=?", (1,)).fetchone())',unit)[1])
