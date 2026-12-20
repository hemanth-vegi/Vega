// ===================================================
// VEGA 2.0 - extra settings: "just talk", PIN and lock, keys, quit
// ===================================================

(function () {
  const $ = (id) => document.getElementById(id);

  const OLD_COPY = "An OLD copy of Vega is still running in the background, so this doesn't work yet. " +
                   "Double-click the Vega icon on your desktop: the new Vega replaces the old one.";

  function post(url, body) {
    const fetchFunc = (typeof window !== "undefined" && window.apiFetch) ? window.apiFetch : fetch;
    return fetchFunc(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) })
      .then(async r => {
        const contentType = r.headers.get("content-type");
        if (contentType && contentType.includes("application/json")) {
          return r.json();
        }
        const text = await r.text();
        try { return JSON.parse(text); }
        catch (e) { return { ok: false, error: (r.status === 404 || r.status === 405) ? OLD_COPY : `Vega error ${r.status}. Look in debug_vega.log.` }; }
      });
  }

  // The page is new but the program behind it is old (an update while Vega kept running): say so clearly.
  fetch("/api/status").then(r => r.json()).then(st => {
    const pageVersion = window.VegaFrontendVersion;
    if (!pageVersion || st.version === pageVersion) return;
    const bar = document.createElement("div");
    bar.style.cssText = "position:fixed;top:0;left:0;right:0;z-index:100000;background:#18181d;color:#f2f2f6;" +
                        "border-bottom:1px solid rgba(244,63,94,0.4);padding:10px 16px;" +
                        "font:500 13px 'Segoe UI Variable Text','Segoe UI',system-ui,sans-serif;text-align:center";
      bar.textContent = OLD_COPY;
    document.body.appendChild(bar);
  }).catch(() => {});

  function fill(st) {
    if (!st) return;
    if ($("direct-toggle-check")) $("direct-toggle-check").checked = !!st.talk_without_wake;
    if ($("voice-toggle-check") && st.voice_on !== undefined) $("voice-toggle-check").checked = !!st.voice_on;
    if ($("cloud-speech-check")) {
      $("cloud-speech-check").checked = false;
      $("cloud-speech-check").disabled = true;
    }
    if ($("speech-language-select")) $("speech-language-select").value = st.voice_language || "auto";
    const sel = $("lock-minutes-select");
    if (sel && st.lock_minutes !== undefined) {
      const v = String(st.lock_minutes);
      if (![...sel.options].some(o => o.value === v)) sel.add(new Option(`${v} minutes`, v));
      sel.value = v;
    }
    const lockOnStartCheck = $("lock-on-start-check");
    if (lockOnStartCheck && st.lock_on_start !== undefined) {
      lockOnStartCheck.checked = !!st.lock_on_start;
    }
    if (st.has_pin === false && $("pin-old")) $("pin-old").placeholder = "(no PIN yet)";
    if (st.keys) {
      $("gemini-key-status").textContent = st.keys.gemini ? "A Gemini key is saved. Paste a new one only to replace it." : "No Gemini key yet: Vega uses the laptop model only.";
      $("telegram-key-status").textContent = st.keys.telegram ? "A Telegram token is saved. Paste a new one only to replace it." : "No Telegram token yet: the phone link is off.";
    }
    ["groq", "cerebras", "openrouter", "mistral", "nvidia", "cohere", "zai"].forEach(n => {
      const el = $(n + "-key-status");
      if (el && st.keys) el.textContent = st.keys[n] ? "A key is saved. Paste a new one only to replace it." : "No key yet.";
    });
    const cfStatus = $("cloudflare-key-status");
    if (cfStatus && st.keys) {
      cfStatus.textContent = st.keys.cloudflare ? "Cloudflare credentials saved. Paste new ones only to replace them." : "No Cloudflare credentials yet.";
    }
    const activeBrainMode = st.brain_mode_setting
      || (st.brain_mode && st.brain_mode.toLowerCase().includes("offline") && st.private_mode
        ? "offline"
        : (st.private_mode ? "private" : "online"));
    document.querySelectorAll(".segmented-control .seg-btn").forEach(b =>
      b.classList.toggle("active", b.dataset.mode === activeBrainMode));
  }

  const vegaVoiceSelect = $("vega-voice-select");
  const vegaVoiceStatus = $("vega-voice-status");
  const vegaVoiceTest = $("vega-voice-test");
  const personaModeSelect = $("persona-mode-select");
  const coachToggleCheck = $("coach-toggle-check");
  if (vegaVoiceSelect || personaModeSelect || coachToggleCheck) {
    fetch("/api/settings/persona").then(r => r.json()).then(res => {
      if (!res || !res.ok) return;
      if (vegaVoiceSelect && [...vegaVoiceSelect.options].some(o => o.value === res.tts_voice)) {
        vegaVoiceSelect.value = res.tts_voice;
      }
      if (personaModeSelect && res.persona_mode && [...personaModeSelect.options].some(o => o.value === res.persona_mode)) {
        personaModeSelect.value = res.persona_mode;
      }
      if (coachToggleCheck && (res.english_coach_enabled !== undefined || res.english_coach !== undefined)) {
        coachToggleCheck.checked = !!(res.english_coach_enabled ?? res.english_coach);
      }
    }).catch(() => {});
  }
  if (personaModeSelect) {
    personaModeSelect.addEventListener("change", () => {
      post("/api/settings/persona", { persona_mode: personaModeSelect.value }).catch(() => {});
    });
  }
  if (coachToggleCheck) {
    coachToggleCheck.addEventListener("change", () => {
      post("/api/settings/persona", {
        english_coach: coachToggleCheck.checked,
        english_coach_enabled: coachToggleCheck.checked,
      }).catch(() => {});
    });
  }
  if (vegaVoiceSelect) {
    vegaVoiceSelect.addEventListener("change", async () => {
      if (vegaVoiceStatus) vegaVoiceStatus.textContent = "Saving voice…";
      try {
        const res = await post("/api/settings/persona", { tts_voice: vegaVoiceSelect.value });
        if (!res || !res.ok) throw new Error((res && res.error) || "Couldn't save the voice.");
        if (vegaVoiceStatus) vegaVoiceStatus.textContent = "Saved. Chat and the floating pill now use this voice.";
      } catch (error) {
        if (vegaVoiceStatus) vegaVoiceStatus.textContent = error.message;
      }
    });
  }

  if (vegaVoiceTest && vegaVoiceSelect) {
    vegaVoiceTest.addEventListener("click", async () => {
      if (!window.VegaAudioManager) {
        if (vegaVoiceStatus) vegaVoiceStatus.textContent = "Voice playback is unavailable.";
        return;
      }
      vegaVoiceTest.disabled = true;
      if (vegaVoiceStatus) vegaVoiceStatus.textContent = "Playing voice sample…";
      let sampleAudio = null;
      try {
        await window.VegaAudioManager.stopAllSpeech(false);
        const response = await fetch("/api/voice/speak", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: "Hello. This is Vega. Can you hear me?", voice: vegaVoiceSelect.value })
        });
        const result = await response.json();
        if (result.ok && result.audio_base64) {
          const audio = new Audio(`data:${result.format || "audio/mpeg"};base64,${result.audio_base64}`);
          sampleAudio = audio;
          const clearAudio = () => {
            if (window.__vegaAudioPlayer === audio) window.__vegaAudioPlayer = null;
            if (window.VegaAudioManager.currentAudio === audio) window.VegaAudioManager.currentAudio = null;
          };
          window.__vegaAudioPlayer = audio;
          window.VegaAudioManager.currentAudio = audio;
          audio.addEventListener("ended", clearAudio, { once: true });
          audio.addEventListener("error", clearAudio, { once: true });
          await audio.play();
          if (vegaVoiceStatus) vegaVoiceStatus.textContent = "Voice sample played.";
        } else if (result.browser_fallback_allowed && window.speechSynthesis) {
          const utterance = new SpeechSynthesisUtterance("Hello. This is Vega. Can you hear me?");
          utterance.lang = vegaVoiceSelect.value.startsWith("te-") ? "te-IN" : "en-IN";
          window.speechSynthesis.speak(utterance);
          if (vegaVoiceStatus) vegaVoiceStatus.textContent = "Using offline browser voice.";
        } else {
          throw new Error(result.error || "Voice sample could not be generated.");
        }
      } catch (error) {
        if (sampleAudio && window.__vegaAudioPlayer === sampleAudio) window.__vegaAudioPlayer = null;
        if (sampleAudio && window.VegaAudioManager.currentAudio === sampleAudio) {
          window.VegaAudioManager.currentAudio = null;
        }
        if (vegaVoiceStatus) vegaVoiceStatus.textContent = error.message || "Voice sample could not be played.";
      } finally {
        vegaVoiceTest.disabled = false;
      }
    });
  }

  $("direct-toggle-check").addEventListener("change", (e) =>
    post("/api/settings/update", { key: "talk_without_wake", value: e.target.checked }));

  const VOICE_LINES = ["Hey Vega, what's the weather today?", "Hey Vega, open YouTube and play some music.",
    "Hey Vega, remind me to study Linux at seven.", "Hey Vega, it's me. Unlock please."];
  $("voice-setup-btn").addEventListener("click", async () => {
    const btn = $("voice-setup-btn"), msg = $("voice-setup-msg");
    btn.disabled = true;
    try {
      for (let i = 0; i < VOICE_LINES.length; i++) {
        msg.innerHTML = `Recording ${i + 1} of ${VOICE_LINES.length}. Say in your normal voice:<br><b>“${VOICE_LINES[i]}”</b>`;
        let res = await post("/api/voice/enroll_clip", { first: i === 0 });
        if (!res.ok) {  // one more try for this sentence
          msg.innerHTML = `${res.error}<br>Again: <b>“${VOICE_LINES[i]}”</b>`;
          res = await post("/api/voice/enroll_clip", {});
          if (!res.ok) { msg.textContent = res.error; return; }
        }
      }
      msg.textContent = "Saving your voice…";
      const done = await post("/api/voice/enroll_finish", {});
      msg.textContent = done.ok ? done.text : done.error;
    } catch (e) {
      msg.textContent = "Error: " + e.message;
    } finally {
      btn.disabled = false;
    }
  });

  $("lock-minutes-select").addEventListener("change", (e) =>
    post("/api/settings/lock_minutes", { minutes: +e.target.value }).then(res => {
      $("pin-msg").textContent = res.ok ? (res.minutes ? `I'll lock myself after ${res.minutes} minutes without use.` :
        "I'll only lock when I start.") : "Couldn't change that.";
    }));

  const lockOnStartCheck = $("lock-on-start-check");
  if (lockOnStartCheck) {
    lockOnStartCheck.addEventListener("change", (e) =>
      post("/api/settings/lock_on_start", { lock_on_start: e.target.checked }).then(res => {
        $("pin-msg").textContent = res && res.ok
          ? (e.target.checked ? "Vega will lock on startup." : "Startup lock disabled.")
          : "Couldn't change startup lock.";
      })
    );
  }

  $("pin-save-btn").addEventListener("click", () => {
    const old = $("pin-old").value, a = $("pin-new").value, b = $("pin-new2").value;
    if (a !== b) { $("pin-msg").textContent = "The two new PINs are different. Try again."; return; }
    post("/api/pin/set", { old, new: a }).then(res => {
      $("pin-msg").textContent = res.ok ? "New PIN saved. ✓" : res.error;
      if (res.ok) ["pin-old", "pin-new", "pin-new2"].forEach(id => ($(id).value = ""));
    });
  });

  function clearBox(id) {
    const el = $(id);
    el.value = "";
    el.dispatchEvent(new Event("input"));   // resets the "✓ N characters" counter
  }

  function saveKey(inputId, field, statusId) {
    const v = $(inputId).value.trim();
    if (!v) return;
    $(statusId).textContent = "Saving…";
    post("/api/keys", { [field]: v }).then(res => {
      clearBox(inputId);
      if (!res.ok) { $(statusId).textContent = res.error || "Couldn't save it."; return; }
      $(statusId).textContent = res.gemini || res.telegram || "Saved.";
      if (field !== "telegram_token") window.dispatchEvent(new Event("vega:provider-keys-changed"));
    }).catch(err => ($(statusId).textContent = "Error: " + err.message));
  }
  $("gemini-key-save").addEventListener("click", () => saveKey("gemini-key-input", "gemini_api_key", "gemini-key-status"));
  $("telegram-token-save").addEventListener("click", () => saveKey("telegram-token-input", "telegram_token", "telegram-key-status"));

  ["groq", "cerebras", "openrouter", "mistral", "nvidia", "cohere", "zai"].forEach(n => {
    const b = $(n + "-key-save");
    if (b) b.addEventListener("click", () => {
      const v = $(n + "-key-input").value.trim();
      if (!v) return;
      $(n + "-key-status").textContent = "Saving and testing…";
      post("/api/keys", { [n + "_api_key"]: v }).then(res => {
        clearBox(n + "-key-input");
        $(n + "-key-status").textContent = res.ok
          ? (res[n] || "Saved, but this Vega is an OLD copy still running. Click Settings → Quit Vega, then open her again from the desktop icon.")
          : (res.error || "Couldn't save it.");
        if (res.ok) window.dispatchEvent(new Event("vega:provider-keys-changed"));
        showBrains();
      }).catch(err => ($(n + "-key-status").textContent = "Error: " + err.message));
    });
  });

  const cfBtn = $("cloudflare-key-save");
  if (cfBtn) {
    cfBtn.addEventListener("click", () => {
      const acc = $("cloudflare-account-input") ? $("cloudflare-account-input").value.trim() : "";
      const tok = $("cloudflare-key-input") ? $("cloudflare-key-input").value.trim() : "";
      if (!acc && !tok) return;
      const statusEl = $("cloudflare-key-status");
      if (statusEl) statusEl.textContent = "Saving and testing…";
      const payload = {};
      if (acc) payload.cloudflare_account_id = acc;
      if (tok) payload.cloudflare_api_key = tok;
      post("/api/keys", payload).then(res => {
        if ($("cloudflare-key-input")) clearBox("cloudflare-key-input");
        if (statusEl) {
          statusEl.textContent = res.ok
            ? (res.cloudflare || "Saved.")
            : (res.error || "Couldn't save it.");
        }
        if (res.ok) window.dispatchEvent(new Event("vega:provider-keys-changed"));
        showBrains();
      }).catch(err => {
        if (statusEl) statusEl.textContent = "Error: " + err.message;
      });
    });
  }

  function showBrains() {
    fetch("/api/brains").then(r => r.json()).then(res => {
      const box = $("brains-list");
      if (!box) return;
      if (!res.ok) { box.textContent = "Couldn't check."; return; }
      const state = {
        ready: "Ready",
        limit: "Rate limited",
        nokey: "No key",
        invalid: "Invalid key",
        busy: "Busy",
        unavailable: "Unavailable"
      };
      box.innerHTML = res.brains.map(b => `<span class="brain-state">${state[b.state] || "Unavailable"}</span> <b>${b.name}</b>: ${b.text}`).join("<br>");
    }).catch(() => {
      const box = $("brains-list");
      if (box) box.textContent = "This Vega is an OLD copy still running. Click Quit Vega (at the bottom of Settings), then open her again from the desktop icon.";
    });
  }
  $("brains-refresh").addEventListener("click", showBrains);

  // Key boxes: show that something was pasted (the key itself stays hidden), plus Paste and Show buttons
  document.querySelectorAll('input[type="password"][id$="-key-input"], #telegram-token-input').forEach(inp => {
    const row = inp.closest(".inline-row");
    if (!row) return;
    const hint = document.createElement("span");
    hint.className = "key-count";
    hint.style.cssText = "font-size:12px;opacity:.75;margin-left:6px;white-space:nowrap";
    const mk = (label, title, fn) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "mini-btn"; b.textContent = label; b.title = title;
      b.addEventListener("click", fn);
      return b;
    };
    const update = () => {
      const n = inp.value.length;
      hint.textContent = n ? `✓ ${n} characters` : "";
    };
    inp.addEventListener("input", update);
    inp.addEventListener("paste", () => setTimeout(update, 50));
    const save = row.querySelector("button.accent");
    row.insertBefore(mk("Paste", "Paste from the clipboard", () => {
      inp.focus();
      if (navigator.clipboard && navigator.clipboard.readText) {
        navigator.clipboard.readText().then(t => { inp.value = (t || "").trim(); update(); })
          .catch(() => { hint.textContent = "Click the box and press Ctrl + V"; });
      } else {
        hint.textContent = "Click the box and press Ctrl + V";
      }
    }), save);
    const showButton = mk("Show", "Show or hide what you typed", () => {
      inp.type = inp.type === "password" ? "text" : "password";
      showButton.textContent = inp.type === "password" ? "Show" : "Hide";
    });
    row.insertBefore(showButton, save);
    row.insertBefore(hint, save);
  });

  $("open-vega-folder-btn").addEventListener("click", () => post("/api/open_folder", { folder: "vega" }));

  const profileNameInput = $("profile-name-input");
  const profileAboutInput = $("profile-about-input");
  const profileStyleInput = $("profile-style-input");
  const profileContactsMessage = $("profile-contacts-msg");
  const contactsList = $("contacts-list");
  const contactNameInput = $("contact-name-input");
  const contactAliasesInput = $("contact-aliases-input");
  const contactPhoneInput = $("contact-phone-input");
  let editingContactKey = "";

  function profileMessage(text, isError = false) {
    if (!profileContactsMessage) return;
    profileContactsMessage.textContent = text || "";
    profileContactsMessage.style.color = isError ? "var(--danger, #f87171)" : "";
  }

  async function loadPersonalSettings() {
    const fetchFunc = (typeof window !== "undefined" && window.apiFetch) ? window.apiFetch : fetch;
    try {
      const [profileRes, contactsRes] = await Promise.all([
        fetchFunc("/api/settings/profile").then(r => r.json()),
        fetchFunc("/api/settings/contacts").then(r => r.json())
      ]);
      if (profileRes && profileRes.ok && profileRes.profile) {
        profileNameInput.value = profileRes.profile.name || "";
        profileAboutInput.value = profileRes.profile.about || "";
        profileStyleInput.value = profileRes.profile.style || "";
      } else if (profileRes && profileRes.error) {
        profileMessage(profileRes.error, true);
      }
      if (contactsRes && contactsRes.ok) {
        renderContacts(contactsRes.contacts || []);
      } else if (contactsRes && contactsRes.error) {
        profileMessage(contactsRes.error, true);
      }
    } catch (error) {
      profileMessage("Couldn't load profile and contacts.", true);
    }
  }

  function renderContacts(contacts) {
    if (!contactsList) return;
    contactsList.replaceChildren();
    if (!contacts.length) {
      const empty = document.createElement("div");
      empty.className = "setting-hint";
      empty.textContent = "No contacts saved yet.";
      contactsList.appendChild(empty);
      return;
    }
    contacts.forEach(contact => {
      const row = document.createElement("div");
      row.className = "settings-contact-row";
      const details = document.createElement("div");
      details.className = "settings-contact-details";
      const aliases = Array.isArray(contact.aliases) && contact.aliases.length
        ? ` · ${contact.aliases.join(", ")}` : "";
      details.textContent = `${contact.name}${aliases} · ${contact.phone}`;
      const actions = document.createElement("div");
      actions.className = "inline-row";
      const edit = document.createElement("button");
      edit.type = "button";
      edit.className = "mini-btn";
      edit.textContent = "Edit";
      edit.addEventListener("click", () => {
        editingContactKey = contact.key;
        contactNameInput.value = contact.name || "";
        contactAliasesInput.value = (contact.aliases || []).join(", ");
        contactPhoneInput.value = contact.phone || "";
        profileMessage(`Editing ${contact.name}.`);
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "mini-btn";
      remove.textContent = "Delete";
      remove.addEventListener("click", async () => {
        if (!window.confirm(`Remove ${contact.name} from Vega's contacts?`)) return;
        const res = await post("/api/settings/contacts", { action: "delete", key: contact.key });
        if (res && res.ok) {
          if (editingContactKey === contact.key) clearContactForm();
          await loadContactList();
          profileMessage("Contact removed.");
        } else {
          profileMessage((res && res.error) || "Couldn't remove that contact.", true);
        }
      });
      actions.append(edit, remove);
      row.append(details, actions);
      contactsList.appendChild(row);
    });
  }

  async function loadContactList() {
    const fetchFunc = (typeof window !== "undefined" && window.apiFetch) ? window.apiFetch : fetch;
    const res = await fetchFunc("/api/settings/contacts").then(r => r.json());
    if (!res || !res.ok) throw new Error((res && res.error) || "Couldn't load contacts.");
    renderContacts(res.contacts || []);
  }

  function clearContactForm() {
    editingContactKey = "";
    contactNameInput.value = "";
    contactAliasesInput.value = "";
    contactPhoneInput.value = "";
  }

  if (profileNameInput && profileAboutInput && profileStyleInput && profileContactsMessage && contactsList) {
    $("profile-save-btn").addEventListener("click", async () => {
      const res = await post("/api/settings/profile", {
        name: profileNameInput.value,
        about: profileAboutInput.value,
        style: profileStyleInput.value
      });
      profileMessage(res && res.ok ? "Profile saved." : (res && res.error) || "Couldn't save the profile.", !res || !res.ok);
    });
    $("contact-save-btn").addEventListener("click", async () => {
      const res = await post("/api/settings/contacts", {
        action: "save",
        old_key: editingContactKey,
        name: contactNameInput.value,
        aliases: contactAliasesInput.value,
        phone: contactPhoneInput.value
      });
      if (res && res.ok) {
        clearContactForm();
        await loadContactList();
        profileMessage("Contact saved.");
      } else {
        profileMessage((res && res.error) || "Couldn't save the contact.", true);
      }
    });
    $("contact-clear-btn").addEventListener("click", () => {
      clearContactForm();
      profileMessage("");
    });
    loadPersonalSettings();
  }

  const resetBtn = $("btn-reset-vega-data");
  if (resetBtn) {
    resetBtn.addEventListener("click", async () => {
      if (!confirm("Reset Vega chat histories, memories, databases, and logs? This cannot be undone. Your profile, contacts, and voiceprints will be preserved.")) return;
      try {
        resetBtn.disabled = true;
        resetBtn.textContent = "Resetting...";
        const res = await post("/api/settings/reset_data", {});
        if (res && res.status === "ok") {
          alert("Vega runtime memory and data have been reset. Your profile, contacts, and voiceprints were preserved.");
          window.location.reload();
        } else {
          alert("Reset failed: " + (res?.message || "Unknown error"));
        }
      } catch (err) {
        alert("Error during data reset: " + err.message);
      } finally {
        resetBtn.disabled = false;
        resetBtn.textContent = "Reset All Memory & Data";
      }
    });
  }

  $("quit-vega-btn").addEventListener("click", () => {
    if (!confirm("Quit Vega?\n\n“Hey Vega”, reminders and the phone link stop until you open her again.\n" +
                 "(To just hide her, close the window: she keeps running by the clock.)")) return;
    post("/api/quit").finally(() => {
      document.body.innerHTML = '<div style="padding:40px;font-family:Segoe UI,sans-serif;color:#aaa">Vega has quit. You can close this window.</div>';
    });
  });

  window.VegaSettings = { fill };
})();
