/* The contents list follows the open sample, through the served reader modules. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [dir, scenario, variant] = process.argv.slice(2);
const { html, samples, markdown, decisions } = JSON.parse(fs.readFileSync(path.join(dir, "input.json"), "utf8"));
assert(samples.length >= 2, "The scenarios need at least two committed samples");

class Element {
  constructor(tag = "div") {
    Object.assign(this, { tag, className: "", href: "", value: "", html: "", id: "", open: false,
      dataset: {}, attributes: {}, listeners: {}, children: [], scrolledTo: 0, focused: 0, focusOptions: [], tabIndex: 0 });
    this._text = "";
    const classes = new Set();
    this.classList = { add: (name) => classes.add(name), remove: (name) => classes.delete(name), contains: (name) => classes.has(name) };
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  // The stub renderer emits only <h2> elements; parse them back, as a browser would.
  set innerHTML(value) {
    this.html = String(value);
    this.children = [...this.html.matchAll(/<h2>([^<]*)<\/h2>/g)].map(([, text]) => {
      const heading = new Element("h2");
      heading.textContent = text;
      return heading;
    });
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this._text = ""; this.html = ""; this.children = nodes; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name, callback) { (this.listeners[name] ??= []).push(callback); }
  querySelector(selector) {
    assert.equal(selector, '.sample-card[aria-current="page"]', selector);
    return this.children.find((child) => child.className === "sample-card" && child.attributes["aria-current"] === "page") ?? null;
  }
  querySelectorAll(selector) {
    // The contents read the article's h2 headings; the conclusion card's link
    // looks through its text blocks, of which the stub renderer draws only h2.
    // So does a change of language, for the passage at the top of the window.
    assert(["h2", "p, li, td, h2, h3, h4", "p, li, tr, h1, h2, h3, h4, h5, h6, summary"].includes(selector), selector);
    const found = [];
    const walk = (node) => { for (const child of node.children) { if (child.tag === "h2") found.push(child); walk(child); } };
    walk(this);
    return found;
  }
  closest(selector) { return this.className.split(" ").includes(selector.slice(1)) ? this : null; }
  scrollIntoView() { this.scrolledTo++; }
  // No layout here: nothing is drawn, so a position is a number of pixels.
  getBoundingClientRect() { return { top: 0, bottom: 0, height: 0 }; }
  focus(options) {
    // What is not shown does not take focus, as in a browser (scenario "others").
    if (folded() && this.className === "sample-card") return;
    if (this === elements["sample-others"] && !lineShown()) return;
    this.focused++;
    this.focusOptions.push(options);
    document.activeElement = this;
  }
  fire(name, event = {}) {
    for (const callback of this.listeners[name] ?? []) callback({ preventDefault() {}, button: 0, ...event });
  }
}

// Only ids the served page really has: a renamed element must fail here.
const elements = Object.fromEntries([...html.matchAll(/\bid="([^"]+)"/g)].map(([, id]) => [id, new Element()]));
const el = (id) => { assert(elements[id], `Missing DOM #${id}`); return elements[id]; };
// samples.css, under 768 px: the line "Other samples" shows where the script
// un-hides it, and the list under it is folded until the line says expanded.
const phone = scenario === "others" && variant !== "wide";
const lineShown = () => phone && !el("sample-others").hidden;
const folded = () => lineShown() && el("sample-others").attributes["aria-expanded"] === "false";
const windowListeners = {};
const stored = new Map();
const media = { matches: scenario !== "narrow", listeners: [] };
const body = new Element("body");
globalThis.document = {
  title: "",
  body,
  activeElement: body,
  documentElement: { lang: "en", dataset: {} },
  querySelector: (selector) => { assert(selector.startsWith("#"), selector); return el(selector.slice(1)); },
  querySelectorAll: () => [],
  createElement: (tag) => new Element(tag),
};
// A reload, as the list failure's retry asks for: recorded, not performed.
const reloads = [];
globalThis.location = { pathname: "/samples", hash: "", reload: () => reloads.push(true) };
// The entry on screen carries a state, null until something is written into
// it, as in a browser. `left` is what each entry held when another was pushed
// over it; go() says what the entry it arrives in holds.
let entryState = null;
const left = [];
globalThis.history = {
  scrollRestoration: "auto",
  get state() { return entryState; },
  pushState(state, _unused, url) {
    left.push(entryState);
    entryState = state;
    const next = new URL(url, "https://samples.test");
    Object.assign(location, { pathname: next.pathname, hash: next.hash });
  },
  replaceState(state) { entryState = state; },
};
// Where the window is, and every move the reader's code asked of it.
const moves = [];
globalThis.window = {
  scrollY: 0,
  scrollTo(options) { moves.push(options); window.scrollY = options.top; },
  addEventListener: (name, callback) => (windowListeners[name] ??= []).push(callback),
  matchMedia: (query) => {
    assert.equal(query, "(min-width: 1280px)", "samples.css places the contents beside the report from 1280px");
    return { get matches() { return media.matches; }, addEventListener: (name, cb) => media.listeners.push([name, cb]) };
  },
};
globalThis.localStorage = { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, String(v)) };
// Where IntersectionObserver exists, the reader watches the report's headings
// and marks the contents link of the section on screen; where it does not,
// the marking is skipped and nothing else changes. The stub records what it
// watches and lets a scenario drive its callback, as a browser would on scroll.
class IntersectionObserverStub {
  static instances = [];
  constructor(callback, options = {}) {
    this.callback = callback;
    this.options = options;
    this.targets = [];
    this.disconnected = false;
    IntersectionObserverStub.instances.push(this);
  }
  observe(target) { if (!this.disconnected) this.targets.push(target); }
  unobserve(target) { this.targets = this.targets.filter((t) => t !== target); }
  disconnect() { this.disconnected = true; this.targets = []; }
  // Drive the callback with entries as a browser would: { target, isIntersecting },
  // plus the geometry a leave-direction read needs: a heading that leaves
  // upwards has boundingClientRect.top above rootBounds.top, one that leaves
  // downwards has it below the viewport's top instead.
  fire(entries) {
    if (this.disconnected) return;
    this.callback(entries.map((entry) => ({ target: entry.target, isIntersecting: entry.isIntersecting ?? true,
      boundingClientRect: entry.boundingClientRect, rootBounds: entry.rootBounds })));
  }
}
globalThis.IntersectionObserver = IntersectionObserverStub;

let list = samples, failReads = false;
// A report read held back, as the title contract holds one: the retry's slow
// answer must not paint over a sample the reader has since left.
let deferReads = false;
const pendingReads = [];
// A promise the list waits for before it is answered: the page before the
// list arrives (scenario "skeleton").
let listHold = null;
// The deployment's public facts (/api/site), of which the reader wants
// whether it has accounts and takes new ones. "refused" fails the request
// itself, a string is served as that body.
let access = { status: 200, body: { retention_days: 90, accounts: true, signup_open: true } };
let releaseAccess;
const accessHold = scenario === "next_pending" ? new Promise((resolve) => { releaseAccess = resolve; }) : null;
const accessReads = [];
const reads = [];
// A sample's scorecard, read beside its report. By slug: an object is served
// as JSON, a string as that body, "refused" fails the request itself, and a
// slug with no entry has no scorecard (404), which is what every scenario
// written before scorecards existed sees.
const scorecards = {};
const scoreReads = [];
// Slugs whose scorecard read a scenario holds until its deadline fires (#812).
const deferredScores = new Set();
// What a sample's report concludes (/api/samples/<slug>/decision): the served
// answer, unless a scenario puts "refused" (the request fails) or
// { status, body } here for a slug.
const decisionAnswers = {};
const decisionReads = [];
globalThis.cited = [];
globalThis.fetch = async (url, options = {}) => {
  const { signal } = options;
  // A bounded read passes its abort signal and nothing else: no header,
  // credential or body goes with any request (#812).
  assert.deepEqual(Object.keys(options).filter((key) => key !== "signal"), [],
    "The reader sends no header, credential or body with any request");
  assert.notEqual(url, "/api/access/check", "The access check refuses a page that sends no credential; it is not asked");
  const answer = (async () => {
  if (url === "/api/site") {
    accessReads.push(url);
    if (accessHold) await accessHold;
    if (access === "refused") throw new TypeError("network");
    return new Response(typeof access.body === "string" ? access.body : JSON.stringify(access.body),
      { status: access.status, headers: { "Content-Type": "application/json" } });
  }
  if (url === "/api/samples") {
    if (listHold) await listHold;
    if (list === "refused") throw new TypeError("network");
    return new Response(JSON.stringify(list), { status: 200, headers: { "Content-Type": "application/json" } });
  }
  const scores = url.match(/^\/api\/samples\/([^/]+)\/scores$/);
  if (scores) {
    const slug = decodeURIComponent(scores[1]);
    scoreReads.push(slug);
    // Held until the deadline fires, as a scorecard that never answers (#812).
    if (deferredScores.has(slug)) await new Promise(() => {});
    const card = scorecards[slug];
    if (card === "refused") throw new TypeError("network");
    // An answer that is not OK is not a scorecard, whatever its body says.
    if (card === undefined) return new Response('{"detail":"none","overall_score":99}', { status: 404, headers: { "Content-Type": "application/json" } });
    return new Response(typeof card === "string" ? card : JSON.stringify(card),
      { status: 200, headers: { "Content-Type": "application/json" } });
  }
  const decided = url.match(/^\/api\/samples\/([^/]+)\/decision$/);
  if (decided) {
    const slug = decodeURIComponent(decided[1]);
    decisionReads.push(slug);
    const answer = decisionAnswers[slug] ?? { status: 200, body: decisions[slug] };
    // Held until the deadline fires, as a conclusion that never answers (#812).
    if (answer === "held") await new Promise(() => {});
    if (answer === "refused") throw new TypeError("network");
    return new Response(typeof answer.body === "string" ? answer.body : JSON.stringify(answer.body),
      { status: answer.status, headers: { "Content-Type": "application/json" } });
  }
  const slug = decodeURIComponent(url.replace(/^\/api\/samples\//, ""));
  reads.push(slug);
  if (failReads) return new Response("", { status: 503 });
  const reply = () => new Response(markdown[slug] ?? "", { status: 200, headers: { "Content-Type": "text/markdown" } });
  if (deferReads) return new Promise((resolve) => pendingReads.push({ slug, release: () => resolve(reply()) }));
  return reply();
  })();
  // A read held by a scenario still has to reject when its deadline aborts it:
  // the signal reaches this fake fetch, and a browser rejects the read.
  if (!signal) return answer;
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(new DOMException("Aborted", "AbortError")); return; }
    signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    answer.then(resolve, reject);
  });
};

const settle = async () => { for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, 0)); };
const start = async (pathname, hash = "") => {
  Object.assign(location, { pathname, hash });
  await import(pathToFileURL(path.join(dir, "samples.js")).href);
  await settle();
};
const pathOf = (sample) => `/samples/${encodeURIComponent(sample.slug)}`;
const reader = () => el("sample-reader");
const article = () => reader().children.find((c) => c.tag === "article");
const tocs = () => reader().children.filter((c) => c.className === "samples__toc");
const headingsOf = (sample) => [...markdown[sample.slug].matchAll(/^## (.*)$/gm)].map(([, text]) => text);
async function click(sample) {
  const card = el("sample-list").children.find((c) => c.href === pathOf(sample));
  assert(card, `No card for ${sample.slug}`);
  card.fire("click");
  await settle();
}
async function go(pathname, hash = "", state = null) {  // Back/Forward or a fragment link: the URL has already changed.
  Object.assign(location, { pathname, hash });
  entryState = state;
  for (const callback of windowListeners.popstate ?? []) callback({});
  await settle();
}
// The reader scrolls: the window moves and says so.
function scrollsTo(top) {
  window.scrollY = top;
  for (const callback of windowListeners.scroll ?? []) callback({});
}
// Longer than the 200 ms the reader waits before it writes a position down.
const written = () => new Promise((resolve) => setTimeout(resolve, 260));
async function switchLanguage(value) {
  el("ui-lang").value = value;
  el("ui-lang").fire("change");
  await settle();
}
let checks = 0;
const shape = () => reader().children.map((c) => c.className || c.tag);
const WITHOUT_SCORES = ["samples__notice", "samples__download", "samples__toc", "prose", "samples__neighbours", "samples__next"];
const WITH_SCORES = ["samples__notice", "samples__download", "brief", "samples__scorecard", "samples__toc", "prose", "samples__neighbours", "samples__next"];
// A sample whose run was given a decision context has what was asked and the
// conclusion card under the download link.
const DECIDED = ["samples__context", "verdict-card"];
const decidedOf = (sample) => Boolean(sample.decision);
const orderFor = (sample, scored = false) => {
  const order = [...(scored ? WITH_SCORES : WITHOUT_SCORES)];
  if (decidedOf(sample)) order.splice(2, 0, ...DECIDED);
  return order;
};
const cards = () => el("sample-list").children;
const cardOf = (sample) => cards().find((c) => c.href === pathOf(sample));
const partsOf = (card) => Object.fromEntries(card.children.map((c) => [c.className, c]));
/** The date a sample's commit shows, in the reader's language, as run.js
 * draws one: "20 Nov 2026" in English, "2026年11月20日" in Chinese. A date
 * that cannot be parsed is shown as it is. */
const shownDate = (value, lang = "en-GB") => {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value
    : new Intl.DateTimeFormat(lang, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(parsed);
};
/** The block after the report: one sentence and one link. */
function expectNext(text, label, href) {
  const block = reader().children.at(-1);
  assert.equal(block.className, "samples__next");
  assert.equal(block.tag, "aside");
  assert.deepEqual(block.children.map((c) => [c.tag, c.className, c.textContent]),
    [["p", "samples__next-text", text], ["a", "samples__next-link", label]]);
  assert.equal(block.children[1].href, href);
  checks++;
}
/** The brief and the scorecard of the open sample, between the download link and the contents. */
function expectScores(sample, { title = "Scorecard", note = /^A sample keeps only the report and its scorecard, not the run's automatic checks or its source list,/, open = true } = {}) {
  assert.deepEqual(shape(), WITH_SCORES);
  const overall = String(scorecards[sample.slug].overall_score);
  const [, , brief, block] = reader().children;
  assert.equal(brief.dataset.overall, overall, "The brief is this sample's");
  // The run page's brief says it was built from the run's checks too, and that
  // every line can be opened below. A sample keeps no checks; it says so.
  assert.match(brief.dataset.note, note);
  assert.equal(brief.dataset.markdown, markdown[sample.slug], "...and reads this sample's report");
  assert.equal(block.tag, "details");
  assert.equal(block.open, open, "Open where the contents sit beside the report, folded above it on a narrow screen");
  const [summary, card] = block.children;
  assert.equal(summary.tag, "summary");
  assert.equal(summary.textContent, title);
  assert.equal(card.className, "scorecard");
  assert.equal(card.dataset.overall, overall);
  assert.equal(card.dataset.sources, "null", "A sample has no source registry to draw market figures from");
  checks++;
}
/** One contents block, between the notice and the article, linking exactly the open sample's headings. */
function expectContents(sample, label = "Contents", order = orderFor(sample)) {
  const [toc, ...extra] = tocs();
  assert(toc, `No contents for ${sample.slug}`);
  assert.equal(extra.length, 0, "One contents block");
  assert.deepEqual(shape(), order);
  assert.equal(toc.tag, "nav");
  assert.equal(toc.attributes["aria-label"], label);
  const [details] = toc.children;
  assert.equal(details.tag, "details");
  const [summary, list] = details.children;
  assert.equal(summary.tag, "summary");
  assert.equal(summary.textContent, label);
  const expected = headingsOf(sample);
  assert(expected.length > 0, `${sample.slug} has no sections`);
  const headings = article().querySelectorAll("h2");
  // A counter, not a slug of the text: the Chinese sample's headings have no Latin letters.
  assert.deepEqual(headings.map((h) => h.id), expected.map((_, i) => `section-${i + 1}`));
  const links = list.children.map((item) => item.children[0]);
  assert.deepEqual(links.map((a) => [a.tag, a.href, a.textContent]),
    expected.map((text, i) => ["a", `#section-${i + 1}`, text]));
  const expectedLang = article().lang ?? "";
  for (const a of links) assert.equal(a.lang ?? "", expectedLang, `Contents link lang for ${sample.slug}`);
  checks++;
  return details;
}

// The page opens the first sample listed, which since 2026-11-21 is the one run
// with a decision context; the scenarios about every sample's reader use the
// first two without one, and say so where they rely on the order.
const opened = samples[0];
const [first, second] = samples.filter((sample) => !decidedOf(sample));
const chinese = samples.find((sample) => /[一-鿿]/.test(headingsOf(sample).join("")));

if (scenario === "each_sample") {
  assert(chinese, "One committed sample has Chinese headings");
  await start("/samples");
  expectContents(opened);
  for (const sample of samples) {
    await click(sample);
    expectContents(sample);
  }
} else if (scenario === "rebuilt") {
  await start(pathOf(first));
  expectContents(first);
  await click(second);
  expectContents(second);
  await switchLanguage("Simplified Chinese");
  expectContents(second, "目录");
  await switchLanguage("English");
  expectContents(second);
  await go(pathOf(first));
  expectContents(first);
} else if (scenario === "fragment") {
  // A contents link changes only the hash, and Chromium fires popstate for it.
  await start(pathOf(second));
  const shown = article();
  await go(pathOf(second), "#section-3");
  assert.deepEqual(reads, [second.slug], "Following a contents link does not read the sample again");
  assert.equal(article(), shown, "and does not re-render it");
  await go(pathOf(second));
  assert.deepEqual(reads, [second.slug], "Back to the top of the same sample neither");
  await go(pathOf(opened));
  assert.deepEqual(reads, [second.slug, opened.slug], "Back to another sample still opens it");
  expectContents(opened);
  // The bare list URL shows the first sample, so its fragments are the first sample's too.
  await go("/samples", "#section-2");
  assert.deepEqual(reads, [second.slug, opened.slug], "A fragment of /samples while it shows the first sample");
  checks++;
} else if (scenario === "failed_read") {
  // The failed report names the failure and offers the way on; pressing it
  // while the server still fails shows the failure again, and once the
  // server answers the same button loads the report — no reload, no new
  // list, the language following the switch meanwhile.
  failReads = true;
  await start(pathOf(first));
  const failed = () => reader().children;
  assert.deepEqual(failed().map((c) => [c.tag, c.className, c.textContent]),
    [["p", "empty-note", "This report could not be loaded."], ["button", "samples__retry", "Try again"]]);
  assert.equal(failed()[1].type, "button", "A button, so it never submits a form");
  assert.equal(tocs().length, 0);
  failed()[1].fire("click");
  assert.equal(document.activeElement, reader(), "Try again moves focus to the reader");
  await settle();
  assert.equal(document.activeElement, reader(), "A failed retry keeps focus in the reader");
  assert.deepEqual(reads, [first.slug, first.slug], "The retry reads the same sample again");
  assert.deepEqual(failed().map((c) => c.textContent), ["This report could not be loaded.", "Try again"]);
  await switchLanguage("Simplified Chinese");
  assert.deepEqual(failed().map((c) => c.textContent), ["这份报告加载失败。", "重试"]);
  await switchLanguage("English");
  assert.deepEqual(failed().map((c) => c.textContent), ["This report could not be loaded.", "Try again"]);
  failReads = false;
  failed()[1].fire("click");
  assert.equal(document.activeElement, reader(), "Try again moves focus to the reader");
  await settle();
  assert.equal(document.activeElement, reader(), "A successful retry leaves focus in the reader");
  assert.deepEqual(reads, [first.slug, first.slug, first.slug, first.slug, first.slug],
    "A sample that never rendered is read again");
  expectContents(first);
} else if (scenario === "sample_read_timeout") {
  // #812: the reader's four reads share the run page's 15-second bound, body
  // included. A report read that runs out ends in its message and Try again;
  // a scorecard or conclusion read that runs out counts as not read, and the
  // report is drawn without it.
  const plain = samples.find((sample) => !decidedOf(sample));
  const decided = samples.find(decidedOf);
  assert(plain && decided, "The fixtures need one sample of each kind");
  const originalSet = globalThis.setTimeout, originalClear = globalThis.clearTimeout;
  const timers = new Map();
  const ours = new Set();
  let nextId = 41;
  let cleared = 0;
  // Only the 15-second deadline is faked; settle() keeps its real 0ms timers.
  globalThis.setTimeout = (callback, ms, ...args) => {
    if (ms !== 15_000) return originalSet(callback, ms, ...args);
    const id = nextId++;
    timers.set(id, callback);
    ours.add(id);
    return id;
  };
  globalThis.clearTimeout = (id) => {
    if (!ours.has(id)) { originalClear(id); return; }
    cleared++;
    timers.delete(id);
  };
  const expire = () => {
    assert.equal(timers.size, 1, "one pending read deadline");
    const [id, callback] = timers.entries().next().value;
    timers.delete(id);
    callback();
  };
  try {
    if (variant === "report") {
      deferReads = true;
      await start(pathOf(plain));
      assert.equal(reader().children[0].className, "skeleton",
        "the placeholder is up while the read is held");
      expire();
      await settle();
      assert.deepEqual(reader().children.map((c) => c.textContent),
        ["This report could not be loaded.", "Try again"]);
      assert.equal(cleared, ours.size, "every read deadline is cleared once it settles");
      assert.equal(timers.size, 0);
    } else if (variant === "scorecard") {
      deferredScores.add(plain.slug);
      await start(pathOf(plain));
      assert.equal(reader().children[0].className, "skeleton",
        "a held scorecard holds back the report too, until its deadline");
      expire();
      await settle();
      assert(article(), "the report is drawn once its scorecard read runs out");
      assert(!reader().children.some((c) => c.className === "brief" || c.className === "samples__scorecard"),
        "a scorecard that runs out costs the brief and the card, never the report");
      assert.equal(cleared, ours.size, "every read deadline is cleared once it settles");
      assert.equal(timers.size, 0);
      deferredScores.delete(plain.slug);
    } else if (variant === "decision") {
      decisionAnswers[decided.slug] = "held";
      await start(pathOf(decided));
      assert.equal(reader().children[0].className, "skeleton");
      expire();
      await settle();
      assert(article(), "the report is drawn once its conclusion read runs out");
      const card = reader().children.find((c) => c.className === "verdict-card");
      assert(card && card.dataset.state === "unread",
        "a conclusion that runs out is the card's could-not-be-read state");
      assert.equal(cleared, ours.size, "every read deadline is cleared once it settles");
      assert.equal(timers.size, 0);
      delete decisionAnswers[decided.slug];
    } else {
      assert.fail(`unknown sample_read_timeout variant: ${variant}`);
    }
  } finally {
    globalThis.setTimeout = originalSet;
    globalThis.clearTimeout = originalClear;
  }
} else if (scenario === "sample_list_timeout") {
  // #812: the list read has the same deadline. A list that runs out leaves no
  // placeholder standing, and offers its reload.
  const originalSet = globalThis.setTimeout, originalClear = globalThis.clearTimeout;
  const deadlines = [];
  let cleared = 0;
  globalThis.setTimeout = (callback, ms, ...args) => {
    if (ms !== 15_000) return originalSet(callback, ms, ...args);
    deadlines.push(callback);
    return 41;
  };
  globalThis.clearTimeout = (id) => { if (id === 41) cleared++; else originalClear(id); };
  try {
    listHold = new Promise(() => {});
    Object.assign(location, { pathname: "/samples", hash: "" });
    const loaded = import(pathToFileURL(path.join(dir, "samples.js")).href);
    await settle();
    assert.equal(deadlines.length, 1, "the list read has a pending deadline");
    deadlines.shift()();
    await loaded;
    await settle();
    assert.equal(cleared, 1, "the list read's deadline is cleared once it settles");
    assert.equal(el("sample-list").children.length, 0,
      "no placeholder stands for a list that will not come");
    assert.equal(el("sample-list").attributes["aria-busy"], undefined);
    assert.deepEqual(reader().children.map((c) => c.textContent),
      ["The sample list could not be loaded.", "Try again"]);
  } finally {
    listHold = null;
    globalThis.setTimeout = originalSet;
    globalThis.clearTimeout = originalClear;
  }
} else if (scenario === "failed_read_stale") {
  // The retry is open() again, so the generation check still applies: a slow
  // answer for a sample the reader has already left must not paint over the
  // one they chose next.
  failReads = true;
  deferReads = true;
  await start(pathOf(first));
  assert.deepEqual(reader().children.map((c) => c.textContent), ["This report could not be loaded.", "Try again"]);
  failReads = false;
  reader().children[1].fire("click");
  await settle();
  await click(second);
  assert.deepEqual(reads, [first.slug, first.slug, second.slug], "The retry and the new sample are both read");
  pendingReads.find((r) => r.slug === first.slug).release();
  await settle();
  assert.equal(article(), undefined, "The late answer for the abandoned sample is dropped");
  pendingReads.find((r) => r.slug === second.slug).release();
  await settle();
  expectContents(second);
} else if (scenario === "deep_link") {
  if (variant === "initial") {
    // Failure in #539: the linked heading scrolled into view but focus stayed on body.
    await start(pathOf(second), "#section-4");
    expectContents(second);
    const headings = article().querySelectorAll("h2");
    assert.deepEqual(headings.map((h) => h.scrolledTo), headings.map((_, i) => (i === 3 ? 1 : 0)),
      "The linked section scrolls once");
    assert.equal(document.activeElement, headings[3], "The initial linked heading receives focus");
    assert.equal(headings[3].attributes.tabindex, "-1", "The heading stays out of the ordinary Tab sequence");
    assert.deepEqual(headings[3].focusOptions, [{ preventScroll: true }], "Focus preserves the existing fragment scroll");
  } else if (variant === "back") {
    await start(pathOf(second));
    await click(first);
    await go(pathOf(second), "#section-2");
    const linked = article().querySelectorAll("h2")[1];
    assert.equal(linked.scrolledTo, 1, "Back scrolls to the restored section");
    assert.equal(linked.focused, 0, "Back does not apply initial-entry focus");
    // The reader has read on from the heading; the address still names it.
    scrollsTo(900);
    await switchLanguage("Simplified Chinese");
    const translated = article().querySelectorAll("h2")[1];
    assert.equal(translated.scrolledTo, 0, "A language switch does not go back to the section's heading");
    assert.deepEqual(moves.at(-1), { top: 900, behavior: "instant" }, "It keeps the reader where they were");
    assert.equal(translated.focused, 0, "A language switch does not apply initial-entry focus");
  } else if (variant === "delayed") {
    deferReads = true;
    await start(pathOf(second), "#section-2");
    const control = el("theme-toggle");
    control.focus();
    pendingReads.find((read) => read.slug === second.slug).release();
    await settle();
    const linked = article().querySelectorAll("h2")[1];
    assert.equal(linked.scrolledTo, 1, "A delayed report still scrolls to its section");
    assert.equal(document.activeElement, control, "A control focused during the delayed read keeps focus");
    assert.equal(linked.focused, 0, "The late heading does not steal the control's focus");
  } else if (variant === "retry") {
    failReads = true;
    await start(pathOf(second), "#section-2");
    assert.deepEqual(reader().children.map((child) => child.textContent),
      ["This report could not be loaded.", "Try again"]);
    failReads = false;
    reader().children[1].fire("click");
    await settle();
    const linked = article().querySelectorAll("h2")[1];
    assert.equal(linked.scrolledTo, 1, "A retried initial report still scrolls to its section");
    assert.equal(document.activeElement, linked, "The linked heading receives focus after a successful retry");
    assert.equal(linked.attributes.tabindex, "-1", "The retried heading stays out of the ordinary Tab sequence");
  } else if (variant === "no_fragment" || variant === "unknown") {
    await start(pathOf(second), variant === "unknown" ? "#not-a-section" : "");
    assert.equal(document.activeElement, body, "No valid initial section leaves the usual body focus alone");
    assert.equal(article().querySelectorAll("h2").some((heading) => heading.focused), false);
  } else throw Error(`Unknown deep_link variant ${variant}`);
  checks++;
} else if (scenario === "wide" || scenario === "narrow") {
  await start(pathOf(first));
  const wide = scenario === "wide";
  assert.equal(expectContents(first).open, wide, "Open beside the report, closed above it");
  // Resizing across the width moves the block, so it opens or closes with it.
  media.matches = !wide;
  for (const [name, callback] of media.listeners) if (name === "change") callback({ matches: media.matches });
  assert.equal(expectContents(first).open, !wide);
  await click(second);
  assert.equal(expectContents(second).open, !wide, "A new sample's contents start in the current layout");
} else if (scenario === "scorecard") {
  // A report without its score is half of what a run delivers: the verdict,
  // the five dimensions and the reasons were what the sample page left out.
  samples.forEach((sample, i) => { scorecards[sample.slug] = { overall_score: 40 + i }; });
  await start(pathOf(first));
  expectScores(first);
  expectContents(first, "Contents", WITH_SCORES);
  assert.deepEqual(scoreReads, [first.slug], "One read of the scorecard, beside the report's");
  assert.deepEqual(cited.splice(0).sort(), ["brief", "prose", "scorecard"],
    "Citations in the brief and the scorecard open the same cards as the report's");
  await click(second);
  expectScores(second);
  expectContents(second, "Contents", WITH_SCORES);
  await switchLanguage("Simplified Chinese");
  expectScores(second, { title: "评分卡", note: /^示例只保留了报告和评分卡，没有运行时的自动检查和来源清单，/ });
  expectContents(second, "目录", WITH_SCORES);
  await switchLanguage("English");
  const before = scoreReads.length;
  await go(pathOf(second), "#section-2");
  assert.equal(scoreReads.length, before, "Following a contents link reads no scorecard again");
  await go(pathOf(first));
  expectScores(first);
  // On a phone the scorecard is two screens of its own before the report:
  // it folds when the window narrows, and a sample opened there starts folded.
  media.matches = false;
  for (const [name, callback] of media.listeners) if (name === "change") callback({ matches: false });
  expectScores(first, { open: false });
  await click(second);
  expectScores(second, { open: false });
  media.matches = true;
  for (const [name, callback] of media.listeners) if (name === "change") callback({ matches: true });
  expectScores(second);
  // A sample with no scorecard, opened after one that had it: resizing then moves only what is on the page.
  delete scorecards[first.slug];
  await click(first);
  media.matches = false;
  for (const [name, callback] of media.listeners) if (name === "change") callback({ matches: false });
  expectContents(first);
} else if (scenario === "scorecard_missing") {
  // The report is the sample. Whatever happens to the scorecard's read, the
  // report is shown as it was before scorecards existed.
  const [third, fourth, fifth] = samples.filter((sample) => !decidedOf(sample)).slice(2);
  assert(fifth, "This scenario needs five committed samples");
  scorecards[second.slug] = { overall_score: 61 };
  scorecards[third.slug] = "refused";
  scorecards[fourth.slug] = "<html>not a scorecard</html>";
  scorecards[fifth.slug] = { overall_score: "high" };
  await start(pathOf(first));
  expectContents(first);                         // 404
  await click(third);
  expectContents(third);                         // the request itself failed
  await click(fourth);
  expectContents(fourth);                        // answered, but not JSON
  await click(fifth);
  expectContents(fifth);                         // JSON with no readable overall: no brief, so no card either
  await click(second);
  expectScores(second);
  await click(first);
  expectContents(first);                         // ...and the one before it leaves nothing behind
} else if (scenario === "no_headings") {
  list = [...samples, { ...first, slug: "plain", title: "Plain" }];
  markdown.plain = "# Plain\n\nNo sections.";
  await start("/samples/plain");
  assert.equal(tocs().length, 0, "No contents without sections");
  assert.deepEqual(reader().children.map((c) => c.className), ["samples__notice", "samples__download", "prose", "samples__neighbours", "samples__next"]);
  checks++;
} else if (scenario === "cards") {
  // The list as served carries each sample's score, readiness level and
  // language; a card says them under the title, and still says when it was added.
  assert(samples.every((sample) => typeof sample.overall_score === "number" && typeof sample.trl_score === "number"),
    "Every committed sample is listed with its scorecard's numbers");
  await start("/samples");
  assert.equal(cards().length, samples.length);
  for (const sample of samples) {
    const parts = partsOf(cardOf(sample));
    // The sample run with a decision context says so on its card.
    assert.deepEqual(cardOf(sample).children.map((c) => c.className),
      ["sample-card__title", "sample-card__verdict", ...(decidedOf(sample) ? ["sample-card__decision"] : []), "sample-card__meta"]);
    if (decidedOf(sample)) assert.equal(parts["sample-card__decision"].textContent, "With a decision conclusion");
    assert.equal(parts["sample-card__title"].textContent, sample.title);
    assert.equal(parts["sample-card__verdict"].textContent, `verdict ${sample.overall_score}`);
    assert.equal(parts["sample-card__verdict"].dataset.tone, sample.overall_score >= 70 ? "success" : "warning");
    assert.equal(parts["sample-card__meta"].textContent,
      `TRL ${sample.trl_score} · in ${sample.language} · Added ${shownDate(sample.committed)}`);
    checks++;
  }
  // The date is drawn, not the raw "2026-11-20" the list carries.
  const dated = samples.find((sample) => sample.committed === "2026-11-20");
  assert(dated, "One committed sample is dated 2026-11-20");
  assert.match(partsOf(cardOf(dated))["sample-card__meta"].textContent, /Added 20 Nov 2026$/,
    "The card draws the date as the run page does");
  assert(chinese && chinese.language === "Simplified Chinese", "The Chinese sample is listed as Chinese");
  assert.equal(samples.filter(decidedOf).length, 1, "One committed sample was run with a decision context");
  assert.equal(samples.filter((sample) => sample.language === "English").length, samples.length - 1);
  assert.deepEqual(scoreReads, [opened.slug], "The cards cost no request of their own: only the open sample's scorecard is read");
  await switchLanguage("Simplified Chinese");
  assert.match(partsOf(cardOf(first))["sample-card__meta"].textContent, / · 收录于 /, "The cards follow the language");
  assert.match(partsOf(cardOf(dated))["sample-card__meta"].textContent, /收录于 2026年11月20日$/,
    "...and the date follows with it");
} else if (scenario === "cards_without_scores") {
  // A deployment without a sample's scorecard lists it with nulls; a list
  // from before these fields has no such keys at all. Either way the card
  // is the title and the date, and the report opens.
  list = [
    { ...first, overall_score: null, trl_score: null },
    Object.fromEntries(Object.entries(second).filter(([key]) => !["overall_score", "trl_score", "language"].includes(key))),
    { ...samples[2], trl_score: null },
  ];
  await start(pathOf(first));
  const [none, older, half] = cards();
  assert.deepEqual(none.children.map((c) => c.className), ["sample-card__title", "sample-card__meta"]);
  assert.equal(partsOf(none)["sample-card__meta"].textContent, `in ${first.language} · Added ${shownDate(first.committed)}`);
  assert.deepEqual(older.children.map((c) => [c.className, c.textContent]),
    [["sample-card__title", second.title], ["sample-card__meta", `Added ${shownDate(second.committed)}`]]);
  assert.deepEqual(half.children.map((c) => c.className), ["sample-card__title", "sample-card__verdict", "sample-card__meta"]);
  assert.equal(partsOf(half)["sample-card__meta"].textContent, `in ${samples[2].language} · Added ${shownDate(samples[2].committed)}`);
  expectContents(first);
  await click(second);
  expectContents(second);
} else if (scenario === "evidence") {
  // The brief is handed the reference list the page parsed for its citation
  // cards, so it can name the best-rated source; and nothing but that.
  samples.forEach((sample, i) => { scorecards[sample.slug] = { overall_score: 40 + i }; });
  await start(pathOf(first));
  const brief = () => reader().children.find((c) => c.className === "brief");
  assert.equal(brief().dataset.references, "the report's own");
  assert.equal(brief().dataset.extra, "", "No registry, no checks: a sample has neither and is not given them");
  await click(second);
  assert.equal(brief().dataset.references, "the report's own", "Each sample's brief gets its own report's list");
  assert.equal(brief().dataset.markdown, markdown[second.slug]);
  expectScores(second);
  checks++;
} else if (scenario === "next_pending") {
  if (variant === "failure") access = "refused";
  await start(pathOf(first));
  expectContents(first);
  assert.equal(reader().children.find((c) => c.className === "samples__download").href,
    `/api/samples/${encodeURIComponent(first.slug)}?view=saved`);
  expectNext("Run one on your own topic.", "Open the app", "/");
  await click(second);
  expectContents(second);
  const opened = article();
  const link = reader().children.at(-1).children[1];
  releaseAccess();
  await settle();
  assert.equal(article(), opened, "The late site answer must not redraw the report");
  assert.equal(reader().children.at(-1).children[1], link, "Keep the link and its focus");
  expectContents(second);
  expectNext("Run one on your own topic.", variant === "failure" ? "Open the app" : "Create account",
    variant === "failure" ? "/" : "/#create-account");
  assert.equal(accessReads.length, 1);
} else if (scenario === "next_create" || scenario === "next_sign_in" || scenario === "next_without_accounts"
    || scenario === "next_when_sign_up_is_not_said" || scenario === "next_when_the_question_fails") {
  // After the report, where a reader goes for one of their own. The link
  // names what this deployment offers; the page asks once, as a stranger.
  const cases = {
    next_create: [{ status: 200, body: { accounts: true, signup_open: true } }, "Create account", "创建账号", "/#create-account"],
    next_sign_in: [{ status: 200, body: { accounts: true, signup_open: false } }, "Sign in", "登录", "/#sign-in"],
    next_without_accounts: [{ status: 200, body: { accounts: false, signup_open: false } }, "Open the app", "打开应用", "/"],
    // A server from before this fact existed says it has accounts and nothing
    // of sign-up: an account is then not offered, only the sign-in.
    next_when_sign_up_is_not_said: [{ status: 200, body: { accounts: true } }, "Sign in", "登录", "/#sign-in"],
  };
  // Every way the question can go unanswered ends the same: the plain link.
  // One per process, chosen by the fifth argument, since the page asks once.
  const failures = ["refused", { status: 503, body: "<html>down</html>" }, { status: 401, body: { accounts: true, signup_open: true } },
    { status: 200, body: { accounts: "yes", signup_open: true } }, { status: 200, body: "null" },
    { status: 200, body: { signup_open: true } }];
  const failure = failures[Number(process.argv[4] ?? 0)];
  assert(scenario !== "next_when_the_question_fails" || failure !== undefined, "No such failure");
  const [answer, label, labelZh, href] = cases[scenario] ?? [failure, "Open the app", "打开应用", "/"];
  access = answer;
  await start(pathOf(first));
  expectContents(first);
  expectNext("Run one on your own topic.", label, href);
  await click(second);
  expectNext("Run one on your own topic.", label, href);
  await switchLanguage("Simplified Chinese");
  expectNext("用你自己的课题跑一份。", labelZh, href);
  await go("/samples/not-a-sample");
  assert.deepEqual(shape(), ["empty-note"], "No report, no next step after it");
  assert.equal(accessReads.length, 1, "Asked once for the page, not once for each report");
} else if (scenario === "skeleton") {
  // Until 2026-11-21 the reader said "Choose a report above." while the list
  // above it was still on its way and nothing was there to choose. Now the
  // list holds placeholders, marked busy, and the reader a placeholder too.
  let release;
  listHold = new Promise((resolve) => { release = resolve; });
  // The module's own top-level await is the held request: it is not waited for here.
  Object.assign(location, { pathname: "/samples", hash: "" });
  const loading = import(pathToFileURL(path.join(dir, "samples.js")).href);
  await settle();
  const holders = el("sample-list").children;
  assert(holders.length >= 3, "Placeholders where the cards will be");
  assert(holders.every((c) => c.className === "sample-card sample-card--placeholder" && c.attributes["aria-hidden"] === "true"));
  assert.equal(el("sample-list").attributes["aria-busy"], "true");
  assert.deepEqual(shape(), ["skeleton"], "The reader waits too");
  assert(!reader().textContent.includes("Choose a report above."));
  release();
  await loading;
  await settle();
  assert.equal(el("sample-list").attributes["aria-busy"], undefined, "No longer busy");
  assert.equal(cards().length, samples.length);
  assert(cards().every((c) => c.className === "sample-card"));
  assert.notDeepEqual(shape(), ["skeleton"]);
  checks++;
} else if (scenario === "skeleton_empty") {
  // An empty list is the one time there is nothing to choose: then it says so.
  list = [];
  await start("/samples");
  assert.equal(el("sample-list").attributes["aria-busy"], undefined);
  assert.equal(cards().length, 0);
  assert.deepEqual(reader().children.map((c) => c.textContent), ["Choose a report above."]);
  checks++;
} else if (scenario === "skeleton_failed") {
  list = "refused";
  await start("/samples");
  assert.equal(el("sample-list").attributes["aria-busy"], undefined);
  assert.equal(cards().length, 0, "No placeholder is left standing for a list that will not come");
  const failed = () => reader().children;
  assert.deepEqual(failed().map((c) => [c.tag, c.className, c.textContent]),
    [["p", "empty-note", "The sample list could not be loaded."], ["button", "samples__retry", "Try again"]]);
  assert.equal(failed()[1].type, "button", "A button, so it never submits a form");
  // The list's way on is a reload, as the main page's boot failure does (#427).
  failed()[1].fire("click");
  assert.deepEqual(reloads, [true], "The retry reloads the page");
  // A language switch redraws the note in the new language: there is no
  // sample to reopen, so the list failure is the note that follows.
  await switchLanguage("Simplified Chinese");
  assert.deepEqual(failed().map((c) => c.textContent), ["示例列表加载失败。", "重试"]);
  await switchLanguage("English");
  assert.deepEqual(failed().map((c) => c.textContent), ["The sample list could not be loaded.", "Try again"]);
  checks++;
} else if (scenario === "served") {
  // #1708: the server writes the list, and a named sample's report, into the
  // page. Each stays until the script's own is ready: no placeholder comes between.
  const listed = new Element("a"), report = new Element("article");
  el("sample-list").children = [listed];
  el("sample-list").dataset.served = "list";
  const named = variant !== "list_failed";
  if (named) {
    reader().children = [report];
    reader().dataset.served = second.slug;
  }
  if (variant === "ready") {
    let release;
    listHold = new Promise((resolve) => { release = resolve; });
    deferReads = true;
    Object.assign(location, { pathname: pathOf(second), hash: "" });
    const loading = import(pathToFileURL(path.join(dir, "samples.js")).href);
    await settle();
    assert.deepEqual(cards(), [listed], "The served list stays while the list is read");
    assert.deepEqual(reader().children, [report], "and the served report with it");
    release();
    await loading;
    await settle();
    assert.equal(cards().length, samples.length, "The script's list replaces it");
    assert.deepEqual(reader().children, [report], "The served report stays while the report is read");
    await switchLanguage("Simplified Chinese");
    assert.deepEqual(reader().children, [report], "and through a change of language");
    await switchLanguage("English");
    pendingReads.at(-1).release();
    await settle();
    assert.deepEqual(shape(), orderFor(second), "The script's own version replaces it in one step");
    // Gone for good: this sample again, after another, starts from the placeholder.
    await click(first);
    pendingReads.at(-1).release();
    await settle();
    await click(second);
    assert.deepEqual(shape(), ["skeleton"]);
  } else if (variant === "other") {
    await start(pathOf(second));
    deferReads = true;
    await click(first);
    assert.deepEqual(shape(), ["skeleton"], "Another sample's report is not left under this one's name");
  } else if (variant === "read_failed") {
    failReads = true;
    await start(pathOf(second));
    assert.deepEqual(reader().children, [report], "A failed read leaves the served report");
    failReads = false;
    await go(pathOf(second));
    assert.deepEqual(shape(), orderFor(second), "The next read of it is drawn as ever");
  } else if (variant === "all_failed") {
    list = "refused";
    await start(pathOf(second));
    assert.deepEqual([cards(), reader().children], [[listed], [report]], "Neither needs the list that did not come");
    await switchLanguage("Simplified Chinese");
    assert.deepEqual(reader().children, [report]);
  } else if (variant === "list_failed") {
    list = "refused";
    await start("/samples");
    assert.deepEqual(cards(), [listed], "The served links still open the served reports");
    assert.deepEqual(reader().children.map((c) => c.textContent), ["Choose a report above."]);
  } else throw Error(`Unknown served variant ${variant}`);
  checks++;
} else if (scenario === "export") {
  // The sample's reference list, as citationIndex reads it, under the Markdown link.
  globalThis.referenceList = [["A1", { label: "Title. Journal", published: "2024-05-17", accessed: "2026-07-19",
    credibility: "high", url: "https://doi.org/10.1/a" }], ["P1", { label: "Patent", published: null }]];
  await start(pathOf(second));
  const group = () => reader().children.find((c) => c.className === "source-export");
  assert.equal(shape().indexOf("source-export"), shape().indexOf("samples__download") + 1);
  assert.deepEqual(group().children.map((c) => c.textContent), ["Export sources", "BibTeX", "RIS"]);
  await switchLanguage("Simplified Chinese");
  assert.deepEqual(group().children.map((c) => c.textContent), ["导出来源", "BibTeX", "RIS"]);
  checks++;
} else if (scenario === "notice") {
  // The dated notice names the day and the model in words a reader has; the
  // pipeline's commit, which is a term, is one press away under "Technical details".
  await start(pathOf(second));
  const notice = reader().children.find((c) => c.className === "samples__notice");
  assert.equal(notice.tag, "div");
  const [text, tech] = notice.children;
  assert.equal(text.textContent, `A run of ${shownDate(second.committed)} with ${second.model}, kept as it was written. `
    + "One report shows the format, not a measure of accuracy or an up-to-date market assessment, and its citations have not been re-verified.");
  assert(!text.textContent.includes(second.commit) && !/pipeline/i.test(text.textContent));
  assert.equal(tech.tag, "details");
  assert.deepEqual(tech.children.map((c) => [c.tag, c.textContent]),
    [["summary", "Technical details"], ["p", `Pipeline revision: ${second.commit}`]]);
  await switchLanguage("Simplified Chinese");
  const zh = reader().children.find((c) => c.className === "samples__notice");
  assert.equal(zh.children[0].textContent, `${shownDate(second.committed, "zh-CN")} 用 ${second.model} 跑出的一次运行，保持原样。`
    + "单份报告展示的是格式，不代表准确率或最新市场判断，其中引用也未重新核验。");
  assert.deepEqual(zh.children[1].children.map((c) => c.textContent), ["技术细节", `流水线版本：${second.commit}`]);
  checks++;
} else if (scenario === "dates") {
  // The commit date is drawn the way the rest of the site draws one, in the
  // reader's language, in the list and in the notice; a date that cannot be
  // parsed is shown as it is. Both follow a language switch.
  const dated = samples.find((sample) => sample.committed === "2026-11-20");
  assert(dated, "One committed sample is dated 2026-11-20");
  const unreadable = { ...second, slug: "undated", committed: "not-a-date" };
  list = [...samples, unreadable];
  markdown.undated = markdown[second.slug];
  await start("/samples");
  const metaOf = (sample) => partsOf(cardOf(sample))["sample-card__meta"].textContent;
  const noticeText = () => reader().children.find((c) => c.className === "samples__notice").children[0].textContent;
  assert.match(metaOf(dated), /Added 20 Nov 2026$/, "The list draws the date as the run page does");
  assert.match(noticeText(), /^A run of 20 Nov 2026 with /, "The notice does too");
  await click(unreadable);
  assert.match(metaOf(unreadable), /Added not-a-date$/, "A date that cannot be parsed is shown as it is");
  assert.match(noticeText(), /^A run of not-a-date with /, "...in the notice as well");
  await switchLanguage("Simplified Chinese");
  assert.match(metaOf(dated), /收录于 2026年11月20日$/, "The list follows the language");
  assert.match(metaOf(unreadable), /收录于 not-a-date$/, "...and the unparseable date with it");
  await click(dated);
  assert.match(noticeText(), /^2026年11月20日 用 /, "The notice follows the language");
  await click(unreadable);
  assert.match(noticeText(), /^not-a-date 用 /, "...and the unparseable date with it");
  await switchLanguage("English");
  assert.match(metaOf(dated), /Added 20 Nov 2026$/, "Back to English, the date follows");
  checks++;
} else if (scenario === "neighbours") {
  // At the end of a report, the samples either side of it, named: the only
  // way on was back up past the whole report to the list.
  assert(samples.length >= 3, "The scenario needs a first, a middle and a last sample");
  const blocks = () => reader().children.filter((c) => c.className === "samples__neighbours");
  const linksOf = () => blocks()[0].children.map((a) => [a.tag, a.className, a.href, a.textContent]);
  const middle = samples[Math.floor(samples.length / 2)];
  const last = samples[samples.length - 1];
  // The stub's sampleTitle, as test_samples_contents_web.py writes it: the
  // Chinese name in the Chinese interface, the listed title otherwise.
  const zhNameOf = (sample) => (typeof sample.title_zh === "string" && sample.title_zh.trim()
    ? sample.title_zh.trim() : sample.title);
  // The first sample: only a next link, naming the second, after the report.
  await start(pathOf(opened));
  assert.equal(blocks().length, 1, "One neighbours block");
  assert.equal(blocks()[0].tag, "nav");
  assert.equal(blocks()[0].attributes["aria-label"], "Neighbouring samples");
  assert.deepEqual(reader().children.map((c) => c.className).slice(-2), ["samples__neighbours", "samples__next"],
    "Between the report and the sign-up block");
  assert.deepEqual(linksOf(), [["a", "samples__neighbour", pathOf(samples[1]), `Next: ${samples[1].title}`]]);
  // A plain click follows it as a card is followed: no reload, the list's
  // mark moves with it, and the reader is brought back into view.
  const scrolledBefore = reader().scrolledTo;
  blocks()[0].children[0].fire("click");
  await settle();
  assert.deepEqual(reads, [opened.slug, samples[1].slug], "The next sample is read, the page is not");
  assert.equal(reader().scrolledTo, scrolledBefore + 1, "The top of the reader, where the new report starts");
  assert.equal(cardOf(samples[1]).attributes["aria-current"], "page");
  assert.equal(cardOf(opened).attributes["aria-current"], undefined);
  assert.deepEqual(linksOf(), [
    ["a", "samples__neighbour", pathOf(opened), `Previous: ${opened.title}`],
    ["a", "samples__neighbour", pathOf(samples[2]), `Next: ${samples[2].title}`],
  ], "The second sample has both, each naming its neighbour");
  // A modified click is the browser's: it opens nothing here.
  blocks()[0].children[0].fire("click", { ctrlKey: true });
  await settle();
  assert.deepEqual(reads, [opened.slug, samples[1].slug], "A Ctrl-click is left to the browser");
  // Back returns to the sample before.
  await go(pathOf(opened));
  assert.deepEqual(linksOf(), [["a", "samples__neighbour", pathOf(samples[1]), `Next: ${samples[1].title}`]]);
  // A middle sample: both links, naming the samples either side of it.
  const beforeMiddle = samples[samples.indexOf(middle) - 1];
  const afterMiddle = samples[samples.indexOf(middle) + 1];
  await click(middle);
  assert.deepEqual(linksOf(), [
    ["a", "samples__neighbour", pathOf(beforeMiddle), `Previous: ${beforeMiddle.title}`],
    ["a", "samples__neighbour", pathOf(afterMiddle), `Next: ${afterMiddle.title}`],
  ]);
  // The last sample: only a previous link, and the names follow a language switch.
  await click(last);
  assert.deepEqual(linksOf(), [
    ["a", "samples__neighbour", pathOf(samples[samples.length - 2]), `Previous: ${samples[samples.length - 2].title}`],
  ]);
  // In Chinese the reports written in Chinese follow the first sample (#1215),
  // and the block keeps to that order, as the cards do.
  await switchLanguage("Simplified Chinese");
  assert.equal(blocks()[0].attributes["aria-label"], "相邻示例");
  const chinese = samples.find((sample) => sample.language === "Simplified Chinese");
  const beforeLast = samples.filter((sample) => sample !== chinese).at(-2);
  assert.deepEqual(linksOf(), [
    ["a", "samples__neighbour", pathOf(beforeLast), `上一份：${zhNameOf(beforeLast)}`],
  ], "The neighbour is named in the current language");
  await click(chinese);
  assert.deepEqual(linksOf(), [
    ["a", "samples__neighbour", pathOf(opened), `上一份：${zhNameOf(opened)}`],
    ["a", "samples__neighbour", pathOf(samples[1]), `下一份：${zhNameOf(samples[1])}`],
  ], "The Chinese report has the cards either side of it in the Chinese list");
  assert.deepEqual(cards().slice(0, 3).map((card) => card.href), [opened, chinese, samples[1]].map(pathOf));
  await click(last);
  await switchLanguage("English");
  assert.deepEqual(linksOf(), [
    ["a", "samples__neighbour", pathOf(samples[samples.length - 2]), `Previous: ${samples[samples.length - 2].title}`],
  ]);
  checks++;
} else if (scenario === "focus") {
  // #603: Enter on a card or Previous/Next link left focus on body when the
  // list and reader were redrawn. The final check guards against report
  // arrival taking focus from a control reached while loading.
  await start(pathOf(opened));
  const oldCard = cardOf(samples[1]);
  oldCard.focus();
  oldCard.fire("click");
  const selected = cardOf(samples[1]);
  assert.notEqual(selected, oldCard, "Opening a sample redraws its card");
  assert.equal(document.activeElement, selected, "The redrawn selected card keeps keyboard focus");
  assert.deepEqual(selected.focusOptions, [{ preventScroll: true }]);
  await settle();

  const previous = reader().children.find((child) => child.className === "samples__neighbours").children[0];
  previous.focus();
  previous.fire("click");
  assert.equal(document.activeElement, reader(), "A followed neighbour moves focus to the reader");
  assert.deepEqual(reader().focusOptions.at(-1), { preventScroll: true });
  await settle();
  assert.equal(document.activeElement, reader(), "The report arrival leaves reader focus in place");

  deferReads = true;
  const next = reader().children.find((child) => child.className === "samples__neighbours").children.at(-1);
  const delayed = samples.find((sample) => pathOf(sample) === next.href);
  assert(delayed, "The delayed neighbour names a sample");
  next.focus();
  next.fire("click");
  assert.equal(document.activeElement, reader(), "The reader receives focus when the link is followed");
  const control = cardOf(delayed);
  control.focus();
  pendingReads.find((read) => read.slug === delayed.slug).release();
  await settle();
  assert.equal(document.activeElement, control, "A report arriving later does not steal focus from another control");
  checks++;
} else if (scenario === "others") {
  // #1277: a link to one sample opened a phone on the cards of all of them.
  const line = el("sample-others");
  const expanded = () => line.attributes["aria-expanded"];
  line.hidden = true;  // as served: test_samples.py reads it from the page
  if (variant === "named") {
    await start(pathOf(second));
    assert.equal(line.hidden, false, "The address names a sample");
    assert.equal(expanded(), "false", "and the list starts folded");
    assert.equal(line.textContent, `Other samples (${samples.length - 1})`);
    assert.equal(cards().length, samples.length, "Every card is under the line, the open one too");
    line.fire("click");
    assert.equal(expanded(), "true", "Pressing the line shows the cards, and it says so");
    await switchLanguage("Simplified Chinese");
    assert.equal(line.textContent, `其他示例（${samples.length - 1}）`);
    assert.equal(expanded(), "true", "A language switch leaves the list as it was");
    await go(pathOf(second), "#section-2");
    assert.equal(expanded(), "true", "and so does a link to a section");
    line.fire("click");
    assert.equal(expanded(), "false", "Pressing again folds it");
  } else if (variant === "list") {
    await start("/samples");
    assert.equal(line.hidden, true, "/samples shows its cards, with no line above them");
    // The first sample is on screen at /samples too: opening it adds an entry
    // of its own, and Back changes the list without reading the report again.
    cardOf(opened).focus();
    await click(opened);
    assert.equal(line.hidden, false);
    assert(folded());
    assert.equal(document.activeElement, line);
    const count = reads.length;
    await go("/samples", "", { scroll: 0 });
    assert.equal(line.hidden, true, "Back to /samples shows the cards again");
    assert.equal(document.activeElement, cardOf(opened), "with focus on the open one, as its line is gone");
    await go(pathOf(opened), "", { scroll: 0 });
    assert(folded(), "Forward folds them");
    assert.equal(document.activeElement, line);
    assert.equal(reads.length, count, "The report on screen is not read again");
  } else if (variant === "choose") {
    await start(pathOf(first));
    line.fire("click");
    cardOf(second).focus();
    await click(second);
    assert.equal(location.pathname, pathOf(second));
    assert(folded(), "Choosing a card folds the list again");
    assert.equal(document.activeElement, line, "Its card is not shown, so focus is on the line, not lost");
    assert.deepEqual(line.focusOptions.at(-1), { preventScroll: true });
    // The card of the sample already open folds the list too.
    line.fire("click");
    await click(second);
    assert(folded());
    await go(pathOf(first), "", { scroll: 0 });
    assert(folded(), "Back to the sample before: folded");
    expectContents(first);
  } else if (variant === "position") {
    // The position of an entry counts from under the cards when they are
    // shown, so the entry carries that as well (#698).
    await start(pathOf(first));
    assert.deepEqual(entryState, { scroll: 0 });
    line.fire("click");
    assert.deepEqual(entryState, { scroll: 0, list: true });
    scrollsTo(4000);
    await written();
    assert.deepEqual(entryState, { scroll: 4000, list: true });
    await go(pathOf(second), "", {});
    assert(folded(), "A new entry starts folded");
    await go(pathOf(first), "", { scroll: 4000, list: true });
    assert.equal(expanded(), "true", "Back finds the list as it was left");
    assert.deepEqual(moves, [{ top: 4000, behavior: "instant" }]);
    line.fire("click");
    assert.deepEqual(entryState, { scroll: 4000 });
  } else if (variant === "unknown") {
    await start("/samples/no-such-sample");
    assert.equal(reader().textContent, "No sample with that name.");
    assert.equal(line.hidden, true, "The cards are the way on from that message");
  } else if (variant === "failed") {
    list = "refused";
    await start(pathOf(first));
    assert.deepEqual(reader().children.map((c) => c.textContent), ["The sample list could not be loaded.", "Try again"]);
    assert.equal(line.hidden, true, "No line for a list that did not come");
    await switchLanguage("Simplified Chinese");
    assert.equal(line.hidden, true);
  } else if (variant === "wide") {
    await start(pathOf(first));
    cardOf(second).focus();
    await click(second);
    assert.equal(document.activeElement, cardOf(second), "Where the cards are shown, focus is on the chosen one");
  } else throw Error(`Unknown others variant ${variant}`);
  checks++;
} else if (scenario === "name") {
  // #1326: with the cards folded, a phone's first screen no longer said which sample it showed.
  const heading = el("sample-name");
  heading.hidden = true;  // as served: test_samples.py reads it from the page
  const third = samples.find((sample) => sample !== first && sample !== second);
  const shown = () => (heading.hidden ? null : heading.textContent);
  // The name as the card has it, with the card's language mark and no other's.
  const expectName = (sample, message) => {
    const title = partsOf(cardOf(sample))["sample-card__title"];
    assert.equal(shown(), title.textContent, message);
    assert.deepEqual(heading.children.map((c) => [c.lang, c.dir]), [[title.lang, title.dir]], message);
  };
  if (variant === "open") {
    await start("/samples");
    assert.equal(shown(), null, "/samples names no sample, and its cards are shown");
    const count = reads.length;
    await go(pathOf(samples[0]), "", { scroll: 0 });
    expectName(samples[0], "The same report at its own address");
    await go("/samples", "", { scroll: 0 });
    assert.equal(shown(), null);
    assert.equal(reads.length, count, "Neither step reads the report again");
    for (const value of ["Simplified Chinese", "English"]) {
      await switchLanguage(value);
      for (const sample of samples) { await click(sample); expectName(sample, `${sample.slug} in ${value}`); }
    }
    await switchLanguage("Simplified Chinese");
    expectName(samples.at(-1), "A language switch renames the open one");
  } else if (variant === "loading") {
    await start(pathOf(first));
    deferReads = true;
    await click(second);
    assert.deepEqual(shape(), ["skeleton"], "The report has not arrived");
    expectName(second, "The name is the coming report's, not the last one's");
    await click(third);
    pendingReads.find((read) => read.slug === second.slug).release();
    await settle();
    expectName(third, "A slow answer for a sample already left does not bring its name back");
  } else if (variant === "failed") {
    await start(pathOf(first));
    failReads = true;
    await click(second);
    assert.equal(article(), undefined);
    expectName(second, "The name over the failure is that of the sample that failed");
    await go("/samples/no-such-sample");
    assert.equal(shown(), null, "An address that names no sample has no name to show");
  } else if (variant === "list_failed") {
    list = "refused";
    await start(pathOf(first));
    assert.equal(shown(), null, "The names come with the list");
  } else throw Error(`Unknown name variant ${variant}`);
  checks++;
} else if (scenario === "first_card_is_the_decision") {
  // The one sample with a decision conclusion stood seventh, out of sight on a
  // screen 717 px wide. It is the first card and the report the page opens.
  await start("/samples");
  assert(decidedOf(cards().length ? samples[0] : {}), "The served list puts it first");
  assert.equal(cards()[0].href, pathOf(samples.find(decidedOf)));
  assert.equal(cards()[0].attributes["aria-current"], "page", "...and it is the one opened");
  assert.deepEqual(decisionReads, [samples.find(decidedOf).slug]);
  checks++;
} else if (scenario.startsWith("decision")) {
  const decided = samples.find(decidedOf);
  assert(decided, "One committed sample was run with a decision context");
  const plain = samples.find((sample) => !decidedOf(sample));
  const card = () => reader().children.find((c) => c.className === "verdict-card");
  const context = () => reader().children.find((c) => c.className === "samples__context");
  if (scenario === "decision") {
    // What was asked, then the conclusion card, under the notice and the
    // download link; the report is not asked for one where its run was not.
    await start(pathOf(plain));
    expectContents(plain);
    assert.deepEqual(decisionReads, [], "A sample run without a decision context is not asked what it concluded");
    await click(decided);
    expectContents(decided);
    assert.deepEqual(decisionReads, [decided.slug], "One read of the conclusion, beside the report's");
    const { asset_description, target_application, decision_owner, decision_type } = decided.decision;
    assert.equal(context().tag, "p");
    // The asset and the application only: the conclusion card under it names
    // the owner and the decision, and the page said both twice until 2026-11-21.
    assert.equal(context().textContent,
      "This run was given a decision context, so its report states a conclusion for the decision below. "
      + `Asset: “${asset_description}”. Target application: “${target_application}”.`);
    assert(!context().textContent.includes(decision_owner) && !context().textContent.includes(decision_type));
    // The served answer, as the server read it from the committed report.
    assert.deepEqual([card().dataset.state, card().dataset.verdict, card().dataset.opens], ["stated", "defer", "function"]);
    assert.deepEqual(cited.filter((name) => name === "verdict-card"), ["verdict-card"],
      "Citations in the card open the same cards as the report's");
    await switchLanguage("Simplified Chinese");
    expectContents(decided, "目录");
    assert.match(context().textContent, /^这次运行填写了决策场景，所以报告针对下面的决策给出了结论。资产或科研成果：“Lab-scale /);
    assert.match(context().textContent, /目标应用：“Utility-scale photovoltaic modules”。$/);
    assert(!context().textContent.includes("决策负责人"));
    await switchLanguage("English");
    // Following a contents link reads nothing again, the conclusion included.
    const before = decisionReads.length;
    await go(pathOf(decided), "#section-2");
    assert.equal(decisionReads.length, before);
    await click(plain);
    expectContents(plain);
    assert.equal(card(), undefined, "...and leaves no card behind on the next sample");
    checks++;
  } else if (scenario === "decision_with_scores") {
    // A run page's order: the conclusion over the brief. The brief is told the
    // run had a decision context, so it does not say one would help, and what
    // the report concludes, so a DEFER's first step is not its route (#977).
    scorecards[decided.slug] = { overall_score: 69.3 };
    scorecards[plain.slug] = { overall_score: 60 };
    await start(pathOf(decided));
    assert.deepEqual(shape(), orderFor(decided, true));
    const brief = reader().children.find((c) => c.className === "brief");
    assert.equal(brief.dataset.extra, "progress,conclusion,assetGiven", "The decided sample's brief knows its run was asked and had an asset");
    assert.equal(brief.dataset.verdict, "defer", "...and the conclusion its report states");
    await click(plain);
    assert.deepEqual(shape(), orderFor(plain, true));
    assert.equal(reader().children.find((c) => c.className === "brief").dataset.extra, "", "...and no other sample's does");
    checks++;
  } else if (scenario === "decision_open") {
    // The card's link marks the quoted passage in the report under it and
    // takes the reader there: here by its section's heading, the block the
    // stub renderer draws.
    await start(pathOf(decided));
    const reply = decisions[decided.slug];
    const target = article().children.find((h) => h.textContent === reply.conclusion.section);
    assert(target, "The quoted section is a heading of the report on the page");
    card().open();
    assert(target.classList.contains("prose__found"));
    assert.equal(target.focused, 1, "Focus goes with the reader");
    assert.equal(target.tabIndex, -1);
    assert.equal(target.scrolledTo, 1);
    assert.equal(article().children.filter((h) => h.classList.contains("prose__found")).length, 1);
    checks++;
  } else if (scenario === "decision_not_asked") {
    // A list from before the field, an entry with a field left empty, or one
    // that carries something else: a sample without a decision context.
    const { decision, ...older } = decided;
    list = [older, { ...decided, slug: "half", decision: { ...decision, decision_type: " " } },
      { ...decided, slug: "odd", decision: "License it" }];
    markdown.half = markdown.odd = markdown[decided.slug];
    for (const slug of [decided.slug, "half", "odd"]) {
      await (slug === decided.slug ? start(`/samples/${slug}`) : go(`/samples/${slug}`));
      assert.deepEqual(shape(), WITHOUT_SCORES, slug);
      assert.equal(cardOf(list.find((s) => s.slug === slug)).children.some((c) => c.className === "sample-card__decision"), false);
    }
    assert.deepEqual(decisionReads, [], "None of them is asked what it concluded");
    checks++;
  } else {
    // A conclusion that cannot be read is said to be unread, never dropped:
    // an empty space would read as "the report concluded nothing".
    const failures = ["refused", { status: 404, body: { detail: "none" } }, { status: 200, body: "<html>no</html>" }];
    const failure = failures[Number(process.argv[4] ?? 0)];
    assert(failure !== undefined, "No such failure");
    decisionAnswers[decided.slug] = failure;
    await start(pathOf(decided));
    expectContents(decided);
    assert.equal(card().dataset.state, "unread");
    assert(context(), "What was asked is still said");
    checks++;
  }
} else if (scenario === "marking") {
  // Scrolling through a sample marks exactly one contents link at a time: the
  // one for the section on screen. The mark moves as the reader passes
  // headings, and opening another sample disconnects the old observer, so it
  // cannot mark links that are gone.
  await start(pathOf(first));
  const details = expectContents(first);
  const links = () => details.children[1].children.map((item) => item.children[0]);
  const marked = () => links().map((a) => a.attributes["aria-current"] ?? null);
  const headings = () => article().querySelectorAll("h2");
  const observer = () => globalThis.IntersectionObserver.instances.at(-1);
  assert.equal(globalThis.IntersectionObserver.instances.length, 1, "One observer watches the open sample's headings");
  assert.equal(observer().targets.length, headings().length, "It watches every heading");
  assert.deepEqual(marked(), headings().map(() => null), "Nothing is marked before any heading is on screen");
  observer().fire([{ target: headings()[0], isIntersecting: true }]);
  assert.deepEqual(marked(), ["location", ...headings().slice(1).map(() => null)], "The first section is marked");
  checks++;
  observer().fire([{ target: headings()[1], isIntersecting: true }]);
  assert.deepEqual(marked(), [null, "location", ...headings().slice(2).map(() => null)],
    "The mark moves to the section most recently passed");
  checks++;
  observer().fire([{ target: headings()[1], isIntersecting: false }]);
  assert.deepEqual(marked(), ["location", ...headings().slice(1).map(() => null)],
    "Leaving a section moves the mark back to the one still on screen");
  checks++;
  // A long section: its heading has scrolled above the band and the next one
  // has not reached it, so nothing is in the band — the mark must stay on
  // the section still on screen, not drop off every link.
  observer().fire([{ target: headings()[0], isIntersecting: false,
    boundingClientRect: { top: -10 }, rootBounds: { top: 0 } }]);
  assert.deepEqual(marked(), ["location", ...headings().slice(1).map(() => null)],
    "The first heading leaves upwards with nothing else in the band, and section 1 stays marked");
  checks++;
  // Scrolling back up: the next heading leaves downwards, so the mark moves
  // back to the section before it.
  observer().fire([{ target: headings()[1], isIntersecting: true }]);
  assert.deepEqual(marked(), [null, "location", ...headings().slice(2).map(() => null)],
    "The mark moves on to the next section as its heading enters");
  checks++;
  observer().fire([{ target: headings()[1], isIntersecting: false,
    boundingClientRect: { top: 500 }, rootBounds: { top: 0 } }]);
  assert.deepEqual(marked(), ["location", ...headings().slice(1).map(() => null)],
    "Scrolling back up above a heading moves the mark back to the section before it");
  checks++;
  observer().fire([{ target: headings()[0], isIntersecting: true }]);
  assert.deepEqual(marked(), ["location", ...headings().slice(1).map(() => null)],
    "The first section is still marked when its heading comes back into the band");
  checks++;
  const old = observer();
  const oldHeadings = headings();
  await click(second);
  const nextDetails = expectContents(second);
  const nextMarked = () => nextDetails.children[1].children.map((item) => item.children[0].attributes["aria-current"] ?? null);
  assert.equal(globalThis.IntersectionObserver.instances.length, 2, "A new sample gets its own observer");
  assert.equal(old.disconnected, true, "The old observer is disconnected when another sample opens");
  assert.deepEqual(nextMarked(), nextDetails.children[1].children.map(() => null), "The new sample starts unmarked");
  old.fire([{ target: oldHeadings[0], isIntersecting: true }]);
  assert.deepEqual(nextMarked(), nextDetails.children[1].children.map(() => null),
    "A disconnected observer marks nothing");
  checks++;
  const nextHeadings = article().querySelectorAll("h2");
  observer().fire([{ target: nextHeadings[0], isIntersecting: true }]);
  assert.equal(nextMarked()[0], "location", "The new observer marks the new sample's section");
  checks++;
} else if (scenario === "marking_without_observer") {
  // Where IntersectionObserver does not exist, the marking is skipped and
  // nothing else changes: the contents still list every section.
  delete globalThis.IntersectionObserver;
  await start(pathOf(first));
  expectContents(first);
  await click(second);
  expectContents(second);
  checks++;
} else if (scenario === "reading_position") {
  // #698: 4,000 px into a sample, the next sample and Back left the page at
  // 40 px. The browser restored the position before the report was read.
  const followNext = () => reader().children.find((c) => c.className === "samples__neighbours")
    .children.find((link) => link.href === pathOf(second)).fire("click");
  if (variant === "remembered") {
    await start(pathOf(first));
    assert.equal(history.scrollRestoration, "manual", "The browser's own attempt is switched off");
    assert.deepEqual(entryState, { scroll: 0 }, "An entry that is never scrolled has a position too");
    scrollsTo(3900);
    scrollsTo(4000);
    assert.deepEqual(entryState, { scroll: 0 }, "Not on every scroll event: browsers limit how often an entry is written");
    await written();
    assert.deepEqual(entryState, { scroll: 4000 }, "Where the page stopped is in the entry, for a Back that gives no warning");
    // Left before the next write is due: the link writes the position itself.
    scrollsTo(4100);
    followNext();
    await settle();
    assert.deepEqual(left, [{ scroll: 4100 }], "The entry is left holding where its reader was");
    assert.deepEqual(moves, [], "A sample opened from a link is not moved to any earlier position");
    assert.equal(reader().scrolledTo, 1, "and its reader is brought into view, as before");
    assert.equal(document.activeElement, reader(), "with keyboard focus, as before");
    await click(first);
    assert.deepEqual(moves, [], "Nor is one opened from its card, though an older entry for it holds a position");
  } else if (variant === "back") {
    deferReads = true;
    await start(pathOf(second));
    pendingReads.pop().release();
    await settle();
    await go(pathOf(first), "", { scroll: 4000 });
    // The page is one skeleton high while the report is read, and the window moves up with it.
    scrollsTo(40);
    await written();
    assert.deepEqual(entryState, { scroll: 4000 }, "A report still being read does not overwrite where to return to");
    assert.deepEqual(moves, [], "Nothing moves before the report is drawn");
    pendingReads.pop().release();
    await settle();
    expectContents(first);
    assert.deepEqual(moves, [{ top: 4000, behavior: "instant" }], "Back returns to where the sample was left, at once");
    await go(pathOf(second), "", { scroll: 1500 });  // Forward
    pendingReads.pop().release();
    await settle();
    assert.deepEqual(moves.slice(1), [{ top: 1500, behavior: "instant" }]);
  } else if (variant === "overtaken") {  // Only the entry on screen is returned to.
    deferReads = true;
    await start(pathOf(second));
    pendingReads.pop().release();
    await settle();
    await go(pathOf(first), "", { scroll: 4000 });
    await go(pathOf(second), "", { scroll: 1500 });
    pendingReads.find((read) => read.slug === first.slug).release();
    await settle();
    assert.deepEqual(moves, [], "The answer for the sample already left moves nothing");
    pendingReads.findLast((read) => read.slug === second.slug).release();
    await settle();
    expectContents(second);
    assert.deepEqual(moves, [{ top: 1500, behavior: "instant" }]);
  } else if (variant === "section") {
    await start(pathOf(first));
    // The reader followed a section link and read on: the entry holds that, not the heading.
    await go(pathOf(second), "#section-2", { scroll: 2600 });
    const linked = article().querySelectorAll("h2")[1];
    assert.deepEqual(moves, [{ top: 2600, behavior: "instant" }]);
    assert.equal(linked.scrolledTo, 0, "The heading is not scrolled to a second time");
    assert.equal(linked.focused, 0, "Back does not apply initial-entry focus");
  } else if (variant === "within") {
    await start(pathOf(second));
    const shown = article();
    scrollsTo(700);
    await written();
    await go(pathOf(second), "#section-3");  // A contents link: a new, empty entry; the browser jumps.
    assert.deepEqual(moves, [], "A section link is left to the browser");
    assert.deepEqual(entryState, { scroll: 700 }, "Its entry has a position from the start, corrected as the page moves");
    scrollsTo(5200);
    await written();
    assert.deepEqual(entryState, { scroll: 5200 });
    await go(pathOf(second), "", { scroll: 700 });
    assert.deepEqual(moves, [{ top: 700, behavior: "instant" }], "Back inside the sample returns to where the link was followed");
    await go(pathOf(second), "#section-3", { scroll: 5200 });
    assert.deepEqual(moves.slice(1), [{ top: 5200, behavior: "instant" }], "and Forward to the section");
    assert.deepEqual(reads, [second.slug], "The sample is read once throughout");
    assert.equal(article(), shown, "and drawn once");
  } else throw Error(`Unknown reading_position variant ${variant}`);
  checks++;
} else throw Error(`Unknown scenario ${scenario}`);
console.log(`PASS ${scenario} (${checks} contents checks)`);
