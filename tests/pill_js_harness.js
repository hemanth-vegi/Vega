// Runs the real web/pill.js against a tiny fake page with a manual clock, for tests/test_bug_audit_fixes.py.
const fs = require("fs");
const path = require("path");
const vm = require("vm");

function makePage() {
  let now = 1000000;
  let timers = [];
  let nextId = 1;
  const calls = [];
  const replies = {};
  const elements = {};
  let eventSource = null;

  function element(id) {
    const classes = new Set();
    const attrs = {};
    const listeners = {};
    return {
      id, textContent: "", title: "", value: "", hovered: false, attrs, listeners,
      style: { setProperty() {}, cssText: "" },
      classList: {
        add: (c) => classes.add(c), remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
        toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
      },
      setAttribute: (k, v) => { attrs[k] = String(v); }, getAttribute: (k) => attrs[k],
      removeAttribute: (k) => { delete attrs[k]; },
      addEventListener: (name, fn) => { (listeners[name] = listeners[name] || []).push(fn); },
      matches(sel) { return sel === ":hover" ? this.hovered : false; },
      querySelector: () => null, contains: () => false, focus() {}, blur() {},
      getBoundingClientRect: () => ({ width: 1, height: 1, left: 0, top: 0 }),
    };
  }
  const get = (id) => (elements[id] = elements[id] || element(id));
  const setTimeoutFake = (fn, ms) => { timers.push({ id: nextId, at: now + (ms || 0), fn }); return nextId++; };
  const setIntervalFake = (fn, ms) => { timers.push({ id: nextId, at: now + ms, fn, every: ms }); return nextId++; };
  const clearFake = (id) => { timers = timers.filter((t) => t.id !== id); };
  class FakeDate extends Date { static now() { return now; } }
  class EventSourceFake { constructor() { eventSource = this; } }

  const win = {
    addEventListener() {}, matchMedia: () => ({ matches: false }),
    setTimeout: setTimeoutFake, clearTimeout: clearFake,
    setInterval: setIntervalFake, clearInterval: clearFake,
    requestAnimationFrame: (fn) => setTimeoutFake(fn, 16), cancelAnimationFrame: clearFake,
  };
  const sandbox = {
    window: win, console: { error() {}, log() {} }, Promise, JSON, Math, Array, Object, String, RegExp, Error,
    Date: FakeDate, HTMLElement: function () {}, EventSource: EventSourceFake,
    setInterval: setIntervalFake, clearInterval: clearFake, navigator: {},
    document: {
      getElementById: get, documentElement: element("html"), body: element("body"), activeElement: null,
      createElement: element, execCommand: () => false,
    },
    fetch(url, opts) {
      calls.push({ url, body: opts && opts.body });
      const reply = replies[url];
      if (reply instanceof Promise) return reply;
      if (reply instanceof Error) return Promise.reject(reply);
      return Promise.resolve({ ok: true, json: () => Promise.resolve(reply || { ok: true }) });
    },
  };
  const source = fs.readFileSync(path.join(__dirname, "..", "web", "pill.js"), "utf8");
  vm.runInNewContext(source, sandbox, { filename: "pill.js" });

  const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
  return {
    calls, replies, get, window: win, flush,
    async advance(ms) {
      const end = now + ms;
      for (;;) {
        await flush();
        const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        now = due.at;
        if (due.every) due.at += due.every; else timers = timers.filter((t) => t !== due);
        due.fn();
      }
      now = end;
      await flush();
    },
    async event(type, data) {
      eventSource.onmessage({ data: JSON.stringify({ type, data: data || {} }) });
      await flush();
    },
    ticker: () => get("pill-ticker-text").textContent,
    state: () => get("pill").attrs["data-state"],
  };
}

const READY = "Ready — say “Hey Vega”";
const scenarios = {
  async ticker_clears_old_reply() {
    const p = makePage();
    await p.event("voice_response", { text: "The build passed." });
    const shown = p.ticker();
    await p.advance(12500);
    return { shown, after: p.ticker(), ready: READY };
  },
  async failed_state_settles_to_ready() {
    const p = makePage();
    await p.event("voice_response", { text: "No network", failed: true });
    const during = p.state();
    await p.advance(12500);
    return { during, after: p.state(), ticker: p.ticker(), ready: READY };
  },
  async ticker_hides_handles_and_pii() {
    const p = makePage();
    const out = [];
    for (const text of ["Phone link on: Telegram bot @my_secret_bot", "mail me at some.one@example.com now",
      "calling +91 98765 43210", "focused hwnd=198182 ok", "It is 7:30 on 22 December 2026"]) {
      await p.event("notice", { text });
      out.push(p.ticker());
    }
    return out;
  },
  async stuck_thinking_resets_when_backend_is_idle() {
    const p = makePage();
    p.replies["/api/pill/state"] = { ok: true, busy: false, listening: false, speaking: false };
    await p.event("voice_input", { text: "hello" });
    const during = p.state();
    await p.advance(15000);
    const early = p.state();
    await p.advance(12000);
    return { during, early, after: p.state() };
  },
  async thinking_stays_while_backend_is_busy() {
    const p = makePage();
    p.replies["/api/pill/state"] = { ok: true, busy: true };
    await p.event("voice_input", { text: "hello" });
    await p.advance(60000);
    return { after: p.state() };
  },
  async native_menu_failure_opens_the_page_menu() {
    const p = makePage();
    p.window.pywebview = { api: { show_pill_context_menu: () => Promise.reject(new Error("no window")) } };
    p.get("pill").listeners.contextmenu[0]({ preventDefault() {} });
    await p.flush();
    const fallback = p.get("pill-context-menu").classList.contains("is-open");
    const q = makePage();
    q.window.pywebview = { api: { show_pill_context_menu: () => Promise.resolve(true) } };
    q.get("pill").listeners.contextmenu[0]({ preventDefault() {} });
    await q.flush();
    return { fallback, nativeOnly: q.get("pill-context-menu").classList.contains("is-open") };
  },
  async bar_content_waits_for_the_native_resize() {
    const p = makePage();
    let finish;
    p.replies["/api/pill/mode"] = new Promise((resolve) => { finish = resolve; });
    await p.event("wake");
    await p.advance(300);
    const whileResizing = p.get("pill").classList.contains("is-opening");
    finish({ ok: true, json: () => Promise.resolve({ ok: true }) });
    await p.advance(20);
    const done = p.get("pill").classList.contains("is-opening");
    const q = makePage();
    q.replies["/api/pill/mode"] = new Promise(() => {});
    await q.event("wake");
    await q.advance(800);
    return { whileResizing, done, neverAnswered: q.get("pill").classList.contains("is-opening") };
  },
};

(async () => {
  const out = {};
  for (const name of Object.keys(scenarios)) out[name] = await scenarios[name]();
  process.stdout.write(JSON.stringify(out));
})().catch((err) => { console.error(err); process.exit(1); });
