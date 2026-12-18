"""Deterministic adapters for the approved public interfaces.

The controller assembles each definition with its declared imports. The
verified model functions remain in their original isolated modules.
"""
from contextlib import closing
from pathlib import Path


def status(value):
    from search_unit import STATUSES

    if type(value) is not str or value not in STATUSES:
        raise Invalid("Invalid equipment status")
    return value


def initialize(path):
    from framework.schema_loader import Schema

    artifact = Path(__file__).with_name("DATABASE_SCHEMA.sql").read_bytes()
    schema = Schema.from_bytes(artifact, "5dd1151be6e01437890180c5b8b39200bbdbad51d06a1774c854f6f055881fca")
    schema.initialize(path, connection_factory=connect)


def snapshot(path, destination):
    from framework.backup import snapshot as verified_snapshot

    verified_snapshot(path, destination)


def restore(snapshot_path, destination):
    from framework.backup import restore as verified_restore

    verified_restore(snapshot_path, destination)


def create(path, body):
    from create_unit import create as create_record
    from framework.transactions import transaction

    fields = equipment(body)
    with closing(connect(path)) as db, transaction(db, write=True):
        return create_record(db, fields, now())


def get(path, equipment_id):
    with closing(connect(path)) as db:
        return dict(find(db, equipment_id))


def listing(path, q="", state=None):
    from search_unit import listing as verified_listing

    return verified_listing(path, q, state)


def maintenance_rows(db, equipment_id):
    from framework.query import Select

    selected = Select(
        "SELECT id, equipment_id, maintenance_date, created_at, description, type, result "
        "FROM maintenance WHERE equipment_id = :equipment_id ORDER BY maintenance_date ASC, id ASC",
        ("id", "equipment_id", "maintenance_date", "created_at", "description", "type", "result"),
        (("equipment_id", (int,)),),
    )
    return selected.rows(db, equipment_id=equipment_id)


def insert_maintenance(db, equipment_id, body, created_at):
    from contextlib import closing

    with closing(db.execute(
        "INSERT INTO maintenance (equipment_id, maintenance_date, created_at, description, type, result) "
        "VALUES (?, ?, ?, ?, ?, ?) RETURNING id, equipment_id, maintenance_date, created_at, description, type, result",
        (equipment_id, body["maintenance_date"], created_at, body["description"], body["type"], body["result"]),
    )) as cursor:
        return dict(cursor.fetchone())


def list_history(path, equipment_id):
    from framework.transactions import transaction

    with closing(connect(path)) as db, transaction(db):
        find(db, equipment_id, include_deleted=True)
        return maintenance_rows(db, equipment_id)


def add_history(path, equipment_id, body):
    from framework.transactions import transaction
    from maintenance_unit import append_history

    fields = maintenance(body)
    with closing(connect(path)) as db, transaction(db, write=True):
        return append_history(db, equipment_id, fields, now())


def response(code, value):
    from framework.http_runtime import Response

    result = Response.json(code, value)
    return result.status, result.content_type, result.body


def request_allowed(headers, expected_host, method):
    from framework.http_runtime import MUTATIONS

    return (headers.get("Host") == expected_host
            and headers.get("Origin", f"http://{expected_host}") == f"http://{expected_host}"
            and (method not in MUTATIONS or headers.get("Sec-Fetch-Site") != "cross-site"))


def read_json(headers, stream):
    from framework.errors import RequestError
    from framework.http_runtime import read_json as verified_read_json

    try:
        return verified_read_json(headers, stream)
    except RequestError as error:
        raise Invalid(str(error)) from error


def make_server(path, host="127.0.0.1", port=8080, public_host=None):
    from framework.http_runtime import Response, serve

    if public_host is not None:
        raise ValueError("The offline runtime requires the verified local listener")
    static = Path(__file__).with_name("static")
    resources = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
                 "/style.css": ("style.css", "text/css"), "/app.js": ("app.js", "text/javascript")}

    def route(method, target, body):
        if method in {"GET", "HEAD"} and target in resources:
            name, media = resources[target]
            if (static / name).is_file():
                return Response(200, f"{media}; charset=utf-8", (static / name).read_bytes())
        return Response(*dispatch(path, "GET" if method == "HEAD" else method, target, body))

    return serve(route, host=host, port=port)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local equipment pilot")
    parser.add_argument("--db", required=True)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--container", action="store_true")
    commands = parser.add_subparsers(dest="action")
    for command in ("backup", "restore"):
        commands.add_parser(command).add_argument("destination")
    args = parser.parse_args(argv)
    if args.action:
        if args.action == "backup":
            snapshot(args.db, args.destination)
        else:
            restore(args.db, args.destination)
        return
    if args.container:
        parser.error("The container listener requires independent offline packaging verification")
    initialize(args.db)
    server = make_server(args.db, host="127.0.0.1", port=args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
