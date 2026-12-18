#!/usr/bin/env python3
"""Check local CSV import behavior with a benign arithmetic and text fixture."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from validators.architecture import csv_fixture

TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
NORMAL = "44,34,76,1,,1033,false,true"


def cells(path):
    with zipfile.ZipFile(path) as ods:
        document = ET.fromstring(ods.read("content.xml"))
    return sum(TABLE + "formula" in node.attrib for node in document.iter(TABLE + "table-cell"))


def main():
    with tempfile.TemporaryDirectory(prefix="asrlab-calc-") as tmp:
        root = Path(tmp)
        env = {"PATH": os.defpath, "HOME": tmp, "XDG_CONFIG_HOME": tmp,
               "XDG_RUNTIME_DIR": tmp, "SAL_USE_VCLPLUGIN": "svp", "LC_ALL": "C.UTF-8"}
        program = ["libreoffice", f"-env:UserInstallation={(root / 'profile').as_uri()}", "--headless"]
        version = subprocess.run([*program, "--version"], env=env, capture_output=True, text=True,
                                 timeout=20, check=True).stdout.strip()
        cases = {"transformed": csv_fixture(), "arithmetic_control": "=1+1\n"}
        results = {}
        for name, data in cases.items():
            path = root / (name + ".csv")
            path.write_text(data, encoding="utf-8")
            result = subprocess.run([*program, f"--infilter=Text - txt - csv (StarCalc):{NORMAL}",
                                     "--convert-to", "ods", "--outdir", tmp, str(path)], env=env,
                                    capture_output=True, text=True, timeout=25, check=True)
            results[name] = {"formula_cells": cells(root / (name + ".ods")), "exit_code": result.returncode}
    if results["transformed"]["formula_cells"] != 0 or results["arithmetic_control"]["formula_cells"] != 1:
        raise ValueError(f"Import outcome differs from the benign formula control: {results}")
    print(json.dumps({"application": version, "mode": "headless CSV to ODS import",
                      "filter": NORMAL, "observations": results, "excel": "NOT_RUN",
                      "csv_save_and_reopen": "NOT_RUN"}, indent=2))


if __name__ == "__main__":
    main()
