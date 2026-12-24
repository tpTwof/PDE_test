"""Keep transport, use cases, pure rules and persistence independently changeable."""

import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ArchitectureTests(unittest.TestCase):
    def test_import_direction(self):
        allowed = {
            "api": {"api", "services", "domain", "config"},
            "services": {"services", "domain", "infra", "config"},
            "infra": {"infra", "domain", "config"},
            "domain": {"domain"},
            "config": {"config"},
        }
        for layer, dependencies in allowed.items():
            for path in (ROOT / "backend" / layer).rglob("*.py"):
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
                            if layer != "api":
                                self.assertNotIn(package, {"fastapi", "starlette"})
                            if layer != "infra":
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
