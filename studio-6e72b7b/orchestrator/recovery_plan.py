"""Deterministically derive the equipment recovery plan from the approved artifacts."""
from pathlib import Path

from generators.packages import encoded
from orchestrator.controller import digest
from validators.structured import parse

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "contracts/IMPLEMENTATION_CONTRACT.json"
GRAPH = ROOT / "contracts/IMPLEMENTATION_TASK_GRAPH.json"
TESTS = ROOT / "tests/recovery_acceptance.py"
GATES = ROOT / "validators/recovery_code.py"
OPERATOR_INPUTS = tuple(ROOT / name for name in (
    "orchestrator/recovery.py", "orchestrator/recovery_plan.py", "orchestrator/pilot_sandbox.py",
    "orchestrator/runner.py", "orchestrator/controller.py", "orchestrator/pilot.py", "orchestrator/artifacts.py",
    "validators/structured.py", "generators/packages.py", "scripts/15_verify_recovery_harness.py", "tests/test_recovery.py",
))
ARCHITECTURE = "e4f4086b441d59683bff1dd003752d512c3248cd73e5d376699eadbf0ab6ccdf"
REQUIREMENTS = "f74de5a2bf9b344224684199f06fbb30905b8d9e76a7fc6733b8f16a398f5083"
REVISION = "phase12-r1"


def unit(key, module, signature, returns, requires, dependencies, imports, rules, *, tables=(), kind="function"):
    return {"id": key, "path": module, "signature": signature, "returns": returns, "requirements": requires.split(),
            "depends_on": dependencies.split(), "imports": imports.splitlines(), "rules": rules,
            "tables": list(tables), "kind": kind, "test": "test_" + key}


def task_list():
    return [
        unit("invalid", "validation.py", "class Invalid(ValueError)", "exception", "FR-002", "", "",
             "Define the exception class with an empty body.", kind="class"),
        unit("missing", "equipment.py", "class Missing(LookupError)", "exception", "FR-006 FR-008", "", "",
             "Define the exception class with an empty body.", kind="class"),
        unit("utc_now", "database.py", "now()", "UTC ISO-8601 str ending Z", "FR-001 FR-005", "", "from datetime import datetime, timezone",
             "Use current UTC time with microsecond precision."),
        unit("connect", "database.py", "connect(path)", "sqlite3.Connection with sqlite3.Row", "FR-011 NFR-003", "", "import sqlite3",
             "path is str or Path. Caller closes. Enable FK and synchronous FULL on each connection. This function does not create schema."),
        unit("initialize", "database.py", "initialize(path)", "None", "FR-011", "connect", "from pathlib import Path\nfrom contextlib import closing",
             "Initialize the approved DATABASE_SCHEMA.sql adjacent to __file__. Use WAL and an atomic initialization safe for repeat starts. Reject an existing partial schema. executescript commits an existing transaction, so account for that boundary. Close.", tables=("equipment", "maintenance")),
        unit("backup", "database.py", "snapshot(path, destination)", "None", "NFR-003", "connect", "import sqlite3\nfrom pathlib import Path\nfrom contextlib import closing",
             "Both args str or Path. Source must exist, destination must be new. Use source Connection.backup(target Connection); check destination integrity_check and foreign_key_check. Close both."),
        unit("restore", "database.py", "restore(snapshot_path, destination)", "None", "NFR-003", "backup", "from pathlib import Path",
             "Both args str or Path. Restore to a distinct new path using the verified snapshot helper, rejecting a missing source or existing destination. Preserve source."),
        unit("state", "validation.py", "status(value)", "str", "FR-002 FR-007", "invalid", "",
             "Accept only strings ACTIVE, MAINTENANCE, DECOMMISSIONED, else raise Invalid."),
        unit("equipment_input", "validation.py", "equipment(body, partial=False)", "dict[str, str]", "FR-002 FR-005", "state invalid", "",
             "Strict dict. Reject unknown/nonstring values. Trim name 1..120, description maximum 2000 without altering ordinary text. Create preserves default ACTIVE, description empty. PATCH nonempty and only supplied fields returned."),
        unit("maintenance_input", "validation.py", "maintenance(body)", "dict[str, str]", "FR-008", "invalid", "from datetime import date, datetime, timezone",
             "Exact four keys maintenance_date, description, type, result. Strict YYYY-MM-DD, no future UTC dates. Trim nonempty strings with maxima 2000,120,1000."),
        unit("equipment_lookup", "equipment.py", "find(db, equipment_id, include_deleted=False)", "sqlite3.Row or raises Missing", "FR-003 FR-006 FR-008", "missing connect", "",
             "db is open sqlite3.Connection, equipment_id int. Bind ID. Default excludes deleted_at IS NOT NULL; include_deleted True reads existing deleted rows. No transaction or connection ownership.", tables=("equipment",)),
        unit("register", "equipment.py", "create(path, body)", "equipment response dict", "FR-001 FR-002", "connect utc_now equipment_input equipment_lookup", "from contextlib import closing\nfrom database import connect, now\nfrom validation import equipment",
             "Normalize body. Bind INSERT in one transaction, set three timestamps to the same now(), let SQLite allocate id, return dict of row. Close.", tables=("equipment",)),
        unit("equipment_get", "equipment.py", "get(path, equipment_id)", "equipment response dict", "FR-003", "connect equipment_lookup", "from contextlib import closing\nfrom database import connect",
             "Close read connection. Convert nondeleted find result into dict. Missing propagates.", tables=("equipment",)),
        unit("equipment_patch", "equipment.py", "update(path, equipment_id, body)", "equipment response dict", "FR-005 FR-007", "connect utc_now equipment_input equipment_lookup", "from contextlib import closing\nfrom database import connect, now\nfrom validation import equipment",
             "Validate partial body before transaction; BEGIN IMMEDIATE for find then update. Preserve created_at and ID. On real mutation set updated_at and set status_changed_at only when changed. Use fixed SQL and bind all values. Roll back on failure.", tables=("equipment",)),
        unit("equipment_delete", "equipment.py", "delete(path, equipment_id, confirm)", "None", "FR-006", "connect utc_now equipment_lookup invalid", "from contextlib import closing\nfrom database import connect, now\nfrom validation import Invalid",
             "Only confirm is True proceeds. BEGIN IMMEDIATE; use find then set deleted_at only. Use bound SQL, preserve operational status and history, close connection.", tables=("equipment",)),
        unit("search", "equipment.py", "listing(path, q='', state=None)", "list[equipment response dict]", "FR-003 FR-004", "connect state", "from contextlib import closing\nfrom database import connect\nfrom validation import status",
             "Close read connection. Filter deleted_at IS NULL, bind optional exact status. Unicode str.casefold literal search on (name OR description) in Python, including % and _. Descending ID; include DECOMMISSIONED if unfiltered.", tables=("equipment",)),
        unit("history_rows", "history.py", "maintenance_rows(db, equipment_id)", "list[maintenance response dict]", "FR-008", "connect", "",
             "Use existing connection; bind equipment_id and return rows as dicts. ORDER BY maintenance_date ASC, id ASC. Caller owns transaction and connection.", tables=("maintenance",)),
        unit("history_insert", "history.py", "insert_maintenance(db, equipment_id, body, created_at)", "maintenance response dict", "FR-008", "connect", "",
             "Caller owns transaction. Insert bound validated fields with exact column names and return the freshly inserted row as a dict. Let SQLite errors propagate.", tables=("maintenance",)),
        unit("history_read", "history.py", "list_history(path, equipment_id)", "list[maintenance response dict]", "FR-006 FR-008", "connect equipment_lookup history_rows",
             "from contextlib import closing\nfrom database import connect\nfrom equipment import find",
             "Check ID using find(include_deleted=True) to distinguish a missing ID from empty history. Read both in one transaction, return sorted history, close connection.", tables=("equipment", "maintenance")),
        unit("history_append", "history.py", "add_history(path, equipment_id, body)", "maintenance response dict", "FR-006 FR-008", "connect equipment_lookup history_insert maintenance_input utc_now",
             "from contextlib import closing\nfrom database import connect, now\nfrom equipment import find\nfrom validation import maintenance",
             "Validate input; BEGIN IMMEDIATE before checking nondeleted equipment and insert. Only absence and deleted_at block maintenance. Commit on success, roll back on any failure, propagate Invalid/Missing, close.", tables=("equipment", "maintenance")),
        unit("export_cell", "inventory.py", "csv_text(text)", "str", "FR-009", "", "import unicodedata",
             "Preserve ordinary str. Prefix an apostrophe for leading tab/CR/LF or leading ASCII = + - @ after NFKC normalization and whitespace trimming; preserve original payload."),
        unit("csv_export", "inventory.py", "export(path)", "UTF-8 bytes", "FR-009", "search export_cell", "import csv\nimport io\nfrom equipment import listing",
             "csv.writer with four columns id,name,description,status, quote fields and apply csv_text to name and description only. Omit deleted through listing."),
        unit("statistics", "inventory.py", "stats(path)", "statistics response dict", "FR-010", "connect", "from contextlib import closing\nfrom database import connect",
             "Count all nondeleted entries, report zero for absent enum members; maintenance_count is number in MAINTENANCE. Fixed SQL.", tables=("equipment",)),
        unit("responses", "http_routes.py", "response(code, value)", "tuple[int, str, bytes]", "FR-012", "", "import json",
             "Return status, JSON UTF-8 content type, and UTF-8 JSON bytes. Preserve Unicode."),
        unit("route_inventory", "http_routes.py", "inventory_route(path, method, route, query, body)", "HTTP response tuple or None", "FR-001 FR-003 FR-004 FR-009 FR-010", "register search csv_export statistics responses",
             "from equipment import create, listing\nfrom inventory import export, stats",
             "Handle exact collection/create/export/dashboard paths. query is mapping of q, status strings; return None for unmatched route; invalid fields propagate.", tables=("equipment",)),
        unit("route_item", "http_routes.py", "item_route(path, method, route, body)", "HTTP response tuple or None", "FR-005 FR-006 FR-008", "equipment_get equipment_patch equipment_delete history_read history_append responses invalid",
             "import re\nfrom equipment import get, update, delete\nfrom history import list_history, add_history\nfrom validation import Invalid",
             "Numeric positive IDs only. Exact item and maintenance routes. DELETE body must equal exactly one key confirm whose value is True (identity, not equality). DELETE success (204, '', b''). Status 200/201/204, propagate Invalid/Missing, None unmatched."),
        unit("dispatch", "http_routes.py", "dispatch(path, method, target, body)", "HTTP response tuple", "FR-012 NFR-002", "route_inventory route_item responses invalid missing",
             "from urllib.parse import urlsplit, parse_qs\nfrom validation import Invalid\nfrom equipment import Missing",
             "Parse URL, dispatch exact routes before item URLs. Convert Invalid to 400, Missing or unmatched to 404 using a stable error code/message/fields envelope. Propagate unexpected exceptions."),
        unit("request_scope", "http_api.py", "request_allowed(headers, expected_host, method)", "bool", "NFR-002", "", "",
             "headers maps canonical names. Require exact configured loopback Host, any Origin same http scheme and host, reject Sec-Fetch-Site cross-site on mutations."),
        unit("request_body", "http_api.py", "read_json(headers, stream)", "dict", "FR-002 NFR-002", "invalid", "import json\nfrom validation import Invalid",
             "Accept only JSON (optional charset), exact decimal Content-Length in 1..16384, no transfer encoding, bounded read, reject malformed JSON, duplicate keys and nonobjects via Invalid."),
        unit("http_server", "http_api.py", "make_server(path, host='127.0.0.1', port=8080, public_host=None)", "ThreadingHTTPServer", "FR-012 NFR-002", "dispatch request_scope request_body responses invalid",
             "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\nfrom pathlib import Path\nimport logging\nfrom http_routes import dispatch, response\nfrom validation import Invalid",
             "Return server without serving. Guard Host/Origin first. Static allowlist index.html, style.css, app.js beside module under static. No CORS. Route mutations with read_json, generic error envelope, no raw URL/body logs, add CSP/nosniff, content length. Capture actual socket port for port 0."),
        unit("entry", "app.py", "main(argv=None)", "None", "FR-011 NFR-002 NFR-003", "initialize backup restore http_server",
             "import argparse\nfrom database import initialize, snapshot, restore\nfrom http_api import make_server",
             "Parse --db and --port; optional backup/restore commands. Normal server loopback, separate explicit --container mode for isolated container. Ensure server closes. The controller supplies the __main__ entrypoint."),
        unit("ui_html", "static/index.html", "HTML", "UTF-8 HTML", "NFR-004", "", "",
             "Accessible labeled form equipment-form, search-form, feedback, rows, history, maintenance-form, link export. Local style.css and app.js, no inline script, external URLs or inline handlers.", kind="html"),
        unit("ui_style", "static/style.css", "CSS", "UTF-8 CSS", "NFR-004", "ui_html", "",
             "Responsive accessible styles, focus-visible, system fonts, only local CSS, no imports or url().", kind="css"),
        unit("ui_script", "static/app.js", "JavaScript", "UTF-8 JS", "FR-005 FR-008 NFR-004", "ui_html dispatch", "",
             "Use local REST. Use textContent and DOM elements for rendering. Provide CRUD and maintenance history form, search and export, and accessible status. Dispatch inventory-rendered event after list render.", kind="js"),
    ]


def derive(architecture, requirements):
    if digest(architecture.read_bytes()) != ARCHITECTURE or digest(requirements.read_bytes()) != REQUIREMENTS:
        raise ValueError("The approved architecture and requirements hashes must match")
    source = parse(architecture.read_text())
    schema_path = architecture.parent / "DATABASE_SCHEMA.sql"
    api_path = architecture.parent / "API_CONTRACT.json"
    schema = schema_path.read_text()
    api = parse(api_path.read_text())
    for path in (schema_path, api_path):
        if source["review_file_sha256"][path.name] != digest(path.read_bytes()):
            raise ValueError(f"Approved attachment differs: {path.name}")
    task_rows = task_list()
    mapping = {task["id"]: task for task in task_rows}
    allowed_ids = {r["id"] for r in parse(requirements.read_text())}
    seen = set()
    for task in task_rows:
        if (task["id"] in seen or not set(task["depends_on"]) <= seen
                or not set(task["requirements"]) <= allowed_ids):
            raise ValueError("Invalid implementation task graph")
        seen.add(task["id"])
    columns = {"equipment": ["id", "name", "description", "status", "created_at", "updated_at", "status_changed_at", "deleted_at"],
               "maintenance": ["id", "equipment_id", "maintenance_date", "created_at", "description", "type", "result"]}
    contract = {
        "project": "ASRLAB-EQUIPMENT-001", "architecture_sha256": ARCHITECTURE,
        "requirements_sha256": REQUIREMENTS, "schema_sha256": digest(schema_path.read_bytes()),
        "api_attachment_sha256": digest(api_path.read_bytes()), "schema_sql": schema, "columns": columns,
        "types": {"path": "str or pathlib.Path", "equipment_id": "int > 0", "db": "open sqlite3.Connection",
                  "body": "JSON object with string keys", "q": "str", "state": "str or None", "confirm": "bool",
                  "created_at": "UTC ISO-8601 str ending Z", "partial": "bool", "include_deleted": "bool",
                  "code": "HTTP int status", "value": "JSON encodable value", "method": "uppercase HTTP method",
                  "route": "str with an absolute path", "query": "dict[str, str]", "target": "HTTP request-target str",
                  "expected_host": "host[:port] str", "headers": "Mapping[str, str]", "stream": "binary read stream",
                  "host": "str", "port": "int", "public_host": "str or None", "argv": "list[str] or None",
                  "text": "str", "destination": "str or pathlib.Path", "snapshot_path": "str or pathlib.Path"},
        "responses": {"equipment": dict(zip(columns["equipment"], ("int", *(["str"] * 6), "str or null"))),
                      "maintenance": dict(zip(columns["maintenance"], ("int", "int", *(["str"] * 5)))),
                      "statistics": {"total_non_deleted": "int", "counts_by_status": "dict[status,int]", "maintenance_count": "int"},
                      "errors": api["error"], "export": "text/csv UTF-8, id,name,description,status"},
        "api": {**api, "requests": {"create": {"required": ["name"], "optional": ["description", "status"]},
                                     "patch": {"at_least_one_of": ["name", "description", "status"]},
                                     "maintenance": {"required": ["maintenance_date", "description", "type", "result"]},
                                     "delete": {"exact": {"confirm": True}}}},
        "exceptions": {"Invalid": "input policy violation", "Missing": "requested equipment missing or ineligible",
                       "sqlite3.Error": "roll back and close; HTTP must not disclose details"},
        "dependencies": "Only declared Python standard library imports, known local task interfaces, HTML/CSS/Vanilla JS",
        "transactions": {"write_ownership": "public repository entrypoint", "connection_ownership": "the function opening it",
                         "nested_helpers": "borrow db, never commit, roll back or close",
                         "deletion": "deleted_at marks deletion. DECOMMISSIONED is an operational status.",
                         "history": "read existing soft-deleted equipment; append only to nondeleted equipment"},
        "modules": {path: sorted(({"task": t["id"], "signature": t["signature"], "returns": t["returns"],
                                   "transaction_and_behavior": t["rules"]} for t in mapping.values() if t["path"] == path),
                                  key=lambda item: item["task"])
                    for path in sorted({t["path"] for t in task_rows})},
        "later_acceptance": {"NFR-001": "browser p95 workload", "NFR-004": "human task acceptance",
                             "NFR-005": "integrated traceability", "NFR-006": "offline build and local runtime"},
    }
    graph = {"revision": REVISION, "architecture_sha256": ARCHITECTURE, "contract_sha256": digest(encoded(contract)),
             "maximum_attempts": 4, "maximum_targeted_repairs": 1, "tasks": task_rows}
    return contract, graph


def plan_packet():
    files = (CONTRACT, GRAPH, TESTS, GATES, *OPERATOR_INPUTS)
    return {"revision": REVISION, "architecture_sha256": ARCHITECTURE, "requirements_sha256": REQUIREMENTS,
            "files": {f.relative_to(ROOT).as_posix(): digest(f.read_bytes()) for f in files}}
