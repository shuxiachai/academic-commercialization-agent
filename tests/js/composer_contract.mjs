/* Execute shipped app/API code with delayed HTTP responses, never a socket.
 * DOM painting is a fixture; request count and submitted paper identity are
 * the seam under test. The opt-in Chromium journey covers real DOM behavior. */
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { createPaidReceipts } from "../../web/static/js/paid_receipts.js";
import { modelKind } from "../../web/static/js/model_kind.js";
import { markTopicLanguage, needsScopeWarning } from "../../web/static/js/topic.js";
import { createLimitTracker, fieldMaxLength } from "../../web/static/js/field_limit.js";
import * as formLink from "../../web/static/js/form_link.js";

process.env.TZ = "UTC";

globalThis.localStorage = { getItem: () => null, removeItem: () => {} };
globalThis.sessionStorage = { getItem: () => null };
const apiStorageListeners = [];
globalThis.addEventListener = (type, listener) => {
  if (type === "storage") apiStorageListeners.push(listener);
};
const api = await import("../../web/static/js/api.js");
const actualRunView = await import("../../web/static/js/run.js");
const actualI18n = await import("../../web/static/js/i18n.js");
const compareView = await import("../../web/static/js/compare.js");
const toastSource = fs.readFileSync(new URL("../../web/static/js/toast.js", import.meta.url), "utf8")
  .replace(/^export /gm, "");
const source = fs.readFileSync(new URL("../../web/static/js/app.js", import.meta.url), "utf8")
  .replace(/^import .*;\r?\n/gm, "")
  + "\n" + toastSource;
const translations = {
  msg_busy: "capacity", msg_daily_quota: "daily quota resets at {time}",
  msg_account_daily_quota: "account allowance resets at {time}",
  msg_trial_daily_exhausted: "free runs back after {time}",
  msg_rate_limited: "rate limit", msg_submitting: "submitting",
  msg_paid_ack_unknown: "acceptance unknown; check history",
  msg_history_unavailable: "accepted; bookmark this URL",
  msg_not_pdf: "That is not a PDF.",
  msg_paper_extraction_failed: "This PDF could not be read. Try again or use another PDF.",
  msg_paper_storage_failed: "Could not save the paper's summary. Try again later.",
  msg_paid_accounting_unavailable: "The service is temporarily unavailable. No provider call was started; try again later.",
  msg_worker_start_failed: "The analysis could not be started. Try again later.",
  msg_sign_in_required: "Sign in to continue.",
  msg_session_ended: "Your sign-in has ended. Sign in again to continue.",
};

// `clock: true` gives app.js a setInterval and a performance.now that only
// advance(ms) moves; setTimeout stays inert as it is without it.
// `runReads: true` also lets per-run status reads (/api/runs/<id>) through.
function fixture(receiptStore = new Map(), { starterTopics = [], clock = false, runReads = false, healthReads = false, language = null, narrow = false, contextFields = false } = {}) {
  if (language) {
    globalThis.document = { querySelectorAll: () => [], documentElement: {} };
    actualI18n.setLanguage(language);
  }
  const elements = new Map();
  let fixtureDocument = null;
  let fields = [];
  class Element {
    constructor() {
      Object.assign(this, { value: "", disabled: false, hidden: false, dataset: {},
        style: {}, children: [], listeners: {}, textContent: "", scrollHeight: 40 });
    }
    addEventListener(event, handler) { this.listeners[event] = handler; }
    set innerHTML(value) { this.children = []; }
    append(...children) { this.children.push(...children); }
    contains(node) {
      for (let current = node; current; current = current.parentNode) {
        if (current === this) return true;
      }
      return false;
    }
    querySelectorAll() { return []; }
    focus() { fixtureDocument.activeElement = this; }
    remove() {} reset() {}
    setAttribute(name, value) { (this.attributes ??= {})[name] = String(value); }
    getAttribute(name) { return this.attributes?.[name] ?? null; }
    removeAttribute(name) {
      if (name === "lang") delete this.lang;
      if (this.attributes) delete this.attributes[name];
    }
    showModal() { this.open = true; } close() { this.open = false; }
  }
  const get = (selector) => {
    if (!elements.has(selector)) elements.set(selector, new Element());
    return elements.get(selector);
  };
  const starters = starterTopics.map((starterTopic) => {
    const button = new Element();
    button.dataset.topic = starterTopic;
    return button;
  });
  const requests = [], opened = [], reloads = [], windowEvents = {}, documentEvents = {};
  globalThis.fetch = (url, options) => {
    // Access boot deliberately waits; it cannot start history/capacity timers.
    if (url === "/api/access/check") return new Promise(() => {});
    assert.ok(["/api/runs", "/api/papers", "/api/runs/parent/resume", "/api/receipts", "/api/keys/check", "/api/plan", "/api/auth/login", "/api/auth/register", "/api/auth/me", "/api/auth/logout", "/api/auth/keys", "/api/auth/keys/check", "/api/runs/running-one?intent=cancel", "/api/runs/running-one?intent=delete", "/api/quota"].includes(url)
      || url === "/api/auth/email/correct" || url === "/api/auth/verify/resend"
      || url === "/api/auth/email-change" || url === "/api/auth/email-change/resend"
      || (healthReads && url === "/health")
      || (runReads && /^\/api\/runs\/[^/?]+$/.test(url))
      || /^\/api\/runs\/[^/?]+\?intent=delete$/.test(url)
      || /^\/api\/runs\?limit=200(?:&offset=\d+)?$/.test(url), `Unexpected HTTP: ${url}`);
    return new Promise((resolve, reject) => {
      requests.push({ url, options, resolve, reject });
      // A request whose signal aborts ends as fetch ends it.
      options?.signal?.addEventListener("abort", () => reject(new DOMException("The operation was aborted.", "AbortError")));
    });
  };
  // The intervals app.js sets, due on a clock only advance() moves.
  const intervals = new Map();
  let now = 0;
  let nextInterval = 0;
  const timeouts = new Map();
  let nextTimeout = 0;
  const timing = clock
    ? { setInterval: (handler, ms) => { intervals.set(++nextInterval, { at: now + ms, every: ms, handler }); return nextInterval; },
        clearInterval: (id) => { intervals.delete(id); },
        setTimeout: (handler, ms = 0) => { timeouts.set(++nextTimeout, { at: now + ms, handler }); return nextTimeout; },
        clearTimeout: (id) => { timeouts.delete(id); },
        performance: { now: () => now } }
    : { setInterval: () => 1, clearInterval: () => {}, setTimeout: () => 1, clearTimeout: () => {} };
  fixtureDocument = { querySelector: get, querySelectorAll: (selector) => selector === '[data-resume-run]'
    ? get("#run-actions").children.filter((el) => el.dataset?.resumeRun)
    : selector === '.starter' ? starters
    : selector === '[data-context-field]' ? fields : [], createElement: () => new Element(),
    addEventListener: (type, handler) => { (documentEvents[type] ??= []).push(handler); },
    hidden: false, body: new Element(), activeElement: null };
  // The decision context's four starred fields and one of the others, for the scenarios that read them.
  if (contextFields) {
    fields = ["asset_description", "target_application", "decision_owner", "decision_type", "jurisdiction"].map((name) => {
      const field = new Element();
      field.dataset.contextField = name;
      return field;
    });
  }
  const mediaListeners = [];
  const media = {
    matches: narrow,
    addEventListener: (type, fn) => { if (type === "change") mediaListeners.push(fn); },
  };
  const setNarrow = (next) => {
    media.matches = Boolean(next);
    for (const fn of mediaListeners) fn();
  };
  const context = vm.createContext({
    createPaidReceipts: () => createPaidReceipts(() => ({
      getItem: key => receiptStore.get(key) ?? null,
      setItem: (key, value) => receiptStore.set(key, value),
      removeItem: key => receiptStore.delete(key),
    })),
    api, runView: { ...actualRunView }, compareView, Event, modelKind,
    // The rail's loading rows and the boot's early history read (sidebar.js) are drawn here as nothing.
    sidebar: { paintDeleting: () => {}, refresh: () => Promise.resolve([]), loading: () => {}, prefetch: () => {}, forgetPrefetch: () => {} },
    result: { createTitleToggleTracker: () => ({ bind: () => ({ refresh() {}, reset() {} }) }) }, needsScopeWarning, markTopicLanguage, createLimitTracker, fieldMaxLength, ...formLink,
    i18n: { t: language ? actualI18n.t : (key) => translations[key] || key, language: () => language ?? "English", locale: () => "en-GB", apply: () => {},
            pageTitle: (name = "") => (name ? `${name} · brand_full` : "brand_full"),
            setLanguage: (next) => { if (language) actualI18n.setLanguage(next); } },
    document: fixtureDocument,
    window: { matchMedia: () => media, addEventListener: (name, fn) => { windowEvents[name] = fn; } },
    localStorage: globalThis.localStorage, sessionStorage: globalThis.sessionStorage, history: { pushState: () => {} },
    location: { pathname: "/", reload: () => reloads.push(true) },
    ...timing, AbortController,
    confirm: () => true, recordOpen: (id) => opened.push(id),
  });
  vm.runInContext(source, context);
  vm.runInContext("globalThis.originalOpenRun = openRun; openRun = (id) => recordOpen(id)", context);
  const run = (text) => vm.runInContext(text, context);
  const topic = (text) => { get("#topic").value = text; run("syncComposer()"); };
  const submit = () => get("#compose-form").listeners.submit({ preventDefault() {} });
  const upload = () => {
    context.file = new File(["%PDF-offline"], "fixture.pdf", { type: "application/pdf" });
    return run("uploadPaper(file)");
  };
  const respond = (index, body, status = 200, code = null, headers = {}) => requests[index].resolve(
    new Response(JSON.stringify(body), { status, headers: {
      "Content-Type": "application/json", ...(code ? { "X-Error-Code": code } : {}), ...headers,
    } }),
  );
  // Moves the clock on by `ms`, firing each interval as it falls due and
  // letting what it started settle before the next.
  const advance = async (ms) => {
    const until = now + ms;
    for (;;) {
      const nextInt = [...intervals.values()].filter((timer) => timer.at <= until).sort((a, b) => a.at - b.at)[0];
      const nextTo = [...timeouts.entries()].map(([id, timer]) => ({ id, ...timer })).filter((timer) => timer.at <= until).sort((a, b) => a.at - b.at)[0];
      if (!nextInt && !nextTo) break;
      if (nextTo && (!nextInt || nextTo.at <= nextInt.at)) {
        now = nextTo.at;
        timeouts.delete(nextTo.id);
        nextTo.handler();
      } else {
        now = nextInt.at;
        nextInt.at += nextInt.every;
        nextInt.handler();
      }
      for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
    }
    now = until;
  };
  return { get, run, topic, submit, upload, respond, requests, opened, reloads, windowEvents, documentEvents, advance,
    document: fixtureDocument, intervals: () => intervals.size, setNarrow, fields };
}

// The node with this id under `node`, searched depth first; null when there is none.
function byId(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = byId(child, id);
    if (found) return found;
  }
  return null;
}

function paintResume(f) {
  f.run('activeRunId = "parent"; paintActions("failed", { committed_nodes: ["retrieval"] })');
  return f.get("#run-actions").children.find((el) => el.dataset?.resumeRun === "parent");
}

const paper = { paper_id: "paper-one", title: "Fixture paper", commercialization_topic: "Suggested topic" };
const scenarios = {
  async cross_tab_sign_out() {
    const kind = process.argv[3];
    const local = new Map(), session = new Map();
    const storage = map => ({ getItem: key => map.get(key) ?? null,
      setItem: (key, value) => map.set(key, String(value)), removeItem: key => map.delete(key) });
    globalThis.localStorage = storage(local);
    globalThis.sessionStorage = storage(session);
    const f = fixture();
    api.setSessionToken('session-A');
    f.run(`authConfig = { enabled: true }; applyAccountMode({ email: 'a@example.test', verified: true, keys_saved: true });
      history.replaceState = (_, __, path) => { location.pathname = path; };
      location.pathname = '/run/private';
      showLanding = () => { $('#landing').hidden = false; $('#workbench').hidden = true; return new Promise(() => {}); };
      $('#landing').hidden = true; $('#gate').hidden = true; activeRunId = 'private'`);
    f.topic('Private draft before sign-out');
    const turn = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
    const event = (key, oldValue, newValue) => apiStorageListeners.forEach(listener =>
      listener({ key, oldValue, newValue, storageArea: globalThis.localStorage }));
    const removal = () => { local.delete('session-token'); event('session-token', 'session-A', null); };
    const pulse = () => { event('signed-out', null, '1'); event('signed-out', '1', null); };
    const cleared = () => {
      assert.equal(f.get('#topic').value, '');
      assert.equal(f.get('#attachment').hidden, true);
      assert.equal(f.get('#account-badge').hidden, true);
      assert.equal(f.get('#landing').hidden, false);
      assert.equal(f.run('location.pathname'), '/');
      assert.equal(api.getSessionToken(), null);
      assert.equal(api.getByok(), null);
      assert.equal(api.pendingReceiptKeys().length, 0);
      assert.equal(f.run('paidReceipts.state().uncertain'), false, 'No old-account warning can block the next login');
      assert.equal(f.run('linkResult'), null, 'An old verification result cannot reopen sign-in after explicit exit');
      assert.equal(f.requests.filter(r => r.url === '/api/auth/logout').length, 0);
      assert.ok(!f.get('#toasts').children.some(child => child.textContent === translations.msg_session_ended));
    };
    if (kind === 'form_unknown') f.run('paidReceipts.begin()(false)');
    if (kind === 'verified_link') f.run("noteLinkResult('verify_done', 'success')");
    if (['form', 'form_unknown', 'verified_link', 'new_selection', 'code'].includes(kind)) {
      if (kind === 'code') {
        f.run("accountMode = false; applyCodeMode(); api.setAccessCode('code-A')");
        f.topic('Private draft before sign-out');
      }
      removal();
      if (kind === 'new_selection') {
        api.setSessionToken('session-B');
        f.run("applyAccountMode({email:'b@example.test', verified:true, keys_saved:true})");
        f.topic('New account draft');
      }
      pulse(); await turn();
      if (['form', 'form_unknown', 'verified_link'].includes(kind)) cleared();
      else {
        assert.equal(f.get('#topic').value, kind === 'code' ? 'Private draft before sign-out' : 'New account draft');
        assert.equal(api.getSessionToken(), kind === 'code' ? 'session-A' : 'session-B');
        if (kind === 'code') assert.equal(api.getAccessCode(), 'code-A');
      }
    } else if (kind === 'verified_missing' || kind === 'verified_replaced') {
      if (kind === 'verified_missing') local.delete('session-token');
      else local.set('session-token', 'session-B');
      // No storage event: deterministic replay of a browser-paused document.
      f.documentEvents.visibilitychange.forEach(handler => handler());
      assert.equal(f.requests[0].url, '/api/auth/me');
      assert.equal(f.requests[0].options.headers.Authorization, 'Bearer session-A');
      f.respond(0, {detail:'Sign in again'}, 401); await turn();
      assert.equal(f.get('#topic').value, 'Private draft before sign-out');
      assert.equal(f.get('#gate').hidden, false);
      assert.equal(local.get('session-token') ?? null, kind === 'verified_missing' ? null : 'session-B');
    } else if (kind === 'server_ended' || kind === 'late_401') {
      const checking = api.me();
      removal();
      if (kind === 'late_401') { pulse(); await turn(); }
      f.respond(0, {detail:'Sign in again'}, 401);
      await assert.rejects(checking); await turn();
      if (kind === 'late_401') cleared();
      else {
        assert.equal(f.get('#topic').value, 'Private draft before sign-out');
        assert.equal(f.get('#gate').hidden, false);
        pulse(); await turn(); cleared();
      }
    } else {
      const operation = kind === 'upload_unanswered' ? 'upload' : kind;
      assert.ok(['upload', 'start', 'resume'].includes(operation));
      api.setByok({provider:'qwen', llmKey:'fixture-key', search:'tavily', searchKey:'fixture-search'});
      f.run('quotaEnabled = true');
      // Make any premature follow-up read end the session, as the real server would.
      const pending = operation === 'upload' ? f.upload() : operation === 'start' ? f.submit()
        : paintResume(f).listeners.click();
      await turn();
      assert.equal(f.requests.length, 1);
      removal(); pulse(); await turn();
      assert.equal(f.get('#topic').value, 'Private draft before sign-out', 'Wait for the paid answer');
      assert.equal(f.get('#account-badge').hidden, false);
      assert.equal(api.pendingReceiptKeys().length, 1);
      assert.equal(api.getByok().llmKey, 'fixture-key');
      // Another account may already have signed in before this paid reply arrived.
      local.set('session-token', 'session-B');
      if (kind === 'upload_unanswered') f.requests[0].reject(new TypeError('Lost reply'));
      else f.respond(0, operation === 'upload' ? paper : {run_id:'accepted-run', topic:'Private draft'}, operation === 'upload' ? 200 : 202);
      await pending; await turn();
      cleared();
      assert.equal(local.get('session-token'), 'session-B', 'Do not erase the next account');
      assert.equal(f.requests.length, 1, 'No follow-up quota/view read may win the exit race');
      assert.equal(f.opened.length, 0, 'No accepted run is reopened after explicit exit');
    }
  },
  async capacity_read_timeout() {
    // #818: a held second /health read must become offline, then schedule a
    // fresh read 10 seconds later instead of keeping the first reading forever.
    const f = fixture(new Map(), { healthReads: true });
    const reading = { active_runs: 2, active_paid_operations: 2, max_concurrent: 2, retention_days: 7 };
    // The landing's retention line asks once at startup; answer that unrelated read.
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].url, "/health");
    f.respond(0, reading);
    await new Promise((resolve) => setImmediate(resolve));
    f.get("#run-gone").hidden = true;
    f.run(`globalThis.capacityTimers = [];
      setTimeout = (fn, ms) => { capacityTimers.push({ fn, ms }); return capacityTimers.length; };
      clearTimeout = () => {};`);
    const originalSet = globalThis.setTimeout, originalClear = globalThis.clearTimeout;
    const deadlines = [];
    globalThis.setTimeout = (fn, ms) => {
      assert.equal(ms, 15_000);
      deadlines.push({ fn, cleared: false });
      return deadlines.length;
    };
    globalThis.clearTimeout = (id) => { deadlines[id - 1].cleared = true; };
    try {
      const first = f.run("refreshCapacity()");
      assert.equal(f.requests.length, 2);
      f.respond(1, reading);
      await first;
      assert.equal(deadlines.length, 1, "The first capacity read must be bounded");
      assert.equal(deadlines[0].cleared, true);
      assert.equal(f.get("#capacity").hidden, false);
      assert.equal(f.get("#capacity-label").textContent, "capacity_busy");

      f.run("scheduleCapacity()");
      const next = f.run("capacityTimers.shift()");
      assert.equal(next.ms, 10_000);
      const held = next.fn();
      assert.equal(f.requests.length, 3);
      assert.equal(f.requests[2].url, "/health");
      assert.equal(f.get("#capacity-label").textContent, "capacity_busy");
      assert.equal(f.run("capacityTimers.length"), 0, "The next poll waits for this read to finish");
      assert.equal(deadlines[1].cleared, false);
      deadlines[1].fn();
      await held;
      assert.equal(deadlines[1].cleared, true);
      assert.equal(f.get("#capacity-label").textContent, "offline");
      assert.equal(f.get("#capacity").hidden, false);
      assert.equal(f.get("#capacity-dots").hidden, true);

      const retry = f.run("capacityTimers.shift()");
      assert.equal(retry.ms, 10_000, "A failed reading schedules the next one");
      const recovered = retry.fn();
      assert.equal(f.requests.length, 4);
      assert.equal(f.requests[3].url, "/health");
      f.respond(3, reading);
      await recovered;
      assert.equal(f.get("#capacity-label").textContent, "capacity_busy");
      assert.equal(f.run("capacityTimers.at(-1).ms"), 10_000);
    } finally {
      globalThis.setTimeout = originalSet;
      globalThis.clearTimeout = originalClear;
    }
  },
  async composer_drag_highlight() {
    // Catches the drag highlight flickering off when dragleave bubbles between parts of the composer.
    const f = fixture();
    const composer = f.get("#composer");
    const child = f.get("#composer-child");
    child.parentNode = composer;
    const textNode = {nodeType: 3, parentNode: child};
    const outside = f.get("#outside-composer");
    const first = new File(["%PDF-first"], "first.pdf", {type: "application/pdf"});
    const second = new File(["%PDF-second"], "second.pdf", {type: "application/pdf"});
    f.run("globalThis.uploadedFiles = []; uploadPaper = (file) => uploadedFiles.push(file)");

    let prevented = 0;
    const dispatch = (type, relatedTarget, files) => composer.listeners[type]({
      preventDefault() { prevented += 1; }, relatedTarget, dataTransfer: {files, types: ["Files"]},
    });

    dispatch("dragenter");
    assert.equal(composer.dataset.dragging, "true");
    dispatch("dragleave", child);
    assert.equal(composer.dataset.dragging, "true", "Moving to a child keeps the drop target highlighted");
    dispatch("dragleave", composer);
    assert.equal(composer.dataset.dragging, "true", "Moving to the composer itself keeps the highlight");
    dispatch("dragleave", textNode);
    assert.equal(composer.dataset.dragging, "true", "A text node inside the composer keeps the highlight");

    dispatch("dragleave", outside);
    assert.equal(composer.dataset.dragging, "false", "Moving outside clears the highlight");
    dispatch("dragover");
    assert.equal(composer.dataset.dragging, "true", "Dragging back in restores the highlight");
    dispatch("dragleave", null);
    assert.equal(composer.dataset.dragging, "false", "Leaving without a destination clears the highlight");
    dispatch("dragenter");
    dispatch("dragleave");
    assert.equal(composer.dataset.dragging, "false", "An undefined destination clears the highlight");

    dispatch("dragenter");
    dispatch("drop", outside, [first, second]);
    assert.equal(composer.dataset.dragging, "false", "Dropping clears the highlight");
    assert.equal(f.run("uploadedFiles.length"), 1);
    assert.equal(f.run("uploadedFiles[0]"), first, "Drop passes only the first file to the existing uploader");
    assert.equal(prevented, 11, "Every shipped drag handler still prevents the browser default");
  },
  async composer_text_drag() {
    const f = fixture();
    const composer = f.get("#composer");
    const file = new File(["%PDF-text-drag"], "paper.pdf", {type: "application/pdf"});
    f.run("globalThis.uploadedFiles = []; uploadPaper = (item) => uploadedFiles.push(item)");

    let prevented = 0;
    const dispatch = (type, types, files) => composer.listeners[type]({
      preventDefault() { prevented += 1; },
      dataTransfer: {types, files},
    });

    dispatch("dragenter", ["text/plain"]);
    assert.notEqual(composer.dataset.dragging, "true", "Text dragenter does not highlight the composer");
    dispatch("dragover", ["text/plain"]);
    assert.notEqual(composer.dataset.dragging, "true", "Text dragover does not highlight the composer");
    dispatch("dragleave", ["text/plain"]);
    assert.notEqual(composer.dataset.dragging, "true");
    dispatch("drop", ["text/plain"]);
    assert.equal(prevented, 0, "Text drags are not prevented");
    assert.equal(f.run("uploadedFiles.length"), 0, "Text drop does not trigger uploadPaper");

    dispatch("dragenter", ["Files"], [file]);
    assert.equal(composer.dataset.dragging, "true", "File drag highlights the composer");
    dispatch("dragover", ["Files"], [file]);
    assert.equal(composer.dataset.dragging, "true");
    dispatch("drop", ["Files"], [file]);
    assert.equal(composer.dataset.dragging, "false");
    assert.equal(prevented, 3);
    assert.equal(f.run("uploadedFiles.length"), 1);
  },
  async window_file_drag() {
    const f = fixture();
    const composer = f.get("#composer");
    const child = f.get("#composer-child");
    child.parentNode = composer;
    const outside = f.get("#outside-composer");
    const runPane = f.get("#pane-run");
    const file = new File(["%PDF-window-drag"], "paper.pdf", {type: "application/pdf"});
    f.run("globalThis.uploadedFiles = []; const actualUpload = uploadPaper; uploadPaper = (item) => { uploadedFiles.push(item); return actualUpload(item); }");

    const sendWindow = (type, {types, files = [], target = outside, dropEffect = "copy"} = {}) => {
      let prevented = 0;
      const dataTransfer = {types, files, dropEffect};
      f.windowEvents[type]({
        preventDefault() { prevented += 1; },
        target,
        dataTransfer,
      });
      return {prevented, dropEffect: dataTransfer.dropEffect};
    };

    const overOutside = sendWindow("dragover", {types: ["Files"], files: [file], target: outside});
    assert.equal(overOutside.prevented, 1, "File dragover outside the composer is prevented");
    assert.equal(overOutside.dropEffect, "none", "File dragover outside the composer sets dropEffect to none");
    assert.notEqual(composer.dataset.dragging, "true", "File dragover outside the composer does not highlight it");

    const overRunPane = sendWindow("dragover", {types: ["Files"], files: [file], target: runPane});
    assert.equal(overRunPane.prevented, 1, "File dragover on a run page outside the composer is prevented");
    assert.equal(overRunPane.dropEffect, "none");

    const dropOutside = sendWindow("drop", {types: ["Files"], files: [file], target: outside});
    assert.equal(dropOutside.prevented, 1, "File drop outside the composer is prevented");
    assert.equal(f.run("uploadedFiles.length"), 0, "File drop outside the composer does not trigger uploadPaper");
    assert.equal(f.run("attachedPaper"), null, "File drop outside the composer attaches nothing");
    assert.equal(f.requests.length, 0, "File drop outside the composer sends no upload request");
    assert.notEqual(composer.dataset.dragging, "true", "File drop outside the composer does not highlight it");

    const overNoTarget = sendWindow("dragover", {types: ["Files"], files: [file], target: undefined});
    assert.equal(overNoTarget.prevented, 1, "File dragover without a node target is still prevented");
    assert.equal(overNoTarget.dropEffect, "none");

    const dropRunPane = sendWindow("drop", {types: ["Files"], files: [file], target: runPane});
    assert.equal(dropRunPane.prevented, 1, "File drop on a run page outside the composer is prevented");
    assert.equal(f.run("uploadedFiles.length"), 0);
    assert.equal(f.run("attachedPaper"), null);
    assert.equal(f.requests.length, 0);

    const textOver = sendWindow("dragover", {types: ["text/plain"], target: outside, dropEffect: "move"});
    assert.equal(textOver.prevented, 0, "Text dragover outside the composer is not prevented");
    assert.equal(textOver.dropEffect, "move", "Text dragover keeps its dropEffect");
    const textDrop = sendWindow("drop", {types: ["text/plain"], target: outside, dropEffect: "move"});
    assert.equal(textDrop.prevented, 0, "Text drop outside the composer is not prevented");
    assert.equal(f.run("uploadedFiles.length"), 0);
    assert.notEqual(composer.dataset.dragging, "true");

    // Bubbling a composer file drag to window must not overwrite dropEffect to "none".
    const overInside = sendWindow("dragover", {types: ["Files"], files: [file], target: child, dropEffect: "copy"});
    assert.equal(overInside.prevented, 0, "Window dragover leaves events targeting inside the composer untouched");
    assert.equal(overInside.dropEffect, "copy", "Drop effect inside the composer stays allowed");
    const dropComposerSelf = sendWindow("drop", {types: ["Files"], files: [file], target: composer});
    assert.equal(dropComposerSelf.prevented, 0, "Window drop leaves events targeting the composer untouched");

    // Existing composer attachment on drop still works after outside drags.
    let composerPrevented = 0;
    composer.listeners.dragover({preventDefault() { composerPrevented += 1; }, dataTransfer: {types: ["Files"], files: [file]}});
    assert.equal(composer.dataset.dragging, "true");
    composer.listeners.drop({preventDefault() { composerPrevented += 1; }, dataTransfer: {types: ["Files"], files: [file]}});
    assert.equal(composer.dataset.dragging, "false");
    assert.equal(composerPrevented, 2);
    assert.equal(f.run("uploadedFiles.length"), 1, "Dropping on the composer still invokes uploadPaper");
  },
  async auxiliary_attachment_and_receipt() {
    const mode = process.argv[3];
    const usage = {schema_version: 1, record_state: "recorded", coverage: "partial",
      accounting_scope: "auxiliary_llm", end_to_end_cost_complete: false,
      call_count: 1, provider_attempt_count: null, total_tokens: null,
      observed_tokens: 12, observed_cost_usd: 0.000013, cost_complete: false, calls: [], pdf_reference: null};
    const observation = mode === "missing" ? null : mode === "corrupt" ? {...usage, observed_tokens: true} : usage;
    const verify = text => {
      if (mode === "missing") assert.match(text, /not recorded/);
      else if (mode === "corrupt") assert.match(text, /unreadable/);
      else {
        assert.match(text, /Observed tokens: 12/);
        assert.ok(text.includes("$0.000013"));
        assert.match(text, /Incomplete/);
        assert.match(text, /not a full invoice/);
      }
      if (mode === "missing" || mode === "corrupt") assert.ok(!text.includes("$"));
    };
    const textOf = el => [el.textContent, ...el.children.map(textOf)].join(" ");
    const attachmentText = f => textOf(f.get("#attachment"));
    const f = fixture(); f.topic("Unchanged caller topic");
    const pending = f.upload();
    f.respond(0, mode === "failed" ? {detail: "Safe extraction failure", auxiliary_usage: observation}
      : {...paper, auxiliary_usage: observation}, mode === "failed" ? 422 : 200);
    await pending;
    verify(attachmentText(f));
    assert.equal(f.get("#topic").value, "Unchanged caller topic");
    assert.equal(f.requests.length, 1);
    if (mode === "failed") assert.equal(f.run("attachedPaper"), null);

    const lost = fixture(); lost.topic("Lost paper acknowledgement");
    const upload = lost.upload();
    lost.requests[0].reject(new Error("offline lost acknowledgement"));
    await upload;
    const lookup = lost.get("#paid-receipt-lookup").listeners.click();
    assert.equal(lost.requests[1].url, "/api/receipts");
    lost.respond(1, {operation: "paper", state: mode === "failed" ? "failed" : "accepted",
      resource_id: paper.paper_id, auxiliary_usage: observation,
      response: {...paper, auxiliary_usage: observation}});
    await lookup;
    const row = lost.get("#paid-receipt-results").children.at(-1);
    verify(row.textContent);
    if (mode !== "failed") {
      await row.children[0].listeners.click();
      verify(attachmentText(lost));
    }
    assert.equal(lost.requests.filter(r => r.options.method === "POST").length, 1);
  },
  async inflight_note_delay() {
    for (const language of ["English", "Simplified Chinese"]) {
      const tabStore = new Map();
      globalThis.sessionStorage = {
        getItem: (k) => tabStore.get(k) ?? null,
        setItem: (k, v) => tabStore.set(k, v),
        removeItem: (k) => tabStore.delete(k),
      };
      const f = fixture(new Map(), { clock: true, language });
      f.topic("Fast start within delay");
      const fast = f.submit();
      assert.equal(f.get("#paid-receipt-notice").hidden, true, "Notice must stay hidden at 0ms");
      assert.equal(f.get("#paid-receipt-message").textContent, "");
      await f.advance(2999);
      assert.equal(f.get("#paid-receipt-notice").hidden, true, "Notice must stay hidden before 3s delay");
      f.respond(0, { run_id: "fast-run", topic: "Fast start within delay" }, 202);
      await fast;
      await f.advance(5000);
      assert.equal(f.get("#paid-receipt-notice").hidden, true, "Fast reply must never show the in-flight note");
      assert.equal(f.get("#paid-receipt-message").textContent, "");

      f.topic("Slow start past delay");
      const slow = f.submit();
      assert.equal(f.get("#paid-receipt-notice").hidden, true);
      await f.advance(3000);
      assert.equal(f.get("#paid-receipt-notice").hidden, false, "Notice must appear once 3s delay elapses");
      assert.equal(f.get("#paid-receipt-message").textContent, actualI18n.t("paid_receipt_inflight"));
      assert.equal(f.get("#paid-receipt-helper").textContent, actualI18n.t("receipt_lookup_hint"));
      f.respond(1, { run_id: "slow-run", topic: "Slow start past delay" }, 202);
      await slow;
      assert.equal(f.get("#paid-receipt-notice").hidden, true, "Notice hides once slow request finishes");

      f.topic("Uncertain outcome shows immediately");
      const lost = f.submit();
      assert.equal(f.get("#paid-receipt-notice").hidden, true);
      f.requests[2].reject(new TypeError("network lost"));
      await lost;
      assert.equal(f.get("#paid-receipt-notice").hidden, false, "Uncertain state must show immediately");
      assert.equal(f.get("#paid-receipt-message").textContent, actualI18n.t("paid_receipt_unknown"));
    }
  },
  async durable_receipt_lookup() {
    const outcome = process.argv[3];
    const f = fixture(); f.topic("Lost paid acceptance");
    const sent = f.submit();
    const key = f.requests[0].options.headers["Idempotency-Key"];
    assert.equal(f.get("#paid-receipt-lookup").hidden, false, "Saved identity must reach the pending UI before fetch settles");
    assert.match(key, /^v1\.[0-9]{10}\.[0-9a-f]{64}$/);
    f.requests[0].reject(new Error("lost acknowledgement")); await sent;
    assert.equal(api.pendingReceiptKeys()[0].key, key);
    const lookup = f.get("#paid-receipt-lookup").listeners.click();
    assert.equal(f.requests[1].url, "/api/receipts");
    assert.equal(f.requests[1].options.method, undefined);
    assert.equal(f.requests[1].options.headers["Idempotency-Key"], key);
    if (outcome === "late_identity") f.run("applyByokMode()");
    const state = outcome === "unknown" ? "unknown" : "accepted";
    f.respond(1, {operation: "run", state, resource_id: outcome === "mismatch" ? "other" : "accepted-run",
      response: {run_id: "accepted-run", topic: "Accepted topic"}});
    await lookup;
    const rows = f.get("#paid-receipt-results").children;
    if (outcome === "late_identity") assert.equal(rows.length, 0);
    else if (outcome === "unknown") assert.equal(rows[0].textContent, "receipt_unresolved");
    else if (outcome === "mismatch") assert.equal(rows[0].textContent, "receipt_lookup_unavailable");
    else {
      await rows[0].children[0].listeners.click();
      assert.deepEqual(f.opened, ["accepted-run"]);
      assert.equal(api.pendingReceiptKeys().length, 0);
    }
    assert.equal(f.requests.filter(r => r.options.method === "POST").length, 1);
  },
  async sidebar_generation() {
    const mode = process.argv[3];
    const f = fixture();
    f.run(`globalThis.held=[]; globalThis.selected='fixture-A';
      api={...api, listRuns:()=>new Promise(resolve=>held.push(resolve)),
        getRun:()=>new Promise(resolve=>held.push(resolve)),
        getByokRuns:()=>[{run_id:'local-A',topic:'Local A'}],
        setByok:()=>false, setAccessCode:value=>{selected=value;return false;},
        getAccessCode:()=>selected,checkAccess:()=>Promise.resolve({}),
        accessCodeClearConflict:()=>false};`);
    const actualSidebar = fs.readFileSync(new URL('../../web/static/js/sidebar.js', import.meta.url),'utf8')
      .replace(/^import .*;\r?\n/gm,'').replace(/export /g,'');
    f.run(`sidebar=(()=>{const locale=i18n.locale,deletion=runView.deletion;${actualSidebar};return {render,refresh,loading,prefetch,forgetPrefetch};})()`);
    if (mode === 'byok') f.run('byokMode=true');
    const old = f.run('refreshSidebar()');
    const rows = () => f.get('#runlist').children.filter(el=>el.className==='runitem-row')
      .map(el=>el.children[0].dataset.runId);
    if (mode === 'gate') {
      f.run(`sidebar.render(document.querySelector('#runlist'),[{run_id:'old-visible',state:'completed'}],{})`);
      assert.deepEqual(rows(),['old-visible']);
      f.run('exitCredentials()');
      assert.deepEqual(rows(),[], 'Logout must clear an already visible capability');
      f.run(`held[0]({runs:[{run_id:'late-while-gated',state:'completed'}]})`);
      await old;
      assert.deepEqual(rows(),[], 'Pending replies must not repopulate the open login gate');
      assert.equal(f.get('#gate').hidden,false);
      return;
    }
    if (mode === 'ordered') {
      const fresh=f.run('refreshSidebar()');
      f.run(`held[1]({runs:[{run_id:'current',state:'completed'}]})`); await fresh;
      assert.deepEqual(rows(),['current']);
    } else {
      const logout=f.run('exitCredentials()');
      assert.deepEqual(rows(),[], 'Logout clears capability views before opening the gate');
      f.get('#gate-input').value='fixture-B';
      await f.get('#gate-form').onsubmit({preventDefault(){}}); await logout;
      assert.equal(f.get('#gate').hidden,true);
      f.run(`held[1]({runs:[{run_id:'current',state:'completed'}]})`);
      await new Promise(resolve=>setImmediate(resolve));
    }
    f.run(mode === 'byok' ? `held[0]({topic:'Old local A',state:'completed'})`
      : `held[0]({runs:[{run_id:'old-A',state:'completed'}]})`);
    await old;
    assert.deepEqual(rows(),['current'], 'Late responses cannot replace the current history');
    assert.equal(f.requests.length,0);
  },
  async receipt_refresh() {
    const kind = process.argv[3];
    const store = new Map();
    const a = fixture(store); a.topic('Original private topic');
    const pending = kind === 'run' ? a.submit() : kind === 'pdf' ? a.upload() : paintResume(a).listeners.click();
    assert.equal(a.requests.length, 1);
    assert.deepEqual([...store], [['paid-request-unconfirmed-v1', 'unconfirmed']], 'Write only a constant before dispatch');
    let prevented = false; const unload = {preventDefault(){prevented = true;}};
    a.windowEvents.beforeunload(unload);
    assert.equal(prevented, true); assert.equal(unload.returnValue, '');
    // A fresh document gets only session bytes, never the previous JS locks.
    const b = fixture(store); b.topic('Attempted repeat after refresh');
    assert.equal(b.get('#paid-receipt-notice').hidden, false);
    assert.equal(b.get('#paid-receipt-message').textContent, 'paid_receipt_unknown');
    assert.equal(b.get('#run-btn').disabled, true);
    assert.equal(b.get('#attach-btn').disabled, true);
    assert.equal(paintResume(b).disabled, true);
    await b.submit(); await b.upload(); await paintResume(b).listeners.click();
    assert.equal(b.requests.length, 0, 'All three paid dispatch seams remain blocked after refresh');
    b.run('confirm = () => false'); b.get('#paid-receipt-ack').listeners.click();
    await b.submit(); assert.equal(b.requests.length, 0, 'Dismissal is not risk acknowledgement');
    b.run('confirm = () => true'); b.get('#paid-receipt-ack').listeners.click();
    assert.equal(b.requests.length, 0, 'Acknowledgement cannot itself dispatch any POST');
    assert.equal(b.get('#run-btn').disabled, false);
    const next = b.submit(); b.respond(0, {detail:'known rejection'}, 422); await next;
    assert.equal(b.requests.length, 1);
    // Finish the synthetic old document only after all refresh assertions.
    a.respond(0, kind === 'pdf' ? paper : {run_id:'original',topic:'Original'}, kind === 'pdf' ? 200 : 202);
    await pending;
  },
  async receipt_outcome() {
    const [kind, outcome] = process.argv.slice(3);
    const store = new Map(); const f = fixture(store); f.topic('Receipt outcome');
    const pending = kind === 'run' ? f.submit() : kind === 'pdf' ? f.upload() : paintResume(f).listeners.click();
    if (outcome === 'transport') f.requests[0].reject(new TypeError('fixture connection lost'));
    else if (outcome === 'malformed') f.respond(0, {});
    else if (outcome === 'handoff') {
      f.run(kind === 'pdf' ? 'paintAttachment = () => {throw Error("fixture handoff")}'
        : 'openRun = async () => {throw Error("fixture handoff")}');
      f.respond(0, kind === 'pdf' ? paper : {run_id:'accepted',topic:'Accepted'});
    } else f.respond(0, {detail:'fixture response'}, Number(outcome));
    await pending;
    const rejected = ['401','422','429'].includes(outcome);
    assert.equal(store.has('paid-request-unconfirmed-v1'), !rejected);
    assert.equal(f.get('#run-btn').disabled, !rejected);
    assert.equal(f.get('#paid-receipt-ack').hidden, rejected);
    assert.equal(f.requests.length, 1);
    const reloaded = fixture(store); reloaded.topic('New document');
    assert.equal(reloaded.get('#run-btn').disabled, !rejected);
  },
  async offline_start() {
    // With no network nothing was sent, so no request may count as unconfirmed.
    const [kind] = process.argv.slice(3);
    const mark = 'paid-request-unconfirmed-v1';
    const tab = new Map();
    globalThis.sessionStorage = {
      getItem: (key) => tab.get(key) ?? null, setItem: (key, value) => tab.set(key, value), removeItem: (key) => tab.delete(key),
    };
    const network = (f, onLine) => f.run(`globalThis.navigator = { onLine: ${onLine} }`);
    const press = (f) => kind === 'run' ? f.submit() : kind === 'pdf' ? f.upload() : paintResume(f).listeners.click();
    for (const [language, message] of [
      ['English', 'Cannot reach the server. Check your connection and try again.'],
      ['Simplified Chinese', '连接不上服务器，请检查网络后重试。'],
    ]) {
      const refused = async (f) => {
        network(f, false);
        await press(f);
        assert.equal(f.requests.length, 0, 'Offline, nothing is sent');
        assert.equal(tab.size, 0, 'Offline, no receipt key is made');
        assert.equal(f.get('#toasts').children.at(-1).textContent, message);
      };
      // What was typed, chosen and attached stays, and the next press online sends one request.
      const store = new Map(); const f = fixture(store, { language });
      f.topic('Kept topic'); f.get('#language').value = 'French'; f.get('#profile').value = 'clean_tech';
      f.run('attachedPaper = { paper_id: "kept-paper", title: "Kept paper" }');
      await refused(f);
      assert.equal(store.size, 0, 'Offline, no mark is written');
      assert.deepEqual([f.get('#topic').value, f.get('#language').value, f.get('#profile').value, f.run('attachedPaper.paper_id')],
        ['Kept topic', 'French', 'clean_tech', 'kept-paper']);
      assert.equal(f.get('#run-btn').disabled, false);
      network(f, true);
      const online = press(f);
      assert.equal(f.requests.length, 1);
      f.respond(0, kind === 'pdf' ? paper : { run_id: 'online-run', topic: 'Kept topic' }, kind === 'pdf' ? 200 : 202);
      await online;
      assert.equal(store.size, 0);

      // Said before the page asks for the email address or for keys.
      for (const verified of [false, true]) {
        const account = fixture(new Map(), { language }); account.topic('Account topic');
        account.run(`accountMode = true; accountVerified = ${verified}; accountKeysSaved = false;
          showGate = () => { throw Error('asked for keys'); };`);
        await refused(account);
      }

      // The mark of an earlier request stays.
      const marked = new Map([[mark, 'unconfirmed']]); const held = fixture(marked, { language });
      held.topic('Held topic');
      await refused(held);
      assert.equal(marked.get(mark), 'unconfirmed');
      assert.equal(held.get('#run-btn').disabled, true);
    }
    // A request that fails while the browser calls itself online, or says nothing, still locks.
    for (const onLine of [true, undefined]) {
      const store = new Map(); const f = fixture(store); f.topic('Lost reply');
      network(f, onLine);
      const pending = press(f);
      f.requests[0].reject(new TypeError('fixture connection lost'));
      await pending;
      assert.equal(store.get(mark), 'unconfirmed');
      assert.equal(f.get('#run-btn').disabled, true);
      tab.clear();
    }
  },
  async receipt_handoff() {
    const store = new Map(); const f = fixture(store); f.topic('Delayed UI delivery');
    f.run('openRun = () => new Promise(resolve => {globalThis.finishDelivery = resolve;})');
    const pending = f.submit(); f.respond(0, {run_id:'accepted',topic:'Accepted'}, 202);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(store.size, 1, 'Parsed JSON must not clear the marker before view handoff');
    assert.equal(f.run('paidReceipts.state().active'), 1);
    assert.equal(f.run('paidReceipts.acknowledge()'), false);
    f.run('finishDelivery()'); await pending;
    assert.equal(store.size, 0);
    let prevented = false; f.windowEvents.beforeunload({preventDefault(){prevented=true;}});
    assert.equal(prevented, false, 'A delivered request no longer needs an unload prompt');
  },
  async receipt_navigation_failure() {
    const store = new Map(); const f = fixture(store); f.topic('Accepted with unavailable URL history');
    // Keep the actual navigation/follow seam, isolate unrelated field renderers.
    f.run(`openRun = originalOpenRun; paintHeader = () => {}; paintActions = () => {};
      history.pushState = () => {throw Error('fixture history denied')};
      runView.follow = (id) => {recordOpen(id); return {stop(){}};}`);
    const pending = f.submit(); f.respond(0, {run_id:'accepted',topic:'Accepted'}, 202); await pending;
    assert.deepEqual(f.opened, ['accepted'], 'URL failure cannot prevent following an accepted run');
    assert.equal(store.size, 0);
    assert.equal(f.get('#pane-run').hidden, false);
    assert.ok(f.get('#toasts').children.some(el => el.textContent === translations.msg_history_unavailable));
  },
  async receipt_storage_failure() {
    const store = {get(){throw Error('denied')}, set(){throw Error('denied')}, delete(){throw Error('denied')}};
    const f = fixture(store); f.topic('Memory-only mode');
    assert.equal(f.get('#paid-receipt-notice').hidden, false);
    assert.equal(f.get('#paid-receipt-message').textContent, 'paid_receipt_unavailable');
    const pending = f.submit(); f.respond(0, {run_id:'accepted',topic:'Accepted'}, 202); await pending;
    assert.deepEqual(f.opened, ['accepted'], 'Storage failure cannot erase accepted delivery');
    assert.equal(f.get('#paid-receipt-message').textContent, 'paid_receipt_unavailable');
  },
  async cross_tab_exit() {
    const local = new Map();
    globalThis.localStorage = {getItem: key => local.get(key) ?? null,
      setItem: (key, value) => local.set(key, value), removeItem: key => local.delete(key)};
    globalThis.sessionStorage.removeItem = () => {};
    const f = fixture(); api.setAccessCode('fixture-A');
    f.topic('Identity A attachment');
    const pending = f.upload(); f.respond(0, paper); await pending;
    local.set('access-code', 'fixture-B');
    f.run('exitCredentials()');
    assert.equal(f.reloads.length, 0, 'A conflict cannot reload into another tab\'s identity');
    assert.equal(f.get('#gate').hidden, false, 'A different saved payer requires explicit selection');
    assert.equal(f.get('#storage-notice').textContent, 'storage_other_identity');
    assert.equal(f.get('#attachment').hidden, true);
    assert.equal(f.get('#topic').value, '');
    assert.equal(api.getAccessCode(), null);
    assert.equal(local.get('access-code'), 'fixture-B');
    assert.equal(f.requests.length, 1);
  },
  async gate_pending() {
    const f = fixture(); f.run('showGate()');
    f.get('#gate-input').value = 'candidate-code';
    f.get('#gate-form').onsubmit({preventDefault(){}}); // Deliberately held access check.
    assert.equal(f.get('#gate-submit').disabled, true);
    f.get('#gate-to-byok').onclick();
    assert.equal(f.get('#byok-form').hidden, true);
    f.get('#byok-provider').value = 'qwen'; f.get('#byok-model').value = 'qwen3.8-27b'; f.get('#byok-llm-key').value = 'fixture-B';
    f.get('#byok-search').value = 'tavily'; f.get('#byok-search-key').value = 'fixture-search-B';
    f.get('#byok-form').onsubmit({preventDefault(){}});
    assert.equal(api.getByok(), null, 'A pending code check cannot race a new BYOK identity');
    assert.equal(f.get('#gate').hidden, false);
    assert.equal(f.requests.length, 0);
  },
  async gate_finished() {
    const f = fixture(); const gate = f.run('showGate()');
    f.get('#byok-provider').value = 'qwen'; f.get('#byok-model').value = 'qwen3.8-27b'; f.get('#byok-llm-key').value = 'fixture-A';
    f.get('#byok-search').value = 'tavily'; f.get('#byok-search-key').value = 'fixture-search';
    f.get('#byok-form').onsubmit({preventDefault(){}}); await gate;
    f.get('#byok-llm-key').value = 'fixture-B';
    f.get('#byok-form').onsubmit({preventDefault(){}});
    assert.equal(api.getByok()?.llmKey, 'fixture-A', 'A finished gate cannot accept stale input events');
    assert.equal(f.requests.length, 0);
  },
  async pending_exit() {
    const kind = process.argv[3];
    const f = fixture(); f.topic("Identity A topic");
    api.setByok({provider:'qwen',llmKey:'fixture-A',serperKey:'fixture-search'});
    f.run("byokMode = true");
    const pending = kind === 'run' ? f.submit() : kind === 'pdf' ? f.upload() : paintResume(f).listeners.click();
    const blockedExit = f.run("exitCredentials()");
    assert.equal(api.getByok()?.llmKey, 'fixture-A', 'A pending reply must retain the submitting payer');
    await blockedExit;
    assert.equal(f.get('#toasts').children.at(-1).textContent, 'logout_wait_paid');
    f.respond(0, kind === 'pdf' ? paper : {run_id:'accepted-A',topic:'Accepted A'}, kind === 'pdf' ? 200 : 202);
    await pending;
    if (kind !== 'pdf') assert.deepEqual(f.opened, ['accepted-A']);
    // Force same-page logout: old attachment/context must not reach identity B.
    globalThis.sessionStorage.removeItem = () => { throw Error('fixture removal denied'); };
    f.run('showRun("accepted-A"); $("#run-gone").hidden = true; $("#run-title").textContent = "Identity A topic"');
    f.run('document.title = currentTitle()');
    assert.equal(f.run('document.title'), 'Identity A topic · brand_full');
    const exit = f.run('exitCredentials()');
    assert.equal(f.run('document.title'), 'brand_full', "Identity A's run must not stay named in the tab behind the gate");
    assert.equal(api.getByok(), null);
    assert.equal(f.run('attachedPaper'), null);
    assert.equal(f.get('#topic').value, '');
    f.get('#byok-provider').value = 'qwen'; f.get('#byok-model').value = 'qwen3.8-27b';
    f.get('#byok-llm-key').value = 'fixture-B'; f.get('#byok-search').value = 'tavily'; f.get('#byok-search-key').value = 'fixture-search-B';
    f.get('#byok-form').onsubmit({preventDefault(){}}); await exit;
    f.topic('Identity B topic'); const submitted = f.submit();
    const body = JSON.parse(f.requests[1].options.body);
    assert.equal(body.llm_api_key, 'fixture-B'); assert.equal(body.paper_id, null);
    f.respond(1, {detail:'fixture rejected'}, 422); await submitted;
    assert.equal(f.requests.length, 2);
  },
  async accepted_history_success() {
    for (const kind of ["run", "resume"]) {
      const store = new Map();
      globalThis.sessionStorage.getItem = (key) => store.get(key) || null;
      globalThis.sessionStorage.setItem = (key, value) => store.set(key, value);
      const f = fixture(); f.run("byokMode = true"); f.topic("Accepted history identity");
      const pending = kind === "run" ? f.submit() : paintResume(f).listeners.click();
      f.respond(0, { run_id: "child", topic: "Accepted child" }, 202); await pending;
      assert.deepEqual(JSON.parse(store.get("byok-runs")), [{ run_id: "child", topic: "Accepted child" }]);
      assert.deepEqual(f.opened, ["child"]);
      assert.equal(f.requests.length, 1);
    }
  },
  async accepted_history_failure() {
    for (const kind of ["run", "resume"]) {
      const f = fixture(); f.run("byokMode = true"); f.topic("Accepted despite storage failure");
      globalThis.sessionStorage.setItem = () => { throw new Error("QuotaExceededError"); };
      const pending = kind === "run" ? f.submit() : paintResume(f).listeners.click();
      f.respond(0, { run_id: "accepted", topic: "Accepted despite storage failure" }, 202);
      await pending;
      assert.deepEqual(f.opened, ["accepted"], "A local history fault cannot lose a paid acceptance");
      assert.equal(f.requests.length, 1);
      assert.ok(f.get("#toasts").children.some((el) => el.textContent === translations.msg_history_unavailable));
      assert.ok(!f.get("#toasts").children.some((el) => el.textContent === "QuotaExceededError"));
      if (kind === "run") assert.equal(f.get("#topic").value, "");
    }
  },
  async resume_preview() {
    for (const [language, allAgain, revision] of [
      ["English", "every step again", "analysis has been updated"],
      ["Simplified Chinese", "从头重做每一步", "评估程序更新过"],
    ]) {
      const f = fixture(new Map(), { language });
      const saved = ["retrieval", "academic", "patent", "market", "writer", "reviewer"];
      f.run(`activeRunId = "parent";
        paintActions("failed", { committed_nodes: ${JSON.stringify(saved)} }, true, {
          resume_preview: { reused_nodes: [], reason: "pipeline_revision" },
        });`);
      const note = f.get("#run-resume-note");
      assert.equal(note.hidden, false);
      assert.ok(note.textContent.includes(allAgain), note.textContent);
      assert.ok(note.textContent.includes(revision), note.textContent);
      const button = f.get("#run-actions").children.find((el) => el.dataset?.resumeRun === "parent");
      const pending = button.listeners.click();
      f.respond(0, { run_id: "child", topic: "Synthetic resumed run" }, 202);
      await pending;
      assert.deepEqual(f.opened, ["child"]);
      const toast = f.get("#toasts").children.at(-1).textContent;
      assert.ok(language === "English" ? toast.includes("every step runs again") : toast.includes("重做每一步"), toast);
    }
    actualI18n.setLanguage("English");
  },
  async continued_run_actions() {
    for (const [language, label] of [
      ["English", "Open the run that continued it"], ["Simplified Chinese", "打开接着它做的那次运行"],
    ]) {
      const f = fixture(new Map(), { language });
      const row = () => f.get("#run-actions").children;
      const paint = (state, later, owner = true) => f.run(`activeRunId = "parent";
        paintActions("${state}", { committed_nodes: ["retrieval"] }, ${owner}, {
          continued_by: ${JSON.stringify(later)}, error_code: "insufficient_evidence",
        });`);
      const drawn = () => row().map((el) => [el.dataset.resumeRun ? "resume" : el.id, el.className]);
      const main = () => row().filter((el) => el.className?.includes("btn--primary"));
      for (const state of ["failed", "cancelled", "timeout"]) {
        paint(state, null);
        const before = drawn();
        assert.equal(byId(f.get("#run-actions"), "run-continued-open"), null);

        // The value arrives with a later reading: the focus stays where it was.
        row().find((el) => el.dataset.resumeRun).focus();
        paint(state, "child");
        assert.equal(f.document.activeElement, row().find((el) => el.dataset.resumeRun), state);
        assert.equal(main().length, 1, state);
        assert.equal(main()[0].id, "run-continued-open");
        assert.equal(main()[0].textContent, label);
        main()[0].listeners.click();
        assert.deepEqual(f.opened.splice(0), ["child"]);
        const resume = row().find((el) => el.dataset.resumeRun === "parent");
        assert.equal(resume.className, "btn btn--secondary");
        const pending = resume.listeners.click();
        assert.equal(f.requests.at(-1).url, "/api/runs/parent/resume");
        f.respond(f.requests.length - 1, {}, 503);
        await pending;

        paint(state, null);
        assert.deepEqual(drawn(), before, state);
        paint(state, "child", false);
        assert.equal(byId(f.get("#run-actions"), "run-continued-open"), null, "not the reader's to open");
      }
    }
    actualI18n.setLanguage("English");
  },
  async resume_toast_on_another_model() {
    // The message gets the two models as they were when Resume was pressed.
    const f = fixture(new Map(), { language: "English" });
    f.run(`activeRunId = "parent";
      deploymentModel = "model-b";
      paintActions("failed", { committed_nodes: ["retrieval", "academic"] }, true, {
        funded_by: "deployment", usage: { agents: [{ model: "model-a" }] },
      });`);
    const button = f.get("#run-actions").children.find((el) => el.dataset?.resumeRun === "parent");
    const pending = button.listeners.click();
    f.run('deploymentModel = "model-a"');
    f.respond(0, { run_id: "child", topic: "Synthetic resumed run" }, 202);
    await pending;
    const toast = f.get("#toasts").children.at(-1).textContent;
    assert.ok(toast.includes("The search results are reused. Every step after them runs again"), toast);
    actualI18n.setLanguage("English");
  },
  async running_leave_note() {
    const notes = {
      English: {
        history: "You can close this page. Find the finished assessment in your run history.",
        tab: "You can close this page, but copy its link first: this assessment is listed only in this browser tab.",
      },
      "Simplified Chinese": {
        history: "可以关掉这个页面，评估完成后可在历史记录中查看。",
        tab: "可以关掉这个页面，但请先复制链接：这次评估只列在当前标签页里。",
      },
    };
    const f = fixture(new Map(), { language: "English" });
    const paint = (state = "running", owner = true) => f.run(
      `paintHeader({ topic: "Fixture", state: "${state}", viewer_can_modify: ${owner} })`);
    const text = () => f.get("#run-leave-text").textContent;
    for (const language of ["English", "Simplified Chinese"]) {
      actualI18n.setLanguage(language);
      f.run("byokMode = true; accountMode = false");
      paint();
      assert.equal(f.get("#run-leave").hidden, false);
      assert.equal(text(), notes[language].tab, `anonymous BYOK, ${language}`);
      f.run("accountMode = true");
      paint();
      assert.equal(text(), notes[language].history, `after sign-in, ${language}`);
      f.run("byokMode = false; accountMode = false");
      paint();
      assert.equal(text(), notes[language].history, `access code, ${language}`);
      f.run("byokMode = true");
      paint("running", false);
      assert.equal(f.get("#run-leave").hidden, true);
      assert.equal(text(), "");
      paint("completed");
      assert.equal(f.get("#run-leave").hidden, true);
      assert.equal(text(), "");
    }
    actualI18n.setLanguage("English");
  },
  async time_limit_without_a_checkpoint() {
    // The run page as a poll that ends the run draws it: the line under the
    // header, the toast and the buttons, from one reply.
    const drawn = (language, body) => {
      const f = fixture(new Map(), { language });
      f.run('runView.follow = (_id, handlers) => { globalThis.handlers = handlers; return { stop() {}, poll() {} }; }');
      f.run('runView.renderStages = () => {}');
      f.run('originalOpenRun("parent")');
      const reply = { topic: "Fixture", artifacts: [], error: API_SENTENCE, viewer_can_modify: true, ...body };
      // The toast is for a page that saw the run going (#1231).
      f.run(`handlers.onUpdate(${JSON.stringify({ ...reply, state: "running", error: null, error_code: null })})`);
      f.run(`handlers.onDone(${JSON.stringify(reply)})`);
      const buttons = f.get("#run-actions").children;
      return {
        said: f.get("#run-outcome").textContent, toast: f.get("#toasts").children.at(-1).textContent,
        page: ["#run-outcome", "#run-advice", "#run-resume-note"].map((id) => f.get(id).textContent).join(" "),
        resume: buttons.some((node) => node.dataset?.resumeRun === "parent"),
        labels: buttons.map((node) => node.textContent).join(" "),
      };
    };
    const API_SENTENCE = "The API's sentence, which names the checkpoint.";
    const FIRST = {
      English: "The analysis reached its time limit. Nothing in your topic or keys caused this.",
      "Simplified Chinese": "评估超出了时间限制。这不是你的课题或 API Key 的问题。",
    };
    const NEXT = {
      English: " Nothing was saved to resume from, so start a new run.",
      "Simplified Chinese": "没有保存下可以续跑的进度，请重新开始一次运行。",
    };
    for (const [state, error_code] of [["timeout", "timeout_resumable"], ["failed", "run_time_limit"]]) {
      for (const language of ["English", "Simplified Chinese"]) {
        const what = `${error_code} in ${language}`;
        const saved = { state: "complete", committed_nodes: ["retrieval"] };
        for (const checkpointing of [null, { state: "partial", committed_nodes: [] }]) {
          const cold = drawn(language, { state, error_code, checkpointing });
          assert.equal(cold.said, FIRST[language] + NEXT[language], what);
          assert.equal(cold.toast, cold.said, what);
          assert.equal(cold.resume, false, what);
          assert.doesNotMatch(`${cold.page} ${cold.labels} ${cold.toast}`, /checkpoint|检查点/i, what);
        }
        const warm = drawn(language, { state, error_code, checkpointing: saved });
        assert.equal(warm.resume, true, what);
        assert.equal(warm.toast, warm.said, what);
        if (language === "English") assert.equal(warm.said, API_SENTENCE, what);
        else assert.match(warm.said, /检查点/, what);
        // Someone it was shared with has no Resume, whatever the run saved, and no advice.
        const shared = drawn(language, { state, error_code, checkpointing: saved, viewer_can_modify: false });
        assert.equal(shared.said, FIRST[language], what);
        assert.equal(shared.toast, FIRST[language], what);
        assert.equal(shared.resume, false, what);
      }
    }
    // Any other cause keeps its sentence without a checkpoint.
    assert.equal(drawn("English", { state: "failed", error_code: "unknown", checkpointing: null }).said, API_SENTENCE);
    actualI18n.setLanguage("English");
  },
  async resume_rerender() {
    const f = fixture();
    const first = paintResume(f).listeners.click();
    const replacement = paintResume(f);
    const repeated = replacement.listeners.click();
    assert.equal(f.requests.length, 1, "Re-render must not allow a duplicate paid resume");
    assert.equal(replacement.disabled, true, "Re-render must preserve the parent's in-flight state");
    await repeated;
    f.respond(0, { detail: "fixture rejected" }, 422); await first;
    assert.equal(replacement.disabled, false, "Rejected resume must unlock the CURRENT element");
    const retry = replacement.listeners.click();
    assert.equal(f.requests.length, 2);
    f.respond(1, { run_id: "child", topic: "Accepted child" }, 202); await retry;
    assert.deepEqual(f.opened, ["child"]);
  },
  async lost_acknowledgement() {
    for (const kind of ["run", "pdf", "resume"]) {
      for (const truncated of [false, true]) {
        const f = fixture(); f.topic("Ambiguous paid operation");
        const pending = kind === "run" ? f.submit() : kind === "pdf" ? f.upload() : paintResume(f).listeners.click();
        if (truncated) f.requests[0].resolve(new Response('{"run_id":', {
          status: 202, headers: { "Content-Type": "application/json" },
        }));
        else f.requests[0].reject(new TypeError("Failed to fetch"));
        await pending;
        assert.equal(f.requests.length, 1, "Ambiguous acceptance must not trigger an automatic retry");
        assert.equal(f.get("#toasts").children.at(-1).textContent, translations.msg_paid_ack_unknown);
        assert.deepEqual(f.opened, []);
      }
    }
  },
  async malformed_history() {
    for (const value of ['{}', 'null', '[null, {}, {"run_id": "valid", "topic": "kept"}]']) {
      globalThis.sessionStorage.getItem = () => value;
      const entries = api.getByokRuns();
      assert.ok(Array.isArray(entries));
      assert.equal(entries.length, value.includes('"valid"') ? 1 : 0);
    }
  },
  async pending_submit() {
    const f = fixture();
    f.topic("Original topic");
    const first = f.submit();
    f.topic("Changed while awaiting acknowledgement");
    const repeated = f.submit();
    assert.equal(f.requests.length, 1, "One user operation must send only one paid POST");
    await repeated;
    assert.equal(f.get("#run-btn").disabled, true);
    assert.equal(JSON.parse(f.requests[0].options.body).topic, "Original topic");
    f.respond(0, { run_id: "accepted", topic: "Original topic" }, 202);
    await first;
    assert.deepEqual(f.opened, ["accepted"]);
    assert.equal(f.get("#topic").value, "");
    assert.equal(f.get("#run-btn").disabled, true, "Empty composer stays disabled after acceptance");
  },
  async rejected_submit() {
    const f = fixture(); f.topic("Retry only after explicit rejection");
    const first = f.submit();
    f.respond(0, { detail: "fixture rejected" }, 422); await first;
    assert.equal(f.get("#run-btn").disabled, false);
    const second = f.submit();
    assert.equal(f.requests.length, 2);
    f.respond(1, { detail: "fixture rejected" }, 422); await second;
  },
  async topic_enter_shortcut() {
    const f = fixture();
    let submits = 0;
    f.get("#compose-form").requestSubmit = () => { submits += 1; };
    const press = (keys) => {
      const event = { key: "Enter", keyCode: 13, shiftKey: false, isComposing: false, ...keys,
        defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      f.get("#topic").listeners.keydown(event);
      return event;
    };
    f.topic("Topic typed with an input method");
    assert.equal(f.get("#run-btn").disabled, false, "Run is enabled, so only the key decides");
    const composing = press({ isComposing: true });
    assert.equal(submits, 0, "Enter that confirms an input method's text must not submit");
    assert.equal(composing.defaultPrevented, false, "The input method keeps its Enter");
    const safari = press({ keyCode: 229 });
    assert.equal(submits, 0, "Safari's Enter that confirms an input method's text must not submit");
    assert.equal(safari.defaultPrevented, false, "Safari's input method keeps its Enter");
    const plain = press({});
    assert.equal(submits, 1, "Plain Enter still submits once");
    assert.equal(plain.defaultPrevented, true);
    const shifted = press({ shiftKey: true });
    assert.equal(submits, 1, "Shift+Enter does not submit");
    assert.equal(shifted.defaultPrevented, false, "Shift+Enter keeps its newline");
    f.topic("ab");
    assert.equal(f.get("#run-btn").disabled, true);
    press({});
    assert.equal(submits, 1, "Enter does not submit while Run is disabled");
  },
  async plan_topic_enter_shortcut() {
    const f = fixture();
    const descendants = (node) => [node, ...(node?.children ?? []).flatMap(descendants)];
    api.setAccessCode("fixture-code");
    f.run("planPreviewEnabled = true");
    f.topic("超级高铁的商业潜力");
    const submitted = f.submit();
    f.respond(0, { planned: true, resolved: true, search_topic: "hyperloop transportation system",
      aliases: ["vacuum tube maglev train"], components: [] });
    await submitted;

    const input = descendants(f.get("#plan-panel")).find((node) => node?.id === "plan-topic");
    assert.ok(input, "Resolved plan renders #plan-topic");
    const press = (keys) => {
      const event = { key: "Enter", keyCode: 13, shiftKey: false, isComposing: false, ...keys,
        defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      input.listeners.keydown(event);
      return event;
    };

    const composing = press({ isComposing: true });
    assert.equal(composing.defaultPrevented, false, "The input method keeps its Enter");
    assert.equal(f.requests.length, 1, "Composing Enter must not start a run");

    const safari = press({ keyCode: 229 });
    assert.equal(safari.defaultPrevented, false, "Safari's input method keeps its Enter");
    assert.equal(f.requests.length, 1, "Safari's keyCode 229 Enter must not start a run");

    const plain = press({});
    for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
    assert.equal(plain.defaultPrevented, true, "Plain Enter is prevented");
    assert.equal(f.requests.length, 2, "Plain Enter starts the run once");
    assert.equal(f.requests[1].url, "/api/runs");
  },
  async existing_topic_pdf() {
    const f = fixture(); f.topic("My original topic");
    const pending = f.upload();
    await f.submit();
    assert.deepEqual(f.requests.map((r) => r.url), ["/api/papers"]);
    f.respond(0, paper); await pending;
    assert.equal(f.get("#run-btn").disabled, false);
    const submitted = f.submit();
    const body = JSON.parse(f.requests[1].options.body);
    assert.equal(body.paper_id, paper.paper_id);
    assert.equal(body.topic, "My original topic");
    f.respond(1, { detail: "fixture rejection" }, 422); await submitted;
  },
  async empty_topic_pdf() {
    const f = fixture(); const pending = f.upload();
    f.respond(0, paper); await pending;
    assert.equal(f.get("#topic").value, "Suggested topic");
    assert.equal(f.get("#run-btn").disabled, false);
  },
  async missing_suggestion_pdf() {
    const f = fixture(); const pending = f.upload();
    f.respond(0, { ...paper, commercialization_topic: "" }); await pending;
    assert.equal(f.get("#run-btn").disabled, true);
    f.topic("User supplied topic");
    assert.equal(f.get("#run-btn").disabled, false);
  },
  async serialized_pdf() {
    const f = fixture(); f.topic("Selected paper identity");
    const first = f.upload(); const competing = f.upload();
    assert.equal(f.requests.length, 1, "Do not purchase an overlapping extraction");
    await competing;
    f.respond(0, paper); await first;
    const second = f.upload();
    f.respond(1, { ...paper, paper_id: "paper-two" }); await second;
    const sent = f.submit();
    assert.equal(JSON.parse(f.requests[2].options.body).paper_id, "paper-two");
    f.respond(2, { detail: "fixture rejection" }, 422); await sent;
  },
  async stale_pdf_response() {
    const f = fixture(); f.topic("Cleared selection");
    const pending = f.upload(); f.run("clearAttachment()");
    const competing = f.upload(); const submitted = f.submit();
    assert.equal(f.requests.length, 1, "Clearing a view must not unlock in-flight paid work");
    await competing; await submitted;
    f.respond(0, paper); await pending;
    assert.equal(f.get("#attachment").hidden, true);
    const sent = f.submit();
    assert.equal(JSON.parse(f.requests[1].options.body).paper_id, null);
    f.respond(1, { detail: "fixture rejection" }, 422); await sent;
  },
  async failed_pdf() {
    const f = fixture(); f.topic("Keep this topic");
    const pending = f.upload(); f.respond(0, { detail: "extraction failed" }, 500); await pending;
    assert.equal(f.get("#attachment").hidden, true);
    assert.equal(f.get("#run-btn").disabled, true, 'A 500 cannot prove that extraction did not spend');
    f.get('#paid-receipt-ack').listeners.click();
    assert.equal(f.requests.length, 1, 'Risk acknowledgement is not a retry');
    assert.equal(f.get("#run-btn").disabled, false);
    const sent = f.submit();
    assert.equal(JSON.parse(f.requests[1].options.body).paper_id, null);
    f.respond(1, { detail: "fixture rejection" }, 422); await sent;
  },
  // A 413 for a replacement PDF removed the attached paper, so the reader had to attach it again.
  async replacement_pdf_too_large() {
    const paperA = {paper_id: "paper-A", title: "Paper A",
      commercialization_topic: "Suggested by paper A"};
    const paperC = {paper_id: "paper-C", title: "Paper C",
      commercialization_topic: "Suggested by paper C"};
    const attachA = async (f) => {
      const first = f.upload();
      f.respond(0, paperA); await first;
      assert.equal(f.run("attachedPaper?.paper_id"), "paper-A");
    };

    const f = fixture();
    await attachA(f);
    f.topic("");
    f.get("#pdf-input").value = "C:\\fakepath\\large.pdf";
    const refused = f.upload();
    f.respond(1, {detail: "too large"}, 413); await refused;
    assert.equal(f.get("#pdf-input").value, "", "Re-picking the refused file still fires change");
    assert.equal(f.run("attachedPaper?.paper_id"), "paper-A");
    assert.equal(f.get("#attachment").hidden, false);
    assert.equal(f.get("#attachment").children[0].textContent, "Paper A");
    assert.equal(f.get("#attachment").children.length, 4,
      "The restored row includes its title, remove button, what was read and the usage line");
    assert.equal(f.get("#attach-btn").dataset.active, "true");
    assert.equal(f.get("#topic").value, "", "Restoring A must not repeat its topic suggestion");
    assert.equal(f.get("#toasts").children.at(-1).textContent, "msg_too_large");
    assert.equal(f.requests.length, 2, "A size refusal sends no follow-up upload");
    f.topic("User topic after refusal");
    const sent = f.submit();
    assert.equal(JSON.parse(f.requests[2].options.body).paper_id, "paper-A");
    f.respond(2, {detail: "fixture rejection"}, 422); await sent;

    const later = fixture();
    await attachA(later);
    const tooLarge = later.upload();
    later.respond(1, {detail: "too large"}, 413); await tooLarge;
    const replacement = later.upload();
    later.respond(2, paperC); await replacement;
    assert.equal(later.run("attachedPaper?.paper_id"), "paper-C");
    assert.equal(later.get("#attachment").children[0].textContent, "Paper C");

    const removed = fixture();
    await attachA(removed);
    const lateRefusal = removed.upload();
    removed.run("clearAttachment()");
    removed.respond(1, {detail: "too large"}, 413); await lateRefusal;
    assert.equal(removed.run("attachedPaper"), null);
    assert.equal(removed.get("#attachment").hidden, true,
      "Explicit removal wins over the late refusal");

    const firstRefused = fixture();
    const firstAttempt = firstRefused.upload();
    firstRefused.respond(0, {detail: "too large"}, 413); await firstAttempt;
    assert.equal(firstRefused.run("attachedPaper"), null);
    assert.equal(firstRefused.get("#attachment").hidden, true);

    const otherError = fixture();
    await attachA(otherError);
    const rejected = otherError.upload();
    otherError.respond(1, {detail: "not usable"}, 422); await rejected;
    assert.equal(otherError.run("attachedPaper.paper_id"), "paper-A");
    assert.equal(otherError.get("#attachment").hidden, false,
      "A rejected replacement cannot discard the attached reading or its corrections");
  },
  async paper_correction_limits() {
    const f = fixture(new Map(), {language: "English"});
    f.topic("Offline battery research");
    const upload = f.upload(); f.respond(0, {...paper, core_contribution: "Original model contribution for the assessment.",
      application_domain: "Energy storage", key_metrics: ["model figure"], delta_from_prior: "Original model comparison."}); await upload;
    const control = (id) => byId(f.get("#attachment"), id);
    const edit = (key, text) => {
      const input = control(`paper-edit-${key}`);
      input.value = text; input.listeners.input();
    };
    const cases = [
      ["core_contribution", ["x".repeat(19), "x".repeat(4001)], ["x".repeat(20), "x".repeat(4000)]],
      ["application_domain", ["  ", "x".repeat(201)], ["x".repeat(3), "🙂".repeat(200)]],
      ["delta_from_prior", ["x".repeat(9), "x".repeat(4001)], ["x".repeat(10), "x".repeat(4000)]],
      ["key_metrics", ["x".repeat(501), Array(51).fill("figure").join("\n")],
        ["", Array(50).fill("x".repeat(500)).join("\n")]],
    ];
    for (const [key, invalid, valid] of cases) {
      for (const text of invalid) {
        edit(key, text);
        f.run("planPreviewEnabled = true");
        const count = f.requests.length;
        const blocked = f.submit();
        assert.equal(f.requests.length, count, `${key} outside the limit reached paid fetch`);
        await blocked;
        f.run("planPreviewEnabled = false");
        assert.equal(control(`paper-edit-${key}`).getAttribute("aria-invalid"), "true");
        control(`paper-restore-${key}`).listeners.click();
      }
      for (const text of valid) {
        edit(key, text);
        const count = f.requests.length;
        const submitted = f.submit();
        assert.equal(f.requests.length, count + 1, `${key} at the limit was refused`);
        const sent = JSON.parse(f.requests[count].options.body);
        assert.deepEqual(Object.keys(sent.paper_overrides), [key]);
        assert.deepEqual(sent.paper_overrides[key], key === "key_metrics" ? text.split("\n").filter(Boolean) : text);
        f.respond(count, {detail: "fixture refusal"}, 422); await submitted;
        control(`paper-restore-${key}`).listeners.click();
      }
    }
  },
  async paper_corrections() {
    const original = {paper_id: "paper-A", title: "Paper A",
      core_contribution: "A model reading with <img src=x onerror=alert(1)> as plain text.",
      application_domain: "Energy storage", key_metrics: ["12 mS/cm", "1000 h"],
      delta_from_prior: "The original comparison with earlier work."};
    const f = fixture(new Map(), {language: "English"});
    const control = (id) => byId(f.get("#attachment"), id);
    const field = (key) => control(`paper-edit-${key}`);
    const changes = () => JSON.parse(f.run("JSON.stringify(paperChanges())"));
    const edit = (key, value) => { field(key).value = value; field(key).listeners.input(); };
    f.topic("An existing battery topic");
    const uploaded = f.upload(); f.respond(0, original); await uploaded;
    assert.equal(control("paper-editor").hidden, true);
    assert.equal(changes(), null);
    assert.equal(field("core_contribution").value, original.core_contribution);
    assert.equal(field("key_metrics").value, "12 mS/cm\n1000 h");
    assert.equal(field("core_contribution").getAttribute("aria-describedby"), "paper-edit-core_contribution-hint");
    control("paper-edit-toggle").listeners.click();
    assert.equal(control("paper-editor").hidden, false);
    assert.equal(control("paper-edit-toggle").getAttribute("aria-expanded"), "true");

    // The status and the fold's title line in each of the three states (#1489).
    const status = () => control("paper-correction-status").textContent;
    const flag = () => control("paper-correction-flag").textContent;
    const says = (english, englishFlag, chinese, chineseFlag) => {
      for (const [language, text, line] of [["Simplified Chinese", chinese, chineseFlag], ["English", english, englishFlag]]) {
        actualI18n.setLanguage(language); f.run("repaintAttachment()");
        assert.deepEqual([status(), flag()], [text, line], language);
      }
    };
    says("", "", "", "");
    edit("application_domain", "Backup power");
    says("Your corrections will be used for this assessment.", " · corrected", "本次评估将使用你的修正。", " · 已修正");
    edit("core_contribution", "too short");
    says("Some corrections can't be used yet: Core contribution.", " · check corrections",
      "有修正还不能使用：核心贡献。", " · 修正需检查");
    edit("application_domain", "x");
    says("Some corrections can't be used yet: Core contribution, Field of application.", " · check corrections",
      "有修正还不能使用：核心贡献、应用领域。", " · 修正需检查");
    // An unchanged sentence is not written again.
    let writes = 0, written = status();
    Object.defineProperty(control("paper-correction-status"), "textContent",
      {get: () => written, set: (text) => { writes += 1; written = text; }});
    edit("core_contribution", "still short");
    assert.equal(writes, 0);
    control("paper-restore-core_contribution").listeners.click();
    assert.equal(writes, 1);

    assert.equal(field("application_domain").getAttribute("aria-invalid"), "true");
    await f.submit();
    assert.equal(f.requests.length, 1, "Invalid corrections never reach paid intent/fetch");
    control("paper-restore-application_domain").listeners.click();
    assert.equal(field("application_domain").value, original.application_domain);
    assert.equal(changes(), null);
    assert.deepEqual([status(), flag()], ["", ""]);

    const corrected = "The uploader corrects the core contribution for this assessment.";
    edit("core_contribution", `  ${corrected}  `);
    edit("key_metrics", "  8 mS/cm\n\n 500 h  ");
    edit("delta_from_prior", "An amended comparison with prior work.");
    control("paper-restore-delta_from_prior").listeners.click();
    assert.deepEqual(changes(), {core_contribution: corrected, key_metrics: ["8 mS/cm", "500 h"]});
    edit("key_metrics", " \n ");
    assert.deepEqual(changes(), {core_contribution: corrected, key_metrics: []}, "Clearing figures is an explicit correction");
    const savedDraft = field("core_contribution").value;
    actualI18n.setLanguage("Simplified Chinese"); f.run("repaintAttachment()");
    assert.equal(field("core_contribution").value, savedDraft);
    assert.equal(control("paper-editor").hidden, false);
    assert.equal(control("paper-edit-toggle").textContent, "收起修正");
    assert.equal(JSON.parse(f.run("JSON.stringify(attachedPaper)")).core_contribution, original.core_contribution,
      "The model's answer remains intact");

    const replacement = f.upload();
    f.respond(1, {detail: "unusable"}, 422); await replacement;
    assert.equal(f.run("attachedPaper.paper_id"), "paper-A");
    assert.equal(field("core_contribution").value, savedDraft);
    const submitted = f.submit();
    assert.equal(f.requests.length, 3);
    const sent = JSON.parse(f.requests[2].options.body);
    assert.equal(sent.paper_id, "paper-A");
    assert.deepEqual(sent.paper_overrides, {core_contribution: corrected, key_metrics: []});
    control("paper-restore-core_contribution").listeners.click();
    assert.equal(changes().core_contribution, corrected, "A queued restore cannot change an in-flight request");
    f.respond(2, {detail: "fixture refusal"}, 422); await submitted;
    assert.equal(changes().core_contribution, corrected, "Refused starts keep the draft");
    const next = f.upload(); f.respond(3, {...original, paper_id: "paper-B"}); await next;
    assert.equal(changes(), null, "A new paper starts from its own reading");
    assert.equal(control("paper-editor").hidden, true);
    edit("application_domain", "Backup power");
    f.run("clearAttachment()");
    assert.equal(changes(), null);
    assert.equal(f.get("#attachment").children.length, 0);
    const again = f.upload(); f.respond(4, original); await again;
    edit("application_domain", "Private corrected application");
    f.run("accountMode = true; accountEmail = 'old@example.test'; handleSessionEnded()");
    assert.equal(changes().application_domain, "Private corrected application", "An ended session keeps a paid reading for reauthentication");
    f.run("applyAccountMode({email: 'new@example.test', keys_saved: true})");
    assert.equal(changes(), null, "Another account cannot inherit corrections");
    assert.equal(f.get("#attachment").hidden, true);
  },
  async refused_paper_usage() {
    const zero = {schema_version: 1, record_state: "recorded", coverage: "complete",
      accounting_scope: "auxiliary_llm", end_to_end_cost_complete: false,
      call_count: 0, provider_attempt_count: 0, total_tokens: 0,
      observed_tokens: 0, observed_cost_usd: 0, cost_complete: true, calls: [], pdf_reference: null};
    const textOf = el => [el.textContent, ...el.children.map(textOf)].join(" ");
    for (const replacing of [false, true]) {
      const f = fixture(new Map(), {language: "English"});
      if (replacing) {
        const first = f.upload(); f.respond(0, paper); await first;
      }
      for (const [usage, expected] of [
        [{...zero, call_count: 1}, /Invocations: 1/],
        [{...zero, coverage: "partial"}, /Incomplete/],
        [{...zero, call_count: null}, /Invocations: —/],
        [{...zero, call_count: undefined}, /unreadable/],
        [{...zero, observed_tokens: true}, /unreadable/],
        [zero, null],
      ]) {
        const index = f.requests.length;
        const pending = f.upload();
        f.respond(index, {detail: "No text", auxiliary_usage: usage}, 422, "pdf_no_text");
        await pending;
        assert.equal(f.get("#toasts").children.at(-1).textContent, actualI18n.t("msg_pdf_no_text"));
        const row = f.get("#attachment");
        assert.equal(row.hidden, !replacing && !expected);
        assert.equal(f.run("attachedPaper?.paper_id"), replacing ? paper.paper_id : undefined);
        const view = replacing ? byId(row, "paper-replacement-usage") : row;
        if (expected) assert.match(textOf(view), expected);
        else if (replacing) assert.ok(!view);
        else assert.equal(textOf(row).trim(), "");
      }
    }
  },
  async paper_replacement_usage() {
    const usage = {schema_version: 1, record_state: "recorded", coverage: "partial",
      accounting_scope: "auxiliary_llm", end_to_end_cost_complete: false,
      call_count: 1, provider_attempt_count: null, total_tokens: null,
      observed_tokens: 12, observed_cost_usd: 0.000013, cost_complete: false, calls: [], pdf_reference: null};
    const original = {...paper, core_contribution: "The original contribution of this paper.",
      application_domain: "Energy storage", auxiliary_usage: {...usage, observed_tokens: 3}};
    const f = fixture(new Map(), {language: "English"});
    const textOf = (el) => [el.textContent, ...el.children.map(textOf)].join(" ");
    const first = f.upload(); f.respond(0, original); await first;
    const field = byId(f.get("#attachment"), "paper-edit-application_domain");
    field.value = "Corrected storage application"; field.listeners.input();
    const failed = f.upload(); f.respond(1, {detail: "Extraction failed after usage", auxiliary_usage: usage}, 422); await failed;
    assert.equal(f.run("attachedPaper.paper_id"), original.paper_id);
    assert.equal(f.run("paperChanges().application_domain"), field.value);
    assert.equal(f.run("attachedPaper.auxiliary_usage.observed_tokens"), 3, "Failed replacement usage cannot overwrite the attached paper's accounting");
    const failure = () => byId(f.get("#attachment"), "paper-replacement-usage");
    assert.ok(failure(), "Failed replacement usage must reach the attached view");
    assert.match(textOf(failure()), /Observed tokens: 12/);
    assert.match(textOf(failure()), /Unsuccessful replacement/);
    assert.match(textOf(f.get("#attachment")), /Observed tokens: 3/);
    actualI18n.setLanguage("Simplified Chinese"); f.run("repaintAttachment()");
    assert.match(textOf(failure()), /替换失败/);
    assert.match(textOf(failure()), /12/);
    const next = f.upload(); f.respond(2, {...original, paper_id: "new-paper"}); await next;
    assert.equal(failure(), null, "The old failure is not attributed to a new paper");
  },
  async paper_session_relogin() {
    const mode = process.argv[3];
    const f = fixture(new Map(), {language: "English"});
    f.run("authConfig = {enabled: true}; api.setSessionToken('old-session'); applyAccountMode({email: 'old@example.test', keys_saved: true})");
    const uploaded = f.upload(); f.respond(0, {...paper, core_contribution: "The original paper's contribution.", application_domain: "Storage"}); await uploaded;
    f.topic("Private topic kept through reauthentication");
    const field = byId(f.get("#attachment"), "paper-edit-application_domain");
    field.value = "Private corrected application"; field.listeners.input();
    const start = f.submit(); f.respond(1, {detail: "Sign in again"}, 401); await start;
    assert.equal(f.run("attachedPaper?.paper_id"), paper.paper_id, "Expiry cannot discard a paid paper");
    assert.equal(f.run("paperChanges()?.application_domain"), field.value);
    assert.equal(f.get("#topic").value, "Private topic kept through reauthentication");
    if (mode === "code") f.run("api.setAccessCode('another-code'); applyCodeMode()");
    else if (mode === "byok") f.run("api.setByok({provider:'qwen', llmKey:'fixture-key', llmModel:'qwen3.8-27b', serperKey:'fixture-search'}); applyByokMode()");
    else {
      const email = mode === "same" ? "old@example.test" : "another@example.test";
      f.get("#account-email-input").value = email;
      f.get("#account-password").value = "fixture-password";
      const login = f.get("#account-form").onsubmit({preventDefault() {}});
      const index = f.requests.findIndex((request) => request.url === "/api/auth/login");
      assert.ok(index >= 0, "Sign-in must cross the actual API client");
      f.respond(index, {token: "new-session", email, keys_saved: true}); await login;
    }
    if (mode === "same") {
      assert.equal(f.run("attachedPaper.paper_id"), paper.paper_id);
      assert.equal(f.run("paperChanges().application_domain"), field.value);
      assert.equal(f.get("#topic").value, "Private topic kept through reauthentication");
    } else {
      assert.equal(f.run("attachedPaper"), null);
      assert.equal(f.run("paperChanges()"), null);
      assert.equal(f.get("#attachment").hidden, true);
      assert.equal(f.get("#topic").value, "", "A different identity cannot inherit the previous topic");
      f.topic("Fresh topic for the new identity");
    }
    const next = f.submit();
    const index = f.requests.findLastIndex((request) => request.url === "/api/runs");
    const body = JSON.parse(f.requests[index].options.body);
    assert.equal(body.paper_id, mode === "same" ? paper.paper_id : null);
    assert.deepEqual(body.paper_overrides, mode === "same" ? {application_domain: field.value} : undefined);
    f.respond(index, {detail: "fixture refusal"}, 422); await next;
  },
  async paper_summary_limits() {
    for (const language of ["English", "Simplified Chinese"]) {
      const f = fixture(new Map(), {language});
      const uploaded = f.upload(); f.respond(0, paper); await uploaded;
      const hint = (key) => byId(f.get("#attachment"), `paper-edit-${key}-hint`).textContent;
      assert.match(hint("application_domain"), /200/);
      assert.match(hint("core_contribution"), /1,500/, "Contribution truncation must be disclosed beside the field");
      assert.match(hint("delta_from_prior"), /400[^0]/, "Novelty summary limit must be disclosed, distinct from the 4000-character input limit");
      assert.match(hint("key_metrics"), language === "English" ? /500 characters.*together/ : /合计最多 500/, "The combined figure budget is distinct from the per-item limit");
      if (language === "Simplified Chinese") {
        const field = byId(f.get("#attachment"), "paper-edit-application_domain");
        field.value = "Corrected application"; field.listeners.input();
        assert.equal(byId(f.get("#attachment"), "paper-correction-status").textContent, "本次评估将使用你的修正。");
      }
    }
  },
  // #1274: what the model read from the paper went into the run without being
  // shown, so a wrong reading was found in the finished, paid-for report.
  async paper_reading() {
    const read = {paper_id: "paper-A", title: "Paper A", core_contribution: "A <b>new</b> membrane <img src=x onerror=alert(1)>",
      application_domain: "固态电池", key_metrics: ["22.5% efficiency", "寿命 1000 小时", " "], delta_from_prior: " "};
    const f = fixture(new Map(), {language: "English"});
    f.topic("My own topic");
    const folds = () => f.get("#attachment").children.slice(2);
    const labels = () => folds().map((fold) => fold.children[0].textContent);
    // [name, value or list of values, language marks] of each field shown.
    const fields = () => {
      const [, , list] = folds()[0].children;
      return list.children.filter((_, index) => index % 2 === 0).map((name, index) => {
        const value = list.children[index * 2 + 1];
        const [figures] = value.children;
        return figures ? [name.textContent, figures.children.map((el) => el.textContent), figures.children.map((el) => el.lang)]
          : [name.textContent, value.textContent, value.lang];
      });
    };
    const first = f.upload();
    f.respond(0, read); await first;
    const shown = [
      ["Core contribution", read.core_contribution, undefined],
      ["Field of application", "固态电池", "zh"],
      ["Key figures", ["22.5% efficiency", "寿命 1000 小时"], [undefined, "zh"]],
      ["What is new compared with earlier work", "Nothing found.", undefined],
    ];
    assert.deepEqual(labels(), ["What was read from the paper", "Technical details"]);
    assert.deepEqual(fields(), shown, "The answer's fields, in textContent and never as markup");
    assert.equal(folds()[0].children[1].textContent, "A model read these from the paper, and they may be wrong.");
    assert.ok(folds().every((fold) => !fold.open), "Both start folded");
    assert.match(folds()[1].children[1].textContent, /^Auxiliary LLM usage/);
    assert.equal(f.get("#attachment").children[0].textContent, "Paper A");
    assert.equal(f.get("#attachment").children[1].textContent, "×", "Title and remove button share the first line, nothing else");

    // The language menu redraws it, and leaves the fold as the reader has it.
    folds()[0].open = true;
    const change = source.slice(source.indexOf('langSelect.addEventListener("change"'));
    assert.match(change.slice(0, change.indexOf("\n});")), /\n  repaintAttachment\(\);\n/);
    const switchTo = (language) => { actualI18n.setLanguage(language); f.run("repaintAttachment()"); };
    switchTo("Simplified Chinese");
    assert.deepEqual(labels(), ["从论文读到的内容", "技术信息"]);
    assert.deepEqual(folds().map((fold) => Boolean(fold.open)), [true, false]);
    assert.deepEqual(fields().map(([name]) => name), ["核心贡献", "应用领域", "关键数据", "与已有工作相比的新意"]);
    assert.equal(fields()[3][1], "没有找到。");
    switchTo("English");
    assert.equal(f.get("#topic").value, "My own topic", "No topic is suggested by a redraw");

    const refused = f.upload();
    switchTo("English");
    assert.equal(f.get("#attachment").children[1].textContent, "Reading fixture.pdf…", "A language switch keeps the row of the PDF being read");
    f.respond(1, {detail: "too large"}, 413); await refused;
    assert.deepEqual(fields(), shown, "A failed replacement keeps the paper's own reading");

    const replaced = f.upload();
    f.respond(2, {paper_id: "paper-B", title: "Paper B", core_contribution: "Second", application_domain: "Optics",
      key_metrics: [], delta_from_prior: "Cheaper"}); await replaced;
    assert.deepEqual(fields().map(([, value]) => value), ["Second", "Optics", "Nothing found.", "Cheaper"]);
    f.run("clearAttachment()");
    switchTo("English");
    assert.equal(f.get("#attachment").children.length, 0, "It goes with the paper");
    assert.equal(f.get("#attachment").hidden, true);
  },
  // A paper's page 8 was left out, and nothing on the page said so (#1312).
  async paper_pages() {
    const f = fixture(new Map(), {language: "English"});
    const record = (total_pages, included_pages, truncated_pages = []) =>
      ({state: "recorded", total_pages, included_pages, truncated_pages});
    const attach = async (input_coverage) => {
      const sent = f.upload();
      f.respond(f.requests.length - 1, {paper_id: "paper-A", title: "Paper A", input_coverage});
      await sent;
    };
    // The lines between the fold's own name and the fields read.
    const lines = () => f.get("#attachment").children[2].children.slice(1)
      .filter((el) => !["attachment__fields", "attachment__corrections"].includes(el.className)).map((el) => el.textContent);
    const notes = {English: "A model read these from the paper, and they may be wrong.",
      "Simplified Chinese": "这些内容由模型从论文中读出，可能有误。"};
    const says = async (coverage, english, chinese) => {
      await attach(coverage);
      for (const [language, line] of [["English", english], ["Simplified Chinese", chinese]]) {
        actualI18n.setLanguage(language);
        f.run("repaintAttachment()");
        assert.deepEqual(lines(), line ? [notes[language], line] : [notes[language]], JSON.stringify(coverage));
      }
    };
    const seven = [1, 2, 3, 100, 101, 119, 120];
    await says(record(120, seven, seven),
      "Read from 7 of 120 pages: 1–3, 100, 101, 119 and 120. Some of them only in part.",
      "读取了 120 页中的 7 页：第 1–3、100、101、119、120 页，其中有的只读了一部分。");
    await says(record(120, seven), "Read from 7 of 120 pages: 1–3, 100, 101, 119 and 120.",
      "读取了 120 页中的 7 页：第 1–3、100、101、119、120 页。");
    await says(record(4, [1, 2, 3, 4]), "All 4 pages were read.", "全部 4 页都已读取。");
    await says(record(4, [1, 2, 3, 4], [2]), "Read from 4 of 4 pages: 1–4. Some of them only in part.",
      "读取了 4 页中的 4 页：第 1–4 页，其中有的只读了一部分。");
    await says(record(1, [1]), "The paper's one page was read.", "论文只有 1 页，已读取。");
    await says(record(1, [1], [1]), "Only part of the paper's one page was read.", "论文只有 1 页，只读了一部分。");
    // The other pages are pictures, with no text to read.
    await says(record(12, [6]), "Read from 1 of 12 pages: 6.", "读取了 12 页中的 1 页：第 6 页。");
    await says(record(12, [6], [6]), "Read from 1 of 12 pages: 6, and only in part.",
      "读取了 12 页中的 1 页：第 6 页，只读了一部分。");

    for (const coverage of [undefined, null, {state: "not_recorded", total_pages: null, included_pages: [], truncated_pages: []},
      {...record(4, [1, 2, 3, 4]), state: "not_recorded"}, record(null, [1]), record(4.5, [1]), record(0, []), record(4, []),
      record(4, [3, 4, 5]), record(4, [0, 1]), record(4, [2, 1]), record(4, [1, 1]), record(4, ["1", "2"]), record(4, null),
      record(4, [1, 2], [3]), record(4, [1, 2], null)]) {
      await says(coverage, null, null);
    }
  },
  // Stopping an upload before it is sent (unverified email, or keys dialog closed without
  // saving) previously left the "Reading <file>…" row on screen with no remove button.
  async upload_stopped_before_send() {
    const paperA = {paper_id: "paper-A", title: "Paper A",
      commercialization_topic: "Suggested by paper A"};
    const attachA = async (f) => {
      const first = f.upload();
      f.respond(0, paperA); await first;
      assert.equal(f.run("attachedPaper?.paper_id"), "paper-A");
    };

    // 1. Unverified account, no paper attached.
    const unverifiedEmpty = fixture();
    unverifiedEmpty.run("accountMode = true; accountVerified = false");
    unverifiedEmpty.topic("Existing topic");
    unverifiedEmpty.get("#pdf-input").value = "C:\\fakepath\\paper.pdf";
    const emptyUpload = unverifiedEmpty.upload();
    unverifiedEmpty.respond(0, { verified: false }); await emptyUpload;
    assert.deepEqual(unverifiedEmpty.requests.map(({ url }) => url), ["/api/auth/me"],
      "Unverified upload asks whether that still holds, and sends no upload");
    assert.equal(unverifiedEmpty.run("attachedPaper"), null);
    assert.equal(unverifiedEmpty.get("#attachment").hidden, true);
    assert.equal(unverifiedEmpty.get("#attachment").children.length, 0);
    assert.equal(unverifiedEmpty.get("#attach-btn").dataset.active, "false");
    assert.equal(unverifiedEmpty.get("#pdf-input").value, "");
    assert.equal(unverifiedEmpty.get("#topic").value, "Existing topic");
    assert.equal(unverifiedEmpty.get("#toasts").children.at(-1).textContent, "msg_email_unverified");

    // 2. Unverified account with an already-attached paper restores it without re-suggesting topic.
    const unverifiedAttached = fixture();
    await attachA(unverifiedAttached);
    unverifiedAttached.topic("");
    unverifiedAttached.run("accountMode = true; accountVerified = false");
    unverifiedAttached.get("#pdf-input").value = "C:\\fakepath\\second.pdf";
    const attachedUpload = unverifiedAttached.upload();
    unverifiedAttached.respond(1, { verified: false }); await attachedUpload;
    assert.deepEqual(unverifiedAttached.requests.map(({ url }) => url), ["/api/papers", "/api/auth/me"],
      "No replacement upload request sent");
    assert.equal(unverifiedAttached.run("attachedPaper?.paper_id"), "paper-A");
    assert.equal(unverifiedAttached.get("#attachment").hidden, false);
    assert.equal(unverifiedAttached.get("#attachment").children[0].textContent, "Paper A");
    assert.equal(unverifiedAttached.get("#attachment").children.length, 4);
    assert.equal(unverifiedAttached.get("#attach-btn").dataset.active, "true");
    assert.equal(unverifiedAttached.get("#pdf-input").value, "");
    assert.equal(unverifiedAttached.get("#topic").value, "",
      "Restoring the attached paper must not repeat its topic suggestion");
    assert.equal(unverifiedAttached.get("#toasts").children.at(-1).textContent, "msg_email_unverified");

    // 3. Account needing keys, keys dialog closed without saving, no paper attached.
    const noKeysEmpty = fixture();
    noKeysEmpty.run("accountMode = true; accountVerified = true; accountKeysSaved = false; showGate = async () => {}");
    noKeysEmpty.topic("Typed topic");
    noKeysEmpty.get("#pdf-input").value = "C:\\fakepath\\paper.pdf";
    await noKeysEmpty.upload();
    assert.equal(noKeysEmpty.requests.length, 0, "Closed keys dialog sends no upload request");
    assert.equal(noKeysEmpty.run("attachedPaper"), null);
    assert.equal(noKeysEmpty.get("#attachment").hidden, true);
    assert.equal(noKeysEmpty.get("#attachment").children.length, 0);
    assert.equal(noKeysEmpty.get("#attach-btn").dataset.active, "false");
    assert.equal(noKeysEmpty.get("#pdf-input").value, "");
    assert.equal(noKeysEmpty.get("#topic").value, "Typed topic");
    assert.equal(noKeysEmpty.get("#toasts").children.at(-1).textContent, "msg_byok_required");

    // 4. Account needing keys with an attached paper, keys dialog closed without saving.
    const noKeysAttached = fixture();
    await attachA(noKeysAttached);
    noKeysAttached.topic("");
    noKeysAttached.run("accountMode = true; accountVerified = true; accountKeysSaved = false; showGate = async () => {}");
    noKeysAttached.get("#pdf-input").value = "C:\\fakepath\\second.pdf";
    await noKeysAttached.upload();
    assert.equal(noKeysAttached.requests.length, 1, "Closed keys dialog sends no replacement upload");
    assert.equal(noKeysAttached.run("attachedPaper?.paper_id"), "paper-A");
    assert.equal(noKeysAttached.get("#attachment").hidden, false);
    assert.equal(noKeysAttached.get("#attachment").children[0].textContent, "Paper A");
    assert.equal(noKeysAttached.get("#attachment").children.length, 4);
    assert.equal(noKeysAttached.get("#attach-btn").dataset.active, "true");
    assert.equal(noKeysAttached.get("#pdf-input").value, "");
    assert.equal(noKeysAttached.get("#topic").value, "",
      "Restoring the attached paper must not repeat its topic suggestion");
    assert.equal(noKeysAttached.get("#toasts").children.at(-1).textContent, "msg_byok_required");
  },
  // "Selected PDF text is sent to the configured model provider…" stood
  // under the composer of every visitor, PDF or not (2026-11-20). Choosing a
  // file starts its extraction at once, so the notice cannot wait for the
  // choice: it is the Paper button's own description, before the choice,
  // and the paragraph shows while a PDF is being read or is attached.
  async paper_privacy() {
    const f = fixture(); f.topic("A topic of my own");
    const notice = f.get("#paper-privacy");
    assert.equal(notice.hidden, true, "no PDF: no paragraph");
    const pending = f.upload();
    assert.equal(notice.hidden, false, "shown while the PDF is read and sent");
    f.respond(0, paper); await pending;
    assert.equal(notice.hidden, false, "and while it is attached");
    f.run("clearAttachment()");
    assert.equal(notice.hidden, true, "gone with the attachment");
    const failed = fixture(); failed.topic("Another topic");
    const upload = failed.upload(); failed.respond(0, { detail: "extraction failed" }, 422); await upload;
    assert.equal(failed.get("#paper-privacy").hidden, true, "a failed read leaves nothing attached");
  },
  // Attaching a paper uses one of the day's runs and starting uses another.
  // Only the second was said, so the first showed as a count gone down once
  // the paper had been read (#1284).
  async paper_run_note() {
    const [kind, language] = process.argv.slice(3);
    const said = {
      English: {
        many: "Attaching a paper uses 1 of today's runs, and starting uses another.",
        one: "1 run left today: reading a paper would use it, and the assessment could then not start today.",
      },
      "Simplified Chinese": {
        many: "上传论文会使用 1 次今日额度，开始评估再使用 1 次。",
        one: "今日只剩 1 次额度：读取论文会用掉这一次，今天就不能再开始评估了。",
      },
    }[language];
    const f = fixture(new Map(), { language });
    const note = f.get("#paper-run-note");
    const own = kind === "account_own_keys" || kind === "visitor_own_keys";
    if (own) api.setByok({ provider: "qwen", llmKey: "fixture-key", model: "qwen3.8-27b", search: "tavily", searchKey: "fixture-search" });
    else api.setAccessCode("fixture-code");
    f.run(`quotaEnabled = ${kind !== "uncapped"}; byokMode = ${own}; accountMode = ${kind === "account_own_keys"}`);
    const count = async (index, remaining) => {
      const read = f.run("refreshQuota()");
      assert.equal(f.requests[index].url, "/api/quota");
      if (remaining === null) f.respond(index, { detail: "Daily quota is temporarily unavailable." }, 503);
      else f.respond(index, { limit: 10, used: 10 - remaining, remaining, resets_at: "2026-12-01T00:00:00+00:00" });
      await read;
    };
    if (kind === "uncapped" || kind === "visitor_own_keys") {
      await f.run("refreshQuota()");
      f.topic("A topic of my own");
      assert.equal(f.requests.length, 0, "No allowance: none is asked for");
      assert.deepEqual([note.hidden, note.textContent], [true, ""], "and no run is spoken of");
      return;
    }
    await count(0, { one: 1, none: 0, unread: null }[kind] ?? 9);
    const expected = kind === "none" ? "" : kind === "one" ? said.one : said.many;
    assert.equal(note.textContent, expected);
    assert.equal(note.hidden, kind === "none", "Said before a file is chosen, unless no run is left");
    f.topic("A topic of my own");
    assert.deepEqual([note.hidden, note.textContent], [kind === "none", expected], "Typing a topic does not change it");
    if (kind !== "many") return;
    const pending = f.upload();
    assert.equal(note.hidden, true, "Not shown while a paper is read");
    f.respond(1, paper); await pending;
    assert.equal(f.requests[2].url, "/api/quota", "The count is read again after a paper");
    f.respond(2, { limit: 10, used: 9, remaining: 1, resets_at: "2026-12-01T00:00:00+00:00" });
    for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
    assert.equal(note.hidden, true, "nor while one is attached");
    assert.equal(note.textContent, said.one, "The button still says what replacing the paper would use");
    f.run("clearAttachment()");
    assert.deepEqual([note.hidden, note.textContent], [false, said.one], "Back once the paper is removed");
  },
  async unreadable_pdf() {
    const [code, language] = process.argv.slice(3);
    const f = fixture(new Map(), { language });
    const pending = f.upload();
    f.respond(0, { detail: "Generic server refusal." }, 422, code);
    await pending;
    assert.equal(f.requests.filter(({ url }) => url === "/api/papers").length, 1);
    assert.equal(f.run("attachedPaper"), null);
    const message = f.get("#toasts").children.at(-1).textContent;
    if (language === "English") {
      assert.match(message, /(?:did not|didn't) (?:use|count).*(?:today|day).*run/i);
      assert.match(message, code === "pdf_no_text"
        ? /no (?:readable )?text.*selectable text/i
        : /password.*remove (?:the )?password/i);
      assert.doesNotMatch(message, /(?:^|[.!?]\s+)(?:try again|retry)\b|(?:retry|re-?upload) (?:this|the same) file/i);
    } else {
      assert.match(message, /(?:没有|未)(?:占用|消耗|使用).*(?:今天|今日).*次数/);
      assert.match(message, code === "pdf_no_text"
        ? /没有.*(?:文字|文本).*(?:可选中|可选择)/
        : /密码.*(?:去掉|移除|解除|删除)密码/);
      assert.doesNotMatch(message, /(?:^|[。！？])(?:请)?(?:直接)?重试|重新上传(?:同一|这)份文件/);
    }
  },
  async upload_during_submit() {
    const f = fixture(); f.topic("Pending assessment");
    const sent = f.submit(); const competing = f.upload();
    assert.deepEqual(f.requests.map((r) => r.url), ["/api/runs"]);
    await competing;
    f.respond(0, { detail: "fixture rejection" }, 422); await sent;
  },
  async classified_errors() {
    for (const [status, code, message] of [
      [429, "concurrency_limit", "capacity"],
      [429, "rate_limited", "rate limit"],
      [415, "not_a_pdf", "That is not a PDF."],
      [422, "paper_extraction_failed", "This PDF could not be read. Try again or use another PDF."],
      [500, "paper_storage_failed", "Could not save the paper's summary. Try again later."],
      [503, "paid_accounting_unavailable", "The service is temporarily unavailable. No provider call was started; try again later."],
      [500, "worker_start_failed", "The analysis could not be started. Try again later."],
      [429, null, "legacy reason"],
      [429, "new_code", "legacy reason"],
      [500, "unknown_code", "legacy reason"],
    ]) {
      for (const kind of ["run", "pdf"]) {
        const f = fixture(); f.topic("Rejected operation");
        const pending = kind === "run" ? f.submit() : f.upload();
        f.respond(0, { detail: "legacy reason" }, status, code); await pending;
        assert.equal(f.get("#toasts").children.at(-1).textContent, message);
      }
    }
    // The quota line names the reset in the reader's clock; these refusals
    // used to name it in UTC, so one reader saw two times for one reset.
    // With no quota reading the toast still names the next 00:00 UTC, as
    // the reader's clock shows it. 13:30 is not midnight, so the reading's
    // own resets_at, not a fixed time, has to be what reaches the toast.
    const clock = (when) => new Date(when).toLocaleTimeString("en", { hour: "2-digit", minute: "2-digit" });
    const midnight = new Date(); midnight.setUTCHours(24, 0, 0, 0);
    const resetsAt = "2026-12-08T13:30:00Z";
    for (const [code, said] of [["daily_quota_exceeded", "daily quota resets at"],
      ["account_daily_quota_exceeded", "account allowance resets at"],
      ["trial_daily_exhausted", "free runs back after"]]) {
      for (const [reading, time] of [[null, clock(midnight)],
        [{ remaining: 0, limit: 3, resets_at: resetsAt }, clock(resetsAt)]]) {
        for (const kind of ["run", "pdf"]) {
          const f = fixture(); f.topic("Rejected operation");
          f.run(`lastQuota = ${JSON.stringify(reading)}`);
          const pending = kind === "run" ? f.submit() : f.upload();
          f.respond(0, { detail: "legacy reason" }, 429, code); await pending;
          assert.equal(f.get("#toasts").children.at(-1).textContent, `${said} ${time}`, `${code}, ${kind}`);
        }
      }
    }
    // The real strings, in both languages: no UTC is left in them, and each
    // names the time the quota line does.
    for (const [language, locale] of [["English", "en"], ["Simplified Chinese", "zh-CN"]]) {
      for (const code of ["daily_quota_exceeded", "account_daily_quota_exceeded", "trial_daily_exhausted"]) {
        const f = fixture(new Map(), { language }); f.topic("Rejected operation");
        f.run(`lastQuota = ${JSON.stringify({ remaining: 0, limit: 3, resets_at: resetsAt })}`);
        const pending = f.submit();
        f.respond(0, { detail: "legacy reason" }, 429, code); await pending;
        const toast = f.get("#toasts").children.at(-1).textContent;
        const time = new Date(resetsAt).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
        assert.ok(toast.includes(time) && !toast.includes("UTC") && !toast.includes("{time}"), `${language} ${code}: ${toast}`);
      }
    }
    const resumeErrors = {
      English: [
        ["run_still_running", "This assessment is still running. Wait for it to finish before trying again."],
        ["run_already_completed", "This assessment is already complete. Open the finished report instead."],
        ["run_progress_unusable", "This run's saved progress cannot be reused. Start a new assessment of the same topic."],
        ["run_not_found", "This run could not be found."],
        ["run_authorization_unavailable", "This run's authorization could not be checked just now. Try again later."],
      ],
      "Simplified Chinese": [
        ["run_still_running", "本次评估仍在进行，请等待运行结束后再试。"],
        ["run_already_completed", "本次评估已经完成，请打开已完成的报告。"],
        ["run_progress_unusable", "无法复用本次运行已保存的进度。请对同一课题开始新的评估。"],
        ["run_not_found", "找不到本次运行。"],
        ["run_authorization_unavailable", "暂时无法确认本次运行的操作权限，请稍后重试。"],
      ],
    };
    for (const [language, errors] of Object.entries(resumeErrors)) {
      for (const [code, message] of [...errors, ["unknown_resume_code", "server resume reason"]]) {
        const f = fixture(new Map(), { language });
        const pending = paintResume(f).listeners.click();
        const status = code === "run_not_found" ? 404 : code === "run_authorization_unavailable" ? 503 : 409;
        f.respond(0, { detail: "server resume reason" }, status, code);
        await pending;
        assert.equal(f.get("#toasts").children.at(-1).textContent, message, `${language} ${code}`);
      }
    }
    actualI18n.setLanguage("English");
  },
  async run_option_validation() {
    const message = (field) => `Value error, ${field} must be one of: `
      + "English, Chinese, Simplified Chinese, Traditional Chinese, Japanese, Korean, German, French, "
      + "Spanish, Italian, Portuguese, Russian, Arabic, Hindi; leave it empty, null or "
      + "'Auto (detect from topic)' to detect it automatically.";
    for (const field of ["language", "weight_profile"]) {
      const f = fixture(); f.topic("Rejected option");
      const pending = f.submit();
      assert.equal(f.requests.length, 1);
      f.respond(0, { detail: [{ type: "value_error", loc: ["body", field], msg: message(field) }] }, 422);
      await pending;
      const toast = f.get("#toasts").children.at(-1).textContent;
      assert.equal(toast, `${field}: ${field} must be one of: `
        + "English, Chinese, Simplified Chinese, Traditional Chinese, Japanese, Korean, German, French, "
        + "Spanish, Italian, Portuguese, Russian, Arabic, Hindi; leave it empty, null or "
        + "'Auto (detect from topic)' to detect it automatically.", field);
      assert.equal(toast.includes("[object Object]"), false);
      assert.equal(toast.includes("Value error"), false);
      assert.equal(f.get("#run-btn").disabled, false, "A refused option keeps the composer usable");
    }
  },
  async account_keys() {
    // A signed-in account saving keys: the providers are asked first, their
    // refusal is advice and never a dead end, and no answer never blocks.
    const outcome = process.argv[3];
    // A browser whose storage works, as an account's does: the form's
    // "Remember" box starts ticked, and the default stand-in above cannot be
    // written to, which is the refused-write case (remembered_keys, refused).
    const browser = (map = new Map()) => ({ getItem: (key) => map.get(key) ?? null,
      setItem: (key, value) => { map.set(key, String(value)); }, removeItem: (key) => { map.delete(key); } });
    globalThis.localStorage = browser(); globalThis.sessionStorage = browser();
    const f = fixture();
    f.run(`accountMode = true; accountEmail = 'a@example.com';
      authConfig = { enabled: true, key_check: ${outcome !== 'off'} }`);
    const gate = f.run('showGate(null, { keysOnly: true })');
    // This scenario is about the check. With the box unticked the keys land
    // in the tab, where it can see whether and when they were accepted; the
    // check followed by saving to the account is saved_keys, checked.
    f.get('#byok-save').checked = false;
    const fill = (llmKey) => {
      f.get('#byok-provider').value = 'qwen'; f.get('#byok-model').value = 'qwen3.8-27b';
      f.get('#byok-llm-key').value = llmKey;
      f.get('#byok-search').value = 'tavily'; f.get('#byok-search-key').value = 'fixture-search';
    };
    const send = () => f.get('#byok-form').onsubmit({preventDefault(){}});
    fill('fixture-A');
    const first = send();
    if (outcome === 'off') {
      await first; await gate;
      assert.equal(f.requests.length, 0, 'A deployment without the check is asked nothing');
      assert.equal(api.getByok()?.llmKey, 'fixture-A');
      assert.equal(f.get('#toasts').children.length, 0);
      return;
    }
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].url, '/api/keys/check');
    const sent = JSON.parse(f.requests[0].options.body);
    assert.deepEqual(sent, {llm_provider:'qwen', llm_api_key:'fixture-A', llm_model:'qwen3.8-27b', tavily_api_key:'fixture-search'});
    assert.equal(api.getByok(), null, 'Nothing is saved while the providers are being asked');
    assert.equal(f.get('#byok-submit').disabled, true);
    assert.equal(f.get('#byok-submit').textContent, 'byok_checking');
    await send();
    assert.equal(f.requests.length, 1, 'A second submit while checking asks nobody again');
    if (outcome === 'accepted') {
      f.respond(0, {checked:true, llm:'accepted', model:'listed', search:'accepted'}); await first; await gate;
      assert.equal(api.getByok()?.llmKey, 'fixture-A');
      assert.equal(f.get('#toasts').children.length, 0);
      assert.equal(f.get('#byok-error').hidden, true);
    } else if (outcome === 'unreachable' || outcome === 'unverified') {
      if (outcome === 'unreachable') f.respond(0, {detail:'fixture'}, 500);
      else f.respond(0, {checked:true, llm:'unverified', model:'unknown', search:'accepted'});
      await first; await gate;
      assert.equal(api.getByok()?.llmKey, 'fixture-A', 'A check without an answer does not block saving');
      assert.equal(f.get('#toasts').children.at(-1).textContent, 'byok_unverified');
    } else if (outcome === 'left') {
      // The person closed the form while the providers were being asked.
      f.get('#byok-skip').onclick(); await gate;
      f.respond(0, {checked:true, llm:'accepted', model:'listed', search:'accepted'}); await first;
      assert.equal(api.getByok(), null, 'A late answer cannot save keys into a gate that has closed');
    } else {
      const verdict = outcome === 'model'
        ? {checked:true, llm:'accepted', model:'not_listed', search:'accepted'}
        : {checked:true, llm:'rejected', model:'unknown', search:'rejected'};
      f.respond(0, verdict); await first;
      assert.equal(api.getByok(), null, 'Keys a provider objected to are not saved by the first submit');
      assert.equal(f.get('#byok-error').hidden, false);
      const said = f.get('#byok-error').textContent;
      if (outcome === 'model') assert.equal(said, 'byok_model_not_listed\nbyok_problem_next');
      else assert.equal(said, 'byok_rejected_llm\nbyok_rejected_search\nbyok_problem_next');
      assert.ok(!said.includes('fixture-A'), 'The message never repeats a key');
      assert.equal(f.get('#byok-submit').textContent, 'byok_save_anyway');
      assert.equal(f.get('#byok-submit').disabled, false);
      // An edit withdraws "save anyway": different keys are asked about again.
      fill('fixture-B'); f.get('#byok-form').oninput();
      assert.equal(f.get('#byok-error').hidden, true);
      assert.equal(f.get('#byok-submit').textContent, 'byok_save');
      const second = send();
      assert.equal(f.requests.length, 2);
      assert.equal(JSON.parse(f.requests[1].options.body).llm_api_key, 'fixture-B');
      f.respond(1, verdict); await second;
      assert.equal(api.getByok(), null);
      // The same keys again are the person's decision: saved with no request.
      await send(); await gate;
      assert.equal(f.requests.length, 2);
      assert.equal(api.getByok()?.llmKey, 'fixture-B');
    }
  },
  async key_form_dialog() {
    // The key form as a dialog: what marks it, what Escape does, and where
    // focus goes when it closes. In a browser: e2e/keyboard_smoke.py.
    const f = fixture(new Map(), { clock: true });
    const gate = f.get('#gate');
    const turn = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve)); };
    const marks = () => ['role', 'aria-modal', 'aria-labelledby'].map((name) => gate.getAttribute(name));
    const DIALOG = ['dialog', 'true', 'byok-title'], NONE = [null, null, null];
    const press = (fields = {}) => {
      const event = { key: 'Escape', target: {}, preventDefault() {}, stopImmediatePropagation() {}, ...fields };
      for (const handler of f.documentEvents.keydown) handler(event);
    };
    const summary = { saved: true, llm_provider: 'qwen', llm_model: 'qwen3.8-27b', llm_key_hint: '…re-A',
      search: 'tavily', search_key_hint: '…arch', saved_at: '2026-11-15T10:00:00Z' };
    gate.hidden = true;
    press();
    assert.deepEqual(marks(), NONE);

    // The gate's other forms are not marked, and Escape is not theirs.
    f.run('authConfig = { enabled: true, access_codes: true }');
    f.run('showGate()');
    assert.equal(gate.hidden, false);
    assert.deepEqual(marks(), NONE, 'The sign-in form is not this dialog');
    press();
    assert.equal(gate.hidden, false);
    // A visitor's key form is one, with no "Add keys later" for Escape to press.
    f.run('authConfig = { enabled: false, access_codes: true }');
    f.run('showGate()');
    f.get('#gate-to-byok').onclick();
    assert.deepEqual(marks(), DIALOG);
    assert.equal(f.get('#byok-skip').hidden, true);
    press();
    assert.equal(gate.hidden, false);
    f.get('#byok-to-gate').onclick();
    assert.deepEqual(marks(), NONE, 'Back at the code form');
    gate.hidden = true;

    // An account's, opened from the account menu.
    f.run(`applyAccountMode({ email: 'a@example.com', keys_saved: false }); accountVerified = true;
      authConfig = { enabled: true, key_check: true }`);
    const item = f.get('#account-keys'), button = f.get('#account-menu-button');
    item.parentNode = f.get('#account-menu');
    const openForm = () => { item.listeners.click({ type: 'click', currentTarget: item }); return turn(); };
    // A browser takes focus from what the closed form hides.
    const closed = async () => {
      assert.equal(gate.hidden, true);
      assert.deepEqual(marks(), NONE, 'Closed');
      f.document.activeElement = f.document.body;
      await turn(); await f.advance(0);
      return f.document.activeElement;
    };
    await openForm();
    assert.deepEqual(marks(), DIALOG);
    for (const other of [{ key: 'Enter' }, { isComposing: true }, { keyCode: 229 }]) press(other);
    assert.equal(gate.hidden, false, 'Another key, or an Escape that belongs to an input method');
    press();
    assert.equal(await closed(), button, 'The menu has closed over its item: focus is on its button');

    // While keys are checked, and then saved, Escape does nothing.
    await openForm();
    for (const [id, value] of [['provider', 'qwen'], ['model', 'qwen3.8-27b'], ['llm-key', 'fixture-A'],
      ['search', 'tavily'], ['search-key', 'fixture-search']]) f.get(`#byok-${id}`).value = value;
    f.get('#byok-save').checked = true;
    const sending = f.get('#byok-form').onsubmit({ preventDefault() {} });
    await turn();
    assert.equal(f.requests.at(-1).url, '/api/keys/check');
    press();
    assert.equal(gate.hidden, false, 'A check is running');
    f.respond(f.requests.length - 1, { checked: true, llm: 'accepted', model: 'listed', search: 'accepted' });
    await turn();
    assert.equal(f.requests.at(-1).options.method, 'PUT');
    press();
    assert.equal(gate.hidden, false, 'A save is running');
    assert.deepEqual(marks(), DIALOG);
    f.respond(f.requests.length - 1, summary);
    await sending;
    assert.equal(await closed(), button, 'A save that closes the form gives focus back too');

    // With saved keys: the check and the change of model hold it as well.
    await openForm();
    f.respond(f.requests.length - 1, summary); await turn();
    assert.equal(f.get('#byok-submit').hidden, true, 'Nothing to save while the fields are folded away');
    f.get('#byok-saved-model').value = 'qwen3.8-max';
    const changing = f.get('#byok-saved-model-save').onclick();
    await turn(); press();
    assert.equal(gate.hidden, false, 'The model is being saved');
    f.respond(f.requests.length - 1, { ...summary, llm_model: 'qwen3.8-max' }); await turn();
    assert.equal(f.requests.at(-1).url, '/api/auth/keys/check');
    press();
    assert.equal(gate.hidden, false, 'The saved keys are being checked');
    f.respond(f.requests.length - 1, { checked: true, llm: 'accepted', model: 'listed', search: 'accepted' });
    await changing;
    press();
    assert.equal(await closed(), button);

    // Opened by itself: to the page's content, unless the page has put focus somewhere.
    f.run('accountKeysSaved = false; showGate(null, { keysOnly: true })');
    press();
    assert.equal(await closed(), f.get('#main'));
    f.run('showGate(null, { keysOnly: true })');
    press();
    f.get('#topic').focus();
    await f.advance(0);
    assert.equal(f.document.activeElement, f.get('#topic'));

    // Opened by a run that needs keys: to what was pressed, though the composer was locked meanwhile.
    f.get('#run-btn').focus();
    f.topic('A topic to assess');
    const refused = f.submit();
    await turn();
    assert.deepEqual(marks(), DIALOG);
    press(); await refused;
    assert.equal(await closed(), f.get('#run-btn'));

    // The account's settings use the same layer and are not the key form.
    await openForm();
    f.run('showAccountSettings()');
    assert.deepEqual(marks(), NONE);
  },
  async saved_keys() {
    // An account's keys are saved with the account: sent once, kept on the
    // server sealed (tests/test_account_keys.py), and not kept in the
    // browser. This is the page's side of that.
    const kind = process.argv[3];
    const local = new Map(), session = new Map();
    const storage = (map) => ({ getItem: (key) => map.get(key) ?? null,
      setItem: (key, value) => { map.set(key, String(value)); }, removeItem: (key) => { map.delete(key); } });
    globalThis.localStorage = storage(local); globalThis.sessionStorage = storage(session);
    const LEFTOVER = 'byok-remembered-v1', DECLINED = 'byok-remember-off';
    const keys = { provider: 'qwen', llmKey: 'fixture-A', search: 'tavily', searchKey: 'fixture-search', model: 'qwen3.8-27b' };
    const sent = { llm_provider: 'qwen', llm_api_key: 'fixture-A', llm_model: 'qwen3.8-27b', tavily_api_key: 'fixture-search' };
    const summary = { saved: true, llm_provider: 'qwen', llm_model: 'qwen3.8-27b', llm_key_hint: '…re-A',
      search: 'tavily', search_key_hint: '…arch', saved_at: '2026-11-15T10:00:00Z' };
    if (kind === 'leftover' || kind === 'sign_out') local.set(LEFTOVER, JSON.stringify({ owner: 'a@example.com', creds: keys }));
    const f = fixture();
    const account = (saved = false) => f.run(`applyAccountMode({ email: 'a@example.com', keys_saved: ${saved} });
      authConfig = { enabled: true, key_check: false }`);
    const fill = () => {
      f.get('#byok-provider').value = keys.provider; f.get('#byok-model').value = keys.model;
      f.get('#byok-llm-key').value = keys.llmKey;
      f.get('#byok-search').value = keys.search; f.get('#byok-search-key').value = keys.searchKey;
    };
    const send = () => f.get('#byok-form').onsubmit({preventDefault(){}});
    const turn = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve)); };
    const answered = (index, status = 204) => f.requests[index].resolve(new Response(null, { status }));
    const nowhere = () => {
      for (const map of [local, session]) for (const value of map.values()) {
        assert.ok(!value.includes('fixture-A') && !value.includes('fixture-search'), 'No key is left in the browser');
      }
    };
    const box = f.get('#byok-save'), row = f.get('#byok-save-row'), shown = f.get('#byok-saved');
    const started = async () => {
      // An assessment started now: what the request carries.
      f.topic('A topic to assess');
      const before = f.requests.length;
      const pending = f.submit();
      await turn();
      return { request: f.requests[before], before, pending };
    };

    if (kind === 'saved') {
      account();
      const gate = f.run('showGate(null, { keysOnly: true })');
      assert.equal(row.hidden, false, 'An account is offered the choice');
      assert.equal(box.checked, true, '...and saving to the account is the default');
      assert.equal(shown.hidden, true, 'Nothing is saved yet, so nothing is listed');
      fill();
      const saving = send();
      await turn();
      assert.equal(f.requests.length, 1);
      assert.equal(f.requests[0].url, '/api/auth/keys');
      assert.equal(f.requests[0].options.method, 'PUT');
      assert.deepEqual(JSON.parse(f.requests[0].options.body), sent);
      assert.equal(f.run('accountKeysSaved'), false, 'Not saved until the server says so');
      f.respond(0, summary); await saving; await gate;
      assert.equal(f.run('accountKeysSaved'), true);
      assert.equal(api.getByok(), null, 'The browser keeps no key');
      nowhere();
      assert.equal(f.get('#toasts').children.length, 0);
      assert.equal(f.get('#byok-llm-key').value, '', 'The typed keys do not stay in the form');
      assert.equal(f.get('#byok-search-key').value, '');
      // From then on nothing asks for keys, and a run carries none: the server uses the saved ones.
      const { request } = await started();
      assert.equal(request.url, '/api/runs');
      const body = JSON.parse(request.options.body);
      for (const field of ['llm_provider', 'llm_api_key', 'llm_model', 'tavily_api_key', 'serper_api_key']) {
        assert.ok(!(field in body), `${field} is not sent`);
      }
      assert.equal(f.get('#gate').hidden, true, 'No key form in front of the run');
    } else if (kind === 'checked') {
      // Where the deployment checks keys: the providers are asked first, and
      // only then are the keys sent to be saved. A refusal saves nothing.
      account();
      f.run('authConfig = { enabled: true, key_check: true }');
      const gate = f.run('showGate(null, { keysOnly: true })');
      fill();
      const first = send(); await turn();
      assert.deepEqual(f.requests.map((request) => request.url), ['/api/keys/check'], 'Asked about before anything is saved');
      f.respond(0, { checked: true, llm: 'rejected', model: 'unknown', search: 'accepted' }); await first; await turn();
      assert.equal(f.requests.length, 1, 'Keys a provider refused are not saved by that submit');
      assert.equal(f.get('#byok-error').hidden, false);
      assert.equal(f.run('accountKeysSaved'), false);
      // Pressing again is the person's decision: saved with no second question.
      const second = send(); await turn();
      assert.deepEqual(f.requests.map((request) => request.url), ['/api/keys/check', '/api/auth/keys']);
      assert.equal(f.requests[1].options.method, 'PUT');
      f.respond(1, summary); await second; await gate;
      assert.equal(f.run('accountKeysSaved'), true);
      assert.equal(api.getByok(), null);
      nowhere();
    } else if (kind === 'signed_in') {
      // Signing in on any device: the account says whether it has keys.
      account(true);
      assert.equal(f.run('accountHasKeys()'), true);
      const { request } = await started();
      assert.equal(request.url, '/api/runs', 'Straight to the run: no key form');
      assert.ok(!('llm_api_key' in JSON.parse(request.options.body)));
      f.run(`applyAccountMode({ email: 'b@example.com', keys_saved: false })`);
      assert.equal(f.run('accountHasKeys()'), false, 'Another account signing in here has what its own answer says');
      f.run(`applyAccountMode({ email: 'c@example.com' })`);
      assert.equal(f.run('accountHasKeys()'), false, 'An answer that does not say is not a yes');
    } else if (kind === 'tab_only') {
      account();
      const gate = f.run('showGate(null, { keysOnly: true })');
      box.checked = false; fill(); await send(); await gate;
      assert.equal(f.requests.length, 0, 'Nothing is sent to be saved');
      assert.deepEqual(api.getByok(), keys, 'The keys stay in this tab');
      assert.equal(f.run('accountKeysSaved'), false);
      assert.equal(local.get(DECLINED), '1', 'This device declined');
      const { request } = await started();
      assert.equal(JSON.parse(request.options.body).llm_api_key, 'fixture-A', '...and travel with each request, as before');
      // The form opened again shows the choice made, not the default.
      box.checked = true;
      const again = f.run('showGate(null, { keysOnly: true })');
      assert.equal(box.checked, false);
      // Changing one's mind: ticked and saved, the keys leave the tab for the account.
      box.checked = true; fill();
      const saving = send(); await turn();
      assert.equal(f.requests.at(-1).options.method, 'PUT');
      assert.deepEqual(api.getByok(), keys, 'Still the tab-only keys until the server has saved them');
      f.respond(f.requests.length - 1, summary); await saving; await again;
      assert.equal(api.getByok(), null, 'The tab no longer holds what the account now does');
      assert.equal(f.run('accountKeysSaved'), true);
      assert.equal(local.has(DECLINED), false);
      nowhere();
    } else if (kind === 'declined_here') {
      local.set(DECLINED, '1');
      account();
      const gate = f.run('showGate(null, { keysOnly: true })');
      assert.equal(box.checked, false, 'A device that declined stays declined for an account with nothing saved');
      box.checked = true; fill();
      const saving = send(); await turn();
      f.respond(0, summary); await saving; await gate;
      assert.equal(local.has(DECLINED), false, 'Ticking the box again undoes it');
      // An account that does have keys saved is shown the tick whatever the device said.
      local.set(DECLINED, '1');
      const again = f.run('showGate(null, { keysOnly: true })');
      assert.equal(box.checked, true);
      f.get('#byok-skip').onclick(); await again;
    } else if (kind === 'listed' || kind === 'removed' || kind === 'replaced_untick') {
      account(true);
      const gate = f.run('showGate(null, { keysOnly: true })');
      assert.equal(box.checked, true);
      await turn();
      assert.equal(f.requests[0].url, '/api/auth/keys');
      assert.equal(f.requests[0].options?.method ?? 'GET', 'GET');
      assert.equal(shown.hidden, true, 'Nothing is listed before the server has answered');
      f.respond(0, summary); await turn();
      assert.equal(shown.hidden, false);
      const said = f.get('#byok-saved-text').textContent;
      assert.equal(said, 'byok_saved_summary', 'The stand-in strings have no placeholders to fill');
      assert.equal(f.get('#byok-llm-key').value, '', 'No key comes back into the fields');
      if (kind === 'listed') {
        // The account's own words for it: provider, model, and the ends of the keys.
        translations.byok_saved_summary = '{date} / {provider} / {model} / {llm} / {search} / {searchKey}';
        const again = f.run('showGate(null, { keysOnly: true })');
        await turn(); f.respond(1, summary); await turn();
        // Each hint is kept in one piece: a word joiner follows its ellipsis.
        assert.equal(f.get('#byok-saved-text').textContent, '15 Nov 2026 / qwen / qwen3.8-27b / …\u2060re-A / tavily / …\u2060arch',
          'When they were saved, which provider and model, and the ends of the keys');
        assert.equal(f.get('#byok-tab').hidden, true, 'Nothing is in this tab: the account saved its keys');
        // A server that now says nothing is saved (removed on another device): the page believes it.
        const third = f.run('showGate(null, { keysOnly: true })');
        await turn(); f.respond(2, { saved: false }); await turn();
        assert.equal(shown.hidden, true);
        assert.equal(f.run('accountKeysSaved'), false);
        // Each opening replaced the form's handlers: only the last one is there to be closed.
        f.get('#byok-skip').onclick(); await third;
      } else if (kind === 'removed') {
        const removing = f.get('#byok-saved-remove').onclick();
        await turn();
        assert.equal(f.requests[1].url, '/api/auth/keys');
        assert.equal(f.requests[1].options.method, 'DELETE');
        assert.equal(f.run('accountKeysSaved'), true, 'Still saved until the server has removed them');
        answered(1); await removing;
        assert.equal(f.run('accountKeysSaved'), false);
        assert.equal(shown.hidden, true);
        assert.equal(f.get('#toasts').children.at(-1).textContent, 'byok_saved_removed');
        // A removal the server did not make is said, and nothing is claimed.
        f.run('accountKeysSaved = true');
        const failing = f.get('#byok-saved-remove').onclick();
        await turn(); f.respond(2, { detail: 'fixture' }, 500); await failing;
        assert.equal(f.run('accountKeysSaved'), true);
        assert.equal(f.get('#toasts').children.at(-1).textContent, 'byok_saved_remove_failed');
        f.get('#byok-skip').onclick(); await gate;
      } else {
        // New keys entered with the box unticked: this tab only, and the saved set goes.
        box.checked = false; fill(); await send(); await gate;
        assert.deepEqual(api.getByok(), keys);
        assert.equal(f.run('accountKeysSaved'), false);
        await turn();
        assert.equal(f.requests[1].url, '/api/auth/keys');
        assert.equal(f.requests[1].options.method, 'DELETE', 'Keys saved earlier do not stay in use behind "do not save"');
        answered(1); await turn();
        assert.equal(f.get('#toasts').children.length, 0);
      }
    } else if (kind === 'needed_gate') {
      // The form that opens by itself after sign-in, not the one the
      // composer's button opens: keys saved there left the composer saying
      // keys were needed, with the day's allowance dimmed, until a reload.
      const need = () => !f.get('#keys-needed').hidden;
      const marks = {};
      f.get('#quota').classList = { toggle: (name, on) => { marks[name] = on; } };
      account();
      assert.equal(need(), true);
      const gate = f.run('showGate(null, { keysOnly: true })');
      fill();
      const saving = send(); await turn();
      f.respond(0, summary); await saving; await gate;
      assert.equal(need(), false, 'Saved with the account: nothing is needed');
      assert.equal(marks['composer__quota--muted'], false);
      // Kept in the tab instead: keys all the same.
      f.run('accountKeysSaved = false');
      account();
      assert.equal(need(), true);
      const again = f.run('showGate(null, { keysOnly: true })');
      fill(); box.checked = false;
      await send(); await again;
      assert.equal(api.getByok()?.llmKey, 'fixture-A');
      assert.equal(need(), false, 'In the tab: nothing is needed');
    } else if (kind === 'dismiss') {
      // The form's way out says what leaving means. An account whose keys
      // are saved was offered "Add keys later".
      const skip = f.get('#byok-skip');
      const says = () => [skip.textContent, skip.dataset.i18n];
      account(true);
      const gate = f.run('showGate(null, { keysOnly: true })');
      await turn(); f.respond(0, summary); await turn();
      assert.deepEqual(says(), ['byok_close', 'byok_close'], 'Keys are saved: there is nothing to add later');
      assert.equal(skip.hidden, false);
      // Removed: from then on the keys are for later.
      const removing = f.get('#byok-saved-remove').onclick();
      await turn(); answered(1); await removing;
      assert.deepEqual(says(), ['byok_skip', 'byok_skip'], 'The key the language switch reads changes with the word');
      skip.onclick(); await gate;
      // Keys in the tab are keys too; cleared, they are not.
      api.setByok(keys);
      account();
      const again = f.run('showGate(null, { keysOnly: true })');
      await turn();
      assert.deepEqual(says(), ['byok_close', 'byok_close']);
      f.get('#byok-tab-clear').onclick();
      assert.deepEqual(says(), ['byok_skip', 'byok_skip']);
      skip.onclick(); await again;
      // An account with nothing, opening the form: as it always read.
      account();
      const empty = f.run('showGate(null, { keysOnly: true })');
      await turn();
      assert.deepEqual(says(), ['byok_skip', 'byok_skip']);
      skip.onclick(); await empty;
    } else if (kind.startsWith('model_')) {
      // The saved keys' model, changed on its own: the keys are not typed
      // again, and the page has none to send.
      account(true);
      if (kind === 'model_checked') f.run('authConfig = { enabled: true, key_check: true }');
      // byok_fields.js listens for typing in this field and says when a name
      // is another kind of model's; a saved name reaches it as an input event.
      const announced = [];
      f.run('globalThis.Event = function Event(type, init) { this.type = type; this.bubbles = init?.bubbles === true; }');
      f.get('#byok-saved-model').dispatchEvent = (event) => { announced.push([event.type, event.bubbles, f.get('#byok-saved-model').value]); };
      const gate = f.run('showGate(null, { keysOnly: true })');
      await turn(); f.respond(0, summary); await turn();
      const field = f.get('#byok-saved-model'), save = f.get('#byok-saved-model-save'), line = f.get('#byok-saved-check');
      assert.deepEqual(announced, [['input', true, 'qwen3.8-27b']], 'The saved name is announced once, after the field holds it');
      const type = (value) => { field.value = value; field.oninput(); };
      assert.equal(field.value, 'qwen3.8-27b', 'The field starts with the model that is saved');
      assert.equal(field.dataset.provider, 'qwen', 'The suggestions are the saved provider\'s');
      assert.equal(save.disabled, true, 'Nothing to save until it differs');
      assert.equal(f.get('#byok-llm-key').value, '', 'No key field is filled');
      type('  '); assert.equal(save.disabled, true, 'An empty name is not a model');
      type(' qwen3.8-27b '); assert.equal(save.disabled, true, 'The same name, with spaces, is no change');
      await save.onclick();
      assert.equal(f.requests.length, 1, 'Pressed all the same, it asks for nothing');
      type(' qwen3.8-max ');
      assert.equal(save.disabled, false);
      line.hidden = false; line.textContent = 'what the last check said';
      let prevented = 0;
      const pressing = kind === 'model_enter'
        ? (field.onkeydown({ key: 'a', preventDefault() { prevented += 1; } }),
           field.onkeydown({ key: 'Enter', preventDefault() { prevented += 1; } }))
        : save.onclick();
      if (kind === 'model_enter') assert.equal(prevented, 1, 'Enter must not submit the form for new keys; other keys are typing');
      await turn();
      const sent = f.requests[1];
      assert.equal(sent.url, '/api/auth/keys');
      assert.equal(sent.options.method, 'PATCH');
      assert.deepEqual(JSON.parse(sent.options.body), { llm_model: 'qwen3.8-max' }, 'The model alone, trimmed: no key, no provider');
      assert.equal(save.disabled, true, 'Not twice while it is being changed');
      assert.equal(line.hidden, true, 'What a check said was about the model before');
      await save.onclick();
      assert.equal(f.requests.length, 2);
      const changed = { ...summary, llm_model: 'qwen3.8-max', saved_at: '2026-11-16T09:00:00Z' };
      translations.byok_saved_summary = '{date} / {provider} / {model}';
      translations.byok_saved_model_changed = 'changed to {model}';
      const toasts = () => f.get('#toasts').children.map((node) => node.textContent);
      if (kind === 'model_ok' || kind === 'model_enter') {
        f.respond(1, changed); await pressing; await turn();
        assert.equal(f.get('#byok-saved-text').textContent, '16 Nov 2026 / qwen / qwen3.8-max');
        assert.equal(field.value, 'qwen3.8-max', 'The field holds what is saved now');
        assert.deepEqual(announced.at(-1), ['input', true, 'qwen3.8-max'], 'And the note is told of the new name');
        assert.equal(save.disabled, true, 'Saved: nothing left to save');
        assert.deepEqual(toasts(), ['changed to qwen3.8-max']);
        assert.equal(f.requests.length, 2, 'A deployment that checks no keys asks nobody about the new model');
        assert.equal(line.hidden, true);
        assert.equal(f.run('accountKeysSaved'), true);
        // And back again: the saved name is what a change is measured against.
        type('qwen3.8-27b');
        assert.equal(save.disabled, false);
      } else if (kind === 'model_checked') {
        f.respond(1, changed); await turn();
        assert.equal(f.requests[2].url, '/api/auth/keys/check', 'Where keys are checked, the provider is asked about the set as it now is');
        assert.equal(f.requests[2].options.method, 'POST');
        translations.byok_saved_check_problem = '{time}:';
        f.respond(2, { checked: true, llm: 'accepted', model: 'not_listed', search: 'accepted' }); await pressing;
        assert.equal(line.hidden, false);
        assert.match(line.textContent, /^\d\d:\d\d:\nbyok_model_not_listed\nbyok_saved_check_next$/);
        assert.deepEqual(toasts(), ['changed to qwen3.8-max'], 'Changed all the same: the check advises');
        assert.equal(field.value, 'qwen3.8-max');
      } else if (kind === 'model_invalid') {
        f.respond(1, { detail: [{ loc: ['body', 'llm_model'], msg: 'x', type: 'value_error' }] }, 422); await pressing;
        assert.deepEqual([line.hidden, line.textContent], [false, 'byok_saved_model_invalid']);
        assert.equal(field.value, ' qwen3.8-max ', 'What was typed stays, to be corrected');
        assert.equal(save.disabled, false);
        assert.equal(f.get('#byok-saved-text').textContent.includes('qwen3.8-max'), false, 'Nothing is shown as saved that was not');
        assert.deepEqual(toasts(), []);
      } else if (kind === 'model_empty') {
        // A reply that does not say the set is saved is not a change to announce.
        f.respond(1, { saved: false }); await pressing;
        assert.deepEqual([line.hidden, line.textContent], [false, 'byok_saved_model_failed']);
        assert.deepEqual(toasts(), []);
        assert.equal(f.get('#byok-saved-text').textContent.includes('qwen3.8-max'), false);
        assert.equal(save.disabled, false);
      } else if (kind === 'model_failed') {
        f.respond(1, { detail: 'fixture' }, 500); await pressing;
        assert.deepEqual([line.hidden, line.textContent], [false, 'byok_saved_model_failed']);
        assert.equal(save.disabled, false, 'It can be tried again');
        assert.deepEqual(toasts(), []);
      } else if (kind === 'model_unreachable') {
        f.requests[1].reject(new TypeError('Failed to fetch')); await pressing;
        assert.deepEqual([line.hidden, line.textContent], [false, 'msg_network']);
        assert.equal(save.disabled, false);
      } else if (kind === 'model_gone') {
        // Removed on another device since the form opened.
        f.respond(1, { detail: 'No keys are saved with this account.' }, 409, 'no_saved_keys'); await pressing;
        assert.equal(f.get('#byok-saved').hidden, true);
        assert.equal(f.run('accountKeysSaved'), false);
        assert.equal(f.get('#keys-needed').hidden, false, 'The composer says keys are needed');
        assert.deepEqual(toasts(), []);
      } else {
        assert.equal(kind, 'model_conflict');
        // Replaced on another device while this was changing: what is there now is shown, and said.
        f.respond(1, { detail: 'replaced' }, 409, 'keys_changed'); await turn();
        assert.equal(f.requests[2].url, '/api/auth/keys');
        assert.equal(f.requests[2].options?.method ?? 'GET', 'GET', 'It reads what is saved now');
        f.respond(2, { ...summary, llm_provider: 'deepseek', llm_model: 'deepseek-chat' }); await pressing;
        assert.equal(f.get('#byok-saved-text').textContent, '15 Nov 2026 / deepseek / deepseek-chat');
        assert.equal(field.value, 'deepseek-chat');
        assert.deepEqual([line.hidden, line.textContent], [false, 'byok_saved_model_conflict']);
        assert.deepEqual(toasts(), []);
      }
      f.get('#byok-skip').onclick(); await gate;
    } else if (kind.startsWith('check_')) {
      // "Check these keys": the page has only the ends of the saved keys, so
      // the server asks the providers and the page says what they said, and when.
      account(true);
      const gate = f.run('showGate(null, { keysOnly: true })');
      await turn(); f.respond(0, summary); await turn();
      const line = f.get('#byok-saved-check'), button = f.get('#byok-saved-check-now');
      assert.equal(line.hidden, true, 'Nothing is claimed before anyone was asked');
      translations.byok_saved_check_ok = '{time} | {provider} | {service}';
      translations.byok_saved_check_problem = '{time}:';
      const asking = button.onclick();
      await turn();
      assert.equal(f.requests[1].url, '/api/auth/keys/check');
      assert.equal(f.requests[1].options.method, 'POST');
      assert.equal(f.requests[1].options.body, undefined, 'No key is sent: the page has none to send');
      assert.deepEqual([line.hidden, line.textContent, button.disabled], [false, 'byok_saved_checking', true]);
      await button.onclick();
      assert.equal(f.requests.length, 2, 'A second press while asking asks nobody again');
      const answer = { ok: { checked: true, llm: 'accepted', model: 'listed', search: 'accepted' },
        rejected: { checked: true, llm: 'rejected', model: 'unknown', search: 'accepted' },
        model: { checked: true, llm: 'accepted', model: 'not_listed', search: 'rejected' },
        unverified: { checked: true, llm: 'unverified', model: 'unknown', search: 'accepted' },
        off: { checked: false, llm: 'unverified', model: 'unknown', search: 'unverified' } }[kind.slice(6)];
      if (answer) {
        f.respond(1, answer); await asking;
        const said = line.textContent;
        if (kind === 'check_ok') assert.match(said, /^\d\d:\d\d \| Alibaba Model Studio \| Tavily$/, 'When, and who accepted what');
        else if (kind === 'check_rejected') assert.match(said, /^\d\d:\d\d:\nbyok_rejected_llm\nbyok_saved_check_next$/);
        else if (kind === 'check_model') assert.match(said, /^\d\d:\d\d:\nbyok_model_not_listed\nbyok_rejected_search\nbyok_saved_check_next$/);
        else if (kind === 'check_unverified') assert.equal(said, 'byok_saved_check_unverified', 'No answer is not "accepted"');
        else assert.equal(said, 'byok_saved_check_off');
        assert.ok(!said.includes('byok_problem_next'), 'The advice for keys being typed ("save anyway") is not given for saved ones');
        assert.equal(f.run('accountKeysSaved'), true, 'What the providers say changes nothing by itself');
        assert.equal(f.get('#byok-saved').hidden, false);
      } else if (kind === 'check_failed') {
        f.respond(1, { detail: 'fixture' }, 500); await asking;
        assert.equal(line.textContent, 'byok_saved_check_failed');
      } else if (kind === 'check_limited') {
        f.respond(1, { detail: 'Too many key checks.' }, 429, 'rate_limited'); await asking;
        assert.equal(line.textContent, 'byok_saved_check_failed');
      } else if (kind === 'check_unreachable') {
        f.requests[1].reject(new TypeError('Failed to fetch')); await asking;
        assert.equal(line.textContent, 'msg_network', 'Said as what it is, in the interface language');
      } else {
        assert.equal(kind, 'check_gone');
        // Removed on another device since the form opened.
        f.respond(1, { detail: 'No keys are saved with this account.' }, 409, 'no_saved_keys'); await asking;
        assert.equal(f.get('#byok-saved').hidden, true);
        assert.equal(f.run('accountKeysSaved'), false);
        assert.equal(f.get('#keys-needed').hidden, false, '...and the composer says keys are needed');
      }
      assert.equal(button.disabled, false);
      f.get('#byok-skip').onclick(); await gate;
    } else if (kind === 'folded') {
      // An account that has saved keys opens the form to change something
      // about them far more often than to type a new set. Until 2026-11-18
      // the fields for a new set stood open under the saved ones, on DeepSeek
      // whatever was saved. They are folded away now behind "Replace keys",
      // and open on the saved provider, model and search service.
      const fresh = f.get('#byok-new'), replace = f.get('#byok-replace'), title = f.get('#byok-title');
      const said = {}, focused = [], heard = [];
      // The page announces a filled field as typing or choosing would; this stand-in records it.
      f.run('globalThis.Event = function Event(type, init) { this.type = type; this.bubbles = init?.bubbles === true; }');
      replace.setAttribute = (name, value) => { said[name] = String(value); };
      for (const id of ['#byok-title', '#byok-llm-key', '#byok-replace']) f.get(id).focus = () => { focused.push(id); };
      for (const id of ['#byok-provider', '#byok-search', '#byok-model']) {
        f.get(id).dispatchEvent = (event) => { heard.push([id, event.type, event.bubbles, f.get(id).value]); };
      }
      account(true);
      const gate = f.run('showGate(null, { keysOnly: true })');
      assert.equal(fresh.hidden, true, 'Folded at once: the account said at sign-in that it has keys');
      assert.deepEqual(focused, ['#byok-title'], 'The cursor is not put in a key field that is not shown');
      assert.equal(shown.hidden, true, 'What is saved is listed when the server has said');
      await turn(); f.respond(0, summary); await turn();
      assert.equal(shown.hidden, false);
      assert.equal(fresh.hidden, true, 'Still folded: the saved set and what can be done with it');
      assert.equal(replace.hidden, false);
      assert.equal(said['aria-expanded'], 'false');
      assert.deepEqual(heard, [], 'Nothing is filled in while the fields are folded away');

      replace.onclick();
      assert.equal(fresh.hidden, false, 'One press opens the fields for a new set');
      assert.equal(said['aria-expanded'], 'true');
      assert.deepEqual([f.get('#byok-provider').value, f.get('#byok-search').value, f.get('#byok-model').value],
        ['qwen', 'tavily', 'qwen3.8-27b'], 'They start on what is saved, not on the first provider in the list');
      assert.deepEqual(heard, [['#byok-provider', 'change', true, 'qwen'], ['#byok-search', 'change', true, 'tavily'],
        ['#byok-model', 'input', true, 'qwen3.8-27b']],
        'Each is told as a choice would be, the provider before its model: the notes under the fields follow');
      assert.equal(f.get('#byok-llm-key').value, '', 'No key is filled in: the page has none');
      assert.equal(f.get('#byok-search-key').value, '');
      assert.equal(focused.at(-1), '#byok-llm-key', 'The cursor goes to the first thing to type');
      // Typed something, then thought better of it: folded again, and the next opening starts from what is saved.
      f.get('#byok-provider').value = 'openai'; f.get('#byok-model').value = 'gpt-4o'; f.get('#byok-llm-key').value = 'typed';
      replace.onclick();
      assert.equal(fresh.hidden, true);
      assert.equal(said['aria-expanded'], 'false');
      assert.equal(f.get('#byok-llm-key').value, '', 'A key typed and put away does not wait in a hidden field');
      replace.onclick();
      assert.deepEqual([f.get('#byok-provider').value, f.get('#byok-model').value], ['qwen', 'qwen3.8-27b']);
      // Saving a new set from the opened fields is the submit it always was.
      fill();
      const saving = send(); await turn();
      assert.equal(f.requests.at(-1).options.method, 'PUT');
      f.respond(f.requests.length - 1, summary); await saving; await gate;

      // Removed on another device since sign-in: the server says so, and the fields are what is left to show.
      const second = f.run('showGate(null, { keysOnly: true })');
      assert.equal(fresh.hidden, true);
      await turn(); f.respond(f.requests.length - 1, { saved: false }); await turn();
      assert.equal(fresh.hidden, false, 'Nothing is saved: the form for a new set, as for a new account');
      assert.equal(shown.hidden, true);
      assert.equal(f.run('accountKeysSaved'), false);
      f.get('#byok-skip').onclick(); await second;

      // What is saved could not be read: the fields open, since a card with nothing on it helps nobody.
      f.run('accountKeysSaved = true');
      const third = f.run('showGate(null, { keysOnly: true })');
      assert.equal(fresh.hidden, true);
      await turn(); f.respond(f.requests.length - 1, { detail: 'fixture' }, 500); await turn();
      assert.equal(fresh.hidden, false);
      assert.equal(shown.hidden, true);
      assert.equal(f.run('accountKeysSaved'), true, 'An answer that failed is not an answer that nothing is saved');
      f.get('#byok-skip').onclick(); await third;

      // Removing the saved set from the form leaves the fields for a new one.
      const fourth = f.run('showGate(null, { keysOnly: true })');
      await turn(); f.respond(f.requests.length - 1, summary); await turn();
      assert.equal(fresh.hidden, true);
      const removing = f.get('#byok-saved-remove').onclick();
      await turn(); answered(f.requests.length - 1); await removing;
      assert.equal(fresh.hidden, false);
      assert.equal(shown.hidden, true);
      f.get('#byok-skip').onclick(); await fourth;

      // An account with nothing saved, and a visitor with no account: the fields, open, with the cursor in the first.
      account(false);
      focused.length = 0;
      const fifth = f.run('showGate(null, { keysOnly: true })');
      assert.equal(fresh.hidden, false);
      assert.deepEqual(focused, ['#byok-llm-key']);
      f.get('#byok-skip').onclick(); await fifth;
      f.run('accountMode = false; authConfig = { enabled: false }');
      focused.length = 0;
      const sixth = f.run('showGate(null, { keysOnly: true })');
      assert.equal(fresh.hidden, false);
      assert.deepEqual(focused, ['#byok-llm-key']);
      void sixth; void title;
    } else if (kind === 'tab_listed') {
      // Keys the account chose not to save are in this tab. The form opened
      // empty over them: no telling which they were, and no way to drop them.
      const held = { ...keys, llmKey: 'sk-fixture-model-key-0123abcd', searchKey: 'tvly-fixture-search-9876wxyz' };
      api.setByok(held);
      account();
      translations.byok_tab_summary = '{provider} / {model} / {llm} / {search} / {searchKey}';
      const gate = f.run('showGate(null, { keysOnly: true })');
      await turn();
      assert.equal(f.requests.length, 0, 'Nothing is asked of the server: these keys are not there');
      assert.equal(f.get('#byok-saved').hidden, true);
      assert.equal(f.get('#byok-tab').hidden, false);
      const said = f.get('#byok-tab-text').textContent;
      assert.equal(said, 'qwen / qwen3.8-27b / …\u2060abcd / tavily / …\u2060wxyz', 'Which keys, by their last four characters');
      assert.ok(!said.includes('sk-fixture') && !said.includes('tvly-fixture'), 'Never more of a key than its end');
      assert.equal(f.get('#byok-llm-key').value, '', 'The fields stay empty');
      assert.equal(f.get('#keys-needed').hidden, true, 'The account has keys, in this tab');
      // A key too short for four characters to be a small part of it shows none of it.
      api.setByok(keys);
      const again = f.run('showGate(null, { keysOnly: true })');
      assert.equal(f.get('#byok-tab-text').textContent, 'qwen / qwen3.8-27b / … / tavily / …\u2060arch');
      // Cleared: gone from the tab, and the composer says keys are needed again.
      f.get('#byok-tab-clear').onclick();
      assert.equal(api.getByok(), null);
      assert.equal(session.size, 0);
      assert.equal(f.get('#byok-tab').hidden, true);
      assert.equal(f.get('#toasts').children.at(-1).textContent, 'byok_tab_cleared');
      assert.equal(f.get('#keys-needed').hidden, false);
      assert.equal(f.run('byokMode'), false);
      f.get('#byok-skip').onclick(); await again;
      // A visitor with keys alone is shown no such block: their keys are their way in, and "Exit" is how they leave.
      api.setByok(held);
      f.run('accountMode = false; authConfig = { enabled: false }');
      const third = f.run('showGate(null, { keysOnly: true })');
      assert.equal(f.get('#byok-tab').hidden, true);
      f.get('#byok-llm-key').value = ''; void gate; void third;
    } else if (kind === 'needed') {
      // An account with no keys, no trial and nobody paying: the composer says so.
      const need = () => !f.get('#keys-needed').hidden;
      const marks = {};
      f.get('#quota').classList = { toggle: (name, on) => { marks[name] = on; } };
      const dimmed = () => marks['composer__quota--muted'];
      f.run('paintTrialNote()');
      assert.equal(dimmed(), false);
      assert.equal(need(), false, 'Not said to someone who is not signed in to an account');
      account();
      assert.equal(need(), true);
      assert.equal(f.run('keysNeeded()'), true);
      assert.equal(dimmed(), true, "The day's allowance is not what stands in the way");
      // The button opens the key form; saving there takes the line away.
      const opened = f.get('#keys-needed-add').listeners.click();
      assert.equal(f.get('#byok-form').hidden, false);
      fill();
      const saving = send(); await turn();
      f.respond(0, summary); await saving; await opened;
      assert.equal(need(), false, 'Keys saved: nothing is needed');
      assert.equal(dimmed(), false);
      // Removed again, it comes back; so it does when the server refuses for want of keys.
      const reopened = f.get('#keys-needed-add').listeners.click();
      await turn(); f.respond(1, summary); await turn();
      const removing = f.get('#byok-saved-remove').onclick();
      await turn(); answered(2); await removing;
      assert.equal(need(), true);
      f.get('#byok-skip').onclick(); await reopened;
      // Not for an account that has another way to pay.
      f.run(`applyAccountMode({ email: 'a@example.com', keys_saved: false, verified: true, trial_runs_left: 1 })`);
      assert.equal(need(), false, 'A free first assessment needs no keys');
      f.run(`authConfig = { enabled: true, admin_funded: true }; applyAccountMode({ email: 'a@example.com', keys_saved: false, admin: true })`);
      assert.equal(need(), false, 'An administrator the deployment pays for');
      f.run(`authConfig = { enabled: true }; applyAccountMode({ email: 'a@example.com', keys_saved: true })`);
      assert.equal(need(), false);
      // What the reader is told when the server cannot be reached.
      assert.equal(f.run('errorText({ code: "network_unreachable", message: "English from the client" })'), 'msg_network');
      assert.equal(f.run('errorText({ code: "rate_limited", message: "What the server said" })'), 'What the server said');
      assert.equal(f.run('operationErrorMessage({ code: "network_unreachable", message: "x", status: 0 })'), 'msg_network');
    } else if (kind === 'save_failed') {
      account();
      let finished = false;
      const gate = f.run('showGate(null, { keysOnly: true })').then(() => { finished = true; });
      fill();
      const saving = send(); await turn();
      f.respond(0, { detail: 'fixture' }, 500); await saving; await turn();
      assert.equal(finished, false, 'The form stays: nothing was saved');
      assert.equal(f.get('#byok-error').hidden, false);
      assert.equal(f.get('#byok-error').textContent, 'byok_to_account_failed');
      assert.equal(f.get('#byok-submit').disabled, false);
      assert.equal(f.run('accountKeysSaved'), false);
      assert.equal(api.getByok(), null, 'Keys that could not be saved are not quietly kept in the tab instead');
      assert.equal(f.get('#byok-llm-key').value, 'fixture-A', 'What was typed is still there to try again');
      // The second attempt goes through.
      const again = send(); await turn();
      f.respond(1, summary); await again; await gate;
      assert.equal(f.run('accountKeysSaved'), true);
    } else if (kind === 'refused_later') {
      // The page believed keys were saved; the server found none it could use.
      account(true);
      const { request, before, pending } = await started();
      assert.equal(request.url, '/api/runs');
      f.respond(before, { detail: 'Accounts run on their own API keys.' }, 401, 'byok_required');
      await pending;
      assert.equal(f.run('accountKeysSaved'), false, 'The next attempt asks for keys instead of being refused again');
      assert.equal(f.get('#toasts').children.at(-1).textContent, 'msg_byok_required');
      assert.equal(f.get('#keys-needed').hidden, false, 'The composer says so from then on');
    } else if (kind === 'visitor') {
      // Keys alone and no account: there is no account to save them with.
      f.run('authConfig = { enabled: false }');
      box.checked = true; row.hidden = false; shown.hidden = false;
      const gate = f.run('showGate(null, { keysOnly: true })');
      assert.equal(row.hidden, true, 'The choice is not offered');
      assert.equal(box.checked, false, '...and a tick left from an account does not carry over');
      assert.equal(shown.hidden, true);
      box.checked = true; fill(); await send(); await gate;
      assert.equal(f.requests.length, 0, 'Even a tick that got through saves nothing');
      assert.deepEqual(api.getByok(), keys);
    } else if (kind === 'leftover') {
      // A copy of the keys the earlier design left in this browser: removed at boot, never used.
      assert.equal(local.has(LEFTOVER), false);
      account();
      assert.equal(api.getByok(), null);
      assert.equal(f.run('accountHasKeys()'), false);
    } else if (kind === 'sign_out_unanswered') {
      // A server that never answers the sign-out request does not keep the
      // page signed in: the request has a deadline, and running out of it
      // signs out as a refused request does.
      account(true);
      local.set(LEFTOVER, JSON.stringify({ owner: 'a@example.com', creds: keys }));
      f.run('location.replace = (url) => { globalThis.wentTo = url; }');
      const deadline = new AbortController(), timeout = AbortSignal.timeout, asked = [];
      AbortSignal.timeout = (ms) => { asked.push(ms); return deadline.signal; };
      try {
        const exit = f.run('exitCredentials()');
        await turn();
        assert.deepEqual(f.requests.map((request) => request.url), ['/api/auth/logout']);
        assert.deepEqual(asked, [5000], 'The sign-out request has a short deadline');
        assert.equal(f.run('globalThis.wentTo'), undefined, 'Before the deadline the page waits for the answer');
        deadline.abort(); await exit;
      } finally {
        AbortSignal.timeout = timeout;
      }
      assert.equal(f.run('globalThis.wentTo'), '/', 'An unanswered sign-out still starts over at the front door');
      assert.equal(local.size, 0, 'Nothing of the account is left in this browser');
      assert.equal(session.size, 0, '...in either storage');
    } else {
      assert.equal(kind, 'sign_out');
      account(true);
      local.set(LEFTOVER, JSON.stringify({ owner: 'a@example.com', creds: keys }));
      f.run('location.replace = (url) => { globalThis.wentTo = url; }');
      const exit = f.run('exitCredentials()');
      assert.equal(f.run('accountKeysSaved'), false);
      await turn();
      assert.deepEqual(f.requests.map((request) => request.url), ['/api/auth/logout'],
        'Signing out removes nothing from the account: its keys are there at the next sign-in');
      f.respond(0, { ok: true }); await exit;
      assert.equal(f.run('globalThis.wentTo'), '/', 'A clean sign-out starts over at the front door');
      assert.equal(local.size, 0, 'Nothing of the account is left in this browser');
    }
  },
  async account_preview() {
    // An account's run button first shows how the planner read the topic,
    // on the account's own key; a code holder's preview sends no key.
    const kind = process.argv[3];
    const f = fixture();
    const label = actualRunView.planLabel;
    if (kind === 'signin') {
      // Signing in through the gate: the boot's access check was refused and
      // said nothing about previews; the configuration with the refusal did.
      api.setByok({ provider: 'qwen', llmKey: 'fixture-key', model: 'qwen3.8-27b', search: 'tavily', searchKey: 'fixture-search' });
      f.run('authConfig = { enabled: true, signup_open: true, signup: "open", access_codes: false, plan_preview: true }');
      const gate = f.run('showGate()');
      assert.equal(f.run('planPreviewEnabled'), false);
      f.get('#account-email-input').value = 'a@example.com';
      f.get('#account-password').value = 'a long enough password';
      const signedIn = f.get('#account-form').onsubmit({preventDefault(){}});
      assert.equal(f.requests[0].url, '/api/auth/login');
      f.respond(0, { token: 'fixture-session', email: 'a@example.com', admin: false });
      await signedIn; await gate;
      assert.equal(f.run('accountMode'), true);
      assert.equal(f.run('planPreviewEnabled'), true, 'An account that has just signed in gets the preview too');
      f.topic('hyperloop');
      f.submit();
      assert.equal(f.requests[1].url, '/api/plan');
      assert.equal(JSON.parse(f.requests[1].options.body).llm_api_key, 'fixture-key');
      return;
    }
    const plan = { planned: true, resolved: true, search_topic: 'hyperloop transportation system',
      aliases: ['vacuum tube maglev train'], components: [] };
    // An account with no keys in the tab whose preview the deployment pays
    // for: an administrator it funds, or a newcomer on a trial assessment.
    // Seen on production on 2026-11-11: such a preview ended "one small
    // request on your model key", said to someone with no key.
    const funded = ['admin', 'trial', 'trial_silent'].includes(kind);
    if (kind === 'code') {
      api.setAccessCode('fixture-code');
      f.run('planPreviewEnabled = true');
    } else if (funded) {
      f.run(kind === 'admin'
        ? 'accountMode = true; accountAdmin = true; authConfig = { admin_funded: true }; planPreviewEnabled = true'
        : 'accountMode = true; accountVerified = true; accountTrialLeft = 1; planPreviewEnabled = true');
    } else {
      api.setByok({ provider: 'qwen', llmKey: 'fixture-key', model: 'qwen3.8-27b', search: 'tavily', searchKey: 'fixture-search' });
      f.run(`accountMode = true; byokMode = true; planPreviewEnabled = ${kind !== 'off'}`);
    }
    f.topic('hyperloop');
    const scrolled = [];
    f.get('#plan-panel').scrollIntoView = (options) => scrolled.push(options.block);
    const submitted = f.submit();
    if (kind === 'off') {
      await Promise.resolve();
      assert.equal(f.requests[0].url, '/api/runs', 'With previews off an account starts as before');
      return;
    }
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].url, '/api/plan');
    const sent = JSON.parse(f.requests[0].options.body);
    if (kind === 'code' || funded) {
      assert.deepEqual(sent, { topic: 'hyperloop' }, 'Whoever has no key sends none');
    } else {
      assert.deepEqual(sent, { topic: 'hyperloop', llm_provider: 'qwen', llm_api_key: 'fixture-key',
        llm_model: 'qwen3.8-27b', tavily_api_key: 'fixture-search' });
    }
    // The planner takes seconds. Until 2026-11-11 the only sign that anything
    // had been asked was the run button's tooltip: the page looked as if the
    // press had done nothing. The panel now says so at once, where the
    // reading will appear, with nothing to press yet.
    const waiting = f.get('#plan-panel');
    assert.equal(waiting.hidden, false, 'The panel is there as soon as the planner is asked');
    // Since 2026-11-30 it also counts the seconds against the usual range (preview_wait_clock).
    assert.deepEqual(waiting.children.map((node) => node.textContent),
      [label('title'), label('previewing'), 'Waiting 0 s · usually within 60 s']);
    // On a phone the panel opens below the fold: the composer fills the
    // screen and the reading, with the button that starts the run, appeared
    // where nobody was looking. It is brought into view, and no further than
    // it needs to be.
    assert.deepEqual(scrolled, ['nearest'], 'The waiting line is brought into view');
    const silent = kind === 'silent' || kind === 'trial_silent';
    f.respond(0, silent ? { ...plan, planned: false, search_topic: 'hyperloop', aliases: [] } : plan);
    await submitted;
    assert.deepEqual(scrolled, ['nearest', 'nearest'], '...and so is the reading, which is taller');
    const panel = f.get('#plan-panel');
    assert.equal(panel.hidden, false);
    const [title, lede] = panel.children;
    assert.equal(title.textContent, label('title'));
    const texts = JSON.stringify(panel.children, (key, value) => (key === 'listeners' ? undefined : value));
    if (silent) {
      // "Your model did not answer: check your key under API keys" sends
      // someone with no key to look for one. They are told what a code
      // holder is told: no answer, and the run can be started anyway.
      assert.equal(lede.textContent, label(funded ? 'no_answer' : 'no_answer_own'));
      assert.ok(!texts.includes('"value":"hyperloop"'), 'The topic as typed is not shown as a reading');
    } else {
      const said = { code: 'lede', admin: 'lede_funded', trial: 'lede_funded' }[kind] ?? 'lede_own';
      assert.equal(typeof label(said), 'string');
      assert.equal(lede.textContent, label(said), 'The preview says whose key it was made on');
      assert.ok(texts.includes('hyperloop transportation system'));
    }
    assert.equal(f.requests.length, 1, 'Nothing is started until the reading is confirmed');
  },
  async topic_scope() {
    const language = process.argv[3];
    const warning = language === "English"
      ? "This topic may be too broad. A specific technology and use case give a stronger report."
      : "这个课题可能范围过宽。写明具体技术和应用场景，报告会更可靠。";
    const setup = (topic, preview, fields = {}) => {
      const f = fixture(new Map(), { language });
      api.setAccessCode("fixture-code");
      f.run(`planPreviewEnabled = ${preview};
        globalThis.dialogs = [];
        confirm = (message) => { dialogs.push(message); return false; };
        for (const [contextField, value] of Object.entries(${JSON.stringify(fields)})) {
          decisionContextInputs.push({ dataset: { contextField }, value });
        }`);
      f.topic(topic);
      return f;
    };
    const scenario = { asset_description: "Selective membrane", target_application: "Uranium recovery" };
    for (const [topic, fields, expected] of [
      ["graphene", {}, true],
      ["海水提铀", scenario, false],
      ["海水提铀", { ...scenario, target_application: "  " }, true],
      ["Write an essay about graphene", scenario, true],
    ]) {
      const f = setup(topic, true, fields);
      const submitted = f.submit();
      assert.equal(f.run("dialogs.length"), 0, topic);
      assert.equal(f.requests[0].url, "/api/plan");
      f.respond(0, { planned: true, resolved: true, search_topic: topic, aliases: [], components: [] });
      await submitted;
      const panel = f.get("#plan-panel");
      assert.equal(panel.children.some((child) => child.textContent === warning), expected, topic);
      assert.equal(f.requests.length, 1);
    }

    const direct = setup("graphene", false);
    await direct.submit();
    assert.equal(direct.run("dialogs.length"), 1);
    assert.equal(direct.run("dialogs[0]"), actualI18n.t("confirm_broad_topic"));
    assert.equal(direct.requests.length, 0, "Cancel must not start a paid run");
  },
  async preview_waiting() {
    // The waiting panel must not outlive the question it was waiting on.
    const kind = process.argv[3];
    const f = fixture();
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    f.topic('hyperloop');
    const submitted = f.submit();
    const panel = f.get('#plan-panel');
    assert.equal(panel.hidden, false);
    assert.equal(panel.children.length, 3, 'A title, the waiting line and its count, nothing to press');
    if (kind === 'changed') {
      // A reading of a topic the user has since changed would confirm the wrong one.
      f.topic('something else entirely');
      f.respond(0, { planned: true, resolved: true, search_topic: 'hyperloop transportation system', aliases: [], components: [] });
      await submitted;
      assert.equal(panel.hidden, true, 'No reading is shown, and the waiting line is gone with it');
      assert.equal(panel.children.length, 0);
      assert.equal(f.run('planState'), null);
    } else if (kind === 'refused') {
      f.respond(0, { detail: 'Sign in.' }, 401);
      await submitted;
      assert.equal(panel.hidden, true, 'A refusal is said in a toast; the panel does not stay waiting');
      assert.equal(panel.children.length, 0);
    } else {
      // A planner that cannot be reached still ends in the panel, with the reason and a way on.
      f.respond(0, { detail: 'The planner is unavailable.' }, 503);
      await submitted;
      assert.equal(panel.hidden, false);
      assert.ok(panel.children.length > 2, 'The reason and the buttons replace the waiting line');
      assert.notEqual(panel.children[1].textContent, actualRunView.planLabel('previewing'));
    }
  },
  async preview_error_reason() {
    const kind = process.argv[3];
    for (const language of ["English", "Simplified Chinese"]) {
      const f = fixture(new Map(), { language });
      api.setAccessCode("fixture-code");
      f.run("planPreviewEnabled = true");
      f.topic("hyperloop");
      const submitted = f.submit();
      assert.equal(f.requests[0].url, "/api/plan");
      let reason;
      if (kind === "network") {
        f.requests[0].reject(new TypeError("Failed to fetch"));
        reason = actualI18n.t("msg_network").slice(0, -1);
      } else if (kind === "rate_limit") {
        f.respond(0, { detail: "Slow down and retry shortly." }, 429, "rate_limited");
        reason = actualI18n.t("msg_rate_limited").slice(0, -1);
      } else if (kind === "disabled") {
        f.respond(0, { detail: "Plan previews are turned off." }, 404);
        reason = "Plan previews are turned off";
      } else if (kind === "html_502") {
        f.requests[0].resolve(new Response("<html><body>Bad Gateway</body></html>", {
          status: 502,
          headers: { "Content-Type": "text/html" },
        }));
        reason = language === "English"
          ? "The server did not answer properly, HTTP 502. Try again later"
          : "服务器没有正常响应，HTTP 502，请稍后再试";
      } else {
        assert.equal(kind, "server_error");
        f.respond(0, {}, 500);
        reason = language === "English"
          ? "The server did not answer properly, HTTP 500. Try again later"
          : "服务器没有正常响应，HTTP 500，请稍后再试";
      }
      await submitted;
      assert.equal(f.get("#plan-panel").children[1].textContent,
        actualRunView.planLabel("unavailable").replace("{reason}", reason), language);
    }
  },
  async preview_wait_clock() {
    // 2026-11-27: "Check the search before starting" took 55-60 s and said
    // only "Reading the topic…" all that time, with nothing to say how long
    // it had been, how long it usually takes, or that it could be stopped.
    const kind = process.argv[3];
    const f = fixture(new Map(), { clock: true });
    const label = actualRunView.planLabel;
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    f.topic('hyperloop');
    const submitted = f.submit();
    const panel = f.get('#plan-panel');
    const wait = () => byId(panel, 'plan-wait');
    assert.equal(f.requests[0].url, '/api/plan');
    assert.equal(wait().textContent, 'Waiting 0 s · usually within 60 s', 'How long it usually takes is said from the start');
    assert.equal(wait().getAttribute?.('role') ?? 'timer', 'timer');
    // Each second, on the second.
    for (const seconds of [1, 2, 3]) {
      await f.advance(1000);
      assert.equal(wait().textContent, `Waiting ${seconds} s · usually within 60 s`);
    }
    assert.equal(byId(panel, 'plan-cancel'), null, 'Within the usual range there is nothing to press');

    if (kind === 'unavailable' || kind === 'limit') {
      // A failure stops the count and says what it said before.
      await f.advance(4000);
      if (kind === 'limit') {
        f.respond(0, { detail: '20 topic previews already used today.' }, 429, 'plan_preview_limit');
      } else {
        f.respond(0, { detail: 'The planner is unavailable.' }, 503);
      }
      await submitted;
      assert.equal(f.intervals(), 0, 'The count stops when the reply comes');
      assert.equal(wait(), null, 'No waiting line is left under the reason');
      assert.equal(panel.children[1].textContent, kind === 'limit' ? label('limit')
        : label('unavailable').replace('{reason}', 'The planner is unavailable'));
      assert.ok(byId(panel, 'plan-start'), 'The way on is still there');
      await f.advance(10_000);
      assert.equal(wait(), null);
      return;
    }

    await f.advance(57_000);
    assert.equal(wait().textContent, 'Waiting 60 s · usually within 60 s', 'Sixty seconds is still usual');
    assert.equal(byId(panel, 'plan-cancel'), null);
    await f.advance(1000);
    assert.equal(wait().textContent,
      'Waiting 61 s, longer than the usual 60 s. The topic is still being read: keep waiting, or cancel.');
    const cancel = byId(panel, 'plan-cancel');
    assert.ok(cancel, 'Past the usual range the wait can be cancelled');
    assert.equal(cancel.textContent, label('cancel'));
    await f.advance(1000);
    assert.equal(byId(panel, 'plan-cancel'), cancel, 'The same button stays while the count goes on');
    assert.match(wait().textContent, /^Waiting 62 s, /);

    if (kind === 'answer') {
      // A reading that comes after all replaces the wait, as before.
      f.respond(0, { planned: true, resolved: true, search_topic: 'hyperloop transportation system',
        aliases: [], components: [] });
      await submitted;
      assert.equal(f.intervals(), 0);
      assert.equal(byId(panel, 'plan-cancel'), null);
      assert.equal(byId(panel, 'plan-topic').value, 'hyperloop transportation system');
      return;
    }

    cancel.listeners.click();
    // Asked before the reply is awaited: a request that is not aborted is never answered here.
    assert.equal(f.requests[0].options.signal?.aborted, true, 'The request is aborted, not only hidden');
    await submitted;
    assert.equal(f.intervals(), 0, 'The count stops');
    assert.equal(f.run('previewing'), false, 'The run button is free again');
    assert.equal(wait(), null);
    assert.equal(panel.children[1].textContent, label('cancelled'));
    const start = byId(panel, 'plan-start');
    assert.equal(start.textContent, label('start_without'), 'The run can still be started without the preview');
    assert.ok(byId(panel, 'plan-edit'));
    assert.equal(f.requests.length, 1, 'Cancelling starts nothing and asks nothing more');
    await f.advance(5000);
    assert.equal(panel.children[1].textContent, label('cancelled'));
    // Asked again, the same topic is read again: the cancelled reading was never had.
    f.submit();
    assert.equal(f.requests.length, 2);
    assert.equal(f.requests[1].url, '/api/plan');
    assert.equal(byId(panel, 'plan-wait').textContent, 'Waiting 0 s · usually within 60 s', 'The count starts again');
  },
  async preview_start_note() {
    // Under the reading, the button that starts the run said nothing of how
    // long the run takes or that it uses one of the day's runs.
    const kind = process.argv[3];
    const f = fixture();
    const label = actualRunView.planLabel;
    const header = actualRunView.headerLabel;
    // What GET /api/quota says is left; null when it answers with an error.
    const left = kind === 'unread' ? null : ({ one: 1, none: 0 }[kind] ?? 9);
    const answered = (remaining) => ({ limit: 10, used: 10 - remaining, remaining, resets_at: '2026-12-01T00:00:00+00:00' });
    if (kind === 'own') {
      api.setByok({ provider: 'qwen', llmKey: 'fixture-key', model: 'qwen3.8-27b', search: 'tavily', searchKey: 'fixture-search' });
      f.run('accountMode = true; byokMode = true; planPreviewEnabled = true; quotaEnabled = true');
    } else {
      api.setAccessCode('fixture-code');
      f.run(`planPreviewEnabled = true; quotaEnabled = ${kind !== 'uncapped'}`);
    }
    f.topic('hyperloop');
    const submitted = f.submit();
    assert.equal(f.requests[0].url, '/api/plan');
    const reading = { planned: true, resolved: true, search_topic: 'hyperloop transportation system',
      aliases: [], components: [] };
    const eta = { remaining_seconds: 1000, low_seconds: 190, high_seconds: 1990, basis_runs: 19, basis: 'stages',
      overdue: false, few_sample_stages: [] };
    if (kind === 'uncapped') {
      assert.equal(f.requests.length, 1, 'Without a daily allowance none is asked for');
    } else if (kind === 'late_quota') {
      // The count is answered after the reading (below).
      assert.equal(f.requests[1]?.url, '/api/quota');
    } else {
      // The day's number is read again as the topic is: another tab may have used one.
      assert.equal(f.requests[1]?.url, '/api/quota', 'The allowance is asked for when the preview is');
      if (left === null) f.respond(1, { detail: 'Daily quota is temporarily unavailable.' }, 503);
      else f.respond(1, answered(left));
    }
    const replies = {
      widened: { ...reading, run_eta: { ...eta, few_sample_stages: ['review'] }, time_limit_seconds: 2400 },
      near: { ...reading, run_eta: { ...eta, low_seconds: 1700, remaining_seconds: 1845 }, time_limit_seconds: 1800 },
      high_only: { ...reading, run_eta: eta, time_limit_seconds: 1800 },
      no_estimate: { ...reading, run_eta: null, time_limit_seconds: 1800 },
      // A reply from a server before this field: nothing is said of time.
      old: reading,
    };
    if (kind === 'failed') {
      f.respond(0, { detail: '20 topic previews already used today.' }, 429, 'plan_preview_limit');
    } else {
      f.respond(0, replies[kind] ?? { ...reading, run_eta: eta, time_limit_seconds: 2400 });
    }
    await submitted;
    for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
    const panel = f.get('#plan-panel');
    const start = byId(panel, 'plan-start');
    assert.ok(start);
    const note = byId(panel, 'plan-start-note');
    assert.ok(note, 'The start button has a note beside it');
    let [time, quota] = ['plan-start-time', 'plan-start-quota'].map((id) => byId(note, id)?.textContent ?? '');
    if (kind === 'late_quota') {
      // Painted before the count came: not yet read. When it comes, the line
      // beside the button is said again, not only the composer's.
      assert.equal(quota, "Uses 1 of today's runs (how many are left could not be read)");
      f.respond(1, answered(4));
      for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
      assert.equal(byId(panel, 'plan-start-note'), note, 'The same note, painted again');
      quota = byId(note, 'plan-start-quota')?.textContent ?? '';
      assert.equal(quota, "Uses 1 of today's runs (4 left now)");
      return;
    }

    const range = 'Takes about 3–34 min';
    const expectedTime = {
      widened: `${range} (${header('eta_why_few')})`,
      near: 'Takes about 28–34 min · Going by past runs, this run may come close to the 30-minute limit',
      no_estimate: label('takes_unknown'),
      old: '', failed: '',
    }[kind] ?? range;
    assert.equal(time, expectedTime);
    if (kind === 'no_estimate') {
      assert.equal(time, 'No time estimate yet: some steps have not been finished by any run here');
      assert.ok(!note.title.includes(header('eta_title').slice(0, 20)), 'No method is described for no estimate');
    }
    if (kind === 'many') {
      // How the range is drawn and how the allowance resets, as the run page and the composer say them.
      assert.equal(note.title, `${actualRunView.etaTitle(eta)} ${actualRunView.quotaSummary(answered(9)).title}`);
    }

    const expectedQuota = {
      one: "Uses today's last run",
      unread: "Uses 1 of today's runs (how many are left could not be read)",
      own: "Uses 1 of today's runs (9 left now); runs on your own keys count too",
      uncapped: '',
    }[kind] ?? "Uses 1 of today's runs (9 left now)";
    if (kind === 'none') {
      // With none left the button was left as it was, and the server refuses; so it stays.
      assert.match(quota, /^No runs left today \(resets .+\): starting now will be refused$/);
      assert.equal(start.disabled, false, 'The button is not changed, only what is said beside it');
    } else {
      assert.equal(quota, expectedQuota);
    }
    // The number is the server's: nothing here counts it down.
    assert.equal(f.requests.filter((r) => r.url === '/api/runs').length, 0);
  },
  async preview_decision_line() {
    // The preview said nothing of whether the report gives a GO / NO-GO; a reader learned it from the finished report.
    const kind = process.argv[3];
    const f = fixture(new Map(), { language: 'English', contextFields: true });
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve)); };
    const [asset, application, owner, type, jurisdiction] = f.fields;
    if (kind === 'filled' || kind === 'emptied') for (const field of [asset, application, owner, type]) field.value = 'set';
    if (kind === 'spaces') {
      for (const field of [asset, application, owner]) field.value = 'set';
      type.value = '   ';
    }
    if (kind === 'other_only') jurisdiction.value = 'EU';
    f.topic('solid-state batteries');
    const submitted = f.submit();
    f.respond(0, { planned: true, resolved: kind !== 'unresolved', search_topic: 'solid-state batteries',
      aliases: [], components: [], report_language: 'English' });
    await submitted;
    await settle();
    const panel = f.get('#plan-panel');
    const none = 'The report will be an orientation brief, with no GO / NO-GO.';
    const ready = 'The report may give a GO / NO-GO for your decision, bounded by its evidence.';
    const line = () => byId(panel, 'plan-decision')?.children[0].textContent ?? null;
    const button = () => byId(panel, 'plan-decision-add');
    if (kind === 'unresolved') {
      assert.equal(line(), null, 'No line when no topic was found');
      return;
    }
    const ids = panel.children.map((child) => child.id || child.className);
    assert.equal(ids.indexOf('plan-decision'), ids.indexOf('plan-language') + 1, 'Right after the language line');
    assert.ok(ids.indexOf('plan-decision') < ids.indexOf('plan-panel__actions'), 'Said before the start button');
    if (kind === 'filled' || kind === 'emptied') {
      assert.equal(line(), ready);
      assert.equal(button(), null, 'Nothing to add');
      if (kind === 'filled') return;
      owner.value = '  ';
      owner.listeners.input();
      assert.equal(line(), none, 'Emptying a starred field changes the line');
      assert.ok(button());
      owner.value = 'again';
      owner.listeners.input();
      assert.equal(line(), ready);
      assert.equal(button(), null);
      f.get('#ui-lang').value = 'Simplified Chinese';
      f.get('#ui-lang').listeners.change();
      assert.equal(line(), '报告可以针对你的决策给出 GO / NO-GO，但仍以证据为限。', 'Said again in the new language');
      return;
    }
    assert.equal(line(), none);
    assert.equal(button().children?.length ?? 0, 0);
    assert.equal(button().textContent, 'Add decision context');
    const fold = f.get('#decision-context');
    fold.open = false;
    // Only the first empty starred field takes the focus.
    const first = kind === 'spaces' ? type : asset;
    button().listeners.click();
    assert.equal(fold.open, true, 'The fold opens');
    assert.equal(f.document.activeElement, first);
    if (kind === 'empty') {
      asset.value = 'a';
      asset.listeners.input();
      button().listeners.click();
      assert.equal(f.document.activeElement, application, 'The next empty one');
      f.get('#ui-lang').value = 'Simplified Chinese';
      f.get('#ui-lang').listeners.change();
      assert.equal(line(), '报告将是方向性简报，不给出 GO / NO-GO。');
      assert.equal(button().textContent, '添加决策场景');
    }
  },
  async preview_report_language() {
    // A German topic left on "Auto language" gave an English report, and only the report said so.
    const kind = process.argv[3];
    const f = fixture(new Map(), { language: 'English' });
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve)); };
    const topic = kind === 'chinese' ? '固态电池在电动汽车中的应用' : 'Festkörperbatterien für Elektrofahrzeuge';
    const menu = f.get('#language');
    menu.value = { chosen: 'French', chosen_traditional: 'Traditional Chinese' }[kind] ?? '';
    f.topic(topic);
    const submitted = f.submit();
    assert.equal(f.requests[0].url, '/api/plan');
    const reading = { planned: true, resolved: kind !== 'unresolved', search_topic: 'solid-state batteries',
      aliases: [], components: [], report_language: { chinese: 'Simplified Chinese',
        traditional: 'Traditional Chinese', unnamed: 'Klingon' }[kind] ?? 'English' };
    if (kind === 'old') delete reading.report_language;
    if (kind === 'failed') f.respond(0, { detail: 'Used up.' }, 429, 'plan_preview_limit');
    else f.respond(0, reading);
    await submitted;
    await settle();
    const panel = f.get('#plan-panel');
    const line = () => { const node = byId(panel, 'plan-language'); return node && !node.hidden ? node.children[0].textContent : null; };
    const expected = { german: 'The report will be written in English.', chinese: 'The report will be written in Chinese.',
      traditional: 'The report will be written in Traditional Chinese.', chosen: 'The report will be written in French.',
      chosen_traditional: 'The report will be written in Traditional Chinese.' }[kind] ?? null;
    assert.equal(line(), expected);
    if (kind !== 'german') return;

    const ids = panel.children.map((child) => child.id || child.className);
    assert.ok(ids.indexOf('plan-language') < ids.indexOf('plan-panel__actions'), 'Said before the start button');
    let focused = 0;
    let opened = 0;
    menu.focus = () => { focused += 1; };
    menu.showPicker = () => { opened += 1; };
    byId(panel, 'plan-language-change').listeners.click();
    assert.deepEqual([focused, opened], [1, 1], 'One press goes to the menu and opens it');
    menu.showPicker = () => { throw new Error('NotAllowedError'); };
    byId(panel, 'plan-language-change').listeners.click();
    assert.equal(focused, 2, 'Where the choices cannot be opened, the menu still has the focus');

    menu.value = 'German';
    menu.listeners.change();
    assert.equal(line(), 'The report will be written in German.');
    menu.value = '';
    menu.listeners.change();
    assert.equal(line(), 'The report will be written in English.', 'Back on Auto, the detected one again');
    menu.value = 'German';
    menu.listeners.change();
    byId(panel, 'plan-start').listeners.click();
    await settle();
    assert.equal(f.requests.filter((r) => r.url === '/api/plan').length, 1, 'No second preview');
    const start = f.requests.find((r) => r.url === '/api/runs' && r.options?.method === 'POST');
    assert.ok(start, 'The run is started');
    assert.equal(JSON.parse(start.options.body).language, 'German');
  },
  async preview_identified_paper() {
    // A DOI as the topic: which paper it is for, and a run named after the paper (#1714).
    const [kind, language] = process.argv.slice(3);
    const f = fixture(new Map(), { language });
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve)); };
    const doi = 'https://doi.org/10.2139/ssrn.7388871';
    const title = 'Membranes for <b>flow</b> batteries: $& cost';
    const missing = kind === 'paper_not_found' || kind === 'paper_lookup_failed';
    f.topic(doi);
    const submitted = f.submit();
    f.respond(0, { planned: kind === 'read', resolved: !missing, no_plan_reason: kind === 'read' ? null : kind,
      search_topic: missing ? doi : 'flow battery membranes', aliases: [], components: [],
      identified_paper: missing ? null : { title, url: doi, source: 'crossref' } });
    await submitted;
    await settle();
    const panel = f.get('#plan-panel');
    const line = byId(panel, 'plan-paper');
    if (missing) {
      const said = {
        English: { paper_not_found: "No paper was found for this DOI or arXiv ID. Check it, or type the paper's title.",
          paper_lookup_failed: "The paper's record could not be read just now. Try again, or type the paper's title." },
        'Simplified Chinese': { paper_not_found: '没有找到这个 DOI 或 arXiv 编号对应的论文。请核对，或直接填论文标题。',
          paper_lookup_failed: '暂时读不到这篇论文的记录。请重试，或直接填论文标题。' },
      }[language][kind];
      assert.equal(panel.children[1].textContent, said);
      assert.equal(line, null);
      assert.equal(byId(panel, 'plan-start'), null, 'Nothing to start');
      assert.ok(byId(panel, 'plan-edit'));
      // "Try again" must work with the same topic; a paper that does not exist is not asked for twice.
      const again = f.submit();
      await settle();
      const asked = f.requests.filter((r) => r.url === '/api/plan').length;
      assert.equal(asked, kind === 'paper_lookup_failed' ? 2 : 1);
      if (asked === 2) f.respond(f.requests.length - 1, { detail: 'Stop.' }, 503);
      await again;
      return;
    }
    assert.equal(line.textContent, language === 'English' ? `This link is for: ${title}` : `这个链接对应的论文：${title}`);
    if (kind === 'read') {
      const field = panel.children.findIndex((child) => byId(child, 'plan-topic'));
      assert.ok(field > panel.children.indexOf(line), 'Said above the search phrase');
    }
    byId(panel, 'plan-start').listeners.click();
    await settle();
    const start = f.requests.find((r) => r.url === '/api/runs' && r.options?.method === 'POST');
    assert.equal(JSON.parse(start.options.body).topic, title);
  },
  async preview_offers_traditional() {
    // 電動機車換電站 on Auto gave a Simplified report, and only the report said so (#1782).
    const [kind, ui] = process.argv.slice(3);
    const f = fixture(new Map(), { language: ui });
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve)); };
    const menu = f.get('#language');
    // The fixture keeps one listener per event; a real choice in the menu is heard by all of them.
    const heard = [];
    menu.dispatchEvent = (event) => { heard.push([event.type, menu.value]); menu.listeners[event.type]?.(event); };
    menu.value = kind === 'chosen' ? 'Chinese' : '';
    f.topic({ simplified: '固态电池在电动汽车中的应用', chosen: '太陽能' }[kind] ?? '電動機車換電站');
    const submitted = f.submit();
    assert.equal(f.requests[0].url, '/api/plan');
    f.respond(0, { planned: true, resolved: true, search_topic: 'battery swapping stations', aliases: [], components: [],
      report_language: kind === 'other_answer' ? 'Japanese' : 'Simplified Chinese' });
    await submitted;
    await settle();
    const panel = f.get('#plan-panel');
    const line = () => byId(panel, 'plan-language').children[0].textContent;
    const offer = () => byId(panel, 'plan-language-traditional');
    const chinese = ui === 'Simplified Chinese';
    assert.ok(byId(panel, 'plan-language-change'), 'The way to the menu stays');
    if (kind !== 'offered') {
      const named = kind === 'other_answer' ? ['Japanese', '日文'] : ['Chinese', '中文'];
      assert.equal(line(), chinese ? `报告将用${named[1]}撰写。` : `The report will be written in ${named[0]}.`);
      assert.equal(offer(), null);
      return;
    }
    assert.equal(line(), chinese ? '报告将用简体中文撰写。' : 'The report will be written in Simplified Chinese.');
    assert.equal(offer().textContent, chinese ? '改用繁體中文' : 'Use Traditional Chinese');
    assert.equal(menu.value, '', 'Nothing is chosen without a press');

    menu.disabled = true;
    offer().listeners.click();
    assert.equal(menu.value, '', 'Locked with the menu while a run is submitted');
    menu.disabled = false;
    offer().listeners.click();
    assert.equal(menu.value, 'Traditional Chinese');
    assert.deepEqual(heard, [['change', 'Traditional Chinese']], 'Announced as a choice in the menu is');
    assert.equal(line(), chinese ? '报告将用繁体中文撰写。' : 'The report will be written in Traditional Chinese.');
    assert.equal(offer(), null);
    assert.ok(byId(panel, 'plan-language-change'), 'The way to the menu stays after the press');
    byId(panel, 'plan-start').listeners.click();
    await settle();
    assert.equal(f.requests.filter((r) => r.url === '/api/plan').length, 1, 'No second preview');
    const start = f.requests.find((r) => r.url === '/api/runs' && r.options?.method === 'POST');
    assert.ok(start, 'The run is started');
    assert.equal(JSON.parse(start.options.body).language, 'Traditional Chinese');
  },
  async preview_topic_choice() {
    // Programmatic topic choices must obey the same preview ownership rule as typing.
    const kind = process.argv[3];
    const topicA = 'hyperloop for regional freight';
    const topicB = 'solid-state batteries for aviation';
    const chosenTopic = kind === 'same' ? topicA : topicB;
    const f = fixture(new Map(), { starterTopics: [chosenTopic] });
    const find = (node, id) => {
      if (node?.id === id) return node;
      for (const child of node?.children ?? []) {
        const found = find(child, id);
        if (found) return found;
      }
      return null;
    };
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    f.topic(topicA);
    const firstPreview = f.submit();
    f.respond(0, { planned: true, resolved: true, search_topic: 'hyperloop freight system',
      aliases: ['vacuum tube cargo'], components: ['regional logistics'] });
    await firstPreview;
    const panel = f.get('#plan-panel');
    const oldStart = find(panel, 'plan-start');
    assert.ok(oldStart, 'Topic A has a Start control');

    if (kind === 'run_again') {
      f.get('#run-title').textContent = topicB;
      f.run('paintActions("cancelled")');
      const again = byId(f.get('#run-actions'), 'run-again');
      assert.ok(again, 'A terminal run offers Run again');
      again.listeners.click();
    } else {
      f.run('document.querySelectorAll(".starter")[0].listeners.click()');
    }

    assert.equal(f.get('#topic').value, chosenTopic);
    assert.equal(f.requests.length, 1, 'Choosing a topic sends no request');
    if (kind === 'same') {
      assert.equal(panel.hidden, false, 'The same topic keeps its preview');
      assert.equal(find(panel, 'plan-start'), oldStart, 'Its Start control stays available');
      return;
    }

    assert.equal(panel.hidden, true, 'A preview for another topic is hidden');
    assert.equal(find(panel, 'plan-start'), null, 'Topic A\'s Start is removed');
    await oldStart.listeners.click();
    assert.equal(f.requests.length, 1, 'A detached Start cannot submit topic A');
    if (kind === 'run_again') return;

    const secondPreview = f.submit();
    assert.equal(f.requests.length, 2);
    assert.equal(f.requests[1].url, '/api/plan');
    assert.deepEqual(JSON.parse(f.requests[1].options.body), { topic: topicB });
    const planB = { search_topic: 'solid state battery aviation', aliases: ['solid electrolyte cell'],
      components: ['electric aircraft', 'battery pack'] };
    f.respond(1, { planned: true, resolved: true, ...planB });
    await secondPreview;
    const startB = find(panel, 'plan-start');
    assert.ok(startB, 'Topic B gets its own Start control');
    startB.listeners.click();
    assert.equal(f.requests.length, 3);
    assert.equal(f.requests[2].url, '/api/runs');
    const run = JSON.parse(f.requests[2].options.body);
    assert.equal(run.topic, topicB);
    assert.deepEqual(run.search_plan, planB);
  },
  async plan_phrase() {
    // A search phrase edited into Chinese was admitted, counted as the day's
    // run and then stopped before any search (topic_not_translated). The
    // panel now says so before anything is started.
    const kind = process.argv[3];
    const f = fixture();
    const label = actualRunView.planLabel;
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    f.topic('超级高铁的商业潜力');
    const submitted = f.submit();
    f.respond(0, { planned: true, resolved: true, search_topic: 'hyperloop transportation system',
      aliases: ['vacuum tube maglev train'], components: [] });
    await submitted;
    const phrase = { chinese: '超级高铁', mixed: 'hyperloop 超级高铁', short: ' h ', english: '  hyperloop   ' }[kind];
    f.run(`planState.plan.search_topic = ${JSON.stringify(phrase)}`);
    const started = f.run('startFromPlan()');
    for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
    if (kind === 'english') {
      // The run's POST is left unanswered: what it carries is the seam.
      assert.equal(f.requests.length, 2);
      assert.equal(f.requests[1].url, '/api/runs');
      assert.deepEqual(JSON.parse(f.requests[1].options.body).search_plan,
        { search_topic: 'hyperloop', aliases: ['vacuum tube maglev train'], components: [] });
      return;
    }
    assert.equal(f.requests.length, 1, 'Nothing is started on a phrase the run would not search');
    await started;
    const said = kind === 'short' ? 'too_short' : 'not_english';
    assert.equal(f.get('#toasts').children.at(-1).textContent, label(said));
  },
  async plan_components() {
    // The panel must describe the same separate searches that Start sends.
    const kind = process.argv[3];
    const f = fixture();
    const label = actualRunView.planLabel;
    const descendants = (node) => [node, ...(node?.children ?? []).flatMap(descendants)];
    const groupFor = (name) => descendants(f.get('#plan-panel')).find(
      (node) => node.dataset?.planGroup === name,
    );
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    f.topic('commercial prospects for electric aviation');
    const submitted = f.submit();
    const components = kind === 'two'
      ? ['electric aircraft', 'battery pack']
      : ['electric aircraft', 'battery pack', 'electric motor'];
    f.respond(0, { planned: true, resolved: true, search_topic: 'electric aviation',
      aliases: ['battery-electric aircraft'], components });
    await submitted;

    const componentGroup = groupFor('components');
    const electricAircraft = descendants(componentGroup).find(
      (node) => node.textContent === 'electric aircraft',
    );
    assert.ok(electricAircraft, 'The preview shows the first separate search');
    const chip = descendants(componentGroup).find(
      (node) => node.children?.[0]?.textContent === 'electric aircraft',
    );
    assert.ok(chip, 'The first separate search has a removable chip');
    chip.children[1].listeners.click();
    assert.equal(f.requests.length, 1, 'Removing a part sends no request');

    const repainted = groupFor('components');
    assert.ok(repainted, 'The group keeps its label');
    const visible = descendants(repainted).map((node) => node.textContent).filter(Boolean);
    const chips = descendants(repainted)
      .filter((node) => node.className === 'plan-chip')
      .map((node) => node.children[0].textContent);
    assert.ok(visible.includes(label('components')));
    if (kind === 'two') {
      assert.deepEqual(chips, [], 'One remaining part is not presented as a separate search');
      assert.ok(!visible.includes('battery pack'));
      assert.ok(visible.includes(label('components_too_few')), 'The panel explains why separate searches stopped');
    } else {
      assert.deepEqual(chips, ['battery pack', 'electric motor']);
      assert.ok(!visible.includes(label('components_too_few')));
    }

    const beforeStart = f.requests.length;
    byId(f.get('#plan-panel'), 'plan-start').listeners.click();
    assert.equal(f.requests.length, beforeStart + 1, 'Start sends one confirmed run request');
    const runRequests = f.requests.filter((request) => request.url === '/api/runs');
    assert.equal(runRequests.length, 1);
    const searchPlan = JSON.parse(runRequests[0].options.body).search_plan;
    assert.equal(searchPlan.search_topic, 'electric aviation');
    assert.deepEqual(searchPlan.aliases, ['battery-electric aircraft']);
    assert.deepEqual(searchPlan.components,
      kind === 'two' ? [] : ['battery pack', 'electric motor']);
  },
  async plan_topic_edit() {
    // The phrase is editable before Start, and Start works its request out of the
    // edited phrase: an alias or a part equal to it is dropped, and parts are
    // searched separately only when two remain. The lists must say the same while
    // the phrase is typed, without redrawing the field (its caret and any input
    // method composition would go with it).
    const kind = process.argv[3];
    const f = fixture();
    const label = actualRunView.planLabel;
    const descendants = (node) => [node, ...(node?.children ?? []).flatMap(descendants)];
    const panel = () => f.get('#plan-panel');
    const shown = (name) => {
      const group = descendants(panel()).find((node) => node.dataset?.planGroup === name);
      if (!group) return { chips: [], note: false };
      return {
        chips: descendants(group).filter((node) => node.className === 'plan-chip')
          .map((node) => node.children[0].textContent),
        note: descendants(group).some((node) => node.textContent === label('components_too_few')),
      };
    };
    const plans = {
      parts_two: { aliases: [], components: ['electric aircraft', 'battery pack'] },
      parts_three: { aliases: [], components: ['electric aircraft', 'battery pack', 'charging network'] },
      alias: { aliases: ['e-aviation', 'electric airplane'], components: [] },
      // The hidden alias comes first, so a × that counted shown chips would remove the wrong one.
      remove: { aliases: ['electric airplane', 'e-aviation'], components: [] },
    };
    api.setAccessCode('fixture-code');
    f.run('planPreviewEnabled = true');
    f.topic('commercial prospects for electric aviation');
    const submitted = f.submit();
    f.respond(0, { planned: true, resolved: true, search_topic: 'electric aviation', ...plans[kind] });
    await submitted;

    const input = byId(panel(), 'plan-topic');
    assert.ok(input, 'Resolved plan renders #plan-topic');
    const type = (text, caret = 3) => {
      input.value = text;
      input.selectionStart = input.selectionEnd = caret;
      input.listeners.input();
      assert.equal(byId(panel(), 'plan-topic'), input, 'Typing keeps the same field, not a redrawn copy');
      assert.equal(input.value, text);
      assert.equal(input.selectionStart, caret, 'The caret is where it was');
    };
    const requestsBefore = f.requests.length;

    // Each row of the issue's table: the phrase is edited to one of the plan's phrases.
    if (kind === 'parts_two') {
      assert.deepEqual(shown('components').chips, ['electric aircraft', 'battery pack']);
      type('battery pack');
      assert.deepEqual(shown('components').chips, [], 'One part left is not a separate search');
      assert.equal(shown('components').note, true, 'The panel says why parts are not searched separately');
      type('  Battery   PACK ');
      assert.deepEqual(shown('components').chips, [], 'Case and spacing do not change what Start drops');
      type('electric aviation');
      assert.deepEqual(shown('components').chips, ['electric aircraft', 'battery pack'],
        'Changing the phrase back shows the parts again');
      assert.equal(shown('components').note, false);
      type('battery pack');
    } else if (kind === 'parts_three') {
      type('battery pack');
      assert.deepEqual(shown('components').chips, ['electric aircraft', 'charging network']);
      assert.equal(shown('components').note, false);
      type('electric aviation');
      assert.deepEqual(shown('components').chips, ['electric aircraft', 'battery pack', 'charging network']);
      type('battery pack');
    } else if (kind === 'alias') {
      type('electric airplane');
      assert.deepEqual(shown('aliases').chips, ['e-aviation']);
      type('electric aviation');
      assert.deepEqual(shown('aliases').chips, ['e-aviation', 'electric airplane']);
      type('electric airplane');
    } else {
      type('electric airplane');
      assert.deepEqual(shown('aliases').chips, ['e-aviation']);
      const chip = descendants(panel()).find(
        (node) => node.className === 'plan-chip' && node.children[0].textContent === 'e-aviation');
      chip.children[1].listeners.click();
      assert.deepEqual(Array.from(f.run('planState.plan.aliases')), ['electric airplane'],
        'The × removes the phrase it sits on, not the one at its place among the shown chips');
      assert.deepEqual(shown('aliases').chips, []);
      const field = byId(panel(), 'plan-topic');
      field.value = 'electric aviation';
      field.listeners.input();
      assert.deepEqual(shown('aliases').chips, ['electric airplane']);
      field.value = 'electric airplane';
      field.listeners.input();
    }
    assert.equal(f.requests.length, requestsBefore, 'Typing sends no request');

    byId(panel(), 'plan-start').listeners.click();
    const runRequests = f.requests.filter((request) => request.url === '/api/runs');
    assert.equal(runRequests.length, 1);
    const searchPlan = JSON.parse(runRequests[0].options.body).search_plan;
    // What Start sent is what the panel shows.
    const drawn = { aliases: shown('aliases').chips, components: shown('components').chips };
    assert.deepEqual(searchPlan.aliases, drawn.aliases);
    assert.deepEqual(searchPlan.components, drawn.components);
    const expected = {
      parts_two: { aliases: [], components: [] },
      parts_three: { aliases: [], components: ['electric aircraft', 'charging network'] },
      alias: { aliases: ['e-aviation'], components: [] },
      remove: { aliases: [], components: [] },
    }[kind];
    assert.deepEqual({ aliases: searchPlan.aliases, components: searchPlan.components }, expected);
  },
  async mutation_timeout() {
    // A lost DELETE acknowledgement must release the control without claiming
    // that server work failed, and both entry points share the same lock.
    const language = process.argv[3], kind = process.argv[4];
    const cancel = kind.startsWith('cancel');
    const f = fixture(new Map(), { language });
    f.run(`sidebar.rowIndex = () => -1; sidebar.paintDeleting = () => {};
      globalThis.refreshed = 0; globalThis.confirmed = 0;
      refreshSidebar = async () => { globalThis.refreshed += 1; };
      confirm = () => { globalThis.confirmed += 1; return true; };
      activeRunId = "running-one";
      follower = { stop() {}, poll() { globalThis.polled = (globalThis.polled || 0) + 1; } };
      paintActions("${cancel ? 'running' : 'completed'}")`);
    const button = () => f.get('#run-actions').children.flatMap((el) => [el, ...el.children]).find(el =>
      el.textContent === actualI18n.t(cancel ? 'cancel' : 'delete_run')
      || el.textContent === actualI18n.t(cancel ? 'cancelling' : 'deleting_run'));
    const first = button();
    first.focus();
    const originalTimeout = AbortSignal.timeout, deadlines = [];
    AbortSignal.timeout = ms => {
      const controller = new AbortController(); deadlines.push({ ms, controller }); return controller.signal;
    };
    try {
      const pressed = kind === 'delete_list' ? f.run('handleDeleteRun("running-one", "from the list")')
        : first.listeners.click();
      assert.equal(first.getAttribute('aria-disabled'), 'true');
      assert.equal(first.textContent, actualI18n.t(cancel ? 'cancelling' : 'deleting_run'));
      f.run(`paintActions("${cancel ? 'running' : 'completed'}")`);
      assert.equal(button().getAttribute('aria-disabled'), 'true', 'A redraw keeps the pending state');
      first.listeners.click(); button().listeners.click();
      if (!cancel) f.run('handleDeleteRun("running-one", "from the list")');
      assert.equal(f.requests.length, 1, 'The menu, the list and an old button share one pending DELETE');
      if (!cancel) assert.equal(f.run('globalThis.confirmed'), 1, 'Do not ask to confirm an already pending deletion');
      assert.ok(deadlines[0], "A run mutation must have a deadline");
      assert.equal(deadlines[0].ms, 20000);
      if (kind.endsWith('left')) {
        f.get('#topic').focus();
        f.run('activeRunId = "another-run"; paintActions("running")');
      } else if (kind.endsWith('terminal')) f.run('paintActions("cancelled")');
      else if (kind.endsWith('moved')) f.get('#topic').focus();
      if (kind === 'delete_other') {
        const other = f.run('handleDeleteRun("other-run", "Another topic")');
        assert.equal(f.requests.length, 2, 'Only the same run is locked');
        f.respond(1, {detail: 'Refused'}, 409, 'run_delete_active'); await other;
        assert.equal(f.run('deleting.has("running-one")'), true, 'Another settlement cannot release this run');
      }
      if (kind === 'delete_done') f.respond(0, {});
      else if (kind === 'delete_refused') f.respond(0, {detail: 'Refused'}, 409, 'run_delete_active');
      else deadlines[0].controller.abort();
      // Do not navigate in the synthetic DOM on a confirmed delete.
      if (kind === 'delete_done') f.run('showCompose = () => { activeRunId = null; globalThis.composed = true; };');
      await pressed;
      const message = f.get('#toasts').children.at(-1).textContent;
      if (kind === 'delete_done') {
        assert.equal(message, actualI18n.t('msg_deleted'));
        assert.equal(f.run('globalThis.composed'), true);
      } else if (kind === 'delete_refused') assert.equal(message, actualI18n.t('msg_run_delete_active'));
      else {
        const expected = cancel ? 'msg_run_cancel_unknown' : 'msg_run_delete_unknown';
        assert.equal(message, actualI18n.t(expected));
        assert.notEqual(message, expected, 'The uncertainty message is translated');
        assert.match(message, language === 'English' ? /No answer came back.*may already/ : /没有收到回复.*可能已经/);
      }
      if (cancel) {
        assert.equal(f.run('globalThis.polled'), kind.endsWith('left') ? undefined : 1);
        if (kind.endsWith('left') || kind.endsWith('moved'))
          assert.equal(f.run('document.activeElement'), f.get('#topic'), 'Do not steal focus after a timeout');
        if (kind.endsWith('terminal')) assert.equal(button(), undefined, 'A late timeout cannot resurrect Cancel');
        if (kind === 'cancel') {
          assert.equal(button().getAttribute('aria-disabled'), 'false');
          const retry = button().listeners.click();
          assert.equal(f.requests.length, 2, 'An intentional retry is possible');
          f.respond(1, {}); await retry;
        }
      } else {
        assert.equal(f.run('deleting.size'), 0, 'Every settlement releases the run lock');
        if (!['delete_done', 'delete_left'].includes(kind)) assert.equal(button().getAttribute('aria-disabled'), 'false');
        if (kind === 'delete_left') assert.equal(f.run('activeRunId'), 'another-run', 'An uncertain delete cannot navigate away from another run');
        assert.equal(f.run('globalThis.refreshed'), kind.startsWith('delete') && !['delete_done', 'delete_refused'].includes(kind) ? 1 : 0);
        if (kind === 'delete') {
          const retry = button().listeners.click();
          assert.equal(f.requests.length, 2, 'A settled request allows a deliberate retry');
          f.respond(1, { detail: 'Refused' }, 409, 'run_delete_active'); await retry;
        }
      }
    } finally { AbortSignal.timeout = originalTimeout; }
  },
  async cancel_confirmation() {
    const language = process.argv[3];
    const charge = process.argv[4];
    const f = fixture(new Map(), { language });
    const topic = 'Battery "A" <prototype> 电池';
    const facts = { topic };
    if (charge !== 'missing') facts.daily_charge = charge === 'null' ? null : charge;
    f.run(`activeRunId = "running-one";
      paintActions("running", null, true, ${JSON.stringify(facts)});
      globalThis.confirmations = [];
      globalThis.acceptCancel = false;
      confirm = (message) => {
        confirmations.push({ message, pending: cancelling.has("running-one"),
          label: liveCancel.button.textContent, disabled: liveCancel.button.getAttribute("aria-disabled") });
        return acceptCancel;
      };`);
    const button = f.get('#run-actions').children.find((el) => el.textContent === actualI18n.t('cancel'));
    button.focus();
    const declined = button.listeners.click();
    assert.equal(f.requests.length, 0, 'Declining must send no request');
    await declined;
    assert.equal(f.run('confirmations.length'), 1, 'Ask before cancelling');
    const first = f.run('confirmations[0]');
    assert.ok(first.message.includes(topic), 'Name the exact topic as plain text');
    const chinese = language === 'Simplified Chinese';
    assert.match(first.message, chinese ? /运行将立即停止/ : /It will stop now/);
    const chargeNotice = chinese ? '本次运行仍计入今日运行次数。' : "This run will still count toward today's runs.";
    assert.equal(first.message.includes(chargeNotice), charge === 'charged', 'Only a recorded charge warrants the notice');
    assert.equal(first.pending, false, 'Confirmation precedes the cancellation lock');
    assert.equal(first.label, actualI18n.t('cancel'));
    assert.equal(first.disabled, 'false');
    assert.equal(f.run('cancelling.size'), 0);
    assert.equal(button.textContent, actualI18n.t('cancel'));
    assert.equal(button.getAttribute('aria-disabled'), 'false');
    assert.equal(button.disabled, false);
    assert.equal(f.document.activeElement, button);
    assert.equal(f.get('#toasts').children.length, 0);

    f.run('acceptCancel = true');
    const accepted = button.listeners.click();
    assert.equal(f.run('confirmations.length'), 2, 'A later intentional click asks again');
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].url, '/api/runs/running-one?intent=cancel');
    assert.equal(f.requests[0].options.method, 'DELETE');
    assert.equal(button.textContent, actualI18n.t('cancelling'));
    assert.equal(button.getAttribute('aria-disabled'), 'true');
    await button.listeners.click();
    assert.equal(f.run('confirmations.length'), 2, 'A pending request must not ask again');
    assert.equal(f.requests.length, 1, 'A pending request must not be duplicated');
    f.respond(0, {});
    await accepted;
  },
  async cancel_feedback() {
    // A poll replaces the button, but neither a pending request nor its
    // refusal may lose the keyboard user's place or send a second DELETE.
    const kind = process.argv[3];
    const f = fixture();
    f.run(`activeRunId = "running-one";
      follower = { stop() {}, poll() { globalThis.polled = (globalThis.polled || 0) + 1; } };
      paintActions("running")`);
    const button = () => f.get('#run-actions').children.find((el) => ['cancel', 'cancelling'].includes(el.textContent));
    const first = button();
    first.focus();
    assert.equal(first.disabled, false);
    const pressed = first.listeners.click();
    assert.equal(first.disabled, false, 'Pending Cancel stays natively focusable');
    assert.equal(first.getAttribute('aria-disabled'), 'true');
    assert.equal(f.run('document.activeElement'), first);
    assert.equal(first.textContent, 'cancelling');
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].url, '/api/runs/running-one?intent=cancel');
    assert.equal(f.requests[0].options.method, 'DELETE');

    f.run('paintActions("running")');
    const repainted = button();
    assert.notEqual(repainted, first);
    assert.equal(repainted.disabled, false);
    assert.equal(repainted.getAttribute('aria-disabled'), 'true');
    assert.equal(repainted.textContent, 'cancelling');
    assert.equal(f.run('document.activeElement'), repainted, 'A poll preserves focus on the current Cancel');
    first.listeners.click();
    repainted.listeners.click();
    assert.equal(f.requests.length, 1, 'Repeated activation still sends one cancel');
    if (kind === 'pending') return;
    if (kind === 'moved') {
      f.get('#topic').focus();
      f.run('paintActions("running")');
    }
    if (kind === 'left') {
      f.get('#topic').focus();
      f.run('activeRunId = "another-run"; paintActions("running")');
      assert.equal(button().getAttribute('aria-disabled'), 'false');
      assert.equal(button().textContent, 'cancel');
    }

    if (kind === 'done') {
      f.respond(0, {});
      await pressed;
      assert.equal(f.run('globalThis.polled'), 1);
      assert.equal(f.get('#toasts').children.length, 1);
      assert.equal(f.get('#toasts').children[0].textContent, 'msg_cancelled');
      assert.equal(f.get('#toasts').children[0].className, 'toast');
      f.run('paintActions("running")');
      assert.equal(button().getAttribute('aria-disabled'), 'true');
      f.run('paintActions("cancelled")');
      assert.equal(button(), undefined);
      assert.equal(f.run('cancelling.size'), 0);
    } else {
      const unavailable = kind === 'unavailable';
      f.respond(0, { detail: 'Server words with running-one' }, unavailable ? 503 : 409,
                unavailable ? 'run_cancel_failed' : 'run_not_active');
      await pressed;
      assert.equal(button().disabled, false);
      assert.equal(button().getAttribute('aria-disabled'), 'false');
      assert.equal(button().textContent, 'cancel');
      assert.equal(f.run('globalThis.polled'), kind === 'left' ? undefined : 1,
                   'Refusal refreshes only the run still on screen');
      assert.equal(f.get('#toasts').children.at(-1).textContent,
                   unavailable ? 'msg_run_cancel_failed' : 'msg_run_not_active');
      assert.equal(f.run('document.activeElement'),
                   ['moved', 'left'].includes(kind) ? f.get('#topic') : button(),
                   'Refusal preserves focus without stealing it from another control');
      if (kind !== 'left') {
        const retry = button().listeners.click();
        assert.equal(f.requests.length, 2, 'A refused request unlocks one deliberate retry');
        f.respond(1, {}); await retry;
      }
    }
  },
  async mutation_refusals() {
    // Exercise the real fetch error/header seam and both shipped languages,
    // including the server-word fallback for unknown and missing codes.
    const language = process.argv[3];
    const chinese = language === 'Simplified Chinese';
    const cases = [
      ['cancel', 409, 'run_cancel_pending', 'msg_run_cancel_pending'],
      ['cancel', 503, 'run_cancel_failed', 'msg_run_cancel_failed'],
      ['cancel', 409, 'run_not_active', 'msg_run_not_active'],
      ['cancel', 404, 'run_not_found', 'msg_run_not_found'],
      ['cancel', 503, 'run_authorization_unavailable', 'msg_run_authorization_unavailable'],
      ['delete', 409, 'run_delete_active', 'msg_run_delete_active'],
      ['delete', 500, 'run_delete_failed', 'msg_run_delete_failed'],
      ['delete', 404, 'run_not_found', 'msg_run_not_found'],
      ['delete', 503, 'run_authorization_unavailable', 'msg_run_authorization_unavailable'],
      ['cancel', 409, null, null], ['delete', 500, 'future_code', null],
    ];
    for (const [operation, status, code, key] of cases) {
      const f = fixture(new Map(), { language });
      f.run('sidebar.rowIndex = () => -1; activeRunId = "running-one"; follower = {poll(){}, stop(){}}; paintActions("running")');
      const pending = operation === 'cancel'
        ? f.get('#run-actions').children[0].listeners.click()
        : f.run('handleDeleteRun("running-one", "fixture")');
      assert.equal(f.requests[0].url, `/api/runs/running-one?intent=${operation}`);
      assert.equal(f.requests[0].options.method, 'DELETE');
      const detail = 'Server words with running-one';
      f.respond(0, { detail }, status, code);
      await pending;
      const toast = f.get('#toasts').children.at(-1);
      assert.equal(toast.className, 'toast toast--error');
      assert.equal(toast.textContent, key ? actualI18n.t(key) : detail);
      if (key) {
        assert.notEqual(toast.textContent, key, 'The translation exists');
        assert.equal(toast.textContent.includes('running-one'), false);
        assert.equal(/[\u3400-\u9fff]/u.test(toast.textContent), chinese);
      }
    }
  },
  async terminal_toasts() {
    // Call the shipped openRun follower callbacks, with display-only painters
    // stubbed. A cancellation was acknowledged already; a failure or timeout
    // is news only to a page that saw the run going (#1231).
    for (const state of ['cancelled', 'failed', 'timeout']) {
      for (const watched of [false, true]) {
        const f = fixture();
        f.run(`showRun = id => { activeRunId = id; }; returnTo = () => {};
          paintHeader = () => {}; paintActions = () => {}; paintLiveDraft = () => {};
          refreshSidebar = () => {}; refreshCapacity = () => {};
          runView.renderStages = () => {};
          runView.follow = (id, callbacks) => { globalThis.callbacks = callbacks; return { stop() {} }; };
          openRun = originalOpenRun`);
        await f.run('openRun("running-one", {known:{state:"running",topic:"fixture"}, push:false})');
        const progress = {state, stage:'Done', steps:[], artifacts:[], error:'fixture failure'};
        if (watched) f.run(`callbacks.onUpdate(${JSON.stringify({...progress, state:'running'})})`);
        f.run(`callbacks.onDone(${JSON.stringify(progress)})`);
        const toasts = f.get('#toasts').children;
        assert.equal(toasts.length, watched && state !== 'cancelled' ? 1 : 0, `${state}, watched=${watched}`);
        if (toasts.length) assert.equal(toasts[0].className, 'toast toast--error');
      }
    }
  },
  async invite_hint() {
    // Creating an account in invite mode: the form says who gives out codes.
    const kind = process.argv[3];
    const contact = { address: 'ops@example.org', sentence: 'Ask in the <b>help</b> channel', none: null }[kind];
    const f = fixture();
    f.run(`authConfig = { enabled: true, signup_open: true, signup: 'invite', access_codes: false,
      contact: ${JSON.stringify(contact)} }`);
    f.run('showGate()');
    const hint = f.get('#account-invite-hint');
    assert.equal(f.get('#account-invite').hidden, true, 'Signing in asks for no invite code');
    assert.equal(f.get('#account-invite-label').hidden, true, 'and names none');
    assert.equal(hint.hidden, true);
    f.get('#account-toggle').onclick();
    assert.equal(f.get('#account-invite').hidden, false);
    assert.equal(f.get('#account-invite-label').hidden, false);
    assert.equal(hint.hidden, false);
    if (kind === 'none') {
      assert.deepEqual(hint.children, ['account_invite_hint_ask']);
    } else {
      const [before, who, after] = hint.children;
      assert.equal(hint.children.length, 3);
      assert.equal(before + after, 'account_invite_hint');
      // The operator's words are placed as text, whatever they contain.
      assert.equal(who.textContent, contact);
      assert.equal(who.children.length, 0);
      assert.equal(who.href, kind === 'address' ? 'mailto:ops@example.org' : undefined);
    }
    // Back to signing in: the hint goes with the field.
    f.get('#account-toggle').onclick();
    assert.equal(hint.hidden, true);
    assert.equal(hint.children.length, 0);
    assert.equal(f.requests.length, 0, 'The contact arrives with the gate; it is not fetched');
  },
  async compare_swap_twice() {
    // Swap twice before the first pair loads comes back to the same A/B. Only
    // the newest load may draw: the first A/B, answering last with a failed
    // read, once replaced the newest scores with dashes.
    const f = fixture();
    const a = "20261106T000000Z-aaaa", b = "20261105T000000Z-bbbb";
    // Reads wait for the test; each draw records the overall row and the
    // state of both sides, which is what the table shows.
    f.run(`globalThis.pendingLoads = []; globalThis.drawn = [];
      compareView = { ...compareView,
        load: (id) => new Promise((resolve) => pendingLoads.push({ id, resolve })),
        render: (body, model) => drawn.push(JSON.stringify({ ids: model.sides.map((s) => s.id),
          states: model.sides.map((s) => s.state), overall: model.rows[0].values, delta: model.rows[0].delta })) };`);
    const run = (id, overall) => ({ id, decision: null, markdown: "",
      status: { state: "completed", topic: `Topic ${id.slice(-4)}` }, scores: { overall_score: overall } });
    const failed = (id) => ({ id, decision: null, markdown: "", status: null, scores: null });
    const settle = async (index, value) => {
      f.run("pendingLoads")[index].resolve(value);
      for (let i = 0; i < 5; i++) await Promise.resolve();
    };
    // The draws come from the page's realm, so they are compared as JSON.
    const drawn = () => JSON.stringify(f.run("drawn").map((d) => JSON.parse(d)));
    const newest = JSON.stringify([{ ids: [a, b], states: ["completed", "completed"], overall: [48.6, 61.2], delta: 12.6 }]);

    const first = f.run(`openCompare("${a}", "${b}")`);
    f.get("#compare-swap").listeners.click();
    f.get("#compare-swap").listeners.click();
    assert.equal(JSON.stringify(f.run("pendingLoads").map((load) => load.id)), JSON.stringify([a, b, b, a, a, b]));

    // The newest A/B answers first and draws its scores and delta.
    await settle(4, run(a, 48.6));
    await settle(5, run(b, 61.2));
    assert.equal(drawn(), newest);

    // The swapped B/A and then the first A/B, one side failed, answer late.
    await settle(2, run(b, 10.0));
    await settle(3, run(a, 90.0));
    assert.equal(drawn(), newest, "A superseded B/A load must not draw");
    await settle(0, run(a, 30.0));
    await settle(1, failed(b));
    await first;
    assert.equal(drawn(), newest, "The first A/B load, answering last, must not replace the newest");
  },
  async compare_pick() {
    // "Compare" asks which finished run; the list is the rail's own request,
    // the choice only navigates, and nothing else is sent.
    const f = fixture();
    f.run('activeRunId = "20261106T000000Z-reuse"');
    f.run('paintActions("completed")');
    f.run('globalThis.compared = null; openCompare = (a, b) => { compared = [a, b]; }');
    const compare = byId(f.get('#run-actions'), 'run-compare');
    const picking = compare.listeners.click();
    assert.equal(f.get('#compare-dialog').open, true);
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].url, '/api/runs?limit=200');
    f.respond(0, { total: 3, runs: [
      { run_id: '20261106T000000Z-reuse', state: 'completed', topic: 'this one' },
      { run_id: '20261105T000000Z-other', state: 'completed', topic: 'the other', owner_label: 'ceshi' },
      { run_id: '20261104T000000Z-broken', state: 'failed', topic: 'did not finish' },
    ] });
    await picking;
    const choices = f.get('#compare-choices').children;
    assert.equal(choices.length, 1, 'Only another finished run can be compared with');
    const choice = choices[0].children[0];
    assert.equal(choice.dataset.runId, '20261105T000000Z-other');
    assert.equal(choice.children[0].textContent, 'the other');
    assert.ok(choice.children[1].textContent.endsWith('ceshi'));
    assert.equal(f.get('#compare-empty').hidden, true);
    choice.listeners.click();
    assert.equal(f.get('#compare-dialog').open, false);
    assert.equal(JSON.stringify(f.run('compared')), JSON.stringify(['20261106T000000Z-reuse', '20261105T000000Z-other']));
    assert.equal(f.requests.length, 1, 'Choosing sends nothing');

    // The runs on this run's topic come first and say so. Here the run being
    // compared is not in the list (it is past the list's end, or another
    // account's that an administrator opened): its topic is the title on screen.
    f.get('#run-title').textContent = '  Hyperloop for freight ';
    const again = compare.listeners.click();
    f.respond(1, { total: 4, runs: [
      { run_id: '20261105T000000Z-other', state: 'completed', topic: 'the other' },
      { run_id: '20261104T000000Z-broken', state: 'failed', topic: 'hyperloop for freight' },
      { run_id: '20261103T040500Z-older', state: 'completed', topic: 'hyperloop for freight.', owner_label: 'ceshi' },
      { run_id: '20261103T011000Z-oldest', state: 'completed', topic: 'HYPERLOOP for freight' },
    ] });
    await again;
    const listed = f.get('#compare-choices').children.map((item) => item.children[0]);
    assert.deepEqual(listed.map((choice) => [choice.dataset.runId.slice(-6), choice.dataset.sameTopic ?? null]),
      [['-older', 'true'], ['oldest', 'true'], ['-other', null]],
      'The same topic first, newest first within it; the unfinished run of that topic is still not offered');
    const said = listed.map((choice) => choice.children[1].textContent);
    const day = new Date('2026-11-03T00:00:00Z').toLocaleDateString('en-GB', {
      year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC',
    });
    const at = (stamp) => new Date(stamp).toLocaleTimeString('en-GB', {
      hour: '2-digit', minute: '2-digit', timeZone: 'UTC',
    });
    assert.equal(said[0], `compare_pick_same · ${day} · ${at('2026-11-03T04:05:00Z')} · ceshi`);
    assert.equal(said[1], `compare_pick_same · ${day} · ${at('2026-11-03T01:10:00Z')}`);
    assert.notEqual(said[0], said[1], 'Same-day runs on one topic are told apart by time');
    assert.ok(!said[2].includes('compare_pick_same'), 'A run on another topic is not marked');
    // A title that is still the placeholder names no topic: the list as it came.
    f.get('#run-title').textContent = '—';
    const third = compare.listeners.click();
    f.respond(2, { total: 2, runs: [
      { run_id: '20261105T000000Z-other', state: 'completed', topic: '—' },
      { run_id: '20261103T000000Z-older', state: 'completed', topic: 'hyperloop for freight' },
    ] });
    await third;
    assert.deepEqual(f.get('#compare-choices').children.map((item) => item.children[0].dataset.sameTopic ?? null), [null, null]);

    // Each choice's topic is marked with the language its characters settle
    // (topic.js); the run id shown for a missing topic is not.
    f.get('#run-title').textContent = 'Space-based solar power';
    const fourth = compare.listeners.click();
    f.respond(3, { total: 3, runs: [
      { run_id: '20261105T000000Z-other', state: 'completed', topic: '钙钛矿太阳能电池的商业化' },
      { run_id: '20261104T000000Z-latin', state: 'completed', topic: 'hyperloop for freight' },
      { run_id: '20261103T000000Z-noname', state: 'completed' },
    ] });
    await fourth;
    assert.deepEqual(f.get('#compare-choices').children.map((item) => {
      const topic = item.children[0].children.find((node) => node.className === 'picker__topic');
      return [topic.textContent, topic.lang];
    }), [['钙钛矿太阳能电池的商业化', 'zh'], ['hyperloop for freight', undefined], ['20261103T000000Z-noname', undefined]]);

    // The run heading is one element every run reuses: a later run's topic
    // does not keep the mark an earlier one left.
    f.run('paintHeader({ topic: "페로브스카이트 태양전지", state: "completed" })');
    assert.equal(f.get('#run-title').textContent, '페로브스카이트 태양전지');
    assert.equal(f.get('#run-title').lang, 'ko');
    f.run('paintHeader({ topic: "Hyperloop for freight", state: "completed" })');
    assert.equal(f.get('#run-title').lang, undefined);
  },
  async compare_pick_byok() {
    const opener = '20261106T000000Z-opener';
    const other = '20261105T000000Z-other';
    const running = '20261104T000000Z-running';
    const unread = '20261103T000000Z-unread';
    const entries = [
      {run_id: opener, topic: 'the opener'},
      {run_id: other, topic: 'the other'},
      {run_id: other, topic: 'duplicate other'},
      {run_id: running, topic: 'still running'},
      {run_id: unread, topic: 'unread'},
    ];
    const openPicker = (f, runId = opener) => {
      f.run(`activeRunId = ${JSON.stringify(runId)}; paintActions("completed")`);
      return byId(f.get('#run-actions'), 'run-compare').listeners.click();
    };

    const f = fixture(undefined, {runReads: true});
    f.run(`byokMode = true; api = {...api, getByokRuns: () => ${JSON.stringify(entries)}};
      globalThis.compared = null; openCompare = (a, b) => { compared = [a, b]; }`);
    const picking = openPicker(f);
    assert.deepEqual(f.requests.map((request) => request.url), [other, running, unread]
      .map((runId) => `/api/runs/${runId}`));
    assert.ok(!f.requests.some((request) => request.url.startsWith('/api/runs?limit=')));
    f.respond(0, {state: 'completed', topic: 'the other'});
    f.respond(1, {state: 'running', topic: 'still running'});
    f.respond(2, {detail: 'temporarily unreadable'}, 503);
    await picking;
    const choices = f.get('#compare-choices').children.map((item) => item.children[0]);
    assert.deepEqual(choices.map((choice) => choice.dataset.runId), [other]);
    assert.equal(choices[0].children.find((node) => node.className === 'picker__topic').dir, 'auto');
    assert.equal(f.get('#compare-older').hidden, true);
    assert.equal(f.get('#compare-older-error').hidden, false);
    assert.equal(f.get('#compare-older-error').textContent, 'compare_tab_unread');
    choices[0].listeners.click();
    assert.equal(f.get('#compare-dialog').open, false);
    assert.equal(JSON.stringify(f.run('compared')), JSON.stringify([opener, other]));

    const alone = fixture(undefined, {runReads: true});
    alone.run(`byokMode = true; api = {...api, getByokRuns: () => [{run_id: ${JSON.stringify(opener)}, topic: 'only'}]}`);
    const empty = openPicker(alone);
    await empty;
    assert.equal(alone.requests.length, 0, 'The opener is not read');
    assert.equal(alone.get('#compare-tab-empty').hidden, false);
    assert.equal(alone.get('#compare-empty').hidden, true);
    assert.equal(alone.get('#compare-newest-empty').hidden, true);
    assert.equal(alone.get('#compare-older').hidden, true);

    const noEntries = fixture();
    noEntries.run('byokMode = true; api = {...api, getByokRuns: () => []}');
    await openPicker(noEntries);
    assert.equal(noEntries.requests.length, 0, 'An empty tab history sends no request');
    assert.equal(noEntries.get('#compare-tab-empty').hidden, false);
    assert.equal(noEntries.get('#compare-empty').hidden, true);
    assert.equal(noEntries.get('#compare-newest-empty').hidden, true);

    const allUnread = fixture(undefined, {runReads: true});
    allUnread.run(`byokMode = true; api = {...api, getByokRuns: () => [
      {run_id: ${JSON.stringify(opener)}, topic: 'only'},
      {run_id: ${JSON.stringify(unread)}, topic: 'unread'}]}`);
    const unreadPicking = openPicker(allUnread);
    allUnread.respond(0, {detail: 'temporarily unreadable'}, 503);
    await unreadPicking;
    assert.equal(allUnread.get('#compare-tab-empty').hidden, false);
    assert.equal(allUnread.get('#compare-empty').hidden, true);
    assert.equal(allUnread.get('#compare-newest-empty').hidden, true);
    assert.equal(allUnread.get('#compare-older-error').hidden, false);
    assert.equal(allUnread.get('#compare-older-error').textContent, 'compare_tab_unread');

    const account = fixture(undefined, {runReads: true});
    account.run(`byokMode = true; accountMode = true;
      api = {...api, getByokRuns: () => ${JSON.stringify(entries)}}`);
    const accountPicking = openPicker(account);
    assert.ok(!account.requests.some((request) => /^\/api\/runs\/[^?]/.test(request.url)));
    assert.equal(account.requests[0].url, '/api/runs?limit=200');
    account.respond(0, {total: 2, runs: [
      {run_id: opener, state: 'completed'},
      {run_id: other, state: 'completed', topic: 'server history'},
    ]});
    await accountPicking;
    assert.deepEqual(account.get('#compare-choices').children
      .map((item) => item.children[0].dataset.runId), [other]);
    assert.equal(account.get('#compare-tab-empty').hidden, true);
    assert.equal(account.get('#compare-older-error').hidden, true);

    const stale = fixture(undefined, {runReads: true});
    stale.run(`byokMode = true; api = {...api, getByokRuns: () => ${JSON.stringify(entries.slice(0, 3))}}`);
    const abandoned = openPicker(stale);
    stale.get('#compare-cancel').listeners.click();
    stale.respond(0, {state: 'completed', topic: 'the other'});
    await abandoned;
    assert.equal(stale.get('#compare-dialog').open, false);
    assert.equal(stale.get('#compare-choices').children.length, 0);
  },
  async compare_pick_older() {
    // A full first page can contain no usable run while an older page does.
    const markup = fs.readFileSync(new URL('../../web/index.html', import.meta.url), 'utf8');
    assert.match(markup, /<p class="empty-note" id="compare-older-error" role="status" hidden><\/p>/);
    assert.match(markup, /id="compare-newest-empty" hidden data-i18n="compare_no_newest"/);
    const opener = '20261130T120000Z-opener';
    const olderId = '20261101T120000Z-older';
    const newestPage = (runId = opener) => [
      { run_id: runId, state: 'completed', topic: 'the opener' },
      ...Array.from({length: 199}, (_, i) => ({run_id: `${runId}-failed-${i}`, state: 'failed'})),
    ];
    const openPicker = (f, runId) => {
      f.run(`activeRunId = ${JSON.stringify(runId)}; paintActions("completed")`);
      return byId(f.get('#run-actions'), 'run-compare').listeners.click();
    };

    const f = fixture();
    f.run('globalThis.compared = null; openCompare = (a, b) => { compared = [a, b]; }');
    const opening = openPicker(f, opener);
    f.respond(0, {total: 201, runs: newestPage()});
    await opening;
    const older = f.get('#compare-older');
    assert.equal(f.get('#compare-choices').children.length, 0);
    assert.equal(f.get('#compare-empty').hidden, true, 'The history has not been exhausted');
    assert.equal(f.get('#compare-newest-empty').hidden, false, 'The dialog explains why only the older-page action is shown');
    assert.equal(older.hidden, false);
    const loading = older.listeners.click();
    older.listeners.click();
    assert.equal(older.disabled, true);
    assert.equal(f.requests.length, 2, 'Repeated clicks while loading send one older-page read');
    assert.equal(f.requests[1].url, '/api/runs?limit=200&offset=200');
    f.respond(1, {total: 201, runs: [
      {run_id: olderId, state: 'completed', topic: 'the older finished run'},
    ]});
    await loading;
    const choice = f.get('#compare-choices').children[0].children[0];
    assert.equal(choice.dataset.runId, olderId);
    assert.equal(f.get('#compare-newest-empty').hidden, true);
    assert.equal(older.hidden, true, 'The button leaves when every history row was read');
    assert.equal(f.run('document.activeElement.dataset.runId'), olderId, 'The newly added choice receives focus');
    choice.listeners.click();
    assert.equal(JSON.stringify(f.run('compared')), JSON.stringify([opener, olderId]));

    // A genuinely short history uses the existing final empty state.
    const short = fixture();
    const shortOpening = openPicker(short, 'short-opener');
    short.respond(0, {total: 2, runs: [
      {run_id: 'short-opener', state: 'completed'},
      {run_id: 'short-failed', state: 'failed'},
    ]});
    await shortOpening;
    assert.equal(short.get('#compare-empty').hidden, false);
    assert.equal(short.get('#compare-newest-empty').hidden, true);
    assert.equal(short.get('#compare-older').hidden, true);

    // A short page is not the end while the total counts more (the server can
    // skip an unreadable run it still counts); an empty older page ends it.
    const skipped = fixture();
    const skippedOpening = openPicker(skipped, 'skipped-opener');
    skipped.respond(0, {total: 250, runs: [
      {run_id: 'skipped-opener', state: 'completed'},
      {run_id: 'skipped-failed', state: 'failed'},
    ]});
    await skippedOpening;
    assert.equal(skipped.get('#compare-older').hidden, false);
    assert.equal(skipped.get('#compare-empty').hidden, true);
    const skippedOlder = skipped.get('#compare-older').listeners.click();
    assert.equal(skipped.requests[1].url, '/api/runs?limit=200&offset=2');
    skipped.respond(1, {total: 250, runs: []});
    await skippedOlder;
    assert.equal(skipped.get('#compare-older').hidden, true);
    assert.equal(skipped.get('#compare-empty').hidden, false);

    // A failed older read leaves the dialog and its retry in place.
    const retry = fixture();
    const retryOpening = openPicker(retry, 'retry-opener');
    retry.respond(0, {total: 201, runs: newestPage('retry-opener')});
    await retryOpening;
    const firstTry = retry.get('#compare-older').listeners.click();
    retry.requests[1].reject(new Error('offline'));
    await firstTry;
    assert.equal(retry.get('#compare-dialog').open, true);
    assert.equal(retry.get('#compare-older').hidden, false);
    assert.equal(retry.get('#compare-older').disabled, false);
    assert.equal(retry.get('#toasts').children.length, 0, 'A modal error is not sent behind the top layer');
    assert.equal(retry.get('#compare-older-error').hidden, false);
    assert.equal(retry.get('#compare-older-error').textContent, 'msg_network');
    assert.equal(retry.run('document.activeElement === document.querySelector("#compare-older")'), true);
    const secondTry = retry.get('#compare-older').listeners.click();
    assert.equal(retry.get('#compare-older-error').hidden, true, 'Retry clears the previous error immediately');
    assert.equal(retry.requests[2].url, '/api/runs?limit=200&offset=200', 'A failed page does not advance the offset');
    retry.respond(2, {total: 201, runs: [{run_id: 'retry-older', state: 'completed'}]});
    await secondTry;
    assert.equal(retry.get('#compare-choices').children[0].children[0].dataset.runId, 'retry-older');
    assert.equal(retry.get('#compare-older-error').hidden, true);

    // Reopening also clears an inline error before the new first page answers.
    const reopenError = fixture();
    const reopenErrorFirst = openPicker(reopenError, 'error-A');
    reopenError.respond(0, {total: 201, runs: newestPage('error-A')});
    await reopenErrorFirst;
    const failedOlder = reopenError.get('#compare-older').listeners.click();
    reopenError.requests[1].reject(new Error('offline again'));
    await failedOlder;
    assert.equal(reopenError.get('#compare-older-error').hidden, false);
    reopenError.get('#compare-cancel').listeners.click();
    const reopenErrorSecond = openPicker(reopenError, 'error-B');
    assert.equal(reopenError.get('#compare-older-error').hidden, true);
    reopenError.respond(2, {total: 1, runs: [{run_id: 'error-B', state: 'completed'}]});
    await reopenErrorSecond;

    // Deleting a row behind the first page shifts the next unread row backward.
    const shrunk = fixture();
    const shrunkOpening = openPicker(shrunk, 'shrink-opener');
    shrunk.respond(0, {total: 201, runs: newestPage('shrink-opener')});
    await shrunkOpening;
    const missedBoundary = shrunk.get('#compare-older').listeners.click();
    shrunk.respond(1, {total: 200, runs: []});
    await missedBoundary;
    assert.equal(shrunk.get('#compare-older').hidden, false, 'A shrink gets one boundary re-read');
    const boundaryRetry = shrunk.get('#compare-older').listeners.click();
    assert.equal(shrunk.requests[2].url, '/api/runs?limit=200&offset=199');
    shrunk.respond(2, {total: 200, runs: [{run_id: 'shifted-older', state: 'completed'}]});
    await boundaryRetry;
    assert.equal(shrunk.get('#compare-choices').children[0].children[0].dataset.runId, 'shifted-older');
    assert.equal(shrunk.get('#compare-older').hidden, true);

    // A malformed older reply is a failed read, not proof of exhaustion. It
    // keeps the dialog and same-offset retry in place, as a network failure does.
    const nullOlder = fixture();
    const nullOlderOpening = openPicker(nullOlder, 'null-older-opener');
    nullOlder.respond(0, {total: 201, runs: newestPage('null-older-opener')});
    await nullOlderOpening;
    const nullOlderPage = nullOlder.get('#compare-older').listeners.click();
    nullOlder.respond(1, null);
    await nullOlderPage;
    assert.equal(nullOlder.get('#compare-dialog').open, true);
    assert.equal(nullOlder.get('#compare-older').hidden, false);
    assert.equal(nullOlder.get('#compare-older').disabled, false);
    assert.equal(nullOlder.get('#compare-older-error').hidden, false);
    const nullOlderRetry = nullOlder.get('#compare-older').listeners.click();
    assert.equal(nullOlder.requests[2].url, '/api/runs?limit=200&offset=200',
      'A malformed page does not advance the offset');
    nullOlder.respond(2, {total: 201, runs: [{run_id: 'null-retry-older', state: 'completed'}]});
    await nullOlderRetry;
    assert.equal(nullOlder.get('#compare-choices').children[0].children[0].dataset.runId, 'null-retry-older');
    assert.equal(nullOlder.get('#compare-older-error').hidden, true);

    // A first-page null follows the existing first-read close-and-report path.
    const nullFirst = fixture();
    const nullFirstOpening = openPicker(nullFirst, 'null-first-opener');
    nullFirst.respond(0, null);
    await nullFirstOpening;
    assert.equal(nullFirst.get('#compare-dialog').open, false);
    assert.equal(nullFirst.get('#toasts').children.length, 1);

    // The API accepts offset 100000 but no greater one.
    const capped = fixture();
    const cappedOpening = openPicker(capped, 'cap-opener');
    capped.respond(0, {total: 100001, runs: newestPage('cap-opener')});
    await cappedOpening;
    capped.run('comparePage.rowsRead = 99800');
    const capPage = capped.get('#compare-older').listeners.click();
    assert.equal(capped.requests[1].url, '/api/runs?limit=200&offset=99800');
    capped.respond(1, {total: 100001, runs: Array.from({length: 200}, (_, i) => ({run_id: `cap-${i}`, state: 'failed'}))});
    await capPage;
    assert.equal(capped.get('#compare-older').hidden, false, 'The accepted offset 100000 is still offered');
    const finalCapPage = capped.get('#compare-older').listeners.click();
    assert.equal(capped.requests[2].url, '/api/runs?limit=200&offset=100000');
    capped.respond(2, {total: 100001, runs: [{run_id: 'cap-final', state: 'failed'}]});
    await finalCapPage;
    assert.equal(capped.get('#compare-older').hidden, true, 'The final accepted offset exhausts the history');

    const overCap = fixture();
    const overCapOpening = openPicker(overCap, 'over-cap-opener');
    overCap.respond(0, {total: 100101, runs: newestPage('over-cap-opener')});
    await overCapOpening;
    overCap.run('comparePage.rowsRead = 99900');
    const overCapPage = overCap.get('#compare-older').listeners.click();
    assert.equal(overCap.requests[1].url, '/api/runs?limit=200&offset=99900');
    overCap.respond(1, {total: 100101, runs: Array.from({length: 200}, (_, i) => ({run_id: `over-cap-${i}`, state: 'failed'}))});
    await overCapPage;
    assert.equal(overCap.get('#compare-older').hidden, true, 'No rejected offset above 100000 is offered');

    // A page from a closed opening cannot enter the picker after it reopens.
    const reopened = fixture();
    const fromA = openPicker(reopened, 'run-A');
    reopened.respond(0, {total: 201, runs: newestPage('run-A')});
    await fromA;
    const oldPage = reopened.get('#compare-older').listeners.click();
    reopened.get('#compare-cancel').listeners.click();
    const fromB = openPicker(reopened, 'run-B');
    reopened.respond(1, {total: 201, runs: [{run_id: 'run-A-older', state: 'completed'}]});
    await oldPage;
    assert.equal(reopened.get('#compare-dialog').open, true);
    assert.equal(reopened.get('#compare-choices').children.length, 0);
    assert.equal(reopened.get('#compare-older').hidden, true, 'B is still waiting for its own first page');
    reopened.respond(2, {total: 1, runs: [{run_id: 'run-B', state: 'completed'}]});
    await fromB;
    assert.equal(reopened.get('#compare-empty').hidden, false);

    // A run repeated across page boundaries is rendered once.
    const repeats = fixture();
    const repeatOpening = openPicker(repeats, 'repeat-opener');
    repeats.respond(0, {total: 202, runs: [
      {run_id: 'repeat-opener', state: 'completed'},
      {run_id: 'repeat-choice', state: 'completed'},
      ...Array.from({length: 198}, (_, i) => ({run_id: `repeat-failed-${i}`, state: 'failed'})),
    ]});
    await repeatOpening;
    const repeatPage = repeats.get('#compare-older').listeners.click();
    assert.equal(repeats.requests[1].url, '/api/runs?limit=200&offset=200');
    repeats.respond(1, {total: 202, runs: [
      {run_id: 'repeat-choice', state: 'completed'},
      {run_id: 'new-choice', state: 'completed'},
    ]});
    await repeatPage;
    assert.deepEqual(repeats.get('#compare-choices').children.map((item) => item.children[0].dataset.runId),
      ['repeat-choice', 'new-choice']);
    assert.equal(repeats.run('document.activeElement.dataset.runId'), 'new-choice');
  },
  async compare_pick_reopened() {
    // A reply from an earlier opening must not populate or close the current picker.
    const runs = (prefix) => ({ total: 2, runs: [
      { run_id: prefix, state: 'completed', topic: `${prefix} topic` },
      { run_id: `${prefix}-choice`, state: 'completed', topic: `${prefix} choice` },
    ] });
    const openPicker = (f, runId) => {
      f.run(`activeRunId = ${JSON.stringify(runId)}; paintActions("completed")`);
      return byId(f.get('#run-actions'), 'run-compare').listeners.click();
    };

    const f = fixture();
    f.run('globalThis.compared = []; openCompare = (a, b) => { compared.push([a, b]); }');
    const fromA = openPicker(f, 'run-A');
    f.get('#compare-cancel').listeners.click();
    const fromB = openPicker(f, 'run-B');
    f.respond(0, runs('run-A'));
    await fromA;
    assert.equal(f.get('#compare-dialog').open, true, "A's reply must not close B's picker");
    assert.equal(f.get('#compare-choices').children.length, 0, "A's choices must not enter B's picker");
    f.respond(1, runs('run-B'));
    await fromB;
    const choices = f.get('#compare-choices').children;
    assert.equal(choices.length, 1, "B's eligible choice appears exactly once");
    choices[0].children[0].listeners.click();
    assert.equal(JSON.stringify(f.run('compared')), JSON.stringify([['run-B', 'run-B-choice']]));

    const failed = fixture();
    const oldFailure = openPicker(failed, 'run-A');
    failed.get('#compare-cancel').listeners.click();
    const current = openPicker(failed, 'run-B');
    failed.respond(0, { detail: 'old failure' }, 500);
    await oldFailure;
    assert.equal(failed.get('#compare-dialog').open, true, "A's error must not close B's picker");
    assert.equal(failed.get('#compare-choices').children.length, 0);
    assert.equal(failed.get('#toasts').children.length, 0, "A's error must not toast in B's picker");
    failed.respond(1, runs('run-B'));
    await current;
    assert.equal(failed.get('#compare-choices').children.length, 1, "B's reply still fills its picker");

    // Closed and not reopened: the late reply fills nothing and opens nothing.
    const closed = fixture();
    const abandoned = openPicker(closed, 'run-A');
    closed.get('#compare-cancel').listeners.click();
    closed.respond(0, runs('run-A'));
    await abandoned;
    assert.equal(closed.get('#compare-dialog').open, false);
    assert.equal(closed.get('#compare-choices').children.length, 0, 'A closed picker takes no late choices');
    const closedFailure = openPicker(closed, 'run-A');
    closed.get('#compare-cancel').listeners.click();
    closed.respond(1, { detail: 'late failure' }, 500);
    await closedFailure;
    assert.equal(closed.get('#toasts').children.length, 0, 'A closed picker reports no late error');

    // The current, still-open opening's own failure still closes it and says so.
    const own = fixture();
    const only = openPicker(own, 'run-A');
    own.respond(0, { detail: 'own failure' }, 500);
    await only;
    assert.equal(own.get('#compare-dialog').open, false);
    assert.equal(own.get('#toasts').children.length, 1, "The current opening's error is shown");
  },
  async failed_run_context() {
    // A topic edit must leave the saved decision intact all the way to the new POST.
    const f = fixture();
    const context = {
      asset_description: "Membrane prototype", target_application: "Reclaim process water",
      decision_owner: "Plant manager", decision_type: "Fund a pilot?",
      jurisdiction: "Australia", time_horizon: "Next quarter", constraints: "Existing plant",
      success_criteria: "Meet the discharge target", success_criteria_authority: "owner_approved",
    };
    const kind = process.argv[3];
    const saved = kind === "full" ? context : kind === "partial" ? {decision_owner: context.decision_owner} : null;
    const status = saved ? "available" : kind === "empty" ? "empty" : "unavailable";
    f.run(`for (const name of ${JSON.stringify(Object.keys(context))}) {
      decisionContextInputs.push({dataset: {contextField: name}, value: "unrelated draft", dispatchEvent() {}});
    }
    activeRunId = "failed-fixture";
    paintActions("failed", null, true, {saved_decision_context: ${JSON.stringify({status, context: saved})}});`);
    f.get("#run-title").textContent = "Narrow membrane topic";
    f.get("#run-actions").children.find(el => el.id === "run-again").listeners.click();
    f.topic("Broader membrane topic");
    assert.equal(f.requests.length, 0, "Editing starts no plan or run");
    const submitted = f.submit();
    assert.equal(f.requests.length, 1);
    const body = JSON.parse(f.requests[0].options.body);
    assert.deepEqual(body.decision_context, saved);
    assert.equal(body.topic, "Broader membrane topic");
    f.respond(0, {run_id: "new-run", topic: body.topic}, 202);
    await submitted;
  },
  async rerun_restores_request() {
    // Only a failed run's request came back: a finished one, run again, had
    // lost its decision, language and profile without a word.
    const state = process.argv[3];
    const f = fixture();
    f.run(`for (const name of ["asset_description", "decision_owner"]) {
      decisionContextInputs.push({dataset: {contextField: name}, value: "unrelated draft", dispatchEvent() {}});
    }`);
    const language = f.get("#language"), profile = f.get("#profile"), note = f.get("#rerun-note");
    // A select that is given a value it has no option for reads back as "".
    for (const [select, offered] of [[language, ["Chinese", "Traditional Chinese", "Japanese"]], [profile, ["biomedical"]]]) {
      let value = "";
      Object.defineProperty(select, "value", { get: () => value, set: (next) => { value = offered.includes(next) ? next : ""; } });
    }
    const again = (facts, canModify = true) => {
      f.run(`activeRunId = "ended-fixture"; paintActions(${JSON.stringify(state)}, null, ${canModify}, ${JSON.stringify(facts)});`);
      f.get("#run-title").textContent = "Membrane topic";
      const button = byId(f.get("#run-actions"), "run-again");
      assert.equal(button.title, canModify ? "run_again_own_title" : "run_again_title");
      f.get("#decision-context").open = false;
      button.listeners.click();
      assert.equal(f.requests.length, 0, "Filling the composer starts nothing");
      return f.run("readDecisionContext()");
    };
    const context = { asset_description: "Membrane prototype", decision_owner: "Plant manager" };
    const chosen = (value) => ({ status: "chosen", value });
    const automatic = { status: "automatic", value: null }, unavailable = { status: "unavailable", value: null };
    const full = { saved_decision_context: { status: "available", context }, saved_language: chosen("Japanese"),
      saved_weight_profile: chosen("biomedical"), saved_with_paper: false, started_with_search_plan: false };

    assert.deepEqual({ ...again(full) }, context);
    assert.equal(f.get("#topic").value, "Membrane topic");
    assert.equal(f.get("#decision-context").open, true);
    assert.deepEqual([language.value, profile.value], ["Japanese", "biomedical"]);
    assert.equal(note.hidden, true, "Nothing was left out");

    // The API takes the language by either name, and the form has one of them.
    again({ ...full, saved_language: chosen("Simplified Chinese") });
    assert.equal(language.value, "Chinese");
    assert.equal(note.hidden, true);
    again({ ...full, saved_language: chosen("Traditional Chinese") });
    assert.equal(language.value, "Traditional Chinese");
    assert.equal(note.hidden, true);

    // Started without a context, on automatic: a brief again, and said as one.
    const none = { status: "empty", context: null };
    assert.equal(again({ ...full, saved_decision_context: none, saved_language: automatic, saved_weight_profile: automatic }), null);
    assert.deepEqual([language.value, profile.value], ["", ""]);
    assert.equal(f.get("#decision-context").open, state === "failed");
    assert.equal(note.hidden, true);
    again({ ...full, saved_decision_context: none });
    assert.deepEqual([language.value, profile.value], ["Japanese", "biomedical"], "A brief keeps its language and profile");

    // The paper and the confirmed search plan stay behind, and that is said.
    again({ ...full, saved_with_paper: true, started_with_search_plan: true });
    assert.equal(note.hidden, false);
    assert.equal(note.textContent, "rerun_paper_left rerun_plan_left");

    // Not saved, or not one of the form's options: automatic, and said.
    again({ ...full, saved_decision_context: { status: "unavailable", context: null },
      saved_language: unavailable, saved_weight_profile: chosen("retired_profile") });
    assert.equal(f.get("#decision-context").open, true, "That it could not be restored is said inside");
    assert.equal(f.get("#decision-context-status").dataset.retryStatus, "unavailable");
    assert.deepEqual([language.value, profile.value], ["", ""]);
    assert.equal(note.textContent, "rerun_language_unset rerun_profile_unset");

    // Someone else's run gives its topic alone, and nothing of the last one.
    again({ ...full, saved_with_paper: true });
    assert.equal(again({}, false), null);
    assert.deepEqual([language.value, profile.value, note.textContent], ["", "", ""]);
    assert.equal(note.hidden, true);
  },
  async run_reuse() {
    // A finished run offers its topic again and its address; neither sends anything.
    const kind = process.argv[3];
    const f = fixture();
    f.run('activeRunId = "20261106T000000Z-reuse"');
    f.get('#run-title').textContent = 'hyperloop for freight';
    const legacy = kind === 'fallback' || kind === 'refused' || kind === 'throws';
    if (legacy) {
      // A browser that refuses the page's own write to the clipboard, as the
      // one inside a chat app does. The older way is there; whether it works
      // is the browser's to say.
      f.run('globalThis.navigator = { clipboard: { writeText: async () => { throw new Error("NotAllowedError"); } } }');
    } else if (kind !== 'blocked') {
      f.run('globalThis.navigator = { clipboard: { writeText: async (text) => { recordCopy(text); } } }; globalThis.recordCopy = null');
    }
    const state = kind === 'running' ? 'running' : 'failed';
    f.run(`paintActions(${JSON.stringify(state)})`);
    const buttons = f.get('#run-actions').children.flatMap((el) => [el, ...el.children]);
    const byId = (id) => buttons.find((button) => button.id === id);
    const copy = byId('run-copy-link');
    assert.ok(copy, 'A run can be shared while it runs and after it ends');
    assert.equal(copy.textContent, 'copy_link');
    if (kind === 'running') {
      assert.equal(byId('run-again'), undefined, 'A run still going is not offered again');
      return;
    }
    const again = byId('run-again');
    assert.equal(again.textContent, 'run_again');
    const compare = byId('run-compare');
    assert.equal(compare.textContent, 'compare', 'A finished run can be put beside another');
    assert.equal([...buttons].indexOf(compare), [...buttons].indexOf(again) + 1);
    f.get('#topic').value = 'something half typed';
    again.listeners.click();
    assert.equal(f.get('#topic').value, 'hyperloop for freight');
    assert.equal(f.get('#pane-compose').hidden, false);
    assert.equal(f.get('#pane-run').hidden, true);
    assert.equal(f.requests.length, 0, 'Filling the composer starts nothing');

    if (kind === 'blocked') {
      // Neither way exists here. Nothing is claimed, and nothing is thrown.
      await copy.listeners.click();
      assert.equal(f.get('#toasts').children.at(-1).textContent, 'msg_link_copy_failed');
    } else if (legacy) {
      f.run(`globalThis.fields = []; globalThis.commands = []; globalThis.refocused = 0;
        const copyButton = document.querySelector("#run-actions").children.find((button) => button.id === "run-copy-link");
        copyButton.focus = () => { refocused += 1; document.activeElement = copyButton; };
        document.activeElement = copyButton;
        document.body = { append: (field) => {
          field.select = () => { field.selected = true; document.activeElement = field; };
          field.setSelectionRange = (from, to) => { field.range = [from, to]; };
          field.remove = () => {
            field.removed = true;
            if (document.activeElement === field) document.activeElement = document.body;
          };
          fields.push(field);
        } };
        document.execCommand = (command) => {
          commands.push([command, fields.at(-1).value, fields.at(-1).selected === true, fields.at(-1).removed === true]);
          ${kind === 'throws' ? 'throw new Error("CopyBlocked");' : `return ${kind === 'fallback'};`}
        };`);
      f.run('location.origin = "https://example.test"');
      await copy.listeners.click();
      const link = 'https://example.test/run/20261106T000000Z-reuse';
      // Copied while the field held the link and was selected, and before it was taken away.
      // Compared as text: the arrays were made in the page's own realm.
      assert.equal(JSON.stringify(f.run('commands')), JSON.stringify([['copy', link, true, false]]));
      const field = f.run('fields')[0];
      assert.equal(JSON.stringify(field.range), JSON.stringify([0, link.length]));
      assert.equal(field.removed, true, 'The field does not stay in the page, copied or not');
      assert.equal(f.run('fields').length, 1);
      assert.equal(f.run('refocused'), 1, 'Focus goes back to where it was');
      assert.equal(
        f.run('document.activeElement === document.querySelector("#run-actions").children.find((button) => button.id === "run-copy-link")'),
        true,
        'Focus returns to the Copy link button',
      );
      // What the browser said is what the reader is told.
      assert.equal(f.get('#toasts').children.at(-1).textContent,
        kind === 'fallback' ? 'msg_link_copied' : 'msg_link_copy_failed');
    } else {
      f.run('recordCopy = (text) => { copiedLink = text; }; globalThis.copiedLink = null');
      f.run('location.origin = "https://example.test"');
      await copy.listeners.click();
      assert.equal(f.run('copiedLink'), 'https://example.test/run/20261106T000000Z-reuse',
        'The link is to the run the button was drawn for, even after the view moved on');
      assert.equal(f.get('#toasts').children.at(-1).textContent, 'msg_link_copied');
    }
    assert.equal(f.requests.length, 0);
  },
  async attach_paper_reopen() {
    const f = fixture();
    let pickerClicks = 0;
    const pdfInput = f.get("#pdf-input");
    pdfInput.click = () => { pickerClicks += 1; };

    // Initial attachment via normal upload path.
    const firstUpload = f.upload();
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].url, "/api/papers");
    f.respond(0, { paper_id: "paper-1", title: "First paper", commercialization_topic: "First topic" });
    await firstUpload;
    assert.equal(f.run("attachedPaper?.paper_id"), "paper-1");
    assert.equal(f.get("#attachment").hidden, false);
    assert.equal(f.get("#attach-btn").dataset.active, "true");

    // Clicking attach again opens the picker; canceling keeps the paper selected with zero new requests.
    pdfInput.value = "C:\\fakepath\\fixture.pdf";
    f.get("#attach-btn").listeners.click();
    assert.equal(pickerClicks, 1, "Attach control should open the PDF picker when a paper is already attached");
    assert.equal(pdfInput.value, "", "Reset input value so re-picking the same file still fires change");
    assert.equal(f.run("attachedPaper?.paper_id"), "paper-1");
    assert.equal(f.get("#attachment").hidden, false);
    assert.equal(f.get("#attach-btn").dataset.active, "true");
    assert.equal(f.requests.length, 1, "Canceling the picker must not trigger any extraction request");

    // Choosing a replacement file follows the normal upload path once.
    f.get("#attach-btn").listeners.click();
    assert.equal(pickerClicks, 2);
    pdfInput.files = [new File(["%PDF-second"], "second.pdf", { type: "application/pdf" })];
    const replacement = pdfInput.listeners.change();
    assert.equal(f.requests.length, 2, "Selecting a replacement file should send one upload request");
    assert.equal(f.requests[1].url, "/api/papers");
    f.respond(1, { paper_id: "paper-2", title: "Second paper" });
    await replacement;
    assert.equal(f.run("attachedPaper?.paper_id"), "paper-2");
    assert.equal(f.get("#attachment").hidden, false);
    assert.equal(f.get("#attachment").children[0].textContent, "Second paper");

    // Explicit removal stays on the attachment row's remove button.
    const removeBtn = f.get("#attachment").children.find((el) => el.textContent === "×");
    assert.ok(removeBtn, "Attachment row should render a remove button");
    removeBtn.listeners.click();
    assert.equal(f.run("attachedPaper"), null);
    assert.equal(f.get("#attachment").hidden, true);
    assert.equal(f.get("#attach-btn").dataset.active, "false");
    assert.equal(f.requests.length, 2, "Removing an attachment sends no request");
  },
  async ended_session_mutations() {
    for (const operation of ["cancel", "delete", "resume", "start", "upload"]) {
      const f = fixture();
      f.run(`authConfig = { enabled: true }; api.setSessionToken("old");
        applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });
        activeRunId = "running-one"; sidebar.rowIndex = () => -1;
        follower = { stop() {}, poll() {} };`);
      f.get("#gate").hidden = true;
      f.get("#landing").hidden = true;
      f.topic("A valid research topic");
      let pending;
      if (operation === "cancel") {
        f.run('paintActions("running")');
        pending = f.get("#run-actions").children[0].listeners.click();
      } else if (operation === "delete") pending = f.run('handleDeleteRun("running-one", "Fixture")');
      else if (operation === "resume") pending = paintResume(f).listeners.click();
      else pending = operation === "start" ? f.submit() : f.upload();
      const before = f.get("#toasts").children.length;
      const run = f.run("activeRunId");
      f.respond(0, { detail: "Sign in, or provide a valid access code." }, 401);
      await pending;
      assert.deepEqual(f.get("#toasts").children.slice(before).map(n => n.textContent),
        [translations.msg_session_ended], operation);
      assert.equal(f.get("#gate").hidden, false, operation);
      assert.equal(api.getSessionToken(), null, operation);
      assert.equal(f.run("activeRunId"), run, operation);
      f.get("#account-email-input").value = "a@example.com";
      f.get("#account-password").value = "a sufficiently long password";
      const signingIn = f.get("#account-form").onsubmit({ preventDefault() {} });
      const login = f.requests.findIndex(r => r.url === "/api/auth/login");
      assert.ok(login >= 0, operation);
      f.respond(login, { token: "new", email: "a@example.com", verified: true, keys_saved: true });
      await signingIn;
      assert.equal(f.get("#gate").hidden, true, operation);
      assert.equal(f.run("activeRunId"), run, operation);
      assert.equal(f.requests.filter(r => r.url !== "/api/auth/login" &&
        (r.options.method === "POST" || r.options.method === "DELETE")).length, 1, operation);
      assert.equal(api.getSessionToken(), "new", operation);
    }
  },
  async session_ended_on_start() {
    const f = fixture();
    f.run(`authConfig = { enabled: true };
      api.setSessionToken("sess-live");
      applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });`);
    f.get("#gate").hidden = true;
    f.get("#landing").hidden = true;
    assert.equal(f.get("#account-badge").hidden, false);

    f.topic("Keep this topic on expired sign-in");
    const pending = f.submit();
    assert.equal(f.requests[0].url, "/api/runs");
    f.respond(0, { detail: "Sign in, or provide a valid access code." }, 401);
    await pending;

    assert.equal(api.getSessionToken(), null, "expired session token should be cleared");
    assert.equal(f.get("#account-badge").hidden, true, "account badge should hide");
    assert.equal(f.get("#gate").hidden, false, "sign-in card should open");
    assert.equal(f.get("#topic").value, "Keep this topic on expired sign-in", "typed topic should remain");
    assert.equal(f.get("#toasts").children.at(-1).textContent, "Your sign-in has ended. Sign in again to continue.");
  },
  // The body of a refusal can arrive after the person has signed in again.
  async session_ended_then_signed_in_before_the_body() {
    const settle = async () => { for (let i = 0; i < 10; i++) await new Promise((resolve) => setImmediate(resolve)); };
    const account = { email: "a@example.com", verified: true, keys_saved: true };
    const refuse = (request) => {
      let body;
      request.resolve(new Response(new ReadableStream({ start: (stream) => { body = stream; } }),
        { status: 401, headers: { "Content-Type": "application/json" } }));
      return () => {
        body.enqueue(new TextEncoder().encode(JSON.stringify({ detail: "Sign in, or provide a valid access code." })));
        body.close();
      };
    };
    for (const operation of ["run", "upload"]) {
      const f = fixture();
      const signIn = (token) => {
        f.run(`authConfig = { enabled: true };
          api.setSessionToken(${JSON.stringify(token)});
          applyAccountMode(${JSON.stringify(account)});`);
        f.get("#gate").hidden = true;
      };
      signIn("sess-old");
      f.get("#landing").hidden = true;
      f.topic("Keep this topic");
      if (operation === "upload") {
        const first = f.upload();
        f.requests.at(-1).resolve(new Response(JSON.stringify({ paper_id: "paper-1", title: "First paper" }),
          { headers: { "Content-Type": "application/json" } }));
        await first;
        assert.equal(f.run("attachedPaper?.paper_id"), "paper-1");
      }
      const toasts = f.get("#toasts").children;
      const before = toasts.length;
      const pending = operation === "run" ? f.submit() : f.upload();
      const request = f.requests.findLast(({ url }) => url === (operation === "run" ? "/api/runs" : "/api/papers"));
      const deliverBody = refuse(request);
      await settle();
      assert.equal(f.get("#gate").hidden, false, `${operation}: the card opens before the body arrives`);
      assert.deepEqual(toasts.slice(before).map((node) => node.textContent), [translations.msg_session_ended], operation);

      signIn("sess-new");
      deliverBody();
      await pending;
      await settle();
      assert.equal(api.getSessionToken(), "sess-new", `${operation}: the new session is kept`);
      assert.equal(f.run("accountMode"), true, `${operation}: the page still knows the account`);
      assert.equal(f.get("#account-badge").hidden, false, operation);
      assert.equal(f.get("#gate").hidden, true, `${operation}: the card stays closed`);
      assert.equal(toasts.length, before + 1, `${operation}: nothing is said a second time`);
      assert.equal(f.get("#topic").value, "Keep this topic", operation);
      if (operation === "upload") {
        assert.equal(f.run("attachedPaper?.paper_id"), "paper-1", "The attached paper is kept");
        assert.equal(f.get("#attachment").hidden, false);
        assert.equal(f.get("#attachment").children[0].textContent, "First paper");
      }
    }
  },
  async session_ended_on_plan_preview() {
    const f = fixture();
    f.run(`authConfig = { enabled: true };
      planPreviewEnabled = true;
      api.setSessionToken("sess-live");
      applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });`);
    f.get("#gate").hidden = true;
    f.get("#landing").hidden = true;

    f.topic("Keep this topic on preview 401");
    const pending = f.submit();
    assert.equal(f.requests[0].url, "/api/plan");
    f.respond(0, { detail: "Sign in, or provide a valid access code." }, 401);
    await pending;

    assert.equal(api.getSessionToken(), null, "expired session token should be cleared");
    assert.equal(f.get("#account-badge").hidden, true, "account badge should hide");
    assert.equal(f.get("#gate").hidden, false, "sign-in card should open");
    assert.equal(f.get("#topic").value, "Keep this topic on preview 401", "typed topic should remain");
    assert.equal(f.get("#toasts").children.length, 1, "session_ended should toast once");
    assert.equal(f.get("#toasts").children[0].textContent, translations.msg_session_ended);
  },
  // #1320: the link in the email opens in another tab, and this one went on
  // refusing a start until it was reloaded.
  async verified_in_another_tab() {
    const f = fixture();
    const account = { email: "a@example.com", verified: false, keys_saved: true, trial_runs_left: 0 };
    f.run(`authConfig = { enabled: true }; applyAccountMode(${JSON.stringify(account)})`);
    const turn = () => new Promise((resolve) => setImmediate(resolve));
    const show = (hidden = false) => {
      f.document.hidden = hidden;
      f.documentEvents.visibilitychange.forEach((handler) => handler());
    };
    const asked = () => f.requests.filter(({ url }) => url === "/api/auth/me").length;
    f.topic("Topic typed before the email was read");
    show(true);
    assert.equal(asked(), 0, "A tab that is put away asks nothing");
    show(); show();
    assert.equal(asked(), 1, "One question at a time");
    f.respond(0, account); await turn();
    assert.equal(f.get("#verify-notice").hidden, false, "Still unverified: the notice stays");
    assert.equal(f.get("#toasts").children.length, 0, "Nothing was pressed, so nothing is said");
    show();
    f.requests[1].reject(new TypeError("offline")); await turn();
    assert.equal(f.get("#verify-notice").hidden, false, "A server out of reach proves nothing");
    show();
    f.respond(2, { ...account, verified: true, trial_runs_left: 1 }); await turn();
    assert.equal(f.get("#verify-notice").hidden, true);
    assert.equal(f.run("trialPays()"), true, "The trial that waited for the address is there");
    assert.equal(f.get("#topic").value, "Topic typed before the email was read");
    show(true); show();
    assert.equal(asked(), 3, "A verified account is not asked about");
    const started = f.submit();
    assert.equal(f.requests[3].url, "/api/runs", "The start needs no further question");
    f.respond(3, { run_id: "accepted" }, 202); await started;
    assert.deepEqual(f.opened, ["accepted"]);
  },
  async verified_before_a_start() {
    const account = { email: "a@example.com", verified: false, keys_saved: true, trial_runs_left: 0 };
    const signedIn = () => {
      const f = fixture();
      f.run(`authConfig = { enabled: true }; applyAccountMode(${JSON.stringify(account)})`);
      f.topic("Pressed after the link was opened on a phone");
      return f;
    };
    for (const preview of [false, true]) {
      const f = signedIn();
      f.run(`planPreviewEnabled = ${preview}`);
      const pressed = f.submit();
      await f.submit();
      assert.deepEqual(f.requests.map(({ url }) => url), ["/api/auth/me"], "A second press asks nothing more");
      f.respond(0, { ...account, verified: true });
      while (f.requests.length < 2) await new Promise((resolve) => setImmediate(resolve));
      assert.equal(f.requests[1].url, preview ? "/api/plan" : "/api/runs");
      assert.equal(JSON.parse(f.requests[1].options.body).topic, "Pressed after the link was opened on a phone");
      assert.equal(f.get("#toasts").children.length, 0);
      f.respond(1, { detail: "busy" }, 429, "at_capacity"); await pressed;
      assert.equal(f.requests.filter(({ url }) => ["/api/plan", "/api/runs"].includes(url)).length, 1);
    }
    for (const answer of [(f) => f.respond(0, account), (f) => f.requests[0].reject(new TypeError("offline"))]) {
      const f = signedIn();
      f.run("planPreviewEnabled = true");
      const pressed = f.submit();
      answer(f); await pressed;
      assert.equal(f.requests.length, 1, "Neither a preview nor a run is requested");
      assert.equal(f.get("#toasts").children.at(-1).textContent, "msg_email_unverified");
      assert.equal(f.get("#topic").value, "Pressed after the link was opened on a phone");
      f.submit();
      assert.equal(f.requests.length, 2, "The next press asks again");
    }
    // The form stays open while the server is asked.
    const f = signedIn();
    const pressed = f.submit();
    f.topic("Another topic");
    f.respond(0, { ...account, verified: true }); await pressed;
    assert.equal(f.requests.length, 1, "A topic changed meanwhile is not started unasked");
  },
  async verified_answer_too_late() {
    const account = { email: "a@example.com", verified: false, keys_saved: true, trial_runs_left: 0 };
    const other = { ...account, email: "b@example.com" };
    for (const next of ["handleSessionEnded()", `applyAccountMode(${JSON.stringify(other)})`]) {
      const f = fixture();
      f.run(`authConfig = { enabled: true }; applyAccountMode(${JSON.stringify(account)})`);
      f.topic("Pressed by the first account");
      const pressed = f.submit();
      f.run(next);
      const said = f.get("#toasts").children.length;
      f.respond(0, { ...account, verified: true, trial_runs_left: 1 }); await pressed;
      assert.equal(f.run("accountVerified"), false, next);
      assert.equal(f.run("accountTrialLeft"), 0, next);
      assert.equal(f.requests.length, 1, "Nothing is started for whoever comes next");
      assert.equal(f.get("#toasts").children.length, said, "Nor is anything said to them");
    }
    // Verified meanwhile: an older "not yet" does not take it back.
    const f = fixture();
    f.run(`authConfig = { enabled: true }; applyAccountMode(${JSON.stringify(account)})`);
    const asked = f.run("askVerified()");
    f.run("accountVerified = true; accountTrialLeft = 1; paintVerifyNotice()");
    f.respond(0, account); await asked;
    assert.equal(f.run("accountVerified && accountTrialLeft === 1"), true);
    assert.equal(f.get("#verify-notice").hidden, true);
  },
  async email_correction_late_replies() {
    const turn = () => new Promise((resolve) => setImmediate(resolve));
    const old = {email: "old@example.com", verified: false, keys_saved: true, admin: false};
    const corrected = {...old, email: "correct@example.com"};
    const f = fixture();
    f.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(old)})`);
    f.topic("Do not clear this topic");
    const oldQuestion = f.run("askVerified()");
    f.run("showAccountSettings()");
    f.get("#settings-email").value = corrected.email;
    f.get("#settings-email-password").value = "fixture-password";
    const submit = f.get("#settings-email-form").onsubmit({preventDefault() {}});
    const mutation = f.requests.findIndex(({url}) => url === "/api/auth/email/correct");
    assert.ok(mutation >= 0);
    assert.deepEqual(JSON.parse(f.requests[mutation].options.body), {
      new_email: corrected.email, current_password: "fixture-password",
    });
    assert.equal(f.get("#settings-email-password").value, "");
    // Both replies belong to the old address, even if one says it was verified.
    f.respond(0, {...old, verified: true, admin: true}); await oldQuestion;
    f.respond(1, old); await turn();
    assert.equal(f.run("accountVerified"), false);
    f.respond(mutation, corrected, 202); await submit;
    assert.equal(f.run("accountEmail"), corrected.email);
    assert.equal(f.run("accountVerified || accountAdmin"), false);
    assert.equal(f.get("#account-email").textContent, corrected.email);
    assert.equal(f.get("#account-menu-email").textContent, corrected.email);
    assert.equal(f.get("#account-menu-button").getAttribute("aria-label"),
                 f.run(`t("account_menu_label").replace("{email}", () => ${JSON.stringify(corrected.email)})`));
    assert.equal(f.get("#settings-email-status").hidden, false);
    assert.equal(f.get("#topic").value, "Do not clear this topic");
    assert.equal(f.requests.filter(({url}) => url === "/api/auth/email/correct").length, 1);

    // A late successful correction must not replace the next account's identity.
    const g = fixture();
    g.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(old)}); showAccountSettings()`);
    g.respond(0, old); await turn();
    g.get("#settings-email").value = corrected.email;
    g.get("#settings-email-password").value = "fixture-password";
    const late = g.get("#settings-email-form").onsubmit({preventDefault() {}});
    g.run(`applyAccountMode({email: "other@example.com", verified: false, keys_saved: true}); showAccountSettings()`);
    g.respond(2, {email: "other@example.com", verified: false, keys_saved: true}); await turn();
    assert.equal(g.get("#settings-email-submit").disabled, true);
    g.respond(1, corrected, 202); await late;
    assert.equal(g.run("accountEmail"), "other@example.com");
    assert.equal(g.get("#settings-email-status").hidden, true);
    assert.equal(g.get("#settings-email-submit").disabled, false, "The next account is not left locked by the old reply");
  },
  async email_correction_reconciles_unknown_reply() {
    const turn = () => new Promise((resolve) => setImmediate(resolve));
    const old = {email: "old@example.com", verified: false, keys_saved: true};
    const corrected = {...old, email: "correct@example.com"};
    for (const network of [false, true]) {
      const f = fixture();
      f.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(old)}); showAccountSettings()`);
      f.respond(0, old); await turn();
      f.get("#settings-email").value = corrected.email;
      f.get("#settings-email-password").value = "fixture-password";
      const submit = f.get("#settings-email-form").onsubmit({preventDefault() {}});
      if (network) f.requests[1].reject(new TypeError("lost response"));
      else f.respond(1, {...corrected, verification_sent: false}, 202);
      if (network) {
        await turn();
        assert.equal(f.requests[2].url, "/api/auth/me");
        f.respond(2, corrected);
      }
      await submit;
      assert.equal(f.run("accountEmail"), corrected.email);
      if (network) {
        assert.equal(f.get("#settings-email-error").textContent, "email_correct_checked");
      } else {
        assert.equal(f.get("#settings-email-status").textContent, "email_correct_mail");
        assert.equal(f.get("#settings-email-resend").hidden, false);
        assert.deepEqual(f.requests.map(({url}) => url), ["/api/auth/me", "/api/auth/email/correct"],
                         "An explicit committed state needs no follow-up /me request");
      }
      assert.equal(f.get("#settings-email-submit").disabled, false);
      assert.equal(f.requests.filter(({url}) => url === "/api/auth/email/correct").length, 1);
    }
  },
  async email_change_late_replies() {
    const turn = () => new Promise((resolve) => setImmediate(resolve));
    const old = {email: "old@example.com", verified: true, keys_saved: true, pending_email: null};
    const pending = {...old, pending_email: "new@example.com", verification_sent: true, notice_sent: true};
    const f = fixture();
    f.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(old)}); showAccountSettings()`);
    f.topic("Keep this topic");
    f.get("#settings-change-email").value = pending.pending_email;
    f.get("#settings-change-password").value = "fixture-password";
    const sending = f.get("#settings-change-form").onsubmit({preventDefault() {}});
    assert.equal(f.requests[1].url, "/api/auth/email-change");
    assert.equal(f.get("#settings-change-password").value, "");
    f.respond(1, pending, 202); await sending;
    f.respond(0, old); await turn();
    assert.equal(f.run("accountPendingEmail"), pending.pending_email, "A stale opening read cannot erase the accepted request");
    assert.equal(f.run("accountEmail"), old.email);
    assert.equal(f.get("#topic").value, "Keep this topic");
    const cancel = f.get("#settings-change-cancel").onclick();
    f.requests[2].resolve(new Response(null, {status: 204})); await cancel;
    assert.equal(f.run("accountPendingEmail"), null);
    // A request from A cannot set pending state or disclose its address in B's panel.
    f.get("#settings-change-password").value = "fixture-password";
    const late = f.get("#settings-change-form").onsubmit({preventDefault() {}});
    f.run(`applyAccountMode({email: "other@example.com", verified: true, keys_saved: true}); showAccountSettings()`);
    f.respond(3, pending, 202); await late;
    assert.equal(f.run("accountEmail"), "other@example.com");
    assert.equal(f.run("accountPendingEmail"), null);
    assert.equal(f.get("#settings-change-status").hidden, true);
    assert.equal(f.get("#settings-change-submit").disabled, false);
    assert.equal(f.requests[4].url, "/api/auth/me");
    f.respond(4, {email: "other@example.com", verified: true, pending_email: "other-new@example.com"}); await turn();
    assert.equal(f.run("accountPendingEmail"), "other-new@example.com");
  },
  async email_change_unknown_reply() {
    const turn = () => new Promise((resolve) => setImmediate(resolve));
    const old = {email: "old@example.com", verified: true, keys_saved: true};
    const pending = {...old, pending_email: "new@example.com", verification_sent: false, notice_sent: false};
    for (const network of [false, true]) {
      const f = fixture();
      f.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(old)}); showAccountSettings()`);
      f.respond(0, old); await turn();
      f.get("#settings-change-email").value = pending.pending_email;
      f.get("#settings-change-password").value = "fixture-password";
      const sending = f.get("#settings-change-form").onsubmit({preventDefault() {}});
      if (network) {
        f.requests[1].reject(new TypeError("lost reply")); await turn();
        assert.equal(f.requests[2].url, "/api/auth/me");
        f.respond(2, pending);
      } else f.respond(1, pending, 202);
      await sending;
      assert.equal(f.run("accountPendingEmail"), pending.pending_email);
      assert.equal(f.run("accountEmail"), old.email);
      assert.equal(f.requests.filter(({url}) => url === "/api/auth/email-change").length, 1);
      assert.equal(f.get("#settings-change-submit").disabled, false);
    }
  },
  async email_taken_message() {
    const [form, language] = process.argv.slice(3);
    const said = {
      English: {
        other: "Another account already uses this email address. Choose a different one. Your address was not changed.",
        signup: "An account with this email already exists. Sign in instead.",
      },
      "Simplified Chinese": {
        other: "这个邮箱已被其他账号使用，请换一个。邮箱没有更改。",
        signup: "该邮箱已注册，请直接登录。",
      },
    }[language];
    const taken = (f, index) => f.respond(index, {detail: "The server's own words."}, 409, "email_taken");
    const account = {email: "old@example.com", verified: true, keys_saved: true};
    const f = fixture(new Map(), {language});
    if (form === "signup") {
      f.run('authConfig = {enabled: true, signup_open: true, signup: "open", access_codes: false}; showGate()');
      await new Promise((resolve) => setImmediate(resolve));
      f.get("#account-toggle").onclick();
      f.get("#account-email-input").value = "taken@example.com";
      f.get("#account-password").value = "a long enough password";
      f.get("#account-password").select = () => {};
      const sending = f.get("#account-form").onsubmit({preventDefault() {}});
      assert.equal(f.requests[0].url, "/api/auth/register");
      taken(f, 0); await sending;
      assert.equal(f.get("#account-error").textContent, said.signup, "Creating an account keeps its sentence");
      assert.equal(f.get("#account-email-input").value, "taken@example.com");
    } else if (form === "change") {
      f.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(account)}); showAccountSettings()`);
      f.get("#settings-change-email").value = "taken@example.com";
      f.get("#settings-change-password").value = "fixture-password";
      const sending = f.get("#settings-change-form").onsubmit({preventDefault() {}});
      assert.equal(f.requests[1].url, "/api/auth/email-change");
      taken(f, 1); await sending;
      assert.equal(f.get("#settings-change-error").textContent, said.other);
      assert.equal(f.get("#settings-change-error").hidden, false);
      assert.equal(f.get("#settings-change-email").value, "taken@example.com", "The typed address stays");
    } else {
      const unverified = {...account, verified: false};
      f.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(unverified)}); showAccountSettings()`);
      f.respond(0, unverified); await new Promise((resolve) => setImmediate(resolve));
      f.get("#settings-email").value = "taken@example.com";
      f.get("#settings-email-password").value = "fixture-password";
      const sending = f.get("#settings-email-form").onsubmit({preventDefault() {}});
      taken(f, 1); await sending;
      assert.equal(f.get("#settings-email-error").textContent, said.other);
      assert.equal(f.get("#settings-email").value, "taken@example.com", "The typed address stays");
    }
  },
  async email_correction_next_step() {
    const [kind, language] = process.argv.slice(3);
    const said = {
      English: {
        same: "This is already your address. Use Send again for another verification link.",
        sent: "Sent. Check your inbox, and the spam folder.",
        seconds: "Your address was not changed: a message was sent moments ago. Try again in 58 seconds.",
        second: "Your address was not changed: a message was sent moments ago. Try again in 1 second.",
        minute: "Your address was not changed: a message was sent moments ago. Try again in a minute.",
        resend: "A message was sent moments ago. Give it a minute.",
      },
      "Simplified Chinese": {
        same: "这已经是当前邮箱。需要新的验证链接时，请选择重新发送。",
        sent: "已发送。请查看收件箱和垃圾邮件文件夹。",
        seconds: "邮箱没有更正：刚刚已发过一封邮件。请在 58 秒后再试。",
        second: "邮箱没有更正：刚刚已发过一封邮件。请在 1 秒后再试。",
        minute: "邮箱没有更正：刚刚已发过一封邮件。请一分钟后再试。",
        resend: "刚刚已发过一封，请一分钟后再试。",
      },
    }[language];
    const account = {email: "old@example.com", verified: false, keys_saved: true};
    const refused = async (code, {status = 429, headers = {}, email = "correct@example.com"} = {}) => {
      const f = fixture(new Map(), {language});
      f.run(`authConfig = {enabled: true, notices: true}; applyAccountMode(${JSON.stringify(account)}); showAccountSettings()`);
      f.respond(0, account); await new Promise((resolve) => setImmediate(resolve));
      f.get("#settings-email").value = email;
      f.get("#settings-email-password").value = "fixture-password";
      const submit = f.get("#settings-email-form").onsubmit({preventDefault() {}});
      f.respond(1, {detail: "The server's own words."}, status, code, headers); await submit;
      // The same after every refusal.
      assert.equal(f.get("#settings-email-error").hidden, false);
      assert.equal(f.get("#settings-email").value, email, "The typed address stays, to be corrected or sent again");
      assert.equal(f.get("#settings-email-password").value, "");
      assert.equal(f.get("#settings-email-submit").disabled, false);
      assert.equal(f.run("accountEmail"), account.email);
      return {f, error: f.get("#settings-email-error"), resend: f.get("#settings-email-resend")};
    };
    if (kind === "same_address") {
      const {f, error, resend} = await refused("email_unchanged", {status: 422, email: account.email});
      assert.equal(error.textContent, said.same);
      assert.equal(resend.hidden, false, "The button the message names is there");
      const pressed = resend.listeners.click();
      resend.listeners.click();
      assert.equal(error.hidden, true, "The press answers the message");
      assert.deepEqual(f.requests.slice(2).map(({url}) => url), ["/api/auth/verify/resend"], "One press, one request");
      f.respond(2, null, 202); await pressed;
      assert.equal(error.hidden, true);
      assert.equal(f.get("#settings-email-status").textContent, said.sent);
      assert.equal(f.get("#settings-email-status").hidden, false);
    } else if (kind === "wait") {
      for (const [seconds, words] of [["58", said.seconds], ["1", said.second]]) {
        const {f, error, resend} = await refused("verification_cooldown", {headers: {"Retry-After": seconds}});
        assert.equal(error.textContent, words);
        assert.equal(resend.hidden, true, "Sending again has to wait as well");
        // "Send again" changes no address, so it keeps its own words.
        const pressed = f.get("#verify-resend").listeners.click();
        f.respond(2, {detail: "Wait."}, 429, "verification_cooldown", {"Retry-After": seconds}); await pressed;
        assert.equal(f.get("#toasts").children.at(-1).textContent, said.resend);
      }
    } else if (kind === "wait_unknown") {
      for (const value of [null, "", "soon", "0", "-5", "1.5", "58abc", "1e3", "NaN", "null", "9".repeat(400),
        "Wed, 30 Dec 2026 08:00:00 GMT"]) {
        const {error} = await refused("verification_cooldown", {headers: value === null ? {} : {"Retry-After": value}});
        assert.equal(error.textContent, said.minute, `Retry-After: ${value}`);
      }
    } else {
      for (const [code, status, key] of [
        ["invalid_credentials", 401, "account_error_current"], ["locked", 429, "account_error_locked"],
        ["email_change_limit", 429, "email_correct_limit"], ["invalid_email", 422, "account_error_email"],
        ["address_reserved", 403, "email_correct_reserved"], ["weak_password", 422, "email_correct_password"],
        ["email_taken", 409, "email_taken_other"], ["mail_unavailable", 503, "verify_failed"], ["rate_limited", 429, null],
      ]) {
        const {error, resend} = await refused(code, {status, headers: {"Retry-After": "58"}});
        assert.equal(error.textContent, key ? actualI18n.t(key) : "The server's own words.", code);
        assert.equal(resend.hidden, true, code);
      }
    }
  },
  async coded_401_not_session_ended() {
    const f = fixture();
    f.run(`authConfig = { enabled: true };
      api.setSessionToken("sess-still-valid");
      applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });`);
    f.get("#gate").hidden = true;
    f.get("#landing").hidden = true;

    f.topic("Coded 401 keeps session");
    const pending = f.submit();
    f.respond(0, { detail: "Add your keys." }, 401, "byok_required");
    await pending;

    assert.equal(api.getSessionToken(), "sess-still-valid", "coded 401 must not drop session");
    assert.equal(f.get("#account-badge").hidden, false, "account badge should stay visible");
    assert.equal(f.get("#gate").hidden, true, "sign-in card should not open for coded 401");
    assert.equal(f.get("#toasts").children.at(-1).textContent, "msg_byok_required");
  },
  async focus_preservation() {
    const language = process.argv[3] || "English";
    // 1. Attach keeps focus on #attach-btn while reading (aria-disabled instead of disabled)
    //    and after the paper is attached; refuses a second click while reading.
    const f = fixture(new Map(), { language });
    const attachBtn = f.get("#attach-btn");
    const pdfInput = f.get("#pdf-input");
    let pickerClicks = 0;
    pdfInput.click = () => { pickerClicks += 1; };
    attachBtn.focus();
    const upload = f.upload();
    assert.equal(attachBtn.disabled, false, "Attach stays focusable while extracting");
    assert.equal(attachBtn.getAttribute("aria-disabled"), "true", "Attach is announced unavailable while extracting");
    attachBtn.listeners.click();
    assert.equal(pickerClicks, 0, "Attach refuses a second file while extracting");
    f.respond(0, { paper_id: "p1", title: "Solid-state battery", commercialization_topic: "Battery" }, 200);
    await upload;
    assert.equal(attachBtn.getAttribute("aria-disabled"), null, "aria-disabled clears after extract");
    assert.equal(f.document.activeElement, attachBtn, "Focus stays on Attach after paper is attached");

    // 2. Remove paper moves focus back to #attach-btn.
    const removeBtn = f.get("#attachment").children.find((el) => el.textContent === "×");
    assert.ok(removeBtn, "Remove button must exist");
    removeBtn.focus();
    removeBtn.listeners.click();
    assert.equal(f.get("#attachment").hidden, true, "Attachment row hides on remove");
    assert.equal(f.document.activeElement, attachBtn, "Removing paper moves focus to Attach");

    // 3. Attach still becomes hard-disabled while submitting a run.
    f.topic("Solid-state battery");
    const sub = f.submit();
    assert.equal(attachBtn.disabled, true, "Attach stays disabled while submitting");
    assert.equal(attachBtn.getAttribute("aria-disabled"), null);
    f.respond(1, { run_id: "r1", topic: "Solid-state battery" }, 202);
    await sub;

    // 4. Focus moved elsewhere by the reader while reading a paper stays where they put it.
    const fMoved = fixture(new Map(), { language });
    const attachMoved = fMoved.get("#attach-btn");
    const topicMoved = fMoved.get("#topic");
    attachMoved.focus();
    const uploadMoved = fMoved.upload();
    topicMoved.focus();
    fMoved.respond(0, { paper_id: "p2", title: "Perovskite" }, 200);
    await uploadMoved;
    assert.equal(fMoved.document.activeElement, topicMoved, "Reader-moved focus is preserved after extract");

    // 5. Refused Resume returns focus to the current (even re-rendered) Resume button.
    const fResume = fixture(new Map(), { language });
    const firstBtn = paintResume(fResume);
    firstBtn.focus();
    const resumePending = firstBtn.listeners.click();
    // Simulate a real browser dropping focus to document.body when the button is disabled.
    fResume.document.activeElement = fResume.document.body;
    const replacementBtn = paintResume(fResume);
    fResume.respond(0, { detail: "rate limit" }, 429, "rate_limited");
    await resumePending;
    assert.equal(replacementBtn.disabled, false);
    assert.equal(fResume.document.activeElement, replacementBtn, "Refused resume returns focus to current Resume button");

    // 6. Focus moved elsewhere while Resume is pending stays where the reader put it.
    const fResumeMoved = fixture(new Map(), { language });
    const btnMoved = paintResume(fResumeMoved);
    const otherEl = fResumeMoved.get("#topic");
    btnMoved.focus();
    const resumePending2 = btnMoved.listeners.click();
    otherEl.focus();
    fResumeMoved.respond(0, { detail: "rate limit" }, 429, "rate_limited");
    await resumePending2;
    assert.equal(fResumeMoved.document.activeElement, otherEl, "Reader-moved focus is preserved after refused resume");
  },
  async topic_field_limit() {
    const f = fixture(new Map(), { language: "English" });
    const count = f.get("#topic-count");
    const live = f.get("#composer-limit-live");
    const topicEl = f.get("#topic");

    f.topic("a".repeat(240));
    assert.equal(count.textContent, "");
    assert.equal(live.textContent, "");

    f.topic("a".repeat(241));
    assert.equal(count.textContent, "241 / 300");
    assert.equal(live.textContent, "");

    f.topic("a".repeat(300));
    assert.match(count.textContent, /^300 \/ 300 · .*300/);
    assert.equal(live.textContent, "Limit of 300 characters reached; extra text was not added.");

    live.textContent = "";
    f.topic("a".repeat(300));
    assert.equal(live.textContent, "", "staying at limit must not re-announce");

    f.topic("a".repeat(290));
    assert.equal(count.textContent, "290 / 300");
    topicEl.selectionStart = 290;
    topicEl.selectionEnd = 290;
    topicEl.listeners.beforeinput({
      type: "beforeinput",
      inputType: "insertFromPaste",
      data: "b".repeat(25),
    });
    f.topic("a".repeat(290) + "b".repeat(10));
    assert.equal(live.textContent, "Limit of 300 characters reached; pasted text was cut and the rest was not added.");
    assert.match(count.textContent, /^300 \/ 300 · .*300/);
  },
  async topic_too_short() {
    const f = fixture(new Map(), { language: "English" });
    const topicEl = f.get("#topic");
    const note = f.get("#topic-short");
    const run = f.get("#run-btn");
    const english = "Write at least 3 characters, and be specific: for example, “solid-state batteries for electric vehicles”.";
    const chinese = "请至少输入 3 个字符，并写得具体一点，例如“固态电池用于电动车”。";
    const line = () => (note.hidden ? null : note.textContent);

    for (const text of ["电池", "ab", " ab "]) {
      f.topic(text);
      assert.equal(line(), english, `${JSON.stringify(text)} is told why it cannot start`);
      assert.equal(run.title, english);
      assert.equal(run.disabled, true);
      assert.equal(topicEl.getAttribute("aria-describedby"), "topic-count topic-short");
    }
    for (const text of ["", "   ", "abc", "电动车"]) {
      f.topic(text);
      assert.equal(line(), null, `${JSON.stringify(text)} shows no line`);
      assert.equal(run.title, "Run analysis  (Enter)");
      assert.equal(topicEl.getAttribute("aria-describedby"), "topic-count");
    }

    // An input method's letters are not a topic yet; what it leaves behind is.
    f.topic("");
    topicEl.listeners.compositionstart();
    f.topic("di");
    assert.equal(line(), null, "nothing appears while a word is being composed");
    f.topic("电池");
    topicEl.listeners.compositionend();
    assert.equal(line(), english);

    // The language switch repaints the receipt notice, and with it the composer.
    actualI18n.setLanguage("Simplified Chinese");
    f.run("paintPaidReceipt()");
    assert.equal(line(), chinese);
    assert.equal(run.title, chinese);
  },
  async decision_context_field_limit() {
    const makeEl = (id = "", attrs = {}) => {
      const listeners = {};
      return {
        id,
        tagName: "TEXTAREA",
        value: "",
        dataset: {},
        style: {},
        textContent: "",
        scrollHeight: 40,
        classList: { add() {}, remove() {} },
        getAttribute(name) { return attrs[name] ?? null; },
        setAttribute(name, val) { attrs[name] = String(val); },
        addEventListener(type, fn) { (listeners[type] ??= []).push(fn); },
        dispatch(type, event = {}) {
          for (const fn of listeners[type] ?? []) fn({ type, ...event });
        },
      };
    };
    const asset = makeEl("decision-asset", { maxlength: "500" });
    asset.dataset.contextField = "asset_description";
    const assetCount = makeEl("decision-asset-count");
    const live = makeEl("composer-limit-live");
    const status = makeEl("decision-context-status");
    const uiLang = makeEl("ui-lang");
    const byIdMap = new Map([
      ["#decision-asset", asset],
      ["#decision-asset-count", assetCount],
      ["#composer-limit-live", live],
      ["#decision-context-status", status],
      ["#ui-lang", uiLang],
    ]);
    globalThis.document = {
      documentElement: {},
      querySelector: (sel) => byIdMap.get(sel) ?? null,
      querySelectorAll: (sel) => (sel === "[data-context-field]" ? [asset] : []),
      getElementById: (id) => byIdMap.get(`#${id}`) ?? null,
    };
    actualI18n.setLanguage("English");
    await import(`../../web/static/js/decision_context.js?case=${Date.now()}`);

    asset.value = "x".repeat(400);
    asset.dispatch("input");
    assert.equal(assetCount.textContent, "");
    assert.equal(live.textContent, "");

    asset.value = "x".repeat(401);
    asset.dispatch("input");
    assert.equal(assetCount.textContent, "401 / 500");
    assert.equal(live.textContent, "");

    asset.value = "x".repeat(500);
    asset.dispatch("input");
    assert.equal(live.textContent, "Limit of 500 characters reached; extra text was not added.");
    assert.match(assetCount.textContent, /^500 \/ 500 · .*500/);

    live.textContent = "";
    asset.dispatch("input");
    assert.equal(live.textContent, "", "repeated input at limit must not re-announce");

    actualI18n.setLanguage("Simplified Chinese");
    uiLang.dispatch("change");
    assert.match(assetCount.textContent, /500/);

    asset.value = "x".repeat(490);
    asset.dispatch("input");
    asset.selectionStart = 490;
    asset.selectionEnd = 490;
    asset.dispatch("paste", { clipboardData: { getData: () => "y".repeat(25) } });
    asset.value = "x".repeat(490) + "y".repeat(10);
    asset.dispatch("input");
    assert.equal(live.textContent, "已达 500 字符上限，粘贴内容已截断，其余部分未添加。");
  },
  async composer_draft_persistence() {
    const store = new Map();
    const fakeStorage = {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    };
    const prevStorage = globalThis.sessionStorage;
    globalThis.sessionStorage = fakeStorage;
    try {
      // 1. Account A fills form + attaches paper -> saved under account:a@example.com without paper bytes.
      const a1 = fixture(new Map(), { language: "English" });
      a1.run('authConfig = { enabled: true }; applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });');
      a1.get("#topic").value = "Solid-state battery separator";
      a1.get("#language").value = "Chinese";
      a1.get("#profile").value = "deeptech";
      a1.run('attachedPaper = { paper_id: "p1", title: "Paper.pdf" }; paintAttachment(attachedPaper, { suggestTopic: false });');
      a1.run("syncComposer();");
      const raw = store.get("composer-draft");
      assert.ok(raw, "draft must be written to sessionStorage");
      const saved = JSON.parse(raw);
      assert.equal(saved.owner, "account:a@example.com");
      assert.equal(saved.topic, "Solid-state battery separator");
      assert.equal(saved.language, "Chinese");
      assert.equal(saved.profile, "deeptech");
      assert.equal(saved.had_paper, true);
      assert.equal("paper_id" in saved, false);

      // 2. Same account reloads -> restored, and re-attach notice is shown.
      const a2 = fixture(new Map(), { language: "English" });
      a2.run('authConfig = { enabled: true }; applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });');
      assert.equal(a2.get("#topic").value, "Solid-state battery separator");
      assert.equal(a2.get("#language").value, "Chinese");
      assert.equal(a2.get("#profile").value, "deeptech");
      assert.equal(a2.get("#rerun-note").hidden, false);
      assert.match(a2.get("#rerun-note").textContent, /Attach it again/);

      // 3. Unsigned-in visitor on an accounts deployment sees nothing.
      const anon = fixture(new Map(), { language: "English" });
      anon.run("authConfig = { enabled: true }; reconcileComposerDraft();");
      assert.equal(anon.get("#topic").value, "");

      // 4. Another account B signs in -> form is empty and A's draft is deleted.
      const b1 = fixture(new Map(), { language: "English" });
      b1.run('authConfig = { enabled: true }; applyAccountMode({ email: "b@example.com", verified: true, keys_saved: true });');
      assert.equal(b1.get("#topic").value, "");
      assert.equal(store.has("composer-draft"), false);

      // 5. Starter / prefilled topic wins over a stored draft.
      store.set("composer-draft", JSON.stringify({
        owner: "account:b@example.com", topic: "Old draft", language: "Chinese", profile: "deeptech",
        decision_context: {}, had_paper: false,
      }));
      const b2 = fixture(new Map(), { language: "English" });
      b2.get("#topic").value = "Starter topic wins";
      b2.run('authConfig = { enabled: true }; applyAccountMode({ email: "b@example.com", verified: true, keys_saved: true });');
      assert.equal(b2.get("#topic").value, "Starter topic wins");

      // 6. Throwing sessionStorage does not break the composer or show an error.
      globalThis.sessionStorage = {
        getItem() { throw new Error("SecurityError"); },
        setItem() { throw new Error("QuotaExceededError"); },
        removeItem() { throw new Error("SecurityError"); },
      };
      const broken = fixture(new Map(), { language: "English" });
      broken.run('authConfig = { enabled: true }; applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });');
      broken.get("#topic").value = "Works without storage";
      broken.run("syncComposer(); saveComposerDraft(); clearComposerDraft();");
      assert.equal(broken.get("#topic").value, "Works without storage");
      assert.equal(broken.get("#toasts").children.length, 0);
    } finally {
      globalThis.sessionStorage = prevStorage;
    }
  },
  async form_link() {
    // A link fills in the form and does nothing else (#1713).
    const store = new Map();
    const prevStorage = globalThis.sessionStorage;
    globalThis.sessionStorage = {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    };
    const signIn = 'authConfig = { enabled: true }; applyAccountMode({ email: "a@example.com", verified: true, keys_saved: true });';
    const open = (hash, pathname = "/") => {
      const f = fixture(new Map(), { language: "English" });
      f.run(`location.pathname = ${JSON.stringify(pathname)}; location.search = ""; location.hash = ${JSON.stringify(hash)};
        history.replaceState = (_state, _title, url) => { location.replaced = url; }; takeFormLink(); authConfig = { enabled: true };`);
      return f;
    };
    const filled = "Filled in from a link. Check it before you start.";
    try {
      const values = { topic: "Hydrogen & <b>salt</b> caverns", language: "French", profile: "clean_tech",
        asset_description: "Cavern model", target_application: "Seasonal storage", decision_owner: "TTO", decision_type: "License" };
      const link = `#assess?${new URLSearchParams({ ...values, paper_id: "x", constraints: "y" })}`;

      // 1. Signed out: out of the address, kept in the tab, the form untouched.
      const out = open(link);
      assert.equal(out.run("location.replaced"), "/");
      out.run("reconcileComposerDraft()");
      assert.equal(out.get("#topic").value, "");
      assert.deepEqual(JSON.parse(store.get("form-link")), values, "Only the seven names are read");

      // 2. Signed in after a reload of the tab: filled in once, then forgotten.
      const back = open("");
      back.run(signIn);
      assert.equal(back.get("#topic").value, values.topic);
      assert.equal(back.get("#language").value, "French");
      assert.equal(back.get("#profile").value, "clean_tech");
      assert.equal(back.get("#rerun-note").textContent, filled);
      assert.equal(store.has("form-link"), false);
      assert.equal(JSON.parse(store.get("composer-draft")).topic, values.topic, "A form like any other from here on");
      assert.deepEqual(back.requests.filter((r) => ["/api/plan", "/api/runs"].includes(r.url)), []);

      // 3. A form that already holds something stays as it is.
      const taken = open(`#assess?topic=Another`);
      taken.run(signIn);
      assert.equal(taken.get("#topic").value, values.topic);
      assert.equal(taken.get("#rerun-note").textContent,
        "The link's topic was not filled in, because this form already has text.");

      // 4. Nothing to fill in with, or not the start page.
      for (const [hash, path] of [["#assess", "/"], ["#assess?language=French", "/"], ["#sign-in", "/"],
        [`#assess?topic=${"x".repeat(301)}`, "/"], ["#assess?topic=Other", "/run/one"]]) {
        store.clear();
        const f = open(hash, path);
        f.get("#topic").maxLength = 300;
        f.run(signIn);
        assert.equal(f.get("#topic").value, "", hash);
        assert.equal(f.get("#language").value, "", hash);
        assert.equal(f.get("#rerun-note").hidden, true, hash);
        assert.equal(store.has("form-link"), false, hash);
      }

      // 5. An option the menu does not have is left out; the rest is filled in.
      store.clear();
      const unknown = open("#assess?topic=Salt%20caverns&language=Klingon");
      unknown.get("#language").options = [{ value: "" }, { value: "French" }];
      unknown.run(signIn);
      assert.equal(unknown.get("#topic").value, "Salt caverns");
      assert.equal(unknown.get("#language").value, "");

      // 6. In a tab that already shows the start page only the fragment
      // changes, and the page is not loaded again (#1830).
      const follow = (f, hash, pathname = "/") => {
        f.run(`location.pathname = ${JSON.stringify(pathname)}; location.hash = ${JSON.stringify(hash)}; location.replaced = null;`);
        f.windowEvents.hashchange();
        return f.run("location.replaced");
      };
      store.clear();
      const shown = open("");
      shown.run(signIn);
      assert.equal(follow(shown, link), "/");
      assert.equal(shown.get("#topic").value, values.topic);
      assert.equal(shown.get("#language").value, "French");
      assert.equal(shown.get("#rerun-note").textContent, filled);
      assert.equal(store.has("form-link"), false);
      assert.equal(follow(shown, "#assess?topic=Another"), "/");
      assert.equal(shown.get("#topic").value, values.topic, "The text in the form stays");
      assert.equal(shown.get("#rerun-note").textContent,
        "The link's topic was not filled in, because this form already has text.");
      assert.deepEqual(shown.requests.filter((r) => ["/api/plan", "/api/runs"].includes(r.url)), []);

      store.clear();
      const visitor = open("");
      visitor.run("reconcileComposerDraft()");
      assert.equal(follow(visitor, link), "/");
      assert.equal(visitor.get("#topic").value, "");
      assert.deepEqual(JSON.parse(store.get("form-link")), values, "Kept until the visitor has signed in");
      assert.equal(follow(visitor, "#sign-in"), null, "Another fragment stays in the address");
      assert.deepEqual(JSON.parse(store.get("form-link")), values, "and leaves the link's values alone");
      visitor.run(signIn);
      assert.equal(visitor.get("#topic").value, values.topic);

      store.clear();
      const elsewhere = open("");
      elsewhere.run(signIn);
      for (const [hash, path] of [["#sign-in", "/"], ["", "/"], ["#assess?topic=Other", "/run/one"]]) {
        assert.equal(follow(elsewhere, hash, path), null, hash);
        assert.equal(elsewhere.get("#topic").value, "", hash);
        assert.equal(elsewhere.get("#rerun-note").hidden, true, hash);
      }

      // 7. Without storage the values last as long as the page.
      globalThis.sessionStorage = {
        getItem() { throw new Error("SecurityError"); }, setItem() { throw new Error("QuotaExceededError"); },
        removeItem() { throw new Error("SecurityError"); },
      };
      const broken = open("#assess?topic=Salt%20caverns");
      broken.run(signIn);
      assert.equal(broken.get("#topic").value, "Salt caverns");
    } finally {
      globalThis.sessionStorage = prevStorage;
    }
  },
  // #1384: when the sidebar is off-screen on a phone or collapsed on desktop,
  // the verify-email notice appears on the start page and only one notice is unhidden.
  async verify_notice_placement() {
    const language = process.argv[3] || "English";
    const turn = () => new Promise((resolve) => setImmediate(resolve));
    const account = { email: "newuser@example.com", verified: false, keys_saved: true, trial_runs_left: 0 };

    // 1. Phone with sidebar closed: start-page notice is shown, sidebar notice is hidden.
    const f = fixture(new Map(), { language, narrow: true });
    f.run(`authConfig = { enabled: true, notices: true }; applyAccountMode(${JSON.stringify(account)})`);
    const expectedText = (email, lang = language) => {
      actualI18n.setLanguage(lang);
      return actualI18n.t("verify_notice").replace("{email}", () => email);
    };
    const assertOnly = (where) => {
      assert.equal(f.get("#verify-notice").hidden, where !== "sidebar", `sidebar hidden for ${where}`);
      assert.equal(f.get("#compose-verify-notice").hidden, where !== "compose", `compose hidden for ${where}`);
      assert.equal(f.get("#verify-correct").hidden, where !== "sidebar", `sidebar correct link for ${where}`);
      assert.equal(f.get("#compose-verify-correct").hidden, where !== "compose", `compose correct link for ${where}`);
    };
    assertOnly("compose");
    assert.equal(f.get("#compose-verify-text").textContent, expectedText(account.email));

    // 2. Opening and closing the phone sidebar toggles which notice is active.
    f.get("#collapse-btn").listeners.click();
    assertOnly("sidebar");
    f.get("#collapse-btn").listeners.click();
    assertOnly("compose");

    // 3. Resizing to desktop with open sidebar moves it to the sidebar; collapsing moves it back.
    f.setNarrow(false);
    assertOnly("sidebar");
    f.get("#collapse-btn").listeners.click();
    assertOnly("compose");
    f.get("#collapse-btn").listeners.click();
    assertOnly("sidebar");
    f.setNarrow(true);
    assertOnly("compose");

    // 4. Start-page "Send again" sends one request even if clicked twice or if sidebar opens mid-flight.
    const resent = f.get("#compose-verify-resend").listeners.click();
    f.get("#compose-verify-resend").listeners.click();
    f.get("#collapse-btn").listeners.click();
    f.get("#verify-resend").listeners.click();
    assert.deepEqual(f.requests.map(({ url }) => url), ["/api/auth/verify/resend"]);
    assert.equal(f.get("#compose-verify-resend").disabled, true);
    assert.equal(f.get("#verify-resend").disabled, true);
    f.respond(0, null, 202);
    await resent;
    assert.equal(f.get("#compose-verify-resend").disabled, false);
    assert.equal(f.get("#verify-resend").disabled, false);
    f.get("#collapse-btn").listeners.click();
    assertOnly("compose");

    // 5. Start-page "Wrong address? Change it" opens Account settings focused on #settings-email.
    f.get("#compose-verify-correct").listeners.click();
    assert.equal(f.get("#gate").hidden, false);
    assert.equal(f.get("#account-settings").hidden, false);
    assert.equal(f.get("#settings-email").value, account.email);
    assert.equal(f.document.activeElement, f.get("#settings-email"));
    f.get("#settings-close").onclick();

    // 6. Language switch and email correction update both notices together.
    const otherLang = language === "English" ? "Simplified Chinese" : "English";
    f.get("#ui-lang").value = otherLang;
    f.get("#ui-lang").listeners.change();
    assert.equal(f.get("#compose-verify-text").textContent, expectedText(account.email, otherLang));
    assert.equal(f.get("#verify-text").textContent, expectedText(account.email, otherLang));
    f.get("#ui-lang").value = language;
    f.get("#ui-lang").listeners.change();
    f.run(`syncAccountEmail(${JSON.stringify({ ...account, email: "fixed@example.com" })})`);
    assert.equal(f.get("#compose-verify-text").textContent, expectedText("fixed@example.com"));
    assert.equal(f.get("#verify-text").textContent, expectedText("fixed@example.com"));

    // 7. Start button refusal names the Send again control, never a hidden sidebar.
    f.topic("Solid-state battery electrolyte");
    const blocked = f.submit();
    const meIdx = f.requests.length - 1;
    assert.equal(f.requests[meIdx].url, "/api/auth/me");
    f.respond(meIdx, { ...account, email: "fixed@example.com" });
    await blocked;
    const refusal = f.get("#toasts").children.at(-1).textContent;
    if (language === "English") {
      assert.match(refusal, /Send again/);
      assert.doesNotMatch(refusal, /sidebar/i);
    } else {
      assert.match(refusal, /重新发送/);
      assert.doesNotMatch(refusal, /侧栏/);
    }

    // 8. Deployment without mail notices keeps "Wrong address? Change it" hidden on both.
    f.run("authConfig = { enabled: true, notices: false }; paintVerifyNotice()");
    assert.equal(f.get("#compose-verify-notice").hidden, false);
    assert.equal(f.get("#compose-verify-correct").hidden, true);
    assert.equal(f.get("#verify-correct").hidden, true);

    // 9. Verification in another tab hides both notices without a reload.
    f.document.hidden = false;
    f.documentEvents.visibilitychange.forEach((handler) => handler());
    const verifyIdx = f.requests.length - 1;
    assert.equal(f.requests[verifyIdx].url, "/api/auth/me");
    f.respond(verifyIdx, { ...account, email: "fixed@example.com", verified: true });
    await turn();
    assert.equal(f.get("#verify-notice").hidden, true);
    assert.equal(f.get("#compose-verify-notice").hidden, true);

    // 10. Session end hides both notices when unverified on a phone.
    f.run(`authConfig = { enabled: true, notices: true }; applyAccountMode(${JSON.stringify(account)})`);
    assertOnly("compose");
    f.run("handleSessionEnded()");
    assert.equal(f.get("#verify-notice").hidden, true);
    assert.equal(f.get("#compose-verify-notice").hidden, true);

    // 11. Verified account and no-account deployment show neither notice.
    const noAccount = fixture(new Map(), { language, narrow: true });
    assert.equal(noAccount.get("#verify-notice").hidden, true);
    assert.equal(noAccount.get("#compose-verify-notice").hidden, true);
  },
  async unresolved_url_preview() {
    const language = process.argv[3] || "English";
    const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve)); };
    const runCase = async (topic) => {
      const f = fixture(new Map(), { language });
      api.setAccessCode("fixture-code");
      f.run("planPreviewEnabled = true");
      f.topic(topic);
      const submitted = f.submit();
      assert.equal(f.requests[0].url, "/api/plan");
      f.respond(0, { planned: true, resolved: false, search_topic: "", aliases: [], components: [], report_language: "English" });
      await submitted;
      await settle();
      const panel = f.get("#plan-panel");
      const lede = panel.children.find((child) => child.className === "plan-panel__lede")?.textContent;
      return {
        lede,
        hasStart: byId(panel, "plan-start") !== null,
        hasLanguage: byId(panel, "plan-language") !== null,
      };
    };

    const expectedUrl = language === "English"
      ? "This is a web address, and the page behind it is not opened here. Type the title of the paper or the name of the technology instead, or attach the PDF."
      : "这是一个网址，这里不会打开它指向的网页。请改填论文标题或技术名称，或者附加 PDF。";
    const expectedGeneric = language === "English"
      ? "No technology or research subject could be identified in this description. Name the technology, for example “sodium-ion batteries for grid storage”."
      : "没能从描述中识别出可评估的技术或研究对象。请写明具体技术，例如“钠离子电池用于电网储能”。";

    for (const urlTopic of ["https://patents.google.com/patent/US11756744B1/en", "http://example.org/paper"]) {
      const res = await runCase(urlTopic);
      assert.equal(res.lede, expectedUrl, urlTopic);
      assert.equal(res.hasStart, false, urlTopic);
      assert.equal(res.hasLanguage, false, urlTopic);
    }

    for (const otherTopic of ["solar cells https://example.org/a", "asdf"]) {
      const res = await runCase(otherTopic);
      assert.equal(res.lede, expectedGeneric, otherTopic);
      assert.equal(res.hasStart, false, otherTopic);
      assert.equal(res.hasLanguage, false, otherTopic);
    }
  },
};
assert.ok(scenarios[process.argv[2]], "Unknown contract scenario");
await scenarios[process.argv[2]]();
console.log(`PASS ${process.argv[2]}`);
