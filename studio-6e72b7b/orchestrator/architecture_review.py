"""Review a validated model draft against the exact approved inputs and central contract."""
from hashlib import sha256

from validators.structured import ARCHITECTURE_GROUPS, IDS, validate
from validators.architecture import check


def check_coverage(source_ids):
    ids = [rid for group in ARCHITECTURE_GROUPS.values() for rid in group]
    check(len(ids) == len(set(ids)) and set(ids) == set(source_ids) == set(IDS),
          "architecture groups cover the requirements baseline once")


def compare(rows, requirements, contract, encode):
    if requirements is not None:
        check_coverage(row["id"] for row in requirements)
    check_coverage(row["id"] for row in rows)
    for group in ARCHITECTURE_GROUPS.values():
        selected = [next(row for row in rows if row["id"] == rid) for rid in group]
        validate(encode(selected).decode(), "architecture", group)
    proposed = contract["proposals"]
    check(set(proposed) == set(IDS), "central contract coverage")
    revised = []
    findings = []
    for row in rows:
        design, verification = proposed[row["id"]]
        revised.append({**row, "original_design": row["design"], "design": design, "verification": verification})
        findings.append({"id": row["id"],
                         "requirement_sha256": (sha256(encode(next(r for r in requirements if r["id"] == row["id"]))).hexdigest()
                                                if requirements is not None else None),
                         "resolution": ("Aligned to contract and unified package"
                                        if row["design"] != design or row["verification"] != verification
                                        else "Draft matches contract proposal")})
    by_id = {row["id"]: row for row in revised}
    for group in ARCHITECTURE_GROUPS.values():
        items = [{key: val for key, val in by_id[rid].items() if key != "original_design"} for rid in group]
        validate(encode(items).decode(), "architecture", group)
    return revised, findings
