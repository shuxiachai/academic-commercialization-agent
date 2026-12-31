/* What app.js draws in three places the user's own look found wrong (2026-11-30).
 *
 * Runs app.js's own functions with run.js and i18n.js, the way
 * run_auxiliary_header_contract.mjs does: browser globals are stand-ins, the
 * boot is cut off so nothing is requested, and every function under test is
 * the shipped one. argv[2] names the scenario, argv[3] is its JSON input; the
 * result is printed as JSON for tests/test_owner_look_findings.py.
 */
import fs from "node:fs";
import vm from "node:vm";
import { createLimitTracker, fieldMaxLength } from "../../web/static/js/field_limit.js";
import * as formLink from "../../web/static/js/form_link.js";
import { markTopicLanguage } from "../../web/static/js/topic.js";

const storage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
const denyNetwork = () => { throw new Error("Unexpected network request in owner look contract"); };
globalThis.localStorage = storage;
globalThis.sessionStorage = storage;
globalThis.fetch = denyNetwork;
// i18n.setLanguage redraws the page's tagged elements; there are none here.
globalThis.document = { querySelectorAll: () => [], documentElement: {} };
const actualRunView = await import("../../web/static/js/run.js");
const actualI18n = await import("../../web/static/js/i18n.js");
const appSource = fs.readFileSync(new URL("../../web/static/js/app.js", import.meta.url), "utf8")
  .replace(/^import .*;\r?\n/gm, "")
  .replace(/ensureAccess\(\)\.then\([\s\S]*?\n\}\);\s*$/, "")
  + "\n" + fs.readFileSync(new URL("../../web/static/js/toast.js", import.meta.url), "utf8")
    .replace(/^export /gm, "");

class Element {
  constructor() {
    Object.assign(this, { value: "", textContent: "", title: "", className: "", hidden: false,
      scrollHeight: 0, disabled: false, dataset: {}, style: {}, children: [], listeners: {} });
  }
  addEventListener(event, listener) { this.listeners[event] = listener; }
  append(...children) { this.children.push(...children); }
  remove() {} focus() {} reset() {} setAttribute() {} removeAttribute() {}
  querySelectorAll() { return []; }
  set innerHTML(_value) { this.children = []; }
}

const elements = new Map();
const get = (selector) => {
  if (!elements.has(selector)) elements.set(selector, new Element());
  return elements.get(selector);
};
const context = vm.createContext({
  api: { pendingReceiptKeys: () => [], receiptStorageDegraded: () => false, discardBrowserKeys: () => true,
    getSessionToken: () => null, getAccessCode: () => null, getByok: () => null, getByokRuns: () => [] },
  runView: { ...actualRunView }, sidebar: {}, result: { createTitleToggleTracker: () => ({ bind: () => ({ refresh() {}, reset() {} }) }) }, needsScopeWarning: () => false, markTopicLanguage, createLimitTracker, fieldMaxLength, ...formLink,
  createPaidReceipts: () => ({ subscribe() {}, state: () => ({ active: false }), begin: () => () => {},
    acknowledge: () => false }),
  i18n: { t: actualI18n.t, language: actualI18n.language, apply() {}, pageTitle: actualI18n.pageTitle },
  document: { querySelector: get, querySelectorAll: () => [], createElement: () => new Element(),
    addEventListener() {}, hidden: false },
  window: { addEventListener() {}, matchMedia: () => ({ matches: false }) },
  history: { pushState() {} }, location: { pathname: "/", reload() {} },
  localStorage: storage, sessionStorage: storage, fetch: denyNetwork,
  setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {}, confirm: () => true,
});
vm.runInContext(appSource, context, { filename: "app.js" });
const run = (code) => vm.runInContext(code, context);

const scenario = process.argv[2];
const input = JSON.parse(process.argv[3] ?? "null");
const out = [];

if (scenario === "usage") {
  // A finished run's header, read by its owner: the fold's heading and the text inside it.
  for (const { language, body } of input) {
    actualI18n.setLanguage(language);
    run(`paintHeader(${JSON.stringify({ viewer_can_modify: true, ...body })})`);
    out.push({ text: get("#run-usage").textContent, title: get("#run-usage").title,
      label: get("#run-usage-label").textContent, folded: get("#run-usage-details").hidden });
  }
} else if (scenario === "gone") {
  // A reader who followed a shared link to a run that is no longer there,
  // then to one that is: the bar above the page, at each step.
  for (const language of input) {
    actualI18n.setLanguage(language);
    const note = get("#viewer-note");
    get("#run-gone").hidden = true;
    const seen = (step) => ({ step, bar: !get("#viewer-bar").hidden, note: note.textContent, key: note.dataset.i18n ?? null,
      gone: !get("#run-gone").hidden });
    run("enterViewer()");
    // As index.html has it before any script runs.
    note.dataset.i18n = "viewer_note";
    note.textContent = actualI18n.t("viewer_note");
    const steps = [seen("reading")];
    run("showGone()");
    steps.push(seen("gone"));
    run("activeRunId = null; openRun('20261120T131247Z-' + 'a'.repeat(32), { known: true, push: false })");
    steps.push(seen("another run"));
    out.push({ language, steps });
  }
} else if (scenario === "samples") {
  // The composer's link to the samples, for each way an account can stand.
  for (const { language, account, keysSaved, tabKeys, trialLeft, admin, funded } of input) {
    actualI18n.setLanguage(language);
    context.api.getByok = () => (tabKeys ? { llm_api_key: "k" } : null);
    run(`accountMode = ${JSON.stringify(account)}; accountKeysSaved = ${JSON.stringify(keysSaved)};
         accountTrialLeft = ${JSON.stringify(trialLeft ?? 0)}; accountVerified = true; accountAdmin = ${JSON.stringify(Boolean(admin))};
         authConfig = { admin_funded: ${JSON.stringify(Boolean(funded))} }; paintTrialNote();`);
    const link = get("#compose-samples");
    out.push({ text: link.textContent, key: link.dataset.i18n ?? null, keysNeeded: !get("#keys-needed").hidden });
  }
} else {
  throw new Error(`unknown scenario ${scenario}`);
}
console.log(JSON.stringify(out));
// openRun leaves its first read pending on the stand-in api; nothing else is awaited.
process.exit(0);
