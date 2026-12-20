// ===================================================
// VEGA 2.0 - FRONTEND APPLICATION JAVASCRIPT
// Full implementation connecting every button, panel,
// voice events, live feeds, and real Lab Log.
// ===================================================

let markdownControlSequence = 0;
window.vegaEnsureMarkdownFormAttributes = (markup) => String(markup || "").replace(
  /<(input|select|textarea)\b[^>]*>/gi,
  (tag) => {
    const existingId = tag.match(/\bid\s*=\s*(["'])(.*?)\1/i);
    const hasName = /\bname\s*=/i.test(tag);
    if (existingId && hasName) return tag;
    const id = existingId ? existingId[2] : `vega-markdown-control-${++markdownControlSequence}`;
    const attributes = `${existingId ? "" : ` id="${id}"`}${hasName ? "" : ` name="${id}"`}`;
    return tag.replace(/<(input|select|textarea)\b/i, `<$1${attributes}`);
  }
);

document.addEventListener("DOMContentLoaded", () => {
  // Capture client errors and post to Python debug log
  function logClientError(type, message, details = {}) {
    fetch("/api/debug/log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type, message, ...details })
    }).catch(() => {});
  }

  window.onerror = function(message, source, lineno, colno, error) {
    logClientError("window.onerror", String(message), {
      source, lineno, colno, stack: error ? error.stack : ""
    });
  };

  window.addEventListener("unhandledrejection", function(event) {
    logClientError("unhandledrejection", String(event.reason), {
      stack: event.reason && event.reason.stack ? event.reason.stack : ""
    });
  });

  const originalConsoleError = console.error;
  console.error = function(...args) {
    originalConsoleError.apply(console, args);
    const msg = args.map(a => typeof a === "object" ? JSON.stringify(a) : String(a)).join(" ");
    logClientError("console.error", msg);
  };

  // ===================================================
  // HOISTED APPLICATION STATE (Zero-TDZ Guarantee)
  // All state variables are declared at the very top of
  // DOMContentLoaded before any helper or window export
  // ===================================================
  let isGenerating = false;
  let isSending = false;
  let sendTimeoutTimer = null;
  let currentStreamingElement = null;
  let activeChatId = null;
  let activeResumeSession = null;
  let allChats = [];
  let isRecording = false;
  let abortController = null;
  let attachedItems = [];
  let currentTrack = "linux";
  let readyText = "Ready - say “Hey Vega”";
  let micFromVoice = false;
  let transcriptReviewActive = false;
  let transcriptReviewLanguage = "";
  let appIsLocked = false;
  let chatSearchUserStarted = false;

  window.appIsLocked = false;
  window.isUnlocked = () => !appIsLocked;
  window.getActiveChatId = () => activeChatId;
  window.activeChatId = null;

  /**
   * Universal fetch helper that uses apiFetch (with CSRF token) and safely checks JSON response.
   */
  async function safeFetchJson(url, options = {}) {
    const fetchFunc = (typeof window !== "undefined" && window.apiFetch) ? window.apiFetch : fetch;
    const r = await fetchFunc(url, options);
    if (r.status === 423) {
      const now = Date.now();
      const recentlyUnlocked = (now - (window.lastUnlockedTs || 0)) < 5000;
      if (!recentlyUnlocked && typeof window !== "undefined" && window.handleVegaLocked) {
        window.handleVegaLocked();
      }
    }
    const contentType = r.headers.get("content-type");
    if (contentType && contentType.includes("application/json")) {
      return r.json();
    }
    await r.text();
    throw new Error(`Server returned an invalid response (${r.status}).`);
  }
  window.safeFetchJson = safeFetchJson;

  /**
   * Reusable custom dark-themed confirmation modal returning a Promise<boolean>.
   * Replaces native window.confirm().
   */
  function showConfirmModal(message, options = {}) {
    return new Promise((resolve) => {
      const modal = document.getElementById("confirm-modal");
      const titleEl = document.getElementById("confirm-modal-title");
      const msgEl = document.getElementById("confirm-modal-message");
      const okBtn = document.getElementById("confirm-modal-ok-btn");
      const cancelBtn = document.getElementById("confirm-modal-cancel-btn");
      const closeBtn = document.getElementById("close-confirm-modal-btn");

      if (!modal || !okBtn || !cancelBtn) {
        resolve(window.confirm(message));
        return;
      }

      if (titleEl) titleEl.textContent = options.title || "Confirm Action";
      if (msgEl) msgEl.textContent = message || "Are you sure you want to proceed?";
      if (okBtn) {
        okBtn.textContent = options.confirmText || "Delete";
        okBtn.className = options.danger === false ? "confirm-btn-primary" : "confirm-btn-danger";
      }
      if (cancelBtn) cancelBtn.textContent = options.cancelText || "Cancel";

      modal.classList.remove("hidden");
      cancelBtn.focus();

      function cleanup(result) {
        modal.classList.add("hidden");
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        if (closeBtn) closeBtn.removeEventListener("click", onCancel);
        modal.removeEventListener("click", onBackdrop);
        document.removeEventListener("keydown", onKeyDown);
        resolve(result);
      }

      function onOk() { cleanup(true); }
      function onCancel() { cleanup(false); }
      function onBackdrop(e) {
        if (e.target === modal) cleanup(false);
      }
      function onKeyDown(e) {
        if (e.key === "Escape") {
          e.preventDefault();
          cleanup(false);
        }
      }

      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      if (closeBtn) closeBtn.addEventListener("click", onCancel);
      modal.addEventListener("click", onBackdrop);
      document.addEventListener("keydown", onKeyDown);
    });
  }
  window.showConfirmModal = showConfirmModal;

  // DOM Elements
  const messagesList = document.getElementById("messages-list");
  const messagesContainer = document.getElementById("messages-container");
  const inputContainer = document.getElementById("input-container");
  const modeChatTab = document.getElementById("mode-chat-tab");
  const modeCareerTab = document.getElementById("mode-career-tab") || document.getElementById("mode-work-tab") || document.getElementById("mode-agent-tab");
  const modeWorkTab = modeCareerTab;
  const hybridModelSelect = document.getElementById("hybrid-model-select");
  const modePracticeTab = document.getElementById("mode-practice-tab");
  const practiceWorkspace = document.getElementById("practice-workspace");
  const careerWorkspace = document.getElementById("career-workspace") || document.getElementById("work-workspace") || document.getElementById("agent-workspace");
  const workWorkspace = careerWorkspace;
  const welcomeScreen = document.getElementById("welcome-screen");
  const promptInput = document.getElementById("prompt-input");
  const sendBtn = document.getElementById("send-btn");
  const micBtn = document.getElementById("mic-btn");
  const attachBtn = document.getElementById("attach-btn");
  const fileInput = document.getElementById("file-input");
  const attachmentPreview = document.getElementById("attachment-preview");
  const attachmentPillsList = document.getElementById("attachment-pills-list");
  const clearAllAttachmentsBtn = document.getElementById("clear-all-attachments-btn");
  const promptsBtn = document.getElementById("prompts-btn");
  const promptsModal = document.getElementById("prompts-modal");
  const closePromptsModalBtn = document.getElementById("close-prompts-modal-btn");
  const summariesModal = document.getElementById("summaries-modal");
  const closeSummariesModalBtn = document.getElementById("close-summaries-modal-btn");
  const lablogModal = document.getElementById("lablog-modal");
  const closeLablogModalBtn = document.getElementById("close-lablog-modal-btn");
  const openLablogFullBtn = document.getElementById("open-lablog-full-btn");

  const stopContainer = document.getElementById("stop-generation-container");
  const stopBtn = document.getElementById("stop-btn");
  const chatHistoryContainer = document.getElementById("chat-history-container");
  const chatSearch = document.getElementById("chat-search");
  if (chatSearch) chatSearch.value = ""; // Chromium can restore stale search text when the app window reopens.
  const newChatBtn = document.getElementById("new-chat-btn");
  const currentChatTitle = document.getElementById("current-chat-title");
  const pinChatBtn = document.getElementById("pin-chat-btn");
  const statusBadge = document.getElementById("status-badge");
  const statusBadgeText = document.getElementById("status-badge-text");
  const composerWave = document.getElementById("composer-wave");
  let currentBadgeState = "ready";
  const activeJarvisTasks = new Set();

  function syncComposerWave() {
    if (!composerWave) return;
    const active = !appIsLocked && (
      isGenerating ||
      isSending ||
      activeJarvisTasks.size > 0 ||
      currentBadgeState === "thinking" ||
      currentBadgeState === "listening" ||
      currentBadgeState === "working" ||
      currentBadgeState === "executing"
    );
    composerWave.classList.toggle("is-active", active);
  }
  const listeningToggleBtn = document.getElementById("listening-toggle-btn");
  const listeningText = document.getElementById("listening-text");
  const speakingToggleBtn = document.getElementById("speaking-toggle-btn");
  const speakingText = document.getElementById("speaking-text");
  const topQuickbarBtn = document.getElementById("top-quickbar-btn");
  const modelBadge = document.getElementById("model-badge");
  const modelBadgeText = document.getElementById("model-badge-text");
  const themeToggle = document.getElementById("theme-toggle");
  const sidebar = document.getElementById("sidebar");
  const toggleSidebarBtn = document.getElementById("toggle-sidebar-btn");
  const rightPanel = document.getElementById("right-panel");
  const toggleRightPanelBtn = document.getElementById("toggle-right-panel-btn");
  const closePanelBtn = document.getElementById("close-panel-btn");
  const settingsBtn = document.getElementById("settings-btn");
  const settingsModal = document.getElementById("settings-modal");
  const closeSettingsBtn = document.getElementById("close-settings-btn");
  const speedSlider = document.getElementById("speech-rate-slider");
  const speedVal = document.getElementById("speed-val");
  const voiceToggle = document.getElementById("voice-toggle-check");
  const wakeToggle = document.getElementById("wake-toggle-check");
  const cloudSpeechToggle = document.getElementById("cloud-speech-check");
  const speechLanguageSelect = document.getElementById("speech-language-select");
  const speechModelSelect = document.getElementById("speech-model-select");
  const transcriptionStatus = document.getElementById("transcription-status");
  const startupToggle = document.getElementById("startup-toggle-check");
  const appContainer = document.getElementById("app-container");
  const chatMain = document.getElementById("chat-main");
  const sidebarBrand = document.getElementById("sidebar-brand");
  const sidebarCollapseBtn = document.getElementById("sidebar-collapse-btn");
  const sidebarSearchToggleBtn = document.getElementById("sidebar-search-toggle-btn");
  const sidebarSearchBox = document.getElementById("sidebar-search-box");
  const sidebarMeetingNoteBtn = document.getElementById("sidebar-meeting-note-btn");
  const sidebarMeetingBadge = document.getElementById("sidebar-meeting-badge");
  const sidebarFlashcardsBtn = document.getElementById("sidebar-flashcards-btn");
  const sidebarStatusLabel = document.getElementById("sidebar-status-label");
  const composerPlusBtn = document.getElementById("composer-plus-btn");
  const composerPlusPopover = document.getElementById("composer-plus-popover");
  const composerDeepThinkBtn = document.getElementById("composer-deep-think-btn");
  const composerCaptureScreenBtn = document.getElementById("composer-capture-screen-btn");
  const composerActiveChips = document.getElementById("composer-active-chips");
  const popoverOpenSettingsBtn = document.getElementById("popover-open-settings-btn");
  let deepThinkActive = false;

  function setTranscriptionStatus(text, active) {
    if (!transcriptionStatus) return;
    transcriptionStatus.textContent = text || "";
    transcriptionStatus.classList.toggle("is-active", !!active && !!text);
  }

  function syncComposerTypingState() {
    if (!inputContainer || !promptInput) return;
    inputContainer.classList.toggle("is-typing", promptInput.value.trim().length > 0);
  }

  function renderComposerActiveChips() {
    if (!composerActiveChips) return;
    const chips = [];
    if (deepThinkActive) {
      chips.push({ id: "deep_think", label: "Deep Think", onRemove: () => {
        deepThinkActive = false;
        if (composerDeepThinkBtn) composerDeepThinkBtn.classList.remove("is-active");
        renderComposerActiveChips();
      }});
    }
    if (composerDeepThinkBtn) composerDeepThinkBtn.classList.toggle("is-active", deepThinkActive);
    if (chips.length === 0) {
      composerActiveChips.innerHTML = "";
      composerActiveChips.classList.add("hidden");
      return;
    }
    composerActiveChips.classList.remove("hidden");
    composerActiveChips.innerHTML = "";
    chips.forEach(c => {
      const el = document.createElement("span");
      el.className = "composer-mode-chip";
      const lbl = document.createElement("span");
      lbl.textContent = c.label;
      const rm = document.createElement("button");
      rm.type = "button";
      rm.textContent = "×";
      rm.title = `Disable ${c.label}`;
      rm.setAttribute("aria-label", `Remove ${c.label}`);
      rm.addEventListener("click", c.onRemove);
      el.appendChild(lbl);
      el.appendChild(rm);
      composerActiveChips.appendChild(el);
    });
  }

  function closeComposerPlusPopover() {
    if (composerPlusPopover) composerPlusPopover.classList.add("hidden");
    if (composerPlusBtn) composerPlusBtn.setAttribute("aria-expanded", "false");
  }

  function toggleSidebarCollapsed(forceState) {
    if (!sidebar) return;
    const willCollapse = typeof forceState === "boolean"
      ? forceState
      : !sidebar.classList.contains("collapsed");
    sidebar.classList.toggle("collapsed", willCollapse);
    if (appContainer) appContainer.classList.toggle("sidebar-collapsed", willCollapse);
  }

  // Lock Screen Modal Elements & Functions (Hoisted for zero-race initialization)
  const lockScreenModal = document.getElementById("lock-screen-modal");
  const lockPinInput = document.getElementById("lock-pin-input");
  const lockUnlockBtn = document.getElementById("lock-unlock-btn");
  const lockVoiceBtn = document.getElementById("lock-voice-btn");
  const lockVoiceHint = document.getElementById("lock-voice-hint");
  const lockErrorMsg = document.getElementById("lock-error-msg");
  const lockVegaBtn = document.getElementById("lock-vega-btn");

  window.stopChatMic = () => {
    if (isRecording) {
      stopRecording();
      fetch("/api/mic/stop", { method: "POST" }).catch(() => {});
    }
  };
  let lastVoice = { ready: false, reason: "" };
  function showLockScreen(voiceUnlockReady, voiceReason) {
    if (voiceUnlockReady === undefined) { voiceUnlockReady = lastVoice.ready; voiceReason = lastVoice.reason; }
    else lastVoice = { ready: !!voiceUnlockReady, reason: voiceReason || "" };
    appIsLocked = true;
    window.appIsLocked = true;
    const off = document.getElementById("lock-voice-off");
    if (off) {
      off.textContent = voiceUnlockReady ? "" : (voiceReason || "Voice unlock isn't ready.");
      off.classList.toggle("hidden", !!voiceUnlockReady || !voiceReason);
    }
    if (lockScreenModal) {
      lockScreenModal.classList.remove("hidden");
      if (lockPinInput) {
        lockPinInput.value = "";
        setTimeout(() => lockPinInput.focus(), 120);
      }
      if (lockErrorMsg) lockErrorMsg.textContent = "";
      if (voiceUnlockReady) {
        if (lockVoiceBtn) lockVoiceBtn.classList.remove("hidden");
        if (lockVoiceHint) lockVoiceHint.classList.remove("hidden");
      } else {
        if (lockVoiceBtn) lockVoiceBtn.classList.add("hidden");
        if (lockVoiceHint) lockVoiceHint.classList.add("hidden");
      }
    }
    updateStatusBadge("Locked", "locked");

    const modelBadge = document.getElementById("model-badge");
    const modelBadgeText = document.getElementById("model-badge-text");
    if (modelBadgeText) modelBadgeText.textContent = "Locked";
    if (modelBadge) modelBadge.className = "badge locked";

    const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
    if (composerCaption) composerCaption.textContent = "Vega is locked — unlock to continue.";

    if (window.VegaLabLog) window.VegaLabLog.close();
    if (settingsModal) settingsModal.classList.add("hidden");

    window.dispatchEvent(new CustomEvent("vega:locked"));
  }

  function handleVegaLocked() {
    appIsLocked = true;
    window.appIsLocked = true;
    currentBadgeState = "locked";
    syncComposerWave();
    updateStatusBadge("Locked", "locked");
    const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
    if (composerCaption) composerCaption.textContent = "Vega is locked — unlock to continue.";
    showLockScreen();
  }
  window.handleVegaLocked = handleVegaLocked;

  function appendLockNotice(msg) {
    const welcome = document.getElementById("welcome-screen");
    if (welcome) welcome.style.display = "none";
    const messages = document.getElementById("messages-list");
    if (!messages) return;
    const existing = messages.querySelector(".chat-lock-notice:last-child");
    if (existing) return;
    const div = document.createElement("div");
    div.className = "chat-notice warn chat-lock-notice";
    div.style.display = "flex";
    div.style.alignItems = "center";
    div.style.justifyContent = "center";
    div.style.gap = "8px";
    div.style.margin = "10px 0";
    div.innerHTML = `<span>${msg || "Vega locked automatically due to inactivity — unlock to continue."}</span> ` +
      `<button type="button" class="mini-btn unlock-vega-btn" style="padding:2px 10px; font-size:11px; font-weight:600; cursor:pointer;" onclick="window.showLockScreen && window.showLockScreen()">Unlock Vega</button>`;
    messages.appendChild(div);
    const container = document.getElementById("messages-container");
    if (container) container.scrollTop = container.scrollHeight;
  }
  window.appendLockNotice = appendLockNotice;

  function hideLockScreen() {
    appIsLocked = false;
    window.appIsLocked = false;
    window.lastUnlockedTs = Date.now();
    if (lockScreenModal) {
      lockScreenModal.classList.add("hidden");
      if (lockPinInput) lockPinInput.value = "";
      if (lockErrorMsg) lockErrorMsg.textContent = "";
    }
    const careerScanStatus = document.getElementById("career-scan-status");
    if (careerScanStatus && careerScanStatus.textContent && careerScanStatus.textContent.toLowerCase().includes("locked")) {
      careerScanStatus.textContent = "";
    }
    updateStatusBadge(readyText, "ready");

    const modelBadge = document.getElementById("model-badge");
    const modelBadgeText = document.getElementById("model-badge-text");
    if (modelBadgeText) modelBadgeText.textContent = "Online (Gemini)";

    const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
    if (composerCaption) composerCaption.textContent = "Say “Hey Vega” · Ctrl+Alt+K for quick pill";
    if (modelBadge) modelBadge.className = "badge online";

    const messages = document.getElementById("messages-list");
    if (messages) {
      const lockNotices = messages.querySelectorAll(".chat-lock-notice");
      lockNotices.forEach(n => n.remove());
    }

    if (promptInput) promptInput.focus();
    refreshChatList();
    loadLabLog();
    loadProjects();
    loadNetworkMode();
    if (window.VegaAgentLab && window.VegaAgentLab.refresh) {
      window.VegaAgentLab.refresh();
    }
    window.dispatchEvent(new CustomEvent("vega:unlocked"));
  }

  window.showLockScreen = showLockScreen;
  window.hideLockScreen = hideLockScreen;

  window.addEventListener("vega:unlocked", () => {
    appIsLocked = false;
    window.appIsLocked = false;
    window.lastUnlockedTs = Date.now();
    if (lockScreenModal) {
      lockScreenModal.classList.add("hidden");
      if (lockPinInput) lockPinInput.value = "";
      if (lockErrorMsg) lockErrorMsg.textContent = "";
    }
    updateStatusBadge(readyText, "ready");
    const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
    if (composerCaption) composerCaption.textContent = "Say “Hey Vega” · Ctrl+Alt+K for quick pill";
    refreshChatList();
    loadProjects();
    loadLabLog();
  });

  // Right Panel Lab Log Elements
  const lablogTrackName = document.getElementById("lablog-track-name");
  const lablogDayTag = document.getElementById("lablog-day-tag");
  const hubTaskText = document.getElementById("hub-task-text");
  const hubTaskTopic = document.getElementById("hub-task-topic");
  const hubStepsList = document.getElementById("hub-steps-list");
  const hubNotesInput = document.getElementById("hub-notes-input");
  const saveNotesBtn = document.getElementById("save-notes-btn");
  const assessLogBtn = document.getElementById("assess-log-btn");
  const hubReviewText = document.getElementById("hub-review-text");
  const hubScoreBadge = document.getElementById("hub-score-badge");

  // Edge can restore a previous app-window form value after DOMContentLoaded.
  // Clear that stale value briefly after startup, but preserve deliberate typing.
  if (chatSearch) {
    const markSearchStarted = () => { chatSearchUserStarted = true; };
    chatSearch.addEventListener("keydown", markSearchStarted, { once: true });
    chatSearch.addEventListener("beforeinput", markSearchStarted, { once: true });
    const clearRestoredSearch = () => {
      if (!chatSearchUserStarted && chatSearch.value) {
        chatSearch.value = "";
        renderCurrentChatList();
      }
    };
    window.addEventListener("pageshow", clearRestoredSearch);
    window.addEventListener("load", clearRestoredSearch, { once: true });
    [0, 100, 500, 1500].forEach(delay => setTimeout(clearRestoredSearch, delay));
  }

  // Configure marked with highlight.js
  if (window.marked) {
    const safeRenderer = new marked.Renderer();
    safeRenderer.html = (html) => escapeHtml(html);
    let markdownCheckboxSequence = 0;
    safeRenderer.checkbox = (checked) => {
      const id = `vega-markdown-checkbox-${++markdownCheckboxSequence}`;
      return `<input id="${id}" name="${id}"${checked ? ' checked=""' : ''} disabled="" type="checkbox">`;
    };
    safeRenderer.link = (href, title, text) => {
      if (!isSafeMarkdownUrl(href)) return text;
      let tag = `<a href="${escapeHtml(href)}"`;
      if (title) tag += ` title="${escapeHtml(title)}"`;
      return tag + `>${text}</a>`;
    };
    safeRenderer.image = (href, title, alt) => {
      if (!isSafeMarkdownUrl(href)) return escapeHtml(alt);
      let tag = `<img src="${escapeHtml(href)}" alt="${escapeHtml(alt)}"`;
      if (title) tag += ` title="${escapeHtml(title)}"`;
      return tag + `>`;
    };
    marked.setOptions({
      renderer: safeRenderer,
      highlight: function(code, lang) {
        if (window.hljs && lang && hljs.getLanguage(lang)) {
          return hljs.highlight(code, { language: lang }).value;
        }
        return window.hljs ? hljs.highlightAuto(code).value : code;
      },
      breaks: true,
      gfm: true
    });
  }

  // Auto-resize textarea
  promptInput.addEventListener("input", () => {
    promptInput.style.height = "auto";
    promptInput.style.height = Math.min(promptInput.scrollHeight, 160) + "px";
    syncComposerTypingState();
  });

  // Keyboard shortcut: Enter to send, Shift+Enter for newline.
  // Both Enter and the Send button go through requestChatSend → handleSend.
  function chatSendLockIsStuck() {
    if (!isGenerating && !isSending) return false;
    if (!abortController) return true;
    return !!abortController.signal.aborted;
  }

  function recoverStuckChatSend(reason) {
    if (!chatSendLockIsStuck()) return false;
    try {
      if (abortController && !abortController.signal.aborted) abortController.abort();
    } catch (err) {
      console.error("Failed to abort stuck chat send:", err);
    }
    finishStreaming();
    logClientError("chat.send.recovered", reason || "Recovered stuck chat send lock");
    return true;
  }

  function requestChatSend(spoken) {
    if (chatSendLockIsStuck()) {
      recoverStuckChatSend("Stuck in-flight request recovered on new send attempt");
    }
    try {
      const result = handleSend(spoken);
      if (result && typeof result.catch === "function") {
        result.catch((err) => {
          console.error("Chat send failed:", err);
          logClientError("chat.send", String(err && err.message ? err.message : err), {
            stack: err && err.stack ? err.stack : ""
          });
          finishStreaming();
        });
      }
    } catch (err) {
      console.error("Chat send failed:", err);
      logClientError("chat.send", String(err && err.message ? err.message : err), {
        stack: err && err.stack ? err.stack : ""
      });
      finishStreaming();
    }
  }

  function onChatComposerSubmit(e) {
    if (e) {
      if (e.type === "keydown") {
        const isEnter = e.key === "Enter" || e.key === "NumpadEnter";
        if (!isEnter || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
        if (e.isComposing || e.keyCode === 229) return;
        e.preventDefault();
      } else if (e.preventDefault) {
        e.preventDefault();
      }
    }
    requestChatSend();
  }

  if (promptInput) {
    promptInput.addEventListener("keydown", onChatComposerSubmit);
  }
  if (sendBtn) {
    sendBtn.type = "button";
    sendBtn.addEventListener("click", onChatComposerSubmit);
  }

  // SSE (Server-Sent Events) live updates from Python
  function connectEventStream() {
    const evSource = new EventSource("/api/events");

    evSource.onmessage = async (e) => {
      try {
        const payload = JSON.parse(e.data);
        const { type, data } = payload;

        if (type === "connected") {
          if (data.status) readyText = data.status;
          if (data.locked) {
            handleVegaLocked();
            showLockScreen(data.voice_unlock_ready, data.voice_reason);
          } else if (appIsLocked) {
            hideLockScreen();
          }
        } else if (type === "wake" || type === "wake_word_detected") {
          updateStatusBadge("Yes? I'm listening…", "listening");
          setTranscriptionStatus("Listening… speaking will auto-send your command.", true);
        } else if (type === "voice_input") {
          if (!data.chat_id || data.chat_id === activeChatId || !activeChatId) appendMessage("you", data.text);
          updateStatusBadge("Thinking…", "thinking");
          setTranscriptionStatus("Hands-free voice active · auto-sending commands", false);
        } else if (type === "voice_response") {
          if (!data.chat_id || data.chat_id === activeChatId || !activeChatId) appendMessage("assistant", data.text, data.source_label, data.model || null);
          if (data.model) updateBrainTelemetry(data.model);
          if (data.open_tab === "lablog" && window.VegaLabLog) window.VegaLabLog.open();
          refreshChatList();
        } else if (type === "notice") {
          appendNotice(data.text, data.level);
        } else if (type === "reminder") {
          appendNotice("⏰ Reminder: " + data.text, "warn");
        } else if (type === "telemetry") {
          const pill = document.getElementById("telemetry-pill");
          const pillText = document.getElementById("telemetry-pill-text");
          if (data) {
            const vramStr = data.gpu ? ` · VRAM ${Math.round(data.gpu.vram_used_mb / 1024 * 10) / 10}G` : "";
            const textStr = `CPU ${data.cpu_percent}% · RAM ${data.ram_used_gb}G${vramStr}`;
            if (pillText) pillText.textContent = textStr;
            else if (pill) pill.textContent = textStr;
          }
        } else if (type === "lablog_updated") {
          if (window.VegaLabLog && window.VegaLabLog.refresh) window.VegaLabLog.refresh();
        } else if (type === "status") {
          if (data.badge === "ready" && data.text) readyText = data.text;
          if (appIsLocked) {
            updateStatusBadge("Locked", "locked");
          } else {
            updateStatusBadge(data.text, data.badge);
          }
        } else if (type === "lock") {
          appIsLocked = true;
          window.appIsLocked = true;
          handleVegaLocked();
          showLockScreen(data ? data.voice_unlock_ready : undefined, data ? data.voice_reason : undefined);
          updateStatusBadge("Locked", "locked");
          const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
          if (composerCaption) composerCaption.textContent = "Vega is locked — unlock to continue.";
          appendLockNotice("Vega locked automatically due to inactivity — unlock to continue.");
        } else if (type === "unlock") {
          hideLockScreen();
        } else if (type === "lock_msg") {
          if (lockErrorMsg) lockErrorMsg.textContent = data.text || "";
        } else if (type === "listening") {
          updateListeningUI(data.on);
        } else if (type === "speaking") {
          updateSpeakingUI(data.on);
        } else if (type === "hotkey_mic") {
          toggleMic();
        } else if (type === "toggle_quickbar" || type === "focus_input") {
          if (window.VegaLabLog) window.VegaLabLog.close();
          promptInput.focus();
        } else if (type === "pair_request") {
          const ok = await showConfirmModal(`${data.name} just messaged your Vega bot on Telegram.\n\nAllow this phone to control Vega?\nOnly press Allow if it's YOU.`, {
            title: "Telegram Phone Pairing",
            confirmText: "Allow Phone",
            cancelText: "Deny",
            danger: false
          });
          safeFetchJson("/api/phone/allow", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ allow: ok }) })
            .then(res => { if (ok && res && res.ok) appendNotice("Phone connected. You can message Vega on Telegram now."); })
            .catch(() => {});
        } else if (type === "jarvis_task") {
          renderJarvisTaskCard(data);
        } else if (type === "resume_session_updated") {
          if (data && data.session && (data.session.chat_id === activeChatId || !activeChatId)) {
            renderLiveResumeDraftBar(data.session);
          }
        } else if (type === "resume_session_closed") {
          if (!data || !data.session_id || (activeResumeSession && activeResumeSession.session_id === data.session_id)) {
            hideLiveResumeDraftBar();
          }
        }
      } catch (err) {
        console.error("SSE parse error", err);
      }
    };

    evSource.onerror = () => {
      // Automatic reconnect built into EventSource
    };
  }

  connectEventStream();

  function updateStatusBadge(text, badgeClass) {
    const miniPill = document.getElementById("mini-pill-btn");
    if (appIsLocked) {
      currentBadgeState = "locked";
      syncComposerWave();
      if (statusBadgeText) statusBadgeText.textContent = "Locked";
      if (statusBadge) statusBadge.className = "status-compact-pill locked sr-only";
      if (sidebarStatusLabel) sidebarStatusLabel.textContent = "Locked";
      if (miniPill) {
        miniPill.dataset.voiceState = "locked";
        miniPill.title = "Quick Pill (Ctrl+Alt+K) · Locked";
      }
      const modelBadge = document.getElementById("model-badge");
      const modelBadgeText = document.getElementById("model-badge-text");
      if (modelBadgeText) modelBadgeText.textContent = "Locked";
      if (modelBadge) modelBadge.className = "badge locked";
      return;
    }
    currentBadgeState = badgeClass || "ready";
    syncComposerWave();
    if (statusBadgeText) statusBadgeText.textContent = text;
    if (statusBadge) statusBadge.className = `status-compact-pill ${badgeClass || "ready"} sr-only`;
    if (sidebarStatusLabel) sidebarStatusLabel.textContent = text;
    if (miniPill) {
      miniPill.dataset.voiceState = currentBadgeState;
      miniPill.title = `Quick Pill (Ctrl+Alt+K) · ${text}`;
    }
  }

  // A small grey line in the chat (reminders, "phone connected", warnings). Not saved in the chat.
  function appendNotice(text, level) {
    if (!text) return;
    welcomeScreen.style.display = "none";
    const div = document.createElement("div");
    div.className = "chat-notice " + (level === "warn" ? "warn" : "");
    div.textContent = text;
    messagesList.appendChild(div);
    scrollToBottom();
  }
  window.appendNotice = appendNotice;

  (function greet() {
    const h = new Date().getHours();
    const el = document.getElementById("welcome-heading");
    if (el) el.textContent = h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
  })();

  // Tell Vega you're using her (for auto-lock) and whether her window is in front (for "just talk" mode)
  let lastPing = 0;
  function pingActivity(extra) {
    if (window.isUnlocked && !window.isUnlocked()) return;
    const now = Date.now();
    if (!extra && now - lastPing < 30000) return;
    lastPing = now;
    window.apiFetch("/api/activity", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(extra || {}) }).catch(() => {});
  }
  ["mousemove", "keydown", "click"].forEach(ev => window.addEventListener(ev, () => pingActivity(), { passive: true }));
  window.addEventListener("focus", () => pingActivity({ focused: true }));
  window.addEventListener("blur", () => pingActivity({ focused: false }));
  document.addEventListener("visibilitychange", () => pingActivity({ focused: !document.hidden && document.hasFocus() }));
  setTimeout(() => pingActivity({ focused: document.hasFocus() }), 800);

  // System Status Check
  function checkSystemStatus() {
    fetch("/api/status")
      .then(r => r.json())
      .then(st => {
        if (st) {
          updateModeBadge(st.brain_mode);
          updateListeningUI(st.listening_on);
          if (st.voice_on !== undefined) updateSpeakingUI(st.voice_on);
        }
      })
      .catch(() => {});
  }

  function updateModeBadge(mode) {
    const isOnline = (mode || "").toLowerCase().includes("online");
    const isPrivate = (mode || "").toLowerCase().includes("private");
    modelBadge.className = `badge ${isPrivate ? "private" : (isOnline ? "online" : "offline")}`;
    modelBadgeText.textContent = mode || "Online (Gemini)";
  }

  function getAllListeningButtons() {
    return document.querySelectorAll("#listening-toggle-btn, .listening-toggle-btn, [data-action='toggle-listening']");
  }

  function getAllSpeakingButtons() {
    return document.querySelectorAll("#speaking-toggle-btn, .speaking-toggle-btn, [data-action='toggle-speaking']");
  }

  function updateListeningUI(isOn) {
    getAllListeningButtons().forEach(btn => {
      btn.classList.toggle("on", !!isOn);
      btn.classList.toggle("off", !isOn);
      const dot = btn.querySelector(".mic-dot");
      if (dot) {
        dot.style.backgroundColor = isOn ? "#10B981" : "#EF4444";
        dot.style.boxShadow = isOn ? "0 0 8px rgba(16, 185, 129, 0.6)" : "0 0 6px rgba(239, 68, 68, 0.45)";
      }
      const label = btn.querySelector("#listening-text, .listening-text");
      if (label) {
        label.textContent = isOn ? "Listening: ON" : "Listening: OFF";
      }
    });
    if (wakeToggle) wakeToggle.checked = !!isOn;
  }

  function updateSpeakingUI(isOn) {
    getAllSpeakingButtons().forEach(btn => {
      btn.classList.toggle("on", !!isOn);
      btn.classList.toggle("off", !isOn);
      const dot = btn.querySelector(".speak-dot");
      if (dot) {
        dot.style.backgroundColor = isOn ? "#10B981" : "#EF4444";
        dot.style.boxShadow = isOn ? "0 0 8px rgba(16, 185, 129, 0.6)" : "0 0 6px rgba(239, 68, 68, 0.45)";
      }
      const label = btn.querySelector("#speaking-text, .speaking-text");
      if (label) {
        label.textContent = isOn ? "Speak: ON" : "Speak: OFF";
      }
    });
    if (voiceToggle) voiceToggle.checked = !!isOn;
  }

  function handleToggleListening(e) {
    if (e) e.stopPropagation();
    safeFetchJson("/api/settings/toggle_listening", { method: "POST" })
      .then(res => {
        if (res && res.ok) {
          updateListeningUI(res.listening_on);
        }
      })
      .catch(err => console.error("Toggle listening failed:", err));
  }

  function handleToggleSpeaking(e) {
    if (e) e.stopPropagation();
    safeFetchJson("/api/settings/toggle_speaking", { method: "POST" })
      .then(res => {
        if (res && res.ok) {
          updateSpeakingUI(res.voice_on);
        }
      })
      .catch(err => console.error("Toggle speaking failed:", err));
  }

  getAllListeningButtons().forEach(btn => {
    btn.addEventListener("click", handleToggleListening);
  });

  getAllSpeakingButtons().forEach(btn => {
    btn.addEventListener("click", handleToggleSpeaking);
  });

  topQuickbarBtn.addEventListener("click", () => lockVegaNow());

  // New Chat
  newChatBtn.addEventListener("click", () => {
    setAppMode("chat");
    fetch("/api/chat/new", { method: "POST" })
      .then(r => r.json())
      .then(chat => {
        loadChat(chat.id);
        refreshChatList();
      })
      .catch(() => {
        activeChatId = "chat_" + Date.now();
        window.activeChatId = activeChatId;
        showWelcome();
      });
  });

  // Pin Chat
  pinChatBtn.addEventListener("click", () => {
    if (!activeChatId) return;
    const isPinned = pinChatBtn.classList.contains("pinned");
    fetch("/api/chat/pin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: activeChatId, pinned: !isPinned })
    }).then(r => r.json()).then(res => {
      if (res && res.ok) {
        setPinState(res.pinned);
        refreshChatList();
      }
    });
  });

  function setPinState(pinned) {
    if (pinned) {
      pinChatBtn.classList.add("pinned");
      pinChatBtn.textContent = "★ Pinned";
    } else {
      pinChatBtn.classList.remove("pinned");
      pinChatBtn.textContent = "☆ Pin";
    }
  }

  // Rename Chat from Title Header
  currentChatTitle.addEventListener("click", () => {
    if (!activeChatId) return;
    const cur = currentChatTitle.textContent.trim();
    const newName = prompt("Rename conversation:", cur);
    if (newName && newName.trim()) {
      fetch("/api/chat/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: activeChatId, title: newName.trim() })
      }).then(r => r.json()).then(res => {
        if (res && res.ok) {
          currentChatTitle.textContent = res.title;
          refreshChatList();
        }
      });
    }
  });

  // Stop Generation
  stopBtn.addEventListener("click", () => {
    if (abortController) abortController.abort();
    if (window.VegaAudioManager) window.VegaAudioManager.stopAllSpeech(true);
    else fetch("/api/stop", { method: "POST" });
    finishStreaming();
  });

  // Mic Button Click-to-Talk
  micBtn.addEventListener("click", toggleMic);

  function toggleMic() {
    if (appIsLocked) return;
    if (!isRecording) {
      startRecording();
    } else {
      setTranscriptionStatus("Transcribing speech… auto-sending now.", true);
      fetch("/api/mic/stop", { method: "POST" });  // "I'm done talking"
    }
  }

  function startRecording() {
    transcriptReviewActive = false;
    if (window.VegaAudioManager) {
      window.VegaAudioManager.stopAllSpeech(false);
    }
    fetch("/api/voice/stop", { method: "POST" }).catch(() => {});
    isRecording = true;
    micBtn.classList.add("recording");
    micBtn.title = "Listening... speak now (click again when you're done)";
    updateStatusBadge("Listening… speak now", "listening");
    setTranscriptionStatus("Listening… speak clearly, then pause to auto-send.", true);

    fetch("/api/mic/start", { method: "POST" })
      .then(r => r.json())
      .then(res => {
        stopRecording();
        if (res && res.locked) return;
        if (res && res.ok && res.text) {
          promptInput.value = res.text;
          promptInput.dispatchEvent(new Event("input", { bubbles: true }));
          transcriptReviewActive = false;
          setTranscriptionStatus("Transcribing complete · auto-sending command", false);
          // [AUTO-SEND] Automatically submit/dispatch without waiting for manual Enter keypress
          handleSend(true);
        } else if (res && res.error) {
          setTranscriptionStatus("Voice capture failed — click mic to retry.", true);
          appendNotice("Microphone problem: " + res.error + " (Click mic to retry.)", "warn");
        } else {
          setTranscriptionStatus("No speech caught — click mic to try again.", true);
          appendNotice("I didn't hear anything. Press the mic and try again, a bit closer.");
        }
      })
      .catch(() => {
        stopRecording();
        setTranscriptionStatus("Voice capture interrupted — click mic to retry.", true);
      });
  }

  function stopRecording() {
    isRecording = false;
    micBtn.classList.remove("recording");
    micBtn.title = "Click to talk (or press Ctrl+Alt+V from anywhere)";
    updateStatusBadge(readyText, "ready");
  }

  // AI Meeting Note Banner — User-Initiated Recording & Shared AudioContext Lifecycle
  const meetingNoteBanner = document.getElementById("meeting-note-banner");
  const meetingNoteBtn = document.getElementById("meeting-note-btn");
  const meetingNoteStatus = document.getElementById("meeting-note-status");
  const meetingNoteDismissBtn = document.getElementById("meeting-note-dismiss-btn");
  if (meetingNoteDismissBtn && meetingNoteBanner) {
    meetingNoteDismissBtn.addEventListener("click", () => {
      if (meetingNoteActive) return;
      meetingNoteBanner.classList.add("is-dismissed");
    });
  }
  let meetingNoteActive = false;
  let meetingMediaRecorder = null;
  let meetingAudioChunks = [];
  let meetingSourceNode = null;
  let meetingAnalyserNode = null;
  let meetingTimerInterval = null;
  let meetingStartTs = 0;

  function formatMeetingDuration(ms) {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const mins = String(Math.floor(totalSec / 60)).padStart(2, "0");
    const secs = String(totalSec % 60).padStart(2, "0");
    return `${mins}:${secs}`;
  }

  function cleanupMeetingNoteResources() {
    if (meetingTimerInterval) {
      clearInterval(meetingTimerInterval);
      meetingTimerInterval = null;
    }
    if (meetingSourceNode) {
      try { meetingSourceNode.disconnect(); } catch (e) {}
      meetingSourceNode = null;
    }
    if (meetingAnalyserNode) {
      try { meetingAnalyserNode.disconnect(); } catch (e) {}
      meetingAnalyserNode = null;
    }
    if (meetingMediaRecorder && meetingMediaRecorder.state !== "inactive") {
      try { meetingMediaRecorder.stop(); } catch (e) {}
    }
    meetingMediaRecorder = null;
    if (window.VegaAudioManager) {
      window.VegaAudioManager.releaseStream("meeting_note");
    }
    meetingNoteActive = false;
    if (meetingNoteBanner) meetingNoteBanner.classList.remove("recording");
    if (meetingNoteBtn) meetingNoteBtn.textContent = "Start AI Meeting Note";
    if (sidebarMeetingNoteBtn) sidebarMeetingNoteBtn.classList.remove("is-recording");
    if (sidebarMeetingBadge) {
      sidebarMeetingBadge.classList.add("hidden");
      sidebarMeetingBadge.textContent = "REC";
    }
  }

  async function startMeetingNoteRecording() {
    if (appIsLocked || meetingNoteActive) return;

    try {
      // 1. Ensure shared AudioContext is initialized, resumed, and actively running
      if (window.VegaAudioManager) {
        await window.VegaAudioManager.ensureRunningContext();
      }
      if (!window.audioCtx) {
        throw new Error("AudioContext has not been initialized.");
      }
      if (window.audioCtx.state === "suspended") {
        await window.audioCtx.resume();
      }
      if (window.audioCtx.state !== "running") {
        throw new Error(`AudioContext is not running: ${window.audioCtx.state}`);
      }

      // 2. Request or reuse authorized shared microphone MediaStream on explicit user click
      if (!window.VegaAudioManager) {
        throw new Error("Audio manager is unavailable.");
      }
      const stream = await window.VegaAudioManager.acquireStream("meeting_note");

      // 3. Wire local analyser node without feedback loop
      meetingSourceNode = window.audioCtx.createMediaStreamSource(stream);
      meetingAnalyserNode = window.audioCtx.createAnalyser();
      meetingAnalyserNode.fftSize = 256;
      meetingSourceNode.connect(meetingAnalyserNode);

      // 4. Initialize MediaRecorder if supported by Chromium/Edge webview
      meetingAudioChunks = [];
      if (typeof MediaRecorder !== "undefined") {
        meetingMediaRecorder = new MediaRecorder(stream);
        meetingMediaRecorder.ondataavailable = (ev) => {
          if (ev.data && ev.data.size > 0) meetingAudioChunks.push(ev.data);
        };
        meetingMediaRecorder.onerror = (ev) => {
          console.error("Meeting Note MediaRecorder error:", ev);
          cleanupMeetingNoteResources();
          if (meetingNoteStatus) meetingNoteStatus.textContent = "Recording error occurred. Ready to retry.";
          appendNotice("AI Meeting Note recording stopped due to an audio recorder error.", "warn");
        };
        meetingMediaRecorder.start(1000);
      }

      meetingNoteActive = true;
      meetingStartTs = Date.now();
      if (meetingNoteBanner) {
        meetingNoteBanner.classList.remove("is-dismissed");
        meetingNoteBanner.classList.add("recording");
      }
      if (meetingNoteBtn) meetingNoteBtn.textContent = "Stop AI Meeting Note";
      if (meetingNoteStatus) meetingNoteStatus.textContent = "Recording AI Meeting Note · 00:00";
      if (sidebarMeetingNoteBtn) sidebarMeetingNoteBtn.classList.add("is-recording");
      if (sidebarMeetingBadge) {
        sidebarMeetingBadge.classList.remove("hidden");
        sidebarMeetingBadge.textContent = "00:00";
      }

      meetingTimerInterval = setInterval(() => {
        if (!meetingNoteActive) return;
        const elapsed = formatMeetingDuration(Date.now() - meetingStartTs);
        if (meetingNoteStatus) {
          meetingNoteStatus.textContent = `Recording AI Meeting Note · ${elapsed}`;
        }
        if (sidebarMeetingBadge) {
          sidebarMeetingBadge.textContent = elapsed;
        }
      }, 1000);
    } catch (err) {
      cleanupMeetingNoteResources();
      let friendly = `Could not start AI Meeting Note: ${err.message || err.name}`;
      if (err && (err.name === "NotAllowedError" || err.name === "PermissionDeniedError")) {
        friendly = "Microphone permission denied. Allow mic access to record AI Meeting Notes.";
      } else if (err && err.name === "SecurityError") {
        friendly = "Microphone blocked by browser security policy (requires HTTPS or localhost).";
      } else if (err && (err.name === "NotFoundError" || err.name === "DevicesNotFoundError")) {
        friendly = "No microphone device detected for AI Meeting Notes.";
      }
      if (meetingNoteStatus) meetingNoteStatus.textContent = friendly;
      appendNotice(friendly, "warn");
    }
  }

  function stopMeetingNoteRecording() {
    if (!meetingNoteActive) return;
    const duration = formatMeetingDuration(Date.now() - meetingStartTs);
    const chunkCount = meetingAudioChunks.length;
    cleanupMeetingNoteResources();
    if (meetingNoteStatus) {
      meetingNoteStatus.textContent = `AI Meeting Note captured (${duration}) · ready to summarize or start next session`;
    }
    appendNotice(`AI Meeting Note stopped after ${duration} (${chunkCount} audio segment${chunkCount === 1 ? "" : "s"} captured).`);
  }

  if (meetingNoteBtn) {
    meetingNoteBtn.addEventListener("click", async () => {
      if (!meetingNoteActive) {
        await startMeetingNoteRecording();
      } else {
        stopMeetingNoteRecording();
      }
    });
  }
  window.addEventListener("beforeunload", cleanupMeetingNoteResources);

  // Multi-File & Screenshot Attachments
  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const k = 1024;
    const sizes = ["B", "KB", "MB", "GB"];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + " " + sizes[i];
  }

  function addFiles(fileList) {
    if (!fileList || !fileList.length) return;
    for (const file of fileList) {
      const isImage = file.type.startsWith("image/") || /\.(png|jpe?g|webp|gif|bmp|svg)$/i.test(file.name);
      const isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name);
      const item = {
        id: "att_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
        name: file.name,
        size: file.size,
        isImage: isImage,
        isPdf: isPdf,
        mimeType: file.type || (isImage ? "image/png" : (isPdf ? "application/pdf" : "text/plain")),
        dataUrl: null,
        text: null,
        loaded: false
      };
      attachedItems.push(item);

      const reader = new FileReader();
      if (isImage || isPdf) {
        reader.onload = function(evt) {
          item.dataUrl = evt.target.result;
          item.loaded = true;
          renderAttachmentPills();
        };
        reader.readAsDataURL(file);
      } else {
        reader.onload = function(evt) {
          item.text = evt.target.result;
          item.loaded = true;
          renderAttachmentPills();
        };
        reader.readAsText(file);
      }
      reader.onerror = function() {
        item.loaded = true;
        item.error = "Could not read this file. Remove it and attach it again.";
        renderAttachmentPills();
      };
    }
    renderAttachmentPills();
  }

  function renderAttachmentPills() {
    if (!attachmentPreview || !attachmentPillsList) return;
    if (attachedItems.length === 0) {
      attachmentPreview.classList.add("hidden");
      if (clearAllAttachmentsBtn) clearAllAttachmentsBtn.classList.add("hidden");
      fileInput.value = "";
      return;
    }

    attachmentPreview.classList.remove("hidden");
    if (clearAllAttachmentsBtn) {
      clearAllAttachmentsBtn.classList.toggle("hidden", attachedItems.length < 2);
    }

    attachmentPillsList.innerHTML = "";
    attachedItems.forEach((item, idx) => {
      const pill = document.createElement("div");
      const isThumbImage = !!(item.isImage && item.dataUrl);
      pill.className = `attachment-pill ${isThumbImage ? "is-image" : "is-file"}`;
      pill.title = `${item.name} (${item.error || (item.loaded ? formatBytes(item.size) : "Reading…")})`;

      if (isThumbImage) {
        const thumb = document.createElement("img");
        thumb.className = "attachment-thumb";
        thumb.src = item.dataUrl;
        thumb.alt = item.name;
        pill.appendChild(thumb);
      } else {
        const icon = document.createElement("span");
        icon.className = "file-icon";
        icon.textContent = item.isPdf ? "PDF" : (item.isImage ? "IMG" : "FILE");
        pill.appendChild(icon);

        const info = document.createElement("div");
        info.className = "pill-info";

        const nameSpan = document.createElement("span");
        nameSpan.className = "pill-name";
        nameSpan.textContent = item.name;
        nameSpan.title = item.name;
        info.appendChild(nameSpan);

        const sizeSpan = document.createElement("span");
        sizeSpan.className = "pill-size";
        sizeSpan.textContent = item.error || (item.loaded ? formatBytes(item.size) : `Reading ${formatBytes(item.size)}…`);
        info.appendChild(sizeSpan);

        pill.appendChild(info);
      }

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "remove-pill-btn";
      rmBtn.textContent = "×";
      rmBtn.title = `Remove ${item.name}`;
      rmBtn.setAttribute("aria-label", `Remove ${item.name}`);
      rmBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        attachedItems.splice(idx, 1);
        renderAttachmentPills();
      });
      pill.appendChild(rmBtn);

      attachmentPillsList.appendChild(pill);
    });
  }

  attachBtn.addEventListener("click", () => {
    closeComposerPlusPopover();
    fileInput.click();
  });

  fileInput.addEventListener("change", (e) => {
    if (e.target.files && e.target.files.length) {
      addFiles(Array.from(e.target.files));
    }
    fileInput.value = "";
  });

  // Chat PDF Ingestion (Vega v2.2)
  const chatAttachPdfBtn = document.getElementById("chat-attach-pdf-btn");
  const chatPdfFileInput = document.getElementById("chat-pdf-file-input");
  if (chatAttachPdfBtn && chatPdfFileInput) {
    chatAttachPdfBtn.addEventListener("click", () => {
      closeComposerPlusPopover();
      chatPdfFileInput.click();
    });
    chatPdfFileInput.addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      chatPdfFileInput.value = "";

      const formData = new FormData();
      formData.append("file", file);
      try {
        if (window.appendNotice) window.appendNotice(`Parsing PDF: ${file.name}...`, "info");
        const res = await fetch("/api/chat/upload_pdf", { method: "POST", body: formData });
        const data = await res.json();
        if (data.status === "ok") {
          if (data.is_scanned && data.images && data.images.length > 0) {
            for (const img of data.images) {
              attachedItems.push({
                id: "att_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
                isImage: true,
                isPdf: false,
                name: img.name,
                mimeType: img.mime_type || "image/png",
                dataUrl: img.data.startsWith("data:") ? img.data : `data:image/png;base64,${img.data}`,
                loaded: true
              });
            }
            renderAttachmentPills();
            if (promptInput) promptInput.focus();
            if (window.appendNotice) window.appendNotice(`✓ Scanned document detected (${file.name}): rendered ${data.images.length} pages as visual images for AI analysis!`, "info");
          } else {
            attachedItems.push({
              id: "att_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
              isPdf: true,
              isImage: false,
              name: `${file.name} (${data.pages || 1}p)`,
              size: file.size,
              loaded: true,
              text: data.text || "",
              links: data.links || [],
              pages: data.pages || 1
            });
            renderAttachmentPills();
            if (promptInput) promptInput.focus();
            if (window.appendNotice) window.appendNotice(`✓ Attached ${file.name} (${data.pages || 1} pages). Ask Vega to summarize or analyze it!`, "info");
          }
        } else {
          if (window.appendNotice) window.appendNotice(`PDF parse failed: ${data.error}`, "warn");
        }
      } catch (err) {
        if (window.appendNotice) window.appendNotice(`PDF upload error: ${err.message}`, "warn");
      }
    });
  }

  if (clearAllAttachmentsBtn) {
    clearAllAttachmentsBtn.addEventListener("click", () => {
      attachedItems = [];
      renderAttachmentPills();
    });
  }

  // Paste multiple screenshots (Ctrl + V) from clipboard
  window.addEventListener("paste", (e) => {
    if (appIsLocked) return;
    const activeEl = document.activeElement;
    if (activeEl && (activeEl.tagName === "INPUT" && activeEl.type === "password" || activeEl.id === "pin-input")) return;
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;

    let imageFiles = [];
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      if (item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          const num = attachedItems.filter(a => a.isImage).length + imageFiles.length + 1;
          const renamedFile = new File([file], `Screenshot ${num}.png`, { type: file.type || "image/png" });
          imageFiles.push(renamedFile);
        }
      }
    }
    if (imageFiles.length > 0) {
      e.preventDefault();
      addFiles(imageFiles);
    }
  });

  // Drag and drop multiple files / screenshots into input area
  const inputCard = document.querySelector(".input-card");
  if (inputContainer) {
    ["dragenter", "dragover"].forEach(evt => {
      inputContainer.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (inputCard) inputCard.classList.add("drag-over");
      });
    });
    ["dragleave", "drop"].forEach(evt => {
      inputContainer.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (inputCard) inputCard.classList.remove("drag-over");
      });
    });
    inputContainer.addEventListener("drop", (e) => {
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        addFiles(Array.from(e.dataTransfer.files));
      }
    });
  }


  // ===================================================
  // GEMINI-STYLE MODEL SWITCHER (Chat Mode)
  // ===================================================
  let VEGA_MODELS = [
    {
      id: "auto",
      provider: "auto",
      model: "auto",
      label: "Auto (Smart Cloud → Local)",
      title: "Auto (Smart Cloud → Local)",
      desc: "Try healthy cloud providers, then use local Ollama if needed.",
      available: true
    },
    {
      id: "gemini-cloud",
      provider: "gemini",
      model: "auto",
      label: "Gemini (Cloud)",
      title: "Gemini (Cloud)",
      desc: "Use the configured Gemini model with its lite-model fallback.",
      available: false
    },
    {
      id: "groq-cloud",
      provider: "groq",
      model: "auto",
      label: "Groq (Cloud)",
      title: "Groq (Cloud)",
      desc: "Use Groq's GPT-OSS 20B and Qwen 3.8 27B models.",
      available: false
    },
    {
      id: "nvidia-cloud",
      provider: "nvidia",
      model: "auto",
      label: "NVIDIA (Cloud)",
      title: "NVIDIA (Cloud)",
      desc: "Use the configured NVIDIA NIM model.",
      available: false
    },
    {
      id: "openrouter-cloud",
      provider: "openrouter",
      model: "auto",
      label: "OpenRouter (Cloud)",
      title: "OpenRouter (Cloud)",
      desc: "Use a configured OpenRouter model.",
      available: false
    },
    {
      id: "cerebras-cloud",
      provider: "cerebras",
      model: "auto",
      label: "Cerebras (Cloud)",
      title: "Cerebras (Cloud)",
      desc: "Use a configured Cerebras model.",
      available: false
    },
    {
      id: "mistral-cloud",
      provider: "mistral",
      model: "auto",
      label: "Mistral (Cloud)",
      title: "Mistral (Cloud)",
      desc: "Use a configured Mistral model.",
      available: false
    },
    {
      id: "cohere-cloud",
      provider: "cohere",
      model: "auto",
      label: "Cohere (Cloud)",
      title: "Cohere (Cloud)",
      desc: "Use the configured Cohere Command model.",
      available: false
    },
    {
      id: "cloudflare-cloud",
      provider: "cloudflare",
      model: "auto",
      label: "Cloudflare (Cloud)",
      title: "Cloudflare (Cloud)",
      desc: "Use the configured Cloudflare Workers AI model.",
      available: false
    },
    {
      id: "zai-cloud",
      provider: "zai",
      model: "auto",
      label: "Z.ai (Cloud)",
      title: "Z.ai (Cloud)",
      desc: "Use the configured Z.ai GLM model.",
      available: false
    },
    {
      id: "ollama-local",
      provider: "ollama",
      model: "auto",
      label: "Local Ollama (Qwen)",
      title: "Local Ollama (Qwen)",
      desc: "Keep this conversation on this laptop with the configured Ollama model.",
      available: true
    }
  ];

  const providerOptionIds = {
    auto: "auto", gemini: "gemini-cloud", groq: "groq-cloud", nvidia: "nvidia-cloud",
    openrouter: "openrouter-cloud", cerebras: "cerebras-cloud", mistral: "mistral-cloud",
    cohere: "cohere-cloud", cloudflare: "cloudflare-cloud", zai: "zai-cloud",
    ollama: "ollama-local", local: "ollama-local"
  };

  function updateBrainTelemetry(modelName) {
    const label = formatModelBadge(modelName) || modelName || "Ready";
    window.vegaLastActiveBrain = label;
  }
  window.updateVegaBrainTelemetry = updateBrainTelemetry;

  function formatModelBadge(model) {
    if (!model) return "";
    const m = String(model).trim();
    if (m.includes("·")) return m;
    const lower = m.toLowerCase();
    if (lower === "groq") return "Auto · Groq";
    if (lower === "nvidia") return "Auto · NVIDIA";
    if (lower === "cohere") return "Auto · Cohere";
    if (lower === "cloudflare") return "Auto · Cloudflare";
    if (lower === "zai" || lower === "z.ai") return "Auto · Z.ai";
    if (lower === "gemini") return "Auto · Gemini";
    if (lower === "openrouter") return "Auto · OpenRouter";
    if (lower === "cloud") return "Auto · Cloud";
    if (lower.startsWith("openrouter:")) return `OpenRouter · ${m.slice(11).trim()}`;
    if (lower.startsWith("cerebras:")) return `Cerebras · ${m.slice(9).trim()}`;
    if (lower.startsWith("mistral:")) return `Mistral · ${m.slice(8).trim()}`;
    if (lower.startsWith("nvidia:")) return `NVIDIA · ${m.slice(7).trim()}`;
    if (lower.startsWith("groq:")) return `Groq · ${m.slice(5).trim()}`;
    if (lower.startsWith("cohere:")) return `Cohere · ${m.slice(7).trim()}`;
    if (lower.startsWith("cloudflare:")) return `Cloudflare · ${m.slice(11).trim()}`;
    if (lower.startsWith("zai:") || lower.startsWith("z.ai:")) return `Z.ai · ${m.split(":")[1].trim()}`;
    if (lower.includes("unavailable")) return m;
    if (lower.includes("command-a") || lower.includes("cohere")) return "Cohere · command-a";
    if (lower.includes("scout") || lower.includes("cloudflare") || lower.includes("@cf/")) return "Cloudflare · llama-4";
    if (lower.includes("glm-") || lower.includes("zai") || lower.includes("z.ai")) return "Z.ai · glm";
    if (lower.includes("qwen3.8")) return "Groq · qwen3.8";
    if (lower.includes("gpt-oss-120b")) return "Groq · gpt-oss-120b";
    if (lower.includes("gpt-oss-20b")) return "Groq · gpt-oss-20b";
    if (lower.includes("llama-3.3-70b")) return "Groq · llama-3.3";
    if (lower.includes("gemini")) return `Gemini · ${m}`;
    if (lower.includes("nemotron") || lower.includes("nvidia")) return "NVIDIA · nemotron";
    if (lower.includes("openrouter")) return `OpenRouter · ${m}`;
    if (lower.includes("cerebras")) return `Cerebras · ${m}`;
    if (lower.includes("mistral")) return `Mistral · ${m}`;
    if (lower.includes("qwen") || lower.includes("ollama")) return "Laptop · qwen";
    return m;
  }

  const chatModelBtn = document.getElementById("chat-model-picker-btn");
  const chatModelLabel = document.getElementById("chat-model-picker-label");
  const chatModelDropdown = document.getElementById("chat-model-dropdown");
  const modelCatalog = VEGA_MODELS.map(model => ({ ...model }));

  let activeChatModelId = localStorage.getItem("vega_chat_model_v2") || "auto";

  function getActiveChatModel() {
    return VEGA_MODELS.find(m => m.id === activeChatModelId) || VEGA_MODELS[0];
  }

  function persistActiveChatModel(model) {
    if (!model || !model.available) return;
    activeChatModelId = model.id;
    localStorage.setItem("vega_chat_model_v2", model.id);
    syncHybridModelSelect(model);
    updateBrainTelemetry(`Waiting · ${model.provider === "auto" ? "Auto route" : model.label}`);
    fetch("/api/settings/update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        key: "chat_model",
        value: {
          id: model.id,
          provider: model.provider,
          model: model.model
        }
      })
    }).catch(err => console.error("Chat model persistence failed:", err));
  }

  function syncHybridModelSelect(model) {
    if (!model) return;
    [hybridModelSelect].filter(Boolean).forEach(select => {
      select.replaceChildren(...VEGA_MODELS.map(item => {
        const option = new Option(item.label, item.id);
        option.disabled = !item.available;
        if (!item.available) option.title = item.desc;
        return option;
      }));
      select.value = model.id;
    });
    window.vegaSelectedModel = model;
    window.dispatchEvent(new CustomEvent("vega:model-mode", { detail: model }));
  }

  function handleBrainSelectChange(event) {
      const model = VEGA_MODELS.find(m => m.id === event.target.value);
      if (!model || !model.available) return;
      persistActiveChatModel(model);
      renderChatModelDropdown();
  }

  [hybridModelSelect].filter(Boolean).forEach(select => {
    select.addEventListener("change", handleBrainSelectChange);
  });

  function applyBrainContract(status) {
    if (!status || !Array.isArray(status.brain_options)) return;
    if (status.active_cloud_provider) window.vegaActiveCloudProvider = status.active_cloud_provider;
    const configured = new Set(status.configured_providers || []);
    const states = status.provider_states || {};
    const keysMap = status.keys || {};
    const hasAnyCloudKey =
      status.has_cloud_key === true ||
      configured.size > 0 ||
      Object.entries(keysMap).some(([k, v]) => k !== "telegram" && Boolean(v));
    const enabledProviders = new Set(status.brain_options);
    VEGA_MODELS = modelCatalog.filter(model =>
      !["cerebras", "mistral", "cohere", "cloudflare", "zai"].includes(model.provider) || enabledProviders.has(model.provider)
    ).map(model => {
      const item = { ...model };
      let hint = "";
      if (item.provider === "ollama" || item.provider === "local") {
        item.available = true;
      } else if (item.provider === "auto") {
        item.available = true;
        if (!hasAnyCloudKey) hint = " · no key";
      } else {
        const configuredKey = configured.has(item.provider) || Boolean(keysMap[item.provider]);
        let state = states[item.provider] || (configuredKey ? "configured" : "nokey");
        if (configuredKey && state === "nokey") state = "configured";
        const blocked = ["nokey", "invalid"].includes(state);
        if (state === "nokey") hint = " · no key";
        else if (state === "invalid") hint = " · invalid key";
        else if (state === "limit") hint = " · rate limited";
        item.available = !blocked;
      }
      item.label = model.label + hint;
      item.title = model.title + hint;
      if (hint) item.desc = model.desc + ` Provider status: ${hint.slice(3)}.`;
      if (item.provider === "gemini") {
        const primary = status.gemini_model;
        const lite = status.gemini_lite_model;
        if (primary) item.desc = `Uses ${primary}${lite ? ` with ${lite} as the lite fallback` : ""}.`;
      }
      return item;
    });

    const saved = localStorage.getItem("vega_chat_model_v2");
    const stored = status.chat_model || {};
    const legacyProviders = {
      "gemini-38-flash": "gemini", gemini: "gemini", groq: "groq", nvidia: "nvidia",
      openrouter: "openrouter", cerebras: "cerebras", mistral: "mistral",
      cohere: "cohere", cloudflare: "cloudflare", zai: "zai",
      ollama: "ollama", local: "ollama"
    };
    const requested = saved || stored.id || providerOptionIds[stored.provider] || "auto";
    const requestedProvider = legacyProviders[requested] || stored.provider;
    let selected = VEGA_MODELS.find(model => model.id === requested)
      || VEGA_MODELS.find(model => model.provider === requestedProvider)
      || VEGA_MODELS[0];
    if (!selected.available) selected = VEGA_MODELS[0];
    activeChatModelId = selected.id;
    if (saved) localStorage.setItem("vega_chat_model_v2", selected.id);
    syncHybridModelSelect(selected);
    const activeLabel = (selected.id === "auto" && (!status.active_model || status.active_model === "Ready"))
      ? `Auto · ${status.active_cloud_provider || "Cloud"}`
      : (status.active_model || "Ready");
    updateBrainTelemetry(activeLabel);
    renderChatModelDropdown();
  }

  function refreshBrainContract() {
    fetch("/api/status").then(r => r.json()).then(applyBrainContract).catch(() => {});
  }
  refreshBrainContract();
  window.addEventListener("vega:unlocked", refreshBrainContract);
  window.addEventListener("vega:provider-keys-changed", refreshBrainContract);

  const popoverNetworkMode = document.getElementById("popover-network-mode");

  async function loadNetworkMode() {
    if (window.isUnlocked && !window.isUnlocked()) return;
    try {
      const res = await fetch("/api/settings/network-mode");
      if (res.ok) {
        const data = await res.json();
        const mode = data.network_mode || "auto";
        if (popoverNetworkMode) popoverNetworkMode.value = mode;
      }
    } catch (e) {
      console.warn("Could not load network mode", e);
    }
  }

  async function updateNetworkMode(newMode) {
    try {
      if (popoverNetworkMode) popoverNetworkMode.value = newMode;
      await fetch("/api/settings/network-mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: newMode })
      });
    } catch (e) {
      console.warn("Could not save network mode", e);
    }
  }

  if (popoverNetworkMode) {
    popoverNetworkMode.addEventListener("change", (e) => updateNetworkMode(e.target.value));
  }
  loadNetworkMode();

  function renderChatModelDropdown() {
    if (!chatModelDropdown) return;
    const current = getActiveChatModel();
    if (chatModelLabel) chatModelLabel.textContent = current.label;

    let html = "";
    VEGA_MODELS.forEach(m => {
      const isSelected = m.id === current.id;
      html += `
        <div class="model-picker-item ${isSelected ? "selected" : ""} ${m.available ? "" : "disabled"}" data-chat-model-id="${m.id}" role="menuitem" aria-disabled="${!m.available}" tabindex="${m.available ? "0" : "-1"}" title="${m.desc}">
          <div class="model-picker-check">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>
          </div>
          <div class="model-picker-text">
            <div class="model-picker-title">${m.title}</div>
            <div class="model-picker-desc">${m.desc}</div>
          </div>
        </div>
      `;
    });
    html += `
      <div class="model-picker-divider"></div>
      <div class="model-picker-footer" id="chat-model-manage-keys">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
        <span>Manage Keys & Local Models</span>
      </div>
    `;
    chatModelDropdown.innerHTML = html;

    chatModelDropdown.querySelectorAll(".model-picker-item").forEach(el => {
      el.addEventListener("click", () => {
        const mid = el.dataset.chatModelId;
        if (mid) {
          const model = VEGA_MODELS.find(m => m.id === mid);
          if (model && model.available) {
            persistActiveChatModel(model);
            syncHybridModelSelect(model);
          } else {
            return;
          }

          syncHybridModelSelect(getActiveChatModel());
          renderChatModelDropdown();
          closeChatModelDropdown();
        }
      });
    });

    const manageBtn = chatModelDropdown.querySelector("#chat-model-manage-keys");
    if (manageBtn) {
      manageBtn.addEventListener("click", () => {
        closeChatModelDropdown();
        if (settingsModal) {
          settingsModal.classList.remove("hidden");
          const keysTab = document.querySelector('[data-tab="keys"]');
          if (keysTab) keysTab.click();
        }
      });
    }
  }

  function toggleChatModelDropdown() {
    if (!chatModelDropdown) return;
    const isHidden = chatModelDropdown.classList.contains("hidden");
    if (isHidden) {
      renderChatModelDropdown();
      chatModelDropdown.classList.remove("hidden");
      if (chatModelBtn) {
        chatModelBtn.classList.add("active");
        chatModelBtn.setAttribute("aria-expanded", "true");
      }
    } else {
      closeChatModelDropdown();
    }
  }

  function closeChatModelDropdown() {
    if (!chatModelDropdown) return;
    chatModelDropdown.classList.add("hidden");
    if (chatModelBtn) {
      chatModelBtn.classList.remove("active");
      chatModelBtn.setAttribute("aria-expanded", "false");
    }
  }

  if (chatModelBtn) {
    chatModelBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleChatModelDropdown();
    });
  }

  document.addEventListener("click", (e) => {
    if (chatModelDropdown && !chatModelDropdown.classList.contains("hidden")) {
      if (!chatModelDropdown.contains(e.target) && !chatModelBtn.contains(e.target)) {
        closeChatModelDropdown();
      }
    }
  });

  if (!VEGA_MODELS.some(model => model.id === activeChatModelId)) activeChatModelId = "auto";
  syncHybridModelSelect(getActiveChatModel());
  renderChatModelDropdown();

  // Prompts Library Modal
  promptsBtn.addEventListener("click", () => {
    closeComposerPlusPopover();
    promptsModal.classList.remove("hidden");
  });

  // Composer + Popover & Quick Tools
  if (composerPlusBtn && composerPlusPopover) {
    composerPlusBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = composerPlusPopover.classList.contains("hidden");
      composerPlusPopover.classList.toggle("hidden", !willOpen);
      composerPlusBtn.setAttribute("aria-expanded", String(willOpen));
    });
    document.addEventListener("click", (e) => {
      if (!composerPlusPopover.classList.contains("hidden")
          && !composerPlusPopover.contains(e.target)
          && !composerPlusBtn.contains(e.target)) {
        closeComposerPlusPopover();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeComposerPlusPopover();
    });
  }
  if (composerDeepThinkBtn) {
    composerDeepThinkBtn.addEventListener("click", () => {
      deepThinkActive = !deepThinkActive;
      renderComposerActiveChips();
      closeComposerPlusPopover();
      if (promptInput) promptInput.focus();
    });
  }
  if (composerCaptureScreenBtn) {
    composerCaptureScreenBtn.addEventListener("click", () => {
      closeComposerPlusPopover();
      handleSendWithText("What's on my screen right now?");
    });
  }
  closePromptsModalBtn.addEventListener("click", () => promptsModal.classList.add("hidden"));
  promptsModal.addEventListener("click", (e) => {
    if (e.target === promptsModal) promptsModal.classList.add("hidden");
  });

  document.querySelectorAll(".prompts-grid .prompt-card").forEach(card => {
    card.addEventListener("click", () => {
      const pText = card.dataset.prompt;
      if (pText) {
        promptInput.value = pText;
        promptInput.focus();
        promptInput.style.height = "auto";
        promptInput.style.height = Math.min(promptInput.scrollHeight, 160) + "px";
        promptsModal.classList.add("hidden");
      }
    });
  });

  // Summaries Modal
  closeSummariesModalBtn.addEventListener("click", () => summariesModal.classList.add("hidden"));
  summariesModal.addEventListener("click", (e) => {
    if (e.target === summariesModal) summariesModal.classList.add("hidden");
  });

  document.getElementById("sum-action-news").addEventListener("click", () => {
    summariesModal.classList.add("hidden");
    handleSendWithText("Summarize today's top news headlines.");
  });

  document.getElementById("sum-action-tech").addEventListener("click", () => {
    summariesModal.classList.add("hidden");
    handleSendWithText("Summarize the latest tech news headlines.");
  });

  document.getElementById("sum-action-internships").addEventListener("click", () => {
    summariesModal.classList.add("hidden");
    handleSendWithText("Summarize the latest DevOps and Cloud internship opportunities.");
  });

  document.getElementById("sum-action-diary").addEventListener("click", () => {
    summariesModal.classList.add("hidden");
    handleSendWithText("Summarize what I wrote in my diary today.");
  });

  // 4 Starter Cards (Click & Keyboard Accessible)
  const bindStarterCard = (id, fn) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("click", fn);
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fn();
      }
    });
  };
  bindStarterCard("card-briefing", () => {
    handleSendWithText("Summarize my day and check my upcoming tasks.");
  });
  bindStarterCard("card-python", () => {
    handleSendWithText("Scan India tech internships for SWE, Cloud, and DevOps.");
  });
  bindStarterCard("card-tenglish", () => {
    handleSendWithText("Show my Lab Log progress for today.");
  });
  bindStarterCard("card-lablog", () => {
    handleSendWithText("Find my resume on this PC.");
  });

  // Sidebar Daily Items
  const dailyHubModal = document.getElementById("daily-hub-modal");
  const openAppsHubBtn = document.getElementById("open-apps-hub-btn");
  const railAppsBtn = document.getElementById("rail-apps-btn");
  const closeDailyHubBtn = document.getElementById("close-daily-hub-btn");

  const showDailyHub = () => {
    if (dailyHubModal) dailyHubModal.classList.remove("hidden");
  };
  const hideDailyHub = () => {
    if (dailyHubModal) dailyHubModal.classList.add("hidden");
  };

  if (openAppsHubBtn) openAppsHubBtn.addEventListener("click", showDailyHub);
  if (railAppsBtn) railAppsBtn.addEventListener("click", showDailyHub);
  if (closeDailyHubBtn) closeDailyHubBtn.addEventListener("click", hideDailyHub);
  if (dailyHubModal) {
    dailyHubModal.addEventListener("click", (e) => {
      if (e.target === dailyHubModal) hideDailyHub();
    });
  }

  // Mini Pill: collapse the dashboard into Vega's always-on-top floating pill
  const miniPillBtn = document.getElementById("mini-pill-btn");
  if (miniPillBtn) {
    miniPillBtn.type = "button";
    miniPillBtn.addEventListener("click", async () => {
      try {
        const response = await fetch("/api/pill/show", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ collapse_main: true })
        });
        const result = await response.json();
        if (!response.ok || !result.ok || !result.pill_visible) {
          throw new Error(result.error || `Server returned ${response.status}`);
        }
        updateStatusBadge("Floating pill is up", "ready");
      } catch (err) {
        console.error("Mini Pill failed to open:", err);
        const message = err && err.message ? err.message : String(err);
        if (window.appendNotice) window.appendNotice(`Mini Pill couldn't open: ${message}`, "warn");
        updateStatusBadge("Mini Pill unavailable", "warn");
        setTimeout(() => updateStatusBadge(readyText, "ready"), 3500);
      }
    });
  }

  // Quick Settings Popover Toggle
  const quickSettingsBtn = document.getElementById("quick-settings-btn");
  const quickSettingsPopover = document.getElementById("quick-settings-popover");

  if (quickSettingsBtn && quickSettingsPopover) {
    quickSettingsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      quickSettingsPopover.classList.toggle("hidden");
    });
    document.addEventListener("click", (e) => {
      if (!quickSettingsPopover.contains(e.target) && e.target !== quickSettingsBtn) {
        quickSettingsPopover.classList.add("hidden");
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        quickSettingsPopover.classList.add("hidden");
        hideDailyHub();
      }
    });
  }

  // Expand sidebar when search box is clicked in collapsed rail state
  if (chatSearch && chatSearch.parentElement) {
    chatSearch.parentElement.addEventListener("click", () => {
      if (sidebar && sidebar.classList.contains("collapsed")) {
        toggleSidebarCollapsed(false);
        setTimeout(() => chatSearch.focus(), 150);
      }
    });
  }

  const dailyLablog = document.getElementById("daily-lablog");
  if (dailyLablog) dailyLablog.addEventListener("click", () => { hideDailyHub(); window.VegaLabLog.open(); });

  const dailyNews = document.getElementById("daily-news");
  if (dailyNews) dailyNews.addEventListener("click", () => {
    hideDailyHub();
    handleSendWithText("What are the top news headlines today?");
  });

  const dailyTech = document.getElementById("daily-tech");
  if (dailyTech) dailyTech.addEventListener("click", () => {
    hideDailyHub();
    openRightPanelTab("tech");
    loadTechNews();
  });

  const dailyInternships = document.getElementById("daily-internships");
  if (dailyInternships) dailyInternships.addEventListener("click", () => {
    hideDailyHub();
    openRightPanelTab("internships");
    loadInternships();
  });

  const dailyWeather = document.getElementById("daily-weather");
  if (dailyWeather) dailyWeather.addEventListener("click", () => {
    hideDailyHub();
    handleSendWithText("What's the weather in Chennai?");
  });

  const dailyTasks = document.getElementById("daily-tasks");
  if (dailyTasks) dailyTasks.addEventListener("click", () => {
    hideDailyHub();
    handleSendWithText("Show my upcoming tasks.");
  });

  const dailyReminders = document.getElementById("daily-reminders");
  if (dailyReminders) dailyReminders.addEventListener("click", () => {
    hideDailyHub();
    handleSendWithText("Show my reminders.");
  });

  const dailyDiary = document.getElementById("daily-diary");
  if (dailyDiary) dailyDiary.addEventListener("click", () => {
    hideDailyHub();
    handleSendWithText("Open my diary.");
  });

  const dailySummaries = document.getElementById("daily-summaries");
  if (dailySummaries) dailySummaries.addEventListener("click", () => {
    hideDailyHub();
    summariesModal.classList.remove("hidden");
  });

  // Workspace Mode Switching (Chat | Career | Lab)
  let currentAppMode = "chat";
  function setAppMode(mode) {
    const quickSettingsPopover = document.getElementById("quick-settings-popover");
    if (quickSettingsPopover) quickSettingsPopover.classList.add("hidden");

    if (mode === "agent" || mode === "work") mode = "career";
    currentAppMode = mode;

    const lablogPage = document.getElementById("lablog-page");
    if (lablogPage) lablogPage.classList.add("hidden");

    const isChat = mode === "chat";
    const isCareer = mode === "career" || mode === "work";
    const isPractice = mode === "practice";

    if (modeChatTab) {
      modeChatTab.classList.toggle("active", isChat);
      modeChatTab.setAttribute("aria-selected", String(isChat));
    }
    if (modeCareerTab) {
      modeCareerTab.classList.toggle("active", isCareer);
      modeCareerTab.setAttribute("aria-selected", String(isCareer));
    }
    if (modePracticeTab) {
      modePracticeTab.classList.toggle("active", isPractice);
      modePracticeTab.setAttribute("aria-selected", String(isPractice));
    }
    if (sidebarFlashcardsBtn && !isPractice) {
      sidebarFlashcardsBtn.classList.remove("active");
    }
    if (messagesContainer) messagesContainer.classList.toggle("hidden", !isChat);
    if (inputContainer) inputContainer.classList.toggle("hidden", !isChat);
    if (meetingNoteBanner) meetingNoteBanner.classList.toggle("hidden", !isChat);
    if (careerWorkspace) careerWorkspace.classList.toggle("hidden", !isCareer);
    if (practiceWorkspace) practiceWorkspace.classList.toggle("hidden", !isPractice);

    // Hybrid Brain automatic model routing
    if (hybridModelSelect) {
      if (isCareer) {
        const careerModel = VEGA_MODELS.find(m => m.provider === "gemini" && m.available);
        if (careerModel) persistActiveChatModel(careerModel);
      }
    }

    window.setAppMode = setAppMode;
    window.getAppMode = () => currentAppMode;

    // Hide Daily Hub and Chat-specific header controls in Career and Practice modes
    if (!isChat) {
      if (rightPanel) rightPanel.classList.add("collapsed");
      if (toggleRightPanelBtn) toggleRightPanelBtn.classList.add("hidden");
      if (currentChatTitle) currentChatTitle.classList.add("hidden");
      if (pinChatBtn) pinChatBtn.classList.add("hidden");
      if (modelBadge) modelBadge.classList.add("hidden");
    } else {
      if (toggleRightPanelBtn) toggleRightPanelBtn.classList.remove("hidden");
      if (currentChatTitle) currentChatTitle.classList.remove("hidden");
      if (pinChatBtn) pinChatBtn.classList.remove("hidden");
      if (modelBadge) modelBadge.classList.remove("hidden");
    }

    if (isCareer && window.VegaCareer && window.VegaCareer.loadJobs) {
      window.VegaCareer.loadJobs();
    }
    if (isPractice && window.VegaPracticeLab) {
      if (window.VegaPracticeLab.onActivated) window.VegaPracticeLab.onActivated();
    }
  }
  window.setAppMode = setAppMode;
  window.getAppMode = () => currentAppMode;

  if (modeChatTab) modeChatTab.addEventListener("click", () => setAppMode("chat"));
  if (modeCareerTab) modeCareerTab.addEventListener("click", () => setAppMode("career"));
  if (modePracticeTab) modePracticeTab.addEventListener("click", () => setAppMode("practice"));
  if (sidebarMeetingNoteBtn && meetingNoteBtn) {
    sidebarMeetingNoteBtn.addEventListener("click", () => meetingNoteBtn.click());
  }
  if (sidebarFlashcardsBtn) {
    sidebarFlashcardsBtn.addEventListener("click", () => {
      setAppMode("practice");
      const fcTab = document.querySelector('.practice-subtab-btn[data-lab-tab="flashcards"]');
      if (fcTab) fcTab.click();
      if (modePracticeTab) modePracticeTab.classList.remove("active");
      sidebarFlashcardsBtn.classList.add("active");
    });
  }
  if (popoverOpenSettingsBtn) {
    popoverOpenSettingsBtn.addEventListener("click", () => {
      const pop = document.getElementById("quick-settings-popover");
      if (pop) pop.classList.add("hidden");
      if (settingsModal) settingsModal.classList.remove("hidden");
    });
  }

  const practiceNavChat = document.getElementById("practice-nav-chat");
  if (practiceNavChat) practiceNavChat.addEventListener("click", () => setAppMode("chat"));
  const practiceNavWork = document.getElementById("practice-nav-work") || document.getElementById("practice-nav-agent");
  if (practiceNavWork) practiceNavWork.addEventListener("click", () => setAppMode("work"));

  const dailyAgentTasks = document.getElementById("daily-agent-tasks");
  if (dailyAgentTasks) {
    dailyAgentTasks.addEventListener("click", () => {
      hideDailyHub();
      setAppMode("career");
    });
  }
  const dailyPracticeLab = document.getElementById("daily-practice-lab");
  if (dailyPracticeLab) {
    dailyPracticeLab.addEventListener("click", () => {
      hideDailyHub();
      setAppMode("practice");
    });
  }
  const settingsOpenAgents = document.getElementById("settings-open-agents");
  if (settingsOpenAgents) {
    settingsOpenAgents.addEventListener("click", () => {
      settingsModal.classList.add("hidden");
      setAppMode("career");
    });
  }

  // Project Creation
  document.getElementById("add-project-btn").addEventListener("click", () => {
    const name = prompt("Enter project name (e.g., Cloud DevOps, Assignments):");
    if (!name || !name.trim()) return;
    const notes = prompt("Project context or notes for Vega (optional):") || "";
    fetch("/api/project/new", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim(), notes: notes.trim() })
    }).then(r => r.json()).then(res => {
      if (res && res.ok) {
        loadProjects();
      }
    });
  });

  function loadProjects() {
    if (window.appIsLocked || (window.isUnlocked && !window.isUnlocked())) return;
    const fetchFn = window.apiFetch || fetch;
    fetchFn("/api/projects")
      .then(r => r.json())
      .then(projs => {
        const container = document.getElementById("projects-list-container");
        if (!container) return;
        container.innerHTML = "";
        if (!Array.isArray(projs)) {
          if (projs && projs.locked) {
            container.innerHTML = `<div style="padding:8px 10px; color:var(--text-muted); font-size:12px; display:flex; flex-direction:column; gap:6px; align-items:flex-start;">
              <span>Unlock Vega to view projects.</span>
              <button type="button" class="mini-btn unlock-vega-btn" onclick="window.showLockScreen && window.showLockScreen()">Unlock Vega</button>
            </div>`;
          } else {
            container.textContent = "Projects are temporarily unavailable.";
          }
          return;
        }
        if (projs.length === 0) {
          container.innerHTML = `<div style="padding:6px 10px; color:var(--text-muted); font-size:12px;">No custom projects</div>`;
          return;
        }
        projs.forEach(p => {
          const item = document.createElement("div");
          item.className = "daily-item";
          const safeName = (p.name || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
          item.innerHTML = `
            <span class="daily-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M3 5h7l2 2h9v13H3zM3 9h18"/></svg></span>
            <span style="flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${safeName}</span>
          `;
          item.onclick = () => {
            handleSendWithText(`In our project '${p.name}', let's work on our tasks.`);
          };
          container.appendChild(item);
        });
      })
      .catch(() => {
        const container = document.getElementById("projects-list-container");
        if (container) container.textContent = "Projects are temporarily unavailable.";
      });
  }

  window.loadProjects = loadProjects;

  function handleSendWithText(t) {
    if (window.VegaLabLog) window.VegaLabLog.close();
    setAppMode("chat");
    promptInput.value = t;
    handleSend();
  }
  window.handleSendWithText = handleSendWithText;

  // Send Message Logic with SSE Streaming
  async function handleSend(spoken) {
    let text = promptInput.value.trim();
    if ((!text && attachedItems.length === 0) || isGenerating || isSending) return;
    if (appIsLocked) { showLockScreen(); return; }

    const originalInputText = promptInput.value;
    const currentAttachments = [...attachedItems];
    if (currentAttachments.some(item => !item.loaded || item.error)) {
      window.appendNotice("Wait for attached files to finish reading. Remove and reattach any file that failed to read.", "warn");
      return;
    }
    attachedItems = [];
    renderAttachmentPills();

    // If user attached files/screenshots but didn't type text, provide a sensible default prompt
    if (!text) {
      const imgCount = currentAttachments.filter(a => a.isImage).length;
      const fileCount = currentAttachments.length - imgCount;
      if (imgCount > 0 && fileCount === 0) {
        text = imgCount === 1 ? "Please look at this screenshot and explain what it shows / help me." : `Please look at these ${imgCount} screenshots and explain what they show / help me.`;
      } else if (fileCount > 0 && imgCount === 0) {
        text = fileCount === 1 ? "Please review this attached file." : `Please review these ${fileCount} attached files.`;
      } else {
        text = "Please review the attached screenshots and files.";
      }
    }

    let imagesForBackend = [];
    let fileTextBlocks = [];
    let shownBadges = [];

    for (const att of currentAttachments) {
      if ((att.isImage || att.isPdf) && att.dataUrl) {
        imagesForBackend.push({
          name: att.name,
          mime_type: att.mimeType,
          data: att.dataUrl
        });
        shownBadges.push(`${att.isImage ? "Image" : "PDF"} · ${att.name}`);
      } else if (att.text) {
        fileTextBlocks.push(`--- File: ${att.name} ---\n${att.text}\n-----------------------`);
        shownBadges.push(`File · ${att.name}`);
      }
    }

    let fullPrompt = text;
    if (fileTextBlocks.length > 0) {
      fullPrompt = fileTextBlocks.join("\n\n") + "\n\n" + text;
    }
    if (deepThinkActive) {
      fullPrompt = "Think carefully step-by-step before answering:\n\n" + fullPrompt;
    }

    let shown = text;
    if (shownBadges.length > 0) {
      shown = shownBadges.join("  ") + "\n" + text;
    }

    promptInput.value = "";
    transcriptReviewActive = false;
    promptInput.style.height = "auto";
    syncComposerTypingState();
    welcomeScreen.style.display = "none";
    if (chatMain) chatMain.classList.remove("is-new-chat");

    const youRow = appendMessage("you", currentAttachments.length > 0 ? text : shown, null, null, null, currentAttachments);

    isGenerating = true;
    isSending = true;
    syncComposerWave();
    if (sendTimeoutTimer) clearTimeout(sendTimeoutTimer);
    sendTimeoutTimer = setTimeout(() => {
      if (isGenerating || isSending) {
        console.warn("Chat generation safety timeout (90s) reached; resetting send lock.");
        recoverStuckChatSend("90s timeout safety guard triggered");
      }
    }, 90000);
    updateStatusBadge("Thinking...", "thinking");
    stopContainer.classList.remove("hidden");

    currentStreamingElement = createAssistantBubble();
    messagesList.appendChild(currentStreamingElement);
    scrollToBottom();

    abortController = new AbortController();

    try {
      if (window.VegaAudioManager) await window.VegaAudioManager.stopAllSpeech(false);
      else await fetch("/api/voice/stop", { method: "POST" }).catch(() => null);
      const response = await window.apiFetch("/api/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: fullPrompt,
          shown: shown,
          mode: "chat",
          surface: "chat",
          chat_id: activeChatId,
          spoken: spoken === true,
          images: imagesForBackend,
          provider: getActiveChatModel().provider,
          model: getActiveChatModel().model
        }),
        signal: abortController.signal
      });

      if (response.status === 423) {
        if (currentStreamingElement) {
          currentStreamingElement.remove();
          currentStreamingElement = null;
        }
        if (youRow) youRow.remove();
        promptInput.value = originalInputText || text;
        if (currentAttachments.length > 0) {
          attachedItems = currentAttachments;
          renderAttachmentPills();
        }
        appIsLocked = true;
        window.appIsLocked = true;
        updateStatusBadge("Locked", "locked");
        const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
        if (composerCaption) composerCaption.textContent = "Vega is locked — unlock to continue.";
        showLockScreen();
        appendLockNotice("Vega locked automatically due to inactivity — unlock to continue.");
        return;
      }

      if (!response.ok) throw new Error("HTTP error " + response.status);

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let fullText = "";
      let sourceLabel = "Vega";
      let lastModel = "";
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split("\n\n");
        buffer = events.pop();  // a half-received event waits for the next piece

        for (const ev of events) {
          const line = ev.split("\n").find(l => l.startsWith("data: "));
          if (!line) continue;
          let data;
          try { data = JSON.parse(line.substring(6)); } catch (e) { continue; }
          if (data.token) {
            fullText = data.full || fullText;
            sourceLabel = data.source_label || sourceLabel;
            updateStreamingBubble(fullText, sourceLabel);
          } else if (data.done) {
            fullText = data.text || fullText;
            sourceLabel = data.source_label || sourceLabel;
            if (data.model) lastModel = data.model;
            if (data.model) updateBrainTelemetry(data.model);
            if (data.nosave && youRow && /^[A-Za-z0-9]{4,12}$/.test(text)) youRow.remove();  // never show a PIN
            finalizeAssistantBubble(fullText, sourceLabel, lastModel);
            if (data.jarvis_task) renderJarvisTaskCard(data.jarvis_task);
            if (data.open_tab === "lablog" && window.VegaLabLog) window.VegaLabLog.open();
            if (data.resume_draft) {
              if (activeResumeSession) {
                activeResumeSession.draft_json = data.resume_draft;
                renderLiveResumeDraftBar(activeResumeSession);
              } else {
                checkActiveResumeSession(activeChatId);
              }
            }
          }
        }
      }

      finalizeAssistantBubble(fullText, sourceLabel, lastModel);
      refreshChatList();
      checkSystemStatus();
    } catch (err) {
      if (err.name !== "AbortError") {
        if (err.message && (err.message.includes("423") || err.message.includes("Locked"))) {
          if (currentStreamingElement) {
            currentStreamingElement.remove();
            currentStreamingElement = null;
          }
          if (youRow) youRow.remove();
          promptInput.value = originalInputText || text;
          if (currentAttachments.length > 0) {
            attachedItems = currentAttachments;
            renderAttachmentPills();
          }
          appIsLocked = true;
          window.appIsLocked = true;
          updateStatusBadge("Locked", "locked");
          const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
          if (composerCaption) composerCaption.textContent = "Vega is locked — unlock to continue.";
          showLockScreen();
          appendLockNotice("Vega locked automatically due to inactivity — unlock to continue.");
        } else {
          finalizeAssistantBubble("Error contacting Vega: " + err.message, "Offline");
        }
      }
    } finally {
      finishStreaming();
      if (appIsLocked) {
        updateStatusBadge("Locked", "locked");
        const composerCaption = document.getElementById("composer-caption") || document.querySelector(".input-caption");
        if (composerCaption) composerCaption.textContent = "Vega is locked — unlock to continue.";
      } else {
        updateStatusBadge(readyText, "ready");
      }
    }
  }

  // Inline Jarvis Task Card rendering
  function renderJarvisTaskCard(task) {
    if (!task || !task.task_id) return;
    if (task.status === "running") activeJarvisTasks.add(task.task_id);
    else activeJarvisTasks.delete(task.task_id);
    syncComposerWave();
    const cardId = `jarvis-card-${task.task_id}`;
    let card = document.getElementById(cardId);

    const isMutating = task.mode === "mutating";
    const statusClass = task.status || "running";
    const statusLabel = task.status === "awaiting_approval"
      ? "Needs Approval"
      : task.status === "completed"
        ? "Completed"
        : task.status === "failed"
          ? "Failed"
          : task.status === "cancelled"
            ? "Cancelled"
            : "Running";

    const wsBasename = (task.workspace || "").split(/[\\/]/).pop() || task.workspace || "workspace";

    if (!card) {
      card = document.createElement("div");
      card.id = cardId;
      card.className = `jarvis-task-card ${statusClass}`;
      messagesContainer.appendChild(card);
      messagesContainer.scrollTop = messagesContainer.scrollHeight;
    } else {
      card.className = `jarvis-task-card ${statusClass}`;
    }

    let actionsHtml = "";
    if (task.status === "awaiting_approval") {
      actionsHtml = `
        <div class="jarvis-card-actions">
          <button class="jarvis-btn jarvis-btn-approve" id="approve-${task.task_id}">Approve & Run</button>
          <button class="jarvis-btn jarvis-btn-cancel" id="cancel-${task.task_id}">Cancel</button>
        </div>
      `;
    }

    let summaryHtml = "";
    if (task.summary) {
      summaryHtml = `<div class="jarvis-card-summary">✓ ${escapeHtml(task.summary)}</div>`;
    }

    let diffHtml = "";
    if (task.diff_preview) {
      diffHtml = `
        <div class="jarvis-card-diff-toggle" id="toggle-diff-${task.task_id}">View Details / Output ▾</div>
        <pre class="jarvis-card-diff hidden" id="diff-${task.task_id}">${escapeHtml(task.diff_preview)}</pre>
      `;
    }

    card.innerHTML = `
      <div class="jarvis-card-top">
        <div class="jarvis-card-title-wrap">
          <span class="jarvis-card-icon">⚡</span>
          <span class="jarvis-card-title">${isMutating ? "Jarvis Mutation Task" : "Jarvis Background Task"}</span>
          <span class="jarvis-card-workspace">${escapeHtml(wsBasename)}</span>
        </div>
        <span class="jarvis-status-pill ${statusClass}">${statusLabel}</span>
      </div>
      <div class="jarvis-card-prompt">${escapeHtml(task.prompt || "")}</div>
      <div class="jarvis-card-step ${task.status === "awaiting_approval" ? "step-waiting" : ""}">
        ${task.status === "running" ? "⏳" : task.status === "awaiting_approval" ? "⚠️" : "ℹ️"}
        <span>${escapeHtml(task.step || "Processing...")}</span>
      </div>
      ${summaryHtml}
      ${actionsHtml}
      ${diffHtml}
    `;

    // Wire action buttons
    const approveBtn = card.querySelector(`#approve-${task.task_id}`);
    if (approveBtn) {
      approveBtn.addEventListener("click", async () => {
        approveBtn.disabled = true;
        approveBtn.textContent = "Approving...";
        try {
          const res = await fetch(`/api/jarvis/tasks/${task.task_id}/approve`, { method: "POST" });
          const json = await res.json();
          if (json.ok && json.task) renderJarvisTaskCard(json.task);
        } catch (e) {
          console.error("Task approval error:", e);
        }
      });
    }

    const cancelBtn = card.querySelector(`#cancel-${task.task_id}`);
    if (cancelBtn) {
      cancelBtn.addEventListener("click", async () => {
        cancelBtn.disabled = true;
        cancelBtn.textContent = "Cancelling...";
        try {
          const res = await fetch(`/api/jarvis/tasks/${task.task_id}/cancel`, { method: "POST" });
          const json = await res.json();
          if (json.ok && json.task) renderJarvisTaskCard(json.task);
        } catch (e) {
          console.error("Task cancellation error:", e);
        }
      });
    }

    const diffToggle = card.querySelector(`#toggle-diff-${task.task_id}`);
    const diffPre = card.querySelector(`#diff-${task.task_id}`);
    if (diffToggle && diffPre) {
      diffToggle.addEventListener("click", () => {
        diffPre.classList.toggle("hidden");
        diffToggle.textContent = diffPre.classList.contains("hidden")
          ? "View Details / Output ▾"
          : "Hide Details / Output ▴";
      });
    }
  }

  // Appending UI Messages
  function appendMessage(who, text, sourceLabel = null, model = null, timestamp = null, attachments = null) {
    welcomeScreen.style.display = "none";
    if (chatMain) chatMain.classList.remove("is-new-chat");
    const isUser = (who === "you" || who === "user" || who === "human" || who === "me");
    const row = document.createElement("div");
    row.className = `message-row ${isUser ? "user" : "assistant"}`;

    const avatar = document.createElement("div");
    avatar.className = "message-avatar";
    if (isUser) {
      avatar.textContent = "You";
    } else {
      avatar.innerHTML = `<img src="/vega_infinity.svg" alt="Vega" width="26" height="26">`;
    }

    const wrapper = document.createElement("div");
    wrapper.className = "message-content-wrapper";

    const meta = document.createElement("div");
    meta.className = "message-meta";
    const timeStr = timestamp || new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

    if (isUser) {
      meta.innerHTML = `<span>${timeStr}</span>`;
    } else {
      const badgeText = model ? `<span class="message-model-badge" title="${model}">⚡ ${formatModelBadge(model)}</span>` : "";
      meta.innerHTML = `<strong>Vega</strong> <span class="meta-dot">·</span> <span>${timeStr}</span> ${badgeText}`;
    }

    const body = document.createElement("div");
    body.className = "message-body";
    wrapper.appendChild(meta);
    if (isUser) {
      if (attachments && attachments.length > 0) {
        const imgAtts = attachments.filter(a => a.isImage && a.dataUrl);
        if (imgAtts.length > 0) {
          const gallery = document.createElement("div");
          gallery.className = "msg-attachments-gallery";
          imgAtts.forEach(a => {
            const img = document.createElement("img");
            img.className = "msg-attachment-img";
            img.src = a.dataUrl;
            img.alt = a.name;
            img.title = `${a.name} (Click to open full image)`;
            img.addEventListener("click", () => window.open(a.dataUrl, "_blank"));
            gallery.appendChild(img);
          });
          wrapper.appendChild(gallery);
        }

        const fileAtts = attachments.filter(a => !a.isImage);
        if (fileAtts.length > 0) {
          const filesRow = document.createElement("div");
          filesRow.className = "msg-files-badges";
          fileAtts.forEach(a => {
            const badge = document.createElement("div");
            badge.className = "msg-file-badge";
            badge.innerHTML = `<span class="file-type-icon">${a.isPdf ? "PDF" : "FILE"}</span> <span>${escapeHtml(a.name)}</span> <span style="opacity:0.6; font-size:10px;">(${formatBytes(a.size)})</span>`;
            filesRow.appendChild(badge);
          });
          wrapper.appendChild(filesRow);
        }
      }
      if (text) {
        const textDiv = document.createElement("div");
        textDiv.textContent = text;
        body.appendChild(textDiv);
        wrapper.appendChild(body);
      }
    } else {
      body.innerHTML = formatMarkdown(text);
      attachCodeCopyButtons(body);
      wrapper.appendChild(body);
    }

    // Message Actions
    const actions = document.createElement("div");
    actions.className = "message-actions";

    if (who === "you") {
      const editBtn = document.createElement("button");
      editBtn.className = "msg-action-btn";
      editBtn.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m4 16-.8 4.8L8 20l11-11-4-4L4 16Z"/><path d="m13.5 6.5 4 4"/></svg> Edit`;
      editBtn.onclick = () => {
        promptInput.value = text;
        promptInput.focus();
      };
      actions.appendChild(editBtn);
    } else {
      const copyBtn = document.createElement("button");
      copyBtn.className = "msg-action-btn";
      const copyLabelHtml = `<svg width="13" height="13" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy`;
      copyBtn.innerHTML = copyLabelHtml;
      copyBtn.onclick = () => {
        navigator.clipboard.writeText(text);
        copyBtn.textContent = "✓ Copied";
        setTimeout(() => copyBtn.innerHTML = copyLabelHtml, 1500);
      };

      const regenBtn = document.createElement("button");
      regenBtn.className = "msg-action-btn";
      regenBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg> Try again`;
      regenBtn.onclick = () => {
        fetch("/api/regenerate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ chat_id: activeChatId })
        }).then(r => r.json()).then(res => {
          if (res && res.ok && res.prompt) {
            handleSendWithText(res.prompt);
          }
        });
      };

      actions.appendChild(copyBtn);
      actions.appendChild(regenBtn);
    }
    wrapper.appendChild(actions);

    row.appendChild(avatar);
    row.appendChild(wrapper);
    messagesList.appendChild(row);
    scrollToBottom();
    return row;
  }

  function createAssistantBubble() {
    const row = document.createElement("div");
    row.className = "message-row assistant";

    const avatar = document.createElement("div");
    avatar.className = "message-avatar";
    avatar.innerHTML = `<img src="/vega_infinity.svg" alt="Vega" width="26" height="26">`;

    const wrapper = document.createElement("div");
    wrapper.className = "message-content-wrapper";

    const meta = document.createElement("div");
    meta.className = "message-meta";
    meta.innerHTML = `<strong>Vega</strong> <span class="message-source-tag online">Thinking...</span>`;

    const body = document.createElement("div");
    body.className = "message-body";
    body.innerHTML = `<span class="streaming-cursor"></span>`;

    wrapper.appendChild(meta);
    wrapper.appendChild(body);
    row.appendChild(avatar);
    row.appendChild(wrapper);
    return row;
  }

  function updateStreamingBubble(fullText, sourceLabel) {
    if (!currentStreamingElement) return;
    const body = currentStreamingElement.querySelector(".message-body");
    const meta = currentStreamingElement.querySelector(".message-meta");
    const tagClass = (sourceLabel || "").toLowerCase() === "online" ? "online" : "offline";
    meta.innerHTML = `<strong>Vega</strong> <span class="message-source-tag ${tagClass}">${sourceLabel}</span> <span>Streaming...</span>`;
    body.innerHTML = formatMarkdown(fullText) + '<span class="streaming-cursor"></span>';
    attachCodeCopyButtons(body);
    scrollToBottom();
  }

  function finalizeAssistantBubble(fullText, sourceLabel, model = null) {
    if (!currentStreamingElement) return;
    const body = currentStreamingElement.querySelector(".message-body");
    const meta = currentStreamingElement.querySelector(".message-meta");
    const badgeText = model ? `<span class="message-model-badge" title="${model}">⚡ ${formatModelBadge(model)}</span>` : "";
    meta.innerHTML = `<strong>Vega</strong> <span class="meta-dot">·</span> <span>${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span> ${badgeText}`;
    body.innerHTML = formatMarkdown(fullText);
    attachCodeCopyButtons(body);
    scrollToBottom();
  }

  function finishStreaming() {
    isGenerating = false;
    isSending = false;
    syncComposerWave();
    if (sendTimeoutTimer) {
      clearTimeout(sendTimeoutTimer);
      sendTimeoutTimer = null;
    }
    stopContainer.classList.add("hidden");
    if (currentStreamingElement) {
      const cursor = currentStreamingElement.querySelector(".streaming-cursor");
      if (cursor) cursor.remove();
      currentStreamingElement = null;
    }
  }

  function escapeHtml(t) {
    return String(t).replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
  window.escapeHtml = escapeHtml;

  function isSafeMarkdownUrl(href) {
    const value = String(href || "").trim();
    const compact = value.replace(/[\u0000-\u0020]+/g, "").toLowerCase();
    const scheme = compact.match(/^([a-z][a-z0-9+.-]*):/);
    return !scheme || ["http", "https", "mailto"].includes(scheme[1]);
  }

  function formatMarkdown(text) {
    if (window.marked) return window.vegaEnsureMarkdownFormAttributes(marked.parse(text));
    return escapeHtml(text).replace(/\n/g, "<br>");
  }

  function attachCodeCopyButtons(container) {
    container.querySelectorAll("pre code").forEach((codeEl) => {
      const pre = codeEl.parentElement;
      if (pre.parentElement.classList.contains("code-block-container")) return;

      const codeContainer = document.createElement("div");
      codeContainer.className = "code-block-container";

      const header = document.createElement("div");
      header.className = "code-header";

      const lang = (codeEl.className.match(/language-(\w+)/) || [])[1] || "code";
      header.innerHTML = `<span>${lang}</span>`;

      const copyBtn = document.createElement("button");
      copyBtn.className = "copy-btn";
      copyBtn.innerHTML = `Copy code`;
      copyBtn.onclick = () => {
        navigator.clipboard.writeText(codeEl.innerText);
        copyBtn.textContent = "✓ Copied!";
        setTimeout(() => copyBtn.innerHTML = `Copy code`, 1800);
      };

      header.appendChild(copyBtn);
      pre.parentNode.insertBefore(codeContainer, pre);
      codeContainer.appendChild(header);
      codeContainer.appendChild(pre);
    });
  }

  function scrollToBottom() {
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  }

  // Load Chat History
  function loadChat(chatId) {
    if (window.VegaLabLog) window.VegaLabLog.close();
    setAppMode("chat");
    activeChatId = chatId;
    window.activeChatId = chatId;
    messagesList.innerHTML = "";
    fetch("/api/chat/" + chatId)
      .then(r => r.json())
      .then(chat => {
        if (!chat || !chat.messages || chat.messages.length === 0) {
          showWelcome();
          currentChatTitle.textContent = "New Conversation";
          setPinState(false);
        } else {
          welcomeScreen.style.display = "none";
          if (chatMain) chatMain.classList.remove("is-new-chat");
          currentChatTitle.textContent = chat.title || "Conversation";
          setPinState(!!chat.pinned);
          chat.messages.forEach((m) => {
            const t = m.t ? new Date(m.t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : null;
            appendMessage(m.who === "vega" ? "assistant" : "you", (m.who === "phone" ? "Phone: " : "") + (m.text || ""), m.source_label || null, m.model, t);
          });
        }
      })
      .catch(() => showWelcome());

    checkActiveResumeSession(chatId);
  }

  function showWelcome() {
    messagesList.innerHTML = "";
    welcomeScreen.style.display = "block";
    if (chatMain) chatMain.classList.add("is-new-chat");
    currentChatTitle.textContent = "New Conversation";
    setPinState(false);
    hideLiveResumeDraftBar();
  }

  // Resume Co-Builder Live Bar state & handlers
  function renderLiveResumeDraftBar(session) {
    const bar = document.getElementById("live-resume-draft-bar");
    if (!bar || !session) return;
    activeResumeSession = session;
    const draft = session.draft_json || {};

    const roleEl = document.getElementById("resume-draft-role");
    const compEl = document.getElementById("resume-draft-company");
    const chipsEl = document.getElementById("resume-draft-chips");

    if (roleEl) roleEl.textContent = draft.target_role || session.role || "Target Role";
    if (compEl) compEl.textContent = draft.company || session.company || "Company";

    if (chipsEl) {
      const projs = draft.selected_projects || [];
      const skills = draft.skills || {};
      let totalSkills = 0;
      Object.values(skills).forEach(arr => { if (Array.isArray(arr)) totalSkills += arr.length; });

      let chipsHtml = `
        <span class="resume-chip skills-count" title="${totalSkills} ATS targeted skills">${totalSkills} Skills</span>
      `;
      projs.forEach(p => {
        chipsHtml += `<span class="resume-chip proj-chip" title="Selected Project">📁 ${p}</span>`;
      });
      chipsEl.innerHTML = chipsHtml;
    }

    bar.classList.remove("hidden");
  }

  function hideLiveResumeDraftBar() {
    const bar = document.getElementById("live-resume-draft-bar");
    if (bar) bar.classList.add("hidden");
    activeResumeSession = null;
  }

  async function checkActiveResumeSession(chatId) {
    if (!chatId) {
      hideLiveResumeDraftBar();
      return;
    }
    try {
      const res = await fetch("/api/career/resume/session/by-chat/" + encodeURIComponent(chatId));
      if (res.ok) {
        const data = await res.json();
        if (data && data.ok && data.session && data.session.status === "active") {
          renderLiveResumeDraftBar(data.session);
          return;
        }
      }
      hideLiveResumeDraftBar();
    } catch (e) {
      hideLiveResumeDraftBar();
    }
  }

  async function exportResumeSessionPdf(sessionId) {
    const sId = sessionId || (activeResumeSession ? activeResumeSession.session_id : null);
    if (!sId) return;
    const exportBtn = document.getElementById("resume-draft-export-btn");
    if (exportBtn) {
      exportBtn.disabled = true;
      exportBtn.innerHTML = `<span>Exporting...</span>`;
    }
    try {
      const res = await fetch(`/api/career/resume/session/${sId}/export-pdf`, { method: "POST" });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || `HTTP ${res.status}`);
      }
      const data = await res.json();
      if (!data || !data.ok) {
        throw new Error((data && data.error) || "Export returned failure");
      }
      const compName = (activeResumeSession && activeResumeSession.company ? activeResumeSession.company : "Target").replace(/\s+/g, "_");
      const downloadUrl = data.download_url || `/api/career/download_pdf/${data.filename}`;
      const a = document.createElement("a");
      a.href = downloadUrl;
      a.download = data.filename || `Tailored_Resume_${compName}.pdf`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      if (window.appendNotice) window.appendNotice("ATS Tailored PDF exported successfully!", "info");
    } catch (e) {
      if (window.appendNotice) window.appendNotice("PDF export failed: " + e.message, "error");
      else alert("PDF export failed: " + e.message);
    } finally {
      if (exportBtn) {
        exportBtn.disabled = false;
        exportBtn.innerHTML = `
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          <span>Export PDF</span>
        `;
      }
    }
  }

  async function closeResumeSession(sessionId) {
    const sId = sessionId || (activeResumeSession ? activeResumeSession.session_id : null);
    if (!sId) {
      hideLiveResumeDraftBar();
      return;
    }
    try {
      await fetch(`/api/career/resume/session/${sId}/close`, { method: "POST" });
      hideLiveResumeDraftBar();
      if (window.appendNotice) window.appendNotice("Resume Co-Builder session closed.", "info");
    } catch (e) {
      console.error("Failed to close resume session", e);
      hideLiveResumeDraftBar();
    }
  }

  // Hook up Resume Co-Builder buttons
  const resumeExportBtn = document.getElementById("resume-draft-export-btn");
  if (resumeExportBtn) {
    resumeExportBtn.addEventListener("click", () => exportResumeSessionPdf());
  }
  const resumeCloseBtn = document.getElementById("resume-draft-close-btn");
  if (resumeCloseBtn) {
    resumeCloseBtn.addEventListener("click", () => closeResumeSession());
  }

  // Expose to window for career.js and cross-module access
  window.loadChat = loadChat;
  window.renderLiveResumeDraftBar = renderLiveResumeDraftBar;
  window.hideLiveResumeDraftBar = hideLiveResumeDraftBar;
  window.checkActiveResumeSession = checkActiveResumeSession;
  window.exportResumeSessionPdf = exportResumeSessionPdf;
  window.closeResumeSession = closeResumeSession;

  // Refresh Sidebar Chat List
  function refreshChatList() {
    const fetchFn = window.apiFetch || fetch;
    fetchFn("/api/chats")
      .then(r => r.json())
      .then(chats => {
        allChats = Array.isArray(chats) ? chats : [];
        renderCurrentChatList();
      })
      .catch(() => {});
  }

  window.refreshChatList = refreshChatList;

  function renderChatList(chats) {
    chatHistoryContainer.innerHTML = "";
    if (!chats || chats.length === 0) {
      const empty = document.createElement("div");
      empty.style.cssText = "padding:16px 10px; color:var(--text-muted); font-size:12px;";
      empty.textContent = chatSearch.value.trim() ? "No matching chats" : "No chats yet";
      chatHistoryContainer.appendChild(empty);
      return;
    }

    const pinned = [];
    const today = [];
    const yesterday = [];
    const older = [];

    const now = new Date();
    chats.forEach((c) => {
      if (c.pinned) {
        pinned.push(c);
        return;
      }
      const d = (c.updated || c.updated_at) ? new Date(c.updated || c.updated_at) : new Date();
      const diffHours = (now - d) / (1000 * 60 * 60);
      if (diffHours < 24) today.push(c);
      else if (diffHours < 48) yesterday.push(c);
      else older.push(c);
    });

    if (pinned.length) appendChatGroup("Pinned", pinned);
    if (today.length) appendChatGroup("Today", today);
    if (yesterday.length) appendChatGroup("Yesterday", yesterday);
    if (older.length) appendChatGroup("Older", older);
  }

  function appendChatGroup(title, items) {
    const grp = document.createElement("div");
    grp.className = "chat-group-title";
    grp.textContent = title;
    chatHistoryContainer.appendChild(grp);

    items.forEach((c) => {
      const item = document.createElement("div");
      item.className = `chat-item ${c.id === activeChatId ? "active" : ""}`;
      item.innerHTML = `
        <span class="chat-item-title">${c.pinned ? "★ " : ""}${escapeHtml(c.title || "Untitled")}</span>
        <div class="chat-item-actions">
          <button class="chat-action-btn edit" title="Rename" aria-label="Rename"><svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m4 16-.8 4.8L8 20l11-11-4-4L4 16Z"/><path d="m13.5 6.5 4 4"/></svg></button>
          <button class="chat-action-btn del" title="Delete" aria-label="Delete"><svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4h8v2m3 0-1 14H6L5 6m4 4v6m6-6v6"/></svg></button>
        </div>
      `;

      item.querySelector(".chat-item-title").onclick = () => loadChat(c.id);

      item.querySelector(".edit").onclick = (e) => {
        e.stopPropagation();
        const newTitle = prompt("Rename chat:", c.title);
        if (newTitle) {
          fetch("/api/chat/rename", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: c.id, title: newTitle })
          }).then(refreshChatList);
        }
      };

      item.querySelector(".del").onclick = async (e) => {
        e.stopPropagation();
        const ok = await showConfirmModal("Are you sure you want to delete this chat? This action cannot be undone.", {
          title: "Delete Chat",
          confirmText: "Delete",
          cancelText: "Cancel",
          danger: true
        });
        if (ok) {
          safeFetchJson("/api/chat/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: c.id })
          }).then(() => {
            if (activeChatId === c.id) showWelcome();
            refreshChatList();
          }).catch(err => console.error("Delete chat failed:", err));
        }
      };

      chatHistoryContainer.appendChild(item);
    });
  }

  function renderCurrentChatList() {
    const q = chatSearch.value.trim().toLowerCase();
    renderChatList(q ? allChats.filter(c => (c.title || "").toLowerCase().includes(q)) : allChats);
  }

  // Search Filter
  chatSearch.addEventListener("input", renderCurrentChatList);

  // UI Toggles (Sidebar & Right Panel)
  toggleSidebarBtn.addEventListener("click", () => toggleSidebarCollapsed());
  if (sidebarCollapseBtn) sidebarCollapseBtn.addEventListener("click", () => toggleSidebarCollapsed());
  if (sidebarBrand) {
    sidebarBrand.addEventListener("click", () => {
      if (sidebar.classList.contains("collapsed")) toggleSidebarCollapsed(false);
    });
  }
  if (sidebarSearchToggleBtn && sidebarSearchBox) {
    sidebarSearchToggleBtn.addEventListener("click", () => {
      if (sidebar.classList.contains("collapsed")) toggleSidebarCollapsed(false);
      const isHidden = sidebarSearchBox.classList.contains("is-collapsed");
      sidebarSearchBox.classList.toggle("is-collapsed", !isHidden);
      if (isHidden && chatSearch) chatSearch.focus();
    });
  }
  toggleRightPanelBtn.addEventListener("click", () => rightPanel.classList.toggle("collapsed"));
  closePanelBtn.addEventListener("click", () => rightPanel.classList.add("collapsed"));

  function openRightPanelTab(tabName) {
    rightPanel.classList.remove("collapsed");
    document.querySelectorAll(".panel-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
    const btn = document.querySelector(`.panel-tabs .tab-btn[data-tab="${tabName}"]`);
    if (btn) btn.classList.add("active");
    const pane = document.getElementById("tab-" + tabName);
    if (pane) pane.classList.add("active");
  }

  // Right Panel Tab switching
  document.querySelectorAll(".panel-tabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      openRightPanelTab(btn.dataset.tab);
      if (btn.dataset.tab === "lablog") loadLabLog();
      else if (btn.dataset.tab === "tech") loadTechNews();
      else if (btn.dataset.tab === "internships") loadInternships();
    });
  });

  // Settings Modal
  settingsBtn.addEventListener("click", () => settingsModal.classList.remove("hidden"));
  closeSettingsBtn.addEventListener("click", () => settingsModal.classList.add("hidden"));
  settingsModal.addEventListener("click", (e) => {
    if (e.target === settingsModal) settingsModal.classList.add("hidden");
  });

  // Brain Mode Switcher
  document.querySelectorAll(".segmented-control .seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll(".segmented-control .seg-btn").forEach((btn) => btn.classList.remove("active"));
      b.classList.add("active");
      const mode = b.dataset.mode;
      updateModeBadge(mode);
      fetch("/api/settings/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: mode })
      }).then(() => checkSystemStatus());
    });
  });

  // Voice & Wake Toggles
  if (voiceToggle) {
    voiceToggle.addEventListener("change", () => {
      fetch("/api/settings/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: "voice_on", value: voiceToggle.checked })
      })
      .then(r => r.json())
      .then(res => {
        if (res && res.ok) updateSpeakingUI(voiceToggle.checked);
      })
      .catch(() => {});
    });
  }

  wakeToggle.addEventListener("change", () => {
    fetch("/api/settings/update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: "wake_word_on", value: wakeToggle.checked })
    }).then(() => checkSystemStatus());
  });

  cloudSpeechToggle.addEventListener("change", () => {
    cloudSpeechToggle.checked = false;
  });

  if (speechLanguageSelect) {
    speechLanguageSelect.addEventListener("change", () => {
      fetch("/api/settings/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: "voice_language", value: speechLanguageSelect.value })
      }).then(r => r.json()).then(res => {
        setTranscriptionStatus(res && res.ok
          ? `Offline Whisper language: ${speechLanguageSelect.options[speechLanguageSelect.selectedIndex].text} · ${res.speech_model || "local model"}${res.speech_model_ready ? " ready" : " loading from cache"}. Review transcripts before sending.`
          : "Couldn't change the local speech language.", true);
      }).catch(() => {
        setTranscriptionStatus("Couldn't change the local speech language.", true);
      });
    });
  }

  if (speechModelSelect) {
    speechModelSelect.addEventListener("change", () => {
      fetch("/api/settings/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: "telugu_model", value: speechModelSelect.value })
      }).then(r => r.json()).then(res => {
        setTranscriptionStatus(res && res.ok
          ? `Offline multilingual model: ${speechModelSelect.options[speechModelSelect.selectedIndex].text} · ${res.speech_model || "local model"}${res.speech_model_ready ? " ready" : " loading from cache"}. No download or cloud service is used.`
          : (res && res.error) || "Couldn't change the local speech model.", true);
      }).catch(() => {
        setTranscriptionStatus("Couldn't change the local speech model.", true);
      });
    });
  }

  speedSlider.addEventListener("input", (e) => {
    speedVal.textContent = e.target.value + "x";
    fetch("/api/settings/update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: "speech_rate", value: parseFloat(e.target.value) })
    });
  });

  startupToggle.addEventListener("change", () => {
    fetch("/api/settings/startup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: startupToggle.checked })
    });
  });

  // Settings Shortcuts & Folders
  document.getElementById("create-desktop-shortcut-btn").addEventListener("click", () => {
    fetch("/api/settings/desktop_shortcut", { method: "POST" })
      .then(r => r.json())
      .then(res => alert(res.ok ? "Desktop shortcut created!" : "Could not create shortcut."));
  });

  document.getElementById("open-diary-folder-btn").addEventListener("click", () => {
    fetch("/api/open_folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ folder: "diary" })
    });
  });

  document.getElementById("open-docs-folder-btn").addEventListener("click", () => {
    fetch("/api/open_folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ folder: "docs" })
    });
  });


  // Self-Test Button
  const runSelftestBtn = document.getElementById("run-selftest-btn");
  if (runSelftestBtn) {
    runSelftestBtn.addEventListener("click", () => {
      const resultsDiv = document.getElementById("selftest-results");
      runSelftestBtn.textContent = "Running...";
      runSelftestBtn.disabled = true;
      resultsDiv.style.display = "block";
      resultsDiv.textContent = "Running self-test...";
      fetch("/api/selftest")
        .then(r => r.json())
        .then(data => {
          runSelftestBtn.textContent = "Run Self-Test";
          runSelftestBtn.disabled = false;
          if (!data || !data.results) {
            resultsDiv.textContent = "ERROR: No results returned";
            return;
          }
          let html = "";
          let pass = 0, fail = 0;
          data.results.forEach(r => {
            const ok = r.status === "PASS";
            if (ok) pass++; else fail++;
            const color = ok ? "#4ade80" : "#f87171";
            const err = r.error ? " - " + r.error : "";
            html += "<div style=\"color:" + color + "\">" + (ok ? "PASS" : "FAIL") + ": " + r.name + err + "</div>";
          });
          html += "<div style=\"margin-top:6px;color:#888\">Result: " + pass + "/" + (pass+fail) + " passed. Red ones need a look (Hey Vega, Gemini, Ollama, phone).</div>";
          resultsDiv.innerHTML = html;
        })
        .catch(err => {
          runSelftestBtn.textContent = "Run Self-Test";
          runSelftestBtn.disabled = false;
          resultsDiv.textContent = "ERROR: " + err.message;
        });
    });
  }

  // ==========================================
  // LOCK SCREEN, VOICE LOCK & MIC DIAGNOSTIC
  // ==========================================
  const wakeOnlyMeCheck = document.getElementById("wake-only-me-check");
  const testMicBtn = document.getElementById("test-mic-btn");
  const testMicResults = document.getElementById("test-mic-results");
  const testMicStatus = document.getElementById("test-mic-status");
  const testMicLevel = document.getElementById("test-mic-level");
  const testMicHeard = document.getElementById("test-mic-heard");

  function tryPinUnlock() {
    const pin = lockPinInput ? lockPinInput.value.trim() : "";
    if (!pin) {
      if (lockErrorMsg) lockErrorMsg.textContent = "Please enter your PIN.";
      return;
    }
    if (lockUnlockBtn) {
      lockUnlockBtn.disabled = true;
      lockUnlockBtn.textContent = "Verifying...";
    }
    safeFetchJson("/api/lock/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin: pin })
    })
      .then(res => {
        if (lockUnlockBtn) {
          lockUnlockBtn.disabled = false;
          lockUnlockBtn.textContent = "Unlock";
        }
        if (res && res.ok) {
          hideLockScreen();
        } else {
          if (lockErrorMsg) lockErrorMsg.textContent = res.error || "Wrong PIN. Try again.";
          if (lockPinInput) {
            lockPinInput.value = "";
            lockPinInput.focus();
          }
        }
      })
      .catch(err => {
        if (lockUnlockBtn) {
          lockUnlockBtn.disabled = false;
          lockUnlockBtn.textContent = "Unlock";
        }
        if (lockErrorMsg) lockErrorMsg.textContent = err.message || "Failed to verify PIN.";
      });
  }

  if (lockUnlockBtn) {
    lockUnlockBtn.addEventListener("click", tryPinUnlock);
  }
  if (lockPinInput) {
    lockPinInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") tryPinUnlock();
    });
  }

  if (lockVoiceBtn) {
    lockVoiceBtn.addEventListener("click", () => {
      lockVoiceBtn.disabled = true;
      lockVoiceBtn.textContent = "Listening for your voice...";
      if (lockErrorMsg) lockErrorMsg.textContent = "Say 'Hey Vega' or speak now...";
      safeFetchJson("/api/lock/voice_unlock", { method: "POST" })
        .then(res => {
          lockVoiceBtn.disabled = false;
          lockVoiceBtn.textContent = "Unlock with my voice";
          if (res && res.ok) {
            hideLockScreen();
          } else {
            if (lockErrorMsg) lockErrorMsg.textContent = res.error || "Voice not recognized. Use your PIN.";
          }
        })
        .catch(err => {
          lockVoiceBtn.disabled = false;
          lockVoiceBtn.textContent = "Unlock with my voice";
          if (lockErrorMsg) lockErrorMsg.textContent = err.message || "Voice check error.";
        });
    });
  }

  function lockVegaNow() {
    safeFetchJson("/api/lock/now", { method: "POST" })
      .then(res => {
        if (res && res.ok) showLockScreen(res.voice_unlock_ready, res.voice_reason);
        else if (res && res.error) appendNotice(res.error, "warn");
      })
      .catch(err => {
        console.error("Lock now failed:", err);
      });
  }
  window.lockVegaNow = lockVegaNow;

  if (lockVegaBtn) {
    lockVegaBtn.addEventListener("click", () => {
      settingsModal.classList.add("hidden");
      lockVegaNow();
    });
  }

  if (wakeOnlyMeCheck) {
    wakeOnlyMeCheck.addEventListener("change", () => {
      fetch("/api/settings/wake_only_me", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ wake_only_me: wakeOnlyMeCheck.checked })
      });
    });
  }

  if (testMicBtn) {
    testMicBtn.addEventListener("click", () => {
      testMicBtn.disabled = true;
      testMicBtn.textContent = "Testing...";
      if (testMicResults) testMicResults.style.display = "block";
      if (testMicStatus) testMicStatus.textContent = "Recording 3 seconds... speak now!";
      if (testMicLevel) testMicLevel.textContent = "";
      if (testMicHeard) testMicHeard.textContent = "";

      fetch("/api/mic/test", { method: "POST" })
        .then(r => r.json())
        .then(res => {
          testMicBtn.disabled = false;
          testMicBtn.textContent = "Test microphone";
          if (res && res.rms !== undefined) {
            if (testMicLevel) testMicLevel.textContent = `Sound level: ${res.level_pct}% (RMS: ${res.rms})`;
            if (testMicHeard) testMicHeard.textContent = `Heard: "${res.heard || "(silence)"}"`;
          }
          if (res && res.ok) {
            if (testMicStatus) testMicStatus.textContent = "Done! Recorded successfully.";
          } else {
            if (testMicStatus) testMicStatus.textContent = "Error: " + (res.error || "Unknown test error");
          }
        })
        .catch(err => {
          testMicBtn.disabled = false;
          testMicBtn.textContent = "Test microphone";
          if (testMicStatus) testMicStatus.textContent = "Request error: " + err.message;
        });
    });
  }

  // Theme Toggle (Syncs .light-theme class and [data-theme] attribute)
  function applyTheme(isLight) {
    document.body.classList.toggle("light-theme", isLight);
    document.body.classList.toggle("dark-theme", !isLight);
    const themeVal = isLight ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", themeVal);
    document.body.setAttribute("data-theme", themeVal);
    const themeIcon = document.getElementById("theme-icon");
    if (themeIcon) {
      themeIcon.innerHTML = isLight
        ? `<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>`
        : `<circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>`;
    }
  }

  themeToggle.addEventListener("click", () => {
    const isLight = !document.body.classList.contains("light-theme");
    applyTheme(isLight);
    localStorage.setItem("vega-theme", isLight ? "light" : "dark");
  });

  applyTheme(localStorage.getItem("vega-theme") === "light");

  // ==========================================
  // REAL LAB LOG IMPLEMENTATION WITH DAY NAVIGATION & STREAK
  // ==========================================
  let currentLabDayIdx = null; // null means active today
  const lablogPrevBtn = document.getElementById("lablog-prev-btn");
  const lablogTodayBtn = document.getElementById("lablog-today-btn");
  const lablogNextBtn = document.getElementById("lablog-next-btn");
  const lablogStatusTag = document.getElementById("lablog-status-tag");
  const lablogStreakBadge = document.getElementById("lablog-streak-badge");
  const lablogProgressText = document.getElementById("lablog-progress-text");
  const lablogDateText = document.getElementById("lablog-date-text");

  function loadLabLog(dayIdx) {
    if (dayIdx !== undefined) currentLabDayIdx = dayIdx;
    const url = (currentLabDayIdx !== null && currentLabDayIdx !== undefined)
      ? `/api/lablog?track=${currentTrack}&day=${currentLabDayIdx}`
      : `/api/lablog?track=${currentTrack}`;

    fetch(url)
      .then(r => r.json())
      .then(data => {
        if (!data || !data.ok) {
          hubTaskText.textContent = "Could not load Lab Log.";
          return;
        }

        currentLabDayIdx = data.current_idx !== undefined ? data.current_idx : data.today_idx;
        lablogTrackName.textContent = (data.track_name || "Linux").toUpperCase() + " LAB";
        lablogDayTag.textContent = data.label || `Day ${currentLabDayIdx + 1}`;
        hubTaskText.textContent = data.title || "No milestone title";
        hubTaskTopic.textContent = data.topic ? `Topic: ${data.topic}` : "";

        if (lablogStatusTag) {
          if (data.is_today) {
            lablogStatusTag.textContent = "TODAY";
            lablogStatusTag.style.background = "#1e3a2f";
            lablogStatusTag.style.color = "#4ade80";
          } else if (currentLabDayIdx < data.today_idx) {
            lablogStatusTag.textContent = "PAST DAY";
            lablogStatusTag.style.background = "#2a2d35";
            lablogStatusTag.style.color = "var(--text-muted)";
          } else {
            lablogStatusTag.textContent = "UPCOMING";
            lablogStatusTag.style.background = "#1f293d";
            lablogStatusTag.style.color = "var(--accent)";
          }
        }

        if (lablogStreakBadge) {
          lablogStreakBadge.textContent = `Streak: ${data.streak || 0} day${data.streak !== 1 ? 's' : ''}`;
        }
        if (lablogProgressText && data.stats) {
          lablogProgressText.textContent = `${data.stats.done} of ${data.stats.total} days done`;
        }
        if (lablogDateText && data.date_str) {
          lablogDateText.textContent = data.date_str;
        }

        // Render Steps with Interactive Checkboxes
        hubStepsList.innerHTML = "";
        (data.steps || []).forEach(st => {
          const item = document.createElement("div");
          item.className = "step-item";
          const stepKey = `${String(currentTrack).replace(/[^a-zA-Z0-9_-]/g, "-")}-${String(currentLabDayIdx).replace(/[^a-zA-Z0-9_-]/g, "-")}-${String(st.num).replace(/[^a-zA-Z0-9_-]/g, "-")}`;
          const stepControlId = `hub-step-${stepKey}`;
          item.innerHTML = `
            <input type="checkbox" id="${stepControlId}" name="${stepControlId}" class="step-checkbox" ${st.done ? "checked" : ""} data-step="${st.num}">
            <span class="step-text ${st.done ? "done" : ""}">${st.num}. ${st.text}</span>
          `;

          const cb = item.querySelector(".step-checkbox");
          const sp = item.querySelector(".step-text");

          cb.addEventListener("change", () => {
            fetch("/api/lablog/tick", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ track: currentTrack, step: st.num, done: cb.checked, day: currentLabDayIdx })
            }).then(r => r.json()).then(res => {
              if (res && res.ok) {
                if (cb.checked) sp.classList.add("done");
                else sp.classList.remove("done");
              }
            });
          });

          hubStepsList.appendChild(item);
        });

        // Notes & Review
        hubNotesInput.value = data.notes || "";
        if (data.score !== undefined && data.score !== null) {
          hubScoreBadge.classList.remove("hidden");
          hubScoreBadge.textContent = `Score: ${data.score}/10`;
        } else {
          hubScoreBadge.classList.add("hidden");
        }
        hubReviewText.textContent = data.review || "Submit your notes and click 'Assess my log' for Vega's review.";
      })
      .catch(err => {
        hubTaskText.textContent = "Error loading Lab Log: " + err.message;
      });
  }

  if (lablogPrevBtn) {
    lablogPrevBtn.addEventListener("click", () => {
      if (currentLabDayIdx !== null && currentLabDayIdx > 0) {
        loadLabLog(currentLabDayIdx - 1);
      }
    });
  }
  if (lablogTodayBtn) {
    lablogTodayBtn.addEventListener("click", () => {
      currentLabDayIdx = null;
      loadLabLog();
    });
  }
  if (lablogNextBtn) {
    lablogNextBtn.addEventListener("click", () => {
      if (currentLabDayIdx !== null) {
        loadLabLog(currentLabDayIdx + 1);
      }
    });
  }

  // Save Notes
  saveNotesBtn.addEventListener("click", () => {
    saveNotesBtn.textContent = "Saving...";
    fetch("/api/lablog/save_notes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ track: currentTrack, notes: hubNotesInput.value.trim(), day: currentLabDayIdx })
    }).then(r => r.json()).then(res => {
      saveNotesBtn.textContent = res && res.ok ? "Saved ✓" : "Failed";
      setTimeout(() => saveNotesBtn.textContent = "Save notes", 1500);
    });
  });

  // Assess Log
  assessLogBtn.addEventListener("click", () => {
    assessLogBtn.textContent = "Assessing...";
    assessLogBtn.disabled = true;
    fetch("/api/lablog/assess", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ track: currentTrack, day: currentLabDayIdx })
    }).then(r => r.json()).then(res => {
      assessLogBtn.textContent = "Assess my log";
      assessLogBtn.disabled = false;
      if (res && res.ok) {
        if (res.score !== undefined && res.score !== null) {
          hubScoreBadge.classList.remove("hidden");
          hubScoreBadge.textContent = `Score: ${res.score}/10`;
        }
        hubReviewText.textContent = res.review || "Assessment completed.";
      }
    }).catch(() => {
      assessLogBtn.textContent = "Assess my log";
      assessLogBtn.disabled = false;
    });
  });

  // Full Lab Log Modal
  openLablogFullBtn.addEventListener("click", () => {
    window.VegaLabLog.open(currentTrack, currentLabDayIdx);
  });
  closeLablogModalBtn.addEventListener("click", () => lablogModal.classList.add("hidden"));
  lablogModal.addEventListener("click", (e) => {
    if (e.target === lablogModal) lablogModal.classList.add("hidden");
  });

  document.querySelectorAll(".track-tab-bar .track-tab-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".track-tab-bar .track-tab-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      currentTrack = btn.dataset.track;
      loadFullLabLog(currentTrack);
      loadLabLog();
    });
  });

  function loadFullLabLog(tid) {
    const content = document.getElementById("full-lablog-content");
    content.innerHTML = `<div style="padding:20px; color:var(--text-muted); text-align:center;">Loading ${tid.toUpperCase()} curriculum...</div>`;
    fetch(`/api/lablog?track=${tid}`)
      .then(r => r.json())
      .then(data => {
        if (!data || !data.ok) {
          content.innerHTML = `<div style="padding:20px; color:var(--text-muted);">Could not load curriculum.</div>`;
          return;
        }

        content.innerHTML = `
          <div style="background:var(--bg-card); padding:16px; border-radius:var(--radius-md); border:1px solid var(--border-color); margin-bottom:14px;">
            <div style="font-size:16px; font-weight:700; margin-bottom:4px;">${data.title}</div>
            <div style="font-size:13px; color:var(--accent); margin-bottom:8px;">${data.label} • ${data.topic}</div>
            <div style="font-size:12px; color:var(--text-muted);">Total lessons in track: ${data.total_lessons} • Active progress milestone: Day ${data.today_idx + 1}</div>
          </div>
          <div class="steps-title">PRACTICAL EXERCISES:</div>
          <div class="steps-list" style="margin-bottom:16px;">
            ${(data.steps || []).map(s => `
              <div class="step-item">
                <span style="color:var(--accent); font-weight:600;">${s.num}.</span>
                <span class="step-text ${s.done ? "done" : ""}">${s.text}</span>
              </div>
            `).join("")}
          </div>
          <div class="steps-title">SAVED LAB NOTES:</div>
          <div style="background:var(--bg-main); padding:10px; border-radius:var(--radius-sm); border:1px solid var(--border-color); font-size:12px; line-height:1.5; color:var(--text-main); margin-bottom:14px; white-space:pre-wrap;">${data.notes || "No notes logged for today yet."}</div>
          <div class="steps-title">VEGA'S REVIEW & VERIFICATION:</div>
          <div style="background:var(--bg-main); padding:10px; border-radius:var(--radius-sm); border:1px solid var(--border-color); font-size:12px; line-height:1.5; color:var(--text-muted); white-space:pre-wrap;">${data.review || "No review submitted yet."}</div>
        `;
      });
  }

  // ==========================================
  // LIVE TECH NEWS & INTERNSHIPS
  // ==========================================
  const hubTechList = document.getElementById("hub-tech-list");
  const hubInternshipsList = document.getElementById("hub-internships-list");

  document.getElementById("refresh-tech-btn").addEventListener("click", loadTechNews);
  document.getElementById("refresh-internships-btn").addEventListener("click", loadInternships);

  function loadTechNews() {
    hubTechList.innerHTML = `<div class="news-item loading">Loading latest tech headlines...</div>`;
    fetch("/api/news/tech")
      .then(r => r.json())
      .then(data => {
        hubTechList.innerHTML = "";
        if (!data || !data.ok || !data.items || data.items.length === 0) {
          hubTechList.innerHTML = `
            <div class="retry-container">
              <div>Couldn't load, Retry</div>
              <button class="retry-btn" onclick="loadTechNews()">Retry</button>
            </div>
          `;
          return;
        }

        data.items.forEach(n => {
          const item = document.createElement("div");
          item.className = "news-item";
          item.innerHTML = `
            <div class="news-title">${n.title}</div>
            <div class="news-time">${n.source} • ${n.time}</div>
          `;
          item.onclick = () => {
            fetch("/api/open_url", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ url: n.url })
            });
          };
          hubTechList.appendChild(item);
        });
      })
      .catch(() => {
        hubTechList.innerHTML = `
          <div class="retry-container">
            <div>Couldn't load, Retry</div>
            <button class="retry-btn" onclick="loadTechNews()">Retry</button>
          </div>
        `;
      });
  }

  function loadInternships() {
    hubInternshipsList.innerHTML = `<div class="news-item loading">Loading verified internships & fresher roles...</div>`;

    fetch("/api/career/jobs")
      .then(r => r.json())
      .then(data => {
        hubInternshipsList.innerHTML = "";
        const allJobs = (data && data.jobs) ? data.jobs : [];
        const safeInternships = allJobs.filter(j => {
          if (j.scam_risk === "HIGH_RISK" || j.status === "Ignored_Scam") return false;
          const text = `${j.role || ""} ${j.raw_text || ""}`.toLowerCase();
          return text.includes("intern") || text.includes("fresher") || text.includes("trainee") || text.includes("junior") || text.includes("graduate") || text.includes("entry");
        });

        if (safeInternships.length === 0) {
          hubInternshipsList.innerHTML = `
            <div class="news-item" style="cursor:default;">
              <div class="news-title">No verified internships discovered yet</div>
              <div class="news-time">Click "Scan Feeds" in Career Workbench (or switch to Online mode if offline).</div>
            </div>
          `;
        } else {
          safeInternships.slice(0, 10).forEach(job => {
            const div = document.createElement("div");
            div.className = "news-item";
            div.innerHTML = `
              <div class="news-title" style="display:flex; justify-content:space-between; align-items:center;">
                <span>${job.role}</span>
                <span style="font-size:11px; color:#10b981; font-weight:600;">${job.match_score || 0}% Match</span>
              </div>
              <div class="news-time" style="display:flex; justify-content:space-between; align-items:center; margin-top:4px;">
                <span>${job.company} • ${job.location || "Remote"}</span>
                <button type="button" class="mini-btn inspect-hub-btn" style="padding:2px 8px; font-size:11px;">Inspect & Tailor</button>
              </div>
            `;
            const inspectBtn = div.querySelector(".inspect-hub-btn");
            if (inspectBtn) {
              inspectBtn.onclick = (e) => {
                e.stopPropagation();
                if (modeCareerTab) modeCareerTab.click();
                if (window.VegaCareer && window.VegaCareer.inspectJob) {
                  window.VegaCareer.inspectJob(job.id);
                }
              };
            }
            div.onclick = () => {
              if (modeCareerTab) modeCareerTab.click();
              if (window.VegaCareer && window.VegaCareer.inspectJob) {
                window.VegaCareer.inspectJob(job.id);
              }
            };
            hubInternshipsList.appendChild(div);
          });
        }

        // Tucked External Portals Collapsible Section
        const extDetails = document.createElement("details");
        extDetails.className = "external-portals-section";
        extDetails.style.marginTop = "12px";
        extDetails.style.borderTop = "1px solid var(--border-color, #262c36)";
        extDetails.style.paddingTop = "8px";
        extDetails.innerHTML = `
          <summary style="font-size:12px; color:var(--text-muted, #8c96a3); cursor:pointer; font-weight:500;">
            External Job Portals (Direct Search)
          </summary>
          <div class="external-portal-links" style="display:flex; flex-direction:column; gap:6px; margin-top:8px;">
            <a href="https://internshala.com/internships/devops-internship/" target="_blank" rel="noopener noreferrer" class="link-btn mini-btn" style="text-align:left;">
              🌐 Search Internshala (DevOps / Cloud)
            </a>
            <a href="https://www.linkedin.com/jobs/search/?keywords=devops%20intern" target="_blank" rel="noopener noreferrer" class="link-btn mini-btn" style="text-align:left;">
              🌐 Search LinkedIn Jobs (DevOps Intern)
            </a>
            <a href="https://www.naukri.com/devops-intern-jobs" target="_blank" rel="noopener noreferrer" class="link-btn mini-btn" style="text-align:left;">
              🌐 Search Naukri (DevOps / Fresher)
            </a>
          </div>
        `;
        hubInternshipsList.appendChild(extDetails);
      })
      .catch((err) => {
        hubInternshipsList.innerHTML = `
          <div class="retry-container">
            <div>Couldn't load internships (${err.message})</div>
            <button class="retry-btn" onclick="loadInternships()">Retry</button>
          </div>
        `;
      });
  }
  window.loadTechNews = loadTechNews;
  window.loadInternships = loadInternships;
  window.loadLabLog = loadLabLog;
  window.appendMessage = appendMessage;
  window.appendNotice = appendNotice;
  window.handleSendWithText = handleSendWithText;

  // ==========================================
  // PHASE 3: LAB DRILLS, HEALTH & STUDY CAPTURE
  // ==========================================
  let currentDrill = null;
  let cachedFlashcards = [];
  let currentCardIndex = 0;

  function initLabAndStudyEngines() {
    // 1. Subtab navigation
    const labSubtabBtns = document.querySelectorAll(".practice-subtab-btn");
    const labSubviews = {
      drills: document.getElementById("lab-subview-drills"),
      health: document.getElementById("lab-subview-health"),
      flashcards: document.getElementById("lab-subview-flashcards"),
      sim: document.getElementById("lab-subview-sim")
    };

    function switchLabTab(tabKey) {
      labSubtabBtns.forEach(btn => {
        btn.classList.toggle("active", btn.dataset.labTab === tabKey);
      });
      Object.keys(labSubviews).forEach(key => {
        if (labSubviews[key]) {
          labSubviews[key].classList.toggle("hidden", key !== tabKey);
        }
      });
      if (tabKey === "health") {
        fetchLabHealth();
      } else if (tabKey === "flashcards") {
        fetchFlashcards();
      } else if (tabKey === "drills") {
        loadDrillHistory();
      }
    }

    labSubtabBtns.forEach(btn => {
      btn.addEventListener("click", () => switchLabTab(btn.dataset.labTab));
    });

    // 2. DevOps Drills
    const drillTopicSelect = document.getElementById("drill-topic-select");
    const drillGenBtn = document.getElementById("drill-generate-btn");
    const drillMetaBanner = document.getElementById("drill-meta-banner");
    const drillTopicBadge = document.getElementById("drill-topic-badge");
    const drillTitle = document.getElementById("drill-title");
    const drillEditor = document.getElementById("drill-editor");
    const drillHintBtn = document.getElementById("drill-hint-btn");
    const drillHintsBox = document.getElementById("drill-hints-box");
    const drillGradeBtn = document.getElementById("drill-grade-btn");
    const drillGradeResult = document.getElementById("drill-grade-result");
    const drillHistoryList = document.getElementById("drill-history-list");

    async function generateDrill() {
      const topic = drillTopicSelect ? drillTopicSelect.value : "Dockerfile";
      if (drillGenBtn) {
        drillGenBtn.disabled = true;
        drillGenBtn.textContent = "Generating Challenge...";
      }
      try {
        const res = await fetch("/api/lab/drill/generate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ topic })
        });
        const data = await res.json();
        if (data.status === "ok") {
          currentDrill = data;
          if (drillMetaBanner) drillMetaBanner.classList.remove("hidden");
          if (drillTopicBadge) drillTopicBadge.textContent = data.topic || topic;
          if (drillTitle) drillTitle.textContent = data.title || "DevOps Drill";
          if (drillEditor) drillEditor.value = data.broken_content || "";
          if (drillHintsBox) {
            drillHintsBox.classList.add("hidden");
            drillHintsBox.innerHTML = `<strong>Hints:</strong><ul>${(data.hints || []).map(h => `<li>${h}</li>`).join("")}</ul>`;
          }
          if (drillGradeResult) drillGradeResult.classList.add("hidden");
          loadDrillHistory();
        } else {
          alert("Error generating drill: " + (data.error || "Unknown"));
        }
      } catch (err) {
        alert("Network error generating drill: " + err.message);
      } finally {
        if (drillGenBtn) {
          drillGenBtn.disabled = false;
          drillGenBtn.textContent = "Generate Broken Config Drill";
        }
      }
    }

    if (drillGenBtn) drillGenBtn.addEventListener("click", generateDrill);

    if (drillHintBtn && drillHintsBox) {
      drillHintBtn.addEventListener("click", () => {
        drillHintsBox.classList.toggle("hidden");
      });
    }

    async function gradeDrill() {
      if (!currentDrill || !currentDrill.drill_id) {
        alert("Please generate a drill challenge first!");
        return;
      }
      const solution = drillEditor ? drillEditor.value : "";
      if (drillGradeBtn) {
        drillGradeBtn.disabled = true;
        drillGradeBtn.textContent = "Grading Solution...";
      }
      try {
        const res = await fetch("/api/lab/drill/grade", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            drill_id: currentDrill.drill_id,
            user_solution: solution
          })
        });
        const data = await res.json();
        if (data.status === "ok") {
          if (drillGradeResult) {
            const syntaxBadge = data.syntax_valid
              ? `<span class="badge online">Syntax Passed</span>`
              : `<span class="badge offline">Syntax Errors Detected</span>`;
            drillGradeResult.innerHTML = `
              <div style="display:flex; justify-content:space-between; align-items:center;">
                <div class="drill-grade-score">Score: ${data.score || 0} / 100</div>
                ${syntaxBadge}
              </div>
              <div><strong>Evaluation Feedback:</strong> ${data.feedback || "Evaluated."}</div>
              ${data.remaining_bugs && data.remaining_bugs.length ? `<div><strong>Remaining Issues:</strong><ul>${data.remaining_bugs.map(b => `<li>${b}</li>`).join("")}</ul></div>` : ""}
            `;
            drillGradeResult.classList.remove("hidden");
          }
          loadDrillHistory();
        } else {
          alert("Grading error: " + (data.error || "Unknown"));
        }
      } catch (err) {
        alert("Network error grading drill: " + err.message);
      } finally {
        if (drillGradeBtn) {
          drillGradeBtn.disabled = false;
          drillGradeBtn.textContent = "Submit & Grade (5-Brain)";
        }
      }
    }

    if (drillGradeBtn) drillGradeBtn.addEventListener("click", gradeDrill);

    async function loadDrillHistory() {
      if (!drillHistoryList) return;
      try {
        const res = await fetch("/api/lab/drill/history");
        const data = await res.json();
        if (data.status === "ok" && data.drills) {
          if (data.drills.length === 0) {
            drillHistoryList.innerHTML = `<p class="text-muted" style="font-size:12px;">No completed drills yet. Generate and solve your first challenge above!</p>`;
            return;
          }
          drillHistoryList.innerHTML = data.drills.slice(0, 8).map(d => `
            <div style="display:flex; justify-content:space-between; align-items:center; padding:8px 0; border-bottom:1px solid rgba(255,255,255,0.06); font-size:13px;">
              <div>
                <strong>${d.topic}:</strong> ${d.title}
                <div style="font-size:11px; color:var(--text-muted);">${d.created_at || ""}</div>
              </div>
              <div style="display:flex; align-items:center; gap:8px;">
                <span class="badge ${d.score >= 70 ? 'online' : 'offline'}">${d.score} / 100</span>
              </div>
            </div>
          `).join("");
        }
      } catch (e) {}
    }

    // 3. System & Repo Health Panel
    const refreshHealthBtn = document.getElementById("lab-refresh-health-btn");
    async function fetchLabHealth() {
      try {
        const res = await fetch("/api/lab/health");
        const health = await res.json();
        if (health.status === "ok") {
          // Vitals
          const vitals = health.hardware_vitals || {};
          const cpuVal = document.getElementById("health-cpu-val");
          const ramVal = document.getElementById("health-ram-val");
          const vramVal = document.getElementById("health-vram-val");
          if (cpuVal) cpuVal.textContent = `${vitals.cpu_percent || 0}%`;
          if (ramVal) ramVal.textContent = `${vitals.ram_used_gb || 0} / ${vitals.ram_total_gb || 0} GB (${vitals.ram_percent || 0}%)`;
          if (vramVal) {
            if (vitals.gpu) {
              vramVal.textContent = `${vitals.gpu.vram_used_mb} MB / ${vitals.gpu.vram_total_mb} MB (${vitals.gpu.utilization_percent}% GPU)`;
            } else {
              vramVal.textContent = "Integrated GPU / Ready";
            }
          }

          // Docker
          const docker = health.docker || {};
          const dBadge = document.getElementById("health-docker-badge");
          const dStatus = document.getElementById("health-docker-status");
          const dContainers = document.getElementById("health-docker-containers");
          const dImages = document.getElementById("health-docker-images");
          const isDockerRunning = docker.status === "running";
          if (dBadge) {
            dBadge.textContent = isDockerRunning ? "Running" : "Offline / Standby";
            dBadge.className = `badge ${isDockerRunning ? 'online' : 'offline'}`;
          }
          if (dStatus) dStatus.textContent = isDockerRunning ? "Active" : "Daemon not running";
          if (dContainers) dContainers.textContent = `${docker.running_containers || 0} active`;
          if (dImages) dImages.textContent = `${docker.images_count || 0} local`;

          // Git
          const git = health.git || {};
          const gBadge = document.getElementById("health-git-badge");
          const gBranch = document.getElementById("health-git-branch");
          const gStatus = document.getElementById("health-git-status");
          const gUnpushed = document.getElementById("health-git-unpushed");
          const isClean = git.is_clean;
          if (gBadge) {
            gBadge.textContent = isClean ? "Clean" : "Modified";
            gBadge.className = `badge ${isClean ? 'online' : 'offline'}`;
          }
          if (gBranch) gBranch.textContent = git.branch || "main";
          if (gStatus) gStatus.textContent = isClean ? "Clean (No unstaged changes)" : `${git.uncommitted_count || 0} files modified`;
          if (gUnpushed) gUnpushed.textContent = `${git.unpushed_count || 0} commits`;

          // Secrets
          const sec = health.secret_guard || {};
          const sBadge = document.getElementById("health-secrets-badge");
          const sStatus = document.getElementById("health-secrets-status");
          const sLeaked = document.getElementById("health-secrets-leaked");
          const isProtected = sec.protected;
          if (sBadge) {
            sBadge.textContent = isProtected ? "Protected" : "Action Needed";
            sBadge.className = `badge ${isProtected ? 'online' : 'offline'}`;
          }
          if (sStatus) sStatus.textContent = isProtected ? "Shielded via .gitignore" : "Review .gitignore";
          if (sLeaked) sLeaked.textContent = `${(sec.leaked_files || []).length} (Safe)`;
        }
      } catch (err) {
        console.warn("fetchLabHealth error:", err);
      }
    }

    if (refreshHealthBtn) refreshHealthBtn.addEventListener("click", fetchLabHealth);

    // 4. Study Flashcards Engine
    const fcTopicSelect = document.getElementById("fc-topic-select");
    const fcStatsPill = document.getElementById("fc-stats-pill");
    const fcActiveTopic = document.getElementById("fc-active-topic");
    const fcActiveDiff = document.getElementById("fc-active-diff");
    const fcActiveQuestion = document.getElementById("fc-active-question");
    const fcFlipBtn = document.getElementById("fc-flip-btn");
    const fcBackSection = document.getElementById("fc-back-section");
    const fcActiveAnswer = document.getElementById("fc-active-answer");
    const fcActiveExplanation = document.getElementById("fc-active-explanation");
    const fcMarkMasteredBtn = document.getElementById("fc-mark-mastered-btn");
    const fcMarkReviewBtn = document.getElementById("fc-mark-review-btn");
    const fcNextBtn = document.getElementById("fc-next-btn");
    const fcListContainer = document.getElementById("fc-list-container");

    async function fetchFlashcards() {
      const topic = fcTopicSelect ? fcTopicSelect.value : "All";
      try {
        const url = `/api/lab/flashcards?topic=${encodeURIComponent(topic)}`;
        const res = await fetch(url);
        const data = await res.json();
        if (data.status === "ok" && data.flashcards) {
          cachedFlashcards = data.flashcards;
          currentCardIndex = 0;
          renderActiveFlashcard();
          renderFlashcardsList();
        }
      } catch (e) {
        console.warn("fetchFlashcards error:", e);
      }
    }

    function renderActiveFlashcard() {
      if (!cachedFlashcards || cachedFlashcards.length === 0) {
        if (fcActiveTopic) fcActiveTopic.textContent = "Topic";
        if (fcActiveDiff) fcActiveDiff.textContent = "General";
        if (fcActiveQuestion) fcActiveQuestion.textContent = "No flashcards found for this topic. Use 'Study Flashcards' on AI Meeting Notes to extract flashcards!";
        if (fcBackSection) fcBackSection.classList.add("hidden");
        if (fcFlipBtn) fcFlipBtn.classList.add("hidden");
        if (fcStatsPill) fcStatsPill.textContent = "0 Flashcards";
        return;
      }

      if (fcFlipBtn) fcFlipBtn.classList.remove("hidden");
      if (fcBackSection) fcBackSection.classList.add("hidden");

      const card = cachedFlashcards[currentCardIndex];
      if (fcActiveTopic) fcActiveTopic.textContent = card.topic || "General";
      if (fcActiveDiff) fcActiveDiff.textContent = card.difficulty || "medium";
      if (fcActiveQuestion) fcActiveQuestion.textContent = card.question || "";
      if (fcActiveAnswer) fcActiveAnswer.textContent = card.answer || "";
      if (fcActiveExplanation) fcActiveExplanation.textContent = card.explanation || "";

      const masteredCount = cachedFlashcards.filter(c => c.mastered).length;
      if (fcStatsPill) {
        fcStatsPill.textContent = `${cachedFlashcards.length} Flashcards (${masteredCount} Mastered) · Card ${currentCardIndex + 1}/${cachedFlashcards.length}`;
      }
    }

    function renderFlashcardsList() {
      if (!fcListContainer) return;
      if (!cachedFlashcards || cachedFlashcards.length === 0) {
        fcListContainer.innerHTML = `<p class="text-muted" style="font-size:12px;">No flashcards saved yet.</p>`;
        return;
      }
      fcListContainer.innerHTML = cachedFlashcards.map(c => `
        <div style="display:flex; justify-content:space-between; align-items:center; padding:8px 0; border-bottom:1px solid rgba(255,255,255,0.06); font-size:13px;">
          <div>
            <strong>${c.topic}:</strong> ${c.question}
            <div style="font-size:11px; color:var(--text-muted);">${c.explanation || ""}</div>
          </div>
          <div>
            <span class="badge ${c.mastered ? 'online' : 'offline'}">${c.mastered ? 'Mastered' : 'To Review'}</span>
          </div>
        </div>
      `).join("");
    }

    if (fcFlipBtn && fcBackSection) {
      fcFlipBtn.addEventListener("click", () => {
        fcBackSection.classList.toggle("hidden");
      });
    }

    async function reviewCard(mastered) {
      if (!cachedFlashcards || cachedFlashcards.length === 0) return;
      const card = cachedFlashcards[currentCardIndex];
      try {
        await fetch("/api/lab/flashcards/review", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ card_id: card.id, mastered })
        });
        card.mastered = mastered;
        nextCard();
      } catch (e) {}
    }

    function nextCard() {
      if (!cachedFlashcards || cachedFlashcards.length === 0) return;
      currentCardIndex = (currentCardIndex + 1) % cachedFlashcards.length;
      renderActiveFlashcard();
      renderFlashcardsList();
    }

    if (fcMarkMasteredBtn) fcMarkMasteredBtn.addEventListener("click", () => reviewCard(true));
    if (fcMarkReviewBtn) fcMarkReviewBtn.addEventListener("click", () => reviewCard(false));
    if (fcNextBtn) fcNextBtn.addEventListener("click", nextCard);
    if (fcTopicSelect) fcTopicSelect.addEventListener("change", fetchFlashcards);

    // 5. AI Meeting Notes -> Lecture & Study Capture
    const meetingStudyBtn = document.getElementById("meeting-study-btn");
    if (meetingStudyBtn) {
      meetingStudyBtn.addEventListener("click", async () => {
        const textToProcess = prompt("Paste lecture transcript, study notes, or topic to generate flashcards and milestones:", "");
        if (!textToProcess || !textToProcess.trim()) return;

        meetingStudyBtn.disabled = true;
        meetingStudyBtn.textContent = "Processing Study Guide...";
        try {
          const res = await fetch("/api/notes/process-study", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text: textToProcess.trim(), topic: "DevOps & Cloud" })
          });
          const data = await res.json();
          if (data.status === "ok") {
            alert(`✅ Study Guide Extracted!\n\n• ${data.flashcards_count} flashcards generated & saved to SQLite.\n• ${data.deadlines_count} study milestones added to Vega Reminders.\n\nSummary:\n${data.summary}`);
            setAppMode("practice");
            switchLabTab("flashcards");
          } else {
            alert("Study processing failed: " + (data.error || "Unknown"));
          }
        } catch (err) {
          alert("Error extracting study notes: " + err.message);
        } finally {
          meetingStudyBtn.disabled = false;
          meetingStudyBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1-2.5-2.5Z"/><path d="M6 6h10M6 10h10"/></svg><span>Extract Flashcards</span>`;
        }
      });
    }

    // 6. Linux Practice Lab form handler
    const practiceForm = document.getElementById("practice-lab-form");
    const practiceInput = document.getElementById("practice-lab-command");
    const practiceOutput = document.getElementById("practice-lab-output");
    const practiceCwd = document.getElementById("practice-lab-cwd");
    const practiceReset = document.getElementById("practice-lab-reset");
    let practiceTranscript = "Type help for supported commands.\n";

    if (practiceForm && practiceInput) {
      practiceForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const cmd = practiceInput.value.trim();
        if (!cmd) return;
        practiceInput.value = "";
        try {
          const res = await fetch("/api/practice-lab/command", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ command: cmd })
          });
          const data = await res.json();
          practiceTranscript += `\n$ ${cmd}\n${data.output || ""}`;
          if (practiceCwd && data.state && data.state.cwd) {
            practiceCwd.textContent = data.state.cwd;
          }
        } catch (err) {
          practiceTranscript += `\n$ ${cmd}\nCommand error: ${err.message}`;
        }
        if (practiceOutput) {
          practiceOutput.textContent = practiceTranscript.slice(-18000);
          practiceOutput.scrollTop = practiceOutput.scrollHeight;
        }
      });
    }

    if (practiceReset) {
      practiceReset.addEventListener("click", async () => {
        try {
          const res = await fetch("/api/practice-lab/command", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ command: "reset" })
          });
          const data = await res.json();
          if (practiceCwd) {
            practiceCwd.textContent = (data && data.state && data.state.cwd) || "/home/student";
          }
          practiceTranscript = ((data && data.output) || "Terminal reset.") + "\nType help for supported commands.\n";
        } catch (err) {
          if (practiceCwd) practiceCwd.textContent = "/home/student";
          practiceTranscript = `Reset error: ${err.message}\n`;
        }
        if (practiceOutput) practiceOutput.textContent = practiceTranscript;
      });
    }
  }

  initLabAndStudyEngines();

  // Load Initial State
  fetch("/api/initial_state")
    .then(r => r.json())
    .then(st => {
      if (st && st.version && window.VegaFrontendVersion && st.version !== window.VegaFrontendVersion) {
        window.location.reload();
        return;
      }
      if (st) {
        if (st.active_chat_id) loadChat(st.active_chat_id);
        if (st.today_task) hubTaskText.textContent = st.today_task;
        if (speechLanguageSelect && ["auto", "english", "telugu"].includes(st.voice_language)) speechLanguageSelect.value = st.voice_language;
        if (speechModelSelect && ["small", "medium"].includes(st.telugu_model)) speechModelSelect.value = st.telugu_model;
        if (st.brain_mode) updateModeBadge(st.brain_mode);
        if (st.listening_on !== undefined) updateListeningUI(st.listening_on);
        if (st.voice_on !== undefined) updateSpeakingUI(st.voice_on);
        if (st.startup_enabled !== undefined) startupToggle.checked = st.startup_enabled;
        if (st.speech_rate !== undefined) {
          speedSlider.value = st.speech_rate;
          speedVal.textContent = st.speech_rate + "x";
        }
        if (st.status) {
          readyText = st.status;
          updateStatusBadge(st.locked ? "Locked" : readyText, st.locked ? "locked" : "ready");
        }
        if (window.VegaSettings) window.VegaSettings.fill(st);
        if (st.wake_only_me !== undefined && wakeOnlyMeCheck) wakeOnlyMeCheck.checked = st.wake_only_me;
        if (st.locked) {
          showLockScreen(st.voice_unlock_ready, st.voice_reason);
        }

        if (!st.locked) {
          refreshChatList();
          loadProjects();
          loadLabLog();
        }
      }
    })
    .catch(() => {
      refreshChatList();
      loadLabLog();
    });
});
