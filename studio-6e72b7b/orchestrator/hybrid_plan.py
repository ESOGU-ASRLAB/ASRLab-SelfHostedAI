"""Route approved pilot work by capability without changing its source requirements."""
import json
from pathlib import Path

from orchestrator.recovery_plan import GRAPH

FRAMEWORK = {
    "connect": "framework/database.py", "initialize": "framework/schema_loader.py",
    "backup": "framework/backup.py", "restore": "framework/backup.py",
    "responses": "framework/http_runtime.py", "request_scope": "framework/http_runtime.py",
    "request_body": "framework/http_runtime.py", "http_server": "framework/http_runtime.py",
}
REUSE = ("invalid", "missing", "utc_now", "connect")
EXPERIMENT = (
    {
        "id": "register", "path": "create_unit.py", "signature": "create(db, fields, stamp)",
        "kind": "function", "imports": [], "test": "ExperimentTests.test_register", "requirements": ["FR-001", "FR-002"],
        "scope": "db is a sqlite3.Row connection inside a trusted write transaction; caller owns it. "
                 "fields is already validated with name, description, status. stamp is a trusted UTC string. "
                 "Use fixed bound SQL and all three timestamps set to stamp. Return the inserted full row as a dict. "
                 "Let failures propagate. Do not open/close or commit/rollback the connection.",
        "tables": ["equipment"],
    },
    {
        "id": "history_append", "path": "maintenance_unit.py", "signature": "append_history(db, equipment_id, fields, stamp)",
        "kind": "function", "imports": ["from equipment import Missing"], "test": "ExperimentTests.test_history_append",
        "requirements": ["FR-006", "FR-008"],
        "scope": "db returns sqlite3.Row and is inside a trusted write transaction. fields is already validated, with "
                 "maintenance_date, description, type, result. stamp is UTC. With bound SQL check the equipment exists and "
                 "deleted_at is NULL; raise Missing otherwise. DECOMMISSIONED remains eligible. "
                 "Insert history and return its full row as dict. Preserve existing rows. Caller owns transactions and connection.",
        "tables": ["equipment", "maintenance"],
    },
    {
        "id": "search", "path": "search_unit.py", "signature": "search(db, query, status)",
        "kind": "function", "imports": [], "test": "ExperimentTests.test_search", "requirements": ["FR-003", "FR-004"],
        "scope": "db returns sqlite3.Row; caller owns it. query is text, status is an approved enum or None. "
                 "Use fixed SQL with bound status when supplied and deleted_at IS NULL; descending ID. Use Python casefold literal "
                 "substring across name OR description, including literal percent and underscore. "
                 "Return full rows as dicts. Include decommissioned rows unless filtered or deleted.",
        "tables": ["equipment"],
    },
)


def classify():
    graph = json.loads(Path(GRAPH).read_bytes())
    tasks = []
    for task in graph["tasks"]:
        key = task["id"]
        route = "A_framework" if key in FRAMEWORK else "C_integration" if key in (*REUSE, "entry") else "B_nemotron"
        owner = FRAMEWORK.get(key, "existing independently verified unit" if key in REUSE else None)
        tasks.append({**task, "route": route, "implementation_source": owner,
                      "integration": "C_integration", "gate": "D_independent_verification"})
    mapping = {row["id"]: [] for row in tasks}
    for row in tasks:
        for req in row["requirements"]:
            mapping.setdefault(req, []).append(row["id"])
    trace = {key: val for key, val in mapping.items() if key.startswith(("FR-", "NFR-"))}
    trace.update({"NFR-001": ["D_browser_performance"], "NFR-005": ["D_traceability_and_dependency_inventory"],
                  "NFR-006": ["D_offline_build_and_runtime"]})
    trace["NFR-004"].append("D_human_usability_acceptance")
    return {
        "tasks": tasks, "requirements_traceability": trace,
        "routing": {"A_framework": "Codex-authored project-independent infrastructure",
                    "B_nemotron": "local Nemotron semantic logic",
                    "C_integration": "trusted controller, hash-bound assembly",
                    "D_independent_verification": "trusted harness plus original acceptance tests",
                    "human": "architecture and methodology approval, final release decision"},
        "experiment": EXPERIMENT,
        "deferred_integration": {
            "validated_fields": "Retain project-specific validators as semantic units; experiment fixtures supply validated fields",
            "compatibility": "Keep original path-based public interfaces using verified wiring to transaction-injected units",
            "container_http": "Generic loopback runtime verifies host-native access. The separate approved container listener and loopback publication require later offline packaging verification",
        },
    }
