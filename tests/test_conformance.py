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


# --- 設定頁：存檔、讀回、提醒 -------------------------------------------------

HTMX = {"HX-Request": "true"}
HOST_A = {"provider": "openai_compatible", "base_url": "http://host-a/v1", "chat_model": "chat-m", "embedding_model": ""}
HOST_B = {**HOST_A, "base_url": "http://host-b/v1"}
UNCHECKED = "這條連線尚未檢查模型行為"
STALE = "這條連線需要重新檢查"
KEPT_NOTE = "主機沒有回應，以下仍是先前的結果"


@pytest.fixture
def page(app_env):
    """已登入的設定頁，chat 主機換成可中途變臉的假 provider。"""
    main, db, conformance, llm, client = app_env
    provider = FakeProvider()
    llm.set_http_client(httpx.AsyncClient(transport=httpx.MockTransport(provider)))
    yield client, db, conformance, llm, provider
    llm.set_http_client(None)


def _save(client, form):
    response = client.post("/settings", data=form)
    assert response.status_code == 200
    return response.text


def _check(client):
    response = client.post("/settings/check-behavior", headers=HTMX)
    assert response.status_code == 200
    return response.text


def _reminder(html):
    """儲存成功訊息旁那一塊的內容（不含下方卡片）。"""
    return html.split('id="conformance-reminder"', 1)[1].split('<nav class="eval-tabs"', 1)[0]


def _stored(db):
    with db.connect() as conn:
        return db.load_llm_settings(conn)


def test_a_real_check_survives_storage_and_is_shown_per_behaviour(page):
    client, db, conformance, _llm, provider = page
    _save(client, HOST_A)
    provider.persona = "never_cites"
    _check(client)
    html = client.get("/settings").text
    assert html.count("3 題中 3 題") == 3
    assert "3 題中 0 題" in html and "3 題沒有標引用" in html
    assert "不代表回答正確" in html and "檢查時間" in html
    assert "合格" not in html.split('id="chat-conformance"', 1)[1].split("</article>", 1)[0]

    state, result = conformance.conformance_for(_stored(db))
    assert state == "current"
    assert result["checks"]["citation"] == {
        "total": 3, "passed": 0, "inconclusive": 0, "codes": {"no_citation": 3},
    }


def test_saving_a_new_connection_reminds_until_it_is_checked(page):
    client, _db, _conformance, _llm, _provider = page
    assert UNCHECKED in _reminder(_save(client, HOST_A))
    assert UNCHECKED not in _reminder(client.get("/settings").text), "提醒只跟著儲存出現"

    # 只改 embedding 那一側：chat 連線沒變，即使還沒檢查也不提醒。
    html = _save(client, {**HOST_A, "embedding_query_prefix": "query: "})
    assert "conformance-run" not in _reminder(html) and UNCHECKED in html

    card = _check(client)
    assert UNCHECKED not in card
    assert '<div id="conformance-reminder" hx-swap-oob="true"></div>' in card
    assert UNCHECKED in _reminder(_save(client, HOST_B))


def test_switching_back_to_a_checked_host_shows_its_result(page):
    client, db, conformance, _llm, provider = page
    _save(client, HOST_A)
    provider.persona = "never_abstains"
    _check(client)
    _save(client, HOST_B)
    provider.persona = "compliant"
    assert _check(client).count("3 題中 3 題") == 4

    html = _save(client, HOST_A)
    assert "conformance-run" not in _reminder(html)
    assert "3 題該拒答卻沒有輸出標記" in html
    assert conformance.conformance_for(_stored(db))[1]["checks"]["abstain"]["passed"] == 0


def test_changing_a_prompt_or_a_switch_asks_for_a_recheck(page, monkeypatch):
    client, db, _conformance, llm, _provider = page
    _save(client, HOST_A)
    assert STALE not in _check(client)

    html = _save(client, {**HOST_A, "answer_excerpt_tags_enabled": "1"})
    assert STALE in _reminder(html) and "設定已改變" in html
    assert STALE not in _save(client, HOST_A), "切回原本的開關，舊結果仍適用"

    # 限定 JSON 的儲存要先有探測結果，這裡直接改欄位，只驗比對。
    with db.connect() as conn:
        conn.execute("UPDATE llm_settings SET structured_output_enabled = 1 WHERE id = 1")
    assert STALE in client.get("/settings").text
    with db.connect() as conn:
        conn.execute("UPDATE llm_settings SET structured_output_enabled = 0 WHERE id = 1")

    for name in ("SYSTEM_PROMPT", "SYSTEM_TAGGED_PROMPT", "QUERY_REWRITE_PROMPT", "RERANK_PROMPT"):
        with monkeypatch.context() as patch:
            patch.setattr(llm, name, getattr(llm, name) + "\nBe brief.")
            html = client.get("/settings").text
            assert STALE in html and "prompt 或檢查題已更新" in html, name
    assert STALE not in client.get("/settings").text


def test_retesting_the_connection_keeps_the_behaviour_result(page, monkeypatch):
    client, db, conformance, llm, _provider = page
    _save(client, HOST_A)
    _check(client)
    before = conformance.conformance_for(_stored(db))

    async def fake_probe(settings, **kwargs):
        return {"status": "succeeded", "latency_ms": 1.0, "capabilities": {}}

    import app.settings as app_settings

    monkeypatch.setattr(app_settings, "probe_chat_diagnostics", fake_probe)
    assert client.post("/settings/test-chat", data=HOST_A, headers=HTMX).status_code == 200
    stored = _stored(db)
    assert llm.chat_diagnostic_for(stored)["status"] == "succeeded"
    assert before[0] == "current" and conformance.conformance_for(stored) == before


def test_an_unreachable_host_keeps_the_previous_result_and_says_so(page):
    """Philip 2026-12-25 選 A：連不上不代表模型行為變了。"""
    client, db, conformance, _llm, provider = page
    _save(client, HOST_A)
    provider.persona = "never_abstains"
    _check(client)
    first = conformance.conformance_for(_stored(db))[1]

    provider.persona = "timeout"
    html = _check(client)
    assert KEPT_NOTE in html and "3 題該拒答卻沒有輸出標記" in html
    kept = conformance.conformance_for(_stored(db))[1]
    assert kept.pop("last_attempt")["error_class"] == "ReadTimeout"
    assert kept == first

    provider.persona = "compliant"
    html = _check(client)
    assert KEPT_NOTE not in html and html.count("3 題中 3 題") == 4


def test_a_single_verdict_replaces_the_previous_result_whole(page):
    client, _db, _conformance, _llm, provider = page
    _save(client, HOST_A)
    _check(client)
    # 改寫有回覆，其餘三項都是空白內容。
    provider.overrides = {"rerank": "", "citation": "", "abstain": ""}
    html = _check(client)
    assert html.count("3 題中 3 題") == 1
    assert html.count("3 題無法判斷") == 3
    assert "以下仍是先前的結果" not in html


def test_an_unreachable_host_does_not_revive_an_outdated_result(page):
    client, db, conformance, _llm, provider = page
    _save(client, HOST_A)
    _check(client)
    _save(client, {**HOST_A, "answer_excerpt_tags_enabled": "1"})
    provider.persona = "timeout"
    html = _check(client)
    assert html.count("3 題無法判斷") == 4 and "這次檢查沒有得到結果" in html
    assert "last_attempt" not in conformance.conformance_for(_stored(db))[1]


def test_only_recent_checks_are_kept_but_never_at_the_cost_of_the_active_one(page):
    client, db, conformance, llm, _provider = page
    import app.settings as app_settings

    _save(client, HOST_A)
    _check(client)
    active = _stored(db)
    for index in range(app_settings.CHAT_DIAGNOSTICS_KEPT + 1):
        other = {**active, "base_url": f"http://other-{index}/v1"}
        result = {**conformance.conformance_for(active)[1]}
        app_settings.store_conformance_result(result, other)
    kept = _stored(db)["diagnostics"][conformance.CONFORMANCE_BY_CONNECTION]
    assert len(kept) == app_settings.CHAT_DIAGNOSTICS_KEPT
    assert llm.chat_settings_fingerprint(active) in kept


@pytest.mark.parametrize("persona", ["never_abstains", "http_error"])
def test_no_question_or_reply_reaches_storage_audit_or_logs(page, caplog, tmp_path, persona):
    client, db, conformance, _llm, provider = page
    _save(client, HOST_A)
    provider.persona = persona
    with caplog.at_level("DEBUG"):
        _check(client)
    with db.connect() as conn:
        dump = "\n".join(conn.iterdump())
    logs = "\n".join([caplog.text, *(p.read_text() for p in tmp_path.rglob("*.log*"))])
    assert "llm_settings_check_behavior" in dump and "conformance_check_completed" in logs
    secrets = [
        *(case.question for case in (*conformance.REWRITE_CASES, *conformance.RERANK_CASES)),
        *conformance.CITATION_QUESTIONS, *conformance.ABSTAIN_QUESTIONS,
        *(item["text"][:20] for item in conformance.EXCERPTS),
        "快捷貨運", "急件 處理費", "依規定辦理",
    ]
    for text in secrets:
        for spelling in (text, json.dumps(text)[1:-1]):
            assert spelling not in dump, text
            assert spelling not in logs, text


def test_only_an_admin_can_run_the_check(page):
    client, db, _conformance, _llm, provider = page
    _save(client, HOST_A)
    with db.connect() as conn:
        conn.execute("UPDATE users SET is_admin = 0 WHERE username = 'admin'")
    assert client.post("/settings/check-behavior", headers=HTMX).status_code == 403
    assert provider.payloads == []


def test_a_connection_without_a_model_is_refused(page):
    client, _db, _conformance, _llm, provider = page
    assert client.post("/settings/check-behavior", headers=HTMX).status_code == 400
    assert provider.payloads == []
