// i18n (Phase 1): client-side strings come from window.I18N (emitted by
// base.html from the app/i18n.py catalog). `tr()` falls back to the literal so
// a missing key degrades safely. Pass `vars` to fill `{name}` placeholders
// (all occurrences), matching the server-side t(**kwargs) contract.
function tr(key, fallback, vars) {
  let s = (window.I18N && window.I18N[key]) || fallback;
  if (vars) {
    for (const name in vars) s = s.split("{" + name + "}").join(String(vars[name]));
  }
  return s;
}

// Register the drag-and-drop component with Alpine. v3 sandboxes x-data
// expressions, so a bare `dropzone()` lookup against window does NOT resolve.
// Using Alpine.data() guarantees the factory is in scope.
document.addEventListener("alpine:init", () => {
  window.Alpine.data("dropzone", () => ({
    over: false,
    enter() { this.over = true; },
    leave() { this.over = false; },
    drop(event) {
      this.over = false;
      const dropped = event.dataTransfer && event.dataTransfer.files;
      if (!dropped || !dropped.length) return;
      const input = this.$refs.input;
      const max = parseInt(input.getAttribute("data-max-files") || "0", 10);
      // DataTransfer is the only cross-browser way to assign a FileList
      // synthesised from drag-and-drop into <input type=file>.
      const transfer = new DataTransfer();
      const cap = max > 0 ? Math.min(dropped.length, max) : dropped.length;
      for (let i = 0; i < cap; i += 1) transfer.items.add(dropped[i]);
      input.files = transfer.files;
      if (max > 0 && dropped.length > max) {
        window.alert(tr("upload_too_many", "一次最多上傳 {max} 個檔案，已保留前 {max} 個。", { max }));
      }
      input.dispatchEvent(new Event("change", { bubbles: true }));
    },
  }));
});

document.addEventListener("DOMContentLoaded", () => {
  bindAll(document);
  scrollToLatestMessage();
  initSourceScope();
});

document.body.addEventListener("htmx:configRequest", (event) => {
  const token = csrfToken();
  if (token) event.detail.headers["X-CSRF-Token"] = token;
});

document.addEventListener("htmx:beforeSwap", (event) => {
  const { xhr, target } = event.detail;
  // HTMX skips 4xx bodies by default. Only explicitly opted-in result panes
  // may display the server's HTML validation fragment; auth/CSRF errors and
  // other tools keep their existing handling. Preserve isError / HTTP 400.
  if (target && target.matches('[data-swap-validation-errors="400"]') &&
      xhr.status === 400 &&
      (xhr.getResponseHeader("Content-Type") || "").toLowerCase().startsWith("text/html")) {
    event.detail.shouldSwap = true;
  }
});

document.addEventListener("htmx:afterSwap", (event) => {
  bindAll(event.target);
  restoreSourceScopeState();
  // U1: after the ask partial swap, bring the new answer into view.
  if (event.target && event.target.id === "chat-messages") {
    scrollToLatestMessage();
  }
});

function bindAll(root) {
  localizeTimes(root);
  bindLocalMidnightFields(root);
  bindConfirms(root);
  bindWorkspacePaneSwitcher(root);
  bindStreamingAskForms(root);
  bindStreamingToolForms(root);
  bindLoadingForms(root);
  bindFileLabels(root);
  bindProviderNotes();
  renderMarkdown(root);
  bindSuggestionFill(root);
  bindAskFormThinkingBubble(root);
  bindChatInput(root);
  bindCopyButtons(root);
}

// ---- Timestamps in the viewer's timezone (U18) ------------------------------
// The server renders UTC (`local_time()` in app/main.py). Text is always derived
// from the `datetime` attribute, never from the current text, so running this
// again on the same element cannot shift it twice.

const LOCAL_TIME_FORMATS = {
  datetime: (p) => `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`,
  date: (p) => `${p.year}-${p.month}-${p.day}`,
  time: (p) => `${p.hour}:${p.minute}:${p.second}`,
  minute: (p) => `${p.month}-${p.day} ${p.hour}:${p.minute}`,
};

function localizeTimes(root) {
  root.querySelectorAll("time[data-local-time]").forEach((el) => {
    const date = new Date(el.getAttribute("datetime"));
    const format = LOCAL_TIME_FORMATS[el.dataset.localTime];
    if (format && !Number.isNaN(date.getTime())) {
      const pad = (n) => String(n).padStart(2, "0");
      const parts = {
        year: date.getFullYear(),
        month: pad(date.getMonth() + 1),
        day: pad(date.getDate()),
        hour: pad(date.getHours()),
        minute: pad(date.getMinutes()),
        second: pad(date.getSeconds()),
      };
      const offset = -date.getTimezoneOffset();
      const zone = `UTC${offset < 0 ? "-" : "+"}${pad(Math.floor(Math.abs(offset) / 60))}:${pad(Math.abs(offset) % 60)}`;
      el.textContent = format(parts);
      el.title = `${LOCAL_TIME_FORMATS.datetime(parts)} (${zone})`;
    }
    el.dataset.localized = "1";
  });
}

// A date filter over localized stamps has to start at the viewer's midnight.
// The hidden field carries that instant next to the date the viewer picked.
function bindLocalMidnightFields(root) {
  bindOnce(root, "input[data-local-midnight-of]", "midnight", (hidden) => {
    hidden.form.addEventListener("submit", () => {
      const picked = hidden.form.elements[hidden.dataset.localMidnightOf].value;
      hidden.value = picked ? new Date(`${picked}T00:00:00`).toISOString() : "";
    });
  });
}

// ---- Mobile workspace pane switcher (U10) --------------------------------

function bindWorkspacePaneSwitcher(root) {
  bindOnce(root, "[data-workspace-switcher]", "workspacepane", (switcher) => {
    const workspace = document.querySelector("[data-workspace-mobile-tabs]");
    if (!workspace) return;

    const buttons = Array.from(switcher.querySelectorAll("[data-workspace-tab]"));
    if (!buttons.length) return;

    const paneNames = buttons.map((button) => button.dataset.workspaceTab).filter(Boolean);
    const setActive = (pane) => {
      const nextPane = paneNames.includes(pane) ? pane : "chat";
      workspace.dataset.activePane = nextPane;
      workspace.classList.add("is-mobile-tabs-ready");
      buttons.forEach((button) => {
        const active = button.dataset.workspaceTab === nextPane;
        button.classList.toggle("is-active", active);
        button.setAttribute("aria-selected", active ? "true" : "false");
        button.tabIndex = active ? 0 : -1;
      });
    };

    buttons.forEach((button) => {
      button.addEventListener("click", () => setActive(button.dataset.workspaceTab));
    });

    switcher.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      const current = buttons.findIndex((button) => button.classList.contains("is-active"));
      const offset = event.key === "ArrowRight" ? 1 : -1;
      const next = buttons[(Math.max(current, 0) + offset + buttons.length) % buttons.length];
      next.focus();
      setActive(next.dataset.workspaceTab);
    });

    setActive(workspace.dataset.activePane || "chat");
  });
}

// ---- Streaming Studio tools (T1a step 2) ---------------------------------
// A windowed minutes run is several sequential chat calls, so the tool modal
// shows per-portion progress instead of a spinner that says nothing for minutes
// at a time. HTMX stays on the form as the fallback for browsers that cannot
// stream: the plain POST route returns the same fragment, just without progress.
//
// Exactly one of the two may send. `preventDefault()` on the submit event does
// not stop HTMX -- it has its own submit listener on the form and issues its
// request regardless -- so when streaming is available HTMX's request is
// cancelled at `htmx:confirm`. Without that, one click ran the tool twice (two
// LLM runs, the slower one's fragment overwriting the other's).
function canStreamTools() {
  return Boolean(window.fetch && window.ReadableStream);
}

function bindStreamingToolForms(root) {
  bindOnce(root, "form.tool-panel-form[data-stream-url]", "toolstream", (form) => {
    form.addEventListener("htmx:confirm", (event) => {
      // Only the form's own request; buttons inside it keep their HTMX.
      if (event.target === form && canStreamTools()) event.preventDefault();
    });
    form.addEventListener("submit", async (event) => {
      if (!canStreamTools()) return;  // HTMX handles it
      event.preventDefault();

      const result = document.getElementById("tool-result");
      const loading = document.getElementById("tool-loading");
      const button = form.querySelector("button[type='submit']");
      if (!result) return;

      const setProgress = (text) => {
        if (loading) {
          loading.textContent = text;
          loading.classList.add("is-active");
        }
      };
      const done = () => {
        if (loading) {
          loading.classList.remove("is-active");
          loading.textContent = tr("tool_generating", "產生中…");
        }
        if (button) button.disabled = false;
      };

      if (button) button.disabled = true;
      result.innerHTML = "";
      setProgress(tr("tool_generating", "產生中…"));

      try {
        const headers = { "Accept": "text/event-stream" };
        const token = csrfToken();
        if (token) headers["X-CSRF-Token"] = token;
        const response = await fetch(form.dataset.streamUrl, {
          method: "POST",
          // urlencoded, not multipart: the server only accepts multipart on
          // routes that take files (docs/SECURITY.md).
          body: new URLSearchParams(new FormData(form)),
          headers,
        });
        if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
        await consumeEventStream(response.body, (eventName, data) => {
          if (eventName === "progress") {
            setProgress(formatToolProgress(data));
          } else if (eventName === "done") {
            result.innerHTML = data.html || "";
            // The fragment carries its own hx-* controls (「仍然整理」, 存成筆記);
            // HTMX only wires up what it swapped in itself, so process it here.
            if (window.htmx) window.htmx.process(result);
            bindAll(result);
          } else if (eventName === "error") {
            result.innerHTML = "";
            const message = document.createElement("p");
            message.className = "compare-error";
            message.textContent = data.text || tr("error_generic", "發生錯誤");
            result.appendChild(message);
          }
        });
      } catch (error) {
        console.error("[notebook] tool stream failed", error);
        const message = document.createElement("p");
        message.className = "compare-error";
        message.textContent = tr("error_generic", "發生錯誤");
        result.innerHTML = "";
        result.appendChild(message);
      } finally {
        done();
      }
    });
  });
}

// `done` counts portions finished, so it reaches `total` on the merge step --
// which is the one the user waits on longest and the one worth naming.
function formatToolProgress(data) {
  const total = Number(data.total) || 1;
  const finished = Number(data.done) || 0;
  if (total > 1 && finished >= total) {
    return tr("minutes_progress_merging", "正在合併 {total} 段的整理結果…", { total });
  }
  return tr("minutes_progress", "正在整理第 {done} / {total} 段{span}…", {
    done: finished + 1,
    total,
    span: data.span ? `（${data.span}）` : "",
  });
}

// ---- Streaming chat submit (U2) ------------------------------------------

function bindStreamingAskForms(root) {
  bindOnce(root, "form.ask-form[data-stream-url]", "stream", (form) => {
    form.addEventListener("submit", async (event) => {
      if (!window.fetch || !window.ReadableStream) return;
      event.preventDefault();
      const textarea = form.querySelector("textarea[name='question']");
      const question = (textarea && textarea.value || "").trim();
      if (!question) return;

      const messages = document.getElementById("chat-messages");
      if (!messages) return;
      const stream = createStreamingMessage(messages, question);
      const button = form.querySelector("button[type='submit']");
      const resetForm = () => {
        form.classList.remove("is-submitting");
        if (button && button.dataset.originalText !== undefined) {
          button.textContent = button.dataset.originalText;
          button.classList.remove("icon-only-loading");
          button.removeAttribute("aria-label");
          button.disabled = false;
          delete button.dataset.originalText;
        }
        if (textarea) {
          textarea.value = "";
          textarea.style.height = "auto";
          textarea.focus();
        }
      };

      try {
        const headers = { "Accept": "text/event-stream" };
        const token = csrfToken();
        if (token) headers["X-CSRF-Token"] = token;
        const response = await fetch(form.dataset.streamUrl, {
          method: "POST",
          // urlencoded, not multipart: the server only accepts multipart on
          // routes that take files (docs/SECURITY.md).
          body: new URLSearchParams(new FormData(form)),
          headers,
        });
        if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
        await consumeEventStream(response.body, (eventName, data) => {
          if (eventName === "init") {
            const hidden = document.getElementById("conversation-id-field");
            if (hidden && data.conversation_id) hidden.value = data.conversation_id;
            if (data.url) window.history.pushState({}, "", data.url);
          } else if (eventName === "status") {
            stream.status.textContent = data.text || tr("processing", "處理中…");
          } else if (eventName === "chunk") {
            stream.status.textContent = tr("generating", "正在生成回答…");
            stream.answer += data.text || "";
            stream.body.textContent = stream.answer;
            stream.body.scrollIntoView({ behavior: "smooth", block: "end" });
          } else if (eventName === "discard") {
            // The server classified an abstention after streaming had started.
            // Drop what we drew; the refusal arrives as the next chunk.
            stream.answer = "";
            stream.body.textContent = "";
          } else if (eventName === "error") {
            stream.status.textContent = data.text || tr("answer_failed", "回答生成失敗。");
          } else if (eventName === "done") {
            replaceMessagesHtml(data.html);
            if (data.url) window.history.pushState({}, "", data.url);
          }
        });
      } catch (error) {
        console.error("[notebook] stream failed", error);
        stream.status.textContent = tr("answer_failed_retry", "回答生成失敗，請稍後再試。");
      } finally {
        resetForm();
      }
    });
  });
}

function csrfToken() {
  const meta = document.querySelector("meta[name='csrf-token']");
  return meta ? meta.getAttribute("content") || "" : "";
}

function createStreamingMessage(messages, question) {
  const empty = messages.querySelector(".chat-empty");
  if (empty) empty.remove();

  const user = document.createElement("article");
  user.className = "message user";
  user.innerHTML = "<div class=\"message-head\"><div class=\"role\">" + tr("role_you", "你") + "</div></div>";
  const userBody = document.createElement("p");
  userBody.className = "message-body";
  userBody.textContent = question;
  user.appendChild(userBody);

  const assistant = document.createElement("article");
  assistant.className = "message assistant streaming-message";
  assistant.innerHTML =
    "<div class=\"message-head\"><div class=\"role\">" + tr("role_assistant", "助理") + "</div></div>" +
    "<p class=\"stream-status muted small\">" + tr("retrieving", "正在檢索來源…") + "</p>";
  const body = document.createElement("div");
  body.className = "message-body markdown-body streaming-body";
  assistant.appendChild(body);

  messages.appendChild(user);
  messages.appendChild(assistant);
  assistant.scrollIntoView({ behavior: "smooth", block: "start" });
  return {
    body,
    status: assistant.querySelector(".stream-status"),
    answer: "",
  };
}

async function consumeEventStream(body, onEvent) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const events = buffer.split("\n\n");
    buffer = events.pop() || "";
    events.forEach((raw) => dispatchSseEvent(raw, onEvent));
  }
  if (buffer.trim()) dispatchSseEvent(buffer, onEvent);
}

function dispatchSseEvent(raw, onEvent) {
  let eventName = "message";
  const dataLines = [];
  raw.split(/\r?\n/).forEach((line) => {
    if (line.startsWith("event:")) eventName = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  });
  if (!dataLines.length) return;
  try {
    onEvent(eventName, JSON.parse(dataLines.join("\n")));
  } catch (error) {
    console.error("[notebook] bad stream event", error);
  }
}

function replaceMessagesHtml(html) {
  const current = document.getElementById("chat-messages");
  if (!current) return;
  const template = document.createElement("template");
  template.innerHTML = html.trim();
  const next = template.content.firstElementChild;
  if (!next) return;
  current.replaceWith(next);
  if (window.htmx) window.htmx.process(next);
  bindAll(next);
  restoreSourceScopeState();
  scrollToLatestMessage();
}

// ---- Copy assistant answer (U7) -------------------------------------------
// Copies the raw Markdown (stored by renderMarkdown before it rewrites the
// DOM) so the paste target gets clean source text, not rendered HTML.
function bindCopyButtons(root) {
  bindOnce(root, "[data-copy-message]", "copy", (button) => {
    button.addEventListener("click", async () => {
      const message = button.closest(".message");
      const body = message && message.querySelector(".message-body");
      if (!body) return;
      const text = body.dataset.rawMarkdown || body.innerText || "";
      try {
        await navigator.clipboard.writeText(text);
        const original = button.textContent;
        button.textContent = tr("copied", "✓ 已複製");
        setTimeout(() => { button.textContent = original; }, 1500);
      } catch (e) {
        console.error("[notebook] copy failed", e);
      }
    });
  });
}

// ---- Chat input: Enter-to-send, Shift+Enter newline, IME-safe, auto-grow --
// Standard chatbot input behaviour. CRITICAL for CJK: Enter that confirms an
// IME candidate must NOT submit — guarded via composition tracking +
// isComposing/keyCode 229. Submit goes through requestSubmit() so the existing
// submit handlers (source_ids injection, loading lock, thinking bubble) all run.
function bindChatInput(root) {
  const MAX_GROW_PX = 200; // ~8 lines, then the textarea scrolls internally
  bindOnce(root, "textarea#question-input", "chatinput", (textarea) => {
    const form = textarea.closest("form.ask-form");
    if (!form) return;

    let composing = false;
    textarea.addEventListener("compositionstart", () => { composing = true; });
    textarea.addEventListener("compositionend", () => { composing = false; });

    textarea.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      // Mid-IME-composition Enter only confirms the candidate — never submit.
      if (composing || event.isComposing || event.keyCode === 229) return;
      // Shift+Enter keeps the default newline.
      if (event.shiftKey) return;
      event.preventDefault();
      if (!textarea.value.trim()) return; // ignore blank / whitespace-only
      if (typeof form.requestSubmit === "function") form.requestSubmit();
      else form.submit();
    });

    // Grow with content up to MAX_GROW_PX, then overflow scrolls (see CSS).
    const autogrow = () => {
      textarea.style.height = "auto";
      textarea.style.height = Math.min(textarea.scrollHeight, MAX_GROW_PX) + "px";
    };
    textarea.addEventListener("input", autogrow);
    autogrow();

    // U1: the ask form posts via HTMX (no page reload), so undo the
    // data-loading-form submit lock ourselves and reset the box for the
    // next question once the messages pane has been swapped in.
    form.addEventListener("htmx:afterRequest", (event) => {
      if (event.detail.elt !== form) return;
      const button = form.querySelector("button[type='submit']");
      if (button) {
        button.disabled = false;
        if (button.dataset.originalText) button.textContent = button.dataset.originalText;
      }
      form.classList.remove("is-submitting");
      if (event.detail.successful) {
        textarea.value = "";
        autogrow();
      }
      textarea.focus();
    });
  });
}

// Optimistic "thinking" placeholder inside the chat pane. The ask form does
// a full POST -> redirect; without something visible during the 5-30s LLM
// call the user can't tell the request was received. We insert an echo of
// their question + a typing-dots bubble that vanishes when the redirect
// completes and the page re-renders with the real assistant reply.
function bindAskFormThinkingBubble(root) {
  bindOnce(root, "form.ask-form", "askThinking", (form) => {
    form.addEventListener("submit", (event) => {
      if (form.dataset.streamUrl) return;
      const messages = document.querySelector(".messages");
      const textarea = form.querySelector("textarea[name='question']");
      const question = (textarea && textarea.value || "").trim();
      if (!messages || !question) return;
      const wrap = document.createElement("div");
      wrap.className = "chat-thinking";
      const q = document.createElement("div");
      q.className = "thinking-question";
      q.textContent = question;
      const bubble = document.createElement("div");
      bubble.className = "thinking-bubble";
      const thinkingLabel = tr("thinking", "思考中");
      bubble.innerHTML =
        "<span>" + thinkingLabel + "</span>" +
        "<span class=\"thinking-dots\"><span></span><span></span><span></span></span>";
      wrap.appendChild(q);
      wrap.appendChild(bubble);
      messages.appendChild(wrap);
      wrap.scrollIntoView({ behavior: "smooth", block: "end" });
    });
  });
}

// Idempotent binder: runs `setup(el)` once per element matching `selector`,
// using a data-* flag to remember which elements have been processed.
// Lets us safely re-bind after every HTMX swap without double-binding.
function bindOnce(root, selector, marker, setup) {
  const flag = `${marker}Bound`;
  root.querySelectorAll(`${selector}:not([data-${marker}-bound])`).forEach((el) => {
    el.dataset[flag] = "1";
    setup(el);
  });
}

// ---- Confirm dialogs ------------------------------------------------------

function bindConfirms(root) {
  bindOnce(root, "[data-confirm]", "confirm", (el) => {
    const confirm = (event) => {
      const message = el.getAttribute("data-confirm");
      if (message && !window.confirm(message)) event.preventDefault();
    };
    if (el.matches("form")) {
      el.addEventListener("submit", confirm);
    } else {
      el.addEventListener("click", confirm);
    }
  });
}

// ---- Submit-button loading state -----------------------------------------

function bindLoadingForms(root) {
  bindOnce(root, "form[data-loading-form]", "loading", (form) => {
    form.addEventListener("submit", (event) => {
      // CRITICAL: do NOT call .disabled = true on input/textarea/select inside
      // the submit handler — disabled controls are excluded from form
      // serialization, which means the browser would POST an empty body and
      // the server would silently clear every column. We learned this the
      // hard way with /settings wiping itself on save.
      // Visual lock comes from the .is-submitting class; the submit button is
      // disabled here to prevent double-submission.
      const button = event.submitter && event.submitter.matches("button[type='submit']")
        ? event.submitter
        : form.querySelector("button[type='submit']");
      if (button) {
        button.dataset.originalText = button.textContent;
        if (button.getAttribute("data-loading-icon-only") === "true") {
          button.setAttribute("aria-label", button.getAttribute("data-loading-text") || button.dataset.originalText || "Working...");
          button.classList.add("icon-only-loading");
          button.textContent = "";
        } else {
          button.textContent = button.getAttribute("data-loading-text") || "Working...";
        }
        button.classList.add("is-loading-submit");
        button.disabled = true;
      }
      form.classList.add("is-submitting");
    });
    form.addEventListener("htmx:afterRequest", () => {
      const button = form.querySelector("button[type='submit'].is-loading-submit");
      if (button && button.dataset.originalText !== undefined) {
        button.textContent = button.dataset.originalText;
        button.classList.remove("icon-only-loading");
        button.classList.remove("is-loading-submit");
        button.removeAttribute("aria-label");
        button.disabled = false;
        delete button.dataset.originalText;
      }
      form.classList.remove("is-submitting");
    });
  });
}

// ---- File-input labels ----------------------------------------------------

function bindFileLabels(root) {
  bindOnce(root, "input[type='file'][data-file-label]", "file", (input) => {
    const label = document.querySelector(input.getAttribute("data-file-label"));
    const summary = document.querySelector(input.getAttribute("data-file-summary"));
    const max = parseInt(input.getAttribute("data-max-files") || "0", 10);
    input.addEventListener("change", () => {
      if (max > 0 && input.files.length > max) {
        window.alert(tr("upload_too_many", "一次最多上傳 {max} 個檔案，已保留前 {max} 個。", { max }));
        const transfer = new DataTransfer();
        for (let i = 0; i < max; i += 1) transfer.items.add(input.files[i]);
        input.files = transfer.files;
      }
      if (!label) return;
      const count = input.files.length;
      if (!count) label.textContent = tr("upload_hint", "拖曳最多 {max} 個檔案到此，或點擊選擇", { max: max || 5 });
      else if (count === 1) label.textContent = input.files[0].name;
      else label.textContent = tr("upload_selected", "已選擇 {count} 個檔案", { count });
      if (summary) renderFileSummary(summary, input.files, max);
    });
  });
}

function renderFileSummary(summary, files, max) {
  if (!files.length) {
    summary.innerHTML = "";
    return;
  }
  const total = [...files].reduce((sum, file) => sum + file.size, 0);
  const list = [...files].map((file) =>
    `<li><span>${escapeHtml(file.name)}</span><span>${formatBytes(file.size)}</span></li>`
  ).join("");
  const summaryText = tr(
    "upload_summary",
    "{count} / {max} 個檔案 · {size} · 送出後會排入索引",
    { count: files.length, max: max || files.length, size: formatBytes(total) },
  );
  summary.innerHTML = `<p>${escapeHtml(summaryText)}</p><ul>${list}</ul>`;
}

function formatBytes(size) {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "\"": "&quot;",
    "'": "&#39;",
  }[ch]));
}

// ---- Source scope: checkbox-per-item in the left panel + localStorage ----
// Selection is stored as the SET OF EXCLUDED source IDs so newly indexed
// sources default to checked without any explicit save.

function getNotebookId() {
  const form = document.querySelector("form.ask-form");
  if (!form) return null;
  const m = (form.getAttribute("action") || "").match(/\/notebooks\/(\d+)\//);
  return m ? m[1] : null;
}

function getScopeExcluded(notebookId) {
  try {
    const raw = localStorage.getItem(`scope-excluded-${notebookId}`);
    return new Set(JSON.parse(raw || "[]").map(String));
  } catch { return new Set(); }
}

function saveScopeExcluded(notebookId, excluded) {
  localStorage.setItem(`scope-excluded-${notebookId}`, JSON.stringify([...excluded]));
}

function restoreSourceScopeState() {
  const notebookId = getNotebookId();
  if (!notebookId) return;
  const excluded = getScopeExcluded(notebookId);
  document.querySelectorAll(".source-scope-toggle").forEach((cb) => {
    if (excluded.has(String(cb.dataset.sourceId))) cb.checked = false;
  });
}

function initSourceScope() {
  const notebookId = getNotebookId();
  if (!notebookId) return;

  restoreSourceScopeState();

  // Checkbox toggles — event-delegated so newly-swapped items are covered.
  document.addEventListener("change", (e) => {
    const cb = e.target.closest(".source-scope-toggle");
    if (!cb) return;
    const excluded = getScopeExcluded(notebookId);
    if (cb.checked) excluded.delete(String(cb.dataset.sourceId));
    else excluded.add(String(cb.dataset.sourceId));
    saveScopeExcluded(notebookId, excluded);
  });

  // All / None buttons in the Sources pane header.
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-scope-action]");
    if (!btn) return;
    const selectAll = btn.dataset.scopeAction === "select-all";
    const checkboxes = [...document.querySelectorAll(".source-scope-toggle")];
    checkboxes.forEach((cb) => { cb.checked = selectAll; });
    saveScopeExcluded(
      notebookId,
      selectAll ? new Set() : new Set(checkboxes.map((cb) => String(cb.dataset.sourceId))),
    );
  });

  // Inject source_ids hidden inputs into the ask form just before submit so
  // the server receives only the checked sources. Capture phase runs before
  // data-loading-form's submit lock and the streaming handler.
  const askForm = document.querySelector("form.ask-form");
  if (!askForm) return;
  const scopeError = askForm.querySelector("[data-scope-error]");
  const hideScopeError = () => { if (scopeError) scopeError.hidden = true; };
  document.addEventListener("change", (e) => {
    if (e.target.closest(".source-scope-toggle")) hideScopeError();
  });
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-scope-action='select-all']")) hideScopeError();
  });
  askForm.addEventListener("submit", (event) => {
    askForm.querySelectorAll("input[name='source_ids'][type='hidden'], input[name='source_scope']").forEach((el) => el.remove());
    const toggles = [...document.querySelectorAll(".source-scope-toggle")];
    // No indexed sources yet: send no scope and let the server resolve the
    // notebook (it answers with the ordinary abstain).
    if (!toggles.length) return;
    const checked = toggles.filter((cb) => cb.checked);
    // "None" is an explicit choice. The server would refuse it too (and never
    // widen it to the whole notebook); stopping here just saves a round trip
    // and keeps the question in the box.
    if (!checked.length) {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (scopeError) {
        scopeError.textContent = tr("scope_none_selected", "請先在「來源」勾選至少一個來源，再送出問題。");
        scopeError.hidden = false;
      }
      return;
    }
    hideScopeError();
    const marker = document.createElement("input");
    marker.type = "hidden";
    marker.name = "source_scope";
    marker.value = "selected";
    askForm.appendChild(marker);
    checked.forEach((cb) => {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = "source_ids";
      input.value = cb.dataset.sourceId;
      askForm.appendChild(input);
    });
  }, true);
}

// ---- Settings provider note ----------------------------------------------

function bindProviderNotes() {
  const notes = {
    openai_compatible: tr("provider_hint_openai", "請填入相容 /v1 的 base URL；模型欄位填模型名稱。"),
    azure_openai: tr("provider_hint_azure", "請填入 Azure 資源端點；模型欄位填部署（deployment）名稱。"),
  };
  // Chat and embedding each have their own provider select, scoped via
  // data-provider-scope. Each drives its own hint and Azure-only field
  // visibility independently.
  document.querySelectorAll("[data-provider-select]").forEach((provider) => {
    if (provider.dataset.providerBound) return;
    provider.dataset.providerBound = "1";
    const scope = provider.dataset.providerScope || "";
    const note = document.querySelector(`[data-provider-note][data-provider-scope="${scope}"]`);
    const azureFields = document.querySelectorAll(`[data-azure-field][data-provider-scope="${scope}"]`);
    const update = () => {
      if (note) note.textContent = notes[provider.value] || notes.openai_compatible;
      const isAzure = provider.value === "azure_openai";
      azureFields.forEach((field) => { field.hidden = !isAzure; });
    };
    provider.addEventListener("change", update);
    update();
  });
}

// ---- Markdown rendering + inline citation links --------------------------
//
// Almost everything rendered here is LLM output, and the LLM reads uploaded
// documents that someone outside the deployment may have written. DOMPurify's
// defaults stop script execution, not what an injected instruction can do with
// plain HTML: an <img src> fetches the moment it is inserted (zero-click
// exfiltration of whatever the answer was told to put in the URL), a <form>
// posts off-site, <style> or style= restyles the whole page, and data-*
// attributes would be picked up by bindAll() and HTMX's data-hx-* aliases.
// So the policy below is "no fetch, no form, no styling, no behaviour" for
// rendered Markdown. Markdown images become a link the reader has to click.
// docs/SECURITY.md -> "Rendering LLM output" records why each entry exists.
const MARKDOWN_FORBID_TAGS = [
  "img", "picture", "source", "video", "audio", "track",
  "form", "button", "textarea", "select", "option",
  "style", "iframe", "frame", "frameset", "object", "embed",
  "svg", "math", "link", "meta", "base",
];
const MARKDOWN_FORBID_ATTR = ["style", "srcset", "action", "formaction", "background", "poster", "ping"];
const MARKDOWN_PURIFY_CONFIG = {
  FORBID_TAGS: MARKDOWN_FORBID_TAGS,
  FORBID_ATTR: MARKDOWN_FORBID_ATTR,
  ALLOW_DATA_ATTR: false,
};
const MARKDOWN_LINK_PROTOCOLS = ["http:", "https:", "mailto:"];
let markdownRendererConfigured = false;

function resolveMarkdownUrl(href) {
  try {
    return new URL(href, window.location.href);
  } catch (e) {
    return null;
  }
}

// marked v12 renderer signature: (href, title, text). `text` (the alt) arrives
// already HTML-escaped; `href` arrives raw and is escaped here.
function renderMarkdownImageAsLink(href, title, text) {
  const label = text || escapeHtml(tr("markdown_image_untitled", "未命名"));
  const url = resolveMarkdownUrl(href || "");
  if (!url || !/^https?:$/.test(url.protocol)) {
    return `<span class="md-image-link">${tr("markdown_image", "圖片：{label}", { label })}</span>`;
  }
  const linkText = url.origin === window.location.origin
    ? tr("markdown_image", "圖片：{label}", { label })
    : tr("markdown_image_host", "圖片：{label}（{host}）", { label, host: escapeHtml(url.host) });
  return `<a class="md-image-link" href="${escapeHtml(url.href)}">${linkText}</a>`;
}

function hardenSanitizedMarkdownNode(node) {
  if (node.tagName === "A" && node.hasAttribute("href")) {
    const url = resolveMarkdownUrl(node.getAttribute("href"));
    if (!url || !MARKDOWN_LINK_PROTOCOLS.includes(url.protocol)) {
      node.removeAttribute("href");
      return;
    }
    if (/^https?:$/.test(url.protocol) && url.origin !== window.location.origin) {
      node.setAttribute("target", "_blank");
      node.setAttribute("rel", "noopener noreferrer nofollow");
    }
  } else if (node.tagName === "INPUT") {
    // GFM task lists render as <input type=checkbox disabled>; nothing else may
    // survive, and the checkbox stays inert.
    if ((node.getAttribute("type") || "").toLowerCase() !== "checkbox") {
      node.remove();
      return;
    }
    ["name", "value", "form", "formaction"].forEach((attr) => node.removeAttribute(attr));
    node.setAttribute("disabled", "");
  }
}

// Registered once: marked.use() stacks renderers and DOMPurify hooks are global
// (this is the app's only DOMPurify.sanitize call site).
function configureMarkdownRenderer() {
  if (markdownRendererConfigured) return;
  markdownRendererConfigured = true;
  marked.setOptions({ breaks: true, gfm: true });
  marked.use({ renderer: { image: renderMarkdownImageAsLink } });
  DOMPurify.addHook("afterSanitizeAttributes", hardenSanitizedMarkdownNode);
}

function renderMarkdown(root) {
  if (typeof window.marked === "undefined" || typeof window.DOMPurify === "undefined") {
    console.warn("[notebook] marked or DOMPurify missing; skipping Markdown render");
    return;
  }
  configureMarkdownRenderer();
  root.querySelectorAll("[data-markdown]:not([data-markdown-rendered])").forEach((node) => {
    node.dataset.markdownRendered = "1";
    // Second layer behind ALLOW_DATA_ATTR: false. Markdown that arrives through
    // an HTMX swap is rendered in htmx:afterSwap, and HTMX then initialises the
    // settled content -- so a surviving data-hx-post would fire, CSRF header
    // included. hx-disable makes HTMX skip this whole subtree.
    node.setAttribute("hx-disable", "");
    const raw = node.textContent || "";
    node.dataset.rawMarkdown = raw; // kept for the copy button (U7)
    let html = "";
    try {
      html = DOMPurify.sanitize(marked.parse(raw), MARKDOWN_PURIFY_CONFIG);
    } catch (e) {
      console.error("[notebook] markdown render failed", e);
      return;
    }
    node.innerHTML = html;
    let citations = [];
    try { citations = JSON.parse(node.dataset.citations || "[]"); } catch (e) { citations = []; }
    if (citations.length) replaceCitationTokens(node, citations);
  });
}

function replaceCitationTokens(root, citations) {
  const map = {};
  citations.forEach((c) => { map[c.index] = c; });
  const messageId = (root.closest("[id^='msg-']") || {}).id || "";
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const targets = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.parentElement && node.parentElement.tagName === "A") continue;
    if (/\[\d+\]/.test(node.nodeValue)) targets.push(node);
  }
  targets.forEach((textNode) => {
    const fragment = document.createDocumentFragment();
    const parts = textNode.nodeValue.split(/(\[\d+\])/);
    parts.forEach((part) => {
      const m = part.match(/^\[(\d+)\]$/);
      if (m && map[Number(m[1])]) {
        const cite = map[Number(m[1])];
        const a = document.createElement("a");
        a.className = "cite-link";
        a.href = "#";
        a.textContent = `[${cite.index}]`;
        a.dataset.citationIndex = String(cite.index);
        if (cite.source_id != null) a.dataset.sourceId = String(cite.source_id);
        if (cite.chunk_id != null) a.dataset.chunkId = String(cite.chunk_id);
        if (cite.filename) a.dataset.filename = cite.filename;
        if (messageId) a.dataset.messageId = messageId;
        a.title = `${cite.filename || ""} · ${cite.location || ""}`;
        a.addEventListener("click", onCitationClick);
        fragment.appendChild(a);
      } else if (part) {
        fragment.appendChild(document.createTextNode(part));
      }
    });
    textNode.parentNode.replaceChild(fragment, textNode);
  });
}

function flashElement(el, block) {
  el.scrollIntoView({ behavior: "smooth", block: block || "center" });
  el.classList.add("source-flash");
  setTimeout(() => el.classList.remove("source-flash"), 1600);
}

function notebookIdFromPath() {
  const m = location.pathname.match(/\/notebooks\/(\d+)/);
  return m ? m[1] : null;
}

// U3: open the source preview drawer and highlight the cited chunk. Loads the
// preview fragment via HTMX, opens the modal, then scrolls to + flashes
// #preview-chunk-{id}. Returns true if it could start (source + chunk known).
function openSourcePreviewAtChunk(sourceId, chunkId) {
  const nbId = notebookIdFromPath();
  if (!nbId || !sourceId || !chunkId || !window.htmx) return false;
  const url = `/notebooks/${nbId}/sources/${sourceId}/preview`;
  window.htmx
    .ajax("GET", url, { target: "#preview-content", swap: "innerHTML" })
    .then(() => {
      window.dispatchEvent(new CustomEvent("open-preview"));
      // Let Alpine reveal the modal (x-show) before scrolling into it.
      setTimeout(() => {
        const chunkEl = document.getElementById(`preview-chunk-${chunkId}`);
        if (chunkEl) {
          // Persistent accent highlight (#preview-content is reloaded fresh on
          // each open, so no stale target lingers) + a one-shot arrival pulse.
          chunkEl.classList.add("cite-target");
          flashElement(chunkEl, "center");
        }
      }, 60);
    })
    .catch(() => {});
  return true;
}

function onCitationClick(event) {
  event.preventDefault();
  const link = event.currentTarget;
  let sourceId = link.dataset.sourceId;
  const chunkId = link.dataset.chunkId;
  const messageId = link.dataset.messageId;
  const index = link.dataset.citationIndex;
  const filename = link.dataset.filename;

  // Old citations stored before source_id was added: fall back to filename match.
  if (!sourceId && filename) {
    const candidates = document.querySelectorAll(".source-item");
    for (const item of candidates) {
      const nameEl = item.querySelector(".source-name");
      if (nameEl && nameEl.textContent.trim() === filename) {
        sourceId = item.id.replace(/^source-/, "");
        break;
      }
    }
  }

  // Always flash the matching left-pane source row as a locator.
  if (sourceId) {
    const sourceEl = document.getElementById(`source-${sourceId}`);
    if (sourceEl) flashElement(sourceEl, "center");
  }

  // U3: open the preview drawer at the exact cited chunk. For older citations
  // without a chunk_id, fall back to expanding the inline snippet under the answer.
  const openedDrawer = openSourcePreviewAtChunk(sourceId, chunkId);
  if (!openedDrawer && messageId && index) {
    const details = document.getElementById(`${messageId}-cite-${index}`);
    if (details) {
      details.open = true;
      flashElement(details, "nearest");
    }
  }
}

// ---- Auto-scroll to latest message on page load --------------------------
// After asking a question (or clicking a suggestion), the form POSTs and the
// server 303-redirects back to the notebook page. Without this, the new
// answer lands at the bottom and the viewport stays at the top — the user
// has to hunt for it. Scroll the latest message into view instead.

function scrollToLatestMessage() {
  const messages = document.querySelectorAll(".messages .message");
  if (!messages.length) return;
  const last = messages[messages.length - 1];
  // Use 'start' so the user sees the answer header (role + pin) and can
  // read top-down, with citations naturally below.
  last.scrollIntoView({ behavior: "instant", block: "start" });
}

// ---- Suggestion chip -> fill question textarea + auto-submit -------------
// NotebookLM-style: clicking a starter question immediately asks it.

function bindSuggestionFill(root) {
  bindOnce(root, "[data-fill-question]", "fill", (button) => {
    button.addEventListener("click", () => {
      const textarea = document.getElementById("question-input");
      if (!textarea) return;
      const text = button.dataset.text || button.textContent.trim();
      textarea.value = text;
      textarea.disabled = false;
      const form = textarea.closest("form.ask-form");
      if (!form) {
        textarea.focus();
        return;
      }
      // Trigger native submit so existing data-loading-form binding fires.
      if (typeof form.requestSubmit === "function") form.requestSubmit();
      else form.submit();
    });
  });
}
