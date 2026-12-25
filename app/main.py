import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import inspect
import logging
import math
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
import time
import uuid
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Mount, Route, compile_path
from itsdangerous import BadSignature, URLSafeSerializer
from jinja2 import pass_context
from markupsafe import Markup, escape
from joserfc import jwk, jwt
from joserfc.errors import JoseError

from .config import config
from .db import UPLOAD_DIR, connect, dumps, init_db, load_llm_settings, loads
from .domain_policy import (
    DomainPolicyValidationError,
    create_domain_hint,
    delete_domain_hint,
    domain_config_summary,
    limits as domain_policy_limits,
    load_domain_config,
    match_domain_hints,
    matched_answer_notes,
    save_domain_config,
    snapshot_domain_config,
    spreadsheet_answer_guard,
    update_domain_hint,
)
from . import feedback as feedback_lib
from .governance import CITATION_MARKER_RE, record_ai_safety_events
from .ingest import supported, upload_limit_for
from .jobs import enqueue_source
from .worker import run_worker_loop
from . import i18n
import httpx

from .llm import ARTIFACT_PROMPTS, FOLLOWUPS_CACHE_VERSION, close_http_client, compare_sources, comparison_source_items, generate_answer_result, generate_answer_stream, generate_artifact, generate_briefing, generate_starter_questions, minutes_declines_meeting, select_minutes_chunks, set_http_client, spread_sample, stream_meeting_minutes, suggest_followup_questions, translate_summary
# Used by main itself (chat/ask flow, lifespan, message rendering):
from .retrieval import (
    active_low_confidence_threshold,
    citation_payload,
    load_active_retrieval_profile,
    message_with_citations,
    retrieve,
)
# Re-exported only so the test suite can reach them as ``app.main.<name>`` (the
# retrieval engine now lives in app/retrieval.py); not used by main itself.
from .retrieval import (  # noqa: F401
    FINAL_CHUNK_COUNT,
    RETRIEVAL_PARAM_DEFAULTS,
    active_retrieval_params,
    current_retrieval_profile_params,
    diversify_candidates,
    fetch_candidate_rows,
    keyword_score,
    merge_candidates,
)
from .security import (
    DUMMY_PASSWORD_HASH,
    INSECURE_DEV_SECRET,
    get_app_secret,
    hash_password,
    new_csrf_token,
    sign_user_id,
    unsign_user_id,
    valid_csrf_token,
    verify_password,
)
from .version import app_version, build_label, git_revision
from .vector_store import delete_source as delete_source_vectors
from .vector_store import sync_from_sqlite


BASE_DIR = Path(__file__).resolve().parent
SECRET = get_app_secret()
LOG_LEVEL = os.environ.get("NOTEBOOKLM_LOG_LEVEL", "INFO").upper()
LOG_FILE = Path(os.environ.get("NOTEBOOKLM_LOG_FILE", BASE_DIR.parent / "logs" / "app.log"))
LOG_MAX_BYTES = int(os.environ.get("NOTEBOOKLM_LOG_MAX_BYTES", str(5 * 1024 * 1024)))
LOG_BACKUP_COUNT = int(os.environ.get("NOTEBOOKLM_LOG_BACKUP_COUNT", "5"))
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
# Run the ingest worker inside the web process (P1-1). On by default so a lone
# `uvicorn app.main:app` ingests as before; set to 0 in deployments that run a
# dedicated `python -m app.worker` to keep ingest off the web process.
INLINE_WORKER = os.environ.get("NOTEBOOKLM_INLINE_WORKER", "1").strip().lower() in {"1", "true", "yes", "on"}
CSRF_COOKIE_NAME = "csrf_token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER_NAME = "x-csrf-token"
CSRF_COOKIE_MAX_AGE = 60 * 60 * 24 * 7
CSRF_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# SEC-2 outer bound on a single request body, checked from Content-Length before
# anything is read. Derived from the per-file cap so the two can never drift:
# a full batch of maximum-size files, plus 1 MB of multipart framing and the
# other form fields. Requests over this are refused with 413 without touching
# the body — a reverse proxy should carry the same limit, but the app must not
# depend on one being there.
MAX_REQUEST_BYTES = (
    config.runtime.upload_max_file_bytes * config.runtime.upload_batch_limit + 1_000_000
)
# Bound on an urlencoded form body (config.runtime.form_max_bytes). Enforced from
# Content-Length before the CSRF token is looked for, whichever place the token
# comes from: the CSRF cookie is not tied to a session — anyone can get one by
# opening /login — so a valid header token says nothing about who is sending
# the body, and FastAPI's form parsing would otherwise read all of it.
FORM_MAX_BYTES = config.runtime.form_max_bytes
# The two body types this app parses as forms. An unsafe request of either kind
# must declare its length; nothing reads the body of any other content type.
FORM_CONTENT_TYPES = frozenset({"application/x-www-form-urlencoded", "multipart/form-data"})
# Form-parsing limits for the routes that accept multipart (B: the starlette
# defaults allow 1000 files and 1000 fields, each field buffered in memory up to
# 1 MB). The text-only ones never take a file; browsers send them urlencoded.
TEXT_FORM_LIMITS = {"max_files": 0}
# E2's text-only mutation surfaces need a much smaller independent bound than
# uploads. Requiring Content-Length closes the chunked-transfer path that could
# otherwise make Form parsing consume an unbounded body before field validation.
E2_FORM_MAX_BYTES = 64 * 1024
E2_FORM_PATH_PATTERNS = (
    re.compile(r"^/notebooks/\d+/domain-settings(?:/hints(?:/\d+/(?:edit|delete))?)?$"),
    re.compile(r"^/admin/evals/sets/\d+/run$"),
    re.compile(r"^/admin/evals/runs/\d+/export/full$"),
)
OIDC_STATE_COOKIE_NAME = "oidc_state"
OIDC_STATE_COOKIE_MAX_AGE = 10 * 60
OIDC_HTTP_TIMEOUT = 10.0


def configure_logging() -> None:
    """Configure console and rotating file logging for the application."""
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    formatter = logging.Formatter(LOG_FORMAT)
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not any(getattr(handler, "_notebooklm_console", False) for handler in root_logger.handlers):
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.setLevel(level)
        console_handler._notebooklm_console = True
        root_logger.addHandler(console_handler)

    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_file = LOG_FILE.resolve()
    if not any(getattr(handler, "_notebooklm_log_file", None) == log_file for handler in root_logger.handlers):
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.setLevel(level)
        file_handler._notebooklm_log_file = log_file
        root_logger.addHandler(file_handler)


configure_logging()
logger = logging.getLogger(__name__)


def _iter_api_routes(application) -> list[tuple[str, APIRoute]]:
    """Every ``APIRoute`` of the app as ``(full path, route)``, routers included.

    FastAPI keeps an ``include_router`` mount as a lazy wrapper node in
    ``app.routes`` rather than flattening it, so a plain loop over
    ``app.routes`` silently skips the admin, evals and settings modules. This
    walks into those wrappers. A node it does not recognise is an error rather
    than a skip: both callers are security checks, and a FastAPI upgrade that
    changes the node shape must fail loudly instead of shrinking what they see.
    """
    found: list[tuple[str, APIRoute]] = []

    def walk(routes, prefix: str) -> None:
        for route in routes:
            if isinstance(route, APIRoute):
                found.append((prefix + route.path, route))
            elif hasattr(route, "original_router"):
                nested = getattr(getattr(route, "include_context", None), "prefix", "") or ""
                walk(route.original_router.routes, prefix + nested)
            elif isinstance(route, (Mount, Route)):
                # Static files, and plain Starlette routes with no dependencies.
                continue
            else:
                raise RuntimeError(f"unrecognised route node while checking CSRF coverage: {route!r}")

    walk(application.routes, "")
    return found


def _is_multipart_csrf_check(call) -> bool:
    """Whether a dependency callable is ``verify_multipart_csrf``.

    Compared by module and qualified name, not identity: a module that imported
    the function keeps its own reference, so after ``app.main`` is reloaded (the
    test suite rebuilds the app that way) ``is`` would miss the evals routes.
    """
    return (
        getattr(call, "__module__", None) == __name__
        and getattr(call, "__qualname__", None) == "verify_multipart_csrf"
    )


def _route_checks_multipart_csrf(route: APIRoute) -> bool:
    return any(_is_multipart_csrf_check(dep.call) for dep in route.dependant.dependencies)


def multipart_csrf_routes(application) -> tuple[tuple[re.Pattern, frozenset[str]], ...]:
    """The routes that may receive a multipart body: those validating CSRF themselves.

    Derived from the ``verify_multipart_csrf`` dependency instead of a hand-kept
    list, so adding an upload route needs nothing but the dependency the startup
    check below already insists on. The CSRF middleware refuses multipart for
    every other route before any body is read.
    """
    allowed = []
    for full_path, route in _iter_api_routes(application):
        if _route_checks_multipart_csrf(route):
            path_regex, _format, _convertors = compile_path(full_path)
            allowed.append((path_regex, frozenset(route.methods or ())))
    return tuple(allowed)


def assert_multipart_routes_check_csrf(application) -> None:
    """Fail startup if an upload route does not validate CSRF itself.

    The CSRF middleware never reads multipart bodies; it lets multipart through
    only to routes that depend on ``verify_multipart_csrf`` (see
    ``multipart_csrf_routes``) and refuses it everywhere else. An upload route
    that forgot the dependency would therefore not be *unprotected* — it would
    just reject every upload — but that is still a mistake worth catching at
    boot rather than in front of a user.

    A route counts as an upload route when it declares an ``UploadFile``
    parameter; it counts as protected when it depends on ``verify_multipart_csrf``.
    Routes mounted through ``include_router`` are checked too.
    """
    offenders: list[str] = []
    for full_path, route in _iter_api_routes(application):
        try:
            hints = inspect.signature(route.endpoint).parameters
        except (TypeError, ValueError):
            continue
        takes_upload = any(
            UploadFile in (getattr(p.annotation, "__args__", ()) or (p.annotation,))
            for p in hints.values()
        )
        if takes_upload and not _route_checks_multipart_csrf(route):
            offenders.append(f"{full_path} ({route.endpoint.__name__})")
    if offenders:
        raise RuntimeError(
            "multipart route(s) missing the verify_multipart_csrf dependency, so they "
            f"would accept cross-site uploads: {', '.join(offenders)}"
        )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialise shared resources on startup and tear them down on shutdown.

    Replaces the deprecated @app.on_event hooks with the modern lifespan
    context manager (FastAPI 0.93+).
    """
    init_db()
    assert_multipart_routes_check_csrf(_app)
    load_active_retrieval_profile()
    set_http_client(httpx.AsyncClient(timeout=None))
    sync_from_sqlite()
    # Inline ingest worker (P1-1): on by default so a single `uvicorn app.main:app`
    # keeps draining the ingest queue like before. Production sets
    # NOTEBOOKLM_INLINE_WORKER=0 and runs a dedicated `python -m app.worker`
    # process so PDF extraction/embedding stays off the web process.
    worker_task: asyncio.Task | None = None
    worker_stop: asyncio.Event | None = None
    if INLINE_WORKER:
        worker_stop = asyncio.Event()
        worker_task = asyncio.create_task(run_worker_loop(stop_event=worker_stop))
    logger.info(
        "app_started version=%s log_level=%s log_file=%s data_dir=%s inline_worker=%s "
        "session_max_age_h=%s",
        build_label(), LOG_LEVEL, LOG_FILE, os.environ.get("NOTEBOOKLM_DATA_DIR", "data"), INLINE_WORKER,
        config.auth.session_max_age_hours,
    )
    try:
        yield
    finally:
        if worker_task is not None and worker_stop is not None:
            worker_stop.set()
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass
        await close_http_client()
        logger.info("app_stopped")


# FastAPI's stock /docs, /redoc and /openapi.json are disabled: unauthenticated
# they list every route (incl. /admin/*, /settings*) with parameter names, and
# Swagger UI / ReDoc load assets from a public CDN. Nothing in the app uses them.
# See docs/SECURITY.md "Hardening status" for the restart condition.
app = FastAPI(
    title="NotebookLM-like RAG POC",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

# Human-readable (zh-Hant) labels for the source lifecycle status pill, shared
# by the left source list and the preview header so the two never drift.
templates.env.globals["source_status_labels"] = {
    "uploaded": "已上傳",
    "processing": "處理中",
    "indexed": "已索引",
    "failed": "失敗",
    # O0: the file is fine, its vectors are just at the wrong embedding
    # dimension. Kept distinct from 失敗 so an admin doesn't go hunting for a
    # broken upload — the fix is Reindex, not re-upload.
    "stale_embedding": "需重新索引",
}

# i18n (Phase 0): `t()` resolves UI copy from the message catalog; `i18n_js()`
# feeds window.I18N in base.html so app.js shares the same source of truth.
templates.env.globals["t"] = i18n.t
templates.env.globals["i18n_js"] = i18n.js_messages
# Build identifier surfaced in the page footer (and error page), so a user's
# screenshot ties back to an exact build. See app/version.py.
templates.env.globals["build_label"] = build_label
# Localised display for the audit sensitivity classification (raw value kept).
templates.env.globals["audit_sensitivity_labels"] = i18n.SENSITIVITY_LABELS
# Localised display for the eval run lifecycle status (raw value kept).
templates.env.globals["run_status_labels"] = i18n.RUN_STATUS_LABELS
# Localised display for per-question eval result status (raw value kept).
templates.env.globals["eval_result_status_labels"] = i18n.EVAL_RESULT_STATUS_LABELS
# E1e-2: localised display for per-question answer outcome (raw value kept).
templates.env.globals["eval_answer_outcome_labels"] = i18n.EVAL_ANSWER_OUTCOME_LABELS

# U16 Phase 2 — outputs-shelf entry types, in the order the shelf's filter row
# shows them. 'pinned' comes from the chat pin action and 'note' is a plain
# saved/edited entry; the rest map 1:1 to the Studio tool that produced the
# entry, so a new tool = one more member here plus its `note.kind_*` label.
# Persisted in `notes.kind` (see app/db.py) and validated on write.
NOTE_KINDS = (
    "pinned",
    "note",
    "compare",
    "minutes",
    "study_guide",
    "faq",
    "timeline",
    "translate",
)
# Kinds a save-to-shelf request may set. Pinning has its own route, so a client
# cannot forge a "pinned" badge on an arbitrary saved artifact.
SAVABLE_NOTE_KINDS = tuple(k for k in NOTE_KINDS if k != "pinned")
# Exposed as a global (like the other label/order maps above) so every render
# site of _notes_section.html gets the canonical order without threading it
# through five call sites.
templates.env.globals["note_kind_order"] = NOTE_KINDS
# E3a feedback vocabulary. Registered as globals so the fragment and the admin
# page read the same lists from `app/feedback.py` instead of each template
# spelling the values out — the writer/reader drift AGENTS.md warns about.
templates.env.globals["feedback_ratings"] = feedback_lib.RATINGS
templates.env.globals["feedback_reasons"] = feedback_lib.REASONS
templates.env.globals["feedback_rating_label_keys"] = feedback_lib.RATING_LABEL_KEYS
templates.env.globals["feedback_reason_label_keys"] = feedback_lib.REASON_LABEL_KEYS
# O5a: the fallback the embedding diagnostics card names when no probe has run
# for the current connection. A global because both render sites of
# _settings_diag_embedding.html need it and neither should have to thread it.
templates.env.globals["embedding_token_budget"] = config.diagnostics.embedding_token_budget
templates.env.globals["feedback_other_max_chars"] = config.feedback.other_reason_max_chars
# The note editor's maxlength, derived from the urlencoded body cap so the
# browser stops the user before the server would answer 413 (which HTMX would
# not display). A CJK character urlencodes to 9 bytes (3 UTF-8 bytes, each
# "%XX") — the worst case per character `maxlength` counts — and the same form
# also carries the title (≤ 80 characters), the CSRF token and the field names,
# which NOTE_FORM_OTHER_FIELDS_BYTES reserves room for.
NOTE_FORM_OTHER_FIELDS_BYTES = 4096
NOTE_CONTENT_MAX_CHARS = (FORM_MAX_BYTES - NOTE_FORM_OTHER_FIELDS_BYTES) // 9
templates.env.globals["note_content_max_chars"] = NOTE_CONTENT_MAX_CHARS


def csrf_token_for_request(request: Request) -> str:
    """Return the signed CSRF token for this request, creating one if needed."""
    token = getattr(request.state, "csrf_token", None)
    if token:
        return token
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    token = cookie_token if valid_csrf_token(cookie_token, SECRET) else new_csrf_token(SECRET)
    request.state.csrf_token = token
    return token


@pass_context
def csrf_input(context) -> Markup:
    """Render the hidden CSRF field used by non-JavaScript form submits."""
    request = context.get("request")
    token = csrf_token_for_request(request) if request is not None else ""
    return Markup(
        f'<input type="hidden" name="{CSRF_FORM_FIELD}" value="{escape(token)}">'
    )


templates.env.globals["csrf_input"] = csrf_input


def _csrf_response_token(request: Request) -> str:
    """Return the token that should be persisted to the CSRF cookie."""
    return csrf_token_for_request(request)


def _set_csrf_cookie(request: Request, response: Response) -> None:
    response.set_cookie(
        CSRF_COOKIE_NAME,
        _csrf_response_token(request),
        max_age=CSRF_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )


def _request_content_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _is_e2_bounded_form_path(path: str) -> bool:
    return any(pattern.fullmatch(path) for pattern in E2_FORM_PATH_PATTERNS)


def csrf_token_matches(request: Request, submitted: str | None) -> bool:
    """Double-submit check: the submitted token must equal the signed cookie."""
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    return bool(
        valid_csrf_token(cookie_token, SECRET)
        and submitted is not None
        and hmac.compare_digest(cookie_token, submitted)
    )


async def _submitted_csrf_token(request: Request) -> str | None:
    token = request.headers.get(CSRF_HEADER_NAME)
    if token:
        return token
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "application/x-www-form-urlencoded":
        body = await request.body()
        values = parse_qs(body.decode("utf-8", errors="ignore"), keep_blank_values=True)
        token_values = values.get(CSRF_FORM_FIELD)
        return token_values[0] if token_values else None
    return None


def verify_multipart_csrf(request: Request, csrf_token: str = Form(default="")) -> None:
    """CSRF check for multipart routes, run from the route's own parsed form.

    The middleware below deliberately does **not** read multipart bodies, so a
    file-upload route must validate the token itself. Declaring this dependency
    is what makes that happen, and it is also what admits multipart at all:
    the middleware derives the list of routes that may receive a multipart body
    from this dependency (``multipart_csrf_routes``) and refuses multipart on
    every other route with 403 before any body is read. Before letting one
    through it also requires a ``Content-Length`` and a signed-in session, so an
    anonymous caller cannot make the server parse a multipart body.

    Accepts the token from either the ``X-CSRF-Token`` header (HTMX and other
    scripted callers) or the hidden form field (a plain browser form submit,
    which cannot set headers) — the same two sources the middleware honours for
    every other content type. Either way it must still equal the signed cookie,
    so the double-submit guarantee is unchanged.
    """
    submitted = request.headers.get(CSRF_HEADER_NAME) or csrf_token
    if not csrf_token_matches(request, submitted):
        logger.warning("csrf_rejected method=%s path=%s kind=multipart", request.method, request.url.path)
        raise HTTPException(status_code=403, detail=i18n.t("error.csrf_invalid"))


def _accepts_multipart(request: Request) -> bool:
    """Whether this request's route validates CSRF from its own multipart form."""
    allowed = getattr(request.app.state, "multipart_csrf_routes", None)
    if allowed is None:
        allowed = multipart_csrf_routes(request.app)
        request.app.state.multipart_csrf_routes = allowed
    path = request.scope.get("path", "")
    method = request.method.upper()
    return any(regex.match(path) and method in methods for regex, methods in allowed)


@app.middleware("http")
async def csrf_protection(request: Request, call_next):
    """Reject unsafe requests unless they carry the page's signed CSRF token.

    Body size first, then the token, and nothing is read before the size check:

    - A form body (urlencoded or multipart) must declare ``Content-Length``,
      or the request is refused with 411. That is what makes the caps below
      real: a chunked body has no length to check, and form parsing would
      read all of it.
    - Caps are checked from ``Content-Length`` before any body is touched:
      E2's text-only forms (64 KiB), urlencoded forms (``FORM_MAX_BYTES``),
      and the overall request bound (``MAX_REQUEST_BYTES``, sized for a full
      upload batch).
    - **Multipart bodies are never read here.** Reading one to find the token
      would materialise the whole upload in memory (SEC-2). Multipart is let
      through only to routes that validate the token from their own parsed
      form (``verify_multipart_csrf``), and only for a signed-in session — the
      route's form is parsed before its ``require_login`` dependency runs, so
      the session has to be checked here. Every other route refuses
      multipart with 403.
    - Urlencoded bodies are read for the token only once the size check passed.
    """
    if request.method.upper() in CSRF_UNSAFE_METHODS:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        content_length = _request_content_length(request)
        if _is_e2_bounded_form_path(request.url.path):
            if content_length is None:
                logger.warning(
                    "request_length_required method=%s path=%s",
                    request.method,
                    request.url.path,
                )
                return HTMLResponse(i18n.t("error.request_length_required"), status_code=411)
            if content_length < 0 or content_length > E2_FORM_MAX_BYTES:
                logger.warning(
                    "request_too_large method=%s path=%s content_length=%s limit=%s",
                    request.method,
                    request.url.path,
                    content_length,
                    E2_FORM_MAX_BYTES,
                )
                return HTMLResponse(i18n.t("error.domain_request_too_large"), status_code=413)
        if content_type in FORM_CONTENT_TYPES and (content_length is None or content_length < 0):
            logger.warning(
                "request_length_required method=%s path=%s content_type=%s",
                request.method, request.url.path, content_type,
            )
            return HTMLResponse(i18n.t("error.request_length_required"), status_code=411)
        if (
            content_type == "application/x-www-form-urlencoded"
            and content_length is not None
            and content_length > FORM_MAX_BYTES
        ):
            logger.warning(
                "request_too_large method=%s path=%s content_length=%s limit=%s",
                request.method, request.url.path, content_length, FORM_MAX_BYTES,
            )
            return HTMLResponse(i18n.t("error.form_too_large"), status_code=413)
        if content_length is not None and content_length > MAX_REQUEST_BYTES:
            logger.warning(
                "request_too_large method=%s path=%s content_length=%s limit=%s",
                request.method, request.url.path, content_length, MAX_REQUEST_BYTES,
            )
            return HTMLResponse(i18n.t("upload.request_too_large"), status_code=413)

        if content_type == "multipart/form-data":
            if not _accepts_multipart(request):
                logger.warning(
                    "csrf_rejected method=%s path=%s kind=multipart_not_accepted",
                    request.method, request.url.path,
                )
                return HTMLResponse("CSRF token invalid", status_code=403)
            try:
                # The same gate the route applies (session + forced password
                # change), run before FastAPI parses the form. In the threadpool
                # because it queries SQLite.
                await run_in_threadpool(require_login, request)
            except HTTPException as exc:
                return Response(status_code=exc.status_code, headers=exc.headers)
            # The token itself is checked by the route (verify_multipart_csrf).
            # Keep the request rendering with a valid token so the follow-up
            # page has one.
            csrf_token_for_request(request)
        else:
            submitted_token = await _submitted_csrf_token(request)
            if not csrf_token_matches(request, submitted_token):
                logger.warning("csrf_rejected method=%s path=%s", request.method, request.url.path)
                return HTMLResponse("CSRF token invalid", status_code=403)
            request.state.csrf_token = request.cookies.get(CSRF_COOKIE_NAME)
    else:
        csrf_token_for_request(request)

    response = await call_next(request)
    _set_csrf_cookie(request, response)
    return response


# Second layer behind the Markdown sanitizer in app.js (docs/SECURITY.md ->
# "Rendering LLM output"): stop rendered LLM output from making the browser fetch
# from anywhere but this app, which is how an injected instruction would carry
# notebook content out without anyone clicking. Every directive is one this app's
# own pages were checked against, which is why some are deliberately absent:
#   - no `script-src` / `default-src`: base.html has inline <script>, templates use
#     inline handlers, and Alpine's standard build needs eval;
#   - no `form-action`: browsers apply it to the redirect after a form submit, and
#     the OIDC and trusted-header login buttons are forms that redirect to the IdP;
#   - no `frame-ancestors`: clickjacking policy, not this concern, and changing it
#     could break a deployment that embeds the app.
# `style-src` keeps 'unsafe-inline' (templates use style=, HTMX injects <style>);
# what it adds is that no stylesheet or @import can come from another origin.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "img-src 'self' data:",
        "style-src 'self' 'unsafe-inline'",
        "font-src 'self' data:",
        "media-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
    )
)
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    # `same-origin`, not `no-referrer`: the latter also turns a POST's Origin
    # header into `null`, which nothing here needs to risk.
    "Referrer-Policy": "same-origin",
    # A link's host can itself carry data (`<secret>.attacker.example`); keep the
    # browser from resolving hosts of links nobody clicked.
    "X-DNS-Prefetch-Control": "off",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Attach SECURITY_HEADERS to every response, including CSRF/size rejections.

    Registered after ``csrf_protection`` so it wraps it: that middleware returns
    its 403/411/413 responses directly, and those pages render too.
    """
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


@app.middleware("http")
async def request_logger(request: Request, call_next):
    """Log each HTTP request with status and elapsed time."""
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.exception(
            "request_failed method=%s path=%s elapsed_ms=%.1f",
            request.method,
            request.url.path,
            elapsed_ms,
        )
        raise
    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "request_completed method=%s path=%s status=%s elapsed_ms=%.1f",
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
    )
    return response


def current_user(request: Request) -> dict:
    """Resolve the currently signed-in user from the session cookie.

    Three things have to hold, not one: the token must be validly signed, it must
    not be older than the configured lifetime (both enforced by
    ``unsign_user_id``), and the ``password_version`` it was issued under must
    still match the account's current one. That last check is the revocation
    mechanism — bumping the column signs out every session except one that gets
    re-issued afterwards.
    """
    decoded = unsign_user_id(
        request.cookies.get(SESSION_COOKIE_NAME), SECRET, SESSION_MAX_AGE_SECONDS
    )
    if not decoded:
        raise HTTPException(status_code=401)
    user_id, token_password_version = decoded
    with connect() as conn:
        # SEC-6: only session/template-safe fields leave the DB layer. In
        # particular, password_hash must never be carried in request context.
        user = conn.execute(
            "SELECT id, username, is_admin, theme, must_change_password, password_version"
            " FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if user is None:
        raise HTTPException(status_code=401)
    if int(user["password_version"]) != token_password_version:
        # 誤報："token_version" 是 session 版本號整數，不是 token 內容。
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.info(
            "session_revoked user_id=%s reason=password_changed token_version=%s current_version=%s",
            user_id, token_password_version, user["password_version"],
        )
        raise HTTPException(status_code=401)
    return dict(user)


# SEC-1: the only paths a user carrying `must_change_password` may reach. Kept
# deliberately tiny — reading the account page, submitting the new password, and
# signing out. Everything else redirects back here, so a bootstrap credential
# cannot be used to browse, upload, or ask anything.
PASSWORD_CHANGE_ALLOWED_PATHS = frozenset({"/account", "/account/password", "/logout"})


def require_login(request: Request) -> dict:
    """Require authentication and redirect anonymous users to login.

    Also enforces SEC-1's forced password change: an account still holding a
    seeded bootstrap password is pinned to the account page until it sets a real
    one. The check lives here rather than in middleware so it automatically
    covers every authenticated route — including the admin routers, which reach
    it through ``require_admin``.
    """
    try:
        user = current_user(request)
    except HTTPException:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    if user.get("must_change_password") and request.url.path not in PASSWORD_CHANGE_ALLOWED_PATHS:
        # 誤報：命中的是欄位名裡的 "password"，值是 user id 與路徑。
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.info(
            "password_change_required_redirect user_id=%s path=%s",
            user["id"],
            request.url.path,
        )
        raise HTTPException(status_code=303, headers={"Location": "/account"})
    return user


def require_admin(user: Annotated[dict, Depends(require_login)]) -> dict:
    """Require the authenticated user to have administrator privileges."""
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail=i18n.t("error.admin_only"))
    return user


def render(request: Request, name: str, context: dict, status_code: int = 200) -> HTMLResponse:
    """Render a Jinja template with shared request context."""
    return templates.TemplateResponse(
        request,
        name,
        {
            "request": request,
            "csrf_token": csrf_token_for_request(request),
            "followups_cache_version": FOLLOWUPS_CACHE_VERSION,
            **context,
        },
        status_code=status_code,
    )


#: Substrings providers use when refusing a request parameter. Deliberately broad
#: — this only selects a more specific *message*, so a false positive costs an
#: admin a slightly-off hint, while a miss costs them the generic message that
#: sends them looking in the wrong place.
UNSUPPORTED_PARAMETER_MARKERS = (
    "unsupported parameter",
    "unsupported_parameter",
    "unrecognized request argument",
    "unknown parameter",
    "is not supported with this model",
    "unsupported_value",
    "max_completion_tokens",
)


def _mentions_unsupported_parameter(response: httpx.Response) -> bool:
    try:
        text = (response.text or "").lower()
    except Exception:
        return False
    return any(marker in text for marker in UNSUPPORTED_PARAMETER_MARKERS)


def friendly_error_message(exc: Exception | str, action: str | None = None) -> str:
    """Return a user-facing error without leaking provider/raw exception text."""
    action = action if action is not None else i18n.t("error.action_default")
    text = str(exc)
    if isinstance(exc, httpx.TimeoutException) or "timeout" in text.lower():
        return i18n.t("error.timeout", action=action)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 401:
            return i18n.t("error.auth")
        if status == 429:
            return i18n.t("error.ratelimit", action=action)
        if status >= 500:
            return i18n.t("error.unavailable")
        # LLM-1: a 400 naming a request parameter is the one 4xx an admin can
        # actually act on, and it is the failure mode of pointing this app at a
        # model that refuses `temperature` (GPT-5-class reasoning models).
        # Without this it renders as the generic "check your settings", which
        # sends people hunting through the wrong things — every LLM call in the
        # app fails at once, so it looks like a total outage rather than one
        # unsupported field.
        if status == 400 and _mentions_unsupported_parameter(exc.response):
            return i18n.t("error.unsupported_parameter")
        return i18n.t("error.generic_check", action=action)
    if isinstance(exc, RuntimeError) and "settings" in text.lower():
        return i18n.t("error.no_llm")
    return i18n.t("error.generic_retry", action=action)


def relative_time(value: str | None) -> str:
    """Small zh-TW relative timestamp for compact conversation lists."""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[:10]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - dt
    seconds = max(0, int(delta.total_seconds()))
    if seconds < 60:
        return "剛剛"
    if seconds < 3600:
        return f"{seconds // 60} 分鐘前"
    if seconds < 86400:
        return f"{seconds // 3600} 小時前"
    if seconds < 604800:
        return f"{seconds // 86400} 天前"
    return value[:10]


def parse_utc(value: str | float | None) -> datetime | None:
    """A stored timestamp (SQLite text, ISO 8601, or epoch seconds) as aware UTC.

    Text without an offset is UTC, because that is what `CURRENT_TIMESTAMP`
    writes. Returns None for anything missing or unreadable.
    """
    if not value:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


# Text shapes for `local_time()`. `LOCAL_TIME_FORMATS` in app.js has the same keys.
LOCAL_TIME_FORMATS = {
    "datetime": "%Y-%m-%d %H:%M:%S",
    "date": "%Y-%m-%d",
    "time": "%H:%M:%S",
    "minute": "%m-%d %H:%M",
}


def local_time(value: str | float | None, style: str = "datetime") -> Markup:
    """U18: a `<time>` element that app.js rewrites into the viewer's timezone.

    The server does not know that timezone, so the text it renders is UTC and
    says so; without JavaScript that text is what the reader sees.
    """
    if not value:
        return Markup("—")
    dt = parse_utc(value)
    if dt is None:
        return escape(value)
    return Markup('<time datetime="{}" data-local-time="{}" title="{} UTC">{} UTC</time>').format(
        dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        style,
        dt.strftime(LOCAL_TIME_FORMATS["datetime"]),
        dt.strftime(LOCAL_TIME_FORMATS[style]),
    )


templates.env.globals["local_time"] = local_time


def sql_like_escape(value: str) -> str:
    """Escape user text for a LIKE query using backslash as ESCAPE."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# Default user-facing copy per status. App-raised HTTPExceptions may carry a
# more specific `detail` (e.g. "找不到筆記本"); the framework's generic detail
# ("Not Found") and any raw 500 text are replaced with these instead.
_ERROR_TITLE_KEYS = {
    403: "error.page_403_title",
    404: "error.page_404_title",
    500: "error.page_500_title",
}
_ERROR_DETAIL_KEYS = {
    403: "error.page_403_detail",
    404: "error.page_404_detail",
    500: "error.page_500_detail",
}


def render_error(request: Request, status_code: int, detail: str | None = None) -> HTMLResponse:
    """Render the shared error page (or a compact fragment for HTMX swaps).

    `detail` is shown only when provided by the application; framework/unknown
    errors fall back to the localized generic message so we never leak raw
    exception text to the user.
    """
    title = i18n.t(_ERROR_TITLE_KEYS.get(status_code, "error.page_generic_title"))
    body = detail or i18n.t(_ERROR_DETAIL_KEYS.get(status_code, "error.page_generic_detail"))
    if request.headers.get("HX-Request"):
        # Inside an HTMX swap a full page would inject nested chrome; return a
        # self-contained notice fragment instead.
        return HTMLResponse(
            f'<div class="notice failed" role="alert"><strong>{escape(str(status_code))}</strong> '
            f'{escape(title)} — {escape(body)}</div>',
            status_code=status_code,
        )
    return render(request, "error.html", {"status_code": status_code, "title": title, "detail": body}, status_code)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Convert HTTP exceptions — including framework 404s — into redirects or
    the styled error page. Registered on the Starlette base class so unmatched
    routes (which raise the base, not FastAPI's subclass) are covered too."""
    if exc.status_code == 303:
        return RedirectResponse(str(exc.headers["Location"]), status_code=303)
    if exc.status_code == 401:
        return RedirectResponse("/login", status_code=303)
    # The framework's stock 404 detail is "Not Found"; prefer our localized copy.
    detail = exc.detail if (exc.detail and exc.status_code != 404) else None
    return render_error(request, exc.status_code, detail)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Last-resort handler so an unhandled error (e.g. a corrupt vector index)
    renders the styled 500 page with a build identifier instead of Starlette's
    bare 'Internal Server Error'. The traceback is already logged by the
    request_logger middleware; we never echo raw exception text to the user."""
    return render_error(request, 500)


@app.get("/healthz")
def healthz():
    """Unauthenticated liveness + build probe for ops and bug reports."""
    return JSONResponse({"status": "ok", "version": app_version(), "commit": git_revision()})


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    """Send signed-in users to the notebook grid; everyone else to login."""
    signed_in = unsign_user_id(
        request.cookies.get(SESSION_COOKIE_NAME), SECRET, SESSION_MAX_AGE_SECONDS
    )
    return RedirectResponse("/notebooks" if signed_in else "/login", status_code=303)


@app.get("/sources")
@app.get("/chat")
def legacy_redirect():
    """Redirect legacy bookmarks to the notebook home."""
    return RedirectResponse("/notebooks", status_code=303)


@app.get("/search", response_class=HTMLResponse)
def global_search(
    request: Request,
    user: Annotated[dict, Depends(require_login)],
    q: str = "",
):
    """Search the current user's notebooks, sources, notes, and conversation titles."""
    SEARCH_SECTION_LIMIT = 12
    query = " ".join((q or "").split())[:120]
    results: list[dict[str, str]] = []
    results_truncated = False
    if query:
        like = f"%{sql_like_escape(query)}%"
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, description, emoji, updated_at
                FROM notebooks
                WHERE user_id = ? AND (title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (user["id"], like, like, SEARCH_SECTION_LIMIT + 1),
            ).fetchall()
            results_truncated = results_truncated or len(rows) > SEARCH_SECTION_LIMIT
            for row in rows[:SEARCH_SECTION_LIMIT]:
                results.append({
                    "type": "筆記本",
                    "title": f"{row['emoji'] or '📓'} {row['title']}",
                    "snippet": row["description"] or "開啟筆記本",
                    "url": f"/notebooks/{row['id']}",
                    "time": relative_time(row["updated_at"]),
                })
            rows = conn.execute(
                """
                SELECT s.id, s.notebook_id, s.filename, s.summary, s.updated_at, n.title AS notebook_title
                FROM sources s JOIN notebooks n ON n.id = s.notebook_id
                WHERE s.user_id = ? AND s.notebook_id IS NOT NULL
                  AND (s.filename LIKE ? ESCAPE '\\' OR s.summary LIKE ? ESCAPE '\\')
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                (user["id"], like, like, SEARCH_SECTION_LIMIT + 1),
            ).fetchall()
            results_truncated = results_truncated or len(rows) > SEARCH_SECTION_LIMIT
            for row in rows[:SEARCH_SECTION_LIMIT]:
                results.append({
                    "type": "來源",
                    "title": row["filename"],
                    "snippet": row["summary"] or f"位於「{row['notebook_title']}」",
                    "url": f"/notebooks/{row['notebook_id']}",
                    "time": relative_time(row["updated_at"]),
                })
            rows = conn.execute(
                """
                SELECT c.id, c.notebook_id, c.title, c.updated_at, n.title AS notebook_title,
                    (SELECT COUNT(*) FROM messages WHERE conversation_id = c.id AND user_id = c.user_id) AS message_count
                FROM conversations c JOIN notebooks n ON n.id = c.notebook_id
                WHERE c.user_id = ? AND c.title LIKE ? ESCAPE '\\'
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (user["id"], like, SEARCH_SECTION_LIMIT + 1),
            ).fetchall()
            results_truncated = results_truncated or len(rows) > SEARCH_SECTION_LIMIT
            for row in rows[:SEARCH_SECTION_LIMIT]:
                results.append({
                    "type": "對話",
                    "title": row["title"],
                    "snippet": f"位於「{row['notebook_title']}」 · {row['message_count']} 則訊息",
                    "url": f"/notebooks/{row['notebook_id']}?conversation_id={row['id']}",
                    "time": relative_time(row["updated_at"]),
                })
            rows = conn.execute(
                """
                SELECT notes.id, notes.notebook_id, notes.title, notes.content, notes.updated_at, notebooks.title AS notebook_title
                FROM notes JOIN notebooks ON notebooks.id = notes.notebook_id
                WHERE notes.user_id = ? AND (notes.title LIKE ? ESCAPE '\\' OR notes.content LIKE ? ESCAPE '\\')
                ORDER BY notes.updated_at DESC
                LIMIT ?
                """,
                (user["id"], like, like, SEARCH_SECTION_LIMIT + 1),
            ).fetchall()
            results_truncated = results_truncated or len(rows) > SEARCH_SECTION_LIMIT
            for row in rows[:SEARCH_SECTION_LIMIT]:
                content = " ".join((row["content"] or "").split())
                results.append({
                    "type": "筆記",
                    "title": row["title"] or content[:40] or "未命名筆記",
                    "snippet": content[:140] or f"位於「{row['notebook_title']}」",
                    "url": f"/notebooks/{row['notebook_id']}",
                    "time": relative_time(row["updated_at"]),
                })
    return render(
        request,
        "search.html",
        {
            "user": user,
            "query": query,
            "results": results,
            "results_truncated": results_truncated,
            "search_section_limit": SEARCH_SECTION_LIMIT,
        },
    )


def _login_template_context(error: str = "", status: str = "") -> dict[str, Any]:
    return {
        "error": error,
        "status": status,
        "demo_hint": SECRET == INSECURE_DEV_SECRET and config.auth.local_login_enabled,
        "local_login_enabled": config.auth.local_login_enabled,
        "trusted_header_enabled": config.auth.trusted_header_enabled,
        "oidc_enabled": config.auth.oidc_enabled,
    }


def _split_auth_list(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,;\n]+", value or "") if item.strip()]


def _ip_in_allowlist(client_host: str, allowed: str) -> bool:
    """Return True if client_host is inside the comma/CIDR allowlist.

    An empty allowlist means "no IP restriction" (secret-only mode). client_host
    must be the TCP peer IP (``request.client.host``), never an X-Forwarded-For
    value, which a client could forge. If the app runs uvicorn with
    ``--proxy-headers``, client.host is derived from X-Forwarded-For, so
    ``--forwarded-allow-ips`` must be pinned to the proxy for this check to hold.
    """
    entries = _split_auth_list(allowed)
    if not entries:
        return True
    if not client_host:
        return False
    try:
        client_addr = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    for entry in entries:
        try:
            if "/" in entry:
                if client_addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif client_addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def _subject_hash(subject: str) -> str:
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()[:16]


def _unique_external_username(conn, subject: str, email: str, display_name: str) -> str:
    raw = (email or display_name or subject or "sso-user").strip()
    if "\\" in raw:
        raw = raw.rsplit("\\", 1)[-1]
    candidate = re.sub(r"[^a-zA-Z0-9_.@-]+", "-", raw.lower()).strip("._-")
    if not candidate:
        candidate = "sso-user"
    candidate = candidate[:48]
    username = candidate
    suffix = 2
    while conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        tail = f"-{suffix}"
        username = f"{candidate[:64 - len(tail)]}{tail}"
        suffix += 1
    return username


def _external_auth_metadata(
    provider: str,
    subject: str,
    groups: list[str],
    matched_admin_groups: list[str],
    reason: str = "",
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "provider": provider,
        "subject_hash": _subject_hash(subject),
        "group_count": len(groups),
        "matched_admin_groups": matched_admin_groups,
    }
    if reason:
        metadata["reason"] = reason
    return metadata


SESSION_MAX_AGE_SECONDS = int(config.auth.session_max_age_hours * 3600)
SESSION_COOKIE_NAME = "session"
SESSION_COOKIE_PATH = "/"
SESSION_COOKIE_SAMESITE = "lax"


def _session_cookie_attributes(request: Request) -> dict[str, Any]:
    """Return the shared attributes used to issue and delete a session cookie."""
    return {
        "path": SESSION_COOKIE_PATH,
        "httponly": True,
        "samesite": SESSION_COOKIE_SAMESITE,
        "secure": request.url.scheme == "https",
    }


def _password_version(conn, user_id: int) -> int:
    row = conn.execute("SELECT password_version FROM users WHERE id = ?", (user_id,)).fetchone()
    return int(row["password_version"]) if row else 1


def _set_session_cookie(
    request: Request, response: Response, user_id: int, password_version: int | None = None
) -> None:
    """Issue the session cookie for ``user_id``.

    The token carries the account's ``password_version`` (SEC-3) so a later
    password change can invalidate every *other* session, and `max_age` is set on
    both the token and the cookie: the token is what the server enforces, the
    cookie attribute just stops the browser sending one it already knows is dead.
    """
    if password_version is None:
        with connect() as conn:
            password_version = _password_version(conn, user_id)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        sign_user_id(user_id, SECRET, password_version),
        max_age=SESSION_MAX_AGE_SECONDS,
        **_session_cookie_attributes(request),
    )


def _external_auth_login(
    request: Request,
    *,
    provider: str,
    subject: str,
    email: str,
    display_name: str,
    groups: list[str],
    admin_groups: list[str],
    auto_provision: bool,
    audit_prefix: str,
    unknown_user_message: str,
) -> dict[str, Any]:
    """Link/provision an external identity and return the local user row."""
    admin_group_set = {item.lower() for item in admin_groups}
    matched_admin_groups = sorted({group for group in groups if group.lower() in admin_group_set})
    mapped_is_admin = bool(matched_admin_groups)
    groups_json = dumps(groups[:200])

    created_user = False
    role_changed = False
    old_is_admin = False
    with connect() as conn:
        row = conn.execute(
            """
            SELECT ei.id AS identity_id, u.*
              FROM external_identities ei
              JOIN users u ON u.id = ei.user_id
             WHERE ei.provider = ? AND ei.subject = ?
            """,
            (provider, subject),
        ).fetchone()
        if row is None:
            if not auto_provision:
                record_audit_event(
                    request,
                    None,
                    f"{audit_prefix}_login_rejected",
                    "auth",
                    None,
                    _external_auth_metadata(
                        provider, subject, groups, matched_admin_groups, "unknown_external_identity"
                    ),
                    "high",
                )
                raise HTTPException(status_code=403, detail=unknown_user_message)
            username = _unique_external_username(conn, subject, email, display_name)
            conn.execute("SAVEPOINT external_auth_provision")
            try:
                cursor = conn.execute(
                    "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, ?)",
                    (username, hash_password(f"sso:{uuid.uuid4().hex}"), int(mapped_is_admin)),
                )
                user_id = cursor.lastrowid
                conn.execute(
                    """
                    INSERT INTO external_identities
                    (user_id, provider, subject, email, display_name, groups_json, last_login_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """,
                    (user_id, provider, subject, email[:254], display_name[:200], groups_json),
                )
                conn.execute("RELEASE SAVEPOINT external_auth_provision")
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                created_user = True
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK TO SAVEPOINT external_auth_provision")
                conn.execute("RELEASE SAVEPOINT external_auth_provision")
                row = conn.execute(
                    """
                    SELECT ei.id AS identity_id, u.*
                      FROM external_identities ei
                      JOIN users u ON u.id = ei.user_id
                     WHERE ei.provider = ? AND ei.subject = ?
                    """,
                    (provider, subject),
                ).fetchone()
                if row is None:
                    raise
        if row is not None and not created_user:
            old_is_admin = bool(row["is_admin"])
            conn.execute(
                """
                UPDATE external_identities
                   SET email = ?,
                       display_name = ?,
                       groups_json = ?,
                       last_login_at = CURRENT_TIMESTAMP,
                       updated_at = CURRENT_TIMESTAMP
                 WHERE id = ?
                """,
                (email[:254], display_name[:200], groups_json, row["identity_id"]),
            )
            if old_is_admin != mapped_is_admin:
                conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(mapped_is_admin), row["id"]))
                role_changed = True
                row = conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()

    signed_in_user = dict(row)
    base_metadata = _external_auth_metadata(provider, subject, groups, matched_admin_groups)
    if created_user:
        record_audit_event(
            request,
            signed_in_user,
            f"{audit_prefix}_user_provisioned",
            "user",
            signed_in_user["id"],
            {**base_metadata, "username": signed_in_user["username"], "is_admin": bool(signed_in_user["is_admin"])},
            "high",
        )
    if role_changed:
        record_audit_event(
            request,
            signed_in_user,
            f"{audit_prefix}_role_mapped",
            "user",
            signed_in_user["id"],
            {**base_metadata, "old_is_admin": old_is_admin, "new_is_admin": bool(signed_in_user["is_admin"])},
            "high",
        )
    record_audit_event(
        request,
        signed_in_user,
        f"{audit_prefix}_login_succeeded",
        "user",
        signed_in_user["id"],
        {**base_metadata, "created_user": created_user, "is_admin": bool(signed_in_user["is_admin"])},
        "normal",
    )
    return signed_in_user


def _external_identity_count(user_id: int) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM external_identities WHERE user_id = ?",
            (user_id,),
        ).fetchone()[0]


def _login_bucket_hash(bucket_type: str, value: str) -> str:
    """Return an opaque, deployment-scoped identifier for a rate-limit bucket."""
    material = f"{bucket_type}\0{value}".encode("utf-8")
    return hmac.new(SECRET.encode("utf-8"), material, hashlib.sha256).hexdigest()


def _login_account_rate_limit_spec(username: str) -> tuple[str, int, int, int]:
    """Build the opaque account-bucket definition from config."""
    auth = config.auth
    normalized_username = (username or "").strip().casefold()
    return (
        _login_bucket_hash("account", normalized_username),
        max(1, int(auth.login_account_attempt_limit)),
        max(1, int(auth.login_account_window_seconds)),
        max(1, int(auth.login_account_cooldown_seconds)),
    )


def _login_rate_limit_retry_after(username: str, *, now: float | None = None) -> int:
    """Return seconds until local login is allowed, or zero when not blocked."""
    if not config.auth.login_rate_limit_enabled:
        return 0
    checked_at = time.time() if now is None else float(now)
    bucket_hash, _limit, _window, _cooldown = _login_account_rate_limit_spec(username)
    with connect() as conn:
        row = conn.execute(
            "SELECT blocked_until FROM login_rate_limits"
            " WHERE bucket_type = 'account' AND bucket_hash = ?",
            (bucket_hash,),
        ).fetchone()
    if row is not None and float(row["blocked_until"]) > checked_at:
        return math.ceil(float(row["blocked_until"]) - checked_at)
    return 0


def _record_login_failure(username: str, *, now: float | None = None) -> int:
    """Atomically count one failed local login and return any cooldown seconds."""
    if not config.auth.login_rate_limit_enabled:
        return 0
    failed_at = time.time() if now is None else float(now)
    bucket_hash, limit, window, cooldown = _login_account_rate_limit_spec(username)
    retention_seconds = (window + cooldown) * 2
    with connect() as conn:
        # A write lock keeps independent uvicorn workers from losing increments.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM login_rate_limits WHERE updated_at < ?",
            (failed_at - retention_seconds,),
        )
        row = conn.execute(
            "SELECT failure_count, window_started, blocked_until"
            " FROM login_rate_limits WHERE bucket_type = 'account' AND bucket_hash = ?",
            (bucket_hash,),
        ).fetchone()
        if row is not None and float(row["blocked_until"]) > failed_at:
            return math.ceil(float(row["blocked_until"]) - failed_at)
        if row is None or failed_at >= float(row["window_started"]) + window:
            failure_count = 1
            window_started = failed_at
        else:
            failure_count = int(row["failure_count"]) + 1
            window_started = float(row["window_started"])
        blocked_until = failed_at + cooldown if failure_count >= limit else 0.0
        conn.execute(
            """
            INSERT INTO login_rate_limits (
                bucket_type, bucket_hash, failure_count, window_started,
                blocked_until, updated_at
            ) VALUES ('account', ?, ?, ?, ?, ?)
            ON CONFLICT(bucket_type, bucket_hash) DO UPDATE SET
                failure_count = excluded.failure_count,
                window_started = excluded.window_started,
                blocked_until = excluded.blocked_until,
                updated_at = excluded.updated_at
            """,
            (bucket_hash, failure_count, window_started, blocked_until, failed_at),
        )
    return math.ceil(blocked_until - failed_at) if blocked_until > failed_at else 0


def _acquire_login_verification_lease(
    username: str,
    *,
    now: float | None = None,
) -> tuple[str | None, int]:
    """Acquire one cross-process PBKDF2 slot and serialize one account check."""
    if not config.auth.login_rate_limit_enabled:
        return "", 0
    acquired_at = time.time() if now is None else float(now)
    account_hash, _limit, _window, _cooldown = _login_account_rate_limit_spec(username)
    max_concurrency = max(1, int(config.auth.login_verification_max_concurrency))
    lease_seconds = max(1, int(config.auth.login_verification_lease_seconds))
    retry_after = max(1, int(config.auth.login_verification_busy_retry_after_seconds))
    lease_id = uuid.uuid4().hex
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM login_verification_leases WHERE expires_at <= ?",
            (acquired_at,),
        )
        account_busy = conn.execute(
            "SELECT 1 FROM login_verification_leases WHERE account_hash = ?",
            (account_hash,),
        ).fetchone()
        active_count = conn.execute(
            "SELECT COUNT(*) FROM login_verification_leases"
        ).fetchone()[0]
        if account_busy is not None or int(active_count) >= max_concurrency:
            return None, retry_after
        conn.execute(
            "INSERT INTO login_verification_leases"
            " (lease_id, account_hash, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (lease_id, account_hash, acquired_at + lease_seconds, acquired_at),
        )
    return lease_id, 0


def _release_login_verification_lease(lease_id: str) -> None:
    """Release a successful lease; expired rows are recovered on next acquire."""
    if not lease_id:
        return
    with connect() as conn:
        conn.execute(
            "DELETE FROM login_verification_leases WHERE lease_id = ?",
            (lease_id,),
        )


def _clear_login_account_bucket(username: str) -> None:
    """Forget account-specific failures after a successful local login."""
    if not config.auth.login_rate_limit_enabled:
        return
    bucket_hash = _login_bucket_hash("account", (username or "").strip().casefold())
    with connect() as conn:
        conn.execute(
            "DELETE FROM login_rate_limits WHERE bucket_type = 'account' AND bucket_hash = ?",
            (bucket_hash,),
        )


def _login_rate_limited_response(request: Request, retry_after: int) -> HTMLResponse:
    response = render(
        request,
        "login.html",
        _login_template_context(i18n.t("auth.login_rate_limited")),
        429,
    )
    response.headers["Retry-After"] = str(max(1, int(retry_after)))
    return response


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    """Render the login form.

    The demo-account hint is shown only when running with the insecure dev
    secret, so a real (network-exposed) deployment never prints credentials.
    """
    return render(request, "login.html", _login_template_context())


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    """Authenticate a username and password and issue a session cookie."""
    if not config.auth.local_login_enabled:
        logger.warning("local_login_disabled username=%s", username)
        return render(
            request,
            "login.html",
            _login_template_context(i18n.t("auth.local_login_disabled")),
            403,
        )
    retry_after = _login_rate_limit_retry_after(username)
    if retry_after:
        logger.warning(
            "login_rate_limited account_bucket=%s retry_after=%s",
            _login_bucket_hash("account", (username or "").strip().casefold())[:12],
            retry_after,
        )
        return _login_rate_limited_response(request, retry_after)
    lease_id, retry_after = _acquire_login_verification_lease(username)
    if lease_id is None:
        logger.warning("login_rate_limited reason=verification_busy")
        return _login_rate_limited_response(request, retry_after)
    try:
        # The previous verification for this account may have failed between
        # the first check and lease acquisition. Re-check after serialization.
        retry_after = _login_rate_limit_retry_after(username)
        if retry_after:
            return _login_rate_limited_response(request, retry_after)
        with connect() as conn:
            user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        password_matches = verify_password(
            password,
            user["password_hash"] if user is not None else DUMMY_PASSWORD_HASH,
        )
        if user is None or not password_matches:
            retry_after = _record_login_failure(username) if user is not None else 0
            logger.warning(
                "login_failed account_bucket=%s rate_limited=%s",
                _login_bucket_hash("account", (username or "").strip().casefold())[:12],
                bool(retry_after),
            )
            if retry_after:
                return _login_rate_limited_response(request, retry_after)
            return render(request, "login.html", _login_template_context(i18n.t("auth.login_failed")), 400)
        _clear_login_account_bucket(username)
    finally:
        _release_login_verification_lease(lease_id)
    redirect = RedirectResponse("/notebooks", status_code=303)
    _set_session_cookie(request, redirect, user["id"])
    logger.info("login_succeeded user_id=%s username=%s", user["id"], username)
    return redirect


@app.get("/auth/trusted-header")
def trusted_header_login(request: Request):
    """Sign in a user whose identity was verified by a trusted reverse proxy."""
    auth = config.auth
    provider = (auth.trusted_header_provider or "trusted_header").strip() or "trusted_header"
    if not auth.trusted_header_enabled:
        raise HTTPException(status_code=404)
    if not auth.trusted_header_secret:
        record_audit_event(
            request,
            None,
            "trusted_header_login_rejected",
            "auth",
            None,
            {"provider": provider, "reason": "missing_shared_secret"},
            "high",
        )
        raise HTTPException(status_code=503, detail=i18n.t("auth.trusted_header_not_configured"))

    client_host = request.client.host if request.client else ""
    if not _ip_in_allowlist(client_host, auth.trusted_header_allowed_ips):
        record_audit_event(
            request,
            None,
            "trusted_header_login_rejected",
            "auth",
            None,
            {"provider": provider, "reason": "untrusted_source_ip"},
            "high",
        )
        raise HTTPException(status_code=403, detail=i18n.t("auth.trusted_header_denied"))

    submitted_secret = request.headers.get(auth.trusted_header_secret_header, "")
    if not submitted_secret or not hmac.compare_digest(submitted_secret, auth.trusted_header_secret):
        record_audit_event(
            request,
            None,
            "trusted_header_login_rejected",
            "auth",
            None,
            {"provider": provider, "reason": "shared_secret_mismatch"},
            "high",
        )
        raise HTTPException(status_code=403, detail=i18n.t("auth.trusted_header_denied"))

    subject = (request.headers.get(auth.trusted_header_user_header, "") or "").strip()
    if not subject:
        record_audit_event(
            request,
            None,
            "trusted_header_login_rejected",
            "auth",
            None,
            {"provider": provider, "reason": "missing_subject"},
            "high",
        )
        raise HTTPException(status_code=400, detail=i18n.t("auth.trusted_header_missing_subject"))

    email = (request.headers.get(auth.trusted_header_email_header, "") or "").strip()[:254]
    display_name = (request.headers.get(auth.trusted_header_name_header, "") or "").strip()[:200]
    groups = _split_auth_list(request.headers.get(auth.trusted_header_groups_header, ""))
    signed_in_user = _external_auth_login(
        request,
        provider=provider,
        subject=subject,
        email=email,
        display_name=display_name,
        groups=groups,
        admin_groups=_split_auth_list(auth.trusted_header_admin_groups),
        auto_provision=auth.trusted_header_auto_provision,
        audit_prefix="trusted_header",
        unknown_user_message=i18n.t("auth.trusted_header_unknown_user"),
    )
    redirect = RedirectResponse("/notebooks", status_code=303)
    _set_session_cookie(request, redirect, signed_in_user["id"])
    logger.info(
        "trusted_header_login_succeeded user_id=%s username=%s provider=%s",
        signed_in_user["id"],
        signed_in_user["username"],
        provider,
    )
    return redirect


def _oidc_state_serializer() -> URLSafeSerializer:
    return URLSafeSerializer(SECRET, salt="notebooklm-rag-poc.oidc-state")


def _sign_oidc_state(value: dict[str, Any]) -> str:
    return _oidc_state_serializer().dumps(value)


def _unsign_oidc_state(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        data = _oidc_state_serializer().loads(value)
    except (BadSignature, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    issued_at = data.get("iat")
    now = int(time.time())
    if not isinstance(issued_at, int):
        return None
    if issued_at < now - OIDC_STATE_COOKIE_MAX_AGE or issued_at > now + 60:
        return None
    return data


def _oidc_discovery_url(auth) -> str:
    if auth.oidc_discovery_url:
        return auth.oidc_discovery_url
    issuer = (auth.oidc_issuer or "").rstrip("/")
    return f"{issuer}/.well-known/openid-configuration" if issuer else ""


def _is_local_oidc_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    return hostname.lower() in {"localhost", "127.0.0.1", "::1"}


def _require_secure_oidc_url(url: str, label: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and _is_local_oidc_host(parsed.hostname):
        return
    raise ValueError(f"{label} must use HTTPS")


def _normalize_oidc_issuer(value: str) -> str:
    return (value or "").rstrip("/")


def _oidc_redirect_uri(request: Request) -> str:
    path = config.auth.oidc_redirect_path or "/auth/oidc/callback"
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{str(request.base_url).rstrip('/')}{path}"


def _oidc_required_config_missing(auth) -> str:
    if not auth.oidc_issuer and not auth.oidc_discovery_url:
        return "missing_issuer"
    if not auth.oidc_client_id:
        return "missing_client_id"
    if not auth.oidc_client_secret:
        return "missing_client_secret"
    return ""


def _oidc_fetch_json(url: str, *, method: str = "GET", data: dict[str, str] | None = None, auth=None) -> dict[str, Any]:
    if method == "POST":
        response = httpx.post(url, data=data, auth=auth, timeout=OIDC_HTTP_TIMEOUT)
    else:
        response = httpx.get(url, timeout=OIDC_HTTP_TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("OIDC endpoint returned non-object JSON")
    return payload


def _oidc_discover(auth) -> dict[str, Any]:
    url = _oidc_discovery_url(auth)
    if not url:
        raise ValueError("missing discovery URL")
    _require_secure_oidc_url(url, "OIDC discovery URL")
    metadata = _oidc_fetch_json(url)
    required = ("authorization_endpoint", "token_endpoint", "jwks_uri")
    missing = [key for key in required if not metadata.get(key)]
    if missing:
        raise ValueError(f"OIDC discovery missing {','.join(missing)}")
    issuer = _normalize_oidc_issuer(str(metadata.get("issuer") or ""))
    if not issuer:
        raise ValueError("OIDC discovery missing issuer")
    _require_secure_oidc_url(issuer, "OIDC issuer")
    configured_issuer = _normalize_oidc_issuer(auth.oidc_issuer)
    if configured_issuer and issuer != configured_issuer:
        raise ValueError("OIDC discovery issuer mismatch")
    for endpoint in required:
        _require_secure_oidc_url(str(metadata[endpoint]), f"OIDC {endpoint}")
    return metadata


def _oidc_authorization_url(auth, metadata: dict[str, Any], state: str, nonce: str, redirect_uri: str) -> str:
    params = {
        "response_type": "code",
        "client_id": auth.oidc_client_id,
        "redirect_uri": redirect_uri,
        "scope": auth.oidc_scopes or "openid profile email",
        "state": state,
        "nonce": nonce,
    }
    return f"{metadata['authorization_endpoint']}?{urlencode(params)}"


def _oidc_exchange_code(auth, token_endpoint: str, code: str, redirect_uri: str) -> dict[str, Any]:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
    }
    method = (auth.oidc_token_auth_method or "client_secret_basic").strip().lower()
    request_auth = None
    if method == "client_secret_post":
        data["client_id"] = auth.oidc_client_id
        data["client_secret"] = auth.oidc_client_secret
    elif method == "client_secret_basic":
        request_auth = httpx.BasicAuth(auth.oidc_client_id, auth.oidc_client_secret)
    else:
        raise ValueError("unsupported token auth method")
    token = _oidc_fetch_json(token_endpoint, method="POST", data=data, auth=request_auth)
    if not token.get("id_token"):
        raise ValueError("OIDC token response missing id_token")
    return token


def _oidc_claim_text(claims: dict[str, Any], claim_name: str) -> str:
    value = claims.get(claim_name or "")
    return value if isinstance(value, str) else ""


def _oidc_claim_groups(claims: dict[str, Any], claim_name: str) -> list[str]:
    value = claims.get(claim_name or "")
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return _split_auth_list(value)
    return []


def _compact_oidc_reason(reason: str) -> str:
    compact = re.sub(r"[^a-zA-Z0-9:_-]+", "_", reason or "unknown").strip("_")
    return compact[:120] or "unknown"


def _oidc_validate_id_token(
    id_token: str,
    jwks_payload: dict[str, Any],
    *,
    expected_issuer: str,
    client_id: str,
    nonce: str,
    allowed_algorithms: list[str],
) -> dict[str, Any]:
    key_set = jwk.KeySet.import_key_set(jwks_payload)
    token = jwt.decode(id_token, key_set, algorithms=allowed_algorithms)
    claims = dict(token.claims)
    header = dict(token.header)
    now = int(time.time())
    leeway = 60

    if header.get("alg") not in allowed_algorithms:
        raise ValueError("unsupported token algorithm")
    if claims.get("iss") != expected_issuer:
        raise ValueError("issuer mismatch")
    audience = claims.get("aud")
    if isinstance(audience, str):
        audience_ok = audience == client_id
    elif isinstance(audience, list):
        audience_ok = client_id in audience
        if audience_ok and len(audience) > 1 and claims.get("azp") not in {"", None, client_id}:
            raise ValueError("authorized party mismatch")
    else:
        audience_ok = False
    if not audience_ok:
        raise ValueError("audience mismatch")
    if not claims.get("sub"):
        raise ValueError("missing subject")
    if claims.get("nonce") != nonce:
        raise ValueError("nonce mismatch")
    exp = claims.get("exp")
    if not isinstance(exp, int) or exp < now - leeway:
        raise ValueError("token expired")
    nbf = claims.get("nbf")
    if isinstance(nbf, int) and nbf > now + leeway:
        raise ValueError("token not yet valid")
    iat = claims.get("iat")
    if isinstance(iat, int) and iat > now + leeway:
        raise ValueError("token issued in the future")
    return claims


def _oidc_reject(request: Request, reason: str, status_code: int = 400) -> HTMLResponse:
    provider = (config.auth.oidc_provider or "oidc").strip() or "oidc"
    record_audit_event(
        request,
        None,
        "oidc_login_rejected",
        "auth",
        None,
        {"provider": provider, "reason": _compact_oidc_reason(reason)},
        "high",
    )
    response = render(
        request,
        "login.html",
        _login_template_context(i18n.t("auth.oidc_login_failed")),
        status_code,
    )
    response.delete_cookie(OIDC_STATE_COOKIE_NAME)
    return response


@app.get("/auth/oidc/login")
def oidc_login(request: Request):
    """Start an OIDC Authorization Code login."""
    auth = config.auth
    if not auth.oidc_enabled:
        raise HTTPException(status_code=404)
    missing = _oidc_required_config_missing(auth)
    if missing:
        return _oidc_reject(request, missing, 503)
    try:
        metadata = _oidc_discover(auth)
    except Exception as exc:
        logger.warning("oidc_discovery_failed error_class=%s", exc.__class__.__name__)
        return _oidc_reject(request, "discovery_failed", 502)

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    redirect_uri = _oidc_redirect_uri(request)
    authorization_url = _oidc_authorization_url(auth, metadata, state, nonce, redirect_uri)
    response = RedirectResponse(authorization_url, status_code=303)
    response.set_cookie(
        OIDC_STATE_COOKIE_NAME,
        _sign_oidc_state({"state": state, "nonce": nonce, "iat": int(time.time())}),
        max_age=OIDC_STATE_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return response


@app.get("/auth/oidc/callback")
def oidc_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
):
    """Complete an OIDC Authorization Code login."""
    auth = config.auth
    if not auth.oidc_enabled:
        raise HTTPException(status_code=404)
    provider = (auth.oidc_provider or "oidc").strip() or "oidc"
    if error:
        return _oidc_reject(request, f"provider_error:{error}", 400)

    signed_state = _unsign_oidc_state(request.cookies.get(OIDC_STATE_COOKIE_NAME))
    if not signed_state:
        return _oidc_reject(request, "missing_state_cookie", 400)
    if not state or not hmac.compare_digest(str(signed_state.get("state") or ""), state):
        return _oidc_reject(request, "state_mismatch", 400)
    if not code:
        return _oidc_reject(request, "missing_code", 400)

    try:
        metadata = _oidc_discover(auth)
        token = _oidc_exchange_code(auth, metadata["token_endpoint"], code, _oidc_redirect_uri(request))
        jwks_payload = _oidc_fetch_json(metadata["jwks_uri"])
        expected_issuer = str(metadata.get("issuer") or auth.oidc_issuer)
        claims = _oidc_validate_id_token(
            token["id_token"],
            jwks_payload,
            expected_issuer=expected_issuer,
            client_id=auth.oidc_client_id,
            nonce=str(signed_state.get("nonce") or ""),
            allowed_algorithms=_split_auth_list(auth.oidc_allowed_algorithms) or ["RS256"],
        )
    except (httpx.HTTPError, JoseError, ValueError, KeyError, TypeError) as exc:
        logger.warning("oidc_callback_failed error_class=%s", exc.__class__.__name__)
        return _oidc_reject(request, f"callback_failed:{exc.__class__.__name__}", 400)

    subject = str(claims.get("sub") or "").strip()
    email = _oidc_claim_text(claims, auth.oidc_email_claim)[:254]
    display_name = _oidc_claim_text(claims, auth.oidc_name_claim)[:200]
    groups = _oidc_claim_groups(claims, auth.oidc_groups_claim)
    signed_in_user = _external_auth_login(
        request,
        provider=provider,
        subject=subject,
        email=email,
        display_name=display_name,
        groups=groups,
        admin_groups=_split_auth_list(auth.oidc_admin_groups),
        auto_provision=auth.oidc_auto_provision,
        audit_prefix="oidc",
        unknown_user_message=i18n.t("auth.oidc_unknown_user"),
    )
    redirect = RedirectResponse("/notebooks", status_code=303)
    _set_session_cookie(request, redirect, signed_in_user["id"])
    redirect.delete_cookie(OIDC_STATE_COOKIE_NAME)
    logger.info("oidc_login_succeeded user_id=%s username=%s provider=%s", signed_in_user["id"], signed_in_user["username"], provider)
    return redirect


@app.post("/logout")
def logout(request: Request):
    """Clear the session cookie and return to the login page."""
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME, **_session_cookie_attributes(request))
    logger.info("logout")
    return response


SUGGESTIONS_TTL_HOURS = config.runtime.suggestions_ttl_hours
BRIEFING_TTL_HOURS = config.runtime.briefing_ttl_hours

# Cross-process lock for briefing generation, backed by the ``briefing_locks``
# SQLite table (one row per in-flight notebook, value is the unix timestamp when
# generation started). Used to dedupe concurrent POSTs that fire when multiple
# sources finish indexing within seconds of each other during a multi-file
# upload (each fires indexed-sources-changed → auto-fire POST). A row older than
# BRIEFING_LOCK_TIMEOUT_S is treated as released so a crashed request can't
# permanently block regeneration.
# Unlike the old in-process dict, the SQLite row is shared across uvicorn
# workers, so the app can run multiple workers without two of them each holding
# an independent lock (P2-3).
BRIEFING_LOCK_TIMEOUT_S = config.runtime.briefing_lock_timeout_s


def _briefing_locked(notebook_id: int) -> bool:
    """True if a non-stale briefing generation is currently in flight."""
    with connect() as conn:
        row = conn.execute(
            "SELECT acquired_at FROM briefing_locks WHERE notebook_id = ?",
            (notebook_id,),
        ).fetchone()
        if row is None:
            return False
        if time.time() - row["acquired_at"] > BRIEFING_LOCK_TIMEOUT_S:
            # Stale (crashed holder) — reclaim opportunistically and report free.
            conn.execute("DELETE FROM briefing_locks WHERE notebook_id = ?", (notebook_id,))
            return False
        return True


def _acquire_briefing_lock(notebook_id: int) -> bool:
    """Try to take the briefing lock. Returns True if acquired, False if busy.

    The check-and-set runs inside a ``BEGIN IMMEDIATE`` write transaction so two
    workers can't both observe "free" and both acquire. ``busy_timeout`` (set in
    ``connect()``) makes a competing writer wait rather than error.
    """
    now = time.time()
    conn = connect()
    try:
        conn.isolation_level = None  # take manual control of the transaction
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT acquired_at FROM briefing_locks WHERE notebook_id = ?",
            (notebook_id,),
        ).fetchone()
        if row is not None and now - row["acquired_at"] <= BRIEFING_LOCK_TIMEOUT_S:
            conn.execute("ROLLBACK")
            return False
        conn.execute(
            "INSERT INTO briefing_locks (notebook_id, acquired_at) VALUES (?, ?) "
            "ON CONFLICT(notebook_id) DO UPDATE SET acquired_at = excluded.acquired_at",
            (notebook_id, now),
        )
        conn.execute("COMMIT")
        return True
    finally:
        conn.close()


def _release_briefing_lock(notebook_id: int) -> None:
    """Release the briefing lock. Safe to call when not held."""
    with connect() as conn:
        conn.execute("DELETE FROM briefing_locks WHERE notebook_id = ?", (notebook_id,))


def _sqlite_utc_timestamp(value: str) -> datetime:
    """Parse SQLite CURRENT_TIMESTAMP strings as timezone-aware UTC datetimes."""
    dt = datetime.fromisoformat(value.replace(" ", "T"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _cached_suggestions(notebook: dict) -> list[str]:
    """Return cached suggestions if within TTL, else empty list."""
    raw = (notebook.get("suggestions_json") or "").strip()
    saved_at = (notebook.get("suggestions_at") or "").strip()
    if not raw or not saved_at:
        return []
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=SUGGESTIONS_TTL_HOURS)
        if _sqlite_utc_timestamp(saved_at) > cutoff:
            return loads(raw)
    except Exception:
        pass
    return []


def _cached_briefing(notebook: dict) -> str:
    """Return cached briefing markdown if within TTL, else empty string."""
    raw = (notebook.get("briefing") or "").strip()
    saved_at = (notebook.get("briefing_at") or "").strip()
    if not raw or not saved_at:
        return ""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=BRIEFING_TTL_HOURS)
        if _sqlite_utc_timestamp(saved_at) > cutoff:
            return raw
    except Exception:
        pass
    return ""


def source_with_diagnostics(row) -> dict:
    """Attach the parsed A6a ingestion diagnostics to a source row.

    Templates get a plain dict (never a JSON string), and a blob written by an
    older/partial ingest degrades to `{}` rather than breaking the page.
    """
    data = dict(row)
    try:
        parsed = loads(data.get("diagnostics_json") or "{}")
    except (TypeError, ValueError):
        parsed = {}
    data["diagnostics"] = parsed if isinstance(parsed, dict) else {}
    return data


def get_notebook(conn, notebook_id: int, user_id: int) -> dict:
    """Fetch a notebook owned by the user, raising 404 otherwise."""
    row = conn.execute(
        "SELECT * FROM notebooks WHERE id = ? AND user_id = ?",
        (notebook_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=i18n.t("error.notebook_not_found"))
    return dict(row)


_DOMAIN_POLICY_ERROR_KEYS = {
    "policy_too_long": "error.domain_policy_too_long",
    "policy_token_budget": "error.domain_policy_token_budget",
    "term_required": "error.domain_term_required",
    "term_too_long": "error.domain_term_too_long",
    "too_many_synonyms": "error.domain_too_many_synonyms",
    "synonym_too_long": "error.domain_synonym_too_long",
    "definition_too_long": "error.domain_definition_too_long",
    "too_many_query_expansions": "error.domain_too_many_query_expansions",
    "query_expansion_too_long": "error.domain_query_expansion_too_long",
    "answer_note_too_long": "error.domain_answer_note_too_long",
    "too_many_hints": "error.domain_too_many_hints",
    "duplicate_term": "error.domain_duplicate_term",
}


def _domain_policy_error(exc: DomainPolicyValidationError) -> str:
    """Return a safe, localised validation error without echoing raw input."""
    return i18n.t(_DOMAIN_POLICY_ERROR_KEYS.get(exc.code, "error.domain_invalid"))


def _domain_audit_metadata(domain_config: dict, *, changed_kind: str) -> dict[str, Any]:
    """Build the allowlisted domain-settings audit metadata contract."""
    summary = domain_config_summary(domain_config)
    return {
        "revision": summary["revision"],
        "version_fingerprint": summary["version_fingerprint"],
        "hint_count": summary["hint_count"],
        "enabled_hint_count": summary["enabled_hint_count"],
        "hints_enabled": summary["hints_enabled"],
        "answer_policy_enabled": summary["answer_policy_enabled"],
        "policy_present": summary["policy_present"],
        "policy_chars": summary["policy_chars"],
        "changed_kind": changed_kind,
    }


def _record_domain_input_scan(
    *,
    user: dict,
    notebook_id: int,
    domain_config: dict,
    text: str,
) -> None:
    """Warn-only scanning with identifiers/counts only in persisted metadata."""
    summary = domain_config_summary(domain_config)
    record_ai_safety_events(
        text=text,
        event_type="domain_config_input_scan",
        surface="notebook.domain_settings",
        context={"user_id": user["id"], "notebook_id": notebook_id},
        metadata={
            "hint_count": summary["hint_count"],
            "policy_chars": summary["policy_chars"],
            "input_chars": len(text),
        },
    )


def _domain_settings_context(
    *,
    user: dict,
    notebook: dict,
    domain_config: dict,
    saved: bool = False,
    error: str = "",
    hint_form: dict | None = None,
) -> dict[str, Any]:
    return {
        "user": user,
        "notebook": notebook,
        "domain_config": domain_config,
        "limits": domain_policy_limits(),
        "saved": saved,
        "error": error,
        "hint_form": hint_form or {},
        "breadcrumb_items": [
            {"label": i18n.t("nav.notebooks"), "href": "/notebooks"},
            {"label": notebook["title"], "href": f"/notebooks/{notebook['id']}"},
            {"label": i18n.t("domain.title"), "href": ""},
        ],
    }


def _bounded_domain_hint_form(values: dict[str, Any]) -> dict[str, Any]:
    """Bound validation re-render data even when a client bypasses HTML limits."""
    field_limits = domain_policy_limits()
    result = dict(values)
    result["term"] = str(values.get("term") or "")[: field_limits["max_term_chars"]]
    result["synonyms"] = str(values.get("synonyms") or "")[
        : field_limits["max_synonyms"] * (field_limits["max_synonym_chars"] + 1)
    ].splitlines()
    result["definition"] = str(values.get("definition") or "")[: field_limits["max_definition_chars"]]
    result["query_expansions"] = str(values.get("query_expansions") or "")[
        : field_limits["max_query_expansions"] * (field_limits["max_query_expansion_chars"] + 1)
    ].splitlines()
    result["answer_note"] = str(values.get("answer_note") or "")[: field_limits["max_answer_note_chars"]]
    return result


def touch_notebook(conn, notebook_id: int) -> None:
    """Bump a notebook's updated_at so it bubbles to the top of the home grid."""
    conn.execute(
        "UPDATE notebooks SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (notebook_id,),
    )


def llm_settings_status(conn) -> dict:
    """Return readiness flags for embedding-only and chat-backed workflows.

    ``ready`` means both models are configured for the end-to-end chat workflow;
    uploads use ``has_embedding_model`` because source summaries are best-effort
    and deliberately skip when no chat model is configured.
    """
    settings = load_llm_settings(conn) or {}
    # API key is optional: local services (e5, Ollama, vLLM, TEI) accept
    # requests without one. The key, when present, is sent as a bearer/api-key
    # header; model presence controls the corresponding capability.
    has_api_key = bool(settings.get("api_key"))
    has_embedding_api_key = bool(settings.get("embedding_api_key"))
    has_chat_model = bool(settings.get("chat_model"))
    has_embedding_model = bool(settings.get("embedding_model"))
    return {
        "ready": has_chat_model and has_embedding_model,
        "has_api_key": has_api_key,
        "has_embedding_api_key": has_embedding_api_key,
        "has_chat_model": has_chat_model,
        "has_embedding_model": has_embedding_model,
    }


def cleanup_source_artifacts(source: dict) -> None:
    """Best-effort removal of a source's on-disk file and Chroma vectors.

    Used by both ``delete_source`` and ``delete_notebook``. Vector deletion
    is wrapped in try/except because failing here would orphan the SQLite
    state the caller has already committed.
    """
    Path(source["stored_path"]).unlink(missing_ok=True)
    try:
        delete_source_vectors(source["id"], source["user_id"])
    except Exception:
        logger.exception("vector_source_delete_failed source_id=%s user_id=%s", source["id"], source["user_id"])


@app.get("/notebooks", response_class=HTMLResponse)
def list_notebooks(request: Request, user: Annotated[dict, Depends(require_login)]):
    """Render the notebook grid for the current user."""
    NOTEBOOKS_LIMIT = 100
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT n.*,
                (SELECT COUNT(*) FROM sources WHERE notebook_id = n.id) AS source_count,
                (SELECT COUNT(*) FROM conversations WHERE notebook_id = n.id) AS conversation_count
            FROM notebooks n
            WHERE n.user_id = ?
            ORDER BY n.updated_at DESC, n.id DESC
            LIMIT ?
            """,
            (user["id"], NOTEBOOKS_LIMIT + 1),
        ).fetchall()
    notebooks_truncated = len(rows) > NOTEBOOKS_LIMIT
    notebooks = [dict(row) for row in rows[:NOTEBOOKS_LIMIT]]
    return render(
        request,
        "home.html",
        {
            "user": user,
            "notebooks": notebooks,
            "notebooks_truncated": notebooks_truncated,
            "notebooks_limit": NOTEBOOKS_LIMIT,
        },
    )


@app.post("/notebooks/new")
def create_notebook(
    request: Request,
    user: Annotated[dict, Depends(require_login)],
    title: str = Form("未命名筆記本"),
    emoji: str = Form("📓"),
    description: str = Form(""),
):
    """Create a notebook and redirect into its workspace."""
    title = title.strip() or "未命名筆記本"
    description = description.strip()[:280]
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO notebooks (user_id, title, emoji, description) VALUES (?, ?, ?, ?)",
            (user["id"], title, (emoji or "📓").strip()[:8] or "📓", description),
        )
        notebook_id = cursor.lastrowid
    record_audit_event(
        request,
        user,
        "notebook_created",
        "notebook",
        notebook_id,
        {"title": title, "has_description": bool(description)},
        "normal",
    )
    logger.info("notebook_created user_id=%s notebook_id=%s title=%r", user["id"], notebook_id, title)
    return RedirectResponse(f"/notebooks/{notebook_id}", status_code=303)


@app.get("/notebooks/{notebook_id}", response_class=HTMLResponse)
def notebook_view(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    conversation_id: int | None = None,
):
    """Render the three-pane notebook workspace: sources, chat, studio."""
    # Defensive POC caps: rather than paginate, we fetch LIMIT+1 rows and
    # treat overflow as "show a truncation hint". Avoids a separate COUNT(*).
    SOURCES_LIMIT = 200
    CONVERSATIONS_LIMIT = 50
    MESSAGES_LIMIT = 200
    NOTES_LIMIT = 50

    def fetch_capped(conn, sql, params, limit):
        """Run sql with LIMIT+1, return (rows[:limit], truncated_bool)."""
        rows = [dict(r) for r in conn.execute(sql + " LIMIT ?", (*params, limit + 1)).fetchall()]
        return rows[:limit], len(rows) > limit

    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        llm_status = llm_settings_status(conn)
        sources, sources_truncated = fetch_capped(
            conn,
            "SELECT * FROM sources WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC",
            (notebook_id, user["id"]), SOURCES_LIMIT,
        )
        sources = [source_with_diagnostics(row) for row in sources]
        conversations, conversations_truncated = fetch_capped(
            conn,
            """
            SELECT c.*,
                (SELECT COUNT(*) FROM messages WHERE conversation_id = c.id AND user_id = c.user_id) AS message_count
            FROM conversations c
            WHERE c.notebook_id = ? AND c.user_id = ?
            ORDER BY c.updated_at DESC, c.id DESC
            """,
            (notebook_id, user["id"]), CONVERSATIONS_LIMIT,
        )
        for item in conversations:
            item["relative_updated_at"] = relative_time(item.get("updated_at"))
        if conversation_id is None and conversations:
            conversation_id = conversations[0]["id"]
        conversation = None
        messages: list[dict] = []
        messages_truncated = False
        if conversation_id is not None:
            convo_row = conn.execute(
                "SELECT * FROM conversations WHERE id = ? AND notebook_id = ? AND user_id = ?",
                (conversation_id, notebook_id, user["id"]),
            ).fetchone()
            if convo_row is None:
                raise HTTPException(status_code=404, detail=i18n.t("error.conversation_not_found"))
            conversation = dict(convo_row)
            recent, messages_truncated = fetch_capped(
                conn,
                "SELECT * FROM messages WHERE conversation_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
                (conversation_id, user["id"]), MESSAGES_LIMIT,
            )
            messages = [message_with_citations(row) for row in reversed(recent)]
        notes, notes_truncated = fetch_capped(
            conn,
            "SELECT * FROM notes WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC",
            (notebook_id, user["id"]), NOTES_LIMIT,
        )
    pinned_message_ids = {n["source_message_id"] for n in notes if n["source_message_id"] is not None}
    with connect() as conn:
        message_feedback = feedback_lib.feedback_for_messages(
            conn, [m["id"] for m in messages], user["id"]
        )
    indexed_sources = [s for s in sources if s["status"] == "indexed"]
    cached_suggestions = _cached_suggestions(notebook)
    cached_briefing = _cached_briefing(notebook)
    return render(
        request,
        "notebook.html",
        {
            "user": user,
            "notebook": notebook,
            "llm_status": llm_status,
            "sources": sources,
            "indexed_sources": indexed_sources,
            "conversations": conversations,
            "conversation": conversation,
            "messages": messages,
            "notes": notes,
            "pinned_message_ids": pinned_message_ids,
            "message_feedback": message_feedback,
            "feedback_enabled": config.feedback.enabled,
            "sources_truncated": sources_truncated,
            "conversations_truncated": conversations_truncated,
            "messages_truncated": messages_truncated,
            "notes_truncated": notes_truncated,
            "cached_suggestions": cached_suggestions,
            "cached_briefing": cached_briefing,
            "upload_batch_limit": UPLOAD_BATCH_LIMIT,
            # SEC-2: state the per-file cap up front. Discovering it as a 413
            # after picking a large file is a worse experience than reading it
            # next to the format list.
            "max_upload_mb": UPLOAD_MAX_FILE_BYTES // 1_000_000,
            "max_eager_upload_mb": config.runtime.extract_max_file_bytes // 1_000_000,
            "error": "",
            "wide": True,
            "breadcrumb": notebook["title"],
        },
    )


@app.get("/notebooks/{notebook_id}/domain-settings", response_class=HTMLResponse)
def notebook_domain_settings(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    saved: int = 0,
):
    """Render owner-only notebook domain hints and answer policy settings."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        domain_config = load_domain_config(conn, notebook_id)
    return render(
        request,
        "notebook_domain_settings.html",
        _domain_settings_context(
            user=user,
            notebook=notebook,
            domain_config=domain_config,
            saved=bool(saved),
        ),
    )


@app.post("/notebooks/{notebook_id}/domain-settings", form_limits=TEXT_FORM_LIMITS)
def save_notebook_domain_settings(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    _csrf: Annotated[None, Depends(verify_multipart_csrf)],
    hints_enabled: str | None = Form(None),
    answer_policy_enabled: str | None = Form(None),
    answer_policy: str = Form(""),
):
    """Save notebook-scoped settings without exposing policy text in telemetry."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        try:
            domain_config = save_domain_config(
                conn,
                notebook_id,
                hints_enabled=hints_enabled == "1",
                answer_policy_enabled=answer_policy_enabled == "1",
                answer_policy=answer_policy,
                updated_by=user["id"],
            )
            touch_notebook(conn, notebook_id)
        except DomainPolicyValidationError as exc:
            current = load_domain_config(conn, notebook_id)
            current.update(
                {
                    "hints_enabled": hints_enabled == "1",
                    "answer_policy_enabled": answer_policy_enabled == "1",
                    "answer_policy": answer_policy.strip()[: domain_policy_limits()["max_policy_chars"]],
                }
            )
            return render(
                request,
                "notebook_domain_settings.html",
                _domain_settings_context(
                    user=user,
                    notebook=notebook,
                    domain_config=current,
                    error=_domain_policy_error(exc),
                ),
                status_code=400,
            )
    _record_domain_input_scan(
        user=user,
        notebook_id=notebook_id,
        domain_config=domain_config,
        text=answer_policy,
    )
    record_audit_event(
        request,
        user,
        "notebook_domain_config_updated",
        "notebook",
        notebook_id,
        _domain_audit_metadata(domain_config, changed_kind="config"),
        "normal",
    )
    return RedirectResponse(f"/notebooks/{notebook_id}/domain-settings?saved=1", status_code=303)


def _domain_hint_values(
    *,
    term: str,
    synonyms: str,
    definition: str,
    query_expansions: str,
    answer_note: str,
    enabled: str | None,
) -> dict[str, Any]:
    return {
        "term": term,
        "synonyms": synonyms,
        "definition": definition,
        "query_expansions": query_expansions,
        "answer_note": answer_note,
        "enabled": enabled == "1",
    }


def _render_domain_hint_validation_error(
    request: Request,
    *,
    user: dict,
    notebook: dict,
    domain_config: dict,
    error: DomainPolicyValidationError,
    hint_form: dict[str, Any],
) -> HTMLResponse:
    return render(
        request,
        "notebook_domain_settings.html",
        _domain_settings_context(
            user=user,
            notebook=notebook,
            domain_config=domain_config,
            error=_domain_policy_error(error),
            hint_form=hint_form,
        ),
        status_code=400,
    )


@app.post("/notebooks/{notebook_id}/domain-settings/hints", form_limits=TEXT_FORM_LIMITS)
def create_notebook_domain_hint(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    _csrf: Annotated[None, Depends(verify_multipart_csrf)],
    term: str = Form(""),
    synonyms: str = Form(""),
    definition: str = Form(""),
    query_expansions: str = Form(""),
    answer_note: str = Form(""),
    enabled: str | None = Form(None),
):
    """Create one owner-scoped query-time domain hint."""
    values = _domain_hint_values(
        term=term,
        synonyms=synonyms,
        definition=definition,
        query_expansions=query_expansions,
        answer_note=answer_note,
        enabled=enabled,
    )
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        try:
            create_domain_hint(conn, notebook_id, updated_by=user["id"], **values)
            touch_notebook(conn, notebook_id)
            domain_config = load_domain_config(conn, notebook_id)
        except DomainPolicyValidationError as exc:
            return _render_domain_hint_validation_error(
                request,
                user=user,
                notebook=notebook,
                domain_config=load_domain_config(conn, notebook_id),
                error=exc,
                hint_form=_bounded_domain_hint_form(values),
            )
    _record_domain_input_scan(
        user=user,
        notebook_id=notebook_id,
        domain_config=domain_config,
        text="\n".join(str(values[key]) for key in ("term", "synonyms", "definition", "query_expansions", "answer_note")),
    )
    record_audit_event(
        request,
        user,
        "notebook_domain_hint_created",
        "notebook",
        notebook_id,
        _domain_audit_metadata(domain_config, changed_kind="hint_created"),
        "normal",
    )
    return RedirectResponse(f"/notebooks/{notebook_id}/domain-settings?saved=1", status_code=303)


@app.post("/notebooks/{notebook_id}/domain-settings/hints/{hint_id}/edit", form_limits=TEXT_FORM_LIMITS)
def update_notebook_domain_hint(
    request: Request,
    notebook_id: int,
    hint_id: int,
    user: Annotated[dict, Depends(require_login)],
    _csrf: Annotated[None, Depends(verify_multipart_csrf)],
    term: str = Form(""),
    synonyms: str = Form(""),
    definition: str = Form(""),
    query_expansions: str = Form(""),
    answer_note: str = Form(""),
    enabled: str | None = Form(None),
):
    """Update a hint identified by both notebook and hint ID."""
    values = _domain_hint_values(
        term=term,
        synonyms=synonyms,
        definition=definition,
        query_expansions=query_expansions,
        answer_note=answer_note,
        enabled=enabled,
    )
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        try:
            update_domain_hint(conn, notebook_id, hint_id, updated_by=user["id"], **values)
            touch_notebook(conn, notebook_id)
            domain_config = load_domain_config(conn, notebook_id)
        except KeyError:
            raise HTTPException(status_code=404, detail=i18n.t("error.domain_hint_not_found"))
        except DomainPolicyValidationError as exc:
            return _render_domain_hint_validation_error(
                request,
                user=user,
                notebook=notebook,
                domain_config=load_domain_config(conn, notebook_id),
                error=exc,
                hint_form={**_bounded_domain_hint_form(values), "id": hint_id},
            )
    _record_domain_input_scan(
        user=user,
        notebook_id=notebook_id,
        domain_config=domain_config,
        text="\n".join(str(values[key]) for key in ("term", "synonyms", "definition", "query_expansions", "answer_note")),
    )
    record_audit_event(
        request,
        user,
        "notebook_domain_hint_updated",
        "notebook",
        notebook_id,
        _domain_audit_metadata(domain_config, changed_kind="hint_updated"),
        "normal",
    )
    return RedirectResponse(f"/notebooks/{notebook_id}/domain-settings?saved=1", status_code=303)


@app.post("/notebooks/{notebook_id}/domain-settings/hints/{hint_id}/delete", form_limits=TEXT_FORM_LIMITS)
def delete_notebook_domain_hint(
    request: Request,
    notebook_id: int,
    hint_id: int,
    user: Annotated[dict, Depends(require_login)],
    _csrf: Annotated[None, Depends(verify_multipart_csrf)],
):
    """Delete one hint without placing its content in audit metadata."""
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        try:
            delete_domain_hint(conn, notebook_id, hint_id, updated_by=user["id"])
            touch_notebook(conn, notebook_id)
        except KeyError:
            raise HTTPException(status_code=404, detail=i18n.t("error.domain_hint_not_found"))
        domain_config = load_domain_config(conn, notebook_id)
    record_audit_event(
        request,
        user,
        "notebook_domain_hint_deleted",
        "notebook",
        notebook_id,
        _domain_audit_metadata(domain_config, changed_kind="hint_deleted"),
        "normal",
    )
    return RedirectResponse(f"/notebooks/{notebook_id}/domain-settings?saved=1", status_code=303)


@app.post("/notebooks/{notebook_id}/rename")
def rename_notebook(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    title: str = Form(...),
    emoji: str = Form(""),
    description: str = Form(""),
    followups_enabled: str | None = Form(None),
    followups_setting_present: str | None = Form(None),
):
    """Update a notebook's title, emoji, description, and UI settings."""
    title = title.strip() or "未命名筆記本"
    emoji = (emoji or "").strip()[:8]
    description = description.strip()[:280]
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        followups_flag = (
            1 if followups_enabled == "1" else 0
        ) if followups_setting_present is not None else notebook["followups_enabled"]
        conn.execute(
            "UPDATE notebooks SET title = ?, emoji = ?, description = ?, followups_enabled = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
            (title, emoji, description, followups_flag, notebook_id, user["id"]),
        )
    record_audit_event(
        request,
        user,
        "notebook_renamed",
        "notebook",
        notebook_id,
        {"title": title, "has_description": bool(description), "followups_enabled": bool(followups_flag)},
        "normal",
    )
    logger.info("notebook_renamed user_id=%s notebook_id=%s", user["id"], notebook_id)
    return RedirectResponse(f"/notebooks/{notebook_id}", status_code=303)


@app.post("/notebooks/{notebook_id}/delete")
def delete_notebook(request: Request, notebook_id: int, user: Annotated[dict, Depends(require_login)]):
    """Delete a notebook and cascade its sources, chunks, conversations, and notes."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        sources = [
            {"id": row["id"], "stored_path": row["stored_path"], "user_id": user["id"]}
            for row in conn.execute(
                "SELECT id, stored_path FROM sources WHERE notebook_id = ? AND user_id = ?",
                (notebook_id, user["id"]),
            ).fetchall()
        ]
        conn.execute("DELETE FROM notebooks WHERE id = ? AND user_id = ?", (notebook_id, user["id"]))
    for source in sources:
        cleanup_source_artifacts(source)
    record_audit_event(
        request,
        user,
        "notebook_deleted",
        "notebook",
        notebook_id,
        {"title": notebook["title"], "source_count": len(sources)},
        "high",
    )
    logger.info("notebook_deleted user_id=%s notebook_id=%s sources=%s", user["id"], notebook_id, len(sources))
    return RedirectResponse("/notebooks", status_code=303)


UPLOAD_BATCH_LIMIT = config.runtime.upload_batch_limit
# One file over the batch limit still reaches the route, so the user gets its
# "at most N files" message; beyond that the form parser refuses the request.
# The upload form's only other field is the CSRF token.
UPLOAD_FORM_LIMITS = {"max_files": UPLOAD_BATCH_LIMIT + 1, "max_fields": 8}
UPLOAD_MAX_FILE_BYTES = config.runtime.upload_max_file_bytes


def _store_upload(upload: UploadFile, destination: Path, limit: int) -> int:
    """Copy an upload to disk, aborting past ``limit``. Returns bytes written.

    Copies in bounded chunks and counts as it goes rather than trusting
    ``Content-Length`` or ``upload.size``: the former is client-supplied, and a
    per-request check cannot bound a *per-file* limit inside a batch. A file that
    goes over is removed before raising, so a rejected upload leaves nothing on
    disk.
    """
    written = 0
    try:
        with destination.open("wb") as out:
            while True:
                chunk = upload.file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > limit:
                    raise ValueError("upload exceeds the per-file size limit")
                out.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return written


# Sized to stream steadily without holding much: the whole point of SEC-2 is that
# no single request pins its upload in memory.
UPLOAD_CHUNK_BYTES = 1024 * 1024


@app.post("/notebooks/{notebook_id}/sources/upload", form_limits=UPLOAD_FORM_LIMITS)
def upload_source(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    _csrf: Annotated[None, Depends(verify_multipart_csrf)],
    files: list[UploadFile] = File(...),
):
    """Store up to UPLOAD_BATCH_LIMIT uploaded sources and schedule background ingestion for each.

    Deliberately a sync ``def``: every step here is blocking I/O (copying to
    disk, several SQLite writes, enqueueing the ingest job) and none of it
    awaits. As an ``async def`` it ran that work directly on the event loop, so
    one large upload stalled every other request in the process (PERF-1).
    FastAPI runs a sync route in the threadpool instead.
    """
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        llm_status = llm_settings_status(conn)
    if not llm_status["has_embedding_model"]:
        logger.warning("source_upload_rejected user_id=%s notebook_id=%s reason=embedding_not_configured", user["id"], notebook_id)
        raise HTTPException(
            status_code=400,
            detail=i18n.t("error.llm_not_configured_for_ingest"),
        )
    if not files:
        raise HTTPException(status_code=400, detail=i18n.t("error.no_files_selected"))
    if len(files) > UPLOAD_BATCH_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=i18n.t("error.upload_batch_limit", count=UPLOAD_BATCH_LIMIT),
        )
    for upload in files:
        if not upload.filename or not supported(upload.filename):
            logger.warning("source_upload_rejected user_id=%s notebook_id=%s filename=%s", user["id"], notebook_id, upload.filename)
            raise HTTPException(
                status_code=400,
                detail=i18n.t(
                    "error.unsupported_file_type",
                    filename=upload.filename or i18n.t("error.unnamed_file"),
                ),
            )

    user_dir = UPLOAD_DIR / str(user["id"])
    user_dir.mkdir(parents=True, exist_ok=True)

    queued_source_ids: list[int] = []
    for upload in files:
        safe_name = Path(upload.filename).name
        stored_path = user_dir / f"{uuid.uuid4().hex}_{safe_name}"
        limit = upload_limit_for(safe_name)
        try:
            _store_upload(upload, stored_path, limit)
        except ValueError:
            logger.warning(
                "source_upload_rejected user_id=%s notebook_id=%s filename=%s reason=too_large limit=%s",
                user["id"], notebook_id, safe_name, limit,
            )
            # A format-specific cap needs its own wording: the upload widget
            # advertises the general limit, so "too large" against a smaller
            # number would just look wrong without saying why.
            key = (
                "upload.file_too_large_eager_format"
                if limit < UPLOAD_MAX_FILE_BYTES
                else "upload.file_too_large"
            )
            raise HTTPException(
                status_code=413,
                detail=i18n.t(key, filename=safe_name, limit_mb=limit // 1_000_000),
            )
        with connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO sources (user_id, notebook_id, filename, stored_path, content_type, status)
                VALUES (?, ?, ?, ?, ?, 'uploaded')
                """,
                (user["id"], notebook_id, safe_name, str(stored_path), upload.content_type or ""),
            )
            source_id = cursor.lastrowid
            touch_notebook(conn, notebook_id)
        enqueue_source(source_id)
        queued_source_ids.append(source_id)
        record_audit_event(
            request,
            user,
            "source_uploaded",
            "source",
            source_id,
            {
                "notebook_id": notebook_id,
                "filename": safe_name,
                "content_type": upload.content_type or "",
                "batch_size": len(files),
            },
            "normal",
        )
        logger.info(
            "source_uploaded user_id=%s notebook_id=%s source_id=%s filename=%s content_type=%s",
            user["id"], notebook_id, source_id, safe_name, upload.content_type or "",
        )
    logger.info(
        "source_upload_batch_completed user_id=%s notebook_id=%s files=%s",
        user["id"], notebook_id, len(queued_source_ids),
    )
    return RedirectResponse(f"/notebooks/{notebook_id}", status_code=303)


@app.post("/notebooks/{notebook_id}/sources/{source_id}/reindex")
def reindex_source(
    request: Request,
    notebook_id: int,
    source_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Schedule reindexing for a source within a specific notebook."""
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        source = conn.execute(
            "SELECT id, filename FROM sources WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (source_id, notebook_id, user["id"]),
        ).fetchone()
        if source is None:
            logger.warning("source_reindex_missing user_id=%s notebook_id=%s source_id=%s", user["id"], notebook_id, source_id)
            raise HTTPException(status_code=404, detail=i18n.t("error.source_not_found"))
        # Mirror the upload path, which inserts the row as 'uploaded' before
        # enqueuing. A queued source has to *look* queued: `_source_item.html`
        # only carries its HTMX polling attributes while the status is
        # uploaded/processing, so leaving it at 'indexed' re-renders a row that
        # never polls — the worker flips the status seconds later and nothing on
        # the page is listening until a manual reload.
        conn.execute(
            "UPDATE sources SET status = 'uploaded', error = '', updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (source_id, notebook_id, user["id"]),
        )
        touch_notebook(conn, notebook_id)
    enqueue_source(source_id)
    record_audit_event(
        request,
        user,
        "source_reindex_requested",
        "source",
        source_id,
        {"notebook_id": notebook_id, "filename": source["filename"]},
        "high",
    )
    logger.info("source_reindex_requested user_id=%s notebook_id=%s source_id=%s", user["id"], notebook_id, source_id)
    return RedirectResponse(f"/notebooks/{notebook_id}", status_code=303)


@app.post("/notebooks/{notebook_id}/sources/{source_id}/delete")
def delete_source(request: Request, notebook_id: int, source_id: int, user: Annotated[dict, Depends(require_login)]):
    """Delete a source within a specific notebook and clean up vectors and the file."""
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        source = conn.execute(
            "SELECT * FROM sources WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (source_id, notebook_id, user["id"]),
        ).fetchone()
        if source is None:
            logger.warning("source_delete_missing user_id=%s notebook_id=%s source_id=%s", user["id"], notebook_id, source_id)
            raise HTTPException(status_code=404, detail=i18n.t("error.source_not_found"))
        conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        touch_notebook(conn, notebook_id)
    cleanup_source_artifacts({"id": source_id, "stored_path": source["stored_path"], "user_id": user["id"]})
    record_audit_event(
        request,
        user,
        "source_deleted",
        "source",
        source_id,
        {"notebook_id": notebook_id, "filename": source["filename"], "status": source["status"]},
        "high",
    )
    logger.info("source_deleted user_id=%s notebook_id=%s source_id=%s filename=%s", user["id"], notebook_id, source_id, source["filename"])
    return RedirectResponse(f"/notebooks/{notebook_id}", status_code=303)


@app.get("/notebooks/{notebook_id}/sources/{source_id}/_partial", response_class=HTMLResponse)
def source_partial(
    request: Request,
    notebook_id: int,
    source_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Return a single source list item HTML fragment (used by HTMX polling).

    When the source has reached a final state, sets HX-Trigger so the chat
    source picker auto-refreshes without the user needing to reload.
    """
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        row = conn.execute(
            "SELECT * FROM sources WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (source_id, notebook_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.source_not_found"))
    response = render(
        request, "_source_item.html",
        {"notebook": notebook, "source": source_with_diagnostics(row)},
    )
    # Keep fast source-row synchronization separate from Studio refreshes.
    # Processing polls are frequent; if the Studio sections also listen to
    # them they re-render every 2s during embedding, even when no useful
    # Studio data changed.
    status = dict(row).get("status")
    if status == "processing":
        response.headers["HX-Trigger"] = "source-status-changed"
    elif status in ("indexed", "failed"):
        response.headers["HX-Trigger"] = "source-status-changed, indexed-sources-changed"
    return response


@app.get("/notebooks/{notebook_id}/sources/{source_id}/preview", response_class=HTMLResponse)
def source_preview(
    request: Request,
    notebook_id: int,
    source_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Return an HTML fragment listing every chunk that belongs to one source.

    Used by the source preview drawer in the workspace: clicking a source in
    the left pane HTMX-loads this fragment into the modal panel and Alpine
    opens it. Chunks are sorted by ``chunk_index`` so they read in document
    order, regardless of how Chroma decides to lay them out.
    """
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        source_row = conn.execute(
            "SELECT * FROM sources WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (source_id, notebook_id, user["id"]),
        ).fetchone()
        if source_row is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.source_not_found"))
        chunks = [
            dict(r)
            for r in conn.execute(
                "SELECT id, chunk_index, location, text FROM chunks WHERE source_id = ? AND user_id = ? ORDER BY chunk_index ASC",
                (source_id, user["id"]),
            ).fetchall()
        ]
    logger.info(
        "source_preview_loaded user_id=%s notebook_id=%s source_id=%s chunks=%s",
        user["id"], notebook_id, source_id, len(chunks),
    )
    return render(
        request,
        "_source_preview.html",
        {"notebook": notebook, "source": source_with_diagnostics(source_row), "chunks": chunks},
    )


@app.get("/notebooks/{notebook_id}/_chat-empty", response_class=HTMLResponse)
def chat_empty_partial(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Return the center chat empty-state, refreshed after indexing.

    Triggered by `indexed-sources-changed` so the center pane flips from
    "Indexing in progress" to "Ask anything" the moment the first source
    finishes indexing — matching the left source rows and right Studio
    sections that already update live, instead of waiting for a page reload.
    """
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        sources = [
            dict(row)
            for row in conn.execute(
                "SELECT id, status FROM sources WHERE notebook_id = ? AND user_id = ?",
                (notebook_id, user["id"]),
            ).fetchall()
        ]
    indexed_sources = [s for s in sources if s["status"] == "indexed"]
    return render(
        request,
        "_chat_empty.html",
        {
            "notebook": notebook,
            "sources": sources,
            "indexed_sources": indexed_sources,
            # U16: starter questions now live in the chat empty-state, not Studio.
            "cached_suggestions": _cached_suggestions(notebook),
        },
    )


@app.post("/notebooks/{notebook_id}/suggestions", response_class=HTMLResponse)
async def notebook_suggestions(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Generate 4 starter questions from the notebook's indexed chunks."""
    notebook, rows, settings = await asyncio.to_thread(
        _suggestions_context, notebook_id, user["id"]
    )
    has_indexed = bool(rows)

    excerpts = [{"filename": r["filename"], "location": r["location"], "text": r["text"]} for r in rows]
    questions: list[str] = []
    error = ""
    if not has_indexed:
        error = ""
    elif not (settings or {}).get("chat_model"):
        error = i18n.t("flow.suggestions_no_llm")
    else:
        try:
            questions = await generate_starter_questions(
                excerpts,
                settings or {},
                usage_context={"user_id": user["id"], "notebook_id": notebook_id},
            )
            if not questions:
                error = i18n.t("flow.suggestions_empty")
        except Exception as exc:
            logger.exception("suggestions_failed user_id=%s notebook_id=%s", user["id"], notebook_id)
            error = friendly_error_message(exc, i18n.t("error.action_suggestions"))

    if questions:
        await asyncio.to_thread(_save_suggestions, notebook_id, questions)

    return render(
        request,
        "_suggestions.html",
        {"notebook": notebook, "questions": questions, "error": error, "has_indexed": has_indexed},
    )


#: How many notebook chunks the starter-question sampler collects before
#: `generate_starter_questions` narrows them further.
SUGGESTION_SAMPLE_SIZE = 24


def _suggestions_context(notebook_id: int, user_id: int):
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user_id)
        # Q1-8 sibling: this used to be `ORDER BY chunks.id DESC LIMIT 24`.
        # Chunk ids ascend with insertion, so that is the *end of the most
        # recently indexed source* -- for a transcript, its closing remarks --
        # and starter questions for a whole notebook were drawn from one
        # document's last pages. Sample per source instead, round-robin, so
        # every indexed source is represented and the questions describe the
        # notebook. Only ids are read in the first pass; the text of the
        # selected rows is fetched afterwards.
        index_rows = conn.execute(
            """
            SELECT chunks.id, chunks.source_id
            FROM chunks JOIN sources ON sources.id = chunks.source_id
            WHERE chunks.user_id = ? AND sources.notebook_id = ? AND sources.status = 'indexed'
            ORDER BY chunks.source_id ASC, chunks.chunk_index ASC
            """,
            (user_id, notebook_id),
        ).fetchall()
        selected_ids = _round_robin_chunk_ids(index_rows, SUGGESTION_SAMPLE_SIZE)
        rows = []
        if selected_ids:
            placeholders = ",".join("?" for _ in selected_ids)
            rows = conn.execute(
                f"""
                SELECT chunks.text, chunks.location, sources.filename
                FROM chunks JOIN sources ON sources.id = chunks.source_id
                WHERE chunks.id IN ({placeholders})
                ORDER BY chunks.source_id ASC, chunks.chunk_index ASC
                """,
                selected_ids,
            ).fetchall()
        settings = load_llm_settings(conn)
    return notebook, rows, settings


def _round_robin_chunk_ids(index_rows, limit: int) -> list[int]:
    """Pick up to `limit` chunk ids, spread within and across sources.

    Two levels of fairness, and both are needed: `spread_sample` inside a source
    stops one document's opening (or ending) from standing in for the whole of
    it, and the round-robin across sources stops one large document from
    crowding out every other one -- which a flat spread over the notebook would
    still allow, since it samples by position, not by source.
    """
    by_source: dict[int, list[int]] = {}
    for row in index_rows:
        by_source.setdefault(row["source_id"], []).append(row["id"])
    if not by_source:
        return []
    per_source = max(1, limit // len(by_source))
    pools = [spread_sample(ids, per_source, head=0) for ids in by_source.values()]
    selected: list[int] = []
    for position in range(max((len(pool) for pool in pools), default=0)):
        for pool in pools:
            if position < len(pool) and len(selected) < limit:
                selected.append(pool[position])
    return selected


def _save_suggestions(notebook_id: int, questions: list[str]) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE notebooks SET suggestions_json = ?, suggestions_at = CURRENT_TIMESTAMP WHERE id = ?",
            (dumps(questions), notebook_id),
        )


def _fetch_source_summaries(conn, notebook_id: int, user_id: int, source_ids: list[int] | None = None) -> list[dict]:
    """Return [{id, filename, summary}] for indexed sources in this notebook.

    ``source_ids=None`` means "every indexed source in the notebook"; an
    **empty list means an empty selection** and returns nothing. The distinction
    matters: treating `[]` as "all" would silently widen a tool's scope to
    sources the user deliberately deselected.

    For sources whose ``summary`` is empty, falls back to a 400-char snippet
    from the first chunk so briefing and comparison can still cover the source
    meaningfully.
    """
    if source_ids is not None and not source_ids:
        return []
    params: list = [notebook_id, user_id]
    where = "notebook_id = ? AND user_id = ? AND status = 'indexed'"
    if source_ids:
        placeholders = ",".join("?" for _ in source_ids)
        where += f" AND id IN ({placeholders})"
        params.extend(source_ids)
    rows = conn.execute(
        f"SELECT id, filename, summary FROM sources WHERE {where} ORDER BY filename",
        params,
    ).fetchall()
    results: list[dict] = []
    for row in rows:
        summary = (row["summary"] or "").strip()
        if not summary:
            fallback_row = conn.execute(
                "SELECT text FROM chunks WHERE source_id = ? ORDER BY chunk_index ASC LIMIT 1",
                (row["id"],),
            ).fetchone()
            if fallback_row and fallback_row["text"]:
                summary = (fallback_row["text"] or "").strip()[:400]
        if summary:
            results.append({"id": row["id"], "filename": row["filename"], "summary": summary})
    return results


def _render_briefing(
    request: Request,
    notebook: dict,
    *,
    briefing: str = "",
    error: str = "",
    has_indexed: bool = False,
    in_progress: bool = False,
):
    """Shared render helper so GET and POST always pass the same context shape."""
    return render(
        request,
        "_briefing.html",
        {
            "notebook": notebook,
            "briefing": briefing,
            "error": error,
            "has_indexed": has_indexed,
            "in_progress": in_progress,
        },
    )


def _briefing_state(notebook_id: int, user_id: int):
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user_id)
        has_indexed = bool(conn.execute(
            "SELECT 1 FROM sources WHERE notebook_id = ? AND user_id = ? AND status = 'indexed' LIMIT 1",
            (notebook_id, user_id),
        ).fetchone())
    return notebook, has_indexed, _cached_briefing(notebook)


def _briefing_generation_context(notebook_id: int, user_id: int):
    with connect() as conn:
        summaries = _fetch_source_summaries(conn, notebook_id, user_id)
        settings = load_llm_settings(conn) or {}
    return summaries, settings


def _save_briefing(notebook_id: int, briefing: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE notebooks SET briefing = ?, briefing_at = CURRENT_TIMESTAMP WHERE id = ?",
            (briefing, notebook_id),
        )


def _comparison_context(notebook_id: int, user_id: int, source_ids: list[int]):
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user_id)
        summaries = _fetch_source_summaries(conn, notebook_id, user_id, source_ids)
        settings = load_llm_settings(conn) or {}
    return notebook, summaries, settings


TOPIC_COMPARE_MAX_SOURCES = 3
SUMMARY_COMPARE_MAX_SOURCES = 10
NO_RELEVANT_TOPIC_EVIDENCE = "[NO_RELEVANT_TOPIC_EVIDENCE]"


def _topic_evidence(source: dict, retrieved: list[dict]) -> dict:
    """Adapt one source's retrieved chunks to the compare_sources input shape."""
    top_score = float(retrieved[0].get("score", 0.0)) if retrieved else 0.0
    excerpts = []
    if retrieved and top_score >= active_low_confidence_threshold():
        excerpts = [
            f"[{chunk.get('location') or 'source'}]\n{str(chunk.get('text') or '').strip()}"
            for chunk in retrieved
            if str(chunk.get("text") or "").strip()
        ]
    return {
        "id": source["id"],
        "filename": source["filename"],
        "summary": "\n\n".join(excerpts) or NO_RELEVANT_TOPIC_EVIDENCE,
        "evidence_count": len(excerpts),
    }


def _comparison_source_legend(sources: list[dict], topic: str) -> str:
    """Application-owned legend travels with the result into notes and exports."""
    lines = [f"### {i18n.t('tool.compare_legend')}", ""]
    for source in comparison_source_items(sources):
        # Keep filenames literal and on one line inside Markdown, including when
        # saved/exported. The renderer's existing sanitizer remains unchanged.
        filename = re.sub(r"([\\`*_\[\]<>])", r"\\\1", " ".join(source["filename"].split()))
        if not topic:
            evidence_status = i18n.t("tool.compare_summary_evidence")
        elif source["summary"] == NO_RELEVANT_TOPIC_EVIDENCE:
            evidence_status = i18n.t("tool.compare_missing_evidence")
        else:
            evidence_status = i18n.t("tool.compare_topic_evidence", count=source["evidence_count"])
        lines.append(f"- **[{source['reference']}] {filename}** — {evidence_status}")
    lines.extend(["", i18n.t("tool.compare_evidence_hint")])
    return "\n".join(lines)


async def _topic_comparison_evidence(
    topic: str,
    sources: list[dict],
    settings: dict[str, Any],
    *,
    user_id: int,
    notebook_id: int,
) -> list[dict]:
    """Run the existing retrieval pipeline once per authorised source."""
    evidence: list[dict] = []
    for source in sources:
        retrieved = await retrieve(
            topic,
            None,
            settings,
            [],
            user_id,
            [source["id"]],
            usage_context={
                "user_id": user_id,
                "notebook_id": notebook_id,
                "source_id": source["id"],
            },
        )
        evidence.append(_topic_evidence(source, retrieved))
    return evidence


@app.get("/notebooks/{notebook_id}/_briefing", response_class=HTMLResponse)
def briefing_partial(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Return the briefing section reflecting the current cache + indexed state.

    Triggered by `indexed-sources-changed` so add/delete updates the section without
    a page reload. Never calls the LLM — POST is for generation. If a POST
    is currently in flight (lock held), returns the in_progress placeholder
    so this GET response doesn't kick off a duplicate auto-fire.
    """
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        has_indexed = bool(conn.execute(
            "SELECT 1 FROM sources WHERE notebook_id = ? AND user_id = ? AND status = 'indexed' LIMIT 1",
            (notebook_id, user["id"]),
        ).fetchone())
    cached = _cached_briefing(notebook)
    in_progress = (not cached) and _briefing_locked(notebook_id)
    return _render_briefing(
        request, notebook,
        briefing=cached, has_indexed=has_indexed, in_progress=in_progress,
    )


@app.post("/notebooks/{notebook_id}/briefing", response_class=HTMLResponse)
async def notebook_briefing(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    force: int = 0,
):
    """Generate (or return cached) one-paragraph briefing across indexed sources.

    Concurrency: an in-process lock dedupes overlapping POSTs that fire when
    multiple sources finish indexing in close succession during a multi-file
    upload (each fires indexed-sources-changed → auto-fire POST). A waiter that
    arrives while the lock is held returns immediately with whichever state
    fits — cached if already written, otherwise the in_progress placeholder
    that polls until the lock clears.

    `?force=1` (sent by the *Regenerate* button) bypasses the cache check
    but still respects the lock so two simultaneous Regenerate clicks don't
    double-bill.
    """
    notebook, has_indexed, cached = await asyncio.to_thread(
        _briefing_state, notebook_id, user["id"]
    )

    # Fast paths that should never call the LLM:
    # 1. Non-forced request and we already have a fresh cache — just return it.
    # 2. Lock held by another in-flight POST — return cache or in_progress.
    if not force and cached:
        return _render_briefing(request, notebook, briefing=cached, has_indexed=has_indexed)
    if not _acquire_briefing_lock(notebook_id):
        logger.info("briefing_skipped_locked notebook_id=%s", notebook_id)
        return _render_briefing(
            request, notebook,
            briefing=cached, has_indexed=has_indexed,
            in_progress=not cached,
        )

    try:
        summaries, settings = await asyncio.to_thread(
            _briefing_generation_context, notebook_id, user["id"]
        )
        has_indexed = bool(summaries) or has_indexed

        briefing = ""
        error = ""
        if not summaries:
            error = ""  # nothing to brief; template falls back on has_indexed
        elif not settings.get("chat_model"):
            error = i18n.t("flow.briefing_no_llm")
        else:
            try:
                briefing = await generate_briefing(
                    summaries,
                    settings,
                    usage_context={"user_id": user["id"], "notebook_id": notebook_id},
                )
                if not briefing:
                    error = i18n.t("flow.briefing_empty")
            except Exception as exc:
                logger.exception("briefing_failed user_id=%s notebook_id=%s", user["id"], notebook_id)
                error = friendly_error_message(exc, i18n.t("error.action_briefing"))

        if briefing:
            await asyncio.to_thread(_save_briefing, notebook_id, briefing)

        return _render_briefing(
            request, notebook,
            briefing=briefing, error=error, has_indexed=has_indexed,
        )
    finally:
        _release_briefing_lock(notebook_id)


@app.post("/notebooks/{notebook_id}/compare", response_class=HTMLResponse)
async def notebook_compare(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    source_ids: list[int] = Form(default=[]),
    focus: str = Form(default=""),
):
    """Compare source summaries, or topic-retrieved evidence when focus is set."""
    topic = focus.strip()
    selected_ids = [sid for sid in source_ids if isinstance(sid, int)]
    if topic:
        await asyncio.to_thread(
            record_ai_safety_events,
            text=topic,
            event_type="input_scan",
            surface="tool.compare_focus",
            context={"user_id": user["id"], "notebook_id": notebook_id},
            metadata={"source_count": len(selected_ids)},
        )
    if len(selected_ids) < 2:
        return render(
            request,
            "_compare_result.html",
            {
                "notebook_id": notebook_id,
                "comparison": "",
                "error": i18n.t("flow.compare_need_2"),
                "filenames": [],
                "focus": topic,
            },
            status_code=400,
        )
    notebook, summaries, settings = await asyncio.to_thread(
        _comparison_context, notebook_id, user["id"], selected_ids
    )

    if len(summaries) < 2:
        return render(
            request,
            "_compare_result.html",
            {
                "notebook_id": notebook_id,
                "comparison": "",
                "error": i18n.t("flow.compare_need_2_content"),
                "filenames": [s["filename"] for s in summaries],
                "focus": topic,
            },
            status_code=400,
        )
    max_sources = TOPIC_COMPARE_MAX_SOURCES if topic else SUMMARY_COMPARE_MAX_SOURCES
    if len(summaries) > max_sources:
        return render(
            request,
            "_compare_result.html",
            {
                "notebook_id": notebook_id,
                "comparison": "",
                "error": i18n.t(
                    "flow.compare_topic_too_many" if topic else "flow.compare_summary_too_many",
                    count=max_sources,
                ),
                "filenames": [s["filename"] for s in summaries],
                "focus": topic,
            },
            status_code=400,
        )
    if not settings.get("chat_model"):
        return render(
            request,
            "_compare_result.html",
            {
                "notebook_id": notebook_id,
                "comparison": "",
                "error": i18n.t("flow.compare_no_llm"),
                "filenames": [s["filename"] for s in summaries],
                "focus": topic,
            },
            status_code=400,
        )

    error = ""
    comparison = ""
    try:
        compare_inputs = summaries
        if topic:
            compare_inputs = await _topic_comparison_evidence(
                topic,
                summaries,
                settings,
                user_id=user["id"],
                notebook_id=notebook_id,
            )
        comparison = await compare_sources(
            compare_inputs,
            topic,
            settings,
            usage_context={"user_id": user["id"], "notebook_id": notebook_id},
        )
        if not comparison:
            error = i18n.t("flow.compare_empty")
        else:
            comparison = f"{_comparison_source_legend(compare_inputs, topic)}\n\n{comparison}"
    except Exception as exc:
        logger.exception("compare_failed user_id=%s notebook_id=%s sources=%s", user["id"], notebook_id, len(summaries))
        error = friendly_error_message(exc, i18n.t("error.action_compare"))

    logger.info(
        "compare_completed user_id=%s notebook_id=%s sources=%s focus_chars=%s chars=%s",
        user["id"], notebook_id, len(summaries), len(topic), len(comparison),
    )
    return render(
        request,
        "_compare_result.html",
        {
            "notebook_id": notebook_id,
            "comparison": comparison,
            "error": error,
            "filenames": [s["filename"] for s in summaries],
            "focus": topic,
        },
    )


@app.post("/notebooks/{notebook_id}/notes/add", response_class=HTMLResponse)
def add_note(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    title: str = Form(""),
    content: str = Form(...),
    kind: str = Form("note"),
):
    """Create a raw note (no source message). Used by Save-to-shelf on tool results."""
    cleaned_content = (content or "").strip()
    if not cleaned_content:
        raise HTTPException(status_code=400, detail=i18n.t("error.note_empty"))
    cleaned_title = " ".join((title or "").split())[:80] or "已儲存筆記"
    # The kind only ever comes from our own templates, so an unknown value means
    # a bug rather than user input: keep the note, log it, badge it generically.
    cleaned_kind = kind if kind in SAVABLE_NOTE_KINDS else "note"
    if cleaned_kind != kind:
        logger.warning("note_kind_rejected user_id=%s notebook_id=%s kind=%r", user["id"], notebook_id, kind)
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        cursor = conn.execute(
            "INSERT INTO notes (notebook_id, user_id, title, content, kind) VALUES (?, ?, ?, ?, ?)",
            (notebook_id, user["id"], cleaned_title, cleaned_content, cleaned_kind),
        )
        note_id = cursor.lastrowid
        touch_notebook(conn, notebook_id)
        notes = [dict(r) for r in conn.execute(
            "SELECT * FROM notes WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
            (notebook_id, user["id"]),
        ).fetchall()]
    record_audit_event(
        request,
        user,
        "note_added",
        "note",
        note_id,
        {"notebook_id": notebook_id, "title": cleaned_title, "content_chars": len(cleaned_content), "kind": cleaned_kind},
        "normal",
    )
    logger.info("note_added user_id=%s notebook_id=%s chars=%s", user["id"], notebook_id, len(cleaned_content))
    return render(request, "_notes_section.html", {"notebook": notebook, "notes": notes})


@app.post(
    "/notebooks/{notebook_id}/chat/{conversation_id}/messages/{message_id}/feedback",
    response_class=HTMLResponse,
)
def submit_answer_feedback(
    request: Request,
    notebook_id: int,
    conversation_id: int,
    message_id: int,
    user: Annotated[dict, Depends(require_login)],
    rating: str = Form(...),
    reasons: Annotated[list[str], Form()] = [],
    other_reason: str = Form(""),
):
    """Record this user's rating of one assistant answer (E3a).

    Feedback never blocks or alters the answer flow: it is a separate POST that
    swaps its own fragment. Submitting again updates the existing row rather
    than adding a second one, so the admin totals stay honest.
    """
    if not config.feedback.enabled:
        raise HTTPException(status_code=404)
    normalized_rating = feedback_lib.normalize_rating(rating)
    if normalized_rating is None:
        raise HTTPException(status_code=400, detail=i18n.t("feedback.invalid_rating"))
    normalized_reasons = feedback_lib.normalize_reasons(reasons, normalized_rating)
    normalized_other = feedback_lib.normalize_other_reason(other_reason, normalized_reasons)
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        message = conn.execute(
            """
            SELECT m.id, m.metadata_json
            FROM messages m JOIN conversations c ON c.id = m.conversation_id
            WHERE m.id = ? AND m.user_id = ? AND m.role = 'assistant'
              AND m.conversation_id = ? AND c.notebook_id = ? AND c.user_id = ?
            """,
            (message_id, user["id"], conversation_id, notebook_id, user["id"]),
        ).fetchone()
        if message is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.message_not_found"))
        settings = load_llm_settings(conn) or {}
        try:
            message_metadata = loads(message["metadata_json"] or "{}")
        except ValueError:
            message_metadata = {}
        feedback_lib.save_feedback(
            conn,
            message_id=message_id,
            user_id=user["id"],
            notebook_id=notebook_id,
            conversation_id=conversation_id,
            rating=normalized_rating,
            reasons=normalized_reasons,
            other_reason=normalized_other,
            context=feedback_lib.freeze_context(
                message_metadata,
                active_retrieval_params(),
                chat_model=settings.get("chat_model", ""),
            ),
        )
        conn.commit()
        current = feedback_lib.get_feedback(conn, message_id, user["id"])
    # Identifiers and counts only — never the free-text reason itself.
    record_audit_event(
        request,
        user,
        "answer_feedback_submitted",
        "message",
        message_id,
        {
            "notebook_id": notebook_id,
            "rating": normalized_rating,
            "reasons": normalized_reasons,
            "other_reason_chars": len(normalized_other),
        },
    )
    return render(
        request,
        "_feedback.html",
        {
            "notebook": {"id": notebook_id},
            "conversation": {"id": conversation_id},
            "message": {"id": message_id},
            "feedback": current,
            "feedback_saved": True,
        },
    )


@app.post("/notebooks/{notebook_id}/notes/pin", response_class=HTMLResponse)
def pin_note(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    message_id: int = Form(...),
):
    """Pin an assistant message into the notebook's notes section."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        message = conn.execute(
            """
            SELECT m.id, m.content, m.conversation_id, c.title, c.notebook_id
            FROM messages m JOIN conversations c ON c.id = m.conversation_id
            WHERE m.id = ? AND m.user_id = ? AND m.role = 'assistant' AND c.notebook_id = ?
            """,
            (message_id, user["id"], notebook_id),
        ).fetchone()
        if message is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.message_not_found"))
        # Idempotent: pinning the same message twice is a no-op.
        existing = conn.execute(
            "SELECT id FROM notes WHERE notebook_id = ? AND source_message_id = ?",
            (notebook_id, message_id),
        ).fetchone()
        note_id = existing["id"] if existing else None
        created = False
        if existing is None:
            # Prefer the user question that prompted this assistant reply as
            # the note title (matches NotebookLM). Falls back to the
            # conversation title if no preceding user message exists.
            prompting = conn.execute(
                """
                SELECT content FROM messages
                WHERE conversation_id = ? AND user_id = ? AND role = 'user' AND id < ?
                ORDER BY id DESC LIMIT 1
                """,
                (message["conversation_id"], user["id"], message_id),
            ).fetchone()
            raw_title = (prompting["content"] if prompting else None) or message["title"] or "Pinned note"
            title = " ".join(raw_title.split())[:80]
            cursor = conn.execute(
                "INSERT INTO notes (notebook_id, user_id, title, content, source_message_id, kind) "
                "VALUES (?, ?, ?, ?, ?, 'pinned')",
                (notebook_id, user["id"], title, message["content"], message_id),
            )
            note_id = cursor.lastrowid
            created = True
            touch_notebook(conn, notebook_id)
        notes = [dict(r) for r in conn.execute(
            "SELECT * FROM notes WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
            (notebook_id, user["id"]),
        ).fetchall()]
    record_audit_event(
        request,
        user,
        "note_pinned",
        "note",
        note_id,
        {"notebook_id": notebook_id, "source_message_id": message_id, "created": created},
        "normal",
    )
    logger.info("note_pinned user_id=%s notebook_id=%s message_id=%s", user["id"], notebook_id, message_id)
    return render(request, "_notes_section.html", {"notebook": notebook, "notes": notes})


@app.post("/notebooks/{notebook_id}/notes/{note_id}/delete", response_class=HTMLResponse)
def delete_note(
    request: Request,
    notebook_id: int,
    note_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Delete a pinned note and return the refreshed notes section.

    Also broadcasts a `pin-cleared` HTMX event with the source message id so
    the matching pin button in the chat resets from "Pinned" back to "Pin".
    """
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        # SQLite 3.35+ RETURNING saves a separate SELECT round-trip.
        deleted = conn.execute(
            "DELETE FROM notes WHERE id = ? AND notebook_id = ? AND user_id = ? RETURNING source_message_id",
            (note_id, notebook_id, user["id"]),
        ).fetchone()
        if deleted is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.note_not_found"))
        source_message_id = deleted["source_message_id"]
        notes = [dict(r) for r in conn.execute(
            "SELECT * FROM notes WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
            (notebook_id, user["id"]),
        ).fetchall()]
    record_audit_event(
        request,
        user,
        "note_deleted",
        "note",
        note_id,
        {"notebook_id": notebook_id, "source_message_id": source_message_id},
        "high",
    )
    logger.info("note_deleted user_id=%s notebook_id=%s note_id=%s message_id=%s", user["id"], notebook_id, note_id, source_message_id)
    response = render(request, "_notes_section.html", {"notebook": notebook, "notes": notes})
    if source_message_id is not None:
        response.headers["HX-Trigger"] = dumps({"pin-cleared": {"message_id": source_message_id}})
    return response


@app.post("/notebooks/{notebook_id}/notes/{note_id}/edit", response_class=HTMLResponse)
def edit_note(
    request: Request,
    notebook_id: int,
    note_id: int,
    user: Annotated[dict, Depends(require_login)],
    title: str = Form(""),
    content: str = Form(...),
):
    """Update a note's title/content in place (U8) and return the refreshed shelf."""
    cleaned_content = (content or "").strip()
    if not cleaned_content:
        raise HTTPException(status_code=400, detail=i18n.t("error.note_empty"))
    cleaned_title = " ".join((title or "").split())[:80]
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        updated = conn.execute(
            "UPDATE notes SET title = ?, content = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND notebook_id = ? AND user_id = ? RETURNING id",
            (cleaned_title, cleaned_content, note_id, notebook_id, user["id"]),
        ).fetchone()
        if updated is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.note_not_found"))
        notes = [dict(r) for r in conn.execute(
            "SELECT * FROM notes WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
            (notebook_id, user["id"]),
        ).fetchall()]
    record_audit_event(
        request,
        user,
        "note_edited",
        "note",
        note_id,
        {"notebook_id": notebook_id, "title": cleaned_title, "content_chars": len(cleaned_content)},
        "normal",
    )
    logger.info("note_edited user_id=%s notebook_id=%s note_id=%s chars=%s", user["id"], notebook_id, note_id, len(cleaned_content))
    return render(request, "_notes_section.html", {"notebook": notebook, "notes": notes})


@app.post("/notebooks/{notebook_id}/chat/{conversation_id}/delete")
def delete_conversation(
    request: Request,
    notebook_id: int,
    conversation_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Delete a conversation and its messages within a notebook."""
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        convo = conn.execute(
            """
            SELECT c.title, COUNT(m.id) AS message_count
            FROM conversations c LEFT JOIN messages m ON m.conversation_id = c.id AND m.user_id = c.user_id
            WHERE c.id = ? AND c.notebook_id = ? AND c.user_id = ?
            GROUP BY c.id
            """,
            (conversation_id, notebook_id, user["id"]),
        ).fetchone()
        if convo is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.conversation_not_found"))
        result = conn.execute(
            "DELETE FROM conversations WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (conversation_id, notebook_id, user["id"]),
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail=i18n.t("error.conversation_not_found"))
        touch_notebook(conn, notebook_id)
    record_audit_event(
        request,
        user,
        "conversation_deleted",
        "conversation",
        conversation_id,
        {"notebook_id": notebook_id, "title": convo["title"], "message_count": convo["message_count"]},
        "high",
    )
    logger.info("conversation_deleted user_id=%s notebook_id=%s conversation_id=%s", user["id"], notebook_id, conversation_id)
    return RedirectResponse(f"/notebooks/{notebook_id}", status_code=303)


@app.post("/notebooks/{notebook_id}/chat/{conversation_id}/rename")
def rename_conversation(
    request: Request,
    notebook_id: int,
    conversation_id: int,
    user: Annotated[dict, Depends(require_login)],
    title: str = Form(...),
):
    """Rename one conversation within a notebook."""
    clean_title = " ".join(title.split())[:80] or "新對話"
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        result = conn.execute(
            """
            UPDATE conversations
            SET title = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND notebook_id = ? AND user_id = ?
            """,
            (clean_title, conversation_id, notebook_id, user["id"]),
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail=i18n.t("error.conversation_not_found"))
        touch_notebook(conn, notebook_id)
    record_audit_event(
        request,
        user,
        "conversation_renamed",
        "conversation",
        conversation_id,
        {"notebook_id": notebook_id, "title": clean_title},
        "normal",
    )
    logger.info("conversation_renamed user_id=%s notebook_id=%s conversation_id=%s", user["id"], notebook_id, conversation_id)
    return RedirectResponse(f"/notebooks/{notebook_id}?conversation_id={conversation_id}", status_code=303)


@app.post("/notebooks/{notebook_id}/chat/new")
def new_conversation(request: Request, notebook_id: int, user: Annotated[dict, Depends(require_login)]):
    """Create an empty conversation scoped to a notebook."""
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        cursor = conn.execute(
            "INSERT INTO conversations (user_id, notebook_id, title) VALUES (?, ?, '新對話')",
            (user["id"], notebook_id),
        )
        conversation_id = cursor.lastrowid
        touch_notebook(conn, notebook_id)
    record_audit_event(
        request,
        user,
        "conversation_created",
        "conversation",
        conversation_id,
        {"notebook_id": notebook_id},
        "normal",
    )
    logger.info("conversation_created user_id=%s notebook_id=%s conversation_id=%s", user["id"], notebook_id, conversation_id)
    return RedirectResponse(f"/notebooks/{notebook_id}?conversation_id={conversation_id}", status_code=303)


def _normalize_conversation_id(value: str | int | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    return int(text) if text else None


# `source_scope` form value the ask form sends when the user chose sources in
# the Sources pane. Without it (no-JS form, older client) an empty `source_ids`
# means "the whole notebook"; with it, an empty list is the user's explicit
# "none" and is refused rather than widened.
SOURCE_SCOPE_SELECTED = "selected"


def _resolve_question_scope(
    conn, notebook_id: int, user_id: int, source_ids: list[int], source_scope: str
) -> str | None:
    """Narrow ``source_ids`` in place to this notebook; return a refusal text or None.

    Retrieval can only be kept inside a notebook through source ids (chunks and
    Chroma metadata carry no notebook_id), so this is the single place that
    turns whatever the client sent into ids that provably belong to *this*
    notebook. It never widens past the notebook: see docs/SECURITY.md.
    """
    if source_ids:
        placeholders = ",".join("?" for _ in source_ids)
        allowed = {
            row["id"]
            for row in conn.execute(
                f"SELECT id FROM sources WHERE notebook_id = ? AND user_id = ? AND id IN ({placeholders})",
                (notebook_id, user_id, *source_ids),
            ).fetchall()
        }
        submitted = len(source_ids)
        source_ids[:] = [sid for sid in source_ids if sid in allowed]
        if not source_ids:
            logger.warning(
                "chat_scope_rejected reason=all_invalid user_id=%s notebook_id=%s submitted=%s",
                user_id, notebook_id, submitted,
            )
            return i18n.t("chat.scope_invalid")
        return None
    if source_scope == SOURCE_SCOPE_SELECTED:
        logger.info("chat_scope_rejected reason=none_selected user_id=%s notebook_id=%s", user_id, notebook_id)
        return i18n.t("chat.scope_none_selected")
    source_ids[:] = [
        row["id"]
        for row in conn.execute(
            "SELECT id FROM sources WHERE notebook_id = ? AND user_id = ? AND status = 'indexed' ORDER BY id",
            (notebook_id, user_id),
        ).fetchall()
    ]
    return None


def _prepare_question(
    notebook_id: int,
    user: dict,
    question: str,
    conversation_id: int | None,
    source_ids: list[int],
    source_scope: str = "",
) -> tuple[int, list[dict[str, str]], dict[str, Any], str | None]:
    """Persist the user question and return context needed to answer it.

    ``source_ids`` is narrowed in place to this notebook's sources (see
    ``_resolve_question_scope``). The last element is a user-facing refusal
    when the submitted scope is unusable; the caller then saves it as the
    answer and skips retrieval entirely.
    """
    with connect() as conn:
        get_notebook(conn, notebook_id, user["id"])
        scope_error = _resolve_question_scope(conn, notebook_id, user["id"], source_ids, source_scope)

        logger.info(
            "chat_question_received user_id=%s notebook_id=%s conversation_id=%s selected_sources=%s question_chars=%s",
            user["id"], notebook_id, conversation_id, len(source_ids), len(question),
        )

        if conversation_id is None:
            cursor = conn.execute(
                "INSERT INTO conversations (user_id, notebook_id, title) VALUES (?, ?, ?)",
                (user["id"], notebook_id, question[:80]),
            )
            conversation_id = cursor.lastrowid
        else:
            convo = conn.execute(
                "SELECT id FROM conversations WHERE id = ? AND notebook_id = ? AND user_id = ?",
                (conversation_id, notebook_id, user["id"]),
            ).fetchone()
            if convo is None:
                raise HTTPException(status_code=404, detail=i18n.t("error.conversation_not_found"))
        conn.execute(
            "INSERT INTO messages (conversation_id, user_id, role, content) VALUES (?, ?, 'user', ?)",
            (conversation_id, user["id"], question),
        )
        history = [
            {"role": row["role"], "content": row["content"]}
            for row in conn.execute(
                """
                SELECT role, content
                FROM messages
                WHERE conversation_id = ? AND user_id = ? AND id NOT IN (
                    SELECT MAX(id) FROM messages WHERE conversation_id = ? AND user_id = ?
                )
                ORDER BY created_at DESC, id DESC
                LIMIT 6
                """,
                (conversation_id, user["id"], conversation_id, user["id"]),
            ).fetchall()
        ]
        history.reverse()
        settings = load_llm_settings(conn)
    return conversation_id, history, settings or {}, scope_error


def _effective_domain_context(
    notebook_id: int,
    user_id: int,
    question: str,
    history: list[dict[str, str]],
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Load one owner-scoped, validated E2 runtime view for this question."""
    with connect() as conn:
        # Pin config + hints to one WAL read snapshot so a concurrent owner edit
        # cannot mix a new revision with an old hint list for this question.
        conn.execute("BEGIN")
        get_notebook(conn, notebook_id, user_id)
        live_config = load_domain_config(conn, notebook_id)
    snapshot = snapshot_domain_config(live_config, use_hints=True, use_answer_policy=True)
    match_text = "\n".join(
        [
            *(str(item.get("content") or "") for item in history[-6:] if item.get("role") == "user"),
            question,
        ]
    )
    matched_hints = (
        match_domain_hints(match_text, snapshot.get("hints", []))
        if snapshot.get("hints_enabled")
        else []
    )
    summary = domain_config_summary(snapshot)
    metadata = {
        "domain_config_revision": summary["revision"],
        "domain_hints_enabled": summary["hints_enabled"],
        "answer_policy_enabled": summary["answer_policy_enabled"],
        "matched_hint_count": len(matched_hints),
    }
    return snapshot, matched_hints, metadata


async def _answer_question(
    question: str,
    settings: dict[str, Any],
    history: list[dict[str, str]],
    user_id: int,
    notebook_id: int,
    conversation_id: int,
    source_ids: list[int],
) -> tuple[str, list[dict], dict[str, Any]]:
    """Run retrieval and non-streaming answer generation."""
    metadata: dict[str, Any] = {}
    usage_context = {"user_id": user_id, "notebook_id": notebook_id, "conversation_id": conversation_id}
    domain_snapshot, matched_hints, domain_metadata = await asyncio.to_thread(
        _effective_domain_context, notebook_id, user_id, question, history
    )
    metadata.update(domain_metadata)
    retrieve_started = time.perf_counter()
    # Empty only when the notebook has no indexed source yet: nothing to search,
    # so abstain below rather than trip retrieve()'s unscoped-call guard.
    retrieved = await retrieve(
        question,
        None,
        settings,
        history,
        user_id,
        source_ids,
        usage_context=usage_context,
        domain_hints=matched_hints,
    ) if source_ids else []
    metadata["retrieval_ms"] = round((time.perf_counter() - retrieve_started) * 1000, 1)
    metadata["retrieved_chunks"] = len(retrieved)
    top_score = float(retrieved[0].get("score", 0.0)) if retrieved else 0.0
    if retrieved:
        metadata["top_score"] = round(top_score, 3)

    threshold = active_low_confidence_threshold()
    if not retrieved or top_score < threshold:
        metadata["outcome"] = "low_confidence" if retrieved else "no_retrieval"
        metadata["threshold"] = threshold
        logger.info(
            "chat_no_retrieval_results user_id=%s top_score=%.3f threshold=%.2f",
            user_id, top_score, threshold,
        )
        return i18n.t("chat.abstain"), [], metadata

    generate_started = time.perf_counter()
    answer_state: dict[str, Any] = {}
    result = await generate_answer_result(
        question,
        retrieved,
        settings,
        usage_context=usage_context,
        answer_policy=str(domain_snapshot.get("answer_policy") or ""),
        answer_notes=matched_answer_notes(matched_hints),
        spreadsheet_guard=spreadsheet_answer_guard(retrieved),
        result_state=answer_state,
    )
    answer = i18n.t("chat.abstain") if result.abstained else result.text
    # O6: evidence dropped to fit the window is the one degradation that looks
    # identical to a good answer, so it has to reach the debug pane.
    if answer_state.get("dropped_chunks"):
        metadata["dropped_chunks"] = int(answer_state["dropped_chunks"])
    metadata["generation_ms"] = round((time.perf_counter() - generate_started) * 1000, 1)
    metadata["answer_chars"] = len(answer)
    citations = [] if result.abstained else _referenced_citations(answer, retrieved)
    metadata["outcome"] = "abstained" if result.abstained else "answered"
    return answer, citations, metadata


def _referenced_citations(answer: str, retrieved: list[dict]) -> list[dict]:
    all_citations = citation_payload(retrieved)
    referenced = {int(m.group(1)) for m in CITATION_MARKER_RE.finditer(answer)}
    return [c for c in all_citations if c["index"] in referenced] if referenced else all_citations


def _save_assistant_message(
    notebook_id: int,
    user_id: int,
    conversation_id: int,
    question: str,
    answer: str,
    citations: list[dict],
    metadata: dict[str, Any],
) -> int:
    with connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO messages (conversation_id, user_id, role, content, citations_json, metadata_json)
            VALUES (?, ?, 'assistant', ?, ?, ?)
            """,
            (conversation_id, user_id, answer, dumps(citations), dumps(metadata)),
        )
        conn.execute(
            """
            UPDATE conversations
            SET title = CASE WHEN title IN ('New conversation', '新對話') THEN ? ELSE title END,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            (question[:80], conversation_id, user_id),
        )
        touch_notebook(conn, notebook_id)
        return int(cursor.lastrowid)


def _llm_usage_event_watermark() -> int:
    with connect() as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) AS last_id FROM llm_usage_events").fetchone()
    return int(row["last_id"] if row else 0)


def _attach_usage_events_to_message(
    *,
    user_id: int,
    notebook_id: int,
    conversation_id: int,
    message_id: int,
    after_event_id: int,
    call_types: tuple[str, ...],
) -> None:
    placeholders = ",".join("?" for _ in call_types)
    with connect() as conn:
        conn.execute(
            f"""
            UPDATE llm_usage_events
            SET message_id = ?
            WHERE id > ?
              AND user_id = ?
              AND notebook_id = ?
              AND conversation_id = ?
              AND message_id IS NULL
              AND call_type IN ({placeholders})
            """,
            (message_id, after_event_id, user_id, notebook_id, conversation_id, *call_types),
        )


def _messages_context(notebook_id: int, user_id: int, conversation_id: int) -> dict[str, Any]:
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user_id)
        llm_status = llm_settings_status(conn)
        convo_row = conn.execute(
            "SELECT * FROM conversations WHERE id = ? AND user_id = ?",
            (conversation_id, user_id),
        ).fetchone()
        rows = conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC LIMIT 201",
            (conversation_id, user_id),
        ).fetchall()
        pinned_message_ids = {
            r["source_message_id"]
            for r in conn.execute(
                "SELECT source_message_id FROM notes WHERE notebook_id = ? AND user_id = ? AND source_message_id IS NOT NULL",
                (notebook_id, user_id),
            ).fetchall()
        }
    recent = [dict(r) for r in rows]
    rendered = [message_with_citations(row) for row in reversed(recent[:200])]
    with connect() as conn:
        message_feedback = feedback_lib.feedback_for_messages(conn, [m["id"] for m in rendered], user_id)
    return {
        "notebook": notebook,
        "conversation": dict(convo_row) if convo_row else None,
        "messages": rendered,
        "messages_truncated": len(recent) > 200,
        "pinned_message_ids": pinned_message_ids,
        "message_feedback": message_feedback,
        "feedback_enabled": config.feedback.enabled,
        "llm_status": llm_status,
    }


def _render_messages_partial(request: Request, notebook_id: int, user_id: int, conversation_id: int, *, oob: bool) -> HTMLResponse:
    return render(request, "_messages.html", {**_messages_context(notebook_id, user_id, conversation_id), "oob": oob})


async def _render_messages_partial_async(
    request: Request,
    notebook_id: int,
    user_id: int,
    conversation_id: int,
    *,
    oob: bool,
) -> HTMLResponse:
    context = await asyncio.to_thread(_messages_context, notebook_id, user_id, conversation_id)
    return render(request, "_messages.html", {**context, "oob": oob})


def sse_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {dumps(data)}\n\n"


@app.post("/notebooks/{notebook_id}/chat/ask")
async def ask(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    question: str = Form(...),
    conversation_id: str | None = Form(None),
    source_ids: list[int] = Form(default=[]),
    source_scope: str = Form(default=""),
):
    """Persist a user question within a notebook, run retrieval, and save the assistant answer.

    Responds two ways (U1): HTMX requests get just the messages partial (no
    full page reload, URL updated via HX-Push-Url); plain form posts keep the
    original 303 redirect as the no-JS fallback.
    """
    question = question.strip()
    conversation_id = _normalize_conversation_id(conversation_id)
    if not question:
        return RedirectResponse(f"/notebooks/{notebook_id}", status_code=303)

    metadata: dict[str, Any] = {}
    usage_watermark = await asyncio.to_thread(_llm_usage_event_watermark)
    try:
        conversation_id, history, settings, scope_error = await asyncio.to_thread(
            _prepare_question, notebook_id, user, question, conversation_id, source_ids, source_scope
        )
        await asyncio.to_thread(
            record_ai_safety_events,
            text=question,
            event_type="input_scan",
            surface="chat.ask",
            context={"user_id": user["id"], "notebook_id": notebook_id, "conversation_id": conversation_id},
            metadata={"source_count": len(source_ids)},
        )
        if scope_error:
            answer, citations, metadata = scope_error, [], {"outcome": "scope_rejected"}
        else:
            answer, citations, metadata = await _answer_question(
                question, settings, history, user["id"], notebook_id, conversation_id, source_ids
            )
    except HTTPException:
        raise
    except Exception as exc:
        if conversation_id is None:
            conversation_id, _history, _settings, _scope_error = await asyncio.to_thread(
                _prepare_question, notebook_id, user, question, None, source_ids, source_scope
            )
        answer = friendly_error_message(exc, i18n.t("error.action_answer"))
        citations = []
        metadata["outcome"] = "error"
        metadata["error"] = str(exc)[:200]
        logger.exception("chat_failed user_id=%s notebook_id=%s conversation_id=%s", user["id"], notebook_id, conversation_id)

    assistant_message_id = await asyncio.to_thread(
        _save_assistant_message,
        notebook_id,
        user["id"],
        conversation_id,
        question,
        answer,
        citations,
        metadata,
    )
    await asyncio.to_thread(
        _attach_usage_events_to_message,
        user_id=user["id"],
        notebook_id=notebook_id,
        conversation_id=conversation_id,
        message_id=assistant_message_id,
        after_event_id=usage_watermark,
        call_types=("answer",),
    )

    if request.headers.get("HX-Request") == "true":
        response = await _render_messages_partial_async(
            request, notebook_id, user["id"], conversation_id, oob=True
        )
        response.headers["HX-Push-Url"] = f"/notebooks/{notebook_id}?conversation_id={conversation_id}"
        return response
    return RedirectResponse(f"/notebooks/{notebook_id}?conversation_id={conversation_id}", status_code=303)


@app.post("/notebooks/{notebook_id}/chat/ask-stream")
async def ask_stream(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    question: str = Form(...),
    conversation_id: str | None = Form(None),
    source_ids: list[int] = Form(default=[]),
    source_scope: str = Form(default=""),
):
    """Stream a chat answer while preserving the saved message/citation flow."""
    question = question.strip()
    normalized_conversation_id = _normalize_conversation_id(conversation_id)
    if not question:
        raise HTTPException(status_code=400, detail=i18n.t("error.question_empty"))

    async def events():
        conversation = normalized_conversation_id
        metadata: dict[str, Any] = {}
        citations: list[dict] = []
        answer = ""
        usage_watermark = 0
        # 只有 _prepare_question 回傳之後，`conversation` 才是確認過屬於這位使用者的
        # 對話；在那之前它只是請求帶來的 id，錯誤處理不能拿它寫入任何東西。
        conversation_verified = False
        try:
            conversation, history, settings, scope_error = await asyncio.to_thread(
                _prepare_question, notebook_id, user, question, conversation, source_ids, source_scope
            )
            conversation_verified = True
            usage_watermark = await asyncio.to_thread(_llm_usage_event_watermark)
            usage_context = {"user_id": user["id"], "notebook_id": notebook_id, "conversation_id": conversation}
            await asyncio.to_thread(
                record_ai_safety_events,
                text=question,
                event_type="input_scan",
                surface="chat.ask_stream",
                context=usage_context,
                metadata={"source_count": len(source_ids)},
            )
            yield sse_event("init", {"conversation_id": conversation, "url": f"/notebooks/{notebook_id}?conversation_id={conversation}"})
            if scope_error:
                # Unusable scope: refuse without retrieving, never widen.
                answer = scope_error
                metadata["outcome"] = "scope_rejected"
                yield sse_event("chunk", {"text": answer})
            else:
                yield sse_event("status", {"text": i18n.t("js.retrieving")})

                domain_snapshot, matched_hints, domain_metadata = await asyncio.to_thread(
                    _effective_domain_context, notebook_id, user["id"], question, history
                )
                metadata.update(domain_metadata)
                retrieve_started = time.perf_counter()
                # Empty only when the notebook has nothing indexed yet (see ask()).
                retrieved = await retrieve(
                    question,
                    None,
                    settings,
                    history,
                    user["id"],
                    source_ids,
                    usage_context=usage_context,
                    domain_hints=matched_hints,
                ) if source_ids else []
                metadata["retrieval_ms"] = round((time.perf_counter() - retrieve_started) * 1000, 1)
                metadata["retrieved_chunks"] = len(retrieved)
                top_score = float(retrieved[0].get("score", 0.0)) if retrieved else 0.0
                if retrieved:
                    metadata["top_score"] = round(top_score, 3)

                if not retrieved or top_score < active_low_confidence_threshold():
                    answer = i18n.t("chat.abstain")
                    metadata["outcome"] = "low_confidence" if retrieved else "no_retrieval"
                    metadata["threshold"] = active_low_confidence_threshold()
                    yield sse_event("chunk", {"text": answer})
                else:
                    yield sse_event("status", {"text": i18n.t("js.generating")})
                    generate_started = time.perf_counter()
                    result_state: dict[str, Any] = {}
                    async for piece in generate_answer_stream(
                        question,
                        retrieved,
                        settings,
                        usage_context=usage_context,
                        answer_policy=str(domain_snapshot.get("answer_policy") or ""),
                        answer_notes=matched_answer_notes(matched_hints),
                        spreadsheet_guard=spreadsheet_answer_guard(retrieved),
                        abstain_text=i18n.t("chat.abstain"),
                        result_state=result_state,
                    ):
                        # The stream classified an abstention after it had already
                        # shown text. Clear the client's buffer before appending the
                        # refusal, so the ungrounded preamble does not linger until
                        # the final `done` swap.
                        if result_state.get("dropped_chunks"):
                            metadata["dropped_chunks"] = int(result_state["dropped_chunks"])
                        if result_state.pop("discard_stream", False):
                            answer = ""
                            yield sse_event("discard", {})
                        answer += piece
                        yield sse_event("chunk", {"text": piece})
                    metadata["generation_ms"] = round((time.perf_counter() - generate_started) * 1000, 1)
                    abstained = bool(result_state.get("abstained"))
                    if abstained:
                        answer = i18n.t("chat.abstain")
                    metadata["answer_chars"] = len(answer)
                    citations = [] if abstained else _referenced_citations(answer, retrieved)
                    metadata["outcome"] = "abstained" if abstained else "answered"

            assistant_message_id = await asyncio.to_thread(
                _save_assistant_message,
                notebook_id,
                user["id"],
                conversation,
                question,
                answer,
                citations,
                metadata,
            )
            await asyncio.to_thread(
                _attach_usage_events_to_message,
                user_id=user["id"],
                notebook_id=notebook_id,
                conversation_id=conversation,
                message_id=assistant_message_id,
                after_event_id=usage_watermark,
                call_types=("answer_stream",),
            )
        except Exception as exc:
            logger.exception("chat_stream_failed user_id=%s notebook_id=%s conversation_id=%s", user["id"], notebook_id, conversation)
            if not conversation_verified and (isinstance(exc, HTTPException) or conversation is not None):
                # 擁有者檢查失敗（notebook 或對話不是這位使用者的、或根本不存在），
                # 或請求帶來的對話 id 還沒驗證過：不存訊息、不碰 notebook 時間戳，
                # 只回錯誤並結束。「不存在」與「不是你的」走同一條路，回應一模一樣。
                detail = exc.detail if isinstance(exc, HTTPException) and isinstance(exc.detail, str) else None
                yield sse_event("error", {"text": detail or friendly_error_message(exc, i18n.t("error.action_answer"))})
                return
            if conversation is None:
                # The initial _prepare_question failed, so there's no row to
                # attach the error to — try once more.
                try:
                    conversation, _history, _settings, _scope_error = await asyncio.to_thread(
                        _prepare_question, notebook_id, user, question, None, source_ids, source_scope
                    )
                    yield sse_event("init", {"conversation_id": conversation, "url": f"/notebooks/{notebook_id}?conversation_id={conversation}"})
                except Exception:
                    # Still can't establish a conversation. Report the error and
                    # end the stream cleanly rather than aborting the generator
                    # (which would leave the client with no error/done event).
                    yield sse_event("error", {"text": friendly_error_message(exc, i18n.t("error.action_answer"))})
                    return
            answer = friendly_error_message(exc, i18n.t("error.action_answer"))
            # Update (not replace) so retrieval metrics gathered before the
            # failure survive into the saved metadata.
            metadata.update({"outcome": "error", "error": str(exc)[:200]})
            assistant_message_id = await asyncio.to_thread(
                _save_assistant_message,
                notebook_id,
                user["id"],
                conversation,
                question,
                answer,
                [],
                metadata,
            )
            await asyncio.to_thread(
                _attach_usage_events_to_message,
                user_id=user["id"],
                notebook_id=notebook_id,
                conversation_id=conversation,
                message_id=assistant_message_id,
                after_event_id=usage_watermark,
                call_types=("answer_stream",),
            )
            yield sse_event("error", {"text": answer})

        final = await _render_messages_partial_async(
            request, notebook_id, user["id"], conversation, oob=False
        )
        yield sse_event("done", {"html": final.body.decode("utf-8"), "url": f"/notebooks/{notebook_id}?conversation_id={conversation}"})

    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/notebooks/{notebook_id}/chat/{conversation_id}/_followups", response_class=HTMLResponse)
async def followups_partial(
    request: Request,
    notebook_id: int,
    conversation_id: int,
    user: Annotated[dict, Depends(require_login)],
    message_id: int,
):
    """Lazy-load follow-up question chips for an answered assistant message (A2).

    Generated once per message and cached in messages.metadata_json.followups,
    so reloading the page does not re-call the LLM.
    """
    context = await asyncio.to_thread(
        _followups_context, notebook_id, user["id"], conversation_id, message_id
    )
    if context is None:
        return HTMLResponse("")
    if context["cached_questions"] is not None:
        return render(request, "_followups.html", {"questions": context["cached_questions"]})

    questions = await suggest_followup_questions(
        context["prior_question"],
        context["answer"],
        context["settings"],
        context["source_context"],
        usage_context={
            "user_id": user["id"],
            "notebook_id": notebook_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
        },
    )
    if questions:
        await asyncio.to_thread(_save_followups, message_id, user["id"], questions)
    return render(request, "_followups.html", {"questions": questions})


def _followups_context(
    notebook_id: int,
    user_id: int,
    conversation_id: int,
    message_id: int,
) -> dict[str, Any] | None:
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user_id)
        if not notebook["followups_enabled"]:
            return None
        convo = conn.execute(
            "SELECT id FROM conversations WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (conversation_id, notebook_id, user_id),
        ).fetchone()
        message = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND conversation_id = ? AND user_id = ? AND role = 'assistant'",
            (message_id, conversation_id, user_id),
        ).fetchone() if convo else None
        if message is None:
            return None
        message_data = message_with_citations(message)
        metadata = message_data["metadata"]
        if metadata.get("followups") and metadata.get("followups_version") == FOLLOWUPS_CACHE_VERSION:
            return {"cached_questions": metadata["followups"]}
        source_context = [c.get("snippet", "") for c in message_data.get("citations", [])]
        prior_question = conn.execute(
            "SELECT content FROM messages WHERE conversation_id = ? AND user_id = ? AND role = 'user' AND id < ? ORDER BY id DESC LIMIT 1",
            (conversation_id, user_id, message_id),
        ).fetchone()
        settings = load_llm_settings(conn)
    if prior_question is None:
        return None
    return {
        "cached_questions": None,
        "prior_question": prior_question["content"],
        "answer": message["content"],
        "settings": settings or {},
        "source_context": source_context,
    }


def _save_followups(message_id: int, user_id: int, questions: list[str]) -> None:
    # json_set patches only the followups key inside SQLite, so a slow LLM call
    # here can't clobber metadata written concurrently elsewhere.
    with connect() as conn:
        conn.execute(
            "UPDATE messages SET metadata_json = json_set(metadata_json, '$.followups', json(?), '$.followups_version', ?) "
            "WHERE id = ? AND user_id = ?",
            (dumps(questions), FOLLOWUPS_CACHE_VERSION, message_id, user_id),
        )


# L3 (docs/SECURITY.md -> "Rendering LLM output"): an exported .md is opened in
# editors and wikis that render images and raw HTML on their own, so the
# in-app rule "rendered Markdown fetches nothing" has to travel with the file.
# Images keep their URL but become a link that must be clicked; raw HTML tags
# that fetch, submit or style are escaped to literal text. Code is left alone.
_EXPORT_IMAGE_RE = re.compile(r"!\[([^\]\n]*)\](?=[(\[])")
_EXPORT_ACTIVE_TAG_RE = re.compile(
    r"<(?=\s*/?\s*(?:img|picture|source|video|audio|iframe|frame|object|embed|form|input|"
    r"button|textarea|select|script|style|link|meta|base|svg)\b)",
    re.IGNORECASE,
)
_EXPORT_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_EXPORT_INLINE_CODE_RE = re.compile(r"(`+)(?:.+?)\1")


def _neutralize_export_text(text: str) -> str:
    def image_link(match: re.Match) -> str:
        label = match.group(1).strip() or i18n.t("export.image_untitled")
        return "[" + i18n.t("export.image_label", label=label) + "]"

    text = _EXPORT_IMAGE_RE.sub(image_link, text)
    return _EXPORT_ACTIVE_TAG_RE.sub("&lt;", text)


def neutralize_markdown_export(markdown: str) -> str:
    """Make exported Markdown safe to open in a renderer that fetches."""
    out: list[str] = []
    fence: str | None = None
    for line in markdown.split("\n"):
        opener = _EXPORT_FENCE_RE.match(line)
        if fence is not None:
            out.append(line)
            if opener and opener.group(1)[0] == fence[0] and len(opener.group(1)) >= len(fence):
                fence = None
            continue
        if opener:
            fence = opener.group(1)
            out.append(line)
            continue
        pieces, last = [], 0
        for code in _EXPORT_INLINE_CODE_RE.finditer(line):
            pieces.append(_neutralize_export_text(line[last:code.start()]))
            pieces.append(code.group(0))
            last = code.end()
        pieces.append(_neutralize_export_text(line[last:]))
        out.append("".join(pieces))
    return "\n".join(out)


def _markdown_download(markdown: str, filename: str) -> Response:
    """Wrap markdown text as a UTF-8 file download (RFC 5987 filename)."""
    return Response(
        content=neutralize_markdown_export(markdown),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"export.md\"; filename*=UTF-8''{quote(filename)}",
        },
    )


def _json_download(payload: dict[str, Any], filename: str) -> Response:
    """Wrap a JSON payload as a UTF-8 file download."""
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"export.json\"; filename*=UTF-8''{quote(filename)}",
        },
    )


def record_audit_event(
    request: Request | None,
    user: dict | None,
    action: str,
    target_type: str = "",
    target_id: int | None = None,
    metadata: dict[str, Any] | None = None,
    sensitivity: str = "normal",
) -> None:
    """Persist a compact audit event for admin-visible compliance review.

    Keep metadata identifiers-only: do not copy source text, API keys, full
    exports, prompts, or retrieved snippets into the audit table.
    """
    actor_id = int(user["id"]) if user and user.get("id") is not None else None
    actor_username = str(user.get("username") or "") if user else ""
    ip_address = request.client.host if request and request.client else ""
    user_agent = request.headers.get("user-agent", "")[:300] if request else ""
    # Auditing is best-effort: it runs AFTER the main action has already
    # committed (e.g. index clear/rebuild, profile apply), so an audit-write
    # failure must never turn a succeeded action into a 500.
    try:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events
                (actor_user_id, actor_username, action, target_type, target_id,
                 sensitivity, ip_address, user_agent, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    actor_id,
                    actor_username[:120],
                    action[:120],
                    target_type[:80],
                    target_id,
                    sensitivity[:40],
                    ip_address[:120],
                    user_agent,
                    dumps(metadata or {}),
                ),
            )
    except Exception:
        logger.exception("audit_event_failed action=%s target=%s/%s", action, target_type, target_id)


@app.get("/notebooks/{notebook_id}/chat/{conversation_id}/export")
def export_conversation(
    request: Request,
    notebook_id: int,
    conversation_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Download one conversation (questions, answers, citations) as Markdown (A3)."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        convo = conn.execute(
            "SELECT * FROM conversations WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (conversation_id, notebook_id, user["id"]),
        ).fetchone()
        if convo is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.conversation_not_found"))
        rows = conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? AND user_id = ? ORDER BY created_at, id",
            (conversation_id, user["id"]),
        ).fetchall()
    lines = [f"# {notebook['title']} — {convo['title']}", ""]
    for row in rows:
        message = message_with_citations(row)
        if message["role"] == "user":
            lines += [f"## 🙋 {message['content']}", ""]
        else:
            lines += [message["content"], ""]
            if message["citations"]:
                lines.append("> " + i18n.t("export.citations"))
                for c in message["citations"]:
                    lines.append(f"> [{c.get('index')}] {c.get('filename')} · {c.get('location')}")
                lines.append("")
    record_audit_event(
        request,
        user,
        "conversation_exported",
        "conversation",
        conversation_id,
        {"notebook_id": notebook_id, "title": convo["title"], "message_count": len(rows), "format": "markdown"},
        "high",
    )
    logger.info("conversation_exported user_id=%s notebook_id=%s conversation_id=%s messages=%s", user["id"], notebook_id, conversation_id, len(rows))
    return _markdown_download("\n".join(lines), f"{notebook['title']}-{convo['title']}.md")


@app.get("/notebooks/{notebook_id}/notes/export")
def export_notes(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Download all of a notebook's notes as Markdown (A3)."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        notes = conn.execute(
            "SELECT * FROM notes WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
            (notebook_id, user["id"]),
        ).fetchall()
    lines = [f"# {notebook['title']} — {i18n.t('export.notes_suffix')}", ""]
    for note in notes:
        title = note["title"] or note["content"][:40]
        # U16 Phase 2: carry the type badge into the export so a downloaded
        # shelf still says what produced each entry.
        kind_label = i18n.t("note.kind_" + (note["kind"] or "note"))
        lines += [f"## {title}", "", note["content"], "", f"_{kind_label} · {note['created_at']}_", "", "---", ""]
    record_audit_event(
        request,
        user,
        "notes_exported",
        "notebook",
        notebook_id,
        {"note_count": len(notes), "format": "markdown"},
        "high",
    )
    logger.info("notes_exported user_id=%s notebook_id=%s notes=%s", user["id"], notebook_id, len(notes))
    return _markdown_download("\n".join(lines), f"{notebook['title']}-notes.md")


@app.get("/notebooks/{notebook_id}/notes/{note_id}/export")
def export_note(
    request: Request,
    notebook_id: int,
    note_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Download one notebook note as Markdown."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        note = conn.execute(
            "SELECT * FROM notes WHERE id = ? AND notebook_id = ? AND user_id = ?",
            (note_id, notebook_id, user["id"]),
        ).fetchone()
        if note is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.note_not_found"))
    title = note["title"] or note["content"][:40] or i18n.t("export.notes_suffix")
    kind_label = i18n.t("note.kind_" + (note["kind"] or "note"))
    lines = [f"# {title}", "", note["content"], "", f"_{kind_label} · {note['created_at']}_", ""]
    record_audit_event(
        request,
        user,
        "note_exported",
        "note",
        note_id,
        {"notebook_id": notebook_id, "title": title, "format": "markdown"},
        "high",
    )
    logger.info("note_exported user_id=%s notebook_id=%s note_id=%s", user["id"], notebook_id, note_id)
    return _markdown_download("\n".join(lines), f"{notebook['title']}-{title}.md")


@app.get("/notebooks/{notebook_id}/_notes", response_class=HTMLResponse)
def notes_partial(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Return the notes section fragment (refreshed via the notes-changed event)."""
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        notes = [dict(r) for r in conn.execute(
            "SELECT * FROM notes WHERE notebook_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
            (notebook_id, user["id"]),
        ).fetchall()]
    return render(request, "_notes_section.html", {"notebook": notebook, "notes": notes})


MEETING_LIKE_PATTERNS = [
    (r"會議(逐字稿|紀錄|記錄|主題|主席|主持|議程)", "會議相關標題"),
    (r"與會(者|人員)", "與會者資訊"),
    (r"出席(者|人員)", "出席者資訊"),
    (r"列席", "列席資訊"),
    (r"決議", "決議事項"),
    (r"行動項目", "行動項目"),
    (r"待辦", "待辦事項"),
    (r"未決事項", "未決事項"),
    (r"follow[- ]?up", "追蹤事項"),
    (r"action item", "行動項目"),
    (r"meeting (transcript|minutes|notes|agenda)", "會議相關標題"),
    (r"attendee[s]?", "與會者資訊"),
    (r"participant[s]?", "與會者資訊"),
    (r"decision[s]?", "決議事項"),
]
STRONG_MEETING_LIKE_PATTERNS = [
    (r"會議逐字稿", "會議逐字稿"),
    (r"會議(紀錄|記錄)", "會議紀錄"),
    (r"meeting (transcript|minutes|notes)", "會議逐字稿或會議紀錄"),
]

SPEAKER_LABEL_RE = re.compile(
    r"(?mi)^\s*(?:主持人|主席|與會者|參與者|講者|發言人|記錄|紀錄|Speaker|Host|Moderator|Participant|Attendee)\s*[：:]\s*\S"
)
TIMESTAMP_RE = re.compile(r"(?:^|\s)(?:\d{1,2}:){1,2}\d{2}(?:\s|$)|\[\s*\d{1,2}:\d{2}(?::\d{2})?\s*\]")


def meeting_likelihood(chunks: list[dict[str, str]]) -> dict[str, object]:
    """Cheaply detect whether a source looks like meeting notes/transcript."""
    sample = "\n\n".join((chunk.get("text") or "") for chunk in chunks[:20])[:12000]
    lowered = sample.lower()
    hits: list[str] = []
    score = 0

    for pattern, label in STRONG_MEETING_LIKE_PATTERNS:
        if re.search(pattern, lowered, re.IGNORECASE):
            score += 4
            hits.append(label)

    for pattern, label in MEETING_LIKE_PATTERNS:
        if re.search(pattern, lowered, re.IGNORECASE):
            score += 2
            hits.append(label)

    speaker_labels = len(SPEAKER_LABEL_RE.findall(sample))
    if speaker_labels >= 3:
        score += 4
        hits.append("多位主持人或講者欄位")
    elif speaker_labels:
        score += 2
        hits.append("主持人或講者欄位")

    timestamps = len(TIMESTAMP_RE.findall(sample))
    if timestamps >= 3:
        score += 3
        hits.append("多個時間戳記")
    elif timestamps:
        score += 1
        hits.append("時間戳記")

    bullet_actions = len(re.findall(r"(?im)^\s*(?:[-*]|\d+[.)])\s*(?:TODO|待辦|決議|action|follow)", sample))
    if bullet_actions:
        score += 2
        hits.append("條列行動項目")

    is_likely = score >= 4
    unique_hits = list(dict.fromkeys(hits))
    if not unique_hits:
        reason = "沒有看到明顯的會議逐字稿、與會者、決議或待辦資訊。"
    else:
        evidence = "、".join(unique_hits[:4])
        reason = (
            f"看到「{evidence}」。"
            if is_likely
            else f"只看到「{evidence}」，但不足以判定這是會議逐字稿或會議紀錄。"
        )

    return {
        "is_likely": is_likely,
        "score": score,
        "reason": reason,
    }


def _minutes_context(notebook_id: int, user_id: int, source_id: int):
    with connect() as conn:
        get_notebook(conn, notebook_id, user_id)
        source = conn.execute(
            "SELECT * FROM sources WHERE id = ? AND notebook_id = ? AND user_id = ? AND status = 'indexed'",
            (source_id, notebook_id, user_id),
        ).fetchone()
        if source is None:
            return None, [], 0, {}
        # Cap the fetch: generate_meeting_minutes uses ~16k chars and chunks are
        # ~300-800 chars each, so 100 rows is ample — don't read a 1000-chunk
        # transcript just to throw 95% of it away.
        # T1a step 2 removed the `LIMIT 100` that used to sit here. It capped a
        # read at roughly a 2.7-4 hour meeting, but it was never the binding
        # constraint at two hours -- the 16k character budget was -- and windowed
        # extraction has to see the whole transcript to cover it. Cost is bounded
        # by MEETING_MINUTES_MAX_WINDOWS instead, which bounds the thing that
        # actually costs money (chat calls) rather than the thing that does not
        # (rows read from SQLite).
        chunks = [dict(r) for r in conn.execute(
            "SELECT location, text FROM chunks WHERE source_id = ? AND user_id = ? ORDER BY chunk_index",
            (source_id, user_id),
        ).fetchall()]
        total_chunks = len(chunks)
        settings = load_llm_settings(conn) or {}
    return dict(source), chunks, total_chunks, settings


@app.post("/notebooks/{notebook_id}/minutes", response_class=HTMLResponse)
async def source_minutes(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    source_id: int = Form(...),
    force: int = Form(0),
):
    """Generate structured meeting minutes from one indexed source (A1).

    The non-streaming entry point: drains `_minutes_flow` and renders its
    result. `/minutes/stream` is the same flow with the progress events
    forwarded; both go through one implementation so the two cannot drift.
    """
    context, status_code = None, 200
    async for kind, payload in _minutes_flow(notebook_id, user, source_id, force):
        if kind == "done":
            context, status_code = payload
    return render(request, "_minutes_result.html", context or {}, status_code=status_code)


@app.post("/notebooks/{notebook_id}/minutes/stream")
async def source_minutes_stream(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    source_id: int = Form(...),
    force: int = Form(0),
):
    """The same flow, with per-portion progress (T1a step 2).

    A windowed run is several sequential chat calls, so the user needs to see
    that something is happening and roughly how much is left. Decided to ship
    the indicator regardless of measured latency: it is worth as much at one
    minute as at five. Reuses the SSE plumbing the chat path already has.
    """
    async def event_stream():
        try:
            async for kind, payload in _minutes_flow(notebook_id, user, source_id, force):
                if kind == "progress":
                    yield sse_event("progress", payload)
                elif kind == "done":
                    context, status_code = payload
                    # Render through `render()` rather than the raw template, so
                    # the fragment keeps every template global -- `csrf_input`
                    # above all, since the result carries the save-to-notes form
                    # and a token-less form would be rejected on submit.
                    final = render(request, "_minutes_result.html", context, status_code=status_code)
                    yield sse_event("done", {"html": final.body.decode("utf-8")})
        except HTTPException:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("meeting_minutes_stream_failed notebook_id=%s", notebook_id)
            yield sse_event("error", {
                "text": friendly_error_message(exc, i18n.t("error.action_minutes")),
            })

    return StreamingResponse(event_stream(), media_type="text/event-stream")


async def _minutes_flow(notebook_id: int, user: dict, source_id: int, force: int):
    """Yield ("progress", data) per portion, then ("done", (context, status)).

    The whole body of the minutes tool lives here rather than in either route,
    so the streaming and non-streaming entry points cannot answer differently.
    """
    source, chunks, total_chunks, settings = await asyncio.to_thread(
        _minutes_context, notebook_id, user["id"], source_id
    )
    if source is None:
        yield "done", ({"minutes": "", "error": i18n.t("flow.minutes_no_source"), "filename": ""}, 404)
        return

    likelihood = meeting_likelihood(chunks)
    if not force and not likelihood["is_likely"]:
        logger.info(
            "meeting_minutes_warning user_id=%s notebook_id=%s source_id=%s score=%s",
            user["id"], notebook_id, source_id, likelihood["score"],
        )
        yield "done", ({
            "minutes": "",
            "error": "",
            "filename": source["filename"],
            "warning": i18n.t("flow.minutes_not_meeting"),
            "warning_detail": likelihood["reason"],
            "notebook_id": notebook_id,
            "source_id": source_id,
        }, 200)
        return

    if not settings.get("chat_model"):
        yield "done", ({"minutes": "", "error": i18n.t("flow.minutes_no_llm"),
                        "filename": source["filename"], "warning": ""}, 400)
        return

    # T1a step 1 — disclose the coverage. Step 2 made the minutes read the whole
    # transcript, so this now fires only in the residual case: a recording long
    # enough to hit MEETING_MINUTES_MAX_WINDOWS. The machinery stays because
    # that case still needs saying out loud, and because `select_minutes_chunks`
    # remains the one definition of what was read.
    used_chunks = select_minutes_chunks(chunks)
    coverage_note = ""
    if total_chunks and len(used_chunks) < total_chunks:
        coverage_note = i18n.t(
            "flow.minutes_partial_coverage",
            used=len(used_chunks),
            total=total_chunks,
            location=used_chunks[-1]["location"] if used_chunks else "—",
        )

    minutes = ""
    async for kind, payload in stream_meeting_minutes(
        chunks,
        settings,
        usage_context={"user_id": user["id"], "notebook_id": notebook_id, "source_id": source_id},
    ):
        if kind == "progress":
            yield "progress", payload
        elif kind == "result":
            minutes = payload

    if not minutes:
        yield "done", ({"minutes": "", "error": i18n.t("flow.minutes_empty"),
                        "filename": source["filename"]}, 502)
        return

    if minutes_declines_meeting(minutes):
        logger.info(
            "meeting_minutes_declined user_id=%s notebook_id=%s source_id=%s chars=%s",
            user["id"], notebook_id, source_id, len(minutes),
        )
        # Model judged the source is not a meeting record: show its reply, no
        # save option (per the manual-save model — only meetings are savable).
        yield "done", ({"minutes": minutes, "error": "", "filename": source["filename"],
                        "declined": True, "warning": "", "notebook_id": notebook_id}, 200)
        return

    logger.info(
        "meeting_minutes_completed user_id=%s notebook_id=%s source_id=%s chars=%s"
        " chunks_used=%s chunks_total=%s",
        user["id"], notebook_id, source_id, len(minutes), len(used_chunks), total_chunks,
    )
    # Manual save: show the minutes with a save-to-notes button; do not persist
    # automatically (no notes-changed fired — the shelf refreshes on save).
    yield "done", ({"minutes": minutes, "error": "", "filename": source["filename"],
                    "declined": False, "warning": "", "notebook_id": notebook_id,
                    "coverage_note": coverage_note}, 200)


# --- U16: Studio tools launcher + A4 artifact generators ------------------
# Tools (compare / minutes / A4 artifacts) are surfaced as a tile grid that
# opens each tool's config inside the shared preview-modal. Artifact results
# are saved to Notes (the outputs shelf), mirroring meeting minutes.

ARTIFACT_LABELS = {
    "study_guide": "學習指南",
    "faq": "常見問答",
    "timeline": "時間軸",
}
# Tools that operate on the whole notebook (need only ≥1 indexed source) vs
# compare which needs ≥2. Drives the tile enabled-state in the launcher.
TOOL_MIN_INDEXED = {"compare": 2, "minutes": 1, "study_guide": 1, "faq": 1, "timeline": 1, "translate": 1}
# A5: target languages offered by the translate-summary tool (allowlisted so the
# value going into the prompt can't be arbitrary user text).
TRANSLATE_LANGUAGES = ["繁體中文", "English", "日本語", "简体中文"]


def _artifact_context(notebook_id: int, user_id: int, source_ids: list[int]):
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user_id)
        summaries = _fetch_source_summaries(conn, notebook_id, user_id, source_ids)
        indexed_total = conn.execute(
            "SELECT COUNT(*) AS n FROM sources WHERE notebook_id = ? AND user_id = ? AND status = 'indexed'",
            (notebook_id, user_id),
        ).fetchone()["n"]
        settings = load_llm_settings(conn) or {}
    return notebook, summaries, indexed_total, settings


def _translation_context(notebook_id: int, user_id: int, source_id: int):
    with connect() as conn:
        get_notebook(conn, notebook_id, user_id)
        summaries = _fetch_source_summaries(conn, notebook_id, user_id, [source_id])
        settings = load_llm_settings(conn) or {}
    return summaries, settings


@app.get("/notebooks/{notebook_id}/_tools", response_class=HTMLResponse)
def tools_partial(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
):
    """Return the Studio tools tile grid, refreshed on indexed-sources-changed.

    Tiles enable/disable based on the indexed-source count so the grid stays in
    sync with the left pane after upload / delete without a page reload.
    """
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        indexed_count = conn.execute(
            "SELECT COUNT(*) AS n FROM sources WHERE notebook_id = ? AND user_id = ? AND status = 'indexed'",
            (notebook_id, user["id"]),
        ).fetchone()["n"]
    return render(request, "_studio_tools.html", {"notebook": notebook, "indexed_count": indexed_count})


@app.get("/notebooks/{notebook_id}/tools/{kind}", response_class=HTMLResponse)
def tool_panel(
    request: Request,
    notebook_id: int,
    kind: str,
    user: Annotated[dict, Depends(require_login)],
):
    """Return one tool's config panel, loaded into the preview-modal by a tile."""
    if kind not in TOOL_MIN_INDEXED:
        raise HTTPException(status_code=404, detail=i18n.t("error.unknown_tool"))
    with connect() as conn:
        notebook = get_notebook(conn, notebook_id, user["id"])
        sources_indexed = [dict(r) for r in conn.execute(
            "SELECT id, filename, summary FROM sources WHERE notebook_id = ? AND user_id = ? AND status = 'indexed' ORDER BY filename",
            (notebook_id, user["id"]),
        ).fetchall()]
    return render(
        request,
        "_tool_panel.html",
        {
            "notebook": notebook,
            "kind": kind,
            "sources_indexed": sources_indexed,
            "artifact_label": ARTIFACT_LABELS.get(kind, ""),
            "translate_languages": TRANSLATE_LANGUAGES,
            "topic_compare_max_sources": TOPIC_COMPARE_MAX_SOURCES,
            "summary_compare_max_sources": SUMMARY_COMPARE_MAX_SOURCES,
        },
    )


@app.post("/notebooks/{notebook_id}/artifacts/{kind}", response_class=HTMLResponse)
async def notebook_artifact(
    request: Request,
    notebook_id: int,
    kind: str,
    user: Annotated[dict, Depends(require_login)],
    source_ids: list[int] = Form(default=[]),
):
    """Generate an A4 artifact (study guide / FAQ / timeline) from the selected
    sources' summaries. The result is shown in the modal; the user decides
    whether to save it to the outputs shelf (no auto-save).

    Sources are chosen in the tool panel, like compare/minutes/translate. The
    left-pane checkboxes scope **chat** only, so a tool that silently used the
    whole notebook could not be narrowed at all.
    """
    if kind not in ARTIFACT_PROMPTS:
        raise HTTPException(status_code=404, detail=i18n.t("error.unknown_artifact_type"))
    label = ARTIFACT_LABELS.get(kind, kind)
    # Checkboxes only submit when checked, so an empty list is the user having
    # deselected everything — an error, not an invitation to use the whole
    # notebook. The panel ships with all sources checked.
    selected_ids = [sid for sid in source_ids if isinstance(sid, int)]
    notebook, summaries, indexed_total, settings = await asyncio.to_thread(
        _artifact_context, notebook_id, user["id"], selected_ids
    )

    # What the saved note is named after. Two runs of the same tool used to
    # produce two identically-titled shelf entries ("常見問答 — <notebook>"),
    # which reads as "saving gave me the old content"; naming the scope lets
    # them tell themselves apart.
    if len(summaries) == 1:
        scope_label = summaries[0]["filename"]
    elif summaries and len(summaries) == indexed_total:
        scope_label = notebook["title"]
    else:
        scope_label = i18n.t("note.scope_multi", count=len(summaries))
    # `kind` is already allowlisted by the ARTIFACT_PROMPTS check above and every
    # member is in NOTE_KINDS, so it doubles as the shelf entry's type badge.
    base_ctx = {
        "notebook_id": notebook_id,
        "label": label,
        "notebook_title": notebook["title"],
        "scope_label": scope_label,
        "artifact": "",
        "kind": kind,
    }
    if not selected_ids:
        return render(
            request, "_artifact_result.html",
            {**base_ctx, "error": i18n.t("flow.artifact_need_source")},
            status_code=400,
        )
    if not summaries:
        return render(
            request, "_artifact_result.html",
            {**base_ctx, "error": i18n.t("flow.artifact_need_index")},
            status_code=400,
        )
    if not settings.get("chat_model"):
        return render(
            request, "_artifact_result.html",
            {**base_ctx, "error": i18n.t("flow.artifact_no_llm")},
            status_code=400,
        )

    error = ""
    artifact = ""
    try:
        artifact = await generate_artifact(
            kind,
            summaries,
            settings,
            usage_context={"user_id": user["id"], "notebook_id": notebook_id},
        )
        if not artifact:
            error = i18n.t("flow.artifact_empty")
    except Exception as exc:
        logger.exception("artifact_failed user_id=%s notebook_id=%s kind=%s", user["id"], notebook_id, kind)
        error = friendly_error_message(exc, i18n.t("error.action_generate", label=label))

    logger.info(
        "artifact_completed user_id=%s notebook_id=%s kind=%s sources=%s chars=%s",
        user["id"], notebook_id, kind, len(summaries), len(artifact),
    )
    return render(
        request, "_artifact_result.html",
        {**base_ctx, "artifact": artifact, "error": error},
    )


@app.post("/notebooks/{notebook_id}/translate", response_class=HTMLResponse)
async def translate_source_summary(
    request: Request,
    notebook_id: int,
    user: Annotated[dict, Depends(require_login)],
    source_id: int = Form(...),
    target_language: str = Form(...),
):
    """Translate one indexed source's summary into a target language (A5).

    The result is shown in the modal with a manual save-to-notes button.
    """
    if target_language not in TRANSLATE_LANGUAGES:
        raise HTTPException(status_code=400, detail=i18n.t("error.unsupported_target_language"))
    summaries, settings = await asyncio.to_thread(
        _translation_context, notebook_id, user["id"], source_id
    )

    base_ctx = {"notebook_id": notebook_id, "target_language": target_language, "translated": "", "filename": ""}
    if not summaries:
        return render(
            request, "_translate_result.html",
            {**base_ctx, "error": i18n.t("flow.translate_no_source")},
            status_code=404,
        )
    source = summaries[0]
    base_ctx["filename"] = source["filename"]
    if not settings.get("chat_model"):
        return render(
            request, "_translate_result.html",
            {**base_ctx, "error": i18n.t("flow.translate_no_llm")},
            status_code=400,
        )

    error = ""
    translated = ""
    try:
        translated = await translate_summary(
            source["summary"],
            target_language,
            settings,
            usage_context={"user_id": user["id"], "notebook_id": notebook_id, "source_id": source_id},
        )
        if not translated:
            error = i18n.t("flow.translate_empty")
    except Exception as exc:
        logger.exception("translate_failed user_id=%s notebook_id=%s source_id=%s", user["id"], notebook_id, source_id)
        error = friendly_error_message(exc, i18n.t("error.action_translate"))

    logger.info(
        "translate_summary_completed user_id=%s notebook_id=%s source_id=%s lang=%s chars=%s",
        user["id"], notebook_id, source_id, target_language, len(translated),
    )
    return render(
        request, "_translate_result.html",
        {**base_ctx, "translated": translated, "error": error},
    )


# U11: allowed values for `users.theme`. 'system' defers to the OS preference
# (resolved client-side in base.html); the other two are explicit overrides
# rendered server-side so they survive a JS-less client.
THEME_CHOICES = ("system", "light", "dark")


def _account_context(user: dict, **overrides) -> dict:
    """Shared context for the account page so every render carries all flags."""
    return {
        "user": user,
        "saved": False,
        "theme_saved": False,
        "error": "",
        "external_identity_count": _external_identity_count(user["id"]),
        "theme_choices": THEME_CHOICES,
        **overrides,
    }


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request, user: Annotated[dict, Depends(require_login)]):
    """Render the per-user account page (change own password, pick a theme)."""
    return render(request, "account.html", _account_context(user))


@app.post("/account/theme")
def change_own_theme(
    request: Request,
    user: Annotated[dict, Depends(require_login)],
    theme: str = Form(...),
):
    """Persist the signed-in user's colour theme (U11)."""
    if theme not in THEME_CHOICES:
        return render(
            request,
            "account.html",
            _account_context(user, error=i18n.t("account.theme_invalid")),
            400,
        )
    with connect() as conn:
        conn.execute("UPDATE users SET theme = ? WHERE id = ?", (theme, user["id"]))
    logger.info("theme_changed user_id=%s theme=%s", user["id"], theme)
    # Re-render with the updated user so base.html applies the new theme at once.
    return render(
        request,
        "account.html",
        _account_context({**user, "theme": theme}, theme_saved=True),
    )


@app.post("/account/password")
def change_own_password(
    request: Request,
    user: Annotated[dict, Depends(require_login)],
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
):
    """Allow a signed-in user to change their own password."""
    error = ""
    with connect() as conn:
        external_count = conn.execute(
            "SELECT COUNT(*) FROM external_identities WHERE user_id = ?",
            (user["id"],),
        ).fetchone()[0]
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
    if external_count:
        error = i18n.t("auth.password_change_sso_blocked")
    elif row is None or not verify_password(current_password, row["password_hash"]):
        error = "目前密碼不正確。"
    elif len(new_password) < 6:
        error = "新密碼至少需要 6 個字元。"
    elif new_password != confirm_password:
        error = "新密碼與確認密碼不一致。"
    if error:
        return render(
            request,
            "account.html",
            _account_context(user, error=error, external_identity_count=external_count),
            400,
        )
    was_forced = bool(user.get("must_change_password"))
    with connect() as conn:
        # SEC-3: bumping password_version invalidates every session issued under
        # the old password — including any established with a leaked or bootstrap
        # credential. The actor's own session is restored below by re-issuing the
        # cookie, so changing your password signs out your *other* devices, not
        # the one you are sitting at.
        conn.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0,"
            " password_version = password_version + 1 WHERE id = ?",
            (hash_password(new_password), user["id"]),
        )
        new_version = _password_version(conn, user["id"])
    # 誤報：命中的是欄位名裡的 "password"，值是 user id、bool、版本號。
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.info(
        "password_changed user_id=%s forced=%s password_version=%s sessions_revoked=others",
        user["id"], was_forced, new_version,
    )
    if was_forced:
        # The bootstrap credential is spent; the account-page pin from
        # require_login is lifted, so send them into the app rather than leaving
        # them staring at the form they were just forced through.
        record_audit_event(
            request,
            user,
            "bootstrap_password_changed",
            "user",
            user["id"],
            {"username": user["username"]},
            "high",
        )
        redirect = RedirectResponse("/notebooks", status_code=303)
        _set_session_cookie(request, redirect, user["id"], new_version)
        return redirect
    response = render(
        request,
        "account.html",
        _account_context({**user, "must_change_password": 0}, saved=True),
    )
    _set_session_cookie(request, response, user["id"], new_version)
    return response


# Mounted last so the shared helpers above (render, require_admin,
# record_audit_event, _json_download) are defined before the router modules
# import them. Admin console (index/audit/users) → app/admin.py; Admin Eval
# Workbench → app/evals.py; LLM settings/diagnostics → app/settings.py.
from .admin import router as admin_router  # noqa: E402
from .evals import router as evals_router  # noqa: E402
from .settings import router as settings_router  # noqa: E402

app.include_router(admin_router)
app.include_router(evals_router)
app.include_router(settings_router)
