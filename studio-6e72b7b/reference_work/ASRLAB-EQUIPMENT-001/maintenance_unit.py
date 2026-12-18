from equipment import Missing

def append_history(db, equipment_id, fields, stamp):
    cursor = db.execute(
        "SELECT id FROM equipment WHERE id = ? AND deleted_at IS NULL",
        (equipment_id,),
    )
    row = cursor.fetchone()
    if row is None:
        raise Missing
    cursor = db.execute(
        "INSERT INTO maintenance (equipment_id, maintenance_date, created_at, description, type, result) VALUES (?, ?, ?, ?, ?, ?)",
        (equipment_id, fields["maintenance_date"], stamp, fields["description"], fields["type"], fields["result"]),
    )
    last_id = cursor.lastrowid
    cursor = db.execute(
        "SELECT id, equipment_id, maintenance_date, created_at, description, type, result FROM maintenance WHERE id = ?",
        (last_id,),
    )
    return dict(cursor.fetchone())
