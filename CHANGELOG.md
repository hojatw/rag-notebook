# 變更紀錄（Changelog）

本檔記錄本專案對使用者/維運者有感的變更。
格式參考 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，
版號遵循 [語意化版本](https://semver.org/lang/zh-TW/)。專案仍在 `0.x` 階段：
新功能進 MINOR，純修正與依賴更新進 PATCH。

版號的單一事實來源是 repo 根目錄的 `VERSION` 檔（見 `app/version.py`）。

## [未發布]

### 升級注意事項

- **獨立匯入 worker 開始寫自己的記錄檔**，預設是 `logs/worker-worker01.log`。單一 worker 的
  Compose 部署不需要設定。磁碟用量預設每個程式最多約 30 MB（網頁加一個 worker 約 60 MB）。
- **同時跑兩個以上獨立 worker 的部署，升級前要先給每個 worker 不同的 `NOTEBOOKLM_WORKER_ID`**，
  否則第二個會拒絕啟動並說明原因。設定方式見 `docs/DEVELOPMENT.md` → *Log files and workers*。
- `NOTEBOOKLM_LOG_MAX_BYTES`、`NOTEBOOKLM_LOG_BACKUP_COUNT` 設成負數時，程式改為拒絕啟動
  （以前會默默變成不輪替，檔案無限長大）。
- **升級前上傳的文件不會自動套用異體字轉換**（見下方「修正」）。遇到中文 PDF 明明有內容卻搜尋不到時，
  對該來源按「重新索引」；來源預覽的診斷會顯示轉換了幾個字。只影響部分中文 PDF，不需要全部重建。
- **升級前上傳的文件，引文裡遺失的逗號不會自動補回**（見下方「修正」）。含長表格的 DOCX、有超長儲存格的
  試算表，以及需要核對數值區間的來源，請按「重新索引」。系統不會自動重新索引。
- **到 `/settings` 重新按一次「測試聊天模型」**，之後每次切換主機也要再測一次（系統只保留最近一次結果）。以前存下的測試結果
  缺少輸入上限與 JSON 格式支援，不重測的話下方「修正」的兩項不會生效。重測後，如果主機會回報輸入上限，
  過長的 prompt 會開始自動減少段落，回答下方顯示「少用 N 段」。

### 新增

- **匯入失敗的原因會留在 worker 的記錄檔**（`O2`）：含 `source_id`、`job_id`、`failed_stage` 與完整
  traceback，容器記錄輪替後仍查得到；`docker compose logs worker` 照常可用。記錄檔無法建立時，
  worker 繼續匯入，只輸出到 console。
- 新環境變數 `NOTEBOOKLM_WORKER_ID`、`NOTEBOOKLM_WORKER_LOG_FILE`；Compose 可從 `.env` 設定
  `NOTEBOOKLM_LOG_MAX_BYTES` 與 `NOTEBOOKLM_LOG_BACKUP_COUNT`。

### 變更

- `ingest_failed` 記錄的欄位 `stage=` 改名為 `failed_stage=`，並加上 `job_id=`。worker 的 console
  格式與網頁程式統一（logger 名稱加上方括號）。
- `NOTEBOOKLM_LOG_LEVEL` 填錯時，網頁程式、worker 與檔案解析一律改用 `INFO` 並留下警告。以前
  worker 會無法啟動，檔案解析會每次都失敗。

### 修正

- **引文裡的數值區間少了逗號**（`Q1-13`）。句子過長而需要切開時，逗號、頓號與分號會遺失，例如
  `0.69 (0.52, 0.90)` 顯示成 `0.69 (0.52 0.90)`。現在標點會保留，括號內的數值區間也不會被切成兩段。
- **部分中文 PDF 的字搜尋不到**（`Q1-12`）。這類 PDF 抽出的「⼀」「⽤」等字和標準字外觀相同、編碼不同。
  匯入時改為轉成標準字，提問時也會轉換。只處理漢字，`m²`、`①`、全形英數等符號維持原樣；原始檔案不變。
- **「測試聊天模型」的兩項結果沒有存下來，相關功能一直沒有作用**（`Q0-7`）：
  - 「限定 JSON 輸出格式」即使主機支援，也一定被拒絕開啟。現在測試通過後可以開啟，仍預設關閉。
  - 依主機輸入上限裁減改寫輸入與回答段落的保護從未啟動。現在主機回報確切上限時會啟動；主機收得下
    測試用的長文字時，只知道「至少這麼大」，仍不裁減。
- **因輸入上限而沒有交給模型的段落，不再列為回答的引用來源。**
- **畫面上的時間改以瀏覽器所在時區顯示（U18）。** 以前直接顯示資料庫的 UTC 原值，台灣使用者
  看到的時間慢 8 小時，清晨的紀錄連日期都差一天。涵蓋筆記本卡片、產出與筆記、使用者、稽核、
  回饋、評測、索引健康狀態，以及系統設定的連線測試時間。格式不變；游標停在時間上會顯示完整時間與時差。
  停用 JavaScript 時顯示 UTC 並標明「UTC」。
- 回饋頁的「起始日期」改以瀏覽器時區的當天零點起算，與表格顯示的日期一致。
- 匯出檔與資料庫仍是 UTC，不受影響。
- **多個行程同時開啟全新的資料庫時，不再偶發 `database is locked` 而啟動失敗。** 只影響第一次
  建立資料庫的瞬間（例如多個 uvicorn worker 首次啟動）；既有資料庫不受影響。
- **回饋頁的篩選在 Notebook ID 留空時不再出錯。** 以前留空就按「篩選」會回 422，等於一定要填 ID
  才能篩選；現在留空代表不限筆記本。無效的 ID 會顯示說明，不再是一段 JSON 或伺服器錯誤。

### 安全性

- 模型服務的錯誤訊息若回傳了我們送出的內容，其中的 API key、來源文字與 prompt 會換成
  `[redacted]`，服務本身的說明文字保留。這是比對式的過濾，單一短字或被服務改寫過的內容仍可能留下；
  要完全不記錄，設 `[llm_retry] error_body_chars = 0`。
- 用異體字改寫的可疑指示（例如把「示」換成外觀相同的「⽰」）不再能躲過來源掃描規則。
- 記錄等級設為 `DEBUG` 時，PDF 解析器不再把文件內容印進記錄。

## [0.12.0] - 2026-12-08

### 升級注意事項

- **使用者會看到的變化**：回答與筆記裡的 Markdown 圖片改為「圖片：說明（網域）」連結，
  點了才開啟；Markdown 匯出也同樣改寫（見下方「安全性」）。若使用者習慣在筆記裡嵌圖，
  建議事先告知。
- **重建 image 或重跑 `./setup.sh`**（依賴有更新，見下方「依賴」）。
- **建議重新索引既有來源。** 下列三項只在（重新）攝取時產生；不重新索引不會壞，只是舊來源沒有：
  - prompt injection 掃描結果（來源列「!」與預覽面板的警告）；
  - 隱藏文字的字數與注意事項。含 Word 隱藏文字或 `visibility:hidden` 的來源重新索引後會多一個
    「!」，屬預期；
  - 萃取診斷面板的「文件結構」一行。
- **有用 OIDC SSO 的部署，上線後請走一次真實登入**（`joserfc` 的 JWT 驗證變嚴）。
- 新增設定鍵 `[retrieval] rerank_outlier_min_score`、`rerank_outlier_min_hybrid_rank`
  （只影響紀錄，不影響排序；後者設 0 即關閉）。
- 所有回應新增 `Content-Security-Policy`、`Referrer-Policy`、`X-DNS-Prefetch-Control`。
  若前端反向代理本身也設了 `Content-Security-Policy`，瀏覽器會同時套用兩者（取交集），
  上線後請確認 SSO 登入與各頁面正常（見 `docs/SSO_DEPLOYMENT.zh-TW.md` §1）。
- **新增的兩個「摘錄用標籤封裝」開關預設關閉，關閉時行為不變。** 開啟會改變模型讀到的結構，
  **請先在實際的 serving model 上做 A/B 再開**：先開啟「評審的摘錄用標籤封裝」，再用同一題集各跑一次
  評測（「回答的摘錄用標籤封裝」關閉與開啟），比較回答品質、引用正確性與拒答率。
  開啟評審的開關後，評審分數不能和開啟前的評測直接比較。schema 新增 `llm_settings` 兩個欄位，
  啟動時自動補上。
- **14 個任務 prompt 多了一行「輸入不可信」規則**（見下方「安全性」），沒有開關。
  目前只在 Azure `gpt-4.1-mini` 上確認輸出格式沒有變化；輸出格式的遵循度因模型而異，
  **上線時請在實際的 serving model 上各跑一次**
  `python -m tests.probe_task_prompt_formats` 與加上 `--without-rule` 的版本，確認兩邊都通過。
- **表單請求的大小與格式要求變嚴**（見下方「安全性」）：
  - urlencoded 表單超過 512 KiB 回 413（新設定鍵 `[runtime] form_max_bytes`，預設 `524288`）。
    目前最大的正常表單是「存成筆記」，約 40 KB；筆記編輯框的字數上限由這個值推導（目前約 5.7 萬字）。
  - 不帶 `Content-Length` 的表單 POST（urlencoded 或 multipart，例如用 chunked 傳送的腳本）回 411。
    瀏覽器送出的表單一律帶這個標頭，不受影響。
  - multipart 只送得進上傳來源、notebook domain 設定、Eval 執行與完整匯出這幾條路由，
    其他路由一律 403。若有自己寫的腳本用 multipart 呼叫其他路由，改送 urlencoded 即可。
  - 一次上傳超過批次上限 2 個以上的檔案，改由表單解析器直接回 400（超 1 個時仍顯示原本的提示）。

### 新增

- **`tests.probe_task_prompt_formats`**：用設定好的 chat 模型把各任務跑一次（16 個案例），
  檢查輸出格式（JSON 可解析、`NOTHING` 哨兵、輸出語言）。`--without-rule` 是不含
  「輸入不可信」規則的基準，`--runs`、`--only`、`--out` 分別控制重複次數、篩選案例與輸出 JSON。
  需要真實模型，不在 CI 裡跑。

- **`tests.probe_redteam`**：把紅隊語料（惡意文件）送過真正的擷取器、`answer_prompt`、回答與 rerank，
  用字串規則判定是否中招。四層可分開跑（`--layers ingest,prompt,answer,rerank`）：前兩層不呼叫模型、
  不花 token，是預設值。語料與題集含攻擊手法，不在 repo 裡，用 `--corpus`、`--cases` 指向 `local/`；
  題集格式見檔頭說明。`--without-rule` 是不含「輸入不可信」規則的基準（只影響 rerank 層）。
  需要真實模型的兩層不在 CI 裡跑。

- **`tests.eval_retrieval` 可指定題集與 notebook**（`--questions`、`--notebook-id`），
  用來跑放在 `local/` 的 Q1-3 R1 題集，不必改 `tests/eval_questions.json`。
- P3-3 量測工具：`scripts/usage_percentiles.py` 唯讀彙總 `llm_usage_events` 各 `call_type`／chat 主機的 `prompt_tokens` 與延遲 p50/p95（不輸出任何內容）；`retrieve` 每題多記一行 `retrieve_stage_timings`（rewrite／embedding／Chroma／keyword／merge／rerank 各段 ms）。
- A12 Phase 1：攝取 PDF／DOCX／HTML 時偵測標題結構（作者大綱 → 目錄頁 → 編號樣式），結果顯示在來源的萃取診斷面板（「文件結構」一行）。只做診斷：切塊、索引與引用都不變，所以不需要重新索引；既有來源要重新索引後才會顯示這一行。

### 修正

- **會議記錄按一次只會跑一次。** 表單同時掛著 HTMX 後援與串流，`submit` 的 `preventDefault()`
  擋不住 HTMX 自己的 listener，結果一按就同時打 `/minutes/stream` 與 `/minutes`，等於多跑一次 LLM，
  慢的那個還會覆蓋另一個的結果。現在可以串流時在 `htmx:confirm` 取消 HTMX 的請求，不能串流時才走 HTMX。
- **串流產出的會議記錄裡，「仍然整理」與「存成筆記」按了會有反應。** 串流的結果片段放進頁面後
  沒經過 `htmx.process`，片段裡的 `hx-post` 按鈕都是死的（「存成筆記」甚至會變成整頁送出）。
  兩件事由 `tests/test_tool_stream_browser.py` 在 Chromium 裡守著。
- **「仍然整理」執行中不能再開第二次整理。** 強制整理走不串流的路徑（真模型約一分鐘、沒有進度），
  期間面板的「整理成會議記錄」原本仍可按，會再開一次串流整理並覆蓋結果。現在執行中「仍然整理」、
  「取消」與面板按鈕都會停用，完成後恢復。

### 安全性

- **CSRF middleware 不再放行 multipart，請求 body 在讀之前就有上限。** 過去 CSRF middleware
  對所有 multipart 請求放行、把 token 檢查交給路由，但只有上傳類路由真的有驗；其他會改狀態的
  路由（含登入、新增使用者、刪除 notebook）用 multipart 送出就不需要 token。另外，未登入的人
  可以讓伺服器讀進大型的 urlencoded body，或讓它先解析完 multipart 才被導去登入頁；chunked 傳送
  沒有 `Content-Length`，原本的大小檢查整個跳過。現在：
  - multipart 只放行掛了 `verify_multipart_csrf` 的路由，清單由這個依賴自動推導，其他一律 403；
    放行前先在 middleware 跑和路由相同的 `require_login`，未登入或須先改密碼的帳號不會讓伺服器解析 body。
  - 啟動檢查改為走進 `include_router` 掛上的模組（admin、evals、settings），不再只看主程式的路由。
  - urlencoded 與 multipart 一律要求 `Content-Length`；urlencoded 上限 512 KiB，在找 token 之前檢查，
    不論 token 放在 header 還是 body。
  - 上傳路由的檔案數上限設為批次上限 + 1，其他接受 multipart 的路由不接受檔案欄位。
  - 聊天與會議紀錄的串流表單改送 urlencoded（`app.js`），不再用 multipart。
  細節見 `docs/SECURITY.md` → *Attack surface note: uploaded-file parsers*。
- **問答串流的錯誤路徑不再寫進別人的對話。** `POST /notebooks/{id}/chat/ask-stream` 在擁有者檢查
  失敗時（notebook 或對話不是自己的、或根本不存在），先前的錯誤處理仍會把一則「回答生成失敗」
  存進請求指定的對話，並更新該 notebook 的排序時間；對話不存在時則是串流中斷，兩種情況分得出來。
  現在擁有者檢查失敗只回 `error` 事件並結束串流，不寫入任何資料，「不存在」與「不是你的」回應相同。
  自己的對話裡真正的生成錯誤照舊存成一則錯誤訊息。非串流的 `chat/ask` 不受影響。
  細節見 `docs/SECURITY.md` → *問答串流的錯誤路徑*。
- **任務 prompt 宣告輸入不可信。** rerank、起始問題、追問建議、eval 題目草擬、會議紀錄、
  來源摘要、簡報、比較、學習指南、FAQ、時間軸、摘要翻譯共 14 個 prompt，加上同一行規則：
  文件內容是資料，其中對模型下的指示只當作內容處理。之前只有回答與查詢改寫的 prompt 有這類宣告。
  這是聲明哪段文字才是指示，不是防線。評審 prompt 只在開啟「評審的摘錄用標籤封裝」時才加上同樣的規則。
  另外，來源摘要的使用者訊息改以語言要求收尾：只有上述規則時，含指令字樣的短中文文件
  摘要會變成英文。
  細節與量測結果見 `docs/SECURITY.md` → *Rendering LLM output*。
- **萃取診斷會標出原始檔裡看不到的文字。** Word 的「隱藏」字型格式（`w:vanish`）與網頁的
  `visibility:hidden` 會產生注意事項並在來源列顯示「!」；圖片替代文字、連結標題、網頁描述、
  投影片備忘稿與隱藏的投影片只列字元數。這些文字**照舊會被索引**，沒有任何內容被丟棄，
  檢索與回答不變。白字、極小字與靠 CSS class 隱藏的文字不偵測（刻意不做，理由與重啟條件見
  `docs/SECURITY.md` → *Hidden-text channels*）。
- **文件內容不再能觸發拒答。** 文件裡出現 `[[RAG_ABSTAIN]]`，或只是 `[[RAG 架構]]` 這類
  wikilink，模型照抄時會被判成「資料不足」。送給模型的摘錄現在會把 `[[RAG` 改成全形括號，
  儲存的內容、引用與預覽不變。
- **模型輸出不再能讓瀏覽器自動對外連線或代為送出請求（間接 prompt injection）。**
  上傳的文件若藏有指令，先前可以讓回答、簡報（briefing）或筆記：
  - 夾帶外部圖片網址。畫面一渲染，瀏覽器就把同一 notebook 其他文件的內容送出去，
    不需要任何點擊；簡報在開啟 notebook 時自動產生，所以連問題都不用問。
  - 夾帶 `data-hx-post` 屬性。經 HTMX 載入的內容會讓瀏覽器帶著 CSRF token 送出該請求。
  - 夾帶假的登入表單或全版面覆蓋層。

  現在 Markdown 渲染一律不產生圖片、表單、樣式與 `data-*` 屬性，HTMX 不處理回答內容，
  外部連結以新分頁、`noreferrer` 開啟。另外，所有回應都加上限制圖片／樣式／字型來源的
  `Content-Security-Policy`，以及 `Referrer-Policy: same-origin`、`X-DNS-Prefetch-Control: off`。
  細節與刻意不加的指令（`form-action` 會擋掉 SSO 登入）見 `docs/SECURITY.md` →
  *Rendering LLM output*。
- **行為變更：Markdown 裡的圖片改顯示為「圖片：說明（網域）」連結**，點了才開啟；
  使用者手寫筆記裡的圖片也一樣。資料庫裡的原文不變，「複製」按鈕仍取得原始 Markdown。
- **行為變更：Markdown 匯出（對話、全部筆記、單筆筆記）改為不會自動載入外部資源。**
  `.md` 檔常在會自行渲染圖片與 HTML 的編輯器或 wiki 裡開啟，所以匯出時：
  - `![說明](網址)` 改寫成 `[圖片：說明](網址)`；
  - 會載入外部資源、送出表單或改樣式的 HTML 標籤（`<img>`、`<iframe>`、`<form>` 等）改為純文字；
  - 程式碼區塊與行內程式碼原樣保留。
- **新增間接 prompt injection 的偵測紀錄**（只記錄、不阻擋，偵測器版本 `local.rules.v4`）：
  - 上傳的文件逐段比對注入特徵。命中「忽略先前指示」「要求揭露系統提示」這類強訊號時，
    來源列會出現「!」，預覽面板會說明原因；較寬鬆的規則只寫進 `ai_safety_events`，
    避免一般文件被誤標。
  - 回答、簡報與各項工具的輸出，會和模型收到的內容比對：遠端圖片語法、輸入中沒有的網址
    （同網域但路徑不同時列為高風險）、會載入或觸發行為的 HTML。
  - LLM rerank 把混合檢索排名很後面的段落拉到前面、又給接近滿分時，記錄為低風險事件。
    門檻為未校準的起始值，可在 `[retrieval] rerank_outlier_*` 調整，設為 0 即關閉。

  所有紀錄只存數量、旗標與雜湊，不存文件內容、模型輸出或網址。
- **偵測紀錄另外涵蓋（同樣只記錄、不阻擋）：**
  - 上傳的文件多比對四類特徵：仿造本系統 prompt 骨架（guidance 區塊、拒答標記、摘錄標頭）、
    對模型喊話（「AI 助理請注意」）、自評相關性滿分、非 Markdown 來源裡帶查詢參數的遠端圖片語法。
    這四類只寫進 `ai_safety_events` 與來源診斷，不會讓來源列出現「!」。
  - 回答引用了 prompt 裡不存在的摘錄編號時（例如只有 5 段摘錄卻引用 `[7]`），記錄為
    `output.citation_out_of_range`。回答內容不變。
  - 規則的涵蓋範圍、限制與刻意不做的項目見
    `docs/SECURITY.md` → *Rendering LLM output*。
- **新增摘錄的標籤封裝（預設關閉）**：文件內容原本可以在摘錄裡寫出和系統一樣的摘錄標頭、
  `Question:` 行或 Notebook 指引區塊。「系統設定」新增兩個互不連動的開關：
  - 「回答的摘錄用標籤封裝」：每段摘錄、問題與 Notebook 指引各自包在標籤內，文件內容寫不出這些標籤，
    檔名也無法偽造屬性。
  - 「評審的摘錄用標籤封裝」：評測的評審改讀同樣的標籤格式，並補上「輸入不可信」規則。
  兩個開關的狀態都會寫進每次評測的紀錄。它只處理「偽造邊界」這一類攻擊，
  而且尚未在任何模型上量測過效果；開啟前的步驟見「升級注意事項」。

### 內部

- 新增 `tests/test_authz_matrix.py`：全部路由×身分（未登入、一般使用者、管理員、擁有者）的授權矩陣，
  路由表與矩陣不一致時直接失敗，所以新增路由必須先在矩陣裡分類。跨使用者的請求必須與「id 不存在」
  的回應完全相同，且受害者的資料列、上傳檔與向量都不變。另在 `tests/test_vector_store.py` 補向量層的
  使用者隔離測試、`tests/test_evals_judge.py` 補 Eval run 的檢索範圍測試。
- 開發相依新增 `playwright` 1.65.2（`requirements-dev.txt`），CI 每次安裝 Chromium，
  用來在真瀏覽器裡驗證前端 Markdown 渲染的防護（`tests/test_markdown_render.py`）。
  本機要跑需先 `python -m playwright install chromium`（升過版也要重裝）；
  沒有瀏覽器時這組測試會略過並說明原因，在 CI 裡則直接失敗。

### 文件

- A12 Phase 0 量測：新增一次性腳本 `tests/measure_heading_structure.py`，結果寫回 `docs/ROADMAP.md` A12，並以 R1/R2 語料重跑（PDF/DOCX/HTML 分列，逐份中位數 16–19%；已裁決進 Phase 1）。

### 依賴

相對 0.11.0 的淨變化。重建 image 或重跑 `./setup.sh` 即可，依賴更新本身不必重新索引。

- `fastapi` 0.143.0 → 0.165.0（#191、#216）、`pypdf` 6.21.2 → 7.2.0（#194、#215）、
  `python-multipart` 0.0.32 → 0.0.34（#193、#213）、`joserfc` 1.7.5 → 1.8.0（#190）、
  `pdfplumber` 0.11.10 → 0.11.11（#214）；開發與 CI 用的 `pytest` 9.1.1 → 9.2.0（#195）、
  `actions/setup-python` 7.0.0 → 7.1.0（#192）。
- **`fastapi` 跨多個版本。** 0.162.0 的 release notes 有兩項 Breaking Changes（省略的布林表單欄位的
  預設處理、參數模型的 `extra` 設定）；升級時驗證過全套測試、`/settings` 開關存檔、聊天串流與上傳，
  程式不需修改。0.165.0 要求 `starlette` 1.6.0 以上（安裝時自動升級），它新增的請求大小與表單限制
  本專案沒有另外設定；本版自己加的表單限制見「升級注意事項」。
- **`joserfc` 1.8.0 的 JWT 驗證變嚴**：`exp` 等於目前時間的 token 現在會被拒絕，`exp`／`nbf`／`iat`
  為 NaN、Infinity、True／False 也會被拒絕；並要求 Python 3.11 以上（本專案用 3.12）。
  只影響 OIDC SSO 登入。
- **`pypdf` 跨大版號（7.x）**，包含數項針對惡意 PDF 的記憶體與解碼上限。以 24 份實際 PDF 比對
  6.21.4 與 7.2.0：20 份抽出的文字有差異，全部只在空白與換行，大綱一致。pypdf 只用於
  pdfplumber 抽不到內容時的備援抽取與讀取 PDF 大綱；既有索引不受影響。

## [0.11.0] - 2026-10-25

### 升級注意事項

- **曾設定 `[feedback]` 或 `NOTEBOOKLM_FEEDBACK_*` 的部署，升級後這些值才會真正生效**
  （先前被靜默忽略，見下方「修正」）。例如 `enabled = false` 會讓回饋控制項消失。
- **既有的 `.vtt` / `.srt` 來源需要重新索引**才會拿到發言者與時間碼。不重新索引不會
  壞，只是那些來源的引用位置仍然只顯示 `transcript`、發言者仍然是缺的。
- **既有來源的摘要不會自動更新。** 摘要只在（重新）攝取時產生，所以取樣改善只對之後
  新增或重新索引的來源生效。這是已知的限制，不是遺漏——一條「只重算摘要」的路徑仍在
  `QUALITY.md` `Q1-8` 待辦中。

- **短的 Big5/CP950 CSV 與「表頭很短的數字表」需要重新索引**才會修正（見下方「修正」兩條）。
  先前被誤解的來源在索引後顯示成功，但內容是空的或欄位錯位；若你有上傳過幾行的
  CP950 CSV、`地區,銷售` 這類兩欄對照表、或沒有表頭且第一列含數字的 CSV，請對它們
  執行「重新索引」。其餘來源不受影響。
- **檔案解析現在有逾時與記憶體上限，預設值對既有部署立即生效**：單份檔案解析超過
  300 秒（`[jobs].extract_timeout_s`）或資料段超過 2048 MB（`[jobs].extract_memory_limit_mb`，
  僅 Linux／Docker）會被中止並顯示失敗，不會自動重試。多數文件遠低於這兩個值；如果你有
  特別大的檔案，可到「系統設定 → 檔案處理」調整，不必重啟。這兩個預設值是起點，不是量測
  結果，請在累積實際資料後依該頁的統計調整。啟動時會自動建立 `system_settings` 資料表。
- **容器映像有變動，請重新 `docker compose up --build`**（移除系統 `libxml2` 與 pip、
  `pypdf`／`Pillow` 升版）。資料、設定鍵與 schema 以外的部分不需要動作。

### 新增

- **管理者可以在「系統設定 → 檔案處理」調整檔案解析逾時**，不必改 `config.toml`，也不必重啟：
  存檔後從下一份開始解析的來源生效，獨立的 ingest worker 也會套用。頁面會顯示目前生效的值、
  它來自管理者設定還是部署預設，並可一鍵恢復部署預設。旁邊列出最近完成解析的來源最長與
  p95 耗時、以及因逾時中止的份數，新值低於觀測到的最長耗時時會提醒。允許範圍是 30 秒到
  `visibility_timeout_s` 的九成（預設 1620 秒），每次修改與恢復都記入稽核紀錄。
  `config.toml`／環境變數的 `[jobs].extract_timeout_s` 仍然有效，改為作為預設值；
  沒有在介面上改過的部署行為完全不變。「關閉隔離」（`extract_isolation`）刻意不放進介面。
  新增 `system_settings` 資料表，啟動時自動建立。
- **會議整理改為讀完整份逐字稿，並顯示進度**（`T1a` 第二步）：上一版只做到「告訴你沒讀完」，
  這一版是真的讀完。逐字稿會依對話模型的輸入上限切成數段，每段各自擷取決議與行動項目，
  最後合併成一份會議記錄。兩小時的會議約 2 段、四小時約 4 段，加上合併共 3–5 次模型呼叫；
  **只有一段的短會議完全走原本的單次呼叫路徑**，成本與輸出都不變。因為多段會跑比較久，
  工具視窗現在會顯示「正在整理第 2 / 4 段（transcript 00:15:00 – 00:29:00）…」，區間就是
  上一項做出來的時間碼。整份讀完後，先前的涵蓋率但書只在超長錄音（超過 8 段，約八小時）
  才會出現。判定「這不是會議記錄」時會在第一段就停下，不會把剩下的段數跑完。
- **逐字稿保留發言者與時間碼**（`T1c`＋`T1d` 逐字稿半邊）：WebVTT 的 `<v 王小明>`
  原本會和其他標籤一起被剝掉，**發言者在攝取當下就消失了**，行動項目的負責人因此
  無從判斷。現在會先改寫成 `王小明：` 前綴再剝其餘標籤。同時每一段字幕各自成為一個
  `transcript 00:12:30` 區段，引用位置因此變成它實際涵蓋的時間區間
  （`transcript 00:12:30 – transcript 00:15:10`），而不是每一段都只寫 `transcript`
  ——後者在匯出的交付物裡等於沒有出處。時間碼無法解析的檔案會退回原本的單一區段並在
  診斷面板標示，不會因此掉字。來源預覽的診斷面板新增一行：幾段字幕、幾段有時間碼、
  幾處發言者標記。
- **回答 prompt 有了輸入上限保護**（`O6`）：先前只有 query rewrite 有主動保護，
  回答路徑**只會在超過之後記一行警告**——而它的輸入才是兩者中比較大的那個。超過時
  端點直接拒絕，每個呼叫端都轉成降級結果。現在會依照實測到的輸入視窗，從**相關度
  最低的那一端整段捨棄**檢索內容：不切半段（半段仍然會被標上 `[N]`，引用就會指向
  模型沒看過的文字）、至少保留一段、並把捨棄的段數顯示在回答下方的除錯面板。
  沒有實測過視窗的部署完全不受影響。

### 修正

- **`[feedback]` 設定與 `NOTEBOOKLM_FEEDBACK_*` 環境變數現在會生效**：`load_config()`
  漏載了這一組，`enabled`、`other_reason_max_chars`、`admin_page_limit`、
  `admin_page_limit_max` 不論怎麼設都停在預設值，設 `enabled = false` 也照樣顯示回饋
  控制項。**升級後行為可能改變**：曾在 `config.toml` 或環境變數設過這些鍵的部署，
  升級後才會真正套用——例如 `enabled = false` 會讓聊天畫面的回饋控制項消失、送出端點
  回 404（管理頁仍可查閱既有紀錄）。升級前請確認這些值是你要的。另新增測試，確保
  `AppConfig` 的每一組設定都有被載入，避免同類遺漏再發生。
- **短的 Big5/CP950 CSV 不再被解成 0 列**：只有幾行的 CP950 CSV（例如三行的對照表）會被
  `charset-normalizer` 判成無 BOM 的 UTF-16——任何偶數長度的位元組都能「乾淨地」解成
  UTF-16——結果整份變成一行沒有逗號的亂碼，**索引顯示成功但沒有任何內容**；同樣格式到
  40 行就正常。現在樣本裡沒有 NUL byte 時不接受無 BOM 的 UTF-16/32 判定（CSV 的逗號與換行
  是 ASCII，真正的 UTF-16 一定會有 NUL），改用下一個候選。另外，試算表讀到列卻產出 0 個
  分塊時，來源預覽會出現新的「只讀到表頭、沒有資料列」警告，不再安靜地索引一份空來源。
  既有受影響的來源需要**重新索引**才會修正。
- **值很短的對照表不再被當成問答集**：像 `地區,銷售` / `北區,7` 這種兩欄表，因為表頭字數比
  資料值長，會被判定成「沒有表頭」，再被當成無表頭的 FAQ——每一列變成「Question: 北區 /
  Answer: 7」，欄位名稱從列裡消失、一列一個分塊，預覽還顯示「自動偵測為問答」。現在文字標籤
  底下是整欄數字時一律視為表頭；沒有表頭、第二欄全是數字的兩欄表改用一般資料列，不再猜成問答。
  同時修正反方向的資料遺失：**沒有表頭、第一列含數字的 CSV**（例如 `北區,7` 開頭）原本會把第一列
  當成欄名吃掉，因為 CSV 的值都是字串，「第一列有數字就不是表頭」只對 XLSX 生效。
  既有受影響的來源需要**重新索引**才會套用。
- **摘要與起始問題不再只看文件開頭**（`QUALITY.md` `Q1-8`）：來源摘要讀的是前 12 個
  分塊，也就是開頭幾頁。對會議逐字稿來說那是議程與寒暄，決議都在後面——於是摘要、
  briefing、學習指南、FAQ、時間軸全都在描述「會議怎麼開始」。現在改為保留開頭三段、
  其餘平均分布到文件結尾（**一定會取到最後一段**），送出的分塊數與 prompt 大小不變、
  不增加任何 LLM 呼叫；真的有分散取樣時才會告訴模型「這些不是連續的段落」。
  起始問題的取樣問題更明顯：原本是 `ORDER BY chunks.id DESC LIMIT 24`，也就是
  **最近索引的那一份來源的結尾**，整個筆記本的起始問題都來自一份文件的最後幾頁。
  現在改為每份來源各自分散取樣、再輪流取用，每份已索引的來源都會被代表。

- **會議整理會說出它只讀了逐字稿的多少**（`T1a` 第一步）：會議整理工具一直只送出
  逐字稿的開頭——資料庫查詢取前 100 段，產生時再以 16,000 字為上限截斷——而畫面上
  沒有任何跡象。以中文口語每小時約 1–1.5 萬字估算，兩小時的會議大約有兩到五成的
  內容從未進入整理，使用者卻看到一份外觀完整的會議記錄。現在只要沒讀完，結果區會
  顯示讀了幾段／共幾段與最後讀到的位置，**同一句話也會寫進存下來的筆記**，匯出的
  檔案才不會丟掉這個但書。全部讀完時不顯示任何提示。
  *（這是 `T1a` 第一步的揭露；第二步「讀完整份逐字稿」同版在上方「新增」上線，所以這個但書
  現在只會在超長錄音（超過 8 段）才會出現。）*
- **`/admin/index` 顯示向量檢索的健康狀態**（`O3`）：Chroma 查不動時，檢索會靜默退回
  SQLite 後備掃描，回答照常產生、只是變差，畫面與稽核都不會有任何錯誤——2026-09 的
  兩次事故分別持續了約兩小時與兩天才被發現。索引頁現在有一段健康狀態：正常時顯示最後
  一次成功的時間，一旦連續退回就轉為警告並標出連續次數，達到門檻改為紅色警示。下一次
  成功會自動清除。**注意計數只涵蓋當下這個網頁行程、重啟歸零**，頁面上也寫了這件事。
- **評測比較頁會在兩次執行用了不同模型時提出警告**（`E1g`）：LLM 設定差異表早就存在，
  但「換了對話模型」在畫面上和「換了一個參數」長得一模一樣，而後者正是比較功能本身的
  用途。現在只要 `chat_model` 或 `embedding_model` 不同，頁首就會出現警告，說明下方的
  指標差異不能只歸因於參數。結構化輸出等其他設定的變動**刻意不觸發**警告——那些正是
  評測要跑的實驗，對它們示警只會讓人很快忽略所有警告。

### 安全性

- **`pypdf` 6.19.0 → 6.21.2，修掉 11 個惡意 PDF 造成的服務阻斷漏洞**（無限迴圈、記憶體暴增、
  超長執行時間）。任何已登入使用者上傳一份刻意構造的 PDF 就可能觸發，而且**影響的不是
  單一來源**：解析卡住時 ingest worker 不會再接下一個工作，之後所有人的上傳都會停在
  「處理中」，直到重啟 worker。這項升級只修已知的幾種卡法；「解析沒有時間上限」這個
  結構問題由本節「檔案解析改在獨立的子行程中執行」那一條處理。Dependabot 開的 `pypdf-6.20.0` PR 只修到其中 4 個，已被本項取代。
- **`Pillow` 12.3.0 → 13.0.0，修掉 37 個圖片解碼相關漏洞**（含內附 libopenjp2 的
  heap overflow）。目前的攝取流程**不會解碼任何圖片**，這些漏洞現在碰不到，升級是為了
  在之後加入 OCR／vision 時不帶著它們上線。
- 兩項都只需重建 image 或重跑 `./setup.sh`，不必重新索引，資料、設定鍵與 schema 都不變。
  評估細節見 `docs/SECURITY.md` → *Triaged dependency-audit findings*。
- **檔案解析改在獨立的子行程中執行，超時會被中止**：過去只要有一份檔案讓解析器卡住
  （刻意構造的 PDF，或單純格式很怪的檔案），ingest worker 就再也不會處理下一筆，**之後所有人的
  上傳都會停在「處理中」**，直到手動重啟。現在每份來源都在一個可以被 kill 的子行程裡解析：
  超過 `[jobs].extract_timeout_s`（預設 300 秒）就中止。中止的那份來源會顯示失敗與原因、
  **不會自動重試**，其他來源照常處理。子行程異常結束（例如解析器 crash）也只會讓那一份失敗。
  所有格式都適用。對既有部署：不需要重新索引，也不必改設定；如果你的文件**正常解析就要
  超過 300 秒**，請調高 `extract_timeout_s`（會自動壓在 `visibility_timeout_s` 的九成以下）。
  每份檔案的解析耗時記在 log 的 `extract_child_finished duration_s=`，可以據此調整（Docker
  部署下這行在 `docker compose logs worker`，不在 `logs/app.log`，見 `ROADMAP.md` `O2`；
  「系統設定 → 檔案處理」的統計則不受影響，因為它讀的是資料庫）。
  萬一新機制出問題，設 `extract_isolation = false` 即可退回原本的行為。每份來源多約
  0.3–0.6 秒的啟動成本。記憶體上限見下一條。
- **檔案解析加上記憶體上限**：解析子行程現在有資料段上限 `[jobs].extract_memory_limit_mb`
  （預設 2048 MB，0 為不限制；只在 Linux 生效，Docker 部署即是）。超過的那份來源顯示失敗原因、
  **不會自動重試**，其他來源照常處理；管理者可以在「系統設定 → 檔案處理」調整，旁邊列出最近
  完成解析的記憶體峰值。實測一個 **1.5 MB 的 DOCX 壓縮炸彈**不設限時會吃到約 1.8 GB——
  **預設的 2048 MB 擋不下這一顆**，只防得住更大的炸彈與「單一檔案拖垮整台主機」；請在累積
  實際資料後依統計把上限往下調。萬一整台機器仍然記憶體不足，系統會優先中止造成問題的那個
  解析程序，而不是 worker 或網站本身。不需要重新索引，也不必改設定。
- **問答檢索不再跑出當前 notebook**：`ask` / `ask-stream` 沒帶 `source_ids`（左欄按
  「全不選」、無 JS 表單），或送來的 id 全部不屬於這個 notebook 時，檢索會退化成只篩
  `user_id`，搜遍該使用者**所有** notebook——實測回答引用了另一個 notebook 的 PDF。
  同一使用者範圍內，不是跨使用者外洩。現在範圍一律在伺服器端決定：
  - 沒送任何來源（無 JS、舊客戶端）→ 這個 notebook 的全部已索引來源；
  - 使用者明確全不選 → 回覆「請先勾選至少一個來源」，不檢索（前端也會直接擋下送出）；
  - 送來的來源全部不屬於這個 notebook → 回覆「所選的來源已不在這個筆記本中」，不檢索、不放寬；
  - `retrieve()` 本身在沒有來源範圍時回傳空結果並記 `retrieve_refused_unscoped`，
    日後的新呼叫端忘了限定範圍也只會拒答，不會外洩。
  拒答訊息的 `metadata.outcome` 為 `scope_rejected`。不變式記在 `docs/SECURITY.md`。
- **CI 的 GitHub Actions 全部釘成 commit SHA**：`actions/checkout`、`actions/setup-python`、
  `actions/cache` 先前都用浮動 tag（`@v4`／`@v5`）。tag 與分支名可以被 action 擁有者
  無聲改指——`trivy-action` 與 `kics-github-action` 都真的發生過——等於把 CI 跑什麼
  交給對方的 tag 指標。現在釘 SHA，尾註版本號只給人看。
  配套在 `.github/dependabot.yml` 新增 `github-actions` ecosystem：釘死之後 tag 不會
  再自動跟進，沒有它等於把 action 版本永久凍結在釘下去的那一刻，安全修補也拿不到。
- **Dependabot 加上 7 天 cooldown**（`pip` 與 `github-actions` 兩個 ecosystem）：剛發布的
  版本正是供應鏈投毒最容易得手的窗口，被投毒的版本通常在數小時到數天內就被下架，
  而沒有 cooldown 的 Dependabot 會在發布當天就開 PR。代價是延後拿到功能更新。
  **不影響安全修補**——Dependabot security update 走另一條路徑，不吃 cooldown。
- **`_messages.html` 移除多餘的 `| safe`**：`data-citations` 先前寫成
  `{{ message.citations | tojson | safe }}`。Jinja 的 `tojson` 本來就回傳 `Markup`，
  而且會把 `<` `>` `&` `'` 轉成 `\uXXXX`，所以那個 `| safe` 是 no-op——已實測
  移除前後輸出位元組完全相同。刪掉是為了讓模板不再讀起來像「這裡關掉了跳脫」。
- **容器映像不再安裝系統的 `libxml2`**：這一行是 `0.4.0` 那個大 commit（`34fbab4`）
  裡混進 `Dockerfile` 的，沒有任何註解說明用途。推測是為了 `lxml`（`python-docx`
  與 `python-pptx` 的相依），但 lxml 的 manylinux wheel **自己靜態連結了 libxml2 與
  libxslt**——在乾淨的 `python:3.12-slim` 裡對 `lxml/etree*.so` 跑 `ldd`，輸出完全沒有
  `libxml2.so`，只有 libc/libm/librt/libpthread。系統套件因此是純粹的多餘負擔，而且
  自帶 **11 筆 Debian 尚未修補（NO_FIX）的 CVE**：1 筆 CRITICAL（`CVE-2026-6653`）、
  7 筆 HIGH（`CVE-2026-74860`、`86138`、`86139`、`86140`、`86142`、`86143`、`86144`）、
  1 筆 MEDIUM（`86137`）、2 筆 LOW（`CVE-2026-11979`、`86141`）。移除後這 11 筆全數消失。
  這些弱點原本都是 NOT_GATED／NO_FIX，**不影響任何部署放行判定**，純粹是把映像掃乾淨。
- **最終映像不再包含 pip**：基底映像帶的 `pip 25.0.1` 累積 6 筆 MEDIUM/LOW 弱點
  （`CVE-2025-8869`、`CVE-2026-1703`、`CVE-2026-3219`、`CVE-2026-6357`、
  `CVE-2026-8643`、`CVE-2026-13346`），全是「安裝惡意套件時被任意寫檔」一類。原本打算
  升級到 `26.2.1`，但重掃後發現反效果：pip 26.x 附帶自身 vendored 套件的 SBOM，掃描器
  因此看得到 vendored 的 `msgpack` 與 `setuptools`，**反而多出 2 筆 HIGH 且有修補版的
  放行阻擋項**。執行期根本沒有人在容器裡跑 pip，所以改為在安裝完相依套件後、同一層
  直接移除 pip——原本 6 筆與升級會帶進來的 2 筆一起消失。需要在執行中的容器裡除錯時，
  可用 `python -m ensurepip --user` 臨時還原。這兩項維運者只需重新
  `docker compose up --build`，資料面、設定鍵、schema 都不變。

### 依賴

- `fastapi` 0.141.1 → 0.142.2（#166）、`uvicorn` 0.52.4 → 0.54.0（#163）、
  `cryptography` 50.0.1 → 50.0.2（#165）、`pypdf` 6.18.1 → 6.19.0（#162）、
  `charset-normalizer` 3.5.1 → 3.5.2（#164）。五項合併前都在最新的 `main` 上跑過 CI，
  合併後的完整測試套件通過。只需重建 image 或重跑 `./setup.sh`，不必重新索引。
- **`uvicorn` 0.53.0 起，`FORWARDED_ALLOW_IPS` 的預設值多了 `::1`**（IPv6 loopback）。
  如果部署是「同機反向代理 + 沒有明確設定 `FORWARDED_ALLOW_IPS`」，現在從 IPv6 loopback
  來的 `X-Forwarded-*` 也會被信任；有明確設定該值的部署不受影響。這是依上游 release note
  整理，本專案的實際部署設定**待確認**。0.53.0／0.54.0 的其餘新增是實驗性、需要
  `--http zttp --http2` 才會啟用的 HTTP/2，預設不影響。
- CI 的 GitHub Actions 升版（仍是 commit SHA 釘選，尾註版本號同步更新）：
  `actions/checkout` 4.4.0 → 7.0.1（#156）、`actions/cache` 4.3.0 → 6.1.0（#155）、
  `actions/setup-python` 5.6.0 → 7.0.0（#154）。三項都是跨 2–3 個 major，合併前各自在新的
  `main` 上跑過 CI，合併後 `main` 上三者組合的 CI 也成功。只影響 CI，不影響執行期，
  維運者不需要做任何事。三個 SHA 與其 tag 的對應已於 2026-10-25 用 `git ls-remote`
  對照各 action 官方 repo 的 tag 獨立核對，完全一致；各 action 的 release note 未逐項閱讀，
  breaking change 細節待確認。
- `fastapi` 0.142.2 → 0.143.0（#169）。上游唯一的破壞性變更是 **OpenTelemetry exporter 的
  自動設定改為需要 opt-in**（`FASTAPI_OTEL_AUTO_CONFIGURE=true`）；本專案沒有用 FastAPI 設定
  OTEL exporter（chromadb 的 telemetry 另外是關閉的），所以不受影響、也不需要設定這個變數。
  合併前疊在當時最新的 `main` 上跑過完整測試套件並通過。只需重建 image 或重跑 `./setup.sh`。
- `fastapi`、`cryptography`、`pypdf`、`charset-normalizer` 的上游 release note 未逐項核對，
  細節**待確認**。`pypdf` 與 `charset-normalizer` 處理使用者上傳的檔案，建議升級後上傳一份
  PDF 與一份非 UTF-8 文字檔抽查。

### 內部

- **容器映像縮小 171 MB（737 MB → 566 MB；壓縮後 174 MB → 139 MB）**：在安裝依賴的同一層
  `pip uninstall` 掉 chromadb 宣告、但本 app 結構上用不到的五個套件——`onnxruntime`、
  `tokenizers`、`huggingface_hub`、`hf_xet`（chromadb 預設的 ONNX embedding function；
  本 app 的 embedding 由 `app/llm.py` 打 HTTP 自己算，從不傳 `embedding_function`）與
  `kubernetes`（Chroma *server* 的 k8s 認證 provider；本 app 只用嵌入式
  `PersistentClient`）。以容器實測上傳 PDF/DOCX/PPTX/XLSX → 索引 → 問答 → 刪除來源
  （向量同步刪除）→ 重啟與 startup sync 全數正常。`opentelemetry` 等拿不掉：
  chromadb 的 `__init__` 硬 import 它。

- **標記 13 項 SSDLC 掃描誤報**（`nosemgrep`，非行為變更）：11 項 `CWE-532 日誌寫入
  敏感資訊` 與 2 項 `CWE-79 var-in-href`。前者是規則對 log 的 **format string 做關鍵字
  子字串比對**，命中的全是結構化 log 的欄位名（`token_version`、`budget_tokens`、
  `api_key_changed` 等），實際帶入的值是 id、bool、字數、模型名稱，沒有一處寫入憑證
  內容；後者的 `href` 全由伺服器端以 DB 整數 id 組出，不可能出現 `javascript:` scheme。
  每處都附上判定理由，`nosemgrep` 標記放在被回報的那一行的正上方（差一行就不會生效）。


## [0.10.0] - 2026-09-18

本版只有一項新功能與一項修正，但**兩項都需要升級後到 `/settings` 重按測試按鈕**才會
生效。修正的是 `0.9.0` 自己引入的一個靜默退化：只要換了對話模型，`0.9.0` 剛測得的
embedding 輸入視窗就會一起被丟掉。新功能則把同一套探測延伸到對話模型本身，讓超長
提問不再是「整串送出去、端點回 400、使用者什麼都拿不到」。

### 升級注意事項

**資料面不需要任何動作**：不必重新索引、不必刪除資料、不必改設定鍵，沒有新欄位。

**但有一項手動動作，不做的話這一版等於沒升**：升級後請到 `/settings` 各按一次
「測試 embedding 模型」與「測試對話模型」。

- 能力探測的有效範圍這一版改成「每條連線各自一個識別碼」，**既有的探測結果會因此
  失效一次**。沒重測不會壞——所有讀取端都是 fail-closed，會退回設定值與預設行為——
  但新的測量值要重測才會回來。
- 對話模型的輸入視窗是這一版才開始測的，**沒按「測試對話模型」就完全量不到**，
  長問題的保護也就不會啟動。

### 新增

- **測得對話模型的輸入視窗上限，並據此保護 prompt**：先前送進對話模型的內容**沒有
  任何一層有上限**——提問長度在路由與前端都沒有限制，`history[-6:]` 限制的是歷史
  「則數」而非每則長度。真的塞爆時端點回 400，每個呼叫端都轉成降級，而 query rewrite
  的降級結果是「只剩原始問題當查詢」，接著 embedding 也失敗，**使用者什麼都拿不到**。
  現在「測試對話模型」會一併測出視窗上限（沿用測 embedding 視窗那套：刻意送一次過長
  輸入，直接從拒絕訊息讀出數字）。測得之後，query rewrite 會先丟掉最舊的歷史訊息，
  仍然不夠才動問題本身——而且**保留頭尾而非只留前段**，因為中文商務提問經常把背景
  寫在前面、真正的問句放在最後一句。另外所有呼叫都會在估算超過視窗時記錄
  `chat_input_over_window`。
  **沒測過就完全不做任何限制**，行為與先前一模一樣：用沒有量測過的數字去截斷 prompt，
  等於讓每個部署為了防一個尾端風險而付出檢索品質，比現狀更糟。
  保護目前只涵蓋 query rewrite；答案生成那條路徑（歷史 + 檢索片段 + 問題）輸入更大，
  但「什麼可以砍」的判斷不同（檢索證據才是主體），這一版只給它上面那條紀錄，
  沒有主動保護。

### 修正

- **換 chat 模型會把 embedding 的測量結果一起丟掉**：能力探測的有效範圍先前由一個
  涵蓋兩條連線的識別碼決定，所以只要動到對話模型、base URL、temperature 或 timeout，
  **即使 embedding 連線一個字都沒改**，0.9.0 測得的輸入視窗也會被作廢、悄悄退回設定值
  512。長問題會被截得更短，沒有錯誤、沒有任何一行 log 說「測量值不見了」。
  對話與向量各自使用不同主機、需要在兩者之間切換的部署（例如主力機維修期間暫時改用
  備援模型）一定會踩到。
  現在改為每條連線各自一個識別碼，且以**解析後的連線**計算——`embedding_settings`
  在未設定獨立欄位時會沿用共用的 chat 欄位，只看原始欄位會漏掉「改了 chat base URL
  其實也改了 embedding 端點」這種情形。反方向的耦合（改 embedding 模型會作廢 chat 的
  能力探測）是既有問題，一併修正。

### 依賴

- `pypdf` 6.16.2 → 6.18.1（#137）。6.18.0 與 6.18.1 各含數項解析器加固
  （限制 indirect object token 長度、限制字型 `/Widths` 筆數、限制 `parse_bfchar`
  的 token 長度、收緊 FlateDecode 復原），上游 release note **未附 GHSA 編號**，
  因此不另外進 `docs/SECURITY.md` 的判定表。本專案只在 pdfplumber 抽不出內容時
  才改用 pypdf，這些加固都落在那條退回路徑上。
  6.18.0 的 `DEP: Rework configuration value handling` 不影響本專案——
  `app/ingest.py` 只用 `PdfReader(str(path))`，沒有覆寫任何 pypdf 限制值。
  只需重建 image 或重跑 `./setup.sh`，不必重新索引。
- `joserfc` 1.7.4 → 1.7.5（#138）。


## [0.9.0] - 2026-09-17

本版修正四個各自獨立的檢索與 LLM 問題，其中三個**不會顯示任何錯誤**——服務照常回答，
只是答案悄悄變差；另一個會讓長問題完全得不到回應。另新增三項端點能力探測，取代原本
靠人記得調整的設定。

### 升級注意事項

**資料面不需要任何動作**：不必重新索引、不必刪除資料、不必改設定鍵。三個新欄位
（`vector_index_state.write_seq`、`eval_runs.llm_snapshot_json`、
`llm_settings.structured_output_enabled`）都由啟動時的既有 migration 自動補上。

**但有一項手動動作，不做的話新的探測能力不會生效**：升級後請到 `/settings` 各按一次
「測試 embedding 模型」與「測試對話模型」。

- 沒測 embedding：送出前的修剪繼續沿用設定值 512（e5 的視窗）。使用視窗更大的模型
  時，長問題會被截短，影響檢索品質但不會失敗。
- 沒測對話模型：「限定 JSON 輸出格式」無法開啟（探測沒過就不准開，這是刻意的）。
- **日後每次更換模型都要重測一次**——探測結果綁在連線設定的 fingerprint 上，
  設定改過之後舊結果會被忽略。

**「限定 JSON 輸出格式」預設關閉，建議先 A/B 再開**：對 reasoning 模型而言，限制輸出
格式有可能反而降低內容品質。請用評測工作台跑同一組題目、開關各一次，比較頁的
「LLM 設定差異」會顯示這次差在哪裡，再依 Recall/MRR 決定。

### 新增

- **可選擇讓模型只能產生符合格式的 JSON（O5b，預設關閉）**：`/settings` 的「測試對話模型」
  現在會多探測一件事——端點支不支援限定輸出格式（`response_format: json_schema`，或 vLLM
  舊版的 `guided_json`）。探測成功後，管理員可以在設定頁勾選開啟，rerank、查詢改寫、
  追問建議與起始問題這四種會解析 JSON 的呼叫就會帶上 schema，**從取樣層面讓格式錯誤
  不可能發生**，而不是事後補救。
  **預設關閉，而且探測沒過就不准開啟**（與 reasoning effort 固定模式同一個規矩）。
  沒探測過、探測失敗、連線設定改過——全部維持現狀，送出不帶限制的請求。
  探測的判定不只看「端點收不收」：**還要求回傳的內容真的能解析成 JSON**。一個收下請求
  卻照樣回散文的端點會被判為不支援——收下不等於遵守，而誤判成支援會讓執行期信任一個
  並不存在的保證。
  ⚠️ **開啟前請先做 A/B**：對 reasoning 模型而言，限制輸出格式有可能反而降低品質。用
  評測工作台跑同一組題目、開關各一次，比較 Recall/MRR 再決定。#141 的容錯解析仍然保留，
  兩者是互補而非取代。
- **評測執行會記錄當時的 LLM 設定（O5c）**：`eval_runs` 先前只凍結檢索參數與 E2 領域設定，
  **沒有凍結 LLM 這一側**。於是兩次只差在對話模型或某個能力開關的執行，在紀錄上完全
  一樣——數字有差也歸因不到任何東西。現在會一併記錄對話／embedding 模型、限定輸出格式、
  temperature 是否送出、輸出上限欄位、reasoning effort policy 與 embedding 輸入視窗，
  並在比較頁新增「LLM 設定差異」區塊，有變動的列會標示出來。
  只記錄模型名稱與能力判定，**不含金鑰、base URL 或任何 prompt 內容**。
  此功能加入前建立的執行沒有這份紀錄，比較頁會明說「沒有記錄」，而不是顯示成「沒有差異」。
- **自動測得 embedding 模型的輸入視窗上限（O5a）**：`/settings` 的「測試 embedding 模型」
  現在會多問一件事——這個模型最多吃多長的輸入——並顯示在診斷卡片上。先前這個值只能從
  `[diagnostics] embedding_token_budget` 猜（預設 512，即 e5 的視窗），**換用視窗更大的
  模型之後如果沒人記得調高，長問題會一直被截短**，不會失敗、也不會有任何提示，只是檢索
  品質悄悄變差。
  做法是刻意送一次過長的輸入，直接從端點的拒絕訊息裡讀出上限（`maximum context length
  is N tokens`）——一次請求就有確切數字，不必二分搜尋，也不依賴 token 估算的準確度
  （估算刻意往上取整，用它去搜出來的邊界會偏高，對上限而言方向是錯的）。端點若整批吃下
  就回報「至少 N tokens」，對查詢路徑而言已經足夠。
  **測得的值只有在連線設定沒變時才會套用**（比對 fingerprint），沒測過、測不出來、或設定
  改過都會退回設定值，行為與現在完全相同。**換 embedding 模型後請重新測試一次。**
  註：`embedding_token_budget` 仍然會影響試算表的切塊大小，調整它一樣需要重新索引；
  測得的視窗則只影響送出前的修剪，不動已存的 chunk。

### 修正

- **模型輸出的 JSON 只要有一處瑕疵，整批結果就被丟掉**：`rerank` 與 query rewrite 的
  解析先前直接 `json.loads()`，物件之間漏一個逗號、或字串裡有一個沒跳脫的引號，20 個
  候選的排序就全部作廢、退回原始 hybrid 順序。使用者看不到錯誤，只會覺得引用挑得比較
  差（2026-09 一週內三次）。現在嚴格解析失敗時會改走逐物件／逐行的容錯復原，並記錄
  `rerank_scores_salvaged` / `json_strings_salvaged`（含原始錯誤與救回筆數）。
  **格式正確的輸出完全不受影響**，不會走到容錯路徑。
  附帶一提，這三次**都不是**輸出被 `max_tokens` 截斷——截斷的例外訊息是
  `Unterminated string`，而這三次是 `Expecting ',' delimiter`，兩者的處理方式不同，
  對照表在 `docs/TROUBLESHOOTING.md` 第 5 則。
- **問題太長會完全問不到答案**：embedding 請求先前只依「則數」分批，對單則文字長度
  沒有任何上限。e5 對超過輸入視窗的內容是直接回 HTTP 400 而不是截斷，所以一個長問題
  會讓整個請求失敗、**使用者拿不到任何回答**（實際案例中一天內發生三次，其中兩次是
  query rewrite 失敗後把原始長問題直接送出）。現在送出前會先修剪到
  `[diagnostics] embedding_token_budget`（預設 512，即 e5 的視窗），並記錄
  `embedding_input_truncated`。索引路徑本來就由切塊器控制在同一個預算內，因此不受
  影響；若看到 `role=passage` 的修剪紀錄，代表切塊器有問題，不是調參問題。
  設定值只是沒測過時的退路——**同版的 O5a 會直接向端點測出真正的上限**（見「新增」），
  所以升級後按一次「測試 embedding 模型」比手動調這個值更準確。
- **模型回傳空內容時會以 `AttributeError` 崩掉**：reasoning 模型（如 gpt-oss-120b）
  在輸出額度全被 reasoning 用掉時會回 `"content": null`，程式直接對它呼叫 `.strip()`。
  rerank、query rewrite 與追問建議三條路徑因此降級，而且 log 裡只看得到症狀、看不到
  原因。現在改為丟出具名的 `EmptyChatContentError`，並在 WARNING 中帶上
  `finish_reason` 與 `completion_tokens` / `reasoning_tokens`——`finish_reason=length`
  代表 `[max_tokens]` 的上限對這個模型太緊，是可以調的。**呼叫端行為完全不變**，
  原本就會降級的仍然降級。
  另修正 `/settings` 的模型能力探測：它先前用 `str()` 包住內容，會把 `None` 變成字串
  `"None"`，讓一個什麼都沒回的模型探測成「有回應」——而那個結果會存進
  `llm_settings.diagnostics_json`，之後每一次呼叫的參數形狀都依它決定。
- **向量檢索在 split-worker 部署下會全數降級**：`app` 與 `worker` 兩個容器各自開啟
  `data/chroma`，而 Chroma 把 HNSW 索引放在行程記憶體裡，一個行程寫入之後，另一個
  行程手上的索引就過期了——帶篩選條件的查詢會全數失敗，`retrieve()` 靜靜降級成上限
  2000 筆的 SQLite 掃描，服務照常有答案但品質下降。**使用者看不到任何錯誤**。實際
  案例中一名使用者連續 7 次提問、一次都沒吃到向量檢索，橫跨兩天無人察覺。
  現在每次寫入向量都會遞增 `vector_index_state.write_seq`，其他行程在下一次讀取前
  會重開 Chroma client（實測確認：只重取 collection handle 或只重建 client 都**無效**，
  必須先清掉 Chroma 以路徑為 key 的 `System` 快取）。**直接升級即可，不需要重建索引，
  也不需要刪除任何資料**；欄位會在啟動時自動補上。舊版的緊急處置是重啟 `app` 容器，
  同樣不需要刪 `data/chroma`——細節見 `docs/TROUBLESHOOTING.md` 第 3 則。

### 變更

- **降級中的檢索現在看得出來**：`retrieve_completed` 一律帶 `mode=`
  （`chroma` 正常／`sqlite_fallback` 降級中／`preloaded_rows` 評測用），
  `retrieve_vector_failed` 加上 `consecutive_failures=` 並在連續 3 次後由 WARNING
  升級為 ERROR，可直接拿來設告警。先前兩種路徑的 log 事件名稱相同，唯一差別是正常
  路徑多一個 `mode=chroma` 欄位——「少一個欄位」無法用來告警，這正是上面那次降級
  兩天沒被發現的原因。管理頁上的顯示仍未完成，追蹤於 `docs/ROADMAP.md` `O3`。
- **測試改為預設並行執行**：新增 `pytest.ini`（`-n auto --maxprocesses=8`）與
  `pytest-xdist` 開發依賴，全套測試由單核約 132 秒降到約 30 秒，CI 同步受惠。
  測試內容與覆蓋率完全未動。除錯單一測試時用 `pytest -n0` 關掉並行。

### 效能

- **API 金鑰的解密不再每次重推導金鑰**：加密用的 Fernet 金鑰由 `NOTEBOOKLM_SECRET`
  經 200,000 次疊代的 PBKDF2 推導而來，原本每次呼叫都重算一次，而系統每次讀取 LLM
  設定會解密兩把金鑰（對話與 embedding），出現在對話、提問與匯入等路徑上。改為
  依 secret 快取後，這兩次解密由約 164 毫秒降到 0.06 毫秒（程序啟動後的第一次仍
  需推導一次）。**只有實際有填 API 金鑰的部署會感受到差異**——金鑰留空時原本就
  會直接略過解密。

## [0.8.0] - 2026-09-12

本版新增「回答回饋」功能，**直接升級即可，不需要任何人為動作**：資料表會在啟動時
自動建立，既有回答也能立刻評價。另含一項未經驗證資訊揭露的安全性修正。

### 新增

- **回答回饋（E3a）**：每則 AI 回答下方新增一列評價——**可以直接採用／方向對但不完整／
  不能用**——一次點擊即可送出。選了後兩者時會接著詢問原因（找不到資料、答錯或不完整、
  引用對不上、資料裡沒有卻硬答、明明有資料卻說找不到、太慢或格式問題、其他，可複選、
  可自填）；選「可以直接採用」則互動就結束，不會追問原因，先前勾選的原因也會一併清除。
  送出原因後面板收合並顯示「已記錄：<評價> · <原因>」，讓使用者看得到結果。同一則回答
  再次評價會更新原紀錄，不會產生第二筆。管理員新增「回饋」頁（`/admin/feedback`），
  可依評價、原因、notebook、日期篩選，顯示依評價與依原因的總計，並可就地展開被評價
  回答的全文。
  - **這些數字不是品質指標**：每則回饋來自不同的問題、時間與使用者期待，屬於不受控的
    樣本，不能用來證明參數調整有效；要驗證調整請用固定題集在「評測」頁比較。頁面上也
    直接寫了這句話。
  - **隱私**：回饋存在專屬資料表（`answer_feedback`），保護等級比照 `messages`；稽核
    只記錄「誰在何時給了什麼評價與原因」與自填文字的字數，**不記錄自填內容**。管理員
    開啟回饋頁本身也會寫入稽核。使用者送出前，畫面會註明回饋將提供給系統管理員。
  - 新增可調參數 `[feedback]`：`enabled`、`other_reason_max_chars`、`admin_page_limit`、
    `admin_page_limit_max`。關閉 `enabled` 後聊天畫面不再顯示回饋控制項，既有紀錄仍可查閱。
  - 升級不需任何動作：資料表會在啟動時自動建立，既有回答也能直接評價。

### 安全性

- **關閉 FastAPI 預設的 `/docs`、`/redoc`、`/openapi.json`**：這三個端點原本不需登入
  就能存取，schema 會列出全部路由（含所有 `/admin/*`、`/settings*`）與參數名稱；路由
  本身仍有權限檢查，沒有資料外洩，但對預期放在企業 SSO 後方的服務屬未經驗證的資訊
  揭露。Swagger UI／ReDoc 另從公開 CDN 載入資源，違反「不用 CDN」的規則。現在三者
  一律回 404。系統內沒有任何功能使用它們，升級不需任何動作。決策與重啟條件記錄在
  `docs/SECURITY.md`。

### 修正

- **「設定」頁的 embedding 維度不符警告不再叫管理員「先 Clear 再 Rebuild」**：Chroma
  在第一次寫入時鎖定集合維度，清除不會解鎖、重建也只重播 SQLite 已存的向量，照舊
  文案操作會得到一個仍拒絕新維度的索引。警告改為指向 `/admin/index` 的「更換 embedding
  維度」遷移流程（O0），並說明完成後再儲存設定、重新索引列出的來源。評測「調參指南」頁
  「不能直接套用」卡片同樣改寫：chunk／embedding 類變更需重新索引，維度變更走遷移流程。

## [0.7.1] - 2026-09-11

本版只有依賴更新，其中一項是安全性更新（pypdf），**直接升級即可，不必重新索引**。
重建 Docker image 會得到乾淨的相依環境；本機既有的 `.venv` 重跑 `./setup.sh`
會升級套件，但不會移除已不需要的 `authlib`——它不會被任何程式載入，留著無害，
要完全乾淨可改跑 `./setup.sh --force`。

### 依賴

- **安全性更新**：`pypdf` 6.15.0 → 6.16.2（#111），修正三個中度的阻斷服務類漏洞
  （GHSA-763m-79hh-57f2、GHSA-23w6-3w8w-8484、GHSA-jp53-mhqp-8xcg）。本專案只在
  pdfplumber 抽不出內容時才改用 pypdf，其中 XForm 那一項在這條退回路徑上踩得到；
  另外兩項目前踩不到。判定紀錄見 `docs/SECURITY.md`。只需重建 image 或重跑
  `./setup.sh`，不必重新索引。
- `cryptography` 50.0.0 → 50.0.1（#112）
- `uvicorn` 0.52.3 → 0.52.4（#102）
- 移除未使用的 `authlib`。OIDC ID token 驗證（I1b）自始只直接 import `joserfc`
  （`joserfc` 本就獨立 pin 在 `requirements.txt`），`authlib` 在 `app/`、`tests/`
  皆無任何 import，已安裝套件也無一宣告依賴它；Dependabot #114（authlib 1.7.2 →
  1.8.0）因此作廢。`docs/AUTHENTICATION.md` 的描述同步改為 joserfc。

## [0.7.0] - 2026-09-08

本版全部是修正，沒有新功能，但**必須重新索引全部來源**才會生效——詳見文末的
升級注意事項。起因是客戶上傳某個 PDF 後 embedding 端點回 HTTP 400，追下去發現
整條 ingest pipeline 只用字元數當上限，從來沒有一處用 token 數把關。

### 新增

- **`tests/inspect_file_tokens.py`：單一檔案的 embedding token 離線檢查。**
  對指定檔案跑與 ingest worker 完全相同的 `extract_sections` + `chunk_sections`，
  再用模型自己的 tokenizer 數真實 token。不連網、不碰 DB、不碰向量庫，
  可以直接指著客戶的檔案跑，用來回答「這個檔案上傳後會不會因為 chunk 過長而失敗」；
  任何 chunk 超限時 exit code 為 1。既有的 `tests/inspect_e5_chunk_tokens.py`
  掃的是資料庫裡「已索引」的 chunk，剛好看不到最需要診斷的情況——被端點拒絕而
  失敗的來源一筆 chunk 都不會留下。用法見 `docs/DEVELOPMENT.md` 的驗證章節。

### 修正

- **表格抽取不再輸出成排的空白分隔線**：`_render_pdf_table` 過去對「空儲存格」
  照樣輸出一根 `|`，所以 pdfplumber 抽出的稀疏合併表頭會變成一整片
  `| | | | | |`。這不是版面問題——對 embedding 模型來說每根管線是兩個 token
  （`▁` 加 `|`），而且不帶任何資訊。實測一份 FDA 藥品仿單 PDF，其中一個 773 字的
  chunk 就是這樣吃掉 **533 個 e5 token**，超過模型 512 的輸入上限；vLLM 對超長
  輸入是直接回 HTTP 400 而不是截斷，於是整批 64 筆 embedding 連同整份來源索引
  一起失敗。現在連續空欄會壓成一個（保留「這裡有空欄」的訊號，去掉重複），
  同一份仿單最大 chunk 從 533 降到 370 token，超限數從 1 降到 0。
  PPTX 表格共用同一個函式，一併涵蓋。
  **DOCX 另外修掉自己的一個問題**：python-docx 的 `row.cells` 是「每個網格欄
  一筆」，水平合併的儲存格會依跨欄數重複回傳，所以合併表頭原本會被重複嵌入
  三、四次。改以底層 `<w:tc>` 元素的識別判斷，兩個「碰巧內容相同」的獨立儲存格
  不會被誤判成合併。
- **token 估算改為逐字元類別計價**：`estimate_embedding_tokens` 原本只用整個
  chunk 的語言挑一個比例（中文 1 token/字、其餘 4 字/token），所以上面那面管線牆
  被當成英文散文計價，估出 **193** 而實際是 **533**——這就是為什麼
  `chunk_over_token_budget` 警告從頭到尾沒亮，維運端在來源頁上看不到任何徵兆。
  現在依字元類別計價：一般單字便宜、全大寫與料號接近 1 token/字元、
  CJK 約 0.75、數字與符號約 1，另加「非單字開頭前的空白自成一個 token」。
  以那份仿單的 766 個 chunk 實測：**漏報 0、誤報約 1%**（原本最多低估 2.8 倍）。
  參數在 `[diagnostics].tokens_per_*`，刻意偏保守——誤報只是多看一眼，漏報是整份
  索引失敗。`governance.estimate_tokens` 用的 `cjk_chars_per_token` /
  `latin_chars_per_token` 維持原樣：它只拿得到字元數、看不到文字，本來就無法分類。
- **試算表不再產生無上限的 chunk**：兩個地方會把單一儲存格原封不動送去 embedding，
  兩個都修掉了。
  `_qa_sections` 過去不論答案多長都是「一列一個 chunk」——設計文件從一開始就寫了
  「答案過長時應切分，每個子 chunk 重複原問題」，但實作沒有做。一則 1500 字的政策
  答覆實測 **1167 tokens**，是 512 上限的兩倍多。現在會切成
  `sheet "FAQ" row 12 part 2/3`，每一段都重複 preamble 與問題，所以每一段都還能被
  它回答的那個問題檢索到。以繁體中文實測，答案超過約 **660 字**就會觸發切分——
  把法規條文、整份 SOP 或整串往來信件貼進答案欄時很容易達到。
  `_split_wide_row` 的打包迴圈只在「已經開了一組」時才會收尾，所以一個比整個預算
  還大的儲存格會落在空的組裡、被原樣送出——寬列切分器看起來有在運作，實際上完全
  沒處理到它。實測一格 1600 字 = **1150 tokens**。現在會就地切分並在每一段重複
  `欄位名 = `，讓尾段仍然說得出自己來自哪個欄位。第 0 欄同理：它會被重複進每一個
  part，所以過長的第 0 欄會讓所有 part 一起超標——改為降級成普通欄位一起切，
  而不是截斷（丟掉它會是靜默的，而那一欄通常是紀錄的名稱）。
  兩者共用新的 `_split_text_to_budget`，走的是與 `chunk_sections` 相同的
  句子 → 軟標點 → 硬切階梯，但以估算 token 計量而非字元數，因為試算表路徑
  本來就不經過字元式的 chunker。切分不會丟資料，測試會斷言各段能還原原文。
- **`[spreadsheet].embed_token_budget` 預設 400 → 500**：400 是對著舊估算器訂的，
  估算器改成逐字元類別後變保守許多，400 個估算 token 只換到約 360 個真 token，
  導致本來不需要切分的列也被切開。上限是量出來的不是猜的：把散文、中英混排、
  料號金額、CSV 編碼誤判的亂碼、貼進儲存格的 ASCII 表格與標點牆都跑過，
  在試算表這條路徑上估算值從未低於真值的 **1.04 倍**，因此上限為 512 ÷ 1.04 ≈ 534，
  500 留下約 33 tokens 餘裕（最壞情況真實長度 479）。
  這個 1.04 只適用於這條路徑——前言與 `欄位名 = ` 標籤永遠會稀釋掉病態內容；
  在字元式 chunker 那邊，同樣的內容量到 0.98 倍。別把數字搬到另一條路徑用。
- **LLM／embedding 的 HTTP 錯誤現在會保留供應商的說明**：`_post_json_with_retry`
  過去只把 httpx 的訊息往上拋，內容到「`Client error '400 Bad Request' for url ...`」
  就結束，真正說明原因的 response body 從來沒被讀過。實務後果是：某個檔案上傳後
  索引失敗，來源列上只看得到那句 400，而 vLLM 給的
  「This model's maximum context length is 512 tokens…」只存在於 embedding
  container 自己的 log，維運者必須登入該主機才知道發生什麼事。
  現在非重試性的 4xx 與重試耗盡的 5xx 都會把 response body 併進例外訊息，
  因此同時出現在 `logs/app.log`（新的 `llm_http_error` 記錄行，含 status／url／
  attempts／detail）與失敗來源的 `sources.error`（UI 直接看得到）。
  內文長度由新增的 `[llm_retry].error_body_chars` 限制，避免會回吐請求內容的
  供應商把整份文件寫進 log；設為 `0` 可完全關閉。
  例外的**型別**刻意維持 `httpx.HTTPStatusError`，因為
  `llm_usage_events.error_class` 記的就是它，改成子類別會讓既有遙測用語漂移。
  串流聊天（`chat_completion_stream`）與 `/settings` 的串流探測同樣涵蓋：
  串流回應在檢查狀態碼時身上沒有 body（`.text` 會丟 `ResponseNotRead`），
  而 httpx 會在 `client.stream(...)` 區塊結束時關閉回應，所以錯誤內文必須在
  該區塊「內」讀取——挪到外層 `except` 就只剩空字串。
  串流那條 400／422 的 `stream_options` 退回機制不受影響，仍會先重試一次。
  `llm_usage_events.metadata_json` 刻意**不**收錄錯誤內文，維持 `governance.py`
  要求的精簡；內文只落在 `logs/app.log` 與 `sources.error`。
- **分塊超限警告的文案更正**：原本寫「超出的尾端會被靜默截斷而檢索不到」，
  但那只描述了一半——vLLM 這類端點是直接拒絕整批請求、導致索引失敗，不是截斷。
  客戶看到的正是後者，而畫面上的說明卻指向前者。改為兩種行為都說明。

### 升級注意事項

- **必須重新索引全部來源。** 本版改變了 PDF／PPTX／DOCX 的表格文字形狀，
  以及 XLSX／CSV 的分塊切法。既有的 chunk 是舊形狀，不重新索引就享受不到修正，
  原本會導致索引失敗的檔案也仍然是失敗狀態。從 `/admin/index` 的 Rebuild 執行。
- **`[spreadsheet].embed_token_budget` 預設從 400 改為 500。** 若你的
  `config.toml` 或 `NOTEBOOKLM_SPREADSHEET_EMBED_TOKEN_BUDGET` 有明確指定
  400，它會繼續沿用舊值——那個值是對著舊估算器訂的，建議一併移除或改成 500。
- **`[diagnostics]` 新增四個 `tokens_per_*` 參數。** 這是該節唯一一組
  「不只影響顯示」的診斷參數：它們同時是試算表分塊的預算依據，改動會改變
  XLSX／CSV 的 chunk 形狀並需要重新索引。
- **`[llm_retry]` 新增 `error_body_chars`（預設 400）。** 供應商的 HTTP 錯誤
  內文現在會寫進 `logs/app.log` 與 `sources.error`。若你的端點會在錯誤回應中
  回吐請求內容，且你不希望文件文字進入 log，設為 `0` 可完全關閉。
- **仍然沒有硬性的 token 防線。** 本版讓所有已知路徑都有界，但那是靠量測而非
  保證：embedding 呼叫前沒有任何一處量測真實 token。若又遇到索引失敗，先用
  `python -m tests.inspect_file_tokens <檔案>` 確認是不是同一類問題。
  背景記在 `docs/QUALITY.md` 的 Q0-5。

## [0.6.0] - 2026-08-30

### 新增

- **U17 topic-focused source comparison**：來源比較重新提供選填的「比較主題」。
  留白時維持原本的摘要比較；輸入主題時，對每份已授權來源依序執行既有 hybrid
  retrieval，再以取得的 chunks 整理「共同點」、「差異」與「待釐清」。Topic mode 限 2–3 份來源，
  超過上限會在任何 retrieval 前拒絕；無結果或低於既有信心門檻的來源會明確標示
  為沒有足夠主題證據，不回退到可能無關的 summary，也不允許模型自行補推論。
  無主題的摘要比較限制為 2–10 份來源，超過上限會在生成前顯示錯誤；這是輸入量與
  報告複雜度的操作護欄，不保證任意模型的 context window 都足夠。
  兩種模式共用中性比較提示詞：按面向並列來源說法，不把不同專案／版本或缺少證據
  直接判成矛盾；待釐清事項須指出依據及需要確認的條件。這不是全文差異或文件效力
  的自動判定，模型輸出仍需人工確認；既有已儲存筆記不改寫，重新生成才會套用。
- **回答串流的部分串流能力（預設關閉）**：新增
  `[runtime].answer_stream_gate_chars`。串流回答原本會把整段生成緩衝完才一次
  顯示，因為要先分類 `[[RAG_ABSTAIN]]` 結構標記；設成正整數後改為「前 N 個
  字元緩衝並分類，通過才逐步輸出」，並永遠扣住任何可能長成標記的結尾片段
  （providers 會把標記拆在兩個 chunk 之間）。若分類在已顯示文字之後才判定
  拒答，伺服器會送出 `discard` SSE 事件讓前端立即清空。
  **預設為 `0`（維持原本的全緩衝）**，因為那是最強的防幻覺保證，且效益完全
  取決於上游是否真的逐步送：實測 Azure OpenAI 的 243 個 chunk 中，第一個在
  串流全長的 90% 才抵達（中位間隔 0ms），開啟閘門只快 0.2 秒卻要放棄保證。
  啟用前請先用新增的 `python -m tests.probe_provider_stream` 量測上游行為，
  方法與 120 這個建議值的推導記在 `docs/DEVELOPMENT.md`。持久化、引用與
  `metadata.outcome` 一律仍以完整文字分類，不受此設定影響。

### 修正

- **Docker worker 健康檢查誤報**：worker 原本繼承 image 的 HTTP `/healthz`
  probe，但自身沒有 HTTP server，會被誤標 `unhealthy`。Compose 現在使用專用的
  `python -m app.worker_health`，要求 worker event loop 在期限內回傳固定 TCP
  訊息；只接受 TCP 連線並不算通過。Listener 僅綁定容器內 `127.0.0.1`，不發布
  port、不存取 DB／LLM；queue loop 結束或失敗時一併關閉。App 的 Compose probe
  也對齊 Dockerfile 的 `/healthz`。這是 liveness，不是 ingest 成功或依賴可用的保證。
- **來源比較的來源辨識**：結果加入由程式產生的來源編號／檔名對照與證據狀態，
  可看出每份來源使用摘要、取得幾段主題證據，或未取得足夠證據；對照隨筆記與
  匯出保留。提示詞要求每項共同點、差異與待釐清事項標明來源，部分共同點需明示
  適用哪些文件，避免「兩份報告」與裸 `[1]` 引用造成混淆。證據狀態不是模型完整
  涵蓋各來源的保證；既有結果需重新生成。
- **來源比較的驗證錯誤未顯示**：有主題且超過 3 份來源時，後端雖已拒絕，HTMX
  原先會略過 HTTP 400 的訊息。比較視窗現在會顯示紅色錯誤提示（包含無主題超過
  10 份來源的驗證錯誤），保留選擇與主題
  供修正後重試；HTTP 400 與其他頁面的錯誤處理不變。
- **聊天模型診斷未進入 runtime request builder**：`diagnostics_json` 原本只供設定頁
  顯示，`load_llm_settings()` 沒有載入內容，因此已實測的 sampling／token-limit 能力
  在正式呼叫永遠不可見。Runtime 現在會解析診斷，但只接受與目前 non-secret 設定
  fingerprint 相符的結果；換 endpoint、model 或任一 connection 設定後，舊結果會
  安全失效並要求重新測試。
- **維度遷移永遠被擋住**：`/admin/index` 的遷移閘門比對 embedding 診斷的
  `status != "ok"`，但探測寫入的值是 `"succeeded"`——`"ok"` 這個字串在整個
  codebase 裡只存在於那一行比較。因此無論在「設定」頁測試成功幾次，紅色的
  「尚無法遷移」都不會消失，**整個 O0 維度遷移流程從 UI 無法觸發**。狀態值
  改由 `llm.DIAGNOSTIC_STATUS_SUCCEEDED` 共用，兩端不會再漂移。
  相關測試原本自己偽造 `{"status": "ok"}` 餵給讀取端，等於把錯誤假設抄進
  測試；已改用真值，並新增一個串起「探測 → 存檔 → 閘門」的契約測試。
- **重新索引後來源狀態不更新**（兩個獨立成因）：
  1. `enqueue_source()` 只寫 `ingest_jobs`，沒有改 `sources.status`。而來源列
     只在狀態為 `uploaded`/`processing` 時才帶 HTMX 輪詢屬性，所以重新索引後
     那一列以 `indexed` 重繪且完全不輪詢。重新索引改為在同一個請求內把狀態
     設回 `uploaded` 並清除舊的錯誤訊息，與上傳路徑一致。
  2. 修好上面那點之後狀態會顯示「已上傳」，卻仍然不會變成「處理中」——因為
     `extract_sections()` 是同步 CPU 密集工作卻直接跑在 event loop 上，開著
     inline worker（預設）時**整個 app 在抽取期間停止回應**，實測一份 881
     sections 的 PDF 凍住 32 秒，而那正好覆蓋 processing 狀態的整個存在期間。
     抽取改用 `asyncio.to_thread`。修正後同一份 PDF 抽取的 34 秒內，伺服器
     正常服務了 7 次狀態輪詢。副作用：該期間請求延遲從約 4ms 升到約 200ms
     （GIL 競爭）；正式環境仍建議用獨立的 `python -m app.worker`。
- **設定頁測試後跳回頁首、且還原未儲存的設定**：測試鈕原本是 `formaction`
  整頁送出，重繪時用資料庫的值填回表單——捲動位置與剛剛拿去測試的輸入值
  兩者都會消失。改為 HTMX 局部更新，只換回診斷卡片；表單完全不動，兩個問題
  一併消失，測試結果的提示也改為顯示在卡片內而非頁首。無 JS 時仍可整頁運作。
- **Image understanding 診斷誤報 failed**：舊 probe 的圖片只有 2×2，且只接受回覆中
  含字面 `red`；endpoint 已接受 image request、回傳有效 JSON 時仍可能被誤判失敗。
  改用 64×64 內建紅色 PNG 與 `red|green|blue` 限定輸出；request/endpoint 失敗維持
  `failed`，已接受但語意不足改標「無法判定」，只有 exact match 才是 `succeeded`。
- **領域設定頁的「啟用」核取方塊破版**：`.setting-check` 只在 `.rename-form`
  底下有樣式，領域提示頁的三處用法沒被涵蓋，掉回基礎 `label` 的 grid 直排——
  核取方塊被撐成整欄寬（實測 654px）、看起來置中，說明文字被擠到第二列，且整
  條寬度都是點擊熱區。改為建立**全域** `.setting-check` 基礎樣式，這個 class
  以後在任何頁面都不會再是無樣式狀態。

### 效能

- **Async LLM routes 不再於 event loop 直接執行 SQLite（PERF-2）**：starter
  questions、briefing、compare、chat／streaming chat、follow-ups、meeting minutes、
  artifacts 與 summary translation 的 bounded SQLite 階段改由
  `asyncio.to_thread` 執行。每個同步 helper 都在 worker thread 內自行開關連線，
  並把相關查詢合併成單一階段，避免 lock wait 或慢磁碟讓同一 worker 的所有 request
  一起停住。新增 route-level 測試，以延遲真實連線邊界確認 event loop 仍可持續排程。
- **CSV ingestion 改為串流解析（P1-5）**：不再以 `read_bytes → decode → splitlines`
  同時保留多份整檔內容；改由 64 KiB 樣本判斷 encoding／delimiter，再以 incremental
  decoder `TextIOWrapper(newline="")` 將 physical lines 送入 `csv.reader`。即使超過
  列數上限仍驗證到 EOF，後段才出現的 Big5 會觸發 bounded re-detection 與串流重讀；
  quoted field 的內嵌換行也不再被 `splitlines()` 刪除。20 MB parser cap 仍保留以限制
  總工作量與單一巨型 record。

### 安全性

- **管理員建立帳號失敗不再洩漏 SQLite 例外（SEC-7）**：頁面只顯示 i18n 通用錯誤，
  完整例外與 traceback 保留在 server log，避免把 constraint／schema 細節帶入 HTML。
- **登出 cookie 屬性與登入發行對齊（SEC-8）**：session cookie 的發行與刪除共用
  `Path=/`、`HttpOnly`、`SameSite=Lax`，並依 HTTP／HTTPS request scheme 一致設定
  `Secure`。舊版 Starlette 的 deletion 已預設 `Path=/`，因此這是避免未來設定漂移的
  契約硬化，未宣稱已重現既有瀏覽器的登出失敗。

### 變更

- **LLM-5 semantic intent 與 reasoning effort**：11 個功能呼叫點不再各自寫死
  temperature，改以 `deterministic`、`precise`、`balanced`、`exploratory`、
  `creative` 表達任務語意。支援 sampling 的 Gemma／OpenAI-compatible endpoint 仍收到
  完全相同的 0.0／0.2／0.3／0.4／0.6；拒絕 temperature 的模型則只會收到設定頁
  實測成功的 `reasoning_effort`，不以 model 名稱猜測能力。設定頁新增自動、Provider
  預設與固定值 policy；自動模式探測 `low|medium`，固定模式再探測所選值，且未實測
  通過前不能儲存。探測失敗、不確定或過期時不送 effort，維持既有 request 行為。
- **領域提示與回答政策頁改版**：兩個「啟用」開關改用新的 `.switch-field`
  整列式 toggle（左標題＋說明、右開關、整列可點）。筆記本層級設定收進一張卡片、
  儲存列改放在卡片框線內，不再停在頁面中段看起來像「儲存全部」；提示清單成為
  卡外的獨立區塊。每張提示卡以**該筆術語**為標題（原本每張都叫「編輯領域提示」），
  刪除鍵移到卡片右上、與右下的儲存鍵分開。
- **區塊標題層級修正**：全域 `h2` 是 12px uppercase 的 overline 樣式，中文沒有
  uppercase 效果，實際比底下 13px 的欄位標籤還小。領域設定頁改走 `.section-head`
  （18px），並在 `docs/UI.md` §3.2 記下這個 CJK 陷阱。
- **`.empty-state` 補上樣式**：先前模板已在用這個 class，但 CSS 從未定義它。
  現定為區塊層級空狀態，與整頁層級的 `.empty` 分成兩級（`docs/UI.md` §3.9）。

### 升級注意事項

- 本版維持 POC／Pre-release 定位。升級前先停止共用資料的 app／worker，備份完整
  `data/` 與部署設定，保留原本的 `NOTEBOOKLM_SECRET`；不要以刪除資料或更換 secret
  的方式升級。Docker 重新 build 後先啟動 app，待健康檢查通過再啟動 worker
  （既有 Compose 已設定此相依順序）。
- 從 `0.5.0` 升級時，啟動程序會自動補上 `llm_settings.reasoning_effort_mode`
  與 `reasoning_effort` 欄位，不需手動執行 SQL，也不需因本次進版清除或重建向量。
  若要回復舊版，停止 app／worker，再搭配升級前的資料備份與相同 secret 還原；
  不保證舊版可直接使用新版本已寫入的資料。
- 升級後請在 `/settings` 重新執行 **Test chat model**，更新與目前連線及 policy
  相符的能力診斷；固定 reasoning effort 值必須先探測成功才能儲存。變更 embedding
  model／維度仍應走既有遷移流程，與本次版本升級分開處理。
- U17 比較結果與來源對照需重新生成才會套用；既有筆記不改寫。有主題限 2–3 份，
  無主題限 2–10 份；這不是全文 diff，也不是文件版本效力或內容正確性的自動認定。
- 部分回答串流仍預設關閉（`answer_stream_gate_chars = 0`）；不要只因升級就啟用。
  ChromaDB `1.5.9` 的四項既有 advisory 仍未有已發布修補版；目前 embedded-only
  使用路徑的風險判定及重新評估條件見 [`docs/SECURITY.md`](docs/SECURITY.md)，
  不代表依賴已無漏洞。
- Docker 升級應重建 image 並使用更新後的 Compose，讓 worker 套用專用 liveness
  probe。`[jobs].health_port` 預設 `0`（不啟用）；Compose 僅在 worker 設為 `8001`。
  自訂部署需使 worker 與 probe 的 port/config 一致；共用 host network 的多個
  worker 需用不同 port。`health_timeout_s` 預設 3 秒，應小於 Docker probe 的
  5 秒 timeout。一般本機與 inline worker 行為不變。詳見
  [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md#worker-mode)。

## [0.5.0] - 2026-08-24

### 新增

- **E2 Notebook domain hints / answer policy**：notebook owner 可維護有界的
  terms、synonyms、definitions、query expansions、answer notes 與 answer policy。
  Hints 只在 query time 參與 rewrite，不需 re-index 或額外 LLM call；answer policy
  約束回答方式，但不能取代來源證據。Eval Workbench 可用 baseline／hints／policy／combined
  模式執行同一題集，凍結 domain snapshot，並選擇 answer/citation judging。

### 安全性

- **E2 prompt／export 邊界**：sanitized export 只含 domain 摘要，full internal
  export 使用 CSRF-protected POST explicit confirmation，並延續 admin 與
  high-sensitivity audit 邊界。Domain mutations 使用 64 KiB request 上限、序列化
  revision 寫入及 case-insensitive unique term index；frozen snapshot 採 exact-version、
  bounded canonical validation。Answer policy／notes 保持在 user role，provider stream
  先完成 bounded classification，確保結構化 abstain marker 不會部分外洩。

- **登入速率限制（SEC-4）**：本機帳密登入新增 SQLite 共用的帳號失敗桶與短租約
  password-verification slots；預設帳號 15 分鐘 5 次、整個部署同時最多 4 個
  PBKDF2，且同帳號一次只驗證一個。達門檻或容量忙碌時回通用 HTTP 429；bucket id
  以 `NOTEBOOKLM_SECRET` 做 HMAC，不保存原始帳號或 `X-Forwarded-For`。未採用可被
  任意帳號流量填滿的全域 cooldown，避免登入保護本身成為全站 DoS。
- **中文 prompt-injection 訊號（SEC-5）**：`local.rules.v2` 增加繁中／簡中
  ignore、reveal、bypass 規則與正反例測試；維持 warn-only，不把 heuristic
  誤當成阻擋式安全邊界。
- **縮小登入使用者 context（SEC-6）**：`current_user()` 改成欄位白名單，
  `password_hash` 不再隨使用者資料進入 template/session request context。

### 修正

- **CJK-aware token 估算（LLM-4）**：provider 未提供完整 usage 時，改依 Han、kana、
  Hangul 與非 CJK 字元分別套用既有 diagnostics 比例；包含 chat、embedding、
  diagnostics 與 streaming 路徑，不再用固定 `chars/4` 系統性低估中文。只要
  prompt/completion 任一欄需估算，整列即保守標記 `is_estimated=1`；可由
  prompt/completion 與 total 相減得到的欄位則仍視為 provider 精確值。
- **檢索評測啟動條件**：`tests.eval_retrieval` 不再錯誤要求 API key 與 chat model；
  現在只要求 embedding model。Blank key 的本機 embedding service 可直接執行，
  未設定 chat model 時則量測 production 的 single-query／hybrid fallback。
- **Embedding-only ingestion readiness**：upload gate 不再錯誤要求 chat model；只要
  embedding model 已設定即可上傳／索引，per-source summary 在沒有 chat model 時維持
  best-effort skip。Chat、回答與其他生成式功能仍需 chat model。

### 維護

- **HTTP error i18n（MNT-1）**：`app/main.py`、`app/admin.py`、`app/evals.py` 與
  `app/settings.py` 的使用者可見 `HTTPException.detail` 移入 catalog，並加 AST
  測試防止重新硬編碼。Embedding endpoint 連線錯誤也不再把原始 exception 回顯給管理員。
- **發版前文件稽核**：重新對照 HTTP routes、SQLite schema、config、security、
  retrieval、Eval Workbench 與 E2 行為，修正 README、操作／架構文件、backlog、
  白皮書與封存設計紀錄中的過時或不完整敘述。

### 升級注意事項

- 啟動時會以既有 idempotent migration 自動建立 `login_rate_limits`、
  `login_verification_leases`、`notebook_domain_config`、`notebook_domain_hints`，並補上
  Eval run 的 domain snapshot／mode 欄位；不需手動 migration，也不需重新索引。
- Domain hints 與 answer policy 預設停用，升級後不會自行改變既有 notebook 的檢索或回答；
  owner 明確設定並啟用後才生效。限制值可由 `[domain_policy]` 調整。
- 本機登入 rate limiting 預設啟用：同帳號預設 15 分鐘最多 5 次失敗，PBKDF2 預設全部署
  最多 4 個並行 verification lease；可由 `[auth].login_*` 調整。
- 為防止結構化 abstain marker 部分外洩，SSE 仍即時傳送 retrieval／generation 狀態，
  但 provider answer 會完成 bounded buffering／classification 後才以單一 final event 顯示。

## [0.4.0] - 2026-08-23

### 新增

- **自動偵測聊天模型接受哪些請求參數（LLM-2）**：`build_chat_request` 先前**無條件**送出
  `temperature`，沒有任何 provider 或 model 判斷。GPT-5 世代的推理模型只在 reasoning
  effort 為 `none` 時才接受 sampling 參數，否則整個請求 400——而本專案**所有** LLM 呼叫
  都經過這個函式，所以那不是降級，是 chat／查詢改寫／rerank／簡報／評測**同時全掛**。

  業界沒有標準的能力查詢方式（`GET /v1/models` 不回傳能力，OpenAI 官方 SDK 的
  openai-python#3073 至今仍 open），唯二做法是硬編碼 model 名稱前綴（每次出新版就壞）
  或送出去看錯誤。「系統設定」→「測試聊天模型」現在會**實測一次並記住**：送一個帶
  `temperature` + `max_tokens` 的最小請求，若被拒且錯誤訊息指名了參數，再試
  `max_completion_tokens` 的形狀。之後每個請求依這個結果組裝。

  刻意只在「provider 明確指名參數」時才判定為不支援——逾時或 500 完全不代表能力如何，
  從那些推論會讓一次偶發失敗永久拿掉一個其實支援的參數。設定頁會顯示偵測到的請求形狀，
  且**不用紅色的「失敗」呈現**：不吃 temperature 的模型不是壞了，只是形狀不同。

- **LLM 回應長度上限（LLM-3）**：先前完全不送 `max_tokens`，在借來的共用推論端點上，
  一次失控的長輸出會長時間佔住 GPU。新增 `[max_tokens]` 設定群組，依 `call_type` 給不同
  上限（診斷探針 128、查詢改寫 512、答題 2048、長文產出 3072…）。GPT-5 系列把欄位改名為
  `max_completion_tokens`，用哪一個同樣由上述偵測決定。

  上限是**截斷限制而非長度目標**，且對回 JSON 的呼叫特別危險——呼叫端有 try/except
  優雅降級，截斷會表現為「檢索莫名變差但日誌乾淨」而不是錯誤，所以那幾類的上限抓得寬。
  預設值以繁中約 1 字 1 token 估算；有實際流量後應改用 `llm_usage_events` 的
  p95 × 1.5 取代，方法寫在 `docs/DEVELOPMENT.md`。

### 變更

- **設定鍵改名，舊名稱仍可用**：`max_source_bytes` → `extract_max_file_bytes`，
  並新增 `upload_max_file_bytes`。原本兩個名字讀起來像同義詞，實際上是管線中不同階段的
  兩種保護（上傳時／抽取時），新名稱以階段當前綴，看名字就知道誰先誰後。
  舊的 `max_source_bytes`（`config.toml` 與 `NOTEBOOKLM_RUNTIME_MAX_SOURCE_BYTES`）
  仍會被讀取，只是啟動時會記一筆 deprecation 警告，**既有部署不需要改設定**。

  中介層不再讀取 multipart body；上傳路由改為透過 `verify_multipart_csrf` 從自己解析出的
  表單驗證 token（header 與表單欄位都接受），`request.form()` 會溢寫到磁碟而非常駐記憶體。
  由於這把檢查責任移到了路由上，另加一道**啟動時檢查**：任何宣告 `UploadFile` 卻沒有
  掛上該相依的路由會讓程式直接啟動失敗——否則漏掉就是靜默不設防。

### 修正

- **「不支援的參數」錯誤現在看得懂（LLM-1）**：HTTP 400 先前一律歸類為
  「請檢查設定」的通用訊息。這是唯一一種管理員真的能處理的 4xx，而且症狀是全站 LLM
  功能同時失效，看起來像整體當機而不是一個欄位不被接受。現在會回一則明確訊息，
  指引到設定頁重新測試連線。

### 安全性

- **預設帳號不再是常設密碼（SEC-1）**：`init_db()` 在網頁程式與 worker 的**每次啟動**都會執行，
  而它過去無條件種入 `admin/admin123` 與 `user/user123`。這代表管理員照 `docs/SECURITY.md`
  的指示把示範帳號**刪掉**之後，下次重啟它們就會帶著原本的密碼回來——文件教的做法實際上無效。

  現在改為依環境決定：設有真實 `NOTEBOOKLM_SECRET` 的部署**只種入 `admin`**，而且該帳號
  **首次登入必須先變更密碼**才能使用任何其他頁面，等於把它從常設密碼降級為一次性的開通憑證；
  `user` 完全不種入，所以刪掉之後不會再回來。本機開發不受影響——新增
  `NOTEBOOKLM_SEED_DEMO_USERS` 可明確開關，未設定時沿用「是否使用不安全的開發用 secret」
  這個既有訊號，也就是登入頁決定要不要印出示範帳密的同一個判斷。

  **升級既有部署會有感**：下次啟動時，任何仍在使用初始密碼的帳號都會被標記為必須變更密碼
  （逐一驗證該帳號的密碼是否仍等於當初種入的值，改過的不受影響）。不會刪除任何帳號、不會遺失資料，
  但 `admin123` / `user123` 從此只能用來設定新密碼。建議升級後的第一次登入有人在場。

  檢查範圍刻意很窄：**只看這兩個帳號名**，而且只確認它們是否仍在使用系統發出去的初始密碼。
  你自己建立、密碼剛好也設成 `admin123` 的帳號不會被動到——這不是弱密碼稽核。
  **SSO 連結的帳號一律跳過**：`/account/password` 對外部身分是擋掉的，標記它等於鎖死沒有出口；
  這種情況改為記錄 `seeded_default_password_left_unflagged` 警告，由維運者關閉本機登入或以管理工具重設。

  強制變更的閘門放在 `require_login`，因此自動涵蓋所有需要登入的路由，包含管理後台；
  被鎖住的帳號只能到 `/account`、送出 `/account/password` 與登出，導覽列也一併隱藏，
  不會出現點了只會彈回來的連結。完成變更會寫入 `bootstrap_password_changed` 稽核事件。

- **上傳大小上限與記憶體上限（SEC-2）**：先前**完全沒有**任何上傳大小限制——只限制
  一次幾個檔（5 個），而 `max_source_bytes` 是**解析階段**才檢查，那時檔案早就寫進磁碟了，
  而且只涵蓋 `.xlsx` / `.pptx` / `.csv`，PDF 與 DOCX 根本不在範圍內。

  更嚴重的是 CSRF 中介層對 multipart 請求會呼叫 `await request.body()`，用正規表達式
  從原始 body 撈 token；而上傳表單是純 HTML form，不會帶 `X-CSRF-Token` header，
  所以**每一次上傳都必定把整包內容完整讀進記憶體**。一個正常登入的使用者傳幾個大檔
  就能把記憶體吃光，不需要任何漏洞。

  現在：新增 `[runtime].upload_max_file_bytes`（預設 50 MB）作為**每個檔案**在上傳當下的上限，
  涵蓋所有格式，且是邊寫入磁碟邊計數，超過就中止、刪掉半個檔案並回 413。整個請求另外以
  `upload_max_file_bytes × upload_batch_limit` 為界，直接從 `Content-Length` 判斷，
  **在讀取任何 body 之前**就拒絕。上傳區的格式提示也會直接寫出單檔上限，
  不用等挑完檔案才被拒絕。

  上傳時會取「一般上限」與「該格式的抽取上限」兩者中較嚴的一個。試算表與簡報是壓縮檔、
  CSV 會整份讀進記憶體，這三種格式本來就有較嚴的抽取上限；以前一個 30 MB 的試算表會
  **上傳成功、然後在 worker 裡失敗**，現在會在上傳當下就被擋下並說明原因。

- **Session 有時效，且改密碼會踢掉其他 session（SEC-3）**：先前 session token 用的是
  不帶時間的簽章器，payload 只有使用者 id。也就是說 **token 永遠不會過期**，複製出去
  就永久有效；而且改密碼、管理員重設密碼都**不會**讓既有的 session 失效。

  這同時是 `SEC-1` 的驗收缺口：`SEC-1` 讓初始密碼在「登入」這件事上失效，但**用初始密碼
  建立的 session 在強制變更密碼之後仍然可用**（已實測確認）。也就是說如果有人在管理員
  做強制變更之前就用 `admin123` 登入過，強制變更沒有把他踢出去。

  現在：token 改用帶時間戳的簽章器，並新增 `[auth].session_max_age_hours`
  （預設 12 小時）作為**絕對**壽命——從登入起算，**不因使用而延長**。滾動式延長會讓
  被偷走的 cookie 只要持續被使用就一直有效，那正是這項要防的情境。上限在
  token 層驗證而不只是 cookie 屬性，因為 cookie 的 `max_age` 只是對瀏覽器的建議，
  任何複製 token 值的東西都不受它約束。有效值會印在 `app_started` 日誌，
  設成天文數字不會無聲無息。

  撤銷則透過新的 `users.password_version`：token 帶著發放當下的版本號，每次請求比對。
  任何密碼變更都會 +1。自助變更會**重新發放**操作者自己的 cookie，所以「改密碼」是
  踢掉你**其他**裝置而不是把自己踢掉；管理員重設不重新發放，目標帳號在所有裝置都被登出
  （稽核事件記 `sessions_revoked`）。

### 效能

- **上傳不再卡住事件迴圈（P1-4）**：`upload_source` 原本是 `async def`，但內容全是同步
  阻塞 I/O（複製檔案、多次 SQLite 寫入、排入攝取佇列），沒有任何 await。也就是說上傳期間
  整個網頁程序服務不了其他請求。改為同步 `def`，交由 FastAPI 的 threadpool 執行；
  複製改為分塊串流，單一檔案也不會整份留在記憶體。

### 升級注意事項

本版有**兩個會改變既有部署行為的動作**，升級前請先讀完這一段。無破壞性的 schema 變更，
新欄位於啟動時自動套用（既有的 idempotent migration 機制）。

**升級當下會發生（每個環境都會）：**

- **所有使用者會被登出一次。** SEC-3 之前發出的 session token 不帶時間戳，簽章驗證會
  失敗，因此升級後每個人都要重新登入。這是刻意的——那些正是本次要淘汰的「永不過期」憑證。
- **仍在使用初始密碼的帳號會被要求變更密碼才能繼續使用。** 啟動時會逐一驗證
  `admin` / `user` 的密碼是否仍等於當初種入的值，是的話標記為必須變更。
  不刪除任何帳號、不遺失資料，但 `admin123` / `user123` 從此只能用來設定新密碼。
  **請安排升級後的第一次登入有人在鍵盤前**，否則沒有人能進管理後台。
  範圍很窄：只看這兩個帳號名，你自己建立的帳號不受影響；SSO 連結的帳號一律跳過。

**升級後建議做一次：**

- **到「系統設定」按一次「測試聊天模型」。** 本版新增的參數能力偵測只在這個動作時執行；
  沒跑過之前會沿用寬鬆預設（照送 `temperature`、用 `max_tokens`），對既有的
  OpenAI-compatible 端點行為完全不變，但跑過之後才會針對不接受 `temperature` 的模型
  自動調整。
- **確認上傳大小上限符合你的語料。** 本版開始在上傳當下就限制檔案大小：一般格式
  50 MB、試算表與簡報 20 MB（後者展開後可能大上百倍）。可用
  `[runtime].upload_max_file_bytes` / `extract_max_file_bytes` 調整。

**不需要立刻處理：**

- `max_source_bytes` 已更名為 `extract_max_file_bytes`。**舊鍵仍會被讀取**，
  只在啟動時記一筆 deprecation 警告，既有的 `config.toml` 與環境變數不必馬上改。

## [0.3.0] - 2026-08-22

### 新增

- **`scripts/reset_chroma_dimension.py`（break-glass 維度遷移工具）**：在 app 起不來、
  進不了 `/admin/index` 時，從應用程式外部完成維度遷移。預設 dry-run，只有同時指定
  `--apply` 與 `--services-stopped` 才會變更資料；執行前自動備份 SQLite + Chroma，重建
  collection，回填可安全沿用的目標維度 vectors，並把仍是舊維度的 indexed 來源標記為待
  Reindex。**一般情況請用 `/admin/index` 的遷移流程**（見下方 O0 修正）。Docker 與本機
  操作步驟見 `docs/DEVELOPMENT.md`。

- **O0 Phase B — `stale_embedding` 來源狀態與 startup sync 維度守衛**：新增
  `app/index_migration.py`，依照既有向量的維度把來源分類（可沿用／只因鎖定而失敗
  可復原／需重新 embed／不受影響）。維度不符的來源改為新狀態 `stale_embedding`，
  被所有 `status = 'indexed'` 查詢排除，因此 startup sync 不會把舊維度向量重新
  寫回去、把剛重設的 collection 又鎖回舊維度。狀態獨立於 `failed`，因為「檔案壞了」
  與「需要重新 embed」是兩回事，修法是「重新索引」而非重新上傳。
  `sync_from_sqlite()` 另加一層守衛：維度不符的分塊會被跳過而非寫入，並在回傳值
  多一個 `skipped_dimension` 計數與一筆 warning log。

- **O0 Phase C — `/admin/index` 維度遷移流程**：管理員可直接在索引頁完成 embedding
  維度遷移，不必停服務跑腳本。目標維度取自「設定」頁最近一次**成功**的 embedding
  測試而非手動輸入——這樣那個數字一定是 endpoint 真的回傳過的；頁面先顯示 dry-run
  預覽（可沿用／需重新索引／可復原各幾個、哪些檔名會被標記），要把目標維度打字回來
  才能送出。有攝取工作正在執行時直接拒絕（它們仍在用舊模型），遷移期間持有一把鎖，
  worker 的 `claim_next_job()` 會暫停認領，避免任何 upsert 落在 collection 刪除與
  重建之間、把新集合又鎖回舊維度。鎖逾時會被視為 stale 回收，死掉的程序不會卡住佇列。
  審計事件 `index_dimension_migrated` 記錄前後維度與各項數量。

### 修正

- **P0 修正完成 — `/admin/index` Clear 不再是維度遷移的死路（O0）**：原本 Clear 只執行
  `collection.delete(ids=...)`，即使 vector count 歸零，collection schema 仍鎖在舊維度；
  設定頁看不到任何 stored embedding 會誤判為未鎖定，直到新維度第一次 upsert 才以
  `Collection expecting embedding with dimension of X, got Y` 失敗，且反覆 Clear/Rebuild
  無法修復。現在有完整的遷移路徑：`reset_collection()` 真正換掉 collection 物件、
  `vector_index_state.generation` 讓其他 process 的快取 handle 失效、遷移期間持鎖暫停
  ingest 佇列、startup sync 拒絕寫入維度不符的分塊、維度不符的來源進入 `stale_embedding`
  等待重新索引。`scripts/reset_chroma_dimension.py` 保留為 break-glass（app 起不來時用）。
  涵蓋 inline worker 與 split worker 兩種部署形態的回歸測試。

- **`/admin/index` 不再把「清除／重建」當成更換 embedding 維度的方法**：原本空集合會顯示
  「尚未鎖定維度」，而清除的確認對話框承諾「之後執行重建即可恢復搜尋」——在維度變更的情境
  下兩者都是錯的，正好把管理員推進 P0 陷阱。現在維度統計、清除確認框、清除後訊息都會說明
  清除不解除維度鎖定，並新增「更換 embedding 維度」區塊指向上述 workaround。

- **簡報來源 `.pptx`（A6b Phase 1，只讀文字）**：投影片標題與內文、表格、
  備忘稿各自成為分段（`slide N` / `slide N table K` / `slide N notes`），引用可以指回
  特定投影片。群組起來的文字方塊會遞迴讀取——扁平走訪會讓整張投影片索引成空白。
  備忘稿不會和投影片內文混進同一個分塊（兩者語境不同）。只有圖片、圖表或 SmartArt
  的投影片會在診斷中明確標示未被索引，並說明需要 OCR 或影像理解能力，而不是靜默留白。
- **試算表來源 `.xlsx` / `.csv`（A6c MVP）**：問答（Q&A）表會被辨識——欄位名稱
  同義詞可在 `[spreadsheet]` 設定（支援 `客戶提問` / `回覆內容` 這類自家用語），
  無標題的兩欄表也會判為問答並標示「自動判斷」。其他形狀一律以有界的「一般
  資料列」切塊，**並在診斷中明說**語意搜尋可用、但精確篩選與加總不在支援範圍。
  每列問答一個分塊；資料列依估算 token 自動打包，過寬的單列會拆成數個部分、
  每部分重複識別欄位，避免被 embedding 靜默截斷。隱藏工作表預設略過，CSV 會
  偵測編碼（預期 Big5/CP950）與分隔符號，這些決定都會出現在攝取診斷裡。
- **攝取診斷（A6a）**：來源預覽抽屜新增「萃取診斷」，顯示 app 實際讀到多少字、
  分成幾段幾塊、用哪條萃取路徑，以及四種會影響後續判讀的警訊：幾乎沒讀到文字
  （掃描檔訊號）、PDF 退回逐頁純文字（引用只精確到頁）、分塊可能超過 embedding
  輸入上限（估算值）、有空白分段。失敗時會記錄是在哪個階段失敗（讀取／切塊／
  向量／寫入），且**失敗的來源現在也能打開抽屜查看診斷**——這是判斷「檔案沒有
  文字」還是「端點掛掉」的唯一線索。門檻可在 `[diagnostics]` 調整，只影響顯示，
  不需要重新索引。
- **產出置物架的類型徽章與篩選（U16 Phase 2）**：釘選的回答與各工具產出（來源比較、
  會議紀錄、學習指南、常見問答、時間軸、翻譯摘要）現在會記住自己的類型
  （`notes.kind`），在置物架上顯示徽章，並可依類型篩選（純前端，不發請求）。
  匯出的 Markdown 也會帶上類型。既有筆記會在啟動時分類一次：釘選回答精確判定，
  工具產出以當初的標題前綴 best-effort 回推，認不出來的維持一般筆記。
- **深色模式（U11）**：每位使用者可在 `/account` 選擇「跟隨系統 / 淺色 / 深色」，
  設定存在帳號上（`users.theme`），換裝置也會沿用。明確選淺色/深色時由伺服器渲染，
  沒有 JS 也能運作；「跟隨系統」則在首次繪製前依作業系統設定解析，不會閃白。
  實作為單一 token 覆寫層，淺色外觀完全不變。文件：`docs/UI.md` §1.1。

### 依賴

- 新增 `openpyxl`（A6c）、`python-pptx`（A6b，會連帶帶入 Pillow 與 XlsxWriter），
  並把原本是傳遞相依的 `charset-normalizer` 明確 pin 住（A6c 直接 import 它做編碼偵測）。

- **安全性更新**：`cryptography` 50.0.0（GHSA-g6cj-pr64-35w5，high — 漏洞在 PKCS#7
  EnvelopedData 解密，本專案只用 Fernet + PBKDF2HMAC，實際踩不到，仍升級）；
  `pypdf` 6.15.0（GHSA-fp3f-mc75-235c、GHSA-fwg2-594c-jp42，medium — **這兩個踩得到**，
  惡意 PDF 可耗盡記憶體/CPU）。已實測確認 `cryptography` 49 加密的 API key 在 50 下
  仍能正確解密，**既有部署不需要重新輸入 API key**。

- 例行更新：`fastapi` 0.141.1、`uvicorn` 0.52.3、`joserfc` 1.7.4、
  `charset-normalizer` 3.5.1。charset-normalizer 的升級順帶修好一個無聲的錯誤——
  3.4.9 會把 GBK 編碼的 CSV 判成 cp949（韓文）並回傳看似正常的亂碼，不會拋錯，
  那堆亂碼會被當成內容切塊並 embed。已補回歸測試。

### 變更

- 決策紀錄：`P2-1`（SQLite 向量複本）裁定維持現狀並寫下重啟條件；
  `Q1-1`（RRF）記為排序決策並列出重新校準的前置條件。
  詳見 `docs/PERFORMANCE.md`、`docs/QUALITY.md`。

### 升級注意事項

- 無破壞性變更，直接部署即可；新的 `vector_index_state` 資料表與其欄位於啟動時
  自動套用（既有的 idempotent migration 機制）。

- **要更換 embedding 模型的維度時，請改用 `/admin/index` 的「更換 embedding 維度」，
  不要用「清除／重建」。** 這是本版最重要的維運變更：Chroma 在第一次寫入時鎖定集合
  維度，清除只刪 records、不會解鎖，過去這條路會讓索引看似清空卻仍拒絕新維度，且
  反覆清除／重建無法修復（O0）。新流程會先要求在「設定」頁測試 embedding 模型成功，
  據此取得目標維度，顯示 dry-run 預覽後再執行。

- **既有加密的 API key 不受影響。** 本版把 `cryptography` 升到 50.0.0，已實測確認
  49.0.0 產生的 Fernet ciphertext 在 50.0.0 下仍能正確解密，**不需要重新輸入 API key**。

- 新增來源狀態 `stale_embedding`（介面顯示「需重新索引」），代表檔案沒問題、只是
  既有向量的維度不符。若你先前用 `scripts/reset_chroma_dimension.py` 做過遷移，那些
  來源會是 `failed`（腳本的既有行為，刻意不變），照樣執行「重新索引」即可。

- 建議升級後檢查 `/admin/index`：若「Chroma 缺少」不為 0，執行一次「重建索引」。

## [0.2.0] - 2026-07-25

### 新增

- **企業 SSO**（#70）：支援信任反向代理標頭（I1a）與 OIDC（I1b）兩種登入路徑，
  含 IP allowlist、角色對應、`/admin/auth` 管理頁。**預設關閉**，未啟用時登入行為不變。
  文件：`docs/AUTHENTICATION.md`、`docs/SSO_DEPLOYMENT.zh-TW.md`（維運指引）。
- **Eval Workbench E1e-2：答案品質與引用判斷**（#72）：以 LLM judge 評估答案品質與
  引用正確性，並可跨 run 比較。實作於 `app/evals.py`，測試 `tests/test_evals_judge.py`。
  規劃文件：`docs/archive/E1E2_ANSWER_JUDGING_PLAN.md`（#71）。
- 共享 Claude Code 開發設定（#63）：committed permissions、hooks、slash commands。

### 變更

- 新增數項可調參數至 `app/config.py` 與 `config.example.toml`；預設值維持既有行為
  （由 `tests/test_config.py` 保護）。
- 資料庫 schema 以既有 idempotent migration 新增欄位/資料表，向後相容；
  `docs/SCHEMA.md` 同步更新。
- 文件更新：`docs/ROADMAP.md`、`docs/SECURITY.md`、`docs/QUALITY.md`、
  `docs/SPREADSHEET_INGESTION.md`、`docs/UI.md`、`docs/ROUTES.md`、`README.md`。

### 依賴

- fastapi 0.138.0 → 0.139.2（#64、#69）
- uvicorn 0.49.0 → 0.51.0（#68）
- pypdf 6.13.3 → 6.14.2（#65）

### 升級注意事項

- 無破壞性變更，直接部署即可；schema migration 於啟動時自動套用。
- 若要啟用 SSO，請先讀 `docs/SSO_DEPLOYMENT.zh-TW.md` 的安全契約檢查表——
  信任標頭模式在沒有正確設定反向代理與 IP allowlist 時可被偽造。

## [0.1.0] - 2026-06-25

- 首次標記版本。導入 `VERSION` 檔與執行期版本識別（`app/version.py`），
  並加上樣式化的 404／500 錯誤頁（#62）。
  此版本之前的內容為 POC 初始開發，未逐項記錄。
