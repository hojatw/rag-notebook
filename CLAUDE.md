# CLAUDE.md

NotebookLM-style RAG proof of concept: FastAPI + Jinja2 + HTMX + Alpine.js, SQLite for metadata, Chroma for vectors, local filesystem for uploads. Single machine. Treat it as a **POC, not production** — keep changes scoped and behavior-preserving unless explicitly asked for a redesign.

## Docs

**@AGENTS.md** is the engineering rulebook (runtime, verification, persistence safety, conventions, security, git hygiene) — follow it; this file only adds Claude-specific orientation on top. AGENTS.md's "Context To Read First" holds the full **task-gated** doc map: load a `docs/*.md` only when your change touches its area, don't read the whole tree up front. Quick index of the gates: retrieval/chunking/ranking → `docs/RETRIEVAL.md`; schema → `docs/SCHEMA.md`; routes → `docs/ROUTES.md`; **login/sessions/SSO → `docs/AUTHENTICATION.md`** (operator-side: `docs/SSO_DEPLOYMENT.zh-TW.md`); setup/deploy/tuning → `docs/DEVELOPMENT.md`; **`VERSION`/CHANGELOG/CI → `docs/RELEASE.md`**; product/admin surfaces → `docs/ROADMAP.md`; XLSX/CSV ingestion → `docs/SPREADSHEET_INGESTION.md`; page/component UI → `docs/UI.md`; user-facing copy → `docs/I18N.md` (never hardcode strings); perf/quality backlogs → `docs/PERFORMANCE.md` / `docs/QUALITY.md`; **why a trade-off was made the way it was → `docs/DEPLOYMENT_CONTEXT.md`**; onboarding → `README.md`. `local/handover.md` (gitignored, when present) is cross-session work state — useful context, not a durable rule source; everything else under `local/` is untracked internal material (this repo is public), see `local/README.md`.

## Commands

```bash
./setup.sh                                                        # build/refresh .venv (Python 3.12, matches Docker)
NOTEBOOKLM_ALLOW_INSECURE_DEV_SECRET=1 .venv/bin/uvicorn app.main:app --reload --port 8000
.venv/bin/pytest                                                  # full test suite（預設 -n auto 並行，見 pytest.ini）
.venv/bin/pytest -n0 -s tests/test_ui_auth.py::test_name           # 單一測試除錯：關掉並行才看得到輸出
.venv/bin/python -m py_compile app/*.py tests/*.py
.venv/bin/python -m tests.eval_retrieval                          # retrieval eval (embedding model required; chat/key optional)
```

## Architecture map

- `app/main.py` — core routes (notebooks, sources, chat, notes, tools, account), auth + shared web helpers (`render`, `require_login`/`require_admin`, `record_audit_event`, CSRF middleware, `templates`), lifespan, logging; SQLite-backed briefing concurrency lock; optional inline ingest worker (`NOTEBOOKLM_INLINE_WORKER`). Mounts the route modules below via `app.include_router(...)` at the bottom of the file (after the shared helpers are defined, since those modules import them back from `main` — `app.main` is the package's import root and the only safe entry point).
- `app/retrieval.py` — the retrieval engine extracted from `main`: query rewrite → hybrid (vector + keyword) search → diversify → rerank (`retrieve`), candidate fetch/merge, keyword scoring/tokenization, `citation_payload`, plus the runtime-safe retrieval-parameter machinery (`ACTIVE_RETRIEVAL_PARAMS` state, `resolve/active/set_active_retrieval_params`, profile param coerce/display helpers). `main` re-exports several of these for back-compat. Read `docs/RETRIEVAL.md` first.
- `app/domain_policy.py` — E2 notebook domain-hint and answer-policy validation, owner-scoped CRUD helpers, query-time matching/expansion, immutable Eval snapshots, canonical validation, and content-free export/audit summaries. Hints and policy are untrusted guidance, never source evidence.
- `app/evals.py` — Admin Eval Workbench (E1) `APIRouter`: retrieval-profile management and eval set/item/run/compare endpoints (`/admin/evals/*`) plus their helpers (`run_eval_job`, metrics, export payloads).
- `app/admin.py` — Admin console `APIRouter`: vector-index management (`/admin/index*`), audit log (`/admin/audit`), user administration (`/admin/users*`).
- `app/settings.py` — Admin settings `APIRouter`: the `/settings` page, connection diagnostics (`/settings/test-chat`, `/settings/test-embedding`), saving the chat + embedding connections, and the 檔案處理 tab (`/settings/ingest*`: extraction timeout + memory cap overrides).
- `app/system_settings.py` — admin overrides of operational tunables (`system_settings` table), read **at the point of use** by every process (web and standalone worker), so changes apply without a restart. Whitelisted keys only (`SETTINGS` registry with ranges); precedence admin override > `config.toml`/env > default. Also `recent_extract_stats` for the 檔案處理 tab.
- `app/config.py` — centralized tunables (retrieval weights, top-k, chunking, spreadsheet caps/packing, diagnostics thresholds, retry, queue, TTLs). Defaults ← `config.toml` ← `NOTEBOOKLM_<GROUP>_<FIELD>` env. Constants in other modules now read from `config`; **keep dataclass defaults equal to current behavior** (guarded by `tests/test_config.py`).
- `app/db.py` — SQLite schema + idempotent migrations (`_ensure_column`); `load_llm_settings()` decrypts the API key — **always go through it**, never `SELECT` the key directly. Schema reference: `docs/SCHEMA.md` (**keep it in sync on any schema change**).
- `app/ingest.py` — text extraction (PDF, DOCX, HTML, subtitles, **PPTX** slide/table/notes sections, **XLSX/CSV** row-shaped chunks), chunking, vector upsert, per-source summary (best-effort after indexing), and the A6a ingestion diagnostics (`ExtractionResult` → `collect_ingest_diagnostics` → `sources.diagnostics_json`). **A new extractor must return its own `ExtractionResult.extractor`/`notes` rather than failing silently.** `process_source` extracts through `run_extraction`, which runs `extract_sections` in a killable child (`app/extract_child.py`) under a timeout and memory cap. Anything an extractor needs must therefore come from the file, `config` or the environment; a monkeypatch in the parent never reaches the child (tests swap the command via `_extract_child_argv`).
- `app/cjk_variants.py` — maps look-alike Han characters (Kangxi radicals, radicals supplement, compatibility ideographs) to standard ones, applied in `extract_sections` and to the question in `retrieve()`. **Not** full NFKC on purpose: that would turn `m²` into `m2` (`docs/QUALITY.md` `Q1-12`).
- `app/heading_detect.py` — A12 heading-structure detection: bookmarks/heading styles, else consecutive body numbering corroborated by the TOC or sub-sections, else `none`; each layer fails independently and every heading carries its section/line position. Prefer `none` over a guess when changing a rule. Only author-declared headings (`outline`) may label sections, and only via `StructureResult.usable_headings`; `toc_page` / `numbering` are guesses for diagnostics. Called from `extract_sections` for PDF/DOCX/HTML; feeds **only** `details.structure` in the A6a diagnostics — never sections, chunks or citations (that is Phase 2).
- `app/extract_child.py` — the extraction child entry point (`python -m app.extract_child`): applies `RLIMIT_CPU`/`RLIMIT_DATA` and `oom_score_adj`, runs `extract_sections`, writes one JSON result (or the extractor's `str(exc)`) plus its own `VmHWM` peak. Isolation bounds time and memory; it is not a sandbox. See `docs/SECURITY.md`.
- `app/jobs.py` — DB-backed ingest queue (`ingest_jobs` table): `enqueue_source`, atomic `claim_next_job`, retry/visibility-timeout. The single swap-point if ingest ever moves to Redis/RQ.
- `app/worker.py` — ingest worker loop; runs standalone (`python -m app.worker`) or inline in the web lifespan.
- `app/logging_setup.py` — console + rotating-file logging for the web app and the standalone worker (O2). No side effects on import. One writer per file: each worker's file is named by `NOTEBOOKLM_WORKER_ID` and locked while it runs. See `docs/DEVELOPMENT.md` → *Logging*.
- `app/worker_health.py` — loopback-only liveness server + probe CLI for the standalone worker (`python -m app.worker_health`); checks the event loop only, deliberately imports no ingest/Chroma/SQLite code.
- `app/llm.py` — LLM/embedding HTTP, query rewrite, rerank, grounded answer generation, starter questions, briefing, and tools. Providers: `openai_compatible` and `azure_openai` only (Ollama/vLLM/TEI go through the OpenAI-compatible `/v1` path). Chat and embedding are **independent connections** (own provider/base-url/key/api-version) resolved via `chat_settings()` / `embedding_settings()`; API key is optional (blank → no auth header). `build_chat_request` sends `temperature` by default and omits it only when the probe found it unsupported, and picks `max_tokens` vs `max_completion_tokens` from the **probed** capability (`chat_sampling_support`), never from the model name; output caps come from `[max_tokens]` keyed by `call_type`. E2 answer policy/notes stay in bounded user-role JSON, and answer streaming buffers/classifies the structural abstain marker before emitting or persisting text.
- `app/vector_store.py` — Chroma persistent client, diff/full sync, `index_status`, `clear_all_vectors`, `reset_collection` (the only thing that releases a locked dimension).
- `app/index_migration.py` — O0 embedding-dimension migration: classifies each source by the dimension of its existing vectors (reusable / recoverable / needs re-embedding / unaffected), drives the `/admin/index` migration flow, and owns the `vector_index_state` generation + lock that pauses the ingest queue mid-swap. Read `docs/archive/O0_DIMENSION_RESET_PLAN.md` before touching it.
- `app/governance.py` — AI usage/safety telemetry: usage normalization (`llm_usage_events`) and the sanitized safety-event recorders (`ai_safety_events`). Metadata is deliberately compact — never copy prompts, outputs, or keys into it.
- `app/i18n.py` — the UI message catalog (`t()` / `window.I18N`). New or changed user-facing copy routes through here; `docs/I18N.md` records the remaining legacy inline zh-TW exceptions.
- `app/conformance.py` — the chat-model behaviour check behind `/settings` → 檢查模型行為 (`docs/QUALITY.md` `Q0-7`): fixed invented questions sent through the live prompt builders and parsers in `llm.py`, judged into counts and codes, plus the rules for when a stored result is stale. Display only — nothing gates on it. **Never put a question or reply in its result.** Its `conformance_*` output caps must equal the live calls they stand for.
- `app/version.py` — build identity (`VERSION` file + git sha) shown in the footer, `app_started`, and `/healthz`.
- `app/security.py` — password hashing, signed session cookies, Fernet API-key encryption (KDF over `NOTEBOOKLM_SECRET`).
- `app/templates/` — Jinja; HTMX partials are `_*.html`. `app/static/` — `style.css` + `app.js`; self-hosted vendor JS in `app/static/vendor/`.
- `tests/` — pytest suites + retrieval eval harness (`eval_retrieval.py`, `eval_questions.json`). The route-level UI suites are split by product surface: `test_ui_auth.py` (登入／工作階段／SSO), `test_ui_notebook.py` (notebook／來源／上傳), `test_ui_chat.py` (問答), `test_ui_studio.py` (Studio 工具與產出架), `test_ui_admin.py` (Eval Workbench／索引／設定), `test_ui_feedback.py` (E3a 回饋), `test_ui_shell.py` (外框／錯誤頁／主題). 共用固件在 `tests/ui_helpers.py` (`TestClient`, `_fresh_app`, `_login`, …) — 新的 UI 測試從那裡 import，不要再自己刻一份 app 重建流程。

## Frontend model

Server-rendered Jinja with progressive enhancement via HTMX + Alpine — **no build step, no npm, no CDN** (vendor JS is self-hosted). HTMX partials live in `app/templates/_*.html`. Cross-fragment live updates are driven by custom `HX-Trigger` events broadcast from source-row polling:

- `source-status-changed` — every status change; the left source rows listen (fast row sync).
- `indexed-sources-changed` — only on `indexed`/`failed`; the Studio briefing strip + tools launcher (`_studio_tools.html`) and the center chat empty-state (which hosts the starter questions) listen, so they don't re-render on every 2s processing tick.

When adding a fragment that depends on indexed-source availability, listen for `indexed-sources-changed`, not the per-tick event.

**Whatever queues ingestion must also set `sources.status` to a queued value in the same request.** `_source_item.html` only carries its polling attributes while the status is `uploaded`/`processing`, so a row left at `indexed` re-renders with no polling at all and the page goes stale until a manual reload — silently, since nothing errors. `enqueue_source()` writes only to `ingest_jobs`; the *route* owns the status update (see both the upload and reindex handlers in `app/main.py`).

## Guardrails (full list in AGENTS.md)

- Never modify or commit `data/` or `logs/` (user state); keep `.env` and real secrets uncommitted. Changing `NOTEBOOKLM_SECRET` invalidates encrypted API keys.
- Preserve per-user / per-notebook authorization checks on every route that reads or mutates notebook data.
- Keep password hashing and API-key encryption centralized in `app/security.py`.
- Keep CSRF protection, streaming responses, LLM retry/backoff, and worker-backed ingest working when touching forms, HTMX requests, chat streaming, provider HTTP, or ingest flow. CSRF (incl. multipart) and the streaming abstain-marker invariants → `docs/SECURITY.md`; retry/backoff, streaming, and the ingest queue → `docs/PERFORMANCE.md`.

## Verifying in the browser

The Claude Code preview sandbox has **no outbound network**, so embedding/upload/indexing fail there with `[Errno 8] nodename nor servname provided` (DNS). Pure client-side checks (emoji picker, HTMX swaps) work fine in preview, but to exercise anything that calls the LLM/embedding endpoint, run a real uvicorn server with network egress instead of the sandboxed preview.
