import json
from pathlib import Path
import unittest

from benchmarks.model_routing import validate_routing, verify_model

ROOT=Path(__file__).resolve().parents[1]


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.config=json.loads((ROOT/"configs/model_routing.example.json").read_bytes())

    def test_example_retains_nemotron_and_leaves_developer_pending(self):
        result=validate_routing(self.config)
        self.assertIn("nemotron",result["roles"]["architect"]["model"])
        self.assertIsNone(result["roles"]["developer"]["model"])

    def test_rejects_cloud_and_concurrency(self):
        for key,value in [("fallbacks",["cloud"]),("max_concurrent_jobs",2),("base_url","https://ollama.com"),("activation","production")]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                validate_routing({**self.config,key:value})

    def test_effective_model_mismatch(self):
        tag,sha="qwen2.5-coder:7b","a"*64
        row={"name":tag,"digest":sha}
        self.assertEqual(verify_model(tag,"ollama",tag,[row],sha),row)
        for loaded in ([],[row,row],[{**row,"digest":"b"*64}]):
            with self.assertRaises(ValueError):
                verify_model(tag,"ollama",tag,loaded,sha)
