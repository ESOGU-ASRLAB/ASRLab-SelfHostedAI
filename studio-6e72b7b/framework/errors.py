"""Framework-level errors with stable public messages."""
class SchemaMismatch(RuntimeError):
    """The approved schema and the database catalog differ."""


class IntegrityFailure(RuntimeError):
    """A database integrity check did not pass."""


class RequestError(ValueError):
    def __init__(self, message, *, code="invalid_request", status=400):
        super().__init__(message)
        self.code = code
        self.status = status

    def response(self):
        return {"error": {"code": self.code, "message": str(self), "fields": {}}}
