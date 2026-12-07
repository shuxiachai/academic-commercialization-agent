import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [dir, scenario] = process.argv.slice(2);
assert(dir && scenario, "usage: report_contents_contract.mjs DIR SCENARIO");

class Element {
  constructor(tag) {
    Object.assign(this, {
      tag, className: "", id: "", href: "", open: false, attributes: {}, children: [], _text: "",
    });
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map((child) => child.textContent).join(""); }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  querySelectorAll(selector) {
    assert.equal(selector, "h2");
    return this.children.filter((child) => child.tag === "h2");
  }
}

globalThis.document = { createElement: (tag) => new Element(tag) };

class Observer {
  static instances = [];
  constructor(callback, options) {
    Object.assign(this, { callback, options, targets: [], disconnected: false });
    Observer.instances.push(this);
  }
  observe(target) { this.targets.push(target); }
  disconnect() { this.disconnected = true; }
  fire(entries) { this.callback(entries); }
}
globalThis.IntersectionObserver = Observer;

const { contentsFor, watchHeadings } = await import(
  `${pathToFileURL(path.join(dir, "contents.js")).href}?scenario=${encodeURIComponent(scenario)}`
);
const heading = (text) => { const node = new Element("h2"); node.textContent = text; return node; };
const article = (...headings) => { const node = new Element("article"); node.append(...headings); return node; };
const build = (headings, options = {}) => contentsFor(article(...headings), {
  label: "Report contents", open: false, className: "report-toc", ...options,
});

if (scenario === "prefix") {
  const toc = build([heading("One"), heading("Two")], { idPrefix: "run7-report-section-" });
  assert.deepEqual(toc.headings.map((node) => node.id), ["run7-report-section-1", "run7-report-section-2"]);
  assert.deepEqual(toc.links.map((link) => link.href), ["#run7-report-section-1", "#run7-report-section-2"]);
  assert.equal(toc.nav.tag, "nav");
  assert.equal(toc.nav.className, "report-toc");
  assert.equal(toc.nav.attributes["aria-label"], "Report contents");
  assert.equal(toc.details.children[0].textContent, "Report contents");
} else if (scenario === "no_headings") {
  assert.equal(build([]), null);
} else if (scenario === "chinese") {
  const toc = build([heading("执行摘要"), heading("证据局限")]);
  assert.deepEqual(toc.headings.map((node) => node.id), ["section-1", "section-2"]);
  assert.deepEqual(toc.links.map((link) => link.textContent), ["执行摘要", "证据局限"]);
} else if (scenario === "open") {
  assert.equal(build([heading("Open")], { open: true }).details.open, true);
  assert.equal(build([heading("Folded")], { open: false }).details.open, false);
} else if (scenario === "root") {
  const toc = build([heading("One")]);
  const root = new Element("main");
  const observer = watchHeadings(toc.headings, toc.links, { root });
  assert.equal(observer.options.root, root);
  assert.equal(observer.options.rootMargin, "1000000px 0px -70% 0px");
  assert.deepEqual(observer.targets, toc.headings);
} else if (scenario === "marking") {
  // The band reaches far above the scrolling area and ends 30% of the way
  // down it, so "inside" means "above that line": the mark is on the last
  // heading above it, and on none while the first heading is below it.
  const toc = build([heading("One"), heading("Two"), heading("Three")]);
  const observer = watchHeadings(toc.headings, toc.links);
  const bounds = { top: -1000000 };
  const marked = () => toc.links.map((link) => link.attributes["aria-current"] ?? null);
  observer.fire([{ target: toc.headings[0], isIntersecting: true, rootBounds: bounds }]);
  assert.deepEqual(marked(), ["location", null, null]);
  observer.fire([{ target: toc.headings[1], isIntersecting: true, rootBounds: bounds }]);
  assert.deepEqual(marked(), [null, "location", null], "Heading one is still inside; the last one above the line wins");
  observer.fire([{ target: toc.headings[1], isIntersecting: false,
    boundingClientRect: { top: 400 }, rootBounds: bounds }]);
  assert.deepEqual(marked(), ["location", null, null], "Scrolled back up below heading two");
  observer.fire([{ target: toc.headings[0], isIntersecting: false,
    boundingClientRect: { top: 300 }, rootBounds: bounds }]);
  assert.deepEqual(marked(), [null, null, null], "Back above the first heading, nothing is marked");
} else if (scenario === "jump") {
  // Tab to a link further down moves the page in one step. With the band
  // reaching far above the scrolling area, the heading carried past the line
  // is reported as inside: the third link is marked although the second
  // heading was never reported inside.
  const toc = build([heading("One"), heading("Two"), heading("Three")]);
  const observer = watchHeadings(toc.headings, toc.links);
  const [top, , bottom] = observer.options.rootMargin.split(" ");
  assert.ok(parseFloat(top) >= 100000 && top.endsWith("px"), `The band reaches far above (${top})`);
  assert.equal(bottom, "-70%", "and ends 30% of the way down");
  const bounds = { top: -1000000 };
  const marked = () => toc.links.map((link) => link.attributes["aria-current"] ?? null);
  observer.fire([{ target: toc.headings[0], isIntersecting: true, rootBounds: bounds }]);
  observer.fire([{ target: toc.headings[2], isIntersecting: true, rootBounds: bounds }]);
  assert.deepEqual(marked(), [null, null, "location"]);
} else if (scenario === "no_observer") {
  delete globalThis.IntersectionObserver;
  const toc = build([heading("One")]);
  assert.equal(watchHeadings(toc.headings, toc.links), null);
} else {
  assert.fail(`unknown scenario: ${scenario}`);
}

console.log(`PASS ${scenario}`);
