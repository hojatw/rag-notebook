# Product roadmap

Product-facing roadmap for the NotebookLM-style personal AI assistant: UX, admin workflows, Eval Workbench, AI governance, source-format support, and new AI-assisted surfaces. Same tick-off format as `PERFORMANCE.md` / `QUALITY.md`.

Performance and retrieval-quality engineering stay in their own backlogs (`PERFORMANCE.md`, `QUALITY.md`). Security policy and dependency triage stay in `SECURITY.md`. This file tracks the product/admin capability surface and points to those deeper references when needed. Codebase-maintenance items that fit none of those backlogs live in the short *Engineering maintenance* section at the end.

**Current target-deployment constraint:** the known customer inference side is borrowed — and **two switchable chat hosts, not one fixed host** (Gemma 4 31B on the newer machine, gpt-oss-120b on the older one; see the 2026-09-17 addendum in [`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md)) + multilingual-e5-large embeddings — **chat + embedding only unless the active chat endpoint passes the image-understanding probe**). Features needing only chat completions are cheap; new extraction paths (web, PPTX, spreadsheets, OCR) are app-side work; new model capabilities (vision, speech) must be verified against the active customer endpoint first. `O1` adds admin capability probes so this assumption can be tested per deployment before enabling vision-dependent work.

Status legend: `[ ]` todo · `[~]` in progress · `[x]` done

---

## Recommended next round

1. **Enterprise authentication:** `I1a` trusted reverse-proxy header mode, `I1b` OIDC, and `I1d` operator diagnostics are implemented; answer customer-discovery questions for each deployment, then add `I1c` SAML only when a customer IdP requires it.
2. **Answer-quality loop:** `E1e-2` answer/citation judging and the `E2` notebook domain hints / answer policy capability are implemented. Next, unblock Q1-3 along three tracks (2026-10-26, see `QUALITY.md` Q1-3): R1 a first set from the two publishable customer files, R2 a public same-genre proxy corpus, and R3 in-deployment feedback collection via `E3b`/`E3c`; then validate E2 through judged with/without-hints comparisons without exporting customer data.
3. **Admin LLM operations:** `O1` Phase 1 is done; next LLM-ops work is Phase 2 profile management and safe activation once needed.
4. **Worker observability:** `O2` is implemented — each standalone worker writes its own rotating file, so ingest failures remain diagnosable after container-log rotation.
5. **Format foundation:** `A6a` ingestion diagnostics is implemented — every new extractor reports its own signals through it.
6. **Source-format MVP path:** `A6c` spreadsheets and `A6b` PPTX Phase 1 are implemented; next is `A6` Web URL with SSRF guards.
7. **Image/OCR path:** `A8` OCR and `A9` image search v1 depend on extraction diagnostics and capability checks; block image uploads unless `/settings` image understanding succeeds or a non-LLM OCR-only path is explicitly enabled.
8. **Customer-driven later work:** keep `A10`/`A11` low priority unless a customer requirement or verified serving capability changes the economics.

---

## Meeting minutes (formerly the T1 trial batch)

> **Batch from the proposal review §5 試用前準備** — [`FEATURE_PROPOSAL_ENTERPRISE_WORKSPACE_REVIEW.zh-TW.md`](FEATURE_PROPOSAL_ENTERPRISE_WORKSPACE_REVIEW.zh-TW.md) §5, 2026-09-11. A colleague's customer wants to trial the app on meeting transcripts and DOCX minutes. A trial exercises the **existing** features (upload, cited Q&A, the `A1` minutes tool, briefing, starter questions), so these are the problems it would hit first. **Keep this batch together in this section.** The one item tracked elsewhere (`Q1-8`) is listed here as a pointer so the batch stays complete in one place.

> **Re-scoped 2026-10-26 (project lead):** the sales-side trial that motivated `T1` was cancelled. The capability is still judged valuable for enterprise users, so the batch stays as a **medium-priority** product line, renamed `T2`. Trial-only items (`T1e`, `T1f`) are parked below with restart conditions; the sub-item IDs `T1a`–`T1f` are kept as-is because `QUALITY.md`, the CHANGELOG and the proposal review cite them.

#### [ ] T2 · Meeting minutes: reliable single-meeting output, then cross-meeting tracking (Medium; formerly `T1`)
- **Scope:** fixes and checks on current behaviour only. The proposal's new capabilities (cross-meeting consolidation, evidence tables, report editing) are **not** part of this batch.
- **Items** (`T1a`–`T1f` map one-to-one onto rows 1–6 of the review's §5 table):
  - [x] **T1a · The minutes tool truncates silently. Done 2026-09-20** (step 1 disclosure + step 2 windowed full coverage; held by `tests/test_llm.py::test_minutes_windows_cover_every_chunk_in_order` and `tests/test_ui_studio.py::test_minutes_discloses_partial_coverage_and_carries_it_into_the_note`). `_minutes_context` (`app/main.py`) reads at most the first 100 chunks, and `generate_meeting_minutes` (`app/llm.py`) stops adding text at `MEETING_MINUTES_CONTEXT_CHARS = 16000`; the only trace is `chunks_used` in the server log. At an estimated 10–15k characters per hour of Chinese speech, a two-hour meeting loses roughly 20–50% of its content with nothing on screen. The existing `meeting_likelihood` warning is about "this does not look like a meeting" and does not cover this.
    - *Step 1 — disclose (XS):* **Done 2026-09-19.** `select_minutes_chunks` (`app/llm.py`) is now the single definition of what fits the budget, used by both the generator and the route, so the reported figure cannot drift from what was actually sent. `_minutes_context` also returns the source's **true** chunk count rather than the `LIMIT 100` slice, so both truncation points are covered. When the minutes cover only part of the source the result fragment shows `flow.minutes_partial_coverage` (chunks used of total plus the last location reached) and the same line is appended to the saved note body as a blockquote, so an exported file carries the caveat. `meeting_minutes_completed` gained `chunks_used=` / `chunks_total=`. Held by two tests: a long transcript must show it on screen *and* inside the note, a short one must stay quiet.
    - *Step 2 — cover the whole transcript (S–M):* **Done 2026-09-20.** `split_minutes_windows` partitions the transcript greedily in document order; `stream_meeting_minutes` runs one extraction call per portion (`MEETING_MINUTES_WINDOW_PROMPT`) and one merge (`MEETING_MINUTES_MERGE_PROMPT`), yielding `("progress", …)` then `("result", text)`. A **single** window keeps the original prompt and the original single call verbatim, so a short meeting is unchanged in cost and output. A portion that declines ends the run immediately; a portion with nothing in it answers `NOTHING` and never reaches the merge; a merge failure returns the portions joined rather than discarding work already paid for. Cost is bounded by `MEETING_MINUTES_MAX_WINDOWS` (8, ≈ an eight-hour recording), and when that bites, step 1's coverage notice reports it — which is why that machinery stays. `_minutes_context` no longer caps at `LIMIT 100`. Both entry points (`POST …/minutes` and the SSE `…/minutes/stream`) drain one shared `_minutes_flow`, with a test pinning their fragments together so two paths for one tool cannot drift. `minutes_declines_meeting` moved from `app/main.py` to `app/llm.py` (the generator needs it and cannot import the route module). Progress renders in the tool modal via `bindStreamingToolForms`, reusing `consumeEventStream`; the HTMX POST stays on the form as the no-JS fallback. Original plan: windowed extraction over every chunk, then merge, **in the request, sequentially, with a progress indicator**. This is also the first building block of the proposal's meeting-consolidation scenario, so design it for that rather than as a one-off. Sizing and shape were settled on 2026-09-20; the arithmetic below is the reason, and it is written out because getting it wrong once already produced the wrong design.
      - **How many LLM calls this actually costs.** One window is `MEETING_MINUTES_CONTEXT_CHARS` (16,000, `app/llm.py`) ÷ `chunking.cjk_target_chars` (400, `app/config.py`) = **40 chunks**. At this item's own estimate of 10–15k characters per hour of Chinese speech, a **two-hour** meeting is 20–30k characters ≈ 50–75 chunks ≈ **2 windows**; a four-hour meeting ≈ 100–150 chunks ≈ **4 windows**. Plus one merge call, that is **3–5 sequential calls** — about one to two ordinary chat questions, since a single question already makes 3 (`PERFORMANCE.md` `P3-2`). Step 2 also removes the `LIMIT 100` in `_minutes_context`, which corresponds to roughly a 2.7–4 hour meeting and is therefore *not* the binding constraint at two hours; the 16k budget is.
      - **Do not reuse `QUALITY.md` `Q1-8` option (b)'s "~15 window calls".** That figure is for a **~600-chunk research report**, a different document class entirely. It was imported into this item once by mistake and produced a whole architecture discussion — background job queue, bounded concurrency — for a cost that is roughly 4x smaller than assumed. If you find yourself reaching for a number from another item, re-derive it from this one's inputs first.
      - **Decided: in the request, sequentially.** No job queue and no concurrency.
        - *No queue.* `ingest_jobs.source_id` is `UNIQUE` and a foreign key to `sources`, so it cannot carry a minutes job; `app/worker.py` only calls `process_source`; and `P1-1` scopes `app/jobs.py` deliberately as the single swap-point for an eventual Redis/RQ move. More to the point, the failure costs are not symmetric: losing a queued *upload* is bad, losing a minutes generation means clicking the button again. A queued result would also have to land somewhere for later review, which breaks `U16`'s manual-save model ("the user decides what lands in the outputs shelf").
        - *No concurrency.* At 2–4 windows it buys almost nothing, and the chat endpoint is **borrowed and shared** (`DEPLOYMENT_CONTEXT.md`), so in-flight minutes windows compete with other people's live questions.
        - *Restart condition:* a **second** long-running tool (the proposal's cross-meeting consolidation is the likely one), or a single transcript regularly exceeding ~5 minutes. At that point prefer a **separate** job table over widening `ingest_jobs`, for the `P1-1` reason above.
      - **Progress indicator is required, not conditional on the measurement below.** Decided by the project lead, 2026-09-20: a progress indicator is worth it at one minute as much as at five, so do not gate it on latency. Reuse the streaming plumbing that already exists rather than inventing one — `sse_event` (`app/main.py`) server-side and `consumeEventStream(body, onEvent)` (`app/static/app.js`) client-side are both generic; only `bindStreamingAskForms` is chat-specific. Emit one `status` event per window naming the span being processed (`T1d`'s `transcript HH:MM:SS` labels are exactly the right text), then the existing result fragment. A long-lived response also needs the reverse proxy to tolerate it, so `T1f` below carries the matching interview question about reverse-proxy timeouts.
      - **The one number nobody has measured is per-call latency**, and no code is needed to get it: `generate_meeting_minutes` already passes `call_type="meeting_minutes"`, and `record_llm_usage_event` stores `latency_ms`, `call_type` and `model` in `llm_usage_events` with a `(call_type, created_at DESC)` index. In the deployment: `SELECT model, COUNT(*), AVG(latency_ms), MAX(latency_ms) FROM llm_usage_events WHERE call_type = 'meeting_minutes' GROUP BY model;` — grouped by model because the two chat hosts do not share a latency profile (`PERFORMANCE.md` `P3-2`).
      - **Estimates this rests on, none of them measured:** the 10–15k characters/hour speech rate is this item's own estimate; and post-`T1d` each cue is its own section, so how subtitle text actually packs into 400-character chunks has not been checked. `T1e` (real customer samples) calibrates both, and is cheap — run it before committing to a window size.
    - *Test:* a transcript over the cap must produce the notice — observed failing before the fix.
  - [x] **T1b · Summary and starter-question sampling — done 2026-09-19 with `Q1-8` option (a).** — tracked as [`QUALITY.md`](QUALITY.md) `Q1-8`: summaries read only the first 12 chunks (a transcript's opening), and starter questions sample the end of the newest source. Pointer only; tick it when `Q1-8` option (a) lands.
  - [x] **T1c · Keep speaker labels from WebVTT (S). Done 2026-09-19.** `_rewrite_voice_spans` turns `<v Name>` / `<v.class Name>` into a `Name: ` prefix *before* `_VTT_INLINE_TAG` strips the rest, so the speaker survives into the chunk text where retrieval, the minutes tool and citations can all see it. Zoom-style inline `Name: text` is untouched. `subtitle_no_speaker_labels` is reported as a diagnostic when a transcript carries none. **Existing `.vtt` sources need reindexing to benefit** — recorded under CHANGELOG *升級注意事項*. Original text:  `_extract_subtitles` (`app/ingest.py`) removes every inline tag with `_VTT_INLINE_TAG`, including the voice span `<v Speaker Name>` that Teams-style VTT uses to mark who is talking. The speaker is lost, and with it the main clue for an action item's owner. Rewrite a voice span into a `Speaker Name: ` prefix (allowing the `<v.class Name>` form) before stripping the remaining tags. SRT, and Zoom-style cues that write `Name: text` inline, already keep the name. Existing `.vtt` sources need re-indexing to benefit — say so under CHANGELOG *升級注意事項*.
  - [~] **T1d · Readable citation locations for transcripts and DOCX.** *Transcript half done 2026-09-19; DOCX half deliberately waiting on `A12`.* Each cue is now its own `transcript HH:MM:SS` section, so `_span_label` turns a packed chunk into the time window it covers — the same shape PPTX gets from `slide 1 – slide 2`. Per-cue sections rather than fixed windows means the span always matches the chunk instead of an arbitrary grouping. A file with no parseable cue timing falls back to the previous single `transcript` section and reports `subtitle_no_cue_timestamps`, so an unusual dialect degrades rather than losing text. Shipped together with `T1c` so both chunk-shape changes share **one** reindex. Original text:  Subtitles become one `transcript` section and the DOCX body one `document` section (`_extract_docx`), so every citation location reads `transcript` or `document`. In-app citations still jump to the exact chunk; the problem is any exported deliverable.
    - *Transcripts (S–M):* keep cue timestamps and emit time-window sections (for example `00:12:30–00:15:10`), so chunk labels become time spans the way PPTX slides become `slide 1 – slide 2`.
    - *DOCX (M):* paragraph-ordinal or heading-based labels overlap `A12` — numbered headings such as `一、` or `三、決議事項` are common in minutes. Decide whether to wait for `A12` Phase 1 instead of shipping an interim label scheme that later changes again.
    - Both halves change chunk shape and need re-indexing; eval items that pin evidence to old chunks must be re-checked.
  - [ ] **T1e · (Parked 2026-10-26 — trial cancelled; restart when a customer trial on transcripts is scheduled.)** Pre-flight the customer's real samples (no code).** Before the trial, upload 2–3 de-identified samples from each transcript tool the customer uses (Teams / Zoom / 雅婷 / typed) and read the `A6a` diagnostics: extractor path, warnings, whether speakers and timestamps survived, chunk-token warnings. If the trial's embedding model is e5-family, `python -m tests.inspect_file_tokens <path>` also gives an offline token pre-flight per file.
  - [ ] **T1f · (Parked 2026-10-26 — trial cancelled; restart with the next customer trial, reusing review §10 plus the reverse-proxy question below.)** Deployment-conditions interview (no code).** Owner: the colleague. The questions are in the review's §10 (usage, data, acceptance, speed, delivery format, security, environment, budget), phrased for non-technical respondents. The answers decide which model and serving the trial runs on — and therefore whether structured-output checks like `Q0-3` must be repeated on that model. **One question to add beyond §10 (2026-09-20):** under *環境與預算*, ask whether the reverse proxy in front of the app caps request duration or idle time — `T1a` step 2 holds a response open for the length of a windowed extraction, and a proxy that cuts it produces an unexplained failure rather than a slow success. §10 itself is a reviewed, already-circulated document and is deliberately **not** edited for this; the question lives here.
- **Exit (re-scoped 2026-10-26):** with `T1a`–`T1c` done and `T1e`/`T1f` parked, the single-meeting part closes when the DOCX half of `T1d` lands — scheduled together with `A12` Phase 1, not ahead of it. *Original exit (review §5), kept for history:* T1f answered first; T1a–T1e done before the trial starts.
- [ ] **T2a · Exploration: cross-meeting action-item tracking (not scheduled).** Link a series of meetings and track each action item — owner, due date, and whether/when a later meeting records it as done. This is a **new kind of feature**, not an extension of the minutes tool; the open questions to settle before sizing it:
  - *Structured output:* minutes are free-text notes today. Tracking needs action items as rows (item, owner, due date, status, source citation) — a new table, so `docs/SCHEMA.md` changes.
  - *Identity across meetings:* the same item is reworded in the next meeting; deciding "this is the same item" is an LLM judgment that will sometimes be wrong. Per the project's anti-hallucination priority, **status changes are suggested, never auto-applied** — a person confirms each one, and every status links to the citation it came from.
    - *Decided 2026-10-26: the program drives the match, the LLM only answers a multiple-choice question.* (1) Code retrieves the N most similar open items in scope — deterministic, no LLM. (2) The LLM gets the numbered candidates and returns JSON `{"match": <number or null>, "quote": "<verbatim source sentence>"}`. (3) The server validates: the number must be in the list and the quote must appear verbatim in the source chunk; a failure becomes "undecided" for a person, never a guess (same idea as `QUALITY.md` `Q0-7`). (4) Status is written only after human confirmation. **Native tool calling is not used:** the borrowed vLLM hosts may not enable it and the app has no tool-calling path; if it is ever adopted, probe it per connection like `chat_sampling_support()` and keep the step-3 validation.
  - *Grouping unit (decided 2026-10-26): the notebook.* The app has no tag or folder concept today, and the notebook is already the authorization boundary every route checks. Tracking is item-centric — each item records where it was first raised and every later meeting that mentions it — so no `series` table is needed. *Deliberately not now:* a "meeting series" tag. Restart condition: users routinely mix several series in one notebook and the match candidates get noisy; add it then as a scope filter inside a notebook. Cross-notebook series wait for `C1`.
  - *Execution:* this is the "second long-running tool" named in `T1a` step 2's restart condition; when it is built, prefer a **separate** job table over widening `ingest_jobs` (the `P1-1` reason recorded there).
  - *Extraction shape (decided 2026-10-26):* **schema-constrained extraction, not open-ended NER.** The LLM fills only fixed fields (item, owner, due date, status, source chunk); it does not mine every noun and relation. This keeps the error surface small and each row confirmable by a person.
  - *Storage (decided 2026-10-26):* **SQLite, no graph database.** The relations here are fixed in kind and one or two hops deep (meeting → item ← owner, plus status history), which is ordinary relational data. If a graph shape is wanted, keep it as `entities` / `relations` tables (each row carrying its source chunk) in SQLite; they can be bulk-loaded into a graph store later, so nothing is thrown away.
  - *GraphRAG — deliberately not now.* Open NER + graph DB + graph-first retrieval would add a service to a single-machine POC, an LLM call per chunk at ingest on a **borrowed, shared** chat endpoint, an open-domain entity-resolution problem whose errors steer retrieval to wrong chunks, and a longer citation chain — with no way to prove it helps until `QUALITY.md` `Q1-3` exists. *Restart condition:* real in-deployment questions (from `messages`) show cross-document multi-hop queries that current hybrid retrieval answers badly, **and** `Q1-3` can measure the two approaches side by side.
  - *Primary user (decided 2026-10-26): the project manager* running a recurring meeting series in one notebook. Their questions: who has not reported back on last week's items, what is overdue and by how long, what keeps being pushed to "next week", and what to chase before the next meeting.
  - *Feature set, in priority order (decided 2026-10-26):*
    - **F0 · Meeting date on the source (first step).** Sources only carry an upload time; every feature below needs the date the meeting happened. Schema change → `docs/SCHEMA.md`.
    - **F1 · Action-item table** — item, owner, due date, status, filterable by owner and overdue.
    - **F2 · Decision log** — decisions extracted the same way as items, each with date and citation; shares F1's extraction pass. It also answers the audit question "when was this decided, and where is it written", since the citation chain is preserved.
    - **F3 · Stalled-item flag** — an item raised in N meetings and still open. A count over F1's mention rows once F1 exists.
    - **F4 · Pre-meeting brief** — open items, last meeting's decisions, things to follow up; a one-shot generation that **reads** the tracking table.
    - *Deliberately not now:* **F5** topic timeline (mostly achievable by ordering existing retrieval results by F0's date — revisit after F0); **F6** contradiction detection between decisions (an LLM judgment whose false positives would damage trust; revisit as "suggest for human review" once F2 is stable); **F7** attendee records (depends on transcript format — VTT has speakers, DOCX often does not).
  - *UI placement (decided 2026-10-26):* **a mode switch inside the existing 📝 minutes tool**, not a new tile and not a nested sub-window. A segmented control at the top of the form — `會議紀錄｜擷取待辦｜會前簡報` — keeps the current pick-sources → submit → result flow and click count. Upgrade to a sub-menu only if the modes grow past 4–5. *擷取待辦* outputs a **candidate list** the user confirms row by row; *會前簡報* reads the table. Whether minutes and extraction share one windowed pass (saving a round of calls on the shared endpoint) is decided at implementation. **The tracking table itself lives in a fixed, persistent place in the notebook** (e.g. a 追蹤 section), not in a tool's output — draft its layout against `docs/UI.md` at both widths when T2 is scheduled.
  - *Suggested phasing:* (1) the minutes tool also emits a structured action-item table (S–M); (2) a per-notebook cross-meeting action list with human-confirmed status (M); (3) LLM-suggested "done in meeting X" matches pending admin/user approval (L).
  - *Restart condition:* an enterprise user or customer asks for follow-up tracking, or phase (1) is wanted for its own sake.

---

## Enterprise authentication

### High priority

#### [~] I1 · Enterprise SSO / AD integration
- **Issue:** Customers may expect the app to integrate with corporate identity and, in Microsoft intranet environments, to support "automatic Windows account" login behavior. That behavior is typically Integrated Windows Authentication (Kerberos/SPNEGO, sometimes NTLM fallback) behind AD/Entra/ADFS infrastructure, but implementing raw Kerberos in the FastAPI app would make the product depend on deployment-specific SPNs, keytabs, DNS, browser policy, and domain-join details.
- **Target model:** support standard enterprise SSO at the app boundary. OIDC is the primary path; SAML is the compatibility path; trusted reverse-proxy header mode lets a customer-owned gateway/IIS/Apache/Nginx/identity proxy perform Kerberos/IWA/SAML/OIDC authentication and pass only a verified identity to the app. Local login remains available for break-glass admin unless explicitly disabled per deployment.
- **Authority:** detailed product direction, security rules, and customer discovery questions live in [`AUTHENTICATION.md`](AUTHENTICATION.md).
- **Guardrails:**
  - Do not treat AD integration as plain LDAP login; LDAP bind does not provide browser silent SSO.
  - Never trust identity headers from arbitrary clients. Header auth is valid only behind a controlled reverse proxy that strips inbound identity headers and sets verified values, and needs a concrete app-side trust check (localhost/internal-network binding **plus** a proxy shared secret or mTLS), not a topology assumption alone.
  - External identities must map to local users before data access so existing per-user/per-notebook authorization remains intact.
  - Group-to-admin mapping must be explicit and auditable.
  - Store the OIDC client secret with the existing `app/security.py` Fernet pattern (or env/`config.toml`-only at first); never in audit metadata. Rotating `NOTEBOOKLM_SECRET` invalidates DB-stored encrypted secrets.
  - Disable or clearly flag `/admin/users` password reset for SSO-provisioned accounts — a reset password silently re-opens local login around IdP deprovisioning.
  - Repo sync: external-identity persistence updates `SCHEMA.md`; new `/auth/*` routes go into `ROUTES.md`; login/SSO copy goes through the i18n catalog (`I18N.md`).
  - Keep local break-glass admin available unless a deployment explicitly opts out.
  - Document the MVP lifecycle limits (login-time-only group mapping, no server-side session revocation, no IdP logout) as known limitations in `AUTHENTICATION.md` — they are accepted POC trade-offs, not security promises.
- **Phased:**
  - [x] I1a — Customer discovery + trusted reverse-proxy header mode. **Done.** Deployment-disabled-by-default trusted header auth for customer-owned SSO gateways: configurable header names, proxy shared-secret check, external identity persistence (`provider + subject -> users.id`), local user auto-provisioning, group-to-role mapping at login, an optional source-IP allowlist (`trusted_header_allowed_ips`, defense-in-depth on top of the shared secret), audit events, and local-password reset/change blocking for SSO-linked accounts. This is the smallest piece that satisfies "automatic Windows account" login in every topology, including on-prem-AD-only deployments.
  - [x] I1b — OIDC. **Done.** Configurable issuer/discovery, client credentials, callback, token validation (`iss`/`aud`/`exp`/`nbf`/`iat`/`nonce`, JWKS signature verification), local user linking/provisioning by provider + `sub`, group-to-role mapping, local-password guardrail reuse, and audit events without tokens/codes. Requires an OIDC-capable IdP (Entra ID, ADFS, Keycloak). **Follow-up:** add PKCE — the app is a confidential client (state + nonce + client secret already cover authorization-code interception), so PKCE is defense-in-depth and OAuth 2.1 alignment, not a fix for an open hole.
  - [ ] I1c — SAML service-provider support when a customer IdP requires it: metadata, ACS endpoint, signed assertion validation, attribute mapping, group-to-role mapping, and audit events. Python SAML libraries pull in native `xmlsec` dependencies (a real Docker-image cost) — keep this strictly customer-driven.
  - [x] I1d — Admin/operator documentation and diagnostics. **Done.** `/admin/auth` shows current auth modes, static SSO configuration health checks, trusted-header/OIDC mapping summaries, and operator pointers to audit rejection reason codes. SSO-linked users now keep admin role authority with the IdP/proxy group mapping; local admin role toggles are blocked for external accounts.

---

## Collaboration and sharing

### Medium priority — sized, not scheduled

#### [ ] C1 · Notebook and output sharing
- **Issue:** every notebook belongs to exactly one user, and authorization is uniformly "owner only". `get_notebook(conn, notebook_id, user_id)` (`app/main.py`) raises 404 unless `notebooks.user_id` matches, and it has **38 call sites**; `app/main.py` holds about **60 more SQL statements** filtering on `user_id = ?` (mostly `sources`, `notes`, `messages`, `conversations`, `chunks`); and retrieval scopes all three candidate paths by the caller's `user_id` — the Chroma `where` filter (`build_where` in `app/vector_store.py`), the keyword SQLite scan, and the Chroma-down fallback scan (`app/retrieval.py`). Enterprise use asks for sharing early — the meeting-consolidation scenario in the 2026-09-11 enterprise-workspace proposal needs a project lead to confirm what an organiser prepared — and today the only path is an exported file.
- **Why it is not small:** the uniform owner-only rule is what makes today's authorization easy to reason about. Sharing replaces one question ("is this mine?") with a role matrix, and any route classified wrongly becomes an IDOR. Each individual code change is small; the cost is reviewing every site and proving the matrix with tests.
- **Options, smallest first.** Sizes are indicative, from a static read of the code on 2026-09-11 — re-estimate after C1b's first PR:

  | Option | What it gives | Main work | Indicative size |
  |---|---|---|---|
  | **C1a · Share a saved output (snapshot)** | Owner shares one saved note/report read-only with named users | a `note_shares` table, one read-only viewer route, a "shared with me" list, grant/revoke audit events. Does **not** touch retrieval or notebook routes. | S · ~2–4 days |
  | **C1b · Read-only notebook membership** | Members browse sources, open previews, ask questions in their own conversations, read the outputs shelf; no upload/delete/edit | a `notebook_members(notebook_id, user_id, role)` table; replace `get_notebook` with an access helper that takes the required level (`read` / `write` / `owner`) and classify all 38 call sites; review the ~60 `user_id` filters (most must scope by the authorised notebook and its owner, not the caller); run retrieval with the notebook owner's id **only after** the access check; hide mutation controls; settle the decisions below | L · ~2–4 weeks, dominated by review and the authorization-matrix tests |
  | **C1c · Group grants** | Share with an SSO group instead of named users | resolve membership from `external_identities.groups_json`. That column is a **login-time snapshot**: a user removed from a group keeps access until their next login, and local accounts have no groups. | M on top of C1b · ~3–5 days |
  | **C1d · Editor role** | Members can upload, delete, and edit notes | ownership of uploaded sources, deletion rights, conflicting note edits (today last write wins), audit attribution | XL · not estimated; customer-driven only |

- **Decisions C1b cannot skip:** (1) whether a member's saved outputs go to the shared shelf or a private one; (2) whether member actions may write the notebook's derived caches (`notebooks.suggestions_json`, the briefing) — those are writes to a row the member does not own; (3) whether shared notebooks appear in global search (`U9`) and in exports; (4) how an owner picks users without every user being able to enumerate the user directory (admin-assigned, or exact-email match); (5) what happens to members when the owner's account is deleted (today `ON DELETE CASCADE` removes the notebook); (6) whether read access is audited — `E1` already lists read-access audit as waiting for a customer requirement.
- **Guardrails:** one access helper is the only way a route resolves a notebook; never trust a notebook/source/chunk/note id from the request without resolving it through that helper; ship an authorization-matrix test (every notebook route × owner / member / non-member, plus a cross-notebook id-substitution case) and see it fail before trusting it; record grant/revoke in `audit_events`; update [`SCHEMA.md`](SCHEMA.md) and [`ROUTES.md`](ROUTES.md) in the same change.
- **Recommended sequencing:** C1a first if a customer needs in-app review of a deliverable — it covers "the lead confirms what the organiser prepared" without widening notebook access. C1b only when a customer needs several people working from the same live notebook. Its first PR should centralise the access check behind the helper with today's owner-only behaviour kept bit-identical; that PR is worth landing on its own because it shrinks the review surface for every later route.
- **Restart condition:** a customer — starting with the meeting-transcript trial — asks for review or collaboration inside the app rather than through exported files.

---

## UX improvements

### High priority

#### [x] U1 · Ask without a full page reload (HTMX partial swap)
- **Issue:** Ask was `POST → 303 → full page re-render`: screen flash, scroll reset, three panes re-rendered per question.
- **Fix:** **Done.** The ask form now `hx-post`s and swaps only the messages pane (`_messages.html`); the URL updates via `HX-Push-Url`; non-JS fallback keeps the redirect. Prerequisite for U2 (streaming).

#### [x] U2 · Streaming responses (SSE)
- **Fix:** **Done.** Asking posts to a streaming endpoint from the enhanced UI. Retrieval/generation status arrives incrementally; after E2, provider answer text is deliberately buffered and classified, then emitted as one final answer event before the saved message swaps into the normal Markdown/citation/follow-up rendering path. This prevents a late/truncated structural abstain marker from leaking earlier text. Same item as [`PERFORMANCE.md` P3-1](PERFORMANCE.md).

#### [x] U3 · Citation → source highlight
- **Done.** Clicking a `[N]` citation chip now opens the source preview drawer scrolled to and flashing the exact cited chunk (`#preview-chunk-{id}`), plus flashes the matching left-pane source row. Required carrying the chunk row id through `merge_candidates` → `citation_payload` (`chunk_id`); older messages stored before this field gracefully fall back to expanding the inline snippet.

#### [x] U4 · Traditional Chinese UI
- **Issue:** UI strings were English while the user base and content are Chinese.
- **Fix:** **Done.** Templates, JS strings (thinking bubble, confirms, loading texts), and user-facing server messages are Traditional Chinese. (Originally hardcoded zh-TW; since superseded by the U15a i18n catalog — copy now resolves through `t()`/`window.I18N`, see [`docs/I18N.md`](I18N.md).)

#### [x] U5 · Conversation management
- **Fix:** **Done.** Conversation menu supports renaming the active conversation, shows message counts and relative update times, and keeps the active row visually distinct.

#### [~] U16 · Studio information-architecture restructure (tools launcher + outputs shelf)
- **Phases 1–2 done** — tools tile grid, slim briefing strip, suggestions relocated to chat, and typed outputs shelf. Phase 3 is optional and remains unscheduled.
- **Original issue:** The Studio (right pane) stacked one always-on card per generator and mixed **generators (actions)** with **outputs (artifacts)**, so every new AI feature added another card and made the column longer.
- **Implemented model:** separate **tools** from **outputs**, so adding a feature = +1 tile, not +1 always-on card.
  - Briefing → a slim one-line expandable strip (it's ambient context, not an action).
  - **Tools** → a compact tile grid; each generator is a tile that opens its config in the existing `preview-modal` drawer (`open-preview`/`close-preview`), runs, and writes its result to the outputs shelf.
  - **Outputs / Notes** → one unified artifact shelf: every generated result (compare, minutes, study guide, …) + pinned answers, each with a type badge, collapsible, editable (U8), exportable.
  - Relocate **Suggested questions** out of Studio into the chat area (empty state / follow-up chips) — it's a chat-entry aid, not a Studio artifact.
- **Reuses existing infra:** the `notes/add` save path + `#studio-notes` refresh and the `preview-modal` Alpine pattern already exist. Mostly a template/CSS reshuffle plus a few thin routes. No build step.
- **Phased (tick as done):**
  - [x] Phase 1 — **Done.** The four generators collapsed into a **Tools** tile grid (`_studio_tools.html`); each tile opens its config in the `preview-modal` (`_tool_panel.html`); Briefing is now a slim expandable strip; Suggested questions moved to the chat empty-state. **All generators now use manual save** — the result is shown with a shared save-to-notes button (`_save_note_button.html`), the user decides what lands in the shelf (no auto-save). New routes: `GET /_tools`, `GET /tools/{kind}`, `POST /artifacts/{kind}`; dead `GET /_compare`/`/_minutes`/`/_suggestions` partial routes + `_compare.html`/`_minutes.html` removed.
  - [x] Phase 2 — **Done.** Notes are now an **outputs shelf**: every entry carries a persisted type (`notes.kind`, allowlist `NOTE_KINDS` in `app/main.py`) rendered as a `.tag` badge, plus a client-side type filter (Alpine, `x-cloak`'d so a JS-less client just sees every entry). Saving from a tool passes its kind through `_save_note_button.html`; pinning writes `pinned` from its own route, and `SAVABLE_NOTE_KINDS` keeps a saved artifact from forging that badge. Pre-existing rows are classified once by `_backfill_note_kinds` (`app/db.py`) — exact for pinned via `source_message_id`, best-effort by the historical title prefixes for tool outputs. Exports carry the type label too. *(The other Phase 2 clauses — all generators saving here, inline edit — already landed in Phase 1 and U8; the type layer was the remaining gap.)*
  - [ ] Phase 3 *(optional)* — tabbed or fully-collapsible Studio if the tile grid itself grows large.
- **Note for new AI features:** A4/A5 and later generators should be implemented as **tools (tiles) writing to the outputs shelf**, not as new stacked cards.
- **Design reference:** broader Studio/reporting paradigms are kept in [`PRODUCT_DESIGN_NOTES.md`](PRODUCT_DESIGN_NOTES.md). Only the checkboxes above are scheduled `U16` work.

### Medium priority

#### [x] U6 · Upload feedback & batch size
- **Fix:** **Done.** The compact upload card shows selected files, file sizes, total size, configured batch limit, and a clearer over-limit message before upload.

#### [x] U7 · Answer action row — copy
- **Fix:** **Done.** Copy button on every assistant message (copies the raw Markdown; transient ✓ feedback). Regenerate / expand-all-citations remain todo.

#### [x] U8 · Editable notes
- **Done.** Each note in the shelf has an inline **編輯** toggle (Alpine) revealing a title + content (Markdown) form; saving `POST /notes/{id}/edit` updates in place and re-renders the shelf. Add/pin/delete unchanged.

#### [x] U9 · Global search
- **Fix:** **Done.** `/search` searches the signed-in user's notebooks, source filenames/summaries, conversation titles, and notes using scoped SQLite `LIKE` queries.

#### [x] U10 · Mobile / responsive pass
- **Baseline done.** The app supports a usable narrow viewport without changing the desktop workspace model: the topbar/nav wraps cleanly, the three-pane workspace stacks at tablet widths, modals fit within mobile viewports, Eval tabs scroll instead of wrapping awkwardly, forms/actions collapse to full-width controls where needed, and table/card-heavy admin pages keep their existing `data-label` mobile presentation.
- **Follow-up done (2026-06-20, UX review H1):** mobile workspaces now show a segmented pane switcher (來源 / 對話 / 工作台, default 對話) at narrow widths. The desktop/tablet workspace model is unchanged, and no-JS fallback still shows the stacked panes.

### Polish

#### [x] U11 · Dark mode (CSS variables are ready)
- **Done.** Per-user theme (`users.theme`: `system` | `light` | `dark`) chosen on `/account` (`POST /account/theme`, allowlist `THEME_CHOICES` in `app/main.py`). `light`/`dark` render server-side as `<html data-theme>` so they work without JS; `system` is resolved before first paint by a synchronous inline script in `base.html` that also follows live OS changes.
- Implemented **purely as a token layer**: one `[data-theme="dark"]` block overrides the `:root` variables and no component rule branches on theme. Getting there meant tokenising the last hardcoded colours (`--on-accent`/`--on-danger`, `--accent-2`, `--accent-soft-2`, `--accent-wash`, `--glass`, `--scrim`, `--placeholder`, `--chip-neutral-*`, `--code-*`) — zero hardcoded hex remains outside the token blocks. Light-mode computed values are unchanged. The only theme-duplicated rule is the `select` chevron (a data-URI SVG whose stroke can't read a variable). Contract written up in [`UI.md`](UI.md) §1.1.
#### [x] U12 · Onboarding empty state (3-step "upload → wait → ask" guide)
- **Fix:** **Done.** Empty chat state now shows a compact three-step upload → index → ask guide.
#### [x] U13 · Accessibility pass (focus rings, aria labels, Esc to close modals)
- **Done.** Added skip navigation, active-nav `aria-current`, modal focus targets/return behavior for source/tool preview and audit metadata dialogs, explicit menu expanded state, Eval tab roles/selected state, accessible labels for compact chat actions, and reduced-motion handling. Existing focus-ring token remains the global focus treatment.
#### [x] U14 · Friendlier error messages (no raw exception strings in chat)
- **Fix:** **Done.** Chat and Studio generation errors now show user-facing messages while raw provider/exception details stay in logs and metadata.
#### [x] U15a · i18n foundation (deployment-level locale)
- **Original scope:** U4 had hardcoded zh-TW strings directly in templates / `app.js` / server messages. The scoped first pass was a message catalog, template/JS helpers, and a config-driven deployment locale covering high-churn surfaces; the implementation below is the completed result.
- **Complete (2026-06-19).** Dependency-free catalog (`app/i18n.py`) + `t()` Jinja global + `window.I18N` (base.html) + `tr()` in `app.js` + `[ui].language` config (`NOTEBOOKLM_UI_LANGUAGE`, default `zh-TW`). Shared/high-churn copy was migrated across nav, chat/Studio states, server errors, upload/settings hints, audit, and Eval Workbench chrome, plus status label maps, global aria-labels (L3), and the settings bilingual label (L4). This was a **foundation, not a complete extraction**: legacy inline zh-TW template prose remains and must be inventoried/extracted before a second locale can claim full coverage. Hybrid eval naming keeps `Eval Set`/`Eval run`/`Run`/`Baseline`/`Candidate` and Recall/MRR/Profile/chunk/embedding/RAG as domain terms. Only `zh-TW` is populated. **Full reference + current exceptions: [`docs/I18N.md`](I18N.md).** Phase-by-phase landing log is in [`docs/archive/2026-06-19-UX_REVIEW.md`](archive/2026-06-19-UX_REVIEW.md).

#### [ ] U15b · `en` locale + admin system-locale and per-user locale controls
- U15a left the **catalog `zh-TW`-only** and the locale **deployment-level** (env/file, process-global). U15b makes language selectable in the product:
  - **Admin sets the system default locale from the UI** (System settings), persisted (not just `NOTEBOOKLM_UI_LANGUAGE`), applied to users who haven't chosen their own.
  - **Each user sets a personal locale** on their account page, applied to their own session and overriding the system default.
- Work required (full design in [`docs/I18N.md`](I18N.md) "Planned" section):
  1. Populate an actual **`en`** catalog (foundation ships only `zh-TW`).
  2. Inventory/extract the remaining inline zh-TW template copy, then make the
     **status label maps locale-aware** (`SENSITIVITY_LABELS` / `RUN_STATUS_LABELS` /
     `EVAL_RESULT_STATUS_LABELS` / `source_status_labels` are single-locale today).
  3. **Persistence**: per-user `locale` column on `users` + a system-locale setting (schema change → update [`SCHEMA.md`](SCHEMA.md)). Resolution: user → system → `DEFAULT_LOCALE`.
  4. **Request-scoped resolution**: `t()` reads global `config.ui.language` today; per-user needs locale resolved per request (e.g. a `contextvar` from the signed-in user) so `t()`/`js_messages()` use the request's locale.
  5. **UI affordances**: language control in System settings (admin) and the account page (per-user).
  6. **Tests** across HTMX partials (each fragment localises under the request's locale).
  7. Extract the documented inline exceptions in [`docs/I18N.md`](I18N.md) if they must translate.
- Keep LLM prompt-language rules separate from UI i18n; prompts control model output language and are not display copy.

#### [x] U17 · Meaningful topic-focused source comparison
- **Historical issue:** the compare tool used to expose a **聚焦重點 (focus)** free-text input, but comparison still used each source's thin 2–4-sentence summary. The topic changed the prompt without changing the evidence, so output barely changed and the UI field was removed.
- **Implemented behavior:** the field is restored as an optional **比較主題**. A blank topic preserves summary comparison. A non-empty topic runs the existing retrieval pipeline sequentially once per authorised source with `source_ids=[that source]`, then compares the retrieved chunks instead of summaries. The active low-confidence threshold marks a source as having no sufficiently relevant topic evidence; the compare prompt must report that absence rather than infer a position.
- **Output semantics:** both modes request **共同點 / 差異 / 待釐清**, omitting empty sections. Compare explicit terms by dimension and cite source evidence; do not treat different projects/versions or missing evidence as contradictions. Unknown relationships and possible inconsistencies require qualified explanations and confirmation questions, not verdicts. These are prompt-level guardrails, not automatic project/version verification or exhaustive document diffing; see `RETRIEVAL.md`.
- **Source traceability:** an application-owned legend maps the model's `[n]` source IDs to filenames and input evidence status/counts, retained in saved notes and exports. Prompt rules require each bullet to identify supporting sources and label subset-only shared points explicitly; input coverage is not a promise of complete model-output coverage. A real route → compare prompt → save → export test pins the numbering contract.
- **Bounded work:** topic mode accepts 2–3 authorised sources. Four or more are rejected before retrieval because each source adds query rewrite, embedding, vector/keyword search, and rerank calls. Summary mode accepts 2–10 authorised sources in a single comparison call; eleven or more are rejected before generation. The summary cap limits aggregate input and report complexity, but is not a guarantee that every endpoint's context window is sufficient. These fixed product limits are intentionally not configurable yet; reconsider them based on customer feedback.
- **Validation boundary:** representative customer documents can measure product usefulness later, but they are not an implementation prerequisite. Route/prompt tests pin per-source scoping, authorization, summary fallback, low-confidence handling, and the three-source topic / ten-source summary caps. Browser verification must also submit an over-limit selection: the comparison result pane opts into displaying HTTP 400 HTML validation fragments, because HTMX otherwise leaves them invisible. The HTTP error status and the user's selections/topic are preserved.
- **Later extension:** section-focused comparison can follow once ingestion preserves stronger section metadata (DOCX/HTML headings, PPTX slide titles, PDF page ranges, spreadsheet sheet/table names). Until then, topic retrieval is the safer v1.

#### [x] U18 · Timestamps in the viewer's local time
- **Done 2026-12-25, option (a).** `local_time()` (`app/main.py`) renders `<time datetime="…Z" data-local-time="…">` with the text in labelled UTC; `localizeTimes()` (`app/static/app.js`) rewrites it from the `datetime` attribute on load and after every HTMX swap, so a repeat pass cannot shift it twice. The usage contract is in [`UI.md`](UI.md) §3.12. Beyond the surfaces listed below it also covers `/admin/feedback`, the vector-health times on `/admin/index`, and *Tested at* on `/settings`. The feedback page's start-date filter now begins at the viewer's midnight, so it agrees with the dates in its table. The existing text formats were kept instead of `toLocaleString()`. Held by `tests/test_local_time.py`.
- **Deliberately not done:** a per-user timezone (b) and a deployment timezone (c). Revisit (b) only if server-rendered output must be local without JavaScript, e.g. exports.
- **Remaining gaps:** (1) `relative_time()` falls back to the raw **UTC date** once an entry is older than 7 days, so old rows in the conversation list and search results can still be one day off. (2) Exported Markdown still carries unlabelled UTC stamps (see *Note* below).
- **Original issue:** every stored timestamp is UTC (SQLite `CURRENT_TIMESTAMP`) and is rendered **raw**, so a zh-TW user sees times 8 hours behind their clock. It was invisible while surfaces showed dates only; it became visible once the outputs shelf started showing minutes (2026-07-25) and it will get worse as more surfaces show times.
- **Affected surfaces (before the fix):** outputs shelf (`_notes_section.html`), audit log (`admin_audit.html` — date + time), eval run/set/list pages (`admin_eval_run.html`, `admin_eval_set.html`, `admin_evals.html` — full stamps), notebook cards (`home.html`), user admin (`admin_users.html`). `relative_time()` in `app/main.py` is **already correct** (it parses as UTC and computes a delta), so anything using it is unaffected — that is also the cheapest interim mitigation for a surface that only needs recency.
- **Options:**
  - **(a) Client-side conversion (recommended).** Emit machine-readable UTC in a `datetime` attribute (`<time datetime="2026-07-25T14:35:54Z">`) and let a small `app.js` pass rewrite the text via `toLocaleString()`. No schema, no config, correct for every viewer including DST, and one place to change. Degrades to the raw UTC stamp without JS — so keep the visible fallback explicitly labelled UTC.
  - **(b) Per-user timezone setting.** A `users.timezone` column plus an account-page control, resolved per request. `users.theme` (U11) is the working precedent for the persistence + account-control shape, and this pairs naturally with `U15b`'s per-user locale. Costs a schema change and request-scoped resolution; only worth it if server-rendered output must be correct without JS (e.g. exports).
  - **(c) Deployment-level timezone config.** One `[ui].timezone` value. Cheapest, wrong for any multi-region deployment; acceptable only for a single-office install.
- **Note:** exported Markdown (notes/chat) also carries raw stamps — decide whether exports follow the viewer's zone or stay UTC (UTC is defensible for an archival artifact, but say so in the file).

---

## Admin evaluation workbench

### High priority — unlocks blocked retrieval / tuning work

#### [x] E1 · In-deployment eval workbench (private customer data stays in place)
- **Original issue:** Several quality/performance items were blocked on representative customer-style eval data (`QUALITY.md` Q0-2 / Q1-1 / Q1-2 / Q1-4, `PERFORMANCE.md` P3-2). Customer source data may be unable to leave the deployment, so the app needed an admin-only way to build and run evals **inside** the customer's environment.
- **Target model (implemented):** an admin creates eval sets from already-indexed DB data, runs retrieval/profile experiments with visible progress and optional answer/citation judging, compares every run historically, applies/rolls back approved runtime-safe parameters, and exports sanitized settings/reports for the implementation team.
- **Guardrails:**
  - Generated candidate questions are suggestions only; admins must review/approve/edit before they become ground truth.
  - Each run stores immutable retrieval-profile and E2 domain snapshots, aggregate metrics, and per-question results. Do not claim an eval-set/LLM-settings snapshot unless those fields are explicitly persisted in a future schema change.
  - Runtime-safe parameters can be applied immediately; index-affecting parameters (chunk sizes, overlap, embedding model/prefix/dimension) must be shown with strong Reindex warnings and should not be silently applied. Embedding-dimension changes use the completed `/admin/index` migration flow (O0), never Clear/Rebuild.
  - Export has two modes: sanitized profile/report (settings + aggregate metrics, no source text) and full internal report (questions, expected evidence, failures; for in-environment or explicitly approved sharing only). Full internal report exports must be recorded in the durable audit trail.
- **Phased (tick as done):**
  - [x] E1a — **Done.** Schema + admin shell landed: `eval_sets`, `eval_items`, `eval_runs`, `eval_results`, `retrieval_profiles`; `/admin/evals` shows the active baseline profile, eval sets, and historical run list. This creates the audit trail before any tuning UI exists.
  - [x] E1b — **Done.** Eval-set builder + retrieval runner landed: admins can add approved questions against existing notebooks/sources, generate draft candidates from indexed chunks, approve/delete items without losing scroll position, delete eval sets, queue background runs, watch progress (`queued/running/succeeded/failed`, current item/total/current step), and inspect persisted Recall@k, MRR, top score, low-confidence rate, latency, error counts, expected evidence, compact retrieved snippets, miss diagnosis, and per-question hit/miss/unscored/error status. LLM-assisted authoring/judging subsequently landed in E1e.
  - [x] E1c — **Done.** Profile comparison + apply/rollback landed. A runtime active-params layer (`ACTIVE_RETRIEVAL_PARAMS` in `app/retrieval.py`) now backs the retrieval path: admins author candidate profiles (7 runtime-safe params), run an eval set against any profile via an isolated per-run override (the runner applies the run's frozen snapshot, not live config), compare two succeeded runs of the same set (param diff + metric diff + per-question improved/regressed), then **apply** a profile to live chat retrieval (persisted via `retrieval_profiles.is_active`, reloaded on startup) or **roll back** by applying a previous profile. Index-affecting profiles (`requires_reindex = 1`) are refused at apply. Routes: `/admin/evals/profiles` (create/delete/apply), `/admin/evals/compare`.
  - [x] E1d — **Done.** Export + audit foundation landed. Retrieval profiles can be exported as sanitized JSON; eval runs support sanitized JSON (no questions/evidence/retrieved snippets/domain text/answers/judge rationale) and a CSRF-protected confirmed POST for full internal JSON. Full reports can include questions, evidence, diagnostics, retrieved snippets, generated answers, judge details, and the frozen domain snapshot. A durable `audit_events` table and `/admin/audit` viewer record exports plus high-risk admin actions without copying those payloads into audit metadata.
  - [x] E1e-1 — **Done.** LLM-assisted eval authoring landed as a draft-only flow: admins can generate candidate questions from selected indexed sources, request answerable / cross-lingual / unanswerable item types, review item type, reference answer, expected substrings, and source/chunk grounding, then approve manually. Generated metadata records compact origin/model/prompt-version/source ids without copying prompts or source text. The deterministic chunk-based generator remains available as a no-LLM fallback.
  - [x] E1e-2 — **Done.** Answer-quality and citation judging (route A, comparative/structured). Opt-in per run (`judge_enabled`, default off, ~2× LLM cost): each item runs the deterministic score gate, then — unless it abstains there — generates an answer; generation may also abstain through the structural marker. Answered items are LLM-judged for answer quality, groundedness, and citation correctness, while abstain correctness is deterministic. Answer-quality correctness is discarded as `not_applicable` when no reference answer exists. The former `substring_hit_rate` answer anchor was withdrawn because it incorrectly reused retrieval-evidence substrings. Judge metrics are shown **separately** from Recall/MRR and labelled a reference signal, not ground truth. A single item's generate/judge failure is isolated and never fails the run; `judge_enabled=0` regresses to retrieval-only behaviour. Generated answers/judge details appear only in audited full internal exports. **Implementation record:** [`E1E2_ANSWER_JUDGING_PLAN.md`](archive/E1E2_ANSWER_JUDGING_PLAN.md); current caveats: [`QUALITY.md`](QUALITY.md) Q1-6.
  - [x] E1f — **Done.** Eval tuning guide landed as `/admin/evals/help` and as a first-class tab in the Eval workbench. It converts the internal tuning PDF/discussion into HTML covering: when to tune parameters vs fix Eval items, symptom -> likely cause -> parameter guidance, profile experiment workflow, starter profiles, non-runtime-safe changes that require reindex, and the role of domain hints / answer policy. The PDF remains optional/shareable, but the product source of truth is now HTML so labels stay aligned with the live profile UI.
  - [x] E1g — **Done.** Warns on the compare page when two runs were served by different chat models. The data and the diff already exist: `compare_runs_context` (`app/evals.py`) diffs every `LLM_SNAPSHOT_LABELS` key between the two runs' `llm_snapshot_json` and flags each changed row, and `admin_eval_compare.html` renders them with `diff-changed`. What is missing is **prominence**. (An earlier draft of this item said the table sits *below* the metric diff; it does not — it is the second of five sections, above the metric tables. The gap is not order.) A changed chat model renders as one highlighted row in a seven-row table, which is visually identical to a changed row in the **profile parameter** table directly above it — and there a change is the *expected* thing, since it is what the comparison is for. So the one difference that invalidates the comparison looks exactly like the difference the page exists to show. Chat runs on two switchable machines and switching is normal operation ([`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md), 2026-09-17 addendum), so this is a routine case, not an edge one. **Scope, deliberately small:** when `chat_model` or `embedding_model` differs between the two runs, show a caveat in the page header — before any table — naming which one changed and saying the metric diff below cannot be attributed to the profile change alone. No new schema, no new capture, no blocking, no new CSS (`.warn` already exists). New copy goes through `app/i18n.py` per [`I18N.md`](I18N.md). **Test:** two runs differing only in the `chat_model` of their stored snapshot must render the caveat, and two runs sharing it must not — observed failing first, per AGENTS.md. **Why it matters:** `QUALITY.md` `Q1-3`, `Q1-5` and `Q1-6` all now carry a "check the snapshot before comparing" discipline; this makes the tool enforce what those items currently ask a person to remember. **Raised:** 2026-09-19, from the re-evaluation of the "serving side is fixed" premise. **Landed 2026-09-19:** `COMPARABILITY_CRITICAL_KEYS` (`chat_model`, `embedding_model`) drives a `serving_changed` list in `compare_runs_context`; the header renders a `.warn` naming the field that moved. Everything else in the snapshot — sampling shape, output-cap field, structured output — deliberately does **not** warn, since those are the experiments the workbench exists to run and a warning on them would be tuned out. Held by `test_compare_warns_only_when_the_serving_model_changed`, which asserts both halves.
- **Recommended next implementation round:** E2's product capability is implemented; its customer-quality validation remains under Q1-5 and is blocked on Q1-3's customer-approved, in-deployment Eval Set workflow. Further audit expansion should wait for customer requirements, e.g. explicit read-access audit for source preview/result viewing. Applying index-affecting parameters is now unblocked — O0 provides the safe reset/Reindex workflow — but still needs its own UX before profiles may change chunking or embedding settings.

#### [x] E2 · Notebook domain hints and answer policy — product capability complete
- **Issue:** Some "inaccurate" answers are not fixed by retrieval-weight tuning alone. Domain-specific aliases, abbreviations, internal product names, and deployment-specific answer rules may need to be available at the notebook level so query rewrite can find the right evidence and final answers follow the customer's rules.
- **Target model:** each notebook can carry bounded, structured **domain hints** (term/synonyms/definition/query expansion/answer note) plus a concise **answer policy**. Hints improve retrieval/query rewrite; policy controls final answer behavior. Neither should become an unbounded extra knowledge base.
- **Default spreadsheet-aggregation policy (transition guard until `A6d`):** the application-level guard states that spreadsheet sources support row lookup and semantic search but not reliable counting/summing/ranking — aggregate questions over sheet sources get an explicit caveat instead of a confidently computed number. It has higher priority than owner-authored policy and is removed only when `A6d` supplies reliable aggregation.
- **Guardrails:**
  - Keep hints structured and size-limited; avoid one giant free-form prompt pasted into every LLM call.
  - Query expansion fields can influence rewrite/retrieval; answer policy fields can influence final answer wording. Do not mix the two blindly.
  - Treat hints/policy as potentially sensitive. Sanitized exports and audit metadata should store identifiers/counts/summaries, not full prompt or proprietary keyword text.
  - Validate with the Eval Workbench: compare the same Eval Set with and without hints, and verify improvements do not come from false-positive evidence matches.
- **Phased:**
  - [x] E2a — Schema + notebook admin/editor UI for domain hints and answer policy. Owner-only CRUD, bounded forms, audit-safe metadata, serialized revisions, and case-insensitive DB uniqueness are implemented.
  - [x] E2b — Feed domain hints into query rewrite / retrieval expansion with explicit limits. No re-index or extra LLM call is used; live and frozen-run limits are covered independently.
  - [x] E2c — Feed answer policy into final answer prompting without treating it as source evidence. Policy/notes remain bounded user-role JSON; the structural `[[RAG_ABSTAIN]]` marker is classified from the bounded full provider completion before SSE/persistence/export and rendered through `chat.abstain`.
    - **Carried in from E1e-2 (deliberately deferred, 2026-07-25):** replace the literal refusal sentence in `SYSTEM_PROMPT` with a **structural refusal marker** the app renders as localized copy (`i18n.t("chat.abstain")`), in both the streaming and non-streaming answer paths.
      - **Implemented with E2c:** both answer paths now use the structural marker and parse it before output/persistence; the localized refusal contract is covered by focused tests. The existing low-confidence score gate remains a separate, localized app-side refusal.
  - [x] E2d — Eval Workbench comparison path for "with hints" vs "without hints" runs. Independent flags, policy+judge prerequisite, immutable/canonical run snapshots, old-run fallback, and the baseline/hints/policy/combined mode matrix are implemented. Customer judged-run evidence remains a Q1-3/Q1-5 activity, not missing product code.
  - [x] E2e — Export/audit boundaries for hint/policy changes and exports. Sanitized output exposes content-free summaries and a version fingerprint; full internal export is a CSRF-protected confirmed POST with high-sensitivity audit. Route-level tests pin that neither domain text nor raw version token reaches sanitized export/audit metadata.
- **Quality reference:** see `QUALITY.md` Q1-5. Q1-3/customer Eval Set work remains **PENDING**; no customer data has been exported and no LLM-generated draft policy changes that decision.

#### [ ] E3 · In-product answer feedback, harvested into eval items

- **Why now:** `Q1-3` (a representative eval set) is the last substantive blocker on dropping "proof of concept" (`SECURITY.md`), and the field constraints recorded in [`QUALITY.md`](QUALITY.md) `Q1-3` rule out the obvious approach: the business users trialling the app have no time to author questions and expected answers, most source data cannot leave the deployment, and results cannot be carried out. The remaining path is to let the eval set **grow out of ordinary use** — one click at a time, inside the customer's environment.
- **What it is not.** Feedback **cannot validate a parameter change.** Each rating comes from a different question, a different moment, and a different user's expectations; "fewer bad ratings this week" is an uncontrolled comparison and would repeat the blind-tuning problem in a new costume. Feedback does two things: **it tells you which stage of the pipeline is failing**, and **it produces eval items**. Before/after comparison still runs through the Eval Workbench on a fixed set. Say this on the admin page itself, so the numbers are not read as a quality trend.
- **Rating scale — defined by what the user would do with the answer**, not by how they felt about it (a neutral "fine" collects clicks and no signal):
  - 可以直接採用
  - 方向對但不完整
  - 不能用
- **Reason tags** (multi-select; shown for any rating, expected mostly on the lower two). They map one-to-one onto the pipeline stage that failed, which is what makes a rating diagnosable — and onto the judge dimensions `E1e-2` already scores:

  | User-facing label | Stage | Judge dimension |
  |---|---|---|
  | 找不到我要的資料 | retrieval recall | — |
  | 找到了但答錯或不完整 | generation | answer quality |
  | 引用跟內容對不上 | citation | citation correctness |
  | 資料裡沒有卻硬答 | grounding | groundedness |
  | 明明有資料卻說找不到 | over-abstention | abstain correctness |
  | 太慢或格式問題 | not a quality issue | — |
  | 其他（可自填） | — | — |

- **Scope of v1: chat answers only.** Studio artifacts (minutes, comparison, study guide, FAQ, timeline, translation) are also generated answers and are deliberately **out of scope** for the first version — decide separately once the chat flow has real usage. One feedback row per message per user; the user may change it (upsert, `updated_at`), and changing it must not create a second row.
- **Context must be frozen with the feedback, or it is unusable later.** Store the `message_id` — `messages.metadata_json` and `citations_json` already carry the retrieval debug, outcome and cited chunks, so most context comes free. What does **not** come free is the retrieval configuration: `ACTIVE_RETRIEVAL_PARAMS` changes when an admin applies a profile, so the feedback row must freeze the active profile id/revision (and whether domain hints / answer policy were on) at the moment the answer was produced, the way `eval_runs` freezes its snapshots.
- **Phased:**
  - [x] **E3a — rating + reason tags + admin list. Done (v0.8.0).** One click, no typing. Admin page lists feedback with filters (rating, reason, notebook, date), links through to the message and its retrieval debug, and shows counts by reason over time. This phase alone answers "which kind of question fails most often", which is the question that decides what to work on next.
  - [ ] **E3b — optional correction.** Revealed only after 不能用 / 方向對但不完整: a free-text "正確答案應該是" plus **evidence by selection, not by typing** — the citation chips and the source preview drawer already exist, so the user marks "應該是 [2] 那一段" or selects a passage in the preview. Typing a location is homework; clicking one is feedback. Expect a low fill rate and design E3a so it still pays for itself alone.
  - [ ] **E3c — convert feedback into an eval item.** One action on the admin page pre-fills question, expected answer (from the correction) and expected evidence (from the selected chunks) into an eval set. **Admin approval still required** — this reuses E1's existing rule that generated candidates are drafts, never ground truth. Without this phase the feature is an archive nobody reads; it is what makes E3 serve `Q1-3`.
- **Guardrails:**
  - **This is the project's first deliberate exception to "governance metadata never copies user text."** The correction field is user-written content about a specific answer. It therefore lives in its own table at the same protection level as `messages` (per-user scoped, CASCADE with the user/message) — **never** in `llm_usage_events` or `ai_safety_events`, and never in the sanitized eval export. New table → update [`SCHEMA.md`](SCHEMA.md), including its value contract for rating/reason vocabularies (prefer shared constants over repeated literals so writer and reader cannot drift).
  - **Audit both directions:** record that a user submitted feedback (identifiers only, never the text), **and record admin reads of the feedback page** — it exposes other users' questions and corrections. Cross-user admin visibility is not new (`eval_sets.target_user_id` already lets an admin build items from another user's notebook), but this is content a user actively submits, so it gets its own audit action.
  - **Tell the user.** The feedback control states that feedback is shared with the system administrator (through the i18n catalog, per [`I18N.md`](I18N.md)) — do not collect corrections silently.
  - Feedback is optional and never blocks the answer flow; submitting it is a CSRF-protected POST rendering an HTMX partial (`_*.html`), consistent with the rest of the app.
  - Ratings are **not** a quality metric to report to a customer. "90% 可以直接採用" measures satisfaction with the questions people happened to ask, not retrieval quality.
- **Sizing for what is left (`E3b` / `E3c`) — person-day figures are estimates, 待確認.** Written 2026-09-12 when `E3a` was still ahead of us and re-based on 2026-10-17 now that it has shipped. Treat the person-days as unverified: they were extrapolated from the size of earlier PRs, and no time was ever recorded against them.
  - **What `E3a` actually cost, in code volume only** (no effort was timed): [#129](https://github.com/hojatw/rag-notebook/pull/129) was 16 files / +1093 lines (222 of them tests), and a follow-up, [#130](https://github.com/hojatw/rag-notebook/pull/130), fixed eight usability problems in 7 files / +294 −57. That sits between the two comparables the original estimate used (the upload-cap PR: 17 files, 651 lines incl. 240 of tests; the security/governance batch: 24 files, 1022 lines) and is far below `E2a` (34 files, 3451 lines). The original "2–3 person-days" for `E3a` alone therefore looks in the right range by volume, but it did not budget for a separate usability-fix round — `E3b`/`E3c` should.

    | Remaining scope | Estimate (待確認) |
    |---|---|
    | `E3b` limited to picking an existing citation chip | **1.5–2.5 person-days** |
    | `E3b` with in-preview passage selection, plus `E3c` | **3–5 person-days** |

    The original table gave `E3a` + chip-only `E3b` as 3.5–5 and all three phases as 6–8 person-days. Removing `E3a`'s *estimated* 2–3 days gives 0.5–3 and 3–6 before any judgement; the rows above are those ranges adjusted by hand (the chip-only floor is raised because `E3b` still needs its own table, audit action and tests), not a recomputation. Same assumptions: someone familiar with this codebase, existing patterns (no new framework, no build step), including tests, the desktop + mobile browser pass AGENTS.md requires, doc sync and CHANGELOG.
  - `E3c` is cheaper than it sounds because `eval_items` already has `expected_answer` / `expected_substrings_json` / `approved` and `E1e-1`'s draft-then-approve flow exists — it is wiring, not new machinery. The wildcard is `E3b`'s evidence picker: clicking an existing citation chip is estimated at 1–1.5 days, while selecting a passage inside the source preview adds an estimated 1–2 more (mapping a selection back to a chunk, cross-paragraph selection, mobile text selection).
  - **Recommended sequencing: look at the `E3a` data before building anything else.** It already answers "which kind of question fails most often", and — more importantly — **if users will not spend one click, `E3b` and `E3c` should not be built at all.** Nobody can predict the response rate in advance; the shipped `E3a` is what buys that answer. Keep the in-preview passage picker out of `E3b` until someone actually complains that chips are not precise enough.
  - **What tends to inflate this** (`E3a` already met the first two): admin-page filters growing into charts (keep it to filter by rating/reason/date plus one count table); deciding how to freeze retrieval configuration (store a snapshot like `eval_runs` does, not a profile id — profile contents change); and the authorization matrix tests for an admin page that shows other users' questions (ordinary user blocked, admin allowed and audited). `E3b` adds one of its own: a free-text correction is user-written content, so its table, audit action and export exclusion need the same care as the guardrails above.
- **Quality reference:** [`QUALITY.md`](QUALITY.md) `Q1-3` (why this exists and what it must produce) and `SECURITY.md` → *What "proof of concept" is actually claiming* condition 2.

---

---

## AI governance

### Medium priority — auditability, safety visibility, and cost control

#### [ ] G1 · AI governance telemetry and guardrail events
- **Issue:** The current audit trail records high-risk admin/data actions, but AI governance also needs usage visibility and safety-event traceability: token/cost usage, blocked or warned prompts, unsafe output attempts, prompt-injection signals, PII/secrets detection, and who exported or viewed sensitive AI reports. These signals are related to audit, but they have different volume, retention, and sensitivity than `audit_events`.
- **Target model:** keep the formal audit trail focused on low-volume authority/data-state actions, and add separate governance telemetry tables for high-volume AI events. Admins should see a unified governance dashboard, but the underlying data should stay separated:
  - `audit_events` for official actions such as settings changes, profile apply/rollback, exports, data lifecycle actions.
  - `llm_usage_events` for LLM/embedding calls, token/cost estimates, latency, status, and feature-level attribution.
  - `ai_safety_events` for guardrail decisions, categories, severity, detector version, and redacted summaries.
  - `messages` remains the canonical place for original conversation content; governance tables should store ids, hashes, redacted summaries, and compact metadata rather than copying full prompts/answers.
- **Guardrails:**
  - Do not store full prompts, source text, retrieved snippets, API keys, or full exported payloads in governance metadata by default.
  - Prefer provider-reported `usage` when available; fall back to explicit estimates and mark them as estimated.
  - Treat safety detections as review signals, not perfect truth. Keep detector version, rule version, category, severity, and decision so future audits can explain why something was allowed, warned, blocked, or redacted.
  - Keep customer data-residency constraints explicit: external moderation or gateway services are optional integration points, not baseline assumptions.
- **Phase 1 — low-cost in-app foundation (no new gateway required):**
  - [x] G1a — Add `llm_usage_events` and record per-call telemetry for rewrite, embedding, rerank, answer, summaries/artifacts, follow-ups, and eval runs. Store user/notebook/conversation/message ids where available, provider/model, call type, prompt/output token counts or estimates, latency, status, and error class. **Backend complete:** schema + sanitized recorder + core call-site instrumentation record compact usage events for chat completions, streaming answers, embeddings, query rewrite, rerank, starter/follow-up questions, source summaries, briefing/compare/artifacts/meeting-minutes/translation, and eval authoring/runs. Answer usage is backfilled with the saved assistant `message_id` when available, and retry/failure metadata is stored as compact scalar metadata.
  - [x] G1b — Normalize provider `usage` responses when present; retain `is_estimated` for char/token estimates so reports do not imply billing precision that the endpoint did not provide. **Backend complete:** OpenAI-compatible/Azure-style `prompt_tokens` / `completion_tokens` / `total_tokens`, common `input_tokens` / `output_tokens`, camelCase/gateway token-count fields, and nested `usage` / `token_usage` / `tokens` shapes normalize into `llm_usage_events`. Streaming chat requests ask for provider usage and safely retry without `stream_options` if the endpoint rejects it; missing usage falls back to CJK-aware estimates using the configured CJK/non-CJK ratios. Partial provider shapes are marked `is_estimated=1` whenever a prompt/completion component must be synthesized; prompt + total or completion + total is completed exactly by subtraction.
  - [~] G1c — Add `ai_safety_events` plus a first local rules engine: input length limits, invisible/control text checks, obvious secret patterns, simple prompt-injection phrases, and deployment-specific deny/allow lists. Record redacted summary/hash, not raw sensitive content. **Backend MVP landed:** schema + sanitized recorder + local rules (`local.rules.v2`, English plus Traditional/Simplified Chinese prompt-injection patterns) now record findings for chat questions, streaming chat questions, compare focus text, eval authoring target language, and manual eval questions. The MVP records `warn` / `block_candidate` review signals without blocking user workflows. **2026-11-09 (`local.rules.v3`):** ingested sources are scanned per chunk (one event per rule per ingest, a user-visible warning only for the strong rules), every rendered model output is checked against its own prompt for remote images, unsourced URLs and active markup, and rerank outliers are recorded; see `SECURITY.md` → *Rendering LLM output*. **2026-11-15 (`local.rules.v4`):** four document-only rules (prompt-scaffold mimicry, addressing the model, self-scored relevance, remote image with a query string) are recorded without a user-visible warning, and a grounded answer that cites an excerpt number its prompt never had is recorded as `output.citation_out_of_range`. Remaining full-scope work: deployment-specific deny/allow configuration and dashboard/reporting in G1d/G1e.
  - [ ] G1d — Add an admin governance dashboard and report surface with tabs for LLM usage, safety events, high-sensitivity exports, and settings/profile changes. Start with aggregate tables and filters before charts: daily usage, user/notebook/function breakdown, estimated/provider token totals, latency/error rates, eval-run cost summary, safety-event counts by category/severity/decision, and high-sensitivity action summaries.
  - [ ] G1e — Add governance report export and retention policy: CSV/JSON exports for usage and safety summaries first, optionally PDF later. Summarized usage can be retained longer; raw safety context should be short-lived or redacted, with full-content lookup going through existing message permissions.
- **Phase 2 — productized governance integrations:**
  - [ ] G1f — Evaluate LiteLLM Proxy for centralized spend tracking, virtual keys, budgets, rate limits, and cross-model gateway controls once the deployment needs more than in-app reporting. Note that LiteLLM key/spend management introduces a gateway and database dependency, so it should be a deliberate product/deploy decision.
  - [ ] G1g — Evaluate Presidio for PII/secrets detection and anonymization where local data processing is required.
  - [ ] G1h — Evaluate LLM Guard for input/output scanners such as prompt injection, secrets, toxicity, invisible text, token limits, and malicious URLs.
  - [ ] G1i — Evaluate NeMo Guardrails when policy flows need input, retrieval, dialog, execution, and output rails rather than only scanner-style detection.
  - [ ] G1j — Add connector abstraction so external guardrail/gateway decisions still write the same `ai_safety_events` / `llm_usage_events` records and remain auditable in the in-app governance dashboard.

---

## Admin operations

### Critical priority — vector-index safety

#### [x] O0 · Reset Chroma collection dimension safely
- **Was a live P0:** `/admin/index` Clear called `collection.delete(ids=...)`. Chroma keeps the collection schema after the last vector is deleted, so an empty collection stayed locked to (for example) 1024 dimensions. `probe_index_dimension()` saw no stored embedding and reported `None`; settings then accepted a 1536-dimensional model, and the first query/upsert failed with `Collection expecting embedding with dimension of 1024, got 1536`. Repeated Clear/Rebuild could not repair it.
- **Fixed.** `reset_collection()` replaces the collection object rather than emptying it; a SQLite `vector_index_state.generation` counter invalidates every other process's cached handle; the migration holds a lock that pauses `claim_next_job()` and refuses to start while an ingest job is running; `sync_from_sqlite` skips chunks whose width disagrees with the target; sources whose vectors cannot be reused move to `stale_embedding` (excluded from search and sync, recovered by Reindex). The operator flow is **更換 embedding 維度** on `/admin/index`, with the target width taken from the last successful `/settings` embedding test and a typed confirmation. Audited as `index_dimension_migrated`.
- **Acceptance criteria — all met:**
  1. **[done]** A dimension migration deletes/recreates the collection schema, not only its records.
  2. **[done]** App and dedicated worker cannot keep stale cached collection handles after reset (generation counter); concurrent ingest is blocked (a running job refuses the migration; the lock pauses further claims).
  3. **[done]** Startup sync cannot silently reinsert old-dimension SQLite embeddings and re-lock the new collection; affected sources get the explicit `stale_embedding` → Reindex path.
  4. **[done]** `384 → migrate → 1536` is covered in both operating models — inline worker, and split worker via a second independently-loaded `vector_store` with its own module caches (`tests/test_index_migration.py`). Both split-worker tests were verified to fail when the generation check is neutered.
  5. **[done]** Admin copy, audit metadata, README (both languages), `AGENTS.md`, `RETRIEVAL.md`, and `DEVELOPMENT.md` all describe the same flow; the temporary warnings are removed.
- **Kept:** `scripts/reset_chroma_dimension.py` stays as **break-glass** for when the app will not start and `/admin/index` is unreachable (decision D4). It classifies sources by the same rules but marks them `failed` rather than `stale_embedding`, since it cannot assume the deployment knows the newer status.
- **Implementation plan and design decisions:** [`O0_DIMENSION_RESET_PLAN.md`](archive/O0_DIMENSION_RESET_PLAN.md).

### High priority — operational observability

#### [~] O3 · Make a failing vector search visible to admins
- **Issue:** when Chroma cannot answer a query, `retrieve()` falls back to a capped SQLite scan (`PERFORMANCE.md` `P1-3`) and the app keeps answering — quietly and worse. The only signal is a `retrieve_vector_failed` WARNING in `logs/app.log`; no page says anything, and `/admin/index` only reveals it if an admin happens to look.
- **Evidence this matters:** a customer deployment ran in that degraded state for about **two hours** on 2026-09-09 with nobody noticing (the persisted HNSW segment was corrupt — see [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) §1). Users experienced it as "the answers got worse", which is exactly the failure mode this project treats as the worst kind. It then happened **again and for two days** on 2026-09-10 from an unrelated cause (§3): of the 13 questions asked in that window only 3 reached the vector index, and one user asked 7 times without ever getting a vector-backed answer. Two incidents, two root causes, the same blind spot — which is the argument for fixing the *visibility*, not just each cause.
- **Log side landed (2026-09-17):** `retrieve_completed` now always carries `mode=` (`chroma` / `sqlite_fallback` / `preloaded_rows`), `retrieve_vector_failed` carries `consecutive_failures=` and escalates WARNING → ERROR at 3 in a row, and `retrieval.vector_health()` exposes consecutive failures plus last success/failure timestamps. That makes the state alertable, but still only for someone reading logs.
- **Admin surface landed (2026-09-19):** `/admin/index` now carries a *向量檢索健康狀態* section built from `vector_health()` — a `.notice` when the process has served successful retrievals, a `.warn` on any consecutive fallback, and an `.alert` at `VECTOR_FAILURE_ALERT_THRESHOLD`, naming the streak length and the last failure time. It clears itself on the next success, because the counter does. Held by `test_admin_index_shows_the_vector_path_degrading` (both halves: degraded shows, healthy stays quiet).
  - **Scope the page states plainly:** the counters are per-process and reset on restart, so under more than one uvicorn worker the page reports whichever worker served it. Making this deployment-wide means persisting the signal (a DB row, like the briefing lock in `P2-3`), which is a bigger change than this step and is not what the incidents needed.
- **Remaining:** a per-message hint in the retrieval debug pane ("vector search unavailable — degraded results"), so a user reading a thin answer can see why. Cheap, and the only part that reaches a non-admin.
- **Guardrail:** never block answering on this — the fallback exists so the app keeps working; the point is that somebody must be told.
- **Related:** `O2` (worker logs) covers a different blind spot; both are operational observability. `O4` removes one of the two causes at the source.

#### [x] O5a · Probe the embedding model's input window — **Done**
Measured on *Test embedding model* and read back by `llm.embedding_window_budget`, replacing the fixed `[diagnostics].embedding_token_budget` guess that silently kept trimming queries at 512 after a model change (TROUBLESHOOTING §4). The probe overshoots the endpoint **once** and parses the limit out of its rejection rather than binary-searching for it: one request instead of a dozen, an exact figure, and no dependence on `estimate_embedding_tokens`, which rounds *up* by design and so would place a searched bound above the real limit — the wrong direction for a cap. Falls back to the config value whenever no probe matches the current connection's fingerprint. The config value still sizes spreadsheet chunks, so it keeps its re-index implication; the probed window does not, since it only caps what is sent.

#### [x] O5b · Probe and use the chat endpoint's structured-output support — **Done, off by default**
- **Issue:** whether the chat endpoint supports `response_format: {"type": "json_schema"}` is guessed. Constrained decoding would make malformed JSON impossible at the sampler rather than recovered after the fact (TROUBLESHOOTING §5, the salvage landed in #141).
- **Target model:** the shape `O1b` and `O5a` both use — `/settings` probes once, stores it in `llm_settings.diagnostics_json`, runtime reads it back. Try `response_format` first and fall back to vLLM's older `extra_body: {"guided_json": ...}`, recording which shape was accepted. Never infer from the model name.
- **Off by default.** A successful probe only *permits* the feature; an admin enables it, the same fail-closed rule `O1b` applies to fixed `reasoning_effort`.
- **Open risk this cannot settle, and deliberately does not:** the deployment's chat model is a reasoning model, and constraining the whole output can drag reasoning quality down. No probe answers that — acceptance is not quality, which is why the probe additionally requires the reply to *parse*, and why the feature ships off. **Whether to turn it on is an A/B on the deployment's own corpus**: run the same eval set with the toggle off and on, and compare. `O5c` makes that comparison attributable.
- **Keep the salvage regardless:** a probe can be inconclusive, an endpoint can change, and a schema can be loosened. Constrained decoding raises the floor; it does not remove the need for a net.
- **Correction (2026-12-25, `QUALITY.md` `Q0-7`):** marked done, but it could not be enabled until now. `settings.compact_diagnostic_capabilities` dropped `shape` on the way into `diagnostics_json`, so `structured_output_shape` always read back `''` and the save gate always answered 400. The tests hand-wrote the stored shape, so none of them crossed that step. Fixed, and now held by a test that drives the real probe through storage. A deployment has to press *Test chat model* again; older stored results do not carry the field.

#### [x] O5c · Record the LLM capability flags in the eval run snapshot — **Done**
- **Issue:** `eval_runs` freezes `profile_snapshot_json` and `domain_config_snapshot_json` but **not the LLM connection or its capability flags**. Two runs that differ only by structured-output on/off are therefore identical in the record, so the comparison that `O5b` depends on cannot be attributed to anything. Same class of gap as the unheld JSON-blob fields `AGENTS.md` documents, one layer up.
- **Smallest useful fix:** snapshot the non-secret capability flags in effect at run creation, alongside the existing profile snapshot, and show them on the compare view.
- **Unblocks:** `O5b`'s go/no-go decision, and every later "did this LLM-side change help?" question.

#### [x] O6 · Bound what reaches the answer prompt — **Done 2026-09-19**
- **Issue:** the answer path assembles history + the retrieved chunks + the question, and nothing bounds the total. The chat-window guard landed for **query rewrite** only; the answer path got the `build_chat_request` backstop warning (`chat_input_over_window`) and no active protection. Its input is the larger of the two, so it hits the window first.
- **Why it was left out:** what is safe to cut differs. In rewrite, history is the droppable part and the question is the payload. In an answer, the **retrieved chunks are the payload** — dropping them produces a confident answer grounded in less evidence, which is worse than a refusal and looks identical to a good one. Cutting history first is right in both, but past that the answer path needs its own rule.
- **Target model:** reuse `chat_window_budget` (0 = unmeasured = no bound, same as rewrite). Drop history oldest-first; then, rather than truncating chunk text, **reduce the chunk count** and say so in the retrieval debug badge, so a thinner answer is visible rather than silent. Never trim a chunk mid-sentence: a half-chunk still gets cited with `[N]` and the citation then points at text the answer did not actually use.
- **Done as specified, with one simplification the code made obvious:** the answer path carries **no history** — `generate_answer_result` / `generate_answer_stream` take only the question and the chunks — so "drop history oldest-first" had nothing to drop and the rule reduces to chunk count. `fit_answer_chunks` (`app/llm.py`) drops whole chunks from the **tail** (retrieval returns best-first, so the tail is the cheapest evidence to lose), never truncates chunk text, always keeps at least one chunk, and returns the count dropped. Both answer paths call it and record `dropped_chunks` in the message metadata; the debug badge shows *少用 N 段* with an explanation, and `answer_chunks_dropped_for_window` is logged at WARNING. `_answer_overhead_chars` returns the non-chunk prompt text (system prompt + E2 policy/notes) so the caller measures it the same way it measures everything else -- a bare character count would price a **Chinese** answer policy at Latin density and under-reserve by roughly 4x, which is the one direction that lets an over-window prompt through the guard meant to stop it. Per-excerpt scaffolding (`[N] filename - location`) is priced inside the fit loop, where the surviving chunks are known; with `T1d`'s time-span locations those labels are no longer negligible. Both were defects in the first cut of this item, found while writing up the design and each now held by its own test. An unmeasured window (0) changes nothing, exactly as `fit_rewrite_inputs` does. Held by a unit test on the three properties and producer-driven tests on both the trimmed and untrimmed cases.
- **T1b pointer updated:** `Q1-8` option (a) has landed, so `T1b` can be ticked with it.
- **Correction (2026-12-25, `QUALITY.md` `Q0-7`):** the guard never ran in production until now: the same storage step dropped `max_input_tokens` and `bound`, so `chat_window_budget` was always 0 (the rewrite-side guard and the `build_chat_request` backstop read the same value). Fixed. It still only engages when the endpoint **rejects** the oversized probe (`CHAT_WINDOW_PROBE_TEXT`, about 6,800 characters) and names its limit; an endpoint that accepts the probe records only a floor, and nothing is trimmed. Citations are now mapped against the chunks that were actually sent, so a dropped chunk is no longer listed as a source.
- **Guardrail:** an answer built on fewer chunks than retrieval selected must be distinguishable from one that used them all — this is the same "degraded but looks healthy" shape as `O3`.
- **Related:** the rewrite-side guard and the window probe it reads; `O3` (making degradation visible).

#### [ ] O4 · Stop sharing one Chroma store between two processes
- **Issue:** the `app` and `worker` containers both open `data/chroma` with their own `PersistentClient`, and chromadb keeps the in-memory HNSW index per process (cached by store path). A write in one process leaves the other's index stale, and filtered queries there fail with `Error executing plan: Internal error: Error finding id` until it reopens the client — the 2026-09-10 outage, [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) §3.
- **Mitigation landed in `v0.9.0`:** `vector_index_state.write_seq` is bumped on every upsert/delete/clear, and `collection()` clears chromadb's cached `System` and reopens the client when it moved. This is correct but reactive: it pays a client reopen on the first read after every foreign write, so a busy ingest makes the query path reopen repeatedly.
- **Target model:** run Chroma in server mode (`chroma run`) and give both containers an `HttpClient`. The server owns the index and serializes writes, so no client holds one at all and the `write_seq` dance becomes unnecessary (keep `generation` — it is still the O0 migration's barrier).
- **Cost to weigh:** one more service in a deployment whose defining constraint is "single, often borrowed, machine" ([`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md)). Decide against measured reopen frequency from `vector_collection_handle_refreshed` before committing.
- **Guardrail:** whatever replaces it must keep `tests/test_vector_store.py::test_query_sees_records_written_by_another_process` green — with a real subprocess, since an in-process module reload shares the very cache that breaks.

#### [x] O2 · Persist standalone-worker logs safely — **Done 2026-12-25**
- **Done:** `app/logging_setup.py` sets up console + rotating file for both processes. The web app stays on `logs/app.log`; a standalone worker writes `logs/worker-<NOTEBOOKLM_WORKER_ID>.log` (default `worker01`). Operator guide: `DEVELOPMENT.md` → *Log files and workers*.
- **Decisions worth knowing:**
  - A worker holds an exclusive lock beside its file, so a duplicate id stops the second worker with an explanation. Unique ids by documentation alone would have left the shared-file case possible.
  - If the file cannot be opened, the worker continues on the console: losing a log file should not stop ingestion. The web app still refuses to start, as before.
  - An invalid level falls back to `INFO` with a warning; invalid sizes, ids and templates stop the process.
  - Two existing leaks are now filtered, because the records are durable: provider errors that quote the request back (`llm._redact_request_echo`, by matching, so best effort), and pdfminer's `DEBUG` output.
- **Known limits:** a single short word, or an echo the provider reworded or cut short, can survive the redaction; `[llm_retry] error_body_chars = 0` drops provider details altogether. An exception raised by a file parser is logged with its own message, which may quote a short value from the file. The same message is already shown to the user in `sources.error`.
- **Tests:** `tests/test_logging_setup.py` runs real worker processes: two at once, rotation, restart, duplicate id, and a failing ingest against a provider that echoes the request.
- **Issue:** The web app writes rotating logs to `logs/app.log`, but the standalone ingest worker configures only console logging. Consequently, `ingest_failed`, its `failed_stage`, and the Python traceback may exist only in the container stdout/stderr stream and be absent from the bind-mounted `logs/` directory used for durable collection. This makes a user-reported extraction or embedding failure difficult to diagnose after container-log rotation. Since 2026-10-25 the same applies to the extraction child's lines (`extract_child_finished` with `duration_s` / `peak_rss_mb` / `outcome`, and relayed `extract_child_log`). Their figures also persist in `sources.diagnostics_json` and show on `/settings` → 檔案處理, so tuning the timeout and memory cap does not depend on this item.
- **Target model:** move console + rotating-file setup into a side-effect-free shared logging helper. Keep the web app on `logs/app.log`; write each standalone worker to its own UTF-8 file selected by a stable, validated worker id (for example `logs/worker-worker01.log`). Preserve console output so `docker compose logs` remains useful.
- **Multi-worker guardrail:** never point multiple worker processes or containers at the same `RotatingFileHandler` path; Python's standard handler does not coordinate cross-process rotation, so sharing can lose, overwrite, or mis-rotate records. `NOTEBOOKLM_WORKER_ID` must be stable and unique per concurrently running worker, accept only a bounded safe character set, and feed a documented `NOTEBOOKLM_WORKER_LOG_FILE` template. Do not use PID as the durable identity because restarts would create unbounded filenames. The default one-worker Compose deployment must work without manual configuration; scaling examples must assign unique ids/files.
- **Scope boundary:** this item provides collector-ready local files only. Installation, configuration, field extraction, delivery, or acceptance testing for Splunk or any other external log server is explicitly out of scope.
- **Acceptance criteria:**
  1. Web and standalone-worker INFO/WARNING/ERROR records persist to separate files under the existing `./logs:/app/logs` mount, while both remain visible through container logs.
  2. A controlled ingest failure records `source_id`, `job_id` where available, `failed_stage`, exception class/message, and full traceback in the responsible worker's file without logging API keys, source text, prompts, or model output.
  3. Two concurrently running test workers use distinct files; rotation and restart do not overwrite, duplicate, or cross-route their records. Duplicate logging initialization does not duplicate lines.
  4. Configuration covers log level, worker id/file, maximum bytes, and backup count; invalid level/id/path inputs fail clearly or use an explicitly tested safe fallback.
  5. `docs/DEVELOPMENT.md` and Docker Compose examples document single- and multi-worker setup, file ownership/readability, rotation retention, disk-capacity implications, and recovery through console logs when file creation fails.
- **Estimate:** 11–16 engineering hours (plan as 2 person-days), including implementation, unit/multi-worker tests, Docker rotation/restart verification, documentation, and review fixes; excludes every external log-server integration.

### Medium priority — safer LLM configuration and deployment flexibility

#### [ ] O1 · Admin-only LLM settings diagnostics and profiles
- **Issue:** The current `/settings` page stores one global LLM configuration (`llm_settings`, `id = 1`). It probes embedding dimension on save, but admins cannot test chat connectivity separately, keep multiple candidate configurations, or switch between known-good endpoints safely.
- **Target model:** only admins manage LLM settings. Do not expose LLM profile selection or editing to normal users in this phase. Admins can test, save, compare, and activate configurations while the app protects existing indexes from incompatible embedding changes.
- **Phase 1 — diagnostics before profile management:**
  - [x] O1a — **Done.** `/settings` now has separate admin-only "Test chat model" and "Test embedding model" actions. Results persist as compact `llm_settings.diagnostics_json` metadata with status, latency, provider/model/deployment summary, embedding dimension, and last-tested timestamp. Raw prompts, outputs, API keys, and raw provider payloads are not stored; audit/governance rows keep compact status/error-class metadata only.
  - [x] O1b — **Done.** The settings diagnostics section probes streaming support, provider usage reporting, JSON-following sanity, request sampling/max-token shape, positively supported `reasoning_effort` values, and optional image understanding. Runtime request adaptation is gated by the active settings fingerprint and never inferred from model names. Admins can choose automatic semantic mapping, provider default (omit effort), or a fixed effort value; fixed mode cannot be saved until the exact selected value is positively probed. The image-understanding checkbox is off by default and sends a built-in 64×64 solid-colour test image only when explicitly enabled. Accepted-but-ambiguous results are `inconclusive`, endpoint/request rejection is `failed`, and only `succeeded` may later enable A9.
- **Phase 2 — multiple profiles + safe activation:**
  - [ ] O1c — Replace the single global settings row with admin-managed LLM profiles: name, provider, base URLs, encrypted API key, chat model, embedding model/prefixes, temperature, timeout, last test status, and active flag. Migrate the existing `llm_settings` row into the default active profile.
  - [ ] O1d — Add safe profile activation rules. Chat-only changes can activate directly after a successful chat test. Embedding-affecting changes (model/base URL/prefix/dimension) must be blocked or strongly gated when the existing Chroma index dimension/config is incompatible. Point admins at the `/admin/index` dimension-migration flow (O0), never Clear/Rebuild.
- **Future phase — task-specific routing:**
  - [ ] O1e — Allow admins to assign different profiles to answer generation, embeddings, eval judging, eval authoring, source summaries, Studio artifacts, and low-cost follow-up/starter questions. Keep this out of the MVP until global profile switching is stable.
- **Guardrails:**
  - Keep all profile management admin-only.
  - Never expose stored API keys back to the browser.
  - Record profile create/update/test/activate/delete actions in audit metadata without storing secrets, prompts, outputs, or full endpoint payloads.
  - Treat multimodal probing as capability detection only; the image-understanding probe does not enable image upload by itself. `A9` must explicitly gate upload/indexing on the latest successful probe result and show an admin-facing remediation path when the probe is missing or failed.

---

## New AI features

### Tier 1 — chat-only, cheap, high value

#### [x] A1 · Meeting-minutes organizer
- **What:** pick an indexed source (transcript upload) → structured minutes (主題/決議/行動項目(負責人/期限)/待辦/未決事項) → save to Notes.
- **Fix:** **Done.** A Studio **tool tile** (U16) with a source picker; `MEETING_MINUTES_PROMPT` (strong language rule). A non-meeting source shows the model's reason with no save option; a real transcript shows the minutes with a **manual** save-to-notes button.
- **Follow-up:** the 16,000-character input cap truncates long transcripts without telling the user → `T1a` (meeting-transcript trial-readiness batch).

#### [x] A2 · Follow-up question chips after each answer
- **What:** 2–3 suggested follow-ups under the latest assistant answer; click = ask.
- **Fix:** **Done.** Generated lazily after the answer renders (non-blocking separate request), cached in `messages.metadata_json.followups`, reuses the suggestion-chip fill+submit mechanism.

#### [x] A3 · Export to Markdown
- **What:** download a conversation (Q/A + citations) or all notes as `.md`.
- **Fix:** **Done.** Export buttons on the conversation menu and the Notes card; no LLM involved.

#### [x] A4 · Study guide / FAQ / timeline artifacts
- **Done.** Three generators (學習指南 / 常見問答 / 時間軸) built as **tools (tiles)** in the U16 Studio launcher. Each takes the notebook's source summaries (siblings of briefing/compare), runs a strong per-language prompt (`STUDY_GUIDE_PROMPT` / `FAQ_PROMPT` / `TIMELINE_PROMPT` in `app/llm.py`, dispatched via `ARTIFACT_PROMPTS` → `generate_artifact`), and shows the result with a **manual** save-to-notes button (no auto-save). Route: `POST /notebooks/{id}/artifacts/{kind}`.

#### [x] A5 · Explicit "translate this source's summary" action
- **Done.** A Studio **tool tile** (U16) — pick a source + a target language (繁中 / English / 日本語 / 简体中文, allowlisted) → `TRANSLATE_SUMMARY_PROMPT` / `translate_summary` translates that source's summary; result shown with a manual save-to-notes button. Route: `POST /notebooks/{id}/translate`.

### Tier 2 — new extraction paths (app-side, no inference change)

**Recommended implementation order:** `A6a` diagnostics, `A6c` spreadsheets, and `A6b` PPTX Phase 1 are **done** — a new extractor should add its own signals to `ExtractionResult.notes` / `details` (and a `_section_kind` branch when it introduces a genuinely different register) rather than failing silently. Next up is `A6` Web URL with SSRF protection. `A8` OCR and `A9` image search v1 should follow only when extraction diagnostics and model/OCR capability are ready. `A6b` Phase 2 visual extraction can reuse the same image-caption/OCR path once proven.

#### [x] A6a · Ingestion diagnostics for source quality
- **What:** show what the app actually extracted before/after indexing: extracted character count, section/page/table counts when available, chunk count, OCR/fallback flags, warnings, failure reason, and a small extracted-text preview, visible from the source row / preview drawer.
- **Why first:** adding Web URL, PPTX, XLSX/CSV, and OCR support increases the chance of "indexed but useless" sources. Diagnostics make format support trustworthy and give users a way to distinguish extraction failure from retrieval/answer failure.
- **Done.** `sources.diagnostics_json` is written by `process_source` on every (re)ingest and replaced, never appended. `extract_sections` now returns an `ExtractionResult` (sections + which extractor path ran + notes) so extractor-internal facts — above all a PDF falling back from pdfplumber to plain pypdf — are recordable; `collect_ingest_diagnostics` derives the counts, `_section_kind` breakdown, and warnings from data the pipeline already had. Four warnings, each stating the consequence: **low_text** (scanned/image-only — the A8 OCR signal), **pdf_structure_fallback** (citations degrade to page level), **chunk_over_token_budget** (silent embedding truncation — see below), **empty_sections**. Failures record `failed_stage` (`extract`/`chunk`/`embed`/`store`) so "the file had no text" reads differently from "the endpoint was down", and **failed sources can now open the preview drawer** — previously the button was disabled, leaving their diagnostics unreachable. Thresholds live in `[diagnostics]` (`app/config.py`); they only affect display and never require re-indexing — with the single exception of the `tokens_per_*` costs, which also size spreadsheet chunks (see below).
- **`chunk_over_token_budget` is an estimate, not a measurement** (`estimate_embedding_tokens`): tokens are priced per character *class* — ordinary words cheaply, CJK at ~0.75/char, and digits, symbols and identifiers at ~1/char — plus a token for the space before anything that is not a word start. It exists to make [`QUALITY.md` Q0-5](QUALITY.md) observable per-source in a real deployment without shipping a tokenizer; ground truth stays `tests/inspect_e5_chunk_tokens.py` (indexed chunks) and `tests/inspect_file_tokens.py` (one file, offline, including files that failed to index). It deliberately leans towards over-estimating, measured at ~1% false warnings and no misses on a 766-chunk real corpus. **Note the one non-display effect:** the same function is the budget the spreadsheet row packer sizes chunks against, so changing `[diagnostics].tokens_per_*` changes stored chunk shape for XLSX/CSV and requires re-indexing them.
- **Guardrails:** do not duplicate full source text into audit/governance logs; keep diagnostics scoped to the owning user's source and avoid exposing extracted snippets outside normal source permissions. *(The original entry also asked for diagnostics "in admin troubleshooting surfaces" — that clause contradicted this guardrail, since the useful part is the extracted snippet. Scope here is deliberately the owning user only; the admin half is split out as `A6e` below.)*

#### [ ] A6e · Aggregate ingestion health for admins
- **What:** a deployment-level view of ingestion quality — how many sources carry each warning code, failure counts by `failed_stage`, and which formats/extractor paths fail most. **Aggregates only: no filenames, no extracted text, no cross-user source listing**, which is what keeps it compatible with A6a's guardrail.
- **Reassessed 2026-08-24:** `A6b` Phase 1 and `A6c` have landed, so the original format prerequisite is satisfied and aggregate warning data can now be meaningful. This remains unscheduled because no operator has yet asked for a deployment-wide view; the per-source owner-only diagnostics remain the current troubleshooting path.
- **Restart condition:** prioritize when an operator asks "is ingestion healthy across this deployment?" and the per-source drawer cannot answer it. If a future need requires per-source admin access to another user's extracted text, that is a **separate privacy decision** — it needs an explicit policy call plus an audit event, not a quiet extension of this item.

#### [~] A12 · Document structure extraction (heading tree)
- **What:** detect a document's heading hierarchy at ingest and carry it as an **ancestor path** (`heading_path: list[str]`) on every chunk, plus a page range per node. Cross-format like `A6a` — this is not a new file format, it is a signal every existing extractor can emit.
- **Why:** today the structural signal is **zero**. `_extract_docx` flattens the whole body into one `"document"` section and never reads `paragraph.style.name`; `_extract_html` runs `soup.get_text()` so `h1`–`h6` become plain lines; the PDF path emits positional labels (`page N paragraph K`) with no heading detection. `chunk_sections` then *deliberately* packs sentences **across** section boundaries, and `_section_kind` only blocks merges across a *register* change (table/header/footer/footnote), never a *topic* change — so a chunk can straddle "3.2 研究限制" and "4. 結論". For hundreds-of-page research reports this is the most-cited structural weakness in the pipeline.
- **Payoff, in the order it arrives:** (1) chunk boundaries stop straddling sections; (2) the ancestor path prefixed into the embedded text gives contextual retrieval (cheap, well-established); (3) citations read `3.2 研究限制 (p.47)` instead of `page 47 paragraph 3`, which serves the traceability requirement directly; (4) it unlocks [`QUALITY.md`](QUALITY.md) `Q1-7`. **Note that (1)–(3) need only a heading *path*, not a traversable tree.**
- **Design precedent:** the ancestor-path shape is taken from a sibling project (AITM), which carries `heading_path` on every unit and never materialises a tree object — the tree stays implicit and recoverable from the paths. That maps almost 1:1 onto today's `(location, text)` tuples and needs **no new table**: the path fits in the existing chunk row and Chroma metadata.
- **Measured signal availability (2026-08-22, 13 real PDFs from a dev corpus — read-only sampling, *directional, not statistical*: not customer data, not randomly drawn):**

  | Signal | Coverage | Notes |
  |---|---|---|
  | A · PDF outline/bookmarks | 1/13 (8%) | `pypdf.PdfReader.outline` — already a dependency |
  | B · Parseable table-of-contents page | 3/13 (23%) | trailing ascending page numbers + dot leaders → title→page directly |
  | C · Body numbering pattern | 6/13 (46%) | `1.1`, `一、`, `第三章` … |
  | D · No usable structure | 3/13 (23%) | must degrade to today's behaviour, unchanged |

- **Signal priority is *not* the obvious one — this is the main finding:** **outline > TOC page > numbering pattern > font size.** Font size, the technique every tutorial reaches for first, **measured near-zero on this corpus**: 3 of 4 inspected documents had 0.0–0.2% of characters larger than body size, i.e. headings share the body font and differ only by weight or position. Demote font metrics to a *bonus* signal, never a precondition. Also note that 4 PDFs carried an outline but **3 of them held a single node** — presence of an outline is not evidence of a usable tree; count the nodes.
- **Phases:**
  - **Phase 0 — feasibility measurement, no code change.** A throwaway script over *real customer-shaped* documents answering two questions: (a) what fraction carry a usable structure signal (rerun the table above on the real corpus), and (b) what fraction of today's chunks actually straddle a section boundary. **If (b) is under ~10%, stop here** — the payoff is not there. Both numbers are structural facts checkable by eye, so **Phase 0 and Phase 1 do not depend on `Q1-3`'s eval set**, unlike Phase 2.
    - **Phase 0 結果（2026-10-26，`tests/measure_heading_structure.py`）：結論待定（見下）。** 語料是本機開發環境 `data/uploads` 去重後的 29 份 PDF/DOCX（研究報告、仿單、標案需求書、會議紀錄、廠商文件）。這批文件長得像客戶文件，但不是客戶資料，也不是隨機抽樣，所以結果只代表方向；Q1-3 R2 的公開同類語料清單備妥後，用同一支腳本重跑即可。

      | 層級 | 份數 | 備註 |
      |---|---|---|
      | A · outline（PDF 書籤／DOCX Heading 樣式，≥3 節點） | 10/29 (34%) | 全部是 DOCX；PDF 的 outline 仍多為單一節點（3 份） |
      | B · 可解析的目錄頁 | 4/29 (14%) | 都是長篇研究報告 |
      | C · 本文編號樣式 | 3/29 (10%) | |
      | D · 無可用結構 | 12/29 (41%) | 比 2026-08-22 的 23% 高，與「Known corpus risk」的預期一致 |

      (b) 跨章節 chunk：在 17 份有結構的文件裡，用現行 `extract_sections` + `chunk_sections` 切出的 chunk，**下限 22.2%**（623/2807，排除含 ≥3 個標題、看起來像目錄頁的 chunk），**上限約 35%**（把那些 chunk 也算進去；短的會議紀錄裡，一個 chunk 常常真的橫跨好幾節）。兩個數字都遠高於 10% 的停止門檻。抽查確認了真實的跨越案例，例如 `…Study CT-P39 1.1.` 後面緊接 `5.2.2 Treatment-Emergent…`、`…safety profile.` 後面緊接 `6.3 Benefit-Risk Assessment`。抽查也看到兩種誤判，會讓數字偏高：目錄中列出的表格標題，以及 DOCX 把長句套上 Heading 樣式。這兩種剛好是 Phase 1 必須處理的偵測精度問題。字級訊號再次接近零：多數 PDF 大字比例 0–3%，只有一份達 31%。
      **Q1-3 R1 補量（2026-10-26）：** 兩份仿單 PDF，FDA Keytruda 185 頁、TFDA 119 頁。兩份都只到「編號樣式」這一層，沒有 outline，也沒有目錄頁。跨章節比例 **9.8%（146/1492），剛好落在 10% 門檻上**：FDA 12.5%，TFDA 7.0%。仿單的章節長，切出來的 chunk 大多落在單一章節內，所以跨章節的情況比研究報告與會議紀錄少。編號樣式偵測可能漏抓標題，這個數字應視為下限。
      **R2 第一批補量（2026-10-26）：** 語料是 q13-eval-set 整理的 `local/q1_3_r1/corpus_r2/`（5 份）與 `corpus_r2_web/`（7 份，含 ICH 指引、TFDA 須知、藥事法等 HTML 法規）。這次量測前，腳本做了兩處修改：一是支援 HTML，以 `h1`–`h6` 當作 outline 層；二是編號樣式加入「第 N 條」，並容許字間空白。腳本另外新增逐份比例的中位數。原因是 chunk 加權的總數會被單一超大文件主導：加入「條」之後，本機的 `city_knowledge_base_120_pages.pdf`（3601 chunks，只有 1 個跨越）從 none 變成 numbering，本機的 chunk 加權總數就從 22.2% 掉到 9.7%。

      | 語料 | 份數 | outline / TOC 頁 / 編號 / 無 | 跨章節（chunk 加權） | 逐份中位數 |
      |---|---|---|---|---|
      | 本機 uploads（重跑） | 30 | 10 / 4 / 4 / 12 | 9.7%（排除 city 檔為 22.2%） | 18.5% |
      | R1 藥品仿單 | 2 | 0 / 0 / 2 / 0 | 9.8% | — |
      | R2 `corpus_r2` 合計 | 5 | 0 / 3 / 2 / 0 | 20.3% | 18.0% |
      | 　其中 PDF | 4 | 0 / 3 / 1 / 0 | 24.9% | |
      | 　其中 DOCX（吉舒達仿單） | 1 | 0 / 0 / 1 / 0 | 2.2% | |
      | R2 `corpus_r2_web` 合計 | 7 | 2 / 2 / 3 / 0 | 12.1% | 15.9% |
      | 　其中 PDF（ICH ×3、TFDA 須知） | 4 | 2 / 2 / 0 / 0 | 10.3% | |
      | 　其中 HTML（法規 ×3） | 3 | 0 / 0 / 3 / 0 | 20.3% | |

      解讀時有四點要注意：
      - `corpus_r2` 的 5 份與本機 uploads 是同樣的檔案，不是獨立樣本。
      - HTML 法規沒有任何 `h` 標籤，結構完全靠「第 N 條」。條文很短，一個 chunk 常同時含好幾條，所以大量 chunk 被歸為目錄型（藥事法 44/65）而排除在外，跨章節比例因此偏低估。
      - R2 的 12 份文件全部帶有結構訊號，沒有一份落在 none 層，這和「廠商文件結構難以預測」的風險假設不同。
      - 結構訊號以 TOC 頁與編號樣式為主；字級訊號依然接近零。

      **結論：進 Phase 1（Philip 2026-10-26 裁決）。** 當時的建議與理由如下：進 Phase 1，理由有三：
      1. R2 的 PDF 研究報告與指引量到 10–25%，逐份中位數在三批語料都落在 16–19%，高於 10% 門檻。只有長章節的仿單偏低（2–10%）。
      2. Phase 1 只做偵測、寫進 A6a 診斷，不改 chunk、不重建索引，成本低，可以隨時退回。
      3. 這次量測本身就顯示偵測精度（目錄型 chunk 與條文粒度的判定）是讓數字可信的前提，而這正好是 Phase 1 的產出。

      仿單的比例偏低，代表 Phase 2 的效益會因文件類型而不同，應在 Phase 1 的診斷中逐份觀察。重跑指令：`PYTHONPATH=. .venv/bin/python -m tests.measure_heading_structure <語料目錄>`
  - **Phase 1 狀態（2026-10-26）：已實作。** `app/heading_detect.py` 的 `detect_structure` 依 outline → 目錄頁 → 編號樣式的順序判斷，每一層各自吞掉錯誤再往下一層；只寫進 `details.structure`（層級、標題數、層數、目錄頁頁碼），診斷面板會顯示。sections 與 chunk 和偵測前完全相同，有測試把關。與原計畫的差異有三點：
    - 回報的是「不同層級數」（`levels`），不是最大深度：`一、`→`（一）` 只有兩層，對應的 depth 卻是 2 與 3。
    - 目錄頁的續頁只要 2 行就合併。
    - 目錄頁目前只標記頁碼，「不要索引」留到 Phase 2 才做。

    （原訂下一步是抽查偵測精度，結果如下。）
  - **抽查結果（2026-12-25）：沒過，不進 Phase 2。** 語料是 `Q1-3` 的 14 份文件；兩份 FDA 仿單幾乎相同，只計一份，剩 13 份，其中 11 份可以量測。門檻是逐份看：最近一層標題掛錯的內文 ≤ 5%，完整路徑掛錯 ≤ 10%。11 份沒有一份達標。標錯章節比沒標嚴重：沒標時讀者還有頁碼，標錯會讓讀者去錯的地方查證。Philip 裁決先改善偵測（PR 1）。
  - **PR 1 狀態（2026-12-25）：偵測已改寫，仍只寫進診斷。** sections、切段、索引與引用都沒有改變。改善前後如下，掛錯以內文字數計：

    | 文件 | 真標題 | 準確率 | 漏抓率 | 最近一層掛錯 | 完整路徑掛錯 |
    |---|---|---|---|---|---|
    | 4-1.pdf | 64 | 67% → 100% | 55% → 0% | 63% → 0% | 84% → 0% |
    | 4-2-1.pdf | 201 | 70% → 100% | 54% → 0% | 48% → 0% | 75% → 0% |
    | 4-2-2.pdf | 284 | 72% → 100% | 16% → 0% | 35% → 0% | 78% → 0% |
    | TFDA 仿單 | 93 | 89% → 100% | 12% → 1% | 21% → 1% | 21% → 1% |
    | FDA 仿單 | 77 | 76% → 100% | 26% → 0% | 57% → 0% | 92% → 0% |
    | ICH_E3 | 129 | 0% → 100% | 100% → 1% | 全部沒有章節 → 0.4% | 全部沒有章節 → 0.4% |
    | ICH_E9R1 | 16 | 100% → 100% | 13% → 0% | 17% → 0% | 17% → 0% |
    | ICH_E6R3 | 141 | 97% → 100% | 18% → 0% | 28% → 0% | 97% → 0% |
    | 藥事法 | 160 | 66% → 100% | 0% → 0% | 15% → 0% | 60% → 0% |
    | 藥品查驗登記審查準則 | 148 | 31% → 100% | 1% → 0% | 60% → 0% | 90% → 0% |
    | 藥事法英文版 | 160 | 11% → 100% | 99% → 0% | 94% → 0% | 94% → 0% |
    | TFDA 申請須知（收錄多部法規） | — | — | — | 約 80% → 判為無結構 | — |
    | 吉舒達 DOCX（排版表格） | — | — | — | 94% → 判為無結構 | — |

    - **這些數字不能當驗收。** 規則就是看著這批文件調的，參考標題清單也倚賴編號，沒有真人標註，所以一定偏樂觀。
    - **參考清單修正了兩處，改善前後都用同一份重算。** (1) 審查準則的兩個「第一節 通則」原本被對到同一個位置。(2) ICH_E6R3 的清單只取自目錄，漏了 20 條目錄沒列到的標題（例如 3.10.1.1 Risk Identification）；這些行和目錄列出的同層標題同為斜體，因此補入。若用沒補的 121 條清單，E6R3 是準確率 86%、最近一層掛錯 8.4%，未達 5%。
    - **打散測試：** 把 14 份文件（含重複的那份 FDA 仿單）的段落或行隨機打散，各 5 次，共 70 次，沒有一次被判為有結構。
    - **規則摘要：** 書籤與目錄都要在正文找得到才算數；目錄只用來佐證正文編號；編號要連號，並有目錄或子節佐證；條文文件只認章、節、條；每個標題都帶位置（第幾個 section、第幾行）；目錄有四成以上對不上正文，或一個標題底下占全文過半時，判為 `none`。
    - **已知限制（留給驗收確認）：** (1) 「一、二、三」且句尾沒有標點的待辦，仍會被當成標題，因為它和會議紀錄的正常標題長得一樣。(2) 帶 2.1、2.2 子項的待辦清單也會。(3) 篇幅短、內容集中在一節的文件，會因「占全文過半」被判為無結構。(4) 沒有編號又不在目錄或書籤裡的小標抓不到。
  - **驗收關卡（不寫程式）的規則。** 規則先凍結，換 10–15 份沒看過的文件，至少三分之一沒有結構，並包含 Heading 樣式的 DOCX、會議紀錄與公文編號；由人看版面標註，不用編號規則產生清單。門檻同上，且無結構文件誤判為有結構的份數要是 0。看過結果又改規則，就要換一批。沒過就停在 PR 1。
  - **驗收結果（2026-12-25）：不過。** 用 15 份沒參與開發的公開文件測 PR 1 的版本（`a28fa86`），其中 10 份有章節、5 份沒有。

    | 門檻 | 結果 | 判定 |
    |---|---|---|
    | 最近一層標題掛錯 ≤ 5%（看最差一份） | 最差 68.6% | 不過 |
    | 完整路徑掛錯 ≤ 10%（看最差一份） | 最差 97.4% | 不過 |
    | 無章節文件誤判為有章節 0 份 | 真實文件 0／5；自製待辦清單 2／2 誤判 | 真實文件通過，已知弱點仍在 |

    - 10 份有章節的文件只有 3 份達標。另有 4 份被判為無結構：沒有標錯，但也沒有章節可用。
    - **抓到的都是真標題，問題在漏抓。** 漏掉「附件」「發言摘要」「參考文獻」這類沒編號的標題後，後面的內文會繼續掛在前一章。
    - **掛錯全部來自編號與目錄頁的推測。** 用到作者設定標題的 2 份都是 0%（一份 PDF 書籤、一份網頁；網頁那份是量測時繞過匯入錯誤後的結果）。
  - **裁決（Philip，2026-12-25）：只採用作者設定的標題。** 標錯章節比沒標嚴重，所以只有 PDF 書籤、Word 標題樣式與 HTML h1–h6（tier `outline`）能產生可用章節。
  - **PR 2 狀態（2026-12-25）：已實作；第二次驗收不過（見下）。** 後續功能只能從 `StructureResult.usable_headings` 取得章節，推測結果（`toc_page`、`numbering`）在那裡一律是空的；`detected_headings` 含推測，只供診斷與測試。診斷面板會註明「只是推測，不會用來標示章節」。偵測規則、sections、切段、索引與引用都沒有改變。
    - **代價：** 能標章節的文件變少。那 15 份裡，10 份有章節的只剩 2 份可用（原本 6 份），中文 PDF 大多標不到，其他文件照舊顯示頁碼或段落。這 15 份已看過結果，只能用來開發，不能當驗收成績。
    - **刻意不做：採用推測結果。** 試算過兩種補救：遇到「附件、參考文獻」就結束前一章，最差一份仍掛錯 62.1%；再加上每個標題最多管 800 字，仍有 8.6%，而且兩種都照樣誤判待辦清單。**重新考慮的條件：** 重驗通過後，實際使用發現標得到章節的文件太少而影響使用，並且有新做法能處理沒編號的標題與待辦清單，再用另一批沒看過的文件驗收。
    - **刻意不做：讀取 Word 自訂樣式的大綱層級，或放寬「一個標題底下占全文過半就退回」。** 兩者一起放寬的試算中，最差一份掛錯 89.7%，還有一份沒有章節的新聞稿被判為有章節。重新考慮的條件：客戶的 Word 檔普遍使用自訂標題樣式，且有不靠放寬退回規則的做法。
  - **第二次驗收的規則（已執行，結果見下）：換一批新文件重驗，不寫程式。** 開始前定好、看過結果不再改：
    - 10–15 份新文件，不和前兩批重複或同源，下載前先給 Philip 看清單。
    - 至少 5 份正常使用標題樣式的 Word（含中文）、3 份有書籤的 PDF、3 份網頁、3 份無章節文件（含真實待辦清單或會議紀錄）。
    - 門檻不變，計分對象是 `usable_headings`；另外報告有多少份標得到章節，不設門檻。計分腳本執行前先由另一人或另一個模型複核。
    - 作者只標大章、沒標小節時，照舊算掛錯，並分開列出比例。
    - **待 Philip 裁決（原訂重驗通過後；重驗未通過，仍未裁決）：** 第一版是否只在引用標示章節、先不改切段。
    - **執行前的裁決（Philip，2026-12-25）：** 只計文章本身的文字；C1 的章與節若被放在同一層，照算完整路徑掛錯；標註定案。
  - **第二次驗收結果（2026-12-25）：不過。** 用 14 份新的公開文件測 PR 2 的版本（`5976065`），其中 11 份有章節、3 份沒有。規則、標註與計分腳本在執行前凍結，正式計分只跑一次。

    | 門檻 | 結果 | 判定 |
    |---|---|---|
    | 最近一層標題掛錯 ≤ 5%（看最差一份） | 最差 48.83%（H1） | 不過 |
    | 完整路徑掛錯 ≤ 10%（看最差一份） | 最差 100%（H1） | 不過 |
    | 無章節文件誤判為有章節 0 份 | 真實文件 0／3；自製待辦清單 0／2 | 通過 |

    11 份有章節的文件只有 6 份標得到章節，其中 5 份超標：

    | 文件 | 最近一層掛錯 | 完整路徑掛錯 | 主要原因 |
    |---|---|---|---|
    | D5 Word（英國行動計畫指引） | 0% | 0% | 合格 |
    | D4 Word（西澳無障礙指引） | 10.80% | 10.80% | 部分標題沒設樣式或用自訂樣式；11 句內文被作者設成標題 |
    | D3 Word（FedRAMP 範本） | 11.25% | 11.25% | 附錄標題用自訂樣式，程式只認 `Heading N`／`標題 N` |
    | H3 網頁（W3C 無障礙簡介） | 29.45% | 29.45% | 標題對到頁內目錄的同名文字 |
    | C2 Word（國科會計畫書） | 38.98% | 38.98% | 作者只替部分標題設樣式，漏掉的 26 個都是一般內文樣式 |
    | H1 網頁（甲狀腺癌治療） | 48.83% | 100% | 標題對到頁內目錄；大標題對到文章開始前的同名文字 |

    - **另外 5 份完全沒標章節，掛錯 0% 不代表標對。** C1（Word）與 H2（網頁）因單一區段占全文過半而整份退回；P3、B5、C5（PDF）因書籤有四成以上對不到正文而不採用。
    - **「作者設定的標題就可靠」這個前提不成立。** 第一次驗收只有 2 份用到作者設定的標題，都是 0%，樣本太少。這次看到三種反例：對錯位置、只設了一部分標題、把內文設成標題。
    - **試算，不是驗收成績：** 若略過頁內目錄並讀取 Word 自訂樣式的大綱層級，H3、D3 會進到門檻內，但 H1（11.43%／20.49%）、D4（8.48%）、C2（38.98%）仍超標。讀取自訂樣式目前列為刻意不做（見上），要做得先重新裁決。
    - **限制：** 標註由一個 session 完成，沒有第二人獨立標註；原因分析也沒有第二人複核。這 14 份已看過結果，之後只能用來開發。
    - **證據：** `local/a12_recheck_2026-12-25/`（不進版控，只在開發機）：從 `驗收結果.md` 看起，另有原始輸出 `result.json`、規則、標註、文件與計分腳本。凍結檔 `frozen-scoring.sha256` 的 sha256 是 `2160b3eef149f92ab8469bba2b619345318c2eeba847d9169eb2f8f26a1b65d6`。
  - **下一步（2026-12-25）：Philip 先重新檢視需求與驗證方法，之後才決定方向。** Phase 2 不啟動，偵測結果維持只供診斷。待選的方向：(A) 先不顯示章節；(B) 修正後換新文件再驗收；(C) 改成只保證作者設定的標題位置正確。
  - **PR 1 刻意不做：** 排版表格型 DOCX 的抽取（獨立的抽取問題；目前由自我檢查判為無結構）。重啟條件：客戶文件中這類 DOCX 多到影響使用。
  - **Phase 1 — detection only; no chunking change, no re-index.** `detect_headings(path) -> list[Heading] | None` with the cascade above; each layer must fail independently and fall through, and the `D` case must leave behaviour bit-identical. Feed the result **only** into the `A6a` diagnostics panel ("detected N sections, max depth M") so detection accuracy can be validated against real files **without paying the re-index cost**. Two known traps: a detected TOC page must be flagged *not to index* (or it pollutes retrieval with its own entries), and consecutive TOC pages must be merged. Heading depth is derivable from the numbering itself (`5.2.1.1` → 4; `三、` → 1; `51.` → 2); the zh-TW convention (`壹、` → `一、` → `（一）` → `1.` → `（1）`) is a published standard, so the patterns target a spec rather than guesswork. `ExtractionResult.details` is already documented as "free-form so a new format adds signals **without a schema change**" — the landing spot exists.
  - **Phase 2 — boundaries + ancestor path (requires re-index).** Only after Phase 1 passes the acceptance gate above, and reading `usable_headings` only: `chunk_sections` respects heading boundaries, `heading_path` lands in the chunk row, Chroma metadata, and the citation label. Touches `citation_payload`, the UI citation rendering, and eval `expected_evidence` matching — plan those together.
- **Per-source structure flag (decided 2026-08-22):** record on each source whether a usable structure signal was found, and **which tier produced it** (`outline` / `toc_page` / `numbering` / `none`). It belongs in the `A6a` diagnostics payload (`sources.diagnostics_json`) — the panel already exists and this is exactly the kind of extractor-known fact it was built for. Its job is **index-time gating**: a source without author-declared headings (any tier but `outline`, decided 2026-12-25) must not spend LLM tokens on `Q1-7`'s section summaries. It is *not* needed as a query-time filter — a source with no detected nodes contributes nothing to the section arm automatically.
- **Known corpus risk:** the target deployment's documents are research reports **plus vendor-authored documents of unpredictable structure**. The `none` tier is therefore expected to be **larger in the real corpus than the 23% measured above**, and mixed-structure notebooks (some sources structured, some not) will be the norm rather than the exception. Two consequences: (1) the `none` path is the *primary* path, not an edge case — it must be bit-identical to today's behaviour; (2) mixing creates a retrieval-fairness problem that `Q1-7` must solve, not this item.
- **Deliberately not doing — external structure libraries.** Surveyed 2026-08-22: **PyMuPDF** is the most mature and fastest but is **AGPL**, a licensing risk for customer deployments — excluded on that basis alone. **Docling / Marker / MinerU / unstructured** are accurate but are ML layout pipelines requiring model downloads and inference, which contradicts this project's lean-dependency rule. **libpdf** targets exactly this problem but is still 0.0.1. **GROBID** — **excluded (decided 2026-08-22).** It is only strong on genuine academic papers; the customer corpus is research reports and vendor-authored documents with unpredictable structure, so its narrow assumption does not hold, and it would add a Java service for a subset of a subset. Conclusion: no drop-in lightweight library exists; the cascade above is ~200–300 lines with **zero new dependencies**.
- **Unlocks:** [`QUALITY.md`](QUALITY.md) `Q1-7` (section summaries as a third retrieval arm).

#### [ ] A6 · Web page as a source
- Paste URL → server-side fetch → readability extraction (`beautifulsoup4` already a dep) → existing chunk/embed pipeline. **Must add SSRF guards (block private IPs) and respect the customer's egress policy.**
- **SSRF guardrail for implementation:** only allow `http`/`https`; resolve DNS and block loopback/private/link-local/multicast/reserved IP ranges; re-check every redirect target; cap redirects, response size, and request timeout; restrict accepted content types; optionally support deployment allow/block lists; record URL/status/diagnostics without copying full fetched content into audit/governance logs.

#### [~] A6b · PowerPoint decks as sources (.pptx)
- **Phase 1 done.** `_extract_pptx` (`app/ingest.py`) emits `slide N` (title first, then body text), `slide N table K`, and `slide N notes`, in that per-slide order — PPTX shape order does not follow visual reading order, so a predictable order beats a fake one. Sections flow through the normal chunker, so short slides pack together and citations become spans (`slide 1 – slide 2`) rather than one tiny vector per slide.
  - **Grouped shapes are walked recursively** (`_iter_pptx_shapes`). This is the PPTX form of the nested-table bug: a flat `slide.shapes` walk finds *nothing* on a slide whose author grouped its text boxes, and the slide would index as empty. Covered by a test that asserts the flat walk would miss it.
  - **Speaker notes get their own `_section_kind` (`slide_notes`)** so the chunker never merges presenter cues into slide-body chunks — they are a different register, and a citation should say which one an answer came from. Found by inspecting real output, not by spec.
  - **Visual-only slides are reported, not silently empty:** pictures/charts/SmartArt increment `slides_without_text`, raising the `pptx_visual_only_slides` A6a warning that names OCR/vision as the missing capability. A slide holding only a table does **not** count as visual-only.
  - Diagnostics also carry slide/table/notes/image counts. Dependency: `python-pptx` (pulls Pillow + XlsxWriter transitively).
- **Phase 1 — text-first ingestion (as specified):** extract slide titles, body text, tables, and speaker notes into slide-scoped sections (`slide N`, `slide N notes`, `slide N table K`) that flow through the existing chunk/embed pipeline. Keep slide order and location labels stable so citations can point back to a specific slide. Visual-only slide content should be surfaced in ingestion diagnostics as unsupported visual content.
- **Phase 2 — image understanding after OCR / vision support:** only revisit embedded images, screenshots, diagrams, and visual-only slides after A8 OCR and/or A9 vision support is available. OCR can extract text from screenshots; a vision-capable model is needed for chart/diagram/photo semantics. The resulting text should be stored as explicit sections such as `slide N image K OCR text` or `slide N image K visual description`, with diagnostics showing which method was used.
- **MVP guardrail:** do not block Phase 1 on image understanding; ship text-first PPTX support first, then add Phase 2 only when the required OCR/vision capability exists or a customer explicitly needs it.

#### [x] A6c · Spreadsheet sources (.xlsx / .csv)
- **Done (MVP).** `.xlsx` / `.csv` ingest through a single access helper (`_read_xlsx_sheets` / `_read_csv_sheet` in `app/ingest.py` — the documented python-calamine swap-point). Q&A sheets are detected by configurable column synonyms (`[spreadsheet].qa_question_synonyms` / `qa_answer_synonyms`, so 客戶提問 / 回覆內容 resolve) plus the headerless two-column case, which is ingested as Q&A **and flagged as auto-detected**. Everything else falls back to bounded generic-record chunks and says so via the `spreadsheet_generic_records` warning, which also states the MVP's limit (semantic lookup yes; exact filtering/counting/aggregation is `A6d`). Header inference is deliberately conservative — sentence-shaped cells and rows that aren't terser than the data below are treated as data, since mislabelling a row as a header silently deletes a record.
- **Chunking:** one chunk per Q&A row, unless the answer alone exceeds the budget — then it splits into parts that each repeat the preamble and the question (`sheet "FAQ" row 12 part 2/3`). Records use token-aware adaptive packing against `[spreadsheet].embed_token_budget`, and a single over-budget row splits into column-group parts that each repeat the identifier column (`sheet "X" row 7 part 2/3`); a single cell larger than the budget — including column 0 — is split in place with its column name repeated, rather than emitted whole. Spreadsheet extraction returns `ExtractionResult.pre_chunked=True` so `chunk_sections` does **not** re-pack rows — sentence packing across rows would glue unrelated records together and destroy the `sheet "X" row N` citation labels.
- **Diagnostics (A6a):** per-sheet detected type, header decision, row/column/chunk counts, skipped hidden sheets, row/column truncation, uncached-formula count (a second bounded pass, run only when the first pass saw blanks — `data_only=True` makes uncached formulas read as empty), wide-sheet warning, and for CSV the encoding decision (BOM → strict UTF-8 → `charset-normalizer`, Big5/CP950 expected) with replacement-character count plus the sniffed delimiter.
- **Deferred to their own items:** records/metrics *detection* rules beyond the generic fallback, and the structured table-query tool (`A6d`). The sheet-type taxonomy in [`SPREADSHEET_INGESTION.md`](SPREADSHEET_INGESTION.md) stays the reference.
- **As-specified scope, kept for reference (all of it shipped):**
- Extract workbook/sheet metadata, detected header rows, bounded row groups, and compact table summaries into sheet/table-scoped sections. Chunk rows as structured records rather than flattening entire sheets into one blob; preserve sheet name, row range, and column names in chunk metadata/location.
- **MVP priority:** implement Q&A-style sheets first (`question` + `answer`, optional category/tags/keywords) because they are naturally aligned with RAG and require no numeric recomputation. Treat each Q&A pair as the minimum semantic unit.
- **MVP scope:** Q&A detection only; every other sheet shape falls back to bounded generic-records chunking, stated in diagnostics. General records and numeric reports are the likely next formats (high enterprise demand) but ship as their own items — keep the sheet-type taxonomy in `SPREADSHEET_INGESTION.md` as the reference.
- **MVP guardrail:** enforce row/column/file-size caps via a `[spreadsheet]` config group (`app/config.py` convention; chunk-shaping values require re-indexing). Skip hidden/very-hidden sheets by default and record them in diagnostics. Detect CSV encoding (BOM → UTF-8 → `charset-normalizer` fallback; Big5/CP950 expected in zh-TW corpora) and surface the decision plus replacement-character count. Warn on formula-heavy/very-wide sheets and on chunks exceeding the embedding-token window, and show a preview in ingestion diagnostics so users can see how tabular data was interpreted. Parser: `openpyxl` read-only + stdlib `csv` behind a single extraction helper (documented `python-calamine` swap-point). Full details in [`SPREADSHEET_INGESTION.md`](SPREADSHEET_INGESTION.md).
- **Embedding-text shape (decided):** one trimmed-preamble text per chunk — semantic context (sheet/category/question/columns) in the embedded text, constant fields (workbook filename, row numbers, detection notes) in chunk metadata. Record chunks use token-aware adaptive row packing with identifier-repeating splits for over-budget rows, so e5's silent 512-token truncation cannot hide indexed-but-unsearchable rows. Details and escalation path in [`SPREADSHEET_INGESTION.md`](SPREADSHEET_INGESTION.md).

#### [ ] A6d · Structured table-query tool for spreadsheet sources (customer-driven)
- **What:** exact filtering, counting, sorting, aggregation, and joins over ingested spreadsheet data — the other half of the spreadsheet division of labor (see `SPREADSHEET_INGESTION.md` "Division of labor"). RAG records chunks (`A6c`) handle point lookups and semantic/free-text search; this tool handles the COUNT/SUM/rank/filter questions that top-k vector retrieval structurally cannot answer completely and LLM arithmetic cannot answer reliably.
- **Storage:** normalize sheet rows into SQLite at ingest time (per-source rows keyed by source/sheet/row; `A6c` chunk/source metadata already records columns and row ranges). Reuses the existing DB — no new infrastructure.
- **Query interface:** the LLM emits a constrained filter/aggregate spec (a small JSON DSL) that the app validates and executes; never interpolate model output into SQL strings.
- **Interaction (recommended):** routed, not always-on. Deterministic pre-filter first (notebook has no table sources → pure RAG, zero added cost), then a one-shot route decision (`rag | table | both`) folded into the existing query-rewrite LLM call; `both` merges results at context assembly, not at ranking. Table-path failures (invalid spec, missing table, unexpected empty result) are detectable and fall back to RAG with an explicit caveat. Requires the chat model to pass the JSON-following diagnostic (O1 probe pattern).
- **Presentation:** table results need their own citation shape (workbook · sheet · matched-row count) linking back to the source preview.
- **Guardrails:** preserve per-user/per-notebook authorization on every query; cap result rows; audit query specs without logging cell contents; add a routing-accuracy eval type before trusting the router (the current Eval Workbench has no table-routing accuracy metric or result type).
- **Why customer-driven:** a big lift (structured storage, query DSL, routing, result UX, new eval type); the transition risk is mitigated by the `E2` default spreadsheet-aggregation policy.

#### [x] A7 · Subtitle files as sources (.srt / .vtt)
- **Done.** `_extract_subtitles` (`app/ingest.py`) strips cue indices, timestamp lines, the WebVTT header + NOTE/STYLE/REGION blocks, and inline VTT tags, and collapses rolling-caption repeats — leaving the spoken text as one `transcript` section that flows through the existing chunk/embed pipeline. `.srt`/`.vtt` added to `ALLOWED_EXTENSIONS` + the upload accept list. No new deps. Pairs naturally with A1 meeting minutes. Verified end-to-end (upload → indexed → clean transcript chunk).
- **Follow-up:** WebVTT voice-span speaker names and all cue timestamps are dropped, and the whole file is one `transcript` section → `T1c` / `T1d` (meeting-transcript trial-readiness batch).

#### [ ] A8 · OCR for scanned PDFs / images
- `pytesseract` + tesseract in the Docker image (`chi_tra` model for Traditional Chinese). Decades-old scanned research reports are likely in the customer corpus — high practical value, no LLM dependency.

#### [ ] A9 · Image search v1 (OCR + vision captions + text embedding)
- **What:** accept image sources (`.png`, `.jpg`, `.jpeg`, `.webp` initially) and make them searchable through the existing text RAG stack. The first version does **not** require a true multimodal embedding model: it extracts OCR text when available, asks the active chat model for a concise visual caption / diagram description when image understanding is supported, embeds the combined text with the configured embedding model (e.g. e5), and returns the original image as the cited result.
- **Capability gate:** image upload must be blocked unless the latest `/settings` chat diagnostics include a successful `image_understanding` probe for the active chat configuration, or the deployment explicitly enables an OCR-only image mode. If the probe is missing, skipped, stale, or failed, the upload form should reject image files with a clear message asking an admin to run the image-understanding diagnostic or disable image-source support. Do not silently accept images that would index as empty text.
- **Indexing model:** store the original image under `data/uploads/` like other sources, generate a bounded preview/thumbnail for display, then create labeled text sections such as:
  - `OCR text:` text detected by A8 or another configured OCR engine;
  - `Visual description:` Gemma/vision-model caption of visible content, chart/diagram semantics, notable labels, and likely document role;
  - `Image metadata:` filename, dimensions, MIME type, and safety/diagnostic warnings.
- **Search behavior:** use the existing text embedding and retrieval path for `ocr_text + visual_caption`. This supports text-to-image search such as "找出登入流程圖", "哪張截圖提到向量資料庫", or "找含有某段文字的掃描圖". True image-to-image similarity and visual-style matching require a future multimodal embedding collection and are out of v1 scope.
- **Presentation:** image sources should appear in the left Sources pane with a compact thumbnail/format badge and normal indexing status. The source preview drawer should show the image first, then extraction diagnostics and generated OCR/caption chunks. Citation clicks and search results should open the same preview drawer anchored to the matching image section; chat answers should cite the image by filename + section, not paste large images into the message stream.
- **Guardrails:**
  - Keep full image bytes out of audit/governance metadata; log ids, counts, dimensions, and diagnostic statuses only.
  - Cap image file size, dimensions, generated thumbnail size, and caption/OCR text length.
  - Treat vision captions as derived, fallible text; show extraction diagnostics so users can see what the model/OCR actually indexed.
  - Preserve authorization: image files, thumbnails, previews, and extracted text must remain scoped to the owning user/notebook.
  - Record upload rejection reasons when image capability is missing, but do not include user images or model captions in audit metadata by default.
- **Future extension:** add a separate multimodal embedding backend/collection (e.g. Azure AI Vision, Google multimodal embeddings, CLIP/Jina/Nomic/self-hosted) only after v1 proves the product value. Do not mix e5 text vectors and image vectors in the same Chroma collection unless dimensions/model semantics are explicitly separated.

### Tier 3 — low priority / customer-driven only

#### [ ] A10 · Audio transcription (meeting recordings)
- **Low priority unless a customer explicitly needs it.** Needs a Whisper-class endpoint (customer serving has none). Local CPU whisper is slow. Mitigate with A7 (accept transcripts) until infrastructure exists.

#### [ ] A11 · Audio overview / TTS, mind map
- **Low priority unless a customer explicitly needs it.** TTS not available on the serving side; mind map needs a self-hosted render lib (markmap/mermaid — no-CDN rule). Nice-to-haves, not this phase.

---

## Engineering maintenance

Not product-facing. Codebase-structure work that is neither a performance nor a retrieval-quality item, kept here so it has a durable home rather than a one-off review list. Same tick-off format.

#### [ ] M1 · Extract shared web helpers into `app/web.py` to break the import cycle (from review item MNT-2, 2026-08-22; planned and deferred 2026-12-25)
- **Current state (2026-12-25, `7144c7d`):** `app/main.py` is **5,530 lines / 55 route decorators**, out of 95 API routes in the whole app. It imports the `admin` / `evals` / `settings` routers at the bottom of the file, and those three modules import shared helpers back from it. Importing any of the three on its own raises `ImportError`; everything works only because `app.main` is always loaded first.
- **Why deferred:** users see no difference, and `app/main.py` would shrink by only about 290 lines. The cycle has not actually blocked splitting: #59 took the file from 5,669 to about 2,800 lines with the cycle in place.
- **Restart condition:** do step 1 right before a feature that adds a new block of routes to `app/main.py` is scheduled (for example `C1`), or before extracting an existing block. Do not run it alongside other open PRs that edit `app/main.py`.
- **Priority:** low (P3), condition-triggered.
- **Step 1 — break the cycle, move no routes (own PR, pure move).** A trial on a throwaway copy passed the full suite (same 1121 passed / 4 skipped as the baseline) with identical routes, dependencies, middleware order, template globals and multipart allow-list. It ran on fastapi 0.165.0 / uvicorn 0.54.0, older than `requirements.txt`, with no browser or Docker check.
  - *Move these 28 names:*
    - Page: `BASE_DIR`, `templates` (with **every** `templates.env.globals[...]` registration), `render`, `NOTE_KINDS`, `NOTE_FORM_OTHER_FIELDS_BYTES`, `NOTE_CONTENT_MAX_CHARS`.
    - Sign-in: `SECRET`, `SESSION_COOKIE_NAME`, `SESSION_MAX_AGE_SECONDS`, `PASSWORD_CHANGE_ALLOWED_PATHS`, `current_user`, `require_login`, `require_admin`.
    - CSRF and forms: `CSRF_COOKIE_NAME`, `CSRF_FORM_FIELD`, `CSRF_HEADER_NAME`, `FORM_MAX_BYTES`, `TEXT_FORM_LIMITS`, `csrf_token_for_request`, `csrf_input`, `csrf_token_matches`, `verify_multipart_csrf`, `_is_multipart_csrf_check`.
    - Other: `parse_utc`, `LOCAL_TIME_FORMATS`, `local_time`, `_json_download`, `record_audit_event`.
  - *Leave in `main`:* `app`, lifespan, `configure_logging`, the three middlewares and the exception handlers (bound to `app`, or import-time side effects), plus helpers only `main` uses (`render_error`, `friendly_error_message`, `relative_time`, `sql_like_escape`). `get_notebook` and similar are domain logic, not web helpers.
  - *Order of work:* (1) write a test that imports each of the three modules in a fresh process and asserts `app.main` was not loaded, and see it fail; (2) move the names, import them back into `main` so `main.<name>` still resolves, and point the three modules at `app.web`; (3) add `web` before `admin` to the reload lists in `tests/ui_helpers.py`, `tests/test_evals_judge.py` and `tests/test_domain_policy_evals.py`, plus an assertion that `web` sees that test's own secret and config; (4) update the locations named in `AGENTS.md`, `CLAUDE.md`, `DEVELOPMENT.md`, `SECURITY.md`, `I18N.md` and `UI.md`.
  - *Check:* `git diff --color-moved`; compare routes, dependencies, middleware order, template globals and the multipart allow-list before and after; full suite on the pinned dependencies; walk through sign-in, upload and the admin pages at desktop and mobile widths. *Undo:* revert the PR — no schema or data change.
- **Step 2 onwards — move one block of routes per PR, only when needed:** auth (about 890 lines), Studio tools (about 500), notebooks and notes.
- **Risks, in the order they are likely to bite:**
  - **A forgotten reload list stays green.** With `web` missing from the lists the trial still passed all 1121 tests, while `web` kept the previous secret and config, so a test that overrides either would be checking stale values.
  - **Moving routes can silently disarm monkeypatches; step 1 does not reduce this.** Tests that assert a stub is *never called* pass when the patch lands on a name the moved route no longer reads. Known case: `test_active_account_verification_lease_returns_429_without_hashing` patches `main.verify_password`, which `main` would keep importing for the change-password route. When moving a block, repoint its patches in the same PR and break each such behaviour once to see the test go red.
  - **`_is_multipart_csrf_check` compares `__module__` with its own `__name__`,** so it must move together with `verify_multipart_csrf`. Leaving it behind makes startup fail; do not fix that by matching on the function name alone.
  - **Log names change:** `session_revoked`, `password_change_required_redirect`, `audit_event_failed` and the multipart `csrf_rejected` move from `app.main` to `app.web`. Note it in the CHANGELOG.

#### [ ] M2 · Raise PBKDF2 iterations to 600,000 with rehash-on-login (reviewed 2026-09-12, deliberately deferred)
- **Current state:** password hashing is PBKDF2-HMAC-SHA256 at 200,000 iterations — above the NIST floor, about a third of OWASP's current figure. The full reasoning, the measured costs, and what a correct change would involve are recorded in [`SECURITY.md`](SECURITY.md) → *Password hashing cost*.
- **Why deferred:** iteration count buys a linear factor while the SEC-4 rate limiting, the PBKDF2 concurrency leases, and the move toward SSO already bound the realistic attack paths. Changing the constant alone would not protect any existing account.
- **Restart condition:** a customer or compliance requirement naming a KDF or iteration count, local passwords becoming the primary login path at scale, or suspected exposure of `data/app.sqlite3`.
- **Priority:** low — customer-driven only.

#### [ ] M3 · Lock transitive dependencies with a compiled lock file (reviewed 2026-09-12, deliberately deferred)
- **Current state:** `requirements.txt` pins the **17 direct** dependencies; CI installs **108 packages**. The other 91 are transitive (`chromadb` alone pulls opentelemetry, grpcio, onnxruntime and the kubernetes client) and carry no version constraint at all, so two installs a week apart can differ with no change in the repo.
- **What a lock file would add:** `pip-compile` (pip-tools) splits intent from resolution — a hand-written `requirements.in`, plus a generated file pinning all 108 with `# via <requester>` provenance comments, optionally `--generate-hashes` for supply-chain verification at install time. `pip-sync` then makes a venv match it exactly, *removing* stray packages an ad-hoc `pip install` left behind. `uv pip compile` is the faster modern equivalent of the same format.
- **Why deferred:** none of the three symptoms has appeared — no "green locally, red on CI with an empty diff" incident (nothing of the sort in [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md)), no unreproducible history that mattered, no upstream breakage. The CI venv cache added in #135 already gives most of the *reproducibility* benefit in practice: one `requirements*.txt` hash maps to one frozen set of 108 packages until Dependabot changes it. It is a poor-man's lock file — not version-controlled and not auditable, but enough at this size. The real cost is not running `pip-compile` once; it is the ongoing change to `setup.sh`, the Dockerfile, `docs/DEVELOPMENT.md`, and how Dependabot is configured to update a `.in`/lock pair.
- **Restart condition:** the first "green locally, red on CI, empty diff" incident; a customer deployment asking for an auditable dependency list or an SBOM; a second long-term developer whose venv starts drifting from yours; or adopting `uv` for unrelated reasons, which makes `uv pip compile` nearly free.
- **Priority:** low — condition-triggered, not scheduled.

#### [ ] M4 · Show 411/413 form rejections to the user instead of dropping them silently (2026-12-07)
- **Current state:** the CSRF middleware answers an oversized urlencoded form with 413 and a form without `Content-Length` with 411, each with an i18n message. HTMX does not swap 4xx bodies by default, and `app.js`'s `htmx:beforeSwap` hook only opts in 400 for explicitly marked result panes — so on an HTMX form (saving a note, the domain-settings forms) the user presses Save and nothing visible happens.
- **What is in place instead:** the note editor's `maxlength` is derived from `[runtime].form_max_bytes`, so the browser stops the user before the cap; the domain-settings fields carry their own `maxlength`s under the 64 KiB E2 cap. A 411 cannot come from a browser form.
- **What a fix would look like:** let `htmx:beforeSwap` surface 411/413 for any HTMX form — not swap the body into the target, but show the message in a toast or next to the submit button. It touches every HTMX form's error handling, which is why it was kept out of the CSRF fix.
- **Priority:** low — only reachable by pasting more than the editor allows through other means, or by a scripted client.
