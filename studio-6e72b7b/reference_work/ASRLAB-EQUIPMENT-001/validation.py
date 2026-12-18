from datetime import date, datetime, timezone
import re

from framework.errors import RequestError
from framework.validation import object_fields, text


class Invalid(ValueError):
    pass


def status(value):
    from search_unit import STATUSES

    if type(value) is not str or value not in STATUSES:
        raise Invalid("Invalid equipment status")
    return value


def equipment(body, partial=False):
    try:
        values = object_fields(body, required=() if partial else ("name",),
                               optional=("name", "description", "status"), allow_empty=False)
        if "name" in values:
            values["name"] = text(values["name"], minimum=1, maximum=120, trim=True)
        if "description" in values:
            values["description"] = text(values["description"], maximum=2000)
    except RequestError as error:
        raise Invalid(str(error)) from error
    if "status" in values:
        values["status"] = status(values["status"])
    if not partial:
        values.setdefault("status", "ACTIVE")
        values.setdefault("description", "")
    return values


def maintenance(body):
    try:
        values = object_fields(body, required=("maintenance_date", "description", "type", "result"))
        day_text = values["maintenance_date"]
        if not isinstance(day_text, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day_text):
            raise Invalid("Maintenance date must be YYYY-MM-DD")
        try:
            day = date.fromisoformat(day_text)
        except ValueError as error:
            raise Invalid("Maintenance date must be a valid calendar date") from error
        if day > datetime.now(timezone.utc).date():
            raise Invalid("Maintenance date cannot be in the future")
        for field, limit in (("description", 2000), ("type", 120), ("result", 1000)):
            values[field] = text(values[field], minimum=1, maximum=limit, trim=True)
    except RequestError as error:
        raise Invalid(str(error)) from error
    return values
