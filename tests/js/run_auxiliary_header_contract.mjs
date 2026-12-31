/* Execute the shipped run header against three real API response bodies.
 *
 * The VM supplies only browser globals.  It deliberately suppresses app.js's
 * boot sequence so the contract cannot issue a network request; paintHeader
 * and every run.js formatter remain the production functions. */
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { createLimitTracker, fieldMaxLength } from "../../web/static/js/field_limit.js";
import * as formLink from "../../web/static/js/form_link.js";
import { markTopicLanguage } from "../../web/static/js/topic.js";

const storage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
const denyNetwork = () => { throw new Error("Unexpected network request in header contract"); };
globalThis.localStorage = storage;
globalThis.sessionStorage = storage;
globalThis.fetch = denyNetwork;
const actualRunView = await import("../../web/static/js/run.js");
const actualI18n = await import("../../web/static/js/i18n.js");
const appSource = fs.readFileSync(new URL("../../web/static/js/app.js", import.meta.url), "utf8")
  .replace(/^import .*;\r?\n/gm, "")
  // Boot owns routing/polling and is outside this single-header contract.
  // Do not replace paintHeader or any formatter under test.
  .replace(/ensureAccess\(\)\.then\([\s\S]*?\n\}\);\s*$/, "")
  + "\n" + fs.readFileSync(new URL("../../web/static/js/toast.js", import.meta.url), "utf8")
    .replace(/^export /gm, "");

class Element {
  constructor() {
    Object.assign(this, { value: "", textContent: "", title: "", className: "", hidden: false,
      scrollHeight: 0,
      disabled: false, dataset: {}, style: {}, children: [], listeners: {} });
  }
  addEventListener(event, listener) { this.listeners[event] = listener; }
  append(...children) { this.children.push(...children); }
  remove() {} focus() {} reset() {} setAttribute() {} removeAttribute() {}
  querySelectorAll() { return []; }
  set innerHTML(_value) { this.children = []; }
}

const elements = new Map();
const get = selector => {
  if (!elements.has(selector)) elements.set(selector, new Element());
  return elements.get(selector);
};
const context = vm.createContext({
  api: { pendingReceiptKeys: () => [], receiptStorageDegraded: () => false, discardBrowserKeys: () => true,
    // Read by the boot before its access check (app.js startBootReads): nothing stored.
    getSessionToken: () => null, getAccessCode: () => null, getByok: () => null },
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

const [known, missing, unreadable] = process.argv.slice(2, 5).map(JSON.parse);
const fault = process.argv[5] ?? "none";
assert.ok(["none", "drop_auxiliary"].includes(fault), "unsupported harness fault");
assert.equal(known.usage_accounting?.state, "unavailable", "first body must retain Crew unavailability");
assert.equal(known.auxiliary_usage?.pdf_reference?.relation, "reference_only", "first body must be the saved PDF reference");
assert.equal(missing.auxiliary_usage?.record_state, "not_recorded", "second body must be the missing sidecar projection");
assert.equal(unreadable.auxiliary_usage?.record_state, "unreadable", "third body must be the corrupt sidecar projection");
assert.equal(known.usage.total_tokens, 999);
assert.equal(known.usage.cost_usd, 0.1234);
assert.equal(known.auxiliary_usage.observed_tokens, 12);
assert.ok(known.auxiliary_usage.observed_cost_usd > 0);
assert.equal(known.auxiliary_usage.pdf_reference.observation.observed_tokens, 12);
assert.ok(known.auxiliary_usage.pdf_reference.observation.observed_cost_usd > 0);

const paint = body => vm.runInContext(`paintHeader(${JSON.stringify(body)})`, context);
const usage = get("#run-usage");
// The helper sum as the header says it: four places, or "under $0.0001".
const helperCost = known.auxiliary_usage.observed_cost_usd < 0.00005
  ? "0.0001" : known.auxiliary_usage.observed_cost_usd.toFixed(4);
// Since 2026-11-30 the fold says the steps' usage and the helper calls' in
// two sentences (tests/test_owner_look_findings.py); the rules are the same.
const assertKnownHeader = () => {
  assert.match(usage.textContent, /Helper calls for search planning/, "run header lost auxiliary observation");
  assert.match(usage.textContent, /steps could not be read \(which does not mean none\)/);
  assert.match(usage.title, /does not mean zero/);
  for (const text of [usage.textContent, usage.title]) {
    assert.match(text, /Helper calls for search planning, translation or reading a PDF made 1 more request/);
    assert.match(text, /counted when it was read, not again here/);
    assert.match(text, /not a full bill/);
    assert.doesNotMatch(text, /Crew|left no usage record|usage record of helper calls/);
    // New helper usage is positive. The positive historical PDF observation
    // and the numeric-but-unavailable Crew snapshot must not be added to it.
    assert.deepEqual([...text.matchAll(/using (\d+) tokens/g)].map(match => match[1]), ["12"]);
    assert.deepEqual([...text.matchAll(/\$([0-9.]+)/g)].map(match => match[1]), [helperCost]);
  }
};
const assertUnavailableAuxiliary = label => {
  assert.strictEqual(get("#run-usage"), usage, "updates must reuse the same DOM node");
  for (const text of [usage.textContent, usage.title]) {
    assert.match(text, label);
    assert.match(text, /does not mean none/);
    assert.doesNotMatch(text, /using 12 tokens|\$|counted when it was read/);
  }
};

// This CLI mutation leaves the real paintHeader and its other formatters
// unchanged. Its caller requires the exact lost-observation AssertionError.
if (fault === "drop_auxiliary") context.runView.auxiliarySentence = () => "";

paint(known); // Actual status response, with both a new charge and a PDF reference.
assertKnownHeader();
// The model name rides inside usage.agents and the revision on the status
// body itself; both must reach the header from the actual HTTP response, not
// only from a formatter fed by hand. The run page is where a reader learns
// which model produced a report on a deployment that rotates models.
assert.equal(known.usage.agents[0].model, "qwen3.7-max-preview", "fixture must name a model");
assert.match(known.pipeline_revision ?? "", /\S/, "status body must carry the revision");
const identity = get("#run-identity");
assert.match(identity.textContent, /qwen3\.7-max-preview/, "run header lost the model name");
assert.match(identity.textContent, new RegExp(known.pipeline_revision.slice(0, 11).replace(/[.]/g, "\\.")),
  "run header lost the pipeline revision");
assert.match(identity.title, /neither name is a quality measurement/);

paint(missing); // Actual progress response after removing the sidecar.
assertUnavailableAuxiliary(/left no usage record/);

// Repaint the same known HTTP body so corrupt storage must clear stale costs
// and its tooltip independently of the preceding missing-sidecar transition.
paint(known);
assertKnownHeader();
paint(unreadable);
assertUnavailableAuxiliary(/usage record of helper calls .* could not be read/);

// Runs started with and without a preview's search plan (#908) and a running
// ledger with 0 recorded calls (#909): only a known "yes" says the planning
// happened before the run; "no" and unknown read as before; while running with
// 0 calls it says "so far" rather than "0 more", keeping PDF/write-failure notes.
const plans = process.argv[6] && JSON.parse(process.argv[6]);
if (plans) {
  assert.deepEqual(Object.fromEntries(Object.entries(plans).map(([name, body]) => [name, body.started_with_search_plan])),
    { with_running: true, with: true, without: false, unknown: null });
  globalThis.document ??= { querySelectorAll: () => [], documentElement: {} };
  const runningWithoutPlan = { ...plans.with_running, started_with_search_plan: false };
  const runningWriteFailedWithPdf = {
    ...runningWithoutPlan,
    auxiliary_usage: {
      ...plans.with_running.auxiliary_usage,
      coverage: "partial",
      record_state: "write_failed",
      pdf_reference: known.auxiliary_usage.pdf_reference,
    },
  };
  for (const [language, soFar, soFarRun, noZeroMore, noLowerBound, writeFailed, pdfNote, during, none, plan] of [
    ["English", /No helper calls for search planning.*so far/,
      "No helper calls during the run for search planning, translation or reading a PDF so far",
      /0 more/i, /lower bound/i,
      "saving this record failed", "counted when it was read, not again here",
      "There were no helper calls during the run",
      "There were no helper calls for search planning",
      "The search terms (and any translation of the topic) came from the search preview before the run started: "
        + "one request on the same key, not counted here."],
    ["Simplified Chinese", /至今尚无规划搜索/,
      "本次运行期间至今尚无规划搜索、翻译或读取 PDF 的辅助调用",
      /0\s*次/, /下限/,
      "保存失败", "不重复计算",
      "本次运行期间没有", "本次没有规划搜索",
      "检索词（以及课题的翻译，如有）来自开始前的搜索预览：用同一个 API Key 发出的一次请求，未计入这里。"],
  ]) {
    actualI18n.setLanguage(language);
    paint(plans.with_running); // Polled while running: its ledger is not finished yet.
    for (const text of [usage.textContent, usage.title]) {
      assert.ok(text.includes(soFarRun), text);
      assert.doesNotMatch(text, noZeroMore);
      assert.doesNotMatch(text, noLowerBound);
      assert.ok(text.trimEnd().endsWith(plan), text);
    }
    paint(runningWithoutPlan);
    for (const text of [usage.textContent, usage.title]) {
      assert.match(text, soFar);
      assert.ok(!text.includes(soFarRun), text);
      assert.doesNotMatch(text, noZeroMore);
      assert.doesNotMatch(text, noLowerBound);
      assert.ok(!text.includes(plan) && !text.includes(none), text);
    }
    paint(runningWriteFailedWithPdf);
    for (const text of [usage.textContent, usage.title]) {
      assert.match(text, soFar);
      assert.doesNotMatch(text, noZeroMore);
      assert.doesNotMatch(text, noLowerBound);
      assert.ok(text.includes(writeFailed) && text.includes(pdfNote), text);
    }
    paint(plans.with);
    for (const text of [usage.textContent, usage.title]) {
      assert.ok(text.includes(during) && text.trimEnd().endsWith(plan), text);
    }
    for (const body of [plans.without, plans.unknown]) {
      paint(body);
      for (const text of [usage.textContent, usage.title]) {
        assert.ok(text.includes(none) && !text.includes(plan) && !text.includes(during), text);
      }
    }
  }
  actualI18n.setLanguage("English");
}

console.log("PASS run_auxiliary_header");
