"""Session lifecycle, account binding, and audit behavior over the local API."""

import importlib.util
import sqlite3
import stat
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

if not all(importlib.util.find_spec(name) for name in ("fastapi", "httpx", "argon2")):
    raise unittest.SkipTest("Install the API and test extras to exercise identity")

from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from pipelines.api.app import SESSION_COOKIE, create_app
from pipelines.api.identity import IdentityStore, LOGIN_WINDOW, MAX_ACCOUNT_ATTEMPTS, initialize
from pipelines.retrieval.search import SilverSearch
from test_api import CASE, GENERAL, NexusAITestFixture

# Test-only fixture, never installed into the working identity database.
PASSWORD = "Fixture only: sample passphrase"
ORIGIN = "http://127.0.0.1"


class IdentityTests(NexusAITestFixture):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "auth.sqlite3"
        initialize(self.path)
        self.now = 1_000_000
        self.store = IdentityStore(self.path, clock=lambda: self.now, ttl=120,
                                   hasher=PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1))
        self.store.create_account("engineer", self.ordinary, PASSWORD)
        self.store.create_account("reviewer", self.reviewer, PASSWORD)

    def session_client(self, provider=None, *, secure=False):
        app = create_app(SilverSearch(self.silver, self.company), provider,
                         identity_store=self.store, secure_cookies=secure)
        return TestClient(app, base_url="https://127.0.0.1" if secure else ORIGIN)

    def login(self, client, username="engineer", password=PASSWORD, headers=None):
        return client.post("/v1/session/login", json={"username": username, "password": password}, headers=headers)

    def test_requires_explicit_identity_mode(self):
        service = SilverSearch(self.silver, self.company)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            create_app(service)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            create_app(service, identity_store=self.store, fixture_identity=True)

    def test_sign_in_binds_employee_and_fixture_header_cannot_elevate_access(self):
        with self.session_client() as engineer, self.session_client() as reviewer:
            spoof = self.headers(self.reviewer)
            self.assertEqual(engineer.post("/v1/search", headers=spoof, json=CASE).status_code, 401)
            signed = self.login(engineer)
            self.assertEqual(signed.status_code, 200)
            self.assertEqual(signed.json()["employee_id"], self.ordinary)
            self.assertNotIn("token", signed.json())
            cookie = signed.headers["set-cookie"]
            for attribute in ("HttpOnly", "SameSite=strict", "Path=/", "Max-Age=120"):
                self.assertIn(attribute, cookie)
            self.assertEqual(engineer.get("/v1/session").json(), {"employee_id": self.ordinary})
            self.assertEqual(engineer.get(self.source_url("doc_006"), headers=spoof).status_code, 404)
            self.assertEqual(engineer.post("/v1/search", headers=spoof, json=CASE).json()["status"],
                             "insufficient_evidence")
            self.assertEqual(self.login(reviewer, "reviewer").status_code, 200)
            self.assertEqual(reviewer.get(self.source_url("doc_006")).status_code, 200)
            self.assertIn("doc_006", reviewer.post("/v1/search", json=CASE).text)

    def test_password_and_session_are_never_stored_as_plaintext(self):
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        with self.session_client(secure=True) as client:
            response = self.login(client)
            token = client.cookies.get(SESSION_COOKIE)
            self.assertIn("Secure", response.headers["set-cookie"])
            self.assertNotIn(token, response.text)
            with sqlite3.connect(self.path) as db:
                password_hash = db.execute("SELECT password_hash FROM accounts WHERE username = 'engineer'").fetchone()[0]
                stored = db.execute("SELECT token_hash FROM sessions").fetchone()[0]
            self.assertTrue(password_hash.startswith("$argon2id$"))
            self.assertNotEqual(password_hash, PASSWORD)
            self.assertIsInstance(stored, bytes)
            self.assertNotIn(token.encode(), self.path.read_bytes())
            self.assertNotIn(PASSWORD.encode(), self.path.read_bytes())

    def test_four_letter_password_is_accepted_and_three_letters_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "4 to 256"):
            self.store.create_account("tester", "emp_008", "abc")
        self.store.create_account("tester", "emp_008", "abcd")
        with self.session_client() as client:
            self.assertEqual(self.login(client, "tester", "abc").status_code, 422)
            signed_in = self.login(client, "tester", "abcd")
            self.assertEqual(signed_in.status_code, 200)
            self.assertEqual(signed_in.json()["employee_id"], "emp_008")

    def test_expiry_boundary_and_logout_invalidate_replayed_cookie(self):
        with self.session_client() as client, self.session_client() as replay:
            self.assertEqual(self.login(client).status_code, 200)
            token = client.cookies.get(SESSION_COOKIE)
            header = {"Cookie": f"{SESSION_COOKIE}={token}"}
            self.now += 119
            self.assertEqual(replay.get("/v1/session", headers=header).status_code, 200)
            self.now += 1
            self.assertEqual(replay.get("/v1/session", headers=header).status_code, 401)
            self.assertEqual(self.login(client).status_code, 200)
            new_token = client.cookies.get(SESSION_COOKIE)
            self.assertNotEqual(token, new_token)
            logout = client.post("/v1/session/logout")
            self.assertEqual(logout.status_code, 204)
            self.assertIn("Max-Age=0", logout.headers["set-cookie"])
            self.assertEqual(replay.get("/v1/session", headers={"Cookie": f"{SESSION_COOKIE}={new_token}"}).status_code, 401)

    def test_revoke_and_disable_take_effect_on_existing_connections(self):
        with self.session_client() as client, self.session_client() as second:
            self.login(client, "reviewer")
            self.login(second, "reviewer")
            self.assertEqual(self.store.revoke("reviewer"), 2)
            for browser in (client, second):
                self.assertEqual(browser.get(self.source_url("doc_006")).status_code, 401)
            self.assertEqual(self.login(client, "reviewer").status_code, 200)
            self.assertEqual(self.store.revoke("reviewer", disable=True), 1)
            self.assertEqual(client.get(self.source_url("doc_006")).status_code, 401)
            self.assertEqual(self.login(client, "reviewer").status_code, 401)
            self.store.enable("reviewer")
            self.assertEqual(client.get("/v1/session").status_code, 401)
            self.assertEqual(self.login(client, "reviewer").status_code, 200)

    def test_login_rotates_previous_cookie_and_rejects_ambiguous_cookie(self):
        with self.session_client() as client, self.session_client() as replay:
            self.login(client)
            first = client.cookies.get(SESSION_COOKIE)
            self.login(client)
            second = client.cookies.get(SESSION_COOKIE)
            self.assertNotEqual(first, second)
            self.assertEqual(replay.get("/v1/session", headers={"Cookie": f"{SESSION_COOKIE}={first}"}).status_code, 401)
            duplicate = {"Cookie": f"{SESSION_COOKIE}={second}; {SESSION_COOKIE}={first}"}
            self.assertEqual(replay.get("/v1/session", headers=duplicate).status_code, 401)

    def test_cross_origin_posts_cannot_login_search_or_logout(self):
        wrong = {"Origin": "http://127.0.0.1:9999"}
        with self.session_client() as client:
            self.assertEqual(self.login(client, headers=wrong).status_code, 403)
            self.assertEqual(self.login(client, headers={"Origin": ORIGIN}).status_code, 200)
            self.assertEqual(client.post("/v1/search", headers=wrong, json=GENERAL).status_code, 403)
            self.assertEqual(client.post("/v1/session/logout", headers=wrong).status_code, 403)
            self.assertEqual(client.get("/v1/session").status_code, 200)
            self.assertEqual(client.post("/v1/session/logout", headers={"Origin": ORIGIN}).status_code, 204)

    def test_invalid_credentials_are_generic_and_account_throttle_expires(self):
        with self.session_client() as client:
            missing = self.login(client, "missing").json()
            for _ in range(MAX_ACCOUNT_ATTEMPTS):
                invalid = self.login(client, password="wrong")
                self.assertEqual(invalid.status_code, 401)
                self.assertEqual(invalid.json(), missing)
                self.assertNotIn("set-cookie", invalid.headers)
            self.assertEqual(self.login(client).status_code, 401)
            self.assertTrue(any(row["outcome"] == "throttled" for row in self.store.recent_audit()))
            self.now += LOGIN_WINDOW
            self.assertEqual(self.login(client).status_code, 200)

    def test_audit_captures_outcomes_without_credentials_or_questions(self):
        query = "private fixture question with nonsense concern"
        with self.session_client() as client:
            self.login(client)
            self.assertEqual(client.get(self.source_url("doc_006")).status_code, 404)
            self.assertEqual(client.post("/v1/search", json={"question": query}).status_code, 200)
            self.assertEqual(client.post("/v1/session/logout").status_code, 204)
        audit = self.store.recent_audit()
        outcomes = {(row["action"], row["outcome"], row["employee_id"]) for row in audit}
        self.assertIn(("source_open", "denied", self.ordinary), outcomes)
        self.assertIn(("search", "insufficient_evidence", self.ordinary), outcomes)
        self.assertIn(("sign_out", "allowed", self.ordinary), outcomes)
        self.assertTrue(any(row["document_id"] == "doc_006" for row in audit))
        self.assertNotIn(query, repr(audit))
        self.assertNotIn(PASSWORD, repr(audit))

    def test_answer_endpoint_requires_session_and_withholds_denied_records(self):
        provider = Mock(model="local-test")
        with self.session_client(provider) as client:
            self.assertEqual(client.post("/v1/answers", json=CASE).status_code, 401)
            self.login(client)
            response = client.post("/v1/answers", headers=self.headers(self.reviewer), json=CASE)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "insufficient_evidence")
            provider.generate.assert_not_called()

    def test_revocation_during_retrieval_prevents_outbound_answer_request(self):
        search = SilverSearch(self.silver, self.company)
        actual_search = search.search
        provider = Mock(model="local-test")

        def revoke_after_retrieval(*args, **kwargs):
            result = actual_search(*args, **kwargs)
            self.assertEqual(result["status"], "evidence_found")
            self.store.revoke("engineer")
            return result

        app = create_app(search, provider, identity_store=self.store)
        with patch.object(search, "search", side_effect=revoke_after_retrieval), TestClient(app, base_url=ORIGIN) as client:
            self.assertEqual(self.login(client).status_code, 200)
            response = client.post("/v1/answers", json=GENERAL)
            self.assertEqual(response.status_code, 401)
            provider.generate.assert_not_called()
