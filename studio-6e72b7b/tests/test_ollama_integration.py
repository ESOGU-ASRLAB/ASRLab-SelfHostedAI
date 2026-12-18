"""Verify the installed Ollama API or run unit tests on explicitly reviewed generated code."""

import argparse
import hashlib
import http.client
import json
from pathlib import Path
import unittest


MODEL = "nemotron-3.5-lightning:30b-a3b-q4_K_M"
DIGEST = "e7a64ff15fb174c42b4f463e5c888c4f2c7b9cabf9e8d65a1c0874405426c1b2"


def local_api(path, data=None):
    connection = http.client.HTTPConnection("127.0.0.1", 11434, timeout=10)
    try:
        if data is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(data), {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"{path} returned HTTP {response.status}")
        return json.load(response)
    finally:
        connection.close()


class OllamaIntegrationTests(unittest.TestCase):
    def test_local_server_version(self):
        self.assertEqual(local_api("/api/version"), {"version": "0.40.19"})

    def test_exact_manifest_is_installed(self):
        matches = [entry for entry in local_api("/api/tags")["models"] if entry["name"] == MODEL]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["digest"], DIGEST)
        self.assertGreaterEqual(matches[0]["size"], 25430738944)

    def test_installed_model_metadata(self):
        metadata = local_api("/api/show", {"model": MODEL})
        self.assertEqual(metadata["details"]["quantization_level"], "Q4_K_M")
        self.assertEqual(metadata["model_info"]["general.architecture"], "nemotron_h_moe")
        self.assertIn("completion", metadata["capabilities"])


class InventoryContractTests(unittest.TestCase):
    """Expectations are written independently of the model's implementation."""

    inventory_class = None

    def setUp(self):
        if self.inventory_class is None:
            self.skipTest("Supply a reviewed inventory file and its SHA-256.")
        self.inventory = self.inventory_class()

    def test_empty_and_unknown_sku(self):
        self.assertEqual(self.inventory.snapshot(), {})
        self.assertEqual(self.inventory.quantity("missing"), 0)

    def test_add_accumulates_each_sku_independently(self):
        self.inventory.add("bolt", 4)
        self.inventory.add("bolt", 5)
        self.inventory.add("nut", 3)
        self.assertEqual(self.inventory.snapshot(), {"bolt": 9, "nut": 3})

    def test_removal_updates_and_deletes_empty_sku(self):
        self.inventory.add("bolt", 6)
        self.inventory.remove("bolt", 2)
        self.assertEqual(self.inventory.quantity("bolt"), 4)
        self.inventory.remove("bolt", 4)
        self.assertEqual(self.inventory.quantity("bolt"), 0)
        self.assertNotIn("bolt", self.inventory.snapshot())

    def test_overdraft_and_unknown_removal_preserve_inventory(self):
        self.inventory.add("bolt", 2)
        for sku, quantity in (("bolt", 3), ("missing", 1)):
            with self.subTest(sku=sku):
                with self.assertRaises(ValueError):
                    self.inventory.remove(sku, quantity)
                self.assertEqual(self.inventory.snapshot(), {"bolt": 2})

    def test_nonpositive_adjustments_preserve_inventory(self):
        self.inventory.add("bolt", 3)
        for operation in (self.inventory.add, self.inventory.remove):
            for quantity in (0, -1):
                with self.subTest(operation=operation.__name__, quantity=quantity):
                    with self.assertRaises(ValueError):
                        operation("bolt", quantity)
                    self.assertEqual(self.inventory.snapshot(), {"bolt": 3})

    def test_snapshot_isolation_and_case_sensitive_keys(self):
        self.inventory.add("Bolt", 3)
        self.inventory.add("bolt", 7)
        snapshot = self.inventory.snapshot()
        snapshot["Bolt"] = 99
        del snapshot["bolt"]
        self.assertEqual(self.inventory.snapshot(), {"Bolt": 3, "bolt": 7})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed-inventory", type=Path)
    parser.add_argument("--sha256", help="SHA-256 of the exact reviewed Python source")
    arguments = parser.parse_args()
    if (arguments.reviewed_inventory is None) != (arguments.sha256 is None):
        parser.error("--reviewed-inventory and --sha256 must be supplied together")

    test_class = OllamaIntegrationTests
    if arguments.reviewed_inventory is not None:
        source = arguments.reviewed_inventory.read_bytes()
        if hashlib.sha256(source).hexdigest() != arguments.sha256:
            parser.error("the reviewed source and supplied SHA-256 do not match")
        scope = {"__name__": "reviewed_inventory"}
        exec(compile(source, str(arguments.reviewed_inventory), "exec"), scope)
        InventoryContractTests.inventory_class = scope["Inventory"]
        test_class = InventoryContractTests

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_class)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
