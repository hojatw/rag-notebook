"""Admin Eval Workbench (E1): retrieval-profile management and eval set / item /
run / compare endpoints, plus their supporting helpers.

Extracted from ``app/main.py`` to keep the HTTP layer thin. These routes live on
an APIRouter that ``app/main.py`` mounts; route paths and behaviour are
unchanged. Read ``docs/RETRIEVAL.md`` and ``docs/ROADMAP.md`` (Eval Workbench)
before changing eval scope or scoring.
"""

import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import i18n
from .db import connect, dumps, load_llm_settings, loads
from .domain_policy import (
    MAX_SNAPSHOT_JSON_CHARS,
    DomainPolicyValidationError,
    domain_config_summary,
    load_domain_config,
    match_domain_hints,
    matched_answer_notes,
    snapshot_domain_config,
    spreadsheet_answer_guard,
    validate_domain_snapshot,
)
from . import llm
from .governance import record_ai_safety_events
from .llm import capability_snapshot, generate_eval_candidates, judge_answer

#: Display labels for `eval_runs.llm_snapshot_json`. Keys must match what
#: `llm.capability_snapshot` writes — the compare view iterates this, so a key
#: renamed on one side silently disappears from the diff rather than erroring.
#: E1g: the `llm_snapshot` keys whose change makes a metric diff unattributable.
#: Everything else in the snapshot (sampling shape, output-cap field, structured
#: output) changes *how* a model is called; these two change *which model
#: answered*, which no profile diff can account for.
COMPARABILITY_CRITICAL_KEYS = ("chat_model", "embedding_model")

#: What a run recorded before a snapshot key existed was actually using. The
#: tagged format did not exist then, so an absent key is "plain", not a change.
LLM_SNAPSHOT_DEFAULTS = {"answer_excerpt_format": "plain", "judge_excerpt_format": "plain"}

LLM_SNAPSHOT_LABELS = {
    "chat_model": "對話模型",
    "embedding_model": "Embedding 模型",
    "structured_output": "限定 JSON 輸出格式",
    "answer_excerpt_format": "回答的摘錄格式",
    "judge_excerpt_format": "評審的摘錄格式",
    "temperature_sent": "送出 temperature",
    "max_tokens_field": "輸出上限欄位",
    "reasoning_effort_mode": "Reasoning effort policy",
    "embedding_window_tokens": "Embedding 輸入視窗",
}
from .main import (
    TEXT_FORM_LIMITS,
    _json_download,
    record_audit_event,
    render,
    require_admin,
    verify_multipart_csrf,
)
from .retrieval import (
    ACTIVE_RETRIEVAL_PARAMS,
    FINAL_CHUNK_COUNT,
    PROFILE_PARAM_LABELS,
    active_low_confidence_threshold,
    active_retrieval_params,
    coerce_profile_params,
    current_retrieval_profile_params,
    profile_param_rows,
    profile_params_for_display,
    resolve_retrieval_params,
    retrieve,
    set_active_retrieval_params,
)

logger = logging.getLogger(__name__)

router = APIRouter()

def _form_flag(value: str | None) -> bool:
    """Interpret an HTML checkbox without accepting client-side configuration."""
    return (value or "").strip().lower() in {"1", "on", "true", "yes"}


def _frozen_domain_snapshot(value: str | None) -> tuple[dict[str, Any], str]:
    """Parse a stored E2 snapshot without ever falling back to live configuration.

    Old runs legitimately have an empty snapshot.  A malformed or structurally
    incomplete value is also treated as the safe baseline, but gets a distinct
    status so admin diagnostics can distinguish it from a pre-E2 run.
    """
    raw = (value or "").strip()
    if not raw or raw == "{}":
        return {}, "unavailable"
    if len(raw) > MAX_SNAPSHOT_JSON_CHARS:
        return {}, "invalid"
    try:
        snapshot = validate_domain_snapshot(loads(raw))
    except (DomainPolicyValidationError, TypeError, ValueError):
        return {}, "invalid"
    return snapshot, "available"


def _run_domain_context(run: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Return frozen snapshot, safe compact summary, and parse status for a run."""
    snapshot, snapshot_status = _frozen_domain_snapshot(run.get("domain_config_snapshot_json"))
    summary = domain_config_summary(snapshot)
    summary["snapshot_status"] = snapshot_status
    # A run's persisted flags are part of its immutable execution contract.  They
    # remain authoritative even if a malformed snapshot claims otherwise.
    summary["hints_enabled"] = bool(run.get("domain_hints_enabled")) and bool(snapshot.get("hints_enabled"))
    summary["answer_policy_enabled"] = bool(run.get("answer_policy_enabled")) and bool(
        snapshot.get("answer_policy_enabled")
    )
    return snapshot, summary, snapshot_status


async def _retrieve_for_eval(
    question: str,
    settings: dict,
    user_id: int,
    source_ids: list[int],
    params: dict[str, Any],
    usage_context: dict[str, Any],
    matched_hints: list[dict[str, Any]],
    domain_limits: dict[str, int] | None = None,
) -> list[dict]:
    kwargs: dict[str, Any] = {"params": params, "usage_context": usage_context}
    if matched_hints:
        kwargs["domain_hints"] = matched_hints
    if domain_limits:
        kwargs["domain_limits"] = domain_limits
    return await retrieve(question, None, settings, [], user_id, source_ids, **kwargs)


async def _generate_eval_answer_result(
    question: str,
    retrieved: list[dict],
    settings: dict,
    usage_context: dict[str, Any],
    *,
    answer_policy: str,
    answer_notes: list[str],
    spreadsheet_guard: bool,
    domain_limits: dict[str, int] | None = None,
) -> tuple[str, bool]:
    """Generate an Eval answer and consume E2's structural abstention result."""
    result = await llm.generate_answer_result(
        question,
        retrieved,
        settings,
        call_type="eval_answer",
        usage_context=usage_context,
        answer_policy=answer_policy,
        answer_notes=answer_notes,
        spreadsheet_guard=spreadsheet_guard,
        domain_limits=domain_limits,
    )
    return result.text, result.abstained


def ensure_default_retrieval_profile(conn, admin_user_id: int | None = None) -> dict:
    """Ensure there is a baseline profile reflecting current app config."""
    row = conn.execute(
        "SELECT * FROM retrieval_profiles WHERE is_active = 1 ORDER BY id ASC LIMIT 1"
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT * FROM retrieval_profiles ORDER BY id ASC LIMIT 1"
        ).fetchone()
    if row is None:
        cursor = conn.execute(
            """
            INSERT INTO retrieval_profiles (name, description, params_json, is_active, is_default, created_by)
            VALUES (?, ?, ?, 1, 1, ?)
            """,
            (
                "目前系統預設",
                "從 app/config.py 目前 retrieval 設定建立的 baseline profile。",
                dumps(current_retrieval_profile_params()),
                admin_user_id,
            ),
        )
        row = conn.execute("SELECT * FROM retrieval_profiles WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return dict(row)


def load_eval_set(conn, eval_set_id: int) -> dict:
    row = conn.execute(
        """
        SELECT es.*, n.title AS notebook_title, n.emoji AS notebook_emoji, u.username AS target_username
        FROM eval_sets es
        JOIN notebooks n ON n.id = es.notebook_id
        JOIN users u ON u.id = es.target_user_id
        WHERE es.id = ?
        """,
        (eval_set_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=i18n.t("error.eval_set_not_found"))
    return dict(row)


def split_expected_substrings(value: str) -> list[str]:
    """Normalize newline-separated expected evidence snippets from the admin form."""
    return [line.strip() for line in (value or "").splitlines() if line.strip()]


def generated_eval_snippet(text: str, limit: int = 80) -> str:
    snippet = " ".join((text or "").split())
    if len(snippet) <= limit:
        return snippet
    return snippet[:limit].rsplit(" ", 1)[0] or snippet[:limit]


def generated_eval_question(filename: str, snippet: str) -> str:
    anchor = snippet[:72]
    suffix = "..." if len(snippet) > 72 else ""
    return f"「{anchor}{suffix}」這段內容的重點是什麼？來源：{filename}"


EVAL_ITEM_TYPE_LABELS = {
    "answerable": "可回答",
    "cross_lingual": "跨語言",
    "unanswerable": "不可回答",
}


def normalize_eval_item_type(value: str | None) -> str:
    item_type = (value or "answerable").strip().lower()
    return item_type if item_type in EVAL_ITEM_TYPE_LABELS else "answerable"


def eval_item_type_options() -> list[dict[str, str]]:
    return [
        {"value": "answerable", "label": "一般可回答"},
        {"value": "cross_lingual", "label": "跨語言"},
        {"value": "unanswerable", "label": "不可回答"},
    ]


def eval_authoring_chunks(
    conn,
    eval_set: dict,
    source_ids: list[int] | None,
    limit: int,
) -> list[dict[str, Any]]:
    """Fetch bounded chunks for LLM eval authoring, spread across sources."""
    source_ids = [int(value) for value in (source_ids or []) if int(value) > 0]
    params: list[Any] = [eval_set["notebook_id"], eval_set["target_user_id"]]
    source_filter = ""
    if source_ids:
        placeholders = ",".join("?" for _ in source_ids)
        source_filter = f"AND s.id IN ({placeholders})"
        params.extend(source_ids)
    params.append(max(1, min(limit, 24)))
    rows = conn.execute(
        f"""
        WITH eligible AS (
            SELECT
                c.id AS chunk_id,
                c.text,
                c.location,
                c.chunk_index,
                s.id AS source_id,
                s.filename,
                ROW_NUMBER() OVER (
                    PARTITION BY s.id
                    ORDER BY c.chunk_index ASC, c.id ASC
                ) AS chunk_rank
            FROM chunks c
            JOIN sources s ON s.id = c.source_id
            WHERE s.notebook_id = ? AND s.user_id = ? AND s.status = 'indexed'
              AND TRIM(c.text) != ''
              {source_filter}
        )
        SELECT chunk_id, source_id, filename, location, text
        FROM eligible
        ORDER BY chunk_rank ASC, source_id DESC, chunk_id ASC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def eval_item_hit_rank(item: dict, retrieved: list[dict]) -> int | None:
    expected_source_id = item.get("expected_source_id")
    expected_chunk_id = item.get("expected_chunk_id")
    substrings = item.get("expected_substrings") or []
    has_criteria = bool(expected_source_id or expected_chunk_id or substrings)
    if not has_criteria:
        return None
    for rank, chunk in enumerate(retrieved, start=1):
        if expected_source_id and int(chunk.get("source_id") or 0) != int(expected_source_id):
            continue
        if expected_chunk_id and int(chunk.get("id") or 0) != int(expected_chunk_id):
            continue
        if substrings and not any(snippet in chunk.get("text", "") for snippet in substrings):
            continue
        return rank
    return 0


def eval_result_diagnosis(result: dict) -> str:
    if result.get("status") == "hit":
        rank = result.get("hit_rank")
        return f"命中預期依據，rank {rank}。" if rank else "命中預期依據。"
    if result.get("status") == "unscored":
        return "此題沒有設定 expected source/chunk/substrings，因此不納入 Recall/MRR。"
    if result.get("status") == "error":
        return result.get("error") or "執行此題時發生錯誤。"

    retrieved = result.get("retrieved") or []
    if not retrieved:
        return "沒有找回任何 chunk。"
    expected_source_id = result.get("expected_source_id")
    expected_chunk_id = result.get("expected_chunk_id")
    expected_substrings = result.get("expected_substrings") or []
    retrieved_source_ids = {int(chunk.get("source_id") or 0) for chunk in retrieved}
    retrieved_chunk_ids = {int(chunk.get("chunk_id") or 0) for chunk in retrieved}

    reasons = []
    if expected_source_id and int(expected_source_id) not in retrieved_source_ids:
        reasons.append("未找回預期來源。")
    elif expected_source_id:
        reasons.append("有找回同一來源，但不是預期 chunk/片段。")
    if expected_chunk_id and int(expected_chunk_id) not in retrieved_chunk_ids:
        reasons.append("預期 chunk 不在目前 top-k 結果中。")
    if expected_substrings:
        retrieved_text = " ".join(str(chunk.get("snippet") or "") for chunk in retrieved)
        missing = [snippet for snippet in expected_substrings if snippet not in retrieved_text]
        if missing:
            reasons.append("預期 substring 沒出現在 retrieved snippets。")
    return " ".join(reasons) or "找回結果未符合此題的 expected criteria。"


def compact_retrieved_chunks(retrieved: list[dict]) -> list[dict[str, Any]]:
    compact = []
    for rank, chunk in enumerate(retrieved, start=1):
        compact.append({
            "rank": rank,
            "chunk_id": chunk.get("id"),
            "source_id": chunk.get("source_id"),
            "filename": chunk.get("filename", ""),
            "location": chunk.get("location", ""),
            "score": round(float(chunk.get("score") or 0.0), 4),
            "vector_score": round(float(chunk.get("vector_score") or 0.0), 4),
            "keyword_score": round(float(chunk.get("keyword_score") or 0.0), 4),
            "snippet": " ".join((chunk.get("text") or "").split())[:220],
        })
    return compact


def run_metrics_from_results(
    results: list[dict],
    threshold: float | None = None,
    final_chunk_count: int | None = None,
) -> dict[str, Any]:
    if threshold is None:
        threshold = active_low_confidence_threshold()
    if final_chunk_count is None:
        final_chunk_count = int(ACTIVE_RETRIEVAL_PARAMS.get("final_chunk_count", FINAL_CHUNK_COUNT))
    scored = [r for r in results if r["status"] in {"hit", "miss"}]
    hits = [r for r in scored if r["status"] == "hit"]
    total = len(results)
    scored_count = len(scored)
    latencies = [float(r.get("latency_ms") or 0.0) for r in results]
    top_scores = [float(r.get("top_score") or 0.0) for r in results]
    mrr = sum(1 / int(r["hit_rank"]) for r in hits if r.get("hit_rank")) / scored_count if scored_count else 0.0
    recall = len(hits) / scored_count if scored_count else 0.0
    low_confidence = sum(1 for score in top_scores if score < threshold)
    return {
        "total": total,
        "scored": scored_count,
        "hits": len(hits),
        "misses": sum(1 for r in scored if r["status"] == "miss"),
        "unscored": sum(1 for r in results if r["status"] == "unscored"),
        "errors": sum(1 for r in results if r["status"] == "error"),
        "recall_at_k": round(recall, 4),
        "mrr": round(mrr, 4),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
        "avg_top_score": round(sum(top_scores) / len(top_scores), 4) if top_scores else 0.0,
        "low_confidence_rate": round(low_confidence / total, 4) if total else 0.0,
        "threshold": threshold,
        "final_chunk_count": final_chunk_count,
    }


def _not_applicable_judge() -> dict[str, Any]:
    """Judge payload for items that were never LLM-judged (abstained or generate error).

    The three LLM dimensions are marked ``not_applicable`` with null scores; only the
    deterministic abstain block (attached by the caller) carries a real signal.
    """
    return {
        "answer_quality": {"label": "not_applicable", "score": None, "rationale": ""},
        "groundedness": {"score": None, "unsupported_claims": [], "rationale": ""},
        "citation_correctness": {"score": None, "wrong_citations": [], "rationale": ""},
        "judge_ok": None,
        "judge_model": "",
    }


def answer_is_refusal(answer_text: str) -> bool:
    """Backward-compatible helper backed only by E2's structural protocol."""
    return llm.parse_answer_result(answer_text).abstained


# NOTE (E1e-2, removed 2026-07-25): there used to be a `substring_hit_rate` here that
# scored how many `expected_substrings` appeared verbatim in the generated answer, as a
# deterministic anchor for answer_quality. It was withdrawn because that field is an
# *evidence* anchor, not an answer anchor: `eval_item_hit_rank` matches it against chunk
# text to prove the right passage was retrieved, and items are populated with things like
# document headers. A correct summarising answer never repeats them, so the metric read
# ~0.28 while every answer was in fact fine — a false signal, and it also fed document
# headers into the judge prompt as "expected evidence". Retrieval-side coverage is already
# measured by `eval_item_hit_rank`. A real answer-side anchor needs its own field
# (`expected_answer_substrings`); see QUALITY.md before reintroducing one.


async def judge_eval_item(
    question: str,
    item: dict,
    retrieved: list[dict],
    top_score: float,
    threshold: float,
    settings: dict,
    usage_context: dict[str, Any],
    *,
    answer_policy: str = "",
    answer_notes: list[str] | None = None,
    spreadsheet_guard: bool = False,
    domain_limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    """E1e-2: deterministically decide abstain, then optionally generate + judge one answer.

    Returns ``{answer_text, answer_outcome, judge}``. ``abstain_correctness`` is always
    computed (deterministic and the most trustworthy dimension); the three LLM dimensions
    stay ``not_applicable`` on abstain, and any generate/judge failure surfaces as
    ``answer_outcome='error'`` without losing the abstain signal or failing the whole run.
    The judge output is a reference signal, not ground truth (G1c posture).
    """
    item_type = item.get("item_type") or "answerable"
    expected_abstain = item_type == "unanswerable"
    # Mirror ask()'s abstain decision, but against the run's frozen threshold snapshot
    # (not the live applied threshold) so the run stays internally consistent.
    retrieval_gated = (not retrieved) or (top_score < threshold)

    def _abstain_block(refused_at_generation: bool) -> dict[str, Any]:
        """System-level refusal = score gate OR the model declining in its own answer.

        `did_abstain` stays the authoritative "the system refused" flag the metrics read;
        the two sub-signals are recorded separately so a reviewer can tell which layer
        caught it (that distinction is what threshold tuning decisions hang on).
        """
        system_refused = retrieval_gated or refused_at_generation
        return {
            "did_abstain": system_refused,
            "retrieval_gated": retrieval_gated,
            "refused_at_generation": refused_at_generation,
            "expected_abstain": expected_abstain,
            "correct": system_refused == expected_abstain,
        }

    if retrieval_gated:
        judge = _not_applicable_judge()
        judge["abstain"] = _abstain_block(False)
        return {"answer_text": i18n.t("chat.abstain"), "answer_outcome": "abstained", "judge": judge}
    expected_answer = item.get("expected_answer") or ""
    try:
        answer_text, refused_at_generation = await _generate_eval_answer_result(
            question,
            retrieved,
            settings,
            usage_context,
            answer_policy=answer_policy,
            answer_notes=answer_notes or [],
            spreadsheet_guard=spreadsheet_guard,
            domain_limits=domain_limits,
        )
        if refused_at_generation:
            judge = _not_applicable_judge()
            judge["abstain"] = _abstain_block(True)
            return {"answer_text": i18n.t("chat.abstain"), "answer_outcome": "abstained", "judge": judge}
        judge = await judge_answer(
            question=question,
            generated_answer=answer_text,
            expected_answer=expected_answer,
            item_type=item_type,
            retrieved_chunks=retrieved,
            settings=settings,
            usage_context=usage_context,
        )
        # Route A grades answer_quality *by comparison with the reference answer*. With no
        # reference the judge has nothing to compare against and will still emit a label —
        # manufacturing a signal from nothing. Discard it rather than pool it into
        # correct_rate. groundedness/citation stay valid: they only need the chunks.
        judge["has_reference_answer"] = bool(expected_answer.strip())
        if not judge["has_reference_answer"]:
            judge["answer_quality"] = {"label": "not_applicable", "score": None, "rationale": ""}
    except Exception as exc:
        # Generation failed (judge_answer swallows its own errors into judge_ok=False).
        # Keep the deterministic abstain signal; this item is an error, the run continues.
        logger.exception("eval_judge_item_failed item_id=%s", item.get("id"))
        judge = _not_applicable_judge()
        # No answer was produced, so path ② cannot have fired.
        judge["abstain"] = _abstain_block(False)
        judge["error"] = str(exc)[:300]
        return {"answer_text": "", "answer_outcome": "error", "judge": judge}
    judge["abstain"] = _abstain_block(False)
    return {"answer_text": answer_text, "answer_outcome": "answered", "judge": judge}


def judge_metrics_from_results(results: list[dict]) -> dict[str, Any]:
    """Aggregate E1e-2 answer-quality signals from per-item judge payloads.

    Kept under ``metrics_json.judge`` and never mixed into Recall/MRR. Only items that
    were judged (answer_outcome answered/abstained/error with a judge payload) contribute.
    Scored LLM dimensions come only from ``answered`` items whose judge parsed
    (``judge_ok``); abstain correctness is deterministic and counts every judged item.
    Reference signal for human review, not ground truth.

    ``answer_quality`` is aggregated over a **narrower** population than groundedness and
    citation: only items carrying a reference answer can be graded comparatively, so
    `correct_rate` is a rate over `answer_quality.scored`, not over every answered item.
    Items without a reference are counted in `answer_quality.not_applicable` instead of
    inflating the rate (QUALITY.md Q1-6).
    """
    judged = [r for r in results if r.get("answer_outcome") in {"answered", "abstained", "error"} and r.get("judge")]
    answered = [r for r in judged if r.get("answer_outcome") == "answered"]
    scorable = [r for r in answered if (r.get("judge") or {}).get("judge_ok")]
    labels = {"correct": 0, "partial": 0, "incorrect": 0}
    groundedness_scores: list[float] = []
    citation_scores: list[float] = []
    quality_scored = 0
    for r in scorable:
        judge = r["judge"]
        label = (judge.get("answer_quality") or {}).get("label")
        if label in labels:
            labels[label] += 1
            quality_scored += 1
        groundedness_scores.append(float((judge.get("groundedness") or {}).get("score") or 0.0))
        citation_scores.append(float((judge.get("citation_correctness") or {}).get("score") or 0.0))
    # Abstain correctness is deterministic, so every judged item (incl. generate errors)
    # carries it; split so a reviewer sees false refusals on answerable items separately
    # from correct refusals on unanswerable ones.
    with_abstain = [r for r in judged if (r.get("judge") or {}).get("abstain")]
    unanswerable = [r for r in with_abstain if r["judge"]["abstain"]["expected_abstain"]]
    answerable = [r for r in with_abstain if not r["judge"]["abstain"]["expected_abstain"]]
    correct_refusals = sum(1 for r in unanswerable if r["judge"]["abstain"]["did_abstain"])
    false_refusals = sum(1 for r in answerable if r["judge"]["abstain"]["did_abstain"])
    abstain_correct = sum(1 for r in with_abstain if r["judge"]["abstain"]["correct"])

    def _avg(values: list[float]) -> float:
        return round(sum(values) / len(values), 4) if values else 0.0

    return {
        "judged": len(judged),
        "answered": len(answered),
        "abstained": sum(1 for r in judged if r.get("answer_outcome") == "abstained"),
        "errors": sum(1 for r in judged if r.get("answer_outcome") == "error"),
        "judge_ok": len(scorable),
        "judge_failed": len(answered) - len(scorable),
        "answer_quality": {
            "correct": labels["correct"],
            "partial": labels["partial"],
            "incorrect": labels["incorrect"],
            # Rate over items that actually had a reference answer — never over all answered.
            "correct_rate": round(labels["correct"] / quality_scored, 4) if quality_scored else 0.0,
            "scored": quality_scored,
            "not_applicable": len(scorable) - quality_scored,
        },
        "groundedness_avg": _avg(groundedness_scores),
        "citation_correct_rate": _avg(citation_scores),
        "abstain": {
            "evaluated": len(with_abstain),
            "correct": abstain_correct,
            "correct_rate": round(abstain_correct / len(with_abstain), 4) if with_abstain else 0.0,
            "unanswerable_total": len(unanswerable),
            "unanswerable_correct_refusal": correct_refusals,
            "unanswerable_correct_refusal_rate": round(correct_refusals / len(unanswerable), 4) if unanswerable else 0.0,
            "answerable_total": len(answerable),
            "answerable_false_refusal": false_refusals,
            "answerable_false_refusal_rate": round(false_refusals / len(answerable), 4) if answerable else 0.0,
        },
    }


async def run_eval_job(run_id: int) -> None:
    """Run retrieval metrics and optional E1e-2 answer/citation judging."""
    try:
        with connect() as conn:
            run = conn.execute("SELECT * FROM eval_runs WHERE id = ?", (run_id,)).fetchone()
            if run is None:
                return
            # E1e-2: only score answer quality when this run opted in at creation time
            # (default off → generate/judge calls are never issued, full regression).
            judge_enabled = bool(run["judge_enabled"])
            # Isolated per-run override: the run uses its frozen profile snapshot,
            # not the live applied profile, so candidate vs baseline comparisons
            # are meaningful without mutating real chat retrieval.
            run_params = resolve_retrieval_params(loads(run["profile_snapshot_json"] or "{}"))
            domain_snapshot, domain_summary, domain_snapshot_status = _run_domain_context(dict(run))
            domain_limits = domain_snapshot.get("limits", {}) if domain_snapshot_status == "available" else {}
            use_hints = domain_snapshot_status == "available" and bool(domain_summary["hints_enabled"])
            use_answer_policy = domain_snapshot_status == "available" and bool(
                domain_summary["answer_policy_enabled"]
            )
            eval_set = load_eval_set(conn, run["eval_set_id"])
            items = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM eval_items
                    WHERE eval_set_id = ? AND approved = 1
                    ORDER BY id ASC
                    """,
                    (eval_set["id"],),
                ).fetchall()
            ]
            settings = load_llm_settings(conn) or {}
            source_ids = [
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM sources WHERE notebook_id = ? AND user_id = ? AND status = 'indexed'",
                    (eval_set["notebook_id"], eval_set["target_user_id"]),
                ).fetchall()
            ]
            conn.execute(
                """
                UPDATE eval_runs
                SET status = 'running', progress_total = ?, progress_current = 0,
                    current_step = ?, started_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (len(items), "準備 Eval run", run_id),
            )
        if not items:
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE eval_runs
                    SET status = 'failed', error = ?, current_step = '',
                        finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    ("沒有 approved eval 題目可執行。", run_id),
                )
            return
        if not source_ids:
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE eval_runs
                    SET status = 'failed', error = ?, current_step = '',
                        finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    ("這個 eval set 的 notebook 沒有已索引來源。", run_id),
                )
            return

        results: list[dict] = []
        for index, item in enumerate(items, start=1):
            question = item["question"]
            usage_context = {
                "user_id": eval_set["target_user_id"],
                "notebook_id": eval_set["notebook_id"],
                "eval_run_id": run_id,
                "eval_set_id": eval_set["id"],
            }
            retrieve_step = f"檢索第 {index} / {len(items)} 題"
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE eval_runs
                    SET progress_current = ?, current_step = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (index - 1, retrieve_step, run_id),
                )
            started = time.perf_counter()
            try:
                item["expected_substrings"] = loads(item["expected_substrings_json"] or "[]")
                matched_hints = (
                    match_domain_hints(question, domain_snapshot.get("hints", []), domain_limits)
                    if use_hints
                    else []
                )
                retrieved = await _retrieve_for_eval(
                    question,
                    settings,
                    eval_set["target_user_id"],
                    source_ids,
                    run_params,
                    usage_context,
                    matched_hints if use_hints else [],
                    domain_limits if use_hints else {},
                )
                latency_ms = round((time.perf_counter() - started) * 1000, 1)
                top_score = float(retrieved[0].get("score", 0.0)) if retrieved else 0.0
                hit_rank = eval_item_hit_rank(item, retrieved)
                if hit_rank is None:
                    status = "unscored"
                    stored_rank = None
                elif hit_rank > 0:
                    status = "hit"
                    stored_rank = hit_rank
                else:
                    status = "miss"
                    stored_rank = None
                result = {
                    "eval_item_id": item["id"],
                    "status": status,
                    "hit_rank": stored_rank,
                    "top_score": top_score,
                    "latency_ms": latency_ms,
                    "retrieved_json": dumps(compact_retrieved_chunks(retrieved)),
                    "error": "",
                    "answer_text": "",
                    "answer_outcome": "",
                    "judge_json": "{}",
                }
            except Exception as exc:
                logger.exception("eval_item_failed run_id=%s item_id=%s", run_id, item["id"])
                result = {
                    "eval_item_id": item["id"],
                    "status": "error",
                    "hit_rank": None,
                    "top_score": 0.0,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "retrieved_json": "[]",
                    "error": str(exc)[:300],
                    "answer_text": "",
                    "answer_outcome": "",
                    "judge_json": "{}",
                }
            # E1e-2: score answer quality only on runs that opted in and only when
            # retrieval itself succeeded. judge_eval_item never raises and never fails
            # the run; a per-item generate/judge failure lands as answer_outcome='error'.
            if judge_enabled and result["status"] != "error":
                with connect() as conn:
                    conn.execute(
                        """
                        UPDATE eval_runs
                        SET current_step = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (f"生成並評分第 {index} / {len(items)} 題", run_id),
                    )
                judged = await judge_eval_item(
                    question,
                    item,
                    retrieved,
                    result["top_score"],
                    float(run_params["low_confidence_threshold"]),
                    settings,
                    usage_context,
                    answer_policy=str(domain_snapshot.get("answer_policy") or "") if use_answer_policy else "",
                    answer_notes=matched_answer_notes(matched_hints) if use_hints else [],
                    spreadsheet_guard=spreadsheet_answer_guard(retrieved),
                    domain_limits=domain_limits if (use_hints or use_answer_policy) else {},
                )
                result["answer_text"] = judged["answer_text"]
                result["answer_outcome"] = judged["answer_outcome"]
                result["judge_json"] = dumps(judged["judge"])
                # In-memory only, for judge_metrics_from_results; not a stored column.
                result["judge"] = judged["judge"]
            results.append(result)
            with connect() as conn:
                conn.execute(
                    """
                    INSERT INTO eval_results
                    (run_id, eval_item_id, status, hit_rank, top_score, latency_ms, retrieved_json, error,
                     judge_json, answer_text, answer_outcome)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        result["eval_item_id"],
                        result["status"],
                        result["hit_rank"],
                        result["top_score"],
                        result["latency_ms"],
                        result["retrieved_json"],
                        result["error"],
                        result["judge_json"],
                        result["answer_text"],
                        result["answer_outcome"],
                    ),
                )
                conn.execute(
                    """
                    UPDATE eval_runs
                    SET progress_current = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (index, run_id),
                )
        metrics = run_metrics_from_results(
            results,
            threshold=float(run_params["low_confidence_threshold"]),
            final_chunk_count=int(run_params["final_chunk_count"]),
        )
        # E1e-2: answer-quality metrics live in a nested `judge` key, deliberately kept
        # out of the retrieval Recall/MRR layer. Only present when the run judged answers.
        if judge_enabled:
            metrics["judge"] = judge_metrics_from_results(results)
        with connect() as conn:
            conn.execute(
                """
                UPDATE eval_runs
                SET status = 'succeeded', progress_current = progress_total,
                    current_step = '', metrics_json = ?, finished_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (dumps(metrics), run_id),
            )
        logger.info("eval_run_completed run_id=%s total=%s hits=%s", run_id, metrics["total"], metrics["hits"])
    except Exception as exc:
        logger.exception("eval_run_failed run_id=%s", run_id)
        with connect() as conn:
            conn.execute(
                """
                UPDATE eval_runs
                SET status = 'failed', error = ?, current_step = '',
                    finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (str(exc)[:500], run_id),
            )


def eval_run_context(run_id: int) -> dict[str, Any]:
    with connect() as conn:
        run = conn.execute(
            """
            SELECT er.*, es.name AS eval_set_name, es.notebook_id, n.title AS notebook_title
            FROM eval_runs er
            JOIN eval_sets es ON es.id = er.eval_set_id
            JOIN notebooks n ON n.id = es.notebook_id
            WHERE er.id = ?
            """,
            (run_id,),
        ).fetchone()
        if run is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.eval_run_not_found"))
        results = [
            dict(row)
            for row in conn.execute(
                """
                SELECT r.*, i.question, i.expected_source_id, i.expected_chunk_id,
                       i.expected_substrings_json, s.filename AS expected_filename,
                       c.location AS expected_chunk_location,
                       c.text AS expected_chunk_text
                FROM eval_results r
                JOIN eval_items i ON i.id = r.eval_item_id
                LEFT JOIN sources s ON s.id = i.expected_source_id
                LEFT JOIN chunks c ON c.id = i.expected_chunk_id
                WHERE r.run_id = ?
                ORDER BY r.id ASC
                """,
                (run_id,),
            ).fetchall()
        ]
    run_dict = dict(run)
    run_dict["metrics"] = loads(run_dict.get("metrics_json") or "{}")
    run_dict["profile_snapshot"] = loads(run_dict.get("profile_snapshot_json") or "{}")
    run_dict["llm_snapshot"] = loads(run_dict.get("llm_snapshot_json") or "{}")
    run_dict["profile_params"] = profile_param_rows(run_dict["profile_snapshot"])
    domain_snapshot, domain_summary, domain_snapshot_status = _run_domain_context(run_dict)
    run_dict["domain_config_snapshot"] = domain_snapshot
    run_dict["domain_config_summary"] = domain_summary
    run_dict["domain_config_snapshot_status"] = domain_snapshot_status
    for result in results:
        result["retrieved"] = loads(result.get("retrieved_json") or "[]")
        result["expected_substrings"] = loads(result.get("expected_substrings_json") or "[]")
        result["expected_chunk_snippet"] = " ".join((result.get("expected_chunk_text") or "").split())[:220]
        result["diagnosis"] = eval_result_diagnosis(result)
        # E1e-2: decode the per-item judge payload for the run-detail template.
        # Empty dict on retrieval-only runs, so templates can guard on `result.judge.judge_ok`.
        result["judge"] = loads(result.get("judge_json") or "{}")
    return {"run": run_dict, "results": results}


def profile_export_payload(profile: dict) -> dict[str, Any]:
    params = loads(profile.get("params_json") or "{}")
    return {
        "export_schema": "retrieval_profile.v1",
        "export_type": "sanitized_profile",
        "profile": {
            "id": profile["id"],
            "name": profile["name"],
            "description": profile["description"],
            "params": params,
            "requires_reindex": bool(profile["requires_reindex"]),
            "is_active": bool(profile["is_active"]),
            "is_default": bool(profile["is_default"]),
            "source_run_id": profile["source_run_id"],
            "created_at": profile["created_at"],
            "updated_at": profile["updated_at"],
        },
    }


def sanitized_run_export_payload(context: dict[str, Any]) -> dict[str, Any]:
    run = context["run"]
    results = context["results"]
    return {
        "export_schema": "eval_run.v1",
        "export_type": "sanitized_run_report",
        "run": {
            "id": run["id"],
            "eval_set_id": run["eval_set_id"],
            "eval_set_name": run["eval_set_name"],
            "status": run["status"],
            "profile_id": run["profile_id"],
            "profile_snapshot": run["profile_snapshot"],
            "domain_config": run["domain_config_summary"],
            "metrics": run["metrics"],
            "progress_current": run["progress_current"],
            "progress_total": run["progress_total"],
            "started_at": run["started_at"],
            "finished_at": run["finished_at"],
            "created_at": run["created_at"],
        },
        "result_summary": {
            "total_results": len(results),
            "hits": sum(1 for item in results if item["status"] == "hit"),
            "misses": sum(1 for item in results if item["status"] == "miss"),
            "unscored": sum(1 for item in results if item["status"] == "unscored"),
            "errors": sum(1 for item in results if item["status"] == "error"),
        },
        "results": [
            {
                "eval_item_id": item["eval_item_id"],
                "status": item["status"],
                "hit_rank": item["hit_rank"],
                "top_score": item["top_score"],
                "latency_ms": item["latency_ms"],
                "retrieved_count": len(item.get("retrieved") or []),
                "has_error": bool(item.get("error")),
            }
            for item in results
        ],
    }


def full_run_export_payload(context: dict[str, Any]) -> dict[str, Any]:
    payload = sanitized_run_export_payload(context)
    payload["export_type"] = "full_internal_run_report"
    payload["warning"] = (
        "Contains eval questions, expected evidence, retrieved snippets, generated answers, "
        "judge details, and the complete Notebook domain configuration snapshot. Keep inside "
        "the deployment unless explicitly approved."
    )
    payload["results"] = [
        {
            "eval_item_id": item["eval_item_id"],
            "question": item["question"],
            "status": item["status"],
            "hit_rank": item["hit_rank"],
            "top_score": item["top_score"],
            "latency_ms": item["latency_ms"],
            "diagnosis": item["diagnosis"],
            "error": item.get("error") or "",
            "expected": {
                "source_id": item["expected_source_id"],
                "filename": item["expected_filename"],
                "chunk_id": item["expected_chunk_id"],
                "chunk_location": item["expected_chunk_location"],
                "substrings": item["expected_substrings"],
                "snippet": item["expected_chunk_snippet"],
            },
            "retrieved": item.get("retrieved") or [],
            # E1e-2: judge rationale, generated answer, and unsupported-claim text are
            # internal-only — they live in the full report, never the sanitized one.
            "answer_outcome": item.get("answer_outcome") or "",
            "answer_text": item.get("answer_text") or "",
            "judge": item.get("judge") or {},
        }
        for item in context["results"]
    ]
    payload["run"]["domain_config_snapshot"] = context["run"]["domain_config_snapshot"]
    return payload


def eval_set_items_redirect(eval_set_id: int) -> RedirectResponse:
    return RedirectResponse(f"/admin/evals/sets/{eval_set_id}#eval-items", status_code=303)


def eval_set_detail_context(eval_set_id: int) -> dict[str, Any]:
    with connect() as conn:
        eval_set = load_eval_set(conn, eval_set_id)
        sources = [
            dict(row)
            for row in conn.execute(
                """
                SELECT id, filename, status
                FROM sources
                WHERE notebook_id = ? AND user_id = ?
                ORDER BY filename
                """,
                (eval_set["notebook_id"], eval_set["target_user_id"]),
            ).fetchall()
        ]
        items = [
            dict(row)
            for row in conn.execute(
                """
                SELECT i.*, s.filename AS expected_filename
                FROM eval_items i LEFT JOIN sources s ON s.id = i.expected_source_id
                WHERE i.eval_set_id = ?
                ORDER BY i.id ASC
                """,
                (eval_set_id,),
            ).fetchall()
        ]
        runs = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM eval_runs WHERE eval_set_id = ? ORDER BY created_at DESC, id DESC LIMIT 21",
                (eval_set_id,),
            ).fetchall()
        ]
        profiles = [
            dict(row)
            for row in conn.execute(
                "SELECT id, name, is_active FROM retrieval_profiles ORDER BY is_active DESC, id DESC LIMIT 50"
            ).fetchall()
        ]
        live_domain_summary = domain_config_summary(
            load_domain_config(conn, eval_set["notebook_id"])
        )
    for item in items:
        item["expected_substrings"] = loads(item.get("expected_substrings_json") or "[]")
        item["metadata"] = loads(item.get("metadata_json") or "{}")
        item["item_type"] = normalize_eval_item_type(item.get("item_type"))
        item["item_type_label"] = EVAL_ITEM_TYPE_LABELS[item["item_type"]]
        origin = item["metadata"].get("origin") or ("manual" if item["approved"] else "draft")
        item["origin_label"] = {
            "llm_generated": "LLM",
            "deterministic": "自動",
            "manual": "手動",
        }.get(origin, origin)
    runs_truncated = len(runs) > 20  # LIMIT+1 → surface the cap (UX review M4)
    runs = runs[:20]
    for run in runs:
        run["metrics"] = loads(run.get("metrics_json") or "{}")
    return {
        "eval_set": eval_set,
        "sources": sources,
        "items": items,
        "approved_count": sum(1 for item in items if item["approved"]),
        "runs": runs,
        "runs_truncated": runs_truncated,
        "profiles": profiles,
        "live_domain_summary": live_domain_summary,
        "item_type_options": eval_item_type_options(),
    }


def eval_set_items_response(
    request: Request,
    user: dict,
    eval_set_id: int,
    notice: str = "",
    error: str = "",
):
    context = eval_set_detail_context(eval_set_id)
    context["eval_notice"] = notice
    context["eval_error"] = error
    if request.headers.get("HX-Request") == "true":
        return render(request, "_eval_items_section.html", {"user": user, **context})
    return eval_set_items_redirect(eval_set_id)


@router.get("/admin/evals", response_class=HTMLResponse)
def admin_evals(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    notebook_q: str = "",
):
    """Admin E1 landing page: eval sets, run history, active profile."""
    notebook_q = notebook_q.strip()[:80]
    notebook_like = f"%{notebook_q}%"
    with connect() as conn:
        profile = ensure_default_retrieval_profile(conn, user["id"])
        notebooks = [
            dict(row)
            for row in conn.execute(
                """
                SELECT n.id, n.title, n.emoji, u.username,
                       COUNT(s.id) AS indexed_count
                FROM notebooks n
                JOIN users u ON u.id = n.user_id
                JOIN sources s ON s.notebook_id = n.id AND s.user_id = n.user_id AND s.status = 'indexed'
                WHERE (? = '' OR n.title LIKE ? OR u.username LIKE ?)
                GROUP BY n.id
                ORDER BY n.updated_at DESC, n.id DESC
                LIMIT 100
                """,
                (notebook_q, notebook_like, notebook_like),
            ).fetchall()
        ]
        eval_sets = [
            dict(row)
            for row in conn.execute(
                """
                SELECT es.*, n.title AS notebook_title, n.emoji AS notebook_emoji,
                       u.username AS target_username,
                       (SELECT COUNT(*) FROM eval_items WHERE eval_set_id = es.id) AS item_count,
                       (SELECT COUNT(*) FROM eval_items WHERE eval_set_id = es.id AND approved = 1) AS approved_count
                FROM eval_sets es
                JOIN notebooks n ON n.id = es.notebook_id
                JOIN users u ON u.id = es.target_user_id
                ORDER BY es.updated_at DESC, es.id DESC
                LIMIT 51
                """
            ).fetchall()
        ]
        runs = [
            dict(row)
            for row in conn.execute(
                """
                SELECT er.*, es.name AS eval_set_name, n.title AS notebook_title
                FROM eval_runs er
                JOIN eval_sets es ON es.id = er.eval_set_id
                JOIN notebooks n ON n.id = es.notebook_id
                ORDER BY er.created_at DESC, er.id DESC
                LIMIT 21
                """
            ).fetchall()
        ]
    # LIMIT+1 → tell the user the list was capped (no pagination; UX review M4).
    eval_sets_truncated = len(eval_sets) > 50
    eval_sets = eval_sets[:50]
    runs_truncated = len(runs) > 20
    runs = runs[:20]
    for run in runs:
        run["metrics"] = loads(run.get("metrics_json") or "{}")
    return render(
        request,
        "admin_evals.html",
        {
            "user": user,
            "active_tab": "sets",
            "profile": profile,
            "notebooks": notebooks,
            "notebook_q": notebook_q,
            "eval_sets": eval_sets,
            "eval_sets_truncated": eval_sets_truncated,
            "runs": runs,
            "runs_truncated": runs_truncated,
        },
    )


@router.get("/admin/evals/profiles", response_class=HTMLResponse)
def admin_profiles_page(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
):
    """E1c: dedicated Retrieval Profiles management page (separate from eval sets)."""
    with connect() as conn:
        ensure_default_retrieval_profile(conn, user["id"])
        profiles = [
            dict(row)
            for row in conn.execute(
                """
                SELECT p.*, u.username AS created_by_username
                FROM retrieval_profiles p
                LEFT JOIN users u ON u.id = p.created_by
                ORDER BY p.is_active DESC, p.id DESC
                LIMIT 50
                """
            ).fetchall()
        ]
        for prof in profiles:
            prof["params"] = profile_params_for_display(prof)
    return render(
        request,
        "admin_profiles.html",
        {
            "user": user,
            "active_tab": "profiles",
            "profiles": profiles,
            "new_profile_fields": profile_param_rows(active_retrieval_params()),
        },
    )


@router.get("/admin/evals/help", response_class=HTMLResponse)
def admin_eval_help(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
):
    """E1f: in-product tuning guide for retrieval profiles."""
    return render(
        request,
        "admin_eval_help.html",
        {
            "user": user,
            "active_tab": "help",
            "current_profile_fields": profile_param_rows(active_retrieval_params()),
        },
    )


@router.post("/admin/evals/sets")
def admin_create_eval_set(
    user: Annotated[dict, Depends(require_admin)],
    notebook_id: int = Form(...),
    name: str = Form(...),
    description: str = Form(""),
):
    clean_name = " ".join(name.split())[:120] or "未命名 Eval Set"
    description = description.strip()[:500]
    with connect() as conn:
        notebook = conn.execute("SELECT id, user_id FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if notebook is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.notebook_not_found"))
        cursor = conn.execute(
            """
            INSERT INTO eval_sets (name, description, target_user_id, notebook_id, created_by)
            VALUES (?, ?, ?, ?, ?)
            """,
            (clean_name, description, notebook["user_id"], notebook_id, user["id"]),
        )
    logger.info("eval_set_created admin_user_id=%s eval_set_id=%s", user["id"], cursor.lastrowid)
    return RedirectResponse(f"/admin/evals/sets/{cursor.lastrowid}", status_code=303)


@router.post("/admin/evals/sets/{eval_set_id}/delete")
def admin_delete_eval_set(
    eval_set_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    with connect() as conn:
        load_eval_set(conn, eval_set_id)
        active_run = conn.execute(
            """
            SELECT id FROM eval_runs
            WHERE eval_set_id = ? AND status IN ('queued', 'running')
            LIMIT 1
            """,
            (eval_set_id,),
        ).fetchone()
        if active_run is not None:
            raise HTTPException(status_code=400, detail=i18n.t("error.eval_set_run_active"))
        conn.execute("DELETE FROM eval_sets WHERE id = ?", (eval_set_id,))
    logger.info("eval_set_deleted admin_user_id=%s eval_set_id=%s", user["id"], eval_set_id)
    return RedirectResponse("/admin/evals", status_code=303)


@router.get("/admin/evals/sets/{eval_set_id}", response_class=HTMLResponse)
def admin_eval_set_detail(
    request: Request,
    eval_set_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    context = eval_set_detail_context(eval_set_id)
    eval_set = context["eval_set"]
    return render(
        request,
        "admin_eval_set.html",
        {
            "user": user,
            "breadcrumb_items": [
                {"label": i18n.t("eval.title"), "href": "/admin/evals"},
                {"label": eval_set["name"], "href": None},
            ],
            **context,
        },
    )


@router.post("/admin/evals/sets/{eval_set_id}/generate")
def admin_generate_eval_items(
    request: Request,
    eval_set_id: int,
    user: Annotated[dict, Depends(require_admin)],
    count: int = Form(5),
):
    count = max(1, min(int(count), 20))
    created = 0
    with connect() as conn:
        eval_set = load_eval_set(conn, eval_set_id)
        rows = conn.execute(
            """
            WITH eligible AS (
                SELECT
                    c.id AS chunk_id,
                    c.text,
                    s.id AS source_id,
                    s.filename,
                    s.updated_at AS source_updated_at,
                    ROW_NUMBER() OVER (
                        PARTITION BY s.id
                        ORDER BY c.chunk_index ASC, c.id ASC
                    ) AS chunk_rank
                FROM chunks c
                JOIN sources s ON s.id = c.source_id
                WHERE s.notebook_id = ? AND s.user_id = ? AND s.status = 'indexed'
                  AND TRIM(c.text) != ''
                  AND NOT EXISTS (
                      SELECT 1 FROM eval_items i
                      WHERE i.eval_set_id = ? AND i.expected_chunk_id = c.id
                  )
            )
            SELECT chunk_id, text, source_id, filename
            FROM eligible
            ORDER BY chunk_rank ASC, source_updated_at DESC, source_id DESC, chunk_id ASC
            LIMIT ?
            """,
            (eval_set["notebook_id"], eval_set["target_user_id"], eval_set_id, count),
        ).fetchall()
        for row in rows:
            snippet = generated_eval_snippet(row["text"])
            if not snippet:
                continue
            conn.execute(
                """
                INSERT INTO eval_items
                (eval_set_id, question, expected_source_id, expected_chunk_id,
                 expected_substrings_json, item_type, expected_answer, metadata_json, notes, approved)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    eval_set_id,
                    generated_eval_question(row["filename"], snippet),
                    row["source_id"],
                    row["chunk_id"],
                    dumps([snippet]),
                    "answerable",
                    "",
                    dumps({
                        "origin": "deterministic",
                        "prompt_version": "eval_authoring.deterministic.v1",
                        "source_id": row["source_id"],
                        "chunk_id": row["chunk_id"],
                    }),
                    "自動生成候選題；請人工確認後 approve。",
                ),
            )
            created += 1
        if created:
            conn.execute("UPDATE eval_sets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (eval_set_id,))
    logger.info(
        "eval_items_generated admin_user_id=%s eval_set_id=%s created=%s",
        user["id"],
        eval_set_id,
        created,
    )
    return eval_set_items_response(request, user, eval_set_id)


@router.post("/admin/evals/sets/{eval_set_id}/generate/llm")
async def admin_generate_eval_items_llm(
    request: Request,
    eval_set_id: int,
    user: Annotated[dict, Depends(require_admin)],
    count: int = Form(5),
    item_types: list[str] | None = Form(None),
    source_ids: list[int] | None = Form(None),
    target_language: str = Form("Traditional Chinese"),
):
    count = max(1, min(int(count), 20))
    requested_types = [normalize_eval_item_type(value) for value in (item_types or [])]
    requested_types = list(dict.fromkeys(requested_types)) or ["answerable"]
    target_language = target_language.strip()[:60] or "Traditional Chinese"
    selected_source_ids = [int(value) for value in (source_ids or []) if int(value) > 0]
    with connect() as conn:
        eval_set = load_eval_set(conn, eval_set_id)
        settings = load_llm_settings(conn) or {}
        chunks = eval_authoring_chunks(conn, eval_set, selected_source_ids, limit=max(count * 3, 8))
    record_ai_safety_events(
        text=target_language,
        event_type="input_scan",
        surface="eval_authoring.target_language",
        context={"user_id": user["id"], "notebook_id": eval_set["notebook_id"], "eval_set_id": eval_set_id},
        metadata={"requested_type_count": len(requested_types), "selected_source_count": len(selected_source_ids)},
    )
    if not settings.get("chat_model"):
        return eval_set_items_response(
            request,
            user,
            eval_set_id,
            error="尚未完成 LLM 設定，無法使用 LLM 生成候選題；可先使用 deterministic 自動生成或手動新增。",
        )
    if not chunks:
        return eval_set_items_response(
            request,
            user,
            eval_set_id,
            error="找不到可用的 indexed chunks；請確認來源已完成索引，或調整來源選擇。",
        )
    candidates = await generate_eval_candidates(
        chunks,
        settings,
        count=count,
        item_types=requested_types,
        target_language=target_language,
        usage_context={
            "user_id": user["id"],
            "notebook_id": eval_set["notebook_id"],
            "eval_set_id": eval_set_id,
        },
    )
    if not candidates:
        return eval_set_items_response(
            request,
            user,
            eval_set_id,
            error="LLM 沒有產生可用候選題；請減少來源範圍、調整題型，或稍後再試。",
        )

    chunk_by_id = {int(chunk["chunk_id"]): chunk for chunk in chunks}
    source_ids_available = {int(chunk["source_id"]) for chunk in chunks}
    created = 0
    skipped = 0
    with connect() as conn:
        load_eval_set(conn, eval_set_id)
        for candidate in candidates:
            item_type = normalize_eval_item_type(candidate.get("item_type"))
            question = " ".join(str(candidate.get("question") or "").split())[:500]
            if not question:
                skipped += 1
                continue

            chunk = chunk_by_id.get(int(candidate.get("chunk_id") or 0))
            expected_source_id = candidate.get("source_id")
            expected_chunk_id = None
            expected_substrings: list[str] = []
            if item_type != "unanswerable":
                if chunk is None and expected_source_id not in source_ids_available:
                    skipped += 1
                    continue
                if chunk is not None:
                    expected_chunk_id = chunk["chunk_id"]
                    expected_source_id = chunk["source_id"]
                    chunk_text = chunk.get("text") or ""
                    expected_substrings = [
                        value
                        for value in (candidate.get("expected_substrings") or [])
                        if value and value in chunk_text
                    ][:3]
                    if not expected_substrings:
                        snippet = generated_eval_snippet(chunk_text)
                        expected_substrings = [snippet] if snippet else []
                elif expected_source_id not in source_ids_available:
                    skipped += 1
                    continue
            else:
                expected_source_id = None
                expected_chunk_id = None

            duplicate = conn.execute(
                """
                SELECT id FROM eval_items
                WHERE eval_set_id = ? AND question = ?
                LIMIT 1
                """,
                (eval_set_id, question),
            ).fetchone()
            if duplicate is not None:
                skipped += 1
                continue

            metadata = {
                "origin": "llm_generated",
                "prompt_version": "eval_authoring.llm.v1",
                "model": settings.get("chat_model") or "",
                "target_language": target_language,
                "requested_item_types": requested_types,
                "selected_source_ids": selected_source_ids,
                "generated_source_id": expected_source_id,
                "generated_chunk_id": expected_chunk_id,
            }
            conn.execute(
                """
                INSERT INTO eval_items
                (eval_set_id, question, expected_source_id, expected_chunk_id,
                 expected_substrings_json, item_type, expected_answer, metadata_json, notes, approved)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    eval_set_id,
                    question,
                    expected_source_id,
                    expected_chunk_id,
                    dumps(expected_substrings),
                    item_type,
                    str(candidate.get("expected_answer") or "")[:800],
                    dumps(metadata),
                    (str(candidate.get("rationale") or "LLM 生成候選題；請人工確認後 approve。"))[:500],
                ),
            )
            created += 1
        if created:
            conn.execute("UPDATE eval_sets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (eval_set_id,))
    logger.info(
        "eval_items_generated_llm admin_user_id=%s eval_set_id=%s created=%s skipped=%s",
        user["id"],
        eval_set_id,
        created,
        skipped,
    )
    return eval_set_items_response(
        request,
        user,
        eval_set_id,
        notice=f"LLM 已建立 {created} 題 draft 候選題；略過 {skipped} 題無效或重複輸出。",
    )


@router.post("/admin/evals/sets/{eval_set_id}/items")
def admin_add_eval_item(
    request: Request,
    eval_set_id: int,
    user: Annotated[dict, Depends(require_admin)],
    question: str = Form(...),
    expected_source_id: str = Form(""),
    expected_substrings: str = Form(""),
    notes: str = Form(""),
):
    question = " ".join(question.split())[:500]
    if not question:
        raise HTTPException(status_code=400, detail=i18n.t("error.eval_question_empty"))
    try:
        source_id = int(expected_source_id) if str(expected_source_id).strip() else None
    except ValueError:
        raise HTTPException(status_code=400, detail=i18n.t("error.eval_expected_source_invalid")) from None
    snippets = split_expected_substrings(expected_substrings)
    with connect() as conn:
        eval_set_context = load_eval_set(conn, eval_set_id)
    record_ai_safety_events(
        text=question,
        event_type="input_scan",
        surface="eval_authoring.manual_question",
        context={"user_id": user["id"], "notebook_id": eval_set_context["notebook_id"], "eval_set_id": eval_set_id},
        metadata={"has_expected_source": bool(source_id), "substring_count": len(snippets)},
    )
    with connect() as conn:
        eval_set = load_eval_set(conn, eval_set_id)
        if source_id is not None:
            row = conn.execute(
                "SELECT id FROM sources WHERE id = ? AND notebook_id = ? AND user_id = ?",
                (source_id, eval_set["notebook_id"], eval_set["target_user_id"]),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=400, detail=i18n.t("error.eval_expected_source_wrong_set"))
        conn.execute(
            """
            INSERT INTO eval_items
            (eval_set_id, question, expected_source_id, expected_substrings_json, notes, approved)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (eval_set_id, question, source_id, dumps(snippets), notes.strip()[:500]),
        )
        conn.execute("UPDATE eval_sets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (eval_set_id,))
    logger.info("eval_item_created admin_user_id=%s eval_set_id=%s", user["id"], eval_set_id)
    return eval_set_items_response(request, user, eval_set_id)


@router.post("/admin/evals/sets/{eval_set_id}/items/{item_id}/approve")
def admin_approve_eval_item(
    request: Request,
    eval_set_id: int,
    item_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    with connect() as conn:
        load_eval_set(conn, eval_set_id)
        updated = conn.execute(
            """
            UPDATE eval_items
            SET approved = 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND eval_set_id = ?
            RETURNING id
            """,
            (item_id, eval_set_id),
        ).fetchone()
        if updated is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.eval_item_not_found"))
        conn.execute("UPDATE eval_sets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (eval_set_id,))
    logger.info("eval_item_approved admin_user_id=%s eval_set_id=%s item_id=%s", user["id"], eval_set_id, item_id)
    return eval_set_items_response(request, user, eval_set_id)


@router.post("/admin/evals/sets/{eval_set_id}/items/{item_id}/delete")
def admin_delete_eval_item(
    request: Request,
    eval_set_id: int,
    item_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    with connect() as conn:
        load_eval_set(conn, eval_set_id)
        used_in_run = conn.execute(
            "SELECT id FROM eval_results WHERE eval_item_id = ? LIMIT 1",
            (item_id,),
        ).fetchone()
        if used_in_run is not None:
            raise HTTPException(status_code=400, detail=i18n.t("error.eval_item_has_history"))
        deleted = conn.execute(
            "DELETE FROM eval_items WHERE id = ? AND eval_set_id = ? RETURNING id",
            (item_id, eval_set_id),
        ).fetchone()
        if deleted is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.eval_item_not_found"))
        conn.execute("UPDATE eval_sets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (eval_set_id,))
    logger.info("eval_item_deleted admin_user_id=%s eval_set_id=%s item_id=%s", user["id"], eval_set_id, item_id)
    return eval_set_items_response(request, user, eval_set_id)


@router.post("/admin/evals/sets/{eval_set_id}/run", form_limits=TEXT_FORM_LIMITS)
def admin_start_eval_run(
    eval_set_id: int,
    background_tasks: BackgroundTasks,
    user: Annotated[dict, Depends(require_admin)],
    _csrf: Annotated[None, Depends(verify_multipart_csrf)],
    profile_id: int | None = Form(None),
    judge_enabled: str | None = Form(None),
    domain_hints_enabled: str | None = Form(None),
    answer_policy_enabled: str | None = Form(None),
):
    # E1e-2: opt-in answer-quality judging (~2× LLM cost). Absent/unchecked → retrieval
    # only, so the default run is unchanged. Checkbox form values arrive as "on"/"1".
    judge_flag = int(_form_flag(judge_enabled))
    hints_flag = int(_form_flag(domain_hints_enabled))
    policy_flag = int(_form_flag(answer_policy_enabled))
    if policy_flag and not judge_flag:
        raise HTTPException(status_code=400, detail=i18n.t("error.eval_policy_requires_judge"))
    with connect() as conn:
        eval_set = load_eval_set(conn, eval_set_id)
        profile = ensure_default_retrieval_profile(conn, user["id"])
        if profile_id is not None:
            chosen = conn.execute(
                "SELECT * FROM retrieval_profiles WHERE id = ?", (profile_id,)
            ).fetchone()
            if chosen is None:
                raise HTTPException(status_code=404, detail=i18n.t("error.retrieval_profile_not_found"))
            profile = dict(chosen)
        approved_count = conn.execute(
            "SELECT COUNT(*) AS n FROM eval_items WHERE eval_set_id = ? AND approved = 1",
            (eval_set_id,),
        ).fetchone()["n"]
        if approved_count == 0:
            raise HTTPException(status_code=400, detail=i18n.t("error.eval_no_approved_items"))
        # Freeze config + hints and create the run in one transaction. BEGIN
        # IMMEDIATE prevents an owner edit from interleaving between the config
        # row and hint-list reads while keeping the resulting snapshot immutable.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        # The route accepts only independent boolean mode flags.  The notebook and
        # its config come exclusively from the server-owned eval set, then become
        # immutable run data; callers cannot submit a notebook id or JSON snapshot.
        live_domain_config = load_domain_config(conn, eval_set["notebook_id"])
        # Retain the current config in the immutable internal snapshot. Run flags
        # decide which stages use it: answer notes belong to the hints mode, so a
        # policy-only run never applies them.
        domain_snapshot = snapshot_domain_config(
            live_domain_config,
            use_hints=True,
            use_answer_policy=True,
        )
        # O5c: freeze the LLM-side facts too. The profile and domain snapshots
        # already make a run reproducible on the retrieval side; without this a
        # run that differs only by chat model or by structured output on/off is
        # indistinguishable in the record, so a metric difference between two
        # runs cannot be attributed to the thing that changed.
        llm_snapshot = capability_snapshot(load_llm_settings(conn) or {})
        cursor = conn.execute(
            """
            INSERT INTO eval_runs
            (eval_set_id, profile_id, created_by, status, progress_total, profile_snapshot_json,
             judge_enabled, domain_config_snapshot_json, domain_hints_enabled,
             answer_policy_enabled, llm_snapshot_json, current_step)
            VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, '等待背景執行')
            """,
            (
                eval_set_id,
                profile["id"],
                user["id"],
                approved_count,
                profile["params_json"],
                judge_flag,
                dumps(domain_snapshot),
                hints_flag,
                policy_flag,
                dumps(llm_snapshot),
            ),
        )
        run_id = cursor.lastrowid
    background_tasks.add_task(run_eval_job, run_id)
    logger.info(
        "eval_run_queued admin_user_id=%s eval_set_id=%s run_id=%s judge_enabled=%s domain_hints_enabled=%s answer_policy_enabled=%s",
        user["id"], eval_set_id, run_id, judge_flag, hints_flag, policy_flag,
    )
    return RedirectResponse(f"/admin/evals/runs/{run_id}", status_code=303)


@router.get("/admin/evals/runs/{run_id}", response_class=HTMLResponse)
def admin_eval_run_detail(
    request: Request,
    run_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    context = eval_run_context(run_id)
    run = context["run"]
    return render(
        request,
        "admin_eval_run.html",
        {
            "user": user,
            "breadcrumb_items": [
                {"label": i18n.t("eval.title"), "href": "/admin/evals"},
                {"label": run["eval_set_name"], "href": f"/admin/evals/sets/{run['eval_set_id']}"},
                {"label": f"Run #{run['id']}", "href": None},
            ],
            **context,
        },
    )


@router.get("/admin/evals/runs/{run_id}/_status", response_class=HTMLResponse)
def admin_eval_run_status(
    request: Request,
    run_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    return render(request, "_eval_run_status.html", {"user": user, **eval_run_context(run_id)})


@router.get("/admin/evals/runs/{run_id}/_results", response_class=HTMLResponse)
def admin_eval_run_results(
    request: Request,
    run_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    return render(request, "_eval_run_results.html", {"user": user, **eval_run_context(run_id)})


@router.get("/admin/evals/runs/{run_id}/export/sanitized")
def admin_export_eval_run_sanitized(
    request: Request,
    run_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    context = eval_run_context(run_id)
    payload = sanitized_run_export_payload(context)
    domain_summary = context["run"]["domain_config_summary"]
    record_audit_event(
        request,
        user,
        "eval_run_export_sanitized",
        "eval_run",
        run_id,
        {
            "eval_set_id": context["run"]["eval_set_id"],
            "status": context["run"]["status"],
            "result_count": len(context["results"]),
            "contains_domain_config": bool(domain_summary["snapshot_available"]),
            "contains_domain_hints": bool(domain_summary["hint_count"]),
            "contains_answer_policy": bool(domain_summary["policy_present"]),
            "domain_config_revision": domain_summary["revision"],
            "domain_config_snapshot_status": domain_summary["snapshot_status"],
        },
        "normal",
    )
    logger.info("eval_run_exported_sanitized admin_user_id=%s run_id=%s", user["id"], run_id)
    return _json_download(payload, f"eval-run-{run_id}-sanitized.json")


@router.post("/admin/evals/runs/{run_id}/export/full", form_limits=TEXT_FORM_LIMITS)
def admin_export_eval_run_full(
    request: Request,
    run_id: int,
    user: Annotated[dict, Depends(require_admin)],
    _csrf: Annotated[None, Depends(verify_multipart_csrf)],
    confirm: str = Form(""),
):
    if confirm != "1":
        raise HTTPException(status_code=400, detail=i18n.t("error.eval_full_export_confirmation"))
    context = eval_run_context(run_id)
    payload = full_run_export_payload(context)
    domain_summary = context["run"]["domain_config_summary"]
    record_audit_event(
        request,
        user,
        "eval_run_export_full",
        "eval_run",
        run_id,
        {
            "eval_set_id": context["run"]["eval_set_id"],
            "status": context["run"]["status"],
            "result_count": len(context["results"]),
            "contains_questions": True,
            "contains_expected_evidence": True,
            "contains_retrieved_snippets": True,
            # E1e-2: a judged run's full export also carries generated answers + judge rationale.
            "contains_generated_answers": bool(context["run"].get("judge_enabled")),
            "contains_domain_config": bool(domain_summary["snapshot_available"]),
            "contains_domain_hints": bool(domain_summary["hint_count"]),
            "contains_answer_policy": bool(domain_summary["policy_present"]),
            "domain_config_revision": domain_summary["revision"],
            "domain_config_snapshot_status": domain_summary["snapshot_status"],
        },
        "high",
    )
    logger.info("eval_run_exported_full admin_user_id=%s run_id=%s", user["id"], run_id)
    return _json_download(payload, f"eval-run-{run_id}-full-internal.json")


# --- E1c: retrieval profile authoring + apply/rollback + run comparison ---

@router.get("/admin/evals/profiles/{profile_id}/export")
def admin_export_profile(
    request: Request,
    profile_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    with connect() as conn:
        profile = conn.execute("SELECT * FROM retrieval_profiles WHERE id = ?", (profile_id,)).fetchone()
    if profile is None:
        raise HTTPException(status_code=404, detail=i18n.t("error.retrieval_profile_not_found"))
    payload = profile_export_payload(dict(profile))
    record_audit_event(
        request,
        user,
        "retrieval_profile_export_sanitized",
        "retrieval_profile",
        profile_id,
        {
            "name": profile["name"],
            "requires_reindex": bool(profile["requires_reindex"]),
            "is_active": bool(profile["is_active"]),
        },
        "normal",
    )
    logger.info("eval_profile_exported admin_user_id=%s profile_id=%s", user["id"], profile_id)
    return _json_download(payload, f"retrieval-profile-{profile_id}.json")

@router.post("/admin/evals/profiles")
def admin_create_profile(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    name: str = Form(...),
    description: str = Form(""),
    low_confidence_threshold: str = Form(...),
    vector_weight: str = Form(...),
    keyword_weight: str = Form(...),
    candidate_pool_size: str = Form(...),
    final_chunk_count: str = Form(...),
    rerank_weight: str = Form(...),
    rerank_base_weight: str = Form(...),
):
    """Create a candidate retrieval profile (runtime-safe params only, inactive)."""
    name = name.strip()[:120]
    if not name:
        raise HTTPException(status_code=400, detail=i18n.t("error.profile_name_empty"))
    params = coerce_profile_params({
        "low_confidence_threshold": low_confidence_threshold,
        "vector_weight": vector_weight,
        "keyword_weight": keyword_weight,
        "candidate_pool_size": candidate_pool_size,
        "final_chunk_count": final_chunk_count,
        "rerank_weight": rerank_weight,
        "rerank_base_weight": rerank_base_weight,
    })
    with connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO retrieval_profiles
            (name, description, params_json, requires_reindex, is_active, created_by)
            VALUES (?, ?, ?, 0, 0, ?)
            """,
            (name, description.strip()[:500], dumps(params), user["id"]),
        )
    profile_id = cursor.lastrowid
    record_audit_event(
        request,
        user,
        "retrieval_profile_created",
        "retrieval_profile",
        profile_id,
        {"name": name, "params": params, "requires_reindex": False},
        "normal",
    )
    logger.info("eval_profile_created admin_user_id=%s profile_id=%s", user["id"], profile_id)
    return RedirectResponse("/admin/evals/profiles", status_code=303)


@router.post("/admin/evals/profiles/{profile_id}/delete")
def admin_delete_profile(
    request: Request,
    profile_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM retrieval_profiles WHERE id = ?", (profile_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.retrieval_profile_not_found"))
        if row["is_default"]:
            raise HTTPException(status_code=400, detail=i18n.t("error.profile_default_delete"))
        if row["is_active"]:
            raise HTTPException(status_code=400, detail=i18n.t("error.profile_active_delete"))
        conn.execute("DELETE FROM retrieval_profiles WHERE id = ?", (profile_id,))
    record_audit_event(
        request,
        user,
        "retrieval_profile_deleted",
        "retrieval_profile",
        profile_id,
        {"name": row["name"], "requires_reindex": bool(row["requires_reindex"])},
        "normal",
    )
    logger.info("eval_profile_deleted admin_user_id=%s profile_id=%s", user["id"], profile_id)
    return RedirectResponse("/admin/evals/profiles", status_code=303)


@router.post("/admin/evals/profiles/{profile_id}/apply")
def admin_apply_profile(
    request: Request,
    profile_id: int,
    user: Annotated[dict, Depends(require_admin)],
):
    """Apply a runtime-safe profile to live retrieval; persisted via is_active."""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM retrieval_profiles WHERE id = ?", (profile_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=i18n.t("error.retrieval_profile_not_found"))
        if row["requires_reindex"]:
            raise HTTPException(
                status_code=400,
                detail=i18n.t("error.profile_requires_reindex"),
            )
        previous = conn.execute(
            "SELECT id, name, params_json FROM retrieval_profiles WHERE is_active = 1 ORDER BY id ASC LIMIT 1"
        ).fetchone()
        conn.execute("UPDATE retrieval_profiles SET is_active = 0 WHERE is_active = 1")
        conn.execute(
            "UPDATE retrieval_profiles SET is_active = 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (profile_id,),
        )
    set_active_retrieval_params(loads(row["params_json"] or "{}"))
    record_audit_event(
        request,
        user,
        "retrieval_profile_applied",
        "retrieval_profile",
        profile_id,
        {
            "name": row["name"],
            "previous_profile_id": previous["id"] if previous else None,
            "previous_profile_name": previous["name"] if previous else "",
            "params": loads(row["params_json"] or "{}"),
        },
        "high",
    )
    logger.info(
        "eval_profile_applied admin_user_id=%s profile_id=%s params=%s",
        user["id"], profile_id, dumps(ACTIVE_RETRIEVAL_PARAMS),
    )
    return RedirectResponse("/admin/evals/profiles", status_code=303)


def compare_runs_context(base_id: int, candidate_id: int) -> dict[str, Any]:
    """Build a side-by-side comparison of two succeeded runs in the same eval set."""
    base = eval_run_context(base_id)
    candidate = eval_run_context(candidate_id)
    base_run, candidate_run = base["run"], candidate["run"]
    if base_run["eval_set_id"] != candidate_run["eval_set_id"]:
        raise HTTPException(status_code=400, detail=i18n.t("error.eval_compare_same_set"))
    for run in (base_run, candidate_run):
        if run["status"] != "succeeded":
            raise HTTPException(status_code=400, detail=i18n.t("error.eval_compare_succeeded"))

    # Param diff: union of both snapshots, flag changed rows.
    base_params = base_run["profile_snapshot"]
    cand_params = candidate_run["profile_snapshot"]
    param_diff = []
    for key in PROFILE_PARAM_LABELS:
        if key not in base_params and key not in cand_params:
            continue
        bval, cval = base_params.get(key), cand_params.get(key)
        param_diff.append({
            "label": PROFILE_PARAM_LABELS.get(key, key),
            "base": bval,
            "candidate": cval,
            "changed": bval != cval,
        })

    # O5c: the LLM-side diff. Without it, two runs whose only difference is a
    # chat-model swap or a structured-output flip look identical here and the
    # metric difference below has nothing to attribute it to.
    base_llm = base_run["llm_snapshot"]
    cand_llm = candidate_run["llm_snapshot"]
    llm_diff = [
        {
            "key": key,
            "label": LLM_SNAPSHOT_LABELS.get(key, key),
            "base": base_llm.get(key, LLM_SNAPSHOT_DEFAULTS.get(key)),
            "candidate": cand_llm.get(key, LLM_SNAPSHOT_DEFAULTS.get(key)),
            "changed": (
                base_llm.get(key, LLM_SNAPSHOT_DEFAULTS.get(key))
                != cand_llm.get(key, LLM_SNAPSHOT_DEFAULTS.get(key))
            ),
        }
        for key in LLM_SNAPSHOT_LABELS
        if key in base_llm or key in cand_llm
    ]
    # E1g: a changed model is not the same kind of difference as a changed
    # parameter, but the table renders them identically -- and in the parameter
    # table directly above, a change is the whole point of the comparison. Chat
    # runs on two switchable machines (DEPLOYMENT_CONTEXT.md, 2026-09-17), so two
    # runs straddling a switch is routine, not exotic, and every metric below
    # then has two candidate explanations. Surface it in the header instead of
    # trusting someone to notice one highlighted row among five sections.
    serving_changed = [
        row["label"] for row in llm_diff
        if row["changed"] and row["key"] in COMPARABILITY_CRITICAL_KEYS
    ]

    # E2d: compare only opaque/configuration summaries.  Full terms and policy
    # text remain confined to the explicitly confirmed internal export.
    base_domain = base_run["domain_config_summary"]
    candidate_domain = candidate_run["domain_config_summary"]
    domain_config_diff = {
        "base": base_domain,
        "candidate": candidate_domain,
        "snapshot_changed": (
            base_domain["snapshot_status"] != candidate_domain["snapshot_status"]
            or base_domain["version_fingerprint"] != candidate_domain["version_fingerprint"]
            or base_domain["revision"] != candidate_domain["revision"]
        ),
        "hints_changed": base_domain["hints_enabled"] != candidate_domain["hints_enabled"],
        "answer_policy_changed": (
            base_domain["answer_policy_enabled"] != candidate_domain["answer_policy_enabled"]
        ),
    }

    # Metric diff: lower-is-better for latency + low-confidence rate.
    base_metrics = base_run["metrics"]
    cand_metrics = candidate_run["metrics"]
    metric_specs = [
        ("recall_at_k", "Recall@k", True),
        ("mrr", "MRR", True),
        ("avg_top_score", "平均 top score", True),
        ("avg_latency_ms", "平均延遲 (ms)", False),
        ("low_confidence_rate", "低信心率", False),
        ("hits", "命中數", True),
    ]
    metric_diff = []
    for key, label, higher_better in metric_specs:
        bval = float(base_metrics.get(key) or 0.0)
        cval = float(cand_metrics.get(key) or 0.0)
        delta = round(cval - bval, 4)
        if delta == 0:
            direction = "same"
        elif (delta > 0) == higher_better:
            direction = "better"
        else:
            direction = "worse"
        metric_diff.append({
            "label": label, "base": bval, "candidate": cval,
            "delta": delta, "direction": direction,
        })

    # E1e-2: answer-quality diff, only when BOTH runs judged answers — otherwise the
    # judge numbers are absent on one side and any comparison would be misleading.
    judge_compared = bool(base_run.get("judge_enabled")) and bool(candidate_run.get("judge_enabled"))
    judge_metric_diff = []
    if judge_compared:
        base_judge = base_metrics.get("judge") or {}
        cand_judge = cand_metrics.get("judge") or {}

        def _judge_value(judge_metrics: dict, path: tuple[str, ...]) -> float:
            node: Any = judge_metrics
            for key in path:
                node = (node or {}).get(key)
            return float(node or 0.0)

        judge_specs = [
            (("answer_quality", "correct_rate"), i18n.t("evalr.judge_answer_quality"), True),
            (("groundedness_avg",), i18n.t("evalr.judge_groundedness"), True),
            (("citation_correct_rate",), i18n.t("evalr.judge_citation"), True),
            (("abstain", "correct_rate"), i18n.t("evalr.judge_abstain"), True),
            (("abstain", "answerable_false_refusal_rate"), i18n.t("evalr.judge_answerable_false_refusal"), False),
        ]
        for path, label, higher_better in judge_specs:
            bval = _judge_value(base_judge, path)
            cval = _judge_value(cand_judge, path)
            delta = round(cval - bval, 4)
            if delta == 0:
                direction = "same"
            elif (delta > 0) == higher_better:
                direction = "better"
            else:
                direction = "worse"
            judge_metric_diff.append({
                "label": label, "base": bval, "candidate": cval,
                "delta": delta, "direction": direction,
            })

    # Per-question delta keyed by eval_item_id.
    base_by_item = {r["eval_item_id"]: r for r in base["results"]}
    cand_by_item = {r["eval_item_id"]: r for r in candidate["results"]}
    rank_order = {"hit": 0, "miss": 1, "unscored": 2, "error": 3, "pending": 4}
    question_diff = []
    for item_id in sorted(set(base_by_item) | set(cand_by_item)):
        b = base_by_item.get(item_id)
        c = cand_by_item.get(item_id)
        bstatus = b["status"] if b else "—"
        cstatus = c["status"] if c else "—"
        brank = b.get("hit_rank") if b else None
        crank = c.get("hit_rank") if c else None
        if b and c:
            bscore, cscore = rank_order.get(bstatus, 9), rank_order.get(cstatus, 9)
            if cscore < bscore or (bstatus == cstatus == "hit" and crank and brank and crank < brank):
                trend = "improved"
            elif cscore > bscore or (bstatus == cstatus == "hit" and crank and brank and crank > brank):
                trend = "regressed"
            else:
                trend = "unchanged"
        else:
            trend = "unchanged"
        question_diff.append({
            "question": (b or c)["question"],
            "base_status": bstatus, "candidate_status": cstatus,
            "base_rank": brank, "candidate_rank": crank,
            "trend": trend,
        })

    return {
        "base_run": base_run,
        "candidate_run": candidate_run,
        "param_diff": param_diff,
        "llm_diff": llm_diff,
        "domain_config_diff": domain_config_diff,
        "metric_diff": metric_diff,
        "serving_changed": serving_changed,
        "judge_compared": judge_compared,
        "judge_metric_diff": judge_metric_diff,
        "question_diff": question_diff,
        "improved": sum(1 for q in question_diff if q["trend"] == "improved"),
        "regressed": sum(1 for q in question_diff if q["trend"] == "regressed"),
    }


@router.get("/admin/evals/compare", response_class=HTMLResponse)
def admin_eval_compare(
    request: Request,
    user: Annotated[dict, Depends(require_admin)],
    base: int,
    candidate: int,
):
    context = compare_runs_context(base, candidate)
    base_run = context["base_run"]
    return render(
        request,
        "admin_eval_compare.html",
        {
            "user": user,
            "breadcrumb_items": [
                {"label": i18n.t("eval.title"), "href": "/admin/evals"},
                {"label": base_run["eval_set_name"], "href": f"/admin/evals/sets/{base_run['eval_set_id']}"},
                {"label": f"比較 #{context['base_run']['id']} ↔ #{context['candidate_run']['id']}", "href": None},
            ],
            **context,
        },
    )
