"""Admin console routes: vector-index management, the audit log, and user
administration.

Extracted from ``app/main.py`` to keep the HTTP layer thin. These routes live on
an APIRouter that ``app/main.py`` mounts; route paths and behaviour are
unchanged.
"""

import json
import logging
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import feedback as feedback_lib
from . import i18n, index_migration
from .config import config
from .db import connect, loads
from .main import parse_utc, record_audit_event, render, require_admin
from .retrieval import VECTOR_FAILURE_ALERT_THRESHOLD, vector_health
from .security import hash_password
from .vector_store import clear_all_vectors, sync_from_sqlite
from .vector_store import index_status as vector_index_status

logger = logging.getLogger(__name__)

router = APIRouter()


def _admin_user_rows(conn) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT u.id,
               u.username,
               u.is_admin,
               u.created_at,
               COUNT(ei.id) AS external_identity_count,
               GROUP_CONCAT(DISTINCT ei.provider) AS external_providers
          FROM users u
          LEFT JOIN external_identities ei ON ei.user_id = u.id
         GROUP BY u.id, u.username, u.is_admin, u.created_at
         ORDER BY u.id ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def _auth_status(label: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"label": label, "ok": ok, "detail": detail}


def _is_local_auth_host(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "http" and (parsed.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}


def _secure_url_ok(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" or _is_local_auth_host(url)


def _auth_diagnostics() -> dict[str, Any]:
    auth = config.auth
    tr = i18n.t
    local_enabled = bool(auth.local_login_enabled)
    trusted_enabled = bool(auth.trusted_header_enabled)
    oidc_enabled = bool(auth.oidc_enabled)
    discovery_url = (auth.oidc_discovery_url or "").strip()
    issuer = (auth.oidc_issuer or "").strip().rstrip("/")
    effective_discovery_url = discovery_url or (f"{issuer}/.well-known/openid-configuration" if issuer else "")
    oidc_endpoint_urls = [url for url in [effective_discovery_url, issuer] if url]
    oidc_urls_secure = all(_secure_url_ok(url) for url in oidc_endpoint_urls) if oidc_endpoint_urls else False
    oidc_scopes = {scope.strip().lower() for scope in (auth.oidc_scopes or "").split() if scope.strip()}
    token_method_ok = (auth.oidc_token_auth_method or "").strip().lower() in {"client_secret_basic", "client_secret_post"}

    checks = [
        _auth_status(
            tr("auth_diag.login_methods"),
            local_enabled or trusted_enabled or oidc_enabled,
            tr("auth_diag.login_methods_ok") if local_enabled or trusted_enabled or oidc_enabled else tr("auth_diag.login_methods_bad"),
        ),
        _auth_status(
            tr("auth_diag.trusted_secret"),
            (not trusted_enabled) or bool(auth.trusted_header_secret),
            tr("auth_diag.trusted_secret_ok") if trusted_enabled and auth.trusted_header_secret else tr("auth_diag.trusted_secret_bad"),
        ),
        _auth_status(
            tr("auth_diag.trusted_subject"),
            (not trusted_enabled) or bool((auth.trusted_header_user_header or "").strip()),
            tr("auth_diag.trusted_subject_detail", header=(auth.trusted_header_user_header or "").strip() or tr("auth_diag.not_set")),
        ),
        _auth_status(
            tr("auth_diag.trusted_admin_groups"),
            (not trusted_enabled) or bool((auth.trusted_header_admin_groups or "").strip()),
            tr("auth_diag.admin_groups_ok") if auth.trusted_header_admin_groups else tr("auth_diag.trusted_admin_groups_bad"),
        ),
        _auth_status(
            tr("auth_diag.oidc_issuer"),
            (not oidc_enabled) or bool(effective_discovery_url),
            effective_discovery_url or tr("auth_diag.oidc_issuer_bad"),
        ),
        _auth_status(
            tr("auth_diag.oidc_transport"),
            (not oidc_enabled) or oidc_urls_secure,
            tr("auth_diag.oidc_transport_ok") if oidc_urls_secure else tr("auth_diag.oidc_transport_bad"),
        ),
        _auth_status(
            tr("auth_diag.oidc_credentials"),
            (not oidc_enabled) or (bool(auth.oidc_client_id) and bool(auth.oidc_client_secret)),
            tr("auth_diag.oidc_credentials_ok") if auth.oidc_client_id and auth.oidc_client_secret else tr("auth_diag.oidc_credentials_bad"),
        ),
        _auth_status(
            tr("auth_diag.oidc_scopes"),
            (not oidc_enabled) or ("openid" in oidc_scopes),
            auth.oidc_scopes or tr("auth_diag.not_set"),
        ),
        _auth_status(
            tr("auth_diag.oidc_token_method"),
            (not oidc_enabled) or token_method_ok,
            auth.oidc_token_auth_method or tr("auth_diag.not_set"),
        ),
        _auth_status(
            tr("auth_diag.oidc_admin_groups"),
            (not oidc_enabled) or bool((auth.oidc_admin_groups or "").strip()),
            tr("auth_diag.admin_groups_ok") if auth.oidc_admin_groups else tr("auth_diag.oidc_admin_groups_bad"),
        ),
    ]

    modes = [
        {"label": tr("auth_diag.mode_local"), "enabled": local_enabled, "detail": tr("auth_diag.mode_local_detail")},
        {
            "label": tr("auth_diag.mode_trusted"),
            "enabled": trusted_enabled,
            "detail": tr("auth_diag.mode_trusted_detail"),
        },
        {
            "label": tr("auth_diag.mode_oidc"),
            "enabled": oidc_enabled,
            "detail": tr("auth_diag.mode_oidc_detail"),
        },
    ]
    return {
        "modes": modes,
        "checks": checks,
        "trusted": {
            "provider": auth.trusted_header_provider,
            "subject_header": auth.trusted_header_user_header,
            "groups_header": auth.trusted_header_groups_header,
            "auto_provision": bool(auth.trusted_header_auto_provision),
        },
        "oidc": {
            "provider": auth.oidc_provider,
            "issuer": auth.oidc_issuer,
            "discovery_url": auth.oidc_discovery_url,
            "redirect_path": auth.oidc_redirect_path,
            "scopes": auth.oidc_scopes,
            "email_claim": auth.oidc_email_claim,
            "name_claim": auth.oidc_name_claim,
            "groups_claim": auth.oidc_groups_claim,
            "auto_provision": bool(auth.oidc_auto_provision),
            "allowed_algorithms": auth.oidc_allowed_algorithms,
        },
    }


# Largest id SQLite can bind; anything above raises OverflowError in the query.
SQLITE_MAX_INTEGER = 2**63 - 1


@router.get("/admin/index", response_class=HTMLResponse)
def admin_index(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    msg: str | None = None,
):
    """Render the Chroma index health page (admin only).

    ``msg`` is a small flash code passed via query string after a POST so we
    can show "Rebuilt" / "Cleared" without introducing a session-flash store.

    The page doubles as the O0 dimension-migration console, so it also carries
    a dry-run preview: the target width from the last `/settings` embedding
    test, what the migration would do to each source, and whether the ingest
    queue currently blocks it.
    """
    status = vector_index_status()
    return render(
        request,
        "admin_index.html",
        {"user": user, "status": status, "msg": msg or "", "migration": _migration_preview(),
         "vector_health": _vector_health_view()},
    )


def _vector_health_view() -> dict[str, Any]:
    """O3: the vector path's health, shaped for the index page.

    The fallback in `retrieve()` is good enough that a Chroma outage produces
    worse answers rather than errors, which is why two real incidents ran for
    two hours and two days unnoticed. The counters already existed; nothing
    displayed them. Note the scope this can and cannot claim: the counts are
    per-process and reset on restart, so with more than one uvicorn worker this
    page reports the worker that happened to serve it. That is a real limit and
    the page says so rather than implying deployment-wide coverage.
    """
    health = vector_health()
    failures = int(health.get("consecutive_failures") or 0)
    return {
        "consecutive_failures": failures,
        "degraded": failures > 0,
        "alerting": failures >= VECTOR_FAILURE_ALERT_THRESHOLD,
        "last_success_at": health.get("last_success_at"),
        "last_failure_at": health.get("last_failure_at"),
        "served_any": bool(health.get("last_success_at") or health.get("last_failure_at")),
    }


def _migration_preview() -> dict[str, Any]:
    """Everything the index page needs to describe a dimension migration.

    Read-only and cheap: no embedding endpoint is called, the target comes from
    the stored `/settings` diagnostic. Safe to compute on every page render.
    """
    target, reason = index_migration.target_dimension_from_diagnostics()
    preview: dict[str, Any] = {
        "target_dimension": target,
        "blocked_reason": reason,
        "queue": index_migration.ingest_queue_snapshot(),
        "lock": index_migration.migration_lock_state(),
        "stale_sources": index_migration.stale_source_count(),
        "plan": None,
    }
    if target is not None:
        plan = index_migration.classify_sources(target)
        preview["plan"] = plan.summary()
        preview["stale_filenames"] = [
            source.filename
            for source in plan.sources
            if source.source_id in set(plan.mark_stale_ids)
        ][:20]
    return preview


@router.post("/admin/index/migrate")
def admin_index_migrate(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    confirm: str = Form(""),
):
    """Run an embedding-dimension migration (admin only, O0 Phase C).

    Destructive and hard to undo, so it is gated three ways: the target width
    must come from a *successful* `/settings` embedding test, the operator must
    type the dimension back to confirm, and a running ingest job refuses the
    whole thing. The migration then takes a lock that pauses the ingest queue
    for its duration.
    """
    target, reason = index_migration.target_dimension_from_diagnostics()
    if target is None:
        return RedirectResponse(f"/admin/index?msg=migrate-blocked-{reason}", status_code=303)
    if confirm.strip() != str(target):
        return RedirectResponse("/admin/index?msg=migrate-confirm-mismatch", status_code=303)

    before = vector_index_status().get("dimension")
    try:
        result = index_migration.run_migration(target)
    except index_migration.MigrationBusy as exc:
        logger.warning("admin_index_migrate_busy admin_user_id=%s reason=%s", user["id"], exc)
        return RedirectResponse(f"/admin/index?msg=migrate-busy-{exc}", status_code=303)

    record_audit_event(
        request,
        user,
        "index_dimension_migrated",
        "vector_index",
        None,
        {
            "from_dimension": before,
            "to_dimension": target,
            "removed_vectors": result["removed_vectors"],
            "restored_vectors": result["restored_vectors"],
            "sources_recovered": result["recovered"],
            "sources_marked_stale": result["stale"],
        },
        "high",
    )
    logger.info(
        "admin_index_migrated admin_user_id=%s from=%s to=%s restored=%s stale=%s",
        user["id"], before, target, result["restored_vectors"], result["stale"],
    )
    return RedirectResponse(
        f"/admin/index?msg=migrated-{target}-{result['restored_vectors']}-{result['stale']}",
        status_code=303,
    )


@router.post("/admin/index/rebuild")
def admin_index_rebuild(request: Request, user: Annotated[dict, Depends(require_admin)]):
    """Run a full SQLite -> Chroma re-upsert (admin only)."""
    result = sync_from_sqlite(mode="full")
    record_audit_event(
        request,
        user,
        "index_rebuilt",
        "vector_index",
        None,
        {"upserted": result["upserted"], "deleted": result["deleted"]},
        "high",
    )
    logger.info("admin_index_rebuilt admin_user_id=%s upserted=%s deleted=%s", user["id"], result["upserted"], result["deleted"])
    return RedirectResponse(f"/admin/index?msg=rebuilt-{result['upserted']}", status_code=303)


@router.post("/admin/index/clear")
def admin_index_clear(request: Request, user: Annotated[dict, Depends(require_admin)]):
    """Delete every vector from the Chroma collection (admin only).

    SQLite data is untouched — a subsequent "Rebuild index" re-populates Chroma.
    """
    count = clear_all_vectors()
    record_audit_event(
        request,
        user,
        "index_cleared",
        "vector_index",
        None,
        {"deleted_vectors": count},
        "high",
    )
    logger.info("admin_index_cleared admin_user_id=%s deleted=%s", user["id"], count)
    return RedirectResponse(f"/admin/index?msg=cleared-{count}", status_code=303)


@router.get("/admin/feedback", response_class=HTMLResponse)
def admin_feedback(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    rating: str = "",
    reason: str = "",
    notebook_id: str = "",
    since: str = "",
    since_utc: str = "",
    limit: int = 0,
):
    """E3a: review answer feedback from every user.

    This page shows other users' questions and their free-text notes, so the
    read itself is audited — feedback is content a user actively submitted for
    review, not telemetry they never saw.
    """
    rating = rating.strip()
    reason = reason.strip()
    # A blank form field arrives as "", which an int parameter rejects with 422.
    try:
        notebook_filter = int(notebook_id) if notebook_id.strip() else 0
    except ValueError:
        notebook_filter = -1
    if not 0 <= notebook_filter <= SQLITE_MAX_INTEGER:
        raise HTTPException(status_code=400, detail=i18n.t("error.feedback_notebook_id_invalid"))
    since = since.strip()[:10]
    # U18: the table shows the viewer's dates, so the filter starts at the
    # viewer's midnight. app.js sends that instant; without it, compare in UTC.
    since_instant = parse_utc(since_utc.strip()) if since else None
    limit = limit or config.feedback.admin_page_limit
    limit = max(1, min(int(limit), config.feedback.admin_page_limit_max))
    with connect() as conn:
        entries = feedback_lib.admin_list(
            conn,
            rating=rating,
            reason=reason,
            notebook_id=notebook_filter or None,
            since=since_instant.strftime("%Y-%m-%d %H:%M:%S") if since_instant else since,
            limit=limit,
        )
        counts = feedback_lib.admin_counts(conn)
    record_audit_event(
        request,
        user,
        "answer_feedback_viewed",
        "feedback",
        None,
        {
            "returned": len(entries),
            "rating": rating,
            "reason": reason,
            "notebook_id": notebook_filter or None,
            "since": since,
        },
    )
    return render(
        request,
        "admin_feedback.html",
        {
            "user": user,
            "entries": entries,
            "counts": counts,
            "filters": {
                "rating": rating,
                "reason": reason,
                "notebook_id": notebook_filter or "",
                "since": since,
                "limit": limit,
            },
        },
    )


@router.get("/admin/audit", response_class=HTMLResponse)
def admin_audit(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    action: str = "",
    actor: str = "",
    target_type: str = "",
    sensitivity: str = "",
    limit: int = 100,
):
    """Admin-visible durable audit event viewer."""
    action = action.strip()[:120]
    actor = actor.strip()[:120]
    target_type = target_type.strip()[:80]
    sensitivity = sensitivity.strip()[:40]
    limit = max(1, min(int(limit), 300))
    where = []
    params: list[Any] = []
    if action:
        where.append("action LIKE ?")
        params.append(f"%{action}%")
    if actor:
        where.append("(actor_username LIKE ? OR CAST(actor_user_id AS TEXT) = ?)")
        params.extend((f"%{actor}%", actor))
    if target_type:
        where.append("target_type = ?")
        params.append(target_type)
    if sensitivity:
        where.append("sensitivity = ?")
        params.append(sensitivity)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    with connect() as conn:
        events = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT *
                FROM audit_events
                {where_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        ]
        actions = [row["action"] for row in conn.execute("SELECT DISTINCT action FROM audit_events ORDER BY action").fetchall()]
        target_types = [
            row["target_type"]
            for row in conn.execute("SELECT DISTINCT target_type FROM audit_events WHERE target_type != '' ORDER BY target_type").fetchall()
        ]
        sensitivities = [
            row["sensitivity"]
            for row in conn.execute("SELECT DISTINCT sensitivity FROM audit_events ORDER BY sensitivity").fetchall()
        ]
    for event in events:
        try:
            event["metadata"] = json.dumps(loads(event.get("metadata_json") or "{}"), ensure_ascii=False, indent=2)
        except Exception:
            event["metadata"] = "{}"
    return render(
        request,
        "admin_audit.html",
        {
            "user": user,
            "events": events,
            "filters": {
                "action": action,
                "actor": actor,
                "target_type": target_type,
                "sensitivity": sensitivity,
                "limit": limit,
            },
            "actions": actions,
            "target_types": target_types,
            "sensitivities": sensitivities,
        },
    )


@router.get("/admin/users", response_class=HTMLResponse)
def admin_users(request: Request, user: Annotated[dict, Depends(require_admin)]):
    """List all user accounts (admin only)."""
    with connect() as conn:
        rows = _admin_user_rows(conn)
    return render(request, "admin_users.html", {"user": user, "users": rows, "error": "", "saved": False})


@router.get("/admin/auth", response_class=HTMLResponse)
def admin_auth(request: Request, user: Annotated[dict, Depends(require_admin)]):
    """Show current authentication modes and static SSO configuration checks."""
    return render(request, "admin_auth.html", {"user": user, "diagnostics": _auth_diagnostics()})


@router.post("/admin/users/new")
def admin_create_user(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    username: str = Form(...),
    password: str = Form(...),
    is_admin: str = Form(""),
):
    """Create a new user account."""
    username = username.strip()
    error = ""
    if not username or len(username) > 64:
        error = "帳號長度須為 1–64 個字元。"
    elif len(password) < 6:
        error = "密碼至少需要 6 個字元。"
    created_id = None
    if not error:
        try:
            with connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, ?)",
                    (username, hash_password(password), 1 if is_admin else 0),
                )
                created_id = cursor.lastrowid
        except Exception:
            logger.exception(
                "user_create_failed admin_user_id=%s",
                user["id"],
            )
            error = i18n.t("admin_users.create_failed")
    with connect() as conn:
        rows = _admin_user_rows(conn)
    if error:
        return render(request, "admin_users.html", {"user": user, "users": rows, "error": error, "saved": False}, 400)
    record_audit_event(
        request,
        user,
        "user_created",
        "user",
        created_id,
        {"username": username, "is_admin": bool(is_admin)},
        "high",
    )
    logger.info("user_created admin_user_id=%s new_username=%s is_admin=%s", user["id"], username, bool(is_admin))
    return render(request, "admin_users.html", {"user": user, "users": rows, "error": "", "saved": True})


@router.post("/admin/users/{target_id}/reset-password")
def admin_reset_password(
    request: Request,
    target_id: int,
    user: Annotated[dict, Depends(require_admin)],
    new_password: str = Form(...),
):
    """Reset another user's password to a new value."""
    if len(new_password) < 6:
        raise HTTPException(status_code=400, detail=i18n.t("error.password_min_length"))
    with connect() as conn:
        target = conn.execute(
            """
            SELECT u.username, COUNT(ei.id) AS external_identity_count
              FROM users u
              LEFT JOIN external_identities ei ON ei.user_id = u.id
             WHERE u.id = ?
             GROUP BY u.id, u.username
            """,
            (target_id,),
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.user_not_found"))
        if target["external_identity_count"]:
            raise HTTPException(status_code=400, detail=i18n.t("auth.password_reset_sso_blocked"))
        # SEC-3: an admin reset must also end that user's live sessions —
        # resetting a compromised account's password is pointless if whoever is
        # already signed in stays signed in. Unlike a self-service change there
        # is no session to re-issue: the target is signed out everywhere.
        result = conn.execute(
            "UPDATE users SET password_hash = ?, password_version = password_version + 1"
            " WHERE id = ?",
            (hash_password(new_password), target_id),
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail=i18n.t("error.user_not_found"))
    record_audit_event(
        request,
        user,
        "user_password_reset",
        "user",
        target_id,
        {"target_username": target["username"], "sessions_revoked": True},
        "high",
    )
    # 誤報：命中的是欄位名 "password_reset"，值是兩個 user id。
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.info(
        "password_reset admin_user_id=%s target_user_id=%s sessions_revoked=all",
        user["id"], target_id,
    )
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/admin/users/{target_id}/toggle-admin")
def admin_toggle_admin(
    request: Request,
    target_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    """Flip the is_admin flag for another user. Refuses to demote the last admin."""
    if target_id == user["id"]:
        raise HTTPException(status_code=400, detail=i18n.t("error.cannot_change_own_admin"))
    with connect() as conn:
        target = conn.execute(
            """
            SELECT u.username, u.is_admin, COUNT(ei.id) AS external_identity_count
              FROM users u
              LEFT JOIN external_identities ei ON ei.user_id = u.id
             WHERE u.id = ?
             GROUP BY u.id, u.username, u.is_admin
            """,
            (target_id,),
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.user_not_found"))
        if target["external_identity_count"]:
            raise HTTPException(status_code=400, detail=i18n.t("auth.sso_role_managed"))
        new_flag = 0 if target["is_admin"] else 1
        if new_flag == 0:
            other_admins = conn.execute(
                "SELECT COUNT(*) c FROM users WHERE is_admin = 1 AND id != ?",
                (target_id,),
            ).fetchone()["c"]
            if other_admins == 0:
                raise HTTPException(status_code=400, detail=i18n.t("error.last_admin_required"))
        conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (new_flag, target_id))
    record_audit_event(
        request,
        user,
        "user_admin_toggled",
        "user",
        target_id,
        {"target_username": target["username"], "new_is_admin": bool(new_flag)},
        "high",
    )
    logger.info("admin_toggled admin_user_id=%s target_user_id=%s new_is_admin=%s", user["id"], target_id, new_flag)
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/admin/users/{target_id}/delete")
def admin_delete_user(
    request: Request,
    target_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    """Delete a user account (cascades notebooks/sources/conversations/notes/chunks)."""
    if target_id == user["id"]:
        raise HTTPException(status_code=400, detail=i18n.t("error.cannot_delete_self"))
    with connect() as conn:
        target = conn.execute("SELECT username, is_admin FROM users WHERE id = ?", (target_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.user_not_found"))
        if target["is_admin"]:
            other_admins = conn.execute(
                "SELECT COUNT(*) c FROM users WHERE is_admin = 1 AND id != ?",
                (target_id,),
            ).fetchone()["c"]
            if other_admins == 0:
                raise HTTPException(status_code=400, detail=i18n.t("error.last_admin_required"))
        conn.execute("DELETE FROM users WHERE id = ?", (target_id,))
    record_audit_event(
        request,
        user,
        "user_deleted",
        "user",
        target_id,
        {"target_username": target["username"], "was_admin": bool(target["is_admin"])},
        "high",
    )
    logger.info("user_deleted admin_user_id=%s target_user_id=%s", user["id"], target_id)
    return RedirectResponse("/admin/users", status_code=303)
