import re
from urllib.parse import parse_qs, urlsplit

from equipment import Missing, create, delete, get, listing, update
from history import add_history, list_history
from inventory import export, stats
from validation import Invalid


def response(code, value):
    from framework.http_runtime import Response

    result = Response.json(code, value)
    return result.status, result.content_type, result.body


ITEM = re.compile(r"/api/equipment/([1-9][0-9]{0,18})(/maintenance)?")


def inventory_route(path, method, route, query, body):
    if route == "/api/equipment":
        if method == "GET":
            return response(200, listing(path, query.get("q", ""), query.get("status")))
        if method == "POST":
            return response(201, create(path, body))
    if method == "GET":
        if route == "/api/equipment/export.csv":
            return 200, "text/csv; charset=utf-8", export(path)
        if route == "/api/dashboard/stats":
            return response(200, stats(path))
    return None


def item_route(path, method, route, body):
    match = ITEM.fullmatch(route)
    if match is None:
        return None
    equipment_id = int(match[1])
    if equipment_id > (1 << 63) - 1:
        return None
    if match[2]:
        if method == "GET":
            return response(200, list_history(path, equipment_id))
        if method == "POST":
            return response(201, add_history(path, equipment_id, body))
        return None
    if method == "GET":
        return response(200, get(path, equipment_id))
    if method == "PATCH":
        return response(200, update(path, equipment_id, body))
    if method == "DELETE":
        if not isinstance(body, dict) or body.keys() != {"confirm"} or body["confirm"] is not True:
            raise Invalid("Deletion requires explicit confirmation")
        delete(path, equipment_id, body["confirm"])
        return 204, "", b""
    return None


def dispatch(path, method, target, body):
    try:
        try:
            url = urlsplit(target)
            if url.scheme or url.netloc or url.fragment:
                raise ValueError("Expected a local path")
            values = parse_qs(url.query, keep_blank_values=True, errors="strict", max_num_fields=16)
        except ValueError as error:
            raise Invalid("Invalid request target") from error
        if values.keys() - {"q", "status"} or any(len(values_for_key) != 1 for values_for_key in values.values()):
            raise Invalid("Invalid query fields")
        query = {key: values_for_key[0] for key, values_for_key in values.items()}
        result = inventory_route(path, method, url.path, query, body)
        if result is None:
            result = item_route(path, method, url.path, body)
        if result is not None:
            return result
    except Invalid as error:
        return response(400, {"error": {"code": "invalid_request", "message": str(error), "fields": {}}})
    except Missing:
        pass
    return response(404, {"error": {"code": "not_found", "message": "Resource not found", "fields": {}}})
