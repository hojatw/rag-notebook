"""Admin LLM settings routes: the /settings page, connection diagnostics
(test-chat / test-embedding), and saving the chat + embedding connections.

Extracted from ``app/main.py`` to keep the HTTP layer thin. These routes live on
an APIRouter that ``app/main.py`` mounts; route paths and behaviour are
unchanged. Chat and embedding remain independent connections (see AGENTS.md).
"""

import json
import logging
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import conformance, i18n, system_settings
from .db import (
    connect,
    dumps,
    encrypt_for_storage,
    load_llm_settings,
    load_llm_settings_for_display,
    loads,
)
from .llm import (
    CHAT_DIAGNOSTICS_BY_CONNECTION,
    REASONING_EFFORT_MODES,
    REASONING_EFFORT_VALUES,
    chat_diagnostic_for,
    chat_sampling_support,
    chat_settings,
    chat_settings_fingerprint,
    embedding_settings,
    embedding_settings_fingerprint,
    probe_chat_diagnostics,
    probe_embedding_diagnostics,
    probe_embedding_dimension,
    structured_output_shape,
)
from .main import record_audit_event, render, require_admin
from .vector_store import probe_index_dimension as vector_probe_index_dimension

logger = logging.getLogger(__name__)

router = APIRouter()


SETTINGS_TABS = ("chat", "embedding", "ingest")


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, user: Annotated[dict, Depends(require_admin)], tab: str = "chat"):
    """Render the admin settings page without exposing the API key."""
    with connect() as conn:
        settings = load_llm_settings_for_display(conn)
    return render_settings(request, user, settings, active_tab=tab if tab in SETTINGS_TABS else "chat")


#: The 檔案處理 tab's fields: form field name -> system_settings key.
INGEST_FIELDS = {
    "extract_timeout_s": system_settings.EXTRACT_TIMEOUT_KEY,
    "extract_memory_limit_mb": system_settings.EXTRACT_MEMORY_LIMIT_KEY,
}


def _ingest_field(key: str, submitted: str | None) -> dict[str, Any]:
    spec = system_settings.SETTINGS[key]
    value, source = system_settings.effective(key)
    return {
        "key": key,
        "value": value,
        "input": submitted if submitted is not None else f"{value:g}",
        "source": source,
        "default": spec.default(),
        "min": spec.minimum(),
        "max": spec.maximum(),
    }


def _ingest_view(*, submitted: dict[str, str] | None = None) -> dict[str, Any]:
    """What the 檔案處理 tab shows: each effective value, its source, bounds, recent data."""
    submitted = submitted or {}
    return {
        "timeout": _ingest_field(system_settings.EXTRACT_TIMEOUT_KEY, submitted.get("extract_timeout_s")),
        "memory": _ingest_field(system_settings.EXTRACT_MEMORY_LIMIT_KEY, submitted.get("extract_memory_limit_mb")),
        "stats": system_settings.recent_extract_stats(),
    }


def _chat_diagnostics_view(*, just_tested: bool) -> dict[str, Any]:
    """What the chat card shows: the saved connection's own result, and, right
    after a test, the tested one when it is a different connection.

    Loads the decrypted row instead of taking the caller's display copy: that one
    has the API key blanked, and whether a key is set is part of the fingerprint.
    Only stored results leave this function, never the row.
    """
    with connect() as conn:
        active = load_llm_settings(conn) or {}
    tested = (active.get("diagnostics") or {}).get("chat") if just_tested else None
    if isinstance(tested, dict) and tested.get("settings_fingerprint") == chat_settings_fingerprint(active):
        tested = None
    return {"active": chat_diagnostic_for(active), "tested_unsaved": tested}


def _conformance_view() -> dict[str, Any]:
    """What the behaviour card shows, always about the saved connection.

    Reads the decrypted row for the same reason as `_chat_diagnostics_view`.
    """
    with connect() as conn:
        active = load_llm_settings(conn) or {}
    state, result = conformance.conformance_for(active)
    return {
        "state": state,
        "result": result,
        "checks": conformance.CHECKS,
        "configured": bool(active.get("chat_model")),
    }


def _settings_context(
    user: dict,
    settings: dict[str, Any],
    *,
    saved: bool = False,
    diagnostic_notice: str = "",
    diagnostic_kind: str = "",
    active_tab: str = "chat",
    ingest_notice: str = "",
    ingest_error: str = "",
    ingest_submitted: dict[str, str] | None = None,
    conformance_reminder: bool = False,
) -> dict[str, Any]:
    return {
        "user": user,
        "settings": settings,
        "saved": saved,
        "ingest": _ingest_view(submitted=ingest_submitted),
        "ingest_notice": ingest_notice,
        "ingest_error": ingest_error,
        "diagnostic_notice": diagnostic_notice,
        # Which card the notice belongs to, so the message lands next to the
        # result the admin is looking at instead of at the top of the page.
        "diagnostic_kind": diagnostic_kind,
        "chat_diagnostics": _chat_diagnostics_view(just_tested=diagnostic_kind == "chat"),
        "conformance": _conformance_view(),
        "conformance_reminder": conformance_reminder,
        "active_tab": active_tab,
        "diagnostic_status_labels": {
            "succeeded": i18n.t("settings.status_succeeded"),
            "failed": i18n.t("settings.status_failed"),
            "inconclusive": i18n.t("settings.status_inconclusive"),
            "skipped": i18n.t("settings.status_skipped"),
            "not_tested": i18n.t("settings.status_not_tested"),
        },
        "reasoning_effort_values": REASONING_EFFORT_VALUES,
    }


def render_settings(
    request: Request,
    user: dict,
    settings: dict[str, Any],
    *,
    saved: bool = False,
    diagnostic_notice: str = "",
    diagnostic_kind: str = "",
    active_tab: str = "chat",
    ingest_notice: str = "",
    ingest_error: str = "",
    ingest_submitted: dict[str, str] | None = None,
    conformance_reminder: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    return render(
        request,
        "settings.html",
        _settings_context(
            user,
            settings,
            saved=saved,
            diagnostic_notice=diagnostic_notice,
            diagnostic_kind=diagnostic_kind,
            active_tab=active_tab,
            ingest_notice=ingest_notice,
            ingest_error=ingest_error,
            ingest_submitted=ingest_submitted,
            conformance_reminder=conformance_reminder,
        ),
        status_code=status_code,
    )


def render_diagnostic_card(
    request: Request,
    user: dict,
    settings: dict[str, Any],
    *,
    kind: str,
    diagnostic_notice: str = "",
) -> HTMLResponse:
    """Return just one diagnostic card, for the HTMX swap after a test.

    A test used to re-render the whole page, which threw away two things the
    admin cared about: the scroll position (results sit well below the fold) and
    any settings typed but not yet saved — the probe ran against them, then the
    form snapped back to the stored values. Swapping only the card leaves the
    form untouched, so neither problem can occur.
    """
    return render(
        request,
        f"_settings_diag_{kind}.html",
        _settings_context(user, settings, diagnostic_notice=diagnostic_notice, diagnostic_kind=kind),
    )


def candidate_settings_from_form(
    existing_decrypted: dict[str, Any],
    *,
    provider: str,
    base_url: str,
    embedding_base_url: str,
    api_key: str,
    chat_model: str,
    embedding_model: str,
    embedding_query_prefix: str,
    embedding_passage_prefix: str,
    api_version: str,
    temperature: float,
    reasoning_effort_mode: str,
    reasoning_effort: str,
    timeout_seconds: float,
    embedding_provider: str,
    embedding_api_key: str,
    embedding_api_version: str,
    structured_output_enabled: bool = False,
    answer_excerpt_tags_enabled: bool = False,
    judge_excerpt_tags_enabled: bool = False,
) -> dict[str, Any]:
    if provider not in {"openai_compatible", "azure_openai"}:
        raise HTTPException(status_code=400, detail=i18n.t("error.unsupported_llm_provider"))
    if embedding_provider not in {"openai_compatible", "azure_openai"}:
        raise HTTPException(status_code=400, detail=i18n.t("error.unsupported_embedding_provider"))
    if reasoning_effort_mode not in REASONING_EFFORT_MODES:
        raise HTTPException(status_code=400, detail=i18n.t("error.unsupported_reasoning_effort_mode"))
    if reasoning_effort not in REASONING_EFFORT_VALUES:
        raise HTTPException(status_code=400, detail=i18n.t("error.unsupported_reasoning_effort"))
    return {
        "provider": provider,
        "base_url": base_url.strip(),
        "embedding_base_url": embedding_base_url.strip(),
        "api_key": api_key.strip() or existing_decrypted.get("api_key", ""),
        "chat_model": chat_model.strip(),
        "embedding_model": embedding_model.strip(),
        "embedding_query_prefix": embedding_query_prefix,
        "embedding_passage_prefix": embedding_passage_prefix,
        "api_version": api_version.strip(),
        "temperature": temperature,
        "reasoning_effort_mode": reasoning_effort_mode,
        "reasoning_effort": reasoning_effort,
        "timeout_seconds": timeout_seconds,
        # Independent embedding connection. Blank key keeps the stored one.
        "embedding_provider": embedding_provider,
        "embedding_api_key": embedding_api_key.strip() or existing_decrypted.get("embedding_api_key", ""),
        "embedding_api_version": embedding_api_version.strip(),
        "structured_output_enabled": bool(structured_output_enabled),
        "answer_excerpt_tags_enabled": bool(answer_excerpt_tags_enabled),
        "judge_excerpt_tags_enabled": bool(judge_excerpt_tags_enabled),
        # Saving fixed mode must evaluate the real probe result already stored
        # for this candidate. This metadata is never sent to a provider.
        "diagnostics": existing_decrypted.get("diagnostics") or {},
    }


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def compact_diagnostic_result(
    kind: str,
    result: dict[str, Any],
    *,
    settings_fingerprint: str,
    include_image: bool = False,
) -> dict[str, Any]:
    compact: dict[str, Any] = {
        "kind": kind,
        "status": str(result.get("status") or "failed")[:40],
        "tested_at": utc_timestamp(),
        "settings_fingerprint": settings_fingerprint,
        "provider": str(result.get("provider") or "")[:80],
        "model": str(result.get("model") or "")[:160],
        "latency_ms": round(float(result.get("latency_ms") or 0), 1),
        "error_class": str(result.get("error_class") or "")[:120],
    }
    if kind == "embedding":
        dimension = result.get("embedding_dimension")
        compact["embedding_dimension"] = int(dimension) if dimension is not None else None
        index_dim = vector_probe_index_dimension()
        current_dimension = index_dim["dimension"]
        compact["current_index_dimension"] = int(current_dimension) if current_dimension is not None else None
        compact["index_readable"] = bool(index_dim["readable"])
        # O5a: the measured input window. `llm.embedding_window_budget` reads
        # these back by exactly these key names, so they are a writer/reader
        # contract across modules -- see docs/SCHEMA.md and the round-trip test.
        window_tokens = result.get("max_input_tokens")
        compact["max_input_tokens"] = int(window_tokens) if window_tokens is not None else None
        compact["window_status"] = str(result.get("window_status") or "")[:40]
        compact["window_bound"] = str(result.get("window_bound") or "")[:16]
    if kind == "chat":
        compact["include_image_understanding"] = bool(include_image)
        compact["capabilities"] = compact_diagnostic_capabilities(result.get("capabilities") or {})
    return compact


def compact_diagnostic_capabilities(capabilities: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for name, value in capabilities.items():
        if not isinstance(value, dict):
            continue
        item = {
            "status": str(value.get("status") or "not_tested")[:40],
            "latency_ms": round(float(value.get("latency_ms") or 0), 1),
            "error_class": str(value.get("error_class") or "")[:120],
        }
        for key in (
            "usage_available",
            "stream_usage_fallback",
            "json_valid",
            "semantic_match",
            "temperature_accepted",
        ):
            if key in value:
                item[key] = bool(value.get(key))
        # LLM-2/3: which max-tokens field the model took. A string, not a flag —
        # and build_chat_request reads it back, so it must survive compaction.
        if "field" in value:
            item["field"] = str(value.get("field") or "")[:40]
        # Read back by `llm.structured_output_shape` and `llm.chat_window_budget`
        # under exactly these names. Dropping one does not fail: the reader falls
        # back to "not supported" / "unknown", so the feature is just silently off.
        if "shape" in value:
            item["shape"] = str(value.get("shape") or "")[:40]
        if "bound" in value:
            item["bound"] = str(value.get("bound") or "")[:16]
        if "max_input_tokens" in value:
            tokens = value.get("max_input_tokens")
            item["max_input_tokens"] = int(tokens) if tokens is not None else None
        if "supported_values" in value:
            raw_values = value.get("supported_values")
            item["supported_values"] = [
                effort
                for effort in REASONING_EFFORT_VALUES
                if isinstance(raw_values, list) and effort in raw_values
            ]
        compact[str(name)[:80]] = item
    return compact


def audit_diagnostic_metadata(result: dict[str, Any]) -> dict[str, Any]:
    metadata = {
        "kind": result.get("kind"),
        "status": result.get("status"),
        "provider": result.get("provider"),
        "model": result.get("model"),
        "latency_ms": result.get("latency_ms"),
        "error_class": result.get("error_class"),
        "embedding_dimension": result.get("embedding_dimension"),
        "include_image_understanding": result.get("include_image_understanding", False),
    }
    capabilities = result.get("capabilities")
    if isinstance(capabilities, dict):
        metadata["capabilities"] = {
            name: {"status": value.get("status"), "error_class": value.get("error_class", "")}
            for name, value in capabilities.items()
            if isinstance(value, dict)
        }
    return {key: value for key, value in metadata.items() if value not in (None, "")}


#: How many chat connections keep their probe result. Two hosts are in normal
#: use; the rest is room for candidates and changed sampling settings, each of
#: which is a connection of its own to the fingerprint.
CHAT_DIAGNOSTICS_KEPT = 5


def _chat_results_by_connection(
    diagnostics: dict[str, Any], result: dict[str, Any], *, active_fingerprint: str
) -> dict[str, Any]:
    """Add one result, keeping the most recently tested connections, oldest first.

    The connection in use is never evicted: testing candidates must not switch
    the live one back to unprobed defaults.
    """
    stored = diagnostics.get(CHAT_DIAGNOSTICS_BY_CONNECTION)
    kept = dict(stored) if isinstance(stored, dict) else {}
    # The slot about to be overwritten may hold the only copy of a result, when
    # it was written by a version that had nothing but that slot.
    previous = diagnostics.get("chat")
    for item in (previous, result):
        fingerprint = item.get("settings_fingerprint") if isinstance(item, dict) else None
        if fingerprint:
            kept.pop(fingerprint, None)
            kept[fingerprint] = item
    _evict_oldest_connections(kept, active_fingerprint)
    return kept


def _evict_oldest_connections(kept: dict[str, Any], active_fingerprint: str) -> None:
    """Trim a per-connection map (oldest first) in place, never dropping the one in use."""
    for fingerprint in list(kept):
        if len(kept) <= CHAT_DIAGNOSTICS_KEPT:
            break
        if fingerprint != active_fingerprint:
            del kept[fingerprint]


def _load_diagnostics(conn) -> dict[str, Any]:
    row = conn.execute("SELECT diagnostics_json FROM llm_settings WHERE id = 1").fetchone()
    try:
        diagnostics = loads(row["diagnostics_json"] or "{}") if row else {}
    except (TypeError, json.JSONDecodeError):
        return {}
    return diagnostics if isinstance(diagnostics, dict) else {}


def store_conformance_result(result: dict[str, Any], checked_settings: dict[str, Any]) -> dict[str, Any]:
    """File a run under the connection it was made on, which may no longer be the saved one."""
    fingerprint = chat_settings_fingerprint(checked_settings)
    with connect() as conn:
        diagnostics = _load_diagnostics(conn)
        stored = diagnostics.get(conformance.CONFORMANCE_BY_CONNECTION)
        kept = dict(stored) if isinstance(stored, dict) else {}
        kept[fingerprint] = conformance.merge_attempt(kept.pop(fingerprint, None), result, checked_settings)
        _evict_oldest_connections(kept, chat_settings_fingerprint(load_llm_settings(conn) or {}))
        diagnostics[conformance.CONFORMANCE_BY_CONNECTION] = kept
        conn.execute("UPDATE llm_settings SET diagnostics_json = ? WHERE id = 1", (dumps(diagnostics),))
        return load_llm_settings_for_display(conn)


def store_llm_diagnostic(kind: str, result: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        diagnostics = _load_diagnostics(conn)
        if kind == "chat":
            diagnostics[CHAT_DIAGNOSTICS_BY_CONNECTION] = _chat_results_by_connection(
                diagnostics, result,
                active_fingerprint=chat_settings_fingerprint(load_llm_settings(conn) or {}),
            )
        # For chat this is the latest test of any connection. Still written so a
        # rollback to a version that knows only this slot keeps working.
        diagnostics[kind] = result
        conn.execute("UPDATE llm_settings SET diagnostics_json = ? WHERE id = 1", (dumps(diagnostics),))
        return load_llm_settings_for_display(conn)


@router.post("/settings/test-chat", response_class=HTMLResponse)
async def test_chat_settings(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    provider: str = Form("openai_compatible"),
    base_url: str = Form(""),
    embedding_base_url: str = Form(""),
    api_key: str = Form(""),
    chat_model: str = Form(""),
    embedding_model: str = Form(""),
    embedding_query_prefix: str = Form(""),
    embedding_passage_prefix: str = Form(""),
    api_version: str = Form("2024-02-15-preview"),
    temperature: float = Form(0.2),
    reasoning_effort_mode: str = Form("auto"),
    reasoning_effort: str = Form("medium"),
    timeout_seconds: float = Form(60),
    embedding_provider: str = Form("openai_compatible"),
    embedding_api_key: str = Form(""),
    embedding_api_version: str = Form("2024-02-15-preview"),
    include_image_understanding: str | None = Form(None),
):
    with connect() as conn:
        existing_decrypted = load_llm_settings(conn) or {}
    candidate = candidate_settings_from_form(
        existing_decrypted,
        provider=provider,
        base_url=base_url,
        embedding_base_url=embedding_base_url,
        api_key=api_key,
        chat_model=chat_model,
        embedding_model=embedding_model,
        embedding_query_prefix=embedding_query_prefix,
        embedding_passage_prefix=embedding_passage_prefix,
        api_version=api_version,
        temperature=temperature,
        reasoning_effort_mode=reasoning_effort_mode,
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
        embedding_provider=embedding_provider,
        embedding_api_key=embedding_api_key,
        embedding_api_version=embedding_api_version,
    )
    include_image = bool(include_image_understanding)
    raw_result = await probe_chat_diagnostics(
        chat_settings(candidate),
        include_image=include_image,
        usage_context={"user_id": user["id"]},
    )
    compact = compact_diagnostic_result(
        "chat",
        raw_result,
        settings_fingerprint=chat_settings_fingerprint(candidate),
        include_image=include_image,
    )
    settings = store_llm_diagnostic("chat", compact)
    record_audit_event(
        request,
        user,
        "llm_settings_test_chat",
        "llm_settings",
        1,
        audit_diagnostic_metadata(compact),
        "normal",
    )
    logger.info(
        "settings_chat_tested admin_user_id=%s status=%s model=%s include_image=%s",
        user["id"],
        compact["status"],
        compact["model"],
        include_image,
    )
    notice = i18n.t("settings.diag_notice_chat")
    if request.headers.get("HX-Request") == "true":
        return render_diagnostic_card(request, user, settings, kind="chat", diagnostic_notice=notice)
    # Non-HTMX fallback keeps the endpoint usable without JS (and keeps direct
    # POSTs in tests meaningful), at the cost of the full re-render.
    return render_settings(request, user, settings, diagnostic_notice=notice, diagnostic_kind="chat")


@router.post("/settings/check-behavior", response_class=HTMLResponse)
async def check_model_behavior(request: Request, user: Annotated[dict, Depends(require_admin)]):
    """Run the behaviour check (Q0-7) on the saved chat connection.

    Takes no form values on purpose: only the saved row carries the excerpt-format
    and JSON switches live questions run with.
    """
    with connect() as conn:
        active = load_llm_settings(conn) or {}
    if not active.get("chat_model"):
        raise HTTPException(status_code=400, detail=i18n.t("error.conformance_no_chat_model"))
    result = await conformance.run_conformance_check(active, usage_context={"user_id": user["id"]})
    result["checked_at"] = utc_timestamp()
    settings = store_conformance_result(result, active)
    record_audit_event(
        request,
        user,
        "llm_settings_check_behavior",
        "llm_settings",
        1,
        {
            "model": result["model"],
            "calls": result["calls"],
            "latency_ms": result["latency_ms"],
            "checks": {
                name: {"passed": item["passed"], "inconclusive": item["inconclusive"], "total": item["total"]}
                for name, item in result["checks"].items()
            },
        },
        "normal",
    )
    context = _settings_context(user, settings, diagnostic_kind="conformance")
    context["conformance_ran"] = "judged" if conformance.has_verdict(result) else "no_verdict"
    if request.headers.get("HX-Request") == "true":
        # Also empties the reminder next to "saved", which is no longer true.
        return render(request, "_settings_conformance.html", {**context, "clear_conformance_reminder": True})
    return render(request, "settings.html", context)


@router.post("/settings/test-embedding", response_class=HTMLResponse)
async def test_embedding_settings(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    provider: str = Form("openai_compatible"),
    base_url: str = Form(""),
    embedding_base_url: str = Form(""),
    api_key: str = Form(""),
    chat_model: str = Form(""),
    embedding_model: str = Form(""),
    embedding_query_prefix: str = Form(""),
    embedding_passage_prefix: str = Form(""),
    api_version: str = Form("2024-02-15-preview"),
    temperature: float = Form(0.2),
    reasoning_effort_mode: str = Form("auto"),
    reasoning_effort: str = Form("medium"),
    timeout_seconds: float = Form(60),
    embedding_provider: str = Form("openai_compatible"),
    embedding_api_key: str = Form(""),
    embedding_api_version: str = Form("2024-02-15-preview"),
):
    with connect() as conn:
        existing_decrypted = load_llm_settings(conn) or {}
    candidate = candidate_settings_from_form(
        existing_decrypted,
        provider=provider,
        base_url=base_url,
        embedding_base_url=embedding_base_url,
        api_key=api_key,
        chat_model=chat_model,
        embedding_model=embedding_model,
        embedding_query_prefix=embedding_query_prefix,
        embedding_passage_prefix=embedding_passage_prefix,
        api_version=api_version,
        temperature=temperature,
        reasoning_effort_mode=reasoning_effort_mode,
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
        embedding_provider=embedding_provider,
        embedding_api_key=embedding_api_key,
        embedding_api_version=embedding_api_version,
    )
    raw_result = await probe_embedding_diagnostics(embedding_settings(candidate), usage_context={"user_id": user["id"]})
    compact = compact_diagnostic_result(
        "embedding",
        raw_result,
        settings_fingerprint=embedding_settings_fingerprint(candidate),
    )
    settings = store_llm_diagnostic("embedding", compact)
    record_audit_event(
        request,
        user,
        "llm_settings_test_embedding",
        "llm_settings",
        1,
        audit_diagnostic_metadata(compact),
        "normal",
    )
    logger.info(
        "settings_embedding_tested admin_user_id=%s status=%s model=%s dimension=%s",
        user["id"],
        compact["status"],
        compact["model"],
        compact.get("embedding_dimension"),
    )
    notice = i18n.t("settings.diag_notice_embedding")
    if request.headers.get("HX-Request") == "true":
        return render_diagnostic_card(request, user, settings, kind="embedding", diagnostic_notice=notice)
    return render_settings(
        request, user, settings, diagnostic_notice=notice, diagnostic_kind="embedding", active_tab="embedding"
    )


@router.post("/settings/ingest", response_class=HTMLResponse)
async def update_ingest_settings(request: Request, user: Annotated[dict, Depends(require_admin)]):
    """Save admin overrides for the 檔案處理 fields (apply to the next parsed source).

    All submitted fields are validated before anything is stored. Only a field
    whose value differs from the one in effect is written: re-saving the form
    must not turn an untouched deployment default into a pinned admin override.
    """
    # Read the raw form: FastAPI's Form(None) turns an empty field into None,
    # which would make "submitted blank" look like "not submitted" and pass.
    form = await request.form()
    submitted = {field: str(form[field]) for field in INGEST_FIELDS if field in form}
    with connect() as conn:
        settings = load_llm_settings_for_display(conn)
    try:
        validated = {field: system_settings.validate(INGEST_FIELDS[field], raw) for field, raw in submitted.items()}
    except ValueError as exc:
        return render_settings(
            request, user, settings, active_tab="ingest",
            ingest_error=str(exc), ingest_submitted=submitted, status_code=400,
        )
    changed = 0
    for field, value in validated.items():
        key = INGEST_FIELDS[field]
        before, before_source = system_settings.effective(key)
        if value == before:
            continue
        after = system_settings.set_override(key, value, user["id"])
        changed += 1
        record_audit_event(
            request, user, "ingest_settings_updated", "system_settings", None,
            {"key": key, "before": before, "before_source": before_source, "after": after},
        )
        logger.info(
            "ingest_settings_updated setting=%s old=%s new=%s admin_user_id=%s",
            key, before, after, user["id"],
        )
    return render_settings(
        request, user, settings, active_tab="ingest",
        ingest_notice=i18n.t("settings.ingest_saved" if changed else "settings.ingest_unchanged"),
    )


@router.post("/settings/ingest/reset", response_class=HTMLResponse)
def reset_ingest_settings(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    key: str = Form(system_settings.EXTRACT_TIMEOUT_KEY),
):
    """Drop one admin override so the deployment value applies again."""
    if key not in INGEST_FIELDS.values():
        raise HTTPException(status_code=400, detail=i18n.t("settings.ingest_unknown_setting"))
    with connect() as conn:
        settings = load_llm_settings_for_display(conn)
    before, before_source = system_settings.effective(key)
    system_settings.clear_override(key)
    after, _ = system_settings.effective(key)
    record_audit_event(
        request, user, "ingest_settings_reset", "system_settings", None,
        {"key": key, "before": before, "before_source": before_source, "after": after},
    )
    logger.info(
        "ingest_settings_reset setting=%s old=%s new=%s admin_user_id=%s",
        key, before, after, user["id"],
    )
    return render_settings(
        request, user, settings, active_tab="ingest",
        ingest_notice=i18n.t("settings.ingest_reset_done"),
    )


@router.post("/settings")
async def update_settings(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    provider: str = Form("openai_compatible"),
    base_url: str = Form(""),
    embedding_base_url: str = Form(""),
    api_key: str = Form(""),
    chat_model: str = Form(""),
    embedding_model: str = Form(""),
    embedding_query_prefix: str = Form(""),
    embedding_passage_prefix: str = Form(""),
    api_version: str = Form("2024-02-15-preview"),
    temperature: float = Form(0.2),
    reasoning_effort_mode: str = Form("auto"),
    reasoning_effort: str = Form("medium"),
    timeout_seconds: float = Form(60),
    embedding_provider: str = Form("openai_compatible"),
    embedding_api_key: str = Form(""),
    embedding_api_version: str = Form("2024-02-15-preview"),
    # O5b: an unchecked checkbox sends nothing, so absent means off.
    structured_output_enabled: bool = Form(False),
    # W2: tagged excerpt format. No probe gates these: they change prompt text,
    # not a request field an endpoint could reject.
    answer_excerpt_tags_enabled: bool = Form(False),
    judge_excerpt_tags_enabled: bool = Form(False),
):
    """Validate and save global LLM provider settings.

    Chat and embedding have independent connections (provider / key /
    api-version), so they can point at different services. Probes the embedding
    endpoint before persisting when embedding-affecting fields changed, so
    connectivity errors and dim mismatches surface at save time instead of at
    first ingest.
    """
    if provider not in {"openai_compatible", "azure_openai"}:
        raise HTTPException(status_code=400, detail=i18n.t("error.unsupported_llm_provider"))
    if embedding_provider not in {"openai_compatible", "azure_openai"}:
        raise HTTPException(status_code=400, detail=i18n.t("error.unsupported_embedding_provider"))

    with connect() as conn:
        existing_row = conn.execute("SELECT * FROM llm_settings WHERE id = 1").fetchone()
        existing = dict(existing_row) if existing_row else {}
        existing_decrypted = load_llm_settings(conn) or {}
        # The stored keys are either Fernet ciphertext or legacy plaintext.
        # Either way they are opaque to us here; we keep the stored value when
        # the form field was left blank (the "keep existing" UX).
        if api_key.strip():
            stored_key = encrypt_for_storage(api_key.strip())
        else:
            stored_key = existing.get("api_key", "")
        if embedding_api_key.strip():
            stored_embedding_key = encrypt_for_storage(embedding_api_key.strip())
        else:
            stored_embedding_key = existing.get("embedding_api_key", "")

        # Decide whether the embedding endpoint changed materially. If it
        # didn't, skip the probe — admins editing temperature shouldn't be
        # forced to be online with the LLM service to save settings.
        embedding_changed = (
            embedding_model.strip() != (existing.get("embedding_model") or "")
            or embedding_base_url.strip() != (existing.get("embedding_base_url") or "")
            or embedding_provider != (existing.get("embedding_provider") or "openai_compatible")
            or embedding_api_version.strip() != (existing.get("embedding_api_version") or "")
            or bool(embedding_api_key.strip())
        )

    candidate = candidate_settings_from_form(
        existing_decrypted,
        provider=provider,
        base_url=base_url,
        embedding_base_url=embedding_base_url,
        api_key=api_key,
        chat_model=chat_model,
        embedding_model=embedding_model,
        embedding_query_prefix=embedding_query_prefix,
        embedding_passage_prefix=embedding_passage_prefix,
        api_version=api_version,
        temperature=temperature,
        reasoning_effort_mode=reasoning_effort_mode,
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
        embedding_provider=embedding_provider,
        embedding_api_key=embedding_api_key,
        embedding_api_version=embedding_api_version,
        structured_output_enabled=structured_output_enabled,
        answer_excerpt_tags_enabled=answer_excerpt_tags_enabled,
        judge_excerpt_tags_enabled=judge_excerpt_tags_enabled,
    )
    # O5b, same fail-closed rule as fixed reasoning effort: a positive probe only
    # permits the feature. Turning it on against an endpoint that never proved it
    # would send a constraint the server ignores or rejects on every JSON call.
    if structured_output_enabled and not structured_output_shape(candidate):
        raise HTTPException(status_code=400, detail=i18n.t("error.structured_output_not_verified"))
    if reasoning_effort_mode == "fixed":
        supported = chat_sampling_support(candidate)["reasoning_efforts"]
        if reasoning_effort not in supported:
            raise HTTPException(
                status_code=400,
                detail=i18n.t("error.reasoning_effort_not_verified", value=reasoning_effort),
            )

    if embedding_changed and embedding_model.strip():
        # Build a candidate settings dict with the plaintext key so we can
        # actually call the API. Falls back to the existing decrypted key
        # when the form field was left blank.
        with connect() as conn:
            existing_decrypted = load_llm_settings(conn) or {}
        probe_settings = embedding_settings({
            "embedding_provider": embedding_provider,
            "embedding_base_url": embedding_base_url.strip(),
            "embedding_api_key": embedding_api_key.strip() or existing_decrypted.get("embedding_api_key", ""),
            "embedding_model": embedding_model.strip(),
            "embedding_api_version": embedding_api_version.strip(),
            "timeout_seconds": timeout_seconds,
        })
        try:
            new_dim = await probe_embedding_dimension(probe_settings)
        except Exception as exc:
            logger.warning("settings_probe_failed user_id=%s err=%s", user["id"], exc)
            raise HTTPException(
                status_code=400,
                detail=i18n.t("error.embedding_endpoint_unreachable"),
            )
        current_dim = vector_probe_index_dimension()["dimension"]
        if current_dim is not None and current_dim != new_dim:
            raise HTTPException(
                status_code=400,
                detail=i18n.t(
                    "error.embedding_dimension_mismatch",
                    current_dim=current_dim,
                    new_dim=new_dim,
                ),
            )

    with connect() as conn:
        conn.execute(
            """
            UPDATE llm_settings
            SET provider = ?, base_url = ?, embedding_base_url = ?, api_key = ?,
                chat_model = ?, embedding_model = ?,
                embedding_query_prefix = ?, embedding_passage_prefix = ?,
                api_version = ?, temperature = ?, reasoning_effort_mode = ?,
                reasoning_effort = ?, timeout_seconds = ?,
                embedding_provider = ?, embedding_api_key = ?, embedding_api_version = ?,
                structured_output_enabled = ?,
                answer_excerpt_tags_enabled = ?, judge_excerpt_tags_enabled = ?
            WHERE id = 1
            """,
            (
                provider,
                base_url.strip(),
                embedding_base_url.strip(),
                stored_key,
                chat_model.strip(),
                embedding_model.strip(),
                # Prefixes are stored verbatim — the trailing space in "query: "
                # / "passage: " is significant, so they must NOT be stripped.
                embedding_query_prefix,
                embedding_passage_prefix,
                api_version.strip(),
                temperature,
                reasoning_effort_mode,
                reasoning_effort,
                timeout_seconds,
                embedding_provider,
                stored_embedding_key,
                embedding_api_version.strip(),
                1 if structured_output_enabled else 0,
                1 if answer_excerpt_tags_enabled else 0,
                1 if judge_excerpt_tags_enabled else 0,
            ),
        )
        settings = load_llm_settings_for_display(conn)
        saved_settings = load_llm_settings(conn) or {}
    # Only when this save changed what the check covers, so that editing the
    # embedding side does not nag about chat.
    chat_changed = (
        chat_settings_fingerprint(saved_settings) != chat_settings_fingerprint(existing_decrypted)
        or conformance.request_switches(saved_settings) != conformance.request_switches(existing_decrypted)
    )
    needs_check = (
        chat_changed
        and bool(saved_settings.get("chat_model"))
        and conformance.conformance_for(saved_settings)[0] != conformance.STATE_CURRENT
    )
    audited_fields = {
        "provider": {"before": existing.get("provider"), "after": provider},
        "base_url_set": {"before": bool((existing.get("base_url") or "").strip()), "after": bool(base_url.strip())},
        "embedding_base_url_set": {
            "before": bool((existing.get("embedding_base_url") or "").strip()),
            "after": bool(embedding_base_url.strip()),
        },
        "chat_model": {"before": existing.get("chat_model") or "", "after": chat_model.strip()},
        "embedding_model": {"before": existing.get("embedding_model") or "", "after": embedding_model.strip()},
        "embedding_query_prefix_changed": embedding_query_prefix != (existing.get("embedding_query_prefix") or ""),
        "embedding_passage_prefix_changed": embedding_passage_prefix != (existing.get("embedding_passage_prefix") or ""),
        "api_version": {"before": existing.get("api_version") or "", "after": api_version.strip()},
        "temperature": {"before": existing.get("temperature"), "after": temperature},
        "reasoning_effort_mode": {
            "before": existing.get("reasoning_effort_mode") or "auto",
            "after": reasoning_effort_mode,
        },
        "reasoning_effort": {
            "before": existing.get("reasoning_effort") or "medium",
            "after": reasoning_effort,
        },
        "timeout_seconds": {"before": existing.get("timeout_seconds"), "after": timeout_seconds},
        "api_key_changed": bool(api_key.strip()),
        "embedding_provider": {
            "before": existing.get("embedding_provider"),
            "after": embedding_provider,
        },
        "embedding_api_version": {
            "before": existing.get("embedding_api_version") or "",
            "after": embedding_api_version.strip(),
        },
        "embedding_api_key_changed": bool(embedding_api_key.strip()),
        "embedding_changed": embedding_changed,
        "answer_excerpt_tags_enabled": {
            "before": bool(existing.get("answer_excerpt_tags_enabled")),
            "after": bool(answer_excerpt_tags_enabled),
        },
        "judge_excerpt_tags_enabled": {
            "before": bool(existing.get("judge_excerpt_tags_enabled")),
            "after": bool(judge_excerpt_tags_enabled),
        },
    }
    record_audit_event(
        request,
        user,
        "llm_settings_updated",
        "llm_settings",
        1,
        audited_fields,
        "high" if embedding_changed or api_key.strip() or embedding_api_key.strip() else "normal",
    )
    # 誤報："api_key_changed" 記的是 bool；金鑰本體只經 security.py 加密入庫。
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.info(
        "settings_updated admin_user_id=%s provider=%s base_url_set=%s embedding_base_url_set=%s chat_model_set=%s embedding_model_set=%s api_version=%s temperature=%s reasoning_effort_mode=%s reasoning_effort=%s timeout_seconds=%s api_key_changed=%s",
        user["id"],
        provider,
        bool(base_url.strip()),
        bool(embedding_base_url.strip()),
        bool(chat_model.strip()),
        bool(embedding_model.strip()),
        api_version.strip(),
        temperature,
        reasoning_effort_mode,
        reasoning_effort,
        timeout_seconds,
        bool(api_key.strip()),
    )
    return render_settings(request, user, settings, saved=True, conformance_reminder=needs_check)
