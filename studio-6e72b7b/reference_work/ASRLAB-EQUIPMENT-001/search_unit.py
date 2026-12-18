"""Equipment query adapter for the exact approved pilot schema."""
from contextlib import closing

from database import connect
from framework.query import Select, literal_substring
from validation import Invalid

EQUIPMENT = Select(
    "SELECT id, name, description, status, created_at, updated_at, status_changed_at, deleted_at "
    "FROM equipment WHERE deleted_at IS NULL AND (:status IS NULL OR status = :status) ORDER BY id DESC",
    ("id", "name", "description", "status", "created_at", "updated_at", "status_changed_at", "deleted_at"),
    (("status", (str, type(None))),),
)
STATUSES = ("ACTIVE", "MAINTENANCE", "DECOMMISSIONED")


def search(db, query, status):
    if not isinstance(query, str):
        raise Invalid("Search query must be text")
    if status is not None and (type(status) is not str or status not in STATUSES):
        raise Invalid("Invalid status filter")
    return literal_substring(EQUIPMENT.rows(db, status=status), query, ("name", "description"))


def listing(path, q="", state=None):
    with closing(connect(path)) as db:
        return search(db, q, state)
