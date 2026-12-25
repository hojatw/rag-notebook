"""登入、工作階段與 SSO 的 UI 測試。

涵蓋本機登入與 CSRF、SEC-4 失敗桶與 PBKDF2 並行 lease、SEC-1 首次登入強制改密碼、
SEC-3 改密碼撤銷其他工作階段、SEC-7/8 管理錯誤與登出 cookie 衛生、多段式表單的
CSRF 例外，以及 I1a 信任標頭與 I1b OIDC 兩種外部驗證模式。
契約文件：docs/AUTHENTICATION.md、docs/SECURITY.md。

由 tests/test_ui.py 拆出；共用固件見 tests/ui_helpers.py。
"""

import base64
import functools
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient as FastAPITestClient

from tests.test_authz_matrix import PUBLIC, ROUTES, iter_app_routes
from tests.ui_helpers import TestClient, _fresh_app, _login, _ready_notebook, _upload


def _oidc_metadata():
    return {
        "issuer": "https://idp.example.test",
        "authorization_endpoint": "https://idp.example.test/authorize",
        "token_endpoint": "https://idp.example.test/token",
        "jwks_uri": "https://idp.example.test/jwks",
    }


def _oidc_id_token(key, *, nonce: str, subject: str = "oidc-subject", groups=None, issuer: str = "https://idp.example.test", audience: str = "oidc-client") -> str:
    from joserfc import jwt

    now = int(time.time())
    return jwt.encode(
        {"alg": "RS256", "kid": "oidc-test-key"},
        {
            "iss": issuer,
            "aud": audience,
            "sub": subject,
            "nonce": nonce,
            "exp": now + 600,
            "iat": now,
            "email": "oidc@example.com",
            "name": "OIDC User",
            "groups": groups or ["staff"],
        },
        key,
    )


def test_csrf_token_required_for_login_post(monkeypatch, tmp_path):
    main, _db = _fresh_app(monkeypatch, tmp_path)

    with FastAPITestClient(main.app) as client:
        page = client.get("/login")
        assert page.status_code == 200
        assert 'name="csrf_token"' in page.text

        rejected = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        assert rejected.status_code == 403

        token = client.cookies.get("csrf_token")
        accepted = client.post(
            "/login",
            data={"username": "admin", "password": "admin123", "csrf_token": token},
            follow_redirects=False,
        )
        assert accepted.status_code == 303


def test_local_login_rate_limit_blocks_and_stores_only_hashed_buckets(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_LOGIN_ACCOUNT_ATTEMPT_LIMIT", "2")
    main, db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        first = client.post("/login", data={"username": "admin", "password": "wrong"})
        second = client.post("/login", data={"username": "admin", "password": "wrong"})
        blocked_correct_password = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )

    assert first.status_code == 400
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) > 0
    assert blocked_correct_password.status_code == 429
    assert "登入嘗試過於頻繁" in second.text
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT bucket_type, bucket_hash FROM login_rate_limits ORDER BY bucket_type"
        ).fetchall()
        active_leases = conn.execute("SELECT COUNT(*) FROM login_verification_leases").fetchone()[0]
    assert {row["bucket_type"] for row in rows} == {"account"}
    assert all("admin" not in row["bucket_hash"] for row in rows)
    assert active_leases == 0


def test_successful_login_clears_the_account_failure_bucket(monkeypatch, tmp_path):
    main, db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        failed = client.post("/login", data={"username": "admin", "password": "wrong"})
        succeeded = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )

    assert failed.status_code == 400
    assert succeeded.status_code == 303
    with db.connect() as conn:
        bucket_count = conn.execute("SELECT COUNT(*) FROM login_rate_limits").fetchone()[0]
        active_leases = conn.execute("SELECT COUNT(*) FROM login_verification_leases").fetchone()[0]
    assert bucket_count == 0
    assert active_leases == 0


def test_unknown_username_spray_does_not_block_or_persist_buckets(monkeypatch, tmp_path):
    main, db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        for index in range(8):
            failed = client.post(
                "/login",
                data={"username": f"missing-{index}", "password": "wrong"},
            )
            assert failed.status_code == 400
        succeeded = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )

    assert succeeded.status_code == 303
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM login_rate_limits").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM login_verification_leases").fetchone()[0] == 0


def test_login_verification_leases_bound_capacity_serialize_accounts_and_expire(monkeypatch, tmp_path):
    main, db = _fresh_app(monkeypatch, tmp_path)
    db.init_db()
    main.config.auth.login_verification_max_concurrency = 2
    main.config.auth.login_verification_lease_seconds = 10
    main.config.auth.login_verification_busy_retry_after_seconds = 3

    first, retry_after = main._acquire_login_verification_lease("first", now=100.0)
    assert first and retry_after == 0
    duplicate, retry_after = main._acquire_login_verification_lease("first", now=100.0)
    assert duplicate is None and retry_after == 3
    second, retry_after = main._acquire_login_verification_lease("second", now=100.0)
    assert second and retry_after == 0
    full, retry_after = main._acquire_login_verification_lease("third", now=100.0)
    assert full is None and retry_after == 3

    main._release_login_verification_lease(first)
    third, retry_after = main._acquire_login_verification_lease("third", now=101.0)
    assert third and retry_after == 0

    recovered, retry_after = main._acquire_login_verification_lease("recovered", now=111.0)
    assert recovered and retry_after == 0
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT lease_id, account_hash FROM login_verification_leases ORDER BY lease_id"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["lease_id"] == recovered
    assert "recovered" not in rows[0]["account_hash"]


def test_active_account_verification_lease_returns_429_without_hashing(monkeypatch, tmp_path):
    main, db = _fresh_app(monkeypatch, tmp_path)
    db.init_db()
    lease_id, _retry_after = main._acquire_login_verification_lease("admin", now=time.time())
    assert lease_id

    def unexpected_verify(_password, _encoded):
        raise AssertionError("busy account must not reach PBKDF2")

    monkeypatch.setattr(main, "verify_password", unexpected_verify)
    try:
        with TestClient(main.app) as client:
            blocked = client.post(
                "/login",
                data={"username": "admin", "password": "admin123"},
                follow_redirects=False,
            )
    finally:
        main._release_login_verification_lease(lease_id)

    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "1"


def test_current_user_context_excludes_password_hash(monkeypatch, tmp_path):
    from types import SimpleNamespace

    main, _db = _fresh_app(monkeypatch, tmp_path)
    with TestClient(main.app) as client:
        _login(client)
        session = client.cookies.get("session")

    user = main.current_user(SimpleNamespace(cookies={"session": session}))
    assert set(user) == {
        "id",
        "username",
        "is_admin",
        "theme",
        "must_change_password",
        "password_version",
    }
    assert "password_hash" not in user


def test_trusted_header_auth_is_disabled_by_default(monkeypatch, tmp_path):
    main, _db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        response = client.get("/auth/trusted-header", follow_redirects=False)
        assert response.status_code == 404


def test_trusted_header_auth_rejects_missing_shared_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    main, db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        response = client.get(
            "/auth/trusted-header",
            headers={"X-Forwarded-User": "DOMAIN\\alice"},
            follow_redirects=False,
        )
        assert response.status_code == 403
        with db.connect() as conn:
            users = conn.execute("SELECT COUNT(*) FROM users WHERE username LIKE 'alice%'").fetchone()[0]
            audit = conn.execute(
                "SELECT action, metadata_json FROM audit_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
        assert users == 0
        assert audit["action"] == "trusted_header_login_rejected"
        assert "shared_secret_mismatch" in audit["metadata_json"]


def test_trusted_header_auth_provisions_user_maps_admin_and_audits(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ADMIN_GROUPS", "rag-admins")
    main, db = _fresh_app(monkeypatch, tmp_path)

    headers = {
        "X-NotebookLM-Auth-Secret": "proxy-secret",
        "X-Forwarded-User": "DOMAIN\\jane",
        "X-Forwarded-Email": "jane@example.com",
        "X-Forwarded-Name": "Jane Doe",
        "X-Forwarded-Groups": "staff, rag-admins",
    }
    with TestClient(main.app) as client:
        response = client.get("/auth/trusted-header", headers=headers, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/notebooks"

        with db.connect() as conn:
            user = conn.execute("SELECT * FROM users WHERE username = 'jane@example.com'").fetchone()
            identity = conn.execute(
                "SELECT * FROM external_identities WHERE provider = 'trusted_header' AND subject = ?",
                ("DOMAIN\\jane",),
            ).fetchone()
            actions = [
                row["action"]
                for row in conn.execute("SELECT action FROM audit_events ORDER BY id").fetchall()
            ]
            stored_audit = "\n".join(
                row["metadata_json"]
                for row in conn.execute("SELECT metadata_json FROM audit_events ORDER BY id").fetchall()
            )

        assert user is not None
        assert user["is_admin"] == 1
        assert identity is not None
        assert identity["user_id"] == user["id"]
        assert json.loads(identity["groups_json"]) == ["staff", "rag-admins"]
        assert actions == [
            "trusted_header_user_provisioned",
            "trusted_header_login_succeeded",
        ]
        assert "DOMAIN\\jane" not in stored_audit
        assert "subject_hash" in stored_audit

        second = client.get("/auth/trusted-header", headers=headers, follow_redirects=False)
        assert second.status_code == 303
        with db.connect() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM external_identities WHERE subject = ?",
                ("DOMAIN\\jane",),
            ).fetchone()[0] == 1


def test_trusted_header_auth_respects_auto_provision_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_AUTO_PROVISION", "false")
    main, db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        response = client.get(
            "/auth/trusted-header",
            headers={
                "X-NotebookLM-Auth-Secret": "proxy-secret",
                "X-Forwarded-User": "unknown-user",
            },
            follow_redirects=False,
        )
        assert response.status_code == 403
        with db.connect() as conn:
            users = conn.execute("SELECT COUNT(*) FROM users WHERE username = 'unknown-user'").fetchone()[0]
            audit = conn.execute(
                "SELECT action, metadata_json FROM audit_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
        assert users == 0
        assert audit["action"] == "trusted_header_login_rejected"
        assert "unknown_external_identity" in audit["metadata_json"]
        assert "unknown-user" not in audit["metadata_json"]


def test_ip_in_allowlist_matches_exact_and_cidr(monkeypatch, tmp_path):
    main, _db = _fresh_app(monkeypatch, tmp_path)
    allow = main._ip_in_allowlist
    assert allow("10.0.0.5", "") is True                       # empty = no restriction
    assert allow("10.0.0.5", "10.0.0.5") is True               # exact match
    assert allow("10.0.0.5", "10.0.0.0/8") is True             # CIDR match
    assert allow("192.168.1.1", "10.0.0.0/8, 192.168.0.0/16") is True
    assert allow("172.16.0.1", "10.0.0.0/8") is False          # outside allowlist
    assert allow("testclient", "10.0.0.0/8") is False          # non-IP peer host
    assert allow("", "10.0.0.0/8") is False                    # missing peer host


def test_trusted_header_auth_rejects_untrusted_source_ip(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ALLOWED_IPS", "10.0.0.0/8")
    main, db = _fresh_app(monkeypatch, tmp_path)

    # The TestClient peer host ("testclient") is not inside the allowlist, so the
    # request is rejected before the (correct) shared secret is even compared.
    with TestClient(main.app) as client:
        response = client.get(
            "/auth/trusted-header",
            headers={
                "X-NotebookLM-Auth-Secret": "proxy-secret",
                "X-Forwarded-User": "DOMAIN\\alice",
            },
            follow_redirects=False,
        )
        assert response.status_code == 403
        with db.connect() as conn:
            users = conn.execute("SELECT COUNT(*) FROM users WHERE username LIKE 'alice%'").fetchone()[0]
            audit = conn.execute(
                "SELECT action, metadata_json FROM audit_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
        assert users == 0
        assert audit["action"] == "trusted_header_login_rejected"
        assert "untrusted_source_ip" in audit["metadata_json"]


def test_trusted_header_auth_can_disable_local_login(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_LOCAL_LOGIN_ENABLED", "false")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    main, _db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        page = client.get("/login")
        assert page.status_code == 200
        assert "企業登入" in page.text
        assert 'name="username"' not in page.text

        response = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        assert response.status_code == 403
        assert "本機帳號登入已停用" in response.text


def test_sso_linked_users_cannot_set_local_passwords(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ADMIN_GROUPS", "rag-admins")
    main, db = _fresh_app(monkeypatch, tmp_path)

    headers = {
        "X-NotebookLM-Auth-Secret": "proxy-secret",
        "X-Forwarded-User": "sso-admin",
        "X-Forwarded-Groups": "rag-admins",
    }
    with TestClient(main.app) as client:
        response = client.get("/auth/trusted-header", headers=headers, follow_redirects=False)
        assert response.status_code == 303
        with db.connect() as conn:
            user_id = conn.execute("SELECT id FROM users WHERE username = 'sso-admin'").fetchone()["id"]

        account = client.get("/account")
        assert account.status_code == 200
        assert "不能設定本機密碼" in account.text
        assert 'action="/account/password"' not in account.text

        own_reset = client.post(
            "/account/password",
            data={
                "current_password": "anything",
                "new_password": "new-password",
                "confirm_password": "new-password",
            },
        )
        assert own_reset.status_code == 400
        assert "不能變更本機密碼" in own_reset.text

        admin_reset = client.post(
            f"/admin/users/{user_id}/reset-password",
            data={"new_password": "new-password"},
            follow_redirects=False,
        )
        assert admin_reset.status_code == 400


def test_sso_linked_users_cannot_have_local_admin_role_toggled(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    main, db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        response = client.get(
            "/auth/trusted-header",
            headers={
                "X-NotebookLM-Auth-Secret": "proxy-secret",
                "X-Forwarded-User": "sso-user",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        client.post("/logout", follow_redirects=False)
        _login(client)

        with db.connect() as conn:
            target_id = conn.execute("SELECT id FROM users WHERE username = 'sso-user'").fetchone()["id"]

        page = client.get("/admin/users")
        assert page.status_code == 200
        assert f'action="/admin/users/{target_id}/toggle-admin"' not in page.text
        assert "管理員角色由企業群組映射管理" in page.text

        toggled = client.post(f"/admin/users/{target_id}/toggle-admin", follow_redirects=False)
        assert toggled.status_code == 400
        assert "管理員角色由企業群組映射管理" in toggled.text


def test_external_auth_auto_provision_recovers_from_identity_race(monkeypatch, tmp_path):
    main, db = _fresh_app(monkeypatch, tmp_path)
    db.init_db()

    def insert_racing_identity(conn, subject, email, display_name):
        user_id = conn.execute(
            "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, 0)",
            ("race-winner", main.hash_password("placeholder")),
        ).lastrowid
        conn.execute(
            """
            INSERT INTO external_identities
            (user_id, provider, subject, email, display_name, groups_json)
            VALUES (?, 'trusted_header', ?, '', '', '[]')
            """,
            (user_id, subject),
        )
        return "race-loser"

    monkeypatch.setattr(main, "_unique_external_username", insert_racing_identity)

    signed_in = main._external_auth_login(
        None,
        provider="trusted_header",
        subject="race-subject",
        email="race@example.com",
        display_name="Race User",
        groups=["rag-admins"],
        admin_groups=["rag-admins"],
        auto_provision=True,
        audit_prefix="trusted_header",
        unknown_user_message="unknown",
    )

    assert signed_in["username"] == "race-winner"
    assert signed_in["is_admin"] == 1
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users WHERE username = 'race-loser'").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM external_identities WHERE provider = 'trusted_header' AND subject = 'race-subject'"
        ).fetchone()[0] == 1
        identity = conn.execute(
            "SELECT email, display_name, groups_json FROM external_identities WHERE subject = 'race-subject'"
        ).fetchone()
        actions = [row["action"] for row in conn.execute("SELECT action FROM audit_events ORDER BY id").fetchall()]
    assert identity["email"] == "race@example.com"
    assert identity["display_name"] == "Race User"
    assert json.loads(identity["groups_json"]) == ["rag-admins"]
    assert actions == ["trusted_header_role_mapped", "trusted_header_login_succeeded"]


def test_oidc_login_redirect_sets_signed_state_cookie(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ISSUER", "https://idp.example.test")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_ID", "oidc-client")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET", "oidc-secret")
    main, _db = _fresh_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main, "_oidc_discover", lambda auth: _oidc_metadata())

    with TestClient(main.app) as client:
        page = client.get("/login")
        assert page.status_code == 200
        assert "OIDC 登入" in page.text

        response = client.get("/auth/oidc/login", follow_redirects=False)
        assert response.status_code == 303
        location = response.headers["location"]
        parsed = urlparse(location)
        params = parse_qs(parsed.query)
        assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == "https://idp.example.test/authorize"
        assert params["client_id"] == ["oidc-client"]
        assert params["response_type"] == ["code"]
        assert params["scope"] == ["openid profile email"]
        assert params["redirect_uri"] == ["http://testserver/auth/oidc/callback"]
        assert params.get("state", [""])[0]
        assert params.get("nonce", [""])[0]
        assert client.cookies.get(main.OIDC_STATE_COOKIE_NAME)


def test_oidc_state_rejects_expired_or_future_iat(monkeypatch, tmp_path):
    main, _db = _fresh_app(monkeypatch, tmp_path)
    now = int(time.time())

    fresh = main._sign_oidc_state({"state": "s", "nonce": "n", "iat": now})
    expired = main._sign_oidc_state({
        "state": "s",
        "nonce": "n",
        "iat": now - main.OIDC_STATE_COOKIE_MAX_AGE - 1,
    })
    future = main._sign_oidc_state({"state": "s", "nonce": "n", "iat": now + 61})
    missing_iat = main._sign_oidc_state({"state": "s", "nonce": "n"})

    assert main._unsign_oidc_state(fresh)["state"] == "s"
    assert main._unsign_oidc_state(expired) is None
    assert main._unsign_oidc_state(future) is None
    assert main._unsign_oidc_state(missing_iat) is None


def test_oidc_discovery_requires_https_and_matching_issuer(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ISSUER", "https://idp.example.test")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_ID", "oidc-client")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET", "oidc-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_DISCOVERY_URL", "http://idp.example.test/.well-known/openid-configuration")
    main, _db = _fresh_app(monkeypatch, tmp_path)
    with TestClient(main.app) as client:
        insecure = client.get("/auth/oidc/login", follow_redirects=False)
        assert insecure.status_code == 502

    monkeypatch.delenv("NOTEBOOKLM_AUTH_OIDC_DISCOVERY_URL", raising=False)
    main, _db = _fresh_app(monkeypatch, tmp_path)
    bad_metadata = {
        "issuer": "https://evil.example.test",
        "authorization_endpoint": "https://idp.example.test/authorize",
        "token_endpoint": "https://idp.example.test/token",
        "jwks_uri": "https://idp.example.test/jwks",
    }
    monkeypatch.setattr(main, "_oidc_fetch_json", lambda url, **kwargs: bad_metadata)
    with TestClient(main.app) as client:
        mismatch = client.get("/auth/oidc/login", follow_redirects=False)
        assert mismatch.status_code == 502

    main, _db = _fresh_app(monkeypatch, tmp_path)
    insecure_endpoint = {
        "issuer": "https://idp.example.test",
        "authorization_endpoint": "https://idp.example.test/authorize",
        "token_endpoint": "http://idp.example.test/token",
        "jwks_uri": "https://idp.example.test/jwks",
    }
    monkeypatch.setattr(main, "_oidc_fetch_json", lambda url, **kwargs: insecure_endpoint)
    with TestClient(main.app) as client:
        rejected = client.get("/auth/oidc/login", follow_redirects=False)
        assert rejected.status_code == 502


def test_oidc_callback_provisions_user_maps_admin_and_audits(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ISSUER", "https://idp.example.test")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_ID", "oidc-client")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET", "oidc-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ADMIN_GROUPS", "rag-admins")
    main, db = _fresh_app(monkeypatch, tmp_path)

    from joserfc import jwk

    key = jwk.generate_key("RSA", 2048, {"kid": "oidc-test-key", "alg": "RS256", "use": "sig"})
    metadata = _oidc_metadata()
    monkeypatch.setattr(main, "_oidc_discover", lambda auth: metadata)

    with TestClient(main.app) as client:
        start = client.get("/auth/oidc/login", follow_redirects=False)
        assert start.status_code == 303
        params = parse_qs(urlparse(start.headers["location"]).query)
        state = params["state"][0]
        nonce = params["nonce"][0]
        id_token = _oidc_id_token(key, nonce=nonce, subject="subject-123", groups=["staff", "rag-admins"])
        monkeypatch.setattr(main, "_oidc_exchange_code", lambda auth, token_endpoint, code, redirect_uri: {"id_token": id_token})
        monkeypatch.setattr(main, "_oidc_fetch_json", lambda url, **kwargs: {"keys": [key.as_dict(private=False)]})

        callback = client.get(f"/auth/oidc/callback?code=abc&state={state}", follow_redirects=False)
        assert callback.status_code == 303
        assert callback.headers["location"] == "/notebooks"

        with db.connect() as conn:
            user = conn.execute("SELECT * FROM users WHERE username = 'oidc@example.com'").fetchone()
            identity = conn.execute(
                "SELECT * FROM external_identities WHERE provider = 'oidc' AND subject = 'subject-123'"
            ).fetchone()
            actions = [
                row["action"]
                for row in conn.execute("SELECT action FROM audit_events ORDER BY id").fetchall()
            ]
            audit_metadata = "\n".join(
                row["metadata_json"]
                for row in conn.execute("SELECT metadata_json FROM audit_events ORDER BY id").fetchall()
            )

        assert user is not None
        assert user["is_admin"] == 1
        assert identity is not None
        assert identity["user_id"] == user["id"]
        assert json.loads(identity["groups_json"]) == ["staff", "rag-admins"]
        assert actions == ["oidc_user_provisioned", "oidc_login_succeeded"]
        assert "subject-123" not in audit_metadata
        assert "id_token" not in audit_metadata
        assert "subject_hash" in audit_metadata


def test_oidc_callback_rejects_state_and_nonce_mismatch(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ISSUER", "https://idp.example.test")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_ID", "oidc-client")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET", "oidc-secret")
    main, db = _fresh_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main, "_oidc_discover", lambda auth: _oidc_metadata())

    with TestClient(main.app) as client:
        start = client.get("/auth/oidc/login", follow_redirects=False)
        assert start.status_code == 303
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

        bad_state = client.get("/auth/oidc/callback?code=abc&state=wrong", follow_redirects=False)
        assert bad_state.status_code == 400
        assert "OIDC 登入失敗" in bad_state.text

        start = client.get("/auth/oidc/login", follow_redirects=False)
        assert start.status_code == 303
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

        from joserfc import jwk

        key = jwk.generate_key("RSA", 2048, {"kid": "oidc-test-key", "alg": "RS256", "use": "sig"})
        id_token = _oidc_id_token(key, nonce="wrong-nonce")
        monkeypatch.setattr(main, "_oidc_exchange_code", lambda auth, token_endpoint, code, redirect_uri: {"id_token": id_token})
        monkeypatch.setattr(main, "_oidc_fetch_json", lambda url, **kwargs: {"keys": [key.as_dict(private=False)]})

        bad_nonce = client.get(f"/auth/oidc/callback?code=abc&state={state}", follow_redirects=False)
        assert bad_nonce.status_code == 400
        with db.connect() as conn:
            actions = [row["action"] for row in conn.execute("SELECT action FROM audit_events ORDER BY id").fetchall()]
        assert actions == ["oidc_login_rejected", "oidc_login_rejected"]


def test_oidc_auto_provision_can_be_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ISSUER", "https://idp.example.test")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_ID", "oidc-client")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET", "oidc-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_AUTO_PROVISION", "false")
    main, db = _fresh_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main, "_oidc_discover", lambda auth: _oidc_metadata())

    from joserfc import jwk

    key = jwk.generate_key("RSA", 2048, {"kid": "oidc-test-key", "alg": "RS256", "use": "sig"})

    with TestClient(main.app) as client:
        start = client.get("/auth/oidc/login", follow_redirects=False)
        params = parse_qs(urlparse(start.headers["location"]).query)
        id_token = _oidc_id_token(key, nonce=params["nonce"][0], subject="not-provisioned")
        monkeypatch.setattr(main, "_oidc_exchange_code", lambda auth, token_endpoint, code, redirect_uri: {"id_token": id_token})
        monkeypatch.setattr(main, "_oidc_fetch_json", lambda url, **kwargs: {"keys": [key.as_dict(private=False)]})

        callback = client.get(f"/auth/oidc/callback?code=abc&state={params['state'][0]}", follow_redirects=False)
        assert callback.status_code == 403
        with db.connect() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM external_identities WHERE subject = 'not-provisioned'"
            ).fetchone()[0] == 0
            audit = conn.execute(
                "SELECT action, metadata_json FROM audit_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
        assert audit["action"] == "oidc_login_rejected"
        assert "unknown_external_identity" in audit["metadata_json"]
        assert "not-provisioned" not in audit["metadata_json"]


def test_admin_auth_diagnostics_page_shows_modes_and_checks(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_ISSUER", "https://idp.example.test")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_ID", "oidc-client")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET", "oidc-secret")
    main, _db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app) as client:
        _login(client)
        page = client.get("/admin/auth")
        assert page.status_code == 200
        assert "認證狀態" in page.text
        assert "本機帳號" in page.text
        assert "Trusted header" in page.text
        assert "OIDC" in page.text
        assert "OIDC endpoint 使用 HTTPS" in page.text
        assert "trusted_header_login_rejected" in page.text


# --- SEC-1: the bootstrap admin cannot use the app until it changes password --


def _bootstrap_app(monkeypatch, tmp_path):
    """Fresh app running the production seeding policy (no demo pair)."""
    monkeypatch.setenv("NOTEBOOKLM_SEED_DEMO_USERS", "0")
    return _fresh_app(monkeypatch, tmp_path)


def test_bootstrap_admin_is_pinned_to_the_account_page(monkeypatch, tmp_path):
    """A seeded admin that never changed its password can reach nothing else.

    The gate lives in `require_login`, so it covers every authenticated route
    including the admin routers (which reach it through `require_admin`).
    """
    main, db = _bootstrap_app(monkeypatch, tmp_path)
    with TestClient(main.app) as client:
        _login(client)

        for path in ("/notebooks", "/search", "/admin/users", "/settings"):
            response = client.get(path, follow_redirects=False)
            assert response.status_code == 303, path
            assert response.headers["location"] == "/account", path

        # The one page it may reach explains why, through the i18n catalog.
        account = client.get("/account")
        assert account.status_code == 200
        import app.i18n as i18n

        assert i18n.t("account.force_change_title") in account.text
        # No escape hatch anywhere on the page: not in the form footer, and not
        # in the chrome either — every nav target would just bounce back here.
        assert 'href="/notebooks"' not in account.text
        assert 'href="/search"' not in account.text
        assert 'href="/admin/users"' not in account.text
        assert 'class="primary-nav"' not in account.text
        # Theme editing is hidden too — /account/theme would only bounce back.
        assert 'action="/account/theme"' not in account.text
        # Signing out stays available; it is the one way out that is not the form.
        assert 'action="/logout"' in account.text


def test_forced_password_change_releases_the_account(monkeypatch, tmp_path):
    """Setting a real password clears the flag, audits it, and unpins the account."""
    main, db = _bootstrap_app(monkeypatch, tmp_path)
    with TestClient(main.app) as client:
        _login(client)

        response = client.post(
            "/account/password",
            data={
                "current_password": "admin123",
                "new_password": "a-real-password",
                "confirm_password": "a-real-password",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/notebooks"

        with db.connect() as conn:
            row = conn.execute(
                "SELECT must_change_password FROM users WHERE username = 'admin'"
            ).fetchone()
            audit = conn.execute(
                "SELECT action, sensitivity FROM audit_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
        assert row["must_change_password"] == 0
        assert audit["action"] == "bootstrap_password_changed"
        assert audit["sensitivity"] == "high"

        # The pin is lifted.
        assert client.get("/notebooks", follow_redirects=False).status_code == 200

        # And the old bootstrap credential no longer works.
        client.post("/logout", follow_redirects=False)
        rejected = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        assert rejected.status_code == 400


def test_forced_change_rejects_a_bad_confirmation(monkeypatch, tmp_path):
    """A failed attempt leaves the account pinned rather than quietly releasing it."""
    main, db = _bootstrap_app(monkeypatch, tmp_path)
    with TestClient(main.app) as client:
        _login(client)

        response = client.post(
            "/account/password",
            data={
                "current_password": "admin123",
                "new_password": "a-real-password",
                "confirm_password": "mismatched",
            },
            follow_redirects=False,
        )
        assert response.status_code == 400

        with db.connect() as conn:
            row = conn.execute(
                "SELECT must_change_password FROM users WHERE username = 'admin'"
            ).fetchone()
        assert row["must_change_password"] == 1
        assert client.get("/notebooks", follow_redirects=False).status_code == 303


def test_csrf_middleware_never_reads_a_multipart_body(monkeypatch, tmp_path):
    """The core of SEC-2: uploads must not be materialised in memory.

    `request.body()` is what used to buffer the entire upload before the route
    ran. Making it explode proves the middleware no longer calls it — if this
    test starts failing, the buffering regression is back.
    """
    from starlette.requests import Request as StarletteRequest

    main, db = _fresh_app(monkeypatch, tmp_path)

    async def exploding_body(self):
        raise AssertionError("multipart body was buffered into memory")

    with TestClient(main.app) as client:
        _login(client)
        notebook_id = _ready_notebook(main, db, client)
        monkeypatch.setattr(StarletteRequest, "body", exploding_body)

        assert _upload(client, notebook_id, "a.txt", b"hello").status_code == 303


def test_multipart_csrf_accepts_the_form_field_and_rejects_a_bad_token(monkeypatch, tmp_path):
    """A browser form submit carries the token as a field, not a header."""
    main, db = _fresh_app(monkeypatch, tmp_path)
    with TestClient(main.app) as client:
        _login(client)
        notebook_id = _ready_notebook(main, db, client)
        token = client.cookies.get("csrf_token")

        # The plain-form path: token as a multipart field, no header at all.
        accepted = client.post(
            f"/notebooks/{notebook_id}/sources/upload",
            files={"files": ("a.txt", b"hello", "text/plain")},
            data={"csrf_token": token},
            follow_redirects=False,
        )
        assert accepted.status_code == 303

        forged = client.post(
            f"/notebooks/{notebook_id}/sources/upload",
            files={"files": ("b.txt", b"hello", "text/plain")},
            data={"csrf_token": "not-a-signed-token"},
            headers={"X-CSRF-Token": ""},
            follow_redirects=False,
        )
        assert forged.status_code == 403

        with db.connect() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"] == 1


def test_startup_refuses_a_multipart_route_without_the_csrf_dependency(monkeypatch, tmp_path):
    """The fail-closed guard: forgetting the check breaks the boot, loudly.

    Because the middleware no longer validates multipart requests, a new upload
    route that omits `verify_multipart_csrf` would be silently unprotected. This
    pins that it cannot start at all.
    """
    from fastapi import FastAPI, File, UploadFile

    main, _ = _fresh_app(monkeypatch, tmp_path)

    unguarded = FastAPI()

    @unguarded.post("/unguarded-upload")
    def _unguarded(files: list[UploadFile] = File(...)):  # pragma: no cover - never runs
        return {}

    with pytest.raises(RuntimeError, match="verify_multipart_csrf"):
        main.assert_multipart_routes_check_csrf(unguarded)

    # And the real app passes the same check.
    main.assert_multipart_routes_check_csrf(main.app)


def test_startup_csrf_guard_also_covers_included_routers(monkeypatch, tmp_path):
    """同一個守門，但缺依賴的上傳路由是掛在 `include_router` 的模組裡。

    admin／evals／settings 三個模組都是這樣掛的。新版 FastAPI 不把它們攤平進
    `app.routes`，只掃 `app.routes` 的檢查對這三個模組會是空的。
    """
    from fastapi import APIRouter, FastAPI, File, UploadFile

    main, _ = _fresh_app(monkeypatch, tmp_path)

    router = APIRouter()

    @router.post("/admin/unguarded-upload")
    def _unguarded(files: list[UploadFile] = File(...)):  # pragma: no cover - never runs
        return {}

    application = FastAPI()
    application.include_router(router)

    with pytest.raises(RuntimeError, match="verify_multipart_csrf"):
        main.assert_multipart_routes_check_csrf(application)


# --- SEC-7/8: admin errors and logout cookie hygiene --------------------------


def test_admin_create_user_failure_does_not_echo_database_exception(
    monkeypatch, tmp_path, caplog
):
    main, _db = _fresh_app(monkeypatch, tmp_path)
    caplog.set_level("ERROR", logger="app.admin")

    with TestClient(main.app) as client:
        _login(client)
        response = client.post(
            "/admin/users/new",
            data={"username": "admin", "password": "password1"},
        )

    assert response.status_code == 400
    assert main.i18n.t("admin_users.create_failed") in response.text
    assert "UNIQUE constraint failed" not in response.text
    assert "users.username" not in response.text
    failure_records = [
        record for record in caplog.records if record.getMessage().startswith("user_create_failed")
    ]
    assert len(failure_records) == 1
    assert failure_records[0].exc_info is not None
    assert "UNIQUE constraint failed" in str(failure_records[0].exc_info[1])


def _response_cookie_header(response, name: str) -> str:
    prefix = f"{name}="
    matches = [
        value for value in response.headers.get_list("set-cookie") if value.startswith(prefix)
    ]
    assert len(matches) == 1
    return matches[0].lower()


@pytest.mark.parametrize(
    ("base_url", "expects_secure"),
    [("http://testserver", False), ("https://testserver", True)],
)
def test_logout_cookie_attributes_match_session_issuance(
    monkeypatch, tmp_path, base_url, expects_secure
):
    main, _db = _fresh_app(monkeypatch, tmp_path)

    with TestClient(main.app, base_url=base_url) as client:
        issued = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        deleted = client.post("/logout", follow_redirects=False)

    assert issued.status_code == 303
    assert deleted.status_code == 303
    issued_cookie = _response_cookie_header(issued, "session")
    deleted_cookie = _response_cookie_header(deleted, "session")
    for attribute in ("path=/", "httponly", "samesite=lax"):
        assert attribute in issued_cookie
        assert attribute in deleted_cookie
    assert ("secure" in issued_cookie) is expects_secure
    assert ("secure" in deleted_cookie) is expects_secure
    assert "max-age=0" in deleted_cookie


# --- SEC-3: password changes revoke other sessions, sessions expire -----------


def _settled_admin(main, tmp_path):
    """Get past SEC-1's forced bootstrap change so the account is in normal state."""
    client = TestClient(main.app)
    client.__enter__()
    _login(client)
    token = client.cookies.get("csrf_token")
    client.post(
        "/account/password",
        data={
            "current_password": "admin123",
            "new_password": "password-one",
            "confirm_password": "password-one",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    return client


def test_changing_a_password_revokes_other_sessions_but_not_your_own(monkeypatch, tmp_path):
    """The SEC-1 acceptance gap this closes.

    SEC-1 spends the bootstrap credential for *login*, but a session established
    with it used to survive the forced change untouched — so anyone who had
    already signed in with `admin123` stayed signed in. Bumping
    `users.password_version` and comparing it per request fixes that, and
    re-issuing the actor's cookie keeps them from logging themselves out.
    """
    monkeypatch.setenv("NOTEBOOKLM_SEED_DEMO_USERS", "0")
    main, db = _fresh_app(monkeypatch, tmp_path)

    laptop = _settled_admin(main, tmp_path)
    try:
        copied = laptop.cookies.get("session")
        phone = TestClient(main.app)
        phone.cookies.set("session", copied)
        assert phone.get("/notebooks", follow_redirects=False).status_code == 200

        token = laptop.cookies.get("csrf_token")
        changed = laptop.post(
            "/account/password",
            data={
                "current_password": "password-one",
                "new_password": "password-two",
                "confirm_password": "password-two",
                "csrf_token": token,
            },
            follow_redirects=False,
        )
        assert changed.status_code == 200

        stale = TestClient(main.app)
        stale.cookies.set("session", copied)
        assert stale.get("/notebooks", follow_redirects=False).status_code == 303, (
            "the session issued under the old password must be revoked"
        )
        assert laptop.get("/notebooks", follow_redirects=False).status_code == 200, (
            "the session that performed the change must be re-issued, not dropped"
        )

        with db.connect() as conn:
            version = conn.execute(
                "SELECT password_version FROM users WHERE username = 'admin'"
            ).fetchone()["password_version"]
        assert version == 3  # 1 seeded, +1 forced change, +1 this change
    finally:
        laptop.__exit__(None, None, None)


def test_admin_reset_signs_the_target_out_everywhere(monkeypatch, tmp_path):
    """Resetting a compromised account is pointless if the intruder stays in.

    Unlike a self-service change there is no session to preserve — the target is
    signed out on every device, and the audit event records that.
    """
    monkeypatch.setenv("NOTEBOOKLM_SEED_DEMO_USERS", "0")
    main, db = _fresh_app(monkeypatch, tmp_path)

    admin = _settled_admin(main, tmp_path)
    try:
        admin.post(
            "/admin/users/new",
            data={"username": "victim", "password": "victim-password"},
            follow_redirects=False,
        )
        victim = TestClient(main.app)
        victim.get("/login")
        victim.post(
            "/login",
            data={
                "username": "victim",
                "password": "victim-password",
                "csrf_token": victim.cookies.get("csrf_token"),
            },
            follow_redirects=False,
        )
        assert victim.get("/notebooks", follow_redirects=False).status_code == 200

        with db.connect() as conn:
            target_id = conn.execute(
                "SELECT id FROM users WHERE username = 'victim'"
            ).fetchone()["id"]
        admin.post(
            f"/admin/users/{target_id}/reset-password",
            data={"new_password": "reset-by-admin"},
            follow_redirects=False,
        )

        assert victim.get("/notebooks", follow_redirects=False).status_code == 303
        with db.connect() as conn:
            audit = conn.execute(
                "SELECT action, metadata_json FROM audit_events"
                " WHERE action = 'user_password_reset' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        assert '"sessions_revoked": true' in audit["metadata_json"].lower()
    finally:
        admin.__exit__(None, None, None)


def test_an_expired_session_is_refused(monkeypatch, tmp_path):
    """Past the configured lifetime the server refuses the token, clock-based.

    The cookie is sent as an explicit header. Moving the clock also expires the
    test client's own cookie jar, so a request relying on the jar would arrive
    with no session cookie and be refused for that reason instead.
    """
    import itsdangerous.timed

    monkeypatch.setenv("NOTEBOOKLM_SEED_DEMO_USERS", "0")
    main, db = _fresh_app(monkeypatch, tmp_path)

    client = _settled_admin(main, tmp_path)
    try:
        cookie = {"cookie": f"{main.SESSION_COOKIE_NAME}={client.cookies[main.SESSION_COOKIE_NAME]}"}
        client.cookies.clear()
        assert client.get("/notebooks", headers=cookie, follow_redirects=False).status_code == 200

        real_time = itsdangerous.timed.time.time
        monkeypatch.setattr(
            itsdangerous.timed.time,
            "time",
            lambda: real_time() + main.SESSION_MAX_AGE_SECONDS + 60,
        )
        response = client.get("/notebooks", headers=cookie, follow_redirects=False)
        assert main.SESSION_COOKIE_NAME in response.request.headers["cookie"]
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
    finally:
        client.__exit__(None, None, None)


# --- 登入、session、SSO、CSRF ---------------------------------------------------
#
# 每個測試都在加入前看過它失敗（拿掉對應的檢查後變紅，再還原）。

_OIDC_ENV = {
    "NOTEBOOKLM_AUTH_OIDC_ENABLED": "true",
    "NOTEBOOKLM_AUTH_OIDC_ISSUER": "https://idp.example.test",
    "NOTEBOOKLM_AUTH_OIDC_CLIENT_ID": "oidc-client",
    "NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET": "client-secret-SENTINEL-7f3a",
}


def _oidc_app(monkeypatch, tmp_path, **extra_env):
    for name, value in {**_OIDC_ENV, **extra_env}.items():
        monkeypatch.setenv(name, value)
    return _fresh_app(monkeypatch, tmp_path)


@functools.lru_cache(maxsize=None)
def _rsa_key(kid: str = "oidc-test-key"):
    from joserfc import jwk

    return jwk.generate_key("RSA", 2048, {"kid": kid, "alg": "RS256", "use": "sig"})


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _valid_claims(nonce: str = "nonce-1", **overrides) -> dict:
    now = int(time.time())
    claims = {
        "iss": "https://idp.example.test",
        "aud": "oidc-client",
        "sub": "subject-1",
        "nonce": nonce,
        "exp": now + 600,
        "iat": now,
        "email": "oidc@example.com",
        "groups": ["staff"],
    }
    for name, value in overrides.items():
        if value is _DROP:
            claims.pop(name, None)
        else:
            claims[name] = value
    return claims


_DROP = object()


def _rs256(claims: dict, key=None) -> str:
    from joserfc import jwt

    return jwt.encode({"alg": "RS256", "kid": "oidc-test-key"}, claims, key or _rsa_key())


def _unsigned_token(claims: dict) -> str:
    """`alg=none`：沒有簽章的 token。"""
    header = _b64url(json.dumps({"alg": "none", "kid": "oidc-test-key"}).encode())
    payload = _b64url(json.dumps(claims).encode())
    return f"{header}.{payload}."


def _hs256_with_public_key(claims: dict) -> str:
    """經典的演算法混淆：把 RS256 的公鑰（PEM）當成 HS256 的共用密鑰來簽。"""
    public_pem = _rsa_key().as_pem(private=False)
    header = _b64url(json.dumps({"alg": "HS256", "kid": "oidc-test-key"}).encode())
    payload = _b64url(json.dumps(claims).encode())
    signing_input = f"{header}.{payload}".encode()
    signature = hmac.new(public_pem, signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(signature)}"


def _validate(main, token: str, nonce: str = "nonce-1"):
    return main._oidc_validate_id_token(
        token,
        {"keys": [_rsa_key().as_dict(private=False)]},
        expected_issuer="https://idp.example.test",
        client_id="oidc-client",
        nonce=nonce,
        allowed_algorithms=["RS256"],
    )


def test_oidc_id_token_baseline_is_accepted(monkeypatch, tmp_path):
    """負向測試的對照組：同一套輔助函式做出的有效 token 必須通過。"""
    main, _db = _fresh_app(monkeypatch, tmp_path)
    claims = _validate(main, _rs256(_valid_claims()))
    assert claims["sub"] == "subject-1"


_BAD_ID_TOKENS = {
    # iss／aud／exp／nbf／iat／sub 的每一項都要擋。
    "wrong_issuer": lambda: _rs256(_valid_claims(iss="https://evil.example.test")),
    "wrong_audience": lambda: _rs256(_valid_claims(aud="another-client")),
    "audience_list_without_client": lambda: _rs256(_valid_claims(aud=["another-client"])),
    "multi_audience_with_foreign_azp": lambda: _rs256(
        _valid_claims(aud=["oidc-client", "another-client"], azp="another-client")
    ),
    "audience_missing": lambda: _rs256(_valid_claims(aud=_DROP)),
    "expired_beyond_leeway": lambda: _rs256(_valid_claims(exp=int(time.time()) - 120)),
    "exp_missing": lambda: _rs256(_valid_claims(exp=_DROP)),
    "exp_not_an_integer": lambda: _rs256(_valid_claims(exp=str(int(time.time()) + 600))),
    "nbf_in_future": lambda: _rs256(_valid_claims(nbf=int(time.time()) + 600)),
    "iat_in_future": lambda: _rs256(_valid_claims(iat=int(time.time()) + 600)),
    "sub_missing": lambda: _rs256(_valid_claims(sub=_DROP)),
    "sub_empty": lambda: _rs256(_valid_claims(sub="")),
    "nonce_mismatch": lambda: _rs256(_valid_claims(nonce="replayed-nonce")),
    # 簽章本身。
    "signed_by_unknown_key": lambda: _rs256(_valid_claims(), key=_rsa_key("attacker-key")),
    "signature_tampered": lambda: _tamper_payload(_rs256(_valid_claims())),
    # 演算法白名單。
    "alg_none": lambda: _unsigned_token(_valid_claims()),
    "hs256_with_rsa_public_key": lambda: _hs256_with_public_key(_valid_claims()),
}


def _tamper_payload(token: str) -> str:
    header, _payload, signature = token.split(".")
    forged = _b64url(json.dumps(_valid_claims(sub="admin-subject")).encode())
    return f"{header}.{forged}.{signature}"


@pytest.mark.parametrize("case", sorted(_BAD_ID_TOKENS))
def test_oidc_id_token_validation_rejects(monkeypatch, tmp_path, case):
    """每一種壞 token 都必須被 `_oidc_validate_id_token` 拒絕。"""
    from joserfc.errors import JoseError

    main, _db = _fresh_app(monkeypatch, tmp_path)
    token = _BAD_ID_TOKENS[case]()
    with pytest.raises((ValueError, JoseError)):
        _validate(main, token)


def test_oidc_id_token_expiry_leeway_is_bounded(monkeypatch, tmp_path):
    """60 秒的時鐘誤差容忍是刻意的；超過它就必須拒絕（邊界兩側各一筆）。"""
    main, _db = _fresh_app(monkeypatch, tmp_path)
    now = int(time.time())
    assert _validate(main, _rs256(_valid_claims(exp=now - 30)))["sub"] == "subject-1"
    with pytest.raises(ValueError, match="expired"):
        _validate(main, _rs256(_valid_claims(exp=now - 90)))


def _install_fake_idp(main, monkeypatch, *, id_token_factory, seen: dict):
    """把 httpx 換成假的 IdP，讓 callback 走真正的換 code、抓 JWKS、驗 token 流程。"""
    import httpx

    metadata = _oidc_metadata()

    def fake_get(url, **kwargs):
        seen.setdefault("get", []).append(url)
        if url.endswith("/.well-known/openid-configuration"):
            body = metadata
        elif url == metadata["jwks_uri"]:
            body = {"keys": [_rsa_key().as_dict(private=False)]}
        else:  # pragma: no cover - 只有上面兩個端點
            raise AssertionError(f"unexpected GET {url}")
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    def fake_post(url, data=None, auth=None, **kwargs):
        seen.setdefault("post", []).append({"url": url, "data": dict(data or {})})
        assert url == metadata["token_endpoint"]
        body = {"id_token": id_token_factory(seen["nonce"]), "access_token": "access-SENTINEL-55"}
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(main.httpx, "get", fake_get)
    monkeypatch.setattr(main.httpx, "post", fake_post)


def _oidc_round_trip(client, seen: dict, code: str = "code-SENTINEL-123"):
    start = client.get("/auth/oidc/login", follow_redirects=False)
    assert start.status_code == 303
    params = parse_qs(urlparse(start.headers["location"]).query)
    seen["nonce"] = params["nonce"][0]
    seen["state"] = params["state"][0]
    return client.get(
        f"/auth/oidc/callback?code={code}&state={params['state'][0]}",
        follow_redirects=False,
    )


@pytest.mark.parametrize(
    "case",
    ["wrong_issuer", "expired_beyond_leeway", "signed_by_unknown_key", "alg_none"],
)
def test_oidc_callback_with_a_bad_id_token_signs_nobody_in(monkeypatch, tmp_path, case):
    """路由層：壞 token 走完整個 callback 也不能建帳號、不能發 session。"""
    main, db = _oidc_app(monkeypatch, tmp_path)
    builders = {
        "wrong_issuer": lambda nonce: _rs256(_valid_claims(nonce, iss="https://evil.example.test")),
        "expired_beyond_leeway": lambda nonce: _rs256(_valid_claims(nonce, exp=int(time.time()) - 120)),
        "signed_by_unknown_key": lambda nonce: _rs256(_valid_claims(nonce), key=_rsa_key("attacker-key")),
        "alg_none": lambda nonce: _unsigned_token(_valid_claims(nonce)),
    }
    seen: dict = {}
    _install_fake_idp(main, monkeypatch, id_token_factory=builders[case], seen=seen)

    with TestClient(main.app) as client:
        callback = _oidc_round_trip(client, seen)
        assert callback.status_code == 400
        assert not callback.cookies.get("session")
        assert client.get("/notebooks", follow_redirects=False).headers["location"] == "/login"

    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM external_identities").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM users WHERE username LIKE 'oidc%'").fetchone()[0] == 0
        audit = conn.execute("SELECT action, metadata_json FROM audit_events ORDER BY id").fetchall()
    assert [row["action"] for row in audit] == ["oidc_login_rejected"]
    assert "callback_failed" in audit[0]["metadata_json"]


def test_oidc_flow_never_logs_or_audits_code_token_or_client_secret(monkeypatch, tmp_path, caplog):
    """client secret、authorization code、token 不進 app 的 log 與稽核表。

    走真的 `_oidc_exchange_code`（client_secret_basic 與 client_secret_post 各一次）、
    成功與失敗兩條 callback。TestClient 底下的 HTTP 套件會用自己的 logger 印出它
    送出的 callback URL（含 code）；那是測試工具在 client 端的紀錄，正式環境的
    client 是瀏覽器，所以只排除那一個 logger，其他 logger（含 app 自己對外呼叫用的
    `httpx`）全部照收。排除的名稱從 `starlette.testclient` 實際 import 的套件取得，
    而不是寫死：starlette 曾把它從 `httpx` 換成 `httpx2`，寫死的名稱會在換套件時
    悄悄失效。
    """
    sentinels = {
        "client_secret": _OIDC_ENV["NOTEBOOKLM_AUTH_OIDC_CLIENT_SECRET"],
        "code": "code-SENTINEL-123",
        "access_token": "access-SENTINEL-55",
    }
    caplog.set_level(logging.DEBUG)

    for auth_method in ("client_secret_basic", "client_secret_post"):
        main, db = _oidc_app(
            monkeypatch, tmp_path / auth_method, NOTEBOOKLM_AUTH_OIDC_TOKEN_AUTH_METHOD=auth_method
        )
        tokens: list[str] = []

        def good(nonce):
            tokens.append(_rs256(_valid_claims(nonce, sub="subject-log")))
            return tokens[-1]

        seen: dict = {}
        _install_fake_idp(main, monkeypatch, id_token_factory=good, seen=seen)
        with TestClient(main.app) as client:
            assert _oidc_round_trip(client, seen).status_code == 303
            # 確認真的走到了換 code：code 有送到 token 端點。
            assert seen["post"][0]["data"]["code"] == sentinels["code"]

            def bad(nonce):
                tokens.append(_rs256(_valid_claims(nonce, iss="https://evil.example.test")))
                return tokens[-1]

            _install_fake_idp(main, monkeypatch, id_token_factory=bad, seen=seen)
            assert _oidc_round_trip(client, seen).status_code == 400
            assert client.get(
                f"/auth/oidc/callback?error=access_denied&state={seen['state']}",
                follow_redirects=False,
            ).status_code == 400

        with db.connect() as conn:
            audit_dump = json.dumps(
                [dict(row) for row in conn.execute("SELECT * FROM audit_events").fetchall()]
            )
        secrets_here = [*sentinels.values(), *tokens, seen["state"]]
        for value in secrets_here:
            assert value not in audit_dump, f"稽核表含有 {value[:12]}…"

    import starlette.testclient

    test_client_http = getattr(starlette.testclient, "httpx", None)
    assert test_client_http is not None, "starlette.testclient 不再有 httpx 屬性，請更新排除條件"
    test_client_logger = test_client_http.__name__
    app_log = "\n".join(
        record.getMessage() for record in caplog.records if record.name != test_client_logger
    )
    assert "oidc_login_succeeded" in app_log  # 確認 log 真的有被收到
    for value in [*sentinels.values(), *tokens]:
        assert value not in app_log, f"log 含有 {value[:12]}…"


def _add_local_user(db, username: str, password: str, *, is_admin=False, must_change=False) -> int:
    import app.security as security

    db.init_db()  # 冪等；app 的 lifespan 也會再跑一次
    with db.connect() as conn:
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, is_admin, must_change_password)"
            " VALUES (?, ?, ?, ?)",
            (username, security.hash_password(password), int(is_admin), int(must_change)),
        )
        return cursor.lastrowid


def _signed_in_client(main, username: str, password: str) -> TestClient:
    """回傳已登入、已進入 context 的 client；呼叫端負責 `__exit__`。"""
    client = TestClient(main.app)
    client.__enter__()
    response = client.post(
        "/login", data={"username": username, "password": password}, follow_redirects=False
    )
    assert response.status_code == 303, response.status_code
    return client


# --- X-Forwarded-For 不被採信 -------------------------------------------------


def test_trusted_header_allowlist_and_audit_ignore_forged_forwarding_headers(monkeypatch, tmp_path):
    """allowlist 比對與稽核紀錄的來源 IP 都只看 TCP peer，偽造轉發標頭沒有作用。"""
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ALLOWED_IPS", "10.1.2.3")
    main, db = _fresh_app(monkeypatch, tmp_path)

    forged = {
        "X-NotebookLM-Auth-Secret": "proxy-secret",
        "X-Forwarded-User": "mallory",
        "X-Forwarded-For": "10.1.2.3",
        "X-Real-IP": "10.1.2.3",
        "Forwarded": "for=10.1.2.3",
    }
    with TestClient(main.app) as client:
        response = client.get("/auth/trusted-header", headers=forged, follow_redirects=False)
    assert response.status_code == 403
    with db.connect() as conn:
        audit = conn.execute(
            "SELECT action, ip_address, metadata_json FROM audit_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert conn.execute("SELECT COUNT(*) FROM users WHERE username = 'mallory'").fetchone()[0] == 0
    assert audit["action"] == "trusted_header_login_rejected"
    assert "untrusted_source_ip" in audit["metadata_json"]
    assert audit["ip_address"] == "testclient"  # TestClient 的 TCP peer，不是偽造值


def test_login_rate_limit_is_not_reset_by_rotating_forwarding_headers(monkeypatch, tmp_path):
    """失敗桶只以帳號為鍵；每次換一個 X-Forwarded-For 也逃不出冷卻。"""
    monkeypatch.setenv("NOTEBOOKLM_AUTH_LOGIN_ACCOUNT_ATTEMPT_LIMIT", "3")
    main, db = _fresh_app(monkeypatch, tmp_path)
    _add_local_user(db, "alice", "alice-password")

    with TestClient(main.app) as client:
        statuses = [
            client.post(
                "/login",
                data={"username": "alice", "password": "wrong"},
                headers={"X-Forwarded-For": f"10.9.0.{index}", "X-Real-IP": f"10.9.0.{index}"},
            ).status_code
            for index in range(3)
        ]
        correct = client.post(
            "/login",
            data={"username": "alice", "password": "alice-password"},
            headers={"X-Forwarded-For": "10.9.0.99"},
            follow_redirects=False,
        )
    assert statuses == [400, 400, 429]
    assert correct.status_code == 429


# --- 多個 worker 行程共用同一個失敗計數 ----------------------------------------

_RATE_LIMIT_CHILD = """
import logging, os, pathlib, sys, time
logging.disable(logging.CRITICAL)
import app.main as main
from app.db import init_db
init_db()
root = pathlib.Path(sys.argv[1])
(root / f"ready-{os.getpid()}").touch()
deadline = time.time() + 60
while not (root / "go").exists():
    if time.time() > deadline:
        sys.exit("start signal never came")
    time.sleep(0.005)
for _ in range(int(sys.argv[2])):
    main._record_login_failure("alice")
"""


def test_login_failure_counter_is_shared_across_worker_processes(tmp_path):
    """四個獨立行程同時記失敗，一筆都不能遺失。

    這是多個 uvicorn worker 的實際形狀：各自的 Python 行程、各自的 SQLite 連線、
    同一個資料庫檔。門檻設得很高，讓計數一路累加而不會中途進入冷卻。
    """
    processes, per_process = 4, 40
    env = {
        **os.environ,
        "NOTEBOOKLM_DATA_DIR": str(tmp_path / "data"),
        "NOTEBOOKLM_SECRET": "multi-worker-secret",
        "NOTEBOOKLM_LOG_FILE": str(tmp_path / "app.log"),
        "NOTEBOOKLM_INLINE_WORKER": "0",
        "NOTEBOOKLM_AUTH_LOGIN_ACCOUNT_ATTEMPT_LIMIT": "100000",
    }
    repo_root = Path(__file__).resolve().parent.parent
    children = [
        subprocess.Popen(
            [sys.executable, "-c", _RATE_LIMIT_CHILD, str(tmp_path), str(per_process)],
            env=env,
            cwd=repo_root,
        )
        for _ in range(processes)
    ]
    try:
        deadline = time.time() + 60
        while len(list(tmp_path.glob("ready-*"))) < processes:
            assert time.time() < deadline, "worker 行程沒有在 60 秒內就緒"
            assert all(child.poll() is None for child in children), "worker 行程提早結束"
            time.sleep(0.05)
        (tmp_path / "go").touch()
        exit_codes = [child.wait(timeout=60) for child in children]
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()

    assert exit_codes == [0] * processes
    import sqlite3

    with sqlite3.connect(tmp_path / "data" / "app.sqlite3") as conn:
        rows = conn.execute("SELECT failure_count FROM login_rate_limits").fetchall()
    assert rows == [(processes * per_process,)]


# --- 未登入者送來的 urlencoded body 有上限 --------------------------------------


def test_anonymous_urlencoded_body_with_length_is_bounded_before_it_is_read(monkeypatch, tmp_path):
    """未登入的人送超過 `FORM_MAX_BYTES` 的表單，伺服器在讀 body 之前就以 413 拒絕。

    把合法的 CSRF token 放在 body 最後面：被接受（303）就證明中介層讀完了全部內容。
    剛好等於上限的表單仍然要能通過，證明門檻是 `FORM_MAX_BYTES` 而不是更小的值。
    """
    main, _db = _fresh_app(monkeypatch, tmp_path)
    assert main.FORM_MAX_BYTES == 512 * 1024
    with FastAPITestClient(main.app) as client:
        client.get("/login")
        token = client.cookies.get("csrf_token")
        tail = f"&csrf_token={token}".encode()

        def body_of(size: int) -> bytes:
            return b"pad=" + b"a" * (size - len(tail) - 4) + tail

        responses = {}
        for size in (main.FORM_MAX_BYTES, main.FORM_MAX_BYTES + 1):
            body = body_of(size)
            assert len(body) == size
            responses[size] = client.post(
                "/logout",
                content=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                follow_redirects=False,
            )
    assert responses[main.FORM_MAX_BYTES].status_code == 303
    assert responses[main.FORM_MAX_BYTES + 1].status_code == 413


def test_anonymous_chunked_urlencoded_body_is_refused(monkeypatch, tmp_path):
    """chunked 傳送沒有 Content-Length，大小無從事先檢查，所以表單一律要求它（411）。"""
    main, _db = _fresh_app(monkeypatch, tmp_path)

    def chunks():
        for _ in range(4):
            yield b"a" * (512 * 1024)

    with FastAPITestClient(main.app) as client:
        response = client.post(
            "/login",
            content=chunks(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
    assert response.status_code == 411


def test_non_form_bodies_are_never_read_even_with_a_valid_header_token(monkeypatch, tmp_path):
    """只有 urlencoded 與 multipart 要求 Content-Length，因為其他格式的 body 沒有人讀。

    CSRF cookie 不綁 session，未登入的人打開 /login 就拿得到合法的 header token，
    所以這裡用合法 token 送一個沒有長度的 text/plain body，確認中介層與路由的表單
    解析都沒有去讀它。哪天有路由開始讀其他格式，這個測試會變紅，提醒上限要跟著擴大。
    """
    from starlette.requests import Request as StarletteRequest

    main, _db = _fresh_app(monkeypatch, tmp_path)
    reads: list[str] = []
    original_stream = StarletteRequest.stream

    async def spy(self):
        reads.append(self.url.path)
        async for chunk in original_stream(self):
            yield chunk

    monkeypatch.setattr(StarletteRequest, "stream", spy)

    def chunks():
        for _ in range(4):
            yield b"a" * 1024

    with FastAPITestClient(main.app) as client:
        client.get("/login")
        token = client.cookies.get("csrf_token")
        response = client.post(
            "/login",
            content=chunks(),
            headers={"Content-Type": "text/plain", "X-CSRF-Token": token},
            follow_redirects=False,
        )
    assert response.status_code not in {411, 413}
    assert reads == []


# --- 強制改密的帳號能打到哪些路由 -----------------------------------------------

_PASSWORD_CHANGE_REACHABLE = {"GET /account", "POST /account/password"}


def test_must_change_password_account_reaches_nothing_but_the_account_page(monkeypatch, tmp_path):
    """SEC-1：帶 `must_change_password` 的管理員，每一條需登入的路由都被送回 /account。

    掃 app 的全部路由（含 include_router 掛上的），不是挑幾條。用管理員帳號，
    因為它是種子帳號的實際形狀，也是能打到最多路由的身分。
    """
    main, _db = _bootstrap_app(monkeypatch, tmp_path)
    routes = iter_app_routes(main.app)
    assert len(routes) > 80  # 確認列舉沒有漏掉 include_router

    reached: list[str] = []
    with TestClient(main.app) as client:
        _login(client)
        for method, template in routes:
            key = f"{method} {template}"
            if ROUTES.get(key) == PUBLIC or key in _PASSWORD_CHANGE_REACHABLE:
                continue
            path = re.sub(r"\{(\w+)\}", lambda match: "kind" if match.group(1) == "kind" else "1", template)
            response = (
                client.get(path, follow_redirects=False)
                if method == "GET"
                else client.post(path, data={}, follow_redirects=False)
            )
            if not (response.status_code == 303 and response.headers.get("location") == "/account"):
                reached.append(f"{key} -> {response.status_code}")
        assert client.get("/account", follow_redirects=False).status_code == 200
    assert reached == []


# --- 本機登入事件的紀錄 ---------------------------------------------------------


def test_local_login_events_are_logged_without_the_password(monkeypatch, tmp_path, caplog):
    """本機登入的成功與失敗都寫進 app log，而且不含密碼。"""
    caplog.set_level(logging.INFO, logger="app.main")
    main, db = _fresh_app(monkeypatch, tmp_path)
    _add_local_user(db, "alice", "Correct-Horse-SENTINEL")

    with TestClient(main.app) as client:
        client.post("/login", data={"username": "alice", "password": "Wrong-Battery-SENTINEL"})
        client.post(
            "/login",
            data={"username": "alice", "password": "Correct-Horse-SENTINEL"},
            follow_redirects=False,
        )

    messages = [record.getMessage() for record in caplog.records if record.name == "app.main"]
    assert any(message.startswith("login_failed ") for message in messages)
    assert any(message.startswith("login_succeeded ") for message in messages)
    joined = "\n".join(messages)
    assert "Wrong-Battery-SENTINEL" not in joined
    assert "Correct-Horse-SENTINEL" not in joined


# --- CSRF：沒帶、帶錯、帶別人的 token -------------------------------------------


def _unsafe_route_paths(main) -> list[str]:
    paths = []
    for method, template in iter_app_routes(main.app):
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            paths.append(re.sub(r"\{(\w+)\}", "1", template))
    return paths


def _paths_with_route_level_multipart_csrf(main) -> set[str]:
    """自己掛了 `verify_multipart_csrf` 的路由（路徑參數代入 1）。"""
    from fastapi.routing import APIRoute

    found: set[str] = set()

    def walk(routes, prefix: str) -> None:
        for route in routes:
            if isinstance(route, APIRoute):
                # 比對名稱而不是物件：`_fresh_app` 先 reload evals 再 reload main，
                # evals 手上的是前一版 main 的同名函式。
                if any(
                    getattr(dep.call, "__name__", "") == "verify_multipart_csrf"
                    for dep in route.dependant.dependencies
                ):
                    found.add(re.sub(r"\{(\w+)\}", "1", prefix + route.path))
            elif hasattr(route, "original_router"):
                nested = getattr(getattr(route, "include_context", None), "prefix", "") or ""
                walk(route.original_router.routes, prefix + nested)

    walk(main.app.routes, "")
    return found


def _raw_session(main, source: TestClient) -> FastAPITestClient:
    """只帶 cookie、不會自動補 CSRF token 的 client。"""
    raw = FastAPITestClient(main.app)
    raw.cookies.set("session", source.cookies.get("session"))
    raw.cookies.set("csrf_token", source.cookies.get("csrf_token"))
    return raw


def test_every_unsafe_route_rejects_missing_wrong_or_foreign_csrf_tokens(monkeypatch, tmp_path):
    """urlencoded 與 JSON（HTMX 帶標頭）兩種送法，三種壞 token，每一條會改狀態的路由。

    「別人的 token」是另一個瀏覽器拿到的合法簽章 token：它本身有效，但和這個
    瀏覽器的 cookie 不一樣，所以 double-submit 比對必須失敗。
    """
    main, db = _fresh_app(monkeypatch, tmp_path)
    _add_local_user(db, "alice", "alice-password")
    _add_local_user(db, "bob", "bob-password")
    alice = _signed_in_client(main, "alice", "alice-password")
    bob = _signed_in_client(main, "bob", "bob-password")
    try:
        foreign = bob.cookies.get("csrf_token")
        assert foreign and foreign != alice.cookies.get("csrf_token")
        variants = {
            "form_missing": {"data": {"x": "1"}},
            "form_wrong": {"data": {"x": "1", "csrf_token": "not-a-token"}},
            "form_foreign": {"data": {"x": "1", "csrf_token": foreign}},
            "header_wrong": {"data": {"x": "1"}, "headers": {"X-CSRF-Token": "not-a-token"}},
            "header_foreign": {"data": {"x": "1"}, "headers": {"X-CSRF-Token": foreign}},
            "json_missing": {"json": {"x": "1"}},
            "json_foreign": {"json": {"x": "1"}, "headers": {"X-CSRF-Token": foreign}},
        }
        accepted: list[str] = []
        raw = _raw_session(main, alice)
        paths = _unsafe_route_paths(main)
        assert len(paths) > 40
        for path in paths:
            for name, kwargs in variants.items():
                response = raw.post(path, follow_redirects=False, **kwargs)
                if response.status_code != 403:
                    accepted.append(f"{path} [{name}] -> {response.status_code}")
        assert accepted == []
        # 對照組：同一個 client 帶自己的 token 就能通過 CSRF 這一層。
        own = raw.post("/account/theme", data={"theme": "dark", "csrf_token": alice.cookies.get("csrf_token")}, follow_redirects=False)
        assert own.status_code != 403
    finally:
        alice.__exit__(None, None, None)
        bob.__exit__(None, None, None)


def test_upload_route_rejects_missing_wrong_or_foreign_multipart_tokens(monkeypatch, tmp_path):
    """唯一的上傳路由：multipart 的三種壞 token 都要被 `verify_multipart_csrf` 擋下。"""
    main, db = _fresh_app(monkeypatch, tmp_path)
    alice_id = _add_local_user(db, "alice", "alice-password")
    _add_local_user(db, "bob", "bob-password")
    with db.connect() as conn:
        notebook_id = conn.execute(
            "INSERT INTO notebooks (user_id, title) VALUES (?, 'nb')", (alice_id,)
        ).lastrowid
    alice = _signed_in_client(main, "alice", "alice-password")
    bob = _signed_in_client(main, "bob", "bob-password")
    try:
        raw = _raw_session(main, alice)
        foreign = bob.cookies.get("csrf_token")
        url = f"/notebooks/{notebook_id}/sources/upload"
        upload = {"files": ("a.txt", b"hello", "text/plain")}
        for kwargs in (
            {},
            {"data": {"csrf_token": "not-a-token"}},
            {"data": {"csrf_token": foreign}},
            {"headers": {"X-CSRF-Token": foreign}},
        ):
            response = raw.post(url, files=upload, follow_redirects=False, **kwargs)
            assert response.status_code == 403, kwargs
        with db.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0
    finally:
        alice.__exit__(None, None, None)
        bob.__exit__(None, None, None)


def test_multipart_body_does_not_bypass_csrf_on_non_upload_routes(monkeypatch, tmp_path):
    """把一般表單改用 multipart/form-data 送，沒帶 token 也必須被拒。

    受害者是已登入的管理員；請求內容是「建立一個管理員帳號」與「刪除一本
    notebook」。兩者都不應該發生。
    """
    monkeypatch.setenv("NOTEBOOKLM_SEED_DEMO_USERS", "0")
    main, db = _fresh_app(monkeypatch, tmp_path)
    admin = _settled_admin(main, tmp_path)
    try:
        with db.connect() as conn:
            admin_id = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
            notebook_id = conn.execute(
                "INSERT INTO notebooks (user_id, title) VALUES (?, 'keep me')", (admin_id,)
            ).lastrowid
        raw = _raw_session(main, admin)
        multipart_marker = {"_": ("x.txt", b"", "text/plain")}  # 只為了讓 body 變成 multipart
        create = raw.post(
            "/admin/users/new",
            data={"username": "mallory", "password": "mallory-password", "is_admin": "1"},
            files=multipart_marker,
            follow_redirects=False,
        )
        delete = raw.post(
            f"/notebooks/{notebook_id}/delete", files=multipart_marker, follow_redirects=False
        )
        with db.connect() as conn:
            mallory = conn.execute("SELECT is_admin FROM users WHERE username = 'mallory'").fetchone()
            notebooks = conn.execute(
                "SELECT COUNT(*) FROM notebooks WHERE id = ?", (notebook_id,)
            ).fetchone()[0]
    finally:
        admin.__exit__(None, None, None)
    assert (create.status_code, delete.status_code) == (403, 403)
    assert mallory is None
    assert notebooks == 1


def test_login_form_refuses_a_tokenless_multipart_post(monkeypatch, tmp_path):
    """登入 CSRF：完全沒有 cookie 的瀏覽器，被別的網站用 multipart 表單送去登入。

    這一條不需要受害者的 cookie，所以 SameSite 擋不住——任何網站都能讓訪客
    登入成攻擊者的帳號，之後上傳的文件就進了攻擊者的 notebook。
    """
    main, db = _fresh_app(monkeypatch, tmp_path)
    _add_local_user(db, "mallory", "mallory-password")
    with FastAPITestClient(main.app) as victim_browser:
        response = victim_browser.post(
            "/login",
            data={"username": "mallory", "password": "mallory-password"},
            files={"_": ("x.txt", b"", "text/plain")},
            follow_redirects=False,
        )
    assert response.status_code == 403
    assert "session" not in response.cookies


def test_multipart_is_admitted_exactly_on_routes_that_check_the_token_themselves(monkeypatch, tmp_path):
    """中介層的 multipart 放行清單由 `verify_multipart_csrf` 依賴推導，含 include_router 的模組。

    和測試這邊獨立走一遍路由表得到的結果比對：推導漏掉 evals 的兩條（例如又只掃
    `app.routes`，或用 `is` 比對依賴），或多放了任何一條，都會變紅。
    """
    main, _db = _fresh_app(monkeypatch, tmp_path)
    expected = _paths_with_route_level_multipart_csrf(main)
    assert {"/admin/evals/sets/1/run", "/admin/evals/runs/1/export/full"} <= expected
    assert "/notebooks/1/sources/upload" in expected

    derived = main.multipart_csrf_routes(main.app)
    concrete_posts = {
        re.sub(r"\{(\w+)\}", "1", template)
        for method, template in iter_app_routes(main.app)
        if method == "POST"
    }
    admitted = {
        path
        for path in concrete_posts
        if any(regex.match(path) and "POST" in methods for regex, methods in derived)
    }
    assert admitted == expected
    assert len(derived) == len(expected)


def test_every_unsafe_route_refuses_tokenless_multipart_at_the_csrf_layer(monkeypatch, tmp_path):
    """全路由掃描：未登入、沒帶 token 的 multipart 請求，應該和 urlencoded 一樣在 CSRF 層 403。

    用未登入的身分掃，請求不會真的執行任何動作：通過 CSRF 層的會被登入檢查擋成
    303，所以「不是 403」就代表 CSRF 這一層放行了。自己在路由層驗 token 的三條
    路由排除在外（未登入時登入檢查先擋，看不出 CSRF 層的行為）。
    """
    main, _db = _fresh_app(monkeypatch, tmp_path)
    self_checking = _paths_with_route_level_multipart_csrf(main)
    # 來源上傳、E2 domain-settings 四條、Eval 兩條；它們未登入時由登入檢查先擋
    assert len(self_checking) == 7
    bypassed: list[str] = []
    with FastAPITestClient(main.app) as client:
        client.get("/login")
        for path in _unsafe_route_paths(main):
            if path in self_checking:
                continue
            response = client.post(
                path, files={"_": ("x.txt", b"", "text/plain")}, follow_redirects=False
            )
            if response.status_code != 403:
                bypassed.append(f"{path} -> {response.status_code}")
    assert bypassed == []


# --- 公開路由：未登入時不洩漏資訊 -------------------------------------------------


def test_public_routes_reveal_nothing_to_an_anonymous_visitor(monkeypatch, tmp_path):
    """10 條公開路由，未登入時各自回什麼。

    `/healthz` 只給版本與 commit（文件寫明的欄位）；轉址只到登入頁或 notebook 列表
    （後者會再被登入檢查擋下）；正式密鑰下登入頁不印示範帳密；SSO 端點在功能
    關閉時是 404；登出不需要 session。
    """
    main, db = _fresh_app(monkeypatch, tmp_path)
    _add_local_user(db, "alice", "alice-password")
    with db.connect() as conn:
        conn.execute("INSERT INTO notebooks (user_id, title) VALUES (1, 'SECRET-NOTEBOOK-TITLE')")

    with TestClient(main.app) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert set(health.json()) == {"status", "version", "commit"}

        assert client.get("/", follow_redirects=False).headers["location"] == "/login"
        for legacy in ("/sources", "/chat"):
            redirect = client.get(legacy, follow_redirects=False)
            assert redirect.headers["location"] == "/notebooks"
            assert client.get("/notebooks", follow_redirects=False).headers["location"] == "/login"

        login_page = client.get("/login")
        assert login_page.status_code == 200
        for leaked in ("admin123", "user123", "alice", "SECRET-NOTEBOOK-TITLE"):
            assert leaked not in login_page.text

        failed = client.post("/login", data={"username": "alice", "password": "wrong"})
        unknown = client.post("/login", data={"username": "nobody", "password": "wrong"})
        assert failed.status_code == unknown.status_code == 400
        assert failed.text.replace("alice", "") == unknown.text.replace("nobody", "")

        for sso in ("/auth/trusted-header", "/auth/oidc/login", "/auth/oidc/callback"):
            assert client.get(sso, follow_redirects=False).status_code == 404

        logout = client.post("/logout", follow_redirects=False)
        assert logout.status_code == 303
        assert logout.headers["location"] == "/login"


# --- SSO 帳號的角色只來自 IdP／代理 -----------------------------------------------


def test_sso_user_cannot_raise_their_own_role(monkeypatch, tmp_path):
    """trusted-header 建立的一般使用者，在 app 內沒有任何途徑把自己變成管理員。"""
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ENABLED", "true")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_SECRET", "proxy-secret")
    monkeypatch.setenv("NOTEBOOKLM_AUTH_TRUSTED_HEADER_ADMIN_GROUPS", "rag-admins")
    main, db = _fresh_app(monkeypatch, tmp_path)
    proxy = {
        "X-NotebookLM-Auth-Secret": "proxy-secret",
        "X-Forwarded-User": "DOMAIN\\bob",
        "X-Forwarded-Groups": "staff",
    }
    with TestClient(main.app) as bob:
        assert bob.get("/auth/trusted-header", headers=proxy, follow_redirects=False).status_code == 303
        with db.connect() as conn:
            bob_id = conn.execute("SELECT user_id FROM external_identities").fetchone()[0]
        attempts = {
            f"/admin/users/{bob_id}/toggle-admin": {},
            "/admin/users/new": {"username": "bob-admin", "password": "bob-admin-pw", "is_admin": "1"},
            f"/admin/users/{bob_id}/reset-password": {"new_password": "local-password"},
            "/account/password": {
                "current_password": "x",
                "new_password": "local-password",
                "confirm_password": "local-password",
            },
        }
        for path, data in attempts.items():
            response = bob.post(path, data=data, follow_redirects=False)
            assert response.status_code in {400, 403}, (path, response.status_code)
        # 再登入一次、群組不變：角色維持一般使用者。
        assert bob.get("/auth/trusted-header", headers=proxy, follow_redirects=False).status_code == 303
        assert bob.get("/admin/users", follow_redirects=False).status_code == 403
    with db.connect() as conn:
        assert conn.execute("SELECT is_admin FROM users WHERE id = ?", (bob_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM users WHERE username = 'bob-admin'").fetchone()[0] == 0


# --- Session cookie ---------------------------------------------------------------


def test_session_cookie_lifetime_and_signature_are_enforced_at_the_route(monkeypatch, tmp_path):
    """Max-Age 等於設定的存續期；竄改過的 cookie 與另一個 secret 簽的 cookie 都被送回登入頁。"""
    import app.security as security

    main, db = _fresh_app(monkeypatch, tmp_path)
    alice_id = _add_local_user(db, "alice", "alice-password")
    client = _signed_in_client(main, "alice", "alice-password")
    try:
        issued = client.post(
            "/login", data={"username": "alice", "password": "alice-password"}, follow_redirects=False
        )
        cookie_header = _response_cookie_header(issued, "session")
        assert f"max-age={main.SESSION_MAX_AGE_SECONDS}" in cookie_header
        assert main.SESSION_MAX_AGE_SECONDS == 12 * 3600

        good = client.cookies.get("session")
        assert client.get("/notebooks", follow_redirects=False).status_code == 200
        forged_cookies = {
            "tampered": good[:-2] + ("AA" if not good.endswith("AA") else "BB"),
            "other_secret": security.sign_user_id(alice_id, "some-other-secret", 1),
            "other_user_id": security.sign_user_id(alice_id + 1000, "some-other-secret", 1),
        }
        for name, value in forged_cookies.items():
            probe = FastAPITestClient(main.app)
            probe.cookies.set("session", value)
            response = probe.get("/notebooks", follow_redirects=False)
            assert response.headers.get("location") == "/login", name
    finally:
        client.__exit__(None, None, None)
