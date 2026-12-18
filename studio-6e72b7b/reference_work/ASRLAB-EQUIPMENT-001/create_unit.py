def create(db, fields, stamp):
    cursor = db.execute(
        "INSERT INTO equipment (name, description, status, created_at, updated_at, status_changed_at) VALUES (?, ?, ?, ?, ?, ?)",
        (fields["name"], fields["description"], fields["status"], stamp, stamp, stamp)
    )
    rowid = cursor.lastrowid
    cursor = db.execute(
        "SELECT id, name, description, status, created_at, updated_at, status_changed_at, deleted_at FROM equipment WHERE id = ?",
        (rowid,)
    )
    return dict(cursor.fetchone())
