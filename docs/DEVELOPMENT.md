# Development and operations reference

Detailed setup, verification, tuning, logging, deployment, and repository-layout
notes. Start with [`README.md`](../README.md) for the short onboarding path.

## Runtime

Local development and Docker both use Python 3.12. Keeping them aligned avoids
platform-specific native-wheel gaps in dependencies such as `onnxruntime`, which
ChromaDB declares as a required dependency. The repo includes `.python-version`
as a hint for version managers, but `setup.sh` only requires a working
`python3.12` on `PATH`.

`setup.sh --force` wipes any existing `.venv` before rebuilding it. Use
`PYTHON_BIN=/path/to/python3.12 ./setup.sh` if your Python 3.12 binary has a
different name.

## Worker Mode

By default, the web process drains the ingest queue inline, so a single uvicorn
command is enough for local development:

```bash
NOTEBOOKLM_ALLOW_INSECURE_DEV_SECRET=1 .venv/bin/uvicorn app.main:app --reload --port 8000
```

For a production-style split that keeps extraction and embedding work off the
web process, set `NOTEBOOKLM_INLINE_WORKER=0` on the web app and run a dedicated
worker alongside it:

```bash
.venv/bin/python -m app.worker
```

Docker Compose does this automatically with separate `app` and `worker`
services. They share the same `./data` bind mount.

**Docker liveness checks:** the app uses HTTP `/healthz`. The worker has no
HTTP server; Compose overrides the image's web probe with
`python -m app.worker_health` and sets `NOTEBOOKLM_JOBS_HEALTH_PORT=8001`.
The standalone worker answers a fixed, non-sensitive TCP response on
`127.0.0.1:8001` inside its container, on the same event loop as the ingest
queue. The port is not published or bound to external interfaces. The listener
starts after DB initialization and closes when the worker loop exits or fails.
Merely accepting a TCP connection is insufficient: the probe must receive the
worker response within `[jobs].health_timeout_s` (default 3 seconds; keep this
below Docker's 5-second healthcheck timeout).

`[jobs].health_port` defaults to `0` (no listener), preserving ordinary local
worker behaviour. Inline workers never start this listener. For a custom
standalone deployment, use the same nonzero port/config for worker and probe;
workers sharing a host network need distinct ports. If running the worker image
without Compose, also override its inherited web healthcheck with the worker
probe. A disabled, unreachable, unresponsive, or unexpected service fails the
probe. Port-binding errors fail worker startup rather than claiming health.

These are **liveness**, not dependency/readiness checks: a worker waiting
asynchronously for an LLM can remain healthy, and a healthy worker does not
prove that ingestion completed or that the provider, SQLite, or Chroma is
healthy. Inspect job/source status and run an end-to-end ingest check as well.
Docker's restart policy does not itself restart an `unhealthy` running process.

**Anything blocking added to the ingest pipeline must go through
`asyncio.to_thread`.** `process_source` is `async`, but with the inline worker it
runs *inside* the web process, so a synchronous CPU-bound step there stops the
server answering anything at all. Extraction used to be called directly and froze
the app for 32 seconds on an 881-section PDF — long enough to swallow the entire
`processing` window, so a reindexed source's row sat at "uploaded" until the user
reloaded by hand. Nothing errored; the requests simply queued. Extraction now
runs in a thread. Expect roughly 200 ms request latency (up from ~4 ms) while a
large extraction is in flight — GIL contention with the worker thread — which is
another reason a real deployment should run the worker out of process.

The same boundary applies to web routes declared with `async def`: synchronous
SQLite work must run via `asyncio.to_thread` rather than on the event loop. Group
related reads or writes into one small synchronous helper, and have that helper
open and close its own connection inside the worker thread; never create a
`sqlite3.Connection` on one thread and pass it to another. Purely synchronous
routes can remain `def`, because FastAPI already runs them in its threadpool.

## Deployment Notes

- Build on the target host when possible so the image matches the host
  architecture. If you build on Apple Silicon and ship to linux/amd64, use
  `docker buildx build --platform linux/amd64`.
- The container must reach the configured chat and embedding endpoints. Confirm
  Docker network and firewall egress.
- The container runs as UID 1000. Ensure `./data` and `./logs` are writable by
  that UID, or set `user:` in `docker-compose.yml`.
- Use a stable, strong `NOTEBOOKLM_SECRET`. Changing it invalidates encrypted
  API keys and requires re-entering them at `/settings`.
- For customer SSO deployments, keep the app container on an internal network
  behind a reverse proxy or SSO gateway. The fronting service should own public
  ingress, TLS keys/certificates, and any enterprise auth integration; the app
  should receive only verified trusted-header or OIDC traffic. See
  [`AUTHENTICATION.md`](AUTHENTICATION.md) for Linux/container reverse-proxy
  topology notes.
- **Stamp the build so bug reports map to a commit.** The semantic version
  lives in the repo-root `VERSION` file; the commit is read at runtime. For
  Docker, pass the commit at build time so it survives into the image (the
  `.git` dir is not copied in):

  ```bash
  docker build --build-arg NOTEBOOKLM_GIT_SHA=$(git rev-parse --short HEAD) -t notebooklm .
  ```

  The build identifier (`vX.Y.Z (sha)`) shows in the page footer, the
  `app_started` log line, and `GET /healthz` (`{status, version, commit}`,
  unauthenticated). `NOTEBOOKLM_VERSION` / `NOTEBOOKLM_GIT_SHA` env vars
  override the file/git lookup when a release pipeline sets them.

Backup is one archive of `data/`:

```bash
tar czf data-$(date +%F).tar.gz data/
```

## Tuning

Retrieval and operational tunables live in [`app/config.py`](../app/config.py).
Values resolve in three layers:

1. dataclass defaults,
2. a TOML file such as `config.toml`,
3. environment variables `NOTEBOOKLM_<GROUP>_<FIELD>`.

A small, whitelisted set of operational values can also be overridden by an
admin at runtime on `/settings`. Today those are `[jobs].extract_timeout_s` and
`[jobs].extract_memory_limit_mb`, on the 檔案處理 tab. An override is stored in the `system_settings` table and
wins over all three layers above. Those layers become its *default*, which the
page shows and can reset to. It takes effect on the next parsed source without a
restart, including in the standalone worker.

**Optional outer memory bound for the worker.** `extract_memory_limit_mb` caps
each parse. It does not cap the worker container as a whole, and
`docker-compose.yml` deliberately sets no `mem_limit`, because the right figure
depends on the host. To add one, put `mem_limit:` under the `worker` service, set
at least the extraction cap plus the worker's own footprint (measure
`docker stats` while idle). Parse children run with `oom_score_adj=1000`, so if
the container does hit its limit the kernel kills the parse that caused it, not
the worker.

E2 notebook domain hints and answer policy limits are in the `[domain_policy]`
group in `config.example.toml` and resolve through the same layers. They bound
owner-authored input and query-time expansion; changing them never requires
re-indexing. Current defaults are: 50 hints; term 100 chars; 8 synonyms at 100
chars each; definition 300 chars; 4 query expansions at 120 chars each; answer
note 300 chars; policy 1,000 chars / 800 estimated tokens; at most 8 matched
hints / 600 estimated hint tokens; and at most 5 rewrite queries.

Example:

```bash
NOTEBOOKLM_RETRIEVAL_VECTOR_WEIGHT=0.6 .venv/bin/python -m tests.eval_retrieval
```

Copy [`config.example.toml`](../config.example.toml) to `config.toml` for local
or deployment-specific overrides. Changing `[chunking]` — or the chunk-shaping
values in `[spreadsheet]` (`rows_per_chunk_max`, `embed_token_budget`) — requires
re-indexing existing sources. `[diagnostics]` thresholds only affect what the
source preview *displays*, so they never require a re-index.

### LLM output caps

`[max_tokens]` sets a per-`call_type` cap on the response. These are **truncation
limits, not length targets** — too low does not make the model write less, it cuts
the response off. For the call types that return JSON that is worse than it
sounds: the caller parses with a `try/except` and degrades silently (rerank falls
back to hybrid order, query rewrite to the original question), so an over-tight
cap shows up as *"retrieval quietly got worse"*, not as an error.

Defaults are sized for **Traditional Chinese** at roughly 1 token per character;
the same content in English needs about a quarter. Replace them with measured
numbers once a deployment has traffic:

```bash
sqlite3 data/app.sqlite3 "WITH ranked AS (SELECT call_type, completion_tokens, NTILE(20) OVER (PARTITION BY call_type ORDER BY completion_tokens) AS b FROM llm_usage_events WHERE status='succeeded' AND completion_tokens IS NOT NULL AND is_estimated=0) SELECT call_type, COUNT(*) n, MAX(completion_tokens) p95 FROM ranked WHERE b<=19 GROUP BY call_type ORDER BY p95 DESC;"
```

Take p95 × 1.5. The `is_estimated = 0` filter still matters: fallback counts are
now CJK-aware (`[diagnostics].cjk_chars_per_token` and
`latin_chars_per_token`) but remain approximations rather than provider/tokenizer
measurements. Those two are the *chat-usage* ratios and are separate from the
`[diagnostics].tokens_per_*` costs, which price the embedding input window per
character class — `governance.estimate_tokens` receives only a total character
count plus a CJK character count (two classes), while the embedding-window
estimate classifies the text itself into five classes. A row is also marked estimated when a provider returns only part of
the usage shape and the missing prompt/completion component must be synthesized;
prompt + total or completion + total can be completed exactly by subtraction.

### Semantic sampling and reasoning effort

Feature call sites express their generation goal through one of five semantic
intents rather than provider-specific parameters: `deterministic`, `precise`,
`balanced`, `exploratory`, or `creative`. On endpoints that accept sampling these
map to the existing temperatures 0.0, 0.2, 0.3, 0.4, and 0.6 respectively, so
Gemma and other OpenAI-compatible deployments keep their previous behaviour.

The settings page exposes three provider-neutral policies:

- `auto` (default) maps semantic task intents to `low`/`medium`; generic chat
  calls without an intent leave effort to the provider.
- `provider_default` never sends `reasoning_effort`.
- `fixed` sends the selected value to every chat call whose endpoint rejects
  temperature, including generic chat calls.

When **Test chat model** finds that temperature is rejected, it sends small
requests with `reasoning_effort=low` and `medium`. Fixed mode adds only its
currently selected value (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`,
or `max`) rather than probing the whole provider-specific vocabulary. Saving
fixed mode is rejected until that exact value succeeded and the stored settings
fingerprint matches the candidate configuration; the app never infers support
from a model name. An inconclusive, failed, missing, or stale probe omits effort.
Results are stored per chat connection, keyed by a fingerprint of the chat
settings and the effort policy (embedding settings are not part of it). The five
most recently tested connections are kept and the active one is never dropped,
so switching back to a tested host needs no retest. Changing any of those chat
settings makes a new connection: run **Test chat model** for it. Until then,
request construction falls back to the pre-probe temperature and `max_tokens`
behaviour.

After saving a new connection, also run **檢查模型行為** on the same page. It sends
12 built-in questions to the saved connection and shows how many replies followed
the JSON, `[N]` citation and abstain-marker formats. It is never run automatically
and never blocks questions. Its `[max_tokens].conformance_*` caps should match
`query_rewrite`, `rerank` and `answer_stream` if those are overridden.

The opt-in image-understanding probe uses a built-in 64×64 solid-colour PNG and
a constrained `red|green|blue` JSON response. Endpoint/request rejection is
`failed`; an accepted response that does not prove the expected semantics is
`inconclusive`. Only an exact `succeeded` result may gate future image-dependent
features. The compact diagnostic stores `json_valid` and `semantic_match`, not
the prompt, model output, image bytes, API key, or raw provider payload.

### Session lifetime

`[auth].session_max_age_hours` (default 12) is the **absolute** lifetime of a
signed-in session, counted from login and **not extended by activity**. Raising it
trades exposure for fewer re-logins; the effective value is printed in the
`app_started` log line so it is visible per deployment. Changing a password (or an
admin resetting one) revokes that account's other sessions immediately, regardless
of this setting — see [`SECURITY.md`](SECURITY.md) → *Sessions*.

### Local-login rate limiting

`[auth].login_*` controls the SEC-4 account failure bucket and password-check
leases. Defaults are 5 failures per username in 15 minutes, at most 4 concurrent
PBKDF2 checks deployment-wide, one active check per account, and a 30-second
crash-recovery lease. State lives in SQLite and is shared across web workers;
account identifiers are HMACs, not usernames. There is no deployment-wide
failure cooldown because arbitrary unknown usernames could turn it into a
persistent login denial of service. A network deployment must still enforce a
verified client-IP limit at the reverse proxy; do not derive an IP bucket from
untrusted forwarding headers in the app.

### File size caps

There are **two**, named for the pipeline stage that enforces them, because they
protect different things:

| Setting | Stage | Formats | Protects |
|---|---|---|---|
| `[runtime].upload_max_file_bytes` (50 MB) | web request, while streaming to disk | **all** | the host — disk fill, request memory |
| `[runtime].extract_max_file_bytes` (20 MB) | ingest worker, file already stored | `.xlsx` / `.pptx` / `.csv` only | the **parser** |

The second exists because those three formats need a stricter parser-cost
backstop: `.xlsx` / `.pptx` are zip containers (a small archive can decompress
to gigabytes), while `.csv` now streams but can still spend work on every byte
and can contain a pathological single record/field approaching the file's full
size. PDF and DOCX stream without those format-specific costs, so they are
exempt.

**The upload path applies whichever is stricter for the file's format**
(`ingest.upload_limit_for`), so a 30 MB spreadsheet is refused at upload with an
explanation rather than uploading fine and failing in the worker minutes later.
`extract_max_file_bytes` remains enforced in the worker as the backstop for files
that did not arrive through an upload — a reindex of something stored before the
cap existed, or a file dropped into `data/uploads/` by hand.

Raising the upload cap does **not** raise the parse cap. A whole request is
additionally bounded at `upload_max_file_bytes * upload_batch_limit` (plus 1 MB of
framing), refused from `Content-Length` before any body is read. A form POST
(urlencoded or multipart) without `Content-Length` is refused with 411, so the
bound cannot be sidestepped with chunked transfer.

`[runtime].form_max_bytes` (default 512 KiB) bounds an urlencoded form body the
same way, before the CSRF token is looked for. The largest legitimate form is a
note's content; the note editor's `maxlength` is derived from this value (minus
4 KiB for the form's other fields, ÷ 9 — the urlencoded bytes of one CJK
character), so raising it also raises what the editor accepts.

`extract_max_file_bytes` was called `max_source_bytes` before this rename; the old
key is still read, with a deprecation warning at startup.

### Answer-stream partial streaming

`[runtime].answer_stream_gate_chars` decides how much of an answer is buffered
before any of it reaches the browser. It defaults to `0` — buffer everything —
because that is the strongest form of the `[[RAG_ABSTAIN]]` guarantee: a model
that writes a plausible preamble and only then abstains puts nothing on screen.
See `docs/SECURITY.md` for what a positive value gives up and what it keeps.

**Measure the provider before enabling it.** Partial streaming only helps if the
provider delivers text *during* generation, and several hosted endpoints do not:

```bash
NOTEBOOKLM_ALLOW_INSECURE_DEV_SECRET=1 .venv/bin/python -m tests.probe_provider_stream
```

It makes one chat call, prints chunk arrival times, and states a verdict. The
number that matters is how far into the stream the **first** chunk arrives.
Measured against Azure OpenAI, the first of 243 chunks landed at 90% of the
stream span, with a median inter-chunk gap of 0 ms — the completion is buffered
upstream and released in one burst, the shape synchronous content filtering
produces. A gate there gains ~0.2 s. A self-hosted vLLM/Ollama endpoint streams
token by token and is the case that benefits.

If the verdict says the provider streams, `120` is the value derived from the
reference corpus. Re-derive it if answers differ in shape — the method is:

1. Fit latency against `completion_tokens` over `llm_usage_events` where
   `call_type='answer_stream'`. **Exclude `is_estimated = 1` rows**: their token
   counts are computed from the configured `[diagnostics]` chars-per-token
   ratios rather than measured, so they pin the chars-per-token ratio to those
   constants and wreck the fit.
2. Convert the gate from tokens to characters using a **low** chars-per-token
   percentile (p10), so the cost estimate assumes the slowest case — dense CJK
   prose, where a character costs roughly a token.
3. For coverage, take the distribution of **first-sentence lengths** across
   existing assistant messages as the proxy for "how long a model rambles before
   it gives up". Abstentions are too rare to measure directly.
4. Pick the smallest N above the p95 first sentence. On this corpus that is 118,
   hence 120: it covers 91% of "full first sentence + marker" cases while 25% of
   answers still finish inside the gate and stay fully buffered.

## 疑難排解

實際發生過的事故（症狀、log 字串、根因、處理、預防）收在
[`TROUBLESHOOTING.md`](TROUBLESHOOTING.md)。目前收錄：向量索引損毀導致**答案悄悄
變差但系統不報錯**、以及 chunk 超過 embedding token 上限導致來源索引失敗。
解決新的事故之後請補一則進去。

## Logging

```bash
tail -f logs/app.log                    # web app (and the inline worker)
tail -f logs/worker-worker01.log        # standalone worker
NOTEBOOKLM_LOG_LEVEL=DEBUG .venv/bin/uvicorn app.main:app --reload --port 8000
```

Common environment variables:

```text
NOTEBOOKLM_LOG_LEVEL=INFO
NOTEBOOKLM_LOG_FILE=logs/app.log
NOTEBOOKLM_LOG_MAX_BYTES=5242880
NOTEBOOKLM_LOG_BACKUP_COUNT=5
NOTEBOOKLM_WORKER_ID=worker01                            # standalone worker only
NOTEBOOKLM_WORKER_LOG_FILE=logs/worker-{worker_id}.log   # standalone worker only
NOTEBOOKLM_DATA_DIR=data
NOTEBOOKLM_SECRET=replace-me-with-a-long-random-string
NOTEBOOKLM_ALLOW_INSECURE_DEV_SECRET=1  # local-only opt-in when NOTEBOOKLM_SECRET is unset
NOTEBOOKLM_SEED_DEMO_USERS=0            # see below; defaults to the dev-secret answer
```

**`NOTEBOOKLM_SEED_DEMO_USERS`** controls whether the demo pair
(`admin/admin123` + `user/user123`) is seeded with standing passwords. Unset, it
follows the same signal the login page uses to decide whether printing those
credentials is safe: **on** with the insecure dev secret, **off** whenever a real
`NOTEBOOKLM_SECRET` is set. With it off, only `admin` is seeded and that account
must change its password at first login before it can reach any other page; `user`
is not seeded, so deleting it survives a restart. Set it to `1` only for local
development or a throwaway demo. See [`SECURITY.md`](SECURITY.md) for the
upgrade behaviour on an existing deployment.

The app records startup/shutdown, HTTP requests, login attempts, source
upload/index/reindex/delete, embedding API calls, Chroma upsert/query, query
rewriting, retrieval/rerank, chat success/failure, notebook/note CRUD, and
exceptions with stack traces.

### Log files and workers

Each process writes to the console and to its own rotating UTF-8 file:

| Process | File | Selected by |
|---|---|---|
| Web app, including the inline worker | `logs/app.log` | `NOTEBOOKLM_LOG_FILE` |
| Standalone worker (`python -m app.worker`) | `logs/worker-worker01.log` | `NOTEBOOKLM_WORKER_ID` and `NOTEBOOKLM_WORKER_LOG_FILE` |

The default Compose deployment needs no configuration. To find out why a source
failed, search the worker's files, rotated ones included:

```bash
grep -h -A 40 "ingest_failed" logs/worker-*.log*
```

The line carries `source_id`, `job_id` and `failed_stage`, followed by the
exception and its full traceback.

**Settings.** A blank value means the default.

| Variable | Accepts | If invalid |
|---|---|---|
| `NOTEBOOKLM_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, or the aliases `WARN` and `FATAL` (any case) | uses `INFO` and logs `log_level_invalid` |
| `NOTEBOOKLM_LOG_MAX_BYTES` | whole number, 0 or more; 0 turns rotation off | the process does not start |
| `NOTEBOOKLM_LOG_BACKUP_COUNT` | whole number, 0 or more; 0 turns rotation off | the process does not start |
| `NOTEBOOKLM_WORKER_ID` | 1–32 ASCII letters, digits, `-` or `_`, starting with a letter or digit | the worker does not start |
| `NOTEBOOKLM_WORKER_LOG_FILE` | a path containing `{worker_id}`; not the web app's file, and not ending in `.<number>` | the worker does not start |

The worker does not read `NOTEBOOKLM_LOG_FILE` as its own path, because the
Docker image sets that to `app.log` for every container.

**Retention and disk space.** When a file reaches the size limit it becomes
`.log.1`, older ones shift up, and the oldest is deleted. The most a process can
use is `NOTEBOOKLM_LOG_MAX_BYTES × (NOTEBOOKLM_LOG_BACKUP_COUNT + 1)`: about
30 MB with the defaults, so about 60 MB for the web app plus one worker. With
rotation off the file grows without limit.

**Ownership.** The container creates the files as UID 1000 with its default umask
(normally readable by everyone on the host). The directory mounted at `/app/logs`
must be writable by that UID. The `.lock` files next to worker logs are empty, and
stay after the worker stops; log collectors can ignore them.

**When the file cannot be opened** (permissions, a missing mount), the worker
keeps ingesting and logs `worker_log_file_unavailable` to the console, where all
its other records go too. Read them there, fix the directory, then restart the
worker:

```bash
docker compose logs worker
```

The web app is stricter: it does not start without its log file.

**More than one worker.** Give each worker running at the same time a different,
fixed `NOTEBOOKLM_WORKER_ID`. Python's rotating files are not safe to share
between processes. `docker-compose.yml` has a commented `worker02` example. A
worker locks its file while it runs, so a second one with the same id exits with
`worker_logging_config_invalid` instead of damaging the log. The lock is released
when the process ends, even after a crash. It works between containers on the
same Linux host; on a filesystem without locking the worker logs
`worker_log_lock_unavailable`, and unique ids are then up to you. Separate log
files do not make several workers a recommended setup: they also share one Chroma
store, see `O4` in [`ROADMAP.md`](ROADMAP.md).

**What is kept out of the logs.** Records hold ids, counts and error messages,
not API keys, source text, prompts or model output. Two places are filtered for
that: a provider's error message has our key and the text we sent replaced with
`[redacted]`, and the PDF parser's own `DEBUG` output, which prints the document,
is suppressed. Both have limits. The first works by matching, so a single short
word, or an echo the provider has itself reworded or cut short, can remain; set
`[llm_retry] error_body_chars = 0` to drop provider details altogether. File names
are logged. An exception raised inside a file parser is logged with its message as
is, and a parser may quote a short value from the file there.

## Verification

```bash
.venv/bin/pytest
.venv/bin/python -m py_compile app/*.py tests/*.py
git diff --check
```

### 瀏覽器測試（`tests/test_markdown_render.py`）

前端 Markdown 渲染的防護（見 `docs/SECURITY.md` → *Rendering LLM output*）只能在
瀏覽器裡驗證，所以這個檔案用 Playwright 開 Chromium 載入真的 `app.js`。`./setup.sh`
會裝好 `playwright` 套件，但瀏覽器要另外裝一次：

```bash
.venv/bin/python -m playwright install chromium
```

沒裝時這組測試在本機會略過並寫明原因，其餘測試照跑；CI 會安裝瀏覽器，且在 CI 裡
缺瀏覽器會直接失敗。改到 `renderMarkdown()`、`MARKDOWN_*` 設定或 vendor 的
`marked` / `purify` / `htmx` 時，請在本機裝好瀏覽器再跑。

### 測試為什麼是並行的

`pytest.ini` 設了 `addopts = -n auto --maxprocesses=8`（pytest-xdist），本機
16 核上全套 567 個測試從單核約 132 秒降到約 30 秒（2026-09 量測；2026-10-25 時全套 617 個、
4 核約 33 秒），CI 上 `pytest -q` 會自動沿用
同一組設定。

耗時幾乎不是來自測試數量，而是每個測試的固定重建成本：`tests/test_ui_*.py` 的
133 個路由層測試佔了全套 60%，每個要 `importlib.reload` 整組 app 模組、重建
SQLite schema、重種帳號再登入一次（約 0.57 秒，見 `tests/ui_helpers.py` 的
`_fresh_app`），真正被斷言的請求只花 0.02–0.05 秒。
所以「刪測試」幾乎省不到時間（`tests/test_llm.py` 的 61 個測試只花 0.73 秒），
平行化才是不犧牲覆蓋率的解法。

上限 8 是實測的：16 個 worker（29 秒）比 8 個（27 秒）還慢，worker 啟動與
SQLite/Chroma 的檔案 I/O 競爭吃掉了多出來的平行度。CI runner 核心數更少，
`auto` 會自己降下去，上限不影響它。

平行化安全的前提是**每個測試都用 `tmp_path` 取得自己的 `NOTEBOOKLM_DATA_DIR`**，
不共用 `data/`。除錯時用 `-n0` 關掉並行，否則 `-s` 的輸出與 pdb 會被 worker 吃掉：

```bash
.venv/bin/pytest -n0 -s tests/test_ui_auth.py::test_csrf_token_required_for_login_post
```

Current expected test-tooling warning: `fastapi.testclient` may emit
`StarletteDeprecationWarning` about its underlying `httpx` integration. This is
not an application runtime warning; revisit it when upgrading FastAPI,
Starlette, or httpx.

For retrieval changes, run the eval harness when an LLM configuration is
available:

```bash
.venv/bin/python -m tests.eval_retrieval
.venv/bin/python -m tests.eval_retrieval --no-rerank
.venv/bin/python -m tests.eval_retrieval --top-k 10
```

To check whether one specific file will produce a chunk past the embedding
model's input window — before uploading it, and including files that failed to
index and therefore left no chunk rows behind:

```bash
PYTHONPATH=. .venv/bin/python -m tests.inspect_file_tokens /path/to/file.pdf
```

It runs the real `extract_sections` + `chunk_sections` and counts tokens with the
model's own tokenizer, offline — no network, no database, no vector store — so it
is safe to point at a customer file. Exit code is 1 when any chunk is over the
limit. `tests.inspect_e5_chunk_tokens` is the corpus-wide companion; it scans
chunks already indexed in the database.

The harness reports per-question hit rank, Recall@k, and MRR. It requires an
embedding model, but not an API key: local OpenAI-compatible embedding services
may be configured with a blank key. A chat model is optional; without one the
harness measures the single-query / hybrid-order fallback path, and
`--no-rerank` forces that path even when chat is configured.

## Layout

```text
app/main.py            Core routes (notebooks/sources/chat/notes/tools/account), auth + shared
                       web helpers, lifespan, logging; mounts the route modules below.
app/retrieval.py       Retrieval engine: hybrid search, scoring, ACTIVE_RETRIEVAL_PARAMS state.
app/domain_policy.py   E2 domain-hint/policy validation, matching, snapshots, export summaries.
app/evals.py           Admin Eval Workbench router (/admin/evals/*).
app/admin.py           Admin console router (/admin/index*, /admin/audit, /admin/users*).
app/settings.py        Admin settings router (/settings, connection diagnostics, 檔案處理 tab).
app/system_settings.py Admin overrides of tunables (system_settings table), read per use.
app/config.py          Centralized tunables (defaults <- config.toml <- env vars).
app/db.py              SQLite schema + idempotent migrations (_ensure_column), load_llm_settings
                       (the only sanctioned way to read the decrypted API key).
app/ingest.py          Text extraction (PDF/DOCX/HTML/subtitles/PPTX/XLSX/CSV), chunking,
                       vector upsert, per-source summary, A6a ingestion diagnostics.
app/extract_child.py   Extraction child process (timeout / memory cap / oom_score_adj).
app/jobs.py            DB-backed ingest queue (ingest_jobs): enqueue + atomic claim + retry.
app/worker.py          Ingest worker loop (standalone or inline).
app/worker_health.py   Loopback-only standalone worker liveness server + probe CLI.
app/llm.py             LLM/embedding HTTP, query rewrite, rerank, grounded answers and tools.
app/logging_setup.py   Console + rotating-file logging for the web app and the worker.
app/governance.py      AI usage/safety telemetry normalization + sanitized recorders.
app/index_migration.py O0 embedding-dimension migration: source classification by
                       vector dimension, the /admin/index flow, and the
                       vector_index_state generation + lock.
app/i18n.py            UI message catalog (t() / window.I18N); see docs/I18N.md.
app/version.py         Build identity (VERSION + git sha) for footer/logs/healthz.
app/vector_store.py    Chroma persistent client + diff sync + index_status + clear_all_vectors +
                       reset_collection (the only thing that releases a locked dimension).
app/security.py        Password hashing, signed session cookies, Fernet API-key encryption.
app/templates/         Jinja pages and HTMX partials.
app/static/            CSS, app JS, and self-hosted vendor assets.
tests/                 Pytest suites and retrieval eval harness.
scripts/               Offline operator scripts (reset_chroma_dimension.py break-glass; see below).
config.example.toml    Tunable-config template.

Runtime-generated, gitignored:
data/                  SQLite metadata, uploads, and Chroma index.
logs/app.log           Rotating web app log.
logs/worker-<id>.log   Rotating log of each standalone worker.
```

## Changing the embedding dimension

Chroma locks a collection's vector width on the first upsert, and deleting every
record does **not** release it — only replacing the collection object does. So
moving to an embedding model of a different dimension is its own flow, never
Clear/Rebuild.

**In the app (the normal path):**

1. `/settings` → **Test embedding model** against the new model. The migration
   reads its target width from that stored result, so it is always a number the
   endpoint actually returned rather than one typed into a form.
2. `/admin/index` → **更換 embedding 維度**. The page previews what would happen:
   how many sources keep their vectors, how many need re-embedding, and which
   filenames are affected.
3. Type the target dimension to confirm, then run it.
4. Reindex the sources it listed. That is the only step that costs embedding
   calls; the migration itself makes none.

The migration replaces the `rag_chunks` collection, restores the vectors already
at the target width, moves the rest to the `stale_embedding` status (excluded
from search and from startup sync, recovered by Reindex), and holds a lock that
pauses the ingest queue until it finishes. SQLite, uploads, notebooks, messages,
and notes are untouched throughout.

It refuses to start while an ingest job is **running** — that job is mid-flight
with the old model. Queued jobs are fine; they run afterwards against the new
one. It also cannot re-embed for you: two models that both return, say, 1536
dimensions are indistinguishable to a width check, so switching between them (or
changing an embedding prefix) needs a plain source Reindex instead.

**Break-glass: `scripts/reset_chroma_dimension.py`**

Use this only when the app will not start and `/admin/index` is unreachable. It
does the same job from outside the app: dry-run by default, `--apply` requires
`--services-stopped`, and it backs up SQLite + Chroma to
`data/backups/chroma-dimension-reset-*.tar.gz` before touching anything. Every
web and worker process sharing the `data/` directory must be stopped first.

```bash
.venv/bin/python scripts/reset_chroma_dimension.py --target-dimension 1536
.venv/bin/python scripts/reset_chroma_dimension.py \
  --target-dimension 1536 --apply --services-stopped
```

Docker Compose:

```bash
docker compose stop worker app
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro \
  app python scripts/reset_chroma_dimension.py \
  --data-dir /app/data --target-dimension 1536
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro \
  app python scripts/reset_chroma_dimension.py \
  --data-dir /app/data --target-dimension 1536 --apply --services-stopped
docker compose up -d
```

Keep the backup until retrieval and at least one fresh Reindex succeed. The
script marks affected sources `failed` rather than `stale_embedding`, so after
recovering this way, Reindex the sources it names.

## Persistence Safety

Do not commit runtime state under `data/` or `logs/`, and do not commit `.env`
or real secrets. For same-dimension vector drift, prefer the `/admin/index`
Clear/Rebuild flows over manual filesystem edits. For an embedding-dimension
change use the migration flow above — Clear does not release the collection's
locked width.
