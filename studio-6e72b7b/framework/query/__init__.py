"""Fixed SQLite read contracts for caller-owned connections."""
from contextlib import closing
from dataclasses import dataclass


@dataclass(frozen=True)
class Select:
    """A trusted SELECT and its exact bindings and result columns.

    Define statements in reviewed source. Values supplied to rows are bound by
    SQLite. Include ORDER BY in the statement when the contract requires order.
    """

    sql: str
    columns: tuple[str, ...]
    parameters: tuple[tuple[str, tuple[type, ...]], ...] = ()

    def __post_init__(self):
        if self.sql.upper().split(maxsplit=1)[:1] != ["SELECT"]:
            raise ValueError("A fixed SELECT statement is required")
        names = tuple(name for name, _ in self.parameters)
        if len(set(names)) != len(names) or not self.columns or len(set(self.columns)) != len(self.columns):
            raise ValueError("Query contract names must be unique")

    def rows(self, db, **bindings):
        """Read rows in statement order and close only the result cursor."""
        if bindings.keys() != {name for name, _ in self.parameters}:
            raise ValueError("Query bindings differ from the declared parameters")
        for name, types in self.parameters:
            if type(bindings[name]) not in types:
                raise ValueError(f"Invalid type for query parameter {name}")
        with closing(db.execute(self.sql, bindings)) as cursor:
            if tuple(field[0] for field in cursor.description) != self.columns:
                raise ValueError("Query columns differ from the declared result")
            return [dict(zip(self.columns, row, strict=True)) for row in cursor]


def literal_substring(rows, query, columns):
    """Filter text columns by Unicode casefolded substring in input order."""
    if not isinstance(query, str):
        raise ValueError("Search query must be text")
    needle = query.casefold()
    if not needle:
        return list(rows)
    return [row for row in rows if any(needle in row[column].casefold() for column in columns)]
