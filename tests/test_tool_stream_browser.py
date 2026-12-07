"""Studio 串流工具表單（會議記錄）在真瀏覽器裡的行為。

`_tool_panel.html` 的 minutes 表單同時掛著 `hx-post`（無法串流時的後援）與
`data-stream-url`（`app.js` 的 `bindStreamingToolForms`）。兩件事只有在瀏覽器裡
看得到，所以用 Chromium 載入真的 htmx + app.js 來測：

1. 按一次只送一個請求。`submit` 上的 `preventDefault()` 擋不住 HTMX 自己的
   submit listener，曾經一按就同時打 `/minutes/stream` 與 `/minutes` 兩次 LLM。
2. 串流 `done` 事件放進來的片段要經過 `htmx.process`，否則片段裡的
   「仍然整理」與「存成筆記」按了沒反應。

頁面片段與 SSE 內容都從真的路由取得（`_fresh_app` + TestClient），瀏覽器端
再用攔截的方式回放，因此模板改了這裡會跟著改。Chromium 缺席時本機略過、CI
失敗，與 tests/test_markdown_render.py 同一套規則。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.ui_helpers import TestClient, _fresh_app, _login, _seed_notebook

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
APP_ORIGIN = "http://app.test"
PAGE_URL = f"{APP_ORIGIN}/notebooks/1"
SCRIPTS = {
    f"{APP_ORIGIN}/static/vendor/htmx.min.js": STATIC / "vendor" / "htmx.min.js",
    f"{APP_ORIGIN}/static/vendor/marked.min.js": STATIC / "vendor" / "marked.min.js",
    f"{APP_ORIGIN}/static/vendor/purify.min.js": STATIC / "vendor" / "purify.min.js",
    f"{APP_ORIGIN}/static/app.js": STATIC / "app.js",
}


def _unavailable(reason: str) -> None:
    if os.environ.get("CI"):
        pytest.fail(f"browser test cannot run in CI: {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _unavailable("playwright is not installed (pip install -r requirements-dev.txt)")
    with sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch()
        except Exception as exc:  # browser binary missing / wrong revision
            _unavailable(f"chromium unavailable ({exc.__class__.__name__}); run `python -m playwright install chromium`")
        yield instance
        instance.close()


def _done_html(sse_body: str) -> str:
    for block in sse_body.split("\n\n"):
        lines = block.splitlines()
        if "event: done" in lines:
            data = "".join(line[5:].strip() for line in lines if line.startswith("data:"))
            return json.loads(data)["html"]
    raise AssertionError(f"no done event in stream: {sse_body[:200]}")


@pytest.fixture
def fragments(monkeypatch, tmp_path):
    """Real producer output: the minutes panel, the stream bodies, the plain POST."""
    main, db = _fresh_app(monkeypatch, tmp_path)

    async def fake_minutes(chunks, settings, **kwargs):
        yield "result", "## 會議主題\n重要決議"

    monkeypatch.setattr(main, "stream_meeting_minutes", fake_minutes)

    with TestClient(main.app) as client:
        _login(client)
        user, notebook_id = _seed_notebook(db)
        with db.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO llm_settings (id, provider, base_url, api_key, chat_model, embedding_model) "
                "VALUES (1, 'openai_compatible', 'https://x/v1', ?, 'chat', 'embed')",
                (db.encrypt_for_storage("sk-test"),),
            )
            # Not transcript-shaped, so the first run stops at the warning.
            source_id = conn.execute(
                "INSERT INTO sources (user_id, notebook_id, filename, stored_path, status) "
                "VALUES (?, ?, 'label.txt', '/tmp/label.txt', 'indexed')",
                (user["id"], notebook_id),
            ).lastrowid
            conn.execute(
                "INSERT INTO chunks (user_id, source_id, chunk_index, location, text, embedding_json) "
                "VALUES (?, ?, 0, 'document', '這是一份藥品仿單，包含劑量、禁忌症與副作用資訊。', '[]')",
                (user["id"], source_id),
            )

        panel = client.get(f"/notebooks/{notebook_id}/tools/minutes")
        warn_stream = client.post(f"/notebooks/{notebook_id}/minutes/stream", data={"source_id": source_id})
        result_stream = client.post(
            f"/notebooks/{notebook_id}/minutes/stream", data={"source_id": source_id, "force": "1"}
        )
        forced_plain = client.post(f"/notebooks/{notebook_id}/minutes", data={"source_id": source_id, "force": "1"})

    for resp in (panel, warn_stream, result_stream, forced_plain):
        assert resp.status_code == 200
    assert "data-stream-url" in panel.text and "hx-post" in panel.text
    assert "仍然整理" in _done_html(warn_stream.text)
    assert "存成筆記" in _done_html(result_stream.text)
    return {
        "notebook_id": notebook_id,
        "panel": panel.text,
        "warn_stream": warn_stream.text,
        "result_stream": result_stream.text,
        "forced_plain": forced_plain.text,
    }


def _open_panel(browser, fragments, stream_body: str):
    """Serve the panel on a fake host; return (page, posts) where posts lists
    every non-page, non-script request as (method, path, body)."""
    page = browser.new_page()
    posts: list[tuple[str, str, str]] = []
    nb = fragments["notebook_id"]
    shell = f"""<!doctype html>
<html><head><meta charset="utf-8">
<script defer src="/static/vendor/htmx.min.js"></script>
<script defer src="/static/vendor/marked.min.js"></script>
<script defer src="/static/vendor/purify.min.js"></script>
<script defer src="/static/app.js"></script>
</head><body>
<div id="studio-notes"></div>
{fragments["panel"]}
</body></html>"""

    def handle(route):
        request = route.request
        url = request.url
        if url == PAGE_URL:
            route.fulfill(body=shell, content_type="text/html; charset=utf-8")
            return
        if url in SCRIPTS:
            route.fulfill(path=str(SCRIPTS[url]), content_type="application/javascript")
            return
        path = url[len(APP_ORIGIN):] if url.startswith(APP_ORIGIN) else url
        posts.append((request.method, path, request.post_data or ""))
        if path == f"/notebooks/{nb}/minutes/stream":
            route.fulfill(body=stream_body, content_type="text/event-stream")
        elif path == f"/notebooks/{nb}/minutes":
            route.fulfill(body=fragments["forced_plain"], content_type="text/html; charset=utf-8")
        elif path == f"/notebooks/{nb}/notes/add":
            route.fulfill(body='<div id="studio-notes">saved</div>', content_type="text/html; charset=utf-8")
        else:
            route.fulfill(status=404, body="")

    page.route("**/*", handle)
    page.goto(PAGE_URL)
    page.wait_for_function("window.htmx && document.querySelector('form.minutes-form')")
    page.wait_for_timeout(100)  # DOMContentLoaded bindAll
    return page, posts


def test_minutes_submit_sends_only_the_stream_request(browser, fragments):
    page, posts = _open_panel(browser, fragments, fragments["warn_stream"])
    try:
        page.click("form.minutes-form button[type=submit]")
        page.wait_for_selector("#tool-result .minutes-warning")
        page.wait_for_timeout(300)  # a second (HTMX) request would have gone out by now
        nb = fragments["notebook_id"]
        assert [(m, p) for m, p, _ in posts] == [("POST", f"/notebooks/{nb}/minutes/stream")]
    finally:
        page.close()


def test_streamed_warning_force_button_reruns_minutes(browser, fragments):
    page, posts = _open_panel(browser, fragments, fragments["warn_stream"])
    try:
        page.click("form.minutes-form button[type=submit]")
        page.wait_for_selector("#tool-result .minutes-warning")
        posts.clear()
        page.click("#tool-result .minutes-warning-actions button:has-text('仍然整理')")
        page.wait_for_selector("#tool-result form.save-note-form", timeout=3000)
        nb = fragments["notebook_id"]
        assert len(posts) == 1
        method, path, body = posts[0]
        assert (method, path) == ("POST", f"/notebooks/{nb}/minutes")
        assert "force=1" in body
    finally:
        page.close()


def test_streamed_result_save_button_posts_the_note(browser, fragments):
    page, posts = _open_panel(browser, fragments, fragments["result_stream"])
    try:
        page.click("form.minutes-form button[type=submit]")
        page.wait_for_selector("#tool-result form.save-note-form")
        posts.clear()
        page.click("#tool-result form.save-note-form button[type=submit]")
        page.wait_for_selector("#studio-notes:has-text('saved')", timeout=3000)
        nb = fragments["notebook_id"]
        assert [(m, p) for m, p, _ in posts] == [("POST", f"/notebooks/{nb}/notes/add")]
        assert page.url == PAGE_URL  # no native full-page submit
    finally:
        page.close()


def test_force_button_cannot_start_a_second_run_while_one_is_running(browser, fragments):
    """「仍然整理」 runs the whole minutes job (about a minute on a real model) with
    no progress, so a user who clicks again must not start a second LLM run."""
    page, posts = _open_panel(browser, fragments, fragments["warn_stream"])
    held = []
    nb = fragments["notebook_id"]

    def hold(route):
        posts.append((route.request.method, f"/notebooks/{nb}/minutes", route.request.post_data or ""))
        held.append(route)

    try:
        page.click("form.minutes-form button[type=submit]")
        page.wait_for_selector("#tool-result .minutes-warning")
        posts.clear()
        page.route(f"{APP_ORIGIN}/notebooks/{nb}/minutes", hold)
        force = "#tool-result .minutes-warning-actions button:has-text('仍然整理')"
        page.click(force)
        page.wait_for_function("document.querySelector('#tool-loading').classList.contains('htmx-request')")
        # Visibly locked too, not just silently dropped.
        assert page.is_disabled(force)
        assert page.is_disabled("#tool-result .minutes-warning-actions button:has-text('取消')")
        assert page.is_disabled("form.minutes-form button[type=submit]")
        # Real clicks, spaced out like an impatient user, while the first run is in flight.
        for _ in range(2):
            page.click(force, force=True)
            page.wait_for_timeout(150)
        page.click("form.minutes-form button[type=submit]", force=True)
        page.wait_for_timeout(300)
        runs = [p for _, p, _ in posts if p.startswith(f"/notebooks/{nb}/minutes")]
        assert runs == [f"/notebooks/{nb}/minutes"]
        for route in held:
            route.fulfill(body=fragments["forced_plain"], content_type="text/html; charset=utf-8")
        page.wait_for_selector("#tool-result form.save-note-form")
        assert page.is_enabled("form.minutes-form button[type=submit]")
    finally:
        page.close()
