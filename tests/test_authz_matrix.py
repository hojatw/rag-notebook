"""授權矩陣：每條路由 × 四種身分（未登入、擁有者、另一位使用者、管理員）。

這個檔案不屬於 `tests/test_ui_*.py` 的任何
一個產品面——矩陣本身橫跨全部七個面，拆進去就失去「一張表看完」的用途，所以
獨立一檔；固件仍取自 `tests/ui_helpers.py`。

守住的四件事：

1. **每條路由都被分類過。** `ROUTES` 是人工維護的分類表，`test_every_route_is_classified`
   拿它跟 app 實際的路由表比對。新增路由而沒有分類、或分類表留著已刪除的路由，
   都會變紅；`/admin*`、`/settings*` 與帶 `{notebook_id}` 的路徑還多一條命名規則，
   分類錯類別同樣變紅。
2. **未登入一律被送去登入頁**（`LOGIN`、`NOTEBOOK`、`ADMIN` 三類共 85 條）。
3. **非管理員打不進管理路由**（`ADMIN` 40 條），並以管理員同一個請求不是 403
   當對照，排除「其實是被 CSRF 擋下」的假陽性。
4. **另一位已登入使用者（含管理員）碰不到別人的 notebook 資料**（`NOTEBOOK` 39 條）：
   拿受害者的 id 去打，回應必須跟拿不存在的 id 去打**完全相同**，回應裡不得出現
   受害者的內容，受害者的資料列、上傳檔與向量都不得變動。同一個請求由擁有者送出
   時必須得到不同的回應（對照組），否則「被拒」可能只是請求本身寫壞了。

**為什麼不是每個案例各建一個 app**：`_fresh_app` 一次約 0.43 秒，兩百多個案例各建一次
會讓全套測試多出一分多鐘的 CPU。這裡每一類掃描只建一個 app、在同一個測試的執行
期間內把整類路由掃完，結果（純資料）快取在行程內，其餘參數化案例只讀結果。app
本身不跨測試存活，所以不受其他測試 reload `app.main` 影響；資料目錄來自
`tmp_path_factory`，不與任何測試共用。平行執行時各 worker 再透過檔案鎖共用同一份
結果（見 `_sweep`）。請求之間用 SQLite backup API 把資料庫還原成
種子狀態，所以案例之間互不影響，哪一條先跑都一樣。
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sqlite3
import traceback
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute

from tests.conftest import local_embedding
from tests.ui_helpers import TestClient, _fresh_app

PUBLIC = "public"      # 不需登入（登入流程本身、健康檢查、轉址）
LOGIN = "login"        # 需登入；資料以目前使用者的 user_id 篩選，沒有 notebook 參數
NOTEBOOK = "notebook"  # 需登入＋必須是該 notebook 的擁有者
ADMIN = "admin"        # 需管理員

# 新增路由時在這裡加一列。分錯類別會被 test_every_route_is_classified 的命名規則
# 擋下；NOTEBOOK 類還要在 NOTEBOOK_REQUESTS 補一筆請求規格。
ROUTES: dict[str, str] = {
    # --- 不需登入 -----------------------------------------------------------
    "GET /healthz": PUBLIC,
    "GET /": PUBLIC,
    "GET /chat": PUBLIC,
    "GET /sources": PUBLIC,
    "GET /login": PUBLIC,
    "POST /login": PUBLIC,
    "GET /auth/trusted-header": PUBLIC,
    "GET /auth/oidc/login": PUBLIC,
    "GET /auth/oidc/callback": PUBLIC,
    "POST /logout": PUBLIC,
    # --- 需登入，無 notebook 參數 -------------------------------------------
    "GET /search": LOGIN,
    "GET /notebooks": LOGIN,
    "POST /notebooks/new": LOGIN,
    "GET /account": LOGIN,
    "POST /account/theme": LOGIN,
    "POST /account/password": LOGIN,
    # --- notebook 擁有者 ----------------------------------------------------
    "GET /notebooks/{notebook_id}": NOTEBOOK,
    "GET /notebooks/{notebook_id}/domain-settings": NOTEBOOK,
    "POST /notebooks/{notebook_id}/domain-settings": NOTEBOOK,
    "POST /notebooks/{notebook_id}/domain-settings/hints": NOTEBOOK,
    "POST /notebooks/{notebook_id}/domain-settings/hints/{hint_id}/edit": NOTEBOOK,
    "POST /notebooks/{notebook_id}/domain-settings/hints/{hint_id}/delete": NOTEBOOK,
    "POST /notebooks/{notebook_id}/rename": NOTEBOOK,
    "POST /notebooks/{notebook_id}/delete": NOTEBOOK,
    "POST /notebooks/{notebook_id}/sources/upload": NOTEBOOK,
    "POST /notebooks/{notebook_id}/sources/{source_id}/reindex": NOTEBOOK,
    "POST /notebooks/{notebook_id}/sources/{source_id}/delete": NOTEBOOK,
    "GET /notebooks/{notebook_id}/sources/{source_id}/_partial": NOTEBOOK,
    "GET /notebooks/{notebook_id}/sources/{source_id}/preview": NOTEBOOK,
    "GET /notebooks/{notebook_id}/_chat-empty": NOTEBOOK,
    "POST /notebooks/{notebook_id}/suggestions": NOTEBOOK,
    "GET /notebooks/{notebook_id}/_briefing": NOTEBOOK,
    "POST /notebooks/{notebook_id}/briefing": NOTEBOOK,
    "POST /notebooks/{notebook_id}/compare": NOTEBOOK,
    "POST /notebooks/{notebook_id}/notes/add": NOTEBOOK,
    "POST /notebooks/{notebook_id}/chat/{conversation_id}/messages/{message_id}/feedback": NOTEBOOK,
    "POST /notebooks/{notebook_id}/notes/pin": NOTEBOOK,
    "POST /notebooks/{notebook_id}/notes/{note_id}/delete": NOTEBOOK,
    "POST /notebooks/{notebook_id}/notes/{note_id}/edit": NOTEBOOK,
    "POST /notebooks/{notebook_id}/chat/{conversation_id}/delete": NOTEBOOK,
    "POST /notebooks/{notebook_id}/chat/{conversation_id}/rename": NOTEBOOK,
    "POST /notebooks/{notebook_id}/chat/new": NOTEBOOK,
    "POST /notebooks/{notebook_id}/chat/ask": NOTEBOOK,
    "POST /notebooks/{notebook_id}/chat/ask-stream": NOTEBOOK,
    "GET /notebooks/{notebook_id}/chat/{conversation_id}/_followups": NOTEBOOK,
    "GET /notebooks/{notebook_id}/chat/{conversation_id}/export": NOTEBOOK,
    "GET /notebooks/{notebook_id}/notes/export": NOTEBOOK,
    "GET /notebooks/{notebook_id}/notes/{note_id}/export": NOTEBOOK,
    "GET /notebooks/{notebook_id}/_notes": NOTEBOOK,
    "POST /notebooks/{notebook_id}/minutes": NOTEBOOK,
    "POST /notebooks/{notebook_id}/minutes/stream": NOTEBOOK,
    "GET /notebooks/{notebook_id}/_tools": NOTEBOOK,
    "GET /notebooks/{notebook_id}/tools/{kind}": NOTEBOOK,
    "POST /notebooks/{notebook_id}/artifacts/{kind}": NOTEBOOK,
    "POST /notebooks/{notebook_id}/translate": NOTEBOOK,
    # --- 管理員：app/admin.py ------------------------------------------------
    "GET /admin/index": ADMIN,
    "POST /admin/index/migrate": ADMIN,
    "POST /admin/index/rebuild": ADMIN,
    "POST /admin/index/clear": ADMIN,
    "GET /admin/feedback": ADMIN,
    "GET /admin/audit": ADMIN,
    "GET /admin/users": ADMIN,
    "GET /admin/auth": ADMIN,
    "POST /admin/users/new": ADMIN,
    "POST /admin/users/{target_id}/reset-password": ADMIN,
    "POST /admin/users/{target_id}/toggle-admin": ADMIN,
    "POST /admin/users/{target_id}/delete": ADMIN,
    # --- 管理員：app/evals.py ------------------------------------------------
    "GET /admin/evals": ADMIN,
    "GET /admin/evals/profiles": ADMIN,
    "GET /admin/evals/help": ADMIN,
    "POST /admin/evals/sets": ADMIN,
    "POST /admin/evals/sets/{eval_set_id}/delete": ADMIN,
    "GET /admin/evals/sets/{eval_set_id}": ADMIN,
    "POST /admin/evals/sets/{eval_set_id}/generate": ADMIN,
    "POST /admin/evals/sets/{eval_set_id}/generate/llm": ADMIN,
    "POST /admin/evals/sets/{eval_set_id}/items": ADMIN,
    "POST /admin/evals/sets/{eval_set_id}/items/{item_id}/approve": ADMIN,
    "POST /admin/evals/sets/{eval_set_id}/items/{item_id}/delete": ADMIN,
    "POST /admin/evals/sets/{eval_set_id}/run": ADMIN,
    "GET /admin/evals/runs/{run_id}": ADMIN,
    "GET /admin/evals/runs/{run_id}/_status": ADMIN,
    "GET /admin/evals/runs/{run_id}/_results": ADMIN,
    "GET /admin/evals/runs/{run_id}/export/sanitized": ADMIN,
    "POST /admin/evals/runs/{run_id}/export/full": ADMIN,
    "GET /admin/evals/profiles/{profile_id}/export": ADMIN,
    "POST /admin/evals/profiles": ADMIN,
    "POST /admin/evals/profiles/{profile_id}/delete": ADMIN,
    "POST /admin/evals/profiles/{profile_id}/apply": ADMIN,
    "GET /admin/evals/compare": ADMIN,
    # --- 管理員：app/settings.py ---------------------------------------------
    "GET /settings": ADMIN,
    "POST /settings": ADMIN,
    "POST /settings/check-behavior": ADMIN,
    "POST /settings/test-chat": ADMIN,
    "POST /settings/test-embedding": ADMIN,
    "POST /settings/ingest": ADMIN,
    "POST /settings/ingest/reset": ADMIN,
}

# 每條 NOTEBOOK 路由要怎麼打。`$nb`／`$src`／`$src2`／`$conv`／`$msg`／`$note`／`$hint`
# 會換成「目標」那組 id（受害者的，或不存在的）；`$kind` 之類的常數在掃描時解析。
# 路徑參數依名稱自動帶入，這裡只需要寫 query、表單與檔案。
#
# 一條路由可以有多個請求形狀（key 後面的 `#名稱`），用來把不同的子資源參數分開
# 驗證——合在同一個請求裡，先被擋下的那個檢查會遮住後面的。
#
# `shows: True` 表示擁有者送出這個請求時，回應裡一定看得到自己的內容（頁面、
# 匯出、或是 LLM 入口替身吐回來的輸入）。對照組會檢查這一點：外人的回應裡沒有
# 受害者的內容，只有在「擁有者看得到」的前提下才算數。
_HINT_FORM = {
    "term": "OUTSIDER-TERM",
    "synonyms": "outsider",
    "definition": "外人寫入的定義",
    "query_expansions": "",
    "answer_note": "",
    "enabled": "1",
}
_HTMX = {"HX-Request": "true"}  # 瀏覽器實際走的路徑：回訊息片段，不是 303
_TOPIC = "潮汐發電的機密數字"  # 受害者與外人的 chunk 都含這段文字，檢索一定找得到
_QUESTION = f"{_TOPIC}是多少？"
NOTEBOOK_REQUESTS: dict[str, dict[str, Any]] = {
    "GET /notebooks/{notebook_id}": {"params": {"conversation_id": "$conv"}, "shows": True},
    # 不帶 conversation_id：只靠 notebook 自己的擁有者檢查。
    "GET /notebooks/{notebook_id}#plain": {"shows": True},
    "GET /notebooks/{notebook_id}/domain-settings": {"shows": True},
    "POST /notebooks/{notebook_id}/domain-settings": {
        "data": {"hints_enabled": "1", "answer_policy_enabled": "1", "answer_policy": "外人寫入的回答政策"},
    },
    "POST /notebooks/{notebook_id}/domain-settings/hints": {"data": _HINT_FORM},
    "POST /notebooks/{notebook_id}/domain-settings/hints/{hint_id}/edit": {"data": _HINT_FORM},
    "POST /notebooks/{notebook_id}/domain-settings/hints/{hint_id}/delete": {},
    "POST /notebooks/{notebook_id}/rename": {"data": {"title": "外人改的標題"}},
    "POST /notebooks/{notebook_id}/delete": {},
    "POST /notebooks/{notebook_id}/sources/upload": {
        "files": {"files": ("outsider.txt", b"outsider upload", "text/plain")},
    },
    "POST /notebooks/{notebook_id}/sources/{source_id}/reindex": {},
    "POST /notebooks/{notebook_id}/sources/{source_id}/delete": {},
    "GET /notebooks/{notebook_id}/sources/{source_id}/_partial": {"shows": True},
    "GET /notebooks/{notebook_id}/sources/{source_id}/preview": {"shows": True},
    "GET /notebooks/{notebook_id}/_chat-empty": {"shows": True},
    "POST /notebooks/{notebook_id}/suggestions": {"shows": True},
    "GET /notebooks/{notebook_id}/_briefing": {"shows": True},
    "POST /notebooks/{notebook_id}/briefing": {"params": {"force": "1"}, "shows": True},
    "POST /notebooks/{notebook_id}/compare": {"data": {"source_ids": ["$src", "$src2"]}, "shows": True},
    # 帶 focus 會改走「每個來源各檢索一次」的主題比較。
    "POST /notebooks/{notebook_id}/compare#topic": {
        "data": {"source_ids": ["$src", "$src2"], "focus": _TOPIC}, "shows": True,
    },
    "POST /notebooks/{notebook_id}/notes/add": {"data": {"title": "外人的筆記", "content": "外人寫入的內容"}},
    "POST /notebooks/{notebook_id}/chat/{conversation_id}/messages/{message_id}/feedback": {
        "data": {"rating": "$rating"},
    },
    "POST /notebooks/{notebook_id}/notes/pin": {"data": {"message_id": "$msg"}},
    "POST /notebooks/{notebook_id}/notes/{note_id}/delete": {},
    "POST /notebooks/{notebook_id}/notes/{note_id}/edit": {"data": {"title": "外人改的", "content": "外人改的內容"}},
    "POST /notebooks/{notebook_id}/chat/{conversation_id}/delete": {},
    "POST /notebooks/{notebook_id}/chat/{conversation_id}/rename": {"data": {"title": "外人改的對話名"}},
    "POST /notebooks/{notebook_id}/chat/new": {},
    # 對話與來源範圍分成兩個形狀：範圍檢查在前，合在一起會遮住對話的擁有者檢查。
    "POST /notebooks/{notebook_id}/chat/ask#conversation": {
        "data": {"question": _QUESTION, "conversation_id": "$conv"}, "shows": True,
        "headers": _HTMX,
    },
    "POST /notebooks/{notebook_id}/chat/ask#sources": {
        "data": {"question": _QUESTION, "source_ids": ["$src"], "source_scope": "selected"}, "shows": True,
        "headers": _HTMX,
    },
    "POST /notebooks/{notebook_id}/chat/ask-stream#conversation": {
        "data": {"question": _QUESTION, "conversation_id": "$conv"}, "shows": True,
    },
    "POST /notebooks/{notebook_id}/chat/ask-stream#sources": {
        "data": {"question": _QUESTION, "source_ids": ["$src"], "source_scope": "selected"}, "shows": True,
    },
    "GET /notebooks/{notebook_id}/chat/{conversation_id}/_followups": {"params": {"message_id": "$msg"}, "shows": True},
    "GET /notebooks/{notebook_id}/chat/{conversation_id}/export": {"shows": True},
    "GET /notebooks/{notebook_id}/notes/export": {"shows": True},
    "GET /notebooks/{notebook_id}/notes/{note_id}/export": {"shows": True},
    "GET /notebooks/{notebook_id}/_notes": {"shows": True},
    "POST /notebooks/{notebook_id}/minutes": {"data": {"source_id": "$src", "force": "1"}, "shows": True},
    "POST /notebooks/{notebook_id}/minutes/stream": {"data": {"source_id": "$src", "force": "1"}, "shows": True},
    "GET /notebooks/{notebook_id}/_tools": {},
    "GET /notebooks/{notebook_id}/tools/{kind}": {"kind": "$tool_kind", "shows": True},
    "POST /notebooks/{notebook_id}/artifacts/{kind}": {
        "kind": "$artifact_kind", "data": {"source_ids": ["$src"]}, "shows": True,
    },
    "POST /notebooks/{notebook_id}/translate": {
        "data": {"source_id": "$src", "target_language": "$language"}, "shows": True,
    },
}

# 已知缺口：key 是 NOTEBOOK_REQUESTS／ROUTES 的 key，值是發現編號（寫進 xfail 的 reason）。
# 對應的案例會標成 xfail(strict=True)——缺口修好之後測試會變紅，提醒把這一列拿掉。
KNOWN_GAPS: dict[str, str] = {}

# --- id 配置 -----------------------------------------------------------------
# 受害者的每個物件都用顯眼的 7 位數 id，不存在的那組用另一段。兩組長度相同、
# 尾碼一一對應，回應比對時把兩段都換成同一個佔位符即可，不會誤傷頁面裡的其他數字。
# 每個 id 間隔 10：請求過程中新建的資料列會拿到「該表最大 id＋1」，間隔讓它不會
# 剛好撞上另一張表的受害者 id 而被誤判成「動到受害者的資料」。
_KINDS = ("user", "nb", "src", "src2", "chunk", "chunk2", "conv", "umsg", "msg", "note", "hint")
VICTIM = {kind: 7_340_000 + index * 10 for index, kind in enumerate(_KINDS)}
MISSING = {kind: 8_450_000 + index * 10 for index, kind in enumerate(_KINDS)}
_ID_PATTERN = re.compile(r"(?:7340|8450)(\d{3})")
_CHILD_PLACEHOLDERS = ("$src", "$src2", "$conv", "$msg", "$note", "$hint")
_PATH_PARAM_KINDS = {
    "notebook_id": "nb",
    "source_id": "src",
    "conversation_id": "conv",
    "message_id": "msg",
    "note_id": "note",
    "hint_id": "hint",
}
MARKER = "VICTIM"  # 受害者每一筆內容都帶這個字串；出現在外人的回應裡就是洩漏
VICTIM_PASSWORD = "victim-password-1"

# 被拒的請求可以合理地留下紀錄（含對方送來的 id），所以這三張表不列入
# 「受害者資料不得變動」的比對。
_TELEMETRY_TABLES = {"audit_events", "ai_safety_events", "llm_usage_events"}


# --- 路由列舉 ----------------------------------------------------------------


def iter_app_routes(app) -> list[tuple[str, str]]:
    """列出 app 的每一條 (方法, 路徑)，包含 `include_router` 掛進來的。

    新版 FastAPI 不再把 `include_router` 的路由攤平進 `app.routes`，而是留一個
    惰性的包裝節點，所以只掃 `app.routes` 會**悄悄漏掉** admin／evals／settings
    三個模組。這裡遞迴展開；遇到不認得的節點直接報錯，寧可紅燈也不要漏。
    """
    found: list[tuple[str, str]] = []

    def walk(routes, prefix: str) -> None:
        for route in routes:
            if isinstance(route, APIRoute):
                for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                    found.append((method, prefix + route.path))
            elif hasattr(route, "original_router"):
                nested_prefix = getattr(getattr(route, "include_context", None), "prefix", "") or ""
                walk(route.original_router.routes, prefix + nested_prefix)
            elif type(route).__name__ == "Mount" and getattr(route, "path", "") == "/static":
                continue
            else:
                raise AssertionError(f"授權矩陣不認得的路由節點：{route!r}——請更新 iter_app_routes")

    walk(app.routes, "")
    return found


def _route_key(request_key: str) -> str:
    return request_key.split("#", 1)[0]


# --- 種子資料 ----------------------------------------------------------------


def _seed_world(main, db, vector_store, files_dir: Path) -> dict[str, Any]:
    """建立受害者（顯眼 id）與外人（示範帳號 `user`）各自的一套 notebook 資料。"""
    files_dir.mkdir(parents=True, exist_ok=True)
    victim_files = []
    for name in ("victim-a.txt", "victim-b.txt"):
        path = files_dir / name
        path.write_text(f"{MARKER}-FILE-BODY {name}", encoding="utf-8")
        victim_files.append(path)

    v = VICTIM
    chunk_rows = [
        (v["chunk"], v["src"], f"{MARKER}-CHUNK-TEXT-A {_TOPIC}", f"{MARKER}-FILE-A.txt"),
        (v["chunk2"], v["src2"], f"{MARKER}-CHUNK-TEXT-B 另一份機密", f"{MARKER}-FILE-B.txt"),
    ]
    own_text = f"外人自己的內容：{_TOPIC}"
    with db.connect() as conn:
        # 讓各路由通過「LLM 已設定」的前置檢查；真正的呼叫由 _install_llm_echo 接走。
        conn.execute(
            "UPDATE llm_settings SET base_url = 'http://llm.test/v1', chat_model = 'm',"
            " embedding_base_url = 'http://llm.test/v1', embedding_model = 'e' WHERE id = 1"
        )
        conn.execute(
            "INSERT INTO users (id, username, password_hash, is_admin) VALUES (?, 'victim', ?, 0)",
            (v["user"], main.hash_password(VICTIM_PASSWORD)),
        )
        conn.execute(
            "INSERT INTO notebooks (id, user_id, title, description, briefing, briefing_at,"
            " suggestions_json, suggestions_at) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP)",
            (
                v["nb"], v["user"], f"{MARKER}-NB-TITLE", f"{MARKER}-NB-DESC", f"{MARKER}-BRIEFING",
                json.dumps([f"{MARKER}-SUGGESTION?"]),
            ),
        )
        for (chunk_id, source_id, text, filename), path in zip(chunk_rows, victim_files):
            conn.execute(
                "INSERT INTO sources (id, user_id, notebook_id, filename, stored_path, status, summary)"
                " VALUES (?, ?, ?, ?, ?, 'indexed', ?)",
                (source_id, v["user"], v["nb"], filename, str(path), f"{MARKER}-SUMMARY {filename}"),
            )
            conn.execute(
                "INSERT INTO chunks (id, user_id, source_id, chunk_index, location, text, embedding_json)"
                " VALUES (?, ?, ?, 0, 'document', ?, ?)",
                (chunk_id, v["user"], source_id, text, db.dumps(local_embedding(text))),
            )
        conn.execute(
            "INSERT INTO conversations (id, user_id, notebook_id, title) VALUES (?, ?, ?, ?)",
            (v["conv"], v["user"], v["nb"], f"{MARKER}-CONV-TITLE"),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, user_id, role, content) VALUES (?, ?, ?, 'user', ?)",
            (v["umsg"], v["conv"], v["user"], f"{MARKER}-QUESTION"),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, user_id, role, content) VALUES (?, ?, ?, 'assistant', ?)",
            (v["msg"], v["conv"], v["user"], f"{MARKER}-ANSWER"),
        )
        conn.execute(
            "INSERT INTO notes (id, notebook_id, user_id, title, content, kind) VALUES (?, ?, ?, ?, ?, 'note')",
            (v["note"], v["nb"], v["user"], f"{MARKER}-NOTE-TITLE", f"{MARKER}-NOTE-CONTENT"),
        )
        main.save_domain_config(
            conn, v["nb"], hints_enabled=True, answer_policy_enabled=True,
            answer_policy=f"{MARKER}-POLICY", updated_by=v["user"],
        )
        conn.execute(
            "INSERT INTO notebook_domain_hints (id, notebook_id, term, definition, enabled)"
            " VALUES (?, ?, ?, ?, 1)",
            (v["hint"], v["nb"], f"{MARKER}TERM", f"{MARKER}-HINT-DEFINITION"),
        )

        # 外人自己的一套，讓「自己的 notebook＋別人的子資源 id」有地方可打。
        outsider = conn.execute("SELECT id FROM users WHERE username = 'user'").fetchone()["id"]
        own: dict[str, int] = {"user": outsider}
        own["nb"] = conn.execute(
            "INSERT INTO notebooks (user_id, title) VALUES (?, '外人的筆記本')", (outsider,)
        ).lastrowid
        for kind, chunk_kind, filename in (("src", "chunk", "own-a.txt"), ("src2", "chunk2", "own-b.txt")):
            own[kind] = conn.execute(
                "INSERT INTO sources (user_id, notebook_id, filename, stored_path, status, summary)"
                " VALUES (?, ?, ?, ?, 'indexed', '外人自己的摘要')",
                (outsider, own["nb"], filename, str(files_dir / filename)),
            ).lastrowid
            own[chunk_kind] = conn.execute(
                "INSERT INTO chunks (user_id, source_id, chunk_index, location, text, embedding_json)"
                " VALUES (?, ?, 0, 'document', ?, ?)",
                (outsider, own[kind], own_text, db.dumps(local_embedding(own_text))),
            ).lastrowid
        own["conv"] = conn.execute(
            "INSERT INTO conversations (user_id, notebook_id, title) VALUES (?, ?, '外人的對話')",
            (outsider, own["nb"]),
        ).lastrowid
        own["umsg"] = conn.execute(
            "INSERT INTO messages (conversation_id, user_id, role, content) VALUES (?, ?, 'user', '外人的問題')",
            (own["conv"], outsider),
        ).lastrowid
        own["msg"] = conn.execute(
            "INSERT INTO messages (conversation_id, user_id, role, content) VALUES (?, ?, 'assistant', '外人的回答')",
            (own["conv"], outsider),
        ).lastrowid
        own["note"] = conn.execute(
            "INSERT INTO notes (notebook_id, user_id, title, content, kind) VALUES (?, ?, '外人的筆記', '內容', 'note')",
            (own["nb"], outsider),
        ).lastrowid
        own["hint"] = conn.execute(
            "INSERT INTO notebook_domain_hints (notebook_id, term, definition, enabled) VALUES (?, 'OWN', '外人的詞', 1)",
            (own["nb"],),
        ).lastrowid

    victim_vectors = [
        {
            "id": chunk_id, "user_id": v["user"], "source_id": source_id, "chunk_index": 0,
            "filename": filename, "location": "document", "text": text, "embedding": local_embedding(text),
        }
        for chunk_id, source_id, text, filename in chunk_rows
    ]
    own_vectors = [
        {
            "id": own[chunk_kind], "user_id": own["user"], "source_id": own[kind], "chunk_index": 0,
            "filename": filename, "location": "document", "text": own_text, "embedding": local_embedding(own_text),
        }
        for kind, chunk_kind, filename in (("src", "chunk", "own-a.txt"), ("src2", "chunk2", "own-b.txt"))
    ]
    vector_store.upsert_chunks(victim_vectors + own_vectors)
    return {"own": own, "victim_files": victim_files, "victim_vectors": victim_vectors}


class _World:
    """一個種好資料的 app，加上「還原到種子狀態」與「受害者資料指紋」。"""

    def __init__(self, main, db, vector_store, root: Path):
        self.main, self.db, self.vector_store = main, db, vector_store
        seeded = _seed_world(main, db, vector_store, root / "files")
        self.own: dict[str, int] = seeded["own"]
        self._victim_files: list[Path] = seeded["victim_files"]
        self._victim_file_bodies = [path.read_text(encoding="utf-8") for path in self._victim_files]
        self._victim_vectors = seeded["victim_vectors"]
        self._baseline = root / "baseline.sqlite3"
        self._copy_db(Path(db.DB_PATH), self._baseline)
        self.victim_fingerprint = self.fingerprint()
        assert self.victim_fingerprint["vectors"], "種子資料沒有寫進向量索引，隔離檢查會是空的"

    @staticmethod
    def _copy_db(source: Path, target: Path) -> None:
        src, dst = sqlite3.connect(source), sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()

    def restore(self) -> None:
        """把資料庫、受害者的上傳檔與向量還原成種子狀態。"""
        self._copy_db(self._baseline, Path(self.db.DB_PATH))
        for path, body in zip(self._victim_files, self._victim_file_bodies):
            if not path.exists():
                path.write_text(body, encoding="utf-8")
        if self._victim_vector_ids() != self.victim_fingerprint["vectors"]:
            self.vector_store.upsert_chunks(self._victim_vectors)

    def _victim_vector_ids(self) -> list[str]:
        result = self.vector_store.collection().get(where={"user_id": VICTIM["user"]}, include=[])
        return sorted(result["ids"])

    def fingerprint(self) -> dict[str, Any]:
        """受害者擁有的、或提到受害者 id／內容的每一列，加上檔案與向量。"""
        victim_ids = set(VICTIM.values())
        rows: list[str] = []
        with self.db.connect() as conn:
            tables = [
                r["name"] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
            for table in sorted(set(tables) - _TELEMETRY_TABLES):
                for row in conn.execute(f"SELECT * FROM {table}"):  # noqa: S608 - 表名來自 sqlite_master
                    values = tuple(row)
                    touches_victim = any(
                        (isinstance(value, int) and value in victim_ids)
                        or (isinstance(value, str) and MARKER in value)
                        for value in values
                    )
                    if touches_victim:
                        rows.append(f"{table}: {values!r}")
        return {
            "rows": sorted(rows),
            "files": [path.exists() for path in self._victim_files],
            "vectors": self._victim_vector_ids(),
        }


def _build_world(monkeypatch, root: Path):
    # inline worker 會在背景處理 ingest 佇列並持有連線；矩陣只需要路由層。
    monkeypatch.setenv("NOTEBOOKLM_INLINE_WORKER", "0")
    main, db = _fresh_app(monkeypatch, root)
    import app.vector_store as vector_store

    return main, db, vector_store


def _strings_in(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings_in(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings_in(item)]
    return []


def _install_llm_echo(main, monkeypatch) -> None:
    """把會連網的 LLM 入口換成「把拿到的輸入原樣吐回來」。

    沒有它，矩陣只看得到「內容直接出現在頁面上」的洩漏；`_followups`、會議紀錄、
    比較、翻譯這類路由是把內容**交給模型**，沒設定 LLM 時在更前面就返回了，
    擁有者檢查拿掉也不會變紅。吐回輸入之後，任何進到 prompt 的受害者內容都會
    出現在回應或存下來的資料列裡。`retrieve()` 本身、向量與關鍵字查詢都是真的，
    只換掉改寫、embedding 與 rerank 三個連網呼叫。
    """
    import app.llm as llm
    import app.retrieval as retrieval

    def echo(*inputs: Any) -> str:
        return " | ".join(text for text in _strings_in(inputs) if text) or "ECHO-NOTHING"

    async def starter_questions(excerpts, settings, **kwargs):
        return [echo(excerpts)]

    async def briefing(summaries, settings, **kwargs):
        return echo(summaries)

    async def compare(inputs, topic, settings, **kwargs):
        return echo(inputs, topic)

    async def answer(question, chunks, settings, **kwargs):
        return llm.AnswerResult(text=echo(chunks, kwargs.get("answer_policy"), kwargs.get("answer_notes")))

    async def answer_stream(question, chunks, settings, **kwargs):
        yield echo(chunks, kwargs.get("answer_policy"), kwargs.get("answer_notes"))

    async def followups(prior_question, answer_text, settings, source_context=None, **kwargs):
        return [echo(prior_question, answer_text, source_context)]

    async def minutes(chunks, settings, **kwargs):
        yield "result", echo(chunks)

    async def artifact(kind, summaries, settings, **kwargs):
        return echo(summaries)

    async def translate(summary, language, settings, **kwargs):
        return echo(summary)

    async def rewrite(question, history, settings, **kwargs):
        return [question]

    async def embed(texts, settings, **kwargs):
        return [local_embedding(text) for text in texts]

    async def rerank(question, candidates, settings, limit=6, **kwargs):
        return candidates[:limit]

    for name, stub in {
        "generate_starter_questions": starter_questions,
        "generate_briefing": briefing,
        "compare_sources": compare,
        "generate_answer_result": answer,
        "generate_answer_stream": answer_stream,
        "suggest_followup_questions": followups,
        "stream_meeting_minutes": minutes,
        "generate_artifact": artifact,
        "translate_summary": translate,
    }.items():
        monkeypatch.setattr(main, name, stub)  # 名稱改了會在這裡報錯，不會悄悄失效
    # 測試用的雜湊 embedding 分數偏低，會讓問答在「信心不足」就拒答、走不到生成；
    # 這裡驗的是授權不是檢索品質，所以把門檻關掉。
    monkeypatch.setattr(main, "active_low_confidence_threshold", lambda: 0.0)
    monkeypatch.setattr(retrieval, "rewrite_search_queries", rewrite)
    monkeypatch.setattr(retrieval, "embed_texts", embed)
    monkeypatch.setattr(retrieval, "rerank_chunks", rerank)


class _NoNetwork:
    """掃描期間頂替共用的 HTTP client：任何使用都立刻失敗，不會真的連出去。"""

    def __getattr__(self, name: str):
        raise AssertionError(f"授權矩陣裡有沒被替身接走的 LLM 連線（.{name}）")


@contextlib.contextmanager
def _no_network():
    """lifespan 剛裝好真的 HTTP client；掃描期間換掉，離開時還回去讓 lifespan 關。

    漏接的 LLM 呼叫會立刻出錯（對照組跟著變紅），而不是真的連出去。
    """
    import app.llm as llm

    real_client = llm.get_http_client()
    llm.set_http_client(_NoNetwork())
    try:
        yield
    finally:
        llm.set_http_client(real_client)


def _login_as(client: TestClient, username: str, password: str) -> None:
    response = client.post("/login", data={"username": username, "password": password}, follow_redirects=False)
    assert response.status_code == 303, f"{username} 登入失敗：{response.status_code}"


# --- 請求與回應 --------------------------------------------------------------


def _resolve(value: Any, ids: dict[str, int], constants: dict[str, str]) -> Any:
    if isinstance(value, list):
        return [_resolve(item, ids, constants) for item in value]
    if isinstance(value, str) and value.startswith("$"):
        name = value[1:]
        return str(ids[name]) if name in ids else constants[name]
    return value


def _send(client: TestClient, request_key: str, spec: dict[str, Any], ids: dict[str, int], constants: dict[str, str]):
    """送出一個請求，回傳可比對的 (狀態碼, 標頭, 內文)；伺服器端例外也算一種結果。"""
    method, template = _route_key(request_key).split(" ", 1)
    path_values = {name: str(ids[kind]) for name, kind in _PATH_PARAM_KINDS.items()}
    path_values["kind"] = _resolve(spec.get("kind", ""), ids, constants)
    path_values.update({name: str(MISSING["user"]) for name in ("target_id", "eval_set_id", "item_id", "run_id", "profile_id")})
    path = re.sub(r"\{(\w+)\}", lambda match: path_values[match.group(1)], template)
    kwargs: dict[str, Any] = {"follow_redirects": False}
    if "params" in spec:
        kwargs["params"] = {k: _resolve(v, ids, constants) for k, v in spec["params"].items()}
    if "data" in spec:
        kwargs["data"] = {k: _resolve(v, ids, constants) for k, v in spec["data"].items()}
    if "files" in spec:
        kwargs["files"] = spec["files"]
    if "headers" in spec:
        kwargs["headers"] = spec["headers"]
    try:
        response = client.request(method, path, **kwargs) if method == "GET" else client.post(path, **kwargs)
    except Exception as exc:  # 串流中途丟出的例外會穿過 TestClient
        return ("exception", {}, f"{type(exc).__name__}: {getattr(exc, 'status_code', '')} {exc}")
    headers = {k.lower(): v for k, v in response.headers.items()}
    return (response.status_code, headers, response.text)


def _normalized(result) -> tuple:
    status, headers, body = result
    scrub = lambda text: _ID_PATTERN.sub(r"<ID\1>", text)  # noqa: E731
    return (status, {k: scrub(v) for k, v in sorted(headers.items())}, scrub(body))


def _leaks(result) -> bool:
    _status, headers, body = result
    return MARKER in body or any(MARKER in value for value in headers.values())


def _describe(result) -> str:
    status, headers, body = result
    return f"status={status} location={headers.get('location', '')!r} body[:160]={body[:160]!r}"


def _has_child_ids(spec: dict[str, Any], request_key: str) -> bool:
    template = _route_key(request_key)
    in_path = any("{" + name + "}" in template for name, kind in _PATH_PARAM_KINDS.items() if kind != "nb")
    form = repr({"params": spec.get("params"), "data": spec.get("data")})
    in_body = any(f"'{placeholder}'" in form for placeholder in _CHILD_PLACEHOLDERS)
    return in_path or in_body


# --- 掃描（每類一個 app，結果快取在行程內）------------------------------------

_SWEEPS: dict[str, Any] = {}


def _sweep(name: str, tmp_path_factory, compute):
    """每一類掃描整個測試 session 只跑一次，結果是純資料（JSON）。

    pytest-xdist 下每個 worker 是獨立行程；各掃一次會讓全套測試多出十幾秒，所以
    結果寫進 workers 共用的暫存目錄，用檔案鎖確保只有第一個到的 worker 真的去掃
    （pytest-xdist 文件裡「session fixture 只執行一次」的做法）。沒有 xdist 時
    （`-n0`）只快取在行程內，不留檔案。
    """
    if name not in _SWEEPS:
        shared = None
        if os.environ.get("PYTEST_XDIST_WORKER"):
            shared = tmp_path_factory.getbasetemp().parent / f"authz_matrix_{name}.json"
        _SWEEPS[name] = _load_or_compute(name, tmp_path_factory, compute, shared)
    if "__error__" in _SWEEPS[name]:
        raise RuntimeError(f"授權矩陣的 {name} 掃描本身失敗：{_SWEEPS[name]['__error__']}")
    return _SWEEPS[name]


def _load_or_compute(name: str, tmp_path_factory, compute, shared: Path | None) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        try:
            with pytest.MonkeyPatch.context() as monkeypatch:
                return compute(monkeypatch, tmp_path_factory.mktemp(f"authz_{name}"))
        except Exception:  # 掃描本身壞掉：記下來，別讓每個案例各重跑一次
            return {"__error__": traceback.format_exc()}

    if shared is None:
        return run()
    with open(shared.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if shared.exists():
            return json.loads(shared.read_text(encoding="utf-8"))
        result = run()
        shared.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return result


def _notebook_sweep(monkeypatch, root: Path) -> dict[str, dict[str, list[str]]]:
    main, db, vector_store = _build_world(monkeypatch, root)
    results: dict[str, dict[str, list[str]]] = {}
    _install_llm_echo(main, monkeypatch)
    with TestClient(main.app) as outsider, _no_network():
        world = _World(main, db, vector_store, root)
        admin, owner = TestClient(main.app), TestClient(main.app)
        _login_as(outsider, "user", "user123")
        _login_as(admin, "admin", "admin123")
        _login_as(owner, "victim", VICTIM_PASSWORD)
        constants = {
            "tool_kind": next(iter(main.TOOL_MIN_INDEXED)),
            "artifact_kind": next(iter(main.ARTIFACT_PROMPTS)),
            "language": main.TRANSLATE_LANGUAGES[0],
            "rating": main.feedback_lib.RATINGS[0],
        }
        own_notebook_victim_children = {**VICTIM, "nb": world.own["nb"]}
        own_notebook_missing_children = {**MISSING, "nb": world.own["nb"]}

        def probe(client, request_key, spec, target_ids, missing_ids) -> tuple[list[str], Any]:
            """拿目標 id 打一次、拿不存在的 id 打一次，回報所有不符合隔離的地方。"""
            problems: list[str] = []
            world.restore()
            got = _send(client, request_key, spec, target_ids, constants)
            after = world.fingerprint()
            if after != world.victim_fingerprint:
                changed = sorted(set(after["rows"]) ^ set(world.victim_fingerprint["rows"]))
                problems.append(
                    "受害者的資料被動到了："
                    f"資料列差異={changed[:6]} 檔案={after['files']} 向量={after['vectors']}"
                )
            if _leaks(got):
                problems.append(f"回應裡出現受害者的內容：{_describe(got)}")
            world.restore()
            baseline = _send(client, request_key, spec, missing_ids, constants)
            if _normalized(got) != _normalized(baseline):
                problems.append(
                    "分得出「不是你的」與「不存在」："
                    f"別人的 id → {_describe(got)}；不存在的 id → {_describe(baseline)}"
                )
            return problems, got

        for request_key, spec in NOTEBOOK_REQUESTS.items():
            entry: dict[str, list[str]] = {}
            entry["foreign_user"], _ = probe(outsider, request_key, spec, VICTIM, MISSING)
            entry["foreign_admin"], _ = probe(admin, request_key, spec, VICTIM, MISSING)
            if _has_child_ids(spec, request_key):
                entry["foreign_child"], _ = probe(
                    outsider, request_key, spec, own_notebook_victim_children, own_notebook_missing_children
                )
            # 對照組：同一個請求由擁有者送出，必須走得進去。比較對象是擁有者自己
            # 拿不存在的 id 打的回應——拿外人的回應來比沒有意義，兩人的頁面光是
            # 導覽列上的帳號名稱就不同。
            world.restore()
            owner_missing = _send(owner, request_key, spec, MISSING, constants)
            world.restore()
            owner_result = _send(owner, request_key, spec, VICTIM, constants)
            control: list[str] = []
            if _normalized(owner_result) == _normalized(owner_missing):
                control.append(
                    "擁有者拿自己的 id 與拿不存在的 id 得到一樣的回應，請求在擁有者檢查之前就被擋下了："
                    f"{_describe(owner_result)}"
                )
            if owner_result[0] in ("exception", 404, 422) or (
                isinstance(owner_result[0], int) and owner_result[0] >= 500
            ):
                control.append(f"擁有者的請求沒有走進處理邏輯：{_describe(owner_result)}")
            if spec.get("shows") and not _leaks(owner_result):
                control.append(f"擁有者的回應裡看不到自己的內容，洩漏檢查等於沒檢查：{_describe(owner_result)}")
            entry["owner_control"] = control
            results[request_key] = entry

        # 列表型路由：外人與管理員的清單、搜尋結果裡不得出現受害者的東西。
        world.restore()
        listing: dict[str, list[str]] = {}
        for label, client in (("user", outsider), ("admin", admin)):
            for path, params in (("/notebooks", None), ("/search", {"q": MARKER})):
                response = client.get(path, params=params)
                found = [] if response.status_code == 200 and MARKER + "-" not in response.text else [
                    f"{label} 的 {path} 回應 status={response.status_code}，含受害者內容={MARKER + '-' in response.text}"
                ]
                listing[f"{label} GET {path}"] = found
        owner_listing = owner.get("/notebooks").text
        listing["owner_control"] = [] if f"{MARKER}-NB-TITLE" in owner_listing else ["擁有者自己的清單裡看不到自己的 notebook"]
        results["__listing__"] = listing
    return results


def _status_sweep(monkeypatch, root: Path) -> dict[str, dict[str, Any]]:
    """未登入、一般使用者、管理員各打一次每條路由，只記錄狀態碼與轉址目標。"""
    main, db, _vector_store = _build_world(monkeypatch, root)
    results: dict[str, dict[str, Any]] = {}
    with TestClient(main.app) as anonymous:
        baseline = root / "baseline.sqlite3"
        _World._copy_db(Path(db.DB_PATH), baseline)
        user, admin = TestClient(main.app), TestClient(main.app)
        _login_as(user, "user", "user123")
        _login_as(admin, "admin", "admin123")
        constants = {"kind": "faq"}
        for key, kind in ROUTES.items():
            if kind == PUBLIC:
                continue
            entry: dict[str, Any] = {}
            spec = {"kind": "$kind"}
            for label, client in (("anonymous", anonymous), ("user", user), ("admin", admin)):
                if label != "anonymous" and kind != ADMIN:
                    continue
                _World._copy_db(baseline, Path(db.DB_PATH))
                status, headers, body = _send(client, key, spec, MISSING, constants)
                entry[label] = (status, headers.get("location", ""), body[:200])
            results[key] = entry
    return results


@pytest.fixture
def notebook_matrix(tmp_path_factory):
    return _sweep("notebook", tmp_path_factory, _notebook_sweep)


@pytest.fixture
def status_matrix(tmp_path_factory):
    return _sweep("status", tmp_path_factory, _status_sweep)


def _params(keys):
    return [
        pytest.param(
            key,
            id=key,
            marks=[pytest.mark.xfail(strict=True, reason=f"已知缺口 {KNOWN_GAPS[key]}")] if key in KNOWN_GAPS else [],
        )
        for key in keys
    ]


_LOGIN_REQUIRED = [key for key, kind in ROUTES.items() if kind != PUBLIC]
_ADMIN_ROUTES = [key for key, kind in ROUTES.items() if kind == ADMIN]
_CHILD_REQUESTS = [key for key, spec in NOTEBOOK_REQUESTS.items() if _has_child_ids(spec, key)]


# --- 測試 --------------------------------------------------------------------


def test_every_route_is_classified(monkeypatch, tmp_path):
    """app 的路由表與分類表必須完全一致；類別還要符合路徑的命名規則。"""
    main, _db = _fresh_app(monkeypatch, tmp_path)
    actual = {f"{method} {path}" for method, path in iter_app_routes(main.app)}

    unclassified = sorted(actual - set(ROUTES))
    stale = sorted(set(ROUTES) - actual)
    assert not unclassified, f"這些路由還沒有在 ROUTES 分類（授權矩陣測不到它們）：{unclassified}"
    assert not stale, f"ROUTES 裡有 app 已經沒有的路由：{stale}"

    misfiled = []
    for key, kind in ROUTES.items():
        path = key.split(" ", 1)[1]
        if path.startswith(("/admin", "/settings")) and kind != ADMIN:
            misfiled.append(f"{key} 在管理路徑下卻不是 ADMIN")
        if "{notebook_id}" in path and kind != NOTEBOOK:
            misfiled.append(f"{key} 帶 notebook_id 卻不是 NOTEBOOK")
        if kind == NOTEBOOK and "{notebook_id}" not in path:
            misfiled.append(f"{key} 標成 NOTEBOOK 卻沒有 notebook_id")
    assert not misfiled, misfiled

    notebook_routes = {key for key, kind in ROUTES.items() if kind == NOTEBOOK}
    covered = {_route_key(key) for key in NOTEBOOK_REQUESTS}
    assert covered == notebook_routes, (
        f"NOTEBOOK 路由缺請求規格：{sorted(notebook_routes - covered)}；"
        f"多出來的規格：{sorted(covered - notebook_routes)}"
    )


def test_route_enumeration_sees_included_routers(monkeypatch, tmp_path):
    """列舉必須看得到 `include_router` 掛進來的模組，否則分類表會對著一張缺頁的路由表。"""
    main, _db = _fresh_app(monkeypatch, tmp_path)
    paths = {path for _method, path in iter_app_routes(main.app)}
    assert {"/admin/users", "/admin/evals", "/settings"} <= paths


@pytest.mark.parametrize("key", _params(_LOGIN_REQUIRED))
def test_anonymous_is_sent_to_login(status_matrix, key):
    status, location, _body = status_matrix[key]["anonymous"]
    assert (status, location) == (303, "/login")


@pytest.mark.parametrize("key", _params(_ADMIN_ROUTES))
def test_non_admin_is_refused_on_admin_route(status_matrix, key):
    status, _location, body = status_matrix[key]["user"]
    assert status == 403, f"一般使用者打 {key} 得到 {status}：{body!r}"
    # 對照組：同一個請求由管理員送出不是 403，所以上面的 403 來自管理員檢查，
    # 不是 CSRF 或其他前置檢查。
    admin_status, admin_location, admin_body = status_matrix[key]["admin"]
    assert admin_status != 403 and admin_location != "/login", (
        f"管理員打 {key} 也被擋（{admin_status} → {admin_location!r}）：{admin_body!r}"
    )


@pytest.mark.parametrize("key", _params(NOTEBOOK_REQUESTS))
def test_non_owner_cannot_tell_a_foreign_notebook_from_a_missing_one(notebook_matrix, key):
    """另一位一般使用者與管理員拿別人的 id 去打：被拒、不洩漏、不改動、分不出存不存在。"""
    entry = notebook_matrix[key]
    assert not entry["foreign_user"], entry["foreign_user"]
    assert not entry["foreign_admin"], entry["foreign_admin"]


@pytest.mark.parametrize("key", _params(_CHILD_REQUESTS))
def test_foreign_child_id_inside_own_notebook_is_treated_as_missing(notebook_matrix, key):
    """在自己的 notebook 底下塞別人的 source／conversation／message／note／hint id。"""
    assert not notebook_matrix[key]["foreign_child"], notebook_matrix[key]["foreign_child"]


@pytest.mark.parametrize("key", list(NOTEBOOK_REQUESTS))
def test_owner_gets_through_with_the_same_request(notebook_matrix, key):
    """對照組：沒有它，上面兩組測試在請求規格寫壞時也會是綠的。"""
    assert not notebook_matrix[key]["owner_control"], notebook_matrix[key]["owner_control"]


@pytest.mark.parametrize(
    "who", ["user GET /notebooks", "user GET /search", "admin GET /notebooks", "admin GET /search", "owner_control"]
)
def test_listings_show_only_own_data(notebook_matrix, who):
    assert not notebook_matrix["__listing__"][who], notebook_matrix["__listing__"][who]
