CREATE TABLE equipment (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 120),
 description TEXT NOT NULL DEFAULT '' CHECK(length(description)<=2000),
 status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','MAINTENANCE','DECOMMISSIONED')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, status_changed_at TEXT NOT NULL,
 deleted_at TEXT
);
CREATE TABLE maintenance (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE RESTRICT,
 maintenance_date TEXT NOT NULL, created_at TEXT NOT NULL,
 description TEXT NOT NULL CHECK(length(description) BETWEEN 1 AND 2000),
 type TEXT NOT NULL CHECK(length(type) BETWEEN 1 AND 120),
 result TEXT NOT NULL CHECK(length(result) BETWEEN 1 AND 1000)
);
CREATE INDEX maintenance_order ON maintenance(equipment_id,maintenance_date,id);
