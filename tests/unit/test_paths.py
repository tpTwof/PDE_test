import os
import runpy
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.config import paths


class StorageLayoutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(paths, "ROOT", self.root))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("KB_DATA", None)

    def test_existing_database_stays_in_place(self):
        self.assertEqual(paths.database_dir(self.root), self.root / "database")
        (self.root / "accounts.sqlite").touch()
        self.assertEqual(paths.database_dir(self.root), self.root)

    def test_explicit_directory_is_used_directly(self):
        os.environ["KB_DATA"] = str(self.root)
        self.assertEqual(paths.database_dir(self.root), self.root)

    def test_department_fallback_is_independent(self):
        hr = self.root / "knowledge" / "hr"
        hr.mkdir(parents=True)
        self.assertEqual(paths.knowledge_dir("hr", "人力资源部"), hr)
        self.assertEqual(
            paths.knowledge_dir("finance", "财务部"),
            self.root / "比赛知识库" / "财务部",
        )

    def test_dotenv_loaded_from_project_before_paths(self):
        module = self.root / "backend" / "config" / "paths.py"
        module.parent.mkdir(parents=True)
        shutil.copyfile(paths.__file__, module)
        os.environ.pop("PYTHON_DOTENV_DISABLED", None)
        os.environ.pop("KB_DATA", None)
        os.environ["KB_CLOUD"] = "0"
        (self.root / ".env").write_text(
            "KB_DATA=sample-data\nKB_CLOUD=1\n", encoding="utf-8-sig"
        )
        values = runpy.run_path(str(module))
        self.assertEqual(values["DATA"], Path("sample-data"))
        self.assertEqual(os.environ["KB_CLOUD"], "0")
