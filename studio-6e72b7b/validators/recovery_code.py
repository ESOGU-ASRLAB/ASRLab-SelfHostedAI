"""Reject malformed or incompatible units before any sandbox execution."""
import ast
import builtins
from html.parser import HTMLParser
import re
import symtable

FORBIDDEN = {
    "__import__", "breakpoint", "compile", "eval", "exec", "globals", "input", "locals", "setattr",
    "getattr", "delattr", "vars", "open", "os", "sys", "subprocess", "socket", "ctypes",
}
FORBIDDEN_ATTRS = {
    "attach", "enable_load_extension", "load_extension", "system", "popen", "unlink",
    "rmtree", "chmod", "chmods", "chown", "kill", "write_bytes", "mount",
}
UNKNOWN_SQL = re.compile(r"\b(?:history|eq_id|serial|location|notes|deleted)\b", re.I)
SQL = re.compile(r"\b(?:SELECT|INSERT|UPDATE|DELETE|PRAGMA|BEGIN|CREATE)\b", re.I)


def unwrap(raw, language):
    if not isinstance(raw, str) or "\x00" in raw or len(raw.encode()) > 5000:
        raise ValueError("Expected one code unit of at most 5,000 UTF-8 bytes")
    text = raw.strip()
    fence = re.fullmatch(r"```" + language + r"[ \t]*\r?\n(.*?)\r?\n?[ \t]*```", text, re.S)
    if fence:
        text = fence[1].strip()
    if not text or "```" in text or len(text.splitlines()) > 140:
        raise ValueError("Expected exactly one complete code unit without commentary")
    return text + "\n"


def names(imports):
    found = set()
    for line in imports:
        tree = ast.parse(line)
        statement, = tree.body
        if not isinstance(statement, (ast.Import, ast.ImportFrom)):
            raise ValueError("Contract imports must contain only import statements")
        found.update(node.asname or node.name.split(".")[0] for node in statement.names)
    return found


def verify_python(text, task, local_dependencies):
    tree = ast.parse(text, filename=task["path"])
    if len(tree.body) != 1:
        raise ValueError("Return exactly one top-level definition")
    node = tree.body[0]
    spec = task["signature"]
    if task["kind"] == "class":
        expected = ast.parse(spec + ":\n    pass").body[0]
        if not isinstance(node, ast.ClassDef) or ast.dump(node) != ast.dump(expected):
            raise ValueError(f"Expected exact exception definition {spec}")
        return
    expected = ast.parse("def " + spec + ":\n    pass").body[0]
    if (not isinstance(node, ast.FunctionDef) or node.name != expected.name or node.decorator_list
            or node.returns is not None or ast.dump(node.args) != ast.dump(expected.args)):
        raise ValueError(f"Expected exact unannotated function signature {spec}")
    for part in ast.walk(node):
        if isinstance(part, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal)):
            raise ValueError("Only controller-declared imports are allowed")
        if isinstance(part, ast.Attribute) and (part.attr.startswith("__") or part.attr in FORBIDDEN_ATTRS):
            if part.attr != "__init__":
                raise ValueError(f"Attribute outside task scope: {part.attr}")
        if isinstance(part, ast.Name) and part.id in FORBIDDEN:
            raise ValueError(f"Name outside task scope: {part.id}")
        if isinstance(part, ast.Call) and isinstance(part.func, ast.Attribute) and part.func.attr in {"execute", "executemany"}:
            sql = part.args[0] if part.args else None
            if not isinstance(sql, ast.Constant) or not isinstance(sql.value, str):
                raise ValueError("SQL must use fixed string literals with bound values")
            if SQL.search(sql.value) and UNKNOWN_SQL.search(sql.value):
                raise ValueError("SQL references a historical, unapproved column or table")
    permitted = (set(dir(builtins)) - FORBIDDEN) | names(task["imports"]) | set(local_dependencies) | {"__file__", node.name}
    pending = list(symtable.symtable(text, task["path"], "exec").get_children())
    while pending:
        scope = pending.pop()
        missing = {s.get_name() for s in scope.get_symbols() if s.is_referenced() and s.is_global()} - permitted
        if missing:
            raise ValueError(f"Undeclared symbols: {', '.join(sorted(missing))}")
        pending.extend(scope.get_children())
    if task["id"] == "backup":
        backup = [n for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                  and n.func.attr == "backup"]
        if len(backup) != 1 or not backup[0].args or not isinstance(backup[0].args[0], ast.Name):
            raise ValueError("Use one Connection.backup(target_connection) call")
        target = backup[0].args[0].id
        bindings = (n.value for n in ast.walk(node) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == target for t in n.targets))
        contexts = (n.context_expr for n in ast.walk(node) if isinstance(n, ast.withitem)
                    and isinstance(n.optional_vars, ast.Name) and n.optional_vars.id == target)
        if not any(any(isinstance(call, ast.Call) and
                       (getattr(call.func, "id", None) == "connect" or getattr(call.func, "attr", None) == "connect")
                       for call in ast.walk(value)) for value in (*bindings, *contexts)):
            raise ValueError("SQLite backup target must come from a connection, not a path")


class LocalHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key.startswith("on") or (key in {"src", "href", "action", "formaction"}
                                       and (value is None or value.startswith("//") or ":" in value)):
                raise ValueError("HTML must use local URLs and no inline event handlers")
            if key == "id":
                if value in self.ids:
                    raise ValueError("Duplicate HTML id")
                self.ids.add(value)


def validate(raw, task, local_dependencies=()):
    languages = {"class": "python", "function": "python", "html": "html", "css": "css", "js": "(?:javascript|js)"}
    text = unwrap(raw, languages[task["kind"]])
    if task["kind"] in {"function", "class"}:
        verify_python(text, task, local_dependencies)
    elif task["kind"] == "html":
        html = LocalHTML()
        html.feed(text)
        required = {"equipment-form", "search-form", "feedback", "rows", "history", "maintenance-form"}
        if not required <= html.ids or re.search(r"<script\b[^>]*>\s*[^\s<]", text, re.I):
            raise ValueError("Required UI targets or local-script policy failed")
    elif task["kind"] == "css":
        if re.search(r"@import\s|url\s*\(", text, re.I) or ":focus-visible" not in text:
            raise ValueError("CSS must be local and expose a focus-visible style")
    elif re.search(r"innerHTML|outerHTML|document\.write\s*\(|\beval\s*\(|https?://", text):
        raise ValueError("Client code must use safe DOM and local routes")
    return text
