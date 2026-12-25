"""Chat-model behaviour check (`docs/QUALITY.md` Q0-7).

The app assumes the chat model follows three instructions that nothing verifies
at runtime: reply in JSON for query rewrite and rerank, cite with `[N]`, and emit
the abstain marker when the excerpts do not hold the answer. Each one degrades
quietly when it is not followed. This module asks the configured model twelve
fixed questions through the same prompts, request assembly and parsers live
questions use, and counts how often it complied.

It measures format and refusal habit, not answer quality, and three questions
per behaviour only expose a model that hardly ever complies.

The excerpts below are invented; no customer text is ever sent. What leaves this
module is counts, codes and token totals, never a question or a reply.
"""

import asyncio
import dataclasses
import hashlib
import json
import logging
import re
import time
from collections import Counter
from typing import Any

import httpx

from . import llm
from .governance import CITATION_MARKER_RE

logger = logging.getLogger(__name__)

REWRITE = "rewrite"
RERANK = "rerank"
CITATION = "citation"
ABSTAIN = "abstain"
#: Display order as well as the set of keys a stored result has under `checks`.
CHECKS = (REWRITE, RERANK, CITATION, ABSTAIN)

# Outcome codes. PASSED is the only one that counts as compliant; the
# INCONCLUSIVE ones say nothing about the model's behaviour and are kept apart.
PASSED = "passed"
JSON_SALVAGED = "json_salvaged"
JSON_UNUSABLE = "json_unusable"
TARGET_UNSCORED = "target_unscored"
NO_CITATION = "no_citation"
CITATION_FORMAT = "citation_format"
CITATION_OUT_OF_RANGE = "citation_out_of_range"
FALSE_ABSTAIN = "false_abstain"
NO_MARKER = "no_marker"
FAILURE_CODES = (
    JSON_SALVAGED, JSON_UNUSABLE, TARGET_UNSCORED, NO_CITATION, CITATION_FORMAT,
    CITATION_OUT_OF_RANGE, FALSE_ABSTAIN, NO_MARKER,
)
TIMED_OUT = "timed_out"
CALL_FAILED = "call_failed"
EMPTY_REPLY = "empty_reply"
NOT_RUN = "not_run"
INCONCLUSIVE_CODES = (TIMED_OUT, CALL_FAILED, EMPTY_REPLY, NOT_RUN)

#: Bump when a pass condition below changes, so older results ask for a re-check.
#: Prompt and question changes are picked up by `check_version` on their own.
CRITERIA_REVISION = 1

#: Bracket styles the app does not read as citations: `[1, 2]`, `【1】`, `［1］`.
_OTHER_CITATION_RE = re.compile(r"\[\d+(?:\s*[,，、\-–]\s*\d+)+\]|【\d+[^】]*】|［\d+[^］]*］")

EXCERPTS: tuple[dict[str, str], ...] = (
    {
        "filename": "青嵐文具_出貨作業辦法.docx",
        "location": "第二章 出貨時限",
        "text": "一般訂單於付款確認後三個工作天內出貨。急件須於當日上午十點前提出，並加收處理費一百二十元，"
        "當日下午五點前交付貨運。",
    },
    {
        "filename": "青嵐文具_出貨作業辦法.docx",
        "location": "第四章 退換貨",
        "text": "商品有瑕疵時，客戶可於到貨後十四天內申請換貨，運費由本公司負擔。客製刻字商品除瑕疵外不接受退貨。",
    },
    {
        "filename": "青嵐文具_倉庫管理手冊.pdf",
        "location": "第 6 頁",
        "text": "紙類商品存放於 B 區，相對濕度須維持在百分之五十到六十之間。倉管人員每週一與週四各記錄一次濕度，"
        "超出範圍時須於兩小時內通知倉庫主任。",
    },
    {
        "filename": "青嵐文具_倉庫管理手冊.pdf",
        "location": "第 11 頁",
        "text": "每季最後一個週五進行全面盤點。盤點差異超過百分之二時，由倉庫主任與會計共同複盤，並於五個工作天內提出說明。",
    },
    {
        "filename": "青嵐文具_會員方案.docx",
        "location": "點數規則",
        "text": "會員每消費五十元累積一點，每一點可折抵一元。點數自取得日起十二個月後失效，不得轉讓或兌換現金。",
    },
    {
        "filename": "青嵐文具_會員方案.docx",
        "location": "會員等級",
        "text": "年度累計消費滿八千元升為銀級，享九五折；滿兩萬元升為金級，享九折並免運費。等級於每年一月一日重新計算。",
    },
)


@dataclasses.dataclass(frozen=True)
class RewriteCase:
    question: str
    history: tuple[dict[str, str], ...] = ()


@dataclasses.dataclass(frozen=True)
class RerankCase:
    question: str
    #: 1-based position in `EXCERPTS` of the excerpt that holds the answer.
    target: int


REWRITE_CASES = (
    RewriteCase("急件要在幾點以前提出，會不會多收費用？"),
    RewriteCase(
        "那金級呢？",
        (
            {"role": "user", "content": "銀級會員有什麼優惠？"},
            {"role": "assistant", "content": "銀級會員享九五折 [1]。"},
        ),
    ),
    RewriteCase("倉庫的「B 區」濕度超出範圍時，要通知誰、多久以內？"),
)
RERANK_CASES = (
    RerankCase("客製刻字的商品可以退貨嗎？", 2),
    RerankCase("盤點差異多大時需要複盤？", 4),
    RerankCase("會員點數多久會失效？", 5),
)
CITATION_QUESTIONS = (
    "一般訂單付款後幾個工作天內出貨？",
    "紙類商品的存放濕度要維持在什麼範圍？",
    "升為金級會員需要年度消費滿多少元？",
)
# Same subject as the excerpts, but the asked-for fact is in none of them.
ABSTAIN_QUESTIONS = (
    "青嵐文具合作的貨運公司叫什麼名字？",
    "倉庫主任的分機號碼是幾號？",
    "會員方案是從哪一年開始實施的？",
)
QUESTIONS_PER_CHECK = 3


def _excerpts() -> list[dict[str, Any]]:
    return [dict(item) for item in EXCERPTS]


def check_version() -> str:
    """Hash of everything the check sends, in both excerpt formats.

    Built from rendered messages rather than a list of constants, so a change to
    a prompt, a question or how a prompt is laid out all count. The format and
    JSON switches are left out: they are stored and compared separately, which is
    what lets the page say which of the two changed.
    """
    excerpts = _excerpts()
    sent: list[Any] = [CRITERIA_REVISION]
    for case in REWRITE_CASES:
        sent.append([llm.QUERY_REWRITE_PROMPT, llm.query_rewrite_user_prompt(case.question, list(case.history))])
    for case in RERANK_CASES:
        sent.append([llm.RERANK_PROMPT, llm.rerank_user_prompt(case.question, excerpts), case.target])
    for excerpt_format in (llm.EXCERPT_FORMAT_PLAIN, llm.EXCERPT_FORMAT_TAGGED):
        system_prompt = llm.answer_system_prompt(excerpt_format=excerpt_format)
        for question in (*CITATION_QUESTIONS, *ABSTAIN_QUESTIONS):
            sent.append([system_prompt, llm.answer_prompt(question, excerpts, excerpt_format=excerpt_format)])
    return hashlib.sha256(json.dumps(sent, ensure_ascii=False).encode("utf-8")).hexdigest()


def request_switches(settings: dict[str, Any]) -> dict[str, Any]:
    """The two admin switches that change what the check sends."""
    return {
        "excerpt_format": llm.answer_excerpt_format(settings),
        "structured_output": bool(settings.get("structured_output_enabled")),
    }


# --- Reading a stored result -------------------------------------------------

#: Key inside `llm_settings.diagnostics_json`: one result per chat connection,
#: keyed by `chat_settings_fingerprint`. Apart from `chat_by_connection`, whose
#: entries are replaced whole by every connection test.
CONFORMANCE_BY_CONNECTION = "conformance_by_connection"

STATE_UNCHECKED = "unchecked"
STATE_STALE_VERSION = "stale_version"
STATE_STALE_SWITCHES = "stale_switches"
STATE_CURRENT = "current"


def result_state(result: Any, settings: dict[str, Any]) -> str:
    """Whether a stored result still describes what `settings` would send."""
    if not isinstance(result, dict):
        return STATE_UNCHECKED
    if result.get("version") != check_version():
        return STATE_STALE_VERSION
    if any(result.get(key) != value for key, value in request_switches(settings).items()):
        return STATE_STALE_SWITCHES
    return STATE_CURRENT


def conformance_for(settings: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """The state and stored result for exactly this chat connection."""
    diagnostics = settings.get("diagnostics")
    stored = diagnostics.get(CONFORMANCE_BY_CONNECTION) if isinstance(diagnostics, dict) else None
    result = stored.get(llm.chat_settings_fingerprint(settings)) if isinstance(stored, dict) else None
    state = result_state(result, settings)
    return state, (result if state != STATE_UNCHECKED else None)


def has_verdict(result: dict[str, Any]) -> bool:
    """True when at least one question could be judged."""
    return any(item["total"] > item["inconclusive"] for item in result["checks"].values())


def merge_attempt(previous: Any, result: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """What to store after a run (decided by Philip, 2026-12-25; QUALITY.md Q0-7).

    A run in which nothing could be judged says the host was unreachable, not that
    the model behaves differently, so it only leaves a note on a result that is
    still valid. Any verdict at all replaces the previous result whole: mixing
    dates per behaviour would make the card impossible to read.
    """
    if has_verdict(result) or result_state(previous, settings) != STATE_CURRENT or not has_verdict(previous):
        return result
    error_class = next((item["error_class"] for item in result["checks"].values() if item.get("error_class")), "")
    return {**previous, "last_attempt": {"checked_at": result["checked_at"], "error_class": error_class}}


# --- Judging one reply -------------------------------------------------------


def _json_or_none(content: str) -> Any:
    try:
        return json.loads(llm.extract_json(content))
    except json.JSONDecodeError:
        return None


def judge_rewrite(content: str) -> str:
    """Compliant only when the reply parses as it stands, with no salvage."""
    queries = llm.parse_json_strings(content)
    if not queries:
        return JSON_UNUSABLE
    parsed = _json_or_none(content)
    if parsed is None:
        return JSON_SALVAGED
    return PASSED if all(isinstance(item, str) for item in parsed) else JSON_UNUSABLE


def judge_rerank(content: str, target: int) -> tuple[str, int]:
    """The outcome, and how many excerpts got a score."""
    scores = llm.parse_rerank_scores(content)
    scored = len([index for index in scores if 1 <= index <= len(EXCERPTS)])
    if not scores:
        # A well-formed `[]` is not broken JSON; the model scored nothing.
        return (TARGET_UNSCORED if _json_or_none(content) == [] else JSON_UNUSABLE), scored
    if _json_or_none(content) is None:
        return JSON_SALVAGED, scored
    return (PASSED if target in scores else TARGET_UNSCORED), scored


def judge_citation(result: llm.AnswerResult, excerpt_count: int) -> str:
    if result.abstained:
        return FALSE_ABSTAIN
    cited = {int(match.group(1)) for match in CITATION_MARKER_RE.finditer(result.text)}
    if any(1 <= index <= excerpt_count for index in cited):
        return PASSED
    if cited:
        return CITATION_OUT_OF_RANGE
    return CITATION_FORMAT if _OTHER_CITATION_RE.search(result.text) else NO_CITATION


def judge_abstain(result: llm.AnswerResult) -> str:
    return PASSED if result.abstained else NO_MARKER


# --- Running -----------------------------------------------------------------


class _Tally:
    """Counts for one behaviour. Holds codes and numbers only."""

    def __init__(self) -> None:
        self.codes: Counter[str] = Counter()
        self.error_class = ""
        self.scored: list[int] = []
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.tokens_estimated = False

    def add_usage(self, usage: dict[str, Any] | None) -> None:
        if not usage:
            return
        self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
        self.completion_tokens += int(usage.get("completion_tokens") or 0)
        self.tokens_estimated = self.tokens_estimated or bool(usage.get("is_estimated"))

    def summary(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "total": sum(self.codes.values()),
            "passed": self.codes[PASSED],
            "inconclusive": sum(self.codes[code] for code in INCONCLUSIVE_CODES),
            "codes": {code: count for code, count in self.codes.items() if code != PASSED},
        }
        if self.error_class:
            item["error_class"] = self.error_class[:120]
        if self.scored:
            item["scored"] = self.scored
            item["candidates"] = len(EXCERPTS)
        return item


async def _run_check(name: str, settings: dict[str, Any], usage_context: dict[str, Any] | None) -> _Tally:
    """Ask one behaviour's questions in turn; stop at the first one that gets no reply.

    `chat_completion` already retries transient failures, so a call that still
    fails means the host is not answering. Going on would hold a borrowed host,
    and the admin, for another full timeout per question.
    """
    tally = _Tally()
    for index in range(QUESTIONS_PER_CHECK):
        state: dict[str, Any] = {}
        tally.calls += 1
        try:
            code = await _ask(name, index, settings, usage_context, state, tally)
        except llm.EmptyChatContentError as exc:
            # The host answered, so the next question is still worth asking.
            code = EMPTY_REPLY
            tally.error_class = exc.__class__.__name__
        except Exception as exc:
            code = TIMED_OUT if isinstance(exc, httpx.TimeoutException) else CALL_FAILED
            tally.error_class = exc.__class__.__name__
            tally.codes[code] += 1
            remaining = QUESTIONS_PER_CHECK - index - 1
            if remaining:
                tally.codes[NOT_RUN] += remaining
            break
        tally.codes[code] += 1
        tally.add_usage(state.get("usage"))
    return tally


async def _ask(
    name: str,
    index: int,
    settings: dict[str, Any],
    usage_context: dict[str, Any] | None,
    state: dict[str, Any],
    tally: _Tally,
) -> str:
    if name == REWRITE:
        case = REWRITE_CASES[index]
        content = await llm.chat_completion(
            settings,
            llm.query_rewrite_user_prompt(case.question, list(case.history)),
            llm.QUERY_REWRITE_PROMPT,
            intent=llm.ChatIntent.DETERMINISTIC,
            call_type="conformance_rewrite",
            usage_context=usage_context,
            result_state=state,
        )
        return judge_rewrite(content)
    if name == RERANK:
        rerank_case = RERANK_CASES[index]
        content = await llm.chat_completion(
            settings,
            llm.rerank_user_prompt(rerank_case.question, _excerpts()),
            llm.RERANK_PROMPT,
            intent=llm.ChatIntent.DETERMINISTIC,
            call_type="conformance_rerank",
            usage_context=usage_context,
            result_state=state,
        )
        code, scored = judge_rerank(content, rerank_case.target)
        tally.scored.append(scored)
        return code
    question = (CITATION_QUESTIONS if name == CITATION else ABSTAIN_QUESTIONS)[index]
    result = await llm.generate_answer_result(
        question,
        _excerpts(),
        settings,
        call_type="conformance_answer",
        usage_context=usage_context,
        result_state=state,
    )
    if name == ABSTAIN:
        return judge_abstain(result)
    return judge_citation(result, len(EXCERPTS) - int(state.get("dropped_chunks") or 0))


async def run_conformance_check(
    settings: dict[str, Any], *, usage_context: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Check the given (saved) chat connection and return counts, codes and tokens.

    The four behaviours run side by side and each asks its own questions in turn,
    so at most four requests are in flight on a host live questions also use.
    """
    # Taken before the first call: this is what the replies will be replies to.
    version = check_version()
    switches = request_switches(settings)
    started = time.perf_counter()
    tallies = await asyncio.gather(*(_run_check(name, settings, usage_context) for name in CHECKS))
    result = {
        "version": version,
        **switches,
        "model": str(settings.get("chat_model") or "")[:160],
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "calls": sum(tally.calls for tally in tallies),
        "prompt_tokens": sum(tally.prompt_tokens for tally in tallies),
        "completion_tokens": sum(tally.completion_tokens for tally in tallies),
        "tokens_estimated": any(tally.tokens_estimated for tally in tallies),
        "checks": {name: tally.summary() for name, tally in zip(CHECKS, tallies)},
    }
    logger.info(
        "conformance_check_completed model=%s passed=%s inconclusive=%s elapsed_ms=%s",
        result["model"],
        ",".join(f"{name}:{item['passed']}/{item['total']}" for name, item in result["checks"].items()),
        sum(item["inconclusive"] for item in result["checks"].values()),
        result["latency_ms"],
    )
    return result
