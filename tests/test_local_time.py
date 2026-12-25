"""U18：畫面上的時間以瀏覽器時區顯示。

資料庫存 UTC。伺服器輸出 `<time datetime="…Z" data-local-time="…">`，文字先寫
UTC 並標明；`app.js` 再改寫成瀏覽器時區。這裡分兩層守：

1. 伺服器端：每個會顯示時間的畫面都走 `local_time()`，沒有漏掉的裸時間。
2. 瀏覽器端：Chromium 以指定時區開真的頁面（請求轉給真的 app），確認換算、跨日、
   HTMX 更新後的新內容、重複執行，以及停用 JavaScript 時的退路。

Chromium 缺席時本機略過、CI 失敗，與 tests/test_tool_stream_browser.py 同一套規則。
"""

from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

import pytest

from tests.ui_helpers import TestClient, _fresh_app, _login, _make_notebook

ORIGIN = "http://testserver"
# 台北 = 2026-08-01 01:30:05：日期、月份都跨過去。
STAMP = "2026-07-31 17:30:05"
STAMP_ISO = "2026-07-31T17:30:05Z"
STAMP_EPOCH = 1785519005.0
TIME_ELEMENT = re.compile(r"<time\b.*?</time>", re.S)


def _seed(db):
    """一筆資料對應一個會顯示時間的畫面，時間全部是 STAMP。"""
    nb_id, msg_id = _make_notebook(db)
    with db.connect() as conn:
        user_id = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()["id"]
        conv_id = conn.execute("SELECT conversation_id FROM messages WHERE id = ?", (msg_id,)).fetchone()[0]
        conn.execute("INSERT INTO notes (notebook_id, user_id, title, content) VALUES (?, ?, '筆記', '內容')", (nb_id, user_id))
        conn.execute(
            "INSERT INTO answer_feedback (message_id, user_id, notebook_id, conversation_id, rating) VALUES (?, ?, ?, ?, 'usable')",
            (msg_id, user_id, nb_id, conv_id),
        )
        set_id = conn.execute(
            "INSERT INTO eval_sets (name, target_user_id, notebook_id, created_by) VALUES ('題集', ?, ?, ?)",
            (user_id, nb_id, user_id),
        ).lastrowid
        run_id = conn.execute(
            "INSERT INTO eval_runs (eval_set_id, created_by, status) VALUES (?, ?, 'succeeded')", (set_id, user_id)
        ).lastrowid
        conn.execute("INSERT INTO audit_events (actor_user_id, actor_username, action) VALUES (?, 'admin', 'seeded')", (user_id,))
        for table in ("users", "notebooks", "notes", "answer_feedback", "eval_sets", "eval_runs", "audit_events"):
            conn.execute(f"UPDATE {table} SET created_at = ?", (STAMP,))
        conn.execute("UPDATE notebooks SET updated_at = ?", (STAMP,))
    return nb_id, set_id, run_id


@pytest.fixture
def site(monkeypatch, tmp_path):
    main, db = _fresh_app(monkeypatch, tmp_path)
    from app import retrieval

    with TestClient(main.app) as client:
        _login(client)
        nb_id, set_id, run_id = _seed(db)
        retrieval._VECTOR_HEALTH["last_success_at"] = STAMP_EPOCH
        yield {"main": main, "db": db, "client": client, "nb": nb_id, "set": set_id, "run": run_id}
        retrieval.reset_vector_health()


def _surfaces(site):
    """(路徑, UTC 退路文字, 台北時間文字)。"""
    full = ("2026-07-31 17:30:05 UTC", "2026-08-01 01:30:05")
    return [
        ("/notebooks", "2026-07-31 UTC", "2026-08-01"),
        (f"/notebooks/{site['nb']}", "07-31 17:30 UTC", "08-01 01:30"),
        ("/admin/users", "2026-07-31 UTC", "2026-08-01"),
        ("/admin/audit", "17:30:05 UTC", "01:30:05"),
        ("/admin/audit", "2026-07-31 UTC", "2026-08-01"),
        ("/admin/feedback", *full),
        ("/admin/index", *full),
        ("/admin/evals", *full),
        (f"/admin/evals/sets/{site['set']}", *full),
        (f"/admin/evals/runs/{site['run']}", *full),
    ]


# --- 伺服器端 -----------------------------------------------------------------


@pytest.mark.parametrize("value", [STAMP, STAMP_ISO, "2026-07-31T17:30:05+00:00", "2026-08-01T01:30:05+08:00", STAMP_EPOCH])
def test_local_time_normalises_every_stored_shape_to_utc(site, value):
    html = str(site["main"].local_time(value))
    assert f'datetime="{STAMP_ISO}"' in html
    assert ">2026-07-31 17:30:05 UTC</time>" in html


def test_local_time_handles_missing_and_unparseable_values(site):
    local_time = site["main"].local_time
    assert str(local_time(None)) == "—"
    assert str(local_time("")) == "—"
    # 讀不懂的值照原樣顯示（跳脫後），不能讓整頁 500，也不能假裝是 UTC。
    assert str(local_time("<b>?</b>")) == "&lt;b&gt;?&lt;/b&gt;"


def test_every_surface_renders_a_labelled_utc_time_element(site):
    for path, utc_text, _ in _surfaces(site):
        page = site["client"].get(path)
        assert page.status_code == 200, path
        elements = TIME_ELEMENT.findall(page.text)
        assert any(f'datetime="{STAMP_ISO}"' in el and f">{utc_text}</time>" in el for el in elements), path
        # 拿掉 <time> 之後不該還有裸時間：這條才抓得到漏改的地方。
        rest = TIME_ELEMENT.sub("", page.text)
        assert not re.search(r"2026-07-31|07-31 17:30|17:30:05", rest), path


def test_connection_diagnostics_show_the_tested_time_as_a_time_element(site, monkeypatch):
    """走真的產生端：`tested_at` 由 /settings/test-* 寫入，不手寫 JSON。"""
    import app.settings as app_settings

    monkeypatch.setattr(app_settings, "utc_timestamp", lambda: STAMP_ISO)
    client = site["client"]
    common = {"provider": "openai_compatible", "base_url": "http://127.0.0.1:9/v1", "chat_model": "m",
              "embedding_provider": "openai_compatible", "embedding_base_url": "http://127.0.0.1:9/v1",
              "embedding_model": "e", "timeout_seconds": "1"}
    for kind in ("chat", "embedding"):
        partial = client.post(f"/settings/test-{kind}", data=common, headers={"HX-Request": "true"})
        assert partial.status_code == 200
        assert f'datetime="{STAMP_ISO}"' in partial.text, kind
        assert STAMP_ISO not in TIME_ELEMENT.sub("", partial.text), kind


def test_feedback_since_filter_uses_the_viewers_midnight(site):
    """表格顯示當地日期，篩選也得以當地日期為準，否則清晨的回饋會被篩掉。"""
    client = site["client"]
    row = f'datetime="{STAMP_ISO}"'
    # 台北 8/1 00:00 = UTC 7/31 16:00；這筆是台北 8/1 01:30，應該留下。
    assert row in client.get("/admin/feedback?since=2026-08-01&since_utc=2026-07-31T16:00:00.000Z").text
    # 沒有 since_utc（停用 JavaScript）維持原行為：以 UTC 日期比較。
    assert row not in client.get("/admin/feedback?since=2026-08-01").text
    # 壞值忽略；清掉起始日期後，殘留的 since_utc 不可以繼續篩。
    assert row not in client.get("/admin/feedback?since=2026-08-01&since_utc=junk").text
    assert row in client.get("/admin/feedback?since=&since_utc=2027-01-01T00:00:00.000Z").text


def test_feedback_filter_treats_a_blank_notebook_id_as_all_notebooks(site):
    """瀏覽器送出表單時一定帶著 `notebook_id=`；留空曾經讓整頁回 422。"""
    client, row = site["client"], f'datetime="{STAMP_ISO}"'
    blank = "/admin/feedback?rating=&reason=&notebook_id="
    for url in (blank, f"{blank}%20", f"{blank}&since=2026-07-31&since_utc="):
        page = client.get(url)
        assert page.status_code == 200 and row in page.text, url
    # 起始日期仍然有效：台北 8/1 零點起算會留下這筆，8/2 起算不會。
    assert row in client.get(f"{blank}&since=2026-08-01&since_utc=2026-07-31T16:00:00.000Z").text
    later = client.get(f"{blank}&since=2026-08-02&since_utc=2026-08-01T16:00:00.000Z")
    assert later.status_code == 200 and row not in later.text


def test_feedback_filter_by_notebook_id(site):
    client, row = site["client"], f'datetime="{STAMP_ISO}"'
    match = client.get(f"/admin/feedback?notebook_id={site['nb']}")
    assert row in match.text and f'name="notebook_id" type="number" min="1" value="{site["nb"]}"' in match.text
    other = client.get(f"/admin/feedback?notebook_id={site['nb'] + 1}")
    assert other.status_code == 200 and row not in other.text


@pytest.mark.parametrize("value", ["abc", "1.5", "-1", "9" * 30])
def test_feedback_filter_rejects_an_invalid_notebook_id_readably(site, value):
    page = site["client"].get(f"/admin/feedback?notebook_id={value}", headers={"accept": "text/html"})
    assert page.status_code == 400
    assert "Notebook ID 必須是正整數" in page.text


# --- 瀏覽器端 -----------------------------------------------------------------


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
        except Exception as exc:
            _unavailable(f"chromium unavailable ({exc.__class__.__name__}); run `python -m playwright install chromium`")
        yield instance
        instance.close()


@pytest.fixture
def open_page(browser, site):
    """在指定時區開頁面；所有請求轉給已登入的 TestClient，用的是真的 app。"""
    contexts = []
    errors: list[str] = []

    def _open(path, timezone_id="Asia/Taipei", **options):
        context = browser.new_context(timezone_id=timezone_id, **options)
        contexts.append(context)

        def forward(route):
            request = route.request
            parts = urlsplit(request.url)
            headers = {k: v for k, v in request.headers.items() if k.startswith(("hx-", "x-csrf", "content-type"))}
            response = site["client"].request(
                request.method, f"{parts.path}?{parts.query}", content=request.post_data_buffer, headers=headers
            )
            route.fulfill(status=response.status_code, body=response.content,
                          headers={"content-type": response.headers.get("content-type", "text/plain")})

        context.route("**/*", forward)
        page = context.new_page()
        # bindAll() 裡任何一步丟例外，後面的綁定就全部失效；讓測試直接紅。
        page.on("pageerror", lambda exc: errors.append(f"{path}: {exc}"))
        page.goto(f"{ORIGIN}{path}")
        return page

    yield _open
    for context in contexts:
        context.close()
    assert errors == []


def _times(page):
    return page.locator("time").all_text_contents()


def test_every_surface_shows_the_viewers_clock(site, open_page):
    for path, _, local_text in _surfaces(site):
        page = open_page(path)
        assert local_text in _times(page), path
        # 稽核頁會記下測試自己的操作，所以只要求沒有任何一個還停在 UTC。
        assert not [text for text in _times(page) if "UTC" in text], path


def test_conversion_follows_daylight_saving(site, open_page):
    """同一地點夏令與冬令差一小時；固定位移的實作過不了。"""
    with site["db"].connect() as conn:
        conn.execute("UPDATE eval_sets SET created_at = '2026-01-31 03:30:05'")
    path = "/admin/evals"
    assert "2026-01-30 22:30:05" in _times(open_page(path, "America/New_York"))
    page = open_page(f"/admin/evals/runs/{site['run']}", "America/New_York")
    assert "2026-07-31 13:30:05" in _times(page)


def test_htmx_swapped_notes_are_converted_and_never_twice(site, open_page):
    page = open_page(f"/notebooks/{site['nb']}")
    stamp = page.locator("#studio-notes time")
    assert stamp.all_text_contents() == ["08-01 01:30"]
    assert stamp.get_attribute("title") == "2026-08-01 01:30:05 (UTC+08:00)"

    page.evaluate("bindAll(document); bindAll(document)")
    assert stamp.all_text_contents() == ["08-01 01:30"]

    with site["db"].connect() as conn:
        conn.execute(
            "INSERT INTO notes (notebook_id, user_id, title, content, created_at) "
            "SELECT id, user_id, '新筆記', '新', '2026-07-31 18:00:00' FROM notebooks WHERE id = ?", (site["nb"],)
        )
    with page.expect_response("**/_notes"):
        page.evaluate(
            "htmx.ajax('GET', location.pathname + '/_notes', {target: '#studio-notes', swap: 'outerHTML'})"
        )
    page.locator("#studio-notes time").nth(1).wait_for(state="attached")
    assert sorted(stamp.all_text_contents()) == ["08-01 01:30", "08-01 02:00"]


def test_without_javascript_the_time_is_visible_and_says_utc(site, open_page):
    page = open_page("/admin/feedback", java_script_enabled=False)
    stamp = page.locator("time").first
    assert stamp.text_content() == "2026-07-31 17:30:05 UTC"
    # 防閃爍的樣式只能在有 JavaScript 時藏起文字。
    assert stamp.evaluate("el => getComputedStyle(el).visibility") == "visible"


def test_time_reappears_when_app_js_fails_to_load(site, open_page, browser):
    """有 JavaScript 但 app.js 沒載到：不能永遠藏著，要退回 UTC。"""
    page = open_page("/login")
    page.context.route("**/static/app.js*", lambda route: route.abort())
    page.goto(f"{ORIGIN}/admin/feedback")
    page.wait_for_function("getComputedStyle(document.querySelector('time')).visibility === 'visible'", timeout=5000)
    assert "2026-07-31 17:30:05 UTC" in _times(page)


def test_feedback_filter_submits_the_local_midnight(site, open_page):
    page = open_page("/admin/feedback")
    page.fill("input[name=since]", "2026-08-01")
    page.click(".settings-section form button[type=submit]")
    page.wait_for_url("**since=2026-08-01**")
    assert "since_utc=2026-07-31T16%3A00%3A00.000Z" in page.url
    assert "2026-08-01 01:30:05" in _times(page)
    page.fill("input[name=since]", "")
    page.click(".settings-section form button[type=submit]")
    page.wait_for_url(lambda url: "since=2026" not in url)
    assert "since_utc=2026" not in page.url


def test_time_inside_an_alert_box_stays_in_the_sentence(site, open_page):
    """提示框是 flex 容器：<time> 若是它的直接子元素，一句話會被拆成好幾欄。"""
    from app import retrieval

    for failures in (0, 1, retrieval.VECTOR_FAILURE_ALERT_THRESHOLD):
        retrieval._VECTOR_HEALTH.update(consecutive_failures=failures, last_failure_at=STAMP_EPOCH)
        page = open_page("/admin/index")
        displays = page.locator("time").evaluate_all("els => els.map(el => getComputedStyle(el.parentElement).display)")
        assert displays and not [d for d in displays if "flex" in d or "grid" in d], failures
