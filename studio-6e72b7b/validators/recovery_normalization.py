"""Auditable envelope normalization and trusted contract scaffolds."""
import ast
from dataclasses import dataclass
import io
import re
import textwrap
import tokenize

from validators.recovery_code import validate

LANGUAGES = {"function": ("python", "py"), "class": ("python", "py"), "html": ("html",),
             "css": ("css",), "js": ("javascript", "js")}
DUPLICATE = "import sqlite3"


@dataclass(frozen=True)
class Normalized:
    text: str
    transformations: tuple
    scaffold: str


def unwrap(raw, kind, operations):
    if not isinstance(raw, str) or not raw.strip() or len(raw.encode()) > 5000 or "\x00" in raw:
        raise ValueError("Expected one bounded source unit")
    fence = r"```(?:" + "|".join(LANGUAGES[kind]) + r")[ \t]*\r?\n(.*?)\r?\n[ \t]*```"
    outer = raw.strip()
    match = re.fullmatch(fence, outer, re.DOTALL)
    if match:
        if raw != outer:
            operations.append("trim_outer_fence_whitespace")
        operations.append("remove_single_markdown_fence")
        return match[1]
    return raw


def leading_import(text, tree, declared, operations):
    """Remove one plain leading sqlite3 import under the fixed stdlib scaffold."""
    if DUPLICATE not in declared or len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        return text
    node = tree.body[0]
    if len(node.body) < 2:
        return text
    statement = node.body[0]
    if not isinstance(statement, ast.Import) or ast.dump(statement) != ast.dump(ast.parse(DUPLICATE).body[0]):
        return text
    # Rebinding changes Python's local/global resolution. The ordinary validator
    # will still reject every remaining import and prohibited operation.
    for part in ast.walk(node):
        if ((isinstance(part, ast.Name) and part.id == "sqlite3" and not isinstance(part.ctx, ast.Load))
                or (isinstance(part, ast.arg) and part.arg == "sqlite3")
                or (isinstance(part, (ast.Global, ast.Nonlocal)) and "sqlite3" in part.names)
                or (isinstance(part, (ast.ClassDef, ast.FunctionDef, ast.ExceptHandler))
                    and getattr(part, "name", None) == "sqlite3")
                or isinstance(part, (ast.MatchAs, ast.MatchStar, ast.MatchMapping))):
            return text
    lines = text.splitlines(keepends=True)
    if statement.lineno != statement.end_lineno or lines[statement.lineno - 1].strip() != DUPLICATE:
        return text
    filtered = "".join(line for number, line in enumerate(lines, 1) if number != statement.lineno)
    node.body.pop(0)
    if ast.dump(ast.parse(filtered)) != ast.dump(tree):
        raise ValueError("Removing the duplicate did not preserve the remaining structural source")
    operations.append("remove_exact_leading_function_local_stdlib_import_sqlite3")
    return filtered


def normalize(raw, task, dependencies=(), *, response="definition", permit_duplicate=False):
    operations = []
    kind = task["kind"]
    text = unwrap(raw, kind, operations)
    scaffold = "\n".join(task["imports"])
    if kind in {"function", "class"}:
        python_text = text.replace("\r\n", "\n").replace("\r", "\n")
        if python_text != text:
            operations.append("normalize_python_line_endings")
        text = python_text
        if response == "body":
            if kind != "function":
                raise ValueError("Only functions can use body generation")
            try:
                tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
            except tokenize.TokenError as error:
                raise ValueError(f"Incomplete function body: {error.args[0]}") from error
            if any(t.type == tokenize.STRING and t.start[0] != t.end[0] for t in tokens):
                raise ValueError("Use adjacent single-line strings in function bodies")
            body = textwrap.dedent(text).strip("\n")
            text = "def " + task["signature"] + ":\n" + textwrap.indent(body, "    ") + "\n"
            operations.append("compose_body_with_contract_signature")
        root = ast.parse(text, filename=task["path"])
        if permit_duplicate:
            text = leading_import(text, root, task["imports"], operations)
        simple = "\n".join(line.rstrip(" \t") for line in text.split("\n")).strip("\n") + "\n"
        if simple != text and ast.dump(ast.parse(simple)) == ast.dump(ast.parse(text)):
            text = simple
            operations.append("normalize_ast_equivalent_trailing_whitespace")
        text = validate(text, task, dependencies)
        scaffold += ("\n\n" if scaffold else "") + ("def " + task["signature"] + ":\n"
                                                     if kind == "function" else task["signature"] + ":\n")
    else:
        validate(text, task, dependencies)
        # Preserve payload whitespace as it can affect markup and string values.
    return Normalized(text, tuple(operations), scaffold)
