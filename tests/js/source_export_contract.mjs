/* The export module as shipped, on a small DOM. Prints what each format wrote
 * for the given sources, and what a press on each button saves. */
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const { root, sources, dates = [] } = JSON.parse(fs.readFileSync(0, "utf8"));
const js = path.join(root, "web/static/js");
const { sourceExport, toBibtex, toRis } = await import(pathToFileURL(path.join(js, "source_export.js")).href);

const saved = [];
const blobs = [];
class Element {
  constructor(tag) { Object.assign(this, { tag, children: [], attributes: {}, listeners: {} }); }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(type, callback) { this.listeners[type] = callback; }
  remove() {}
  click() { saved.push({ name: this.download, blob: blobs[Number(this.href)] }); }
}
globalThis.document = { createElement: (tag) => new Element(tag), body: new Element("body") };
URL.createObjectURL = (blob) => String(blobs.push(blob) - 1);
URL.revokeObjectURL = () => {};
globalThis.setTimeout = () => 0;

const group = sourceExport(sources, "a-report", "Export sources");
const buttons = (group?.children ?? []).filter((node) => node.tag === "button");
buttons.forEach((button) => button.listeners.click());

const source = fs.readFileSync(path.join(js, "result.js"), "utf8");
const from = source.indexOf("const PATENT_PAGE_READ"), to = source.indexOf("\n}\n", from) + 3;
const { exportedDate } = await import(`data:text/javascript,${encodeURIComponent(source.slice(from, to))}`);

console.log(JSON.stringify({
  bibtex: toBibtex(sources), ris: toRis(sources),
  group: group && { role: group.attributes.role, label: group.attributes["aria-label"] },
  buttons: buttons.map((button) => [button.type, button.textContent]),
  saved: await Promise.all(saved.map(async ({ name, blob }) => [name, blob.type, await blob.text()])),
  dates: dates.map((args) => exportedDate(...args)),
}));
