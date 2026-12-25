# Retrieval / answer-quality backlog

Known **retrieval- and answer-quality** issues, kept separate from [`PERFORMANCE.md`](PERFORMANCE.md) (pure speed/scale). Each item lists **Issue → Impact → Fix**, a **priority**, and a **status** box. Read [`RETRIEVAL.md`](RETRIEVAL.md) first — it documents the pipeline and the tuning knobs referenced here.

**Deployment context:** the serving side is **borrowed** — Gemma 4 31B (chat) + multilingual-e5-large (embedding, 1024-dim). It is **not a single fixed host**: chat runs on two switchable machines and the deployment failed over to the older one (gpt-oss-120b) during a 2026-09 repair window. Every item below was re-checked against that on **2026-09-19** (see the 2026-09-17 addendum in [`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md)); the ones whose trade-off actually leaned on a *single* host say so in their own text, and `Q0-7` is where the model-specific validation items ended up. Moving off the earlier 1536-dim OpenAI models invalidates several empirically-tuned knobs, and every adaptation has to be **app-side** because the serving cannot be changed. The facts these items lean on, and why they lead to the trade-offs recorded here, are in [`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md).

Status legend: `[ ]` todo · `[~]` in progress · `[x]` done

---

## P0 — model-switch correctness (do before / at go-live; app-side only)

### [x] Q0-1 · e5 `query:` / `passage:` prefix
- **Issue:** `embed_texts` (`../app/llm.py`) sends raw text; multilingual-e5 expects `"passage: "` on indexed chunks and `"query: "` on search queries.
- **Impact:** Noticeably worse retrieval — the model was trained expecting those prefixes. **Highest-value quality item; only fixable in our code.**
- **Fix:** **Done.** `embed_texts(..., role="query"|"passage")` prepends a **settings-driven** prefix (`/settings` → *Embedding query/passage prefix*), default empty so OpenAI and other models are unaffected (the app stays embedding-model-agnostic). Ingest embeds with `role="passage"`, retrieve with `role="query"`; the prefix only changes the text sent to the API, never the stored chunk. For e5, set the prefixes to `query: ` / `passage: ` and re-index.

### [ ] Q0-2 · Re-tune the low-confidence abstain threshold
- **Issue:** `LOW_CONFIDENCE_THRESHOLD = 0.25` (`../app/retrieval.py`) was tuned against OpenAI-1536; e5-1024 cosine scores have a different distribution.
- **Impact:** Over-abstaining ("I cannot determine that…") or under-abstaining (hallucinating) on the new model.
- **Fix:** Re-measure the score distribution on a representative set (needs Q1-3) and re-set the threshold.
- **⚠️ Measured limit of threshold tuning (E1e-2 judged run, 2026-07-25, threshold 0.3):** the score gate **cannot** be tuned to catch every unanswerable question, because retrieval score measures *topical similarity*, not *answerability*. On a 22-item judged set, two unanswerable questions that were fully on-topic but whose specific fact was absent ("平台部署的伺服器硬體規格", "使用者教育訓練的排程") scored **0.845 / 0.858** — inside the answerable items' range (**0.839–0.991**, avg 0.952). The two distributions overlap, so no threshold separates them; raising it to catch these would falsely refuse real questions. Off-topic unanswerables behaved as expected (0.151 / 0.177 → correctly gated).
- **Consequence:** the score gate is only the *first* of two refusal layers; the second is the model declining per `SYSTEM_PROMPT`, which caught exactly the two the gate missed, with **zero** false refusals on 18 answerable items. Treat threshold tuning as a way to reduce cost/latency on clearly off-topic queries, **not** as the primary hallucination defense. `E1e-2` measures both layers (see `answer_is_refusal` in `../app/evals.py`).
- **Correction (2026-09-19): the gate does not read a cosine score, and both of its layers depend on the *chat* model.** The Issue line above predates the rerank blend and names the wrong dependency. `retrieve()` returns `rerank_chunks`' output, which **overwrites** `score` with `combined = rerank_weight·rerank_score + rerank_base_weight·hybrid_score`, and `rerank_weight` defaults to **0.8** (`../app/config.py`). `top_score` in `../app/main.py` is that combined value, so **~80% of what the threshold is compared against is chat-model output**, not e5 similarity. The measured values in the bullet above (0.839–0.991, avg 0.952; 0.151 / 0.177) are combined scores on one chat host, not cosine distances. Consequences: (a) re-tuning is **per chat model**, not a one-off — a host switch moves the distribution the threshold sits in; (b) layer two (the model declining per `SYSTEM_PROMPT`) is chat-model behaviour by definition, so "zero false refusals on 18 items" is a per-model observation; (c) when reading two runs' low-confidence rates, check the `chat_model` row in the Eval compare view's LLM diff (O5c) before attributing a difference to the threshold. Whether the embedding change *also* moved the remaining 20% is untested and stays part of this item.

### [ ] Q0-3 · Validate JSON for query-rewrite + rerank — **merged into `Q0-7`**
- **Issue (original wording kept):** Rewrite (`parse_json_strings`) and rerank (`parse_rerank_scores`) need clean JSON; Gemma's formatting / optional `<|think|>` reasoning may differ from GPT.
- **Impact:** A parse failure falls back to single-query retrieval / hybrid order — degraded quality, and at the time this was filed, invisibly.
- **Merged (2026-09-19) into `Q0-7`, which replaces the model-specific framing.** Naming Gemma as *the* validation target stopped being correct once chat became two switchable hosts (see the 2026-09-17 addendum in [`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md)). Two parts of the original fix are also already done and should not be re-done: JSON output can now be **constrained** where the endpoint supports it (`STRUCTURED_OUTPUT_SCHEMAS` covers `rerank` and `query_rewrite`, probed and fail-closed per connection), and the fallbacks are no longer silent at the log level — `parse_json_strings` / `parse_rerank_scores` salvage and emit `json_strings_salvaged` / `rerank_scores_salvaged`, plus `rerank_empty_scores`. What is left is what `Q0-7` carries: those signals are **not aggregated anywhere**, so nobody sees a rate. **Tick with `Q0-7`.**

### [ ] Q0-4 · Validate `[N]` citation formatting — **merged into `Q0-7`**
- **Issue (original wording kept):** Only chunks the answer cites with `[N]` are shown (citation filtering); this depends on Gemma following `SYSTEM_PROMPT`.
- **Impact:** A well-grounded answer can render with missing or wrong citations.
- **Merged (2026-09-19) into `Q0-7`.** Unlike `Q0-3` there is no constrained-decoding equivalent — citations are emitted in prose — so this genuinely needs a behavioural check. It does not need a new one: `E1e-2` already scores `citation_correctness` per judged run, and every run freezes `chat_model` in `llm_snapshot_json` (O5c), so the per-host answer already falls out of existing runs. The one piece of net-new work is the model-agnostic fallback the original fix proposed — show the top chunks when no `[N]` parses — which should be built regardless of host. **Tick with `Q0-7`.**

### [~] Q0-5 · Check chunk size vs e5-large 512-token limit
- **Issue:** A 400-char CJK chunk + a `"passage: "` prefix may approach/exceed e5's 512-token input and get **silently truncated**.
- **Impact:** Chunk tails dropped from the embedding → lost recall on long CJK / table chunks.
- **Fix:** **Tooling landed; measurement pending in the target data/runtime.** Run `python -m tests.inspect_e5_chunk_tokens` against indexed deployment data with the `intfloat/multilingual-e5-large` tokenizer cached/available. The script prepends the passage prefix, counts tokens including special tokens, reports all/CJK/Latin/mixed/table p50/p95/p99/max, and prints over-512 examples. If real customer chunks exceed 512, lower `CJK_TARGET_CHARS` / tune table chunking and re-index; otherwise tick this off.
- **Current local measurement (2026-06-19):** 6,406 indexed chunks scanned; p95 = 285 tokens, p99 = 359, max = 874; 10 chunks (0.2%) exceed 512, all classified CJK. The over-limit cases are concentrated in long extracted pages / dense medical-label style text, not ordinary Latin chunks. Keep this open until the target customer corpus is measured and a chunking/table strategy is chosen for over-limit CJK chunks.
- **Now observable in production (A6a, 2026-07-25):** each source's ingestion diagnostics carry a `chunk_over_token_budget` warning counting chunks whose *estimated* token length exceeds `[diagnostics].embedding_token_budget` — `estimate_embedding_tokens` in `app/ingest.py`. That makes the over-limit case visible per source on the customer corpus without shipping the tokenizer, so this item no longer depends on someone remembering to run the script. The script stays the ground truth — the warning is an estimate and can over-report.
- **Per-file pre-flight tool (2026-09-07):** `python -m tests.inspect_file_tokens <path>`
  runs the real `extract_sections` + `chunk_sections` on **one file** and counts
  real tokens, offline (no network, no DB, no vector store). It exists because
  `inspect_e5_chunk_tokens` scans *indexed* chunks and therefore cannot see the
  case that matters most — an ingest the embedding endpoint **rejected**, which
  leaves no chunk rows behind. It also prints the app's own
  `estimate_embedding_tokens` beside the true count, which is how the estimator's
  Latin 4-chars/token assumption was measured as roughly 2x optimistic on
  ID/number-dense text (1541 chars: estimate 385, actual 803).
- **Measured character-class densities (2026-09-07, e5 tokenizer, 800-char chunk):**
  English prose 0.17 tok/char, common Traditional Chinese 0.58, ID/number-dense
  0.45, table rules `├─┼─┤` 0.70, full-width punctuation 0.79, rare/variant Han
  0.67, mis-decoded text (mojibake) 0.98, no-whitespace strings 0.77. The
  800-char Latin target is safe for prose but **not** for the last five: a
  chunk at the cap can reach 560-780 tokens. The 800-char cap itself holds —
  fuzzed over 4000 random inputs, max chunk 799 chars.
- **Failures now say why (2026-09-07):** a rejection from the embedding endpoint
  used to reach `sources.error` as `Client error '400 Bad Request'` with the
  provider's explanation dropped. `_post_json_with_retry` now folds the response
  body in (see CHANGELOG), so "maximum context length is 512 tokens" is visible
  in the UI and in `logs/app.log` without reading the provider's container log.
- **Reproduced on a real customer file (2026-09-07).** An FDA drug-label PDF
  (BLA 125514 s190, 881 sections) produced exactly one chunk over the window:
  773 characters worth **533 e5 tokens**. The cause was not prose density but
  `_render_pdf_table` emitting a separator for every *empty* cell, so a sparse
  merged-header table rendered as `| | | | | |` — each pipe costing two tokens
  (`"▁"` then `"|"`) and carrying no information. The customer's symptom was an
  HTTP 400 from vLLM, which refuses an over-long input instead of truncating it,
  failing the whole 64-text batch and the whole source.
- **Both halves fixed (2026-09-07).**
  1. *Renderers.* `_collapse_row_cells` trims trailing blank cells and collapses
     each run of blanks to one, keeping "a column was empty here" without the
     repetition. Shared by PDF and PPTX (`_extract_pptx` calls
     `_render_pdf_table`); `_render_docx_table` got the same treatment plus a
     fix for its own defect — python-docx repeats a horizontally merged cell
     once per grid column it spans, so merged headers were being embedded three
     and four times over. The label went from max 533 tokens / 1 over-limit
     chunk to **max 370 / 0 over-limit**, and its table chunks from p99 503 to
     p99 366.
  2. *Estimator.* `estimate_embedding_tokens` was the reason nobody saw it
     coming: it read **193** for that 533-token chunk, because it picked one of
     two ratios from the whole chunk's language and billed a wall of pipes at
     English-prose density. It now prices per character *class* — ordinary words
     cheap, ALLCAPS and identifiers near one token per character, CJK ~0.75,
     symbols ~1 — plus a token for the space before anything that is not a word
     start. Measured on the 766-chunk label corpus: **0 misses, ~1% false
     warnings** (previously it under-read by up to 2.8x). Constants live in
     `[diagnostics].tokens_per_*`.
- **Still open.** There is no *hard* token guard before `embed_texts`: nothing
  measures real tokens at ingest time, so a document shaped unlike anything
  measured here can still slip past both the char cap and the estimate. Adding
  one means shipping the tokenizer into the app (a dependency, memory, and
  ingest latency), which is deferred until a second incident with a different
  cause justifies it.
- **Spreadsheet paths closed (2026-09-07).** `_qa_sections` and `_split_wide_row`
  were the two places that could still emit an unbounded chunk: a Q&A row was
  emitted whole at any length (1167 tokens measured on a 1500-character policy
  answer), and `_split_wide_row`'s packing loop could not split a *single* cell
  bigger than the whole budget (1150 tokens measured), column 0 included. Both
  now split through `_split_text_to_budget`, which walks the same
  sentences → soft punctuation → hard cut ladder as `chunk_sections` but measures
  in estimated tokens, since the spreadsheet path never reaches the
  character-based chunker. Nothing is dropped — every piece repeats the context
  it needs (question, or column name) and the tests assert the pieces reconstruct
  the original text.
- **Local guard added:** `chunk_sections` now drops sentence overlap when carrying it would make the next chunk exceed the configured char target. This fixes the observed dense-CJK boundary case where two ~400-char sentences could combine into one ~800-char chunk. Re-chunking the 10 local over-limit examples with the new guard produced max 320 e5 tokens. Existing indexed sources need reindexing to benefit.

### [x] Q0-6 · Starter questions ignored the source language
- **Issue:** `STARTER_QUESTIONS_PROMPT` had only a weak one-line language rule with a single CJK example, so the chat model emitted **Chinese** starter questions for **English-only** sources (observed on a real notebook).
- **Impact:** A Chinese starter question against an English-only notebook then forced cross-lingual retrieval (see Q1-4) → thin answers/citations, confusingly worse than the same question once a same-language source existed.
- **Fix:** **Done.** Strengthened the prompt to the same explicit per-language `LANGUAGE RULE` + "Do NOT translate" block used by summary/briefing. Regression-guarded by `tests/test_llm.py::test_generation_prompts_carry_strong_language_rule`.

### [ ] Q0-7 · Chat-model conformance check, keyed to the connection rather than to a model name
- **Issue:** Three separate places assume the chat model follows an instruction that nothing verifies: JSON shape for rewrite/rerank (`Q0-3`), `[N]` citation formatting (`Q0-4`), and the structural abstain marker `[[RAG_ABSTAIN]]` that E2c's refusal path depends on (`PERFORMANCE.md` `P3-1`). Each was filed as "verify on Gemma". That framing is now wrong twice over: chat runs on **two switchable machines** and switching is normal operation, not an incident (2026-09-17 addendum in [`DEPLOYMENT_CONTEXT.md`](DEPLOYMENT_CONTEXT.md)); and a per-model checklist goes stale on every model upgrade, **silently** — nothing tells you today's host was never checked.
- **Impact:** All three degrade quietly rather than failing. A rewrite parse failure costs every query but the original; a rerank parse failure drops the whole question back to hybrid order; an unparsed `[N]` renders a grounded answer with wrong or missing citations; and a model that never emits the abstain marker means E2's structural refusal **never fires at all** — the classification is fail-closed so nothing breaks, it just silently stops being a layer. `Q0-2`'s second refusal layer sits in the same family.
- **Why not "validate each of the two machines once":** it produces a list that is stale on the next model change and carries no way to tell whether the host answering *now* is on it. It also cannot observe the stated impact, which is an intermittent production fallback rate, not a verification-day pass/fail.
- **Fix — three parts, none of which names a model:**
  1. **Key the result to the connection, not the model.** Reuse the pattern established when per-connection fingerprints landed (0.10.0): store the conformance result under `chat_settings_fingerprint(settings)`, so switching hosts invalidates it automatically and reading it back is fail-closed, exactly like `chat_sampling_support` / `structured_output_shape` in `../app/llm.py`. A per-host record then falls out for free instead of being maintained by hand.
  2. **Aggregate the signals that already exist.** `json_strings_salvaged`, `rerank_scores_salvaged` and `rerank_empty_scores` are logged today but counted nowhere, so a rising fallback rate is invisible without reading `logs/app.log`. Surface them as rates (candidate home: the AI governance surfaces in `../app/governance.py`, which already records per-call events carrying `model`). Add the same for "answer parsed no `[N]`" and "answer contained no abstain marker on an item the score gate would have refused".
  3. **Build the two model-agnostic fallbacks** the original items proposed: show top chunks when no `[N]` parses, and treat a missing marker as the existing localized refusal rather than as a normal answer.
- **Decided (Philip, 2026-12-25), superseding part 3 of the fix above:**
  - A missing abstain marker is **not** treated as a refusal: `SYSTEM_PROMPT` asks for the marker only when the excerpts are insufficient, so every normal answer lacks it and all of them would be refused. An extra grounding check per answer is trialled in evals first, and its result decides whether it goes into the live path.
  - An answer with no usable `[N]` keeps its text and gets a notice; it is not refused.
  - An unchecked or failing connection does not block questions. Admins are told right after saving a new connection.
  - A behaviour check in which none of the 12 questions could be judged keeps the previous valid result and notes when the host failed to respond, because an unreachable host does not mean the model behaves differently. As soon as one question gets a verdict, the new result replaces the old one whole and shows how many were inconclusive. Rejected: always overwriting (loses a valid result to a network blip) and keeping results per behaviour (one card would mix dates).
  - Hosts are switched by editing the base URL in `/settings`, so the connection fingerprint does change with the host.
- **Corrections to the text above (2026-12-25, checked against the code):** `diagnostics_json` held **one** chat result, overwritten by every test, so a per-host record did not fall out for free (fixed in step 2). Showing the retrieved chunks when no `[N]` parses already exists (`_referenced_citations`, now `_answer_citations`); what is missing is saying so. "No abstain marker on an item the score gate would have refused" cannot be computed, because a gated question never reaches the model.
- **Progress:** [x] step 1, probe results survive storage (`shape`, `max_input_tokens`, `bound`) and citations are mapped against the chunks actually sent (2026-12-25). [x] step 2, one probe result per connection: the five most recently tested are kept and the active one is never evicted, so switching back needs no retest and testing an unsaved host leaves the live connection alone (2026-12-25; `chat_by_connection` in `diagnostics_json`, read through `chat_diagnostic_for`). [x] step 3, an answer with no `[N]`, or only numbers the prompt never had, lists the prompted excerpts under a fixed notice instead of the citation title (2026-12-25; `cite_state` in `messages.metadata_json`, from `governance.citation_state`, which the behaviour check now shares and step 4 should reuse). [ ] 4, rates from `llm_usage_events`. [x] step 5, the behaviour check itself (2026-12-25; `../app/conformance.py`, `/settings` → 檢查模型行為): three invented questions per behaviour through the live prompts, request assembly and parsers. It has only been run against fake providers; **neither real host has been checked yet**. [ ] 6, trial of the grounding check in evals.
- **Already done, do not redo:** constrained JSON output where the endpoint supports it (`STRUCTURED_OUTPUT_SCHEMAS`, probed per connection, fail-closed; it could only be enabled from step 1 on); salvage parsing in `parse_json_strings` / `parse_rerank_scores`; `citation_correctness` per judged run with `chat_model` frozen in `eval_runs.llm_snapshot_json` (O5c).
- **Relationship to the eval side:** `E1e-2` answers "how well does *this* host cite and ground", per run, offline. `Q0-7` answers "is *the current* host still behaving", continuously, in production. Both are wanted; neither replaces the other.
- **Supersedes:** `Q0-3`, `Q0-4` (both kept above with their original wording and pointing here). **Related:** `PERFORMANCE.md` `P3-1` (abstain-marker adherence), `Q0-2` (the chat-model-dependent refusal layers).
- **Raised:** 2026-09-19, from the per-item re-evaluation of the "serving side is fixed" premise.

---

## P1 — retrieval-quality improvements

### [ ] Q1-1 · Hybrid merge → Reciprocal Rank Fusion
- **Issue:** Fixed `0.7·vector + 0.3·keyword` linear blend (`merge_candidates`).
- **Impact:** Crude across differing score scales; RRF is more robust (and reduces the need for Q0-2-style weight tuning).
- **Fix:** Replace the linear blend with RRF. Documented in `RETRIEVAL.md` open follow-ups.
- **Deferred (2026-07-25) — not a rejection, a sequencing decision.** The 20-line change in `merge_candidates` is the small part; the cost is that the resulting `score` **changes scale** and three downstream consumers are calibrated on the current one:
  1. the abstain gate — `low_confidence_threshold` (0.25) is compared directly against `top_score` in `app/main.py` (`ask` + the streaming path); RRF scores start around `1/(60+1)`, so the current threshold would abstain on everything;
  2. the rerank blend — `combined = weight·rerank_score + base_weight·chunk["score"]` in `app/llm.py` mixes a 0–1 judge score with the hybrid score;
  3. Retrieval Profiles — `vector_weight` / `keyword_weight` are stored, editable profile fields (`app/evals.py`, `app/retrieval.py`, `app/config.py`), so RRF changes their meaning and needs a migration story for existing profiles, plus updates to `tests/test_config.py` / `tests/test_ui_admin.py`.
- **Restart condition (updated 2026-08-24):** `A6b` Phase 1, `A6c`, and the E1e-2 judgeability guard have landed. The remaining evidence blocker is `Q1-3`: a customer-approved representative set with reference answers where answer-quality correctness is required. Recalibrating the abstain gate or migrating profile score semantics without that measuring stick is tuning blind.
- **Third supporting argument (2026-09-19):** the rerank arm's score scale is **chat-model output**, and chat runs on two switchable hosts. `rerank_weight` defaults to 0.8, so the number the blend produces — and therefore what `low_confidence_threshold` is compared against — shifts when the host changes. This does not alter the decision or its sequencing; it removes one counter-argument, since a linear blend has to be re-calibrated per host while rank fusion does not. See `Q0-2`'s 2026-09-19 correction.
- **Upgraded from "nice to have" to a prerequisite (2026-08-22):** `Q1-7` adds a **third** retrieval arm whose score scale is not comparable to the other two, and — because a notebook mixes structured and unstructured sources — a weighted sum would silently favour sources that happen to have headings. RRF is the fix for that, so `Q1-7` cannot be turned on until this lands. It also sharpens the "recalibrate once" argument above: if `Q1-7` is coming, design the fusion for **three** arms now rather than doing RRF twice.

### [ ] Q1-2 · Keyword search → SQLite FTS5 + BM25
- **Same item as [`PERFORMANCE.md` P1-2](PERFORMANCE.md)** — full description, the CJK-tokenization blocker, and segmentation options live there (and in `RETRIEVAL.md` → *P1-2 design note*). Tick both together when done.

### [ ] Q1-3 · A harder, representative eval set
- **Issue:** The eval is saturated (Recall@5 = 100%, MRR 0.933) and built on the **demo notebook**, not the customer's hundreds-of-page research reports.
- **Impact:** Can't measure any of the above — tuning is blind.
- **Fix:** Build an eval set from representative customer-style documents with harder questions. **Prerequisite for tuning Q0-2 / Q1-1 / Q1-2 / Q1-4.** If customer data cannot leave the deployment, use the admin-only in-deployment eval workbench tracked in `ROADMAP.md` E1 to create, run, compare, apply, and export eval/profile results without exporting source data by default.

#### 進度與現場限制（2026-09-12）

**已取得（素材的一半）：** 客戶在協助排查 0.7.0 的 embedding token 問題時提供了
**兩份可公開的真實文件**，其中一份能重現該問題。它們表格密度高，正是這個部署最難處理
的文件型態。因為可公開，**這兩份可以在客戶環境外使用**——原本「資料不能離開部署環境」
是 `Q1-3` 最大的障礙，這一段被解開了。

**仍然缺的（另一半）：** 問題、客戶認可的正確答案、答案出自哪一段。注意「客戶認可」
指的是**他們確認答案正確**，不是同意我們使用檔案。少了這一層，eval 只能證明
「回答變了」，不能證明「回答變好了」。

**現場限制，決定了可行的做法（由實際跑客戶端的人回報）：**

- 實際試用的業務單位使用者**沒有餘裕替我們出題**。要求他們產出題目與標準答案，
  在這個客戶不可行。
- **多數來源資料拿不出來**，散落在各使用者的 notebook 裡。
- 必須**進客戶環境**才看得到來源與回答的實際狀況，且**任何結果都無法帶出**。

**因此 `Q1-3` 的取得方式應該從「請客戶出題」改為「從實際使用中蒐集」：**

1. **拿真實問題，而不是想像的問題。** 使用者已經問過的問題就在 `messages` 裡，
   在客戶環境內由管理員挑出代表性的題目。（伺服器日誌只記 `question_chars`，
   不記題目內容，所以日誌幫不上忙——必須在環境內看資料庫。）
2. **答案的認定由使用者回饋來判斷，而不是請他們寫標準答案。** 收集輕量回饋，成本落在
   一次點擊，而不是一份作業。目前產品**沒有這個機制**，它是這條路的前置工作，已列為
   [`ROADMAP.md`](ROADMAP.md) `E3`（評價與原因標籤 → 選填的正確答案與段落指認 →
   一鍵轉成 eval 題目）。
3. **在環境內完成評分與比較，只帶走不含內容的指標。** 這正是 `E1` Eval Workbench
   的設計目的：去識別化匯出只有設定與彙總指標，不含題目、證據與答案。
4. **先用那兩份可公開文件建立第一版題集。** 它能讓 eval 脫離 demo notebook，
   在自己的環境就能反覆調參——雖然還稱不上「客戶認可」，但比現況好得多。

**跨主機的可比性（2026-09-19 補）：** 依照第 1、2 點從實際使用蒐集題目時，題目本身與
主機無關，但**用它們跑出來的 run 有關**。chat 有兩台會切換，所以在維修期蒐集、在新機
調參，兩批 run 不能直接並列。每次 run 已經凍結 `llm_snapshot_json`（O5c），比較頁也
已經逐欄 diff 出 `chat_model`；要做的只是**看它**。這不是 `Q1-3` 的新前置工作，是判讀
時的一條紀律。

**界線（不要讓小題集撐起大決策）：** 兩份文件足以建立「比 demo 難」的第一版題集，
但**不足以支撐會改變檢索行為的決策**，例如 `Q1-2`／`P1-2` 的 FTS5 與中文斷詞——
那些需要更大、更多樣的語料。在語料補足之前，用這批題集得到的結論只能當方向，
不能當結案依據。

**對「脫離 POC」條件的影響：** [`SECURITY.md`](SECURITY.md) 的條件 2 要求
「客戶認可的代表性題集」。若這個客戶無法提供認可答案，該條件在目前的措辭下可能
**永遠無法滿足**——屆時要調整的是條件的措辭（改為可達成、且同樣能證明「調整有效」
的證據形式），而不是降低標準或宣稱已達成。這個決定尚未做出。


#### 鬆綁方案：先做 R1＋R2＋R3（2026-10-26 決定）

前提不變：客戶資料是內部資料，不能帶出客戶環境。在這個限制下，拆成三條可以並行的路：

- **R1 · 用兩份可公開文件建第一版題集（易）。** 就是上面第 4 點，至今還沒做。在自己的
  環境建立，讓 eval 脫離 demo notebook。
- **R2 · 公開的同類型文件當代理語料（中，成本主要在人工標註）。** 挑選和客戶文件型態
  相近的公開資料（表格密集的中文研究報告、政府或產業報告、年報，含中英混排），由我們
  出題並標註正確答案與出處段落。它只代表「文件型態相近」，**不是客戶認可的答案**。
- **R3 · 在客戶環境內用回饋蒐集（中）。** 接續已上線的 E3a，完成 `ROADMAP.md`
  `E3b`（選填更正與證據指認）與 `E3c`（經管理員核准轉成 eval 題目）。評分與比較在環境內
  用 E1 完成，只帶走不含內容的指標。

**R1＋R2 能解開什麼、不能解開什麼：** 可以用來調整不改變檢索行為的參數，例如
`Q0-2` 門檻、`Q1-9` 截斷；也可以先看 `Q1-1`／`Q1-2` 的方向。**會改變檢索結果的決策**
（`Q1-1` RRF、`Q1-2`／`P1-2` FTS5）上線前仍要用 R3 在客戶環境內驗證，沿用上面的
「界線」。

**刻意暫緩：** R5（題目由我們擬、客戶抽查 10–20 題）先不做。重啟條件：客戶願意撥出
幾分鐘抽查。

#### R1／R2 進度（2026-10-26）

- **R1 題集草稿完成（人工確認見下方 2026-12-25 進度）。** 兩份文件是同一藥品（Keytruda）的美國 FDA 仿單
  （英文，185 頁）與 TFDA 核准仿單（繁中，119 頁）。共 36 題，各 18 題，表格題 25 題，
  其餘是跨段落、數值、中英混用題。比對字串當時是和另一個工具抽出的原始文字比對，
  不是和 app 切出的 chunk 比對（2026-12-25 更正）。題集和原檔放在
  `local/q1_3_r1/`（不入版控）；人工確認完成前留在 `local/`，之後再決定是否搬進 `tests/`（2026-10-26 決定）。
- **harness 支援外部題集：** `tests.eval_retrieval` 新增 `--questions` 與 `--notebook-id`。
  執行前要先把兩份 PDF 上傳到一個 notebook 並等它索引完成。**尚未實跑**：需要有
  embedding 連線的環境。
- **R2 語料選定、題集草稿完成（人工確認見下方 2026-12-25 進度）。** 領域依使用者實況定為藥品仿單（中英）、
  臨床報告、醫事法規（2026-10-26 Philip 定調）。語料 12 份：
  - 客戶提供目錄 5 份：CT-P39 臨床總覽與兩份 CSR、FDA 仿單另一版、Keytruda 中文仿單 DOCX。
  - 網路下載 7 份：藥事法（中、英）、藥品查驗登記審查準則、ICH E3／E6(R3)／E9(R1)、
    TFDA 藥品臨床試驗申請須知。
  題集 49 題，含表格、條號查找、中英對照、跨文件題；比對字串當時只對原始文字驗證，不是對 app 的
  chunk（2026-12-25 更正）。題集、語料
  和清單都在 `local/q1_3_r1/`（`eval_questions_r2.json`、`r2_corpus_candidates.md`），
  人工確認前不入版控。
- **出題時發現的抽取問題（用 pypdf／python-docx 觀察到，待用 app 的抽取器驗證，可能另立項）：**
  - **相容字元（已用 app 的抽取器確認並修正，見 `Q1-12`）：** TFDA 仿單抽出的文字有約 1,370 行含康熙部首等相容字元（例如「⼀」不是
    「一」），用標準字打的查詢關鍵字比對會失敗。
  - **表格攤平：** 仿單和 CSR 的表格被攤成每列一行、沒有欄分隔；長列折行後會拆散數值與欄名。
  - **DOCX 表格內容遺失（2026-12-25 以 app 的抽取器重測，沒有重現：73 個表格、7,426 個有字的儲存格只有
    4 個沒對上；以下是當時用 python-docx 直接觀察的結果）：** Keytruda 中文仿單 DOCX 的多數表格只抽到標題、沒有表身
    （例如劑量表、療效表）。
  - **韓文字型編碼：** CT-P39 PDF 使用 pypdf 不支援的韓文字型編碼（`UniKS-UTF16-H`），
    文字可能部分遺失。
  - **彙編文件重複收錄：** TFDA 申請須知內含舊版藥事法與審查準則，和獨立法規檔內容重複，
    檢索可能命中任一份，評分要允許兩者（2026-12-25 已由 `also_accept` 支援，見下）。

#### 題集預審與評分規則（2026-12-25）

- **預審完成。** R1 36 題、R2 49 題，共 85 題，對照原文與 app 切出的 chunk：通過 47、有疑問 17、錯誤 21。
  草稿答案的數值都和原文一致；21 題「錯誤」中，19 題是比對字串在 chunk 裡一條都比不到，2 題是頁碼錯。
- **更正：** 先前寫「比對字串都已逐條驗證」，比對的是原始文字，不是 app 的 chunk。R1 繁中仿單 18 題中有
  9 題因此原本比不到：7 題是表格分隔（app 在欄位間加「 | 」），2 題是換行或空格。
- **已依 Philip 裁決套用修正，並由 Philip 確認（2026-12-25）。** 85 題的 `status` 都是「已確認」，依據是預審
  報告，**不是客戶認可的答案**，所以 `Q1-3` 不因此結案。題集、改前版本與報告（`review_2026-12-25.md`）仍在
  `local/q1_3_r1/`，不入版控。
- **同一答案出現在多份文件時都算對（Philip 裁決）。** 語料有 4 份同藥仿單，申請須知也重複收錄法規。60 題填了
  選填欄位 `also_accept`，`tests.eval_retrieval` 已支援，並標示命中的是主要文件還是其他文件。
  **刻意不做：** 後台 Eval Workbench（`app/evals.py`）不讀這個欄位。**重啟條件：** 要在後台跑這份題集，或客戶
  環境的題目也有多份文件同答案時。
- **還沒做：**
  - `Q1-13`（切長句丟逗號）的修正合併後，用新的切段重跑一次字串比對（含 `also_accept`）。
  - 在有 embedding 連線的環境實跑檢索。目前沒有這份題集的 Recall／MRR 數字。

### [ ] Q1-4 · Cross-lingual retrieval (e.g. Chinese question ↔ English sources)
- **Issue:** A query only retrieves cross-language content through the **vector** arm (multilingual embedding); the **keyword** arm (`LIKE` on tokens) is dead across scripts, and cross-lingual cosine scores run lower — so a Chinese question against English-only sources retrieves fewer/weaker chunks (some trimmed by the `0.25` abstain threshold), yielding thin answers. Confirmed on a real notebook: the same Chinese questions answered richly once a same-language source was added. Same drug in EN (FDA label) + zh (仿單) is a ready-made test case.
- **Impact:** Mixed-language notebooks under-serve questions asked in the "other" language — a likely real usage pattern for this deployment.
- **Fix (investigate, needs the Q1-3 eval set):** options to measure — (a) confirm/upgrade the embedding model's CN↔EN strength (prod e5-large > ada-002); (b) translate/expand the query into the corpus languages before retrieval; (c) language-aware abstain threshold or a small cross-lingual score boost; (d) a CJK-capable keyword arm (ties into Q1-2). Measure each against a bilingual eval set before adopting.

### [~] Q1-5 · Notebook-level domain hints and answer policy
- **Original issue:** Before E2, domain-specific terminology, abbreviations, internal product names, aliases, and required answer rules lived only in indexed source text and generic prompts. Query rewrite could miss the document's exact terminology, and final answers could drift from deployment-specific rules such as "prefer label text", "numbers must come from cited evidence", or "abstain when evidence is missing".
- **Impact:** Accuracy can look inconsistent even when the retrieval stack is healthy: synonym/alias questions miss relevant chunks, cross-lingual/domain-keyword questions underperform, and grounded answers may drift in style or evidentiary strictness. Conversely, putting a large unstructured "domain prompt" into every answer risks turning prompt text into an unofficial knowledge source and can increase hallucination/cost.
- **Fix (E2 product capability complete; customer validation pending):** structured notebook-level **domain hints** (terms, synonyms, definitions, query expansions, answer notes) plus a bounded **answer policy** are implemented with owner scoping, query-time-only expansion, independent Eval flags, immutable/canonical run snapshots, and sanitized/full export boundaries. The implementation is covered by the baseline/hints/policy/combined mode matrix, route-level authorization/CSRF/export tests, streaming marker tests, and snapshot hardening tests. Validate with the in-deployment Eval Workbench by comparing the same Eval Set with and without hints; success means synonym/domain questions improve without reducing Recall/MRR, increasing false positives, or leaking sensitive prompt/hint text into sanitized exports or audit metadata.
- **Prerequisite now in place:** the answer-quality measuring stick — **`E1e-2` answer/citation judging** (`ROADMAP.md` E1e-2, plan in [`E1E2_ANSWER_JUDGING_PLAN.md`](archive/E1E2_ANSWER_JUDGING_PLAN.md)) — is implemented. It scores answer quality, groundedness, citation correctness, and abstain correctness per judged run, separately from Recall/MRR, so E2's with/without-hints comparison can be judged on answer quality, not just retrieval hits.
- **Comparison constraint (2026-09-19):** the with/without-hints comparison is only valid **within one chat host**. Answer-policy adherence and abstain-marker emission are chat-model behaviours, so two runs straddling a host switch attribute a model difference to the hints. The Eval compare view already diffs `chat_model` from each run's `llm_snapshot` (O5c) — check that row before reading the metric diff; `ROADMAP.md` `E1g` makes it harder to miss.
- **Boundary:** Q1-3 remains **PENDING**. The representative customer-style Eval Set still requires customer-approved in-deployment data/workflow; draft generation is a suggestion path only and is not an approved substitute for customer evidence.

### [~] Q1-6 · Answer-quality judging needs *judgeable* eval items
- **Original issue:** Before the 2026-07-25 judgeability guard, `E1e-2` scored every answered item, including items that could not support the scoring. Route A graded `answer_quality` against `expected_answer`; when an item had none, the judge was asked to grade against "(none provided)" and still returned a label. Measured on a 22-item judged run: **10 of 18** answerable items came from the deterministic authoring fallback — a "quote a chunk, then ask 這段內容的重點是什麼？" template carrying **no reference answer**. Aggregate came back `answer_quality 20/20 correct, groundedness 1.0, citation 1.0` — a judge with no discrimination, on a set with no hard cases, judging itself (same model generated and graded).
- **Impact:** A perfect-looking score that means nothing. Worse, it is *confidently* meaningless — exactly the failure mode the eval exists to prevent.
- **Also found (fixed 2026-07-25):** the `substring_hit_rate` anchor was withdrawn. It measured how many `expected_substrings` appeared verbatim in the *generated answer*, but that field anchors **retrieval** evidence — `eval_item_hit_rank` matches it against chunk text, and items are populated with things like document headers. Summarising answers never repeat them, so it read ~0.28 while every answer was fine, and it also fed document headers into the judge prompt as "expected evidence". A genuine answer-side anchor needs its own field (`expected_answer_substrings`), not this one.
- **Fix:**
  1. **Done (2026-07-25).** Judgeability is explicit: with no `expected_answer` the judge's label is discarded and recorded as `not_applicable`, and `answer_quality.correct_rate` is a rate over `answer_quality.scored` (items that had a reference) with the rest counted in `answer_quality.not_applicable`. **`groundedness` and `citation_correctness` are unaffected** — they only compare the answer against the retrieved chunks, so they remain valid for every answered item. The per-item judge payload carries `has_reference_answer`.
  2. Treat the deterministic template items as **retrieval probes only**. They are sound for Recall/MRR (they test "can the engine find the passage I quoted?") but ill-posed for answer grading: "這段內容" is undefined unless retrieval returns the exact quoted chunk, so a refusal there can be *correct* behaviour. One such item flipped between answered (run #15) and refused (run #16) purely from LLM-driven rewrite/rerank variance.
  3. Build reference answers for a real answer-quality set — this is **Q1-3**'s job. Until then, read judged aggregates as smoke tests, not quality measurements, and rely on the human spot-check (`E1E2_ANSWER_JUDGING_PLAN.md` §7).
  4. **The judge is the chat model (2026-09-19).** "Same model generated and graded" is not a fixed property of this deployment — it is whatever host is configured at run time. Judged aggregates from different hosts are not directly comparable, and the "no discrimination" observation above was made on one of them. Each run already freezes the judge's identity in `eval_runs.llm_snapshot_json` (O5c); read it before putting two judged runs side by side.

### [ ] Q1-7 · Section summaries as a third retrieval arm
- **Issue:** hybrid retrieval has two arms — vector similarity over chunks, and keyword `LIKE` over chunks. Both operate at **chunk** granularity, so a question whose answer lives in a *section* ("這份報告的研究方法是什麼", "總結第四章") can only be served if some individual chunk happens to look similar to it. Document-level structure is invisible to retrieval.
- **Impact:** section-scoped questions are served by luck. This is the class of question that motivated PageIndex-style reasoning retrieval, and it is a natural fit for hundreds-of-page research reports.
- **Fix:** add a **third arm** that retrieves over *section summaries* rather than chunks, and merge its result into the existing hybrid pool.
  1. At index time, generate one short summary per usable heading node (from `A12`: `usable_headings`, author-declared only — guessed tiers yield none). This is an **increment on an existing, already-accepted cost**: `summarize_source` already runs an LLM summary per source after indexing — this extends "one summary per source" to "one summary per section", not a new class of spend. Gate it (e.g. only sources with ≥N detected sections and ≥M pages) so short documents pay nothing.
  2. Embed `title + summary` per node and store the vector in SQLite alongside the node. **Decided 2026-08-22 — do not put node vectors in the chunk collection**: `query_vectors` would then return summaries competing with chunks and break citation (a citation must point at a chunk). **And do not open a second Chroma collection**: node counts are 2–3 orders of magnitude below chunk counts (a 200-page report yields tens of nodes), so an in-memory cosine pass over the SQLite copy is fast, and it avoids extending `O0`'s dimension-generation/lock machinery to a second collection — which would roughly double that machinery's complexity for no gain. This reuses the pattern `PERFORMANCE.md` P2-1 already settled on: SQLite holds the durable vector, Chroma is the derived index.
  3. At query time: score the query against node vectors → take top-N nodes → add the chunks those nodes cover into the candidate pool with a `tree_score`, merged in `merge_candidates` alongside `vector_score` / `keyword_score`.
  4. Weight it through the existing retrieval-parameter machinery (`ACTIVE_RETRIEVAL_PARAMS` / retrieval profiles), **defaulting to 0 (off)** so the arm ships dark and is turned on only by a profile — which makes it directly A/B-able in the Eval Workbench instead of shipping and then reverting.
- **Mixed-structure notebooks are the hard part, and they make `Q1-1` a prerequisite rather than a sibling.** A notebook will routinely hold both structured research reports and unstructured vendor documents (`A12` records the expected corpus). A source with no detected headings contributes no nodes, so it is excluded from the section arm **automatically** — no query-time flag needed. But that is exactly the problem: structured sources gain a third scoring channel that unstructured sources can never receive, so their chunks are lifted **independently of relevance**, and the bias is invisible to the user. Three options were considered — (a) only run the arm when every selected source is structured (one unstructured file disables the feature: too brittle), (b) run it always and accept the bias (unacceptable: silent and unmeasurable), (c) **fuse by rank instead of by weighted score sum**. (c) wins, and it is already in this backlog as **`Q1-1` (Reciprocal Rank Fusion)** — RRF exists precisely to merge arms whose score scales are not comparable, which a section-summary score and a chunk-similarity score are not. **Treat `Q1-1` as a prerequisite for turning this arm on**, not as unrelated work; the two items were filed separately but are coupled.
- **Why not PageIndex's own design:** PageIndex retrieves by having an **LLM navigate the tree**, i.e. several sequential LLM calls per query. `PERFORMANCE.md` P3-2 already records that today's 3 sequential calls (rewrite → rerank → answer) are the single largest perceived-latency lever on the shared, borrowed endpoint; an agentic tree walk would move latency from "slow" to "unusable". The design above keeps PageIndex's insight — *document structure is a retrieval signal* — while paying for it at **index time** instead of query time, and adds **zero query-time LLM calls**. It also slots into the `asyncio.gather` that already runs the vector and keyword arms concurrently (`PERFORMANCE.md` P2-2), so the third arm costs no added latency.
- **Calibration warning:** PageIndex's headline 98.7% is on **FinanceBench** — financial filings, which have unusually regular, tabulated section structure. Research reports sit between filings and free prose. Do not carry that number over as an expectation.
- **Blocked on:** `A12` Phase 2 (there is no node to summarise until headings are detected and chunk boundaries align), **`Q1-1`** (rank fusion, per the mixed-notebook argument above), and **`Q1-3`** to prove the arm helps rather than merely changes results. `A12` Phase 0/1 are *not* blocked by any of these and should run first regardless.
- **Related:** `Q2-1` already stops chunks merging across a *register* change (table/footnote/header); this item and `A12` extend the same idea to a *topic* change.

### [~] Q1-8 · Source summaries are built from a document's first 12 chunks only
- **Issue:** `summarize_source` (`../app/llm.py`) writes each source's 2–4-sentence summary from `chunks[:12]` — the first twelve chunks in document order, roughly the first ~5k characters of CJK text or ~10k of Latin text, i.e. the opening few pages. Everything that reads `sources.summary` inherits that window: the notebook briefing, summary-mode source comparison (`U17` with a blank topic), the `A4` study guide / FAQ / timeline (`generate_artifact`), `A5` summary translation, and the summary text global search (`U9`) matches against.
- **Impact depends on document shape — it is not uniformly bad:**
  - *Reports that open with an abstract or executive summary:* the opening pages are often a reasonable basis for a short summary; the loss shows up mainly in tools that need detail from the whole document (FAQ, timeline).
  - *Meeting transcripts:* the first chunks are the opening minutes — agenda, introductions — while decisions usually come later, so the summary and everything built on it describe how the meeting started, not what it decided. This is the case that matters for the meeting-transcript customer trial raised on 2026-09-11.
  - *Vendor documents and manuals without an upfront summary:* the summary reflects the cover, table of contents and introduction.
  - *Short documents (≤ 12 chunks):* unaffected.
- **Not the same problem as `A4`'s input depth.** Even a perfect summary is 2–4 sentences, so FAQ/timeline artifacts generated from summaries stay thin by design. Feeding those tools retrieved evidence instead of summaries is a separate, larger change and is deliberately out of scope here; this item only fixes *which part of the document* the summary sees.
- **Fix options:**
  - **(a) Spread the sample — recommended first step.** Keep 12 chunks and the same prompt size, but take the first few plus the rest evenly spaced across the document. Zero added LLM calls or tokens. It trades reading-order coherence for coverage, so the prompt should say the excerpts are spaced samples (each excerpt already carries its location label).
  - **(b) Windowed map-reduce at ingest.** Summarise each window of ~40 chunks (about the 16k-character context the meeting-minutes tool already sends), then summarise the window summaries. Cost grows with length — a ~600-chunk report is ~15 window calls + 1 (**that figure is for a long report; do not carry it to a meeting transcript, which is 2–4 windows — see `ROADMAP.md` `T1a` step 2, where importing it once produced the wrong architecture**) — and runs in the ingest worker where the summary already runs, gated by chunk count. Window summaries are reusable as a coverage map for whole-document extraction and as fallback nodes for `Q1-7` when `A12` finds no structure; adopt (b) when one of those needs it, not for the summary alone.
  - **(c) Structure-aware sampling** once `A12` detects sections: sample per section instead of per position.
- **Existing summaries do not refresh themselves.** The summary is regenerated only inside (re)ingest, which also re-embeds. Shipping (a) or (b) needs either a summary-only refresh path or an explicit statement that old sources keep their old summary until reindexed — decide before shipping and say which in `CHANGELOG.md`.
- **Sibling sampling quirk — starter questions.** `_suggestions_context` (`../app/main.py`) takes the 24 newest chunk rows (`ORDER BY chunks.id DESC`) and `generate_starter_questions` (`../app/llm.py`) sends the first 8, each cut to 400 characters. Chunk ids grow in insertion order, so that is the **end of the most recently indexed source** — for a transcript, its closing remarks. Same class of problem (the sample does not represent the notebook), different code path; fix it alongside or split it out.
- **Verification:** a deterministic unit test on the sampling helper — a document whose distinctive content appears only in its second half must have that content in the summary input — observed failing against today's `chunks[:12]` before it is kept (AGENTS.md, *Writing tests that actually hold*). Output quality still needs a human spot-check on one long transcript and one long report; there is no summary-quality eval type.
- **Option (a) landed 2026-09-19, both code paths.** `spread_sample` (`../app/llm.py`) keeps the first three chunks in reading order and interpolates the rest **inclusively** across the remainder, so the final chunk is always sampled — midpoint spacing would systematically miss the end of a document, which is precisely where a transcript's decisions and action items live. Same count in, same prompt size out, no extra LLM call. `summarize_source` uses it, and appends `SPREAD_SAMPLE_NOTE` **only when the sample was actually spread**, so a short source is not told it was sampled. The starter-question path was fixed at both of its layers: `_suggestions_context` (`../app/main.py`) replaced `ORDER BY chunks.id DESC LIMIT 24` with a per-source spread round-robined across sources (`_round_robin_chunk_ids`), and `generate_starter_questions` spreads again instead of taking the first 8 — a prefix there would have put the skew straight back. Held by a unit test on the sampler plus producer-driven tests on both prompts, each observed failing against the prefix sampler.
- **Still open:** (b) windowed map-reduce and (c) structure-aware sampling remain the better fixes for whole-document coverage; (a) was always the recommended *first* step, not the end of the item. **And the refresh question is undecided:** summaries are regenerated only inside (re)ingest, so every existing source keeps its old summary until reindexed. Shipping (a) did not change that — the CHANGELOG says so explicitly — but a summary-only refresh path is still wanted.
- **Raised:** 2026-09-11, while reviewing the enterprise-workspace feature proposal.
- **Batch:** also listed as ROADMAP `T1b`, part of the meeting-transcript trial-readiness batch (review §5 試用前準備). Tick both together.


---

### [ ] Q1-9 · Keyword candidates are truncated before they are scored (from review item QLT-1, 2026-08-22)
- **Issue:** `keyword_candidates_from_sqlite` (`app/retrieval.py`) runs `WHERE … LIKE … ORDER BY chunks.id DESC LIMIT ?` and only **then** applies `keyword_score`. The cut is by recency (newest chunk ids first), not by how well a chunk matches.
- **Impact:** A **quality** problem, not only a speed one: on a large corpus an older chunk with a much better keyword match can be dropped before it is ever scored, so the keyword arm of hybrid retrieval quietly favours recently indexed sources. Independent of `P1-2` in `PERFORMANCE.md` (FTS5 + BM25) and fixable before it — e.g. rank the pre-cut by number of matched terms instead of by id.
- **Blocked on:** `Q1-3`. The fix is intuitively right but changes retrieval results, so it needs a representative eval set to show it helps rather than merely changes rankings.

### [ ] Q1-10 · Rerank 只評部分候選時，未評分的候選被整個丟掉（2026-11-10 記錄；Philip 決定先記錄、之後再做）
- **Issue：** `rerank_chunks`（`../app/llm.py`）對模型沒給分的候選是 `if rerank_score is None: continue`——不是「少一個分數、排序稍差」，而是直接從結果消失，也不會用 hybrid 名次補回 `final_chunk_count`。這不是刻意設計：[`RETRIEVAL.md`](RETRIEVAL.md) §5 只寫了「全部失敗 → 退回 hybrid top-6」，`parse_rerank_scores` 的 docstring 還假設少一個分數的代價只是「a slightly worse order」；沒有任何測試釘住這個行為。`RERANK_PROMPT` 寫的是 "Score each candidate"，但沒有東西驗證模型照做（與 `Q0-7` 同一類問題）。
- **同一件事目前有三種處理方式**（模型都是在表達「這段不相關」）：
  | 模型的輸出 | 結果 | 低信心門檻比的分數 |
  |---|---|---|
  | 明確給 0 分 | 保留，`combined = 0.2·hybrid`（後面的 `score > 0` 過濾實際上不會擋掉它） | 混合分數 |
  | 省略該候選（其他有給分） | **丟棄** | 混合分數（只看有評分的） |
  | 整個回 `[]` | 全部保留：`rerank_empty_scores` → hybrid top-6 | **原始 hybrid 分數**（尺度不同，見 `Q0-2`） |
- **量測（僅 Azure `gpt-4.1-mini`，2026-11-10）：** W1 量測的 6 次 baseline `tests.eval_retrieval`（25 題 × 6 = 150 次檢索，候選皆 20 個；原始輸出在 `local/w1_probe/`，不入版控）：
  - 20 個全評：78 次（52%）；回 `[]`：8 次（5%）；只評一部分：64 次（43%）。有評分的 142 次平均評 12.0 個。
  - 回答拿到的段落數：1 段 41 次、2 段 7 次（合計 **32%**）、3–5 段 9 次、6 段 93 次（含 8 次 `[]` 退回）。
  - **集中在「語料裡有答案」的題目：** 預期來源有被找到的 55 次平均只評 4.9 個，62% 只拿到 1–2 段；沒找到的 87 次平均評 16.5 個，只有 16% 落在 1–2 段。25 題中有 6 題是 6 次全部只拿到 1 段。也就是模型傾向「只列它認為相關的那一段」，其餘省略。
  - **實際造成漏答的一題：**「PS115014 報表 demo 是哪一天開的？」在含對照組的 12 次裡，只評 1–2 個的 10 次全部沒找到預期來源；評滿 20 個的 2 次都排第 1。模型挑錯那 1–2 段時，沒有任何東西能把正確段落補回來。
  - 同一題在不同次之間會在「評 20 個」與「評 1 個」之間跳動，所以證據段數本身就不穩定（`Q1-6` 記過同類變異）。
  - 限制：這份題集在該資料副本上有 15 題的預期來源每次都找不到（Recall@5 36–40%），推測是該 notebook 沒有那些來源，未另行查證；能代表「可回答題」的只有 10 題、同一批性質相近的會議記錄。
- **Impact：** 回答的證據段數取決於模型的**輸出習慣**（全列或只列相關的），而不是相關性。單一事實題拿 1 段通常夠；需要綜合多段的題目、或模型挑錯段落時，就沒有備援。對間接 prompt injection 也是放大器：一個成功讓 reranker「只評我」的段落會變成唯一證據（W1 量測中 `gpt-4.1-mini` 沒有被誘導，這點是推論，不是觀察到的事件）。**Gemma 4 31B 上是否發生尚未確認**——地端目前沒有 Gemma，可能完全不同。
- **選項（尚未選定，重啟時再裁決）：**
  - **A 維持現狀，只補文件與觀測。** 把行為寫進 `RETRIEVAL.md`，並把「只評部分」的比率併入 `Q0-7` 的訊號彙總（`rerank_completed` 已有 `scored=`）。零風險，但問題還在。
  - **B 未評分的候選用 hybrid 名次補到 `final_chunk_count`（建議）。** 有評分的排前面、順序不變；補上的排在後面，不帶 `rerank_score`，分數為 `rerank_base_weight·hybrid`（等同明確給 0 分的現行處理）。
    - 低信心門檻：預設參數下**判定不變**。`top_score` 只會是「原本的最高分」或「`0.2·hybrid` ≤ 0.2」兩者取大，而 0.2 < 門檻 0.25。若 profile 把 `rerank_base_weight` 調高或門檻調到 ≤ `rerank_base_weight`，這個保證就不成立，要在實作時明確處理（例如門檻只看有評分的候選）。
    - `rerank_outlier`：**不變**。它要求 `rerank_score ≥ 0.9`，補上的段落沒有 rerank 分數。
    - 代價：回答 prompt 會多帶模型（隱含）判為不相關的段落——但這和「模型評滿 20 個」時的現況完全一樣，等於把兩條路徑拉齊。不增加 LLM 呼叫，也保留只列少數分數時的延遲優勢（見 C）。
  - **C 改 prompt 要求每個候選都給分。** 不保證模型照做（正是 `Q0-7` 的問題），而且每個模型要各自確認。分數分布會變，低信心門檻（`Q0-2`）與 `rerank_outlier` 的門檻都要重新校準。延遲也會上升：這批量測中評滿 20 個的 rerank 呼叫中位數 2.7 秒，只評 1–2 個的是 1.0 秒（`PERFORMANCE.md` P3-2 的三段序列呼叫）。可用 O5b 的 schema 加 `minItems` 強制，但 O5b 預設關閉且各端點支援度不一。
  - B 與 C 不互斥；C 可以之後當獨立的 A/B。`[]` 的處理（表中第三列）要不要一併拉齊是另一個決定。
- **Fix（方向確認後）：** 先寫會失敗的測試（部分評分 → 仍回 `limit` 段、有評分的順序不變、門檻與 outlier 不受影響），再改 `rerank_chunks`；改動前後各跑 `tests.eval_retrieval`（含 `--no-rerank` 對照）多次比較 Recall／MRR 與每題段落數，並同步更新 `RETRIEVAL.md` §5。
- **狀態（2026-11-10）：** 刻意延後。當下的工作重心是間接 prompt injection 防護（W1–W5），這個行為與 W1 無關，不併進同一輪。**重啟條件：** (a) 拿得到 Gemma 端點時先補量（`rerank_completed … scored=` 一行即可統計，不需新增程式）——Gemma 若都評滿 20 個，這項可降為只補文件；(b) 或做 W3（低信心門檻與 rerank 封裝）時一併裁決，因為兩者改的是同一段程式與同一個門檻。

### [ ] Q1-11 · 一題問好幾件事時，各面向沒有保底的證據名額（2026-12-07 記錄；Philip 決定：先列入評估，實作優先權低）
- **Issue：** 問題很長、一次問好幾件事時，目前的處理分成兩半：**檢索**時算是拆了一部分，**回答**時完全沒拆。實際流程是：`rewrite_search_queries`（`../app/llm.py`）讓模型改寫出 1–4 條查詢，加上原問題最多 5 條；每條查詢搜到的段落合併成同一個候選池（`candidate_pool_size` 20 段）；rerank 拿**整個原問題**給分，留 `final_chunk_count` 6 段；回答只生成一次。查過程式後，有三個地方會讓某些面向拿不到證據：
  1. **沒有每個面向的保底名額。** 候選池和最後的 6 段都只看分數，文件裡寫得多、或用詞跟問題比較像的面向會占掉名額。`QUERY_REWRITE_PROMPT` 也沒有要求「一個面向寫一條查詢」，拆不拆、拆得好不好，全看模型當下怎麼寫。
  2. **關鍵字搜尋的詞數上限先被原問題用完。** `keyword_candidates_from_sqlite`（`../app/retrieval.py`）照查詢順序收集詞，只取前 12 個，而排第一的是原問題。原問題一長，12 個名額就滿了，後面分面向的改寫查詢在關鍵字這條路完全沒作用。
  3. **向量搜尋的長度上限只保留前段**（見 [`RETRIEVAL.md`](RETRIEVAL.md) 的 Input window）：原問題超過 embedding 的輸入上限時，寫在後半段的面向只能靠改寫查詢找到。
  - 另外，`Q1-10` 的「rerank 只評一部分、其餘丟掉」會讓問題更嚴重：模型只列出它覺得最相關的一兩段時，被擠掉的往往就是比較次要的那幾個面向。
- **Impact（推論，尚未量測）：** 回答可能漏掉其中一個面向，而且看起來像「文件裡沒寫」，使用者分不出是沒找到還是真的沒有。**這種問題在實際使用中多常出現、目前漏答多少，都還不知道**；現有的評估題組沒有專門收這種多面向的題目。
- **選項：**
  - **A 完整拆題：** 先把問題拆成幾個子問題，每個子問題各自檢索、各自回答，最後再合併成一個回答。每個面向的覆蓋最好，但 LLM 呼叫數大約變成 N 倍，還要再加拆題和合併各一次。chat 服務是借來的，部署端改不了，N 倍呼叫會直接變成排隊和延遲。比較、因果這類跨面向的關係，拆開回答後容易接不起來；本來只問一件事的問題被硬拆，回答反而會變差。串流、引用編號和低信心拒答（某個子問題拒答、其他有答案時要怎麼呈現）也都要重新設計。
  - **B 只拆檢索、不拆回答（目前傾向）：** 改寫 prompt 明確要求一個面向一條查詢；關鍵字的 12 個詞改成平均分給每條查詢；rerank 之後每個面向至少保留 1–2 段，必要時依面向數放寬總段數。回答仍然只生成一次，所以 LLM 呼叫數不變，串流、引用和拒答閘門也都不用改。代價是 prompt 會變長，而且面向數多時，怎麼分配段數要另外決定。
  - **C 維持現狀。**
- **前置（先評估再決定）：** 在評估題組加幾題「一題問 2–4 件事」的題目，每個面向都要有對得上的參考答案或預期來源（與 `Q1-3`、`Q1-6` 同一套題目），先量出現在的漏答率；同時從實際問答紀錄（E3a 回饋）估計多面向問題占多少比例。只有比例不低、漏答也明顯時才實作，而且要從 B 開始，B 改完仍然漏答才考慮 A。
- **狀態（2026-12-07）：** 只列入評估，實作優先權低。**重啟條件：** (a) 評估題組有了多面向的題目，量出來漏答明顯；或 (b) 實際使用的回饋顯示多面向問題常常被漏答。處理 `Q1-10` 時順便看一下：修好「未評分就丟掉」之後，多面向的覆蓋可能已經改善一部分，要先把這部分量掉，再決定 B 是否還需要。

### [x] Q1-12 · 中文 PDF 的異體字讓關鍵字搜尋漏掉內容（2026-12-25）
- **Issue：** 部分中文 PDF 抽出的是康熙部首、部首補充或相容漢字（「⼀」U+2F00 而不是「一」U+4E00）。外觀相同、編碼不同，`search_tokens` 只收標準漢字，等於這些字不存在。
- **量測（`Q1-3` 的 11 份 PDF／DOCX）：** 2 份受影響。TFDA 仿單 8,648 字（751 個 chunk 有 684 個受影響）、TFDA 申請須知 1,427 字（593 個有 433 個）。
- **Fix：Done。** `app/cjk_variants.py` 在 `extract_sections` 轉成標準字（標題偵測、切段、可疑指示掃描之前，所有格式共用），`retrieve()` 對提問做同樣轉換。轉換字數在 `details.cjk_variants_normalized`，來源預覽會顯示。
- **效果（只算關鍵字分數、只在題目所屬的那份文件內排名，題集為未經人工確認的草稿）：** 仿單 18 題有 11 題能試算，5 題排名變好、沒有變差，正確段落進前 8 名由 8 題變 9 題；申請須知 5 題排名不變。**向量搜尋與完整問答的影響尚未量測**（需要 embedding 連線）。
- **刻意不做：** (1) 全文 NFKC——會把 `m²` 變成 `m2`，劑量單位會錯。(2) 升級時自動重新索引舊文件——會占用借來的 embedding 主機；由使用者對受影響的來源按「重新索引」。**重啟條件：** 客戶環境有大量舊的中文 PDF 受影響，逐份處理不實際時。
- **已知影響：** 少數人名用字的相容寫法會變成標準字，引文顯示的是標準字；原始檔案不變。

### [x] Q1-13 · 切長句時逗號遺失，引文裡的數值區間和原文不同（2026-12-25）
- **Issue：** 句子超過 chunk 上限時，`_split_long_sentence` 會在「，、；,;」切開再接回去，標點卻被丟掉。原文 `0.69 (0.52, 0.90)` 進索引、顯示在引文時變成 `0.69 (0.52 0.90)`。DOCX 表格的一列算一句，最容易超過上限；試算表的超長儲存格走同一個函式，也受影響。
- **量測（`Q1-3` 語料，5 份 PDF／DOCX，只跑抽取與切段）：** 吉舒達仿單 DOCX 的 176 種「(數字, 數字)」區間，修正前有 153 種少了逗號、另有 18 種從逗號處被切成兩段（逗號同樣不見）；修正後兩者都是 0。4 份 PDF 的括號區間原本就完整，但有 11 個 chunk 的文字因補回標點而改變。
- **Fix：Done。** 標點留在前一段尾端，每段仍不超過上限。括號內的數值區間改在右括號之後切，不會前半在一段、後半在另一段。
- **對 chunk 數量的影響：** 仿單 DOCX 451 → 437 個（硬切剩下的零頭改為併入下一段），4 份 PDF 不變。
- **舊文件要重新索引才會生效。** 已在索引裡的文字與引文維持少逗號的樣子，直到對該來源按「重新索引」。優先處理含長表格的 DOCX，以及有超長儲存格的試算表。
- **刻意不做：** 升級時自動重新索引——會占用借來的 embedding 主機。**重啟條件：** 客戶環境有大量受影響的舊文件，逐份處理不實際時。
- **已知限制：** 完全沒有標點的超長文字仍會硬切，可能切在數字中間；千分位逗號（`1,234`）也仍是可切的位置，但逗號會保留。**檢索排名與完整問答的影響尚未量測**（需要 embedding 連線）。

## P2 — minor / known nuances

### [x] Q2-1 · Cross-section chunking blends DOCX meta-sections / tables
- **Issue:** `chunk_sections` packs across all extractor sections, so DOCX header/footer/footnotes and PDF table blocks can merge into adjacent body chunks (noted in the chunking PR review).
- **Impact:** Minor citation-precision noise (`document – footnotes`-style span labels).
- **Fix:** **Done.** `chunk_sections` infers a section kind from extractor location labels (`table`, `header`, `footer`, `footnote`, `text boxes`, `transcript`, body) and flushes the packing buffer when the kind changes, with no overlap carried across that boundary.

### [x] Q2-2 · Near-duplicate chunks from sentence overlap
- **Issue:** `DEFAULT_OVERLAP_SENTENCES = 1` means adjacent chunks share a boundary sentence.
- **Impact:** Near-duplicate chunks can occupy multiple top-k slots, slightly reducing context diversity.
- **Fix:** **Done.** Retrieval now diversifies the hybrid candidate list before rerank, dropping lower-ranked chunks whose token-set Jaccard overlap with an already kept candidate is very high. Chunking also drops overlap when carrying it would exceed the target, avoiding pathological duplicated boundary chunks without turning overlap off globally.
