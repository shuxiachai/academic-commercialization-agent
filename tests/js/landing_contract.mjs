// The anonymous visit to "/": a landing page first, the workbench after.
//
// Runs the shipped app.js against a fake document, with the real api.js and
// fetch intercepted. The seam under test is which of #landing, #workbench and
// #gate a visitor is shown, and that the landing's buttons lead through the
// existing sign-in card into the workbench. No socket is opened and nothing
// paid is reachable: every request here is answered by this file.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { passageAt } from "../../web/static/js/contents.js";
import { createLimitTracker, fieldMaxLength } from "../../web/static/js/field_limit.js";
import * as formLink from "../../web/static/js/form_link.js";
import { createPaidReceipts } from "../../web/static/js/paid_receipts.js";
import { markTopicLanguage } from "../../web/static/js/topic.js";

const disk = new Map();
globalThis.localStorage = {
  getItem: (key) => disk.get(key) ?? null,
  setItem: (key, value) => disk.set(key, String(value)),
  removeItem: (key) => disk.delete(key),
};
const tab = new Map();
globalThis.sessionStorage = {
  getItem: (key) => tab.get(key) ?? null,
  setItem: (key, value) => tab.set(key, String(value)),
  removeItem: (key) => tab.delete(key),
};

// As /api/samples lists them: the second without a readiness level, as a
// scorecard that holds none is listed.
const SAMPLES = [
  { slug: "hyperloop", title: "Hyperloop", topic: "hyperloop", committed: "2026-10-21", commit: "a8cc424",
    language: "English", overall_score: 48.6, trl_score: 5,
    decision: { asset_description: "A pod", target_application: "Freight", decision_owner: "An investor",
                decision_type: "Invest" } },
  { slug: "solid-state-batteries-ev-zh", title: "电动汽车用固态电池", topic: "电动汽车用固态电池",
    committed: "2026-10-21", commit: "a8cc424", language: "Simplified Chinese", overall_score: 74.9, trl_score: null },
  { slug: "../etc/passwd", title: "Not a sample", topic: "", committed: "", commit: "" },
];
const ACCOUNTS = { enabled: true, signup_open: true, signup: "open", access_codes: false, password_reset: true, notices: true,
  key_check: false, contact: null, plan_preview: false, daily_quota: false };
const ACCOUNT = { email: "visitor@example.test", admin: false, verified: true };

// The scorecard the landing shows where a picture used to be: one sample's, as
// /api/samples/<slug>/scores serves it.
const PREVIEW_SCORES = "/api/samples/continuous-glucose-monitoring/scores";
const SCORES = { overall_score: 74.0, trl_score: 9, mrl_score: 9, patent_strength: 3, market_accessibility: 3.5,
  evidence_confidence: 4, trl_rationale: "Cleared devices are on the market [A1]." };

// One scenario per process: api.js reads its credential slots once.
const scenario = process.argv[2];
if (scenario === "keys_in_this_tab_never_see_the_landing") {
  tab.set("byok-credentials", JSON.stringify({ provider: "deepseek", llmKey: "sk-fixture-000000000000",
    model: "deepseek-chat", search: "tavily", searchKey: "tvly-fixture-000000000000" }));
}
if (["unreadable_keys_never_see_the_landing", "a_boot_that_stops_at_the_card_asks_again_after_it"].includes(scenario)) {
  tab.set("byok-credentials", "{not json");
}
if (["signed_in", "a_signed_in_account_without_keys_reads_a_report_without_the_key_form", "logout_goes_home", "a_signed_in_boot_told_to_wait_keeps_the_session",
  "a_signed_in_visit_asks_for_its_history_beside_the_check", "a_boot_that_stops_at_the_card_asks_again_after_it",
  "a_session_that_ended_is_said_once_on_the_page_it_was_opened_for", "a_session_that_ended_is_not_said_after_another_answer",
].includes(scenario)) {
  disk.set("session-token", "fixture-token");
}
if (scenario === "logout_without_accounts_reloads") disk.set("access-code", "fixture-code");
// A link that filled in the form while the visitor was signed out kept its
// topic in this tab (form_link.js): the landing's box must leave it alone.
const LINK_TOPIC = "a topic the visitor opened from a link";
if (scenario === "the_home_page_box_forgets_only_what_it_kept") {
  tab.set("form-link", JSON.stringify({ topic: LINK_TOPIC }));
}
// What the box kept before the page was loaded again.
const KEPT_TOPIC = "a topic typed before the reload";
if (scenario === "the_home_page_topic_is_back_after_a_reload") {
  tab.set("form-link", JSON.stringify({ topic: KEPT_TOPIC, origin: "landing" }));
}

const api = await import("../../web/static/js/api.js");
const runView = await import("../../web/static/js/run.js");
const { modelKind } = await import("../../web/static/js/model_kind.js");
const compareView = await import("../../web/static/js/compare.js");
// The real grading of a sample's score, so the list's words are the scorecard's.
const { sampleFacts, samplesInOrder, sampleTitle } = await import("../../web/static/js/result.js");
let source = fs.readFileSync(new URL("../../web/static/js/app.js", import.meta.url), "utf8")
  .replace(/^import .*;\r?\n/gm, "")
  + "\n" + fs.readFileSync(new URL("../../web/static/js/toast.js", import.meta.url), "utf8")
    .replace(/^export /gm, "");
// The bound on the boot's reads, shortened so a scenario can wait it out.
const BOOT_BOUND = /const BOOT_READ_TIMEOUT_MS = [\d_]+;/;
if (scenario === "a_boot_check_that_never_answers_ends_in_the_notice") {
  assert.ok(BOOT_BOUND.test(source), "app.js bounds the boot's reads (BOOT_READ_TIMEOUT_MS)");
  source = source.replace(BOOT_BOUND, "const BOOT_READ_TIMEOUT_MS = 40;");
}
// The elements the document itself starts hidden (#gate, #landing, the card's
// forms...): app.js shows them and relies on the markup for the rest.
const markup = fs.readFileSync(new URL("../../web/index.html", import.meta.url), "utf8");
const hiddenAtStart = [...markup.matchAll(/<[^>]*\bid="([\w-]+)"[^>]*\shidden[\s>]/g)].map((match) => match[1]);
assert.ok(hiddenAtStart.includes("gate") && hiddenAtStart.includes("landing"), "the document starts with both hidden");
assert.ok(hiddenAtStart.includes("landing-preview-note"), "the note for a preview that could not be read starts hidden");

// `replies` answers the seams a scenario is about beyond the boot's access check.
// `hold: true` keeps the access check unanswered until the scenario calls answer().
// `dark: true` is a system set to its dark theme, as matchMedia reports it.
// `held` names requests that wait until the scenario calls release(url, reply), with
// a reply in the shape `replies` takes; a held request also ends when its signal aborts.
// `clock: true` gives app.js timers that fire only when the scenario calls
// advance(ms); without it they never fire. run.js keeps the real ones.
function fixture({ pathname = "/", search = "", hash = "", access, replies = {}, hold = false, held = [], dark = false,
  clock = false }) {
  const elements = new Map();
  class Element {
    constructor() {
      Object.assign(this, { value: "", disabled: false, hidden: false, dataset: {}, style: {},
        children: [], listeners: {}, textContent: "", scrollHeight: 40 });
    }
    addEventListener(event, handler) { this.listeners[event] = handler; }
    dispatchEvent(event) {
      this.listeners[event.type]?.(event);
      if (typeof this[`on${event.type}`] === "function") this[`on${event.type}`](event);
    }
    set innerHTML(_value) { this.children = []; }
    append(...nodes) { this.children.push(...nodes); }
    querySelectorAll() { return []; }
    getBoundingClientRect() { return { top: 0, bottom: 0, height: 0 }; }
    focus() { this.focused = (this.focused ?? 0) + 1; }
    click() { this.clicked = (this.clicked ?? 0) + 1; }
    remove() {} reset() {} select() {} removeAttribute(name) { delete this.attributes?.[name]; } scrollIntoView() {}
    setAttribute(name, value) { (this.attributes ??= {})[name] = String(value); }
    // Enough of the DOM's "put this node before me" to see that it was asked for.
    before(...nodes) { (this.placedBefore ??= []).push(...nodes); }
    showModal() { this.open = true; } close() { this.open = false; }
  }
  // run.js and the other real modules draw with the global document.
  globalThis.document = { createElement: () => new Element(), querySelector: (selector) => get(selector), querySelectorAll: () => [] };
  const get = (selector) => {
    if (!elements.has(selector)) elements.set(selector, new Element());
    return elements.get(selector);
  };
  for (const id of hiddenAtStart) get(`#${id}`).hidden = true;
  const requests = [], navigations = [], reloads = [], sidebarRefreshes = [], replaced = [], summaries = [], saved = [];
  const rail = { prefetched: 0, forgotten: 0, loading: [] };
  // What the page asked to hear about the system's theme, and the theme it is told.
  const system = { dark, heard: [] };
  // Where app.js writes how far its boot got (markBoot), for whoever reads a failed smoke.
  const documentElement = { dataset: {} };
  // What the strings say: each key as itself, after a prefix a scenario may
  // set to stand for another language, so a line drawn again in it can be
  // told from one left as it was. app.js keeps i18n.t from its first line.
  const speech = { prefix: "", brand: "Academic Commercialization Assessment" };
  const reply = (body, status = 200, headers = {}) => Promise.resolve(new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json", ...headers } }));
  let answer = () => {};
  let deliver = () => {};
  const waiting = new Map();
  // A request whose signal aborts (a bounded read: api.js) ends as fetch ends it.
  const abortable = (options, executor) => new Promise((resolve, reject) => {
    options.signal?.addEventListener("abort", () => reject(options.signal.reason ?? new DOMException("Aborted", "AbortError")));
    executor(resolve, reject);
  });
  const answerWith = (given) => (given === "unreachable" ? Promise.reject(new TypeError("Failed to fetch"))
    : given?.status ? reply(given.body, given.status, given.headers) : reply(given));
  globalThis.fetch = (url, options = {}) => {
    requests.push({ url, options });
    if (held.includes(url)) {
      return abortable(options, (resolve, reject) => {
        const requests = waiting.get(url) ?? [];
        requests.push((given) => answerWith(given).then(resolve, reject));
        waiting.set(url, requests);
      });
    }
    if (url in replies) {
      const given = replies[url];
      if (given === "never") return new Promise(() => {});
      // Answered when the scenario says so, with the usual scores.
      if (given === "late") return new Promise((resolve) => { deliver = () => resolve(reply(SCORES)); });
      if (given === "unreachable") return Promise.reject(new TypeError("Failed to fetch"));
      // Answered 200 with a body that is not the JSON its header says it is.
      if (given === "garbled") return Promise.resolve(new Response("<html>", {
        status: 200, headers: { "Content-Type": "application/json" } }));
      return given?.status ? reply(given.body, given.status, given.headers) : reply(given);
    }
    if (url === "/api/access/check") {
      if (!hold) return reply(access.body, access.status, access.headers);
      return abortable(options, (resolve) => { answer = () => resolve(reply(access.body, access.status)); });
    }
    if (url === "/api/samples") return reply(SAMPLES);
    if (url === PREVIEW_SCORES) return reply(SCORES);
    if (url === "/api/auth/login" || url === "/api/auth/register") return reply({ token: "fixture-token", ...ACCOUNT });
    if (url === "/api/auth/logout") return reply({});
    if (url === "/health") return reply({ retention_days: 30, active_runs: 0, max_concurrent: 5 });
    // History, capacity and quota are other seams; here they never answer.
    return new Promise(() => {});
  };
  // The timers app.js sets, by when they are due on a clock only advance() moves.
  const timers = new Map();
  let now = 0;
  let nextTimer = 0;
  const later = clock
    ? { setTimeout: (handler, ms = 0) => { timers.set(++nextTimer, { at: now + ms, handler }); return nextTimer; },
        clearTimeout: (id) => { timers.delete(id); } }
    : { setTimeout: () => 1, clearTimeout: () => {} };
  // What the page listens for on its document (visibilitychange), and whether the tab is hidden.
  const heard = [];
  const page = { querySelector: get, querySelectorAll: () => [], createElement: () => new Element(),
    body: { append: (node) => saved.push(node) },
    addEventListener: (type, handler) => { heard.push([type, handler]); }, hidden: false, documentElement };
  const context = vm.createContext({
    createPaidReceipts: () => createPaidReceipts(() => ({ getItem: () => null, setItem: () => {}, removeItem: () => {} })),
    api, runView: { ...runView }, compareView,
    // The real one asks the server for the identity's history; here each call is counted.
    sidebar: { paintDeleting: () => {}, refresh: () => { sidebarRefreshes.push(true); return Promise.resolve([]); }, resetView: () => {},
      // What the boot asks of the rail before it is drawn (tests/js/sidebar_history_contract.mjs has the real ones).
      prefetch: () => { rail.prefetched++; }, forgetPrefetch: () => { rail.forgotten++; },
      loading: (container) => { rail.loading.push(container); } },
    // The real summary is built in tests/test_web_result_readability.py; here
    // it is a stand-in that keeps what it was given and, like the real one,
    // makes nothing of a scorecard without a readable score.
    result: { render: (body) => body.append({ className: "panels" }), sampleFacts, samplesInOrder, sampleTitle, createTitleToggleTracker: () => ({ bind: () => ({ refresh() {}, reset() {} }) }), renderScoreSummary: (scores) => {
      summaries.push(scores);
      if (scores?.cannot_be_drawn) throw new TypeError("fixture: the scorecard could not be drawn");
      return typeof scores?.overall_score === "number" ? { className: "scorecard scorecard--summary", scores } : null;
    } },
    needsScopeWarning: () => false, markTopicLanguage, modelKind, createLimitTracker, fieldMaxLength, ...formLink, passageAt,
    i18n: { t: (key) => key === "compare_title"
              ? (speech.brand === "学术成果商业化评估" ? "对比两次评估" : "Compare two runs")
              : speech.prefix + key,
            language: () => "English", locale: () => "en-GB", apply: () => {},
            setLanguage: (language) => { speech.brand = language === "Simplified Chinese"
              ? "学术成果商业化评估" : "Academic Commercialization Assessment"; },
            pageTitle: (name = "") => (name ? `${name} · ${speech.brand}` : speech.brand) },
    document: page,
    window: { matchMedia: (query) => ({ get matches() { return query === "(prefers-color-scheme: dark)" ? system.dark : false; },
      addEventListener: (type, handler) => { if (type === "change" && query === "(prefers-color-scheme: dark)") system.heard.push(handler); } }), addEventListener: () => {} },
    localStorage: globalThis.localStorage, Event, URLSearchParams,
    URL: { createObjectURL: () => "blob:fixture", revokeObjectURL: () => {} },
    history: { pushState: () => {}, replaceState: (_state, _unused, url) => replaced.push(url) },
    location: { pathname, search, hash, reload: () => reloads.push(true), replace: (url) => navigations.push(url) },
    ...later, setInterval: () => 1, clearInterval: () => {},
    confirm: () => true,
  });
  vm.runInContext(source, context);
  return { get, requests, navigations, reloads, sidebarRefreshes, replaced, summaries, saved, system, speech, answer: () => answer(), rail,
    release: (url, given, index = 0) => {
      assert.ok(waiting.has(url), `${url} was asked for`);
      const requests = waiting.get(url);
      assert.ok(requests[index], `${url} request ${index + 1} was asked for`);
      requests.splice(index, 1)[0](given);
      if (!requests.length) waiting.delete(url);
    },
    asked: (url) => requests.filter((r) => r.url === url).length,
    deliver: () => deliver(), boot: () => documentElement.dataset.boot,
    run: (text) => vm.runInContext(text, context),
    // Moves the page's clock on by `ms`, firing each timer that falls due in
    // order and letting what it started answer before the next one.
    async advance(ms) {
      const until = now + ms;
      for (;;) {
        const due = [...timers].filter(([, timer]) => timer.at <= until).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].handler();
        await settle();
      }
      now = until;
    },
    // The tab put in the background (true) or brought back (false), as a browser tells the page.
    async hide(hidden) {
      page.hidden = hidden;
      for (const [type, handler] of heard) if (type === "visibilitychange") handler();
      await settle();
    } };
}

// Let the boot's promise chain and the replies above run to completion.
const settle = async () => { for (let i = 0; i < 25; i++) await new Promise((resolve) => setImmediate(resolve)); };
// The run header's controls in page order, or only those on show. What is behind More is in its menu.
const headerControls = (f, { onShow = false } = {}) => f.get("#run-actions").children.filter((node) => !(onShow && node.hidden))
  .flatMap((node) => (node.attributes?.role === "menu" ? node.children : [node]));
const shown = (f) => ({ landing: !f.get("#landing").hidden, workbench: !f.get("#workbench").hidden, gate: !f.get("#gate").hidden });
const refused = (accounts) => ({ status: 401, body: { detail: "Sign in.", ...(accounts ? { accounts } : {}) } });
// The limiter's answer once a caller's budget is spent, as api/main.py writes it (_rate_limit).
const TOLD_TO_WAIT = { status: 429, body: { detail: "Too many requests. Slow down and retry shortly." },
  headers: { "Retry-After": "10", "X-Error-Code": "rate_limited" } };
// The notice a boot that got no usable answer puts where the page would have been.
const failure = (f) => ({ shown: !f.get("#boot-failure").hidden, title: f.get("#boot-failure-title").textContent,
  text: f.get("#boot-failure-text").textContent });
const DEEP_LINK = "/run/20260926T121212Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const RUN_API = DEEP_LINK.replace("/run/", "/api/runs/");

const scenarios = {
  async anonymous_root() {
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false },
      "An anonymous visit to / on an accounts deployment lands on the landing, not the gated workbench");
    assert.equal(f.get("#landing-create").hidden, false, "Open sign-up offers an account");
    const links = f.get("#landing-sample-list").children.map((item) => item.children[0]);
    assert.deepEqual(links.map((a) => a.href), ["/samples/hyperloop", "/samples/solid-state-batteries-ev-zh"],
      "Sample links come from /api/samples; a slug that is not one never becomes a path");
    assert.deepEqual(links.map((a) => a.textContent), ["Hyperloop", "电动汽车用固态电池"]);
    // Under each title, what the reader's cards say: the verdict in the
    // scorecard's words, the readiness level where there is one, the language.
    // A sample whose run was given a decision context says so, as its card on /samples does.
    assert.deepEqual(links.map((a) => a.children.map((c) => [c.className, c.textContent, c.dataset.tone])), [
      [["landing__sample-facts", "48.6 / 100 · Early · TRL 5 (score 5 / 9) · Report in English", "warning"],
       ["landing__sample-decision", "With a decision conclusion", undefined]],
      [["landing__sample-facts", "74.9 / 100 · Strong · Report in Chinese", "success"]],
    ]);
    assert.deepEqual(f.replaced, [], "A plain visit to / changes no address");
    assert.equal(f.get("#landing-retention").textContent, "byok_retention",
      "The retention period is the deployment's own, read from /health, as the key form reads it");
    // Where a picture of a scorecard used to be: the scorecard of one sample,
    // drawn by the page from that sample's own scores.
    // The first summary drawn is the unseen one that holds the card's place.
    assert.deepEqual(f.summaries.slice(1), [SCORES], "The preview is built from the sample's scores as served");
    assert.deepEqual(f.get("#landing-preview").children.map((node) => node.className), ["scorecard scorecard--summary"]);
    assert.equal(f.get("#landing-preview-note").hidden, true);
    assert.equal(f.get("#landing-preview").dataset.state, "shown");
    assert.equal(f.requests.filter((r) => r.url === PREVIEW_SCORES).length, 1);
    assert.equal(f.requests.filter((r) => r.url === "/api/samples").length, 1, "Shown once, asked once");

    f.get("#landing-create").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true }, "Create account opens the card over the landing");
    assert.equal(f.get("#account-form").hidden, false);
    assert.equal(f.get("#account-title").textContent, "account_title_create", "...in its create mode");
    assert.equal(f.get("#gate-back").hidden, false, "The card can be put down again");
    f.get("#gate-back").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false }, "Back returns to the landing");

    f.get("#landing-sign-in").onclick();
    await settle();
    assert.equal(f.get("#account-title").textContent, "account_title", "Sign in opens the card in its sign-in mode");
    f.get("#account-email-input").value = ACCOUNT.email;
    f.get("#account-password").value = "a sufficiently long password";
    f.get("#account-form").onsubmit({ preventDefault() {} });
    await settle();
    assert.ok(f.requests.some((r) => r.url === "/api/auth/login"), "The card signs in through the same request as before");
    assert.equal(disk.get("session-token"), "fixture-token");
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true }, "Keys are asked for next, still on the card");
    assert.equal(f.get("#byok-form").hidden, false);
    assert.equal(f.get("#gate-back").hidden, true, "Once signed in there is no landing to go back to");
    f.get("#byok-skip").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false }, "Signed in: the workbench, and the landing is gone");
    assert.equal(f.get("#landing-preview").children.length, 0, "...with the scorecard it showed");
  },
  async anonymous_root_signup_closed() {
    // The list here is as a deployment without scorecards, or an older server, gives it.
    const f = fixture({ access: refused({ ...ACCOUNTS, signup_open: false, signup: "closed" }),
      replies: { "/api/samples": [{ slug: "hyperloop", title: "Hyperloop" }, { slug: "plain", title: "Plain", overall_score: null, trl_score: null }] } });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false });
    const links = f.get("#landing-sample-list").children.map((item) => item.children[0]);
    assert.deepEqual(links.map((a) => [a.textContent, a.children.length]), [["Hyperloop", 0], ["Plain", 0]],
      "A sample listed without a score is its title, as before");
    assert.equal(f.get("#landing-create").hidden, true, "No sign-up means no button that would only fail");
    f.get("#landing-sign-in-top").onclick();
    await settle();
    assert.equal(shown(f).gate, true, "The header's sign-in opens the card too");
    assert.equal(f.get("#account-title").textContent, "account_title");
  },
  // ── Before the access check answers ──────────────────────────────────
  // The landing used to wait for the check: until it answered, an anonymous
  // visit to / was an empty page (1.4 s to the first paint from Sydney on
  // 2026-11-13). With nothing stored that could sign the visit in, the page
  // is shown at once and corrected when the answer comes.
  async landing_before_the_check_answers() {
    const f = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false }, "Shown while the check is still out");
    assert.equal(f.get("#landing-sample-list").children.length, 2, "...with its samples");
    assert.deepEqual(f.get("#landing-preview").children.map((node) => node.className), ["scorecard scorecard--summary"]);
    assert.equal(f.get("#landing-retention").textContent, "byok_retention");
    assert.equal(f.get("#landing-trial").hidden, true, "Nothing is said about a free first run before the deployment says so");
    assert.equal(f.get("#landing-key-guide-trial").hidden, true);
    assert.equal(f.get("#landing-create").hidden, false, "The buttons are as the markup has them");
    f.answer();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false }, "The answer leaves it standing");
    assert.equal(f.requests.filter((r) => r.url === "/api/samples").length, 1, "Painted once: no second request");
    assert.equal(f.requests.filter((r) => r.url === PREVIEW_SCORES).length, 1);
    assert.equal(f.requests.filter((r) => r.url === "/health").length, 1);
    assert.equal(f.get("#landing-preview").children.length, 1, "...and no second scorecard");
    f.get("#landing-sign-in").onclick();
    await settle();
    assert.equal(shown(f).gate, true, "The buttons work as on any visit");
    assert.equal(f.get("#account-title").textContent, "account_title");
  },
  async a_button_pressed_before_the_answer_opens_its_form_after_it() {
    const f = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    f.get("#landing-create").onclick();
    await settle();
    assert.equal(shown(f).gate, false, "The card cannot open before the deployment has said what it offers");
    f.answer();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true }, "The press is kept, not lost");
    assert.equal(f.get("#account-title").textContent, "account_title_create");
    f.get("#gate-back").onclick();
    await settle();
    assert.equal(shown(f).gate, false);
    f.get("#landing-sign-in").onclick();
    await settle();
    assert.equal(f.get("#account-title").textContent, "account_title", "...and it is kept once: the next press is its own");
  },
  async the_last_press_before_the_answer_is_the_one_kept() {
    const f = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    f.get("#landing-create").onclick();
    f.get("#landing-sign-in-top").onclick();
    f.answer();
    await settle();
    assert.equal(f.get("#account-title").textContent, "account_title", "Sign in was pressed last");
  },
  async a_press_before_the_answer_where_sign_up_is_closed() {
    const f = fixture({ access: refused({ ...ACCOUNTS, signup_open: false, signup: "closed" }), hold: true });
    await settle();
    f.get("#landing-create").onclick();
    f.answer();
    await settle();
    assert.equal(f.get("#landing-create").hidden, true, "The button goes once the deployment says it takes no new accounts");
    assert.equal(f.get("#account-title").textContent, "account_title", "...and the press opens the sign-in");
  },
  async the_link_from_a_sample_waits_for_the_answer_too() {
    const f = fixture({ hash: "#create-account", access: refused(ACCOUNTS), hold: true });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false });
    f.answer();
    await settle();
    assert.equal(shown(f).gate, true);
    assert.equal(f.get("#account-title").textContent, "account_title_create");
    assert.deepEqual(f.replaced, ["/"]);
  },
  async early_landing_gives_way_to_an_open_deployment() {
    const f = fixture({ access: { status: 200, body: { ok: true } }, hold: true });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false },
      "Nothing stored, at /: the landing is shown until the deployment says there is nothing to sign in to");
    f.get("#landing-create").onclick();
    f.answer();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false }, "...then the workbench, as always");
    assert.equal(f.get("#gate").hidden, true, "A press on a page that turned out not to apply opens nothing");
    // The scorecard it had drawn goes with it. Left in the document, hidden,
    // it was a second ".scorecard" beside the one a run's page draws; the
    // browser smoke met exactly that.
    assert.equal(f.get("#landing-preview").children.length, 0, "A landing put away takes its scorecard with it");
  },
  async a_scorecard_that_arrives_after_the_landing_left_is_not_drawn() {
    const f = fixture({ access: { status: 200, body: { ok: true } }, hold: true, replies: { [PREVIEW_SCORES]: "late" } });
    await settle();
    assert.equal(shown(f).landing, true);
    f.answer();
    await settle();
    assert.equal(shown(f).landing, false);
    f.deliver();
    await settle();
    assert.equal(f.get("#landing-preview").children.length, 0, "Nothing is drawn into a landing nobody is looking at");
    assert.equal(f.get("#landing-preview-note").hidden, true, "...and nothing is said to have failed");
    assert.equal(f.summaries.length, 1, "The scores are not even rendered: only the placeholder was");
  },
  async early_landing_gives_way_to_the_code_card() {
    const f = fixture({ access: refused(null), hold: true });
    await settle();
    assert.equal(shown(f).landing, true);
    f.answer();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: true });
    assert.equal(f.get("#gate-form").hidden, false);
  },
  // The boot's one request can end three ways that are not "you may enter"
  // and not "sign in": the limiter told the page to wait, nothing answered,
  // or the server answered with a failure. Until 2026-11-18 all three left
  // the visitor on an empty workbench that could do nothing, and said
  // nothing. Each is now said, with a way to try again.
  async a_boot_told_to_wait_says_so_and_can_be_tried_again() {
    const stopped = [];
    process.on("unhandledRejection", (error) => stopped.push(error.message));
    const f = fixture({ access: TOLD_TO_WAIT });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: false, gate: false },
      "Neither the landing, whose buttons could open nothing, nor a workbench nobody was let into");
    assert.deepEqual(failure(f), { shown: true, title: "boot_failure_title", text: "boot_failure_rate_limited" });
    assert.equal(f.boot(), "failed", "A smoke that stops here can read why");
    assert.deepEqual(stopped, [], "Said on the page, not thrown past it");
    assert.deepEqual(f.sidebarRefreshes, [], "Nothing of the workbench starts behind the notice");
    assert.deepEqual(f.reloads, []);
    assert.equal(f.get("#boot-failure-retry").focused, 1, "The one control on the page is where the keyboard already is");
    f.get("#boot-failure-retry").onclick();
    assert.deepEqual(f.reloads, [true], "Trying again is the page loaded again, so the boot runs whole");
  },
  async a_boot_that_cannot_reach_the_server_says_so() {
    const stopped = [];
    process.on("unhandledRejection", (error) => stopped.push(error.message));
    const f = fixture({ access: refused(ACCOUNTS), replies: { "/api/access/check": "unreachable" } });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: false, gate: false },
      "The page that promised a sign-in does not stay when nothing answered");
    assert.deepEqual(failure(f), { shown: true, title: "boot_failure_title", text: "msg_network" });
    assert.equal(f.boot(), "failed");
    assert.deepEqual(stopped, []);
  },
  async a_boot_the_server_could_not_answer_says_so() {
    const f = fixture({ access: { status: 503, body: { detail: "upstream connect error or disconnect/reset before headers" } } });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: false, gate: false });
    assert.deepEqual(failure(f), { shown: true, title: "boot_failure_title", text: "boot_failure_server" },
      "In the page's words: what a proxy wrote in the body is not shown to a visitor");
  },
  async a_signed_in_boot_told_to_wait_keeps_the_session() {
    // An account spends its own budget, so this is the account's own page
    // asking too fast. The session is not what was refused.
    const f = fixture({ access: TOLD_TO_WAIT });
    await settle();
    assert.deepEqual(failure(f), { shown: true, title: "boot_failure_title", text: "boot_failure_rate_limited" });
    assert.equal(shown(f).workbench, false, "A workbench with no history and no account in it would say they are signed out");
    assert.equal(disk.get("session-token"), "fixture-token", "Trying again finds them still signed in");
    assert.deepEqual(f.sidebarRefreshes, []);
  },
  async a_shared_link_whose_boot_was_told_to_wait_says_so() {
    const f = fixture({ pathname: DEEP_LINK, access: TOLD_TO_WAIT });
    await settle();
    assert.deepEqual(failure(f), { shown: true, title: "boot_failure_title", text: "boot_failure_rate_limited" });
    assert.deepEqual(shown(f), { landing: false, workbench: false, gate: false });
    assert.equal(f.get("#viewer-bar").hidden, true, "Not the reader's bar over a report");
    // Since 2026-11-28 the run's first read goes out beside the check
    // (app.js startBootReads): a capability read, answered the same whatever
    // the check says. It is the only one, and nothing of it is drawn.
    assert.equal(f.requests.filter((r) => r.url.startsWith(RUN_API)).length, 1,
      "No poll follows a boot that did not answer");
    assert.equal(f.get("#pane-run").hidden, true, "...and the run's pane stays put away behind the notice");
  },
  async a_boot_that_broke_in_the_page_is_not_blamed_on_the_server() {
    // A 200 the page cannot read is not an answer about the visitor, and not
    // something a reload a few seconds later is known to cure. It stops the
    // boot as it always has, where a maintainer's console shows it.
    const stopped = [];
    process.on("unhandledRejection", (error) => stopped.push(error.name));
    const f = fixture({ access: refused(ACCOUNTS), replies: { "/api/access/check": "garbled" } });
    await settle();
    assert.equal(failure(f).shown, false, "No sentence about the server for what the server did not do");
    assert.deepEqual(stopped, ["SyntaxError"]);
    assert.equal(f.boot(), "scripts");
  },
  async keys_in_this_tab_never_see_the_landing() {
    // Keys alone boot without a request. The landing must not be painted
    // first and taken away: it would ask the visitor to sign in.
    const f = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false });
    assert.ok(!f.requests.some((r) => r.url === "/api/samples" || r.url === PREVIEW_SCORES));
  },
  async unreadable_keys_never_see_the_landing() {
    const f = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    assert.equal(shown(f).landing, false, "Corrupted keys go to the card that says so, with no landing under it");
    assert.equal(shown(f).gate, true);
    assert.ok(!f.requests.some((r) => r.url === "/api/samples"));
  },
  // ── The scorecard in place of the picture ────────────────────────────
  async preview_that_cannot_be_read_is_a_quiet_line() {
    for (const given of [{ status: 404, body: { detail: "No such sample." } }, { status: 500, body: {} }, "unreachable",
      { overall_score: "74" }, [], null, { overall_score: 74, cannot_be_drawn: true }]) {
      const f = fixture({ access: refused(ACCOUNTS), replies: { [PREVIEW_SCORES]: given } });
      await settle();
      assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false }, "The landing stands without it");
      assert.equal(f.get("#landing-preview").children.length, 0, `${JSON.stringify(given)} draws nothing`);
      assert.equal(f.get("#landing-preview-note").hidden, false, "...and one line says the preview is not there");
      assert.equal(f.get("#landing-preview").dataset.state, "missing", "The frame gives up the height it was holding");
      assert.equal(f.get("#landing-sample-list").children.length, 2, "The sample list does not depend on it");
    }
    const waiting = fixture({ access: refused(ACCOUNTS), replies: { [PREVIEW_SCORES]: "never" } });
    await settle();
    assert.equal(waiting.get("#landing-preview-note").hidden, true, "While it is still loading, nothing is said to have failed");
    assert.equal(waiting.get("#landing-preview").dataset.state, "loading", "...the frame is still waiting");
    assert.equal(waiting.get("#landing-preview").children.length, 1, "...with the unseen card holding its place");
    waiting.get("#landing-sign-in").onclick();
    await settle();
    assert.equal(shown(waiting).gate, true, "...and nothing waits for it");
  },
  // The sample reader ends with "Create account" or "Sign in", which are
  // links to / that name the form. The landing opens it, and takes the
  // fragment off the address so Back or a reload does not open it again.
  async create_account_link() {
    const f = fixture({ hash: "#create-account", access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true }, "The card opens over the landing");
    assert.equal(f.get("#account-title").textContent, "account_title_create", "...in its create mode");
    assert.deepEqual(f.replaced, ["/"]);
    f.get("#gate-back").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false }, "Put down, it leaves the landing as any visit finds it");
    f.get("#landing-sign-in").onclick();
    await settle();
    assert.equal(f.get("#account-title").textContent, "account_title", "The landing's own buttons still work afterwards");
  },
  async sign_in_link() {
    const f = fixture({ hash: "#sign-in", access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true });
    assert.equal(f.get("#account-title").textContent, "account_title", "The card opens in its sign-in mode");
    assert.deepEqual(f.replaced, ["/"]);
  },
  async create_account_link_when_sign_up_is_closed() {
    const f = fixture({ hash: "#create-account", access: refused({ ...ACCOUNTS, signup_open: false, signup: "closed" }) });
    await settle();
    assert.equal(shown(f).gate, true);
    assert.equal(f.get("#account-title").textContent, "account_title", "A deployment that takes no new accounts shows the sign-in");
    assert.deepEqual(f.replaced, ["/"]);
  },
  async another_fragment_opens_nothing() {
    const f = fixture({ hash: "#section-2", access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false });
    assert.deepEqual(f.replaced, [], "...and is left on the address");
  },
  async anonymous_deep_link() {
    // Until 2026-11-11 this asked for the sign-in directly. "Copy link" hands
    // the address to someone else, the server has always answered a run's
    // reads to whoever holds its id, and the card stood between the two: the
    // person the link was for had to create an account to read one report.
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false },
      "A shared run opens for whoever holds its link; nobody is asked to sign in to read it");
    assert.equal(f.get("#viewer-bar").hidden, false, "A bar says this is a shared report and offers the way in");
    assert.equal(f.get("#workbench").dataset.viewer, "true", "...and the workbench is marked, so the rail is not shown");
    assert.equal(f.get("#viewer-create").hidden, false, "Open sign-up offers an account");
    assert.ok(f.requests.some((r) => r.url.startsWith(RUN_API)), "The run itself is read, by its id");
    assert.equal(f.sidebarRefreshes.length, 0, "No history is asked for: there is no identity whose history it would be");
    assert.ok(!f.requests.some((r) => r.url === "/api/samples"), "No landing, no sample request");
    assert.ok(!f.requests.some((r) => r.url === PREVIEW_SCORES), "...and no scorecard for it either");

    // What a reader may do with someone else's run: read it, keep it, pass it on.
    const actions = (state) => {
      f.run(`paintActions(${JSON.stringify(state)}, { committed_nodes: ["retrieval"] })`);
      return f.get("#run-actions").children.map((node) => node.id || node.textContent || node.download || "");
    };
    const finished = actions("completed");
    assert.ok(finished.some((label) => label.endsWith(".md")) && finished.some((label) => label.endsWith(".pdf")),
      "A finished report can be downloaded");
    for (const state of ["completed", "failed", "running", "cancelled", "timeout"]) {
      const offered = actions(state);
      for (const forbidden of ["cancel", "resume", "delete_run", "run-again", "run-compare"]) {
        assert.ok(!offered.includes(forbidden), `${forbidden} is not offered to a reader of a ${state} run`);
      }
    }
  },
  async a_shared_report_ends_with_a_way_to_ones_own() {
    const open = async (run = {}, { access = refused(ACCOUNTS), prefix = "" } = {}) => {
      const f = fixture({ pathname: DEEP_LINK, access, hold: true, replies: { [`${RUN_API}/progress?since=0`]: {
        run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "completed", stage: "Done", steps: [],
        artifacts: ["report", "sources"], elapsed_seconds: 60, viewer_can_modify: false, ...run } } });
      f.speech.prefix = prefix;
      f.answer();
      await settle();
      return f;
    };
    const line = (f) => f.get("#run-body").children.find((node) => node.className === "viewer-next");

    for (const [signup_open, prefix, button, title] of [
      [true, "", "viewer_create", "account_title_create"], [false, "zh:", "zh:viewer_sign_in", "zh:account_title"]]) {
      const f = await open({}, { prefix, access: refused({ ...ACCOUNTS, signup_open }) });
      assert.equal(f.get("#run-body").children.at(-1), line(f), "After the report, inside the part that scrolls");
      assert.deepEqual(line(f).children.map((node) => node.textContent), [`${prefix}viewer_next`, button]);
      f.get("#viewer-close").onclick();
      assert.ok(line(f), "It stays when the bar is closed");
      line(f).children[1].onclick();
      await settle();
      assert.deepEqual(shown(f), { landing: false, workbench: true, gate: true }, "The card opens over the report");
      assert.equal(f.get("#account-title").textContent, title);
      f.get("#gate-back").onclick();
      await settle();
      assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false });
      assert.ok(line(f), "Put down, the report is still there, with its line");
    }

    const reader = await open();
    reader.run("leaveViewer()");
    await settle();
    assert.equal(line(reader), undefined, "It goes when the reader signs in");

    for (const [why, run, access] of [
      ["its owner", { viewer_can_modify: true }],
      ["a signed-in reader", {}, { status: 200, body: { ok: true } }],
      ["a run still going", { state: "running", artifacts: [] }],
      ["a run that failed", { state: "failed", artifacts: ["retrieval"] }],
    ]) assert.equal(line(await open(run, { access })), undefined, why);

    const gone = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS),
      replies: { [`${RUN_API}/progress?since=0`]: { status: 404, body: { detail: "Run not found." } } } });
    await settle();
    assert.equal(gone.get("#run-gone").hidden, false);
    assert.equal(line(gone), undefined, "a run that no longer exists");

    api.setSessionToken("fixture-token");
    const ended = await open();
    assert.equal(ended.get("#viewer-note").textContent, "msg_session_ended");
    assert.equal(line(ended), undefined, "someone whose own session has ended");
  },
  async anonymous_deep_link_signup_closed() {
    const f = fixture({ pathname: DEEP_LINK, access: refused({ ...ACCOUNTS, signup_open: false, signup: "closed" }) });
    await settle();
    assert.equal(f.get("#viewer-bar").hidden, false);
    assert.equal(f.get("#viewer-create").hidden, true, "No sign-up means no button that would only fail");
    assert.equal(f.get("#viewer-sign-in").hidden, false);
  },
  async anonymous_compare_link() {
    const f = fixture({ pathname: "/compare/20260926T121212Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/20260927T121212Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false }, "A shared comparison is read the same way");
    assert.equal(f.get("#viewer-bar").hidden, false);
  },
  async anonymous_other_path_still_meets_the_card() {
    // Only a run or a comparison is something a link can share. Any other
    // address on a gated deployment is the workbench, which needs an identity.
    const f = fixture({ pathname: "/verify", access: refused(ACCOUNTS) });
    await settle();
    assert.equal(shown(f).gate, true);
    assert.equal(f.get("#viewer-bar").hidden, true);
  },
  async a_session_that_ended_is_said_once_on_the_page_it_was_opened_for() {
    const said = "msg_session_ended";
    const bar = (f) => ({ bar: !f.get("#viewer-bar").hidden, note: f.get("#viewer-note").textContent,
      create: !f.get("#viewer-create").hidden, signIn: f.get("#viewer-sign-in").className });
    const card = (f) => ({ title: f.get("#account-title").textContent, note: !f.get("#account-note").hidden });
    for (const pathname of [DEEP_LINK, "/compare/20260926T121212Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/20260927T121212Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"]) {
      api.setSessionToken("fixture-token");
      const f = fixture({ pathname, access: refused(ACCOUNTS) });
      await settle();
      assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false }, "The report can be read as before");
      assert.deepEqual(bar(f), { bar: true, note: said, create: false, signIn: "btn btn--primary" });
      f.run("showGone()");
      assert.equal(f.get("#viewer-note").textContent, said, "Still said over a run that cannot be opened");
      // A reader who never signed in is told what they were told before.
      const reader = fixture({ pathname, access: refused(ACCOUNTS) });
      await settle();
      assert.equal(api.getSessionToken(), null, "The refused session is gone");
      assert.deepEqual(bar(reader), { bar: true, note: "viewer_note", create: true, signIn: "btn btn--secondary" });
    }

    api.setSessionToken("fixture-token");
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true }, "On / the card opens at once");
    assert.deepEqual(card(f), { title: "account_title", note: true });
    assert.equal(f.get("#account-note").textContent, said);
    assert.equal(f.get("#account-email-input").attributes["aria-describedby"], "account-note");
    f.get("#account-toggle").onclick();
    assert.deepEqual(card(f), { title: "account_title_create", note: false }, "Not over the form for a new account");
    f.get("#account-toggle").onclick();
    assert.deepEqual(card(f), { title: "account_title", note: true });
    f.get("#gate-back").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false }, "Back leads to the start page");
    f.get("#landing-sign-in").onclick();
    await settle();
    assert.deepEqual(card(f), { title: "account_title", note: false }, "Said once per visit");
    assert.equal(f.get("#account-email-input").attributes["aria-describedby"], undefined);
  },
  async a_session_that_ended_is_said_before_the_refusal_has_been_read() {
    // Two early requests are refused. The first has its status but not its
    // body when the second is answered, and the page is drawn on the second.
    const said = "msg_session_ended";
    const DETAIL = "Sign in, or provide a valid access code.";
    for (const pathname of [DEEP_LINK, "/compare/20260926T121212Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/20260927T121212Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "/"]) {
      api.setSessionToken("fixture-token");
      const f = fixture({ pathname, access: refused(ACCOUNTS), hold: true });
      let told = 0;
      const stopListening = api.onSessionEnded(() => { told++; });
      const answered = globalThis.fetch;
      let body;
      globalThis.fetch = () => Promise.resolve(new Response(new ReadableStream({ start: (stream) => { body = stream; } }),
        { status: 401, headers: { "Content-Type": "application/json" } }));
      let refusal = null;
      const early = api.listRuns().catch((err) => { refusal = err; });
      globalThis.fetch = answered;
      await settle();
      assert.equal(told, 1, "Told while the body is still on its way");
      assert.equal(refusal, null, "The caller waits for the body");

      f.answer();
      await settle();
      const where = pathname === "/" ? "#account-note" : "#viewer-note";
      assert.equal(f.get(where).textContent, said, pathname);
      assert.deepEqual(shown(f), pathname === "/" ? { landing: true, workbench: false, gate: true }
        : { landing: false, workbench: true, gate: false }, pathname);

      body.enqueue(new TextEncoder().encode(JSON.stringify({ detail: DETAIL })));
      body.close();
      await early;
      await settle();
      assert.deepEqual([refusal.status, refusal.code, refusal.message, refusal.body],
        [401, "session_ended", DETAIL, { detail: DETAIL }], "The caller gets the server's words as before");
      assert.equal(told, 1, "One ended session is told once");
      assert.equal(f.get(where).textContent, said, pathname);
      stopListening();
    }
  },
  async a_session_that_ended_is_not_said_after_another_answer() {
    const nothing = (f, why) => {
      assert.notEqual(f.get("#viewer-note").textContent, "msg_session_ended", why);
      assert.notEqual(f.get("#account-note").textContent, "msg_session_ended", why);
    };
    // The pages of an emailed link answer that link; both leave "/" in the address bar.
    for (const [pathname, replies] of [["/verify", { "/api/auth/verify": { email: ACCOUNT.email, verified: true } }],
      ["/reset", { "/api/auth/config": { ...ACCOUNTS, enabled: false } }]]) {
      api.setSessionToken("fixture-token");
      const f = fixture({ pathname, search: "?token=fixture", access: refused(ACCOUNTS), replies });
      await settle();
      nothing(f, pathname);
    }
    for (const [why, access] of [
      ["a refusal with a reason of its own", { ...refused(ACCOUNTS), headers: { "X-Error-Code": "keys_required" } }],
      ["a server that could not answer", { status: 503, body: { detail: "Unavailable." } }],
      ["a deployment that has no accounts any more", refused(null)],
    ]) {
      for (const pathname of ["/", DEEP_LINK]) {
        api.setSessionToken("fixture-token");
        nothing((await (async () => { const f = fixture({ pathname, access }); await settle(); return f; })()), `${why} on ${pathname}`);
      }
    }
  },
  async viewer_signs_in() {
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS) });
    await settle();
    f.get("#viewer-sign-in").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: true }, "Sign in opens the card over the report");
    assert.equal(f.get("#account-title").textContent, "account_title");
    assert.equal(f.get("#gate-back").hidden, false, "The card can be put down again");
    f.get("#gate-back").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false }, "Put down, the report is still there");
    assert.equal(f.get("#viewer-bar").hidden, false);

    f.get("#viewer-create").onclick();
    await settle();
    assert.equal(f.get("#account-title").textContent, "account_title_create", "Create account opens the card in its create mode");
    f.get("#account-toggle").onclick();
    f.get("#account-email-input").value = ACCOUNT.email;
    f.get("#account-password").value = "a sufficiently long password";
    f.get("#account-form").onsubmit({ preventDefault() {} });
    await settle();
    assert.equal(disk.get("session-token"), "fixture-token");
    f.get("#byok-skip").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false });
    assert.equal(f.get("#viewer-bar").hidden, true, "Signed in, the reader is a user: the bar goes");
    assert.notEqual(f.get("#workbench").dataset.viewer, "true", "...and the rail comes back");
    assert.ok(f.sidebarRefreshes.length > 0, "...with the account's own history");
    f.run('paintActions("completed")');
    assert.ok(headerControls(f).some((node) => node.id === "run-again"), "...and the full actions");
    assert.ok(headerControls(f).some((node) => node.textContent === "delete_run"), "...Delete among them");
  },
  // One form signs in or creates an account. Until 2026-11-14 it showed a
  // returning visitor what only a newcomer needs: how runs are paid for, that
  // creating an account accepts the terms, and a password rule ("at least 10
  // characters") for a password they already have.
  async the_card_in_sign_in_mode_says_only_what_signing_in_needs() {
    // What i18n.apply() repaints on a change of language is each element's
    // key, so the key has to follow the mode too: the card used to turn back
    // into "Sign in" over a create form when the language was switched.
    const keyed = (f, id) => [f.get(id).textContent, f.get(id).dataset.i18n];
    const state = (f) => ({ title: f.get("#account-title").textContent, keys: !f.get("#account-sub").hidden,
      trial: !f.get("#account-sub-trial").hidden, terms: !f.get("#account-legal").hidden,
      label: f.get("#account-password-label").textContent, key: f.get("#account-password-label").dataset.i18n,
      autocomplete: f.get("#account-password").autocomplete });
    const signIn = { title: "account_title", keys: false, trial: false, terms: false,
      label: "account_password_plain", key: "account_password_plain", autocomplete: "current-password" };
    const create = { title: "account_title_create", keys: true, trial: false, terms: true,
      label: "account_password_placeholder", key: "account_password_placeholder", autocomplete: "new-password" };

    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    f.get("#landing-sign-in").onclick();
    await settle();
    assert.deepEqual(state(f), signIn);
    assert.deepEqual(["#account-title", "#account-submit", "#account-toggle"].map((id) => keyed(f, id)),
      [["account_title", "account_title"], ["account_sign_in", "account_sign_in"], ["account_toggle_to_create", "account_toggle_to_create"]]);
    f.get("#account-toggle").onclick();
    await settle();
    assert.deepEqual(state(f), create, "Creating an account: how runs are paid for, the terms, the password rule");
    assert.deepEqual(["#account-title", "#account-submit", "#account-toggle"].map((id) => keyed(f, id)),
      [["account_title_create", "account_title_create"], ["account_create", "account_create"],
       ["account_toggle_to_sign_in", "account_toggle_to_sign_in"]], "...and a change of language repaints this mode, not the other");
    f.get("#account-toggle").onclick();
    await settle();
    assert.deepEqual(state(f), signIn, "...and back again");
    f.get("#gate-back").onclick();
    await settle();
    f.get("#landing-create").onclick();
    await settle();
    assert.deepEqual(state(f), create, "Opened in its create mode, the card is the same as when switched to it");

    // Where the first assessment is free, the newcomer's sentence is the trial's; a returning visitor sees neither.
    const trial = fixture({ access: refused({ ...ACCOUNTS, trial_runs: 1 }) });
    await settle();
    trial.get("#landing-sign-in").onclick();
    await settle();
    assert.deepEqual(state(trial), signIn);
    trial.get("#account-toggle").onclick();
    await settle();
    assert.deepEqual(state(trial), { ...create, keys: false, trial: true });
  },
  async the_key_guide_under_the_keys_form_knows_a_free_run_is_left() {
    // An account with its free assessment still to use is not asked for keys
    // at the door, but may open the form itself; the steps then say what
    // they are for. An account that has used it reads the steps plainly.
    const left = fixture({ access: { status: 200, body: { ok: true,
      account: { ...ACCOUNT, trial_runs_left: 1 }, accounts: { ...ACCOUNTS, trial_runs: 1 } } } });
    await settle();
    assert.equal(shown(left).gate, false, "A free run left: no keys asked for on the way in");
    left.run("showGate(null, { keysOnly: true })");
    await settle();
    assert.equal(left.get("#byok-form").hidden, false);
    assert.equal(left.get("#byok-key-guide-trial").hidden, false);

    const used = fixture({ access: { status: 200, body: { ok: true,
      account: { ...ACCOUNT, trial_runs_left: 0 }, accounts: { ...ACCOUNTS, trial_runs: 1 } } } });
    await settle();
    assert.equal(used.get("#byok-form").hidden, false, "The free run used: keys are asked for");
    assert.equal(used.get("#byok-key-guide-trial").hidden, true);
  },
  // ── The run header ───────────────────────────────────────────────────
  // Its first line read "COMPLETED · 6:12 · 24 sources · deepseek-v4.1-flash-1017
  // · git:08d26f5 · Usage & cost · Stage timing · worker completed". The
  // model, the revision and the worker's word for an ordinary finish are for
  // whoever maintains the thing; they are under one fold now. A run that
  // ended any other way keeps its reason in the line.
  // The tab's name and the landing's sample list are in the reader's
  // language. Until 2026-11-15 the tab kept the served English <title>, and
  // the list was drawn once: a visitor who switched language on the landing
  // kept the names and facts in the language the page had loaded in.
  async a_change_of_language_renames_the_tab_and_redraws_the_landing_samples() {
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    assert.equal(f.run("document.title"), "Academic Commercialization Assessment", "At boot the tab is named from the strings");
    const list = f.get("#landing-sample-list");
    const drawn = list.children;
    assert.equal(drawn.length, 2);
    f.run('document.title = "what the markup said"');
    f.get("#ui-lang").listeners.change();
    await settle();
    assert.equal(f.run("document.title"), "Academic Commercialization Assessment", "...and again when the language changes");
    assert.equal(list.children.length, 2);
    assert.notEqual(list.children[0], drawn[0], "The list is drawn again, in the words of the new language");
    assert.deepEqual(list.children.map((item) => item.children[0].href), drawn.map((item) => item.children[0].href));
    assert.equal(f.requests.filter((r) => r.url === "/api/samples").length, 1, "...from the list it had already read");
  },
  // The one sample written in Chinese is sixth in /api/samples, and the list
  // shows five: on the Chinese landing all five were marked as reports in
  // English, and nothing showed what a Chinese report reads like (#1215). It
  // is second there now; the first, with the decision conclusion, stays first.
  async the_chinese_sample_is_second_on_the_chinese_landing() {
    const listed = [["perovskite-silicon-tandem", "Perovskite-silicon tandem solar cells", "钙钛矿-硅叠层太阳能电池"],
      ["continuous-glucose-monitoring", "Continuous glucose monitoring for diabetes", "糖尿病连续血糖监测"],
      ["robotic-assisted-surgery", "Robotic-assisted surgery", "机器人辅助手术"],
      ["pig-kidney-xenotransplantation", "Pig kidney xenotransplantation", "猪肾异种移植"],
      ["space-based-solar-power", "Space-based solar power", "空间太阳能发电"],
      ["uhvdc-transmission-zh", "特高压直流输电", "", "Simplified Chinese"],
      ["hyperloop", "Hyperloop", "超级高铁（Hyperloop）"],
    ].map(([slug, title, title_zh, language = "English"]) => ({ slug, title, title_zh, language }));
    const f = fixture({ access: refused(ACCOUNTS), replies: { "/api/samples": listed } });
    await settle();
    const list = () => f.get("#landing-sample-list").children.map(({ children: [link] }) => [link.href, link.textContent, link.children[0].textContent]);
    const inEnglish = listed.slice(0, 5).map(({ slug, title }) => [`/samples/${slug}`, title, "Report in English"]);
    assert.deepEqual(list(), inEnglish, "In English, the first five as /api/samples lists them");
    const i18n = await import("../../web/static/js/i18n.js");
    globalThis.document.documentElement ??= {};
    i18n.setLanguage("Simplified Chinese");
    f.get("#ui-lang").listeners.change();
    await settle();
    assert.deepEqual(list(), [
      ["/samples/perovskite-silicon-tandem", "钙钛矿-硅叠层太阳能电池", "英文报告"],
      ["/samples/uhvdc-transmission-zh", "特高压直流输电", "中文报告"],
      ["/samples/continuous-glucose-monitoring", "糖尿病连续血糖监测", "英文报告"],
      ["/samples/robotic-assisted-surgery", "机器人辅助手术", "英文报告"],
      ["/samples/pig-kidney-xenotransplantation", "猪肾异种移植", "英文报告"],
    ], "In Chinese, the Chinese report second and the others after it in their order");
    i18n.setLanguage("English");
    f.get("#ui-lang").listeners.change();
    await settle();
    assert.deepEqual(list(), inEnglish, "And back");
    assert.equal(f.requests.filter((r) => r.url === "/api/samples").length, 1, "...from the list it had already read");
  },
  // The caption under the scorecard names the sample the scorecard is, by its
  // title in /api/samples in the interface's language, and links to it as the
  // list does (#883). Until then it said only "A real run from November 2026"
  // under a list that starts with another report. Here the sample is the
  // sixth listed, past the five the list shows: the caption names it anyway.
  async the_scorecard_caption_names_its_sample_and_links_to_it() {
    const glucose = { slug: "continuous-glucose-monitoring", title: "Continuous glucose monitoring for diabetes",
      title_zh: "糖尿病连续血糖监测", committed: "2026-11-08", commit: "9bd948c", overall_score: 74.0 };
    const others = Array.from({ length: 5 }, (_, i) => ({ slug: `other-${i}`, title: `Other ${i}` }));
    const f = fixture({ access: refused(ACCOUNTS), replies: { "/api/samples": [...others, glucose] } });
    await settle();
    const caption = f.get("#landing-figure-caption");
    const said = () => caption.children.map((part) => (typeof part === "string" ? part : [part.href, part.textContent]));
    // The stand-in strings hold no "{title}", so the link follows the sentence here;
    // tests/test_landing_page.py holds where each language places it.
    assert.deepEqual(said(), ["landing_figure_caption_named",
      ["/samples/continuous-glucose-monitoring", "Continuous glucose monitoring for diabetes"], ""], "Named by its title and linked to its page, in the caption's sentence");
    assert.equal(f.get("#landing-sample-list").children.length, 5);
    // In Chinese: the title the list gives for Chinese, in the Chinese sentence.
    // The real module result.js reads the title's language from.
    const i18n = await import("../../web/static/js/i18n.js");
    globalThis.document.documentElement ??= {};
    i18n.setLanguage("Simplified Chinese");
    f.speech.prefix = "zh:";
    f.get("#ui-lang").listeners.change();
    await settle();
    assert.deepEqual(said(), ["zh:landing_figure_caption_named",
      ["/samples/continuous-glucose-monitoring", "糖尿病连续血糖监测"], ""], "Drawn again in the new language, once");
    assert.equal(f.requests.filter((r) => r.url === "/api/samples").length, 1, "...from the list already read");

    // A list that could not be read, or that does not hold the sample, leaves
    // the caption as the markup has it.
    for (const given of ["unreachable", { status: 500, body: {} }, SAMPLES]) {
      const left = fixture({ access: refused(ACCOUNTS), replies: { "/api/samples": given } });
      await settle();
      assert.deepEqual(left.get("#landing-figure-caption").children, [], JSON.stringify(given));
      assert.equal(left.get("#landing-figure-caption").textContent, "", "...nothing written over it");
    }
  },
  // A run used to leave the product name in the tab, including after a
  // language change or the finished notice was cleared. Compare and a gone
  // run also need names that match the pane currently on screen.
  async a_run_topic_names_the_tab_in_each_language_and_other_panes_reset_it() {
    const runId = "fixture-run";
    const topic = "Fixture topic";
    const progress = { run_id: runId, topic, state: "completed", stage: "Done",
      steps: [], artifacts: [], elapsed_seconds: 60, viewer_can_modify: true };
    const f = fixture({ access: refused(ACCOUNTS),
      replies: { [`/api/runs/${runId}/progress?since=0`]: progress } });
    await settle();
    f.run(`openRun(${JSON.stringify(runId)})`);
    assert.equal(f.run("document.title"), "Academic Commercialization Assessment",
      "The product name remains while the topic heading is an ellipsis");
    f.run(`openRun(${JSON.stringify(runId)}, {known: ${JSON.stringify(progress)}})`);
    await settle();
    assert.equal(f.run("document.title"), `${topic} · Academic Commercialization Assessment`);
    // Switching to another run: the product while B is read, then B's topic.
    const other = { ...progress, run_id: "fixture-run-b", topic: "Second fixture topic" };
    f.run(`openRun(${JSON.stringify(other.run_id)})`);
    assert.equal(f.run("document.title"), "Academic Commercialization Assessment",
      "Run A's name does not stay while run B is read");
    f.run(`openRun(${JSON.stringify(other.run_id)}, {known: ${JSON.stringify(other)}})`);
    assert.equal(f.run("document.title"), "Second fixture topic · Academic Commercialization Assessment");
    f.run(`openRun(${JSON.stringify(runId)}, {known: ${JSON.stringify(progress)}})`);
    assert.equal(f.run("document.title"), `${topic} · Academic Commercialization Assessment`);
    f.run("showCompare()");
    assert.equal(f.run("document.title"), "Compare two runs · Academic Commercialization Assessment");
    f.run(`openRun(${JSON.stringify(runId)}, {known: ${JSON.stringify(progress)}})`);

    f.get("#ui-lang").value = "Simplified Chinese";
    f.get("#ui-lang").listeners.change();
    assert.equal(f.run("document.title"), "学术成果商业化评估",
      "While the switch reads the run again its topic is not known, so the product is named");
    await settle();
    assert.equal(f.run("document.title"), `${topic} · 学术成果商业化评估`);
    await f.hide(true);
    f.run('document.title = "✓ finished notice"');
    await f.hide(false);
    assert.equal(f.run("document.title"), `${topic} · 学术成果商业化评估`,
      "Seeing a finished run again restores the run name");

    // Back to the landing, then Forward to the run: the tab follows the route.
    f.run('location.pathname = "/"; routeFromLocation()');
    assert.equal(f.run("document.title"), "学术成果商业化评估", "Back to New analysis names the product");
    f.run(`location.pathname = "/run/${runId}"; routeFromLocation()`);
    await settle();
    assert.equal(f.run("document.title"), `${topic} · 学术成果商业化评估`, "Forward to the run names it again");

    f.run("showCompare()");
    assert.equal(f.run("document.title"), "对比两次评估 · 学术成果商业化评估");
    f.run(`openRun(${JSON.stringify(runId)}, {known: ${JSON.stringify(progress)}})`);
    // Placeholders are not topics, and another run's name is not carried over.
    f.run('activeRunId = "another-run"; $("#run-title").textContent = "—"');
    assert.equal(f.run("currentTitle()"), "学术成果商业化评估", "The markup's dash is not a topic");
    f.run('$("#run-title").textContent = "  Padded topic  "');
    assert.equal(f.run("currentTitle()"), "Padded topic · 学术成果商业化评估", "The heading is trimmed");
    f.run(`openRun(${JSON.stringify(runId)}, {known: ${JSON.stringify(progress)}})`);
    f.run("showGone()");
    assert.equal(f.run("document.title"), "学术成果商业化评估", "An unopenable run keeps the product name");
    f.run("showCompose()");
    assert.equal(f.run("document.title"), "学术成果商业化评估", "New analysis keeps the product name");
  },
  // The scorecard beside the pitch and the retention line under "How long is
  // my data kept?" are drawn by the page, not marked for i18n.apply(). Until
  // 2026-11-21 both were drawn once: a visitor who switched the landing to
  // Chinese went on reading "Strong", "COMMERCIALIZATION READINESS" and
  // "...stored on this server for 90 days..." until a reload, and one who
  // switched back to English read them in Chinese.
  async a_change_of_language_redraws_the_scorecard_and_the_retention_line() {
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    const frame = f.get("#landing-preview");
    const drawn = frame.children[0];
    const shape = f.summaries[0];
    assert.deepEqual(f.summaries, [shape, SCORES]);
    assert.equal(f.get("#landing-retention").textContent, "byok_retention");
    for (const [prefix, round] of [["zh:", 2], ["en:", 3]]) {
      f.speech.prefix = prefix;
      f.get("#ui-lang").listeners.change();
      await settle();
      assert.deepEqual(f.summaries, [shape, ...Array(round).fill(SCORES)],
        `The scorecard is drawn again (${prefix}), from the scores already read`);
      assert.equal(frame.children.length, 1, "...in place of the one drawn before");
      assert.notEqual(frame.children[0], drawn);
      assert.equal(frame.dataset.state, "shown");
      assert.equal(f.get("#landing-preview-note").hidden, true);
      assert.equal(f.get("#landing-retention").textContent, `${prefix}byok_retention`,
        "The retention line is said in the new language");
    }
    assert.equal(f.requests.filter((r) => r.url === PREVIEW_SCORES).length, 1, "Nothing is asked for again");
    assert.equal(f.requests.filter((r) => r.url === "/health").length, 1);

    // A scorecard that could not be read stays the quiet line in every
    // language, and a retention period the server did not give stays unsaid.
    const missing = fixture({ access: refused(ACCOUNTS), replies: { [PREVIEW_SCORES]: { status: 404, body: {} },
      "/health": "unreachable" } });
    await settle();
    missing.speech.prefix = "zh:";
    missing.get("#ui-lang").listeners.change();
    await settle();
    assert.equal(missing.get("#landing-preview").children.length, 0);
    assert.equal(missing.get("#landing-preview").dataset.state, "missing");
    assert.equal(missing.get("#landing-preview-note").hidden, false);
    assert.equal(missing.get("#landing-retention").textContent, "");
    assert.equal(missing.requests.filter((r) => r.url === PREVIEW_SCORES).length, 1);

    // A change of language while the scores are still on their way leaves the
    // frame waiting, not "missing": the unseen card is drawn again, so the
    // frame follows the new language's height.
    const late = fixture({ access: refused(ACCOUNTS), replies: { [PREVIEW_SCORES]: "late" } });
    await settle();
    const [held] = late.get("#landing-preview").children;
    late.speech.prefix = "zh:";
    late.get("#ui-lang").listeners.change();
    await settle();
    const waited = late.summaries[0];
    assert.deepEqual(late.summaries, [waited, waited]);
    assert.notEqual(late.get("#landing-preview").children[0], held);
    assert.equal(late.get("#landing-preview").children.length, 1);
    assert.equal(late.get("#landing-preview").dataset.state, "loading");
    assert.equal(late.get("#landing-preview-note").hidden, true, "No word of a failure that has not happened");
    late.deliver();
    await settle();
    assert.deepEqual(late.summaries, [waited, waited, SCORES]);
    assert.equal(late.get("#landing-preview").dataset.state, "shown");

    // A deployment with a 1-day retention window uses the singular string in both languages.
    const oneDay = fixture({ access: refused(ACCOUNTS), replies: { "/health": { retention_days: 1, active_runs: 0, max_concurrent: 5 } } });
    await settle();
    assert.equal(oneDay.get("#landing-retention").textContent, "byok_retention_one");
    oneDay.speech.prefix = "zh:";
    oneDay.get("#ui-lang").listeners.change();
    await settle();
    assert.equal(oneDay.get("#landing-retention").textContent, "zh:byok_retention_one");

    // A deployment that keeps what it is given until it is deleted says so in
    // the new language too, as /health puts it: with no retention period.
    const kept = fixture({ access: refused(ACCOUNTS), replies: { "/health": { active_runs: 0, max_concurrent: 5 } } });
    await settle();
    assert.equal(kept.get("#landing-retention").textContent, "byok_retention_forever");
    kept.speech.prefix = "zh:";
    kept.get("#ui-lang").listeners.change();
    await settle();
    assert.equal(kept.get("#landing-retention").textContent, "zh:byok_retention_forever");

    // A deployment that put the landing away draws neither on a change of language.
    const open = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    assert.equal(shown(open).landing, false);
    const before = open.summaries.length;
    open.speech.prefix = "zh:";
    open.get("#ui-lang").listeners.change();
    await settle();
    assert.equal(open.summaries.length, before, "No scorecard is drawn for a landing nobody sees");
    assert.equal(open.get("#landing-preview").children.length, 0);
  },
  // The screenshot of a finished assessment, further down the landing: one
  // file for each theme, width and language, named by the page.
  async the_screenshot_is_asked_for_once_the_landing_stays_in_the_theme_and_language_in_use() {
    const shot = (f) => ({ desk: f.get("#landing-shot").src, phone: f.get("#landing-shot-phone").srcset });
    const sizes = (f) => [f.get("#landing-shot").width, f.get("#landing-shot").height,
      f.get("#landing-shot-phone").width, f.get("#landing-shot-phone").height];
    const file = (size, theme, language) => `/static/landing/decision-conclusion-${size}-${theme}-${language}.png`;
    const f = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false });
    assert.deepEqual(shot(f), { desk: undefined, phone: undefined },
      "Not before the deployment has said the landing stays: the picture is below the first screen");
    f.answer();
    await settle();
    assert.deepEqual(shot(f), { desk: file("desktop", "light", "en"), phone: file("phone", "light", "en") });
    assert.deepEqual(sizes(f), [1744, 836, 764, 1416], "Each file's own size, so the page does not move when it loads");
    assert.equal(f.get("#landing-shot").alt, "landing_shot_alt", "Described in the reader's language");
    // The interface language changes: the capture of the interface changes with it.
    f.run('i18n.language = () => "Simplified Chinese"');
    f.get("#ui-lang").listeners.change();
    await settle();
    assert.deepEqual(shot(f), { desk: file("desktop", "light", "zh"), phone: file("phone", "light", "zh") });
    assert.deepEqual(sizes(f), [1744, 836, 764, 1336]);
    // The system goes dark while the page is open, and the page is told.
    assert.equal(f.system.heard.length, 1, "The page listens for the system's theme once");
    f.system.dark = true;
    f.system.heard[0]();
    assert.deepEqual(shot(f), { desk: file("desktop", "dark", "zh"), phone: file("phone", "dark", "zh") });
    // A theme the reader chose with the toggle wins over the system's.
    f.run('document.documentElement.dataset.theme = "light"; paintLandingShot()');
    assert.equal(shot(f).desk, file("desktop", "light", "zh"));
    f.run('document.documentElement.dataset.theme = "dark"; i18n.language = () => "English"; paintLandingShot()');
    assert.deepEqual(shot(f), { desk: file("desktop", "dark", "en"), phone: file("phone", "dark", "en") });

    // A visit that starts in a dark system gets the dark capture from the first.
    const night = fixture({ access: refused(ACCOUNTS), dark: true });
    await settle();
    assert.deepEqual(shot(night), { desk: file("desktop", "dark", "en"), phone: file("phone", "dark", "en") });

    // A deployment that puts the landing away again never asks for the picture,
    // and a change of language there has no picture to change.
    const open = fixture({ access: { status: 200, body: { ok: true } }, hold: true });
    await settle();
    assert.equal(shown(open).landing, true);
    open.answer();
    await settle();
    assert.equal(shown(open).landing, false);
    open.get("#ui-lang").listeners.change();
    assert.deepEqual(shot(open), { desk: undefined, phone: undefined });
    assert.equal(open.system.heard.length, 0);
  },
  // A run on the live site failed at the evidence step on an OCR model, and
  // the one prominent button was "Resume from checkpoint": the same step, on
  // the same model, for another of the day's runs.
  async a_run_that_did_not_finish_offers_what_fits_its_cause() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const OCR = "qwen-vl-ocr-2025-11-20";
    const agents = (model, each) => ["Academic Literature Analyst for x", "Patent Landscape Analyst for x",
      "Market and Competitive Intelligence Analyst for x"].map((role) => ({ role, model, requests: 3, completion_tokens: each * 3 }));
    const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
    const paint = (state, facts, { committed = ["retrieval"], canModify = true } = {}) => {
      f.run(`activeRunId = "fixture-run"; paintActions(${JSON.stringify(state)}, ${JSON.stringify({ committed_nodes: committed })},
        ${canModify}, ${JSON.stringify(facts)})`);
      // "Behind More" is in the row and hidden until More is pressed.
      const all = f.get("#run-actions").children.flatMap(flat);
      const top = f.get("#run-actions").children.filter((node) => !node.hidden);
      const named = (node) => node.id || node.textContent;
      return { top: top.map(named), all: all.map(named),
        main: all.filter((node) => String(node.className).includes("btn--primary")).map(named),
        button: (name) => all.find((node) => named(node) === name),
        advice: f.get("#run-advice").hidden ? null : f.get("#run-advice").textContent,
        note: f.get("#run-resume-note").hidden ? null : f.get("#run-resume-note").textContent };
    };

    // The run that prompted this: its model's name says it is another kind of model.
    let page = paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents(OCR, 280) } });
    assert.deepEqual(page.main, ["run-fix"], "Changing the model is the one main action");
    assert.equal(page.top[0], "run-fix", "...and comes first");
    assert.equal(page.button("run-fix").textContent, "Change the model");
    assert.equal(page.button("run-fix").type, "button");
    assert.equal(page.button("run-fix").listeners.click, f.run("openKeyForm"), "It opens the key form, where the model can be changed alone");
    assert.equal(page.button("resume").className, "btn btn--secondary", "Resuming is still there, and is no longer the main thing");
    assert.match(page.advice, new RegExp(`^The model this run used, ${OCR}, does not look like a general chat model\\.`));
    assert.ok(!page.all.includes("run-compare"), "No report was written: nothing to compare");
    assert.equal(page.note, "On the same model it starts again at the evidence analysis and reuses what was saved before it; "
      + "on another model only the search results are reused.",
      "No allowance on this deployment and no model known to the page: neither is guessed");

    // An ordinary model whose evidence answers were far shorter than any saved run's.
    page = paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents("some-model", 280) } });
    assert.deepEqual(page.main, ["run-fix"]);
    assert.match(page.advice, /^Each answer some-model gave in the evidence step was under 500 tokens/);
    // The same cause with answers of ordinary length: resuming is the main action, and nothing is said about the model.
    page = paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents("some-model", 900) } });
    assert.deepEqual([page.main, page.advice, page.all.includes("run-fix")], [["resume"], null, false]);

    // A key the provider refused: the key form, named for that.
    page = paint("failed", { error_code: "provider_auth", funded_by: "own_keys", artifacts: [] });
    assert.deepEqual(page.main, ["run-fix"]);
    assert.equal(page.button("run-fix").textContent, "Check your API keys");
    assert.equal(page.advice, null);
    // The same refusal on the deployment's keys: not the reader's key, so no such button, and nothing is the main action.
    page = paint("failed", { error_code: "provider_auth", funded_by: "deployment", artifacts: [] });
    assert.deepEqual([page.main, page.all.includes("run-fix")], [[], false]);
    assert.equal(page.button("resume").className, "btn btn--secondary");

    // Out of time with a checkpoint: resuming is the main action.
    page = paint("timeout", { error_code: "timeout_resumable", funded_by: "own_keys", artifacts: ["sources"] });
    assert.deepEqual(page.main, ["resume"]);
    // Out of time with nothing saved: the same topic as a new run, in the row and not behind More.
    page = paint("timeout", { error_code: "timeout", funded_by: "own_keys", artifacts: [] }, { committed: [] });
    assert.deepEqual(page.main, ["run-again"]);
    assert.ok(page.top.includes("run-again") && !page.all.includes("resume"));
    assert.equal(page.note, null, "Nothing to resume from: no note about resuming");
    // Otherwise "Run again" stays behind More.
    page = paint("failed", { error_code: "provider_unreachable", funded_by: "own_keys", artifacts: ["sources"] });
    assert.ok(!page.top.includes("run-again") && page.all.includes("run-again"));
    // The same cause with nothing saved: the page tells the guide so, and the
    // main action is one that exists.
    page = paint("failed", { error_code: "provider_unreachable", funded_by: "own_keys", artifacts: [] }, { committed: [] });
    assert.deepEqual(page.main, ["run-again"]);
    assert.ok(page.top.includes("run-again") && !page.all.includes("resume"));

    // Someone else's run: nothing of this is theirs.
    page = paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents(OCR, 280) } }, { canModify: false });
    assert.deepEqual([page.main, page.advice, page.note, page.all.includes("run-fix"), page.all.includes("resume")],
      [[], null, null, false, false]);

    // Comparing reads two reports: offered for a run that wrote one, whatever its end.
    assert.ok(paint("completed", { artifacts: ["report", "scores", "sources"] }).all.includes("run-compare"));
    assert.ok(paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["report", "sources"] })
      .all.includes("run-compare"));
    assert.ok(!paint("cancelled", { funded_by: "own_keys", artifacts: ["sources"] }).all.includes("run-compare"));
    // A run first seen by its state alone is offered what it always was.
    f.run('activeRunId = "fixture-run"; paintActions("failed", { committed_nodes: ["retrieval"] })');
    const legacy = f.get("#run-actions").children;
    assert.equal(legacy.find((node) => node.textContent === "resume").className, "btn btn--primary");
    assert.ok(legacy.flatMap(flat).some((node) => node.id === "run-compare"));

    // The note beside "Resume" names the model a resume would use now.
    f.run('deploymentModel = "qwen3.8-max"; quotaEnabled = true; lastQuota = { remaining: 2, limit: 3 }');
    page = paint("failed", { error_code: "provider_unreachable", funded_by: "deployment", artifacts: ["sources"],
      usage: { agents: agents("deepseek-v4.1-flash-1017", 900) } });
    assert.equal(page.note, "Resuming uses one more of today's runs. The search results are reused. Every step after them runs "
      + "again, because saved steps can only be reused on the model that made them. It will run on qwen3.8-max, not on "
      + "deepseek-v4.1-flash-1017, which this run used.");
    // An account's own keys: the model saved with the account now, asked of the server.
    // The page's client is a module and cannot be changed in place: the name is given another object with two answers of its own.
    f.run(`accountMode = true; accountKeysSaved = true;
      api = { ...api, savedKeys: async () => ({ saved: true, llm_model: "qwen3.8-max" }), getByok: () => null }`);
    page = paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents(OCR, 280) } });
    assert.ok(!page.note.includes("It will run on"), "Not said before the server has answered");
    await settle();
    assert.ok(f.get("#run-resume-note").textContent.endsWith(`It will run on qwen3.8-max, not on ${OCR}, which this run used.`));
    // Keys kept in the tab are what a resume would send: their model, with nothing asked.
    f.run('api = { ...api, savedKeys: async () => { throw new Error("not asked"); }, getByok: () => ({ model: "tab-model" }) }');
    page = paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents(OCR, 280) } });
    assert.ok(page.note.endsWith(`It will run on tab-model, not on ${OCR}, which this run used.`));

    // An answer that comes back after the page has painted another run's
    // actions is that other run's no longer: it is not written over them.
    f.run(`savedResumeModel = { runId: null, pending: null, known: false, model: null };
      globalThis.heldKeys = new Promise((resolve) => { globalThis.letGo = resolve; });
      api = { ...api, savedKeys: () => globalThis.heldKeys, getByok: () => null }`);
    paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents(OCR, 280) } });
    page = paint("failed", { error_code: "provider_unreachable", funded_by: "deployment", artifacts: ["sources"] });
    assert.ok(page.note.endsWith("It will run on qwen3.8-max."));
    f.run('globalThis.letGo({ saved: true, llm_model: "late-model" })');
    await settle();
    assert.ok(f.get("#run-resume-note").textContent.endsWith("It will run on qwen3.8-max."), "The late answer is dropped");

    // The model can be changed in the key form. When the form closes, the
    // note says the model that is saved now.
    f.run(`savedResumeModel = { runId: null, pending: null, known: false, model: null };
      globalThis.savedNow = "first-model"; showGate = async () => { globalThis.savedNow = "changed-in-the-form"; };
      api = { ...api, savedKeys: async () => ({ saved: true, llm_model: globalThis.savedNow }), getByok: () => null }`);
    paint("failed", { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: agents(OCR, 280) } });
    await settle();
    assert.ok(f.get("#run-resume-note").textContent.includes("It will run on first-model,"));
    f.run("openKeyForm()");
    await settle();
    assert.ok(f.get("#run-resume-note").textContent.includes("It will run on changed-in-the-form,"),
      "Read again after the form: the run would now use the model chosen there");
  },

  async resume_note_waits_for_late_facts_without_touching_other_runs() {
    const checkpointing = { committed_nodes: ["retrieval"] };
    const facts = { error_code: "provider_unreachable", funded_by: "deployment", artifacts: ["sources"],
      usage: { agents: [
        { role: "Academic Literature Analyst for x", model: "model-a", requests: 1, completion_tokens: 900 },
        { role: "Patent Landscape Analyst for x", model: "model-a", requests: 1, completion_tokens: 900 },
        { role: "Market and Competitive Intelligence Analyst for x", model: "model-a", requests: 1, completion_tokens: 900 },
      ] } };
    const expected = "Resuming uses one more of today's runs. The search results are reused. Every step after them runs "
      + "again, because saved steps can only be reused on the model that made them. It will run on model-b, not on "
      + "model-a, which this run used.";
    const events = {
      run: (f) => f.run(`activeRunId = "run-a"; paintActions("failed", ${JSON.stringify(checkpointing)}, true, ${JSON.stringify(facts)})`),
      health: (f) => f.run('noteHealthFacts({ llm_model: "model-b" })'),
      quota: (f) => f.run('quotaEnabled = true; lastQuota = { remaining: 2, limit: 3 }; paintQuota()'),
    };
    const orders = [
      ["run", "health", "quota"], ["run", "quota", "health"],
      ["health", "run", "quota"], ["health", "quota", "run"],
      ["quota", "run", "health"], ["quota", "health", "run"],
    ];
    const rendered = [];
    for (const order of orders) {
      const f = fixture({ access: { status: 200, body: { ok: true } } });
      await settle();
      for (const event of order) await events[event](f);
      await settle();
      assert.equal(f.get("#run-resume-note").textContent, expected, order.join(" → "));
      assert.equal(JSON.stringify(f.run("resumeModels")), JSON.stringify({ model: "model-b", ranOn: "model-a" }), order.join(" → "));
      rendered.push(f.get("#run-resume-note").textContent);
    }
    assert.ok(rendered.every((note) => note === rendered[0]), "All six answer orders converge on one note");

    // A repeated health answer for the same deployment model changes no part
    // of the live note, including its hidden state or text node.
    const same = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    await events.health(same);
    await events.quota(same);
    await events.run(same);
    await settle();
    const note = same.get("#run-resume-note");
    let text = note.textContent, hidden = note.hidden, textWrites = 0, hiddenWrites = 0;
    Object.defineProperties(note, {
      textContent: { configurable: true, get: () => text, set: (value) => { textWrites += 1; text = String(value); } },
      hidden: { configurable: true, get: () => hidden, set: (value) => { hiddenWrites += 1; hidden = Boolean(value); } },
    });
    await same.run('noteHealthFacts({ llm_model: "model-b" })');
    assert.deepEqual([textWrites, hiddenWrites], [0, 0], "The same model never redraws the note");
    await same.run('noteHealthFacts({ llm_model: "model-c" })');
    assert.equal(textWrites, 1, "A changed model redraws the note once");
    assert.ok(note.textContent.includes("It will run on model-c,"));

    // A late deployment answer has nowhere to write after a non-resumable run
    // replaces the old one, or after the reader opens a new analysis.
    const moved = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    moved.run('deploymentModel = "model-a"');
    await events.run(moved);
    moved.run(`activeRunId = "run-b"; paintActions("completed", { committed_nodes: [] }, true,
      { funded_by: "deployment", artifacts: ["report"] })`);
    const oldText = moved.get("#run-resume-note").textContent;
    await moved.run('noteHealthFacts({ llm_model: "model-b" })');
    assert.equal(moved.get("#run-resume-note").hidden, true);
    assert.equal(moved.get("#run-resume-note").textContent, oldText);
    moved.run("showCompose()");
    await moved.run('noteHealthFacts({ llm_model: "model-c" })');
    assert.equal(moved.get("#run-resume-note").hidden, true);
    assert.equal(moved.get("#run-resume-note").textContent, oldText);

    const lateKeys = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    lateKeys.run(`accountMode = true; accountKeysSaved = true;
      globalThis.heldSavedKeys = new Promise((resolve) => { globalThis.releaseSavedKeys = resolve; });
      api = { ...api, getByok: () => null, savedKeys: () => globalThis.heldSavedKeys };
      activeRunId = "own-run";
      paintActions("failed", ${JSON.stringify(checkpointing)}, true,
        { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"], usage: ${JSON.stringify(facts.usage)} })`);
    const pendingText = lateKeys.get("#run-resume-note").textContent;
    lateKeys.run(`activeRunId = "next-run"; paintActions("completed", { committed_nodes: [] }, true,
      { funded_by: "deployment", artifacts: ["report"] })`);
    lateKeys.run('globalThis.releaseSavedKeys({ saved: true, llm_model: "late-model" })');
    await settle();
    assert.equal(lateKeys.get("#run-resume-note").hidden, true);
    assert.equal(lateKeys.get("#run-resume-note").textContent, pendingText,
      "A saved-key answer from the prior run cannot rewrite the next run");

    const lateComposer = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    lateComposer.run(`accountMode = true; accountKeysSaved = true;
      globalThis.heldSavedKeys = new Promise((resolve) => { globalThis.releaseSavedKeys = resolve; });
      api = { ...api, getByok: () => null, savedKeys: () => globalThis.heldSavedKeys };
      activeRunId = "own-run";
      paintActions("failed", ${JSON.stringify(checkpointing)}, true,
        { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"], usage: ${JSON.stringify(facts.usage)} })`);
    const composerText = lateComposer.get("#run-resume-note").textContent;
    const composerHidden = lateComposer.get("#run-resume-note").hidden;
    lateComposer.run("showCompose()");
    lateComposer.run('globalThis.releaseSavedKeys({ saved: true, llm_model: "late-model" })');
    await settle();
    assert.equal(lateComposer.get("#run-resume-note").hidden, composerHidden);
    assert.equal(lateComposer.get("#pane-run").hidden, true, "The old run pane stays closed");
    assert.equal(lateComposer.get("#run-resume-note").textContent, composerText,
      "A saved-key answer cannot bring the old note back into a new analysis");

    // Own-key models come from saved account settings. A health poll neither
    // clears that model while the answer is pending nor starts another lookup.
    const own = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    own.run(`accountMode = true; accountKeysSaved = true; globalThis.savedKeyCalls = 0;
      api = { ...api, getByok: () => null, savedKeys: async () => {
        globalThis.savedKeyCalls += 1; return { saved: true, llm_model: "saved-model" };
      } };
      activeRunId = "own-run";
      paintActions("failed", ${JSON.stringify(checkpointing)}, true,
        { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"], usage: ${JSON.stringify(facts.usage)} })`);
    await settle();
    const ownText = own.get("#run-resume-note").textContent;
    assert.ok(ownText.includes("It will run on saved-model,"));
    await own.run('noteHealthFacts({ llm_model: "deployment-model" })');
    own.run(`paintActions("failed", ${JSON.stringify(checkpointing)}, true,
      { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"], usage: ${JSON.stringify(facts.usage)} })`);
    await settle();
    assert.equal(own.get("#run-resume-note").textContent, ownText);
    assert.equal(own.run("globalThis.savedKeyCalls"), 1, "Health and action refreshes reuse the saved-key answer");

    // The toast receives the very model pair used to draw the note.
    const toastRun = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    toastRun.run(`deploymentModel = "model-b"; quotaEnabled = true;
      lastQuota = { remaining: 2, limit: 3 };
      api = { ...api, getByok: () => null, resumeRun: async () => ({ run_id: "resumed-run" }) };
      performPaidRequest = async (request, deliver) => deliver(await request(null));
      openRun = async (runId) => { activeRunId = runId; };
      showToast = (_container, message) => { globalThis.lastResumeToast = message; };
      activeRunId = "run-a";
      paintActions("failed", ${JSON.stringify(checkpointing)}, true, ${JSON.stringify(facts)})`);
    const resume = toastRun.get("#run-actions").children.find((button) => button.textContent === "resume");
    await resume.listeners.click();
    const expectedToast = toastRun.run(`runView.resumedToast(${JSON.stringify(checkpointing.committed_nodes)}, null,
      { model: "model-b", ranOn: "model-a" })`);
    assert.equal(toastRun.run("globalThis.lastResumeToast"), expectedToast,
      "The started run's toast uses the pair from the note beside its button");

    // A failed /health read does not touch an already rendered note.
    const failed = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    failed.run(`deploymentModel = "model-b"; quotaEnabled = true;
      lastQuota = { remaining: 2, limit: 3 };
      activeRunId = "run-a";
      paintActions("failed", ${JSON.stringify(checkpointing)}, true, ${JSON.stringify(facts)});
      api = { ...api, health: async () => { throw new Error("offline"); } };
      healthFactsKnown = false; healthFactsAsked = false;`);
    const beforeFailure = failed.get("#run-resume-note").textContent;
    failed.run("learnHealthFacts()");
    await settle();
    assert.equal(failed.get("#run-resume-note").textContent, beforeFailure);
  },

  async resume_note_refreshes_saved_model_when_run_reopened() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const checkpointing = { committed_nodes: ["retrieval"] };
    const facts = { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: [{ model: "model-a" }] } };
    f.run(`accountMode = true; accountKeysSaved = true; globalThis.currentSavedModel = "model-one";
      globalThis.savedKeyCalls = 0;
      api = { ...api, getByok: () => null, savedKeys: async () => {
        globalThis.savedKeyCalls += 1; return { saved: true, llm_model: globalThis.currentSavedModel };
      } };
      activeRunId = "own-run";
      paintActions("failed", ${JSON.stringify(checkpointing)}, true, ${JSON.stringify(facts)})`);
    await settle();
    assert.ok(f.get("#run-resume-note").textContent.includes("It will run on model-one,"));
    f.run(`showCompose(); globalThis.currentSavedModel = "model-two"; showRun("own-run");
      paintActions("failed", ${JSON.stringify(checkpointing)}, true, ${JSON.stringify(facts)})`);
    await settle();
    assert.ok(f.get("#run-resume-note").textContent.includes("It will run on model-two,"),
      "Returning to the same run reads the saved model again");
    assert.equal(f.run("globalThis.savedKeyCalls"), 2);
  },

  async resume_note_retries_failed_saved_key_reads() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const checkpointing = { committed_nodes: ["retrieval"] };
    const facts = { error_code: "quality_checks", funded_by: "own_keys", artifacts: ["sources"],
      usage: { agents: [{ model: "model-a" }] } };
    f.run(`accountMode = true; accountKeysSaved = true; globalThis.savedKeyCalls = 0;
      api = { ...api, getByok: () => null, savedKeys: async () => {
        globalThis.savedKeyCalls += 1;
        if (globalThis.savedKeyCalls === 1) throw new Error("temporary failure");
        return { saved: true, llm_model: "recovered-model" };
      } };
      activeRunId = "own-run";
      paintActions("failed", ${JSON.stringify(checkpointing)}, true, ${JSON.stringify(facts)})`);
    await settle();
    assert.ok(!f.get("#run-resume-note").textContent.includes("It will run on"));
    f.run(`paintActions("failed", ${JSON.stringify(checkpointing)}, true, ${JSON.stringify(facts)})`);
    await settle();
    assert.equal(f.run("globalThis.savedKeyCalls"), 2, "The failed key read is retried");
    assert.ok(f.get("#run-resume-note").textContent.includes("It will run on recovered-model,"));
  },

  // A run takes minutes and does not need the page it was started from.
  async a_run_that_is_going_says_the_page_can_be_closed() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const leave = f.get("#run-leave"), offer = f.get("#run-leave-notify");
    const paint = (body) => f.run(`paintHeader(${JSON.stringify({ topic: "t", ...body })})`);
    paint({ state: "running", viewer_can_modify: true });
    assert.equal(leave.hidden, false);
    assert.equal(f.get("#run-leave-text").textContent, "You can close this page. Find the finished assessment in your run history.");
    assert.equal(offer.hidden, true, "No account, or no mail on this deployment: no email to offer");
    // An account on a deployment that sends no mail: an offer there would
    // open a setting that does nothing.
    f.run("accountMode = true; authConfig = { enabled: true, notices: false }; accountNotify = false");
    paint({ state: "running", viewer_can_modify: true });
    assert.deepEqual([leave.hidden, offer.hidden], [false, true]);
    f.run("authConfig = { enabled: true }");
    paint({ state: "running", viewer_can_modify: true });
    assert.equal(offer.hidden, true, "Not said by the deployment: not assumed");
    // An account on a deployment that sends mail, which has not asked for the email: offered, and it opens the settings.
    f.run("accountMode = true; authConfig = { enabled: true, notices: true }; accountNotify = false");
    paint({ state: "running", viewer_can_modify: true });
    assert.equal(offer.hidden, false);
    assert.equal(offer.textContent, "Email me when it finishes");
    assert.equal(offer.listeners.click, f.run("openAccountSettings"));
    f.run("accountNotify = true");
    paint({ state: "running", viewer_can_modify: true });
    assert.equal(offer.hidden, true, "Already asked for");
    assert.equal(leave.hidden, false);
    // Not said of a run that is over, nor to a reader of someone else's.
    for (const state of ["completed", "failed", "cancelled", "timeout", "unknown"]) {
      paint({ state, viewer_can_modify: true });
      assert.equal(leave.hidden, true, state);
    }
    f.run("accountNotify = false");
    paint({ state: "running", viewer_can_modify: false });
    assert.deepEqual([leave.hidden, offer.hidden], [true, true]);
  },

  async the_header_folds_what_only_a_maintainer_reads() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const usage = { total_tokens: 100, agents: [{ model: "deepseek-v4.1-flash-1017" }, { model: "deepseek-v4.1-flash-1017" }] };
    const revision = "git:08d26f5" + "0".repeat(33);
    const paint = (body) => f.run(`paintHeader(${JSON.stringify({ topic: "Solid oxide fuel cells", usage, pipeline_revision: revision, ...body })})`);
    const tech = f.get("#run-tech-details"), terminal = f.get("#run-terminal");

    paint({ state: "completed", terminal: { record_state: "committed", reason_code: "worker_completed" } });
    assert.equal(tech.hidden, false);
    assert.equal(f.get("#run-tech-label").textContent, "· Technical details");
    assert.equal(f.get("#run-identity").textContent, "deepseek-v4.1-flash-1017 · git:08d26f5", "The model and the revision, inside the fold");
    assert.deepEqual(tech.children, [terminal], "An ordinary finish: the worker's word for it goes inside too");
    assert.equal(terminal.textContent, "· worker completed", "...with its text as it was, for whoever opens it");
    assert.equal(f.get("#run-status-record").placedBefore, undefined);

    // The same for the other ordinary endings: the worker's word says what
    // the state already says ("worker failed" beside a pill that reads FAILED).
    const ordinary = [
      { state: "failed", terminal: { record_state: "committed", reason_code: "worker_exception" } },
      { state: "timeout", terminal: { record_state: "committed", reason_code: "hard_timeout" } },
      { state: "cancelled", terminal: { record_state: "committed", reason_code: "user_cancelled" } },
    ];
    for (const body of ordinary) {
      paint(body);
      assert.deepEqual(tech.children.at(-1), terminal, `${JSON.stringify(body)} goes inside the fold`);
      assert.equal(f.get("#run-status-record").placedBefore, undefined, "...and is not left in the line");
      assert.equal(tech.hidden, false);
      assert.equal(f.run(`runView.isOrdinaryEnding(${JSON.stringify(body.terminal)}, ${JSON.stringify(body.state)})`), true);
    }
    const folded = tech.children.length;

    // Anything else is not folded: the reason is put back in the line. A
    // record that is missing or unreadable, a reason that disagrees with the
    // state, or one this page does not know, is not an ordinary ending.
    const endings = [
      { state: "completed", terminal: { record_state: "unreadable", reason_code: "worker_completed" } },
      { state: "failed", terminal: { record_state: "unreadable", reason_code: "worker_exception" } },
      { state: "failed", terminal: null },
      { state: "failed", terminal: { record_state: "committed", reason_code: "hard_timeout" } },
      { state: "cancelled", terminal: { record_state: "committed", reason_code: "worker_exception" } },
      { state: "completed", terminal: null },
      { state: "failed", terminal: { record_state: "committed", reason_code: "worker_completed" } },
      // A finished run whose record gives any other reason: not the plain case.
      { state: "completed", terminal: { record_state: "committed", reason_code: "status_reconciled" } },
    ];
    for (const [index, body] of endings.entries()) {
      paint(body);
      assert.equal(f.get("#run-status-record").placedBefore.length, index + 1, `${JSON.stringify(body)} stays in the line`);
      assert.equal(f.get("#run-status-record").placedBefore.at(-1), terminal);
      assert.equal(tech.children.length, folded, "...and is not put in the fold again");
      assert.equal(tech.hidden, false, "The fold is still there for the model and the revision");
    }
    for (const body of endings) {
      assert.equal(f.run(`runView.isPlainCompletion(${JSON.stringify(body.terminal)}, ${JSON.stringify(body.state)})`), false);
      assert.equal(f.run(`runView.isOrdinaryEnding(${JSON.stringify(body.terminal)}, ${JSON.stringify(body.state)})`), false);
    }
    assert.equal(f.run('runView.isPlainCompletion({ reason_code: "worker_completed" }, "completed")'), true);

    // Nothing to put in it: no fold.
    f.run('paintHeader({ topic: "t", state: "running" })');
    assert.equal(tech.hidden, true);
    assert.equal(f.get("#run-identity").textContent, "");
  },
  // ── The header a reader of a shared link is shown ────────────────────
  // A shared link is how a report travels: a technology transfer office or
  // an investor forwards it to a colleague. Until 2026-11-21 that colleague
  // read the header written for whoever ran it: "COMPLETED · 3:57", the
  // source counts, "About 31.8k tokens · no cost shown, as no unit price is
  // on record yet for qwen3.8-2.4t-a95b; see your provider's console for the
  // exact amount", two folds and a paragraph about resuming, some 430 px
  // before the report (production run 20261120T131247Z). They have no
  // console, the 3:57 was the resume's part of a 29-minute assessment, and
  // nothing said when the evidence was gathered.
  async a_reader_of_a_shared_run_is_shown_a_header_written_for_them() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    for (const id of ["run-assessed", "run-model", "run-print-elapsed"]) assert.ok(hiddenAtStart.includes(id), `#${id} starts hidden in the markup`);
    const MODEL = "qwen3.8-2.4t-a95b";
    const PARENT = "20261120T125001Z-" + "b".repeat(32);
    // The two reads of that run, in the shape the API gives them.
    const resumed = {
      run_id: "20261120T131247Z-55c74e5736d56d0f54ba79d24f1bbae7", topic: "Solid oxide fuel cells",
      state: "completed", elapsed_seconds: 237, funded_by: "own_keys", llm_model: MODEL,
      daily_charge: "not_charged", source_counts: { academic: 12, patent: 8, market: 9 },
      usage: { total_tokens: 31_800, cost_usd: null, cost_complete: false, unpriced_models: [MODEL],
        accounting_scope: "crew_nodes", agents: [{ role: "Scorer", model: MODEL, total_tokens: 31_800 }] },
      usage_accounting: { state: "complete" },
      auxiliary_usage: { record_state: "recorded", call_count: 1, observed_tokens: 12, observed_cost_usd: 0.0001 },
      stage_timings: [{ stage: "Agent 6 — Commercialization Scoring", started_at: "2026-11-20T13:12:50+00:00", duration_seconds: 230 }],
      pipeline_revision: "git:49ad312" + "0".repeat(33),
      terminal: { record_state: "committed", reason_code: "worker_completed" },
      recovery: { state: "reused", source_run_id: PARENT, next_node: "scorer",
        reused_nodes: ["retrieval", "academic", "patent", "market", "writer", "reviewer"] },
      lineage: {
        earlier: [{ run_id: PARENT, record: "available", state: "failed", elapsed_seconds: 1531, total_tokens: 124_600,
          usage_state: "lower_bound", cost_usd: null, cost_complete: false }],
        combined: { runs: 2, elapsed_seconds: 1768, elapsed_complete: true, total_tokens: 156_400,
          usage_state: "lower_bound", cost_usd: null, cost_complete: false },
      },
    };
    const paint = (body) => f.run(`paintHeader(${JSON.stringify(body)})`);
    const shown = (id) => (f.get(id).hidden ? null : f.get(id).textContent);
    const line = () => ["#run-assessed", "#run-model", "#run-elapsed", "#run-eta", "#run-sources"].map(shown);
    const folds = () => ["#run-usage-details", "#run-timing-details", "#run-tech-details", "#run-lineage"]
      .map((id) => !f.get(id).hidden);

    // Its owner: the header as it was, every word of it.
    paint({ ...resumed, viewer_can_modify: true });
    assert.deepEqual(line(), [null, null, "3:57", null, "· 29 sources · 12 academic · 8 patent · 9 market"]);
    assert.equal(f.get("#run-print-elapsed").textContent, "· took 29:28 in all");
    assert.equal(shown("#run-print-elapsed"), null);
    assert.deepEqual(folds(), [true, true, true, true]);
    assert.match(f.get("#run-usage-label").textContent, /see your provider's console for the exact amount$/);
    assert.match(f.get("#run-lineage").children.join(""), /In all: 29:28 \(3:57 here \+ 25:31 before\)/);

    // Anyone else: when, on what, how long in all; nothing about tokens, money, stages or resuming.
    for (const reader of [{ viewer_can_modify: false }, { viewer_can_modify: null }]) {
      paint({ ...resumed, ...reader });
      assert.deepEqual(line(), ["Assessed 20 Nov 2026 (UTC)", `· Model: ${MODEL}`, "· took 29:28 in all", null, ""], JSON.stringify(reader));
      assert.equal(f.get("#run-print-elapsed").textContent, "", "A shared run has only its existing duration");
      assert.deepEqual(folds(), [false, false, false, false], "No token count, no cost, no stage times, no resume paragraph");
      assert.equal(f.get("#run-assessed").title, "Dates are in UTC.");
      // Not hidden with the words still in them: a hidden fold is still in the page's text.
      assert.deepEqual(["#run-usage", "#run-timing", "#run-identity"].map((id) => f.get(id).textContent), ["", "", ""]);
      assert.equal(f.get("#run-usage").title, "");
      assert.equal(f.get("#run-usage-label").textContent, "· Usage & cost");
    }
    // An anonymous reader is one whatever the read says.
    f.run("viewerMode = true");
    paint({ ...resumed, viewer_can_modify: true });
    assert.equal(shown("#run-assessed"), "Assessed 20 Nov 2026 (UTC)");
    assert.deepEqual(folds(), [false, false, false, false]);
    f.run("viewerMode = false");

    // The owner again: nothing of the reader's header is left behind.
    paint({ ...resumed, viewer_can_modify: true });
    assert.deepEqual(line(), [null, null, "3:57", null, "· 29 sources · 12 academic · 8 patent · 9 market"]);
    paint({ ...resumed, viewer_can_modify: true, lineage: { ...resumed.lineage,
      combined: { ...resumed.lineage.combined, elapsed_complete: false } } });
    assert.equal(shown("#run-elapsed"), "3:57");
    assert.equal(f.get("#run-print-elapsed").textContent, "", "The known child time is not the whole assessment time");
    paint({ ...resumed, viewer_can_modify: true, lineage: null, recovery: null, elapsed_seconds: 1264 });
    assert.equal(shown("#run-elapsed"), "21:04");
    assert.equal(f.get("#run-print-elapsed").textContent, "· took 21:04");

    const reader = (body) => { paint({ ...resumed, viewer_can_modify: false, ...body }); return line().slice(0, 3); };
    // A run that is not a resume: its own time, said as what it took.
    assert.deepEqual(reader({ recovery: null, lineage: null, run_id: "20261120T131247Z-" + "c".repeat(32) }),
      ["Assessed 20 Nov 2026 (UTC)", `· Model: ${MODEL}`, "· took 3:57"]);
    // A total the server cannot vouch for (an earlier run's time is not known) is not written.
    assert.deepEqual(reader({ lineage: { ...resumed.lineage, combined: { ...resumed.lineage.combined, elapsed_complete: false } } }),
      ["Assessed 20 Nov 2026 (UTC)", `· Model: ${MODEL}`, ""]);
    // The evidence was gathered when the first run began: a chain over two days says both.
    const older = "20261118T231500Z-" + "d".repeat(32);
    assert.deepEqual(reader({ lineage: { ...resumed.lineage, earlier: [...resumed.lineage.earlier, { run_id: older, record: "missing" }] } })[0],
      "Assessed 18 Nov 2026 – 20 Nov 2026 (UTC)");
    // A resume that could reuse nothing gathered its own evidence.
    assert.equal(reader({ run_id: "20261121T010000Z-" + "e".repeat(32), recovery: { state: "cold_start", source_run_id: PARENT } })[0],
      "Assessed 21 Nov 2026 (UTC)");
    // Still going: the time so far, and a run that did not finish says it ran.
    assert.deepEqual(reader({ state: "running", recovery: null, lineage: null, elapsed_seconds: 120,
      eta: { low_seconds: 300, high_seconds: 900, basis_runs: 5 } }).slice(2), ["· running for 2:00"]);
    for (const id of ["#run-eta", "#run-deadline", "#run-current-step", "#run-deadline-note"]) {
      assert.equal(shown(id), null, "Live timing details are for the person running this assessment");
      assert.equal(f.get(id).textContent, "");
    }
    assert.deepEqual(reader({ state: "running", elapsed_seconds: 120,
      lineage: { ...resumed.lineage, combined: { ...resumed.lineage.combined, elapsed_seconds: 1651 } } }).slice(2),
      ["· running for 27:31 in all"]);
    assert.deepEqual(reader({ state: "failed", recovery: null, lineage: null, run_id: "20261120T131247Z-" + "f".repeat(32) }),
      ["Started 20 Nov 2026 (UTC)", `· Model: ${MODEL}`, "· ran for 3:57"]);
    // Nothing to go by: nothing said. The model falls back to the usage record's.
    assert.deepEqual(reader({ run_id: "legacy-id", stage_timings: [], llm_model: null, recovery: null, lineage: null, elapsed_seconds: null }),
      [null, `Model: ${MODEL}`, ""]);
    assert.deepEqual(reader({ run_id: "legacy-id", stage_timings: [], llm_model: null, usage: null, recovery: null, lineage: null }),
      [null, null, "took 3:57"]);
    // An id that does not say when the run began: its first stage does.
    assert.equal(reader({ run_id: "legacy-id", recovery: null, lineage: null,
      stage_timings: [{ stage: "Source Collection & Validation", started_at: "2026-11-19T10:00:00+00:00" }] })[0], "Assessed 19 Nov 2026 (UTC)");
    // A failure's reason stays; whether it spent the owner's daily run is the owner's business.
    paint({ ...resumed, state: "failed", error: "The run stopped.", error_code: null, daily_charge: "charged",
      recovery: null, lineage: null, viewer_can_modify: false });
    assert.equal(shown("#run-outcome"), "The run stopped.");
    paint({ ...resumed, state: "failed", error: "The run stopped.", error_code: null, daily_charge: "charged",
      recovery: null, lineage: null, viewer_can_modify: true });
    assert.equal(shown("#run-outcome"), "The run stopped. This run counted toward today's quota.");
  },
  // ── A link to a run that is not there ────────────────────────────────
  // Deleted by its owner, past the deployment's retention, or cut short when
  // it was copied: until 2026-11-21 such a link opened a header reading "…",
  // "UNKNOWN" and "— · Usage & cost" over one small line, "The server could
  // not find this run. Automatic polling has stopped.", and a blank page.
  // Every shared link turns into this once its run reaches the retention age.
  async a_link_to_a_run_that_is_gone_says_so_and_offers_a_way_on() {
    for (const id of ["run-gone", "run-gone-retention"]) assert.ok(hiddenAtStart.includes(id), `#${id} starts hidden in the markup`);
    assert.ok(!hiddenAtStart.includes("run-head"), "The run's header is shown until a read says the run is gone");
    const gone = { status: 404, body: { detail: "No run with id 20260926T121212Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" } };
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS), replies: { [`${RUN_API}/progress?since=0`]: gone } });
    await settle();
    assert.equal(f.get("#viewer-bar").hidden, false, "A reader, as for any shared link");
    assert.deepEqual([f.get("#run-gone").hidden, f.get("#run-head").hidden, f.get("#run-body").hidden], [false, true, true],
      "The page says the assessment cannot be opened, in place of an empty run");
    assert.deepEqual(f.get("#run-body").children, [], "...with no loading view left behind it, still saying it is busy");
    assert.equal(f.get("#run-gone-retention").hidden, false);
    assert.equal(f.get("#run-gone-retention").textContent, "gone_retention_days",
      "The retention period is the deployment's own, read from /health (tests/test_shared_link_pages.py words it)");
    assert.equal(f.get("#run-connection").textContent, "", "No word about polling");
    assert.deepEqual(f.get("#toasts").children.map((node) => node.textContent), [], "...and no toast saying it again");
    assert.equal(f.requests.filter((r) => r.url.startsWith(`${RUN_API}/progress`)).length, 1, "Asked once: nothing left to follow");

    // A deployment that keeps assessments for 1 day uses the singular string.
    const oneDay = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS),
      replies: { [`${RUN_API}/progress?since=0`]: gone, "/health": { retention_days: 1, active_runs: 0, max_concurrent: 5 } } });
    await settle();
    assert.equal(oneDay.get("#run-gone-retention").hidden, false);
    assert.equal(oneDay.get("#run-gone-retention").textContent, "gone_retention_days_one");

    // A deployment that keeps assessments until they are deleted: no such reason to give.
    const forever = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS),
      replies: { [`${RUN_API}/progress?since=0`]: gone, "/health": { retention_days: 0, active_runs: 0, max_concurrent: 5 } } });
    await settle();
    assert.equal(forever.get("#run-gone").hidden, false);
    assert.equal(forever.get("#run-gone-retention").hidden, true);

    // Another run opened from here: the gone page goes, and the run's place
    // says it is being read until its first answer brings the header back.
    f.run('openRun("20260926T131313Z-" + "c".repeat(32))');
    assert.deepEqual([f.get("#run-gone").hidden, f.get("#run-head").hidden, f.get("#run-body").hidden], [true, true, false]);
    assert.deepEqual(f.get("#run-body").children.map((node) => node.className), ["loading-view"]);
  },
  // ── Before the reads answer ──────────────────────────────────────────
  // Measured on main in Chromium on 2026-11-28 (tests/test_boot_loading.py):
  // a shared link showed the composer and "No runs yet" until its access
  // check had answered, and only then asked for the run; a signed-in visit
  // showed "No runs yet" and asked for its history only after the check.
  async a_shared_link_waits_on_a_loading_view_and_asks_for_the_run_at_once() {
    const progress = `${RUN_API}/progress?since=0`;
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS), hold: true, held: [progress] });
    await settle();
    assert.equal(f.get("#pane-compose").hidden, true, "No composer before anyone knows who is visiting");
    assert.equal(f.get("#pane-loading").hidden, false, "A loading view holds the place");
    assert.equal(f.asked(progress), 1, "The run is asked for beside the access check, not after it");
    assert.equal(f.rail.prefetched, 0, "Nothing stored: there is no identity whose history it would be");
    assert.equal(f.get("#identity-loading").hidden, false);
    f.answer();
    await settle();
    assert.equal(f.get("#viewer-bar").hidden, false, "A reader");
    assert.equal(f.get("#identity-loading").hidden, true, "Who is visiting is known now");
    assert.deepEqual(["#pane-loading", "#pane-compose", "#pane-run"].map((id) => f.get(id).hidden), [true, true, false]);
    assert.equal(f.get("#run-head").hidden, true, "No header with a placeholder title and an unknown state");
    const view = f.get("#run-body").children;
    assert.deepEqual(view.map((node) => node.className), ["loading-view"], "The run's place shows that it is being read");
    assert.equal(view[0].attributes?.role, "status");
    assert.equal(view[0].attributes?.["aria-busy"], "true");
    f.release(progress, { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "completed", stage: "Done",
      steps: [], artifacts: [], elapsed_seconds: 60, viewer_can_modify: false });
    await settle();
    assert.equal(f.get("#run-head").hidden, false, "The first answer brings the header");
    assert.equal(f.get("#run-title").textContent, "Fixture topic");
    assert.equal(f.run("document.title"), "Fixture topic · Academic Commercialization Assessment",
      "A run opened from its shared link gets the same topic tab name");
    assert.ok(!f.get("#run-body").children.some((node) => node.className === "loading-view"));
    assert.equal(f.asked(progress), 1, "...and the early read was the run's first poll, not a second request");
  },
  async a_signed_in_visit_asks_for_its_history_beside_the_check() {
    const f = fixture({ access: { status: 200, body: { ok: true, account: { ...ACCOUNT, keys_saved: true }, accounts: ACCOUNTS } },
      hold: true });
    await settle();
    assert.equal(f.rail.prefetched, 1, "The history is asked for while the access check is out");
    assert.equal(f.get("#pane-compose").hidden, true, "No composer before the check says whose page this is");
    assert.equal(f.get("#pane-loading").hidden, false);
    assert.equal(f.get("#identity-loading").hidden, false, "The rail's foot says an identity is being read");
    assert.equal(f.get("#account-badge").hidden, true);
    assert.equal(f.sidebarRefreshes.length, 0);
    f.answer();
    await settle();
    assert.deepEqual(["#pane-loading", "#pane-compose"].map((id) => f.get(id).hidden), [true, false]);
    assert.equal(f.get("#identity-loading").hidden, true);
    assert.equal(f.get("#account-badge").hidden, false);
    assert.ok(f.sidebarRefreshes.length >= 1, "The rail is drawn, from the early reply (sidebar.js)");
    assert.equal(f.rail.forgotten, 0, "...which is not dropped on the way");
    assert.ok(f.rail.loading.includes(f.get("#runlist")),
      "A rail cleared for a new identity shows its loading rows, not a blank or an empty history");
  },
  async a_boot_that_stops_at_the_card_asks_again_after_it() {
    const progress = `${RUN_API}/progress?since=0`;
    // Unreadable keys: the one card that still comes up over a link to a run.
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: ACCOUNTS } },
      held: [progress] });
    await settle();
    assert.equal(f.get("#gate").hidden, false, "Unreadable keys meet the keys card first");
    assert.equal(f.rail.prefetched, 1);
    assert.equal(f.rail.forgotten, 1, "What the boot asked for early is dropped: the card may stay open for minutes");
    assert.equal(f.get("#identity-loading").hidden, true);
    for (const [id, value] of [["#byok-provider", "deepseek"], ["#byok-llm-key", "sk-fixture-000000000000"],
      ["#byok-model", "deepseek-chat"], ["#byok-search", "tavily"], ["#byok-search-key", "tvly-fixture-000000000000"]]) {
      f.get(id).value = value;
    }
    f.get("#byok-form").onsubmit({ preventDefault() {} });
    await settle();
    assert.equal(f.asked(progress), 2, "The run is read again once the card is put down");
  },
  async a_first_read_that_fails_says_so_in_place_of_the_loading_view() {
    for (const given of [{ status: 503, body: { detail: "Service Unavailable" } }, "unreachable"]) {
      const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS), replies: { [`${RUN_API}/progress?since=0`]: given } });
      await settle();
      assert.equal(f.get("#run-head").hidden, true);
      const body = f.get("#run-body").children;
      assert.deepEqual(body.map((node) => node.className), ["empty-note run-loading-failed"], JSON.stringify(given));
      assert.equal(body[0].textContent, "run_loading_failed", "Said in the page's words; the poll keeps retrying");
      assert.equal(body[0].attributes?.role, "status");
      assert.equal(f.get("#run-gone").hidden, true, "Not read is not gone");
    }
  },
  async a_boot_check_that_never_answers_ends_in_the_notice() {
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS), hold: true });
    await new Promise((resolve) => setTimeout(resolve, 150));
    await settle();
    assert.deepEqual(failure(f), { shown: true, title: "boot_failure_title", text: "msg_network" },
      "A check that never answers ends in the notice, not a loading view for ever");
    assert.equal(f.boot(), "failed");
  },
  async a_failed_runs_contact_comes_when_the_health_reading_does() {
    // The contact under a run only the operator can look into is the health
    // reading's (paintRunHelp). The run's first read now goes out beside the
    // access check and comes back before that reading is even asked for.
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS), held: ["/health"], replies: {
      [`${RUN_API}/progress?since=0`]: { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "failed",
        stage: "Writing", error: "The run stopped.", error_code: null, steps: [], artifacts: [],
        elapsed_seconds: 60, viewer_can_modify: false } } });
    await settle();
    const named = () => f.get("#run-help-contact").children.some((node) => node.textContent === "operator@example.test");
    assert.equal(f.get("#run-help").hidden, false, "A failure only the operator can look into");
    assert.equal(named(), false, "No contact known yet");
    f.release("/health", { retention_days: 30, active_runs: 0, max_concurrent: 5, contact: "operator@example.test" });
    await settle();
    assert.equal(named(), true, "The line is drawn again with the contact the reading published");
  },
  // ── How often the health reading is asked for ────────────────────────
  // Found on main (55b6b7e) on 2026-11-28: any page with a run open asked
  // for /health every second, a reader of a long-finished shared report
  // included, for as long as the tab stayed open: 3,600 requests an hour
  // from one reader. What the page takes from that reading (the capacity
  // line, the operator's contact, the retention period, the deployment's
  // model) does not change for a run that has ended or for someone who can
  // only read it (tests/test_health_polling.py).
  async a_finished_run_reads_the_health_once_not_every_second() {
    const ended = (state) => ({ run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state, stage: "Done",
      error: state === "completed" ? null : "The run stopped.", error_code: null, steps: [], artifacts: [],
      elapsed_seconds: 60, viewer_can_modify: true });
    const ways = [...["completed", "failed", "cancelled", "timeout"].map((state) => [state, ended(state)]),
      ["gone", { status: 404, body: { detail: "Run not found." } }]];
    for (const [way, given] of ways) {
      // Its owner's page, on a deployment open to all.
      const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true,
        replies: { [`${RUN_API}/progress?since=0`]: given } });
      await settle();
      assert.equal(f.get("#pane-run").hidden, false, way);
      assert.equal(f.get("#run-gone").hidden, way !== "gone", way);
      assert.equal(f.asked("/health"), 1, `${way}: the boot's one reading`);
      await f.advance(60_000);
      assert.equal(f.asked("/health"), 1, `${way}: a minute on, still that one reading, not one a second`);
      // Away and back: the reading it has is still the one it needs.
      await f.hide(true);
      await f.hide(false);
      await f.advance(60_000);
      assert.equal(f.asked("/health"), 1, `${way}: nor once more each time the tab comes back`);
    }
  },
  async a_reader_reads_the_health_once_whether_the_run_is_going_or_done() {
    const readers = [
      // A visitor with no identity who followed a shared link (the viewer bar).
      ["a visitor with the link", refused(ACCOUNTS)],
      // Someone the server says may not change this run (viewer_can_modify).
      ["someone else's run", { status: 200, body: { ok: true } }],
    ];
    for (const state of ["running", "completed"]) {
      for (const [who, access] of readers) {
        const f = fixture({ pathname: DEEP_LINK, access, clock: true, replies: { [`${RUN_API}/progress?since=0`]: {
          run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state, stage: state === "running" ? "Writing" : "Done",
          steps: [], artifacts: [], elapsed_seconds: 60, viewer_can_modify: false } } });
        await settle();
        assert.equal(f.get("#run-title").textContent, "Fixture topic", `${who}, ${state}: the run is on screen`);
        assert.equal(f.asked("/health"), 1, `${who}, ${state}: the boot's one reading`);
        await f.advance(60_000);
        assert.equal(f.asked("/health"), 1, `${who}, ${state}: a minute on, still that one reading`);
      }
    }
    // A shared comparison is read the same way, by someone who can start nothing from it.
    const compare = fixture({ pathname: "/compare/20260926T121212Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/20260927T121212Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      access: refused(ACCOUNTS), clock: true });
    await settle();
    assert.equal(compare.get("#viewer-bar").hidden, false);
    assert.equal(compare.asked("/health"), 1);
    await compare.advance(60_000);
    assert.equal(compare.asked("/health"), 1, "a shared comparison: still the one reading");
  },
  async a_reading_that_failed_is_asked_again_until_one_answers() {
    // A finished run whose page could not reach /health says "offline" in
    // its rail: that line must not outlast the outage.
    const replies = { [`${RUN_API}/progress?since=0`]: { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "completed",
      stage: "Done", steps: [], artifacts: [], elapsed_seconds: 60, viewer_can_modify: false }, "/health": "unreachable" };
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS), clock: true, replies });
    await settle();
    assert.equal(f.get("#capacity-label").textContent, "offline");
    await f.advance(30_000);
    const tries = f.asked("/health");
    assert.ok(tries >= 2 && tries <= 4, `${tries} tries in 30 s: asked again, every ten seconds, while it fails`);
    replies["/health"] = { retention_days: 30, active_runs: 0, max_concurrent: 5 };
    await f.advance(10_000);
    assert.equal(f.get("#capacity").hidden, true, "Answered: the offline line goes");
    const answered = f.asked("/health");
    await f.advance(60_000);
    assert.equal(f.asked("/health"), answered, "...and with a reading in hand the page stops asking");
  },
  async a_running_runs_page_reads_the_health_no_faster_than_its_progress() {
    const progress = `${RUN_API}/progress?since=0`;
    const running = { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running", stage: "Writing",
      steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true };
    const replies = { [progress]: running };
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies });
    await settle();
    assert.equal(f.asked("/health"), 1);
    await f.advance(60_000);
    const reads = f.asked("/health") - 1;
    // run.js asks for a running run's progress every 4 s once it has run 90 s (intervalFor).
    assert.ok(reads >= 1 && reads <= 60_000 / 4000, `${reads} readings in a minute beside the progress poll`);
    // The run ends while its page is open: its slot is free, so the reading
    // is asked once more, and then not again.
    const beforeEnd = f.asked("/health");
    replies[progress] = { ...running, state: "completed", stage: "Done" };
    f.run("follower.poll()");
    await settle();
    assert.equal(f.get("#run-pill").textContent, runView.stateLabel("completed"), "The page saw the run end");
    assert.equal(f.asked("/health"), beforeEnd + 1, "Asked once as the run ends: its slot is free now");
    await f.advance(120_000);
    assert.equal(f.asked("/health"), beforeEnd + 1, "...and then no more");
  },
  async a_running_runs_page_still_shows_what_the_health_reading_says() {
    // Kept as it was: the capacity line follows the deployment while the run
    // goes, and when the run fails in a way only the operator can look into,
    // the contact under it is the one the reading published.
    const progress = `${RUN_API}/progress?since=0`;
    const running = { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running", stage: "Writing",
      steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true };
    const replies = { [progress]: running, "/health": { retention_days: 30, active_runs: 1, max_concurrent: 5 } };
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies });
    await settle();
    assert.equal(f.get("#capacity").hidden, true, "A free slot is nobody's business");
    assert.equal(f.get("#run-help").hidden, true);
    replies["/health"] = { retention_days: 30, active_runs: 5, max_concurrent: 5, contact: "operator@example.test" };
    await f.advance(20_000);
    assert.equal(f.get("#capacity").hidden, false, "Every slot taken: said on the running run's page");
    assert.equal(f.get("#capacity-label").textContent, "capacity_busy");
    replies[progress] = { ...running, state: "failed", error: "The run stopped.", error_code: null };
    f.run("follower.poll()");
    await settle();
    assert.equal(f.get("#run-help").hidden, false, "A failure only the operator can look into");
    assert.ok(f.get("#run-help-contact").children.some((node) => node.textContent === "operator@example.test"),
      "...with the contact the reading published while the run went");
  },
  // The header says why a run stopped. A toast repeats it only on a page that
  // saw the run going (#1231): there it is news, on a later visit it is not.
  async a_run_that_ended_earlier_opens_with_its_reason_in_the_header_and_no_toast() {
    for (const state of ["failed", "timeout", "completed"]) {
      const error = state === "completed" ? null : "The run stopped.";
      const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, replies: {
        [`${RUN_API}/progress?since=0`]: { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state, stage: "Writing",
          error, error_code: null, steps: [], artifacts: [], elapsed_seconds: 60, viewer_can_modify: true } } });
      await settle();
      assert.equal(f.get("#run-pill").textContent, runView.stateLabel(state), `${state}: the page drew the run`);
      if (error) assert.ok(f.get("#run-outcome").textContent.includes(error), `${state}: the header says why it stopped`);
      assert.deepEqual(f.get("#toasts").children.map((node) => node.textContent), [], `${state}: no toast`);
    }
  },
  async a_run_that_fails_while_its_page_is_open_says_why_in_the_header_and_once_in_a_toast() {
    const progress = `${RUN_API}/progress?since=0`;
    for (const state of ["failed", "timeout"]) {
      const running = { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running", stage: "Writing",
        steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true };
      const replies = { [progress]: running };
      const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies });
      await settle();
      assert.equal(f.get("#toasts").children.length, 0, `${state}: nothing to say while it goes`);
      replies[progress] = { ...running, state, error: "The run stopped.", error_code: null };
      f.run("follower.poll()");
      await settle();
      assert.ok(f.get("#run-outcome").textContent.includes("The run stopped."), `${state}: in the header`);
      assert.deepEqual(f.get("#toasts").children.map((node) => node.textContent), ["The run stopped."],
        `${state}: and once in a toast`);
    }
  },
  // A running run's page says its new stage to a screen reader (#769): one
  // polite line, set when a read shows a stage further on than any this page
  // has seen of the run, and nothing on a read of the same stage or on the
  // first read of a run it has just opened.
  async a_running_run_says_its_next_stage_once_and_nothing_else() {
    const progress = `${RUN_API}/progress?since=0`;
    const running = { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running",
      stage: "Agent 4 — Report Writer", steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true };
    const replies = { [progress]: running };
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies });
    const said = () => f.get("#run-stage-now").textContent;
    const read = async (body) => { replies[progress] = { ...running, ...body }; f.run("follower.poll()"); await settle(); };
    await settle();
    assert.equal(f.get("#run-current-step").textContent, runView.currentStep(running.stage), "The page drew the first read");
    assert.equal(said(), "", "Opened on a running run: nothing is said");

    await read({ elapsed_seconds: 604 });
    await read({ elapsed_seconds: 608 });
    assert.equal(said(), "", "Reads of the same stage say nothing, whatever the clock does");

    await read({ stage: "Agent 5 — Quality Review & Citation Check" });
    assert.equal(said(), "Now: Reviewing citations and claims", "A read of the next stage says it");
    await read({ stage: "Agent 5 — Quality Review & Citation Check", elapsed_seconds: 700 });
    assert.equal(said(), "Now: Reviewing citations and claims", "...and a read of that stage again leaves the line as it was");
    let writes = 0;
    const line = f.get("#run-stage-now");
    let text = line.textContent;
    Object.defineProperty(line, "textContent", { get: () => text, set: (value) => { writes += 1; text = value; } });
    await read({ stage: "Agent 5 — Quality Review & Citation Check", elapsed_seconds: 704 });
    await read({ stage: "Agent 5 — Quality Review & Citation Check", elapsed_seconds: 708 });
    assert.equal(writes, 0, "Same stage: the line is not written, so a screen reader hears nothing");

    // The reader changes the interface language: the run is drawn again. The stage
    // the page last saw is carried over, so a read of the same stage says nothing...
    f.get("#ui-lang").value = "Simplified Chinese";
    f.get("#ui-lang").listeners.change();
    await settle();
    assert.ok(!said(), "A change of language says nothing");
    await read({ stage: "Agent 5 — Quality Review & Citation Check", elapsed_seconds: 712 });
    assert.ok(!said(), "...nor does the read after it, of the stage the page already had");
    await read({ stage: "Agent 6 — Scorer" });
    assert.equal(said(), "Now: Scoring commercialization readiness", "The next stage is said after it");

    // The end of a run is said by its toast, not by this line, which is emptied.
    const toasts = f.get("#toasts").children.length;
    writes = 0;
    await read({ state: "completed", stage: "Done", artifacts: [] });
    assert.ok(f.get("#toasts").children.length > toasts, "The run's end is said by the toast");
    assert.equal(said(), "", "A finished run leaves no \"Now\" line beside its result");
    assert.ok(writes <= 1, "...cleared in one write, with no new words");
  },
  // Switching language redraws the run, and a stage that moved on between the last
  // read in one language and the first in the other is still said (#769).
  async a_stage_reached_just_as_the_language_changes_is_still_said() {
    const progress = `${RUN_API}/progress?since=0`;
    const running = { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running",
      stage: "Agent 5 — Quality Review & Citation Check", steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true };
    const replies = { [progress]: running };
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies });
    const said = () => f.get("#run-stage-now").textContent;
    await settle();
    assert.equal(said(), "");
    replies[progress] = { ...running, stage: "Agent 6 — Scorer" };
    f.get("#ui-lang").value = "Simplified Chinese";
    f.get("#ui-lang").listeners.change();
    await settle();
    // (The words in each language are the other scenario's; the browser journeys read them in Chinese.)
    assert.equal(said(), "Now: Scoring commercialization readiness", "The first read after the switch shows scoring: said");

    // Another run starts from nothing: its first read is not a move.
    const other = "20260926T121212Z-" + "b".repeat(32);
    replies[`/api/runs/${other}/progress?since=0`] = { ...running, run_id: other, stage: "Agent 4 — Report Writer" };
    f.run(`openRun(${JSON.stringify(other)}, { push: false })`);
    await settle();
    assert.equal(said(), "", "Another run: the line is cleared and its first read says nothing, though it is behind scoring");
  },
  // Whoever sees the stage list redrawn is told, a shared run's reader included (#769).
  async a_reader_of_a_shared_running_run_is_told_its_next_stage_too() {
    const progress = `${RUN_API}/progress?since=0`;
    const running = { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running",
      stage: "Agent 4 — Report Writer", steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: false };
    const replies = { [progress]: running };
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies });
    const said = () => f.get("#run-stage-now").textContent;
    const read = async (body) => { replies[progress] = { ...running, ...body }; f.run("follower.poll()"); await settle(); };
    await settle();
    assert.equal(said(), "", "Opened on a running run it may not modify: nothing is said");
    await read({ stage: "Agent 5 — Quality Review & Citation Check" });
    assert.equal(said(), "Now: Reviewing citations and claims", "A run the reader may not modify: its stage list moved, so it is said");
    f.run("viewerMode = true");
    await read({ stage: "Agent 6 — Scorer" });
    assert.equal(said(), "Now: Scoring commercialization readiness", "...and for an anonymous reader of a shared link");
  },
  // A read from before the last one (the worker's callbacks can reach the
  // status write out of order) is not a move, and the stage it left is not
  // said a second time (#769).
  async a_stale_read_is_not_said_and_does_not_say_the_stage_again() {
    const progress = `${RUN_API}/progress?since=0`;
    const running = { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running",
      stage: "Phase 1 — Evidence", steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true };
    const replies = { [progress]: running };
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies });
    let writes = [];
    const line = f.get("#run-stage-now");
    let text = line.textContent;
    Object.defineProperty(line, "textContent", { get: () => text, set: (value) => { text = value; if (value) writes.push(value); } });
    const read = async (stage) => { replies[progress] = { ...running, stage }; f.run("follower.poll()"); await settle(); };
    await settle();
    await read("Agent 4 — Report Writer");
    await read("Phase 1 — Evidence");
    await read("Agent 4 — Report Writer");
    assert.deepEqual(writes, ["Now: Writing the report"], "Evidence, Writing, stale Evidence, Writing: one announcement, for Writing");
    assert.equal(text, "Now: Writing the report");
  },
  // The words are in both languages, from the stage's own name (i18n.js).
  async the_stage_announcement_is_worded_in_both_languages() {
    globalThis.document = { querySelectorAll: () => [], documentElement: {} };
    const i18n = await import("../../web/static/js/i18n.js");
    const heard = (language) => { i18n.setLanguage(language); return runView.stageAnnouncement("Agent 6 — Scorer"); };
    assert.equal(heard("English"), "Now: Scoring commercialization readiness");
    assert.equal(heard("Simplified Chinese"), "现在：评估商业化就绪度");
    assert.equal(runView.stageAnnouncement("Something the page does not know"), "", "A stage it cannot name says nothing");
    assert.equal(runView.stageOrder("Agent 5 — Quality Review & Citation Check"), 3);
    assert.ok(runView.stageOrder("Phase 1 — Evidence") < runView.stageOrder("Agent 4 — Report Writer"), "In pipeline order");
    assert.equal(runView.stageOrder(""), -1);
    assert.equal(runView.stageOrder("Something the page does not know"), -1);
  },
  async a_hidden_tab_asks_for_no_health_reading_until_it_is_back() {
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, replies: {
      [`${RUN_API}/progress?since=0`]: { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running",
        stage: "Writing", steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true } } });
    await settle();
    const before = f.asked("/health");
    await f.hide(true);
    await f.advance(120_000);
    assert.equal(f.asked("/health"), before, "Nothing asked while the tab is in the background");
    await f.hide(false);
    assert.equal(f.asked("/health"), before + 1, "Back: read at once, so the page never shows an old reading");

    // Put away while a reading is on its way: its answer schedules nothing.
    const held = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true } }, clock: true, held: ["/health"],
      replies: { [`${RUN_API}/progress?since=0`]: { run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "running",
        stage: "Writing", steps: [], artifacts: [], elapsed_seconds: 600, viewer_can_modify: true } } });
    await settle();
    const reading = { retention_days: 30, active_runs: 0, max_concurrent: 5 };
    held.release("/health", reading);
    await held.advance(10_000);
    assert.equal(held.asked("/health"), 2, "The running run's page asked again");
    await held.hide(true);
    held.release("/health", reading);
    await settle();
    await held.advance(120_000);
    assert.equal(held.asked("/health"), 2, "Answered after the tab was hidden: nothing more is asked while it stays so");
  },
  async nothing_stored_asks_for_no_history() {
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false });
    assert.equal(f.rail.prefetched, 0, "Nobody to ask a history for");
    assert.ok(!f.requests.some((r) => r.url.includes("/progress")), "...and no run on this address");
  },
  // ── Whose run it is ──────────────────────────────────────────────────
  // A run's link opens for whoever holds it. Until 2026-11-15 a signed-in
  // reader of someone else's run was offered Delete, and Cancel while it
  // ran; the server refused them, and nothing said the report was not
  // theirs. The run's reads now say whether this caller may change it
  // (tests/test_viewer_can_modify.py), and the page offers accordingly.
  async the_owners_actions_keep_the_rare_ones_behind_more() {
    const pdfPath = "/api/runs/fixture-run/report.pdf";
    const f = fixture({ access: { status: 200, body: { ok: true } }, held: [pdfPath] });
    await settle();
    const names = () => headerControls(f).map((node) => node.id || node.textContent || node.download || "");
    const shown = () => headerControls(f, { onShow: true }).map((node) => node.id || node.textContent || node.download || "");
    const paint = (state, canModify, checkpointing = null) =>
      f.run(`activeRunId = "fixture-run"; paintActions(${JSON.stringify(state)}, ${JSON.stringify(checkpointing)}, ${canModify})`);

    paint("completed", true);
    assert.deepEqual(names(), ["fixture-run.pdf", "fixture-run.docx", "run-copy-link", "run-more", "fixture-run.md", "run-again", "run-compare", "delete_run"],
      "PDF, Word and Copy link stay out; Delete is last");
    assert.deepEqual(shown(), ["fixture-run.pdf", "fixture-run.docx", "run-copy-link", "run-more"], "The rest is behind More until it is asked for");
    const more = f.get("#run-actions").children.find((node) => node.id === "run-more");
    assert.equal(more.type, "button");
    assert.equal(more.attributes["aria-expanded"], "false");
    more.listeners.click();
    assert.equal(shown().length, 8, "One press shows them");
    assert.equal(f.get("#run-actions").children.find((node) => node.id === "run-more").attributes["aria-expanded"], "true");
    // A repaint (a poll, a change of language) leaves an opened More open.
    paint("completed", true);
    assert.equal(shown().length, 8);
    f.get("#run-actions").children.find((node) => node.id === "run-more").listeners.click();
    assert.deepEqual(shown(), ["fixture-run.pdf", "fixture-run.docx", "run-copy-link", "run-more"], "...and a second press puts them away");
    // Another run starts with More closed.
    f.get("#run-actions").children.find((node) => node.id === "run-more").listeners.click();
    f.run('activeRunId = "another-run"; paintActions("completed", null, true)');
    assert.equal(shown().length, 4);

    paint("failed", true, { committed_nodes: ["retrieval"] });
    assert.deepEqual(names(), ["resume", "run-copy-link", "run-more", "run-again", "run-compare", "delete_run"],
      "A run that stopped short leads with Resume");
    paint("cancelled", true);
    assert.deepEqual(names(), ["run-copy-link", "run-more", "run-again", "run-compare", "delete_run"]);
    paint("running", true);
    assert.deepEqual(names(), ["cancel", "run-copy-link"], "A running run has two actions and no More");
    assert.equal(f.get("#run-shared").hidden, true, "Nothing says 'shared with you' on one's own run");

    // Modified activation stays a link. A plain activation is visibly busy,
    // and another press while its read is pending sends no second request.
    paint("completed", true);
    let pdf = f.get("#run-actions").children.find((node) => node.href === pdfPath);
    let prevented = 0;
    pdf.listeners.click({ button: 0, ctrlKey: true, preventDefault: () => { prevented++; } });
    assert.equal(prevented, 0);
    assert.equal(f.asked(pdfPath), 0, "A modified click is left to the browser");
    const plainClick = () => pdf.listeners.click({ button: 0, preventDefault: () => { prevented++; } });
    plainClick();
    await settle();
    assert.equal(f.asked(pdfPath), 1);
    assert.equal(pdf.attributes["aria-busy"], "true");
    assert.equal(pdf.attributes["aria-disabled"], "true");
    assert.equal(pdf.pdfLabel.textContent, "pdf_download_preparing");
    plainClick();
    await settle();
    assert.equal(f.asked(pdfPath), 1, "A second press while the read is pending does not send another request");
    f.release(pdfPath, { status: 200, body: "fixture pdf", headers: { "Content-Type": "application/pdf" } });
    await settle();
    assert.equal(f.saved.length, 1, "The one completed read saves its file");
    assert.equal(pdf.attributes["aria-busy"], undefined);
    assert.equal(pdf.pdfLabel.textContent, "PDF");

    // A failure on the run still shown preserves #575's Markdown recovery.
    plainClick();
    await settle();
    assert.equal(f.asked(pdfPath), 2);
    f.release(pdfPath, { status: 500, body: { detail: "fixture renderer failed" } });
    await settle();
    const notice = f.get("#run-download-error");
    assert.equal(notice.hidden, false);
    assert.equal(notice.children[0], "pdf_download_error ");
    assert.equal(notice.children[1].href, "/api/runs/fixture-run/report");
    assert.equal(notice.children[1].download, "fixture-run.md");
    assert.equal(notice.children[1].textContent, "pdf_download_markdown");
    // Leaving for the composer preserves the old notice in its hidden pane;
    // reopening the run clears it before that run is drawn again.
    f.run("showCompose()");
    assert.equal(notice.hidden, false, "The composer does not rewrite the run's failure notice");
    f.run('openRun("fixture-run", {known: {topic: "Fixture topic", state: "completed", viewer_can_modify: true}})');
    assert.equal(notice.hidden, true, "Reopening through openRun clears the stale failure");

    // A successful read is still downloaded when the reader changes runs.
    plainClick();
    await settle();
    assert.equal(f.asked(pdfPath), 3);
    f.run('activeRunId = "another-run"; failedPdfRun = null; $("#run-download-error").hidden = true; paintActions("completed", null, true)');
    f.release(pdfPath, { status: 200, body: "fixture pdf", headers: { "Content-Type": "application/pdf" } });
    await settle();
    assert.equal(f.saved.length, 2, "A PDF requested before navigation still saves");
    assert.equal(f.get("#toasts").children.at(-1).textContent, "pdf_download_saved_for_run");
    assert.equal(notice.hidden, true);

    // A failure after navigation belongs in a toast, not the new run's notice.
    f.run('activeRunId = "fixture-run"; paintActions("completed", null, true)');
    pdf = f.get("#run-actions").children.find((node) => node.href === pdfPath);
    const nextPlainClick = () => pdf.listeners.click({ button: 0, preventDefault: () => { prevented++; } });
    nextPlainClick();
    await settle();
    assert.equal(f.asked(pdfPath), 4);
    f.run('activeRunId = "another-run"; failedPdfRun = null; $("#run-download-error").hidden = true; paintActions("completed", null, true)');
    f.release(pdfPath, { status: 500, body: { detail: "late renderer failure" } });
    await settle();
    assert.equal(notice.hidden, true, "A failure for a previous run does not replace the current notice");
    assert.equal(f.get("#toasts").children.at(-1).textContent, "pdf_download_failed_for_run");

    // A failed read after the run is gone cannot paint a notice over that view.
    f.run('activeRunId = "fixture-run"; $("#run-gone").hidden = true; paintActions("completed", null, true)');
    pdf = f.get("#run-actions").children.find((node) => node.href === pdfPath);
    pdf.listeners.click({ button: 0, preventDefault: () => { prevented++; } });
    await settle();
    assert.equal(f.asked(pdfPath), 5);
    f.run("showGone()");
    f.release(pdfPath, { status: 500, body: { detail: "gone run read failure" } });
    await settle();
    assert.equal(f.get("#run-gone").hidden, false, "The missing-run view remains visible");
    assert.equal(notice.hidden, true, "A late read failure cannot put the notice over the gone view");
    assert.equal(f.get("#toasts").children.at(-1).textContent, "pdf_download_failed_for_run",
      "A failed read after showGone is reported in a toast");
    assert.equal(api.reportPdfName(null, "fixture-run.pdf"), "fixture-run.pdf",
      "A missing Content-Disposition uses the run-id fallback");
  },
  // Until #1230 a press on More put its buttons into the header's own row,
  // which grew by a line and pushed the title and the page under it.
  async more_is_a_menu_with_the_account_menus_keys() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const page = f.run("document");
    const paint = () => f.run('activeRunId = "fixture-run"; paintActions("completed", null, true)');
    paint();
    const [more, list] = f.get("#run-actions").children.slice(-2);
    // The page's own element takes focus as a real one does, for this scenario.
    Object.getPrototypeOf(more).focus = function focus() { page.activeElement = this; };
    assert.deepEqual([more.id, more.attributes["aria-haspopup"], more.attributes["aria-controls"]], ["run-more", "menu", list.id]);
    assert.deepEqual([list.attributes.role, list.attributes["aria-labelledby"], list.hidden], ["menu", "run-more", true]);
    const items = list.children;
    assert.deepEqual(items.map((item) => item.download || item.id || item.textContent),
      ["fixture-run.md", "run-again", "run-compare", "delete_run"], "Delete is last");
    assert.ok(items.every((item) => item.attributes.role === "menuitem"));

    const state = () => [list.hidden, more.attributes["aria-expanded"], page.activeElement];
    const press = (key) => {
      let prevented = false;
      (page.activeElement === more ? more : list).listeners.keydown({ key, preventDefault: () => { prevented = true; } });
      return prevented;
    };
    // Enter and Space reach a button as a click with no press count: the menu opens on its first item.
    more.focus();
    more.listeners.click({ detail: 0 });
    assert.deepEqual(state(), [false, "true", items[0]]);
    for (const [key, landed] of [["ArrowDown", 1], ["End", 3], ["ArrowDown", 0], ["ArrowUp", 3], ["Home", 0]]) {
      assert.deepEqual([press(key), page.activeElement], [true, items[landed]], key);
    }
    // Escape closes it and gives focus back to More; Tab closes it and is left to the browser.
    assert.deepEqual([press("Escape"), ...state()], [true, true, "false", more]);
    assert.deepEqual([press("ArrowUp"), ...state()], [true, false, "true", items[3]], "Up opens it on the last item");
    assert.deepEqual([press("Tab"), ...state()], [false, true, "false", items[3]]);
    // A mouse opens it and leaves focus where it was.
    more.focus();
    more.listeners.click({ detail: 1 });
    assert.deepEqual(state(), [false, "true", more]);

    // A repaint keeps it open, and focus on the item that had it.
    press("End");
    press("ArrowUp");
    assert.equal(page.activeElement, items[2]);
    paint();
    const [again, redrawn] = f.get("#run-actions").children.slice(-2);
    assert.notEqual(redrawn, list);
    assert.deepEqual([redrawn.hidden, again.attributes["aria-expanded"]], [false, "true"]);
    assert.equal(page.activeElement, redrawn.children[2]);
  },
  async a_pdf_read_that_times_out_clears_busy_and_can_be_retried() {
    const pdfPath = "/api/runs/fixture-run/report.pdf";
    const originalSetTimeout = globalThis.setTimeout;
    // Shorten only the PDF read deadline; all other timers keep their real duration.
    globalThis.setTimeout = (callback, ms, ...args) =>
      originalSetTimeout(callback, ms === 120_000 ? 20 : ms, ...args);
    try {
      const f = fixture({ access: { status: 200, body: { ok: true } }, held: [pdfPath] });
      await settle();
      f.run('activeRunId = "fixture-run"; $("#run-gone").hidden = true; paintActions("completed", null, true)');
      const pdf = f.get("#run-actions").children.find((node) => node.href === pdfPath);
      const click = () => pdf.listeners.click({ button: 0, preventDefault() {} });

      click();
      await settle();
      assert.equal(f.asked(pdfPath), 1);
      assert.equal(pdf.attributes["aria-busy"], "true");
      await new Promise((resolve) => originalSetTimeout(resolve, 60));
      await settle();
      assert.equal(f.requests.find((request) => request.url === pdfPath).options.signal.aborted, true,
        "The stalled read is aborted at its deadline");
      assert.equal(pdf.attributes["aria-busy"], undefined, "A timeout releases the busy state");
      assert.equal(f.get("#run-download-error").hidden, false, "A timeout is presented as a failed download");

      click();
      await settle();
      assert.equal(f.asked(pdfPath), 2, "A later press starts a fresh read after timeout");
      assert.equal(pdf.attributes["aria-busy"], "true");
      f.release(pdfPath, { status: 200, body: "fixture pdf", headers: { "Content-Type": "application/pdf" } }, 1);
      await settle();
      assert.equal(f.saved.length, 1, "The retry saves its PDF");
      assert.equal(pdf.attributes["aria-busy"], undefined);
      assert.equal(f.get("#run-download-error").hidden, true);
    } finally {
      globalThis.setTimeout = originalSetTimeout;
    }
  },
  async a_signed_in_reader_of_someone_elses_run_is_told_so_and_offered_no_owner_action() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const names = () => headerControls(f).map((node) => node.id || node.textContent || node.download || "");
    const paint = (state, checkpointing = null) =>
      f.run(`activeRunId = "fixture-run"; paintActions(${JSON.stringify(state)}, ${JSON.stringify(checkpointing)}, false)`);

    paint("completed");
    assert.deepEqual(names(), ["fixture-run.pdf", "fixture-run.docx", "run-copy-link", "run-more", "fixture-run.md", "run-again"],
      "Read it, keep it, pass it on, or assess the topic oneself: no Compare, no Delete");
    const again = headerControls(f).find((node) => node.id === "run-again");
    assert.equal(again.textContent, "run_again_own", "Named for what it is: a new assessment of one's own");
    assert.equal(f.get("#run-shared").hidden, false, "A line says the assessment was shared and is read-only");

    paint("running");
    assert.deepEqual(names(), ["run-copy-link"], "No Cancel on someone else's running assessment");
    paint("failed", { committed_nodes: ["retrieval"] });
    assert.deepEqual(names(), ["run-copy-link", "run-again"], "No Resume, which is paid for by the owner; one extra needs no More");
    for (const state of ["completed", "failed", "running", "cancelled", "timeout"]) {
      paint(state, { committed_nodes: ["retrieval"] });
      for (const forbidden of ["cancel", "resume", "delete_run", "run-compare"]) {
        assert.ok(!names().includes(forbidden), `${forbidden} is not offered to a signed-in reader of a ${state} run`);
      }
    }
    // The notice's button starts a new assessment of the reader's own.
    f.get("#pane-compose").hidden = true;
    f.get("#pane-run").hidden = false;
    f.get("#run-shared-new").onclick();
    assert.equal(f.get("#pane-compose").hidden, false);
    assert.equal(f.get("#pane-run").hidden, true);

    // Back on a run of one's own, the notice goes.
    f.run('activeRunId = "fixture-run"; paintActions("completed", null, true)');
    assert.equal(f.get("#run-shared").hidden, true);
  },
  // ── When the run is deleted ──────────────────────────────────────────
  async the_page_says_when_a_run_is_deleted_and_puts_its_downloads_beside_the_notice() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const inDays = (days) => new Date(Date.now() + days * 86_400_000).toISOString();
    const paint = (state, deletes_after, { canModify = true, viewer = false } = {}) => f.run(`viewerMode = ${viewer};
      activeRunId = "fixture-run"; paintActions(${JSON.stringify(state)}, null, ${canModify}, ${JSON.stringify({ state, topic: "t", deletes_after })})`);
    const said = () => {
      const [text, ...downloads] = f.get("#run-expiry").children;
      return { quiet: f.get("#run-kept").hidden ? null : f.get("#run-kept").textContent,
        notice: f.get("#run-expiry").hidden ? null : text.textContent, downloads: downloads.map((link) => link.href) };
    };
    const files = ["/api/runs/fixture-run/report", "/api/runs/fixture-run/report.pdf", "/api/runs/fixture-run/report.docx"];
    const nothing = { quiet: null, notice: null, downloads: [] };
    // Its owner, a signed-in reader of its link and one without an identity are told the same.
    for (const who of [{}, { canModify: false }, { canModify: false, viewer: true }]) {
      paint("completed", inDays(80), who);
      assert.deepEqual(said(), { quiet: "run_kept_until", notice: null, downloads: [] });
      paint("completed", inDays(10), who);
      assert.deepEqual(said(), { quiet: null, notice: "run_deleted_after_download", downloads: files });
      const offered = headerControls(f).map((node) => node.href).filter(Boolean).sort();
      assert.deepEqual([...said().downloads].sort(), offered, "Only the downloads this reader's page offers anyway");
      paint("completed", null, who);
      assert.deepEqual(said(), nothing, "A deployment that deletes nothing says nothing");
    }
    paint("failed", inDays(10));
    assert.deepEqual(said(), { quiet: null, notice: "run_deleted_after", downloads: [] }, "Nothing to download, so nothing said of it");
    paint("running", inDays(10));
    assert.deepEqual(said(), nothing, "A run still going is not deleted");
    // Gone while its notice was up: the page in its place says so.
    paint("completed", inDays(-1));
    assert.equal(said().notice, "run_deleted_after_download", "Past its time and not yet cleaned up");
    f.run("showGone()");
    assert.deepEqual(said(), nothing);
  },
  async what_the_server_says_decides_and_a_run_with_no_owner_is_this_tabs_or_not() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    const may = (progress) => f.run(`activeRunId = "fixture-run"; mayModify(${JSON.stringify(progress)})`);
    assert.equal(may({ viewer_can_modify: true }), true);
    assert.equal(may({ viewer_can_modify: false }), false);
    // Null: no owner on record, a keys-only run. The server cannot say whose
    // it is; this tab can, for the runs it submitted itself.
    assert.equal(may({ viewer_can_modify: null }), false, "Someone else's keys-only run, opened from a link");
    tab.set("byok-runs", JSON.stringify([{ run_id: "fixture-run", topic: "t" }]));
    assert.equal(may({ viewer_can_modify: null }), true, "A keys-only run this tab submitted");
    tab.set("byok-runs", JSON.stringify([{ run_id: "some-other-run", topic: "t" }]));
    assert.equal(may({ viewer_can_modify: null }), false);
    // A server that does not say (older than the field), or no status yet: as before.
    assert.equal(may({}), true);
    assert.equal(may(undefined), true);
    assert.equal(may({ viewer_can_modify: "yes" }), true, "Only a boolean or null is an answer");
  },
  async trial_said_on_the_way_in() {
    // With a first assessment on the deployment's keys (#370), the landing and
    // the card must not still tell a newcomer that every run needs keys.
    const trial = fixture({ access: refused({ ...ACCOUNTS, trial_runs: 1 }) });
    await settle();
    assert.equal(trial.get("#landing-trial").hidden, false, "The landing says the first assessment is free");
    assert.equal(trial.get("#landing-key-guide-trial").hidden, false,
      "...and the three steps to two keys say they are for the assessments after it");
    assert.equal(trial.get("#landing-keys").hidden, true, "...and not that a visitor brings two keys, nor how to get them");
    trial.get("#landing-create").onclick();
    await settle();
    assert.equal(trial.get("#account-sub").hidden, true, "The card's sentence about paying with keys gives way");
    assert.equal(trial.get("#account-sub-trial").hidden, false, "...to one that says the first assessment needs none");

    const none = fixture({ access: refused(ACCOUNTS) });
    await settle();
    assert.equal(none.get("#landing-trial").hidden, true, "Nothing is promised where the operator offers no trial");
    assert.equal(none.get("#landing-key-guide-trial").hidden, true, "...and the steps stand as they are: keys come first there");
    assert.equal(none.get("#landing-keys").hidden, false, "...and the line under the buttons says what to bring");
    none.get("#landing-create").onclick();
    await settle();
    assert.equal(none.get("#account-sub").hidden, false);
    assert.equal(none.get("#account-sub-trial").hidden, true);
  },
  async the_link_under_the_buttons_opens_the_key_guide() {
    // Held: the link works while the access check is still out, like the rest of the page.
    const f = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    const guide = f.get("#landing-key-guide");
    const summary = f.get("#landing-key-guide summary");
    let shown = 0, stopped = 0;
    guide.scrollIntoView = () => { shown += guide.open ? 1 : 0; };
    f.get("#landing-keys-link").onclick({ preventDefault() { stopped += 1; } });
    assert.equal(guide.open, true, "The folded guide opens");
    assert.equal(shown, 1, "...and is brought into view once it is open");
    assert.equal(summary.focused, 1, "...with the focus on it, so Tab goes on to its links");
    assert.equal(stopped, 1, "The address stays as it is");
    f.answer();
    await settle();
    f.get("#landing-keys-link").onclick({ preventDefault() {} });
    assert.equal(guide.open, true, "A second press leaves it open");
    assert.equal(summary.focused, 2);
  },
  async anonymous_codes_only() {
    const f = fixture({ access: refused(null) });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: true },
      "A deployment without accounts is invite-only; its visitors meet the code card as before");
    assert.equal(f.get("#gate-form").hidden, false);
  },
  async signed_in() {
    const f = fixture({ access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: ACCOUNTS } } });
    await settle();
    const state = shown(f);
    assert.equal(state.landing, false, "A stored session skips the landing");
    assert.equal(state.workbench, true);
    assert.equal(state.gate, true, "...and an account without keys is asked for them, as before");
    assert.equal(f.get("#byok-form").hidden, false);
    assert.ok(!f.requests.some((r) => r.url === "/api/samples" || r.url === PREVIEW_SCORES),
      "A stored session never paints the landing, so nothing is asked for it");
  },
  // Reading needs no keys: the form is for starting an assessment.
  async a_signed_in_account_without_keys_reads_a_report_without_the_key_form() {
    const access = { status: 200, body: { ok: true, account: ACCOUNT, accounts: ACCOUNTS } };
    const open = { landing: false, workbench: true, gate: false };
    const compare = fixture({ pathname: "/compare/20260926T121212Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/20260927T121212Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", access });
    await settle();
    assert.deepEqual(shown(compare), open, "A comparison");
    assert.equal(compare.get("#pane-compare").hidden, false);
    let f;
    for (const own of [true, false]) {
      f = fixture({ pathname: DEEP_LINK, access, replies: { [`${RUN_API}/progress?since=0`]: {
        run_id: DEEP_LINK.slice(5), topic: "Fixture topic", state: "completed", stage: "Done",
        steps: [], artifacts: [], elapsed_seconds: 60, viewer_can_modify: own } } });
      await settle();
      assert.deepEqual(shown(f), open, own ? "The account's own run" : "Someone else's run");
      assert.equal(f.get("#run-title").textContent, "Fixture topic");
      assert.equal(f.boot(), "ready");
      assert.equal(f.asked(`${RUN_API}/progress?since=0`), 1, "...from the read sent beside the access check");
    }
    // Back or Forward to "/", or New analysis: the composer says what is
    // missing, and the form opens only when a run is asked for.
    f.run('location.pathname = "/"; routeFromLocation()');
    assert.deepEqual(shown(f), open);
    f.get("#new-run-btn").listeners.click();
    assert.equal(f.get("#pane-compose").hidden, false);
    assert.equal(f.get("#keys-needed").hidden, false);
    f.get("#topic").value = "Fixture topic";
    f.get("#compose-form").listeners.submit({ preventDefault() {} });
    await settle();
    assert.equal(f.get("#byok-form").hidden, false);
    f.get("#byok-skip").onclick();
    await settle();
    assert.equal(f.asked("/api/runs"), 0, "No run is started without keys");
  },
  async signed_in_admin_funded() {
    const admin = { ...ACCOUNT, admin: true };
    const f = fixture({ access: { status: 200, body: { ok: true, account: admin, accounts: { ...ACCOUNTS, admin_funded: true } } } });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false },
      "An administrator the deployment funds goes straight to the workbench: no keys to ask for");
    const plain = fixture({ access: { status: 200, body: { ok: true, account: admin, accounts: ACCOUNTS } } });
    await settle();
    assert.equal(shown(plain).gate, true, "...only where the deployment says it funds them");
    const member = fixture({ access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: { ...ACCOUNTS, admin_funded: true } } } });
    await settle();
    assert.equal(shown(member).gate, true, "...and only an administrator");
  },
  async ungated() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false }, "No gate at all: the workbench, as always");
    assert.equal(f.boot(), "ready");
    assert.equal(f.get("#boot-failure").hidden, true, "The notice is for a boot that got no answer");
  },
  async logout_goes_home() {
    const f = fixture({ pathname: DEEP_LINK, access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: ACCOUNTS } } });
    await settle();
    await f.get("#account-exit").listeners.click();
    await settle();
    assert.ok(f.requests.some((r) => r.url === "/api/auth/logout"));
    assert.equal(disk.get("session-token"), undefined);
    assert.deepEqual(f.navigations, ["/"], "Signing out of an account leaves for the front door, not a reload of the run just left");
    assert.deepEqual(f.reloads, []);
  },
  async reset_link() {
    // The page a reset link opens. No session decides anything: the card
    // opens on the new-password form and then signs in with the new password.
    disk.set("session-token", "stale-token");   // a browser that was signed in when the password was lost
    const f = fixture({ pathname: "/reset", search: "?token=link-token", access: refused(ACCOUNTS),
      replies: { "/api/auth/config": ACCOUNTS, "/api/auth/password/reset": { email: ACCOUNT.email } } });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: true }, "A reset link opens the card, not the landing");
    assert.equal(f.get("#reset-form").hidden, false, "...on the new-password form");
    assert.equal(f.get("#account-form").hidden, true);
    assert.deepEqual(f.replaced, ["/reset"], "The token leaves the address while keeping /reset for reloads");
    assert.ok(f.requests.some((r) => r.url === "/api/auth/config"), "The sign-in configuration comes from its own request");
    assert.ok(!f.requests.some((r) => r.url === "/api/access/check"), "...not from an access check nobody could pass");
    f.get("#reset-password").value = "a new password long enough";
    f.get("#reset-form").onsubmit({ preventDefault() {} });
    await settle();
    const posted = f.requests.find((r) => r.url === "/api/auth/password/reset");
    assert.deepEqual(JSON.parse(posted.options.body), { token: "link-token", new_password: "a new password long enough" },
      "The token from the link goes with the password");
    assert.deepEqual(f.replaced, ["/reset", "/"], "Leaving after setting the password returns the address to /");
    assert.equal(f.get("#reset-form").hidden, true, "Then the sign-in form, with the address filled in");
    assert.equal(f.get("#account-form").hidden, false);
    assert.equal(f.get("#account-email-input").value, ACCOUNT.email);
    assert.equal(disk.get("session-token"), undefined, "The stale session is dropped: every session of the account ended");
    f.get("#account-password").value = "a new password long enough";
    f.get("#account-form").onsubmit({ preventDefault() {} });
    await settle();
    assert.equal(disk.get("session-token"), "fixture-token", "Signing in with the new password works from the same card");
    assert.equal(f.get("#byok-form").hidden, false);
  },
  async reset_link_refused() {
    const f = fixture({ pathname: "/reset", search: "?token=stale", access: refused(ACCOUNTS),
      replies: { "/api/auth/config": ACCOUNTS } });
    globalThis.fetch = ((inner) => (url, options) => url === "/api/auth/password/reset"
      ? Promise.resolve(new Response(JSON.stringify({ detail: "expired" }), { status: 410,
          headers: { "Content-Type": "application/json", "X-Error-Code": "reset_expired" } }))
      : inner(url, options))(globalThis.fetch);
    await settle();
    assert.deepEqual(f.replaced, ["/reset"]);
    f.get("#reset-password").value = "a new password long enough";
    f.get("#reset-form").onsubmit({ preventDefault() {} });
    await settle();
    assert.equal(f.get("#reset-error").hidden, false, "A spent or stale link is said so on the form");
    assert.equal(f.get("#reset-error").textContent, "reset_expired");
    assert.equal(f.get("#reset-form").hidden, false, "...which stays, so the person can read it");
    assert.deepEqual(f.replaced, ["/reset"]);
    f.get("#reset-back").onclick();
    assert.deepEqual(f.replaced, ["/reset", "/"], "Back to sign in returns the address to /");
    assert.equal(f.get("#account-form").hidden, false, "Back to sign in, where the forgot button asks for a new link");
    assert.equal(f.get("#account-forgot").hidden, false);
  },
  async email_link_missing() {
    disk.set("session-token", "still-signed-in");
    for (const pathname of ["/email-change", "/reset"]) {
      for (const search of ["", "?token="]) {
        const f = fixture({ pathname, search, access: refused(ACCOUNTS),
          replies: { "/api/auth/config": ACCOUNTS } });
        await settle();
        assert.deepEqual(shown(f), { landing: false, workbench: false, gate: true }, `${pathname}${search}`);
        assert.equal(f.get("#email-link-missing").hidden, false, `${pathname}${search}`);
        for (const other of ["#email-change-confirm", "#reset-form", "#account-form", "#gate-form",
          "#byok-form", "#forgot-form", "#account-settings"]) {
          assert.equal(f.get(other).hidden, true, `${pathname}${search} ${other}`);
        }
        assert.deepEqual(f.requests, [], `${pathname}${search} sends no request`);
        assert.deepEqual(f.replaced, [pathname], `${pathname}${search}`);
        assert.equal(f.get("#email-link-missing-title").focused, 1, `${pathname}${search}`);
        assert.equal(f.boot(), "ready", `${pathname}${search}`);
        assert.equal(disk.get("session-token"), "still-signed-in", `${pathname}${search}`);
      }
    }
  },
  async reset_link_without_accounts() {
    const f = fixture({ pathname: "/reset", search: "?token=link-token", access: refused(null),
      replies: { "/api/auth/config": { ...ACCOUNTS, enabled: false } } });
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: true });
    assert.equal(f.get("#gate-form").hidden, false);
    assert.equal(f.get("#email-link-missing").hidden, true);
    assert.deepEqual(f.replaced, ["/reset", "/"]);
  },
  async forgot_from_sign_in() {
    const f = fixture({ pathname: DEEP_LINK, access: refused(ACCOUNTS), replies: { "/api/auth/password/forgot": {} } });
    await settle();
    f.get("#viewer-sign-in").onclick();
    await settle();
    assert.equal(f.get("#account-forgot").hidden, false, "With mail, the sign-in form offers the reset");
    f.get("#account-email-input").value = ACCOUNT.email;
    f.get("#account-forgot").onclick();
    assert.equal(f.get("#forgot-form").hidden, false);
    assert.equal(f.get("#account-form").hidden, true);
    assert.equal(f.get("#forgot-email").value, ACCOUNT.email, "The address typed on the sign-in form is carried over");
    f.get("#forgot-form").onsubmit({ preventDefault() {} });
    await settle();
    const posted = f.requests.find((r) => r.url === "/api/auth/password/forgot");
    assert.deepEqual(JSON.parse(posted.options.body), { email: ACCOUNT.email });
    assert.equal(f.get("#forgot-sent").hidden, false, "The same words whether or not an account has the address");
    assert.equal(f.get("#forgot-error").hidden, true);
    f.get("#forgot-back").onclick();
    assert.equal(f.get("#account-form").hidden, false);
    assert.equal(f.get("#forgot-form").hidden, true);
    f.get("#account-toggle").onclick();
    assert.equal(f.get("#account-forgot").hidden, true, "Creating an account, there is no password to have forgotten");
  },
  async forgot_absent_without_mail() {
    const f = fixture({ pathname: DEEP_LINK, access: refused({ ...ACCOUNTS, password_reset: false }) });
    await settle();
    f.get("#viewer-sign-in").onclick();
    await settle();
    assert.equal(f.get("#account-form").hidden, false);
    assert.equal(f.get("#account-forgot").hidden, true, "Without mail there is no link to send; the privacy page names the operator");
  },
  // ── The account's corner of the rail ─────────────────────────────────
  // Until 2026-11-15: one line, "Signed in as" with a cut-off address and
  // three small underlined links; drawn once, so it stayed in the language
  // it was first drawn in.
  async the_account_menu_names_the_account_and_opens_on_request() {
    const f = fixture({ access: { status: 200, body: { ok: true, account: { ...ACCOUNT, email: "émilie.durand@example.test" }, accounts: ACCOUNTS } } });
    await settle();
    f.get("#byok-skip").onclick();
    await settle();
    const button = f.get("#account-menu-button"), menu = f.get("#account-menu");
    assert.equal(f.get("#account-badge").hidden, false);
    assert.equal(f.get("#account-avatar").textContent, "É", "The address's first letter, as a capital");
    assert.equal(f.get("#account-email").textContent, "émilie.durand@example.test", "The address, not a sentence around it");
    assert.equal(f.get("#account-menu-email").textContent, "émilie.durand@example.test", "...and whole, in the menu");
    assert.equal(button.attributes["aria-label"], "account_menu_label");
    assert.equal(button.title, "émilie.durand@example.test");
    assert.equal(f.get("#account-console").hidden, true, "The console is an administrator's");
    // Closed until asked for.
    menu.hidden = true;
    assert.equal(button.attributes["aria-expanded"], "false");
    button.listeners.click();
    assert.deepEqual([menu.hidden, button.attributes["aria-expanded"]], [false, "true"]);
    button.listeners.click();
    assert.deepEqual([menu.hidden, button.attributes["aria-expanded"]], [true, "false"], "A second press closes it");
    // The keys are heard on the account area as a whole, so they work with
    // focus on the button (where a click leaves it) as well as in the menu.
    const area = f.get("#account-badge");
    assert.equal(menu.listeners.keydown, undefined, "Not on the menu alone: Escape on the button would not reach it");
    const items = [f.get("#account-manage"), f.get("#account-keys"), f.get("#account-exit")];
    menu.querySelectorAll = () => items;
    const press = (key, onPrevent = () => {}) => area.listeners.keydown({ key, preventDefault: onPrevent });
    // Down or Up on the closed button opens it on the first or the last item; no other key opens it.
    for (const [key, landed] of [["ArrowDown", items[0]], ["ArrowUp", items[2]]]) {
      let prevented = false;
      const before = landed.focused ?? 0;
      press(key, () => { prevented = true; });
      assert.deepEqual([menu.hidden, prevented, landed.focused], [false, true, before + 1], key);
      button.listeners.click();
    }
    for (const key of ["a", "Home", "End", "Enter", "Escape", "Tab"]) {
      press(key, () => { throw new Error(`${key} is not the closed menu's key`); });
      assert.equal(menu.hidden, true, key);
    }
    // Escape closes it and gives focus back to the button; Tab closes it and moves on.
    button.listeners.click();
    const before = button.focused ?? 0;
    let escaped = false;
    press("Escape", () => { escaped = true; });
    assert.deepEqual([menu.hidden, escaped, button.focused], [true, true, before + 1]);
    button.listeners.click();
    press("Tab", () => { throw new Error("Tab is left to the browser"); });
    assert.deepEqual([menu.hidden, button.focused], [true, before + 1], "Tab does not pull focus back");
    // A hidden item (the console, for an ordinary account) is not a stop.
    items.splice(2, 0, Object.assign(f.get("#account-console"), { hidden: true }));
    press("ArrowUp");
    assert.equal(f.get("#account-console").focused, undefined);
    // ...also on the way past it: Up from Sign out lands on API keys.
    const keysBefore = f.get("#account-keys").focused ?? 0;
    f.run("document").activeElement = f.get("#account-exit");
    press("ArrowUp");
    assert.equal(f.get("#account-console").focused, undefined, "The hidden console is skipped");
    assert.equal(f.get("#account-keys").focused, keysBefore + 1);
    f.run("document").activeElement = undefined;
    button.listeners.click();
    // Choosing an item closes it; a press on the menu's own padding does not.
    button.listeners.click();
    menu.listeners.click({ target: { closest: () => null } });
    assert.equal(menu.hidden, false);
    menu.listeners.click({ target: { closest: (selector) => (selector === '[role="menuitem"]' ? {} : null) } });
    assert.equal(menu.hidden, true);
    // A change of language repaints the name the button goes by.
    button.attributes["aria-label"] = "stale";
    f.get("#account-avatar").textContent = "stale";
    f.get("#ui-lang").listeners.change();
    await settle();
    assert.equal(button.attributes["aria-label"], "account_menu_label");
    assert.equal(f.get("#account-avatar").textContent, "É");
    // The keys within the menu.
    const target = (key, index, count) => f.run(`menuKeyTarget(${JSON.stringify(key)}, ${index}, ${count})`);
    assert.deepEqual([target("ArrowDown", 0, 3), target("ArrowDown", 2, 3), target("ArrowDown", -1, 3)], [1, 0, 0]);
    assert.deepEqual([target("ArrowUp", 0, 3), target("ArrowUp", 2, 3), target("ArrowUp", -1, 3)], [2, 1, 2]);
    assert.deepEqual([target("Home", 2, 3), target("End", 0, 3)], [0, 2]);
    assert.deepEqual([target("Enter", 0, 3), target("a", 0, 3), target("ArrowDown", 0, 0)], [null, null, null]);
    // An administrator's menu has the console; an address with no letter gets a mark, not nothing.
    f.run('applyAccountMode({ email: "@", admin: true, verified: true })');
    assert.equal(f.get("#account-console").hidden, false);
    assert.equal(f.get("#account-avatar").textContent, "?");
    assert.equal(menu.hidden, true, "Signing in leaves the menu closed");
  },
  // "0/5 running" and five dots are the whole deployment's slots: a number
  // about other people's work, and cut off in the phone's rail.
  async the_slots_are_an_administrators_and_everyone_else_is_told_only_when_full() {
    const f = fixture({ access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: ACCOUNTS } } });
    await settle();
    f.get("#byok-skip").onclick();
    await settle();
    const line = () => ({ shown: !f.get("#capacity").hidden, dots: !f.get("#capacity-dots").hidden,
      label: f.get("#capacity-label").textContent, title: f.get("#capacity-label").title });
    const reading = (active, max) => f.run(`capacityReading = { active_paid_operations: ${active}, max_concurrent: ${max}, retention_days: 7 };
      paintCapacityLabel()`);
    reading(0, 5);
    assert.equal(line().shown, false, "An ordinary account is not shown the slots");
    reading(4, 5);
    assert.equal(line().shown, false);
    reading(5, 5);
    assert.deepEqual(line(), { shown: true, dots: false, label: "capacity_busy", title: "capacity_busy_title" },
      "...until every one is taken, and then in words");
    reading(6, 5);
    assert.equal(line().shown, true);
    reading(0, 0);
    assert.equal(line().shown, false, "A deployment that reports no slots is not 'busy'");
    f.run('capacityReading = "offline"; paintCapacityLabel()');
    assert.deepEqual([line().shown, line().dots, line().label], [true, false, "offline"], "Not reaching the server is everyone's business");
    // An administrator sees the count, as before, and at once on signing in.
    f.run(`capacityReading = { active_paid_operations: 2, max_concurrent: 5, retention_days: 7 };
      applyAccountMode({ email: "${ACCOUNT.email}", admin: true, verified: true })`);
    assert.deepEqual([line().shown, line().dots, line().label, line().title], [true, true, "2/5 running_label", "retention_note"]);
    f.run("capacityReading = { active_paid_operations: 2, max_concurrent: 5, retention_days: 1 }; paintCapacityLabel()");
    assert.equal(line().title, "retention_note_one");
    // Signed out, the count is nobody's again.
    f.run('accountMode = false; accountAdmin = false; paintCapacityLabel()');
    assert.equal(line().shown, false);
  },
  async opening_the_account_panel_does_not_put_the_cursor_in_a_password_field() {
    const f = fixture({ access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: ACCOUNTS } } });
    await settle();
    f.get("#byok-skip").onclick();
    await settle();
    await f.get("#account-manage").listeners.click();
    assert.equal(f.get("#account-settings").hidden, false);
    assert.equal(f.get("#account-settings-title").focused, 1, "The heading takes focus");
    for (const field of ["#settings-current-password", "#settings-new-password", "#settings-delete-password"]) {
      assert.equal(f.get(field).focused, undefined, field);
    }
  },
  async notice_switch() {
    // The Account panel's switch: saved on change, shown as the account has it.
    const f = fixture({ access: { status: 200, body: { ok: true, account: { ...ACCOUNT, notify_done: false }, accounts: ACCOUNTS } },
      replies: { "/api/auth/notify": {} } });
    await settle();
    f.get("#byok-skip").onclick();
    await settle();
    await f.get("#account-manage").listeners.click();
    assert.equal(f.get("#account-settings").hidden, false, "The badge opens the panel");
    assert.equal(f.get("#settings-notify-row").hidden, false, "With mail, the switch is offered");
    assert.equal(f.get("#settings-notify").checked, false, "...off, as the account has it");
    assert.equal(f.get("#settings-notify-hint").textContent, "account_notify_hint".replace("{email}", ACCOUNT.email));
    f.get("#settings-notify").checked = true;
    await f.get("#settings-notify").onchange();
    const posted = f.requests.find((r) => r.url === "/api/auth/notify");
    assert.deepEqual(JSON.parse(posted.options.body), { enabled: true }, "Saved as soon as it is changed");
    assert.equal(f.get("#settings-notify").checked, true);
    assert.equal(f.get("#settings-notify").disabled, false);
    f.get("#settings-close").onclick();
    await f.get("#account-manage").listeners.click();
    assert.equal(f.get("#settings-notify").checked, true, "Reopened, the panel shows what was saved");
  },
  async notice_switch_refused() {
    const f = fixture({ access: { status: 200, body: { ok: true, account: { ...ACCOUNT, notify_done: true }, accounts: ACCOUNTS } } });
    globalThis.fetch = ((inner) => (url, options) => url === "/api/auth/notify"
      ? Promise.resolve(new Response(JSON.stringify({ detail: "no mail" }), { status: 503,
          headers: { "Content-Type": "application/json", "X-Error-Code": "mail_unavailable" } }))
      : inner(url, options))(globalThis.fetch);
    await settle();
    f.get("#byok-skip").onclick();
    await settle();
    await f.get("#account-manage").listeners.click();
    assert.equal(f.get("#settings-notify").checked, true, "On, as the account has it");
    f.get("#settings-notify").checked = false;
    await f.get("#settings-notify").onchange();
    assert.equal(f.get("#settings-notify").checked, true, "Not taken by the server: put back, so the box never lies");
  },
  async notice_switch_absent_without_mail() {
    const f = fixture({ access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: { ...ACCOUNTS, notices: false } } } });
    await settle();
    f.get("#byok-skip").onclick();
    await settle();
    await f.get("#account-manage").listeners.click();
    assert.equal(f.get("#account-settings").hidden, false);
    assert.equal(f.get("#settings-notify-row").hidden, true, "Without mail there is nothing to switch on");
  },
  async account_export() {
    const f = await openedPanel();
    let answer;
    const saved = savedFiles(f);
    exportAnswers(() => new Promise((resolve) => { answer = resolve; }));
    const pressed = f.get("#settings-delete-export").listeners.click();
    for (const button of ["#settings-export", "#settings-delete-export"]) {
      assert.equal(f.get(button).disabled, true, "One download at a time, from either button");
    }
    assert.equal(f.get("#settings-delete-export-status").textContent, "account_export_running", "Said beside the button pressed");
    assert.equal(f.get("#settings-export-status").hidden, true);
    // Deleting would reload the page and lose the copy with the account.
    await f.get("#settings-delete-form").onsubmit({ preventDefault() {} });
    assert.equal(f.get("#settings-delete-error").textContent, "account_export_wait");
    assert.ok(!f.requests.some((r) => r.url === "/api/auth/delete-account"));
    // Closed and opened again, the panel still says that it is running.
    f.get("#settings-close").onclick();
    await f.get("#account-manage").listeners.click();
    assert.equal(f.get("#settings-export").disabled, true);
    assert.equal(f.get("#settings-delete-export-status").hidden, false);
    answer(zipAnswer(ZIP_END));
    await pressed;
    assert.deepEqual(saved(), [[ZIP_END.length, "assessments-2026-12-25.zip"]]);
    assert.equal(f.get("#settings-export").disabled, false);
    assert.equal(f.get("#settings-delete-export-status").hidden, true);
    assert.equal(f.get("#settings-delete-export-error").hidden, true);
  },
  async account_export_fails() {
    const f = await openedPanel();
    const saved = savedFiles(f);
    const refusal = (status, code) => () => Promise.resolve(new Response(JSON.stringify({ detail: "no" }),
      { status, headers: { "Content-Type": "application/json", "X-Error-Code": code } }));
    for (const [answer, message] of [
      [refusal(409, "export_running"), "account_export_already"],
      [refusal(503, "export_busy"), "account_export_busy"],
      [refusal(503, "export_unavailable"), "account_export_failed"],
      [() => Promise.reject(new TypeError("offline")), "msg_network"],
      // Broken off after a good answer: with an error, and as if it were whole.
      [() => Promise.resolve(zipAnswer(new ReadableStream({ start(c) { c.enqueue(new Uint8Array([80, 75])); c.error(new Error("cut")); } }))), "account_export_failed"],
      [() => Promise.resolve(zipAnswer("PK\x03\x04 the first half of a file")), "account_export_failed"],
    ]) {
      exportAnswers(answer);
      await f.get("#settings-export").listeners.click();
      assert.equal(f.get("#settings-export-error").textContent, message);
      assert.equal(f.get("#settings-export-error").hidden, false);
      assert.equal(f.get("#settings-delete-export-error").hidden, true);
      assert.equal(f.get("#settings-export").disabled, false, "It can be asked again");
    }
    assert.deepEqual(saved(), [], "Nothing is saved of a download that failed");
    exportAnswers(() => Promise.resolve(zipAnswer(ZIP_END)));
    await f.get("#settings-export").listeners.click();
    assert.equal(f.get("#settings-export-error").hidden, true);
    assert.equal(saved().length, 1);
  },
  async account_export_and_sign_out() {
    const f = await openedPanel();
    let answer;
    const saved = savedFiles(f);
    exportAnswers(() => new Promise((resolve) => { answer = resolve; }));
    const pressed = f.get("#settings-export").listeners.click();
    f.run("accountGeneration++");
    answer(zipAnswer(ZIP_END));
    await pressed;
    assert.deepEqual(saved(), [], "The file is not handed to whoever is here next");
  },
  async logout_without_accounts_reloads() {
    const f = fixture({ access: { status: 200, body: { ok: true } } });
    await settle();
    await f.get("#code-exit").listeners.click();
    await settle();
    assert.deepEqual(f.reloads, [true], "A code deployment has no landing; sign-out reloads in place as it always did");
    assert.deepEqual(f.navigations, []);
  },

  // The box above the buttons (#1817): the topic a visitor already has in mind
  // waits in the tab as a link's values do, and the form has it after signing
  // up, without calling it a link's. Nothing is sent before the visitor is
  // signed in, and nothing is previewed or started after.
  async the_home_page_box_keeps_its_topic_for_the_form() {
    const typed = "solid-state batteries for electric vehicles";
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false });
    const box = f.get("#landing-topic");
    const short = f.get("#landing-ask-short");
    const ask = f.get("#landing-ask");
    // The hint and the button's words are the markup's and i18n's (test_landing_page.py
    // holds both languages); here the box's behaviour is what is under test.
    assert.equal(short.hidden, true, "Nothing is said about the box before it is used");

    // One or two characters are not a topic: the card stays shut and the
    // composer's own sentence says why.
    box.value = "ab";
    ask.onsubmit({ preventDefault() {} });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false }, "Two characters open nothing");
    assert.equal(short.hidden, false);
    assert.equal(short.textContent, "topic_too_short");
    assert.equal(box.attributes["aria-describedby"], "landing-ask-hint landing-ask-short",
      "The field is described by the reason its press opened nothing");
    assert.equal(tab.get("form-link"), undefined, "and nothing is kept for the form");

    // A topic: the card for a new account, as "Create account" opens it, and
    // the topic kept in this tab.
    box.value = typed;
    ask.onsubmit({ preventDefault() {} });
    await settle();
    assert.equal(short.hidden, true, "A topic is worth pressing for");
    assert.equal(box.attributes["aria-describedby"], "landing-ask-hint", "and the reason goes with the note");
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true });
    assert.equal(f.get("#account-title").textContent, "account_title_create", "...in its create mode");
    assert.deepEqual(JSON.parse(tab.get("form-link")), { topic: typed, origin: "landing" },
      "The topic waits in the tab, marked as the home page's and not a link's");
    assert.ok(!JSON.stringify(f.requests).includes("solid-state"),
      "No request carried the topic before the visitor signed in");
    assert.deepEqual(f.summaries.slice(1), [SCORES], "and nothing was previewed from it");
    assert.equal(f.requests.filter((r) => r.url === "/api/runs").length, 0, "nor started");

    // Signing up fills the form with it, once the form belongs to somebody.
    f.get("#account-email-input").value = ACCOUNT.email;
    f.get("#account-password").value = "a sufficiently long password";
    f.get("#account-form").onsubmit({ preventDefault() {} });
    await settle();
    assert.equal(disk.get("session-token"), "fixture-token");
    f.get("#byok-skip").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false }, "Signed up: the workbench");
    assert.equal(f.get("#topic").value, typed, "The topic typed on the home page is in the form");
    assert.equal(f.get("#rerun-note").hidden, true,
      "A topic typed there is not a link's, so nothing says it was filled in from one");
    assert.equal(f.get("#rerun-note").textContent, "");
  },

  // A form that already has text keeps it, and says why the home page's topic
  // stayed out (#1817).
  async the_home_page_topic_stays_out_of_a_form_that_has_text() {
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    f.get("#landing-topic").value = "enzymatic recycling of PET";
    f.get("#landing-ask").onsubmit({ preventDefault() {} });
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true });
    // Text the visitor had already put in the form, before signing up.
    f.get("#topic").value = "what I was already writing";
    f.get("#account-email-input").value = ACCOUNT.email;
    f.get("#account-password").value = "a sufficiently long password";
    f.get("#account-form").onsubmit({ preventDefault() {} });
    await settle();
    f.get("#byok-skip").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: false, workbench: true, gate: false });
    assert.equal(f.get("#topic").value, "what I was already writing", "The form keeps its own text");
    assert.equal(f.get("#rerun-note").hidden, false);
    assert.equal(f.get("#rerun-note").textContent, "landing_topic_not_filled");
    assert.equal(tab.get("form-link"), undefined, "and the topic is not kept for later");
  },

  // A reload empties the box while the tab still holds its topic: the topic is
  // put back, so that "Create account" does not forget it (#1868).
  async the_home_page_topic_is_back_after_a_reload() {
    for (const pathname of ["/", "/zh"]) {
      const f = fixture({ pathname, access: refused(ACCOUNTS) });
      await settle();
      assert.equal(f.get("#landing-topic").value, KEPT_TOPIC, pathname);
      for (const button of ["#landing-create", "#landing-sign-in"]) {
        f.get(button).onclick();
        await settle();
        assert.equal(JSON.parse(tab.get("form-link")).topic, KEPT_TOPIC, `${button} keeps the topic`);
        assert.equal(f.get("#account-topic").hidden, false, `${button}: the card shows that it is kept`);
        f.get("#gate-back").onclick();
        await settle();
      }
    }
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    f.get("#landing-topic").value = "";
    f.get("#landing-create").onclick();
    await settle();
    assert.equal(tab.get("form-link"), undefined, "An emptied box still forgets it");
    assert.equal(f.get("#account-topic").hidden, true, "and the card has no line");
    assert.equal(f.get("#account-topic").textContent, "");
  },

  // A web page is not opened, so its address is no topic; the addresses the
  // preview looks a paper up by are (#1868).
  async the_home_page_box_refuses_the_address_of_a_web_page() {
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    const box = f.get("#landing-topic");
    const note = f.get("#landing-ask-short");
    const press = async (value) => {
      box.value = value;
      f.get("#landing-ask").onsubmit({ preventDefault() {} });
      await settle();
    };
    for (const address of ["https://www.nature.com/articles/x", "http://example.org",
      "https://doi.org.example.org/10.1038/x", "https://example.org/https://arxiv.org/abs/2401.00001"]) {
      await press(address);
      assert.equal(f.get("#gate").hidden, true, `${address} opens nothing`);
      assert.equal(note.textContent, "landing_topic_web_address");
      assert.equal(note.dataset.i18n, "landing_topic_web_address", "a change of language keeps the sentence");
      assert.equal(tab.get("form-link"), undefined);
      // Even where the edit leaves another address, or two characters.
      box.value = address === "http://example.org" ? "ab" : `${address}y`;
      box.oninput();
      assert.equal(note.hidden, true, "Editing takes the note away");
    }
    for (const topic of ["https://doi.org/10.1038/x", "HTTPS://dx.doi.org/10.1038/x",
      "https://arxiv.org/abs/2401.00001", "see https://www.nature.com/articles/x"]) {
      await press(topic);
      assert.equal(note.hidden, true);
      assert.equal(f.get("#gate").hidden, false, `${topic} opens the card`);
      f.get("#gate-back").onclick();
      await settle();
    }
  },

  // The three presses on the landing each take the box along: an empty box
  // forgets what the box kept and leaves a link's own values alone (#1817).
  async the_home_page_box_forgets_only_what_it_kept() {
    const f = fixture({ access: refused(ACCOUNTS) });
    await settle();
    const box = f.get("#landing-topic");
    const ask = f.get("#landing-ask");
    assert.equal(JSON.parse(tab.get("form-link")).topic, LINK_TOPIC,
      "The link that opened this tab is still waiting for the form");
    assert.equal(box.value, "", "and stays out of the box");

    // An empty box leaves the link's topic where it is.
    f.get("#landing-sign-in").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: true }, "Sign in opens the card");
    assert.equal(JSON.parse(tab.get("form-link")).topic, LINK_TOPIC);
    f.get("#gate-back").onclick();
    await settle();

    // A topic in the box is the later wish of the two.
    box.value = "enzymatic recycling of PET";
    f.get("#landing-create").onclick();
    await settle();
    assert.deepEqual(JSON.parse(tab.get("form-link")), { topic: "enzymatic recycling of PET", origin: "landing" },
      "Create account takes the box's topic too");
    f.get("#gate-back").onclick();
    await settle();

    // Emptied, the box forgets what the box kept.
    box.value = "  ";
    f.get("#landing-sign-in").onclick();
    await settle();
    assert.equal(tab.get("form-link"), undefined, "An emptied box forgets the topic it kept");
    f.get("#gate-back").onclick();
    await settle();
    assert.deepEqual(shown(f), { landing: true, workbench: false, gate: false });

    // A press made before the page knows whether sign-up is open is kept, as
    // the buttons' presses are, and the topic with it.
    const waiting = fixture({ access: refused(ACCOUNTS), hold: true });
    await settle();
    assert.deepEqual(shown(waiting), { landing: true, workbench: false, gate: false }, "No answer yet");
    waiting.get("#landing-topic").value = "perovskite tandem cells";
    waiting.get("#landing-ask").onsubmit({ preventDefault() {} });
    await settle();
    assert.deepEqual(shown(waiting), { landing: true, workbench: false, gate: false },
      "Nothing opens while the check is still out");
    waiting.answer();
    await settle();
    assert.deepEqual(shown(waiting), { landing: true, workbench: false, gate: true },
      "The kept press opens the card once the answer is in");
    assert.equal(waiting.get("#account-title").textContent, "account_title_create");
    assert.deepEqual(JSON.parse(tab.get("form-link")), { topic: "perovskite tandem cells", origin: "landing" });
  },
};

// The bytes a ZIP file ends with; one with nothing in it is only them.
const ZIP_END = `PK\x05\x06${"\0".repeat(18)}`;
function zipAnswer(body) {
  return new Response(body, { headers: { "Content-Type": "application/zip",
    "Content-Disposition": 'attachment; filename="assessments-2026-12-25.zip"' } });
}
function exportAnswers(answer) {
  globalThis.fetch = ((inner) => (url, options) => url === "/api/auth/export" ? answer() : inner(url, options))(globalThis.fetch);
}
function savedFiles(f) {
  f.run("globalThis.savedFiles = []; saveBlob = (blob, name) => { savedFiles.push([blob.size, name]); }");
  return () => JSON.parse(f.run("JSON.stringify(savedFiles)"));
}
async function openedPanel() {
  const f = fixture({ access: { status: 200, body: { ok: true, account: ACCOUNT, accounts: ACCOUNTS } } });
  await settle();
  f.get("#byok-skip").onclick();
  await settle();
  await f.get("#account-manage").listeners.click();
  return f;
}

const run = scenarios[scenario];
if (!run) throw new Error(`Unknown scenario ${scenario}`);
await run();
console.log(`PASS ${scenario}`);
// A reader's run view polls with a real fifteen-second timer in run.js; the
// assertions are done, so do not wait for a request this file never answers.
process.exit(0);
