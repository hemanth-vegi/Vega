/* Vega floating pill — two-state living companion orb <-> command bar.
   Talks ONLY to Vega's loopback server through the same guarded endpoints the
   main dashboard uses (SSE /api/events, /api/mic/*, /api/voice/stop, /api/stop,
   /api/pill/*, /api/window/show_main). It never starts a wake listener and
   never touches the microphone directly: every capture goes through the
   backend's wake.pause_for_capture() handoff. */

(function () {
  "use strict";

  // The only endpoints the pill may call. Anything else is refused locally.
  var ALLOWED_ENDPOINTS = [
    "/api/events",
    "/api/status",
    "/api/initial_state",
    "/api/mic/start",
    "/api/mic/stop",
    "/api/voice/stop",
    "/api/stop",
    "/api/pill/hide",
    "/api/pill/show",
    "/api/pill/toggle",
    "/api/pill/state",
    "/api/pill/mode",
    "/api/pill/quick",
    "/api/pill/copy",
    "/api/pill/retry_cloud",
    "/api/pill/diagnostic",
    "/api/pill/focus",
    "/api/pill/drag",
    "/api/pill/reset_pos",
    "/api/window/show_main"
  ];

  var READY_TEXT = "Ready — say “Hey Vega”";
  var POLL_INTERVAL_MS = 20000;      // fallback poll while the SSE stream is down
  var TICKER_MAX = 90;               // keep reply snippets concise
  var DONE_BLOOM_MS = 1050;          // brief happy squint / bloom before settling to idle
  var DRAG_THRESHOLD_PX = 5;         // < 5px movement counts as a click, not a drag
  var DBLCLICK_WINDOW_MS = 230;      // distinguish single-click expand vs double-click mic
  var AUTO_COLLAPSE_MS = 10000;      // collapse back to orb after 10s idle when input is empty
  var TICKER_RESET_MS = 12000;       // old replies and notices make way for the ready text
  var STUCK_CHECK_MS = 5000;         // how often a working state is compared with the backend
  var STUCK_AFTER_MS = 20000;        // listening / thinking / speaking this long without news = ask
  var STUCK_TASK_AFTER_MS = 120000;  // background tasks may be quiet for longer
  var OPEN_REVEAL_FALLBACK_MS = 700; // show the bar's content even if the resize never answers
  var DRAG_SUPPRESS_CLICK_MS = 250;  // never falsely expand on mouseup right after a native drag

  var pill = document.getElementById("pill");
  var pillWave = document.getElementById("pill-wave");
  var orb = document.getElementById("pill-orb");
  var statusChip = document.getElementById("pill-status-chip");
  var tickerText = document.getElementById("pill-ticker-text");
  var commandInput = document.getElementById("pill-input");
  var copyBtn = document.getElementById("pill-copy-btn");
  var copyStatus = document.getElementById("pill-copy-status");
  var stopBtn = document.getElementById("pill-stop-btn");
  var retryCloudBtn = document.getElementById("pill-retry-cloud-btn");
  var micBtn = document.getElementById("pill-mic-btn");
  var collapseBtn = document.getElementById("pill-collapse-btn");
  var expandBtn = document.getElementById("pill-expand-btn");
  var hideBtn = document.getElementById("pill-hide-btn");
  var contextMenu = document.getElementById("pill-context-menu");

  var state = "ready";
  var mode = "orb";
  var thinkingRoute = "";
  var lastPromptText = "";
  var lastReplyText = "";
  var lastCopyAnnouncement = "";
  var copyFeedbackTimer = null;
  var tickerResetTimer = null;
  var lastStateAt = Date.now();
  var stuckCheckRunning = false;
  var micBusy = false;
  var appLocked = false;
  var pollTimer = null;
  var doneTimer = null;
  var autoCollapseTimer = null;
  var morphTimer = null;
  var singleClickTimer = null;
  var modeRequestSeq = 0;
  var openRevealTimer = null;
  var closeModeTimer = null;
  var lastNativeFocusRequest = 0;
  var dragState = null;
  var isDragging = false;
  var lastDragEndAt = 0;
  var eyeLookRaf = 0;
  var pendingEyeCoords = null;
  var supportsPopover = Boolean(
    contextMenu && Object.prototype.hasOwnProperty.call(HTMLElement.prototype, "popover")
  );

  function reportPillError(message) {
    fetch("/api/pill/diagnostic", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: String(message || "unknown pill error").slice(0, 1000) })
    }).catch(function () {});
  }

  window.addEventListener("error", function (event) {
    var target = event.target;
    var resource = target && (target.src || target.href);
    reportPillError(event.message || (resource ? "Failed to load " + resource : "Pill resource load failed"));
  }, true);
  window.addEventListener("unhandledrejection", function (event) {
    reportPillError("Unhandled pill promise rejection: " + (event.reason && event.reason.message || event.reason));
  });
  var originalConsoleError = console.error;
  console.error = function () {
    originalConsoleError.apply(console, arguments);
    reportPillError(Array.prototype.join.call(arguments, " "));
  };

  function api(path, options) {
    if (!/^\/api\//.test(path) || ALLOWED_ENDPOINTS.indexOf(path) === -1) {
      return Promise.reject(new Error("pill: blocked endpoint " + path));
    }
    var opts = options || {};
    opts.method = opts.method || "POST";
    if (opts.body && !opts.headers) opts.headers = { "Content-Type": "application/json" };
    return fetch(path, opts).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
        return data;
      });
    });
  }

  // The pill is on top of everything, also while sharing the screen: account names, addresses,
  // phone numbers and window handles stay out of it (the full text is in the dashboard).
  function redactForTicker(line) {
    return line
      .replace(/[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g, "[email]")
      .replace(/(^|[^\w])@\w{3,}/g, "$1@…")
      .replace(/\bhwnd\s*[=:]?\s*(?:0x[0-9a-f]+|\d+)/gi, "window")
      .replace(/\+?\d(?:[ -]?\d){9,}/g, "[number]");
  }

  function scheduleTickerReset() {
    if (tickerResetTimer) window.clearTimeout(tickerResetTimer);
    tickerResetTimer = window.setTimeout(function () {
      tickerResetTimer = null;
      if (appLocked || (state !== "ready" && state !== "failed" && state !== "done")) return;
      if (pill.matches(":hover")) {       // he may still be reading it
        scheduleTickerReset();
        return;
      }
      if (state === "failed") applyState("ready", READY_TEXT);
      else if (tickerText.textContent !== READY_TEXT) setTicker(READY_TEXT);
    }, TICKER_RESET_MS);
  }

  function setTicker(text) {
    var line = redactForTicker((text || "").replace(/\s+/g, " ").trim());
    if (!line) return;
    if (line !== READY_TEXT) scheduleTickerReset();
    if (line.length > TICKER_MAX) line = line.slice(0, TICKER_MAX - 1) + "…";
    tickerText.textContent = line;
    tickerText.title = line;
  }

  function syncStatusChip(nextState, route) {
    if (!statusChip) return;
    var kind = nextState || "ready";
    var label = "Ready";
    if (nextState === "listening") {
      kind = "listening";
      label = "Listening";
    } else if (nextState === "thinking") {
      if (route === "local") {
        kind = "thinking-local";
        label = "Thinking (Local)";
      } else if (route === "cloud") {
        kind = "thinking-cloud";
        label = "Thinking (Cloud)";
      } else {
        kind = "thinking";
        label = "Thinking";
      }
    } else if (nextState === "executing" || nextState === "working") {
      kind = "executing";
      label = "Running";
    } else if (nextState === "speaking") {
      kind = "speaking";
      label = "Speaking";
    } else if (nextState === "done") {
      kind = "done";
      label = "Done";
    } else if (nextState === "failed") {
      kind = "failed";
      label = "Failed";
    } else if (nextState === "locked") {
      kind = "locked";
      label = "Locked";
    }
    statusChip.setAttribute("data-status-kind", kind);
    statusChip.textContent = label;
  }

  function syncPillWave(nextState) {
    if (!pillWave) return;
    var active = nextState === "listening" ||
      nextState === "thinking" ||
      nextState === "speaking" ||
      nextState === "executing" ||
      nextState === "working";
    pillWave.classList.toggle("is-active", active);
  }

  function clearDoneTimer() {
    if (doneTimer) {
      window.clearTimeout(doneTimer);
      doneTimer = null;
    }
  }

  function clearAutoCollapseTimer() {
    if (autoCollapseTimer) {
      window.clearTimeout(autoCollapseTimer);
      autoCollapseTimer = null;
    }
  }

  function isContextMenuOpen() {
    if (!contextMenu) return false;
    if (supportsPopover) {
      try {
        return contextMenu.matches(":popover-open");
      } catch (err) {
        return contextMenu.classList.contains("is-open");
      }
    }
    return contextMenu.classList.contains("is-open");
  }

  function openContextMenu() {
    if (!contextMenu) return;
    clearAutoCollapseTimer();
    if (supportsPopover && typeof contextMenu.showPopover === "function") {
      try {
        if (!isContextMenuOpen()) contextMenu.showPopover();
      } catch (err) {
        contextMenu.classList.add("is-open");
      }
    } else {
      contextMenu.classList.add("is-open");
    }
    var firstItem = contextMenu.querySelector(".pill-menu-item");
    if (firstItem && typeof firstItem.focus === "function") {
      firstItem.focus();
    }
  }

  function closeContextMenu() {
    if (!contextMenu) return;
    if (supportsPopover && typeof contextMenu.hidePopover === "function") {
      try {
        if (isContextMenuOpen()) contextMenu.hidePopover();
      } catch (err) {
        contextMenu.classList.remove("is-open");
      }
    }
    contextMenu.classList.remove("is-open");
  }

  function canAutoCollapse() {
    return mode === "bar" &&
      (state === "ready" || state === "locked") &&
      (commandInput.value || "").trim() === "" &&
      !isContextMenuOpen() &&
      !isDragging;
  }

  function scheduleAutoCollapse() {
    clearAutoCollapseTimer();
    if (!canAutoCollapse()) return;
    autoCollapseTimer = window.setTimeout(function () {
      autoCollapseTimer = null;
      if (canAutoCollapse()) collapseToOrb();
    }, AUTO_COLLAPSE_MS);
  }

  function clearOpenTransition() {
    if (openRevealTimer) {
      window.clearTimeout(openRevealTimer);
      openRevealTimer = null;
    }
    pill.classList.remove("is-opening");
  }

  // Reveal the bar's content once the native window has its full size: earlier, text and buttons
  // were squeezed into a window that was still growing.
  function scheduleOpenReveal(reqSeq, delay) {
    if (openRevealTimer) window.clearTimeout(openRevealTimer);
    openRevealTimer = window.setTimeout(function () {
      openRevealTimer = null;
      if (reqSeq !== modeRequestSeq || mode !== "bar") return;
      pill.classList.remove("is-opening");
    }, delay);
  }

  function setModeUI(nextMode, options) {
    var opts = options || {};
    var resolved = nextMode === "bar" ? "bar" : "orb";
    var opening = resolved === "bar" && !!opts.opening;
    var changed = resolved !== mode;
    mode = resolved;
    closeContextMenu();
    if (opening) {
      if (morphTimer) {
        window.clearTimeout(morphTimer);
        morphTimer = null;
      }
      pill.classList.remove("is-closing");
      pill.classList.remove("is-morphing");
      pill.classList.add("is-opening");
    } else if (resolved === "orb") {
      clearOpenTransition();
      pill.classList.remove("is-closing");
    } else {
      clearOpenTransition();
      pill.classList.remove("is-closing");
    }
    document.documentElement.setAttribute("data-mode", mode);
    document.body.setAttribute("data-mode", mode);
    pill.setAttribute("data-mode", mode);
    if (changed && !opening) {
      pill.classList.remove("is-morphing");
      void pill.offsetWidth;
      pill.classList.add("is-morphing");
      if (morphTimer) window.clearTimeout(morphTimer);
      morphTimer = window.setTimeout(function () {
        morphTimer = null;
        pill.classList.remove("is-morphing");
      }, 220);
    }
    if (mode === "orb") {
      clearAutoCollapseTimer();
    }
  }

  function expandToBar(options) {
    var opts = options || {};
    var focusInput = !!opts.focusInput;
    var startMic = !!opts.startMic;
    var skipApi = !!opts.skipApi;
    var wasOrb = mode !== "bar";
    clearAutoCollapseTimer();
    if (closeModeTimer) {
      window.clearTimeout(closeModeTimer);
      closeModeTimer = null;
    }
    var reqSeq = ++modeRequestSeq;

    function afterExpanded() {
      if (startMic) {
        startMicCapture();
      } else if (focusInput) {
        activatePillInput();
      } else {
        scheduleAutoCollapse();
      }
    }

    if (skipApi) {
      if (wasOrb) {
        setModeUI("bar", { opening: true });
        scheduleOpenReveal(reqSeq, 50);    // the backend has already resized the window
      } else {
        setModeUI("bar");
      }
      if (wasOrb || focusInput || startMic) afterExpanded();
      return;
    }

    if (wasOrb) {
      setModeUI("bar", { opening: true });
    }
    var reducedMotion = !!(window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    api("/api/pill/mode", {
      body: JSON.stringify({
        mode: "bar",
        focus: focusInput && !startMic,
        animate: !reducedMotion
      })
    }).then(function () {
      if (reqSeq !== modeRequestSeq) return;
      if (mode !== "bar") setModeUI("bar");
      if (wasOrb) scheduleOpenReveal(reqSeq, 0);
      afterExpanded();
    }).catch(function (err) {
      if (reqSeq !== modeRequestSeq) return;
      reportPillError("Pill expand failed: " + (err && err.message || err));
      if (mode !== "bar") setModeUI("bar");
      if (wasOrb) scheduleOpenReveal(reqSeq, 0);
      afterExpanded();
    });
    if (wasOrb) scheduleOpenReveal(reqSeq, OPEN_REVEAL_FALLBACK_MS);
  }

  function collapseToOrb(options) {
    var opts = options || {};
    var skipApi = !!opts.skipApi;
    var reqSeq = ++modeRequestSeq;
    clearAutoCollapseTimer();
    closeContextMenu();
    if (document.activeElement === commandInput) commandInput.blur();
    clearOpenTransition();
    pill.classList.add("is-closing");
    if (closeModeTimer) window.clearTimeout(closeModeTimer);
    if (skipApi) {
      setModeUI("orb");
      return;
    }
    var reducedMotion = !!(window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    closeModeTimer = window.setTimeout(function () {
      closeModeTimer = null;
      if (reqSeq !== modeRequestSeq) return;
      api("/api/pill/mode", {
        body: JSON.stringify({ mode: "orb", animate: !reducedMotion })
      }).then(function () {
        if (reqSeq !== modeRequestSeq) return;
        setModeUI("orb");
      }).catch(function (err) {
        if (reqSeq !== modeRequestSeq) return;
        reportPillError("Pill collapse failed: " + (err && err.message || err));
        pill.classList.remove("is-closing");
      });
    }, reducedMotion ? 0 : 60);
  }

  function applyState(next, ticker, options) {
    lastStateAt = Date.now();
    if (next === "failed" && state !== "failed") scheduleTickerReset();
    if (ticker) setTicker(ticker);
    var opts = options || {};
    var skipDoneBloom = !!opts.skipDoneBloom;
    if (opts.route === "local" || opts.route === "cloud") {
      thinkingRoute = opts.route;
    } else if (next && next !== "thinking") {
      thinkingRoute = "";
    }
    var finishingWork = !skipDoneBloom &&
      !appLocked &&
      next === "ready" &&
      (state === "thinking" || state === "speaking" || state === "executing");

    if (finishingWork) {
      clearDoneTimer();
      clearAutoCollapseTimer();
      state = "done";
      thinkingRoute = "";
      pill.setAttribute("data-state", "done");
      micBtn.classList.remove("recording");
      micBtn.title = "Talk (Ctrl+Alt+V) — tap while Vega speaks to interrupt her";
      syncPillWave(state);
      syncStatusChip(state, thinkingRoute);
      doneTimer = window.setTimeout(function () {
        doneTimer = null;
        if (state === "done" && !appLocked) {
          state = "ready";
          pill.setAttribute("data-state", "ready");
          syncPillWave(state);
          syncStatusChip(state, "");
          scheduleAutoCollapse();
        }
      }, DONE_BLOOM_MS);
      return;
    }

    if (next && next !== state) {
      clearDoneTimer();
      state = next;
      pill.setAttribute("data-state", state);
      micBtn.classList.remove("recording");
      micBtn.title = state === "speaking"
        ? "Vega is talking — tap to interrupt her"
        : "Talk (Ctrl+Alt+V) — tap while Vega speaks to interrupt her";
    }
    syncPillWave(state);
    syncStatusChip(state, thinkingRoute);
    if (state === "ready" || state === "locked") scheduleAutoCollapse();
    else clearAutoCollapseTimer();
  }

  function animateEntrance() {
    pill.classList.remove("is-entering");
    void pill.offsetWidth;
    pill.classList.add("is-entering");
  }

  pill.addEventListener("animationend", function (event) {
    if (event.target === pill && event.animationName === "pill-enter") {
      pill.classList.remove("is-entering");
    }
  });

  function showRequestError(prefix, err) {
    var detail = err && err.message ? err.message : String(err || "Request failed");
    applyState("failed", prefix + ": " + detail, { skipDoneBloom: true });
  }

  // Vega's "speaking" badge must not be cut short by an early "Ready" status:
  // the reply ticker keeps the pill on speaking until TTS really stops.
  function applyStatusBadge(badge, text, route) {
    if (appLocked) {
      applyState("locked");
      return;
    }
    if (state === "speaking" && badge === "ready") return;
    if (state === "failed" && badge === "ready") return;
    if (state === "done" && badge === "ready") {
      if (text) setTicker(text);
      return;
    }
    if (badge === "failed") {
      applyState("failed", text || "Failed", { skipDoneBloom: true });
      return;
    }
    if (state === "listening" && badge === "thinking") applyState("thinking", text, { route: route });
    else applyState(badge || "ready", text, { route: route });
  }

  // A lost event (server restart, dropped stream, crashed speech engine) must not leave the pill on
  // "Listening" or "Thinking" for ever: when nothing happened for a while, ask what is really going on.
  function checkStuckState() {
    var limit = state === "executing" || state === "working" ? STUCK_TASK_AFTER_MS
      : state === "listening" || state === "thinking" || state === "speaking" ? STUCK_AFTER_MS : 0;
    if (!limit || stuckCheckRunning || Date.now() - lastStateAt < limit) return;
    var seenAt = lastStateAt;
    stuckCheckRunning = true;
    api("/api/pill/state", { method: "GET" }).then(function (info) {
      if (seenAt !== lastStateAt || !info || info.busy || info.listening || info.speaking) return;
      if (info.locked) {
        appLocked = true;
        applyState("locked", "Locked — say “Hey Vega” to unlock");
      } else {
        applyState("ready", READY_TEXT, { skipDoneBloom: true });
      }
    }).catch(function () {
      if (seenAt === lastStateAt) applyState("ready", "Vega isn't answering", { skipDoneBloom: true });
    }).finally(function () {
      stuckCheckRunning = false;
    });
  }

  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(function () {
      api("/api/initial_state", { method: "GET" }).then(function (s) {
        if (!s) return;
        appLocked = !!s.locked;
        if (s.locked) applyState("locked", "Locked — say “Hey Vega” to unlock");
        else if (state !== "listening" && state !== "speaking" && state !== "done") applyState("ready", s.status || READY_TEXT);
      }).catch(function () {});
    }, POLL_INTERVAL_MS);
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  // ---------------------------------------------------------------- mic / barge-in
  function onMicClick() {
    if (appLocked) {
      setTicker("Locked — say “Hey Vega” to unlock");
      return;
    }
    if (state === "speaking") {           // barge-in: interrupt TTS immediately
      api("/api/voice/stop").catch(function (err) {
        showRequestError("Voice stop failed", err);
      });
      applyState("ready", "Interrupted — listening…");
      window.setTimeout(startMicCapture, 200);
      return;
    }
    if (state === "listening") {          // tap again = "I'm done talking"
      micBtn.classList.add("busy");
      api("/api/mic/stop").catch(function () {})
        .finally(function () { micBtn.classList.remove("busy"); });
      return;
    }
    startMicCapture();
  }

  function startMicCapture() {
    if (micBusy || appLocked) return;
    micBusy = true;
    micBtn.classList.add("busy");
    if (mode !== "bar") expandToBar({ focusInput: false, skipApi: false });
    applyState("listening", "Listening… speak now (I stop when you stop)");
    api("/api/mic/start").then(function (res) {
      micBusy = false;
      micBtn.classList.remove("busy");
      if (!res) return;
      if (res.locked) {
        appLocked = true;
        applyState("locked", "Locked — say “Hey Vega” to unlock");
        return;
      }
      var heard = (res.text || "").trim();
      if (res.ok && heard) {
        lastPromptText = heard;
        setTicker("You: " + heard);
        applyState("thinking");
        // The heard command follows the same guarded path as the Quick Bar;
        // the reply arrives on the SSE stream like every other surface.
        api("/api/pill/quick", { body: JSON.stringify({ text: heard }) }).then(function (result) {
          if (!result || !result.ok) showRequestError("Command failed", result && result.error);
        }).catch(function (err) {
          showRequestError("Command failed", err);
        });
      } else if (res.error) {
        applyState("ready", "Mic problem: " + res.error);
      } else if (!res.ok) {
        applyState("ready", "Mic problem: " + (res.error || "Microphone request failed"));
      } else {
        applyState("ready", "I didn't hear anything — tap the mic and try again.");
      }
    }).catch(function (err) {
      micBusy = false;
      micBtn.classList.remove("busy");
      showRequestError("Mic problem", err);
    });
  }

  function onCommandSubmit() {
    var text = (commandInput.value || "").trim();
    if (!text) return;
    commandInput.value = "";
    if (appLocked) {
      setTicker("Locked — say “Hey Vega” to unlock");
      return;
    }
    lastPromptText = text;
    setTicker("You: " + text);
    applyState("thinking");
    api("/api/pill/quick", { body: JSON.stringify({ text: text }) }).then(function (result) {
      if (!result || !result.ok) showRequestError("Command failed", result && result.error);
    }).catch(function (err) {
      showRequestError("Command failed", err);
    });
  }

  // ---------------------------------------------------------------- quick controls (Copy / Stop / Retry Cloud)
  function legacyCopyText(text) {
    var prevFocus = document.activeElement;
    var field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "");
    field.style.cssText = "position:fixed;inset-block-start:0;opacity:0";
    document.body.appendChild(field);
    field.select();
    try {
      return document.execCommand("copy");
    } catch (err) {
      return false;
    } finally {
      field.remove();
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus({ preventScroll: true });
      }
    }
  }

  function showCopyFeedback(ok, message) {
    if (!copyBtn) return;
    if (copyFeedbackTimer) {
      window.clearTimeout(copyFeedbackTimer);
      copyFeedbackTimer = null;
    }
    copyBtn.removeAttribute("data-copied");
    copyBtn.removeAttribute("data-failed");
    var announce = message || (ok ? "Copied" : "Copy failed");
    if (announce === lastCopyAnnouncement) announce += "\u00A0";
    lastCopyAnnouncement = announce;
    if (copyStatus) copyStatus.textContent = "";
    void copyBtn.offsetWidth;
    copyBtn.setAttribute(ok ? "data-copied" : "data-failed", "");
    copyBtn.textContent = ok ? "Copied" : "Failed";
    if (copyStatus) {
      window.requestAnimationFrame(function () {
        copyStatus.textContent = announce;
      });
    }
    copyFeedbackTimer = window.setTimeout(function () {
      copyFeedbackTimer = null;
      copyBtn.removeAttribute("data-copied");
      copyBtn.removeAttribute("data-failed");
      copyBtn.textContent = "Copy";
      if (copyStatus) copyStatus.textContent = "";
    }, 1800);
  }

  function onCopyClick() {
    clearAutoCollapseTimer();
    var text = (lastReplyText || "").trim();
    if (!text) {
      setTicker("Nothing to copy yet");
      showCopyFeedback(false, "Nothing to copy yet");
      scheduleAutoCollapse();
      return;
    }
    function fallbackCopy() {
      if (legacyCopyText(text)) {
        showCopyFeedback(true, "Copied");
        scheduleAutoCollapse();
        return;
      }
      api("/api/pill/copy", { body: JSON.stringify({ text: text }) }).then(function (res) {
        showCopyFeedback(!!(res && res.ok && res.copied));
        scheduleAutoCollapse();
      }).catch(function () {
        showCopyFeedback(false);
        scheduleAutoCollapse();
      });
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(text).then(function () {
        showCopyFeedback(true, "Copied");
        scheduleAutoCollapse();
      }).catch(fallbackCopy);
    } else {
      fallbackCopy();
    }
  }

  function onStopClick() {
    clearDoneTimer();
    var wasListening = state === "listening";
    if (wasListening) {
      api("/api/mic/stop").catch(function () {});
    }
    api("/api/stop").then(function () {
      applyState("ready", "Stopped.", { skipDoneBloom: true });
    }).catch(function (err) {
      showRequestError("Stop failed", err);
    });
  }

  function onRetryCloudClick() {
    if (appLocked) {
      setTicker("Locked — say “Hey Vega” to unlock");
      return;
    }
    var prompt = (lastPromptText || "").trim();
    if (!prompt) {
      applyState("failed", "No previous prompt to retry", { skipDoneBloom: true });
      return;
    }
    clearAutoCollapseTimer();
    applyState("thinking", "Retrying in cloud…", { route: "cloud" });
    api("/api/pill/retry_cloud", { body: JSON.stringify({ text: prompt }) }).then(function (res) {
      if (!res || !res.ok) {
        applyState("failed", (res && res.error) || "Cloud retry failed", { skipDoneBloom: true });
      }
    }).catch(function (err) {
      showRequestError("Cloud retry failed", err);
    });
  }

  // ---------------------------------------------------------------- SSE sync
  function handleEvent(type, data) {
    if (type === "pill_state") {
      if (data && (data.mode === "orb" || data.mode === "bar")) {
        setModeUI(data.mode);
      }
      if (data && data.visible) {
        animateEntrance();
        if (mode === "bar") scheduleAutoCollapse();
      }
    } else if (type === "pill_mode") {
      if (data && (data.mode === "orb" || data.mode === "bar")) {
        setModeUI(data.mode);
        if (data.mode === "bar") {
          if (data.focus_input) commandInput.focus();
          scheduleAutoCollapse();
        }
      }
    } else if (type === "pill_focus") {
      if (mode !== "bar") expandToBar({ focusInput: true, skipApi: true });
      else activatePillInput();
    } else if (type === "connected") {
      appLocked = !!data.locked;
      if (data.locked) applyState("locked", "Locked — say “Hey Vega” to unlock");
      else applyState("ready", data.status || READY_TEXT);
    } else if (type === "status") {
      applyStatusBadge(data.badge, data.text, data.route);
    } else if (type === "wake" || type === "wake_word_detected") {
      if (mode !== "bar") expandToBar({ focusInput: false });
      applyState("listening", "Yes? I'm listening…");
    } else if (type === "voice_input") {
      if (mode !== "bar") expandToBar({ focusInput: false });
      if (data.text) lastPromptText = String(data.text).trim();
      setTicker("You: " + (data.text || ""));
      if (!appLocked) applyState("thinking", undefined, { route: data.route });
    } else if (type === "voice_response") {
      var reply = data.text || "";
      if (data.prompt) lastPromptText = String(data.prompt).trim();
      if (reply) lastReplyText = reply;
      var src = String(data.source_label || "").toLowerCase();
      var isFailed = !!data.failed || src === "error" || src === "cloud error" || src === "provider error" || src === "local error";
      if (isFailed) {
        applyState("failed", reply || "Action failed", { skipDoneBloom: true });
      } else {
        setTicker("Vega: " + reply);
      }
    } else if (type === "notice" || type === "lock_msg") {
      setTicker(data.text || "");
    } else if (type === "speech_state") {
      if (data.speaking) applyState("speaking");
      else if (!appLocked) applyState("ready", state === "speaking" ? READY_TEXT : undefined);
    } else if (type === "listening") {
      if (appLocked) return;                 // config toggle (wake word on/off), not a live state
      if (!data.on && state === "listening") applyState("ready");
    } else if (type === "lock") {
      appLocked = true;
      applyState("locked", "Locked — say “Hey Vega” to unlock");
    } else if (type === "unlock") {
      appLocked = false;
      applyState("ready", READY_TEXT);
    } else if (type === "jarvis_task") {
      if (!appLocked && data && data.status === "running") {
        if (mode !== "bar") expandToBar({ focusInput: false });
        applyState("executing", data.step || "Running command…");
      } else if (data && data.status === "completed" && state === "executing") {
        applyState("ready", data.summary || READY_TEXT);
      } else if (data && (data.status === "failed" || data.status === "cancelled") && state === "executing") {
        applyState(data.status === "failed" ? "failed" : "ready", data.summary || READY_TEXT, { skipDoneBloom: true });
      }
    }
  }

  function connectEventStream() {
    var source = new EventSource("/api/events");
    source.onopen = stopPolling;
    source.onerror = startPolling;          // EventSource reconnects on its own
    source.onmessage = function (e) {
      try {
        var payload = JSON.parse(e.data);
        handleEvent(payload.type, payload.data || {});
      } catch (err) { /* keep the pill calm on malformed frames */ }
    };
  }

  // ---------------------------------------------------------------- cursor-look gesture (rAF throttled)
  function applyEyeLook() {
    eyeLookRaf = 0;
    if (!pendingEyeCoords || isDragging) return;
    var rect = orb.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    var nx = (pendingEyeCoords.x - (rect.left + rect.width / 2)) / (rect.width / 2);
    var ny = (pendingEyeCoords.y - (rect.top + rect.height / 2)) / (rect.height / 2);
    var mag = Math.hypot(nx, ny);
    if (mag > 1) {
      nx /= mag;
      ny /= mag;
    }
    orb.style.setProperty("--eye-x", (nx * 3.8).toFixed(2) + "px");
    orb.style.setProperty("--eye-y", (ny * 2.6).toFixed(2) + "px");
  }

  orb.addEventListener("mousemove", function (event) {
    if (isDragging) return;
    pendingEyeCoords = { x: event.clientX, y: event.clientY };
    if (!eyeLookRaf) eyeLookRaf = window.requestAnimationFrame(applyEyeLook);
  });

  orb.addEventListener("mouseleave", function () {
    if (eyeLookRaf) {
      window.cancelAnimationFrame(eyeLookRaf);
      eyeLookRaf = 0;
    }
    pendingEyeCoords = null;
    orb.style.setProperty("--eye-x", "0px");
    orb.style.setProperty("--eye-y", "0px");
  });

  // ---------------------------------------------------------------- click vs drag & double-click
  function beginDragCandidate(event, fromOrb) {
    if (event.button !== 0) return;
    if (contextMenu && contextMenu.contains(event.target)) return;
    if (isContextMenuOpen()) closeContextMenu();
    event.preventDefault();
    dragState = {
      startX: event.screenX,
      startY: event.screenY,
      triggered: false,
      shiftKey: !!event.shiftKey,
      fromOrb: !!fromOrb
    };
  }

  orb.addEventListener("mousedown", function (event) {
    beginDragCandidate(event, true);
  });

  tickerText.addEventListener("mousedown", function (event) {
    beginDragCandidate(event, false);
  });

  window.addEventListener("mousemove", function (event) {
    if (!dragState || dragState.triggered) return;
    var dx = event.screenX - dragState.startX;
    var dy = event.screenY - dragState.startY;
    if (Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;

    dragState.triggered = true;
    isDragging = true;
    clearAutoCollapseTimer();
    if (singleClickTimer) {
      window.clearTimeout(singleClickTimer);
      singleClickTimer = null;
    }
    var tilt = Math.max(-16, Math.min(16, dx * 1.0));
    pill.style.setProperty("--drag-tilt", tilt.toFixed(1) + "deg");
    pill.classList.add("is-dragging");

    api("/api/pill/drag").then(function (result) {
      if (!result || !result.ok) throw new Error(result && result.error || "The pill could not be moved.");
    }).catch(function (err) {
      showRequestError("Pill drag failed", err);
    }).finally(function () {
      isDragging = false;
      lastDragEndAt = Date.now();
      dragState = null;
      pill.classList.remove("is-dragging");
      pill.style.setProperty("--drag-tilt", "0deg");
      scheduleAutoCollapse();
    });
  });

  window.addEventListener("mouseup", function () {
    if (!dragState) return;
    var wasTriggered = dragState.triggered;
    var fromOrb = dragState.fromOrb;
    var shiftKey = dragState.shiftKey;
    dragState = null;
    if (wasTriggered || (Date.now() - lastDragEndAt < DRAG_SUPPRESS_CLICK_MS)) return;
    if (!fromOrb) return;

    if (singleClickTimer) {
      window.clearTimeout(singleClickTimer);
      singleClickTimer = null;
      if (shiftKey) {
        api("/api/window/show_main").catch(function () {});
      } else {
        expandToBar({ focusInput: false, startMic: true });
      }
      return;
    }

    singleClickTimer = window.setTimeout(function () {
      singleClickTimer = null;
      if (mode === "orb") {
        expandToBar({ focusInput: true });
      } else {
        activatePillInput();
      }
    }, DBLCLICK_WINDOW_MS);
  });

  // ---------------------------------------------------------------- buttons & context menu
  micBtn.addEventListener("click", onMicClick);
  if (copyBtn) copyBtn.addEventListener("click", onCopyClick);
  if (stopBtn) stopBtn.addEventListener("click", onStopClick);
  if (retryCloudBtn) retryCloudBtn.addEventListener("click", onRetryCloudClick);

  if (collapseBtn) {
    collapseBtn.addEventListener("click", function () {
      collapseToOrb();
    });
  }

  expandBtn.addEventListener("click", function () {
    api("/api/window/show_main").catch(function () {});
  });

  hideBtn.addEventListener("click", function () {
    api("/api/pill/hide").catch(function () {});
  });

  pill.addEventListener("contextmenu", function (event) {
    event.preventDefault();
    var nativeApi = window.pywebview && window.pywebview.api;
    if (nativeApi && typeof nativeApi.show_pill_context_menu === "function") {
      try {
        Promise.resolve(nativeApi.show_pill_context_menu()).catch(function (err) {
          console.error("Native pill context menu failed:", err);
          openContextMenu();
        });
        return;
      } catch (err) {
        console.error("Native pill context menu failed:", err);
      }
    }
    openContextMenu();
  });

  if (contextMenu) {
    contextMenu.addEventListener("click", function (event) {
      var btn = event.target.closest("[data-action]");
      if (!btn) return;
      var action = btn.getAttribute("data-action");
      closeContextMenu();
      if (action === "open-main") {
        api("/api/window/show_main").catch(function () {});
      } else if (action === "reset-pos") {
        api("/api/pill/reset_pos").then(function (result) {
          if (!result || !result.ok) throw new Error(result && result.error || "The pill could not be centered.");
          setTicker("Pill centered");
        }).catch(function (err) {
          showRequestError("Pill reset failed", err);
        });
      } else if (action === "hide") {
        api("/api/pill/hide").catch(function () {});
      }
    });
    contextMenu.addEventListener("toggle", function () {
      if (!isContextMenuOpen()) scheduleAutoCollapse();
    });
  }

  window.addEventListener("click", function (event) {
    if (!supportsPopover && isContextMenuOpen() && contextMenu && !contextMenu.contains(event.target)) {
      closeContextMenu();
      scheduleAutoCollapse();
    }
  });

  pill.addEventListener("mouseenter", function () {
    scheduleAutoCollapse();
  });

  pill.addEventListener("mouseleave", function () {
    scheduleAutoCollapse();
  });

  window.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    if (isContextMenuOpen()) {
      closeContextMenu();
      scheduleAutoCollapse();
    } else if (mode === "bar") {
      collapseToOrb();
    }
  });

  commandInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.isComposing) onCommandSubmit();
    if (e.key === "Escape") {
      commandInput.blur();
      collapseToOrb();
      return;
    }
    if (e.key !== "Enter") {
      if ((commandInput.value || "").trim() === "") scheduleAutoCollapse();
      else clearAutoCollapseTimer();
    }
  });
  commandInput.addEventListener("focus", scheduleAutoCollapse);
  commandInput.addEventListener("input", function () {
    if ((commandInput.value || "").trim() !== "") clearAutoCollapseTimer();
    else scheduleAutoCollapse();
  });
  commandInput.addEventListener("blur", scheduleAutoCollapse);

  function activatePillInput() {
    if (mode !== "bar") return;
    var now = Date.now();
    scheduleAutoCollapse();
    commandInput.focus();
    if (now - lastNativeFocusRequest < 120) return;
    lastNativeFocusRequest = now;
    api("/api/pill/focus").then(function () {
      if (mode !== "bar") return;
      commandInput.focus();
      scheduleAutoCollapse();
    }).catch(function (err) {
      showRequestError("Input focus failed", err);
    });
  }
  commandInput.addEventListener("pointerdown", activatePillInput);
  commandInput.addEventListener("mousedown", activatePillInput);
  commandInput.addEventListener("click", function () {
    if (mode !== "bar") return;
    commandInput.focus();
    scheduleAutoCollapse();
  });

  // ---------------------------------------------------------------- init
  pill.setAttribute("data-state", state);
  setModeUI(mode);
  syncPillWave(state);
  syncStatusChip(state, thinkingRoute);
  animateEntrance();
  api("/api/pill/state", { method: "GET" }).then(function (info) {
    if (info && (info.mode === "orb" || info.mode === "bar")) {
      setModeUI(info.mode);
      if (info.mode === "bar") scheduleAutoCollapse();
    }
    if (info && info.last_prompt) lastPromptText = String(info.last_prompt).trim();
    if (info && info.last_reply) lastReplyText = String(info.last_reply).trim();
  }).catch(function () {});
  connectEventStream();
  window.setInterval(checkStuckState, STUCK_CHECK_MS);
})();
