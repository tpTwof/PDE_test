import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import config
from backend.auth import crud as accounts
from backend.auth import service as auth
from backend.config.paths import database_dir
from backend.main import app

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
USER = {"username": "Staff_01", "password": "Example-98765"}


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(config, "DATA", Path(directory.name)))
        self.enterContext(patch.dict(os.environ, KB_INVITE_CODE=""))
        self.enterContext(patch.object(auth, "secure", False))
        self.enterContext(patch.object(auth, "attempts", {}))
        self.enterContext(patch.object(auth, "sessions", {}))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_create_and_sign_in_again(self):
        c = self.client
        response = c.post(REGISTER, json=USER)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue("httponly" in response.headers["set-cookie"].lower())
        expected = {"user_id": "staff_01", "role": "employee", "permissions": []}
        self.assertEqual(response.json(), expected)
        self.assertEqual(c.get(ME).json(), expected)
        self.assertEqual(c.get("/api/v1/admin/documents").status_code, 403)
        self.assertEqual(c.get("/api/v1/turns/id/trace").status_code, 403)
        self.assertEqual(
            c.post(REGISTER, json={**USER, "username": "STAFF_01"}).status_code, 409
        )
        self.assertEqual(c.post("/api/v1/auth/logout").status_code, 204)
        self.assertEqual(c.get(ME).status_code, 401)
        auth.sessions.clear()
        self.assertEqual(
            c.post(LOGIN, json={**USER, "password": "unrelated"}).status_code, 401
        )
        self.assertEqual(
            c.post(LOGIN, json={**USER, "username": "staff_01"}).json(), expected
        )
        with closing(
            sqlite3.connect(database_dir(config.DATA) / "accounts.sqlite")
        ) as db:
            digest = db.execute("SELECT password_hash FROM accounts").fetchone()[0]
            self.assertTrue(digest.startswith("$argon2id$"))
            self.assertNotIn(USER["password"], digest)

    def test_validation(self):
        for fields in [
            {"username": "DEMO_admin"},
            {"username": "1wrong"},
            {"password": "short"},
            {"password": " " * 8},
            {"role": "hr"},
            {"permissions": ["maintain"]},
        ]:
            self.assertEqual(
                self.client.post(REGISTER, json={**USER, **fields}).status_code, 422
            )
        self.assertEqual(self.client.get(ME).status_code, 401)

    def test_invite(self):
        with patch.object(auth, "secure", True):
            self.assertEqual(self.client.post(REGISTER, json=USER).status_code, 403)
            with patch.dict(os.environ, KB_INVITE_CODE="test-invite"):
                for invite, code in [("wrong", 403), ("test-invite", 201)]:
                    self.assertEqual(
                        self.client.post(
                            REGISTER, json={**USER, "invite_code": invite}
                        ).status_code,
                        code,
                    )

    def test_throttle(self):
        with patch.dict(os.environ, KB_INVITE_CODE="test-invite"):
            for _ in range(10):
                self.assertEqual(self.client.post(REGISTER, json=USER).status_code, 403)
            self.assertEqual(self.client.post(REGISTER, json=USER).status_code, 429)

    def test_duplicate_race(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(
                    lambda name: accounts.create(name, "Example-123"),
                    ["alice", "Alice"],
                )
            )
        self.assertEqual(sorted(outcomes), [False, True])
