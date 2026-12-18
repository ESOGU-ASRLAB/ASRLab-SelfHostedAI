"""Produce an in-memory read-only snapshot for the isolated layout check."""
import json
from pathlib import Path
import sys
from time import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from benchmarks.model_evaluation import ReadOnlyController
from orchestrator import native_dashboard
from orchestrator.native_profile import NATIVE, ROOT
from orchestrator.native_telemetry import system_resources
from orchestrator.native_worker import Workflow


class Snapshot(ReadOnlyController):
    role_models = Workflow.role_models


controller = Snapshot(NATIVE / "orchestration.sqlite3")
with controller.connection() as db:
    row = db.execute("""
        SELECT r.project FROM native_runs r JOIN projects p ON p.id=r.project
        ORDER BY length(p.title) + length(r.project) DESC LIMIT 1
    """).fetchone()
if row is None:
    raise SystemExit("No existing project is available for layout verification")


def local_resources(workflow):
    state = native_dashboard.read_resources(workflow)
    if state:
        return state
    return {**system_resources(ROOT, {}), "sampled_at": time(), "telemetry_source": "layout_check"}


# Avoid making any Ollama calls when the worker sample has expired.
native_dashboard.live_dashboard_resources = local_resources
selected = row["project"]
state = native_dashboard.overview(controller, selected)
for event in state["events"]:
    if event["action"] == "CLAIMED":
        event.pop("detail", None)
print(json.dumps({"project": selected, "overview": state}, ensure_ascii=False))
