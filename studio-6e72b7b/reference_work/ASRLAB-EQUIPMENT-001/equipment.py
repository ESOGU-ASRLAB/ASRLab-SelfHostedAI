from contextlib import closing

from database import connect, now
from framework.transactions import transaction
from validation import Invalid, equipment


class Missing(LookupError):
    pass


def listing(path, q="", state=None):
    from search_unit import listing as verified_listing

    return verified_listing(path, q, state)


def find(db, equipment_id, include_deleted=False):
    with closing(db.execute(
        "SELECT id, name, description, status, created_at, updated_at, status_changed_at, deleted_at "
        "FROM equipment WHERE id = ? AND (? OR deleted_at IS NULL)",
        (equipment_id, include_deleted),
    )) as cursor:
        row = cursor.fetchone()
    if row is None:
        raise Missing("Equipment not found")
    return row


def create(path, body):
    from create_unit import create as create_record

    fields = equipment(body)
    with closing(connect(path)) as db, transaction(db, write=True):
        return create_record(db, fields, now())


def get(path, equipment_id):
    with closing(connect(path)) as db:
        return dict(find(db, equipment_id))


def update(path, equipment_id, body):
    fields = equipment(body, partial=True)
    with closing(connect(path)) as db, transaction(db, write=True):
        previous = dict(find(db, equipment_id))
        if all(previous[name] == value for name, value in fields.items()):
            return previous
        updated = {**previous, **fields, "updated_at": now()}
        if updated["status"] != previous["status"]:
            updated["status_changed_at"] = updated["updated_at"]
        db.execute(
            "UPDATE equipment SET name = :name, description = :description, status = :status, "
            "updated_at = :updated_at, status_changed_at = :status_changed_at "
            "WHERE id = :id AND deleted_at IS NULL", updated,
        )
        return dict(find(db, equipment_id))


def delete(path, equipment_id, confirm):
    if confirm is not True:
        raise Invalid("Deletion requires explicit confirmation")
    with closing(connect(path)) as db, transaction(db, write=True):
        find(db, equipment_id)
        db.execute("UPDATE equipment SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL", (now(), equipment_id))
