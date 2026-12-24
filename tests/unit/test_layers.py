"""Check business module dependencies and the public API contract."""

import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ArchitectureTests(unittest.TestCase):
    def test_import_direction(self):
        shared = {"common", "config"}
        allowed = {
            "agent": shared | {"agent", "auth", "conversation", "document", "rag"},
            "conversation": shared | {"conversation", "auth", "document"},
            "document": shared | {"document", "auth", "rag"},
            "rag": shared | {"rag", "document"},
            "auth": shared | {"auth"},
            "common": shared,
            "config": {"config"},
        }
        http = {"chat", "router", "dependencies", "exceptions", "middleware"}
        adapters = {
            "crud",
            "parser",
            "splitter",
            "vectorstore",
            "embedding",
            "deepseek",
        }
        for feature, dependencies in allowed.items():
            folder = ROOT / "backend" / feature
            self.assertTrue((folder / "__init__.py").is_file(), feature)
            for path in folder.rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        names = [(node.module or "") + "." + a.name for a in node.names]
                    elif isinstance(node, ast.Import):
                        names = [a.name for a in node.names]
                    else:
                        continue
                    for name in names:
                        with self.subTest(path=path, dependency=name):
                            package, _, sub = name.partition(".")
                            self.assertNotEqual(package, "main")
                            if package == "backend":
                                self.assertIn(sub.split(".")[0], dependencies)
                            if path.parent.name in {"online", "offline"}:
                                other = (
                                    "offline"
                                    if path.parent.name == "online"
                                    else "online"
                                )
                                self.assertFalse(
                                    name.startswith("backend.rag." + other)
                                )
                            if path.stem not in http:
                                self.assertNotIn(package, {"fastapi", "starlette"})
                            if path.stem not in adapters:
                                self.assertNotIn(
                                    package,
                                    {
                                        "sqlite3",
                                        "docx",
                                        "httpx",
                                        "chromadb",
                                        "langchain_deepseek",
                                        "langchain_openai",
                                    },
                                )

    def test_routes_match_contract(self):
        from fastapi.testclient import TestClient

        from backend.main import app

        contract = json.loads(
            (ROOT / "docs/api/openapi.json").read_text(encoding="utf8")
        )

        self.assertEqual(TestClient(app).get("/openapi.json").json(), contract)

        def operations(paths, prefix):
            return {
                (method, prefix + path)
                for path, fields in paths.items()
                for method in fields
                if method in {"get", "post", "put", "delete", "patch"}
            }

        actual = operations(app.openapi()["paths"], "")
        self.assertEqual(
            {key for key in actual if key[1].startswith("/api/")},
            operations(contract["paths"], contract["servers"][0]["url"]),
        )
