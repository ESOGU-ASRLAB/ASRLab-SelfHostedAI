from contextlib import closing

from database import connect, now
from equipment import find
from framework.transactions import transaction
from validation import maintenance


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
    with closing(connect(path)) as db, transaction(db):
        find(db, equipment_id, include_deleted=True)
        return maintenance_rows(db, equipment_id)


def add_history(path, equipment_id, body):
    from maintenance_unit import append_history

    fields = maintenance(body)
    with closing(connect(path)) as db, transaction(db, write=True):
        return append_history(db, equipment_id, fields, now())
