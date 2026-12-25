# Route reference

Full HTTP route reference for the FastAPI app. The high-level onboarding path
lives in [`README.md`](../README.md).

```text
GET  /                                                    redirect to /notebooks (or /login)
GET  /healthz                                             liveness + build info {status, version, commit} (no auth)
GET  /login                                               sign-in page
POST /login                                               authenticate
GET  /auth/trusted-header                                 trusted reverse-proxy SSO callback/login bridge
GET  /auth/oidc/login                                     start OIDC Authorization Code login
GET  /auth/oidc/callback                                  complete OIDC login, validate ID token, issue local session
POST /logout                                              clear session

GET  /sources                                             legacy bookmark -> /notebooks
GET  /chat                                                legacy bookmark -> /notebooks

GET  /notebooks                                           notebook grid
GET  /search                                              search notebooks, sources, conversations, and notes
POST /notebooks/new                                       create a notebook
GET  /notebooks/{id}                                      three-pane workspace
POST /notebooks/{id}/rename                               rename / change emoji
POST /notebooks/{id}/delete                               delete (cascades sources + chats + notes)
GET  /notebooks/{id}/domain-settings                      owner-only E2 domain hints and answer policy editor
POST /notebooks/{id}/domain-settings                     owner-only save bounded policy and independent enable flags
POST /notebooks/{id}/domain-settings/hints               owner-only create a bounded domain hint
POST /notebooks/{id}/domain-settings/hints/{hint_id}/edit owner-only edit a notebook-scoped hint
POST /notebooks/{id}/domain-settings/hints/{hint_id}/delete owner-only delete a notebook-scoped hint

POST /notebooks/{id}/sources/upload                       upload + queue ingest
POST /notebooks/{id}/sources/{sid}/reindex                requeue ingest
POST /notebooks/{id}/sources/{sid}/delete                 delete source + vectors + file
GET  /notebooks/{id}/sources/{sid}/_partial               HTMX polling: source row
GET  /notebooks/{id}/sources/{sid}/preview                source preview drawer (chunk list)
GET  /notebooks/{id}/_chat-empty                          HTMX swap: chat empty-state after indexing changes

POST /notebooks/{id}/chat/new                             new conversation
POST /notebooks/{id}/chat/ask                             ask a question (HTMX: returns messages partial; no-JS: 303)
POST /notebooks/{id}/chat/ask-stream                      stream retrieval/generation status, then one classified final-answer event
                                                          ↳ both take source_ids[] + source_scope; retrieval never leaves the notebook (docs/SECURITY.md)
                                                          ↳ unknown or foreign notebook/conversation: ask → 404; ask-stream → one `error` event, nothing saved (docs/SECURITY.md)
POST /notebooks/{id}/chat/{cid}/rename                    rename a conversation
POST /notebooks/{id}/chat/{cid}/delete                    delete a conversation
GET  /notebooks/{id}/chat/{cid}/_followups?message_id=N   lazy-load follow-up question chips (cached in metadata)
GET  /notebooks/{id}/chat/{cid}/export                    download conversation as Markdown

POST /notebooks/{id}/suggestions                          generate 4 starter questions (chat empty-state)
GET  /notebooks/{id}/_briefing                            HTMX swap: briefing strip (dedupes concurrent generation)
POST /notebooks/{id}/briefing[?force=1]                   generate / regenerate notebook briefing
GET  /notebooks/{id}/_tools                               HTMX swap: Studio tools launcher (tile grid)
GET  /notebooks/{id}/tools/{kind}                         tool config panel for the preview-modal (compare|minutes|study_guide|faq|timeline|translate)
POST /notebooks/{id}/compare                              compare 2–10 summaries; optional focus runs per-source topic retrieval (2–3 sources); result includes source/evidence legend retained in notes
POST /notebooks/{id}/minutes                              structured meeting minutes from one source (result + save button)
POST /notebooks/{id}/artifacts/{kind}                     A4 artifact: study_guide | faq | timeline (result + save button)
POST /notebooks/{id}/translate                            A5 translate one source's summary into a target language (result + save button)

POST /notebooks/{id}/chat/{cid}/messages/{mid}/feedback    rate one answer (E3a); upserts, returns the feedback fragment
POST /notebooks/{id}/notes/pin                            pin assistant message into notes
POST /notebooks/{id}/notes/add                            save a raw note (title + content)
POST /notebooks/{id}/notes/{note_id}/edit                 edit a note's title/content in place (U8)
POST /notebooks/{id}/notes/{note_id}/delete               remove pinned note (also broadcasts pin-cleared)
GET  /notebooks/{id}/_notes                               HTMX swap: notes section (notes-changed event)
GET  /notebooks/{id}/notes/export                         download all notes as Markdown
GET  /notebooks/{id}/notes/{note_id}/export               download one note as Markdown

GET  /account                                             account settings (theme + change own password)
POST /account/password                                    save new password
POST /account/theme                                       save own colour theme (system | light | dark)

GET  /admin/users                                         user list (admin only)
POST /admin/users/new                                     create user
POST /admin/users/{uid}/reset-password                    set a new password
POST /admin/users/{uid}/toggle-admin                      promote / demote
POST /admin/users/{uid}/delete                            cascade-delete a user
GET  /admin/auth                                          auth mode display + SSO configuration diagnostics

GET  /admin/index                                         Chroma index health + vector-search health (O3: last success / consecutive fallbacks; per-process) (admin only)
POST /admin/index/rebuild                                 full re-upsert of every SQLite chunk
POST /admin/index/clear                                   delete every Chroma vector
POST /admin/index/migrate                                 O0: replace the collection to change embedding dimension.
                                                          Target comes from the last successful /settings embedding
                                                          test, must be typed back to confirm, and is refused while
                                                          an ingest job is running. Audited as index_dimension_migrated
GET  /admin/evals                                         admin eval workbench: active profile, eval sets, run history
GET  /admin/evals/help                                    in-product eval tuning guide for retrieval profiles
POST /admin/evals/sets                                    create an eval set for an existing notebook
POST /admin/evals/sets/{eval_set_id}/delete               delete an eval set and its items/runs/results
GET  /admin/evals/sets/{eval_set_id}                      eval-set detail, manual question authoring, run list
POST /admin/evals/sets/{eval_set_id}/generate             generate draft eval-item candidates from indexed chunks
POST /admin/evals/sets/{eval_set_id}/generate/llm         generate LLM-assisted draft eval candidates from selected sources
POST /admin/evals/sets/{eval_set_id}/items                add an approved manual retrieval-eval item
POST /admin/evals/sets/{eval_set_id}/items/{item_id}/approve approve a draft eval item
POST /admin/evals/sets/{eval_set_id}/items/{item_id}/delete delete an eval item
POST /admin/evals/sets/{eval_set_id}/run                  queue an eval run (optional profile_id, independent domain_hints_enabled and answer_policy_enabled flags; policy requires judge_enabled; freezes the notebook domain snapshot)
GET  /admin/evals/runs/{run_id}                           eval-run detail with metrics and per-question results
GET  /admin/evals/runs/{run_id}/_status                   HTMX polling: eval-run progress and summary metrics
GET  /admin/evals/runs/{run_id}/_results                  HTMX polling: eval-run per-question results
GET  /admin/evals/runs/{run_id}/export/sanitized          JSON report without questions/evidence/retrieved snippets or domain text; only flags/counts/revision/version fingerprint summary
POST /admin/evals/runs/{run_id}/export/full               CSRF-protected explicit-confirmation form; full internal JSON including the frozen domain snapshot; admin-only and audited as high sensitivity
GET  /admin/evals/profiles                                retrieval profiles page (list, create, apply, delete)
GET  /admin/evals/profiles/{profile_id}/export            sanitized retrieval-profile JSON export
POST /admin/evals/profiles                                create a candidate retrieval profile (runtime-safe params)
POST /admin/evals/profiles/{profile_id}/apply             apply a profile to live retrieval (rollback = apply a previous one)
POST /admin/evals/profiles/{profile_id}/delete            delete a candidate profile (active profile is protected)
GET  /admin/evals/compare?base&candidate                  compare two succeeded runs: param/metric/per-question diff

GET  /admin/feedback                                      answer-feedback review (E3a; admin read is audited)
GET  /admin/audit                                         admin audit trail with filters

GET  /settings                                            admin LLM settings (admin only)
POST /settings                                            save LLM settings (API key is encrypted on write)
POST /settings/test-chat                                  test chat model + capability probes without saving raw prompts/outputs
POST /settings/check-behavior                             run the 12-question behaviour check on the saved chat connection (Q0-7;
                                                          takes no form values; audited; stores counts and codes only). An HX-Request
                                                          gets just the #chat-conformance card
POST /settings/test-embedding                             test embedding model + dimension without saving raw prompts/outputs
GET  /settings?tab=ingest                                 open the 檔案處理 tab (also chat / embedding)
POST /settings/ingest                                     save the admin override for [jobs].extract_timeout_s (30s–90% of visibility timeout; audited)
POST /settings/ingest/reset                               drop the override so the deployment value applies again (audited)
     ^ both answer an HX-Request with just the diagnostics card partial
       (#chat-diagnostics / #embedding-diagnostics); a plain POST still gets
       the full page, so the endpoints keep working without JS.
GET  /settings?tab=ingest                                 open the 檔案處理 tab (also chat / embedding)
POST /settings/ingest                                     save admin overrides for [jobs].extract_timeout_s (30s–90% of visibility
                                                          timeout) and [jobs].extract_memory_limit_mb (0 = off, or 256–16384);
                                                          all-or-nothing validation; only changed fields are stored; audited per field
POST /settings/ingest/reset                               form field `key`: drop that override so the deployment value applies (audited)
```

FastAPI's built-in `/docs`, `/redoc` and `/openapi.json` are intentionally
**disabled** (they return 404). This file is the route reference; see
[`SECURITY.md`](SECURITY.md) "Hardening status" for why and when to revisit.
