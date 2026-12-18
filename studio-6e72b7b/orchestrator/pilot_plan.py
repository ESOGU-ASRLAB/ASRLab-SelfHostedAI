"""Small reviewed implementation and test handoffs for the equipment pilot."""

PYTHON = (
    "Return one JSON object with the requested filename as sole key and the complete file as a string. "
    "Code must use Python stdlib only. No external calls, markdown wrappers, tools, or prose. Keep code compact and readable. "
)
STORE = ("Modules are top-level. from database import connect, now. connect(path) returns sqlite3.Connection "
         "with sqlite3.Row, foreign keys, and normal transaction semantics. now() returns a UTC ISO string with Z. ")
VALID = ("from validation import Invalid, equipment, maintenance, status. Invalid extends ValueError. "
         "equipment(body, partial=False) and maintenance(body) return normalized dicts or raise Invalid. "
         "status(value) validates exact enum, returns input or raises Invalid. ")
TASKS = (
    ("database.py", "FR-011,NFR-003", 
     "Implement connect(path), initialize(path), now(), snapshot(path, destination), restore(snapshot_path, destination). "
     "Use DATABASE_SCHEMA.sql next to module, enable WAL plus synchronous FULL at initialization, foreign keys on every connection. "
     "Open existing DB repeatedly and protect fresh initialization via explicit transaction checking tables. "
     "Backup uses SQLite Connection.backup to separate new path, verifies integrity and foreign keys. Restore equally verifies source and rejects existing destination. "
     "No directory deletion, no direct file copies. Closing context managers. CLI is separate."),
    ("validation.py", "FR-002,FR-007,FR-008",
     "Implement Invalid(ValueError), status(value), equipment(body, partial=False), maintenance(body). Strict dicts, exact keys, strings. "
     "Create requires trimmed 1..120 name, optional description length <=2000, optional status default ACTIVE; PATCH needs nonempty known keys, only supplied fields returned. "
     "Statuses ACTIVE MAINTENANCE DECOMMISSIONED. Maintenance keys maintenance_date,description,type,result are required; ISO YYYY-MM-DD no future relative to UTC; trim text length 1..2000,120,1000 respectively."),
    ("equipment.py", "FR-001,FR-003,FR-005,FR-006",
     STORE + VALID + "Implement create(path, body), get(path, id), update(path, id, body), delete(path, id, confirm), listing(path, q='', state=None). "
     "Add Missing(LookupError). Return JSON-ready dictionaries with full fields. Transactional writes, BEGIN IMMEDIATE for read-modify-write. "
     "All normal reads exclude deleted_at. Delete requires confirm is True and returns None. Same status preserves status_changed_at. "
     "Set updated_at on actual changes, preserve created_at. Listing id descending, binds exact status and Python casefold literal name OR description; %/_ literal. "
     "Use SQL parameters, avoid unchecked identifiers, explicit close."),
    ("history.py", "FR-008,FR-006",
     STORE + VALID + "from equipment import Missing. Implement list_history(path, id) and add_history(path, id, body). "
     "Use dedicated maintenance table, order ascending date then id, history readable for deleted equipment, missing equipment raises Missing. "
     "New entries only on non-deleted equipment, allow all three operational statuses, append transaction with BEGIN IMMEDIATE and foreign keys. Return dict or list of dicts. "
     "No physical deletion."),
    ("inventory.py", "FR-009,FR-010",
     STORE + "from equipment import listing. Implement export(path) returning UTF-8 bytes using csv.writer with four columns id,name,description,status. "
     "For risky name/description prefix apostrophe when any formula prefix = + - @ after Unicode NFKC/leading whitespace or leading tab CR LF. "
     "Preserve ordinary value, quote all fields. Only non-deleted rows. Implement stats(path) returning total_non_deleted, counts_by_status with all three statuses and zero counts, "
     "maintenance_count equal to MAINTENANCE tally. Add no outside access."),
    ("http_routes.py", "FR-010,FR-012,NFR-002",
     "Implement dispatch(path, method, target, body) -> (status, media_type, bytes). "
     "Use equipment.create/get/update/delete/listing, history.list_history/add_history, inventory.export/stats as named. "
     "equipment.Missing, validation.Invalid. Router receives parsed JSON dict or None, uses urlsplit and parse_qs. "
     "Exact routes GET/POST /api/equipment, GET/PATCH/DELETE /api/equipment/{id}, GET/POST /api/equipment/{id}/maintenance, GET /api/equipment/export.csv, GET /api/dashboard/stats. "
     "Require DELETE body exactly {'confirm': true}; return empty 204. 404 missing/unknown, 400 validation with {error:{code,message,fields:{}}}. "
     "CSV returns text/csv; charset=utf-8. provide json_response(status, value) and error(status, code, message) helpers. Let unexpected errors propagate."),
    ("http_api.py", "NFR-002,FR-012",
     "Implement make_server(path, host='127.0.0.1', port=8080, public_host=None) returning ThreadingHTTPServer, no serve loop. "
     "from http_routes import dispatch,error. RequestHandler. Verify Host exact 127.0.0.1/localhost with real port or exact public_host; reject any mismatched Origin or cross-site mutation. "
     "For POST PATCH DELETE require JSON MIME/type, bounded body <=16384 and exact length, reject transfer encoding. Empty/invalid JSON returns 400. "
     "Static GET allowlist / -> index.html, /app.js and /style.css under static folder next to module with MIME types, no arbitrary paths. "
     "Catch server errors with generic error response and safe local log by exception type, never log raw URLs/bodies. JSON no caching, nosniff, CSP self, proper length, CSV download header, no CORS. "
     "Implement do_GET/POST/PATCH/DELETE and disable default request logging. For port 0 use real bound port."),
    ("app.py", "FR-011,NFR-002,NFR-003",
     "Implement stdlib argparse entry point: --db default data/equipment.sqlite3, --port default 8080, --container flag. "
     "Optional subcommands backup DEST and restore SNAPSHOT call database.snapshot/restore. Otherwise database.initialize, "
     "http_api.make_server(path,host,port,public_host). Bind 127.0.0.1 by default. In explicit --container mode bind 0.0.0.0 "
     "with expected external Host header 127.0.0.1:<port> for loopback container publication. Docker runtime is separately controlled. "
     "Handle KeyboardInterrupt and close server. No external access."),
    ("static/index.html", "NFR-004,FR-010",
     "Generate accessible minimalist equipment inventory UI. Relative /style.css /app.js and /history.js (app.js before history.js), no inline JS, no third-party links. "
     "Include form id equipment-form with hidden id field name id, inputs name/description/status, submit and reset button. "
     "Search form id search-form with q and status. Use explicit labels, empty status filter option, status enum ACTIVE MAINTENANCE DECOMMISSIONED. "
     "Provide tbody id rows with columns ID, name, description, status, actions; output id stats; live feedback id feedback. "
     "Anchor id export to /api/equipment/export.csv. Include maintenance panel id maintenance-panel with list id history and form id maintenance-form with maintenance_date,description,type,result. "
     "Reset button id cancel, all shared IDs exact. Table/manual links safely readable."),
    ("static/style.css", "NFR-004",
     "Create accessible responsive CSS for semantic HTML inventory forms, tables, feedback and maintenance panel. Use system fonts, restrained dark teal/ink accent and light background, normal focus-visible indicators. "
     "No external URLs, fonts, animations or image dependency. HTML IDs equipment-form, search-form, rows, feedback, maintenance-panel."),
    ("static/app.js", "FR-001,FR-004,FR-005,FR-006",
     "Vanilla JS implement local list/search, create/edit/update, confirmed soft delete, stats, form reset, error feedback, safe DOM textContent (never innerHTML). "
     "Named form ids equipment-form, search-form, rows (tbody), feedback, stats, cancel. equipment form fields id, name, description, status; use form.elements.namedItem to avoid name collision. "
     "search fields q/status; list endpoint GET /api/equipment and stats GET /api/dashboard/stats. Use only relative paths. "
     "Define request(url, method='GET', body) for JSON, handle 204; define notify(text). For each row add Edit, Delete, History buttons; History calls global showHistory(id) defined separately. "
     "Document event 'inventory-rendered' fires on completed list and rows update for performance verification. Avoid inline JS."),
    ("static/history.js", "FR-008,NFR-004",
     "Vanilla JS global async function showHistory(id), register maintenance-form submit. Use maintenance-panel, history list, "
     "maintenance-form and its named maintenance_date,description,type,result fields. Use request(url,method,body) and notify(text) defined in app.js. "
     "Render values via textContent and append; new records POST then refresh; no external paths. State selected equipment in module top-level, no edits/deletes. "
     "index.html may be amended by a separate Nemotron integration task if script tag is missing."),
)
