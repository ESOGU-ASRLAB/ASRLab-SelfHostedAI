"""Inventory statistics and UTF-8 spreadsheet export."""
from contextlib import closing
import csv
import io
import unicodedata

from database import connect
from equipment import listing
from search_unit import STATUSES


def csv_text(text):
    normalized = unicodedata.normalize("NFKC", text)
    if text.startswith(("\t", "\r", "\n")) or normalized.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def export(path):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(("id", "name", "description", "status"))
    for row in listing(path):
        writer.writerow((row["id"], csv_text(row["name"]), csv_text(row["description"]), row["status"]))
    return buffer.getvalue().encode("utf-8")


def stats(path):
    counts = dict.fromkeys(STATUSES, 0)
    with closing(connect(path)) as db:
        for row in db.execute(
            "SELECT status, count(*) AS count FROM equipment WHERE deleted_at IS NULL GROUP BY status"
        ):
            counts[row["status"]] = row["count"]
    return {
        "total_non_deleted": sum(counts.values()),
        "counts_by_status": counts,
        "maintenance_count": counts["MAINTENANCE"],
    }
