/* Observe the shipped renderer; never infer a "pass" fact from the fixture.
 * This minimal DOM records text/HTML sinks and mutable fixture-supplied height
 * readings so observer lifecycles can be re-fired. Real layout, keyboard and
 * HTML parsing are covered by the loopback Chromium smoke, not simulated here. */
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const input = JSON.parse(fs.readFileSync(0, "utf8"));
let focused = null;
const clippedTitles = new Set(input.clipped_titles ?? []);
class Element {
  constructor(tag) {
    Object.assign(this, { tag, children: [], dataset: {}, style: {}, attributes: {},
      className: "", hidden: false, value: "", disabled: false, listeners: new Map(),
      _text: "", _html: "" });
    this.classList = {
      add: (...names) => { this.className = [this.className, ...names].filter(Boolean).join(" "); },
      remove: (...names) => { this.className = this.className.split(/\s+/).filter(n => !names.includes(n)).join(" "); },
    };
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this._text = this._html = ""; this.children = nodes; }
  set textContent(value) { this.replaceChildren(); this._text = String(value); }
  get textContent() { return this._text + this.children.map(n => n.textContent).join(""); }
  set innerHTML(value) { this.replaceChildren(); this._html = value; }
  get innerHTML() { return this._html; }
  focus() { focused = this; }
  addEventListener(type, callback) { this.listeners.set(type, callback); }
  dispatch(type) {
    if (type === "click" && this.disabled) return;
    assert(this.listeners.has(type), `Missing ${type} listener on ${this.className}`);
    this.listeners.get(type)({ target: this, preventDefault() {} });
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  get clientHeight() { return clippedTitles.has(this.textContent) ? 60 : 120; }
  get scrollHeight() { return clippedTitles.has(this.textContent) ? 120 : 60; }
  querySelector(selector) {
    const view = selector.match(/data-view="([^"]+)"/)?.[1];
    assert(view, `Unsupported harness selector: ${selector}`);
    return walk(this).find(node => node.dataset.view === view) ?? null;
  }
}
const walk = node => [node, ...node.children.flatMap(walk)];
const byClass = (root, name) => walk(root).filter(n => n.className.split(/\s+/).includes(name));
const find = (root, name) => byClass(root, name)[0];
const texts = (root, name) => byClass(root, name).map(n => n.textContent);
const calls = [];
const storageWrites = [];
const logs = [];
const exported = [];
let resolveOld;
const resizeObservers = [];
class ResizeObserver {
  constructor(callback) { this.callback = callback; this.nodes = new Set(); resizeObservers.push(this); }
  observe(node) { this.nodes.add(node); this.callback([{ target: node }]); }
  disconnect() { this.nodes.clear(); }
  refire() { this.callback([...this.nodes].map(target => ({ target }))); }
}
function failRead(artifact) {
  if (input.read_failure?.artifact !== artifact) return;
  const { message, status, code } = input.read_failure;
  throw Object.assign(new Error(message), { status, code });
}
const context = vm.createContext({
  URL, // Positive HTTPS control must exercise the same URL API as the browser.
  localStorage: {
    getItem: () => input.language ?? "English",
    setItem: (...args) => storageWrites.push(args),
    removeItem: (...args) => storageWrites.push(args),
  },
  console: { log: (...args) => logs.push(args), warn: (...args) => logs.push(args), error: (...args) => logs.push(args) },
  document: { get activeElement() { return focused; }, createElement: tag => new Element(tag),
    createTextNode: text => {
      const node = new Element("#text"); node.textContent = text; return node;
    } },
  ResizeObserver: input.resize_observer === false ? undefined : ResizeObserver,
  container: new Element("main"),
  exportSources: (sources) => { exported.push(sources); const group = new Element("div"); group.className = "source-export"; return group; },
  api: {
    getArtifact: async (runId, artifact) => {
      calls.push({ runId, artifact });
      failRead(artifact);
      assert.equal(artifact, "sources");
      if (input.stale && runId === "old") return new Promise(resolve => { resolveOld = resolve; });
      if (input.failure) throw Object.assign(new Error(input.failure.message), { status: input.failure.status });
      return input.payload;
    },
    getReport: async runId => {
      calls.push({ runId, artifact: "report" });
      failRead("report");
      return input.report ?? "HEALTHY_REPORT_SENTINEL";
    },
  },
});

// Mutate only the copy loaded into this VM. Each replacement must hit exactly
// once so a drifted mutation cannot quietly turn into an unmutated green run.
const mutations = {
  omit_excerpt: ['excerpt.append(el("div", "source__text", saved.text));', ""],
  truncate_text: ['excerpt.append(el("div", "source__text", saved.text));',
    'excerpt.append(el("div", "source__text", saved.text.slice(0, 24)));'],
  id_prefix: ["row.searchId === id", "row.searchId?.startsWith(id)"],
};
for (const name of ["i18n.js", "result.js"]) {
  let source = fs.readFileSync(`${input.root}/web/static/js/${name}`, "utf8")
    .replace(/^import .*;\r?\n/gm, "").replace(/export /g, "");
  if (name === "result.js" && input.mutation) {
    const [before, after] = mutations[input.mutation] ?? [];
    assert(before, "Unknown mutation");
    assert.equal(source.split(before).length - 1, 1, "Mutation anchor drifted");
    source = source.replace(before, after);
  }
  vm.runInContext(source, context, { filename: name });
}
async function flush() {
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
}
async function render(runId) {
  context.runId = runId;
  context.progress = { ...input.progress, artifacts: input.artifacts ?? ["report", "sources"] };
  vm.runInContext(input.observe_export ? "render(container, runId, progress, { exportSources })" : "render(container, runId, progress)", context);
  await flush();
}
async function tab(name) {
  const node = byClass(context.container, "tab").find(n => n.dataset.view === name);
  assert(node, `Missing tab: ${name}`);
  node.dispatch("click");
  await flush();
}
function snapshot() {
  const root = context.container;
  const sourcePanel = byClass(root, "panel").find(n => n.dataset.view === "sources") ?? root;
  const control = name => {
    const node = find(root, name);
    return node ? { disabled: node.disabled, text: node.textContent, value: node.value,
      focused: focused === node, attributes: node.attributes } : null;
  };
  return {
    rows: byClass(sourcePanel, "source").map(row => {
      const details = find(row, "source__excerpt");
      const link = find(row, "source__link");
      const titleControl = input.observe_title_controls === true ? (() => {
        const titleToggle = find(row, "source__title-toggle");
        return {
          title_id: link?.id ?? null,
          title_class: link?.className ?? null,
          title_toggle: titleToggle ? { hidden: titleToggle.hidden, text: titleToggle.textContent,
            type: titleToggle.type, aria_expanded: titleToggle.getAttribute("aria-expanded"),
            aria_controls: titleToggle.getAttribute("aria-controls") } : null,
        };
      })() : {};
      return {
        id: find(row, "source__id")?.textContent ?? null,
        title: link?.textContent ?? null,
        link: link ? { tag: link.tag, href: link.href ?? null, rel: link.rel ?? null, target: link.target ?? null } : null,
        ...titleControl,
        excerpt_tag: details?.tag ?? null,
        summary_tag: details?.children[0]?.tag ?? null,
        ...(input.summary_text ? { summary_text: details?.children[0]?.textContent ?? null } : {}),
        excerpts: texts(row, "source__text"),
        excerpt_children: byClass(row, "source__text").map(n => n.children.length),
        excerpt_state: texts(row, "source__excerpt-state"),
        summary_source: texts(row, "source__summary-source"),
        faults: texts(row, "source__fault"),
        meta: texts(row, "source__meta"),
      };
    }),
    status: texts(root, "sources__status"),
    warnings: texts(root, "sources__warning"),
    errors: texts(root, "sources__error"),
    notes: texts(sourcePanel, "empty-note"),
    missing: texts(root, "sources__missing"),
    disclosure: texts(root, "sources__disclosure"),
    source_html_writes: walk(sourcePanel).filter(n => n._html).map(n => n._html),
    forbidden_tags: walk(sourcePanel).filter(n => ["img", "script", "iframe", "svg"].includes(n.tag)).map(n => n.tag),
    // The report article's markup. The panel may also hold a score line, and
    // this fake DOM keeps innerHTML only on the node it was assigned to.
    report_html: (() => {
      const panel = byClass(root, "panel").find(n => n.dataset.view === "report");
      const prose = panel && find(panel, "prose");
      return prose ? `<article class="prose">${prose.innerHTML ?? ""}</article>` : panel?.innerHTML ?? null;
    })(),
    active_tab: byClass(root, "tab").find(n => n.dataset.active === "true")?.dataset.view ?? null,
    search: control("sources__search"), clear: control("sources__clear"),
    prev: control("sources__prev"), next: control("sources__next"),
    // Opt-in, like the title controls: the frozen comparison pins this output.
    ...(input.observe_pager === true ? (() => {
      const pager = find(root, "sources__pager");
      return { pager: pager ? { hidden: pager.hidden } : null };
    })() : {}),
    ...(input.read_failure ? {
      panels: Object.fromEntries(byClass(root, "panel").map(panel => [panel.dataset.view, {
        text: panel.textContent,
        html: walk(panel).filter(node => node._html).map(node => node._html),
        notes: texts(panel, "empty-note"),
        retry: texts(panel, "report__retry"),
        focused: focused === panel,
      }])),
    } : {}),
    requests: calls.slice(),
  };
}

const states = [];
await render(input.stale ? "old" : "fixture");
if ((input.artifacts ?? ["report", "sources"]).includes("sources")) await tab("sources");
states.push(snapshot());
if (input.stale) {
  assert.equal(typeof resolveOld, "function", "Old read was not held");
  await render("new");
  await tab("sources");
  states.push(snapshot());
  resolveOld(input.stale.payload);
  await flush();
  states.push(snapshot());
}
for (const action of input.actions ?? []) {
  if (Object.hasOwn(action, "search")) {
    const search = find(context.container, "sources__search");
    assert(search, "Missing search input");
    search.value = action.search;
    search.dispatch("input");
  } else if (action.tab) {
    await tab(action.tab);
  } else if (action.retry) {
    const panel = byClass(context.container, "panel").find(node => node.dataset.view === action.retry);
    assert(panel, "Missing retry panel");
    const button = find(panel, "report__retry");
    assert(button, "Missing retry button");
    button.dispatch("click");
  } else if (action.details) {
    const section = byClass(context.container, "check").find(node => node.dataset.check === action.details);
    assert(section, "Missing check section");
    const fold = find(section, "check__details");
    if (fold.open) { fold.open = false; await fold.ontoggle(); }
    fold.open = true;
    await fold.ontoggle();
  } else if (action.toggle_title) {
    const row = byClass(context.container, "source").find(
      candidate => find(candidate, "source__id")?.textContent === action.toggle_title,
    );
    assert(row, `Missing source row: ${action.toggle_title}`);
    find(row, "source__title-toggle").dispatch("click");
  } else if (action.focus_title || action.blur_title) {
    const sourceId = action.focus_title ?? action.blur_title;
    const row = byClass(context.container, "source").find(
      candidate => find(candidate, "source__id")?.textContent === sourceId,
    );
    assert(row, `Missing source row: ${sourceId}`);
    const button = find(row, "source__title-toggle");
    if (action.focus_title) button.focus();
    else {
      if (focused === button) focused = null;
      button.dispatch("blur");
    }
  } else if (action.resize_title) {
    const row = byClass(context.container, "source").find(
      candidate => find(candidate, "source__id")?.textContent === action.resize_title,
    );
    assert(row, `Missing source row: ${action.resize_title}`);
    const title = find(row, "source__link").textContent;
    if (action.clipped) clippedTitles.add(title); else clippedTitles.delete(title);
    for (const observer of resizeObservers) observer.refire();
  } else {
    assert(["clear", "next", "prev"].includes(action.click), "Unknown action");
    const button = find(context.container, `sources__${action.click}`);
    assert(button, "Missing control");
    button.dispatch("click");
  }
  await flush();
  states.push(snapshot());
}
console.log(JSON.stringify({ states, requests: calls, storage_writes: storageWrites, logs,
  ...(input.observe_export ? { exported, export_groups: byClass(context.container, "source-export").length } : {}) }));
