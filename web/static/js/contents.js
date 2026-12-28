/* Contents shared by the sample reader and saved run reports. This module has
 * no imports so small served-module harnesses can exercise the DOM contract
 * without pulling either page's application graph into the test. */

const contentsElement = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

/** A contents list linking every section heading of the rendered article.
 * The ids come from a counter, not the heading text, so Chinese reports get
 * working links too. Built from the article it is shown with, so another
 * report or a language switch cannot keep stale entries. */
export function contentsFor(article, { label, open, idPrefix = "section-", className } = {}) {
  const headings = [...article.querySelectorAll("h2")];
  if (!headings.length) return null;
  const list = contentsElement("ol");
  const links = [];
  headings.forEach((heading, index) => {
    heading.id = `${idPrefix}${index + 1}`;
    const link = contentsElement("a", null, heading.textContent);
    link.href = `#${heading.id}`;
    links.push(link);
    const item = contentsElement("li");
    item.append(link);
    list.append(item);
  });
  const details = contentsElement("details");
  details.open = open;
  details.append(contentsElement("summary", null, label), list);
  const nav = contentsElement("nav", className);
  nav.setAttribute("aria-label", label);
  nav.append(details);
  return { nav, details, headings, links };
}

/** Mark the contents link of the section being read, so a reader in a long
 * report can tell where they are: the last heading, in the report's order,
 * above a line 30% of the way down the scrolling area, and none while the
 * first heading is still below it. The observer's band reaches far above the
 * scrolling area and ends at that line, so a heading is inside it for as long
 * as it is above the line, and any scroll that carries it across the line
 * reports it — a jump as well as gradual scrolling. (A band near the top
 * missed a heading carried past it in one step, by Tab to a link further
 * down or a restored reading position, and the mark stayed behind.) A heading
 * that leaves the band upwards, beyond its top edge, still counts as passed;
 * one that leaves downwards (the reader scrolled back up past it) does not.
 * Marking sets an attribute only — it never scrolls the page or moves focus —
 * and the link's look comes from the page's stylesheet, since the production
 * Content-Security-Policy is style-src 'self' and forbids style attributes.
 * Where IntersectionObserver does not exist, there is no marking and nothing
 * else changes. The caller owns the returned observer and disconnects it
 * before the report and links it watches are replaced. */
export function watchHeadings(headings, links, { root = null } = {}) {
  if (typeof IntersectionObserver === "undefined") return null;
  const onScreen = new Set();
  const passed = new Set();
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        onScreen.add(entry.target);
        passed.delete(entry.target);
      } else if (entry.boundingClientRect && entry.rootBounds
        && entry.boundingClientRect.top < entry.rootBounds.top) {
        // Left the band upwards: the reader has passed this section, and the
        // mark stays on it until the next heading reaches the band.
        onScreen.delete(entry.target);
        passed.add(entry.target);
      } else {
        // Left downwards, or the direction is unknown: not passed.
        onScreen.delete(entry.target);
        passed.delete(entry.target);
      }
    }
    let current = null;
    for (const heading of headings) if (onScreen.has(heading) || passed.has(heading)) current = heading;
    links.forEach((link, index) => {
      if (headings[index] === current) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    });
  }, { root, rootMargin: "1000000px 0px -70% 0px" });
  headings.forEach((heading) => observer.observe(heading));
  return observer;
}

/* ── The passage being read ────────────────────────────────────────────
 * A change of the interface language draws a report again. Its own text is the
 * same, but the notices, the labels and the brief above it have other lengths,
 * so a scroll position in pixels comes back some lines off (#1456). What is
 * kept is the passage at the top of the window and how far from the top it
 * stood. */
const PASSAGES = "p, li, tr, h1, h2, h3, h4, h5, h6, summary";
// The parts that have the same passages in either language, the inner one first.
const PARTS = ["prose", "brief", "scorecard", "panel"];

const isDrawn = (node) => node.getBoundingClientRect().height > 0;
// Not a contents list: beside the report it stays in the window as the reader goes on.
const passagesOf = (part) => [...part.querySelectorAll(PASSAGES)].filter((node) => !node.closest("nav"));

/** The first passage in the window between `top` and `bottom`, or null when
 * nothing there can be found again. */
export function passageAt(root, top, bottom) {
  for (const node of root.querySelectorAll(PASSAGES)) {
    const box = node.getBoundingClientRect();
    if (!(box.height > 0) || box.bottom <= top + 1 || box.top >= bottom || node.closest("nav")) continue;
    const name = PARTS.find((part) => node.closest(`.${part}`));
    if (!name) continue;
    const passages = passagesOf(node.closest(`.${name}`));
    return { name, index: passages.indexOf(node), count: passages.length, text: node.textContent, offset: box.top - top };
  }
  return null;
}

/** The same passage in what is drawn now, or null while it is not there. */
export function findPassage(root, { name, index, count, text }) {
  const part = [...root.querySelectorAll(`.${name}`)].find(isDrawn);
  if (!part) return null;
  const passages = passagesOf(part);
  const node = passages[index];
  // The words are the interface's in some parts, so the number of passages speaks for it too.
  return node && isDrawn(node) && (passages.length === count || node.textContent === text) ? node : null;
}
