import sqlite3
from datetime import datetime, timezone

from database import connect, now
from validation import Invalid, equipment, maintenance, status

class Missing(LookupError):
    pass


def _now():
    return now()


def _normalize_body(body):
    try:
        return equipment(body)
    except Invalid as e:
        raise Invalid(str(e))


def create(path, body):
    body = _normalize_body(body)
    status_val = status(body["status"])
    conn = connect(path)
    try:
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        cur.execute(
            "INSERT INTO equipment (serial, description, status, location, notes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                body.get("serial"),
                body.get("description"),
                status_val,
                body.get("location"),
                body.get("notes"),
                _now(),
                _now(),
            ),
        )
        conn.commit()
        return {
            "serial": body.get("serial"),
            "description": body.get("description"),
            "status": status_val,
            "location": body.get("location"),
            "notes": body.get("notes"),
            "created_at": cur.lastrowid,
            "updated_at": _now(),
        }
    finally:
        conn.close()


def get(path, eid):
    conn = connect(path)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, serial, description, status, location, notes, created_at, updated_at, deleted_at "
            "FROM equipment WHERE id = ? AND deleted_at IS NULL",
            (eid,),
        )
        row = cur.fetchone()
        if row is None:
            raise Missing(f"equipment {eid}")
        return {
            "id": row["id"],
            "serial": row["serial"],
            "description": row["description"],
            "status": row["status"],
            "location": row["location"],
            "notes": row["notes"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


def update(path, eid, body):
    body = _normalize_body(body)
    status_val = status(body["status"])
    conn = connect(path)
    try:
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        cur.execute(
            "SELECT id, status FROM equipment WHERE id = ? AND deleted_at IS NULL",
            (eid,),
        )
        row = cur.fetchone()
        if row is None:
            raise Missing(f"equipment {eid}")
        old_status = row["status"]
        cur.execute(
            "UPDATE equipment "
            "SET serial = ?, description = ?, status = ?, location = ?, notes = ?, updated_at = ? "
            "WHERE id = ?",
            (
                body.get("serial"),
                body.get("description"),
                status_val,
                body.get("location"),
                body.get("notes"),
                _now(),
                eid,
            ),
        )
        conn.commit()
        if old_status == status_val:
            row = cur.execute(
                "SELECT id, serial, description, status, location, notes, created_at, updated_at "
                "FROM equipment WHERE id = ?",
                (eid,),
            ).fetchone()
            return {
                "id": row["id"],
                "serial": row["serial"],
                "description": row["description"],
                "status": row["status"],
                "location": row["location"],
                "notes": row["notes"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        return get(path, eid)
    finally:
        conn.close()


def delete(path, eid, confirm):
    if not confirm:
        raise Invalid("confirm must be True to delete")
    conn = connect(path)
    try:
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        cur.execute(
            "UPDATE equipment SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
            (_now(), eid),
        )
        rows = cur.rowcount
        conn.commit()
        if rows == 0:
            raise Missing(f"equipment {eid}")
        return None
    finally:
        conn.close()


def listing(path, q="", state=None):
    conn = connect(path)
    try:
        cur = conn.cursor()
        like = f"%{q}%" if q else "%"
        where = "deleted_at IS NULL"
        params = []
        if q:
            where += " AND (serial LIKE ? OR description LIKE ?)"
            params.extend([like, like])
        if state is not None:
            where += " AND status = ?"
            params.append(state)
        cur.execute(
            f"SELECT id, serial, description, status, location, notes, created_at, updated_at FROM equipment WHERE {where} ORDER BY id DESC",
            params,
        )
        rows = cur.fetchall()
        return [
            {
                "id": row["id"],
                "serial": row["serial"],
                "description": row["description"],
                "status": row["status"],
                "location": row["location"],
                "notes": row["notes"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]
    finally:
        conn.close()
