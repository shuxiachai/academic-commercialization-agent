/* The tab a finished run is on, through a change of interface language (#589).
 *
 * Runs the shipped language handler of app.js (the change listener on
 * #ui-lang) and rememberTab() against the shipped result.js render() and
 * i18n.js. The handler's other repaints are no-ops here. openRun() is reduced
 * to what it does with the tab: a run opened anew pushes an entry with no
 * tab, and the run's first draw is given the tab it was called with and
 * writes each selected tab to the entry, as app.js wires it. Real layout,
 * focus and the run's reads are left to e2e/browser_smoke.py in Chromium. */
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const root = process.argv[2];
const read = (name) => fs.readFileSync(`${root}/web/static/js/${name}`, "utf8");

class Element {
  constructor(tag) {
    Object.assign(this, { tag, children: [], dataset: {}, style: {}, attributes: {}, className: "",
      hidden: false, value: "", listeners: new Map(), _text: "" });
    this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
  }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this._text = ""; this.children = nodes; }
  set textContent(value) { this.replaceChildren(); this._text = String(value); }
  get textContent() { return this._text + this.children.map((n) => (typeof n === "string" ? n : n.textContent)).join(""); }
  set innerHTML(_value) { this.replaceChildren(); }
  get innerHTML() { return ""; }
  focus() {}
  scrollIntoView() {}
  remove() {}
  addEventListener(type, callback) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(callback);
  }
  removeEventListener() {}
  dispatch(type) {
    const listeners = this.listeners.get(type) ?? [];
    assert(listeners.length, `No ${type} listener on ${this.className || this.tag}`);
    for (const listener of listeners) listener({ target: this, key: "", preventDefault() {} });
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  removeAttribute(name) { delete this.attributes[name]; }
  querySelector(selector) {
    const view = selector.match(/data-view="([^"]+)"/)?.[1];
    if (!view) return null;
    return walk(this).find((node) => node.dataset?.view === view) ?? null;
  }
  querySelectorAll() { return []; }
}
const walk = (node) => (typeof node === "string" ? [] : [node, ...node.children.flatMap(walk)]);
const byClass = (node, name) => walk(node).filter((n) => n.className.split(/\s+/).includes(name));

const container = new Element("main");
const langSelect = new Element("select");
const entries = [{}];
const history = {
  get state() { return entries.at(-1); },
  replaceState(state) { entries[entries.length - 1] = state; },
  pushState(state) { entries.push(state); },
};
const pending = () => new Promise(() => {});    // the run's reads: the tabs, not their contents, are asserted
const runs = {
  A: { state: "completed", viewer_can_modify: false, artifacts: ["scores", "report", "sources"] },
  B: { state: "completed", viewer_can_modify: false, artifacts: ["report", "sources"] },
};
const opened = [];

const context = vm.createContext({
  localStorage: { getItem: () => "English", setItem() {} },
  document: { createElement: (tag) => new Element(tag), createTextNode: (text) => String(text),
              querySelectorAll: () => [], documentElement: {}, activeElement: null, title: "" },
  api: new Proxy({}, { get: () => pending }),
  history, langSelect, container,
  topic: {}, landingShotShown: false, activeRunId: null,
});
for (const name of ["i18n.js", "contents.js", "result.js"]) {
  vm.runInContext(read(name).replace(/^import .*;\r?\n/gm, "").replace(/^export /gm, ""), context, { filename: name });
}
vm.runInContext("globalThis.i18n = { setLanguage, language, t, apply };", context);

const app = read("app.js");
const slice = (start, end) => {
  const from = app.indexOf(start);
  assert(from >= 0, `app.js no longer has ${start}`);
  const to = app.indexOf(end, from);
  assert(to > from, `app.js: no end after ${start}`);
  return app.slice(from, to + end.length);
};
vm.runInContext(slice("function rememberTab(tab) {", "\n}\n"), context, { filename: "app.js#rememberTab" });
const handler = slice('langSelect.addEventListener("change", () => {', "\n});\n");
context.openRun = (runId, { push = true, tab } = {}) => {
  opened.push({ runId, push, tab });
  if (push) history.pushState({}, "");
  context.activeRunId = runId;
  context.render(container, runId, runs[runId], { tab, onTab: context.rememberTab });
};
// The rest of what the handler repaints is not this contract's.
for (const [, name] of handler.matchAll(/(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(/g)) {
  if (!["if", "for", "while", "switch", "function"].includes(name) && !(name in context)) context[name] = () => undefined;
}
vm.runInContext(handler, context, { filename: "app.js#language" });

const tabs = () => byClass(container, "tab");
const shown = () => {
  const selected = tabs().filter((tab) => tab.getAttribute("aria-selected") === "true").map((tab) => tab.dataset.view);
  const visible = byClass(container, "panel").filter((panel) => !panel.hidden).map((panel) => panel.dataset.view);
  return { selected, visible };
};
const expectOn = (view, why) => assert.deepEqual(shown(), { selected: [view], visible: [view] }, why);
const label = (view) => tabs().find((tab) => tab.dataset.view === view)?.textContent;
const click = (view) => tabs().find((tab) => tab.dataset.view === view).dispatch("click");
const switchTo = (language) => { langSelect.value = language; langSelect.dispatch("change"); };

// A run opened anew opens on its first tab.
context.openRun("A");
expectOn("score", "A finished run with a scorecard opens on it");

// On Sources in English, then Simplified Chinese: still Sources, its label in Chinese.
click("sources");
assert.equal(history.state.tab, "sources");
switchTo("Simplified Chinese");
expectOn("sources", "The change of language keeps Sources selected and shown");
assert.deepEqual(opened.at(-1), { runId: "A", push: false, tab: "sources" },
  "The redraw for the language asks for the tab the run was on");
assert.equal(label("sources"), "来源");
assert.equal(label("score"), context.t("tab_score"));

// Another non-default tab, the same way back to English.
click("report");
switchTo("English");
expectOn("report", "The change of language keeps Report selected and shown");
assert.equal(label("report"), "Report");
assert.equal(label("sources"), "Sources");

// Another run opens on its own first tab, not on the one the last run was left on.
click("sources");
context.openRun("B");
expectOn("report", "Run B has no scorecard and opens on its report");
switchTo("Simplified Chinese");
expectOn("report", "B's own first tab is what its redraw keeps");

// Back on A, opened anew: its own first tab again.
context.openRun("A");
expectOn("score", "A run opened anew is given no tab to restore");

// A tab the run no longer shows: the redraw opens on its first tab.
click("sources");
runs.A = { ...runs.A, artifacts: ["scores", "report"] };
switchTo("English");
expectOn("score", "A tab the run no longer has falls back to its first");

console.log("PASS result tab kept through a change of language");
