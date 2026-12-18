"""Render the portable architecture documents from the central equipment contract."""
from validators.architecture import check

COMPONENTS = (
    ("HTTP and static UI", "app.py · http_api.py · static/",
     "Serve the same-origin local REST API and static HTML, CSS and JavaScript. Validate Host and Origin for mutations. "
     "Dispatch exact static/API paths before dynamic equipment routes. Return the central error envelope."),
    ("Validation and service", "validation.py · service.py",
     "Validate supplied fields server-side. Apply confirmation, status transition and soft-deletion rules. "
     "Create timestamps in UTC. Preserve existing maintenance rows and expose ordered history."),
    ("Repository and snapshots", "repository.py",
     "Use parameterized SQLite transactions, WAL and foreign keys on each connection. Use the SQLite Backup API for "
     "verified snapshots and restore into a separate database. Limit all normal listing to deleted_at IS NULL."),
    ("Search, CSV and statistics", "service.py · repository.py",
     "Use Unicode casefold literal matching across name OR description combined with optional exact status. Scan "
     "non-deleted rows in descending ID, retaining decommissioned rows by default. Preserve ordinary text in CSV "
     "and transform formula-like values. Count all three statuses including zero counts."),
    ("Offline packaging", "Dockerfile · local operator",
     "Use a preloaded digest-pinned image and persistent volume. Verify offline build, external-egress restriction and "
     "127.0.0.1 host publication for the application separately. The agent sandbox keeps network none."),
)


def artifacts(contract, designs, encode):
    routes = [{"method": method, "path": path, "behavior": behavior}
              for method, path, behavior in contract["api"]]
    check(len(routes) == 9 and len({(item["method"], item["path"]) for item in routes}) == 9
          and all(item["path"].startswith("/api/") for item in routes), "consistent API routes")
    api = {"base_path": "/api", "encoding": "UTF-8", "routes": routes, "error": contract["error_contract"],
           "query": {"q": "Unicode casefold literal substring", "status": contract["statuses"]},
           "mutation": {"media_type": "application/json", "delete_confirmation": {"confirm": True}}}
    components = ["# Component design"]
    for label, modules, body in COMPONENTS:
        components.extend(["", f"## {label}", "", modules, "", body])
    decisions = ["# Architecture decisions", "", "The reviewer decides the following open proposals.",
                 "", *[f"- {item}" for item in contract["review_required"]], "",
                 "## Local runtime boundaries", "", contract["deployment"],
                 "", "## Spreadsheet scope", "",
                 "CSV quoting preserves field boundaries. The leading apostrophe changes selected exported values. "
                 "Record tested versions and import settings. Test save and reopen separately wherever claimed.",
                 "", "## Release evidence still required", "", *[f"- {item}" for item in contract["release_pending"]]]
    plan = ["# Verification plan", "", "Architecture fixtures cover schema execution and CSV transformation. "
            "Application acceptance tests are NOT_RUN.", "", "## Application acceptance", ""]
    plan += [f"- TEST-{row['id']} · {row['verification']}" for row in designs]
    return {
        "DATABASE_SCHEMA.sql": contract["schema_sql"].encode("utf-8"),
        "API_CONTRACT.json": encode(api),
        "COMPONENT_DESIGN.md": ("\n".join(components) + "\n").encode("utf-8"),
        "ARCHITECTURE_DECISIONS.md": ("\n".join(decisions) + "\n").encode("utf-8"),
        "VERIFICATION_PLAN.md": ("\n".join(plan) + "\n").encode("utf-8"),
    }
