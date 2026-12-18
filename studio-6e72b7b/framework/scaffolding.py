"""Static scaffold composition and source fingerprints."""
import ast
import hashlib
import textwrap


def compose_function(signature, imports, body):
    header = ast.parse(f"def {signature}:\n    pass")
    if len(header.body) != 1 or not isinstance(header.body[0], ast.FunctionDef):
        raise ValueError("Expected a trusted function signature")
    statements = ast.parse("\n".join(imports)).body
    if len(statements) != len(imports) or any(not isinstance(n, (ast.Import, ast.ImportFrom)) for n in statements):
        raise ValueError("Expected exactly the declared imports")
    source = f"def {signature}:\n" + textwrap.indent(textwrap.dedent(body).strip("\n"), "    ") + "\n"
    tree = ast.parse(source)
    if len(tree.body) != 1 or not tree.body[0].body:
        raise ValueError("Expected one complete function")
    return "\n".join(imports) + ("\n\n" if imports else ""), source


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()
