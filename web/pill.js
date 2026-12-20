/* Vega floating pill — live state sync.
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
    "/api/pill/quick",
    "/api/pill/diagnostic",
    "/api/pill/focus",
    "/api/pill/drag",
    "/api/pill/reset_pos",
    "/api/window/show_main"
  ];

  var READY_TEXT = "Ready — say “Hey Vega”";
  var POLL_INTERVAL_MS = 20000;   // fallback poll while the SSE stream is down
  var TICKER_MAX = 90;            // keep reply snippets concise
  var DONE_BLOOM_MS = 1050;       // brief warm bloom before settling to idle

  var pill = document.getElementById("pill");
  var pillWave = document.getElementById("pill-wave");
  var orb = document.getElementById("pill-orb");
  var tickerText = document.getElementById("pill-ticker-text");
  var commandInput = document.getElementById("pill-input");
  var micBtn = document.getElementById("pill-mic-btn");
  var expandBtn = document.getElementById("pill-expand-btn");
  var hideBtn = document.getElementById("pill-hide-btn");

  var state = "ready";
  var micBusy = false;
  var appLocked = false;
  var pollTimer = null;
  var doneTimer = null;
  var lastNativeFocusRequest = 0;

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

  function el(id) {
    return document.getElementById(id);
  }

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

  function setTicker(text) {
    var line = (text || "").replace(/\s+/g, " ").trim();
    if (!line) return;
    if (line.length > TICKER_MAX) line = line.slice(0, TICKER_MAX - 1) + "…";
    tickerText.textContent = line;
    tickerText.title = line;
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

  function applyState(next, ticker, options) {
    if (ticker) setTicker(ticker);
    var skipDoneBloom = !!(options && options.skipDoneBloom);
    var finishingWork = !skipDoneBloom &&
      !appLocked &&
      next === "ready" &&
      (state === "thinking" || state === "speaking" || state === "executing");

    if (finishingWork) {
      clearDoneTimer();
      state = "done";
      pill.setAttribute("data-state", "done");
      micBtn.classList.remove("recording");
      micBtn.title = "Talk (Ctrl+Alt+V) — tap while Vega speaks to interrupt her";
      syncPillWave(state);
      doneTimer = window.setTimeout(function () {
        doneTimer = null;
        if (state === "done" && !appLocked) {
          state = "ready";
          pill.setAttribute("data-state", "ready");
          syncPillWave(state);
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
    applyState("ready", prefix + ": " + detail, { skipDoneBloom: true });
  }

  // Vega's "speaking" badge must not be cut short by an early "Ready" status:
  // the reply ticker keeps the pill on speaking until TTS really stops.
  function applyStatusBadge(badge, text) {
    if (appLocked) {
      applyState("locked");
      return;
    }
    if (state === "speaking" && badge === "ready") return;
    if (state === "done" && badge === "ready") {
      if (text) setTicker(text);
      return;
    }
    if (state === "listening" && badge === "thinking") applyState("thinking", text);
    else applyState(badge || "ready", text);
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
    setTicker("You: " + text);
    applyState("thinking");
    api("/api/pill/quick", { body: JSON.stringify({ text: text }) }).then(function (result) {
      if (!result || !result.ok) showRequestError("Command failed", result && result.error);
    }).catch(function (err) {
      showRequestError("Command failed", err);
    });
  }

  // ---------------------------------------------------------------- SSE sync
  function handleEvent(type, data) {
    if (type === "pill_state") {
      if (data.visible) animateEntrance();
    } else if (type === "pill_focus") {
      commandInput.focus();
    } else if (type === "connected") {
      appLocked = !!data.locked;
      if (data.locked) applyState("locked", "Locked — say “Hey Vega” to unlock");
      else applyState("ready", data.status || READY_TEXT);
    } else if (type === "status") {
      applyStatusBadge(data.badge, data.text);
    } else if (type === "wake" || type === "wake_word_detected") {
      applyState("listening", "Yes? I'm listening…");
    } else if (type === "voice_input") {
      setTicker("You: " + (data.text || ""));
      if (!appLocked) applyState("thinking");
    } else if (type === "voice_response") {
      var reply = data.text || "";
      setTicker("Vega: " + reply);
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
        applyState("executing", data.step || "Running command…");
      } else if (data && data.status === "completed" && state === "executing") {
        applyState("ready", data.summary || READY_TEXT);
      } else if (data && (data.status === "failed" || data.status === "cancelled") && state === "executing") {
        applyState("ready", data.summary || READY_TEXT, { skipDoneBloom: true });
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

  // ---------------------------------------------------------------- buttons
  micBtn.addEventListener("click", onMicClick);

  expandBtn.addEventListener("click", function () {
    api("/api/window/show_main").catch(function () {});
  });

  hideBtn.addEventListener("click", function () {
    api("/api/pill/hide").catch(function () {});
  });

  orb.addEventListener("mousedown", function (event) {
    if (event.button !== 0) return;
    event.preventDefault();
    api("/api/pill/drag").then(function (result) {
      if (!result || !result.ok) throw new Error(result && result.error || "The pill could not be moved.");
    }).catch(function (err) {
      showRequestError("Pill drag failed", err);
    });
  });

  orb.addEventListener("dblclick", function (event) {
    event.preventDefault();
    api("/api/pill/reset_pos").then(function (result) {
      if (!result || !result.ok) throw new Error(result && result.error || "The pill could not be centered.");
      setTicker("Pill centered");
    }).catch(function (err) {
      showRequestError("Pill reset failed", err);
    });
  });

  commandInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.isComposing) onCommandSubmit();
    if (e.key === "Escape") commandInput.blur();
  });
  function activatePillInput() {
    var now = Date.now();
    commandInput.focus();
    if (now - lastNativeFocusRequest < 120) return;
    lastNativeFocusRequest = now;
    api("/api/pill/focus").then(function () {
      commandInput.focus();
    }).catch(function (err) {
      showRequestError("Input focus failed", err);
    });
  }
  commandInput.addEventListener("pointerdown", activatePillInput);
  commandInput.addEventListener("mousedown", activatePillInput);
  commandInput.addEventListener("click", function () {
    commandInput.focus();
  });

  pill.setAttribute("data-state", state);
  syncPillWave(state);
  animateEntrance();
  connectEventStream();
})();
