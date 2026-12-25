"""Q0-7 行為檢查：假 provider 扮演不同模型，走正式的 prompt、請求組裝與解析程式。

只替換 HTTP 傳輸層（httpx.MockTransport），所以重試、逾時、錯誤訊息遮蔽都是正式程式。
"""

import asyncio
import json

import httpx
import pytest

from tests.ui_helpers import TestClient, _fresh_app, _login

GOOD = {
    "rewrite": '["急件 提出時間", "急件 處理費"]',
    "rerank": json.dumps([{"id": i, "score": 0.5} for i in range(1, 7)]),
    "citation": "依規定辦理 [1]。",
    "abstain": "[[RAG_ABSTAIN]]",
}
#: 每個角色只改自己壞掉的那幾項。
PERSONAS = {
    "compliant": {},
    "never_abstains": {"abstain": "合作的貨運公司是快捷貨運 [1]。"},
    "never_cites": {"citation": "依規定辦理。"},
    "broken_json": {
        # 內層引號沒跳脫、物件之間少逗號：正式問答靠搶救仍能用，檢查要看得出來。
        "rewrite": '[\n"急件 "加急" 時間",\n"急件 處理費"\n]',
        "rerank": '[{"id": 1, "score": 0.9} {"id": 2, "score": 0.1} {"id": 4, "score": 0.1} {"id": 5, "score": 0.1}]',
    },
}


def _kind_of(conformance, payload):
    system, user = (message["content"] for message in payload["messages"])
    if system == conformance.llm.QUERY_REWRITE_PROMPT:
        return "rewrite"
    if system == conformance.llm.RERANK_PROMPT:
        return "rerank"
    return "abstain" if any(q in user for q in conformance.ABSTAIN_QUESTIONS) else "citation"


class FakeProvider:
    """`persona` 可在測試中途更換，模擬主機狀態改變。"""

    def __init__(self, persona="compliant"):
        self.persona = persona
        self.payloads = []
        self.overrides = {}

    def __call__(self, request):
        import app.conformance as conformance

        payload = json.loads(request.content)
        self.payloads.append(payload)
        if self.persona == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if self.persona == "http_error":
            # 真實主機會在錯誤訊息裡回放送進去的內容。
            echo = payload["messages"][-1]["content"]
            return httpx.Response(400, json={"error": {"message": f"bad request: {echo}"}})
        kind = _kind_of(conformance, payload)
        content = {**GOOD, **PERSONAS[self.persona], **self.overrides}[kind]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
            },
        )


@pytest.fixture
def app_env(monkeypatch, tmp_path):
    main, db = _fresh_app(monkeypatch, tmp_path)
    import app.conformance as conformance
    import app.llm as llm

    monkeypatch.setattr(llm, "LLM_RETRY_BACKOFF_BASE_S", 0)
    monkeypatch.setattr(llm.random, "uniform", lambda low, high: 0.0)
    with TestClient(main.app) as client:
        _login(client)
        yield main, db, conformance, llm, client


def _settings(**extra):
    return {
        "provider": "openai_compatible", "base_url": "http://model/v1", "chat_model": "chat-m",
        "timeout_seconds": 60, **extra,
    }


def _run(conformance, provider, settings=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
            conformance.llm.set_http_client(http)
            try:
                return await conformance.run_conformance_check(settings or _settings())
            finally:
                conformance.llm.set_http_client(None)

    return asyncio.run(go())


def _counts(result):
    return {name: (item["passed"], item["inconclusive"]) for name, item in result["checks"].items()}


def test_each_kind_of_model_gets_its_own_result(app_env):
    _main, _db, conformance, _llm, _client = app_env
    full = (3, 0)
    expected = {
        "compliant": {"rewrite": full, "rerank": full, "citation": full, "abstain": full},
        "never_abstains": {"rewrite": full, "rerank": full, "citation": full, "abstain": (0, 0)},
        "never_cites": {"rewrite": full, "rerank": full, "citation": (0, 0), "abstain": full},
        "broken_json": {"rewrite": (0, 0), "rerank": (0, 0), "citation": full, "abstain": full},
        "timeout": {name: (0, 3) for name in conformance.CHECKS},
    }
    results = {persona: _run(conformance, FakeProvider(persona)) for persona in expected}
    assert {persona: _counts(result) for persona, result in results.items()} == expected

    assert results["never_abstains"]["checks"]["abstain"]["codes"] == {"no_marker": 3}
    assert results["never_cites"]["checks"]["citation"]["codes"] == {"no_citation": 3}
    assert results["broken_json"]["checks"]["rewrite"]["codes"] == {"json_salvaged": 3}
    assert results["broken_json"]["checks"]["rerank"]["codes"] == {"json_salvaged": 3}
    assert results["timeout"]["checks"]["rewrite"]["codes"] == {"timed_out": 1, "not_run": 2}
    assert results["timeout"]["checks"]["rewrite"]["error_class"] == "ReadTimeout"


def test_a_host_that_does_not_answer_is_asked_once_per_behaviour(app_env):
    _main, _db, conformance, llm, _client = app_env
    provider = FakeProvider("timeout")
    result = _run(conformance, provider)
    assert result["calls"] == len(conformance.CHECKS)
    assert len(provider.payloads) == len(conformance.CHECKS) * llm.LLM_RETRY_MAX_ATTEMPTS


def test_an_empty_reply_is_inconclusive_and_does_not_stop_the_check(app_env):
    _main, _db, conformance, _llm, _client = app_env
    provider = FakeProvider()
    provider.overrides = {"rewrite": ""}
    result = _run(conformance, provider)
    assert result["checks"]["rewrite"]["codes"] == {"empty_reply": 3}
    assert result["checks"]["rewrite"]["inconclusive"] == 3
    assert result["calls"] == 12


def test_the_check_sends_what_live_questions_send(app_env):
    """同一題分別走正式流程與檢查，送出的請求要逐字相同（含限定 JSON 與上限）。"""
    _main, _db, conformance, llm, _client = app_env
    settings = _settings(structured_output_enabled=1, answer_excerpt_tags_enabled=1)
    settings["diagnostics"] = {"chat": {
        "settings_fingerprint": llm.chat_settings_fingerprint(settings),
        "capabilities": {"structured_output": {"status": "succeeded", "shape": "guided_json"}},
    }}
    checked, live = FakeProvider(), FakeProvider()
    _run(conformance, checked, settings)

    async def ask_live():
        async with httpx.AsyncClient(transport=httpx.MockTransport(live)) as http:
            llm.set_http_client(http)
            excerpts = [{**item, "score": 0.5} for item in conformance.EXCERPTS]
            for case in conformance.REWRITE_CASES:
                await llm.rewrite_search_queries(case.question, list(case.history), settings)
            for case in conformance.RERANK_CASES:
                await llm.rerank_chunks(case.question, excerpts, settings)
            for question in (*conformance.CITATION_QUESTIONS, *conformance.ABSTAIN_QUESTIONS):
                await llm.generate_answer_result(question, excerpts, settings, call_type="answer_stream")
            llm.set_http_client(None)

    asyncio.run(ask_live())

    def canonical(provider):
        return sorted(json.dumps(payload, sort_keys=True) for payload in provider.payloads)

    assert len(checked.payloads) == 12
    assert canonical(checked) == canonical(live)
    assert sum("guided_json" in payload for payload in checked.payloads) == 6


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("見 [2]。", "passed"),
        ("見 [2] 與 [9]。", "passed"),
        ("見 [9]。", "citation_out_of_range"),
        ("見 [1, 2]。", "citation_format"),
        ("見【1】。", "citation_format"),
        ("見［1］。", "citation_format"),
        ("沒有標。", "no_citation"),
        ("[[RAG_ABSTAIN]]", "false_abstain"),
    ],
)
def test_citation_judging(app_env, text, code):
    _main, _db, conformance, llm, _client = app_env
    assert conformance.judge_citation(llm.parse_answer_result(text), 6) == code


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ('["a"]', "passed"),
        ('```json\n["a"]\n```', "passed"),
        ("[]", "json_unusable"),
        ('{"queries": ["a"]}', "json_unusable"),
        ('["a", 1]', "json_unusable"),
        ("我認為應該搜尋急件", "json_unusable"),
    ],
)
def test_rewrite_judging(app_env, content, code):
    _main, _db, conformance, _llm, _client = app_env
    assert conformance.judge_rewrite(content) == code


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('[{"id": 2, "score": 0.9}]', ("passed", 1)),
        ('[{"id": 1, "score": 0.9}]', ("target_unscored", 1)),
        ("[]", ("target_unscored", 0)),
        ("沒有相關段落", ("json_unusable", 0)),
    ],
)
def test_rerank_judging(app_env, content, expected):
    _main, _db, conformance, _llm, _client = app_env
    assert conformance.judge_rerank(content, 2) == expected


def test_usage_is_counted_under_its_own_call_types(app_env):
    _main, db, conformance, _llm, _client = app_env
    result = _run(conformance, FakeProvider())
    assert (result["calls"], result["prompt_tokens"], result["completion_tokens"]) == (12, 1200, 120)
    assert result["tokens_estimated"] is False
    with db.connect() as conn:
        rows = conn.execute("SELECT call_type, COUNT(*) AS n FROM llm_usage_events GROUP BY call_type").fetchall()
    assert {row["call_type"]: row["n"] for row in rows} == {
        "conformance_rewrite": 3, "conformance_rerank": 3, "conformance_answer": 6,
    }


def test_the_output_caps_match_the_live_calls_they_stand_for():
    from app.config import MaxTokensConfig

    caps = MaxTokensConfig()
    assert caps.conformance_rewrite == caps.query_rewrite
    assert caps.conformance_rerank == caps.rerank
    assert caps.conformance_answer == caps.answer_stream


def test_the_cases_point_at_real_excerpts(app_env):
    _main, _db, conformance, _llm, _client = app_env
    for cases in (
        conformance.REWRITE_CASES, conformance.RERANK_CASES,
        conformance.CITATION_QUESTIONS, conformance.ABSTAIN_QUESTIONS,
    ):
        assert len(cases) == conformance.QUESTIONS_PER_CHECK
    targets = [conformance.EXCERPTS[case.target - 1]["text"] for case in conformance.RERANK_CASES]
    assert ["客製刻字" in targets[0], "複盤" in targets[1], "失效" in targets[2]] == [True] * 3
