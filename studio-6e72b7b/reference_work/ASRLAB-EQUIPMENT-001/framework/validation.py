"""Reusable shape validation. Project decisions stay with the caller."""
from .errors import RequestError


def object_fields(value, *, required=(), optional=(), allow_empty=True):
    required = frozenset(required)
    allowed = required | frozenset(optional)
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise RequestError("Expected an object with string field names")
    if not required <= value.keys() <= allowed or (not allow_empty and not value):
        raise RequestError("Unexpected or missing fields")
    return dict(value)


def text(value, *, minimum=0, maximum, trim=False):
    if not isinstance(value, str):
        raise RequestError("Expected text")
    value = value.strip() if trim else value
    if not minimum <= len(value) <= maximum:
        raise RequestError("Text length outside accepted range")
    return value
