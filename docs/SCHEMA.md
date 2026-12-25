# Database schema

SQLite database at `data/app.sqlite3` (metadata; vectors also live in Chroma under `data/chroma/`, uploads under `data/uploads/`).

> **Source of truth is [`app/db.py`](../app/db.py)** — `init_db()` holds the `CREATE TABLE` statements and the `_ensure_column(...)` migrations below them (columns added after a table's original definition). This document is a hand-maintained reference; **keep it in sync whenever you change the schema in `app/db.py`** (see AGENTS.md).
>
> Regenerate the effective DDL from a live DB any time:
> ```bash
> sqlite3 data/app.sqlite3 ".schema"
> ```

## Conventions

- **Primary keys** are `INTEGER PRIMARY KEY AUTOINCREMENT` unless noted.
- **Timestamps** are `TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP` (SQLite ISO-8601 strings, UTC).
- **Foreign keys** use `ON DELETE CASCADE` (a deleted parent removes its children) unless noted. `PRAGMA foreign_keys = ON` is set per connection in `connect()`.
- **Migrations** are idempotent: base tables via `CREATE TABLE IF NOT EXISTS`, later columns via `_ensure_column()` (a guarded `ALTER TABLE ADD COLUMN`, safe under concurrent startup — see the app/worker race fix). There is no migration-version table; the column set *is* the version.
- **Every column with a `DEFAULT` is also `NOT NULL`** in the DDL, even where a table below abbreviates it as `TEXT DEFAULT ''` — no defaulted column is nullable. Columns without a default are nullable unless `NOT NULL` is written out.
- WAL mode + tuning pragmas (`synchronous=NORMAL`, `cache_size`, `mmap_size`) are set in `connect()`.

## Value contracts (what the untyped fields are allowed to contain)

The column list below stops at `diagnostics_json TEXT`. What is *inside* those
blobs — and which values a status column may hold — is a contract between a
writer and a reader that usually live in **different modules**, with nothing in
the type system holding them together. Every drift bug found so far has been
here, and each stayed invisible because both sides' tests fabricated their own
version of the value (see AGENTS.md → *Writing tests that actually hold*).

When you add or change one of these, update this table and cover it with a test
that drives the **real producer** rather than hand-writing the value.

| Field | Written by | Read by | Allowed values | Contract test (drives the real producer) |
|---|---|---|---|---|
| `answer_feedback.rating` | `main.submit_answer_feedback` | `admin.admin_feedback`, `_feedback.html` | `usable` · `partial` · `unusable` — the single source is `RATINGS` in `app/feedback.py`; both sides import it rather than spelling the strings | `test_answer_feedback_submit_then_change_keeps_one_row` |
| `answer_feedback.reasons_json` | `main.submit_answer_feedback` | `admin.admin_feedback` (exact match via `json_each`) | JSON array of `retrieval` · `generation` · `citation` · `grounding` · `over_abstain` · `non_quality` · `other`, unknown values dropped on write (`REASONS` in `app/feedback.py`) | `test_answer_feedback_rejects_unknown_rating_and_drops_unknown_reasons` |
| `answer_feedback.context_json` | `feedback.freeze_context` | `admin_feedback.html` | `retrieval_params` (frozen copy of the active profile params), `chat_model`, `outcome`, `domain_hints_enabled`, `answer_policy_enabled`, `retrieved_chunks`, `top_score` — identifiers, flags and numbers only, never question/answer/snippet text | `test_answer_feedback_freezes_the_retrieval_configuration` |
| `sources.status` | `main` upload + reindex (`uploaded`); `ingest.process_source`; `index_migration` | `_source_item.html` **polling gate**, `source_status_labels`, retrieval filters, `index_migration` | `uploaded` · `processing` · `indexed` · `failed` · `stale_embedding` | `test_reindex_marks_the_source_queued_so_its_row_keeps_polling` |
| `llm_settings.diagnostics_json` → `chat.status`, `embedding.status` | `llm.probe_*_diagnostics` → `settings.store_llm_diagnostic` | `_settings_diag_*.html`, `index_migration.target_dimension_from_diagnostics` **(migration gate)** | `succeeded` · `failed` — use `llm.DIAGNOSTIC_STATUS_*`, never a literal | `test_probe_output_actually_opens_the_migration_gate` |
| …`chat.capabilities.sampling_params.status` / `max_tokens_field.field` / `reasoning_effort.status` + `supported_values` | `llm._probe_sampling_params` | `_settings_diag_chat.html`, **and `chat_sampling_support` → `build_chat_request` on every LLM call** | status: `succeeded` · `failed` · `not_tested` · `skipped`; field: `max_tokens` \| `max_completion_tokens`; effort values: `none` · `minimal` · `low` · `medium` · `high` · `xhigh` · `max`. Auto always probes `low`/`medium`; fixed mode also probes only its selected value. Runtime accepts effort only when its status succeeded, the exact value was positively probed, and `chat.settings_fingerprint` still matches `llm.chat_settings_fingerprint` — the **chat connection alone** | `test_settings_fixed_reasoning_effort_round_trips_real_probe_contract` |
| …`embedding.max_input_tokens` / `window_status` / `window_bound` | `llm.probe_embedding_window` → `settings.compact_diagnostic_result` → `store_llm_diagnostic` | `_settings_diag_embedding.html`, **and `llm.embedding_window_budget` → `embed_texts` on every query and every ingest batch** | positive int tokens, or `null` when unmeasured; `window_status` uses `llm.DIAGNOSTIC_STATUS_*`; `window_bound` is `exact` (read out of the endpoint's rejection) \| `at_least` (the oversized probe was accepted). Runtime applies it only while `embedding.settings_fingerprint` matches `llm.embedding_settings_fingerprint` — the **embedding connection alone**, resolved through `embedding_settings`, so a chat-side change never discards it — otherwise it falls back to `[diagnostics].embedding_token_budget` | `test_the_probed_embedding_window_survives_storage_and_reaches_the_runtime` |
| …`chat.capabilities.context_window.status` + `max_input_tokens` + `bound` | `llm._probe_chat_window` → `settings.compact_diagnostic_capabilities` | `_settings_diag_chat.html`, **and `chat_window_budget` → `fit_rewrite_inputs` + the `build_chat_request` backstop** | status: `succeeded` · `inconclusive` · `not_tested`; bound: `exact` (read out of the rejection) \| `at_least` (the probe was accepted). **Only `exact` becomes a budget** — a floor bounds nothing useful for a chat prompt, which can legitimately exceed the probe. 0 (unknown) leaves every guard off, so an unprobed deployment behaves exactly as before | `test_only_an_exact_measurement_becomes_a_budget`, `test_a_probed_chat_window_survives_storage_and_becomes_the_budget` (drives the real probe through storage) |
| `llm_settings.diagnostics_json` → `chat_by_connection` | `settings.store_llm_diagnostic` | `llm.chat_diagnostic_for`, the only reader; `chat_window_budget`, `structured_output_shape`, `chat_sampling_support` and `_settings_diag_chat.html` all go through it | Object keyed by `llm.chat_settings_fingerprint`; each value has the same shape as `chat`, so every `chat.…` row in this table describes both. Key order is test order, oldest first; at most `settings.CHAT_DIAGNOSTICS_KEPT` (5) entries, and the saved connection is never evicted. `chat` is still written with the latest test of **any** connection, saved or not: it is what an older version reads after a rollback, and the only place results from before this key existed live, so the reader checks it first and the writer carries it over. Never read `chat` directly at runtime — it may belong to another host | `test_switching_back_to_a_tested_host_keeps_its_capabilities`, `test_testing_an_unsaved_host_leaves_the_active_connection_alone`, `test_a_result_stored_by_the_previous_version_is_read_and_carried_over`, `test_only_recent_connections_are_kept_but_the_active_one_is_never_dropped` (all drive the real probe through storage) |
| `llm_settings.diagnostics_json` → `conformance_by_connection` | `conformance.run_conformance_check` → `settings.store_conformance_result` | `conformance.conformance_for`, the only reader → `_settings_conformance.html` and the reminder after a save. **Display only: nothing at runtime gates on it** | Object keyed by `llm.chat_settings_fingerprint`, oldest check first, evicted like `chat_by_connection` (5 kept, never the saved one). Kept apart from it because a connection test replaces that entry whole. Value: `checked_at`, `model`, `version` (hash of every message the check sends plus `CRITERIA_REVISION`), `excerpt_format`, `structured_output`, `latency_ms`, `calls`, `prompt_tokens`, `completion_tokens`, `tokens_estimated`, and `checks` → `rewrite` · `rerank` · `citation` · `abstain`, each with `total`, `passed`, `inconclusive`, `codes` (`conformance.FAILURE_CODES` / `INCONCLUSIVE_CODES` → count), optional `error_class`, and for `rerank` `scored` + `candidates`. A result whose `version`, `excerpt_format` or `structured_output` differs from now reads as stale. `last_attempt` (`checked_at`, `error_class`) appears when a later run got no verdict at all and the earlier result was kept. Never holds a question, an excerpt or a reply | `test_a_real_check_survives_storage_and_is_shown_per_behaviour`, `test_retesting_the_connection_keeps_the_behaviour_result`, `test_an_unreachable_host_keeps_the_previous_result_and_says_so`, `test_no_question_or_reply_reaches_storage_audit_or_logs` (all drive the real check) |
| `messages.metadata_json` → `cite_state` | `main._answer_citations` via `governance.citation_state`, on both the streaming and non-streaming path | `_messages.html` and `main.export_conversation` (both through `CITE_UNUSABLE_STATES`) | `valid` · `none` (no `[N]`) · `out_of_range` (only numbers the prompt never had). Absent on refusals, errors, and messages saved before 2026-12-25. For `none` and `out_of_range`, `citations_json` holds **every excerpt the prompt carried, not citations**, so anything that presents `citations_json` as sources must read this first. A code only, never text | `test_answer_without_a_usable_citation_says_so`, `test_conversation_export_labels_uncited_excerpts_like_the_page` |
| …`chat.capabilities.structured_output.status` + `shape` | `llm._probe_structured_output` → `settings.compact_diagnostic_capabilities` | `_settings_diag_chat.html`, **and `structured_output_shape` → `build_chat_request` on every JSON-returning call**, plus `llm.capability_snapshot` | status: `succeeded` · `failed` · `not_tested`; shape: `response_format` \| `guided_json` \| `''`. `succeeded` requires the endpoint to both accept the request **and** return parseable JSON — an endpoint that accepts it and answers prose is `failed`, because acceptance is not a guarantee. Runtime constrains output only when status succeeded, the shape is one it sends, `chat.settings_fingerprint` matches (chat connection alone), **and** `llm_settings.structured_output_enabled` is on | `test_an_endpoint_that_ignores_the_constraint_is_not_recorded_as_supporting_it`, `test_structured_output_fails_closed`, `test_a_probed_structured_output_shape_can_be_enabled_and_reaches_the_request` (drives the real probe through storage) |
| `eval_runs.llm_snapshot_json` | `llm.capability_snapshot` → `evals` run creation | `admin_eval_compare.html` via `evals.LLM_SNAPSHOT_LABELS` | `chat_model`, `embedding_model`, `structured_output`, `answer_excerpt_format`, `judge_excerpt_format` (`plain` · `tagged`; a run recorded before W2 lacks them and is read as `plain` via `evals.LLM_SNAPSHOT_DEFAULTS`), `temperature_sent`, `max_tokens_field`, `reasoning_effort_mode`, `embedding_window_tokens` — model names and capability verdicts only; never keys, base URLs or prompts. `{}` on runs created before the column existed, which the compare view names rather than rendering as "nothing differed" | `test_an_eval_run_records_the_llm_settings_it_ran_under` |
| …`chat.capabilities.image_understanding.status` + `semantic_match` | `llm._probe_image_understanding` | `_settings_diag_chat.html`; future A9 capability gate | `succeeded` only for an accepted request, valid constrained JSON, and exact semantic match; `inconclusive` for an accepted request that does not prove the expected image semantics; `failed` for endpoint/request failure; `not_tested` · `skipped` otherwise. Only `succeeded` may enable image-dependent work | `test_settings_chat_probe_detects_json_stream_and_usage`, `test_image_probe_reports_accepted_semantic_mismatch_as_inconclusive` |
| `ingest_jobs.status` | `jobs.enqueue_source` / `claim_next_job` / `mark_done` / `requeue_or_fail` | `jobs.claim_next_job` (visibility timeout) | `queued` · `running` · `done` · `failed` | `tests/test_jobs.py` (same module writes and reads) |
| `eval_runs.status` | `evals.run_eval_job` | `evals` listing + compare (compare rejects non-`succeeded`) | `running` · `succeeded` · `failed` | `test_admin_eval_set_runner_records_results` |
| `llm_usage_events.status` | `governance.record_llm_usage_event` | `/admin` usage views, cost reporting | `succeeded` · `failed` | `tests/test_governance.py` |
| `eval_runs.domain_config_snapshot_json` | `domain_policy` snapshot builder | `domain_policy` validation — rejects the whole snapshot on mismatch | must carry `schema_version == SNAPSHOT_SCHEMA_VERSION` and `prompt_version == PROMPT_VERSION`; bump both together | `tests/test_domain_policy_evals.py` (snapshot rejection) |
| `sources.diagnostics_json` | `ingest.collect_ingest_diagnostics` | source preview drawer (A6a) | `extractor`, `notes`, `warnings` — a new extractor must fill its own | `test_failed_source_row_is_openable_and_flags_warnings` |
| …`safety` (`detector_version`, `chunks_scanned`, `chunks_flagged`, `chunks_warned`, `rules`) and the `instruction_like_text` warning | `governance.scan_source_chunks`, via `ingest._scan_source_for_injection` | source row `!` and preview drawer warning (`diag.warn_instruction_like_text`); `ai_safety_events` (`source_ingest_scan`) | Content-free counts keyed by rule id. `chunks_flagged` counts every prompt-injection rule, including the document-only `source_*` rules; the warning (and `chunks_warned`) only the rules in `governance.SOURCE_SCAN_WARNING_RULES`. Use `governance.SOURCE_SCAN_WARNING_CODE`, never the literal | `test_ingest_flags_instruction_like_text_on_the_row_and_in_the_drawer` |
| …`details.structure` (`tier`, `headings`, `levels`, `toc_pages`) | `heading_detect.detect_structure(...).summary()`, called from `ingest.extract_sections` for PDF / DOCX / HTML | source preview drawer (`_source_preview.html`, A12 Phase 1); Phase 2 / `Q1-7` index-time gating later | `tier`: `outline` · `toc_page` · `numbering` · `none` — use `heading_detect.TIER_*` in Python. `toc_page` and `numbering` are guesses: only `outline` may gate or label sections (in Python read `StructureResult.usable_headings`, never `detected_headings`). Content-free: counts and page numbers only, never heading text. Absent for other formats | `test_structure_round_trips_into_ingest_diagnostics`, `test_source_preview_shows_detected_heading_structure`, `test_source_preview_marks_guessed_heading_structure` |
| …`details.hidden_text` (channel → character count) and the `docx_hidden_text` / `html_hidden_text` warnings (`chars`) | `ingest.extract_sections` (`_extract_docx_with_hidden`, `_extract_html_with_hidden`, `_extract_pptx`) | source preview drawer (`_source_preview.html`: `diag.hidden_channel_<key>`, `diag.warn_<code>`); source row `!` | Keys are `ingest.HIDDEN_TEXT_CHANNELS` (`docx_vanish`, `html_visibility_hidden`, `html_attribute_text`, `html_meta_description`, `pptx_notes`, `pptx_hidden_slides`) — use the `HIDDEN_*` constants in Python. Only non-zero channels are present; the key is absent when there are none. Content-free: counts only. W5, see `SECURITY.md` → *Hidden-text channels* | `tests/test_hidden_text.py`, `test_source_preview_shows_hidden_text_channels` |
| …`details.cjk_variants_normalized` (character count; absent when 0) | `ingest.extract_sections` via `cjk_variants.normalize_cjk_variants`, all formats | source preview drawer (`_source_preview.html`) | integer > 0 | `test_source_preview_shows_standardised_variant_count` |
| …`failed_reason` (+ `extract_duration_s`, `extract_peak_rss_mb`) | `ingest.process_source` from `ingest.ExtractionFailed.reason`; peak RSS from the child's `runtime.peak_rss_mb` | operators via the stored row and the `extract_child_finished` log line (the worker's log: `docker compose logs worker` under Compose, `logs/app.log` with the inline worker); `system_settings.recent_extract_stats` (檔案處理 tab); the user-facing text is `sources.error` | `extract_timeout` · `extract_crashed` · `extract_memory` — use `ingest.EXTRACT_FAILED_*`, never a literal. Absent unless the isolated extraction child timed out, died or hit the memory cap | `test_hung_parser_fails_the_source_and_the_child_is_killed`, `test_crashing_child_fails_the_source_with_crash_reason` |
| `ingest._extract_isolated` ← `app.extract_child` result file | `extract_child.main` (`dataclasses.asdict(ExtractionResult)` or `error_type`/`error`) | `ingest._extract_isolated` | `ok` · `result` · `error` — `error` is the extractor's `str(exc)`, re-raised unchanged because it becomes `sources.error` | `test_isolated_result_equals_in_process_result`, `test_extractor_error_message_survives_the_process_boundary` |

Two rules that follow from the table:

1. **A status column that gates rendering is part of the UI contract.** `sources.status`
   decides whether a row polls at all, so any code path that queues work must set
   it in the same request — a row left at `indexed` re-renders with no polling and
   the page silently goes stale.
2. **Prefer a shared constant to a repeated literal.** `DIAGNOSTIC_STATUS_SUCCEEDED`
   exists because a reader once compared against `"ok"`, which no writer ever
   produced, and the migration flow was unreachable for it.

## Relationships

```
users ─┬─< notebooks ─┬─< sources ─┬─< chunks
       │              │            └─1 ingest_jobs   (UNIQUE source_id)
       │              ├─< conversations ─< messages ─< notes  (notes.source_message_id, SET NULL)
       │              ├─< notes
       │              ├─1 notebook_domain_config       (PK notebook_id)
       │              ├─< notebook_domain_hints
       │              └─1 briefing_locks               (PK notebook_id)
       ├─< sources / chunks / conversations / messages / notes   (user_id on every row, per-user scoping)
       └─< external_identities
llm_settings : single row (id = 1), global
vector_index_state : single row (id = 1), global
system_settings : global key/value admin overrides (updated_by → users, SET NULL)
login_rate_limits : global table of opaque per-account throttle buckets (no user/content FK)
login_verification_leases : short cross-process PBKDF2 admission leases (no user/content FK)

eval_sets ─< eval_items
          └─< eval_runs ─< eval_results
retrieval_profiles ─< eval_runs
users ─< audit_events (actor_user_id SET NULL)
users/notebooks/conversations/messages/sources/eval_* ─< llm_usage_events (all SET NULL)
users/notebooks/conversations/messages/sources/eval_* ─< ai_safety_events (all SET NULL)
```

Every user-owned table carries `user_id` so authorization is enforced per-row at the route layer (defence in depth alongside the notebook FK).

---

## `users`
Login accounts.

**Seeding depends on the environment** (`_seed_default_users` in `app/db.py`). With
demo seeding enabled — `NOTEBOOKLM_SEED_DEMO_USERS=1`, or by default when running
on the insecure dev secret — both `admin` and `user` are created with their
advertised passwords. Otherwise **only `admin`** is created, carrying
`must_change_password = 1`; `user` is not seeded at all, so deleting it survives a
restart. `init_db()` runs on every start of both the web app and the worker, which
is why that distinction matters.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `username` | TEXT NOT NULL **UNIQUE** | |
| `password_hash` | TEXT NOT NULL | PBKDF2-SHA256 via `app/security.py` |
| `is_admin` | INTEGER NOT NULL DEFAULT 0 | 1 = admin (can access `/settings`, `/admin/*`) |
| `theme` | TEXT NOT NULL DEFAULT `'system'` | U11 colour theme: `system` \| `light` \| `dark`. Allowlist enforced at the route layer (`THEME_CHOICES` in `app/main.py`), not by a CHECK constraint. Rendered as `<html data-theme>`; `system` is resolved client-side against `prefers-color-scheme` |
| `must_change_password` | INTEGER NOT NULL DEFAULT 0 | SEC-1. 1 = this account may reach only `/account`, `POST /account/password`, and `/logout` until it sets a new password (gate lives in `require_login`, so it covers the admin routers too). Set on the bootstrap `admin` seeded outside local development, and back-filled by `_flag_default_passwords` onto any account whose password still verifies against its seeded default — that back-fill is what neutralises databases created before this column existed. Only the two seeded usernames are examined (this is not a weak-password sweep), and **SSO-linked accounts are skipped**: `POST /account/password` refuses external identities, so flagging one would leave it with no way out. That case is logged instead. Cleared by a successful `POST /account/password`, which also writes a `bootstrap_password_changed` audit event |
| `password_version` | INTEGER NOT NULL DEFAULT 1 | SEC-3. Incremented on **every** password change: self-service, SEC-1's forced bootstrap change, and admin reset. Session cookies embed the version they were issued under (`sign_user_id`) and `current_user` compares it against this column, so a bump invalidates every session for that account. The self-service paths re-issue the actor's cookie afterwards, so changing your own password signs out your *other* devices, not the one you are using; an admin reset re-issues nothing, so the target is signed out everywhere. This is what makes revocation work without a server-side session table |
| `created_at` | TEXT | |

## `login_rate_limits`

Cross-process per-account failed-login buckets for SEC-4. The table is globally
shared so all web workers observe the same counters and state survives a process
restart. It stores no raw username, password, IP address, or forwarded header.
`bucket_hash` is an HMAC-SHA256 identifier scoped by `NOTEBOOKLM_SECRET`.

| Column | Type | Notes |
|---|---|---|
| `bucket_type` | TEXT NOT NULL | `account`; retained as part of the composite key |
| `bucket_hash` | TEXT NOT NULL | opaque HMAC bucket identifier; never a raw username |
| `failure_count` | INTEGER NOT NULL DEFAULT 0 | failed attempts in the current window |
| `window_started` | REAL NOT NULL | Unix timestamp for the current counting window |
| `blocked_until` | REAL NOT NULL DEFAULT 0 | Unix timestamp; values in the future cause HTTP 429 |
| `updated_at` | REAL NOT NULL | Unix timestamp used to remove stale buckets |

Primary key: `(bucket_type, bucket_hash)`. Index:
`idx_login_rate_limits_updated`. A successful local login removes that account's
bucket. Missing usernames do not create persistent rows.

## `login_verification_leases`

Short cross-process admission leases around local password verification. The
active row count limits deployment-wide PBKDF2 concurrency, while
`UNIQUE(account_hash)` ensures concurrent requests for one username cannot all
pass the account failure check. Expired rows are deleted during acquisition, so
a process crash cannot consume capacity permanently.

| Column | Type | Notes |
|---|---|---|
| `lease_id` | TEXT PK | random opaque lease id, deleted in `finally` after verification |
| `account_hash` | TEXT NOT NULL **UNIQUE** | HMAC account id; serializes one username without storing it |
| `expires_at` | REAL NOT NULL | Unix timestamp for crash recovery |
| `created_at` | REAL NOT NULL | Unix timestamp used for diagnostics |

Index: `idx_login_verification_leases_expires`.

## `external_identities`
Enterprise-auth identity links (I1a trusted-header mode, I1b OIDC, future SAML).
Application data still authorizes through the linked local `users.id`; this
table maps a provider's stable external subject to that local user.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | local account used by sessions and authorization |
| `provider` | TEXT NOT NULL | e.g. `trusted_header`, `oidc`; future SAML provider id |
| `subject` | TEXT NOT NULL | stable external subject from the trusted proxy / IdP |
| `email` | TEXT NOT NULL DEFAULT `''` | optional display/contact claim |
| `display_name` | TEXT NOT NULL DEFAULT `''` | optional display claim |
| `groups_json` | TEXT NOT NULL DEFAULT `'[]'` | last login's bounded group list for diagnostics/role mapping review |
| `last_login_at` | TEXT NOT NULL DEFAULT `''` | timestamp of last external-auth login |
| `created_at` / `updated_at` | TEXT | |

Constraints/indexes: `UNIQUE(provider, subject)`,
`idx_external_identities_user`.

## `llm_settings`
Global LLM/embedding configuration. **Exactly one row** (`CHECK (id = 1)`).

Chat and embedding have **independent connections** so they can point at
different services (e.g. Gemma chat on one host, e5 embedding on another). The
top-level `provider` / `base_url` / `api_key` / `api_version` columns are the
**chat** connection; the `embedding_*` columns below are the **embedding**
connection. The API key is **optional** on both sides — local services (e5,
Ollama, vLLM, TEI) accept requests without one; when present it is sent as a
bearer / `api-key` header, when blank no auth header is sent.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK `CHECK (id = 1)` | always 1 |
| `provider` | TEXT NOT NULL DEFAULT `'openai_compatible'` | **chat** provider: `openai_compatible` \| `azure_openai` |
| `base_url` | TEXT DEFAULT `''` | chat endpoint base / Azure endpoint |
| `embedding_base_url` | TEXT DEFAULT `''` | embedding endpoint base / Azure endpoint (blank falls back to `base_url`) |
| `api_key` | TEXT DEFAULT `''` | **chat** key. Optional. **Fernet-encrypted at rest**; read only via `load_llm_settings()` (never `SELECT` directly) |
| `chat_model` | TEXT DEFAULT `''` | model / Azure deployment |
| `embedding_model` | TEXT DEFAULT `''` | model / Azure deployment |
| `api_version` | TEXT DEFAULT `'2024-02-15-preview'` | chat Azure only |
| `embedding_provider` | TEXT NOT NULL DEFAULT `'openai_compatible'` | **embedding** provider: `openai_compatible` \| `azure_openai` |
| `embedding_api_key` | TEXT DEFAULT `''` | **embedding** key. Optional. **Fernet-encrypted at rest**; read only via `load_llm_settings()` |
| `embedding_api_version` | TEXT DEFAULT `'2024-02-15-preview'` | embedding Azure only |
| `temperature` | REAL DEFAULT 0.2 | shared chat default for calls without a semantic intent. Feature calls map named intents to their historical temperatures; models that reject sampling receive only positively probed `reasoning_effort` values |
| `reasoning_effort_mode` | TEXT NOT NULL DEFAULT `'auto'` | `auto` maps semantic task intents to verified `low`/`medium`; `provider_default` omits `reasoning_effort`; `fixed` sends the selected verified value to every temperature-incompatible chat call |
| `reasoning_effort` | TEXT NOT NULL DEFAULT `'medium'` | fixed-mode candidate: `none` \| `minimal` \| `low` \| `medium` \| `high` \| `xhigh` \| `max`; saving fixed mode is rejected until the exact value succeeds for the current settings fingerprint |
| `timeout_seconds` | REAL DEFAULT 60 | shared |
| `embedding_query_prefix` | TEXT DEFAULT `''` | e.g. `query: ` for e5; blank for OpenAI |
| `embedding_passage_prefix` | TEXT DEFAULT `''` | e.g. `passage: ` for e5 |
| `diagnostics_json` | TEXT DEFAULT `'{}'` | O1 Phase 1 compact admin test results for chat/embedding diagnostics (`embedding`: latest test only; `chat`: latest test, plus one per connection under `chat_by_connection`, see the JSON contract table; behaviour-check counts per connection under `conformance_by_connection`): status, latency, provider/model summary, embedding dimension, capability statuses (including supported `reasoning_effort` values), settings fingerprint, timestamp, and error class only; no prompts, outputs, API keys, or raw provider payloads |

> **Migration note:** the `embedding_provider` / `embedding_api_key` /
> `embedding_api_version` / `reasoning_effort_mode` / `reasoning_effort` columns
> are added idempotently in `app/db.py`. On first
> upgrade they are **backfilled once** from the previously-shared chat fields
> (`provider` / `api_key` / `api_version`), and a blank `embedding_base_url` is
> set to `base_url`, so existing single-connection deployments keep working.
> Reasoning policy defaults to `auto` + `medium`, preserving the prior semantic
> mapping without enabling an unverified fixed value.

## `llm_usage_events`
High-volume AI governance telemetry for LLM and embedding calls (G1a/G1b). This table is intentionally separate from `audit_events`: usage events are frequent, report-oriented, and must not copy prompts, source text, retrieved snippets, API keys, or model outputs. Context ids are nullable and use `ON DELETE SET NULL` so telemetry can remain useful after user data is deleted without preserving the deleted content.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `user_id` | INTEGER → `users(id)` SET NULL | user associated with the call, when known |
| `notebook_id` | INTEGER → `notebooks(id)` SET NULL | notebook associated with the call, when known |
| `conversation_id` | INTEGER → `conversations(id)` SET NULL | chat conversation, when known |
| `message_id` | INTEGER → `messages(id)` SET NULL | message associated with the call, when known |
| `source_id` | INTEGER → `sources(id)` SET NULL | source associated with ingest/source-summary/tool calls, when known |
| `eval_run_id` | INTEGER → `eval_runs(id)` SET NULL | eval run associated with retrieval calls, when known |
| `eval_set_id` | INTEGER → `eval_sets(id)` SET NULL | eval set associated with authoring/run calls, when known |
| `call_type` | TEXT NOT NULL | e.g. `answer`, `answer_stream`, `query_rewrite`, `embedding_query`, `embedding_passage`, `rerank`, `source_summary`, `briefing`, `compare`, `meeting_minutes`, `starter_questions`, `followups`, `eval_authoring`, `eval_answer`, `eval_judge`, `artifact_*`, `translate_summary`, `conformance_rewrite` / `conformance_rerank` / `conformance_answer` (the `/settings` behaviour check: exclude them from any live-traffic rate) |
| `provider` / `model` | TEXT NOT NULL DEFAULT `''` | provider and chat/embedding model or deployment |
| `status` | TEXT NOT NULL DEFAULT `'succeeded'` | `succeeded` or `failed` |
| `latency_ms` | REAL NOT NULL DEFAULT 0 | end-to-end provider call latency |
| `prompt_tokens` / `completion_tokens` / `total_tokens` | INTEGER | normalized provider-reported usage when available, otherwise estimates |
| `input_chars` / `output_chars` | INTEGER NOT NULL DEFAULT 0 | character counts used for fallback estimates and sanity checks |
| `is_estimated` | INTEGER NOT NULL DEFAULT 1 | 0 = prompt/completion are provider values or exact values derived from provider total; 1 = either component required a CJK-aware character estimate using `[diagnostics].cjk_chars_per_token` / `latin_chars_per_token` |
| `error_class` | TEXT NOT NULL DEFAULT `''` | compact exception class for failed calls |
| `metadata_json` | TEXT NOT NULL DEFAULT `'{}'` | compact scalar metadata only (e.g. text count, role, temperature, retry count, stream usage flags); prompt/source/output/API-key style keys are dropped |
| `created_at` | TEXT | |

Indexes: `idx_llm_usage_events_created`, `idx_llm_usage_events_call_created`, `idx_llm_usage_events_user_created`, `idx_llm_usage_events_notebook_created`, `idx_llm_usage_events_eval_run_created`.

Usage normalization accepts OpenAI-compatible / Azure-style `prompt_tokens`, `completion_tokens`, and `total_tokens`, common `input_tokens` / `output_tokens`, camelCase token-count fields, and nested `usage`, `token_usage`, or `tokens` objects. When usage is absent, Han/kana/Hangul and non-CJK characters are counted separately and converted with the configured ratios; the raw text is not persisted. Streaming chat requests ask providers for usage; if an endpoint rejects `stream_options` before any output is emitted, the call is retried without stream usage and the row remains estimated.

## `ai_safety_events`
High-volume AI safety / guardrail telemetry for local scanner findings (G1c). This table is separate from both `audit_events` and `llm_usage_events`: it records review signals such as input length, invisible/control text, likely secrets, and prompt-injection-style phrases without copying raw prompts, source text, model output, retrieved snippets, or API keys. Context ids are nullable and use `ON DELETE SET NULL`.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `user_id` | INTEGER → `users(id)` SET NULL | user associated with the scanned input, when known |
| `notebook_id` | INTEGER → `notebooks(id)` SET NULL | notebook associated with the scanned input, when known |
| `conversation_id` | INTEGER → `conversations(id)` SET NULL | conversation associated with chat input, when known |
| `message_id` | INTEGER → `messages(id)` SET NULL | message associated with the event, when known |
| `source_id` | INTEGER → `sources(id)` SET NULL | source associated with the input, when known |
| `eval_run_id` | INTEGER → `eval_runs(id)` SET NULL | eval run associated with the input, when known |
| `eval_set_id` | INTEGER → `eval_sets(id)` SET NULL | eval set associated with eval-authoring input, when known |
| `event_type` | TEXT NOT NULL | `input_scan` (user input); `source_ingest_scan` (one row per matched rule per ingest, `source_id` set); `output_scan` (model output checked against its own prompt in `llm.chat_completion` / `chat_completion_stream`, plus `output.citation_out_of_range` from `generate_answer_result` / `generate_answer_stream`); `rerank_outlier` (`source_id` of the promoted chunk) |
| `surface` | TEXT NOT NULL DEFAULT `''` | route/workflow surface such as `chat.ask_stream`, `tool.compare_focus`, `eval_authoring.manual_question`, `ingest.source`, `retrieval.rerank`, or `llm.<call_type>` for output scans |
| `category` | TEXT NOT NULL | `input_length`, `invisible_or_control_text`, `secret_or_credential`, `prompt_injection`, `output_exfiltration`, `output_unsourced_url`, `output_active_markup`, `retrieval_anomaly` |
| `severity` | TEXT NOT NULL | `low` (rerank outliers), `medium` or `high` |
| `decision` | TEXT NOT NULL | `warn` or `block_candidate`; the MVP records signals but does not block the user flow |
| `detector_version` | TEXT NOT NULL DEFAULT `''` | local detector version, currently `local.rules.v4` (v3 plus four document-only rules for ingested sources and the out-of-range citation rule for answers); `local.rules.v3` (2026-11-09 to 2026-11-15) is v2's English plus Traditional/Simplified Chinese prompt-injection patterns, applied to ingested sources too, plus the output and rerank-outlier rules; rows written before 2026-11-09 say `local.rules.v2` |
| `rule_id` | TEXT NOT NULL DEFAULT `''` | stable local rule id |
| `content_hash` | TEXT NOT NULL DEFAULT `''` | SHA-256 of the scanned input (or model output) for correlation without storing content; empty for source scans and rerank outliers |
| `redacted_summary` | TEXT NOT NULL DEFAULT `''` | short non-sensitive explanation |
| `metadata_json` | TEXT NOT NULL DEFAULT `'{}'` | compact scalar metadata only; prompt/source/output/API-key style keys are dropped. Output scans store counts only — never a URL or host, since an exfiltration URL is the data it carries |
| `created_at` | TEXT | |

Indexes: `idx_ai_safety_events_created`, `idx_ai_safety_events_category_created`, `idx_ai_safety_events_user_created`, `idx_ai_safety_events_notebook_created`.

## `notebooks`
A workspace owned by a user. Holds cached Studio outputs.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | |
| `title` | TEXT DEFAULT `'Untitled notebook'` | |
| `emoji` | TEXT DEFAULT `''` | |
| `description` | TEXT DEFAULT `''` | |
| `followups_enabled` | INTEGER NOT NULL DEFAULT 1 | 1 = show follow-up question suggestions after answered chat messages |
| `created_at` / `updated_at` | TEXT | `updated_at` bumped on activity (sorts the grid) |
| `suggestions_json` / `suggestions_at` | TEXT DEFAULT `''` | cached starter questions + timestamp (24 h TTL) |
| `briefing` / `briefing_at` | TEXT DEFAULT `''` | cached cross-source briefing + timestamp (24 h TTL) |

## `notebook_domain_config`
Notebook-owner configuration for E2 domain hints and answer policy. This is a
one-to-one child of `notebooks`; the route layer still enforces the notebook
owner before reading or writing it.

| Column | Type | Notes |
|---|---|---|
| `notebook_id` | INTEGER PK → `notebooks(id)` CASCADE | |
| `hints_enabled` | INTEGER NOT NULL DEFAULT 0 | query-time hint expansion switch |
| `answer_policy_enabled` | INTEGER NOT NULL DEFAULT 0 | final-answer policy switch |
| `answer_policy` | TEXT NOT NULL DEFAULT `''` | bounded owner guidance; never source evidence |
| `revision` | INTEGER NOT NULL DEFAULT 0 | incremented with config or hint mutations |
| `version_token` | TEXT NOT NULL DEFAULT `''` | generated 32-character lowercase-hex token kept in live config/full internal snapshots; sanitized exports and audit metadata expose only a short SHA-256 fingerprint |
| `updated_by` | INTEGER → `users(id)` SET NULL | last owner actor |
| `created_at` / `updated_at` | TEXT | |

## `notebook_domain_hints`
Bounded, structured hints owned by a notebook. They are applied at query time;
they do not create Chroma vectors or change indexed source content.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `notebook_id` | INTEGER NOT NULL → `notebooks(id)` CASCADE | |
| `term` | TEXT NOT NULL | match term |
| `synonyms_json` | TEXT NOT NULL DEFAULT `'[]'` | bounded synonym list; also matchable |
| `definition` | TEXT NOT NULL DEFAULT `''` | rewrite/disambiguation only; not evidence |
| `query_expansions_json` | TEXT NOT NULL DEFAULT `'[]'` | rewrite candidates only |
| `answer_note` | TEXT NOT NULL DEFAULT `''` | matched-only, lower-priority answer guidance |
| `enabled` | INTEGER NOT NULL DEFAULT 1 | disabled hints are ignored at runtime |
| `created_at` / `updated_at` | TEXT | |

Indexes: `idx_notebook_domain_hints_notebook` on `(notebook_id, enabled, id)` and
the unique `uq_notebook_domain_hints_term` on
`(notebook_id, term COLLATE NOCASE)`. The unique index is the final
cross-connection duplicate-term guard; service writes also run their
check/revision/write sequence under `BEGIN IMMEDIATE`.

## `sources`
An uploaded document. `notebook_id` is nullable for legacy rows (backfilled by the default-notebook migration).

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | |
| `notebook_id` | INTEGER → `notebooks(id)` CASCADE | nullable (migrated column) |
| `filename` | TEXT NOT NULL | original name |
| `stored_path` | TEXT NOT NULL | path under `data/uploads/<user_id>/` |
| `content_type` | TEXT DEFAULT `''` | |
| `status` | TEXT NOT NULL DEFAULT `'uploaded'` | `uploaded` → `processing` → `indexed` \| `failed` \| `stale_embedding`. Free text — no CHECK constraint; the allowed set lives in `source_status_labels` (`app/main.py`). **`stale_embedding` (O0)** means the file is fine but its stored vectors are at the wrong embedding dimension: excluded from every `status = 'indexed'` query (which is what stops startup sync re-locking a reset collection), not selectable for chat, and recovered through Reindex. Deliberately *not* `failed` — that would send an admin looking for a broken upload |
| `error` | TEXT DEFAULT `''` | failure message (truncated to 500 chars); also carries the `stale_embedding` explanation, which the source row renders. For an HTTP failure this now includes the provider's own response body (bounded by `[llm_retry].error_body_chars`) — the sentence explaining *why*, e.g. an embedding endpoint naming the token limit the input exceeded, which previously existed only in that service's own log |
| `summary` / `summary_at` | TEXT DEFAULT `''` | per-source TL;DR generated after indexing |
| `structured_output_enabled` | INTEGER NOT NULL DEFAULT 0 | O5b admin opt-in for schema-constrained output. Deliberately **not** in `llm_settings_fingerprint`: that identifies what the probe measured, and flipping a toggle does not change it |
| `answer_excerpt_tags_enabled` | INTEGER NOT NULL DEFAULT 0 | W2 admin opt-in: grounded answers use the tagged excerpt format (`llm.answer_excerpt_format`). Not in the fingerprint, for the same reason. Off until A/B-tested on the serving model; see `SECURITY.md` → *Rendering LLM output* |
| `judge_excerpt_tags_enabled` | INTEGER NOT NULL DEFAULT 0 | W2 admin opt-in: the eval judge reads tagged excerpts and uses `ANSWER_JUDGE_TAGGED_PROMPT` (`llm.judge_excerpt_format`). Independent of the answer switch, so an A/B of the answer format can hold the judge fixed. Turning it on makes later judged scores incomparable with earlier ones |
| `diagnostics_json` | TEXT NOT NULL DEFAULT `'{}'` | A6a ingestion diagnostics: `extractor`, `chars`, `sections`, `chunks`, `section_kinds`, `warnings[]`, bounded `preview`, and `failed_stage` on failure, `safety` (prompt-injection scan counts, see the JSON contract table) whenever chunking produced records, plus `failed_reason` when the isolated extraction child timed out, crashed or hit the memory cap; `extract_duration_s` on every run that reached extraction; `extract_peak_rss_mb` (the child's own VmHWM) whenever the child returned a result, including an extractor error. Written by `process_source` (`app/ingest.py`) and **replaced** on every re-ingest. Same scope as the source itself — the text preview must not be copied into audit/governance rows |
| `created_at` / `updated_at` | TEXT | |

## `chunks`
Indexed text chunks + their embeddings. **`embedding_json` is the durable source of truth** from which the Chroma index is rebuilt without re-embedding.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | also the Chroma vector id |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | |
| `source_id` | INTEGER NOT NULL → `sources(id)` CASCADE | |
| `chunk_index` | INTEGER NOT NULL | order within the source |
| `location` | TEXT NOT NULL | citation span label (e.g. `page 3 paragraph 1`) |
| `text` | TEXT NOT NULL | chunk text (also keyword-`LIKE`-searched) |
| `embedding_json` | TEXT NOT NULL | JSON float array of the chunk vector |

## `conversations`
A chat thread within a notebook.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | |
| `notebook_id` | INTEGER → `notebooks(id)` CASCADE | nullable (migrated column) |
| `title` | TEXT DEFAULT `'New conversation'` | set from the first question |
| `created_at` / `updated_at` | TEXT | |

## `messages`
User and assistant turns.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `conversation_id` | INTEGER NOT NULL → `conversations(id)` CASCADE | |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | |
| `role` | TEXT NOT NULL `CHECK (role IN ('user','assistant'))` | |
| `content` | TEXT NOT NULL | answer text (with `[N]` citation markers) |
| `citations_json` | TEXT DEFAULT `'[]'` | referenced chunks (filename/location/scores); when `metadata_json.cite_state` is `none` or `out_of_range`, the excerpts that were in the prompt instead |
| `metadata_json` | TEXT DEFAULT `'{}'` | debug pane: timings, top_score, outcome, etc.; `cite_state` (see the contract table) |
| `created_at` | TEXT | |

## `notes`
Pinned answers / notes in a notebook's Studio.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `notebook_id` | INTEGER NOT NULL → `notebooks(id)` CASCADE | |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | |
| `title` | TEXT DEFAULT `''` | |
| `content` | TEXT DEFAULT `''` | |
| `kind` | TEXT NOT NULL DEFAULT `''` | U16 Phase 2 outputs-shelf type: `pinned` \| `note` \| `compare` \| `minutes` \| `study_guide` \| `faq` \| `timeline` \| `translate`. Allowlist `NOTE_KINDS` in `app/main.py` (writes go through `SAVABLE_NOTE_KINDS`, which excludes `pinned`). Drives the type badge + shelf filter. Legacy rows are classified once by `_backfill_note_kinds` in `app/db.py` — exact for pinned (via `source_message_id`), best-effort by historical title prefix for tool outputs |
| `source_message_id` | INTEGER → `messages(id)` **ON DELETE SET NULL** | the pinned message, if any |
| `created_at` / `updated_at` | TEXT | |

## `briefing_locks`
Cross-process lock for briefing generation (P2-3). One row per in-flight notebook; a row older than `BRIEFING_LOCK_TIMEOUT_S` is treated as stale.

| Column | Type | Notes |
|---|---|---|
| `notebook_id` | INTEGER **PK** → `notebooks(id)` CASCADE | one lock per notebook |
| `acquired_at` | REAL NOT NULL | unix timestamp when generation started |

## `ingest_jobs`
DB-backed ingest queue (P1-1). At most one job per source.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `source_id` | INTEGER NOT NULL **UNIQUE** → `sources(id)` CASCADE | reindex upserts this row |
| `status` | TEXT NOT NULL DEFAULT `'queued'` | `queued` → `running` → `done` \| `failed` |
| `attempts` | INTEGER NOT NULL DEFAULT 0 | incremented on each claim; capped by `JOB_MAX_ATTEMPTS` |
| `claimed_at` | REAL | unix timestamp of claim; drives the visibility timeout (nullable) |
| `error` | TEXT DEFAULT `''` | last failure message |
| `created_at` / `updated_at` | TEXT | |

## `vector_index_state`
Cross-process coordination for the Chroma collection (O0, Phase A). Single row.

Chroma locks a collection's embedding dimension on the first upsert, and deleting every record does **not** release it — only replacing the collection object does. Because each process (web app, standalone ingest worker) caches its own collection handle in a module global, the process that replaces the collection bumps `generation`; every other process compares it in `collection()` and re-fetches on mismatch, so no one keeps writing through a handle to the deleted collection.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER **PK** CHECK(id = 1) | single row, seeded by `init_db()` |
| `generation` | INTEGER NOT NULL DEFAULT 0 | incremented by `reset_collection()`; compared against each process's cached handle |
| `write_seq` | INTEGER NOT NULL DEFAULT 0 | incremented by `bump_write_seq()` after **every** upsert / delete / clear; compared against each process's cached *client*. `generation` cannot do this job — it means "the collection object was replaced" and only the O0 migration bumps it, so ordinary writes were invisible across processes |
| `locked_at` | REAL | Phase C write barrier: unix timestamp a migration took the lock; NULL when free. While set, `claim_next_job()` refuses to claim, so nothing upserts between the collection's delete and its recreate. Older than `[runtime].index_migration_lock_timeout_s` = stale and reclaimable, so a dead process cannot wedge ingest |
| `locked_by` | TEXT NOT NULL DEFAULT `''` | `host/pid` of the lock holder — diagnostics only, never an authorization check |

The lock rule has one definition, `index_migration.migration_lock_is_live()`, used by the admin route, the page preview, and the worker's claim alike — so the barrier cannot mean one thing to the migration and another to the queue it pauses.

**Why there are two counters.** A `generation` mismatch means the collection object was replaced, and re-fetching the handle is enough. A `write_seq` mismatch means another process wrote records, and re-fetching is **not** enough: chromadb caches one `System` per store path and hands it to every `PersistentClient` built for that path, so the stale in-memory HNSW index survives both a new handle and a new client. `collection()` therefore calls `SharedSystemClient.clear_system_cache()` and drops `_client` on a `write_seq` mismatch. Measured against chromadb 1.5.9; `tests/test_vector_store.py::test_query_sees_records_written_by_another_process` pins it with a real subprocess (an in-process module reload shares the cached `System`, so it cannot observe this). See `docs/TROUBLESHOOTING.md`.

## `system_settings`
Admin overrides of operational tunables, edited on `/settings` and read **at the point of use** by every process. The admin saves in the web app; the standalone ingest worker reads in its own process, so nothing here is cached. A missing row means "use the deployment value" from `app/config.py` (default ← `config.toml` ← env). Deleting the row is how "恢復部署預設" works.

| Column | Type | Notes |
|---|---|---|
| `key` | TEXT **PK** | Must be registered in `system_settings.SETTINGS`; anything else is refused. Today `jobs.extract_timeout_s` and `jobs.extract_memory_limit_mb` |
| `value` | TEXT NOT NULL | The validated value as text (`repr(float)`). An unparseable value is ignored with a warning and the deployment value applies, so the reader (ingest) never fails on it |
| `updated_by` | INTEGER FK → `users.id` ON DELETE SET NULL | Admin who last saved it |
| `updated_at` | TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP | |

Range rules live in the registry, not in SQL. `jobs.extract_timeout_s` accepts 30s up to 90% of `[jobs].visibility_timeout_s`, the same ceiling `ingest._extract_timeout_s` clamps to, so a saved value is never silently changed. `jobs.extract_memory_limit_mb` accepts 0 (no cap) or 256–16384 MB. Saving the form stores only the fields whose value differs from the one in effect, so an untouched deployment default is never pinned as an override. Every save and reset is audited (`ingest_settings_updated` / `ingest_settings_reset`, with before/after values and the before-source).

## `retrieval_profiles`
Admin-created retrieval parameter snapshots for the in-deployment eval workbench (E1). Profiles are audit/history records **and** applyable: the `is_active` row seeds the live `ACTIVE_RETRIEVAL_PARAMS` in `app/retrieval.py` at startup (E1c apply/rollback).

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `name` | TEXT NOT NULL | display name |
| `description` | TEXT DEFAULT `''` | |
| `params_json` | TEXT DEFAULT `'{}'` | JSON snapshot of retrieval/runtime-safe parameters |
| `requires_reindex` | INTEGER DEFAULT 0 | 1 = profile contains index-affecting changes; refused at apply |
| `is_active` | INTEGER DEFAULT 0 | 1 = applied to live retrieval (at most one row); loaded into `ACTIVE_RETRIEVAL_PARAMS` on startup |
| `is_default` | INTEGER DEFAULT 0 | 1 = the protected system-default baseline; cannot be deleted (fallback to known-good config) |
| `source_run_id` | INTEGER | optional run that produced this profile |
| `created_by` | INTEGER → `users(id)` SET NULL | admin who created it |
| `created_at` / `updated_at` | TEXT | |

## `eval_sets`
Admin-managed eval set scoped to an existing notebook. `target_user_id` is the notebook owner used when running retrieval, preserving the app's per-user Chroma/SQLite filters.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `name` | TEXT NOT NULL | |
| `description` | TEXT DEFAULT `''` | |
| `target_user_id` | INTEGER NOT NULL → `users(id)` CASCADE | notebook owner / retrieval user |
| `notebook_id` | INTEGER NOT NULL → `notebooks(id)` CASCADE | |
| `created_by` | INTEGER → `users(id)` SET NULL | admin who created it |
| `created_at` / `updated_at` | TEXT | |

## `eval_items`
One approved/manual eval question. Expected evidence can be a source, a chunk, substrings, or a combination; retrieval-only metrics score against the available fields.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `eval_set_id` | INTEGER NOT NULL → `eval_sets(id)` CASCADE | |
| `question` | TEXT NOT NULL | |
| `expected_source_id` | INTEGER → `sources(id)` SET NULL | optional expected source |
| `expected_chunk_id` | INTEGER → `chunks(id)` SET NULL | optional expected chunk |
| `expected_substrings_json` | TEXT DEFAULT `'[]'` | JSON list; any matching substring counts as evidence hit |
| `item_type` | TEXT DEFAULT `'answerable'` | E1e authoring type: `answerable`, `cross_lingual`, or `unanswerable` |
| `expected_answer` | TEXT DEFAULT `''` | optional reference answer used by E1e-2 answer-quality judging; without one, answer-quality correctness is `not_applicable` while groundedness/citation judging can still run |
| `metadata_json` | TEXT DEFAULT `'{}'` | compact authoring metadata such as origin, prompt version, model, language, source ids; no copied prompts/source text |
| `notes` | TEXT DEFAULT `''` | admin notes / rationale |
| `approved` | INTEGER DEFAULT 1 | only approved items run |
| `created_at` / `updated_at` | TEXT | |

## `eval_runs`
Background Eval Workbench run. Retrieval metrics always run; answer generation
and judging are optional through `judge_enabled`. Progress fields drive the
admin UI while the run is executing, and frozen profile/domain snapshots plus
metrics make the result immutable and reviewable later.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `eval_set_id` | INTEGER NOT NULL → `eval_sets(id)` CASCADE | |
| `profile_id` | INTEGER → `retrieval_profiles(id)` SET NULL | profile under test |
| `created_by` | INTEGER → `users(id)` SET NULL | admin who started the run |
| `status` | TEXT DEFAULT `'queued'` | `queued` → `running` → `succeeded` \| `failed` \| `cancelled` |
| `progress_current` / `progress_total` | INTEGER DEFAULT 0 | item progress |
| `current_step` | TEXT DEFAULT `''` | visible progress message |
| `profile_snapshot_json` | TEXT DEFAULT `'{}'` | immutable parameter snapshot used for this run |
| `domain_config_snapshot_json` | TEXT DEFAULT `'{}'` | immutable E2 notebook domain snapshot captured when the run is created |
| `llm_snapshot_json` | TEXT NOT NULL DEFAULT `'{}'` | O5c: the LLM capability flags in effect at run creation. Without it two runs differing only on the LLM side are indistinguishable in the record, so a metric difference between them cannot be attributed — the gap that made an A/B of structured output impossible |
| `domain_hints_enabled` | INTEGER DEFAULT 0 | independent Eval flag for the frozen hints snapshot |
| `answer_policy_enabled` | INTEGER DEFAULT 0 | independent Eval flag for the frozen policy snapshot |
| `metrics_json` | TEXT DEFAULT `'{}'` | aggregate metrics; E1e-2 judge metrics live under the nested `judge` key, kept separate from retrieval Recall/MRR |
| `judge_enabled` | INTEGER DEFAULT 0 | E1e-2: 1 when this run also generated answers and ran the LLM answer-quality judge (~2× LLM cost). Default off → retrieval-only |
| `error` | TEXT DEFAULT `''` | failure summary |
| `started_at` / `finished_at` | TEXT | nullable |
| `created_at` / `updated_at` | TEXT | |

## `eval_results`
Per-question retrieval result for one eval run. When the run has `judge_enabled = 1`, the answer-quality columns are also populated; they stay empty (defaults) on retrieval-only runs.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `run_id` | INTEGER NOT NULL → `eval_runs(id)` CASCADE | |
| `eval_item_id` | INTEGER NOT NULL → `eval_items(id)` CASCADE | |
| `status` | TEXT DEFAULT `'pending'` | `hit`, `miss`, `unscored`, or `error` after completion |
| `hit_rank` | INTEGER | 1-based rank when expected evidence is retrieved |
| `top_score` | REAL DEFAULT 0 | |
| `latency_ms` | REAL DEFAULT 0 | retrieval latency for this item |
| `retrieved_json` | TEXT DEFAULT `'[]'` | compact retrieved chunk summary |
| `error` | TEXT DEFAULT `''` | per-item failure |
| `judge_json` | TEXT DEFAULT `'{}'` | E1e-2: structured judge output (answer_quality / groundedness / citation_correctness + rationales + `judge_ok`). `{}` on retrieval-only runs. Reference signal, not ground truth. Runs before 2026-07-25 also carry a `substring_hit_rate` key, withdrawn because it misapplied *retrieval* evidence anchors to answer text (see QUALITY.md Q1-6). The nested `abstain` object is **deterministic, not LLM-produced**: `did_abstain` is the authoritative "the system refused" flag (metrics read it) and equals `retrieval_gated` OR `refused_at_generation` — the score gate and the model declining in its own answer, recorded separately so a reviewer can tell which layer caught it. Runs created before 2026-07-25 only recorded the score gate and therefore under-report refusals |
| `answer_text` | TEXT DEFAULT `''` | E1e-2: generated answer for this item (or canned refusal on abstain). Surfaced only in full internal exports, never sanitized ones |
| `answer_outcome` | TEXT DEFAULT `''` | E1e-2: `answered`, `abstained`, or `error`; empty on retrieval-only runs |
| `created_at` | TEXT | |

## `answer_feedback`
E3a: one user's rating of one assistant answer ([`ROADMAP.md`](ROADMAP.md) `E3`).

**This is the one governance-adjacent table that deliberately stores user-written text** (`other_reason`). It therefore sits at the same protection level as `messages` — per-user scoped, CASCADE with the user and the message — and must never be copied into `llm_usage_events`, `ai_safety_events`, or a sanitized eval export. The audit trail records that feedback happened (rating, reason ids, character count), never the text itself.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `message_id` | INTEGER NOT NULL → `messages(id)` CASCADE | the assistant answer being rated |
| `user_id` | INTEGER NOT NULL → `users(id)` CASCADE | who rated it |
| `notebook_id` | INTEGER NOT NULL → `notebooks(id)` CASCADE | denormalized for the admin filter |
| `conversation_id` | INTEGER NOT NULL → `conversations(id)` CASCADE | denormalized for the route scope check |
| `rating` | TEXT NOT NULL | `usable` \| `partial` \| `unusable` — vocabulary in `app/feedback.py` |
| `reasons_json` | TEXT NOT NULL DEFAULT `'[]'` | JSON array of reason tokens (see value contracts) |
| `other_reason` | TEXT NOT NULL DEFAULT `''` | **user-written**, kept only when `other` is among the reasons, bounded by `[feedback].other_reason_max_chars` |
| `context_json` | TEXT NOT NULL DEFAULT `'{}'` | frozen snapshot of what produced the answer (see value contracts) |
| `created_at` / `updated_at` | TEXT | `updated_at` bumped when the user changes their mind |

`UNIQUE(message_id, user_id)`: one row per user per answer. Re-rating upserts — the admin page counts rows, so a second row would silently inflate every total.

Indexes: `idx_answer_feedback_created`, `idx_answer_feedback_rating_created`, `idx_answer_feedback_notebook_created`.

## `audit_events`
Durable admin-visible audit trail for security/compliance-relevant operations. It is append-only by convention and backs `/admin/audit`. `metadata_json` must contain identifiers and compact summaries only; do **not** store API keys, full export payloads, prompts, retrieved snippets, or copied source text here.

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `actor_user_id` | INTEGER → `users(id)` SET NULL | signed-in user who performed the action |
| `actor_username` | TEXT DEFAULT `''` | username snapshot, retained if the user is later deleted |
| `action` | TEXT NOT NULL | stable action key, e.g. `eval_run_export_full` |
| `target_type` | TEXT DEFAULT `''` | logical target, e.g. `eval_run`, `retrieval_profile`, `user` |
| `target_id` | INTEGER | target row id when applicable |
| `sensitivity` | TEXT DEFAULT `'normal'` | `normal` or `high` in the current UI |
| `ip_address` | TEXT DEFAULT `''` | request client host when available |
| `user_agent` | TEXT DEFAULT `''` | truncated request user-agent |
| `metadata_json` | TEXT DEFAULT `'{}'` | compact event metadata, no copied sensitive content |
| `created_at` | TEXT | |

---

## Indexes

| Index | Table | Columns |
|---|---|---|
| `idx_sources_user_created` | sources | `(user_id, created_at DESC)` |
| `idx_sources_user_status_filename` | sources | `(user_id, status, filename)` |
| `idx_sources_notebook_created` | sources | `(notebook_id, created_at DESC)` |
| `idx_chunks_user_source` | chunks | `(user_id, source_id)` |
| `idx_conversations_user_updated` | conversations | `(user_id, updated_at DESC)` |
| `idx_conversations_notebook_updated` | conversations | `(notebook_id, updated_at DESC)` |
| `idx_messages_conversation_user_created` | messages | `(conversation_id, user_id, created_at, id)` |
| `idx_notebooks_user_updated` | notebooks | `(user_id, updated_at DESC)` |
| `idx_notes_notebook_created` | notes | `(notebook_id, created_at DESC)` |
| `idx_ingest_jobs_status` | ingest_jobs | `(status, id)` |
| `idx_eval_sets_notebook` | eval_sets | `(notebook_id, created_at DESC)` |
| `idx_eval_items_set` | eval_items | `(eval_set_id, approved, id)` |
| `idx_eval_runs_set` | eval_runs | `(eval_set_id, created_at DESC)` |
| `idx_eval_results_run` | eval_results | `(run_id, eval_item_id)` |
| `idx_audit_events_created` | audit_events | `(created_at DESC, id DESC)` |
| `idx_audit_events_action_created` | audit_events | `(action, created_at DESC)` |
| `idx_llm_usage_events_created` | llm_usage_events | `(created_at DESC, id DESC)` |
| `idx_llm_usage_events_call_created` | llm_usage_events | `(call_type, created_at DESC)` |
| `idx_llm_usage_events_user_created` | llm_usage_events | `(user_id, created_at DESC)` |
| `idx_llm_usage_events_notebook_created` | llm_usage_events | `(notebook_id, created_at DESC)` |
| `idx_llm_usage_events_eval_run_created` | llm_usage_events | `(eval_run_id, created_at DESC)` |
| `idx_ai_safety_events_created` | ai_safety_events | `(created_at DESC, id DESC)` |
| `idx_ai_safety_events_category_created` | ai_safety_events | `(category, created_at DESC)` |
| `idx_ai_safety_events_user_created` | ai_safety_events | `(user_id, created_at DESC)` |
| `idx_ai_safety_events_notebook_created` | ai_safety_events | `(notebook_id, created_at DESC)` |
| `idx_external_identities_user` | external_identities | `(user_id)` |
| `idx_login_rate_limits_updated` | login_rate_limits | `(updated_at)` |
| `idx_login_verification_leases_expires` | login_verification_leases | `(expires_at)` |
| `idx_notebook_domain_hints_notebook` | notebook_domain_hints | `(notebook_id, enabled, id)` |
| `uq_notebook_domain_hints_term` | notebook_domain_hints | **UNIQUE** `(notebook_id, term COLLATE NOCASE)` |

Implicit unique indexes from column/table constraints (`users.username`, `login_verification_leases.account_hash`, `external_identities(provider, subject)`, `ingest_jobs.source_id`) are documented on their tables and not repeated here.
