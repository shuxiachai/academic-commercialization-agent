"""Programmatic account access tokens (Issue #1719).

Covers the off-by-default setting, token creation/listing/revocation, DB
plaintext absence, prefix separation from sessions, full-route allowlist
enforcement for ``read`` and ``run`` tokens, all nine revocation triggers,
and admin/billing/free-trial boundaries.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from academic_agent.checkpoints import CheckpointStore
from academic_agent.checkpoint_runtime import retrieval_identity
from api import account_backup, account_keys, account_tokens, accounts, mail, plan_preview, runs
from api.main import app
from tests.test_api_accounts import BYOK, PASSWORD, _AccountsHttp

RUN_OWN = "20261231T010203Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
RUN_OTHER = "20261231T010204Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
RUN_FAILED = "20261231T010205Z-cccccccccccccccccccccccccccccccc"


def _write_run(root: Path, run_id: str, owner: str | None, *, state: str = "completed") -> None:
    directory = root / run_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "status.json").write_text(
        json.dumps({"done": state != "running", "state": state, "stage": "Done", "topic": "solid-state batteries"}),
        encoding="utf-8",
    )
    (directory / "commercialization_report.md").write_text("# Report", encoding="utf-8")
    if owner is not None:
        (directory / ".owner").write_text(owner, encoding="utf-8")


def _save_account_keys(user: accounts.User) -> None:
    account_keys.save(
        user,
        provider=BYOK["llm_provider"],
        llm_api_key=BYOK["llm_api_key"],
        model=BYOK["llm_model"],
        search="tavily",
        search_api_key=BYOK["tavily_api_key"],
    )


class _TokensHttp(_AccountsHttp):
    def setUp(self):
        super().setUp()
        self._token_env = patch.dict("os.environ", {"ACCOUNT_TOKENS": "1"})
        self._token_env.start()
        self.outputs = Path(self._tmp.name) / "outputs"
        self.outputs.mkdir()
        self._outputs_patch = patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.outputs)
        self._outputs_patch.start()
        self.db_path = Path(os.environ["ACCOUNTS_DB"])

    def tearDown(self):
        try:
            self._outputs_patch.stop()
        finally:
            try:
                self._token_env.stop()
            finally:
                super().tearDown()

    def _signup_with_keys(self, email: str = "alice@example.com", *, password: str = PASSWORD,
                          invite: str | None = None) -> tuple[dict[str, str], accounts.User]:
        session_token = self._signup(email, password=password, invite=invite)["token"]
        user = accounts.session_user(session_token)
        assert user is not None
        _save_account_keys(user)
        return self._bearer(session_token), user

    def _mint(self, session_headers: dict[str, str], *, name: str = "cli", permission: str = "read",
              expires_at: str | None = None, password: str = PASSWORD, daily_limit: int | None = None) -> dict:
        body: dict[str, object] = {"name": name, "permission": permission, "password": password}
        if daily_limit is not None:
            body["daily_limit"] = daily_limit
        if expires_at is not None:
            body["expires_at"] = expires_at
        response = self.client.post("/api/auth/tokens", json=body, headers=session_headers)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()


class OffByDefaultTests(_AccountsHttp):
    """With ACCOUNT_TOKENS unset or off, the three routes return 404 and tokens are ignored."""

    def setUp(self):
        super().setUp()
        os.environ.pop("ACCOUNT_TOKENS", None)
        self.outputs = Path(self._tmp.name) / "outputs"
        self.outputs.mkdir()
        self._outputs_patch = patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.outputs)
        self._outputs_patch.start()

    def tearDown(self):
        try:
            self._outputs_patch.stop()
        finally:
            super().tearDown()

    def test_routes_answer_404_and_existing_tokens_are_not_accepted_when_off(self):
        alice = self._bearer(self._signup("alice@example.com")["token"])
        user = accounts.session_user(alice["Authorization"].split()[1])
        assert user is not None
        _save_account_keys(user)
        _write_run(self.outputs, RUN_OWN, user.owner)

        # Off by default: all three management routes return 404.
        self.assertEqual(self.client.get("/api/auth/tokens", headers=alice).status_code, 404)
        self.assertEqual(
            self.client.post(
                "/api/auth/tokens",
                json={"name": "bot", "permission": "read", "password": PASSWORD},
                headers=alice,
            ).status_code,
            404,
        )
        self.assertEqual(self.client.delete("/api/auth/tokens/1", headers=alice).status_code, 404)

        # Read dynamically: turning ACCOUNT_TOKENS=1 on after import activates the routes.
        with patch.dict("os.environ", {"ACCOUNT_TOKENS": "1"}):
            created = self.client.post(
                "/api/auth/tokens",
                json={"name": "bot", "permission": "run", "password": PASSWORD},
                headers=alice,
            )
            self.assertEqual(created.status_code, 201, created.text)
            raw_token = created.json()["token"]
            self.assertEqual(self.client.get("/api/runs", headers=self._bearer(raw_token)).status_code, 200)

        # Turning ACCOUNT_TOKENS back off refuses the token just like any unknown bearer today.
        for setting in ({}, {"ACCOUNT_TOKENS": "0"}):
            with self.subTest(setting=setting), patch.dict("os.environ", setting):
                if not setting:
                    os.environ.pop("ACCOUNT_TOKENS", None)
                self.assertEqual(self.client.get("/api/auth/tokens", headers=alice).status_code, 404)
                gated = self.client.get("/api/runs", headers=self._bearer(raw_token))
                self.assertEqual(gated.status_code, 401)
                self.assertNotIn("X-Error-Code", gated.headers)
                # Shared reads and public routes keep today's behavior.
                shared = self.client.get(f"/api/runs/{RUN_OWN}", headers=self._bearer(raw_token))
                self.assertEqual(shared.status_code, 200)
                self.assertIs(shared.json()["viewer_can_modify"], False)
                self.assertEqual(self.client.get("/api/samples", headers=self._bearer(raw_token)).status_code, 200)
                # Mutations with an unaccepted bearer keep today's bare 401.
                deleted = self.client.delete(f"/api/runs/{RUN_OWN}", headers=self._bearer(raw_token))
                self.assertEqual(deleted.status_code, 401)
                self.assertNotIn("X-Error-Code", deleted.headers)


class TokenLifecycleAndStorageTests(_TokensHttp):
    def test_creating_token_requires_usable_saved_keys_and_stores_nothing_when_refused(self):
        alice = self._bearer(self._signup("alice@example.com")["token"])
        user = accounts.session_user(alice["Authorization"].split()[1])
        assert user is not None

        # Wrong password still fails before the saved-keys check.
        wrong_pw = self.client.post(
            "/api/auth/tokens",
            json={"name": "cli", "permission": "read", "password": "wrong-password-123"},
            headers=alice,
        )
        self.assertEqual(wrong_pw.status_code, 401)
        self.assertEqual(wrong_pw.headers.get("X-Error-Code"), "invalid_credentials")

        # Without saved keys, creating a token is refused with 409 no_saved_keys and nothing is stored.
        refused = self.client.post(
            "/api/auth/tokens",
            json={"name": "cli", "permission": "read", "password": PASSWORD},
            headers=alice,
        )
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.headers.get("X-Error-Code"), "no_saved_keys")
        self.assertEqual(refused.headers.get("cache-control"), "no-store")
        self.assertIn("API keys", refused.json()["detail"])
        self.assertEqual(account_tokens.list_for_user(user), [])
        self.assertEqual(self.client.get("/api/auth/tokens", headers=alice).json()["tokens"], [])

        # Keys that this deployment cannot open also fail account_keys.saved(user) and are refused.
        with patch.dict("os.environ", {"ACCOUNT_KEYS_SECRET": "secret-a"}):
            _save_account_keys(user)
        with patch.dict("os.environ", {"ACCOUNT_KEYS_SECRET": "secret-b"}):
            unreadable = self.client.post(
                "/api/auth/tokens",
                json={"name": "cli", "permission": "read", "password": PASSWORD},
                headers=alice,
            )
        self.assertEqual(unreadable.status_code, 409, unreadable.text)
        self.assertEqual(unreadable.headers.get("X-Error-Code"), "no_saved_keys")
        self.assertEqual(account_tokens.list_for_user(user), [])

        # Once usable keys are saved, creating a token succeeds.
        _save_account_keys(user)
        created = self._mint(alice, name="cli", permission="run")
        self.assertTrue(created["token"].startswith("aca_"))
        self.assertEqual(len(account_tokens.list_for_user(user)), 1)

        # OpenAPI documents both 409 refusal codes on POST /api/auth/tokens.
        schema = self.client.get("/openapi.json").json()
        codes_409 = schema["paths"]["/api/auth/tokens"]["post"]["responses"]["409"]["headers"]["X-Error-Code"]["schema"]["enum"]
        self.assertEqual(set(codes_409), {"token_limit", "no_saved_keys"})

    def test_create_rejects_password_change_or_disable_after_password_confirmation(self):
        alice, user = self._signup_with_keys("alice@example.com")
        confirmed = accounts.confirm_password(user, PASSWORD)

        # Password changed between confirm_password() and create().
        changed = self.client.post(
            "/api/auth/password",
            json={"current_password": PASSWORD, "new_password": "brand new sufficiently long password"},
            headers=alice,
        )
        self.assertEqual(changed.status_code, 204, changed.text)
        with self.assertRaises(accounts.AccountError) as ctx:
            account_tokens.create(user, name="race-pw", permission="read", confirmed_password_hash=confirmed)
        self.assertEqual(ctx.exception.code, "invalid_credentials")
        self.assertEqual(account_tokens.list_for_user(user), [])

        # Account disabled between confirm_password() and create().
        confirmed2 = accounts.confirm_password(user, "brand new sufficiently long password")
        accounts.set_disabled("alice@example.com", True)
        with self.assertRaises(accounts.AccountError) as ctx2:
            account_tokens.create(user, name="race-disabled", permission="read", confirmed_password_hash=confirmed2)
        self.assertEqual(ctx2.exception.code, "invalid_credentials")
        self.assertEqual(account_tokens.list_for_user(user), [])

    def test_token_format_one_time_display_and_plaintext_never_in_database_file(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        session_token = alice["Authorization"].split()[1]
        expiry = (datetime.now(UTC) + timedelta(days=7)).replace(microsecond=0).isoformat()

        created = self._mint(alice, name="claude-cli", permission="run", expires_at=expiry)
        raw = created["token"]
        self.assertTrue(raw.startswith("aca_"))
        self.assertGreaterEqual(len(raw), len("aca_") + 43)
        self.assertEqual(created["name"], "claude-cli")
        self.assertEqual(created["last_four"], raw[-4:])
        self.assertEqual(created["permission"], "run")
        self.assertIsNotNone(created["created_at"])
        self.assertIsNotNone(created["expires_at"])
        self.assertIsNone(created["last_used_at"])

        # Prefix separation: token never authenticates as a session; session never authenticates as a token.
        self.assertIsNone(accounts.session_user(raw))
        self.assertIsNone(account_tokens.authenticate(session_token))

        # Listing omits the plaintext token and updates last_used_at after real use.
        listed = self.client.get("/api/auth/tokens", headers=alice)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.headers.get("cache-control"), "no-store")
        tokens = listed.json()["tokens"]
        self.assertEqual(len(tokens), 1)
        self.assertNotIn("token", tokens[0])
        self.assertNotIn(raw, listed.text)
        self.assertIsNone(tokens[0]["last_used_at"])

        self.assertEqual(self.client.get("/api/runs", headers=self._bearer(raw)).status_code, 200)
        after_use = self.client.get("/api/auth/tokens", headers=alice).json()["tokens"]
        self.assertIsNotNone(after_use[0]["last_used_at"])

        # Plaintext token (and its random body) never appears anywhere in the SQLite file on disk.
        db_bytes = self.db_path.read_bytes()
        self.assertNotIn(raw.encode("utf-8"), db_bytes)
        self.assertNotIn(raw[len("aca_"):].encode("utf-8"), db_bytes)

    def test_password_check_cap_of_ten_expiry_validation_and_owner_isolation(self):
        alice, _alice_user = self._signup_with_keys("alice@example.com")
        bob, _bob_user = self._signup_with_keys("bob@example.com")

        wrong = self.client.post(
            "/api/auth/tokens",
            json={"name": "bad", "permission": "read", "password": "wrong-password-123"},
            headers=alice,
        )
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.headers.get("X-Error-Code"), "invalid_credentials")

        past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        bad_exp = self.client.post(
            "/api/auth/tokens",
            json={"name": "expired", "permission": "read", "expires_at": past, "password": PASSWORD},
            headers=alice,
        )
        self.assertEqual(bad_exp.status_code, 422)
        self.assertEqual(bad_exp.headers.get("X-Error-Code"), "invalid_token_input")

        ids = [self._mint(alice, name=f"t{i}")["id"] for i in range(10)]
        eleventh = self.client.post(
            "/api/auth/tokens",
            json={"name": "t10", "permission": "read", "password": PASSWORD},
            headers=alice,
        )
        self.assertEqual(eleventh.status_code, 409)
        self.assertEqual(eleventh.headers.get("X-Error-Code"), "token_limit")

        # Bob cannot delete Alice's token.
        self.assertEqual(self.client.delete(f"/api/auth/tokens/{ids[0]}", headers=bob).status_code, 404)
        # Alice can delete her token and then mint a new one.
        self.assertEqual(self.client.delete(f"/api/auth/tokens/{ids[0]}", headers=alice).status_code, 204)
        self._mint(alice, name="replacement")


class DailyLimitSettingTests(_TokensHttp):
    """Issue #1815: a token may be made with a daily limit of its own."""

    def _create(self, headers: dict[str, str], **extra):
        return self.client.post("/api/auth/tokens", headers=headers, json={
            "name": "nightly", "permission": "run", "password": PASSWORD, **extra})

    def test_the_limit_is_optional_and_the_list_gives_it(self):
        alice, user = self._signup_with_keys()
        self.assertIsNone(self._create(alice).json()["daily_limit"])
        self.assertIsNone(self._create(alice, daily_limit=None).json()["daily_limit"])
        made = self._create(alice, daily_limit=2)
        self.assertEqual((made.status_code, made.json()["daily_limit"]), (201, 2), made.text)
        listed = self.client.get("/api/auth/tokens", headers=alice).json()["tokens"]
        self.assertEqual([token["daily_limit"] for token in listed], [2, None, None])
        self.assertEqual(account_tokens.authenticate(made.json()["token"]).daily_limit, 2)

    def test_a_limit_above_the_accounts_allowance_is_refused_and_nothing_is_stored(self):
        alice, user = self._signup_with_keys()
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 3):
            over = self._create(alice, daily_limit=4)
            self.assertEqual((over.status_code, over.headers.get("X-Error-Code")), (422, "invalid_token_input"), over.text)
            self.assertIn("3 a day", over.json()["detail"])
            self.assertEqual(account_tokens.list_for_user(user), [])
            self.assertEqual(self._create(alice, daily_limit=3).status_code, 201)
        # Without an allowance there is nothing to compare it with.
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 0):
            self.assertEqual(self._create(alice, daily_limit=4).status_code, 201)

    def test_only_a_whole_number_from_one_is_a_limit(self):
        alice, user = self._signup_with_keys()
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 0):
            # 10**30 is a whole number, and more than the database can store.
            for value in (0, -1, 10**30):
                with self.subTest(value=value):
                    refused = self._create(alice, daily_limit=value)
                    self.assertEqual(refused.status_code, 422, refused.text)
                    self.assertEqual(refused.headers.get("X-Error-Code"), "invalid_token_input")
            for value in (1.5, 2.0, "2", True):
                with self.subTest(value=value):
                    self.assertEqual(self._create(alice, daily_limit=value).status_code, 422)
        self.assertEqual(account_tokens.list_for_user(user), [])

    def test_a_database_from_before_the_column_opens_and_its_tokens_have_no_limit(self):
        alice, _user = self._signup_with_keys()
        raw = self._create(alice).json()["token"]
        with sqlite3.connect(self.db_path) as db:
            db.execute("ALTER TABLE account_tokens DROP COLUMN daily_limit")
        db.close()
        token = account_tokens.authenticate(raw)
        self.assertIsNotNone(token)
        self.assertIsNone(token.daily_limit)
        listed = self.client.get("/api/auth/tokens", headers=alice).json()["tokens"]
        self.assertEqual([item["daily_limit"] for item in listed], [None])
        self.assertEqual(self._create(alice, daily_limit=1).json()["daily_limit"], 1)


class EveryRoutePermissionTableTests(_TokensHttp):
    """Walk every registered route under /api/ for both read and run tokens."""

    def setUp(self):
        super().setUp()
        self.alice_session, self.alice_user = self._signup_with_keys("alice@example.com")
        _write_run(self.outputs, RUN_OWN, self.alice_user.owner, state="completed")
        _write_run(self.outputs, RUN_FAILED, self.alice_user.owner, state="failed")
        self.read_token = self._bearer(self._mint(self.alice_session, name="r", permission="read")["token"])
        self.run_token = self._bearer(self._mint(self.alice_session, name="w", permission="run")["token"])

    @staticmethod
    def _fill_path(route_path: str) -> str:
        values = {
            "run_id": RUN_OWN,
            "slug": "hyperloop",
            "artifact": "report",
            "user_id": "1",
            "token_id": "1",
        }
        return re.sub(r"\{([^}:]+)[^}]*\}", lambda m: values.get(m[1], "1"), route_path)

    @staticmethod
    def _expected_allowed(permission: str, method: str, route_path: str, query: str) -> bool:
        if method == "GET" and (route_path == "/api/samples" or route_path.startswith("/api/samples/") or route_path == "/api/site"):
            return True
        if method == "GET" and (
            route_path in ("/api/runs", "/api/quota", "/api/receipts")
            or route_path == "/api/runs/{run_id}"
            or route_path.startswith("/api/runs/{run_id}/")
        ):
            return True
        if permission == "run":
            if method == "POST" and route_path in ("/api/plan", "/api/runs", "/api/runs/{run_id}/resume"):
                return True
            if method == "DELETE" and route_path == "/api/runs/{run_id}" and query == "intent=cancel":
                return True
        return False

    def test_every_registered_api_route_matches_the_permission_table(self):
        cases: list[tuple[str, str, str]] = []
        for route in app.routes:
            path = getattr(route, "path", "")
            if not path.startswith("/api/"):
                continue
            methods = sorted((getattr(route, "methods", None) or set()) - {"HEAD", "OPTIONS"})
            for method in methods:
                if method == "DELETE" and path == "/api/runs/{run_id}":
                    cases.append((method, path, ""))
                    cases.append((method, path, "intent=delete"))
                    cases.append((method, path, "intent=cancel"))
                    cases.append((method, path, "intent=cancel&intent=delete"))
                else:
                    cases.append((method, path, ""))

        self.assertGreaterEqual(len(cases), 55, "the walk must cover every /api/ route")

        for permission, headers in (("read", self.read_token), ("run", self.run_token)):
            for method, route_path, query in cases:
                url = self._fill_path(route_path)
                if query:
                    url = f"{url}?{query}"
                expected_allowed = self._expected_allowed(permission, method, route_path, query)
                kwargs: dict[str, object] = {"headers": headers}
                if method in ("POST", "PUT", "PATCH"):
                    kwargs["json"] = {}
                with self.subTest(permission=permission, method=method, url=url):
                    response = self.client.request(method, url, **kwargs)
                    if expected_allowed:
                        self.assertFalse(
                            response.status_code == 403 and response.headers.get("X-Error-Code") == "token_not_allowed",
                            f"allowed route refused: {permission} {method} {url} -> {response.status_code} {response.text}",
                        )
                    else:
                        self.assertEqual(
                            response.status_code,
                            403,
                            f"disallowed route not 403: {permission} {method} {url} -> {response.status_code} {response.text}",
                        )
                        self.assertEqual(response.headers.get("X-Error-Code"), "token_not_allowed")

        # Unlisted / future routes under /api/ are closed to tokens by default.
        for permission, headers in (("read", self.read_token), ("run", self.run_token)):
            future = self.client.get("/api/not-a-route-yet", headers=headers)
            self.assertEqual(future.status_code, 403, permission)
            self.assertEqual(future.headers.get("X-Error-Code"), "token_not_allowed")

        # Public sample and site routes stay open (200) for both token scopes.
        for headers in (self.read_token, self.run_token):
            for public_path in ("/api/samples", "/api/samples/hyperloop", "/api/site"):
                self.assertEqual(self.client.get(public_path, headers=headers).status_code, 200)

        # Read tokens cannot mutate runs and are told viewer_can_modify=False.
        self.assertIs(self.client.get(f"/api/runs/{RUN_OWN}", headers=self.read_token).json()["viewer_can_modify"], False)
        self.assertIs(self.client.get(f"/api/runs/{RUN_OWN}", headers=self.run_token).json()["viewer_can_modify"], True)


class AllNineRevocationTriggersTests(_TokensHttp):
    """Every lifecycle event named in Issue #1719 ends access tokens with 401 token_invalid."""

    def _assert_token_invalid(self, token_headers: dict[str, str]) -> None:
        response = self.client.get("/api/runs", headers=token_headers)
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.headers.get("X-Error-Code"), "token_invalid")

    def test_unknown_token_returns_401_token_invalid_where_sign_in_is_needed(self):
        self._signup("alice@example.com")
        bogus = self._bearer("aca_unknown_token_value_that_was_never_issued_123456")
        for method, path in (
            ("GET", "/api/runs"),
            ("GET", "/api/quota"),
            ("POST", "/api/runs"),
            ("DELETE", f"/api/runs/{RUN_OWN}?intent=cancel"),
        ):
            with self.subTest(method=method, path=path):
                res = self.client.request(method, path, headers=bogus, json={} if method == "POST" else None)
                self.assertEqual(res.status_code, 401)
                self.assertEqual(res.headers.get("X-Error-Code"), "token_invalid")
        # Public routes that need no sign-in remain open.
        self.assertEqual(self.client.get("/api/samples", headers=bogus).status_code, 200)
        self.assertEqual(self.client.get("/api/site", headers=bogus).status_code, 200)

    def test_1_deleting_token_ends_it(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        created = self._mint(alice, name="del")
        tok = self._bearer(created["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)
        self.assertEqual(self.client.delete(f"/api/auth/tokens/{created['id']}", headers=alice).status_code, 204)
        self._assert_token_invalid(tok)

    def test_2_expiry_ends_token(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        now = time.time()
        exp = datetime.fromtimestamp(int(now) + 60, tz=UTC).isoformat()
        created = self._mint(alice, name="exp", expires_at=exp)
        tok = self._bearer(created["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)
        with patch.object(account_tokens.time, "time", return_value=now + 120):
            self._assert_token_invalid(tok)

    def test_3_changed_password_keeps_calling_session_but_ends_every_token(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        tok = self._bearer(self._mint(alice, name="pw")["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)

        changed = self.client.post(
            "/api/auth/password",
            json={"current_password": PASSWORD, "new_password": "another sufficiently long password"},
            headers=alice,
        )
        self.assertEqual(changed.status_code, 204, changed.text)
        # Calling session stays signed in; every access token ends.
        self.assertEqual(self.client.get("/api/auth/me", headers=alice).status_code, 200)
        self._assert_token_invalid(tok)

    def test_4_password_reset_by_link_ends_token(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        tok = self._bearer(self._mint(alice, name="reset-link")["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)

        issued = accounts.issue_password_reset("alice@example.com")
        self.assertIsNotNone(issued)
        _user, reset_token = issued
        res = self.client.post(
            "/api/auth/password/reset",
            json={"token": reset_token, "new_password": "brand new long password here"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self._assert_token_invalid(tok)

    def test_5_operator_password_reset_ends_token(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        tok = self._bearer(self._mint(alice, name="op-reset")["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)

        accounts.reset_password("alice@example.com", "operator set long password")
        self._assert_token_invalid(tok)

    def test_6_changed_email_address_ends_token(self):
        alice, user = self._signup_with_keys("alice@example.com")
        tok = self._bearer(self._mint(alice, name="email-change")["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)

        with patch.object(mail, "configured", return_value=True):
            _user, _candidate, change_token = accounts.request_email_change(user, "alice2@example.com", PASSWORD)
            accounts.confirm_email_change(change_token)
        self._assert_token_invalid(tok)

    def test_7_disabling_account_ends_token(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        tok = self._bearer(self._mint(alice, name="disable")["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)

        accounts.set_disabled("alice@example.com", True)
        self._assert_token_invalid(tok)
        # Re-enabling does not resurrect revoked tokens.
        accounts.set_disabled("alice@example.com", False)
        self._assert_token_invalid(tok)

    def test_8_deleting_account_ends_token(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        tok = self._bearer(self._mint(alice, name="delete-acct")["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)

        res = self.client.post("/api/auth/delete-account", json={"password": PASSWORD}, headers=alice)
        self.assertEqual(res.status_code, 200, res.text)
        self._assert_token_invalid(tok)

    def test_9_restoring_backup_clears_tokens(self):
        alice, _user = self._signup_with_keys("alice@example.com")
        tok = self._bearer(self._mint(alice, name="backup")["token"])
        self.assertEqual(self.client.get("/api/runs", headers=tok).status_code, 200)

        backup_file = Path(self._tmp.name) / "accounts-backup.sqlite3"
        account_backup.backup(backup_file)
        account_backup.restore(backup_file)
        self._assert_token_invalid(tok)


class BillingAdminAndTrialBoundaryTests(_TokensHttp):
    """A token never gets admin rights, operator funding, or free trials; uses saved keys."""

    def setUp(self):
        super().setUp()
        self._extra_env = patch.dict(
            "os.environ",
            {
                "ACCOUNTS_ADMIN_EMAILS": "boss@example.com",
                "ACCOUNTS_INVITE_CODE": "let-me-in",
                "ACCOUNTS_ADMIN_FUNDED": "1",
                "ACCOUNTS_TRIAL_RUNS": "3",
                "DEEPSEEK_API_KEY": "operator-llm-key",
                "TAVILY_API_KEY": "operator-search-key",
            },
        )
        self._extra_env.start()

        self.alice_session, self.alice_user = self._signup_with_keys("alice@example.com")
        self.boss_session, self.boss_user = self._signup_with_keys("boss@example.com", invite="let-me-in")

        _write_run(self.outputs, RUN_OTHER, self.alice_user.owner, state="completed")
        _write_run(self.outputs, RUN_OWN, self.boss_user.owner, state="failed")

    def tearDown(self):
        try:
            self._extra_env.stop()
        finally:
            super().tearDown()

    def test_admin_token_sees_only_own_runs_and_never_uses_operator_keys_or_trial(self):
        boss_read = self._bearer(self._mint(self.boss_session, name="boss-r", permission="read")["token"])
        boss_run = self._bearer(self._mint(self.boss_session, name="boss-w", permission="run")["token"])

        # Admin browser session sees both accounts' runs.
        session_ids = [r["run_id"] for r in self.client.get("/api/runs", headers=self.boss_session).json()["runs"]]
        self.assertEqual(set(session_ids), {RUN_OWN, RUN_OTHER})

        # Admin's access tokens see ONLY Boss's own runs.
        for headers in (boss_read, boss_run):
            token_ids = [r["run_id"] for r in self.client.get("/api/runs", headers=headers).json()["runs"]]
            self.assertEqual(token_ids, [RUN_OWN])

        # Admin's run token cannot cancel Alice's run and sees viewer_can_modify=False on it.
        self.assertIs(self.client.get(f"/api/runs/{RUN_OTHER}", headers=boss_run).json()["viewer_can_modify"], False)
        self.assertEqual(self.client.delete(f"/api/runs/{RUN_OTHER}?intent=cancel", headers=boss_run).status_code, 404)

        # Remove saved keys after creating the token: admin's run token is still refused with
        # byok_required (never uses operator funding or free trial).
        self.assertTrue(account_keys.remove(self.boss_user))
        run_res = self.client.post("/api/runs", json={"topic": "solid-state batteries for EVs"}, headers=boss_run)
        self.assertEqual(run_res.status_code, 401, run_res.text)
        self.assertEqual(run_res.headers.get("X-Error-Code"), "byok_required")

        with patch.object(plan_preview, "enabled", return_value=True):
            plan_res = self.client.post("/api/plan", json={"topic": "solid-state batteries for EVs"}, headers=boss_run)
            self.assertEqual(plan_res.status_code, 401, plan_res.text)
            self.assertEqual(plan_res.headers.get("X-Error-Code"), "byok_required")

        resume_res = self.client.post(f"/api/runs/{RUN_OWN}/resume", json={}, headers=boss_run)
        self.assertEqual(resume_res.status_code, 401, resume_res.text)
        self.assertEqual(resume_res.headers.get("X-Error-Code"), "byok_required")

    def test_regular_account_token_never_spends_free_trial_and_runs_with_saved_keys(self):
        alice_run = self._bearer(self._mint(self.alice_session, name="alice-w", permission="run")["token"])

        # Remove saved keys after minting: verified account with 3 trial runs available still gets
        # byok_required via token and spends no trial.
        self.assertTrue(account_keys.remove(self.alice_user))
        self.assertEqual(accounts.trial_left(self.alice_user), 3)
        no_keys = self.client.post("/api/runs", json={"topic": "solid-state batteries for EVs"}, headers=alice_run)
        self.assertEqual(no_keys.status_code, 401, no_keys.text)
        self.assertEqual(no_keys.headers.get("X-Error-Code"), "byok_required")
        self.assertEqual(accounts.trial_left(self.alice_user), 3)

        # Once keys are saved back on the account, the run token uses them and tags the run to the account.
        _save_account_keys(self.alice_user)
        launched: dict[str, object] = {}

        def _fake_start(topic, *, owner=None, byok=None, **kwargs):
            launched["topic"] = topic
            launched["owner"] = owner
            launched["byok"] = byok
            return "20261231T020000Z-dddddddddddddddddddddddddddddddd", 12345

        with patch.object(runs, "start_run", side_effect=_fake_start):
            accepted = self.client.post("/api/runs", json={"topic": "solid-state batteries for EVs"}, headers=alice_run)
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(launched["owner"], self.alice_user.owner)
        self.assertEqual(launched["byok"].llm_provider, BYOK["llm_provider"])
        self.assertEqual(launched["byok"].llm_api_key, BYOK["llm_api_key"])
        self.assertEqual(accounts.trial_left(self.alice_user), 3)


class TokenNameInHistoryTests(_TokensHttp):
    """Issue #1814: the history names the access token that started or resumed a run."""

    def setUp(self):
        super().setUp()
        self._extra_env = patch.dict(
            "os.environ", {"ACCOUNTS_ADMIN_EMAILS": "boss@example.com", "ACCOUNTS_INVITE_CODE": "let-me-in"})
        self._extra_env.start()
        # These runs are charged for real; the process-wide count must not keep them.
        for name, value in (("_daily_counts", {}), ("_daily_date", None)):
            patcher = patch.object(runs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.alice, self.alice_user = self._signup_with_keys("alice@example.com")
        self.made = self._mint(self.alice, name="nightly <b>scan</b>", permission="run")
        self.token = self._bearer(self.made["token"])

    def tearDown(self):
        try:
            self._extra_env.stop()
        finally:
            super().tearDown()

    def _launch(self, path: str, headers: dict[str, str], body: dict) -> str:
        """Start or resume over HTTP with a stand-in worker, and leave the run failed."""
        with patch.object(runs, "_registry", {}), patch.object(runs.subprocess, "Popen") as popen:
            popen.return_value = MagicMock(**{"poll.return_value": None})
            response = self.client.post(path, json=body, headers=headers)
            for handle in runs._registry.values():
                if handle.log_file:
                    handle.log_file.close()
        self.assertEqual(response.status_code, 202, response.text)
        run_id = response.json()["run_id"]
        directory = self.outputs / run_id
        (directory / "status.json").write_text(json.dumps({"done": True, "error": "offline failure"}), encoding="utf-8")
        spec = runs.RunSpec.load(directory)
        CheckpointStore(directory).commit(
            retrieval_identity(spec, revision="offline", as_of_date=date(2026, 12, 31)),
            json.dumps({"topic": spec.topic}), output_format="json")
        return run_id

    def _start(self, headers: dict[str, str]) -> str:
        return self._launch("/api/runs", headers, {"topic": "solid-state batteries for EVs"})

    def _names(self, headers: dict[str, str]) -> dict[str, str | None]:
        listed = self.client.get("/api/runs", headers=headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        return {run["run_id"]: run["started_by_token"] for run in listed.json()["runs"]}

    def test_only_a_run_the_token_started_or_resumed_has_its_name(self):
        by_session, by_token = self._start(self.alice), self._start(self.token)
        # Each attempt says who started that one, whoever started its parent.
        resumed_by_token = self._launch(f"/api/runs/{by_session}/resume", self.token, {})
        resumed_by_session = self._launch(f"/api/runs/{by_token}/resume", self.alice, {})
        expected = {by_session: None, by_token: self.made["name"],
                    resumed_by_token: self.made["name"], resumed_by_session: None}
        self.assertEqual(self._names(self.alice), expected)

        # Ending the token leaves the name its runs were started under.
        ended = self.client.delete(f"/api/auth/tokens/{self.made['id']}", headers=self.alice)
        self.assertEqual(ended.status_code, 204, ended.text)
        self.assertEqual(self._names(self.alice), expected)

    def test_nobody_but_the_account_reads_the_name(self):
        boss, _ = self._signup_with_keys("boss@example.com", invite="let-me-in")
        boss_token = self._bearer(self._mint(boss, name="boss script", permission="run")["token"])
        by_alice, by_boss = self._start(self.token), self._start(boss_token)
        self.assertEqual(self._names(boss), {by_alice: None, by_boss: "boss script"})
        # Anyone with the link reads these, and the account's own session is told no more there.
        for headers in ({}, self.alice, boss):
            for path in ("", "/progress"):
                response = self.client.get(f"/api/runs/{by_alice}{path}", headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn("started_by_token", response.json())
                self.assertNotIn("nightly", response.text)

    def test_the_run_starts_without_the_name_when_it_cannot_be_written(self):
        write = Path.write_text

        def refuse(path, *args, **kwargs):
            if path.name == runs._TOKEN_FILE:
                raise OSError("disk full")
            return write(path, *args, **kwargs)

        with patch.object(Path, "write_text", refuse):
            run_id = self._start(self.token)
        self.assertEqual(self._names(self.alice), {run_id: None})


if __name__ == "__main__":
    unittest.main()
