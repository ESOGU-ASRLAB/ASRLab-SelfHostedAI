import ast
import unittest

from benchmarks.complete_function_evaluation import TASKS, extract, prompt


class CompleteFunctionTests(unittest.TestCase):
    def test_valid_fenced_definition_preserves_ast(self):
        raw='def create(db, fields, stamp):\n    return fields'
        unit, source=extract("```python\r\n"+raw.replace("\n","\r\n")+"\r\n```",TASKS["register"])
        self.assertEqual(ast.dump(ast.parse(raw)),ast.dump(ast.parse(source)))
        self.assertIn("remove_single_markdown_fence",unit.transformations)

    def test_rejected_source(self):
        head='def create(db, fields, stamp):\n    '
        for raw in (head+"return fields\nprint(1)",head+"import os\n    return fields",
                    head+"def create(db, fields, stamp):\n        return fields",head+"db.commit()",
                    head+"with db:\n        pass",head+'db.execute("SELECT 1; COMMIT")',
                    head+'db.execute(f"SELECT {stamp}")',head+'db.execute("ATTACH DATABASE ? AS other",(stamp,))',
                    head+"return open(stamp)",head+"execute=db.execute\n    return execute(stamp)",
                    head+"db.backup(fields)","def create(fields, stamp):\n    return fields"):
            with self.subTest(raw=raw),self.assertRaises((ValueError,SyntaxError)):
                extract(raw,TASKS["register"])

    def test_prompt_has_schema_and_roles_without_sql_solution(self):
        for task in TASKS.values():
            p=prompt(task)
            self.assertIn(task["signature"],p)
            for clause in ("sqlite3.Connection","cursor","commit","schema_columns","return_contract"):
                self.assertIn(clause,p)
            self.assertNotIn("INSERT INTO",p)
            self.assertNotIn("SELECT *",p)
