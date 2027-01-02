"""What a reader can open from the result page without leaving it.

Citations open a card built from the report's own reference list; each score
shows why; the scope line is a sentence, not a code. Run through Node against
the shipped result.js, like the other web tests.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

_REPO = Path(__file__).resolve().parent.parent
_RESULT_JS = _REPO / "web" / "static" / "js" / "result.js"
_I18N_JS = _REPO / "web" / "static" / "js" / "i18n.js"

_HARNESS = r"""
import fs from "node:fs";
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
class Node {
  constructor(tag) { Object.assign(this, { tagName: tag.toUpperCase(), children: [], dataset: {}, attributes: {},
    style: {}, className: "", textContent: "", open: false, title: "", type: "",
    scrollLeft: 0, scrollWidth: 0, clientWidth: 0,
    classList: { add() {}, remove() {} } }); }
  append(...items) { for (const item of items) this.children.push(typeof item === "string" ? { text: item } : item); }
  setAttribute(name, value) { this.attributes[name] = value; }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  addEventListener(type, heard) { (this.listeners ??= {})[type] = heard; }
  get childNodes() { return this.children; }
  set innerHTML(value) { if (value === "") this.children = []; }
  remove() {}
  replaceWith() {}
  querySelector(selector) {
    const viewMatch = selector.match(/\[data-view="([^"]+)"\]/);
    if (viewMatch) return flat(this).find(n => n.dataset?.view === viewMatch[1]) ?? null;
    return null;
  }
  querySelectorAll() { return []; }
}
const printing = { listeners: {}, notes: [] };
globalThis.window = { addEventListener: (type, heard) => { (printing.listeners[type] ??= []).push(heard); } };
globalThis.document = { createElement: (tag) => new Node(tag), createTextNode: (text) => ({ text }),
  querySelectorAll: (selector) => (selector === "details.reviewer-notes" ? printing.notes : []), documentElement: {} };
const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
const mod = await import("./result.mjs");
const i18n = await import("./i18n.js");
const input = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
if (input.language) i18n.setLanguage?.(input.language);
const out = {};
if (input.render !== undefined) out.html = mod.renderMarkdown(input.render);
if (input.short_citations) out.short_citations = input.short_citations.map((text) => mod.shortCitations(text));
if (input.checks_tab) {
  // The panel of the one "Automated checks" tab, with stand-ins for the three
  // detail renderers and for the artifact reads behind them.
  const TITLES = { grounding: "tab_grounding", consistency: "tab_consistency", "report-audit": "tab_report_audit" };
  const asked = [];
  const list = input.checks_tab.artifacts.map((id) => ({
    id, title: TITLES[id],
    render: (data) => { const node = new Node("div"); node.className = "rendered"; node.textContent = JSON.stringify(data); return node; },
    load: async () => {
      asked.push(id);
      if (input.checks_tab.refuse === id) throw new Error("refused");
      return { from: id };
    },
  }));
  const root = mod.renderChecks(list, mod.reliabilityRows(input.checks_tab.progress));
  const sections = flat(root).filter(n => n.className === "check");
  const one = (node, name) => flat(node).find(n => n.className === name);
  const view = () => sections.map((s) => {
    const fold = flat(s).find(n => n.tagName === "DETAILS");
    return { id: s.dataset.check, title: one(s, "check__title").textContent, verdict: one(s, "check__verdict").textContent,
      tone: one(s, "check__verdict").dataset.tone, fold: fold.children[0].textContent, open: fold.open,
      body: flat(one(s, "check__body")).filter(n => n !== one(s, "check__body")).map(n => [n.className, n.textContent]) };
  });
  out.checks_tab = { classes: root.className, lede: one(root, "checks__lede")?.textContent, before: view(),
    summary_only: one(root, "checks__summary-only")?.textContent ?? null,
    summary_labels: Object.fromEntries(mod.reliabilityRows(input.checks_tab.progress).map(row => [row.id, row.label])) };
  for (const section of sections) {
    const fold = flat(section).find(n => n.tagName === "DETAILS");
    fold.open = true; await fold.ontoggle();
    fold.open = false; await fold.ontoggle();
    fold.open = true; await fold.ontoggle();
  }
  out.checks_tab.after = view();
  out.checks_tab.asked = asked;
}
if (input.summary !== undefined) {
  const view = (node) => {
    const nodes = flat(node);
    const one = (name) => nodes.find(n => n.className === name);
    return { classes: node.className, tone: one("scorecard__figure")?.dataset.tone, value: one("scorecard__value tabular")?.textContent,
      denom: one("scorecard__denom")?.textContent, band: one("scorecard__band")?.textContent,
      rows: nodes.filter(n => n.className === "dim").map(n => [n.children[0].textContent, n.children[2].textContent,
        n.children[1].children[0].style.width, n.children.length]),
      folds: nodes.filter(n => n.tagName === "DETAILS").length, cites: nodes.filter(n => n.className === "cite").length,
      asset_notes: nodes.filter(n => n.className === "scorecard__asset-note").length,
      notes: nodes.filter(n => (n.className ?? "").split(" ").includes("notes")).length };
  };
  const node = mod.renderScoreSummary(input.summary);
  out.summary = node && view(node);
  out.full = view(mod._testRenderScorecard(input.summary));
}
if (input.print) {
  // Two folds on the page: one the reader has opened, one they have not.
  const [opened, folded] = [{ open: true, dataset: {} }, { open: false, dataset: {} }];
  printing.notes = [opened, folded];
  const state = () => [opened.open, folded.open];
  const fire = (type) => (printing.listeners[type] ?? []).forEach((heard) => heard());
  out.print = { heard: Object.fromEntries(Object.entries(printing.listeners).map(([k, v]) => [k, v.length])) };
  fire("beforeprint"); out.print.printing = state();
  fire("beforeprint"); out.print.printing_twice = state();
  fire("afterprint"); out.print.after = state();
  out.print.marks = [opened, folded].map((node) => Object.keys(node.dataset).length);
  fire("afterprint"); out.print.after_twice = state();
}
if (input.markdown !== undefined) out.index = Object.fromEntries(mod.citationIndex(input.markdown));
if (input.estimates !== undefined) {
  const found = mod.marketEstimates(input.estimates);
  out.estimates = {
    rows: found.rows.map(r => ({ id: r.id, firm: r.firm, scope: r.scope?.key ?? null, year: r.year,
                                 currency: r.currency, billions: r.billions, figure: r.figure })),
    groups: found.groups.map(g => ({ key: g.scope.key, label: g.scope.label, ids: g.rows.map(r => `${r.id}:${r.year}`) })),
    unscoped: found.unscoped.map(r => r.id), firms: found.firms, scopes: found.scopes, ratio: found.sameScopeYearRatio,
  };
}
if (input.sample_facts) out.sample_facts = input.sample_facts.map(sample => mod.sampleFacts(sample));
if (input.brief) {
  // A sample page hands the brief the reference list it already parsed for the citation cards.
  if (input.brief.references === true) input.brief.references = mod.citationIndex(input.brief.markdown);
  const data = mod.decisionBrief(input.brief);
  out.brief = data && {
    band: data.band.name, overall: data.overall, trl: data.trl, mrl: data.mrl,
    strongest: data.strongest && [data.strongest.key, data.strongest.value],
    weakest: data.weakest && [data.weakest.key, data.weakest.value],
    summary: data.summary, summary_whole: data.summaryWhole ?? null,
    evidence: data.evidence, risk: data.risk, next: data.next, next_whole: data.nextWhole ?? null,
    changers: data.changers, asset_given: data.assetGiven ?? null,
  };
  if (data) {
    const nodes = flat(mod._testRenderDecisionBrief(data));
    const text = (node) => flat(node).map(n => n.textContent || n.text || "").join("");
    out.brief_view = {
      tone: nodes[0].dataset.tone,
      title: nodes.find(n => n.className === "brief__title")?.textContent,
      verdict: nodes.find(n => n.className === "brief__verdict")?.textContent,
      readiness: nodes.find(n => n.className === "brief__readiness")?.textContent ?? null,
      // The grade and the score as the badge at the head of the brief shows them.
      badge: (() => {
        const head = nodes.find(n => n.className === "brief__head");
        const badge = nodes.find(n => n.className === "brief__badge");
        if (!badge) return null;
        return { first: head.children[0] === badge, tone: badge.dataset.tone, hidden: badge.attributes["aria-hidden"],
          parts: badge.children.map(n => [n.className, n.textContent]),
          order: head.children.map(n => n.className) };
      })(),
      lines: nodes.filter(n => (n.className ?? "").startsWith("brief__line ")).map(text),
      cards: Object.fromEntries(nodes.filter(n => n.className === "brief__card").map(n => [n.dataset.card, text(n)])),
      cites: nodes.filter(n => n.className === "cite").map(n => n.dataset.cite),
      labels: Object.fromEntries(nodes.filter(n => n.className === "brief__card")
        .map(n => [n.dataset.card, n.children[0].textContent])),
      quote: nodes.find(n => n.tagName === "Q")?.textContent ?? null,
      expand: (() => {
        // The summary line's own button; the first step's is read below.
        const line = nodes.find(n => n.className === "brief__line brief__summary");
        const button = line && flat(line).find(n => n.className === "brief__expand");
        if (!button) return null;
        const before = { text: button.textContent, type: button.type, expanded: button.attributes["aria-expanded"] };
        button.onclick?.();
        return { ...before, after: nodes.find(n => n.tagName === "Q")?.textContent, gone: button.hidden === true };
      })(),
      changers: nodes.filter(n => n.className === "brief__changer").map(n => [n.dataset.reason, text(n)]),
      changers_title: nodes.find(n => n.className === "brief__changers")?.children[0].textContent,
      changers_from: nodes.find(n => n.className === "brief__changers-from")?.textContent ?? null,
      changers_groups: (() => {
        const box = nodes.find(n => n.className === "brief__changers");
        if (!box) return [];
        const groups = [];
        for (const child of box.children.slice(1)) {
          if (child.className === "brief__changers-from") groups.push({ lead: child.textContent, items: [] });
          else if (child.className === "brief__changer-list") {
            const listItems = child.children.map(li => [li.dataset.reason, text(li)]);
            if (!groups.length || groups.at(-1).items.length) groups.push({ lead: null, items: listItems });
            else groups.at(-1).items = listItems;
          }
        }
        return groups;
      })(),
      changer_quotes: nodes.filter(n => n.className === "brief__changer").map(n => n.children.some(c => c.tagName === "Q")),
      note: nodes.find(n => n.className === "brief__note")?.textContent,
      asset_note: nodes.find(n => n.className === "brief__asset-note")?.textContent ?? null,
      next_expand: (() => {
        const card = nodes.find(n => n.className === "brief__card" && n.dataset.card === "next");
        const button = flat(card).find(n => n.className === "brief__expand");
        if (!button) return null;
        const before = { text: button.textContent, type: button.type, expanded: button.attributes["aria-expanded"], shown: text(card.children[1]) };
        button.onclick();
        // A browser drops the old text when textContent is set; this stand-in keeps its children.
        return { ...before, after: card.children[1].textContent, gone: button.hidden === true };
      })(),
    };
  }
}
if (input.verdict) {
  // The decision-conclusion card, from the reply of GET /api/runs/{id}/decision.
  // "unread" stands for a read that failed (undefined does not survive JSON).
  const reply = input.verdict.reply === "unread" ? undefined : input.verdict.reply;
  const view = mod.decisionVerdict(reply, input.verdict.report_language ?? null);
  out.verdict = { view, asked_for: mod.decisionAsked(input.verdict.progress ?? null), line: mod.verdictLine(view) };
  if (view) {
    const opened = [];
    const text = (node) => flat(node).map(n => n.textContent || n.text || "").join("");
    const draw = (onOpen) => flat(mod.renderDecisionVerdict(view, { onOpen }));
    const nodes = draw((needle, section) => opened.push([needle, section]));
    const one = (name) => nodes.find(n => n.className === name);
    const more = nodes.find(n => n.className === "brief__expand");
    const card = {
      state: nodes[0].dataset.state, tone: nodes[0].dataset.tone, verdict: nodes[0].dataset.verdict ?? null,
      title: one("verdict-card__title")?.textContent, asked: one("verdict-card__asked") ? text(one("verdict-card__asked")) : null,
      headline: one("verdict-card__verdict")?.textContent, says: one("verdict-card__says") ? text(one("verdict-card__says")) : null,
      detail: one("verdict-card__detail")?.textContent ?? null, where: one("verdict-card__where") ? text(one("verdict-card__where")) : null,
      statements: nodes.filter(n => n.className === "verdict-card__statement").map(n => [n.dataset.verdict, text(n)]),
      cites: nodes.filter(n => n.className === "cite").map(n => n.dataset.cite),
      note: one("verdict-card__note")?.textContent, buttons: nodes.filter(n => n.tagName === "BUTTON" && n.className !== "cite").map(n => [n.className, n.textContent, n.type]),
      more: more ? { text: more.textContent, expanded: more.attributes["aria-expanded"] } : null,
      list: (() => {
        const list = nodes.find(n => n.className === "verdict-card__items");
        return list ? { tag: list.tagName, items: list.children.map(text),
                        cites: flat(list).filter(n => n.className === "cite").map(n => n.dataset.cite) } : null;
      })(),
      listed: one("verdict-card__listed")?.textContent ?? null,
      shown: one("verdict-card__shown") ? text(one("verdict-card__shown")) : null,
      // The press that shows every entry of a long list (#871), and the list after it.
      all: (() => {
        const button = nodes.find(n => n.className === "brief__expand verdict-card__all");
        if (!button) return null;
        const before = { text: button.textContent, type: button.type, expanded: button.attributes["aria-expanded"] };
        button.onclick();
        const list = nodes.find(n => n.className === "verdict-card__items");
        return { ...before, items: list.children.map(text), expanded_after: button.attributes["aria-expanded"],
                 shown_hidden: one("verdict-card__shown").hidden === true };
      })(),
    };
    if (more) {
      more.onclick(); card.more.after = text(one("verdict-card__quote")); card.more.gone = more.hidden === true;
      const after = flat(nodes[0]);
      card.more.list = after.find(n => n.className === "verdict-card__items")?.children.map(text) ?? null;
      card.more.listed = after.find(n => n.className === "verdict-card__listed")?.textContent ?? null;
    }
    for (const node of nodes.filter(n => n.className === "verdict-card__open")) node.listeners?.click?.();
    card.opened = opened;
    card.without_a_report_tab = draw(null).filter(n => n.className === "verdict-card__open").length;
    // The same card when the page offers the read again (it does so only
    // after a failed GET): the button, where it sits, and what a click does.
    const asked = [];
    const again = flat(mod.renderDecisionVerdict(view, { onOpen: () => {}, onRetry: () => asked.push("read") }));
    const retry = again.find(n => n.tagName === "BUTTON" && n.className.includes("verdict-card__retry"));
    card.retry = retry ? { className: retry.className, text: retry.textContent, type: retry.type,
                           where: text(again.find(n => n.className === "verdict-card__where")) } : null;
    if (retry) {
      retry.listeners?.click?.();
      card.retry.reads = asked.length;
      card.retry.disabled = retry.disabled === true;
    }
    out.verdict.card = card;
  }
}
if (input.score_line) {
  const node = mod._testRenderReportScoreLine(input.score_line, () => {});
  out.score_line = node ? flat(node).find(n => n.className === "report-score__text")?.textContent : null;
}
if (input.passage) {
  const specs = input.passage.blocks;
  const blocks = specs.map(({ descendants, ...block }) => block);
  blocks.forEach((block, index) => {
    const descendants = specs[index].descendants ?? [];
    block.contains = (candidate) => descendants.some(at => blocks[at] === candidate);
  });
  out.passage = mod.passageIn(blocks, input.passage.needle, input.passage.section);
}
if (input.scores) {
  const nodes = flat(mod._testRenderScorecard(input.scores, input.sources_for_scorecard ?? null,
    { assetNote: input.scorecard_asset_note ?? null }));
  out.notes = nodes.filter(n => n.className === "notes").map(block => ({
    title: flat(block).find(n => n.className === "notes__title")?.textContent,
    items: flat(block).filter(n => n.tagName === "LI").map(li => ({
      text: flat(li).map(n => n.textContent || n.text || "").join(""),
      cites: flat(li).filter(n => n.className === "cite").map(n => n.dataset.cite) })) }));
  const block = nodes.find(n => n.className === "market-estimates");
  out.market_block = block ? {
    figures: block.dataset.figures, scopes: block.dataset.scopes,
    lede: flat(block).find(n => n.className === "market-estimates__lede")?.textContent,
    headings: flat(block).filter(n => n.className === "market-estimates__scope").map(n => n.textContent),
    years: flat(block).filter(n => n.className === "market-estimates__row").map(n => n.children[2].textContent),
    rows: flat(block).filter(n => n.className === "market-estimates__row").length,
    cites: flat(block).filter(n => n.className === "cite").map(n => n.dataset.cite),
    note: flat(block).find(n => n.className === "market-estimates__note")?.textContent,
  } : null;
  out.why = nodes.filter(n => n.className === "dim__why").map(n => ({
    // The reason's words and its citation chips, read in order as the page shows them.
    summary: n.children[0].textContent,
    rationale: n.children[1].children.length
      ? n.children[1].children.map(c => c.text ?? c.textContent).join("") : n.children[1].textContent,
    level: flat(n).find(c => c.className === "dim__level")?.textContent ?? null,
    sources_label: flat(n).find(c => c.className === "dim__sources")?.textContent ?? null,
    cites: flat(n).filter(c => c.className === "cite").map(c => c.dataset.cite) }));
  const caveat = nodes.find(n => (n.className ?? "").includes("scorecard__market-caveat"));
  out.dims = nodes.filter(n => n.className === "dim").map(n => [n.children[0].textContent, n.children[2].textContent]);
  out.caveat = { tag: caveat.tagName, open: caveat.open,
                 title: flat(caveat).find(n => n.className === "notes__title")?.textContent,
                 status: nodes.find(n => n.className === "scorecard__market-status")?.textContent,
                 receipt: nodes.some(n => n.className === "scorecard__cap-receipt"),
                 receipt_text: nodes.find(n => n.className === "scorecard__cap-receipt")?.textContent ?? null };
  out.scorecard_asset_note = nodes.find(n => n.className === "scorecard__asset-note")?.textContent ?? null;
  out.scorecard_profile = nodes.find(n => n.className === "scorecard__profile")?.textContent ?? null;
}
if (input.card) {
  const index = mod.citationIndex(input.card.markdown);
  const nodes = flat(mod._testRenderCitationCard(input.card.ids, index, null));
  out.card_meta = nodes.filter(n => n.className === "cite-card__meta").map(n => n.textContent);
  out.card_links = nodes.filter(n => n.className === "cite-card__open").map(n => n.href);
}
if (input.sources) {
  const rows = mod._testAdmitSavedSources(input.sources).rows;
  out.ages = rows.map(row => flat(mod._testRenderSavedSource(row))
    .filter(n => n.className === "source__age").map(n => n.textContent));
  out.tiers = rows.map(row => flat(mod._testRenderSavedSource(row))
    .filter(n => n.className === "tier").map(n => [n.textContent, n.dataset.tier ?? null]));
  out.publishers = rows.map(row => flat(mod._testRenderSavedSource(row))
    .filter(n => n.className === "source__meta").map(n => n.children[0]?.textContent ?? null));
}
if (input.followed_source !== undefined) {
  const rows = (input.followed_source ?? []).map(spec => {
    const excerpt = { open: false };
    return {
      excerpt,
      querySelector: selector => ({
        "details.source__excerpt": excerpt,
        ".source__text": spec.text ? {} : null,
        ".source__excerpt-state": spec.state ? {} : null,
      })[selector] ?? null,
    };
  });
  const results = input.followed_source === null ? null : {
    querySelectorAll: selector => selector === ".source" ? rows : [],
  };
  out.followed_source = {
    opened: mod.openSoleReadableSavedExcerpt(results),
    disclosures: rows.map(row => row.excerpt.open),
  };
}
if (input.title_toggle) {
  const savedRO = globalThis.ResizeObserver;
  const savedRAF = globalThis.requestAnimationFrame;
  const savedActive = globalThis.document.activeElement;
  let observerCb = null;
  let observed = [];
  if (input.title_toggle.resize_observer) {
    globalThis.ResizeObserver = class {
      constructor(cb) { observerCb = cb; }
      observe(target) { observed.push(target); }
      disconnect() { observed = []; }
    };
    globalThis.requestAnimationFrame = (fn) => fn();
  } else {
    delete globalThis.ResizeObserver;
  }
  const makeTitle = (text, scrollHeight, clientHeight) => {
    const classes = new Set();
    return {
      id: "test-title",
      textContent: text,
      scrollHeight,
      clientHeight,
      classList: {
        add: (name) => classes.add(name),
        remove: (name) => classes.delete(name),
        has: (name) => classes.has(name),
      },
      classes,
    };
  };
  const snap = (title, button) => ({
    hidden: button.hidden,
    text: button.textContent,
    ariaExpanded: button.attributes["aria-expanded"],
    ariaControls: button.attributes["aria-controls"],
    expanded: title.classes.has("pane__title--expanded"),
  });
  try {
    const title = makeTitle(input.title_toggle.text, input.title_toggle.scroll_height, input.title_toggle.client_height);
    const button = new Node("button");
    button.textContent = "Show full title";
    const tracker = mod.createTitleToggleTracker({ expandedClass: "pane__title--expanded" });
    const handle = tracker.bind(title, button);
    const states = { initial: snap(title, button), observed: observed.length };
    if (observerCb) {
      observerCb([{ target: title }]);
      states.after_observe = snap(title, button);
    }
    button.listeners.click();
    states.after_expand = snap(title, button);
    title.scrollHeight = 51;
    title.clientHeight = 51;
    if (observerCb) observerCb([{ target: title }]);
    states.after_widen_expanded = snap(title, button);
    globalThis.document.activeElement = button;
    button.listeners.click();
    states.after_collapse_focused = snap(title, button);
    globalThis.document.activeElement = null;
    button.listeners.blur();
    states.after_blur = snap(title, button);
    title.scrollHeight = 102;
    handle.refresh();
    states.after_refresh_clipped = snap(title, button);
    button.listeners.click();
    i18n.setLanguage?.("Simplified Chinese");
    handle.reset();
    states.after_reset_zh = snap(title, button);
    title.scrollHeight = 51;
    handle.refresh();
    states.after_refresh_unclipped = snap(title, button);
    out.title_toggle = states;
  } finally {
    globalThis.ResizeObserver = savedRO;
    globalThis.requestAnimationFrame = savedRAF;
    globalThis.document.activeElement = savedActive;
  }
}
if (input.feedback) {
  const clicks = [];
  const nodes = flat(mod._testFeedbackView(input.feedback, (answer, part) => clicks.push([answer, part])));
  const button = (n) => ({ text: n.textContent, pressed: n.attributes["aria-pressed"] });
  const title = nodes.find(n => n.className === "feedback__title");
  const choices = nodes.find(n => n.className === "feedback__choices");
  const parts = nodes.find(n => n.className === "feedback__parts");
  const partsLabel = nodes.find(n => n.className === "feedback__parts-label");
  const status = nodes.find(n => n.className === "feedback__status");
  out.feedback = {
    recorded: nodes[0].dataset.recorded,
    title: title.textContent,
    title_id: title.id ?? "",
    choices_group: { role: choices.attributes.role ?? "", labelled_by: choices.attributes["aria-labelledby"] ?? "" },
    answers: nodes.filter(n => n.className.includes("feedback__answer")).map(button),
    parts_hidden: parts.hidden,
    parts_label_id: partsLabel.id ?? "",
    parts_group: { role: parts.attributes.role ?? "", labelled_by: parts.attributes["aria-labelledby"] ?? "" },
    parts: nodes.filter(n => n.className.includes("feedback__part ") || n.className.endsWith("feedback__part")).map(button),
    status: status.textContent,
    status_role: status.attributes.role ?? "",
    status_live: status.attributes["aria-live"] ?? "",
  };
}
if (input.step_parts) {
  // The pieces of the first step's card under its label, before and after the press that completes it.
  const { report_lang: reportLang, ...brief } = input.step_parts;
  const data = mod.decisionBrief(brief);
  const card = flat(mod.renderDecisionBrief(data, { reportLang })).find(n => n.dataset?.card === "next");
  const pieces = () => card.children.slice(1).filter(n => n.tagName)
    .map(n => [n.className, n.lang ?? "", n.dir ?? "", n.textContent || flat(n).map(c => c.text ?? "").join("")]);
  const before = pieces();
  flat(card).find(n => n.className === "brief__expand")?.onclick();
  out.step_parts = { next: data.next, next_whole: data.nextWhole, before, after: pieces() };
}
if (input.report_lang_parts) {
  const { report_lang: reportLang, scores, brief_data, verdict_view } = input.report_lang_parts;
  const briefNodes = flat(mod.renderDecisionBrief(brief_data, { reportLang }));
  const cardNodes = flat(mod.renderScorecard(scores, null, { reportLang }));
  const verdictNodes = flat(mod.renderDecisionVerdict(verdict_view, { reportLang }));
  const byCls = (nodes, cls) => nodes.filter(n => (n.className ?? "").split(" ").includes(cls));
  const langOf = (n) => n?.lang ?? "";
  const dirOf = (n) => n?.dir ?? "";
  const summaryQ = flat(byCls(briefNodes, "brief__summary")[0]).find(n => n.tagName === "Q");
  const changerQs = byCls(briefNodes, "brief__changer").flatMap(li => flat(li).filter(n => n.tagName === "Q"));
  const noteSpan = byCls(cardNodes, "notes__text")[0];
  const noteChip = flat(noteSpan).find(n => n.className === "cite");
  const verdictSpans = byCls(verdictNodes, "verdict-card__text");
  const rationale = byCls(cardNodes, "dim__rationale")[0];
  const why = byCls(cardNodes, "dim__why")[0];
  out.report_lang_parts = {
    summary_q: { lang: langOf(summaryQ), dir: dirOf(summaryQ) },
    risk_span: { lang: langOf(byCls(briefNodes, "brief__text")[1]), dir: dirOf(byCls(briefNodes, "brief__text")[1]) },
    next_span: { lang: langOf(byCls(briefNodes, "brief__text")[2]), dir: dirOf(byCls(briefNodes, "brief__text")[2]) },
    empty_langs: byCls(briefNodes, "brief__empty").map(langOf),
    brief_label_langs: byCls(briefNodes, "brief__label").map(langOf),
    changer_q_langs: changerQs.map(langOf),
    note_span: { lang: langOf(noteSpan), dir: dirOf(noteSpan) },
    note_chip: { lang: langOf(noteChip), dir: dirOf(noteChip) },
    note_title_lang: langOf(byCls(cardNodes, "notes__title")[0]),
    rationale: { lang: langOf(rationale), dir: dirOf(rationale) },
    why_summary_lang: langOf(flat(why).find(n => n.tagName === "SUMMARY")),
    level_lang: langOf(byCls(cardNodes, "dim__level")[0]),
    verdict_langs: verdictSpans.map(langOf),
    verdict_dirs: verdictSpans.map(dirOf),
    verdict_label_langs: byCls(verdictNodes, "verdict-card__label").map(langOf),
  };
}
if (input.scorecard_cites) {
  // A reason or note as the reader meets it: its text, and each chip's ids.
  const { scores, sources } = input.scorecard_cites;
  const parts = (node) => node.children.map(n => n.text ?? (n.className === "cite" ? { cite: n.dataset.cite } : n.textContent));
  const card = flat(mod.renderScorecard(scores, sources));
  const summary = flat(mod.renderScoreSummary(scores));
  out.scorecard_cites = {
    reasons: card.filter(n => n.className === "dim__rationale").map(parts),
    notes: card.filter(n => n.className === "notes__text").map(parts),
    summary_bars: summary.filter(n => n.className === "dim").length,
    summary_cites: summary.filter(n => n.className === "cite").length,
  };
}
if (input.gate) {
  const nodes = flat(mod._testRenderDecisionApplicability(input.gate));
  out.scope = { text: nodes.filter(n => n.className === "decision-applicability__detail").map(n => n.textContent),
                mode: nodes[0].dataset.mode, provenance: nodes[0].dataset.provenance,
                codes: nodes.filter(n => n.tagName === "CODE").length,
                // Everything a reader or a screen reader can meet on the block:
                // its text and every attribute but the data- ones.
                said: nodes.flatMap(n => [n.text, n.textContent, n.title, ...Object.values(n.attributes ?? {})])
                  .filter(v => typeof v === "string" && v !== "") };
}
if (input.checks) {
  const c = input.checks;
  const texts = (node, cls) => flat(node).filter(n => n.className === cls).map(n => n.textContent);
  out.checks = {};
  if (c.consistency) out.checks.consistency = texts(mod.renderConsistency(c.consistency), "consistency__detail");
  if (c.grounding) {
    const node = mod.renderGrounding(c.grounding);
    out.checks.grounding = texts(node, "grounding__why");
    out.checks.grounding_lede = texts(node, "grounding__lede");
  }
  if (c.retrieval) {
    const nodes = flat(mod.renderRetrievalDiagnostics(c.retrieval));
    out.checks.retrieval = {
      summaries: nodes.filter(n => n.className === "source__meta").map(n => n.textContent),
      reasons: nodes.filter(n => n.tagName === "LI" && n.className === "").map(n => n.textContent),
    };
  }
  if (c.progress) out.checks.rows = Object.fromEntries(mod.reliabilityRows(c.progress).map(r => [r.id, r.detail]));
}
if (input.run_scorecard) {
  const { progress, scores, sources_reply, sources_error } = input.run_scorecard;
  globalThis.__stubApi = {
    getArtifact: async (_runId, kind) => {
      if (kind === "scores") return scores;
      if (kind === "sources") {
        if (sources_error) throw new Error(sources_error);
        return sources_reply;
      }
      throw new Error(`unexpected artifact ${kind}`);
    },
    getReport: async () => "",
    getDecision: async () => undefined,
  };
  const root = new Node("div");
  await mod.render(root, progress.run_id, progress);
  const scoreTab = flat(root).find(n => n.tagName === "BUTTON" && n.dataset.view === "score");
  await scoreTab.listeners.click();
  await new Promise(r => setTimeout(r, 0));
  const panel = flat(root).find(n => n.className === "panel" && n.dataset.view === "score");
  const nodes = flat(panel);
  const caveat = nodes.find(n => (n.className ?? "").includes("scorecard__market-caveat"));
  const block = caveat ? flat(caveat).find(n => n.className === "market-estimates") : null;
  out.run_scorecard = {
    caveat_present: Boolean(caveat),
    block: block ? {
      state: block.dataset.state ?? null,
      figures: block.dataset.figures ?? null,
      lede: flat(block).find(n => n.className === "market-estimates__lede")?.textContent ?? null,
      rows: flat(block).filter(n => n.className === "market-estimates__row").length,
      cites: flat(block).filter(n => n.className === "cite").map(n => n.dataset.cite),
    } : null,
  };
}
if (input.article_languages) {
  out.article_languages = input.article_languages.map(name => mod.reportLanguageTag(name));
}
if (input.run_article) {
  const { kind, output_language } = input.run_article;
  const progress = {
    run_id: "language-contract", state: "failed", viewer_can_modify: false,
    artifacts: [kind], output_language,
  };
  globalThis.__stubApi = {
    getArtifact: async (_runId, artifact) => {
      if (artifact === "draft") return "# Draft\n\nSaved draft.";
      throw new Error(`unexpected artifact ${artifact}`);
    },
    getReport: async () => "# Report\n\nCompleted report.",
    getDecision: async () => undefined,
  };
  const root = new Node("div");
  await mod.render(root, progress.run_id, progress);
  await new Promise(r => setTimeout(r, 0));
  const article = flat(root).find(n => n.tagName === "ARTICLE");
  out.run_article = article ? {
    classes: article.className, lang: article.lang ?? null, dir: article.dir ?? null,
  } : null;
}
if (input.run_brief) {
  // The brief as the run page puts it in, once its reads have settled.
  // `report: null` is a read of the report that fails.
  const { scores, report, decision, progress } = input.run_brief;
  globalThis.__stubApi = {
    getArtifact: async (_runId, kind) => {
      if (kind === "scores") return scores;
      throw new Error(`unexpected artifact ${kind}`);
    },
    getReport: async () => {
      if (report === null) throw new Error("HTTP 500");
      return report;
    },
    getDecision: async () => decision,
    getFeedback: async () => { throw new Error("not asked"); },
  };
  Node.prototype.replaceWith = function (node) { this.replacement = node; };
  const root = new Node("div");
  await mod.render(root, "fixture", progress);
  await new Promise(r => setTimeout(r, 20));
  const brief = flat(root).find(n => n.className === "brief-slot")?.replacement;
  const text = (node) => flat(node).map(n => n.textContent || n.text || "").join("");
  const nodes = brief ? flat(brief) : [];
  const card = nodes.find(n => n.className === "brief__card" && n.dataset.card === "next");
  out.run_brief = brief ? {
    lines: nodes.filter(n => (n.className ?? "").startsWith("brief__line ")).map(text),
    next_label: card.children[0].textContent, next: text(card.children[1]), whole: text(brief),
  } : null;
}
if (input.run_reader) {
  // The run page's own brief and scorecard: who is reading decides which
  // asset-note wording either one uses, and the scorecard must draw while
  // the conclusion read (/decision) is still pending.
  const { progress, ownRun, pending_decision: pendingDecision } = input.run_reader;
  globalThis.__stubApi = {
    getArtifact: async (_runId, kind) => {
      if (kind === "scores") return { overall_score: 62, trl_score: 4, mrl_score: 3.5 };
      throw new Error(`unexpected artifact ${kind}`);
    },
    getReport: async () => "# Report\n\n## Executive Summary\n\nSolid-state cells are early.",
    getDecision: () => (pendingDecision ? new Promise(() => {}) : Promise.resolve(undefined)),
    getFeedback: async () => { throw new Error("not asked"); },
  };
  Node.prototype.replaceWith = function (node) { this.replacement = node; };
  const root = new Node("div");
  await mod.render(root, "fixture", progress, ownRun === undefined ? {} : { ownRun });
  await new Promise(r => setTimeout(r, 20));
  const slot = flat(root).find(n => n.className === "brief-slot");
  const briefNode = slot?.replacement;
  const scoreTab = flat(root).find(n => n.tagName === "BUTTON" && n.dataset.view === "score");
  await scoreTab.listeners.click();
  await new Promise(r => setTimeout(r, 0));
  const panel = flat(root).find(n => n.className === "panel" && n.dataset.view === "score");
  out.run_reader = {
    brief_shown: Boolean(briefNode),
    brief_asset_note: briefNode ? flat(briefNode).find(n => n.className === "brief__asset-note")?.textContent ?? null : null,
    scorecard_shown: Boolean(flat(panel).find(n => n.className === "scorecard")),
    scorecard_asset_note: flat(panel).find(n => n.className === "scorecard__asset-note")?.textContent ?? null,
    scorecard_paper_note: flat(panel).find(n => n.className === "scorecard__asset-note scorecard__asset-note--paper")?.textContent ?? null,
  };
  const reportTab = flat(root).find(n => n.tagName === "BUTTON" && n.dataset.view === "report");
  if (reportTab) {
    await reportTab.listeners.click();
    await new Promise(r => setTimeout(r, 0));
    const report = flat(root).find(n => n.className === "panel" && n.dataset.view === "report");
    out.run_reader.report_line_shown = Boolean(flat(report).find(n => n.className === "report-score"));
    out.run_reader.report_paper_note = flat(report).find(n => n.className === "report-score__asset-note")?.textContent ?? null;
  }
}
if (input.nested_article_language) {
  const summary = {};
  const article = { querySelectorAll: selector => selector === "details.reviewer-notes > summary" ? [summary] : [] };
  mod._testMarkArticleLanguage(article, input.nested_article_language);
  out.nested_article_language = {
    article: article.lang ?? null, article_dir: article.dir ?? null,
    summary: summary.lang ?? null, summary_dir: summary.dir ?? null,
  };
}
if (input.brief_place) {
  // The brief's place while its reads are out, and what stands there after.
  // `scores: null` is a read of the scorecard that fails.
  const { scores, progress } = input.brief_place;
  let answer;
  const reads = new Promise((resolve) => { answer = resolve; });
  globalThis.__stubApi = {
    getArtifact: async () => { await reads; if (scores === null) throw new Error("HTTP 503"); return scores; },
    getReport: async () => { await reads; return "# Report\n\nText.\n"; },
    getDecision: async () => undefined,
    getFeedback: async () => { throw new Error("not asked"); },
  };
  Node.prototype.replaceWith = function (node) { this.replacement = node; };
  const root = new Node("div");
  await mod.render(root, "fixture", progress);
  const slot = flat(root).find(n => n.className === "brief-slot");
  const text = (node) => flat(node).map(n => n.textContent || n.text || "").filter(Boolean);
  const live = (node) => flat(node).some(n => ["role", "aria-live", "aria-busy"].some(name => name in (n.attributes ?? {})));
  out.brief_place = { report_lang: slot.dataset.reportLang, text: text(slot), live: live(slot), early: Boolean(slot.replacement) };
  answer();
  await new Promise(r => setTimeout(r, 20));
  const after = slot.replacement;
  out.brief_place.after = { classes: after.className, text: text(after), live: live(after) };
}
if (input.way_to_report) {
  const { progress, press } = input.way_to_report;
  globalThis.__stubApi = {
    getArtifact: async () => { throw new Error("HTTP 503"); },
    getReport: async () => "# Report\n\nText.\n",
    getDecision: async () => undefined,
    getFeedback: async () => { throw new Error("not asked"); },
  };
  const steps = [];
  Node.prototype.focus = function () { steps.push(["focus", this.dataset.view ?? this.className]); };
  Node.prototype.scrollIntoView = function () { if (this.className === "tabs") steps.push(["scroll", "tabs"]); };
  Node.prototype.getBoundingClientRect = () => ({ top: 0 });
  const root = new Node("div");
  await mod.render(root, "fixture", progress);
  await new Promise(r => setTimeout(r, 20));
  const way = flat(root).find(n => n.className === "read-report");
  const open = () => flat(root).filter(n => n.tagName === "BUTTON" && n.dataset.view && n.dataset.active === "true").map(n => n.dataset.view);
  out.way_to_report = { place: root.children.indexOf(way), button: way ? flat(way).find(n => n.tagName === "BUTTON").textContent : null,
    over_the_report: way?.dataset.open ?? null, open: open() };
  if (press) {
    await flat(way).find(n => n.tagName === "BUTTON").listeners.click();
    out.way_to_report.pressed = { open: open(), over_the_report: way.dataset.open, steps };
    await flat(root).find(n => n.tagName === "BUTTON" && n.dataset.view === "score").listeners.click();
    out.way_to_report.left = { open: open(), over_the_report: way.dataset.open };
  }
}
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ResultReadabilityTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmp = TemporaryDirectory()
        work = Path(cls._tmp.name)
        source = _RESULT_JS.read_text(encoding="utf-8").replace(
            'import * as api from "./api.js";', "const api = new Proxy({}, { get: (_, prop) => globalThis.__stubApi?.[prop] });")
        source += "\nexport const _testRenderScorecard = renderScorecard;\n"
        source += "export const _testRenderDecisionApplicability = renderDecisionApplicability;\n"
        source += "export const _testRenderCitationCard = renderCitationCard;\n"
        source += "export const _testAdmitSavedSources = admitSavedSources;\n"
        source += "export const _testRenderSavedSource = renderSavedSource;\n"
        source += "export const _testFeedbackView = feedbackView;\n"
        source += "export const _testRenderDecisionBrief = renderDecisionBrief;\n"
        source += "export const _testRenderReportScoreLine = renderReportScoreLine;\n"
        source += "export const _testMarkArticleLanguage = markArticleLanguage;\n"
        (work / "result.mjs").write_text(source, encoding="utf-8")
        shutil.copy2(_REPO / "web/static/js/contents.js", work / "contents.js")
        shutil.copy2(_I18N_JS, work / "i18n.js")
        (work / "harness.mjs").write_text(textwrap.dedent(_HARNESS), encoding="utf-8")
        cls._work = work

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        # A file, not argv: a whole report exceeds the Windows command-line limit.
        (self._work / "input.json").write_text(json.dumps(payload), encoding="utf-8")
        result = subprocess.run(
            [shutil.which("node"), str(self._work / "harness.mjs"), str(self._work / "input.json")],
            capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=self._work,
        )
        self.assertEqual(result.returncode, 0, result.stderr[:800])
        return json.loads(result.stdout)

    def _way_to_report(self, *, press=False, language="English", **progress):
        return self._run(language=language, way_to_report={"press": press, "progress": {
            "state": "completed", "artifacts": ["scores", "report"], "output_language": "English",
            "viewer_can_modify": True, **progress}})["way_to_report"]

    def test_a_finished_run_offers_its_report_before_the_first_card(self):
        for language, words in (("English", "Read the full report"), ("Simplified Chinese", "阅读完整报告")):
            for own in (True, False):
                way = self._way_to_report(press=True, language=language, viewer_can_modify=own,
                                          decision_gate={"mode": "orientation", "go_no_go_allowed": False})
                self.assertEqual((way["place"], way["button"]), (0, words))
                self.assertEqual((way["open"], way["over_the_report"]), (["score"], "false"))
                self.assertEqual((way["pressed"]["open"], way["pressed"]["over_the_report"]), (["report"], "true"))
                self.assertEqual(way["pressed"]["steps"][:2], [["focus", "report"], ["scroll", "tabs"]])
                self.assertEqual((way["left"]["open"], way["left"]["over_the_report"]), (["score"], "false"))

    def test_no_way_to_the_report_where_there_is_none_or_it_is_open(self):
        self.assertIsNone(self._way_to_report(state="failed")["button"], "a run that failed")
        self.assertIsNone(self._way_to_report(state="failed", artifacts=["scores", "draft"])["button"], "a draft")
        self.assertIsNone(self._way_to_report(artifacts=["scores", "sources"])["button"], "a run without a report")
        # Without a scorecard the page opens on the report itself.
        self.assertEqual(self._way_to_report(artifacts=["report"])["over_the_report"], "true")
        css = (_REPO / "web/static/css/result.css").read_text(encoding="utf-8")
        self.assertIn('.read-report[data-open="true"] { visibility: hidden; }', css)

    def test_numbered_steps_render_as_an_ordered_list_between_neighboring_blocks(self):
        markdown = (
            "Read the evidence first.\n\n"
            "**Next Steps:**\n\n"
            "1. **Review** the patents [P1].\n"
            "2. Ask the regulator.\n"
            "3. Plan the test `carefully`.\n\n"
            "After these steps, compare the evidence.\n\n"
            "- Keep the existing checklist.\n"
        )
        html = self._run(render=markdown)["html"]
        self.assertEqual(
            html,
            '<p>Read the evidence first.</p>\n'
            '<p><strong>Next Steps:</strong></p>\n'
            '<ol><li><strong>Review</strong> the patents '
            '<button type="button" class="cite" data-cite="P1" aria-haspopup="dialog" '
            'aria-expanded="false">[P1]</button>.</li>'
            '<li>Ask the regulator.</li>'
            '<li>Plan the test <code>carefully</code>.</li></ol>\n'
            '<p>After these steps, compare the evidence.</p>\n'
            '<ul><li>Keep the existing checklist.</li></ul>',
        )

    def test_gate_lines_and_years_stay_in_their_original_paragraphs(self):
        markdown = (
            "Market momentum changed\n"
            "2025. The market summary remains one paragraph.\n\n"
            "**Gated Action Plan**:\n\n"
            "1. **Gate 1: Validate target**\n"
            "    - *Action*: Validate the target.\n\n"
            "2. **Gate 2: Confirm the path**\n"
            "    - *Action*: Confirm the path.\n"
        )
        html = self._run(render=markdown)["html"]
        self.assertEqual(
            html,
            '<p>Market momentum changed 2025. The market summary remains one paragraph.</p>\n'
            '<p><strong>Gated Action Plan</strong>:</p>\n'
            '<ol><li><strong>Gate 1: Validate target</strong>'
            '<ul><li><em>Action</em>: Validate the target.</li></ul></li>'
            '<li><strong>Gate 2: Confirm the path</strong>'
            '<ul><li><em>Action</em>: Confirm the path.</li></ul></li></ol>',
        )

    def test_the_reference_list_of_a_delivered_report_is_the_card_index(self):
        markdown = (_REPO / "examples" / "hyperloop.md").read_text(encoding="utf-8")
        index = self._run(markdown=markdown)["index"]
        self.assertEqual(len(index), 22)  # A1-A8, P1-P8, M1-M6
        a4 = index["A4"]
        self.assertTrue(a4["label"].startswith("A Reality Check on Maglev Technology"))
        self.assertIn("IEEE Access", a4["label"])
        self.assertEqual((a4["published"], a4["credibility"]), ("2024-01-01", "high"))
        self.assertEqual(a4["url"], "https://doi.org/10.1109/access.2024.3491904")
        self.assertIsNone(index["M1"]["published"])  # "n.d." is not a date
        self.assertEqual(index["M1"]["credibility"], "low")

    def test_report_and_draft_articles_use_their_saved_output_language(self):
        from academic_agent.report_display import HEADING_TRANSLATIONS

        names = ["English", *HEADING_TRANSLATIONS]
        expected = [
            "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "it", "pt", "ru", "ar", "hi",
        ]
        self.assertEqual(self._run(article_languages=names)["article_languages"], expected)
        for kind, classes in (("report", "prose"), ("draft", "prose prose--draft")):
            with self.subTest(kind=kind):
                self.assertEqual(
                    self._run(run_article={"kind": kind, "output_language": "Arabic"})["run_article"],
                    {"classes": classes, "lang": "ar", "dir": "rtl"},
                )
        for kind, output_language, classes, tag in (
            ("report", "Simplified Chinese", "prose", "zh-CN"),
            ("draft", "French", "prose prose--draft", "fr"),
            ("report", "English", "prose", "en"),
        ):
            with self.subTest(output_language=output_language):
                self.assertEqual(
                    self._run(run_article={"kind": kind, "output_language": output_language})["run_article"],
                    {"classes": classes, "lang": tag, "dir": None},
                )
        for interface_language, tag in (("English", "en"), ("Simplified Chinese", "zh-CN")):
            with self.subTest(interface_language=interface_language):
                self.assertEqual(
                    self._run(nested_article_language="Arabic", language=interface_language)["nested_article_language"],
                    {"article": "ar", "article_dir": "rtl", "summary": tag, "summary_dir": "ltr"},
                )
        for value in (None, "", "Vietnamese", "constructor", "__proto__", "toString"):
            with self.subTest(value=value):
                article = self._run(run_article={"kind": "report", "output_language": value})["run_article"]
                self.assertIsNone(article["lang"])
                self.assertIsNone(article["dir"])

    def test_only_one_readable_followed_source_opens_its_saved_excerpt(self):
        """Issue #526: Show in Sources left its sole readable saved excerpt collapsed."""
        available = self._run(followed_source=[{"text": True, "state": False}])["followed_source"]
        self.assertEqual(available["disclosures"], [True])
        self.assertTrue(available["opened"])

        missing_results = self._run(followed_source=None)["followed_source"]
        self.assertFalse(missing_results["opened"])
        self.assertEqual(missing_results["disclosures"], [])

        for rows in (
            [],
            [{"text": True, "state": False}, {"text": True, "state": False}],
            [{"text": False, "state": True}],
            [{"text": True, "state": True}],
        ):
            with self.subTest(rows=rows):
                unchanged = self._run(followed_source=rows)["followed_source"]
                self.assertFalse(unchanged["opened"])
                self.assertFalse(any(unchanged["disclosures"]))

    def test_a_patent_known_only_by_year_shows_the_year_in_its_citation_card(self):
        from academic_agent import report_display
        from academic_agent.report_display import report_for_display

        note = (
            "Secondary patent aggregator record; verify bibliographic and legal status against the issuing office; "
            "publication year: 2017; legal scope still requires claim review."
        )
        undated = (
            "Secondary patent aggregator record; verify bibliographic and legal status against the issuing office; "
            "legal scope still requires claim review."
        )
        entries = (
            "[P2] A year-only patent - Google Patents. Acme AG. Published: 2017-01-01. Accessed: 2026-10-21. "
            f"Type: patent. Credibility: medium. Rationale: {note}. https://e.test/p2\n\n"
            "[P1] An undated patent - Google Patents. Acme AG. Published: n.d.. Accessed: 2026-10-21. "
            f"Type: patent. Credibility: medium. Rationale: {undated}. https://e.test/p1\n"
        )
        cases = (
            ("English", "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*"),
            ("Simplified Chinese", report_display._LEGENDS["Simplified Chinese"]),
            ("Traditional Chinese", report_display._LEGENDS["Traditional Chinese"]),
        )
        for language, legend in cases:
            with self.subTest(language=language):
                saved = "# Report\n\nText [P1] [P2].\n\n## References\n\n" + legend + "\n\n" + entries
                shown = report_for_display(saved)
                self.assertIn("2017", shown)
                self.assertNotIn("2017-01-01", shown)
                result = self._run(language=language, markdown=shown,
                                   card={"ids": ["P2", "P1"], "markdown": shown})
                self.assertEqual(result["index"]["P2"]["published"], "2017")
                self.assertIsNone(result["index"]["P1"]["published"])
                self.assertIn("2017", result["card_meta"][0])
                self.assertNotIn("2017-01-01", result["card_meta"][0])
                self.assertNotIn("n.d.", result["card_meta"][1])

    def test_the_chinese_display_of_a_reference_list_is_read_too(self):
        from academic_agent.report_display import report_for_display
        shown = report_for_display((_REPO / "examples" / "solid-state-batteries-ev-zh.md").read_text(encoding="utf-8"))
        self.assertIn("可信度：", shown)
        index = self._run(markdown=shown)["index"]
        a1 = index["A1"]
        self.assertTrue(a1["label"].startswith("Configuring solid-state batteries"))
        self.assertNotIn("发布", a1["label"])
        self.assertEqual((a1["published"], a1["credibility"]), ("2021-11-01", "high"))
        self.assertIsNone(index["M1"]["published"])  # 未注明 is not a date
        self.assertEqual(index["M1"]["credibility"], "medium")

    def test_the_traditional_chinese_reference_list_builds_the_same_citation_card_as_simplified(self):
        from academic_agent import report_display
        from academic_agent.report_display import report_for_display

        entries = (
            "[M1] Old market note. Example Firm. Published: 2023-05-01. Accessed: 2026-10-21. "
            "Type: market_report. Credibility: medium. Rationale: Commercial market estimate with "
            "potentially proprietary methodology.. https://e.test/m1\n\n"
            "[A1] Undated paper. Some Journal. Published: n.d.. Accessed: 2026-10-21. "
            "Type: academic_paper. Credibility: high. Rationale: DOI, title, and topic matched; "
            "evidence summary uses Crossref abstract.. https://doi.org/10.1/a1\n"
        )
        zh = report_for_display(
            "# 报告\n\n正文 [M1][A1]。\n\n## References\n\n"
            + report_display._LEGENDS["Simplified Chinese"]
            + "\n\n"
            + entries
        )
        tw = report_for_display(
            "# 報告\n\n正文 [M1][A1]。\n\n## References\n\n"
            + report_display._LEGENDS["Traditional Chinese"]
            + "\n\n"
            + entries
        )
        self.assertIn("發布：2023-05-01 · 存取：2026-10-21", tw)
        self.assertIn("發布：未註明 · 存取：2026-10-21", tw)
        zh_res = self._run(markdown=zh, card={"ids": ["M1", "A1"], "markdown": zh})
        tw_res = self._run(markdown=tw, card={"ids": ["M1", "A1"], "markdown": tw})
        self.assertEqual(tw_res["index"], zh_res["index"])
        self.assertEqual(tw_res["card_meta"], zh_res["card_meta"])
        self.assertEqual(
            (tw_res["index"]["M1"]["published"], tw_res["index"]["M1"]["accessed"],
             tw_res["index"]["M1"]["age"], tw_res["index"]["M1"]["credibility"]),
            ("2023-05-01", "2026-10-21", 3, "medium"),
        )
        self.assertNotIn("發布", tw_res["index"]["M1"]["label"])
        self.assertIsNone(tw_res["index"]["A1"]["published"])
        self.assertEqual(tw_res["index"]["A1"]["credibility"], "high")

    _AGED = ("## References\n\n"
             "[M1] Old hire news. Example News. Published: 2023-05-01. Accessed: 2026-10-21. "
             "Type: reputable_news. Credibility: medium. https://e.test/m1\n\n"
             "[M2] Fresh news. Example News. Published: 2026-03-01. Accessed: 2026-10-21. https://e.test/m2\n\n"
             "[M3] Undated report. Firm. Published: n.d.. Accessed: 2026-10-21. https://e.test/m3\n\n"
             "[A1] Seminal paper. Journal. Published: 2012-01-01. Accessed: 2026-10-21. https://e.test/a1\n")

    def test_an_old_market_source_says_how_old_it_was_when_collected(self):
        index = self._run(markdown=self._AGED)["index"]
        self.assertEqual({k: v["age"] for k, v in index.items()}, {"M1": 3, "M2": None, "M3": None, "A1": None})
        self.assertEqual(index["M1"]["accessed"], "2026-10-21")
        meta = self._run(card={"ids": ["M1", "A1"], "markdown": self._AGED})["card_meta"]
        self.assertEqual(meta[0], "Published 2023-05-01 · Over 3 years old when collected · Credibility medium")
        self.assertNotIn("old when collected", meta[1])

    def test_a_list_in_any_language_gives_the_same_citation_cards(self):
        """#1828: the labels of a list follow its language; what its cards say does not."""
        from academic_agent import report_display
        from academic_agent.report_display import report_for_display

        saved = (
            "# Report\n\nText [A1] [P1] [M1] [M2].\n\n## References\n\n"
            "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*\n\n"
            # "Art:" is the German label for the kind of source, too.
            "[A1] State of the Art: a review. Some Journal. Published: 2024-05-02. Accessed: 2026-10-21. "
            "Type: academic_paper. Credibility: high. Rationale: OpenAlex record. https://doi.org/10.1/a1\n\n"
            "[P1] A year-only patent - Google Patents. Acme AG. Published: 2017-01-01. Accessed: 2026-10-21. "
            "Type: patent. Credibility: medium. Rationale: Secondary patent aggregator record; "
            "publication year: 2017; legal scope still requires claim review. https://e.test/p1\n\n"
            "[M1] Old market note. Example Firm. Published: 2023-05-01. Accessed: 2026-10-21. "
            "Type: market_report. Credibility: low. Rationale: Commercial market estimate. https://e.test/m1\n\n"
            "[M2] Undated page. Example Firm. Published: n.d.. Accessed: 2026-10-21. "
            "Type: other. Credibility: medium. Rationale: A reason. https://e.test/m2\n"
        )

        def cards(language):
            shown = report_for_display(saved, language)
            return shown, self._run(markdown=shown, card={"ids": ["A1", "P1", "M1", "M2"], "markdown": shown})

        _, english = cards("English")
        self.assertEqual(
            [(entry["label"], entry["published"], entry["credibility"]) for entry in english["index"].values()],
            [("State of the Art: a review. Some Journal", "2024-05-02", "high"),
             ("A year-only patent. Acme AG", "2017", "medium"),
             ("Old market note. Example Firm", "2023-05-01", "low"),
             ("Undated page. Example Firm", None, "medium")],
        )
        self.assertNotIn("Published", english["card_meta"][3])
        for language, words in report_display._ENTRY_LABELS.items():
            if language in report_display._CHINESE:
                continue  # needs its own legend; the tests above and below cover it
            with self.subTest(language=language):
                shown, translated = cards(language)
                self.assertIn(words["undated"], shown)
                self.assertNotIn("Credibility:", shown)
                self.assertEqual(translated["index"], english["index"])
                self.assertEqual(translated["card_meta"], english["card_meta"])

    def test_the_chinese_reference_list_gives_the_age_in_chinese(self):
        shown = ("## 参考文献\n\n[M1] 旧新闻。示例新闻。发布：2025-06-01 · 访问：2026-10-21 · "
                 "类型：权威新闻 · 可信度：中。https://e.test/m1\n")
        index = self._run(markdown=shown, language="Simplified Chinese")["index"]
        self.assertEqual((index["M1"]["published"], index["M1"]["accessed"], index["M1"]["age"]),
                         ("2025-06-01", "2026-10-21", 1))
        meta = self._run(card={"ids": ["M1"], "markdown": shown}, language="Simplified Chinese")["card_meta"]
        self.assertIn("收集时已发布超过 1 年", meta[0])

    def test_the_sources_tab_marks_old_market_sources_only(self):
        def row(source_id, published, accessed="2026-10-21"):
            return {"source_id": source_id, "title": f"Title {source_id}", "publisher": "Publisher",
                    "published_date": published, "accessed_date": accessed, "url": f"https://e.test/{source_id}",
                    "evidence_summary": "Saved text.", "summary_source": "search_snippet"}
        sources = {"academic_sources": [row("A1", "2010-01-01")], "patent_sources": [],
                   "market_sources": [row("M1", "2024-08-09"), row("M2", "2026-09-01"), row("M3", None),
                                      row("M4", "2024-08-09", accessed=None)]}
        self.assertEqual(self._run(sources=sources)["ages"],
                         [[], ["Over 2 years old when collected"], [], [], []])

    def test_the_sources_tab_shows_an_individual_inventor_in_the_interface_language(self):
        def row(source_id, publisher):
            return {"source_id": source_id, "title": f"Title {source_id}", "publisher": publisher,
                    "published_date": None, "accessed_date": "2026-12-13", "url": f"https://e.test/{source_id}",
                    "evidence_summary": "Saved text.", "summary_source": "search_snippet"}
        sources = {"academic_sources": [],
                   "patent_sources": [row("P5", "Individual inventor: A; B"), row("P6", "Individual inventor")],
                   "market_sources": []}
        self.assertEqual(self._run(sources=sources, language="Simplified Chinese")["publishers"],
                         [["个人发明人：A; B"], ["个人发明人"]])
        self.assertEqual(self._run(sources=sources, language="English")["publishers"],
                         [["Individual inventor: A; B"], ["Individual inventor"]])

    def test_the_sources_tab_shows_no_database_as_an_academic_sources_publisher(self):
        # The database a paper was found in is saved as its publisher when the
        # record names no venue; the tab shows only the year then (#1090).
        def row(source_id, publisher):
            return {"source_id": source_id, "title": f"Title {source_id}", "publisher": publisher,
                    "published_date": "2025-03-01", "accessed_date": "2026-12-15",
                    "url": f"https://e.test/{source_id}", "evidence_summary": "Saved text.",
                    "summary_source": "abstract"}
        sources = {"academic_sources": [row("A1", "Semantic Scholar"), row("A2", "OpenAlex"),
                                        row("A3", "Remote Sensing"), row("A4", "OpenAlex Press")],
                   "patent_sources": [row("P1", "OpenAlex")],
                   "market_sources": [row("M1", "Semantic Scholar")]}
        for language in ("English", "Simplified Chinese"):
            with self.subTest(language=language):
                self.assertEqual(self._run(sources=sources, language=language)["publishers"],
                                 [["2025"], ["2025"], ["Remote Sensing · 2025"], ["OpenAlex Press · 2025"],
                                  ["OpenAlex · 2025"], ["Semantic Scholar · 2025"]])

    def test_prose_citations_are_not_mistaken_for_references(self):
        index = self._run(markdown="Efficiency rose [A1].\n\n## References\n\n[A1] Title. Venue. Published: 2021-05-01. https://e.test/a")["index"]
        self.assertEqual(list(index), ["A1"])

    def test_a_non_http_link_is_not_offered(self):
        index = self._run(markdown="[A1] Title. Published: 2021. javascript:alert(1)")["index"]
        self.assertIsNone(index["A1"]["url"])

    def test_the_card_link_keeps_the_parentheses_that_belong_to_the_url(self):
        markdown = "\n".join([
            "[A1] Pilot. Published: 2021. https://example.test/pilot_(experiment)",
            "[A2] Pilot. Published: 2021. https://example.test/pilot_(experiment).",
            "[A3] Pilot. Published: 2021. (https://example.test/pilot_(experiment)).",
            "[A4] Plain. Published: 2021. (https://example.test/plain).",
            "[A5] Plain. Published: 2021. https://example.test/plain),;",
        ])
        shown = self._run(markdown=markdown, card={"ids": ["A1", "A2", "A3", "A4", "A5"], "markdown": markdown})
        whole, plain = "https://example.test/pilot_(experiment)", "https://example.test/plain"
        self.assertEqual(shown["card_links"], [whole, whole, whole, plain, plain])
        self.assertEqual([entry["url"] for entry in shown["index"].values()], shown["card_links"])

    def test_a_url_the_safety_check_refuses_is_not_offered_with_its_parentheses_kept(self):
        refused = "[A1] Pilot. Published: 2021. https://user:secret@example.test/pilot_(experiment)."
        self.assertEqual(self._run(card={"ids": ["A1"], "markdown": refused})["card_links"], [])

    def test_uploaded_paper_card_has_no_open_source_link_while_real_doi_card_keeps_it(self):
        from academic_agent.report_display import report_for_display

        note = (
            "Uploaded paper; document identity and claim support have not been independently checked. "
            "The document text carries no DOI or arXiv identifier and arXiv lists no record with this title. "
            "The identifier shown is an upload placeholder, not a registered DOI."
        )
        entries = (
            "[A1] Solid Electrolyte Study. Kim et al.. Published: 2024-05-01. Accessed: 2026-12-27. "
            f"Type: academic_paper. Credibility: medium. Rationale: {note}. "
            "https://doi.org/10.0000/uploaded-a93f17cc55\n\n"
            "[A2] Real DOI Paper. Some Journal. Published: 2024-05-01. Accessed: 2026-12-27. "
            "Type: academic_paper. Credibility: high. Rationale: OpenAlex record. "
            "https://doi.org/10.1234/uploaded-x\n"
        )
        cases = (
            ("English", "*Reference codes: **A** = Academic paper*",
             "Published 2024-05-01 · Credibility medium"),
            ("Simplified Chinese", "*文献编码说明：**A** = 学术论文*", "2024-05-01"),
        )
        for language, legend, meta_part in cases:
            with self.subTest(language=language):
                shown = report_for_display("# Report\n\nText [A1] [A2].\n\n## References\n\n" + legend + "\n\n" + entries)
                uploaded = self._run(language=language, markdown=shown, card={"ids": ["A1"], "markdown": shown})
                self.assertIsNone(uploaded["index"]["A1"]["url"])
                self.assertEqual(uploaded["index"]["A1"]["label"], "Solid Electrolyte Study. Kim et al")
                self.assertIn(meta_part, uploaded["card_meta"][0])
                self.assertEqual(uploaded["card_links"], [])

                real = self._run(language=language, card={"ids": ["A2"], "markdown": shown})
                self.assertEqual(real["card_links"], ["https://doi.org/10.1234/uploaded-x"])

    def test_each_score_says_why_and_on_what(self):
        scores = {"overall_score": 41.9, "trl_score": 4, "mrl_score": 1, "patent_strength": 2,
                  "market_accessibility": 2.5, "evidence_confidence": 3,
                  "trl_rationale": "Component validation only.", "trl_source_ids": ["A2", "M3", "not-an-id"],
                  "mrl_rationale": "No manufacturing line.", "mrl_source_ids": []}
        why = self._run(scores=scores)["why"]
        self.assertEqual([w["summary"] for w in why], ["Why TRL 4 (score 4 / 9)", "Why 1 / 10"])
        self.assertEqual(why[0]["rationale"], "Component validation only.")
        self.assertEqual(why[0]["sources_label"], "Based on: ")
        self.assertEqual(why[0]["cites"], ["A2 M3"])
        self.assertIsNone(why[1]["sources_label"])
        self.assertEqual(why[1]["cites"], [])
        zh_why = self._run(scores=scores, language="Simplified Chinese")["why"]
        self.assertEqual(zh_why[0]["sources_label"], "依据：")

    def test_the_scorecard_names_the_profile_behind_its_weights(self):
        scores = {"overall_score": 67.1, "market_accessibility": 3}
        cases = (
            ({"weight_profile": "industrial"}, "English", "Scoring profile: Industrial"),
            ({"weight_profile": "biomedical"}, "Simplified Chinese", "评分所用的领域：生物医药"),
            ({"weight_profile": "nautical"}, "English", None),
            ({}, "English", None),
            (None, "English", None),
        )
        for sources, language, line in cases:
            with self.subTest(sources=sources, language=language):
                out = self._run(scores=scores, sources_for_scorecard=sources, language=language)
                self.assertEqual(out["scorecard_profile"], line)

    def test_a_run_without_a_cap_record_says_so_rather_than_unreadable(self):
        """A run from before the receipt existed never wrote one. "Record
        unreadable" read as a fault; a damaged record still says unreadable."""
        caveat = self._run(scores={"overall_score": 50, "market_accessibility": 3})["caveat"]
        self.assertEqual((caveat["tag"], caveat["open"]), ("DETAILS", False))
        self.assertEqual(caveat["title"], "Market comparison: not assessed")
        self.assertEqual(caveat["status"], "No adjustment record for this run")
        damaged = self._run(scores={"overall_score": 50, "market_accessibility": 3,
                                    "market_cap_audit": {"version": "legacy-market-cap-audit-v1"}})["caveat"]
        self.assertEqual(damaged["status"], "Adjustment record unreadable")

    # The scores a 2026-10-23 production run delivered: the cap moved 4 -> 3.5.
    _CAPPED = {"overall_score": 71.3, "trl_score": 7, "mrl_score": 7.5, "patent_strength": 3,
               "market_accessibility": 3.5, "evidence_confidence": 3.5,
               "market_uncertainty": "high (91× spread: 0.058–5.3 bn USD)",
               "market_cap_audit": {"version": "legacy-market-cap-audit-v1", "pre_cap_score": 4.0,
                                    "post_cap_score": 3.5, "cap": 3.5, "triggered": True, "applied": True,
                                    "deduction": 0.5, "reason": "legacy_untyped_spread_gt_5"}}

    def test_a_cap_that_moved_the_score_is_one_plain_line_with_the_receipt_folded(self):
        """It used to open, putting the legacy-rule wording above the risks on
        the runs a reader worries about most. Folded, the summary still says
        that comparability was not assessed (the title), that the score moved
        and why (the status). The receipt is still there, one click away."""
        caveat = self._run(scores=self._CAPPED)["caveat"]
        self.assertEqual((caveat["tag"], caveat["open"], caveat["receipt"]), ("DETAILS", False, True))
        self.assertEqual(caveat["title"], "Market comparison: not assessed")
        self.assertEqual(caveat["status"],
                         "Capped at 3.5 / 5 (was 4): the market figures in the sources differ by more than 5×")
        # The untyped amounts behind the legacy flag never appear as USD sizes.
        self.assertNotIn("USD", caveat["status"])
        zh = self._run(scores=self._CAPPED, language="Simplified Chinese")["caveat"]
        self.assertEqual(zh["title"], "市场估值可比性：未核实")
        self.assertEqual(zh["status"], "市场分数封顶为 3.5 / 5（原为 4）：来源中的市场相关数字相差超过 5 倍")
        # Unfolded, the receipt says why in a reader's words. What it must
        # still say (docs/results-2026-09-11-market-score-delivery-disclosure.md):
        # the figures may not measure the same thing, so the spread is not a
        # verified disagreement; and it never sizes them in a currency.
        why = ("Why: the market figures collected differ by more than 5×. They may not measure the same thing "
               "(metric, currency, year or scope), so this is not a verified disagreement between sources.")
        self.assertTrue(caveat["receipt_text"].endswith("The cap reduced the score. " + why), caveat["receipt_text"])
        self.assertEqual(caveat["receipt_text"],
                         "Recorded market score before / after cap: 4 → 3.5 / 5. "
                         "Actual deduction (market-scale points): 0.5. The cap reduced the score. " + why)
        self.assertEqual(zh["receipt_text"],
                         "记录的市场分数（封顶前 / 后）：4 → 3.5 / 5。实际扣分（市场维度分值）：0.5。本次封顶降低了分数。"
                         "原因：收集到的市场相关数字相差 5 倍以上。它们的口径可能不同（指标、币种、年份或范围），所以这不是已核实的分歧。")
        for text in (caveat["receipt_text"], zh["receipt_text"]):
            self.assertNotRegex(text, r"USD|legacy|untyped|旧版|未分类")

    @staticmethod
    def _unchanged_cap_scores():
        audit = {"version": "legacy-market-cap-audit-v1", "pre_cap_score": 2.5, "post_cap_score": 2.5,
                 "cap": 3.5, "triggered": True, "applied": False, "deduction": 0,
                 "reason": "legacy_untyped_spread_gt_5"}
        triggered = {"overall_score": 50.0, "market_accessibility": 2.5,
                     "market_uncertainty": "high (10× spread: 0.0068–0.0696 bn USD)", "market_cap_audit": audit}
        quiet = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None,
                 "market_cap_audit": {**audit, "triggered": False, "reason": "legacy_cap_not_triggered"}}
        return triggered, quiet

    def test_a_cap_that_changed_nothing_is_one_sentence_and_its_reason(self):
        """Production, 2026-12-08: a 2.5 / 5 market score under a triggered
        cap read "2.5 → 2.5 / 5. Actual deduction: 0. The cap did not reduce
        the score." and joined the Chinese labels with ASCII ": " and ". "."""
        triggered, quiet = self._unchanged_cap_scores()
        en = self._run(scores=triggered)["caveat"]["receipt_text"]
        self.assertEqual(en, "The cap did not change the market score (2.5 / 5). The market figures collected differ "
                             "by more than 5×, which limits the score to 3.5 / 5, and it was already within that. "
                             "The figures may be different years of one forecast, or measure different things, "
                             "rather than sources that disagree.")
        zh = self._run(scores=triggered, language="Simplified Chinese")["caveat"]["receipt_text"]
        self.assertEqual(zh, "封顶没有改变市场分数（2.5 / 5）。收集到的市场相关数字相差 5 倍以上，这会把分数限制在 3.5 / 5 以内，"
                             "而原分数本来就在这一范围内。这些数字可能是同一份预测中不同年份的数值，或口径不同，并不一定是来源之间的分歧。")
        self.assertEqual(self._run(scores=quiet)["caveat"]["receipt_text"],
                         "The cap did not change the market score (2.5 / 5). "
                         "The figures collected did not trigger the cap. This does not mean the sources agree.")
        zh_quiet = self._run(scores=quiet, language="Simplified Chinese")["caveat"]["receipt_text"]
        self.assertEqual(zh_quiet, "封顶没有改变市场分数（2.5 / 5）。收集到的数字没有触发封顶。这不代表来源一致。")
        for text in (en, zh, zh_quiet):
            self.assertNotRegex(text, r"→|deduction|扣分|USD|legacy|旧版")
        for text in (zh, zh_quiet):
            self.assertNotRegex(text, r"[:.] ")

    def test_cap_reason_when_no_market_size_is_listed(self):
        """A budget can trigger the cap without being a market size (#1931)."""
        triggered, quiet = self._unchanged_cap_scores()
        budget = _market(("Agency programme", "The bill would authorize $105 million for fiscal year 2026.", "A"))
        figure = _market(("Cell Therapy Market", "USD 2 billion in 2025", "B"))
        cases = (
            (quiet, "No market-size figure was found, so there was nothing to compare.",
             "没有找到市场规模数字，所以没有可以比较的内容。"),
            (self._CAPPED,
             "Why: amounts in the market sources differ by more than 5×. None of them is listed above as a market size. "
             "They may be budgets, prices or contracts, so this is not a verified disagreement between sources.",
             "原因：市场来源里的金额相差 5 倍以上，但上面没有把它们列为市场规模。"
             "它们可能是预算、价格或合同金额，所以这不是已核实的分歧。"),
            (triggered,
             "Amounts in the market sources differ by more than 5×, which limits the score to 3.5 / 5, and it was "
             "already within that. None of them is listed above as a market size: they may be budgets, prices or contracts.",
             "市场来源里的金额相差 5 倍以上，这会把分数限制在 3.5 / 5 以内，而原分数本来就在这一范围内。"
             "上面没有把它们列为市场规模：它们可能是预算、价格或合同金额。"),
        )
        for scores, en, zh in cases:
            for language, reason in (("English", en), ("Simplified Chinese", zh)):
                with self.subTest(language=language, reason=reason):
                    args = {"scores": scores, "language": language}
                    shown = self._run(**args, sources_for_scorecard=budget)
                    self.assertEqual(shown["market_block"]["figures"], "0")
                    receipt = shown["caveat"]["receipt_text"]
                    self.assertTrue(receipt.endswith(reason), receipt)
                    # The existing wording is pinned above for runs without a sources artifact.
                    original = self._run(**args)["caveat"]["receipt_text"]
                    for sources in (figure, {"market_sources": "unreadable"}):
                        other = self._run(**args, sources_for_scorecard=sources)
                        self.assertEqual(other["caveat"]["receipt_text"], original)

    def test_the_scope_line_is_a_sentence_with_the_codes_kept_aside(self):
        gate = {"mode": "orientation", "go_no_go_allowed": False,
                "threshold_provenance": {"status": "not_established"}}
        scope = self._run(gate=gate)["scope"]
        self.assertEqual(scope["codes"], 0)
        self.assertEqual(scope["mode"], "orientation")
        self.assertIn("orientation brief", scope["text"][0])
        self.assertIn("analyst's proposals", scope["text"][0])
        zh = self._run(gate=gate, language="Simplified Chinese")["scope"]
        self.assertIn("方向性简报", zh["text"][0])

    def test_the_scope_line_joins_its_sentences_as_the_language_writes_them(self):
        gate = {"mode": "decision_support", "go_no_go_allowed": True,
                "threshold_provenance": {"status": "user_supplied_unapproved"}}
        zh = self._run(gate=gate, language="Simplified Chinese")["scope"]
        self.assertIn("决策支持：已提供的决策场景允许针对该决策者给出 GO / NO-GO，结论仍以引用证据为准。"
                      "已提供成功标准，但未经决策者确认。", zh["text"])
        en = self._run(gate=gate)["scope"]["text"]
        self.assertTrue(any(". Success criteria" in line for line in en), en)

    def test_no_code_reaches_the_scope_block_outside_its_data_attributes(self):
        modes = ("orientation", "decision_context_incomplete", "decision_support")
        provenances = ("not_established", "user_supplied_unapproved", "owner_approved")
        for language in ("English", "Simplified Chinese"):
            for mode in modes:
                for provenance in provenances:
                    gate = {"mode": mode, "go_no_go_allowed": mode == "decision_support",
                            "threshold_provenance": {"status": provenance}}
                    with self.subTest(language=language, mode=mode, provenance=provenance):
                        scope = self._run(gate=gate, language=language)["scope"]
                        self.assertEqual((scope["mode"], scope["provenance"]), (mode, provenance))
                        self.assertTrue(scope["said"])
                        for said in scope["said"]:
                            # Every code but "orientation" is snake_case; that
                            # one is also an English word, so only Chinese can
                            # tell it apart from the sentence.
                            self.assertNotRegex(said, r"[a-z]+(?:_[a-z]+)+")
                            if language != "English":
                                self.assertNotIn("orientation", said)

    # ── Reader feedback ───────────────────────────────────────────────────

    def test_an_unanswered_report_asks_one_question_and_holds_the_second(self):
        view = self._run(feedback={"recorded": False})["feedback"]
        self.assertEqual(view["recorded"], "false")
        self.assertEqual(view["title"], "Did this report change how you see the decision?")
        self.assertEqual([a["text"] for a in view["answers"]], ["Yes", "No", "Not sure"])
        self.assertTrue(all(a["pressed"] == "false" for a in view["answers"]))
        self.assertTrue(view["parts_hidden"])
        self.assertIn("nothing else is collected", view["status"])
        self.assertEqual(view["status_role"], "status")
        self.assertEqual(view["status_live"], "polite")
        self.assertTrue(view["title_id"])
        self.assertTrue(view["parts_label_id"])
        self.assertNotEqual(view["title_id"], view["parts_label_id"])
        self.assertEqual(view["choices_group"], {"role": "group", "labelled_by": view["title_id"]})
        self.assertEqual(view["parts_group"], {"role": "group", "labelled_by": view["parts_label_id"]})

    def test_a_recorded_answer_is_shown_as_pressed_with_the_part_question(self):
        view = self._run(feedback={"recorded": True, "changed_view": "no", "part": "sources",
                                   "recorded_at": "2026-10-24T10:00:00+00:00"})["feedback"]
        self.assertEqual(view["recorded"], "true")
        self.assertEqual([a["pressed"] for a in view["answers"]], ["false", "true", "false"])
        self.assertFalse(view["parts_hidden"])
        self.assertEqual([p["text"] for p in view["parts"]], ["Scorecard", "Report", "Sources", "Automated checks"])
        self.assertEqual([p["pressed"] for p in view["parts"]], ["false", "false", "true", "false"])
        self.assertEqual(view["status"], "Recorded with this run. Click another answer to change it.")

    def test_a_failed_save_keeps_the_answer_and_says_so(self):
        view = self._run(feedback={"recorded": True, "changed_view": "yes", "part": None, "failed": True})["feedback"]
        self.assertEqual([a["pressed"] for a in view["answers"]], ["true", "false", "false"])
        self.assertEqual(view["status"], "Your answer could not be saved. Try again.")

    def test_the_question_reads_in_chinese(self):
        view = self._run(feedback={"recorded": False}, language="Simplified Chinese")["feedback"]
        self.assertEqual(view["title"], "这份报告改变了你对这项决策的看法吗？")
        self.assertEqual([a["text"] for a in view["answers"]], ["改变了", "没有", "说不准"])

    def test_report_quotes_outside_article_carry_report_language(self):
        brief_data = {
            "overall": 68.5,
            "band": {"name": "Promising", "tone": "warn"},
            "trl": "TRL 5",
            "mrl": None,
            "strongest": None,
            "strongestTied": [],
            "weakest": None,
            "weakestTied": [],
            "summary": "中文摘要。",
            "summaryWhole": None,
            "evidence": None,
            "risk": "主要风险 [M1]",
            "next": "下一步建议",
            "nextWhole": None,
            "decided": False,
            "changers": [{"key": "brief_change_report", "text": "证据局限"}],
        }
        scores = {
            "overall_score": 68.5,
            "trl_score": 5,
            "trl_rationale": "已在相关环境中完成中试验证",
            "key_risks": ["关键风险 [M1]"],
            "key_opportunities": [],
        }
        verdict_view = {
            "state": "stated",
            "asked": [],
            "verdict": "conditional",
            "shown": "建议有条件推进",
            "whole": "建议有条件推进",
            "items": ["补充临床数据"],
            "ordered": False,
            "listed": None,
            "section": None,
            "needle": None,
        }
        zh = self._run(report_lang_parts={
            "report_lang": "zh-CN", "scores": scores, "brief_data": brief_data, "verdict_view": verdict_view,
        })["report_lang_parts"]
        self.assertEqual(zh["summary_q"]["lang"], "zh-CN")
        self.assertEqual(zh["risk_span"]["lang"], "zh-CN")
        self.assertEqual(zh["next_span"]["lang"], "zh-CN")
        self.assertEqual(zh["changer_q_langs"], ["zh-CN"])
        self.assertEqual(zh["note_span"]["lang"], "zh-CN")
        self.assertEqual(zh["note_chip"], {"lang": "en", "dir": "ltr"})
        self.assertEqual(zh["verdict_langs"], ["zh-CN", "zh-CN"])
        # Interface labels and "none" lines stay without report lang.
        self.assertTrue(all(lang == "" for lang in zh["empty_langs"]))
        self.assertTrue(all(lang == "" for lang in zh["brief_label_langs"]))
        self.assertEqual(zh["note_title_lang"], "")
        # A dimension's explanation is the report's words (#788); the "Why" line
        # and the TRL level read under it are the interface's.
        self.assertEqual(zh["rationale"]["lang"], "zh-CN")
        self.assertEqual(zh["why_summary_lang"], "")
        self.assertEqual(zh["level_lang"], "")
        self.assertTrue(all(lang == "" for lang in zh["verdict_label_langs"]))
        # Unknown report language adds nothing.
        unknown = self._run(report_lang_parts={
            "report_lang": None, "scores": scores, "brief_data": brief_data, "verdict_view": verdict_view,
        })["report_lang_parts"]
        self.assertEqual(unknown["summary_q"]["lang"], "")
        self.assertEqual(unknown["risk_span"]["lang"], "")
        self.assertEqual(unknown["note_span"]["lang"], "")
        self.assertEqual(unknown["rationale"], {"lang": "", "dir": ""})
        self.assertEqual(unknown["verdict_langs"], ["", ""])
        # Arabic report quotes also carry dir="rtl", while citation chips stay ltr.
        ar = self._run(report_lang_parts={
            "report_lang": "ar", "scores": scores, "brief_data": brief_data, "verdict_view": verdict_view,
        })["report_lang_parts"]
        self.assertEqual(ar["summary_q"], {"lang": "ar", "dir": "rtl"})
        self.assertEqual(ar["note_span"], {"lang": "ar", "dir": "rtl"})
        self.assertEqual(ar["rationale"], {"lang": "ar", "dir": "rtl"})
        self.assertEqual(ar["note_chip"], {"lang": "en", "dir": "ltr"})
        self.assertEqual(ar["verdict_dirs"], ["rtl", "rtl"])

    def _step_parts(self, route, verdict):
        report = ("# Report\n\n## Executive Summary\n\nShort.\n\n## Commercialization Opportunities\n\n"
                  f"- **Primary commercialization route:** {route}\n")
        return self._run(language="Simplified Chinese", step_parts={
            "scores": _SCORES, "markdown": report, "sources": _SOURCES, "progress": _ASKED, "report_lang": "ar",
            "conclusion": {"state": "stated", "verdict": verdict}})["step_parts"]

    def test_the_words_before_a_deferred_route_are_not_in_the_reports_language(self):
        lead = "如果决定推进，首选路线是："
        route = "ترخيص التقنية لشركة مصنعة للوحدات."
        shown = self._step_parts(route, "defer")
        self.assertEqual(shown["next"], lead + route, "the step is still one text for whoever reads it whole")
        self.assertEqual(shown["before"], [["brief__lead", "", "", lead], ["brief__text", "ar", "rtl", route]])
        # A long route: one press completes the report's words and leaves the page's.
        long = "ترخيص التقنية لشركة مصنعة للوحدات " * 12 + "في السوق."
        cut = self._step_parts(long, "defer")
        self.assertEqual(cut["next_whole"], lead + long)
        (own, words, button), (own_after, words_after, _) = cut["before"], cut["after"]
        self.assertEqual((own, own_after), (["brief__lead", "", "", lead],) * 2)
        self.assertEqual(words[:3], ["brief__text", "ar", "rtl"])
        self.assertTrue(words[3].endswith("…") and long.startswith(words[3][:-1]))
        self.assertEqual(words_after, ["brief__text", "ar", "rtl", long])
        self.assertEqual(button[:3], ["brief__expand", "", ""])
        # A step with no words of the page before it is one piece, as it was.
        plain = self._step_parts(route, "go")
        self.assertEqual(plain["before"], [["brief__text", "ar", "rtl", route]])

    def test_scorecard_source_ids_open_their_sources_and_unknown_ids_stay_text(self):
        """#872: the reasons were one plain string, so "(A2)" opened nothing
        there while the same id was a button in the report."""
        registry = {"academic_sources": [{"source_id": "A2"}], "patent_sources": [{"source_id": "P4"}],
                    "market_sources": [{"source_id": "M1"}]}
        scores = {
            "overall_score": 61.0, "trl_score": 5, "mrl_score": 4, "patent_strength": 3,
            "market_accessibility": 2.5, "evidence_confidence": 3,
            "patent_rationale": "Two families cover the method (A2).",
            "market_rationale": "专利与市场均有支撑（P4，M1）。",
            "evidence_rationale": "One review is cited (A99).",
            "key_risks": ["Costs are unproven (A99, M1)."],
            "key_opportunities": ["A pilot line exists [A2]."],
        }
        seen = self._run(scorecard_cites={"scores": scores, "sources": registry})["scorecard_cites"]
        self.assertEqual(seen["reasons"], [
            ["Two families cover the method ", {"cite": "A2"}, "."],
            ["专利与市场均有支撑", {"cite": "P4 M1"}, "。"],
            ["One review is cited (A99)."],
        ])
        # A marker's unknown id is dropped from its chip; the known one still opens.
        self.assertEqual(seen["notes"], [["Costs are unproven ", {"cite": "M1"}, "."],
                                         ["A pilot line exists ", {"cite": "A2"}, "."]])
        # The landing's copy draws its bars and offers no button that opens nothing.
        self.assertEqual(seen["summary_bars"], 5)
        self.assertEqual(seen["summary_cites"], 0)
        # Without a registry (a sample page) every marker is still a chip, as before.
        bare = self._run(scorecard_cites={"scores": scores, "sources": None})["scorecard_cites"]
        self.assertEqual(bare["reasons"][2], ["One review is cited ", {"cite": "A99"}, "."])

    def test_citations_with_other_separators_and_ranges_are_one_button(self):
        """#1776: "(A1، A2)", "（A1・A2）" and "(P1–P8)" stayed plain text."""
        registry = {"academic_sources": [{"source_id": f"A{n}"} for n in range(1, 4)],
                    "patent_sources": [{"source_id": f"P{n}"} for n in range(1, 42) if n != 6],
                    "market_sources": [{"source_id": "M3"}]}
        chips = {
            "(A1, A2)": "A1 A2",
            "（A1、A2）": "A1 A2",
            "(A1، A2، A3)": "A1 A2 A3",
            "（A1・A2・M3）": "A1 A2 M3",
            "(P1–P4)": "P1 P2 P3 P4",
            "（P1〜P4）": "P1 P2 P3 P4",
            "[P1—P4]": "P1 P2 P3 P4",
            "(P1 - P4)": "P1 P2 P3 P4",
            "(P1~P2)": "P1 P2",
            "(A2, P1–P3; M3)": "A2 P1 P2 P3 M3",
            # P6 isn't in the registry, so the button leaves it out.
            "(P5–P7)": "P5 P7",
            "(P2–P41)": " ".join(f"P{n}" for n in range(2, 42) if n != 6),
        }
        # Two kinds, a last number that isn't larger, 41 codes, and a list with one of these.
        text_only = ["(A1–P3)", "(P4–P1)", "(P2–P2)", "(P1–P41)", "(A1, P4–P1)", "(A8–A9)"]
        written = [*chips, *text_only]
        scores = {"overall_score": 61.0, "trl_score": 5, "mrl_score": 4, "patent_strength": 3,
                  "market_accessibility": 2.5, "evidence_confidence": 3,
                  "key_risks": [f"Costs are unproven {group}." for group in written]}
        notes = self._run(scorecard_cites={"scores": scores, "sources": registry})["scorecard_cites"]["notes"]
        self.assertEqual(dict(zip(written, notes, strict=True)), {
            **{group: ["Costs are unproven ", {"cite": ids}, "."] for group, ids in chips.items()},
            **{group: [f"Costs are unproven {group}."] for group in text_only},
        })

    def test_a_quoted_range_stays_as_the_report_wrote_it(self):
        quoted = {
            "Patents cover it (P1–P4).": "Patents cover it (P1–P4).",
            "特許で保護（P1〜P8、A1）。": "特許で保護（P1〜P8、A1）。",
            "Two papers (A1، A2).": "Two papers (A1، A2).",
            "Three papers (A1・A2・A3).": "Three papers [A1–A3].",
        }
        self.assertEqual(self._run(short_citations=list(quoted))["short_citations"], list(quoted.values()))

    def test_a_support_label_without_permission_is_not_upgraded(self):
        gate = {"mode": "decision_support", "go_no_go_allowed": False,
                "threshold_provenance": {"status": "owner_approved"}}
        text = self._run(gate=gate)["scope"]["text"][0]
        self.assertIn("is not assessed", text)
        self.assertNotIn("allows a GO / NO-GO", text)

    def test_brief_step_card_label_names_gate_route_or_step(self):
        """#1222: the brief card labels a gate, a preferred route, or a first step."""
        from academic_agent.decision_verdict import find_verdict
        from academic_agent.report_display import report_for_display
        from api import samples

        perov_md = report_for_display(samples.read_sample("perovskite-silicon-tandem"))
        perov_verdict = find_verdict(perov_md).get("verdict")
        perov = self._run(brief={
            "scores": samples.read_sample_scores("perovskite-silicon-tandem"),
            "markdown": perov_md,
            "conclusion": {"state": "stated", "verdict": perov_verdict},
        })
        self.assertEqual(perov["brief_view"]["labels"]["next"], "First thing to settle")
        perov_zh = self._run(language="Simplified Chinese", brief={
            "scores": samples.read_sample_scores("perovskite-silicon-tandem"),
            "markdown": perov_md,
            "conclusion": {"state": "stated", "verdict": perov_verdict},
        })
        self.assertEqual(perov_zh["brief_view"]["labels"]["next"], "先要确认的事")

        robo_md = report_for_display(samples.read_sample("robotic-assisted-surgery"))
        robo = self._run(brief={
            "scores": samples.read_sample_scores("robotic-assisted-surgery"),
            "markdown": robo_md,
        })
        self.assertEqual(robo["brief_view"]["labels"]["next"], "Preferred route")

        route_md = (
            "# Academic Commercialization Assessment: x\n\n"
            "## Executive Summary\n\nPilot lines exist [A1].\n\n"
            "## 5. Commercialization Opportunities & Recommendations\n\n"
            "- **Primary commercialization route:** License to a module maker [A1].\n"
        )
        scores = samples.read_sample_scores("robotic-assisted-surgery")
        deferred = self._run(brief={
            "scores": scores,
            "markdown": route_md,
            "conclusion": {"state": "stated", "verdict": "defer"},
        })
        self.assertEqual(deferred["brief_view"]["labels"]["next"], "First recommended step")
        self.assertTrue(deferred["brief"]["next"].startswith("If the decision is to proceed"))


def _market(*rows):
    """A sources artifact with the given market rows (title, summary, publisher)."""
    return {"market_sources": [
        {"source_id": f"M{i + 1}", "title": title, "evidence_summary": summary, "publisher": publisher,
         "url": "https://m.example/x", "source_type": "market_report"}
        for i, (title, summary, publisher) in enumerate(rows)]}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class MarketEstimatesTests(unittest.TestCase):
    """Market-size figures are listed under the market their own source names.

    Measured on 181 saved runs before this was written: pooling every figure
    gave a median 157x spread, and the same title-scope and year still differ
    7x between firms. So the block is a reading aid: what each number is, who
    said it, for which year. It compares nothing across markets and leaves the
    score alone."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    def test_spelling_and_plural_variants_of_one_market_are_one_group_named_by_the_first(self):
        found = self._run(estimates=_market(
            ("CAR T-cell Therapy Market Size Report, 2026-2033", "valued at $5.8 billion in 2025", "Grandviewresearch"),
            ("CAR-T Cell Therapies Market to reach USD 42.61 billion by 2035", "USD 12.88 billion in 2025", "Yahoo"),
            ("Solid State Battery Market", "$1.6 billion in 2025", "Fortune"),
            ("Solid-State Battery Market Size", "USD 0.26 billion in 2025", "Sns"),
        ))["estimates"]
        self.assertEqual([g["label"] for g in found["groups"]], ["CAR T-cell Therapy", "Solid State Battery"])
        self.assertEqual(found["groups"][0]["ids"], ["M1:2025", "M2:2025", "M2:2035"])
        self.assertEqual((found["scopes"], found["firms"]), (2, 4))

    def test_a_figure_repeated_in_one_summary_is_listed_once_with_its_own_year(self):
        found = self._run(estimates=_market(
            ("Hard Carbon Anode Materials Market", "valued at USD 500 million in 2024, growing from USD 500 million "
             "in 2025 to USD 1.2 billion by 2033", "Futuremarketinsights"),
        ))["estimates"]
        self.assertEqual([(r["figure"], r["year"]) for r in found["rows"]],
                         [("USD 500 million", "2024"), ("USD 1.2 billion", "2033")])

    def _listed(self, *rows):
        found = self._run(estimates=_market(*rows))["estimates"]
        return [(r["figure"], r["year"]) for r in found["rows"]]

    def test_a_market_size_only_in_the_title_is_listed_with_the_year_behind_it(self):
        summary = "The report covers segments, regions and companies."
        for title, expected in (
            ("Clean Hydrogen Market Size, Share: USD 76.3 Bn Forecast by 2035", [("USD 76.3 Bn", "2035")]),
            ("Seed Treatment Market to Reach US$19.97 Billion by 2035 as BASF's", [("US$19.97 Billion", "2035")]),
            # The year of the report is not the year of the amount.
            ("HVDC Transmission Industry Report 2025 - Global $19 Bn Market Trends", [("$19 Bn", None)]),
            ("Solid-State Battery Market 2025: USD 1.6 Billion, Outlook 2033", [("USD 1.6 Billion", None)]),
            # A year behind the next amount is that amount's.
            ("Solid-State Battery Market to Grow from USD 1.6 Billion to USD 9.4 Billion by 2033",
             [("USD 1.6 Billion", None), ("USD 9.4 Billion", "2033")]),
            # No market in the title, or an amount that is no market size.
            ("Battery sales to reach USD 9.4 billion by 2033", []),
            ("Battery maker raises USD 20 million for its solid-state battery market entry", []),
        ):
            with self.subTest(title=title):
                self.assertEqual(self._listed((title, summary, "A")), expected)

    def test_a_title_that_repeats_an_amount_of_the_text_adds_no_row(self):
        for title in ("Clean Hydrogen Market to Hit USD 76.3 Bn by 2035",
                      "Clean Hydrogen Market to Hit USD 76 Bn by 2035"):
            with self.subTest(title=title):
                self.assertEqual(self._listed((title, "It may reach USD 76.3 billion by 2035.", "A")),
                                 [("USD 76.3 billion", "2035")])

    def test_a_figure_and_its_rounded_form_in_one_source_are_listed_once(self):
        title = "Clean Hydrogen Market"
        exact, rounded = "USD 2,230.6 million by 2035", "USD 2.23 Billion by 2035"
        for summary, expected in (
            (f"{rounded}. {exact}.", [("USD 2.23 Billion", "2035")]),
            (f"{exact}. {rounded}.", [("USD 2,230.6 million", "2035")]),
            (f"{rounded}. Later USD 2,230.6 million.", [("USD 2.23 Billion", "2035")]),
            ("USD 2.235 billion in 2035. USD 2.23 billion in 2035.", [("USD 2.235 billion", "2035")]),
            ("USD 2.236 billion in 2035. USD 2.23 billion in 2035.",
             [("USD 2.236 billion", "2035"), ("USD 2.23 billion", "2035")]),
            ("USD 2.2 billion in 2025. USD 2.23 billion in 2026.",
             [("USD 2.2 billion", "2025"), ("USD 2.23 billion", "2026")]),
            ("USD 2.23 billion in 2035. EUR 2.231 billion in 2035.",
             [("USD 2.23 billion", "2035"), ("EUR 2.231 billion", "2035")]),
            # One digit is too coarse to tell.
            ("USD 2 billion in 2035. USD 2.23 billion in 2035.",
             [("USD 2 billion", "2035"), ("USD 2.23 billion", "2035")]),
            ("USD 0.3 billion in 2035. USD 0.26 billion in 2035.",
             [("USD 0.3 billion", "2035"), ("USD 0.26 billion", "2035")]),
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self._listed((title, summary, "A")), expected)
        # Two sources that state it are two estimates.
        self.assertEqual(self._listed((title, rounded, "A"), (title, exact, "B")),
                         [("USD 2.23 Billion", "2035"), ("USD 2,230.6 million", "2035")])

    def test_the_year_after_a_figure_wins_over_the_one_before_it(self):
        found = self._run(estimates=_market(
            ("Sodium-ion Battery Market", "In 2024 the market was USD 2 billion by 2030", "Mordor"),
            ("Sodium-ion Battery Market Size", "During 2023 analysts expected growth; revenue of USD 3 billion", "Sns"),
        ))["estimates"]
        self.assertEqual([r["year"] for r in found["rows"]], ["2030", "2023"])

    def test_a_year_is_not_borrowed_from_another_sentence(self):
        """In this two-sentence summary both amounts were shown for 2030, and the panel
        reported a 6x spread within one year between a 2024 figure and a 2030 one."""
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        sources = _market(("Sodium-ion Battery Market",
                           "In 2024 the market was USD 2 billion. In 2030 it could reach USD 12 billion.", "A"))
        out = self._run(estimates=sources, scores=scores, sources_for_scorecard=sources)
        self.assertEqual([(r["figure"], r["year"]) for r in out["estimates"]["rows"]],
                         [("USD 2 billion", "2024"), ("USD 12 billion", "2030")])
        self.assertIsNone(out["estimates"]["ratio"])
        self.assertEqual(out["market_block"]["years"], ["2024", "2030"])
        self.assertEqual(out["market_block"]["lede"],
                         "2 market-size figures from 1 publisher, all in one market, but for different years, "
                         "so no two could be compared directly.")

    def test_a_year_after_the_amount_in_its_own_sentence_still_wins_and_compares(self):
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        sources = _market(
            ("Sodium-ion Battery Market", "In 2024 analysts expected the market to reach USD 2 billion by 2030.", "A"),
            ("Sodium-ion Battery Market", "USD 4 billion in 2030", "B"),
        )
        out = self._run(estimates=sources, scores=scores, sources_for_scorecard=sources)
        self.assertEqual(out["market_block"]["years"], ["2030", "2030"])
        self.assertEqual(out["market_block"]["lede"],
                         "2 market-size figures from 2 publishers, all for one market. "
                         "For the same market, year and currency, the figures differ by up to 2.0×.")

    def test_only_the_end_of_a_sentence_bounds_the_year_search(self):
        cases = (
            # Sentence ends: neither amount may take the other sentence's year.
            ("In 2024 it was USD 2 billion? In 2030 it may be USD 12 billion", ["2024", "2030"]),
            ("In 2024 it was USD 2 billion!\nIn 2030 it may be USD 12 billion", ["2024", "2030"]),
            ("2024 年为 USD 2 billion。2030 年可达 USD 12 billion", ["2024", "2030"]),
            ("2024 年为 USD 2 billion！2030 年可达 USD 12 billion", ["2024", "2030"]),
            ("2024 年为 USD 2 billion？2030 年可达 USD 12 billion", ["2024", "2030"]),
            ("In 2024 it was $4.5B. In 2030 it may be $13.5B", ["2024", "2030"]),
            ("The forecast ends in 2030. Revenue may reach USD 12 billion", [None]),
            ("Revenue may reach USD 12 billion. The forecast ends in 2030", [None]),
            # Other dots: the year on the far side of them is still the amount's.
            ("In 2024 the U.S. Market was USD 5 billion", ["2024"]),
            ("In 2025 it was approx. USD 5 billion", ["2025"]),
            ("In 2025 it was ca. EUR 5 billion", ["2025"]),
            ("By 2025, A vs. USD 5 billion for B", ["2025"]),
            ("USD 5 billion by Dec. 2030", ["2030"]),
            ("USD 5 billion for Acme Inc., by 2030", ["2030"]),
            ("USD 5 billion at a 7.5% CAGR by 2030", ["2030"]),
        )
        for summary, years in cases:
            with self.subTest(summary=summary):
                rows = self._run(estimates=_market(("Battery Market", summary, "A")))["estimates"]["rows"]
                self.assertCountEqual([row["year"] for row in rows], years)

    def test_an_ellipsis_in_brackets_ends_a_sentence_unless_an_amount_follows(self):
        """#1959: "[...]" / "[…]" is where the search service left text out;
        what comes after it can be about something else, not the market."""
        for marker in ("[...]", "[…]"):
            with self.subTest(marker=marker):
                summary = (f"The CAR-T market was valued at USD 4 billion in 2025. {marker} "
                           "Yescarta sales of $393 million were reported.")
                self.assertEqual(self._listed(("CAR-T Market", summary, "A")),
                                 [("USD 4 billion", "2025")])
        for marker in ("[...]", "[…]"):
            for amount in ("USD 418 million", "US$ 418 million", "$418 million",
                           "EUR 418 million", "€ 418 million", "GBP 418 million", "£ 418 million"):
                with self.subTest(marker=marker, amount=amount):
                    summary = f"The plant has an estimated investment cost of {marker} {amount}."
                    self.assertEqual(self._listed(("CAR-T Market", summary, "A")), [])

    def test_a_dot_after_an_ampersand_letter_ends_a_sentence(self):
        """#1959: "J&J." is a name at the end of a sentence, unlike "J. Smith"."""
        cases = (
            ("In 2024 J&J. The CAR-T market was valued at USD 4 billion.", [("USD 4 billion", None)]),
            ("In 2024 J. Smith said the CAR-T market was valued at USD 4 billion.",
             [("USD 4 billion", "2024")]),
            ("In 2025 it was approx. USD 5 billion", [("USD 5 billion", "2025")]),
        )
        for summary, expected in cases:
            with self.subTest(summary=summary):
                self.assertEqual(self._listed(("CAR-T Market", summary, "A")), expected)

    def test_the_only_comparison_is_within_one_market_year_and_currency(self):
        same = self._run(estimates=_market(
            ("Perovskite Solar Cell Market", "US$ 2 billion in 2025", "A"),
            ("Perovskite Solar Cells Market Report", "USD 4 billion in 2025", "B"),
            ("Perovskite Solar Cell Market", "€ 40 billion in 2025", "C"),            # another currency
            ("Perovskite Solar Cell Market", "USD 400 billion in 2030", "D"),         # another year
            ("Battery Market", "$1 billion in 2025", "E"),                           # another market
        ))["estimates"]
        self.assertEqual(same["ratio"], 2.0)
        self.assertEqual(sorted({r["currency"] for r in same["rows"]}), ["EUR", "USD"])
        alone = self._run(estimates=_market(("Perovskite Solar Cell Market", "USD 2 billion in 2025", "A"),
                                            ("Perovskite Solar Cell Market", "USD 9 billion in 2030", "B")))["estimates"]
        self.assertIsNone(alone["ratio"])

    def test_one_source_giving_a_figure_in_two_units_is_not_a_spread(self):
        """Production, 2026-12-14: one summary said "USD 29.01 million in 2025" and
        "USD 29.01 billion in 2025", and the headline reported a 1000x difference."""
        title = "Federated Learning in Healthcare Market"
        both = (title, "USD 29.01 million in 2025, USD 29.01 billion in 2025, "
                       "USD 125.1 million by 2035 and USD 125.1 billion by 2035", "Spherical Insights")
        figures = ["USD 29.01 million", "USD 29.01 billion", "USD 125.1 million", "USD 125.1 billion"]
        alone = self._run(estimates=_market(both))["estimates"]
        self.assertEqual([r["figure"] for r in alone["rows"]], figures)
        self.assertIsNone(alone["ratio"])
        # One figure with a known unit has nothing to be compared with, whichever source comes first.
        other = (title, "USD 31 million in 2025", "B")
        for rows in ((both, other), (other, both)):
            with self.subTest(first=rows[0][2]):
                found = self._run(estimates=_market(*rows))["estimates"]
                self.assertEqual(len(found["rows"]), 5)
                self.assertIsNone(found["ratio"])
        # Two of them are compared with each other only.
        third = (title, "USD 62 million in 2025", "C")
        self.assertEqual(self._run(estimates=_market(both, other, third))["estimates"]["ratio"], 2.0)

    def test_the_unit_is_unclear_only_within_one_source_and_one_currency(self):
        title = "Federated Learning in Healthcare Market"
        cases = (
            # Two sources 1000x apart disagree; that is what the spread is for.
            ([(title, "USD 29 million in 2025", "A"), (title, "USD 29 billion in 2025", "B")], 1000.0),
            # One source, two numbers.
            ([(title, "USD 29 million in 2025 and USD 58 million in 2025", "A")], 2.0),
            # The same number in another currency says nothing about the dollar figure's unit.
            ([(title, "USD 29 million in 2025, or EUR 29 billion in 2025", "A"),
              (title, "USD 58 million in 2025", "B")], 2.0),
            # A repeated figure is one figure in one unit.
            ([(title, "USD 29 million in 2025. It was USD 29 million in 2025", "A"),
              (title, "USD 58 million in 2025", "B")], 2.0),
        )
        for rows, ratio in cases:
            with self.subTest(rows=rows):
                self.assertAlmostEqual(self._run(estimates=_market(*rows))["estimates"]["ratio"], ratio)

    def test_the_headline_does_not_deny_a_pair_left_out_for_its_unit(self):
        """Nothing is compared, but two figures are for 2025: neither "for different
        years" nor "no two figures share a market, year and currency" is true."""
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        lede = lambda *rows, language=None: self._run(  # noqa: E731
            scores=scores, sources_for_scorecard=_market(*rows), **({"language": language} if language else {}))["market_block"]["lede"]
        title = "Federated Learning in Healthcare Market"
        both = (title, "USD 29.01 million in 2025 and USD 29.01 billion in 2025", "Spherical Insights")
        self.assertEqual(lede(both), "2 market-size figures from 1 publisher, all for one market.")
        self.assertEqual(lede(both, language="Simplified Chinese"), "2 个市场规模数字来自 1 家发布方，都属于同一个市场。")
        self.assertEqual(lede(both, ("Battery Market", "USD 2 billion in 2025", "B")),
                         "3 market-size figures from 2 publishers cover 2 differently defined markets.")
        # In two years they are no pair, and the years are again the reason.
        self.assertEqual(lede((title, "USD 29.01 million in 2025 and USD 29.01 billion in 2026", "A")),
                         "2 market-size figures from 1 publisher, all in one market, but for different years, "
                         "so no two could be compared directly.")

    def test_canadian_dollars_are_compared_only_with_canadian_dollars(self):
        """"C$ 2 billion" was read from its "$" on, as USD, and compared with "US$ 4 billion" as a 2x spread."""
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        cases = (
            ("US$ 4 billion", "USD", None, "No two figures share a market, year and currency, so none are compared."),
            ("USD 4 billion", "USD", None, "No two figures share a market, year and currency, so none are compared."),
            ("C$ 4 billion", "CAD", 2.0, "For the same market, year and currency, the figures differ by up to 2.0×."),
        )
        for figure, currency, ratio, caption in cases:
            with self.subTest(figure=figure):
                sources = _market(("Perovskite Solar Cell Market", "C$ 2 billion in 2025", "A"),
                                  ("Perovskite Solar Cell Market", f"{figure} in 2025", "B"))
                out = self._run(estimates=sources, scores=scores, sources_for_scorecard=sources)
                found = out["estimates"]
                self.assertEqual([(r["figure"], r["currency"]) for r in found["rows"]],
                                 [("C$ 2 billion", "CAD"), (figure, currency)])
                self.assertEqual(found["ratio"], ratio)
                self.assertTrue(out["market_block"]["lede"].endswith(caption), out["market_block"]["lede"])

    def test_prefixed_dollar_signs_keep_their_own_currency(self):
        cases = (
            ("C$ 2 billion", "CAD"),
            ("CA$ 2 billion", "CAD"),
            ("A$ 2 billion", "AUD"),
            ("AU$ 2 billion", "AUD"),
            ("NZ$ 2 billion", "NZD"),
            ("HK$ 2 billion", "HKD"),
            ("NT$ 2 billion", "TWD"),
            ("S$ 2 billion", "SGD"),
            ("MX$ 2 billion", "MXN"),
            ("R$ 527.5 million", "BRL"),
            ("US$ 5 billion", "USD"),
            ("$5 billion", "USD"),
        )
        for figure, currency in cases:
            with self.subTest(figure=figure):
                sources = _market(("Perovskite Solar Cell Market", f"{figure} in 2025", "A"))
                found = self._run(estimates=sources)["estimates"]
                self.assertEqual([(r["figure"], r["currency"]) for r in found["rows"]], [(figure, currency)])

        # Distinct currencies for the same market and year are listed, never compared.
        sources = _market(
            ("Perovskite Solar Cell Market", "R$ 500 million in 2025", "A"),
            ("Perovskite Solar Cell Market", "USD 500 million in 2025", "B"),
        )
        found = self._run(estimates=sources)["estimates"]
        self.assertEqual(
            [(r["figure"], r["currency"]) for r in found["rows"]],
            [("R$ 500 million", "BRL"), ("USD 500 million", "USD")],
        )
        self.assertIsNone(found["ratio"])

    def test_short_b_and_m_units_attached_to_numbers_are_listed_and_sized(self):
        m6_summary = (
            "CRISPR-based gene editing market size was valued at $4.5B in 2025 "
            "and is projected to grow from $5.1B in 2026 to $13.5B by 2033, at a CAGR of 14.8%"
        )
        m6 = self._run(estimates=_market(
            ("CRISPR-based Gene Editing Market Size Report, 2026-2033", m6_summary, "Grandviewresearch"),
        ))["estimates"]
        self.assertEqual(
            [(r["figure"], r["year"], r["currency"]) for r in m6["rows"]],
            [("$4.5B", "2025", "USD"), ("$5.1B", "2026", "USD"), ("$13.5B", "2033", "USD")],
        )

        compared = self._run(estimates=_market(
            ("CRISPR-based Gene Editing Market", "valued at $500M in 2025", "A"),
            ("CRISPR-based Gene Editing Market", "USD 1 billion in 2025", "B"),
        ))["estimates"]
        self.assertEqual(
            [(r["figure"], r["year"], r["currency"]) for r in compared["rows"]],
            [("$500M", "2025", "USD"), ("USD 1 billion", "2025", "USD")],
        )
        self.assertEqual(compared["ratio"], 2.0)

        spaced_word = self._run(estimates=_market(
            ("CRISPR-based Gene Editing Market", "$ 3.32 Billion in 2025", "A"),
        ))["estimates"]
        self.assertEqual(
            [(r["figure"], r["year"], r["currency"]) for r in spaced_word["rows"]],
            [("$ 3.32 Billion", "2025", "USD")],
        )

        for noise in ("a $40 Mbps link", "500 MW plants", "$3MW", "$4.5 B in 2025"):
            with self.subTest(noise=noise):
                ignored = self._run(estimates=_market(
                    ("CRISPR-based Gene Editing Market", noise, "A"),
                ))["estimates"]
                self.assertEqual(ignored["rows"], [])

    def test_the_scorecard_explains_the_same_currency_rule_in_both_languages(self):
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        cases = (
            (
                _market(("Perovskite Solar Cell Market", "USD 2 billion in 2025", "A"),
                        ("Perovskite Solar Cell Market", "EUR 4 billion in 2025", "B")),
                "No two figures share a market, year and currency, so none are compared.",
                "没有两个数字属于同一市场、同一年份和同一币种，因此未做比较。",
            ),
            (
                _market(("Perovskite Solar Cell Market", "USD 2 billion in 2025", "A"),
                        ("Perovskite Solar Cell Market", "USD 4 billion in 2025", "B")),
                "For the same market, year and currency, the figures differ by up to 2.0×.",
                "同一市场、同一年份和同一币种的数字最大相差 2.0 倍。",
            ),
        )
        for sources, english_caption, chinese_caption in cases:
            for language, caption in ((None, english_caption), ("Simplified Chinese", chinese_caption)):
                with self.subTest(language=language, caption=caption):
                    shown = self._run(scores=scores, sources_for_scorecard=sources,
                                      **({"language": language} if language else {}))["market_block"]
                    self.assertEqual((shown["rows"], shown["cites"]), (2, ["M1", "M2"]))
                    self.assertTrue(shown["lede"].endswith(caption))

    def test_a_source_whose_title_names_no_market_keeps_its_figures_apart(self):
        found = self._run(estimates=_market(
            ("UNIGRID Begins Commercial-Scale Deliveries of Sodium-Ion Batteries", "a USD 12 million order in a growing market", "Yahoo"),
            ("Sodium-Ion Battery Market", "USD 2 billion in 2025", "Sns"),
        ))["estimates"]
        self.assertEqual(found["unscoped"], ["M1"])
        self.assertEqual(found["scopes"], 1)

    def test_an_amount_its_own_clause_ties_to_a_funding_round_is_no_market_size(self):
        """Production, 2026-12-11: one company's seed round was listed as a third
        market-size figure, "[M7] $1.2 Million"."""
        seed = "Entirety Biomedical Closes $1.2 Million Seed Financing to Advance Absorbable Magnesium Implants"
        found = self._run(estimates=_market(
            (seed, seed, "Businesswire"),
            ("Magnesium Implant Startup", "The company raised USD 20 million in a Series B round", "Techcrunch"),
            ("Magnesium Implant Market", "The magnesium implant market was valued at USD 0.5 billion in 2024", "Sns"),
        ))["estimates"]
        self.assertEqual([(r["id"], r["figure"], r["year"]) for r in found["rows"]],
                         [("M3", "USD 0.5 billion", "2024")])
        self.assertEqual((found["firms"], found["unscoped"]), (1, []))

    def test_malformed_sources_yield_no_figures_and_no_error(self):
        for bad in (None, [], {}, {"market_sources": "x"}, {"market_sources": [None, 3, {"source_id": "A1", "title": 1}]},
                    {"market_sources": [{"source_id": "M1", "title": None, "evidence_summary": None}]}):
            with self.subTest(bad=bad):
                found = self._run(estimates=bad)["estimates"]
                self.assertEqual((found["rows"], found["groups"], found["ratio"]), ([], [], None))

    def test_the_scorecard_lists_the_figures_inside_the_folded_market_disclosure(self):
        scores = {"overall_score": 50.0, "trl_score": 4.0, "mrl_score": 3.0, "patent_strength": 3.0,
                  "market_accessibility": 2.5, "evidence_confidence": 2.0, "market_uncertainty": None}
        sources = _market(("Hard Carbon Anode Materials Market", "USD 0.5 billion in 2024", "Futuremarketinsights"),
                          ("Sodium-ion Battery Market", "USD 2 billion in 2025 and USD 44 billion by 2035", "Yahoo"),
                          ("Sodium-ion Battery Market Size", "USD 4 billion in 2025", "Sns"))
        shown = self._run(scores=scores, sources_for_scorecard=sources)
        block = shown["market_block"]
        self.assertEqual((block["figures"], block["scopes"], block["rows"]), ("4", "2", 4))
        self.assertEqual(block["headings"], ["Sodium-ion Battery", "Hard Carbon Anode Materials"])
        self.assertEqual(block["lede"], "4 market-size figures from 3 publishers cover 2 differently defined markets. "
                                        "For the same market, year and currency, the figures differ by up to 2.0×.")
        self.assertEqual(block["cites"], ["M2", "M3", "M2", "M1"])  # by year within a market, then by id
        self.assertIn("score above is unchanged", block["note"])
        self.assertEqual(shown["caveat"]["title"], "Market comparison: not assessed")
        self.assertFalse(shown["caveat"]["open"])

    def test_without_the_sources_artifact_the_scorecard_is_as_before(self):
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        self.assertIsNone(self._run(scores=scores)["market_block"])

    def test_no_figure_and_the_chinese_wording_are_both_said(self):
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        none = self._run(scores=scores, sources_for_scorecard=_market(("Sodium-ion Battery Market", "no numbers here", "X")))
        self.assertEqual(none["market_block"]["lede"], "The saved market sources state no market-size figure.")
        zh = self._run(language="Simplified Chinese", scores=scores,
                       sources_for_scorecard=_market(("Sodium-ion Battery Market", "USD 2 billion in 2025", "Sns"),
                                                     ("Sodium-ion Battery Market", "USD 30 billion in 2025", "Yahoo")))
        self.assertEqual(zh["market_block"]["lede"], "2 个市场规模数字来自 2 家发布方，都属于同一个市场。同一市场、同一年份和同一币种的数字最大相差 15 倍。")
        self.assertIn("上方评分不变", zh["market_block"]["note"])

    def test_the_headline_is_grammatical_for_one_market_one_figure_and_one_source(self):
        """Production, 2026-11-20: "8 market-size figures from 3 sources cover 1
        differently defined markets." In Chinese, "涉及 1 个定义不同的市场"."""
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        lede = lambda *rows, language=None: self._run(  # noqa: E731
            scores=scores, sources_for_scorecard=_market(*rows), **({"language": language} if language else {}))["market_block"]["lede"]
        one_market = [("Sodium-ion Battery Market", "USD 2 billion in 2025", "Sns"),
                      ("Sodium-ion Battery Market", "USD 3 billion in 2025", "Yahoo"),
                      ("Sodium-ion Battery Market Size", "USD 4 billion in 2026", "Fortune")]
        self.assertEqual(lede(*one_market), "3 market-size figures from 3 publishers, all for one market. "
                                            "For the same market, year and currency, the figures differ by up to 1.5×.")
        self.assertEqual(lede(*one_market, language="Simplified Chinese"),
                         "3 个市场规模数字来自 3 家发布方，都属于同一个市场。同一市场、同一年份和同一币种的数字最大相差 1.5 倍。")
        # One source, two figures; and one figure, where "no two figures" has nothing to say.
        # One forecast's two years (production, 2026-12-08): the headline says
        # why nothing is compared instead of "all for one market. No two
        # figures share a market, …", which read as a contradiction.
        forecast = ("Sodium-ion Battery Market", "US$ 6.85 million in 2025 and US$ 69.60 million in 2032", "Yahoo")
        self.assertEqual(lede(forecast),
                         "2 market-size figures from 1 publisher, all in one market, but for different years, "
                         "so no two could be compared directly.")
        self.assertEqual(lede(forecast, language="Simplified Chinese"),
                         "2 个市场规模数字来自 1 家发布方，都属于同一个市场，但年份不同，因此无法直接比较。")
        # A figure without a year, or in another currency: not "different years".
        self.assertEqual(lede(("Sodium-ion Battery Market", "USD 2 billion in 2025 and EUR 3 billion in 2026", "Yahoo")),
                         "2 market-size figures from 1 publisher, all for one market. "
                         "No two figures share a market, year and currency, so none are compared.")
        self.assertEqual(lede(("Sodium-ion Battery Market", "USD 2 billion in 2025", "Sns")),
                         "1 market-size figure from 1 publisher.")
        self.assertEqual(lede(("Sodium-ion Battery Market", "USD 2 billion in 2025", "Sns"), language="Simplified Chinese"),
                         "1 个市场规模数字，来自 1 家发布方。")
        # One market named and figures whose titles name none: not "all for one market".
        named_and_not = [("Sodium-ion Battery Market", "USD 2 billion in 2025", "Sns"),
                         ("Grid storage outlook", "a market of USD 9 billion in 2025", "Yahoo")]
        self.assertEqual(lede(*named_and_not), "2 market-size figures from 2 publishers; the source titles name one market. "
                                               "No two figures share a market, year and currency, so none are compared.")
        self.assertEqual(lede(("Grid storage outlook", "a market of USD 9 billion in 2025", "Yahoo"),
                              ("Energy news", "a market of USD 7 billion in 2026", "Sns")),
                         "2 market-size figures from 2 publishers; no source title names the market. "
                         "No two figures share a market, year and currency, so none are compared.")
        self.assertEqual(lede(*named_and_not, language="Simplified Chinese"),
                         "2 个市场规模数字来自 2 家发布方，来源标题只指明了一个市场。没有两个数字属于同一市场、同一年份和同一币种，因此未做比较。")

    def test_explicitly_different_regions_stay_separate_without_a_ratio(self):
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        sources = _market(
            ("Global Solar Inverter Market", "USD 20 billion in 2025", "A"),
            ("North America Solar Inverter Market Report", "USD 2 billion in 2025", "B"),
        )
        out = self._run(estimates=sources, scores=scores, sources_for_scorecard=sources)
        found = out["estimates"]
        block = out["market_block"]
        self.assertEqual([g["label"] for g in found["groups"]],
                         ["Global Solar Inverter", "North America Solar Inverter"])
        self.assertEqual(found["scopes"], 2)
        self.assertIsNone(found["ratio"])
        self.assertEqual(block["headings"], ["Global Solar Inverter", "North America Solar Inverter"])
        self.assertEqual(block["cites"], ["M1", "M2"])
        self.assertEqual(
            block["lede"],
            "2 market-size figures from 2 publishers cover 2 differently defined markets. "
            "No two figures share a market, year and currency, so none are compared.",
        )

    def test_same_explicit_region_keeps_same_market_ratio_and_year_currency_rules(self):
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        sources = _market(
            ("North America Solar Inverter Market", "USD 2 billion in 2025", "A"),
            ("North America Solar Inverter Market Report", "USD 6 billion in 2025", "B"),
            ("North America Solar Inverter Market", "EUR 20 billion in 2025", "C"),
            ("North America Solar Inverter Market", "USD 30 billion in 2030", "D"),
        )
        out = self._run(estimates=sources, scores=scores, sources_for_scorecard=sources)
        found = out["estimates"]
        block = out["market_block"]
        self.assertEqual([g["label"] for g in found["groups"]], ["North America Solar Inverter"])
        self.assertEqual(found["scopes"], 1)
        self.assertEqual(found["ratio"], 3.0)
        self.assertEqual(block["headings"], ["North America Solar Inverter"])
        self.assertEqual(
            block["lede"],
            "4 market-size figures from 4 publishers, all for one market. "
            "For the same market, year and currency, the figures differ by up to 3.0×.",
        )

    def test_global_and_unprefixed_titles_share_one_group_and_ratio(self):
        scores = {"overall_score": 50.0, "market_accessibility": 2.5, "market_uncertainty": None}
        sources = _market(
            ("Global Electronic Skin Market Trends 2026-2036", "USD 10 billion in 2025", "A"),
            ("Electronic Skin Market Size, Share & Trends Report, 2030", "USD 25 billion in 2025", "B"),
        )
        out = self._run(estimates=sources, scores=scores, sources_for_scorecard=sources)
        found = out["estimates"]
        block = out["market_block"]
        self.assertEqual([g["label"] for g in found["groups"]], ["Global Electronic Skin"])
        self.assertEqual(found["scopes"], 1)
        self.assertEqual(found["ratio"], 2.5)
        self.assertEqual(block["headings"], ["Global Electronic Skin"])
        self.assertEqual(
            block["lede"],
            "2 market-size figures from 2 publishers, all for one market. "
            "For the same market, year and currency, the figures differ by up to 2.5×.",
        )

    def test_summary_layout_assigns_each_figure_its_own_year_and_drops_incremental_opportunity(self):
        """#985: year-first and amount-first summaries must not cross-assign years."""
        m1 = self._run(estimates=_market((
            "Lignin Carbon Fiber Market",
            "Market Size, 2025 USD 1.53 Billion Forecast, 2035 USD 5 Billion CAGR, 2026–2035 12.6%",
            "A",
        )))["estimates"]
        self.assertEqual(
            [(r["figure"], r["year"]) for r in m1["rows"]],
            [("USD 1.53 Billion", "2025"), ("USD 5 Billion", "2035")],
        )

        m7 = self._run(estimates=_market((
            "Lignin Carbon Fiber Market",
            "Industry Size (2026) USD 0.39 Billion Forecast (2036) USD 3.67 Billion "
            "CAGR (2026 to 2036) 25.3%, creating an incremental opportunity of USD 3.29 billion",
            "B",
        )))["estimates"]
        self.assertEqual(
            [(r["figure"], r["year"]) for r in m7["rows"]],
            [("USD 0.39 Billion", "2026"), ("USD 3.67 Billion", "2036")],
        )
        self.assertIsNone(m7["ratio"])

        m5 = self._run(estimates=_market((
            "Lignin Carbon Fiber Market",
            "$98.0M Market Size, 2025 $115.4M Market Estimate, 2026 $363.4M [...]",
            "C",
        )))["estimates"]
        self.assertEqual(
            [(r["figure"], r["year"]) for r in m5["rows"]],
            [("$98.0M", "2025"), ("$115.4M", "2026"), ("$363.4M", None)],
        )
        self.assertIsNone(m5["ratio"])

    def test_grants_regional_shares_and_segment_shares_are_not_market_sizes(self):
        """#985: grants, regional shares, and segment shares are excluded while full market sizes stay."""
        cases = (
            ("The team received a US$2 million National Science Foundation grant to scale lignin fibre spinning.", []),
            ("North America dominated the market in 2025, generating USD 100.00 Million and securing a 32.05% share.", []),
            ("The market reached USD 5 billion in 2025, with Asia Pacific holding a 40% share.", [("USD 5 billion", "2025")]),
            ("Blood accounted for 63% of global market revenue, generating USD 143.39 million in 2025.", []),
            ("Pancreatic Cancer accounted for 6% of the market, at USD 13.66 million in 2025.", []),
            ("The market grew 12% to USD 5 billion in 2025.", [("USD 5 billion", "2025")]),
        )
        for summary, expected in cases:
            with self.subTest(summary=summary):
                rows = self._run(estimates=_market(("Lignin Carbon Fiber Market", summary, "A")))["estimates"]["rows"]
                self.assertEqual([(r["figure"], r["year"]) for r in rows], expected)

    def _figures(self, summary):
        rows = self._run(estimates=_market(("Desalination Market", summary, "A")))["estimates"]["rows"]
        return [(r["figure"], r["year"]) for r in rows]

    def test_the_cost_of_one_project_is_not_a_market_size(self):
        """Production, 2026-12-31: what two plants cost was listed as two markets (#1827)."""
        for summary in (
            "The plant has an estimated investment cost of […] USD 418 million.",
            "It announced plans for an approximately USD 400 million integrated … facility.",
            "Construction costs are about USD 90 million.",
            "The capital cost was more than USD 2 billion.",
            "The project cost is estimated at USD 75 million.",
            "The developer puts the capex at USD 60 million.",
            "Capital expenditure of USD 45 million is planned.",
            "A total investment of nearly USD 1.2 billion is planned.",
            "The group will spend USD 300 million on two new plants.",
            "They opened a USD 80 million research and testing complex.",
            "The USD 500 million projects start in 2027.",
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self._figures(summary), [])

    def test_a_market_that_mentions_plants_or_costs_stays_in_the_table(self):
        for summary, expected in (
            ("The desalination plant market reached USD 17.5 billion in 2025.", ("USD 17.5 billion", "2025")),
            ("It is a USD 5 billion power plant market.", ("USD 5 billion", None)),
            ("It is a USD 5 billion industrial complex sector.", ("USD 5 billion", None)),
            ("It is a USD 5 billion plant-based food business.", ("USD 5 billion", None)),
            ("The market was USD 5 billion in 2025 as projects resumed.", ("USD 5 billion", "2025")),
            ("The market was USD 5 billion, and plants are being built.", ("USD 5 billion", None)),
            ("The market was USD 5 billion last year, and plants are being built.", ("USD 5 billion", None)),
            ("The market was USD 5 billion. Plants are being built.", ("USD 5 billion", None)),
            ("Lower project costs lifted the market to USD 5 billion.", ("USD 5 billion", None)),
            ("The market is worth USD 5 billion and one in every six plants is new.", ("USD 5 billion", None)),
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self._figures(summary), [expected])

    def test_somebodys_own_money_is_not_a_market_size(self):
        """Production, 2027-01-01: budgets, company prices and contracts were listed as markets (#1890)."""
        for summary in (
            "The bill would authorize $105 million for fiscal year 2026 appropriations.",
            "Interest grew with Celgene acquiring Juno Therapeutics for $9 billion in 2018.",
            "In this field, aggregate venture funding collapsed from USD 989 million in 2021.",
            "The company ended 2025 with USD 3.3 billion in cash and investments.",
            "The agency is offering contracts worth up to $500 million.",
        ):
            for title in ("Agency opens a new programme", "Cell Therapy Market Size"):
                with self.subTest(summary=summary, title=title):
                    found = self._run(estimates=_market((title, summary, "A")))["estimates"]
                    self.assertEqual(found["rows"], [])
        # A title that names no market leaves the amount out without any such word.
        found = self._run(estimates=_market(
            ("Agency opens a new programme", "The bill would authorize $105 million for fiscal year 2026.", "A")))["estimates"]
        self.assertEqual(found["rows"], [])

    def test_a_sentence_about_a_market_or_another_table_cell_keeps_the_amount(self):
        for title, summary, figure in (
            ("Agency opens a new programme", "The market raised its forecast to USD 5 billion in 2030.", "USD 5 billion"),
            ("Agency opens a new programme", "Industry revenue was USD 4 billion, and sales grew.", "USD 4 billion"),
            ("Cultured Meat Market Size", "Revenue forecast in 2035 | USD 2 billion", "USD 2 billion"),
            ("Cultured Meat Market Size", "Sales channel | USD 2 billion | Funding", "USD 2 billion"),
            ("Cultured Meat Market Size", "It was worth USD 2 billion in 2025. Funding fell.", "USD 2 billion"),
        ):
            with self.subTest(summary=summary):
                found = self._run(estimates=_market((title, summary, "A")))["estimates"]
                self.assertEqual([r["figure"] for r in found["rows"]], [figure])

    def test_an_amount_the_market_grows_to_is_for_the_last_year_of_the_range(self):
        """Production, 2026-12-31: the amount for 2032 was listed under 2026 (#1827)."""
        tail = ", growing at a CAGR of 7.9% from 2026 to 2032."
        for summary, expected in (
            ("It is projected to reach US$ 31.03 billion" + tail, [("US$ 31.03 billion", "2032")]),
            ("It will hit about USD 9 billion" + tail, [("USD 9 billion", "2032")]),
            ("It may surpass USD 9 billion" + tail, [("USD 9 billion", "2032")]),
            ("It should exceed USD 9 billion" + tail, [("USD 9 billion", "2032")]),
            ("It is set to grow to USD 9 billion" + tail, [("USD 9 billion", "2032")]),
            ("It is set to rise to a value of USD 9 billion" + tail, [("USD 9 billion", "2032")]),
            ("It was valued at USD 5 billion in 2025 and is projected to reach USD 9 billion by 2032, "
             "at a CAGR of 8% from 2026 to 2032", [("USD 5 billion", "2025"), ("USD 9 billion", "2032")]),
            # Not the amount at the end of the range, or not certain that it is.
            ("It is worth USD 9 billion" + tail, [("USD 9 billion", "2026")]),
            ("It is to reach new highs from USD 9 billion" + tail, [("USD 9 billion", "2026")]),
            ("It is to reach USD 9 billion, says a study from 2026 to 2032.", [("USD 9 billion", "2026")]),
            ("It is to reach USD 9 billion by 2030" + tail, [("USD 9 billion", "2030")]),
            ("It is to reach USD 9 billion" + tail.replace(", ", ". It is ", 1), [("USD 9 billion", None)]),
            ("It is to reach USD 9 billion, up from USD 6 billion" + tail,
             [("USD 9 billion", None), ("USD 6 billion", "2026")]),
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self._figures(summary), expected)

    def test_the_year_of_a_label_directly_before_an_amount_is_the_amount_s(self):
        """#1889: a table with the label and its year before each amount took the
        year of the next row, and "In 2026, …" far from its amount gave none."""
        for summary, expected in (
            ("Market Size in 2025 | USD 3.59 Billion | | Market Size in 2026 | USD 4.15 Billion | | "
             "Market Size by 2035 | USD 15.42 Billion | | CAGR 2026 to 2035 | 15.7%",
             [("USD 3.59 Billion", "2025"), ("USD 4.15 Billion", "2026"), ("USD 15.42 Billion", "2035")]),
            ("Market size in 2025 | USD 720 million | | Estimated Market size in 2026 | USD 1160 million | | "
             "Forecast 2033 | 8.2%",
             [("USD 720 million", "2025"), ("USD 1160 million", "2026")]),
            ("2026 Market Size: USD 5 billion, 2035 Forecast: USD 9 billion",
             [("USD 5 billion", "2026"), ("USD 9 billion", "2035")]),
            ("Revenue (2024): USD 5 billion by 2030", [("USD 5 billion", "2024")]),
            ("In 2026, the industry size of cultured meat is estimated at USD 303.1 million.",
             [("USD 303.1 million", "2026")]),
            # An amount with its own year after it keeps that year.
            ("The market was valued at USD 1.6 billion in 2025 and expected to reach USD 27.7 billion in 2035",
             [("USD 1.6 billion", "2025"), ("USD 27.7 billion", "2035")]),
            # The year of the row before, not a label: "(2025) |" ends the last amount.
            ("USD 1.6 billion (2025) | USD 2 billion (2026)",
             [("USD 1.6 billion", "2025"), ("USD 2 billion", "2026")]),
            # More than four words between the year and the mark: no label, so the year after the amount.
            ("Market revenue in 2025 as reported by the two leading firms: USD 5 billion by 2030",
             [("USD 5 billion", "2030")]),
            # "In 2026, …" is not the year of an amount that follows another amount or year.
            ("In 2026, market revenue rose from USD 2 million to USD 3 million",
             [("USD 2 million", "2026"), ("USD 3 million", None)]),
            ("In 2026, the industry founded in 2015 by two chemists in Leiden is now estimated at "
             "USD 303.1 million.", [("USD 303.1 million", None)]),
        ):
            with self.subTest(summary=summary):
                self.assertEqual(self._figures(summary), expected)

    def test_explore_at_the_start_of_a_title_is_not_part_of_the_market_name(self):
        found = self._run(estimates=_market(
            ("Explore the Global HVDC Transmission Systems Market— analysis of key trends",
             "USD 12 billion in 2025", "A"),
            ("HVDC Transmission Systems Market Size", "USD 14 billion in 2025", "B"),
        ))["estimates"]
        self.assertEqual([g["label"] for g in found["groups"]], ["Global HVDC Transmission Systems"])

    def test_a_publisher_name_at_the_end_of_a_title_names_no_market(self):
        found = self._run(estimates=_market(
            ("Top Brain-Computer Interface Startups by Valuation (2026) – New Market Pitch",
             "a market of USD 2 billion in 2025", "A"),
            ("Cultured Meat Market Size & Share - Future Market Insights", "USD 1 billion in 2025", "B"),
        ))["estimates"]
        self.assertEqual(found["unscoped"], ["M1"])
        self.assertEqual([g["label"] for g in found["groups"]], ["Cultured Meat"])   

    def test_a_long_market_name_is_labelled_in_full(self):
        found = self._run(estimates=_market(
            ("Extracellular Vesicles Based Liquid Biopsy Market – Global Forecast to 2030",
             "USD 1 billion in 2025", "A"),
        ))["estimates"]
        self.assertEqual([g["label"] for g in found["groups"]], ["Extracellular Vesicles Based Liquid Biopsy"])

    def test_a_long_regional_market_name_keeps_its_region_and_every_word(self):
        found = self._run(estimates=_market(
            ("North America Hard Carbon Anode Materials for Sodium-ion Batteries Market",
             "USD 1 billion in 2025", "A"),
        ))["estimates"]
        self.assertEqual([g["label"] for g in found["groups"]],
                         ["North America Hard Carbon Anode Materials for Sodium-ion Batteries"])


_SCORES = {
    "overall_score": 50.0, "trl_score": 4.0, "trl_label": "TRL 4 (component validated in laboratory)",
    "mrl_score": 3.5, "patent_strength": 3.0, "market_accessibility": 2.5, "evidence_confidence": 2.0,
    "patent_source_ids": ["P1", "P2"], "market_uncertainty": None,
    "key_risks": ["No named commercial actors in the market registry (M2, M3)."],
    "key_opportunities": ["Patent white space in manufacturing scalability [P4]."],
}
_REPORT = """# Academic Commercialization Assessment: solid-state batteries

## Executive Summary

This assessment synthesizes evidence from four papers [A1, A2], eight patents and eight market sources to evaluate solid-state batteries. The technology shows promise for higher energy density [A1][A3], yet barriers remain unresolved. More text.

## 1. Technology Overview & Maturity

The incumbent is commercially available today.

## 5. Commercialization Opportunities & Recommendations

> **Analyst inference note:** Recommendations are analyst inferences.

### 5.1 Near-Term Opportunities

**Semi-solid-state batteries as an entry point.** Semi-solid cells appear in production EVs [M2]. *Analyst inference:* early share.

## Evidence Limitations

Sources are sparse.
"""
# The same report with no "Evidence Limitations" section of its own, for the
# brief's lines that come from the checks: _REPORT's one-paragraph section is
# itself quoted under "What would change this verdict".
_REPORT_WITHOUT_LIMITS = _REPORT.replace("## Evidence Limitations", "## Notes")
_SOURCES = {"academic_sources": [], "market_sources": [],
            "patent_sources": [{"source_id": "P1", "title": "Older cell patent", "credibility_tier": "medium", "published_date": "2019-01-01"},
                               {"source_id": "P2", "title": "All-solid-state battery system", "credibility_tier": "high", "published_date": "2023-05-04"}]}
_PROGRESS = {"state": "completed", "source_counts": {"academic": 4, "patent": 8, "market": 8},
             "claim_grounding": {"checked": 0, "ungrounded": 0, "unverifiable": 2}, "consistency": {"blockers": 0},
             "decision_gate": {"mode": "orientation"}}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class DecisionBriefTests(unittest.TestCase):
    """One screen above the tabs, read from the run's own artifacts: the verdict,
    the strongest evidence, the biggest risk, the first step, and what would
    move the number. No sentence is new and no model is called."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    def _brief(self, **over):
        payload = {"scores": _SCORES, "markdown": _REPORT, "sources": _SOURCES, "progress": _PROGRESS}
        payload.update(over)
        return self._run(brief=payload)

    def test_the_verdict_names_the_band_the_score_and_both_readiness_levels(self):
        shown = self._brief()["brief_view"]
        self.assertEqual(shown["title"], "Decision brief")
        self.assertEqual(shown["verdict"], "Early · 50.0 / 100")
        self.assertEqual(shown["readiness"], "TRL 4 (score 4 / 9) · Manufacturing readiness 3.5 / 10")
        self.assertEqual(shown["tone"], "warning")

    def test_the_grade_and_the_score_stand_at_the_head_of_the_brief_as_a_badge(self):
        """Until 2026-11-18 the verdict was one bold run of text after the
        label "Decision brief", at the size of the sentences under it: on a
        page with three cards above the tabs, the number a reader came for
        was the hardest thing to find. It is the first thing in the brief now,
        the score large and the grade beside it in the grade's colour."""
        shown = self._brief()["brief_view"]
        badge = shown["badge"]
        self.assertTrue(badge["first"])
        self.assertEqual(badge["order"], ["brief__badge", "brief__verdict", "brief__heading"])
        self.assertEqual(badge["parts"], [["brief__score tabular", "50.0"], ["brief__denom", "/ 100"], ["brief__band", "Early"]])
        self.assertEqual(badge["tone"], "warning", "the badge takes the grade's colour, as the card's edge does")
        # One reading for a screen reader: the sentence, not the three pieces.
        self.assertEqual(badge["hidden"], "true")
        self.assertEqual(shown["verdict"], "Early · 50.0 / 100")
        for overall, tone, name in ((82.04, "success", "Strong"), (55, "accent", "Moderate"), (12.3, "muted", "Nascent")):
            other = self._brief(scores={**_SCORES, "overall_score": overall})["brief_view"]
            self.assertEqual((other["badge"]["tone"], other["badge"]["parts"][0][1], other["badge"]["parts"][2][1]),
                             (tone, f"{overall:.1f}", name))
            self.assertEqual(other["tone"], tone)
        chinese = self._run(language="Simplified Chinese",
                            brief={"scores": _SCORES, "markdown": _REPORT, "sources": _SOURCES, "progress": _PROGRESS})["brief_view"]
        self.assertEqual(chinese["badge"]["parts"], [["brief__score tabular", "50.0"], ["brief__denom", "/ 100"], ["brief__band", "早期"]])

    def test_the_brief_says_the_score_is_not_the_described_assets_only_where_one_was_given(self):
        """A run given an asset: its score still rates the technology in the
        topic, because the scorer never sees the decision context. The brief
        says so once, under the score; with none given, or an older record
        that does not say, it says nothing."""
        given = {**_PROGRESS, "decision_gate": {"mode": "decision_context_incomplete",
                                                 "provided_fields": ["asset_description"]}}
        shown = self._brief(progress=given)
        self.assertTrue(shown["brief"]["asset_given"], "the asset alone counts, the missing fields do not matter")
        self.assertEqual(shown["brief_view"]["asset_note"],
                         "This score rates the technology in the topic, not the asset you described.")
        chinese = self._run(language="Simplified Chinese",
                            brief={"scores": _SCORES, "markdown": _REPORT, "sources": _SOURCES,
                                   "progress": given})["brief_view"]
        self.assertEqual(chinese["asset_note"], "评分针对课题所指的整个技术方向，不是所填的资产。")
        # No asset, a context without one, and a record with no gate at all.
        for progress in (_PROGRESS,
                         {**_PROGRESS, "decision_gate": {"mode": "orientation", "provided_fields": []}},
                         {**_PROGRESS, "decision_gate": {"mode": "decision_support",
                                                          "provided_fields": ["decision_owner", "decision_type"]}},
                         {"state": "completed"}):
            other = self._brief(progress=progress)
            self.assertFalse(other["brief"]["asset_given"], progress)
            self.assertIsNone(other["brief_view"]["asset_note"], progress)
        # Where there is no brief, the scorecard carries the line instead.
        card = self._run(scores=_SCORES, scorecard_asset_note="score_asset_note")
        self.assertEqual(card["scorecard_asset_note"],
                         "This score rates the technology in the topic, not the asset you described.")
        self.assertIsNone(self._run(scores=_SCORES)["scorecard_asset_note"])
        summary = self._run(summary=_SCORES)
        self.assertEqual(summary["summary"]["asset_notes"], 0, "a bare summary of a scorecard is not a run's")

    def test_the_run_page_uses_its_own_asset_wording_only_for_the_runs_own_reader(self):
        """A reader of a shared run was told "the asset you described" — the
        asset was described by whoever started the run. The app answers
        mayModify(progress) (app.js) and hands it to render(); a run of one's
        own keeps the "you" wording, a shared reader gets the shared one, in
        the brief and on the scorecard alike."""
        own = "This score rates the technology in the topic, not the asset you described."
        shared = "This score rates the technology in the topic, not the asset described for this run."
        gate = {"mode": "decision_support", "provided_fields": ["asset_description"]}
        completed = {"run_id": "fixture", "state": "completed", "artifacts": ["scores", "report"],
                     "viewer_can_modify": False, "decision_gate": gate}
        for own_run, expected in ((True, own), (False, shared)):
            shown = self._run(run_reader={"progress": completed, "ownRun": own_run})["run_reader"]
            self.assertTrue(shown["brief_shown"], own_run)
            self.assertEqual(shown["brief_asset_note"], expected, own_run)
            # The brief took the line, so the scorecard below the same score
            # does not repeat it on the screen.
            self.assertIsNone(shown["scorecard_asset_note"], own_run)
            # The brief is left out on paper: the scorecard and the report's
            # score line each keep a copy for the printed page.
            self.assertEqual(shown["scorecard_paper_note"], expected, own_run)
            self.assertEqual(shown["report_paper_note"], expected, own_run)
        without = self._run(run_reader={"progress": {**completed, "decision_gate": None}})["run_reader"]
        self.assertTrue(without["report_line_shown"])
        for key in ("scorecard_asset_note", "scorecard_paper_note", "report_paper_note"):
            self.assertIsNone(without[key], key)
        # Where no brief is drawn (a stopped run with a scorecard), the card
        # itself carries the line, with the same reader-based wording.
        stopped = {**completed, "state": "failed", "artifacts": ["scores"], "viewer_can_modify": False}
        for own_run, expected in ((True, own), (False, shared)):
            shown = self._run(run_reader={"progress": stopped, "ownRun": own_run})["run_reader"]
            self.assertFalse(shown["brief_shown"], own_run)
            self.assertTrue(shown["scorecard_shown"], own_run)
            self.assertEqual(shown["scorecard_asset_note"], expected, own_run)

    def test_the_scorecard_draws_while_the_conclusion_read_is_still_pending(self):
        """The scorecard waited on `await briefRead`, which also waits for
        /decision: with that request held open the Scorecard tab stayed empty.
        The brief will own the asset line (briefSlot exists and the overall
        score is readable), so the card can draw at once without it."""
        progress = {"run_id": "fixture", "state": "completed", "artifacts": ["scores", "report"],
                    "viewer_can_modify": False,
                    "decision_gate": {"mode": "decision_support", "go_no_go_allowed": True,
                                      "provided_fields": ["asset_description"]}}
        shown = self._run(run_reader={"progress": progress, "ownRun": False, "pending_decision": True})["run_reader"]
        self.assertTrue(shown["scorecard_shown"], "the scorecard was drawn before /decision answered")
        self.assertIsNone(shown["scorecard_asset_note"], "the brief, once its reads settle, takes the asset line")

    def test_the_badge_is_styled_in_every_grade_and_the_sentence_is_kept_for_a_screen_reader(self):
        css = (_REPO / "web/static/css/result.css").read_text(encoding="utf-8")
        for tone, colour in (("success", "--success"), ("accent", "--accent"), ("warning", "--warning"), ("muted", "--text-secondary")):
            rule = re.search(rf'\.brief__badge\[data-tone="{tone}"\]\s*\{{([^}}]*)\}}', css)
            self.assertIsNotNone(rule, tone)
            self.assertIn(f"color: var({colour})", rule[1], tone)
            self.assertRegex(rule[1], r"background: var\(--[a-z-]+\)", tone)
        score = re.search(r"\.brief__score\s*\{([^}]*)\}", css)[1]
        self.assertIn("font-size: var(--text-3xl)", score)
        # The sentence stays in the page for assistive technology, out of sight.
        hidden = re.search(r"\.brief__verdict\s*\{([^}]*)\}", css)[1]
        for declaration in ("position: absolute", "clip: rect(0 0 0 0)", "width: 1px", "height: 1px"):
            self.assertIn(declaration, hidden)

    def test_the_strongest_and_weakest_dimensions_are_compared_by_their_share_of_the_scale(self):
        data = self._brief()["brief"]
        self.assertEqual(data["strongest"], ["patent_strength", 3.0])      # 3/5 beats 4/9 and 3.5/10
        self.assertEqual(data["weakest"], ["mrl_score", 3.5])
        line = self._brief()["brief_view"]["lines"][0]
        self.assertEqual(line, "Strongest dimension: Patent position 3 / 5. Weakest: Manufacturing readiness 3.5 / 10.")

    def test_the_reports_own_summary_skips_the_methodological_opener_and_its_citations(self):
        data = self._brief()["brief"]
        self.assertEqual(data["summary"], "The technology shows promise for higher energy density, yet barriers remain unresolved.")
        plain = self._brief(markdown="## Executive Summary\n\nSolid-state cells are early [A1].\n")["brief"]
        self.assertEqual(plain["summary"], "Solid-state cells are early.")
        self.assertIsNone(self._brief(markdown="")["brief"]["summary"])

    def test_the_strongest_evidence_is_the_best_rated_source_cited_by_the_strongest_dimension(self):
        data = self._brief()["brief"]
        self.assertEqual(data["evidence"], {"id": "P2", "title": "All-solid-state battery system", "tier": "high", "year": "2023"})
        without_registry = self._brief(sources=None)["brief"]
        self.assertEqual(without_registry["evidence"], {"id": "P1"})
        uncited = self._brief(scores={**_SCORES, "patent_source_ids": []})["brief"]
        self.assertIsNone(uncited["evidence"])
        card = self._brief()["brief_view"]["cards"]["evidence"]
        self.assertIn("All-solid-state battery system · high · 2023", card)

    def test_the_strongest_evidence_prefers_the_first_best_rated_source_named_in_the_rationale(self):
        sources = {
            **_SOURCES,
            "academic_sources": [
                {"source_id": "A1", "title": "Secondary follow-up therapy study", "credibility_tier": "high", "published_date": "2024-03-01"},
                {"source_id": "A12", "title": "Unrelated twelfth study", "credibility_tier": "high", "published_date": "2024-05-01"},
            ],
            "market_sources": [
                {"source_id": "M8", "title": "European regulatory approval for CAR-T", "credibility_tier": "high", "published_date": "2025-01-15"},
            ],
        }
        base_scores = {
            **_SCORES,
            "trl_score": 9.0,
            "trl_source_ids": ["A1", "M8"],
            "trl_rationale": "Commercial European approval (M8) establishes TRL 9.",
        }
        # Equal best-rated sources: the one mentioned first in the rationale wins.
        picked = self._brief(scores=base_scores, sources=sources)["brief"]["evidence"]
        self.assertEqual(picked["id"], "M8")

        # Higher credibility tier still beats a lower-rated source named in the rationale.
        lower_m8 = {
            **sources,
            "market_sources": [{**sources["market_sources"][0], "credibility_tier": "medium"}],
        }
        picked_tier = self._brief(scores=base_scores, sources=lower_m8)["brief"]["evidence"]
        self.assertEqual(picked_tier["id"], "A1")

        # Neither mentioned, or only "A12" (must not match "A1"): falls back to first in list.
        for rationale in ("No source id is named here.", "Only A12 is discussed in this note.", ""):
            fallback = self._brief(
                scores={**base_scores, "trl_rationale": rationale},
                sources=sources,
            )["brief"]["evidence"]
            self.assertEqual(fallback["id"], "A1", rationale)

        # Whole-number boundary: "A12" appearing before "M8" must not count as a mention of "A1".
        boundary = self._brief(
            scores={**base_scores, "trl_rationale": "A12 is background; approval M8 proves TRL 9."},
            sources=sources,
        )["brief"]["evidence"]
        self.assertEqual(boundary["id"], "M8")

    def test_a_patent_named_as_the_main_source_is_shown_without_the_sites_name(self):
        """Google Patents ends the title it serves with " - Google Patents", and
        the brief's main-source line showed it (production, 2026-11-20). It
        names the site; the saved title and the report keep it."""
        titled = "US11437537B2 - All-solid-state battery system - Google Patents"
        sources = {**_SOURCES, "patent_sources": [_SOURCES["patent_sources"][0],
                                                  {**_SOURCES["patent_sources"][1], "title": titled}]}
        brief = self._brief(sources=sources)
        self.assertEqual(brief["brief"]["evidence"]["title"], "US11437537B2 - All-solid-state battery system")
        self.assertIn("US11437537B2 - All-solid-state battery system · high · 2023", brief["brief_view"]["cards"]["evidence"])
        self.assertNotIn("Google Patents", brief["brief_view"]["cards"]["evidence"])
        # A sample has only the reference list, where the publisher follows the title.
        refs = ("\n## References\n\n[P2] US11437537B2 - All-solid-state battery system - Google Patents. King Fahd University. "
                "Published: 2023-05-04. Accessed: 2026-11-08. Type: patent. Credibility: high. Rationale: granted. "
                "https://example.org/p2\n")
        sample = self._brief(sources=None, markdown=_REPORT + refs, references=True)["brief"]["evidence"]
        self.assertEqual(sample["title"], "US11437537B2 - All-solid-state battery system. King Fahd University")
        # Only the site's own suffix: a title that merely mentions it is left as it is.
        other = {**_SOURCES, "patent_sources": [{**_SOURCES["patent_sources"][1], "title": "Google Patents - search help"}]}
        self.assertEqual(self._brief(sources=other)["brief"]["evidence"]["title"], "Google Patents - search help")

    def test_a_page_with_no_registry_picks_the_evidence_from_the_reports_own_reference_list(self):
        """A sample page has the report and its scorecard, not the run's source
        registry, so its brief named the first source the strongest dimension
        cited, with no title: for the glucose-monitoring sample a 2020
        syndicated market story rated medium, beside a Lancet consensus rated
        high. The report's own reference list states each source's rating, and
        the page already parses it for the citation cards. Over 196 saved runs
        (2026-11-13) the first id was a lower-rated source than the best one
        in 39; the reference list named the same source as the registry in
        195."""
        refs = ("\n## References\n\n"
                "[P1] Older cell patent. Google Patents. Published: 2019-01-01. Accessed: 2026-11-08. Type: patent. "
                "Credibility: medium. Rationale: snippet only. https://example.org/p1\n"
                "[P2] All-solid-state battery system. Google Patents. Published: 2023-05-04. Accessed: 2026-11-08. "
                "Type: patent. Credibility: high. Rationale: granted. https://example.org/p2\n")
        named = {"id": "P2", "title": "All-solid-state battery system. Google Patents", "tier": "high", "year": "2023"}
        sample = self._brief(sources=None, markdown=_REPORT + refs, references=True)
        self.assertEqual(sample["brief"]["evidence"], named)
        self.assertIn("All-solid-state battery system. Google Patents · high · 2023", sample["brief_view"]["cards"]["evidence"])
        # Nothing else in the brief follows from having the references.
        plain = self._brief(sources=None, markdown=_REPORT + refs)
        self.assertEqual(plain["brief"]["evidence"], {"id": "P1"}, "without them, the first id as before")
        for line in ("summary", "risk", "next", "changers", "band", "strongest", "weakest"):
            self.assertEqual(sample["brief"][line], plain["brief"][line], line)
        self.assertEqual(sample["brief_view"]["changers"], plain["brief_view"]["changers"])
        # A run page has the registry, and it is still what decides there.
        registry = {**_SOURCES, "patent_sources": [
            {"source_id": "P1", "title": "Older cell patent", "credibility_tier": "high", "published_date": "2019-01-01"},
            {"source_id": "P2", "title": "All-solid-state battery system", "credibility_tier": "low", "published_date": "2023-05-04"}]}
        self.assertEqual(self._brief(sources=registry, markdown=_REPORT + refs, references=True)["brief"]["evidence"]["id"], "P1")
        # Equally rated sources stay in the order the scorecard cites them. The
        # newer one first was measured and not adopted: it would change 78 of
        # 196 picks, often a cited review for a paper published that week.
        level = refs.replace("Credibility: medium", "Credibility: high")
        self.assertEqual(self._brief(sources=None, markdown=_REPORT + level, references=True)["brief"]["evidence"]["id"], "P1")
        # A cited source the report does not list is rated last, not first.
        only_second = "\n## References\n\n" + refs.split("\n")[4] + "\n"
        self.assertEqual(self._brief(sources=None, markdown=_REPORT + only_second, references=True)["brief"]["evidence"], named)
        # With none of them listed, or no reference list at all, the first id stands.
        self.assertEqual(self._brief(sources=None, markdown=_REPORT, references=True)["brief"]["evidence"], {"id": "P1"})
        # The Chinese display of a reference list is read the same way.
        chinese = ("\n## 参考文献\n\n[P1] 旧电池专利。Google Patents。发布：2019-01-01 · 访问：2026-11-08 · 类型：专利 · 可信度：中\n"
                   "[P2] 全固态电池系统。Google Patents。发布：2023-05-04 · 访问：2026-11-08 · 类型：专利 · 可信度：高\n")
        picked = self._brief(sources=None, markdown=_REPORT + chinese, references=True)["brief"]["evidence"]
        self.assertEqual((picked["id"], picked["tier"], picked["year"]), ("P2", "high", "2023"))

    def test_a_sample_card_says_the_verdict_the_readiness_level_and_the_language(self):
        """The samples run from 48.6 to 74.9, which is the tool telling an
        early technology from a mature one, and a visitor had to open each to
        see it. The band is the scorecard's own: one function, no second copy
        of the thresholds."""
        facts = self._run(sample_facts=[
            {"overall_score": 74.9, "trl_score": 9, "language": "Simplified Chinese"},
            {"overall_score": 48.6, "trl_score": 5.5, "language": "English"},
            {"overall_score": 70, "trl_score": None, "language": "English"},
            {"overall_score": 39.99, "trl_score": 2, "language": "Klingon"},
            {"overall_score": None, "trl_score": 9, "language": "English"},
            {"overall_score": "74", "trl_score": 0, "language": None},
            {"title": "An entry from before scores were listed"},
        ])["sample_facts"]
        self.assertEqual(facts[0], {"verdict": "74.9 / 100 · Strong", "tone": "success", "trl": "TRL 9 (score 9 / 9)",
                                    "language": "Report in Chinese", "decision": None})
        self.assertEqual(facts[1], {"verdict": "48.6 / 100 · Early", "tone": "warning", "trl": "TRL 6 (score 5.5 / 9)",
                                    "language": "Report in English", "decision": None})
        self.assertEqual((facts[2]["verdict"], facts[2]["trl"]), ("70.0 / 100 · Strong", None))
        self.assertEqual((facts[3]["verdict"], facts[3]["tone"], facts[3]["language"]), ("40.0 / 100 · Nascent", "muted", None))
        self.assertEqual(facts[4], {"verdict": None, "tone": None, "trl": "TRL 9 (score 9 / 9)", "language": "Report in English",
                                    "decision": None})
        self.assertEqual(facts[5], {"verdict": None, "tone": None, "trl": None, "language": None, "decision": None})
        self.assertEqual(facts[6], {"verdict": None, "tone": None, "trl": None, "language": None, "decision": None})
        # Run with a decision context: all four fields, each a line of text, as the
        # reader's samples.js decisionOf and the gate require; anything else is none.
        given = {"asset_description": "A cell", "target_application": "Modules", "decision_owner": "A TTO",
                 "decision_type": "License it"}
        decided = self._run(sample_facts=[{"decision": given}, {"decision": {**given, "decision_type": " "}},
                                          {"decision": "License it"}, {"decision": None}])["sample_facts"]
        self.assertEqual([f["decision"] for f in decided], ["With a decision conclusion", None, None, None])
        # The same words as the scorecard above a report uses for the same score.
        for score, name in ((74.9, "Strong"), (55, "Moderate"), (48.6, "Early"), (12, "Nascent")):
            brief = self._brief(scores={**_SCORES, "overall_score": score})["brief"]
            card = self._run(sample_facts=[{"overall_score": score}])["sample_facts"][0]
            self.assertEqual(brief["band"], name)
            self.assertTrue(card["verdict"].endswith(f"· {name}"), card["verdict"])
        chinese = self._run(language="Simplified Chinese", sample_facts=[
            {"overall_score": 74.9, "trl_score": 9, "language": "Simplified Chinese"},
            {"overall_score": 48.6, "trl_score": 5, "language": "English"}])["sample_facts"]
        self.assertEqual(chinese[0], {"verdict": "74.9 / 100 · 较强", "tone": "success", "trl": "TRL 9（评分 9 / 9）", "language": "中文报告",
                                      "decision": None})
        self.assertEqual(chinese[1]["language"], "英文报告")

    def test_the_first_step_is_the_recommendations_sections_first_item_and_falls_back_to_the_first_opportunity(self):
        data = self._brief()["brief"]
        self.assertEqual(data["next"], "Semi-solid-state batteries as an entry point.")
        listed = self._brief(markdown=_REPORT.replace("**Semi-solid-state batteries as an entry point.** Semi-solid",
                                                      "1. **Build a pilot line.** Semi-solid"))["brief"]
        self.assertEqual(listed["next"], "Build a pilot line.")
        fallback = self._brief(markdown="## Executive Summary\n\nShort.\n")["brief"]
        self.assertEqual(fallback["next"], "Patent white space in manufacturing scalability [P4].")

    def _run_brief(self, report, *, language=None, decision=None):
        mode = "decision_support" if decision else "orientation"
        payload = {"scores": _SCORES, "report": report, "decision": decision,
                   "progress": {**_PROGRESS, "artifacts": ["scores", "report"], "viewer_can_modify": False,
                                "decision_gate": {"mode": mode, "go_no_go_allowed": bool(decision)}}}
        return self._run(run_brief=payload, **({"language": language} if language else {}))["run_brief"]

    _DEFER = {"asked": True, "question": {"decision_owner": "TTO", "decision_type": "Licence"},
              "conclusion": {"status": "stated", "verdict": "DEFER", "statement": "The conclusion is DEFER.",
                             "follows": [], "items": []}}

    def _brief_place(self, scores, *, language=None, output_language="English"):
        progress = {**_PROGRESS, "artifacts": ["scores", "report"], "viewer_can_modify": False,
                    "output_language": output_language}
        return self._run(brief_place={"scores": scores, "progress": progress},
                         **({"language": language} if language else {}))["brief_place"]

    def test_the_briefs_place_says_what_is_to_come_and_is_never_announced(self):
        place = self._brief_place(_SCORES)
        self.assertFalse(place["early"])
        self.assertEqual(place["text"], ["Decision brief", "Loading…"])
        self.assertEqual(place["after"]["classes"], "brief")
        self.assertFalse(place["live"] or place["after"]["live"], place)
        # The report's language sets the place's height besides the width (result.css).
        self.assertEqual(place["report_lang"], "en")
        self.assertEqual(self._brief_place(_SCORES, output_language="Simplified Chinese")["report_lang"], "zh-CN")

    def test_a_scorecard_that_could_not_be_read_leaves_its_reason_in_the_briefs_place(self):
        """The place was removed without a word. A scorecard without a readable
        overall score has no brief either."""
        for language, reason in (
            (None, "The scorecard could not be read when this page was opened, so the decision brief is not shown."),
            ("Simplified Chinese", "打开页面时读不到评分卡，所以这里没有给出决策简报。"),
        ):
            for scores in (None, {"overall_score": "sixty"}):
                with self.subTest(language=language, scores=scores):
                    after = self._brief_place(scores, language=language)["after"]
                    self.assertEqual(after, {"classes": "brief-missing", "text": [reason], "live": False})

    def test_a_report_that_could_not_be_read_is_not_answered_with_an_opportunity(self):
        """Under DEFER the first step is a gate. With the report's read failing
        the brief gave the scorecard's first opportunity as the first step, a
        market to enter, and dropped the summary without a word."""
        opportunity = "Patent white space in manufacturing scalability"
        for language, step, summary in (
            (None, "The report could not be read just now, so its first step is not shown.",
             "The report could not be read just now, so its summary is not shown."),
            ("Simplified Chinese", "暂时读不到报告，所以这里没有给出第一步。", "暂时读不到报告，所以这里没有给出摘要。"),
        ):
            for decision in (self._DEFER, None):
                with self.subTest(language=language, concluded=bool(decision)):
                    shown = self._run_brief(None, language=language, decision=decision)
                    self.assertEqual(shown["next"], step)
                    self.assertIn(summary, shown["lines"])
                    self.assertNotIn(opportunity, shown["whole"])
                    # What the scorecard says is still there.
                    self.assertIn("No named commercial actors in the market registry", shown["whole"])

    def test_a_report_that_was_read_and_names_no_step_still_gets_the_first_opportunity(self):
        opportunity = "Patent white space in manufacturing scalability"
        for report in ("", "## Executive Summary\n\nShort.\n"):
            for decision in (self._DEFER, None):
                with self.subTest(report=report, concluded=bool(decision)):
                    shown = self._run_brief(report, decision=decision)
                    self.assertTrue(shown["next"].startswith(opportunity), shown["next"])
                    self.assertEqual(shown["next_label"], "An opportunity on the scorecard")
                    self.assertNotIn("could not be read", shown["whole"])

    def _next(self, section):
        report = ("## Executive Summary\n\nShort.\n\n## 5. Commercialization Opportunities & Recommendations\n\n"
                  + section + "\n\n## Evidence Limitations\n\nSparse.\n")
        return self._brief(markdown=report)["brief"]["next"]

    def test_the_first_step_is_not_the_statement_of_what_the_section_is(self):
        """The writer's contract opens the recommendations with the assessment
        mode and the decision owner. Read as the first item, "Assessment Mode:
        Orientation." was the first recommended step of 80 of 193 saved runs
        (2026-11-11). The forms below are the ones those reports use."""
        route = "A partnership-based integration strategy is preferred over competing on sensor hardware."
        opening = ("**Assessment Mode**: Orientation. A GO/NO-GO decision is not assessed.\n\n"
                   "**Decision Owner**: Not established. No actor has been identified.\n\n")
        # The label over the route is not part of the step either (2026-11-12).
        self.assertEqual(self._next(opening + f"**Primary Commercialization Route**: {route} More follows."), route)
        # Each spelling of the opening that the saved reports carry.
        for mode in ("**Assessment Mode: ORIENTATION**\nThis is an orientation brief for a transfer office.",
                     "**Assessment Mode:** Orientation. The responsible decision owner is **not established**.",
                     "- **Assessment Mode Statement:** This section is written in orientation mode.",
                     "**Assessment mode: orientation.**\n\n**Responsible decision owner: not established.**"):
            with self.subTest(mode=mode):
                self.assertEqual(self._next(f"{mode}\n\n1. **Build a pilot line.** Semi-solid cells first."),
                                 "Build a pilot line.")
        chinese = self._brief(markdown=(
            "## 执行摘要\n\n很短。\n\n## 5. 商业化机遇与建议\n"
            "**评估模式**：本报告为**定向评估**。未进行决策评估。\n\n"
            "**决策主体**：未确定。\n\n"
            "**首选商业化路线：通过技术许可向现有市场领导者提供关键技术**\n此路线是首选。\n"))["brief"]
        self.assertEqual(chinese["next"], "通过技术许可向现有市场领导者提供关键技术")
        # A section that says only what it is recommends nothing: the brief
        # falls back to the scorecard's first opportunity, as with no section.
        self.assertEqual(self._next(opening.strip()), "Patent white space in manufacturing scalability [P4].")
        # The words are skipped only where they open a line, not wherever they occur.
        self.assertEqual(self._next("1. **Confirm the decision owner's budget before the assessment mode changes.**"),
                         "Confirm the decision owner's budget before the assessment mode changes.")

    def test_a_label_on_its_own_line_hands_the_step_to_the_line_under_it(self):
        """"**Primary Commercialization Route:**" alone was the first step of 13
        more of the 193: a heading for the sentence below it."""
        route = "The preferred primary route is B2G infrastructure development for regional governments."
        self.assertEqual(self._next(f"**Primary Commercialization Route:**\n{route} It suits freight.\n1. A reason."), route)
        self.assertEqual(self._next(f"**Primary Commercialization Route**\n\n{route}"), route, "the same heading without its colon")
        self.assertEqual(self._next("**首选商业化路线**\n\n建议与电网公司合作开发。其余从略。"), "建议与电网公司合作开发。")
        self.assertEqual(self._next("**Opportunities:**\n\n1. **Build a pilot line.** Then scale."), "Build a pilot line.")
        # A whole paragraph that ends in a colon is the recommendation, not a
        # label for the list under it (the Hyperloop sample is written so).
        paragraph = (f"**Primary Commercialization Route:**\n{route} This route is preferred over "
                     "private-only development for three reasons that the sources support and that follow:\n"
                     "1. Regulatory frameworks are being developed.")
        self.assertEqual(self._next(paragraph), route)
        lone = ("The preferred route is licensing to incumbent equipment makers rather than entering as a vendor, "
                "which the evidence supports in three ways:")
        self.assertEqual(self._next(f"**Primary Commercialization Route:**\n{lone}\n1. Order books are full."), lone)
        # A label with nothing under it before the section ends.
        self.assertEqual(self._next("**Primary Commercialization Route:**"), "Patent white space in manufacturing scalability [P4].")
        # A sub-heading is not the text a label was waiting for.
        self.assertEqual(self._next("**Opportunities:**\n\n### 5.1 Near term\n\n- Build a pilot line."), "Build a pilot line.")

    def test_the_first_step_is_what_to_do_not_a_label_over_it(self):
        """What was still shown as the first step after the two changes above,
        over the 193 saved runs with a scorecard (2026-11-12). The run on the
        public deployment read "Primary commercialization route (one route,
        alternatives secondary)." The forms below are the ones those reports use."""
        # A route label written as a sentence, or too long to be taken for a label.
        single = "The single route advanced is integrated project development sold through long-term offtake."
        self.assertEqual(self._next(
            f"**Primary commercialization route (one route, alternatives secondary).** {single} Reasons follow."), single)
        self.assertEqual(self._next(
            "**Primary commercialization route (analyst inference — one route, with alternatives secondary):**\n"
            "*Subsystem and enabling-layer commercialization* — supplying levitation components to operators.\n"
            "**Secondary alternatives (subordinated):**\n- A full line."),
            "Subsystem and enabling-layer commercialization — supplying levitation components to operators.")
        self.assertEqual(self._next("**首要商业化路径（唯一主要路径）。** 本报告提出以数字化运维软件作为首要商业化路径。理由如下。"),
                         "本报告提出以数字化运维软件作为首要商业化路径。")
        self.assertEqual(self._next("**主导商业化路径：针对电信运营商的混合QKD城域安全服务。**"), "针对电信运营商的混合QKD城域安全服务。")
        self.assertEqual(self._next("**Preferred route:** License the coating process to cell makers. Then scale."),
                         "License the coating process to cell makers.")
        self.assertEqual(self._next("**主要商业化路线：高价值多用途集成平台（风电+X）**"), "高价值多用途集成平台（风电+X）")
        # A sentence that only mentions a route is no label.
        whole = "A potential primary commercialization route is out-licensing the sensor hardware."
        self.assertEqual(self._next(f"1. {whole} More."), whole)
        named = "Primary route selection should wait for the pilot data."
        self.assertEqual(self._next(f"1. {named} More."), named)

        # What the section is, or what it rests on: neither is a step.
        notes = ("**Mode:** Orientation\n\n**GO/NO_GO Status:** Not assessed.\n\n"
                 "**责任决策者**：未确立（not established）。\n\n"
                 "**Note:** The following opportunities are analyst inferences drawn from the evidence.\n\n")
        self.assertEqual(self._next(notes + "1. Build a pilot line with a partner. Then scale."),
                         "Build a pilot line with a partner.")
        self.assertEqual(self._next(notes.strip()), "Patent white space in manufacturing scalability [P4].")
        # A paragraph after such a statement is not a step the statement was labelling.
        self.assertEqual(self._next("**Note:** Analyst inferences follow.\n\nThis section is short.\n\n1. Build a pilot line."),
                         "Build a pilot line.")
        for basis, advice, step in (
            ("**Evidence basis:** All nine marketed products use an autologous approach [M2].",
             "**Recommendation:** Companies could prioritise allogeneic platforms. More follows.",
             "Companies could prioritise allogeneic platforms."),
            ("**Evidence basis.** All nine marketed products use an autologous approach [M2].",
             "**Recommendation.** There may be an opening for allogeneic therapies. More follows.",
             "There may be an opening for allogeneic therapies."),
            ("**Evidence Base:** The ambient-air process achieved 16.13% efficiency.",
             "**Recommendations**: Scale the ambient-air process first.", "Scale the ambient-air process first."),
            ("**证据基础**：六件专利均未涉及界面层或涂层技术。", "**建议**：围绕界面涂层提交专利申请。其余从略。", "围绕界面涂层提交专利申请。"),
            ("**Rationale:** Adoption is expected to hinge on price.", "1. Cut the cost of the membrane first.",
             "Cut the cost of the membrane first."),
            ("**推荐理由：** 该路径在技术和经济上更具近期可行性。", "- 先做示范项目。", "先做示范项目。"),
        ):
            with self.subTest(basis=basis):
                self.assertEqual(self._next(f"{basis}\n\n{advice}"), step)
        self.assertEqual(self._next("**Analyst inference:** Stakeholders may wish to prioritise stable chemistries. More."),
                         "Stakeholders may wish to prioritise stable chemistries.")
        # The same words inside a recommendation are left alone.
        for step in ("Note the regulatory path before filing.", "Recommend two partners early.",
                     "Rationale-driven licensing suits this field.", "Mode switching hardware is the entry point."):
            with self.subTest(step=step):
                self.assertEqual(self._next(f"1. {step} More follows."), step)

        # A heading over a list is the list's heading; the step is its first item.
        self.assertEqual(self._next("**5.1 战略机遇**\n1. **BIPV与建筑市场**：柔性组件可直接满足轻质需求。其余从略。"),
                         "BIPV与建筑市场：柔性组件可直接满足轻质需求。")
        self.assertEqual(self._next("**A. 短期（0-2年）：聚焦已产生收入的先行者**\n- 关注头部企业的产能释放。\n- 其余从略。"),
                         "关注头部企业的产能释放。")
        self.assertEqual(self._next(
            "**Near-Term Opportunities (0–3 Years)**\n\n"
            "*Independent Validation Services*: Given the need for reproducibility, there may be an opening. More."),
            "Independent Validation Services: Given the need for reproducibility, there may be an opening.")
        # A numbered opportunity's title over its own evidence and reasons is the step.
        self.assertEqual(self._next("**Opportunity 1: Lead-Free Perovskite BIPV**\n- **Evidence:** Lead toxicity restricts deployment.\n"
                                    "- **Target:** Building facades."), "Opportunity 1: Lead-Free Perovskite BIPV")
        for title in ("机遇一：干法制造与低温致密化工艺开发", "机遇1：医疗辅助通信设备", "机会一：差异化性能定位", "路径一：技术许可（短期可行）"):
            with self.subTest(title=title):
                self.assertEqual(self._next(f"**{title}**\n- 证据支持：学术文献将干法加工列为关键策略。"), title)
        # Without a number it names no one opportunity: it is the list's heading again.
        self.assertEqual(self._next("**机遇与建议**\n1. 先做示范项目。\n2. 其余从略。"), "先做示范项目。")
        # Over a paragraph, or over nothing, the bold line is the recommendation's own title.
        self.assertEqual(self._next("**Strategic Partnership Model**\nThe HELENA project shows the value of consortia [M1]."),
                         "Strategic Partnership Model")
        self.assertEqual(self._next("**高性能仿真驱动的工程优化与服务。**\n理由：仿真工具有显著优势。"), "高性能仿真驱动的工程优化与服务。")
        self.assertEqual(self._next("**Strategic Partnership Model**"), "Strategic Partnership Model")
        self.assertEqual(self._next("**Strategic Partnership Model**\n\n### 5.2 Later\n\n- Build a pilot line."),
                         "Strategic Partnership Model")

        # A table under a label is not the text the label was waiting for.
        self.assertEqual(self._next("**Opportunities:**\n\n| 机遇 | 短期可行性 |\n|---|---|\n| 健康监测贴片 | 中 |\n\n1. 先开发健康监测贴片。"),
                         "先开发健康监测贴片。")

    def test_the_first_step_is_the_route_wherever_the_section_names_it(self):
        """Since October 2026 the writer's contract has the section name exactly
        one primary commercialization route, among statements of mode, owner,
        cost and provenance in whatever order the model writes them. Of the 88
        saved reports made since then, 83 showed that route as the first step
        and 5 showed something else (2026-11-13), all five with the route under
        a sub-heading: three showed the first reason listed under a heading that
        named the route, two a statement with a label nobody had listed. The
        forms below are the ones those five reports use."""
        mode = "### 评估模式声明\n本章节处于**导向模式**。本报告**不评估**针对特定主体的 GO/NO_GO 决策。\n\n"
        # The route's name is in the sub-heading and its reasons are listed under it.
        self.assertEqual(self._next(
            mode + "### 首选商业化路径：面向新兴市场的离岸绿色氢能独立供电系统\n"
            "**推荐理由：** 相比于传统的深远海并网发电，该路径可能更具近期可行性。\n"
            "1.  **规避电网瓶颈：** 可直接在离岸生产氢气 [A2][A3]。\n2.  **环境适配性：** 水动力条件温和 [A3]。"),
            "面向新兴市场的离岸绿色氢能独立供电系统")
        self.assertEqual(self._next(
            mode + "### 首选商业化路径：高价值化学品生物制造\n**理由**：\n"
            "1.  **技术可行性与差异化**：已实现2-3倍增产 [A3]。\n2.  **经济优势**：单位质量价值更高。"),
            "高价值化学品生物制造")
        for heading in ("### Primary Commercialization Route: Component licensing to incumbents",
                        "### 5.1 Primary Commercialization Route: Component licensing to incumbents",
                        "#### Preferred route (analyst inference): Component licensing to incumbents",
                        "### **Primary Commercialization Route:** Component licensing to incumbents"):
            with self.subTest(heading=heading):
                self.assertEqual(self._next(
                    f"{heading}\n\n**Rationale:**\n1. **Lower capital need.** Licensing avoids a plant.\n2. More."),
                    "Component licensing to incumbents")

        # The sub-heading is the label alone and the route is the line under it,
        # after a statement about cost that is not a step.
        opening = ("**Assessment mode: orientation.** No decision context was supplied. **Actor-specific GO/NO_GO is not "
                   "assessed.**\n\n**Decision owner:** not established.\n\n")
        self.assertEqual(self._next(
            opening + "**Cost, capital and time:** not established. The registry contains no cost figures [A5][A6].\n\n"
            "### Primary route (analyst inference)\n\n"
            "**Route: a platform-agnostic training and assessment layer** (simulation content sold to hospitals). "
            "It rests on the strongest evidence.\n\n*Why this route is preferred (analyst inference).*\n"
            "- It rests on the strongest-rated evidence in the registry."),
            "A platform-agnostic training and assessment layer (simulation content sold to hospitals).")
        self.assertEqual(self._next(
            opening + "**Provenance legend.** *Observed facts* are statements in cited source summaries. "
            "*Estimates* are market-report figures.\n\n### Primary commercialization route\n\n"
            "**Primary route (analyst orientation recommendation): an enabling-technology layer sold to every "
            "platform maker.**\n\nRationale from evidence:\n- The fastest-growing value pool is digital [M5]."),
            "An enabling-technology layer sold to every platform maker.")
        self.assertEqual(self._next(
            "### Primary commercialization route\n\nThe preferred route is licensing to cell makers. It needs no plant.\n\n"
            "- Order books are full."), "The preferred route is licensing to cell makers.")
        self.assertEqual(self._next("### 首选商业化路线\n\n建议与电网公司合作开发。其余从略。\n\n- 订单充足。"), "建议与电网公司合作开发。")

        # The route is the step even when something else stands before it in the
        # section: a statement nobody listed, or a list of gates.
        self.assertEqual(self._next(
            "**Scope of this section.** Orientation only; no owner has approved a gate.\n\n"
            "1. Gate one is a pilot line with a partner.\n\n"
            "**Primary Commercialization Route:** License the coating process to cell makers. Then scale."),
            "License the coating process to cell makers.")
        self.assertEqual(self._next(
            "1. Gate one is a pilot line with a partner.\n\n### Primary commercialization route\n\n"
            "The preferred route is licensing to cell makers. It needs no plant."),
            "The preferred route is licensing to cell makers.", "a list before the route's sub-heading")
        # A name in a sub-heading is read as any step is: without its citations.
        self.assertEqual(self._next("### Primary Commercialization Route: Licensing to incumbents [M1][M2]\n\n- A reason."),
                         "Licensing to incumbents")
        # A route's name over its own reasons is the step, as an opportunity's title is.
        self.assertEqual(self._next(
            "**Primary Commercialization Route: Component licensing to incumbents**\n"
            "1. **Lower capital need.** Licensing avoids a plant.\n2. More."), "Component licensing to incumbents")

        # Without a route, the two statements are still not steps.
        notes = ("**Cost, capital and time:** not established. No source gives a figure.\n\n"
                 "**Provenance legend.** Observed facts are cited; estimates are marked.\n\n")
        self.assertEqual(self._next(notes + "1. Build a pilot line with a partner. Then scale."),
                         "Build a pilot line with a partner.")
        self.assertEqual(self._next(notes.strip()), "Patent white space in manufacturing scalability [P4].")
        for step in ("Cost, capital and time are the three limits to plan around.",
                     "Provenance legends on each figure would help a reviewer."):
            with self.subTest(step=step):
                self.assertEqual(self._next(f"1. {step} More follows."), step)

        # What is not a route's label.
        self.assertEqual(self._next("### Primary route options compared\n\n1. Build a pilot line. Then scale."),
                         "Build a pilot line.", "a sub-heading that only mentions a route")
        self.assertEqual(self._next("### Primary commercialization route\n\n### Alternatives\n\n- A full line of vehicles."),
                         "A full line of vehicles.", "a route sub-heading with nothing under it hands on to what follows")
        self.assertEqual(self._next("1. Build a pilot line. Then scale.\n2. **Route:** direct sales to utilities."),
                         "Build a pilot line.", "a bare 'Route:' further down is one entry's detail")
        self.assertEqual(self._next("1. Route selection should wait for the pilot data. More."),
                         "Route selection should wait for the pilot data.")
        self.assertEqual(self._next("1. Build a pilot line. Then scale.\n2. Primary route selection should wait for the pilot data."),
                         "Build a pilot line.", "a sentence that opens with the words is not labelled as the route")
        # A statement of what the section is does not become the route by standing under its sub-heading.
        self.assertEqual(self._next("### Primary commercialization route\n\n**Assessment mode: orientation.** No context.\n\n"
                                    "1. License the process to cell makers. Then scale."),
                         "License the process to cell makers.")
        elsewhere = self._brief(markdown=(
            "## Executive Summary\n\nShort.\n\n## 4. Target Industries\n\n### Primary Commercialization Route: Wrong place\n\n"
            "## 5. Commercialization Opportunities & Recommendations\n\n1. Build a pilot line. Then scale.\n"))["brief"]
        self.assertEqual(elsewhere["next"], "Build a pilot line.", "only the recommendations section is read")
        # A table row or a quotation under a route sub-heading is not the route.
        self.assertEqual(self._next("### Primary commercialization route\n\n| Route | Fit |\n|---|---|\n| Licensing | High |\n\n"
                                    "> Quoted remark.\n\nLicense the process to cell makers. Then scale."),
                         "License the process to cell makers.")

    def test_the_summary_line_is_about_the_technology_not_about_the_report(self):
        """The brief quotes the executive summary's first sentence that is not
        about the report. Of the 88 saved reports made since October 2026, 21
        showed a sentence about the report instead and one showed nothing
        (2026-11-13): an opener the rule did not know ("This orientation brief
        synthesizes…"), a statement of the assessment mode standing second, a
        first paragraph with nothing else in it, and a summary written as a
        list. The forms below are the ones those reports use."""
        finding = "The technology is moving from early clinical adoption to procedure-specific optimization."
        # An opener that names the report by another word, or with a word in between.
        for opener in (
            "This orientation brief synthesizes findings from academic research, patent analysis, and market intelligence.",
            "This orientation assessment evaluates the commercialization potential based on a validated registry.",
            "This orientation report synthesizes validated academic, patent, and market intelligence regarding SBSP.",
            "This is an orientation brief built from three small, validated evidence registries: academic, patent and market.",
            "This commercialization assessment covers three evidence registries.",
        ):
            with self.subTest(opener=opener):
                self.assertEqual(self._summary(f"{opener} {finding} More follows."), finding)
        # The mode, stated as the sentence after the opener.
        for mode in (
            "It is an orientation-mode assessment: no actor-specific decision context was supplied, so GO/NO_GO is not assessed.",
            "It is an orientation-mode brief: no actor-specific GO/NO_GO decision is assessed.",
            "It is written in orientation mode: no actor-specific decision context was supplied.",
            "No actor-specific decision context was supplied, so **actor-specific GO/NO_GO is not assessed**.",
            "Conclusions are provisional because the evidence is abstract-, snippet- and market-report-level.",
            "The report is an evidence-linked orientation brief, not a recommendation for any particular investor.",
        ):
            with self.subTest(mode=mode):
                self.assertEqual(self._summary(
                    f"This report synthesizes three validated evidence registries. {mode} {finding} More follows."), finding)

        # A first paragraph with nothing but the report in it: the next one is read.
        self.assertEqual(self._summary(
            "This report synthesizes three validated evidence registries — academic [A1, A2], patent [P1] and market [M1] — "
            "into an orientation brief. It is an orientation-mode assessment: no decision context was supplied.\n\n"
            f"{finding} In gynecologic applications, outcomes are comparable [A1]."), finding)
        self.assertEqual(self._summary(
            "本报告基于三个已校验的证据报告（学术文献 A1–A7、专利记录 P1–P8）编制，对特高压直流输电技术的商业化前景进行定向评估。"
            "**本报告处于定向（orientation）模式，未评估任何特定主体的 GO/NO_GO 决策。**\n\n主要判断如下：\n\n"
            "- **技术成熟度**：特高压直流输电已是运行中的大规模技术 [A1]。但成熟度判断属分析者推断。\n- **市场**：其余从略。"),
            "技术成熟度：特高压直流输电已是运行中的大规模技术。")
        for mode in ("需要明确的是，本报告处于**方向性指导模式（orientation mode）**，未针对任何特定决策主体进行GO/NO_GO评估。",
                     "评估模式为**方向性指导（orientation）**，未对任何特定参与者进行GO/NO_GO决策评估。"):
            with self.subTest(mode=mode):
                self.assertEqual(self._summary(
                    f"本报告基于经过验证的学术研究、专利分析与市场情报数据，对量子密钥分发网络的商业化前景进行综合评估。{mode}"
                    "当前证据表明，QKD网络正处于从点对点实验链路向多层级网络过渡的阶段。其余从略。"),
                    "当前证据表明，QKD网络正处于从点对点实验链路向多层级网络过渡的阶段。")
        # A paragraph that states the mode under its own label is about the mode to its end.
        self.assertEqual(self._summary(
            "**Assessment Mode:** Orientation. General next steps are identified, but they are not a recommendation.\n\n"
            f"{finding} More follows."), finding)

        # A summary written as a list. The first point states the mode; the next
        # one's bold title is the heading of its first sentence, so both are quoted.
        points = ("- **Assessment mode: orientation.** No actor-specific decision context was supplied, so GO/NO_GO is not "
                  "assessed. The report is an evidence-linked orientation brief, not a recommendation.\n"
                  "- **Maturity is uneven across sub-fields.** Reviews describe RAS as having transformed surgical practice "
                  "[A2][A6]. Reconstructive microsurgery is described as maturing.\n"
                  "- **Patent evidence is thin.** Eight records, with snippet-level evidence only.")
        self.assertEqual(self._summary(points),
                         "Maturity is uneven across sub-fields. Reviews describe RAS as having transformed surgical practice.")
        self.assertEqual(self._summary(
            "This is an orientation brief built from three small registries. No actor-specific decision context was supplied.\n\n"
            "- **Maturity is uneven.** Robotic-assisted surgery (RAS) appears established in gynecologic applications. More.\n"
            "- **Persistent barriers** include high installation and maintenance costs [A1]."),
            "Maturity is uneven. Robotic-assisted surgery (RAS) appears established in gynecologic applications.")
        self.assertEqual(self._summary(
            "核心发现如下：\n\n- **市场机遇明确但尚处早期。** 美国BCI市场正处于关键转折点 [A6]。其余从略。\n- **其余从略。**"),
            "市场机遇明确但尚处早期。美国BCI市场正处于关键转折点。")
        # A point that is one sentence, or opens with a long one, is quoted as it stands.
        self.assertEqual(self._summary("1. Solid-state cells are early [A1]. Pilot lines exist.\n2. More."), "Solid-state cells are early.")
        self.assertEqual(self._summary("- **Persistent barriers** include high installation and maintenance costs [A1]. More."),
                         "Persistent barriers include high installation and maintenance costs.")
        self.assertEqual(self._summary("- **Maturity is uneven.**\n- **Patents are thin.** Eight records only."), "Maturity is uneven.")
        long_title = "The incumbent position is strong across every high-volume specialty that the registry covers today."
        self.assertEqual(self._summary(f"- **{long_title}** One report relays 3.1 million procedures."), long_title)
        # A plain paragraph before the list is still read first.
        self.assertEqual(self._summary(f"{finding}\n\n- **Maturity is uneven.** RAS appears established."), finding)

        # What is not read: a sub-heading, a quotation, a table row, a line that only leads in.
        self.assertEqual(self._summary(
            "### Overview\n\n> Quoted remark about the field.\n\n| Field | State |\n|---|---|\n| Urology | Mature |\n\n"
            f"Key findings:\n\n{finding} More."), finding)
        # A summary with nothing but the report in it still shows its first sentence.
        only = "This orientation brief synthesizes validated academic, patent, and market intelligence regarding hyperloop."
        self.assertEqual(self._summary(f"{only} It is an orientation-mode assessment: no decision context was supplied."), only)
        self.assertIsNone(self._summary("- **Assessment mode: orientation.** No decision context was supplied."))
        # That fallback is the first paragraph's, not a later one's and not a list item's.
        self.assertEqual(self._summary(f"{only}\n\nIt is an orientation-mode assessment: no decision context was supplied."), only)
        self.assertIsNone(self._summary(f"- {only}\n- It is an orientation-mode assessment: no decision context was supplied."))
        # Only the executive summary is read, wherever it stands in the report.
        placed = self._brief(markdown=(
            "## 1. Technology Overview & Maturity\n\nThe incumbent is commercially available today.\n\n"
            f"## Executive Summary\n\n{only} {finding}\n\n## Evidence Limitations\n\nSources are sparse.\n"))["brief"]
        self.assertEqual(placed["summary"], finding)
        # A long sentence is cut at a word, and so is a title with the sentence it heads.
        long_finding = ("The technology is moving from early clinical adoption to procedure-specific optimization, "
                        + "with platform diversification beyond the incumbent in urology, gynecology and general surgery, " * 3
                        + "and more.")
        cut = self._summary(f"{only} {long_finding}")
        # Cut where a clause ends (SaidAccuratelyTests), so it may stop well short of the limit.
        self.assertTrue(cut.endswith("…") and 80 < len(cut) <= 240 and long_finding.startswith(cut[:-1]), cut)
        self.assertEqual(long_finding[len(cut) - 1], ",", "the cut falls at the end of a clause")
        self.assertRegex(long_finding[len(cut) - 1:], r"^[\s,;:]", "the cut falls between words")
        joined = self._summary(f"- **Maturity is uneven.** {long_finding}")
        self.assertTrue(joined.startswith("Maturity is uneven. The technology is moving") and joined.endswith("…")
                        and len(joined) <= 240, joined)
        # Sentences that only share a word with the rules are findings.
        for kept in ("The brief window before the core patents expire favours licensing.",
                     "It is an established modality in urology.",
                     "This is a mature technology in gynecologic surgery.",
                     "No actor has yet shipped a commercial system.",
                     "Conclusions from two randomized trials favour the robotic approach.",
                     "Assessment of 30 trials shows comparable outcomes.",
                     "评估结果显示该技术已进入示范阶段。"):
            with self.subTest(kept=kept):
                self.assertEqual(self._summary(f"{kept} More follows."), kept)

    def _summary(self, paragraph):
        return self._brief(markdown=f"## Executive Summary\n\n{paragraph}\n")["brief"]["summary"]

    def test_a_full_stop_inside_a_number_or_an_abbreviation_does_not_end_the_sentence(self):
        """Every full stop used to end a sentence. Over the 193 saved runs with
        a scorecard (2026-11-12) that cut 33 of the 374 brief lines short: the
        summary 14 times, 12 of them inside a number ("...a global market
        estimated at USD 5,206."), and the first step 19 times. The forms below
        are the ones those reports use."""
        # Inside a number: a decimal point has no space after it.
        self.assertEqual(
            self._summary("The market is estimated at USD 5,206.15 million in 2025 [M1]. However, none is approved."),
            "The market is estimated at USD 5,206.15 million in 2025.")
        self.assertEqual(self._summary("司美格鲁肽在2025年占据最大的收入份额，达52.83%，市场集中。其余从略。"),
                         "司美格鲁肽在2025年占据最大的收入份额，达52.83%，市场集中。")
        self.assertEqual(self._summary("超薄陶瓷电解质膜（25微米厚Li₀.₃₄La₀.₅₆TiO₃）已有报道。其余从略。"),
                         "超薄陶瓷电解质膜（25微米厚Li₀.₃₄La₀.₅₆TiO₃）已有报道。")
        # Inside an abbreviation, whatever follows it.
        shipped = "Oxford PV began commercial sale, shipping to a U.S.-based customer in September 2024."
        self.assertEqual(self._summary(f"{shipped} This milestone matters."), shipped)
        agency = "The device was cleared by the U.S. Food and Drug Administration in 2023."
        self.assertEqual(self._summary(f"{agency} Sales followed."), agency)
        interface = "The preferred route is the non-penetrating cortical interface (e.g., thin-film arrays or stentrodes)."
        self.assertEqual(self._next(f"1. {interface} It avoids surgery."), interface)
        named = "License the subsystem tools (e.g. Toyota's degradation models) to equipment makers."
        self.assertEqual(self._next(f"1. {named} Then scale."), named)
        enabling = "Sell cost-of-ownership enablement for established platforms, i.e., products that improve their economics."
        self.assertEqual(self._next(f"1. {enabling} More follows."), enabling)
        against = "Position the cell on cycle life vs. the incumbent lithium iron phosphate chemistry."
        self.assertEqual(self._next(f"1. {against} More follows."), against)
        numbered = "File a continuation of U.S. Patent No. 5 before the grace period ends."
        self.assertEqual(self._next(f"1. {numbered} More follows."), numbered)
        # Each abbreviation the rule names, before a capitalised word, where
        # nothing but the name keeps the sentence whole.
        for abbreviation in ("e.g.", "i.e.", "vs.", "cf.", "et al.", "approx.", "ca.", "Dr.", "Inc.", "Ltd.",
                             "Corp.", "Co.", "No.", "Nos.", "Fig.", "Figs.", "U.S.", "U.K."):
            with self.subTest(abbreviation=abbreviation):
                whole = f"Compare the cell design {abbreviation} Zeta Works before scaling."
                self.assertEqual(self._next(f"1. {whole} More follows."), whole)
        # A closing quotation mark or bracket belongs to the sentence it closes.
        corridors = 'Target the fixed regional "green corridors."'
        self.assertEqual(self._next(f"1. {corridors} This route is preferred."), corridors)
        self.assertEqual(self._next("1. 首选路线是与电网公司合作（见下文。）其余从略。"), "首选路线是与电网公司合作（见下文。）")
        # A heading's own number or letter is not a sentence: "A." alone was
        # the first step of seven runs.
        self.assertEqual(self._next("**A. 短期（0-2年）：聚焦已产生收入的先行者**\n\n其余从略。"),
                         "A. 短期（0-2年）：聚焦已产生收入的先行者")
        self.assertEqual(self._next("**1. Build a pilot line with a partner.** Semi-solid first."),
                         "1. Build a pilot line with a partner.")

    def test_a_full_stop_that_does_end_a_sentence_still_does(self):
        """What the rule above must not swallow. Where it cannot tell, it keeps
        the two sentences together and the length limit trims them; it never
        cuts inside one."""
        for text, first in (
            ("Build a pilot line. Then scale.", "Build a pilot line."),
            # A sentence that ends on a number, before one that starts with one.
            ("Costs fell by half in 2024. 15 firms now ship cells.", "Costs fell by half in 2024."),
            # Before a word that only looks lowercase.
            ("Start with the cancer vaccine. mRNA platforms follow.", "Start with the cancer vaccine."),
            ("Sell films, coatings, etc. The margins differ.", "Sell films, coatings, etc."),
            ("Is the market ready? Not yet.", "Is the market ready?"),
            ("Raise a Series A. Investors expect it.", "Raise a Series A."),
            # One word is a sentence; only a heading's single letter or number is not.
            ("Partner. Do not build alone.", "Partner."),
            # A word that merely ends like an abbreviation ("ca.", "co.").
            ("Enter North America. The margins differ.", "Enter North America."),
            ("建议与电网公司合作开发。其余从略。", "建议与电网公司合作开发。"),
            # "No" is a word as well as an abbreviation.
            ("The answer is no. 15 firms tried.", "The answer is no."),
        ):
            with self.subTest(text=text):
                self.assertEqual(self._next(f"1. {text}"), first)
        # An abbreviation that goes on in lower case does not end the sentence.
        self.assertEqual(self._next("1. Sell films, coatings, etc. and license the process. More follows."),
                         "Sell films, coatings, etc. and license the process.")

    def test_a_report_saved_with_windows_line_endings_reads_the_same(self):
        """The benchmark corpus is CRLF; a bold-led recommendation there was
        missed because "." never matches a carriage return."""
        crlf = _REPORT.replace("\n", "\r\n")
        data = self._brief(markdown=crlf)["brief"]
        self.assertEqual(data["next"], "Semi-solid-state batteries as an entry point.")
        self.assertEqual(data["summary"], "The technology shows promise for higher energy density, yet barriers remain unresolved.")

    def test_a_first_step_cut_to_fit_offers_the_whole_sentence(self):
        """The production run's first step ended "may be the…" and nothing
        on the page let its reader finish the sentence (2026-11-18)."""
        long = ("License the tandem cell architecture to an established module manufacturer under a field-limited "
                "agreement, because the patent family covers the recombination junction and the passivation stack "
                "while the remaining encapsulation and scale-up questions may be the licensee's to answer in its own "
                "pilot line over the first two years.")
        self.assertGreater(len(long), 240)
        seen = self._brief(markdown=f"## 5. Commercialization Opportunities & Recommendations\n\n1. {long} More.\n")
        shown = seen["brief"]["next"]
        self.assertTrue(shown.endswith("…") and len(shown) <= 240 and long.startswith(shown[:-1]))
        self.assertEqual(seen["brief"]["next_whole"], long)
        expand = seen["brief_view"]["next_expand"]
        self.assertEqual((expand["text"], expand["type"], expand["expanded"]), ("Show the whole sentence", "button", "false"))
        self.assertEqual(expand["shown"], shown)
        self.assertEqual((expand["after"], expand["gone"]), (long, True))
        # A step that fits is whole already and has no button; nor has the scorecard's opportunity.
        short = self._brief(markdown="## 5. Commercialization Opportunities & Recommendations\n\n1. Run a field trial.\n")
        self.assertEqual((short["brief"]["next"], short["brief"]["next_whole"]), ("Run a field trial.", None))
        self.assertIsNone(short["brief_view"]["next_expand"])
        self.assertIsNone(self._brief(markdown="")["brief_view"]["next_expand"])

    def test_the_risk_and_the_step_keep_their_citations_as_buttons(self):
        shown = self._brief(markdown="")["brief_view"]
        self.assertEqual(shown["cards"]["risk"], "Biggest riskNo named commercial actors in the market registry [M2, M3].")
        self.assertEqual(shown["cites"], ["P2", "M2 M3", "P4"])

    def test_what_would_change_the_verdict_is_read_from_the_checks(self):
        data = self._brief(markdown=_REPORT_WITHOUT_LIMITS)["brief"]
        self.assertEqual(data["changers"], [
            {"key": "brief_change_evidence", "value": 2.0},
            {"key": "brief_change_market"},
            {"key": "brief_change_grounding", "n": 2},
            {"key": "brief_change_context"},
        ])
        shown = self._brief(markdown=_REPORT_WITHOUT_LIMITS)["brief_view"]["changers"]
        self.assertEqual([reason for reason, _ in shown], ["evidence", "market", "grounding", "context"])
        self.assertEqual(shown[0][1], "More high-credibility sources: evidence confidence is 2 / 5.")

    _LIMITS = ("\n## Evidence Limitations\n\n"
               "- **Academic sources.**\n"
               "  - Only 8 sources, assessed from abstracts only.\n"
               "  - No author or affiliation data.\n"
               "- **Patent sources.**\n"
               "  - Eight Google Patents search snippets only [P1, P2].\n"
               "  - Legal status, claim scope and ownership are unverified.\n"
               "- **Market sources.**\n"
               "  - All are medium credibility at best. There are no primary filings.\n"
               "\n## References\n\n[A1] A paper.\n")

    def test_what_would_change_quotes_the_reports_own_evidence_limitations_first(self):
        """The first line under "What would change this verdict" read "Market
        figures that measure the same thing: the ones collected may not…" in
        every one of three reports the user opened on 2026-11-21: a sentence
        built from a score, the same everywhere, read as boilerplate. The
        report's own "Evidence Limitations" names the gaps of this report;
        the first of each group is quoted, up to three, ahead of the lines
        the checks give, and the generic market line is left out when the
        report names its own."""
        report = _REPORT.replace("\n## Evidence Limitations\n\nSources are sparse.", "") + self._LIMITS
        data = self._brief(markdown=report)
        self.assertEqual(data["brief"]["changers"], [
            {"key": "brief_change_report", "text": "Only 8 sources, assessed from abstracts only."},
            {"key": "brief_change_report", "text": "Eight Google Patents search snippets only."},
            {"key": "brief_change_report", "text": "All are medium credibility at best."},
            {"key": "brief_change_evidence", "value": 2.0},
        ])
        view = data["brief_view"]
        self.assertEqual(view["changers"][:3], [["report", "Only 8 sources, assessed from abstracts only."],
                                                ["report", "Eight Google Patents search snippets only."],
                                                ["report", "All are medium credibility at best."]])
        self.assertEqual(view["changer_quotes"], [True, True, True, False], "the report's words are quoted")
        self.assertEqual(view["changers_from"], "The report's own evidence limitations:")
        # One gap of its own: the market line is still left out, the checks' lines follow.
        one = self._brief(markdown=_REPORT + "\n- The only gap [A1].\n")
        self.assertEqual([c["key"] for c in one["brief"]["changers"]],
                         ["brief_change_report", "brief_change_evidence", "brief_change_grounding", "brief_change_context"])
        # A Traditional Chinese section, with either character its heading is written with (#1316).
        for heading in ("證據侷限性", "證據局限性"):
            gap = _REPORT[:_REPORT.index("## Evidence Limitations")] + f"## {heading}\n\n- 只有八篇論文，且僅讀取摘要 [A1]。\n"
            self.assertEqual(self._brief(markdown=gap)["brief"]["changers"][0],
                             {"key": "brief_change_report", "text": "只有八篇論文，且僅讀取摘要。"})
        # No group heads: the first three entries, labels passed over.
        flat = self._brief(markdown=_REPORT + "\n- **Note:**\n- One gap [A1].\n- Two.\n- Three.\n- Four.\n")
        self.assertEqual([c.get("text") for c in flat["brief"]["changers"][:3]], ["One gap.", "Two.", "Three."])
        # Sub-headings as groups, and a bold paragraph label as one.
        headed = self._brief(markdown=_REPORT.replace("Sources are sparse.",
            "### Academic\n- A first [A1].\n- A second.\n\n**Market Sources:**\n- M first.\n- M second."))
        self.assertEqual([c.get("text") for c in headed["brief"]["changers"][:3]], ["A first.", "M first.", "A second."])

    def test_without_entries_of_its_own_the_brief_keeps_the_lines_the_checks_give(self):
        # The section is missing, or under another heading.
        for report in (_REPORT.replace("\n## Evidence Limitations\n\nSources are sparse.\n", "\n"), _REPORT_WITHOUT_LIMITS):
            with self.subTest(report=report[-60:]):
                data = self._brief(markdown=report)
                self.assertEqual([c["key"] for c in data["brief"]["changers"]],
                                 ["brief_change_evidence", "brief_change_market", "brief_change_grounding",
                                  "brief_change_context"])
                self.assertEqual(
                    [g["lead"] for g in data["brief_view"]["changers_groups"]],
                    ["From the automated checks:"],
                )
        # A list elsewhere in the report is not the section's.
        elsewhere = self._brief(markdown=_REPORT_WITHOUT_LIMITS.replace("## 1. Technology Overview & Maturity\n",
                                                         "## 1. Technology Overview & Maturity\n\n- A list item.\n"))
        self.assertNotIn("brief_change_report", [c["key"] for c in elsewhere["brief"]["changers"]])

    def test_a_section_written_as_paragraphs_is_quoted_by_its_paragraphs(self):
        """103 of 377 saved runs still gave the generic market line first: the
        runs whose section is paragraphs. The public sample's section opens
        with a paragraph that ends with a colon, then one paragraph per
        domain under a bold label; the first sentence of each is quoted."""
        sample = (_REPO / "examples" / "solid-state-batteries-ev.md").read_text(encoding="utf-8")
        data = self._brief(markdown=sample)
        self.assertEqual([c.get("text") for c in data["brief"]["changers"][:3]], [
            "The academic registry is limited to four sources published between 2024 and 2025.",
            "The patent analysis is based on a small, code-validated sample of eight patents.",
            "Market size estimates vary by more than five-fold across sources ($119 million to $1.6 billion "
            "for 2025), indicating high uncertainty and lack of consensus.",
        ])
        self.assertNotIn("brief_change_market", [c["key"] for c in data["brief"]["changers"]])
        # _REPORT's one-paragraph section is quoted the same way.
        one = self._brief(markdown=_REPORT)
        self.assertEqual(one["brief"]["changers"][0], {"key": "brief_change_report", "text": "Sources are sparse."})
        # A section with list entries is read by them alone; its paragraphs stay out.
        mixed = self._brief(markdown=_REPORT + "\nA second paragraph.\n\n- The only entry [A1].\n")
        self.assertEqual([c.get("text") for c in mixed["brief"]["changers"] if c["key"] == "brief_change_report"],
                         ["The only entry."])

    def test_a_chinese_section_of_paragraphs_is_quoted_the_same_way(self):
        chinese = ("# 评估\n\n## 执行摘要\n\n该技术处于试点阶段 [A1]。\n\n## 证据局限性\n\n"
                   "**学术证据局限性：** 仅含六篇论文 [A1]。更广泛的文献可能提供不同的视角。\n\n"
                   "**专利证据局限性：** 专利权利要求未经审核 [P1]。法律状态未确认。\n")
        data = self._brief(markdown=chinese)
        self.assertEqual([c.get("text") for c in data["brief"]["changers"] if c["key"] == "brief_change_report"],
                         ["仅含六篇论文。", "专利权利要求未经审核。"])

    def test_the_chinese_section_is_read_too_and_the_heading_fits_the_brief(self):
        chinese = ("# 评估\n\n## 执行摘要\n\n该技术处于试点阶段 [A1]。\n\n## 证据局限性\n\n"
                   "1. **学术证据局限性**：\n   - 仅含六篇论文，更广泛的文献可能提供不同的视角。\n   - 部分来源为综述。\n"
                   "2. **专利证据局限性**：\n   - 专利权利要求未经审核 [P1]。\n")
        data = self._run(language="Simplified Chinese", brief={"scores": _SCORES, "markdown": chinese,
                                                               "progress": _PROGRESS})
        self.assertEqual([c.get("text") for c in data["brief"]["changers"][:2]],
                         ["仅含六篇论文，更广泛的文献可能提供不同的视角。", "专利权利要求未经审核。"])
        self.assertEqual(data["brief_view"]["changers_from"], "报告自己写出的证据局限：")
        self.assertEqual(data["brief_view"]["changers_title"], "什么会改变这个判断")
        # A brief with no conclusion is an assessment, not a verdict, in English.
        self.assertEqual(self._brief()["brief_view"]["changers_title"], "What would change this assessment")
        asked = {**_PROGRESS, "decision_gate": {"mode": "decision_support"}}
        self.assertEqual(self._brief(progress=asked)["brief_view"]["changers_title"], "What would change this verdict")

    def test_changers_split_report_gaps_and_automated_checks_under_separate_leads(self):
        """Report gaps stay under the report lead and automated-check lines get
        their own lead in both English and Chinese, with reworded grounding copy (#880)."""
        en_report = (
            "# Assessment\n\n## Executive Summary\n\nPilot stage [A1].\n\n"
            "## Evidence Limitations\n\n"
            "- Only abstracts were retrieved.\n"
            "- No primary market filings.\n"
        )
        zh_report = (
            "# 评估\n\n## 执行摘要\n\n试点阶段 [A1]。\n\n"
            "## 证据局限性\n\n"
            "- 仅检索到论文摘要。\n"
            "- 缺乏一手市场财报。\n"
        )
        scores = {**_SCORES, "evidence_confidence": 4.0, "market_accessibility": 4.0, "market_uncertainty": False}
        progress = {
            "decision_gate": {"mode": "decision_support"},
            "claim_grounding": {"checked": 0, "unverifiable": 4, "ungrounded": 0},
        }

        en = self._run(language="English", brief={"scores": scores, "markdown": en_report, "progress": progress})
        self.assertEqual(en["brief_view"]["changers_groups"], [
            {
                "lead": "The report's own evidence limitations:",
                "items": [
                    ["report", "Only abstracts were retrieved."],
                    ["report", "No primary market filings."],
                ],
            },
            {
                "lead": "From the automated checks:",
                "items": [
                    ["grounding", "4 numeric claims could not be checked against the saved text of their sources."],
                ],
            },
        ])

        zh = self._run(language="Simplified Chinese", brief={"scores": scores, "markdown": zh_report, "progress": progress})
        self.assertEqual(zh["brief_view"]["changers_groups"], [
            {
                "lead": "报告自己写出的证据局限：",
                "items": [
                    ["report", "仅检索到论文摘要。"],
                    ["report", "缺乏一手市场财报。"],
                ],
            },
            {
                "lead": "来自自动检查：",
                "items": [
                    ["grounding", "4 条数值声明无法对照已保存的来源正文核对。"],
                ],
            },
        ])

        # With only check lines, only the automated-checks lead is shown.
        checks_only_en = self._run(
            language="English",
            brief={"scores": scores, "markdown": _REPORT_WITHOUT_LIMITS, "progress": progress},
        )
        self.assertEqual(checks_only_en["brief_view"]["changers_groups"], [
            {
                "lead": "From the automated checks:",
                "items": [
                    ["grounding", "4 numeric claims could not be checked against the saved text of their sources."],
                ],
            },
        ])
        checks_only_zh = self._run(
            language="Simplified Chinese",
            brief={"scores": scores, "markdown": _REPORT_WITHOUT_LIMITS, "progress": progress},
        )
        self.assertEqual(checks_only_zh["brief_view"]["changers_groups"], [
            {
                "lead": "来自自动检查：",
                "items": [
                    ["grounding", "4 条数值声明无法对照已保存的来源正文核对。"],
                ],
            },
        ])

    def test_a_clean_run_with_a_decision_context_says_nothing_qualifies_the_score(self):
        scores = {**_SCORES, "evidence_confidence": 4.0, "market_accessibility": 4.0}
        progress = {**_PROGRESS, "claim_grounding": {"checked": 5, "ungrounded": 0, "unverifiable": 0},
                    "decision_gate": {"mode": "decision_support"}}
        data = self._brief(scores=scores, progress=progress, markdown=_REPORT_WITHOUT_LIMITS)["brief"]
        self.assertEqual(data["changers"], [])
        shown = self._brief(scores=scores, progress=progress, markdown=_REPORT_WITHOUT_LIMITS)["brief_view"]["changers"]
        self.assertEqual(shown, [["none", "Nothing in the checks qualifies the score; new evidence in any domain would still move it."]])

    def test_ungrounded_claims_and_thin_domains_are_named_before_the_context_line(self):
        progress = {**_PROGRESS, "claim_grounding": {"checked": 3, "ungrounded": 1, "unverifiable": 0},
                    "consistency": {"blockers": 1}, "source_counts": {"academic": 2, "patent": 8, "market": 8}}
        data = self._brief(progress=progress, markdown=_REPORT_WITHOUT_LIMITS)["brief"]
        self.assertEqual([c["key"] for c in data["changers"]],
                         ["brief_change_evidence", "brief_change_market", "brief_change_ungrounded", "brief_change_consistency"])
        shown = self._brief(progress=progress, scores={**_SCORES, "evidence_confidence": 4.0, "market_accessibility": 4.0},
                            markdown=_REPORT_WITHOUT_LIMITS)
        self.assertEqual([r for r, _ in shown["brief_view"]["changers"]], ["ungrounded", "consistency", "sources", "context"])
        self.assertEqual(shown["brief_view"]["changers"][2][1], "More Academic sources: only 2 were found.")

    def test_singular_and_plural_counts_in_brief_changers_keep_data_reason(self):
        """#1563: 1 uses the singular in English, 2 keeps the plural, Chinese
        stays unchanged for both, and data-reason never carries _one."""
        clean_scores = {**_SCORES, "evidence_confidence": 4.0, "market_accessibility": 4.0}
        gate = {"mode": "decision_support"}
        cases = (
            (
                "ungrounded",
                lambda n: {**_PROGRESS, "decision_gate": gate, "source_counts": {"academic": 5, "patent": 5, "market": 5},
                           "claim_grounding": {"checked": 3, "ungrounded": n, "unverifiable": 0}},
                {
                    ("English", 1): "An explanation for 1 numeric claim the cited sources do not state.",
                    ("English", 2): "An explanation for 2 numeric claims the cited sources do not state.",
                    ("Simplified Chinese", 1): "解释 1 条引用来源中找不到的数值声明。",
                    ("Simplified Chinese", 2): "解释 2 条引用来源中找不到的数值声明。",
                },
            ),
            (
                "grounding",
                lambda n: {**_PROGRESS, "decision_gate": gate, "source_counts": {"academic": 5, "patent": 5, "market": 5},
                           "claim_grounding": {"checked": 0, "ungrounded": 0, "unverifiable": n}},
                {
                    ("English", 1): "1 numeric claim could not be checked against the saved text of its sources.",
                    ("English", 2): "2 numeric claims could not be checked against the saved text of their sources.",
                    ("Simplified Chinese", 1): "1 条数值声明无法对照已保存的来源正文核对。",
                    ("Simplified Chinese", 2): "2 条数值声明无法对照已保存的来源正文核对。",
                },
            ),
            (
                "sources",
                lambda n: {**_PROGRESS, "decision_gate": gate, "source_counts": {"academic": 5, "patent": n, "market": 5},
                           "claim_grounding": {"checked": 3, "ungrounded": 0, "unverifiable": 0}},
                {
                    ("English", 0): "More Patents sources: only 0 were found.",
                    ("English", 1): "More Patents sources: only 1 was found.",
                    ("English", 2): "More Patents sources: only 2 were found.",
                    ("Simplified Chinese", 0): "更多专利来源：只找到 0 条。",
                    ("Simplified Chinese", 1): "更多专利来源：只找到 1 条。",
                    ("Simplified Chinese", 2): "更多专利来源：只找到 2 条。",
                },
            ),
        )
        for reason, make_progress, expected in cases:
            for (language, count), sentence in expected.items():
                with self.subTest(reason=reason, language=language, count=count):
                    shown = self._run(
                        language=language,
                        brief={"scores": clean_scores, "markdown": _REPORT_WITHOUT_LIMITS,
                               "sources": _SOURCES, "progress": make_progress(count)},
                    )["brief_view"]["changers"]
                    self.assertEqual(shown, [[reason, sentence]])

    def test_without_a_readable_scorecard_there_is_no_brief(self):
        self.assertIsNone(self._run(brief={"scores": {"overall_score": "n/a"}, "markdown": _REPORT})["brief"])
        self.assertIsNone(self._run(brief={"scores": None})["brief"])

    def test_the_chinese_brief_uses_chinese_labels_around_the_reports_own_words(self):
        shown = self._run(language="Simplified Chinese",
                          brief={"scores": _SCORES, "markdown": _REPORT_WITHOUT_LIMITS, "sources": _SOURCES,
                                 "progress": _PROGRESS})["brief_view"]
        self.assertEqual(shown["title"], "决策简报")
        self.assertEqual(shown["verdict"], "早期 · 50.0 / 100")
        self.assertTrue(shown["lines"][0].startswith("最强维度：专利地位 3 / 5；最弱维度：制造就绪度 3.5 / 10。"))
        self.assertEqual(shown["changers"][0][1], "更多高可信度来源：证据可信度目前 2 / 5。")
        # The report's own summary follows its full-width colon without a space.
        self.assertEqual(shown["lines"][1], "报告自己的摘要：The technology shows promise for higher energy density, "
                                            "yet barriers remain unresolved.")
        self.assertEqual(shown["note"], "取自本次评估自己的评分卡、报告和检查结果，不产生额外费用；每一行都能在下方打开。")
        english = self._run(brief={"scores": _SCORES, "markdown": _REPORT_WITHOUT_LIMITS, "sources": _SOURCES,
                                   "progress": _PROGRESS})["brief_view"]
        self.assertEqual(english["note"], "Drawn from this assessment's own scorecard, report and checks, "
                                          "at no extra cost. Every line can be opened below.")
        # Under "what would change this verdict": the figures may not measure
        # the same thing, which is as much as the run established.
        market = next(text for reason, text in shown["changers"] if reason == "market")
        self.assertEqual(market, "同一口径的市场规模数据：现有数字口径可能不一，无法直接比较。")
        self.assertEqual(next(text for reason, text in english["changers"] if reason == "market"),
                         "Market figures that measure the same thing: the ones collected may not, "
                         "so they cannot be compared directly.")

    def test_every_translated_limitations_heading_gives_the_report_s_own_gaps(self):
        """#1076: the brief's "what would change it" quoted the Evidence
        Limitations section only in English and Chinese; in every other
        language of HEADING_TRANSLATIONS it showed the automated checks' lines
        instead of the report's own gaps, and read no summary."""
        from academic_agent.report_display import HEADING_TRANSLATIONS

        finding = "The incumbent device is already sold in three markets."
        gap = "No market data was found for the region."
        for language, headings in HEADING_TRANSLATIONS.items():
            title, summary, *_, limits, references = headings
            brief = self._brief(markdown=(
                f"{title} x\n\n{summary}\n\n{finding}\n\n{limits}\n\n- {gap} More.\n\n{references}\n"))["brief"]
            self.assertEqual(brief["summary"], finding, language)
            self.assertIn({"key": "brief_change_report", "text": gap}, brief["changers"], language)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TrlWordingTests(unittest.TestCase):
    """One way of writing a TRL wherever it is shown. The public sample
    perovskite-silicon-tandem (2026-11-21) said "TRL 7.3" on its card, "TRL 7
    (system prototype in operational environment)" over its brief and
    "Technology readiness 7.3 / 9" beside it. A TRL is a whole level by
    definition; the scorer's 7.3 is a score. Both are said, the same way
    everywhere, and the decimal is explained once, under "Why". No score is
    changed."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    _TANDEM = {**_SCORES, "trl_score": 7.3, "trl_label": "TRL 7 (system prototype in operational environment)",
               "mrl_score": 6.5, "patent_strength": 2.5, "market_accessibility": 3.0, "evidence_confidence": 2.5,
               "trl_rationale": "Certified cells exceed 33% on 1 cm² [A3]."}

    def test_the_card_the_brief_and_the_scorecard_say_it_alike(self):
        brief = self._run(brief={"scores": self._TANDEM, "markdown": _REPORT})
        self.assertEqual(brief["brief"]["trl"], "TRL 7 (score 7.3 / 9)")
        self.assertEqual(brief["brief_view"]["readiness"], "TRL 7 (score 7.3 / 9) · Manufacturing readiness 6.5 / 10")
        self.assertTrue(brief["brief_view"]["lines"][0].startswith(
            "Strongest dimension: Technology readiness TRL 7 (score 7.3 / 9). Weakest, tied: Patent position and "
            "Evidence confidence, each 2.5 / 5."), brief["brief_view"]["lines"][0])
        card = self._run(sample_facts=[{"overall_score": 69.3, "trl_score": 7.3}])["sample_facts"][0]
        self.assertEqual(card["trl"], "TRL 7 (score 7.3 / 9)")
        shown = self._run(scores=self._TANDEM)
        self.assertEqual(shown["dims"][0], ["Technology readiness · TRL 7", "7.3 / 9"])
        self.assertEqual(shown["why"][0]["summary"], "Why TRL 7 (score 7.3 / 9)")
        line = self._run(score_line=self._TANDEM)["score_line"]
        self.assertEqual(line, "Overall 50.0 / 100 · Early · TRL 7 (score 7.3 / 9)")

    def test_why_says_where_the_decimal_comes_from_and_only_where_there_is_one(self):
        why = self._run(scores=self._TANDEM)["why"][0]
        self.assertEqual(why["level"], "A TRL is a whole level. The scoring agent rates readiness from 10 to 90, "
                                       "divided by 10, so a score can fall between two levels: 7.3 / 9 here. "
                                       "The level shown is the nearest whole one, TRL 7 (system prototype in "
                                       "operational environment).")
        self.assertEqual(why["rationale"], "Certified cells exceed 33% on 1 cm² [A3].")
        whole = self._run(scores={**self._TANDEM, "trl_score": 9, "trl_label": "TRL 9 (actual system proven in "
                                                                               "operational environment)"})["why"][0]
        self.assertIsNone(whole["level"])
        chinese = self._run(scores=self._TANDEM, language="Simplified Chinese")
        self.assertEqual(chinese["why"][0]["summary"], "为什么是 TRL 7（评分 7.3 / 9）")
        self.assertEqual(chinese["why"][0]["level"], "TRL 按定义是整数级。评分智能体按 10 到 90 打分、再除以 10，"
                                                     "所以分数可以落在两级之间，这里是 7.3 / 9；显示的级别取最接近的整数："
                                                     "TRL 7（系统原型在实际运行环境中完成演示）。")
        self.assertEqual(chinese["dims"][0], ["技术就绪度 · TRL 7", "7.3 / 9"])

    def test_the_level_is_the_scorecards_own_or_the_scorers_rounding(self):
        """The level comes from the scorecard's label where it has one; a list
        entry carries only the score, and its level is evidence._trl_label's
        rounding, to the even level on a tie (6.5 is TRL 6, 7.5 is TRL 8), so
        the card and the brief of one sample never name two levels."""
        facts = self._run(sample_facts=[{"trl_score": s} for s in (6.5, 7.5, 1.0, 8.94, 1.04)])["sample_facts"]
        self.assertEqual([f["trl"] for f in facts], ["TRL 6 (score 6.5 / 9)", "TRL 8 (score 7.5 / 9)",
                                                     "TRL 1 (score 1 / 9)", "TRL 9 (score 8.94 / 9)",
                                                     "TRL 1 (score 1.04 / 9)"])
        # The label wins where it is readable; a label of another shape is not read.
        labelled = self._run(brief={"scores": {**self._TANDEM, "trl_score": 6.5,
                                               "trl_label": "TRL 7 (system prototype in operational environment)"},
                                    "markdown": _REPORT})["brief"]
        self.assertEqual(labelled["trl"], "TRL 7 (score 6.5 / 9)")
        odd = self._run(brief={"scores": {**self._TANDEM, "trl_label": "about seven"}, "markdown": _REPORT})["brief"]
        self.assertEqual(odd["trl"], "TRL 7 (score 7.3 / 9)")
        # No readable score: the label alone, as before; neither: nothing.
        bare = self._run(brief={"scores": {**self._TANDEM, "trl_score": "7.3"}, "markdown": _REPORT})["brief"]
        self.assertEqual(bare["trl"], "TRL 7 (system prototype in operational environment)")
        none = self._run(brief={"scores": {**self._TANDEM, "trl_score": None, "trl_label": None},
                                "markdown": _REPORT})["brief"]
        self.assertIsNone(none["trl"])
        missing = self._run(score_line={**self._TANDEM, "trl_score": 0})["score_line"]
        self.assertEqual(missing, "Overall 50.0 / 100 · Early · Technology readiness —")


class SaidAccuratelyTests(unittest.TestCase):
    """Places where the run page said more, or less, than it knew. Display
    only: no score, check or saved file changes with any of them."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    def _brief(self, **overrides):
        brief = {"scores": _SCORES, "markdown": _REPORT, "sources": _SOURCES, "progress": _PROGRESS, **overrides}
        return self._run(brief=brief)

    def test_the_evidence_card_says_which_dimension_its_source_is_for(self):
        """The card was headed "Strongest evidence". What it shows is the
        best-rated source that the strongest DIMENSION cites; on a run whose
        strongest dimension was the market, that was a vendor's marketing
        blog rated medium, under a label a reader takes to mean the most
        reliable evidence in the report. The pick is unchanged (measured on
        212 saved runs: a wider rule would change 117 of 211 picks, 59 of
        them only swapping a patent for a paper, and would name a source
        that has nothing to do with the dimension shown beside it). The
        label now says what the source is."""
        view = self._brief()["brief_view"]
        self.assertEqual(view["labels"]["evidence"], "Main source for the strongest dimension (Patent position)")
        self.assertIn("All-solid-state battery system · high · 2023", view["cards"]["evidence"])
        self.assertEqual(view["labels"]["risk"], "Biggest risk")
        zh = self._run(language="Simplified Chinese", brief={"scores": _SCORES, "markdown": _REPORT,
                                                            "sources": _SOURCES, "progress": _PROGRESS})["brief_view"]
        self.assertEqual(zh["labels"]["evidence"], "最强维度（专利地位）的主要依据")
        # Where the strongest dimension cites nothing, the label still names it and the card says so.
        uncited = self._brief(scores={**_SCORES, "patent_source_ids": []})["brief_view"]
        self.assertEqual(uncited["labels"]["evidence"], "Main source for the strongest dimension (Patent position)")
        self.assertIn("cites no source", uncited["cards"]["evidence"])
        for view_ in (view, zh, uncited):
            self.assertNotRegex(view_["labels"]["evidence"], r"(?i)strongest evidence|最强的一条证据")

    def test_tied_dimensions_are_said_to_be_tied_and_the_source_says_which_it_is_for(self):
        """Seen on production, 2026-11-30 (tests/test_owner_look_findings.py,
        finding 4): patent position, market access and evidence confidence
        were all 3 / 5 and the brief said "Strongest dimension: Patent
        position 3 / 5", then showed a patent aggregator's snippet as its
        main source. The pick was the first of the tied in scorecard order,
        and nothing said so. The line names every tied dimension now, and
        the card's label says the rule by which its one dimension was taken.
        No score, and no pick, changes."""
        tied = {**_SCORES, "trl_score": 5.0, "trl_label": "TRL 5", "mrl_score": 4.0, "patent_strength": 3.0,
                "market_accessibility": 3.0, "evidence_confidence": 3.0}
        english = self._brief(scores=tied)
        chinese = self._run(language="Simplified Chinese", brief={"scores": tied, "markdown": _REPORT,
                                                                 "sources": _SOURCES, "progress": _PROGRESS})
        self.assertEqual(english["brief"]["strongest"], ["patent_strength", 3.0], "The same pick as before")
        self.assertEqual(english["brief_view"]["lines"][0],
                         "Strongest dimensions, tied: Patent position, Market accessibility and Evidence confidence, "
                         "each 3 / 5. Weakest: Manufacturing readiness 4 / 10.")
        self.assertEqual(chinese["brief_view"]["lines"][0],
                         "并列最强维度：专利地位、市场可及性、证据置信度，均为 3 / 5；最弱维度：制造就绪度 4 / 10。")
        self.assertEqual(english["brief_view"]["labels"]["evidence"],
                         "Main source for Patent position, the first on the scorecard of the tied strongest dimensions")
        self.assertEqual(chinese["brief_view"]["labels"]["evidence"], "专利地位的主要依据（并列最强维度中，评分卡上排在最前的一项）")
        # Tied at one share but drawn on different scales: each keeps its own figure.
        scales = self._brief(scores={**tied, "mrl_score": 6.0, "market_accessibility": 2.0, "evidence_confidence": 2.0,
                                     "trl_score": 4.0})["brief_view"]["lines"][0]
        self.assertEqual(scales, "Strongest dimensions, tied: Manufacturing readiness 6 / 10 and Patent position 3 / 5. "
                                 "Weakest, tied: Market accessibility and Evidence confidence, each 2 / 5.")
        # Every dimension at one share: no strongest and no weakest to name.
        level = self._brief(scores={**tied, "trl_score": 5.4, "trl_label": "TRL 5", "mrl_score": 6.0})["brief_view"]
        self.assertEqual(level["lines"][0], "All 5 dimensions stand at the same share of their scales.")
        self.assertEqual(level["labels"]["evidence"],
                         "Main source for Technology readiness, the first on the scorecard of the tied strongest dimensions")
        # One strongest: as it was.
        self.assertEqual(self._brief()["brief_view"]["lines"][0],
                         "Strongest dimension: Patent position 3 / 5. Weakest: Manufacturing readiness 3.5 / 10.")

    def test_a_saved_sources_rating_is_said_in_the_interfaces_language(self):
        """Finding 3 (tests/test_owner_look_findings.py): the Sources tab of
        a Chinese page rated its sources "High" and "Medium", the saved
        value with its first letter raised by the style sheet. A rating the
        page knows is now said in the interface's language, as the citation
        card already did; anything else is shown as it was saved."""
        rows = {"academic_sources": [{"source_id": "A1", "title": "One", "credibility_tier": "high"},
                                     {"source_id": "A2", "title": "Two", "credibility_tier": "medium"},
                                     {"source_id": "A3", "title": "Three", "credibility_tier": "low"},
                                     {"source_id": "A4", "title": "Four", "credibility_tier": "unrated"}],
                "patent_sources": [], "market_sources": []}
        chinese = self._run(language="Simplified Chinese", sources=rows)["tiers"]
        self.assertEqual(chinese, [[["高", "high"]], [["中", "medium"]], [["低", "low"]], [["unrated", None]]])
        english = self._run(sources=rows)["tiers"]
        self.assertEqual(english, [[["high", "high"]], [["medium", "medium"]], [["low", "low"]], [["unrated", None]]])

    def _lead(self, sentence):
        report = f"# T\n\n## Executive Summary\n\n{sentence} A second sentence follows.\n\n## 1. Technology\n\nBody.\n"
        return self._brief(markdown=report)

    def test_a_long_summary_sentence_is_cut_at_a_clause_and_can_be_read_whole(self):
        """The brief quotes one sentence of the report's summary and used to
        cut it at 240 characters wherever that fell, with an ellipsis: a
        sentence that never said what it was about to. It is now cut at the
        last clause boundary that fits, and one press shows the sentence
        whole. A sentence that fits is shown whole, as before."""
        # The brief quotes the sentence without its citation markers, as it always has.
        short = "Solid-state cells are early, with pilot lines at two makers."
        seen = self._lead(short.replace(".", " [A1]."))
        self.assertEqual((seen["brief"]["summary"], seen["brief"]["summary_whole"]), (short, None))
        self.assertIsNone(seen["brief_view"]["expand"])
        self.assertEqual(seen["brief_view"]["quote"], short)

        clause = "Sulfide solid electrolytes reach the conductivity of liquid ones in the laboratory, "
        long = (clause + "and two makers run pilot lines whose yields are not published, "
                + "but the cost per kilowatt-hour that a grid buyer would pay (in 2030 dollars, say) cannot be estimated from any "
                  "source collected for this assessment, because none of them reports a production cost at scale.")
        self.assertGreater(len(long), 240)
        seen = self._lead(long)
        cut = seen["brief"]["summary"]
        self.assertLessEqual(len(cut), 240)
        # The comma inside the brackets is within the room and is not a clause's end.
        self.assertEqual(cut, clause + "and two makers run pilot lines whose yields are not published…")
        self.assertEqual(seen["brief"]["summary_whole"], long)
        expand = seen["brief_view"]["expand"]
        self.assertEqual((expand["text"], expand["type"], expand["expanded"]), ("Show the whole sentence", "button", "false"))
        self.assertEqual(expand["after"], long, "one press shows the sentence as the report has it")
        self.assertTrue(expand["gone"])
        zh = self._run(language="Simplified Chinese", brief={"scores": _SCORES, "sources": _SOURCES, "progress": _PROGRESS,
                       "markdown": f"# T\n\n## Executive Summary\n\n{long} More.\n"})["brief_view"]["expand"]
        self.assertEqual(zh["text"], "显示完整的句子")

    def test_a_long_sentence_with_no_clause_to_cut_at_is_cut_at_a_word(self):
        words = "Production costs carry " + " ".join(["considerable"] * 40) + " uncertainty."
        seen = self._lead(words)["brief"]
        self.assertTrue(seen["summary"].endswith("considerable…"), seen["summary"])
        self.assertLessEqual(len(seen["summary"]), 240)
        self.assertEqual(seen["summary_whole"], words)
        # A clause that ends too early is not a place to cut: the reader would be left with a stub.
        early = "In short, " + " ".join(["production"] * 40) + " costs are unknown."
        stub = self._lead(early)["brief"]["summary"]
        self.assertGreater(len(stub), 200, stub)
        self.assertTrue(stub.endswith("production…"))
        # Chinese clauses end at their own marks, and the cut keeps none of them.
        zh = "硫化物固态电解质在实验室中达到了液态电解质的电导率，" * 12 + "但成本无法估算。"
        cut = self._lead(zh)["brief"]["summary"]
        self.assertLessEqual(len(cut), 240)
        self.assertTrue(cut.endswith("电导率…"), cut[-20:])

    def test_citations_in_the_risks_and_opportunities_open_like_the_briefs(self):
        """The scorecard listed its risks and opportunities as plain text, so
        "(M1, M2, M5)" was a string of letters there and a button in the
        brief above it. They are the same citations and now open the same
        card."""
        scores = {**_SCORES, "key_risks": ["Reimbursement differs by country (M1, M2, M5).", "No named makers [P2]; yields unknown.",
                                             "A risk with nothing cited."],
                  "key_opportunities": ["Non-invasive sensing [A1][A2]."]}
        notes = self._run(scores=scores)["notes"]
        self.assertEqual([block["title"] for block in notes], ["Risks", "Opportunities"])
        risks = notes[0]["items"]
        self.assertEqual([item["cites"] for item in risks], [["M1 M2 M5"], ["P2"], []])
        self.assertEqual(risks[0]["text"], "Reimbursement differs by country [M1, M2, M5].")
        self.assertEqual(risks[1]["text"], "No named makers [P2]; yields unknown.")
        self.assertEqual(risks[2]["text"], "A risk with nothing cited.")
        self.assertEqual(notes[1]["items"][0]["cites"], ["A1", "A2"])
        # Not everything in brackets is a citation.
        plain = self._run(scores={**_SCORES, "key_risks": ["Costs (2024 estimate) and scale (GW) are unknown (see M-series)."]})["notes"]
        self.assertEqual(plain[0]["items"][0], {"text": "Costs (2024 estimate) and scale (GW) are unknown (see M-series).", "cites": []})


class ChecksTabTests(unittest.TestCase):
    """Three checks each had a tab of their own at the top of a run: "Citation
    check", "Report vs score", "Report audit", beside the scorecard, the
    report and the sources. Each opened on a paragraph written from inside
    the pipeline. They are one tab now: every check says what it found in one
    line, the line the panel above the tabs already computes, and the items
    behind it are one fold away. A check that could not run says so in that
    line; it is never left out and never reads as a pass."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    # A production run of 2026-11-09: no figure could be checked, the report agrees with its score, the audit found nothing in scope.
    _PROGRESS = {"consistency": {"blockers": 0, "warnings": 0},
                 "claim_grounding": {"status": "completed", "checked": 0, "ungrounded": 0, "unverifiable": 10},
                 "report_audit": {"status": "not_applicable", "findings": 0},
                 "source_counts": {"academic": 8, "patent": 8, "market": 8}}
    _ALL = ["grounding", "consistency", "report-audit"]

    def _checks(self, language=None, **overrides):
        payload = {"checks_tab": {"artifacts": self._ALL, "progress": self._PROGRESS, **overrides}}
        if language:
            payload["language"] = language
        return self._run(**payload)["checks_tab"]

    def test_each_check_says_what_it_found_in_one_line_with_its_details_folded(self):
        seen = self._checks()
        self.assertEqual(seen["classes"], "checks")
        self.assertIn("not a pass", seen["lede"])
        before = seen["before"]
        self.assertEqual([c["id"] for c in before], self._ALL)
        self.assertEqual([c["title"] for c in before], ["Citation check", "Report vs score", "Report audit"])
        self.assertEqual([c["tone"] for c in before], ["muted", "ok", "muted"])
        self.assertEqual(before[0]["verdict"], "No numerical claim could be checked automatically against its cited source")
        self.assertEqual(before[1]["verdict"], "The recommendation matches the score")
        self.assertEqual(before[2]["verdict"], "Nothing in the report fell within this check's narrow scope")
        for check in before:
            self.assertEqual((check["fold"], check["open"], check["body"]), ("Details", False, []),
                             "folded, and nothing is read until it is opened")
        # Opened: the check's own detail, read once however often the fold is opened.
        self.assertEqual(seen["asked"], self._ALL)
        for check in seen["after"]:
            self.assertEqual(check["body"], [["rendered", json.dumps({"from": check["id"]}, separators=(",", ":"))]])

    def test_only_the_checks_a_run_has_are_listed_and_in_chinese_too(self):
        zh = self._checks(language="Simplified Chinese", artifacts=["consistency", "report-audit"])
        self.assertEqual([c["title"] for c in zh["before"]], ["报告与评分", "报告审计"])
        self.assertEqual(zh["before"][0]["fold"], "详情")
        self.assertIn("不算通过", zh["lede"])
        self.assertNotRegex(zh["before"][1]["verdict"], "电解质")

    # The run of issue #878: six rows in the summary above the tabs, three of them with details in this tab.
    _SIX = {**_PROGRESS, "quality_review": {"status": "passed"}, "authority_coverage": {"status": "not_applicable"},
            "component_coverage": {"status": "complete"}}

    def test_the_tab_names_the_summary_checks_it_has_no_details_for(self):
        seen = self._checks(progress=self._SIX)
        self.assertEqual(len(seen["summary_labels"]), 6)
        self.assertEqual(seen["summary_only"], "In the summary above, with no details here: "
                         "Independent quality review, Source coverage and Combined-system evidence coverage.")
        zh = self._checks(language="Simplified Chinese", progress=self._SIX)
        self.assertEqual(zh["summary_only"], "以下检查只在上方摘要中，这里没有详情：独立质量审查、来源覆盖、复合系统证据覆盖。")
        # A summary with no check beyond the tab's adds no line.
        only = {key: self._PROGRESS[key] for key in ("consistency", "claim_grounding", "report_audit")}
        self.assertIsNone(self._checks(progress=only)["summary_only"])

    def test_each_check_has_the_same_name_in_the_tab_and_the_summary(self):
        for language in (None, "Simplified Chinese"):
            seen = self._checks(language=language, progress=self._SIX)
            for check in seen["before"]:
                self.assertEqual(check["title"], seen["summary_labels"][check["id"]], (language, check["id"]))

    def test_a_check_with_no_summary_on_record_is_not_a_pass(self):
        """An old run has the detail file and no summary of it. The line says
        that, in the muted tone, and the details are still there to open."""
        seen = self._checks(progress={})
        by_id = {check["id"]: check for check in seen["before"]}
        for check in seen["before"]:
            self.assertEqual(check["tone"], "muted")
        for name in ("grounding", "report-audit"):
            self.assertEqual(by_id[name]["verdict"], "No one-line result was recorded for this check. Open the details.")
        # The report-against-score check always has a line: with no summary it says it did not run.
        self.assertIn("Not run", by_id["consistency"]["verdict"])
        self.assertEqual(seen["asked"], self._ALL)

    def test_a_check_that_found_something_says_so_in_its_line(self):
        progress = {**self._PROGRESS, "consistency": {"blockers": 1, "warnings": 0},
                    "claim_grounding": {"status": "completed", "checked": 7, "ungrounded": 2, "unverifiable": 0}}
        before = self._checks(progress=progress)["before"]
        self.assertEqual([c["tone"] for c in before], ["warn", "risk", "muted"])
        self.assertIn("2 of 7 checked numerical claims", before[0]["verdict"])

    def test_details_that_cannot_be_read_say_so_and_can_be_asked_for_again(self):
        seen = self._checks(refuse="consistency")
        by_id = {c["id"]: c for c in seen["after"]}
        self.assertEqual(by_id["consistency"]["body"],
                         [["empty-note", "This part could not be read just now. Try again."]])
        self.assertEqual(by_id["grounding"]["body"][0][0], "rendered")
        # Opened twice after the refusal, so asked twice: a failed read is not remembered as an answer.
        self.assertEqual(seen["asked"].count("consistency"), 2)
        self.assertEqual(seen["asked"].count("grounding"), 1)


class ScoreSummaryTests(unittest.TestCase):
    """The landing shows what a finished assessment looks like. It was a
    picture of a scorecard; it is now the scorecard of one sample, drawn by
    the function that draws a run's: the verdict and the five bars, without
    the reasons, the market note and the risks, which belong to someone
    reading that report and are one click away on its sample page."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    # The glucose-monitoring sample's scores, with what the full card adds.
    _SCORES = {"overall_score": 74.0, "trl_score": 9, "mrl_score": 9, "patent_strength": 3,
               "market_accessibility": 3.5, "evidence_confidence": 4,
               "trl_rationale": "Cleared devices are on the market [A1].", "trl_source_ids": ["A1"],
               "mrl_rationale": "Produced at volume [M2].",
               "market_uncertainty": "high (91× spread: 0.058–5.3 bn USD)",
               "key_risks": ["Reimbursement differs by country."], "key_opportunities": ["Non-invasive sensing."]}

    def test_the_summary_is_the_verdict_and_the_five_bars_of_the_full_card(self):
        seen = self._run(summary=self._SCORES)
        summary, full = seen["summary"], seen["full"]
        self.assertEqual(summary["classes"], "scorecard scorecard--summary")
        self.assertEqual(full["classes"], "scorecard")
        # The same verdict in the same colour as the card a run shows, and as a sample's card says.
        for part in ("tone", "value", "denom", "band"):
            self.assertEqual(summary[part], full[part], part)
        self.assertEqual((summary["value"], summary["denom"], summary["band"], summary["tone"]),
                         ("74.0", "/ 100", "Strong", "success"))
        self.assertEqual([row[:3] for row in summary["rows"]], [
            ["Technology readiness · TRL 9", "9 / 9", "100%"], ["Manufacturing readiness", "9 / 10", "90%"],
            ["Patent position", "3 / 5", "60%"], ["Market accessibility", "3.5 / 5", "70%"],
            ["Evidence confidence", "4 / 5", "80%"]])
        self.assertEqual([row[:3] for row in summary["rows"]], [row[:3] for row in full["rows"]])
        # What it leaves out: the reasons, their citations, the market note, the risks.
        self.assertEqual((summary["folds"], summary["cites"], summary["notes"]), (0, 0, 0))
        self.assertTrue(all(row[3] == 3 for row in summary["rows"]), "a row is its label, bar and figure")
        self.assertGreaterEqual(full["folds"], 3)
        self.assertGreaterEqual(full["notes"], 1)

    def test_the_summary_is_said_in_the_readers_language_and_grade(self):
        zh = self._run(summary={**self._SCORES, "overall_score": 48.6}, language="Simplified Chinese")["summary"]
        self.assertEqual((zh["value"], zh["band"], zh["tone"]), ("48.6", "早期", "warning"))
        self.assertEqual(zh["rows"][0][0], "技术就绪度 · TRL 9")

    def test_a_dimension_that_cannot_be_read_is_a_dash_and_nothing_more(self):
        summary = self._run(summary={**self._SCORES, "mrl_score": 0, "patent_strength": "3"})["summary"]
        self.assertEqual([row[1:] for row in summary["rows"][1:3]], [["—", "0%", 3], ["—", "0%", 3]])
        self.assertEqual(summary["rows"][0][1], "9 / 9")

    def test_without_a_readable_verdict_there_is_no_summary(self):
        """The landing then says one line of its own; a card reading
        "detail unavailable" is for someone who has a run to ask about."""
        for scores in (None, [], "74", {}, {"overall_score": None}, {"overall_score": "74"}, {"overall_score": 101},
                       {"overall_score": -1}, {"overall_score": True}, {"trl_score": 9}):
            with self.subTest(scores=scores):
                self.assertIsNone(self._run(summary=scores)["summary"])
        self.assertIsNotNone(self._run(summary={"overall_score": 0})["summary"], "a score of zero is a score")


class ReviewerNotesTests(unittest.TestCase):
    """A delivered report ends with the reviewer's notes: what the automatic
    proofreading changed and what it could not. They are a record, written
    for whoever audits the run: "Rule 6", "Not applied (exact target absent):
    Correction 9: Removed trailing space before the period". The page showed
    them as the report's last section, at full size. Of 1,783 saved reports
    (2026-11-13), 602 of the saved reports and drafts carry the section. 310
    say "No corrections required."; in 138 every entry opens "Applied:" or
    "Not applied", as the code that writes them has done since August (973
    and 78 entries); 154 are older, written by the model, and their entries
    include "No citation mismatches found", which is not a change. None mixes
    the two. On the web the section is folded under one line: a count of
    what was and was not applied where every entry says which, and a count
    of notes where they do not. Unfolded, every word is as saved. The saved
    file is not touched."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    _BODY = "## Executive Summary\n\nShort [A1].\n\n## References\n\n[A1] A paper. Published: 2024-01-01.\n"

    def _html(self, notes, language=None, heading="## Reviewer Notes", after=""):
        extra = {"language": language} if language else {}
        return self._run(render=f"{self._BODY}\n{heading}\n\n{notes}\n{after}", **extra)["html"]

    def _summary(self, notes, language=None):
        html = self._html(notes, language)
        found = re.search(r'<h2>Reviewer Notes</h2>\n<details class="reviewer-notes"><summary>([^<]*)</summary>', html)
        self.assertIsNotNone(found, html[-400:])
        return found[1]

    def test_the_notes_are_folded_under_a_count_of_what_was_and_was_not_applied(self):
        notes = ("- Applied: Changed \"will enable\" to \"could enable\" in Section 1 [A1].\n"
                 "- Applied: Removed an empty citation bracket.\n"
                 "- Not applied (exact target absent): Correction 9: Removed trailing space before the period.")
        html = self._html(notes)
        self.assertEqual(self._summary(notes), "Automatic proofreading: 2 corrections applied, 1 not applied.")
        fold = html[html.index('<details class="reviewer-notes">'):]
        self.assertTrue(fold.rstrip().endswith("</details>"), "the fold runs to the end of the report")
        self.assertNotIn(" open", fold[:40], "folded until the reader opens it")
        # Unfolded, every entry is there as saved, its citation still a chip.
        for words in ("Applied: Changed &quot;will enable&quot; to &quot;could enable&quot; in Section 1",
                      "Applied: Removed an empty citation bracket.",
                      "Not applied (exact target absent): Correction 9: Removed trailing space before the period."):
            self.assertIn(words, fold)
        self.assertEqual(fold.count("<li>"), 3)
        self.assertIn('class="cite"', fold)
        # The heading stays outside, so the contents list still links the section.
        self.assertEqual(html.count("<h2>"), 3)
        self.assertLess(html.index("<h2>Reviewer Notes</h2>"), html.index("<details"))
        # Everything before the notes is rendered as it would be without them.
        self.assertTrue(html.startswith(self._run(render=self._BODY)["html"].rstrip()))

    def test_the_count_is_said_in_the_readers_words_in_both_languages(self):
        applied, skipped = "- Applied: One.", "- Not applied (exact target absent): Two."
        cases = (
            (applied, "Automatic proofreading: 1 correction applied.", "自动校对：采纳了 1 处修改。"),
            ("\n".join([applied] * 12), "Automatic proofreading: 12 corrections applied.", "自动校对：采纳了 12 处修改。"),
            (skipped, "Automatic proofreading: 1 not applied.", "自动校对：1 处未采纳。"),
            ("\n".join([applied, skipped, skipped]), "Automatic proofreading: 1 correction applied, 2 not applied.",
             "自动校对：采纳了 1 处修改，2 处未采纳。"),
            ("No corrections required.", "Automatic proofreading: no corrections were needed.", "自动校对：没有需要修改的地方。"),
            ("All corrections were applied silently in the report text above.", "Automatic proofreading notes.", "自动校对说明。"),
        )
        for notes, english, chinese in cases:
            with self.subTest(notes=notes[:30]):
                self.assertEqual(self._summary(notes), english)
                self.assertEqual(self._summary(notes, "Simplified Chinese"), chinese)

    def test_older_notes_that_do_not_say_what_was_applied_are_counted_as_notes(self):
        """Reports from July 2026 number their notes and name the rule, and
        some entries report that nothing was wrong. Calling each one a
        correction that was applied would say more than the notes do."""
        notes = ("All corrections were applied silently in the report text above. The following changes were made:\n\n"
                 "1. **Rule 2 – Unsupported numerical claim:** Added the citation on the same line.\n"
                 "2. **Rule 3 – Overconfident language:** Changed \"projected to reach\" to \"could reach\".\n"
                 "   - A nested remark that is part of entry two.\n"
                 "* No citation mismatches (Rule 1) were found.")
        self.assertEqual(self._summary(notes), "Automatic proofreading: 3 notes.")
        self.assertEqual(self._summary(notes, "Simplified Chinese"), "自动校对：3 条记录。")
        self.assertEqual(self._summary("1) Section 2: removed a duplicate citation."), "Automatic proofreading: 1 note.")
        html = self._html(notes)
        for words in ("Rule 2 – Unsupported numerical claim:", "Rule 3 – Overconfident language:", "(Rule 1) were found."):
            self.assertIn(words, html[html.index("<details"):])
        # One entry that does not say which, among entries that do: still notes.
        mixed = "- Applied: One.\n- Not applied (exact target absent): Two.\n- Checked the tables."
        self.assertEqual(self._summary(mixed), "Automatic proofreading: 3 notes.")
        # The words are read as written: bold, or a different case, is the same statement.
        self.assertEqual(self._summary("- **Applied:** One.\n* **Not applied** (absent): Two."),
                         "Automatic proofreading: 1 correction applied, 1 not applied.")
        self.assertEqual(self._summary("- applied: One.\n- NOT APPLIED (absent): Two.\n- APPLIED : Three."),
                         "Automatic proofreading: 2 corrections applied, 1 not applied.")
        # "Applied" has to be the entry's own opening word, followed by its colon.
        self.assertEqual(self._summary("- Applied research was renamed.\n- Applied: One."), "Automatic proofreading: 2 notes.")
        # Something other than the one sentence the pipeline writes is not "nothing needed".
        self.assertEqual(self._summary("No corrections required.\n\nSee the plan."), "Automatic proofreading notes.")

    def test_printing_unfolds_the_notes_and_folds_them_again(self):
        """A folded section prints as its summary alone, and paper has nothing
        to click. The notes are unfolded for the print and folded again after
        it; one the reader had opened stays open."""
        seen = self._run(print=True)["print"]
        self.assertEqual(seen["heard"], {"beforeprint": 1, "afterprint": 1})
        self.assertEqual(seen["printing"], [True, True])
        self.assertEqual(seen["printing_twice"], [True, True])
        self.assertEqual(seen["after"], [True, False])
        self.assertEqual(seen["marks"], [0, 0], "nothing is left on the page afterwards")
        self.assertEqual(seen["after_twice"], [True, False])

    def test_only_the_section_itself_is_folded(self):
        plain = self._run(render=self._BODY)["html"]
        self.assertNotIn("<details", plain, "a report without the section has no fold")
        for heading in ("### Reviewer Notes", "## Reviewer Notes on scope", "## Notes", "Reviewer Notes"):
            with self.subTest(heading=heading):
                self.assertNotIn("<details", self._html("- Applied: One.", heading=heading))
        # A section after the notes, which no saved report has, would stay outside the fold.
        html = self._html("- Applied: One.", after="\n## Appendix\n\nMore.\n")
        self.assertLess(html.index("</details>"), html.index("<h2>Appendix</h2>"))
        self.assertIn("<p>More.</p>", html[html.index("</details>"):])
        # A sub-heading inside the notes is part of them, not the end of the fold.
        inside = self._html("- Applied: One.\n\n### Not applied\n\n- Not applied (exact target absent): Two.")
        self.assertTrue(inside.rstrip().endswith("</details>"))
        self.assertLess(inside.index("<details"), inside.index("<h3>Not applied</h3>"))
        self.assertIn("1 correction applied, 1 not applied", inside)
        # Two such sections: the last one is the reviewer's, as the pipeline reads it.
        twice = self._html("- Applied: One.", after="\n## Reviewer Notes\n\n- Applied: Two.\n- Applied: Three.\n")
        self.assertEqual(twice.count("<details"), 1)
        self.assertIn("2 corrections applied", twice)

    def test_what_a_note_says_is_escaped_like_the_rest_of_the_report(self):
        html = self._html("- Applied: Removed <script>alert(1)</script> and <img src=x onerror=alert(1)>.")
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertEqual(self._summary("- Applied: <b>x</b>"), "Automatic proofreading: 1 correction applied.")


class CheckWordingTests(unittest.TestCase):
    """The checks write their reasons into the artifacts as English sentences.
    The page says them again in the reader's language from their parts, and
    shows anything it does not recognise exactly as written."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, **payload):
        return ResultReadabilityTests._run(self, **payload)

    def _checks(self, language=None, **checks):
        payload = {"checks": checks}
        if language:
            payload["language"] = language
        return self._run(**payload)["checks"]

    _EXCEEDS = ("The conclusions say 'ready for market' while the overall score is 42.5, "
                "below the 70 this phrasing implies.")

    def _consistency(self, detail=_EXCEEDS, kind="recommendation_exceeds_score"):
        return {"checked": True, "blockers": 1, "warnings": 0,
                "findings": [{"severity": "blocker", "kind": kind, "detail": detail,
                              "excerpt": "The technology is ready for market."}]}

    def test_the_consistency_finding_is_said_in_chinese_from_its_parts(self):
        shown = self._checks("Simplified Chinese", consistency=self._consistency())["consistency"]
        self.assertEqual(shown, ["报告结论中出现“ready for market”，而总分为 42.5，低于这种措辞所隐含的 70 分。"])

    def test_the_consistency_finding_is_unchanged_in_english(self):
        shown = self._checks(consistency=self._consistency())["consistency"]
        self.assertEqual(shown, [self._EXCEEDS])

    def test_a_phrase_with_an_apostrophe_is_read_from_its_double_quotes(self):
        detail = ("The conclusions say \"it's ready\" while the overall score is 42, "
                  "below the 70 this phrasing implies.")
        shown = self._checks("Simplified Chinese", consistency=self._consistency(detail))["consistency"]
        self.assertEqual(shown, ["报告结论中出现“it's ready”，而总分为 42，低于这种措辞所隐含的 70 分。"])

    def test_a_finding_the_page_does_not_recognise_stays_as_written(self):
        other = "The report promises a timeline the scorecard does not support."
        shown = self._checks("Simplified Chinese",
                             consistency=self._consistency(other, kind="timeline_exceeds_score"))["consistency"]
        self.assertEqual(shown, [other])
        # The right kind with a differently worded sentence is not guessed at either.
        shown = self._checks("Simplified Chinese", consistency=self._consistency(other))["consistency"]
        self.assertEqual(shown, [other])

    _REASONS = [
        "cites no source present in the registry",
        "every cited source carries only a search snippet, which is a fragment — "
        "a figure missing from it is not evidence the source lacks it",
        "unrecognised numeric or unit notation prevents numeric comparison",
        "unrecognised numeric or unit notation prevents numeric comparison: 3.05 μA·cm",
        "the cited source gives this figure only as a limit or an estimate (“up to”, “over”, “about”): 400 wh/kg",
        "every cited source carries only a search snippet",  # a truncated historical note
    ]

    def _grounding(self):
        return {"checked": 0, "ungrounded": 0, "unverifiable": len(self._REASONS),
                "findings": [{"finding_id": f"MF{i}", "status": "unverifiable", "claim": "x",
                              "unverifiable_reason": reason} for i, reason in enumerate(self._REASONS, 1)]}

    def test_each_grounding_reason_is_said_in_chinese_and_the_unknown_one_is_not(self):
        shown = self._checks("Simplified Chinese", grounding=self._grounding())["grounding"]
        self.assertEqual(shown, [
            "引用的来源不在来源登记表中",
            "所引来源都只有搜索摘要片段；片段里没有某个数字，不能说明来源本身没有",
            "数字或单位写法无法识别，无法做数值比对",
            "数字或单位写法无法识别，无法做数值比对：3.05 μA·cm",
            "引用的来源只把这个数字作为上限、下限或约数给出：400 wh/kg",
            "every cited source carries only a search snippet",
        ])

    def test_grounding_reasons_are_unchanged_in_english(self):
        self.assertEqual(self._checks(grounding=self._grounding())["grounding"], self._REASONS)

    def test_grounding_lede_explains_search_excerpts_in_both_languages(self):
        en = self._checks(grounding=self._grounding())["grounding_lede"][0]
        zh = self._checks("Simplified Chinese", grounding=self._grounding())["grounding_lede"][0]
        self.assertIn(
            "For a source saved only as a search excerpt, a figure found in it counts; "
            "one not found there is left open.",
            en,
        )
        self.assertIn(
            "如果来源只保存了搜索摘录，在摘录里找到的数字算作核对过；没有找到的不下结论。",
            zh,
        )

    _NOTES = [
        "score=2 (min=4) — removed 'Solid electrolytes: a review'",
        "query source limit reached (12); later results not read",
        "duplicate patent family (same invention as US1234): Battery cell B",
        "deferred (market-report cap): 'Market report 2026'",
        "deferred (site share: yahoo.com already holds 2): 'A third release'",
        "deferred (issuer share: 2 listed sources have its issuer): 'A third release by one company'",
        "duplicate story (same address as the copy at finance.yahoo.com): 'A release'",
        "duplicate story (same headline); the copy at www.prnewswire.com replaces the one at "
        "finance.yahoo.com: 'A release: with a colon'",
        "duplicate story (mirror as the copy at www.congress.gov): 'A report'",
        "encyclopedia entry is not market evidence: 'Topic - Wikipedia'",
        "evidence summary too thin (31 chars): 'Short'",
        "patent title not relevant to topic (score 0.1): 'Chair'",
        "no Crossref metadata matched title 'Some paper' (3 candidates)",
        "Crossref publication date is in the future",
        "OpenAlex work has no title",
        "S2 paper has no DOI: 'S2 paper'",
        "PubMed record has no DOI or PMID: 'PubMed paper'",
        "Lens patent has no lens_id: 'Lens patent'",
        "arXiv abstract too thin (9 chars): 'arXiv thin'",
        "abstract too thin (40 chars): 'Thin'",
        "S2 publication date in future: 2031",
        "duplicates academic title: A review of anodes",
        "duplicate academic title: A review of anodes",
        "official source title is structurally unusable (too short) and its URL has no supported identifier",
        "something the search layer has never said: 'kept: as is'",
    ]

    def _retrieval(self, domain="patent"):
        return {"accepted_sources": 1, "required_sources": 3, "input_topic": "anodes", "search_topic": "anodes",
                "aliases": [], "audit": [{"domain": domain, "query": "anode patents", "result_count": 20,
                                          "accepted_source_ids": ["P1"], "rejected_reasons": self._NOTES}]}

    def test_rejection_notes_are_said_in_chinese_with_the_source_left_as_written(self):
        shown = self._checks("Simplified Chinese", retrieval=self._retrieval())["retrieval"]
        self.assertEqual(shown["reasons"], [
            "相关度 2（最低要求 4）——已移除“Solid electrolytes: a review”",
            "单条查询的来源数已达上限（12），后续结果未读取",
            "同一专利族（与 US1234 是同一项发明）：Battery cell B",
            "暂缓（市场报告已达上限）：'Market report 2026'",
            "暂缓（yahoo.com 已占 2 条市场来源）：'A third release'",
            "暂缓（同一发布方已占 2 条市场来源）：'A third release by one company'",
            "同一篇稿件（同一文章地址，已收录 finance.yahoo.com 上的那一份）：'A release'",
            "同一篇稿件（同一标题）；改用 www.prnewswire.com 上的那一份，替换 finance.yahoo.com 上的："
            "'A release: with a colon'",
            "同一篇稿件（整篇转载，已收录 www.congress.gov 上的那一份）：'A report'",
            "百科条目不作为市场证据：'Topic - Wikipedia'",
            "证据摘要过短（31 个字符）：'Short'",
            "专利标题与课题不相关（相关度 0.1）：'Chair'",
            "Crossref 中没有与该标题匹配的元数据 'Some paper' (3 candidates)",
            "Crossref 的发表日期在未来",
            "OpenAlex 记录没有标题",
            "Semantic Scholar 记录缺少 DOI：'S2 paper'",
            "PubMed 记录缺少 DOI 或 PMID：'PubMed paper'",
            "Lens 记录缺少 Lens ID：'Lens patent'",
            "arXiv 摘要过短（9 个字符）：'arXiv thin'",
            "摘要过短（40 个字符）：'Thin'",
            "Semantic Scholar 的发表日期在未来：2031",
            "与已有学术来源的标题重复：A review of anodes",
            "与已有学术来源的标题重复：A review of anodes",
            "官方来源的标题结构不可用（too short），且网址没有受支持的标识符",
            "something the search layer has never said: 'kept: as is'",
        ])
        self.assertEqual(shown["summaries"][0], "专利 · 20 个候选 · 1 个通过")

    def test_rejection_notes_are_unchanged_in_english(self):
        shown = self._checks(retrieval=self._retrieval())["retrieval"]
        self.assertEqual(shown["reasons"], self._NOTES)
        self.assertEqual(shown["summaries"][0], "Patents · 20 candidates · 1 accepted")

    def test_an_unknown_domain_key_is_shown_as_the_key(self):
        shown = self._checks("Simplified Chinese", retrieval=self._retrieval(domain="regulatory"))["retrieval"]
        self.assertTrue(shown["summaries"][0].startswith("regulatory · "))

    def test_domain_names_in_the_check_panel_follow_the_source_lists(self):
        progress = {"source_counts": {"academic": 4, "patent": 0, "market": 3}, "failed_domains": ["patent"],
                    "claim_grounding": {"status": "partial", "checked": 3, "ungrounded": 0, "unverifiable": 1,
                                        "unavailable_domains": ["market", "other"]}}
        rows = self._checks("Simplified Chinese", progress=progress)["rows"]
        self.assertIn("未包含专利", rows["sources"])
        self.assertIn("市场、other", rows["grounding"])
        rows = self._checks(progress=progress)["rows"]
        self.assertIn("without Patents", rows["sources"])
        self.assertIn("Market, other", rows["grounding"])

    def test_missing_authority_categories_follow_the_check_panel_language(self):
        progress = {"authority_coverage": {"status": "incomplete",
                                           "missing_categories": ["regulatory", "clinical_registry"]}}
        rows = self._checks("Simplified Chinese", progress=progress)["rows"]
        self.assertEqual(rows["authority"], "缺少已接受的监管机构、临床试验注册来源；这不代表相关记录不存在")
        rows = self._checks(progress=progress)["rows"]
        self.assertEqual(rows["authority"],
                         "No accepted regulator, clinical-trial registry source; this does not prove that no record exists")


_ASKED = {"state": "completed", "decision_gate": {"mode": "decision_support", "go_no_go_allowed": True}}
_QUESTION = {"decision_owner": "Technology transfer office", "decision_type": "License the technology"}
_STATEMENT = ("In sum, the actor-specific conclusion is DEFER because module-scale validation, reliability "
              "evidence, and patent/legal clarity remain insufficient [A2][P1].")


def _reply(**conclusion):
    stated = {"status": "stated", "verdict": "defer", "statement": _STATEMENT, "section": "Executive Summary",
              "follows": ["Licensing should be revisited once outdoor module data exist [A3]."],
              "needle": "In sum, the actor-specific conclusion is DEFER because module-scale validation",
              "bare": False, "statements": []}
    stated.update(conclusion)
    return {"run_id": "r", "asked": True, "question": _QUESTION, "conclusion": stated}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class DecisionConclusionTests(unittest.TestCase):
    """The card under the scope line: who asked what, and the report's own
    answer. On 2026-11-18 a report concluded DEFER in its executive summary and
    the page that promised a GO / NO-GO showed a score and no conclusion."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _card(self, reply, language=None, progress=_ASKED, report_language=None):
        payload = {"verdict": {"reply": reply, "progress": progress, "report_language": report_language}}
        if language:
            payload["language"] = language
        return ResultReadabilityTests._run(self, **payload)["verdict"]

    def test_the_card_says_who_asked_what_and_quotes_the_reports_answer(self):
        card = self._card(_reply())["card"]
        self.assertEqual((card["state"], card["verdict"], card["tone"]), ("stated", "defer", "warning"))
        self.assertEqual(card["title"], "Decision conclusion")
        self.assertEqual(card["asked"], "Decision owner: Technology transfer office · Decision to make: License the technology")
        self.assertEqual(card["headline"], "DEFER")
        # The statement and the sentence beside it, as written, citations as buttons.
        self.assertEqual(card["says"], "The report says: In sum, the actor-specific conclusion is DEFER because module-scale "
                         "validation, reliability evidence, and patent/legal clarity remain insufficient [A2][P1]. "
                         "Licensing should be revisited once outdoor module data exist [A3].")
        self.assertEqual(card["cites"], ["A2", "P1", "A3"])
        self.assertEqual(card["where"], "Stated in the report's section “Executive Summary”. Show it in the report")
        self.assertEqual(card["note"], "Read from the report's own text. The scores are not changed by it.")
        self.assertIsNone(card["more"])

    def test_a_quick_pick_is_shown_in_the_report_s_language(self):
        """#1029: a reader of the Chinese page pressed the quick picks and
        asked for an English report; the card quoted the Chinese labels."""
        picks = {**_reply(), "question": {"decision_owner": "技术转移办公室", "decision_type": "是否许可这项技术"}}
        shown = self._card(picks, report_language="English")
        self.assertEqual([item["value"] for item in shown["view"]["asked"]],
                         ["Technology transfer office", "License the technology"])
        self.assertEqual(shown["card"]["asked"],
                         "Decision owner: Technology transfer office · Decision to make: License the technology")
        typed = {**_reply(), "question": {"decision_owner": "技术转移办公室（专利组）", "decision_type": "是否投资"}}
        kept = self._card(typed, report_language="English")["view"]["asked"]
        self.assertEqual([item["value"] for item in kept], ["技术转移办公室（专利组）", "Invest or pass"])
        investor = {**_reply(), "question": {"decision_owner": "Investor", "decision_type": "Start a pilot"}}
        chinese = self._card(investor, report_language="Simplified Chinese")["view"]["asked"]
        self.assertEqual([item["value"] for item in chinese], ["投资人", "是否启动试点"])
        # With no report language, the reader's words.
        self.assertEqual([item["value"] for item in self._card(picks)["view"]["asked"]],
                         ["技术转移办公室", "是否许可这项技术"])
        # #1074: a report in neither English nor Chinese gets the English label;
        # Traditional Chinese and an unknown language keep the Chinese label.
        founder = {**_reply(), "question": {"decision_owner": "创业者"}}
        self.assertEqual([item["value"] for item in self._card(founder, report_language="Korean")["view"]["asked"]],
                         ["Startup founder"])
        self.assertEqual(
            [item["value"] for item in self._card(founder, report_language="Traditional Chinese")["view"]["asked"]],
            ["创业者"],
        )
        self.assertEqual([item["value"] for item in self._card(founder)["view"]["asked"]], ["创业者"])
        # #1129: a report in neither English nor Chinese gets the page's label.
        japanese = {**_reply(), "question": {"decision_owner": "创业者", "decision_type": "Invest or pass"}}
        self.assertEqual(
            [item["value"] for item in self._card(japanese, language="Simplified Chinese",
                                                  report_language="Japanese")["view"]["asked"]],
            ["创业者", "是否投资"],
        )
        self.assertEqual(
            [item["value"] for item in self._card(japanese, language="English",
                                                  report_language="Japanese")["view"]["asked"]],
            ["Startup founder", "Invest or pass"],
        )

    def test_the_link_opens_the_passage_in_the_report_and_is_absent_without_a_report_tab(self):
        card = self._card(_reply())["card"]
        self.assertEqual(card["buttons"], [["verdict-card__open", "Show it in the report", "button"]])
        self.assertEqual(card["opened"], [["In sum, the actor-specific conclusion is DEFER because module-scale validation",
                                           "Executive Summary"]])
        self.assertEqual(card["without_a_report_tab"], 0)

    def test_each_of_the_four_conclusions_has_its_name_and_only_no_go_is_an_alarm(self):
        seen = {code: self._card(_reply(verdict=code))["card"] for code in ("go", "conditional_go", "defer", "no_go")}
        self.assertEqual({code: card["headline"] for code, card in seen.items()},
                         {"go": "GO", "conditional_go": "Conditional GO", "defer": "DEFER", "no_go": "NO-GO"})
        self.assertEqual({code: card["tone"] for code, card in seen.items()},
                         {"go": "success", "conditional_go": "warning", "defer": "warning", "no_go": "danger"})

    def test_a_report_with_no_stated_conclusion_gets_a_card_that_says_so(self):
        """Not an empty space and not a guess: the reader is told the report did not say."""
        card = self._card(_reply(status="not_stated", verdict=None, statement=None, section=None, follows=[], needle=None))["card"]
        self.assertEqual((card["state"], card["tone"], card["verdict"]), ("not_stated", "muted", None))
        self.assertEqual(card["headline"], "No clear conclusion was found in the report")
        self.assertIn("found none it could read", card["detail"])
        self.assertIsNone(card["says"])
        self.assertEqual(card["asked"], "Decision owner: Technology transfer office · Decision to make: License the technology")
        self.assertEqual(card["buttons"], [["verdict-card__open", "Open the report", "button"]])
        self.assertEqual(card["opened"], [[None, None]])

    def test_conclusions_that_disagree_are_each_quoted_and_none_is_the_headline(self):
        statements = [
            {"verdict": "defer", "statement": _STATEMENT, "section": "Executive Summary", "follows": [], "needle": "In sum"},
            {"verdict": "conditional_go", "statement": "Decision: GO, subject to a durability test [A3].",
             "section": "5. Recommendations", "follows": [], "needle": "Decision: GO, subject to a durability test"},
        ]
        shown = self._card(_reply(status="conflicting", verdict=None, statement=None, section=None, needle=None,
                                  statements=statements))
        card = shown["card"]
        self.assertEqual((card["state"], card["tone"], card["verdict"]), ("conflicting", "danger", None))
        self.assertEqual(card["headline"], "The report states conclusions that disagree")
        self.assertEqual([code for code, _ in card["statements"]], ["defer", "conditional_go"])
        self.assertTrue(card["statements"][1][1].startswith("Conditional GO, in “5. Recommendations”: Decision: GO, subject to"))
        self.assertEqual(len(card["opened"]), 2)
        self.assertEqual(shown["line"], {"text": "The report states conclusions that disagree: DEFER / Conditional GO", "tone": "danger"})

    def test_a_conclusion_above_the_first_heading_has_no_empty_quotation_marks(self):
        """It stands in no section, and the card named its place as in “”."""
        statements = [
            {"verdict": "go", "statement": "I think the conclusion is GO for a pilot.", "section": "",
             "follows": [], "needle": "I think the conclusion is GO"},
            {"verdict": "defer", "statement": "Conclusion: DEFER.", "section": "5. Recommendations",
             "follows": [], "needle": "Conclusion: DEFER"},
        ]
        reply = _reply(status="conflicting", verdict=None, statement=None, section=None, needle=None, statements=statements)
        for language, go, defer in (
            ("English", "GO: I think the conclusion", "DEFER, in “5. Recommendations”: Conclusion: DEFER."),
            ("Simplified Chinese", "GO：I think the conclusion", "暂缓，出自“5. Recommendations”： Conclusion: DEFER."),
        ):
            with self.subTest(language=language):
                shown = [text for _, text in self._card(reply, language)["card"]["statements"]]
                self.assertTrue(shown[0].startswith(go), shown[0])
                self.assertNotIn("“”", shown[0])
                self.assertTrue(shown[1].startswith(defer), shown[1])

    def test_a_read_that_failed_is_said_to_have_failed_not_shown_as_no_conclusion(self):
        card = self._card("unread")["card"]
        self.assertEqual((card["state"], card["headline"]), ("unread", "The report's conclusion could not be read"))
        self.assertIn("nothing is claimed here either way", card["detail"])
        # A status this page does not know is not turned into a verdict either.
        self.assertEqual(self._card(_reply(status="approved"))["card"]["state"], "unread")
        self.assertEqual(self._card(_reply(verdict="maybe"))["card"]["state"], "unread")

    def test_a_failed_read_offers_to_read_the_conclusion_again(self):
        retry = self._card("unread")["card"]["retry"]
        self.assertEqual((retry["className"], retry["text"], retry["type"]),
                         ("btn btn--secondary verdict-card__retry", "Try again", "button"))
        # Beside the way to the report, which stays.
        self.assertEqual(retry["where"], "Try again Open the report")
        # One click asks for one read, and the button waits for its reply.
        self.assertEqual((retry["reads"], retry["disabled"]), (1, True))
        self.assertEqual(self._card("unread", "Simplified Chinese")["card"]["retry"]["text"], "重试")
        # Only a card that could not be read offers it: a report that states
        # no conclusion, or one that does, has nothing to read again.
        self.assertIsNone(self._card(_reply(status="not_stated", verdict=None, statement=None))["card"]["retry"])
        self.assertIsNone(self._card(_reply())["card"]["retry"])

    def test_a_run_that_was_not_asked_has_no_card(self):
        for reply in ({"run_id": "r", "asked": False, "question": None, "conclusion": None}, None, "text", []):
            with self.subTest(reply=reply):
                self.assertIsNone(self._card(reply)["view"])
        asked = lambda **over: self._card(_reply(), progress={**_ASKED, **over})["asked_for"]  # noqa: E731
        self.assertTrue(asked())
        self.assertFalse(asked(state="failed"))
        self.assertFalse(asked(decision_gate={"mode": "orientation", "go_no_go_allowed": False}))
        self.assertFalse(asked(decision_gate={"mode": "decision_support", "go_no_go_allowed": False}))
        self.assertFalse(asked(decision_gate=None))

    def test_a_long_passage_shows_the_statement_and_offers_what_follows(self):
        follows = ["Licensing should be revisited once outdoor module data of at least one year exist [A3]. " * 5]
        card = self._card(_reply(follows=follows))["card"]
        self.assertTrue(card["says"].endswith("remain insufficient [A2][P1]. Show what follows it"))
        self.assertEqual(card["more"]["text"], "Show what follows it")
        self.assertEqual(card["more"]["expanded"], "false")
        self.assertIn("at least one year exist", card["more"]["after"])
        self.assertTrue(card["more"]["gone"])

    def test_the_card_reads_in_chinese_around_the_reports_own_words(self):
        question = {"decision_owner": "技术转移办公室", "decision_type": "是否许可这项技术"}
        card = self._card({**_reply(), "question": question}, "Simplified Chinese")["card"]
        self.assertEqual(card["title"], "决策结论")
        self.assertEqual(card["asked"], "决策负责人：技术转移办公室 · 待作决策：是否许可这项技术")
        self.assertEqual(card["headline"], "暂缓")
        # The full-width colon carries its own spacing: no space follows it.
        self.assertTrue(card["says"].startswith("报告原文：In sum, the actor-specific conclusion is DEFER"))
        self.assertEqual(card["where"], "出自报告“Executive Summary”一节。 在报告中查看")
        none = self._card(_reply(status="not_stated", verdict=None, statement=None), "Simplified Chinese")["card"]
        self.assertEqual(none["headline"], "没有在报告中找到明确结论")
        # Chinese sentences follow one another without a space.
        chinese = self._card(_reply(statement="决策结论为暂缓许可 [A2]。", follows=["待取得户外数据后重新评估 [A3]。", "第三句。"]),
                             "Simplified Chinese")["card"]
        self.assertEqual(chinese["says"], "报告原文：决策结论为暂缓许可 [A2]。待取得户外数据后重新评估 [A3]。第三句。")

    def test_a_conclusion_line_with_no_stop_is_not_run_into_its_reasons(self):
        """Production run 20261120T131247Z-55c7… wrote "**Conclusion:** **DEFER**"
        alone and its reasons in the next paragraph. Joined with a space the
        card would read "Conclusion: DEFER Evidence conditions…", and a full
        stop put in would be the page's, not the report's: a line break, as
        decision_verdict.joined makes for the PDF."""
        follows = ["Evidence conditions behind the conclusion: module-scale stability data are missing [A2].",
                   "No freedom-to-operate opinion has been obtained [P1]."]
        card = self._card(_reply(statement="Conclusion: DEFER", follows=follows, bare=True))["card"]
        self.assertEqual(card["says"], "The report says: Conclusion: DEFER\nEvidence conditions behind the conclusion: "
                         "module-scale stability data are missing [A2]. No freedom-to-operate opinion has been obtained [P1].")
        # A line that ends with its stop, or with a citation after it, is joined by a space as before.
        for statement in ("Conclusion: DEFER.", "Conclusion: DEFER. [A2]", "Conclusion: DEFER [A2]."):
            with self.subTest(statement=statement):
                shown = self._card(_reply(statement=statement, follows=["Next sentence."], bare=True))["card"]
                self.assertEqual(shown["says"], f"The report says: {statement} Next sentence.")
        # A citation with no stop before it is no stop.
        cited = self._card(_reply(statement="Conclusion: DEFER [A2]", follows=["Next sentence."], bare=True))["card"]
        self.assertEqual(cited["says"], "The report says: Conclusion: DEFER [A2]\nNext sentence.")
        # The break is drawn: the card's text keeps line breaks (and only the server's text is in it).
        css = (Path(__file__).resolve().parents[1] / "web" / "static" / "css" / "result.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.verdict-card__text\s*\{\s*white-space:\s*pre-line;\s*\}")

    def test_a_bare_conclusion_line_shows_its_first_reason_even_when_the_passage_is_long(self):
        """The production report of 20261120T131247Z-55c7… (read 2026-11-21):
        "Conclusion: DEFER" alone, then two sentences of reasons, 497
        characters in all, over the card's 480. The card showed the statement
        and a button, which for a line that says only the verdict is the
        headline twice and the reasons behind a press."""
        first = ("Evidence conditions behind the conclusion: The validated evidence supports promising high-energy "
                 "pouch-cell demonstrations and pre-industrial prototype activity [A1, A2], and market signals show "
                 "early aerospace testing and emerging eVTOL certification pathways [M3, M6].")
        second = ("However, solid-state lithium-metal aviation batteries remain pre-commercial or early pilot stage, "
                  "and the evidence does not show certified deployment, procurement contracts, or recurring revenue "
                  "[M5, M3, M6].")
        card = self._card(_reply(statement="Conclusion: DEFER", follows=[first, second], bare=True))["card"]
        self.assertEqual(card["says"], f"The report says: Conclusion: DEFER\n{first} Show what follows it")
        self.assertEqual(card["more"]["text"], "Show what follows it")
        self.assertTrue(card["more"]["after"].endswith("recurring revenue [M5, M3, M6]."))
        # A statement that says more than the verdict still shows itself alone when the passage is long.
        long = self._card(_reply(follows=[first, second]))["card"]
        self.assertEqual(long["says"], f"The report says: {_STATEMENT} Show what follows it")
        # And a first reason too long for the card is not forced in.
        huge = self._card(_reply(statement="Conclusion: DEFER", follows=[first * 3], bare=True))["card"]
        self.assertEqual(huge["says"], "The report says: Conclusion: DEFER Show what follows it")

    def test_a_passage_ending_with_a_colon_is_followed_by_the_list_it_introduces(self):
        """The public sample perovskite-silicon-tandem (2026-11-21): the card
        quoted "…based on four evidence conditions [A1][A3][M6][P1–P8]:" and
        stopped there. The four conditions come with it, numbered as the
        report numbers them, citations as buttons."""
        follows = ["This report recommends DEFER on the decision, based on four evidence conditions [A1][A3]:"]
        items = ["The asset's certified performance is not in the validated evidence [A1].",
                 "Field durability, yield and cost data are absent [M6].",
                 "The patent evidence is snippet-level [P1, P2].", "The market estimates diverge widely [M3]."]
        reply = _reply(statement="Decision applicability and conclusion: DEFER.", follows=follows, bare=True,
                       items=items, ordered=True, listed=4)
        card = self._card(reply)["card"]
        self.assertEqual(card["says"], "The report says: Decision applicability and conclusion: DEFER. " + follows[0])
        self.assertEqual(card["list"]["tag"], "OL")
        self.assertEqual(card["list"]["items"], items)
        self.assertEqual(card["list"]["cites"], ["A1", "M6", "P1 P2", "M3"])
        self.assertIsNone(card["listed"])
        bullets = self._card(_reply(follows=follows, items=items[:2], ordered=False, listed=2))["card"]
        self.assertEqual(bullets["list"]["tag"], "UL")
        # A count the card has no entries for is pointed to.
        many = self._card(_reply(follows=follows, items=[], ordered=True, listed=6))["card"]
        self.assertIsNone(many["list"])
        self.assertEqual(many["listed"], "(The report lists 6 points here: see them in the report.)")
        nothing = self._card(_reply(follows=follows, items=[], listed=0), "Simplified Chinese")["card"]
        self.assertEqual(nothing["listed"], "（报告在这里接着写了下去，在报告中查看）")
        chinese = self._card(_reply(follows=follows, items=[], listed=6), "Simplified Chinese")["card"]
        self.assertEqual(chinese["listed"], "（报告在这里列出了 6 项，在报告中查看）")
        # A passage that does not lead into anything has neither.
        plain = self._card(_reply())["card"]
        self.assertEqual((plain["list"], plain["listed"]), (None, None))
        # A malformed reply is no list: only strings, and never a part of a list.
        odd = self._card(_reply(follows=follows, items=["One.", 7, None], listed="4"))["card"]
        self.assertEqual(odd["list"]["items"], ["One."])
        self.assertIsNone(odd["listed"])
        # More entries than the server counts are still all of them (#871).
        uncounted = self._card(_reply(follows=follows, items=[f"Entry {n}." for n in range(5)], listed=None))["card"]
        self.assertEqual(uncounted["all"]["items"], [f"Entry {n}." for n in range(5)])
        self.assertIsNone(uncounted["listed"])
        # Where the passage is too long to show at once, the list waits for it.
        long = self._card(_reply(follows=["Licensing should wait for outdoor data [A3]. " * 12 + "Conditions:"],
                                 items=items, ordered=True, listed=4))["card"]
        self.assertIsNone(long["list"])
        self.assertEqual(long["more"]["list"], items)

    def test_every_entry_of_a_long_list_is_on_the_card_four_before_one_press(self):
        """Production, 2026-12-08 (#871): a Chinese DEFER ended its conclusion
        with a colon over five conditions, and the card said only that the
        report lists 5 points. All five are on it now: four at once, the
        fifth behind "Show all 5", and the card says how many it shows."""
        follows = ["This report recommends DEFER, on these conditions [A1]:"]
        items = [f"Condition {n} [A{n}]." for n in range(1, 6)]
        card = self._card(_reply(follows=follows, items=items, ordered=True, listed=5))["card"]
        self.assertEqual(card["list"]["tag"], "OL")
        self.assertEqual(card["list"]["items"], items[:4])
        self.assertEqual(card["shown"], "(Showing 4 of the 5 points the report lists here.) Show all 5")
        self.assertIsNone(card["listed"])
        self.assertEqual((card["all"]["text"], card["all"]["type"], card["all"]["expanded"]),
                         ("Show all 5", "button", "false"))
        self.assertEqual(card["all"]["items"], items)
        self.assertEqual((card["all"]["expanded_after"], card["all"]["shown_hidden"]), ("true", True))
        chinese = self._card(_reply(follows=["本报告给出 DEFER（暂缓）结论，其证据条件为："], items=items, listed=5),
                             "Simplified Chinese")["card"]
        self.assertEqual(chinese["shown"], "（这里显示了报告所列 5 项中的 4 项）显示全部 5 项")
        # Four or fewer: no press.
        four = self._card(_reply(follows=follows, items=items[:4], listed=4))["card"]
        self.assertEqual((four["list"]["items"], four["shown"], four["all"]), (items[:4], None, None))
        # Where the passage itself waits for a press, the list comes with it, still four at first.
        long = self._card(_reply(follows=["Licensing should wait for outdoor data [A3]. " * 12 + "Conditions:"],
                                 items=items, listed=5))["card"]
        self.assertEqual(long["more"]["list"], items[:4])

    def test_a_nested_list_shows_its_top_level_entries_and_says_more_is_nested(self):
        follows = ["This report recommends DEFER, on these conditions [A1]:"]
        card = self._card(_reply(follows=follows, items=["Academic evidence:", "Patents [P1]."], listed=2,
                                 nested=True))["card"]
        self.assertEqual(card["list"]["items"], ["Academic evidence:", "Patents [P1]."])
        self.assertEqual(card["listed"], "(The report has more under these 2 points: see them in the report.)")
        chinese = self._card(_reply(follows=follows, items=["学术证据：", "专利 [P1]。"], listed=2, nested=True),
                             "Simplified Chinese")["card"]
        self.assertEqual(chinese["listed"], "（报告在这 2 项下还写了更多内容，在报告中查看）")
        # `nested` with no entries is nothing to say.
        self.assertIsNone(self._card(_reply(nested=True))["card"]["listed"])

    def test_the_comparison_row_quotes_the_entries_a_passage_ending_with_a_colon_introduces(self):
        """Compare, 2026-12-11 (#871, was #952): the row quoted a DEFER up to
        its colon and none of the conditions under it."""
        line = lambda language=None, **over: self._card(_reply(**over), language)["line"]  # noqa: E731
        statement = "在决策背景所述\"是否投资\"的决策上，本报告给出 DEFER，其证据条件为："
        chinese = line("Simplified Chinese", statement=statement, follows=[],
                       items=["完成中试验证；", "取得客户意向书。"], listed=2)
        self.assertEqual(chinese["text"], f"暂缓：“{statement}完成中试验证；取得客户意向书。”")
        english = line(statement="The conclusion is DEFER, on these conditions:", follows=[],
                       items=["Complete pilot validation.", "Secure a letter of intent."], listed=2)
        self.assertEqual(english["text"], "DEFER: “The conclusion is DEFER, on these conditions: "
                                          "Complete pilot validation. Secure a letter of intent.”")
        # Five conditions: all five.
        five = line(statement="The conclusion is DEFER, on these conditions:", follows=[],
                    items=[f"C{n}." for n in range(1, 6)], listed=5)
        self.assertEqual(five["text"], "DEFER: “The conclusion is DEFER, on these conditions: C1. C2. C3. C4. C5.”")
        # A bare line whose reason ends with the colon: the reason, then the entries.
        bare = line(statement="Conclusion: DEFER.", bare=True, follows=["It rests on these conditions [A1]:"],
                    items=["One.", "Two."], listed=2)
        self.assertEqual(bare["text"], "DEFER: “It rests on these conditions [A1]: One. Two.”")
        # Nested: the entries, then the card's sentence for it.
        nested = line(statement="The conclusion is DEFER, on these conditions:", follows=[],
                      items=["Academic:", "Patents."], listed=2, nested=True)
        self.assertEqual(nested["text"], "DEFER: “The conclusion is DEFER, on these conditions: Academic: Patents.” "
                                         "(The report has more under these 2 points: see them in the report.)")
        # A count and no entries: the card's sentence for it.
        counted = line(statement="The conclusion is DEFER, on these conditions:", follows=[], items=[], listed=5)
        self.assertEqual(counted["text"], "DEFER: “The conclusion is DEFER, on these conditions:” "
                                          "(The report lists 5 points here: see them in the report.)")
        zh_counted = line("Simplified Chinese", statement=statement, follows=[], items=[], listed=5)
        self.assertEqual(zh_counted["text"], f"暂缓：“{statement}”（报告在这里列出了 5 项，在报告中查看）")
        # A statement that does not end with a colon, and a bare one, read as before.
        self.assertEqual(line(items=["One."], listed=1)["text"], f"DEFER: “{_STATEMENT}”")
        self.assertEqual(line(statement="Conclusion: DEFER.", bare=True, follows=["Wait for data [A2]."])["text"],
                         "DEFER: “Wait for data [A2].”")
        # Entries under a later sentence are not the statement's: the row quotes the statement alone.
        self.assertEqual(line(statement="Decision: DEFER until module data exist:", follows=["Conditions:"],
                              items=["One."], listed=1)["text"],
                         "DEFER: “Decision: DEFER until module data exist:”")

    def test_singular_and_plural_verdict_notes_on_card_and_comparison_row(self):
        """#1563: listed and nested counts of 1 use the singular in English, 2
        keeps the plural, and Chinese stays unchanged for both."""
        en_stmt = "The conclusion is DEFER, on these conditions:"
        zh_stmt = "本报告给出 DEFER，其证据条件为："
        listed_cases = (
            ("English", en_stmt, 1, "(The report lists 1 point here: see it in the report.)",
             f"DEFER: “{en_stmt}” (The report lists 1 point here: see it in the report.)"),
            ("English", en_stmt, 2, "(The report lists 2 points here: see them in the report.)",
             f"DEFER: “{en_stmt}” (The report lists 2 points here: see them in the report.)"),
            ("Simplified Chinese", zh_stmt, 1, "（报告在这里列出了 1 项，在报告中查看）",
             f"暂缓：“{zh_stmt}”（报告在这里列出了 1 项，在报告中查看）"),
            ("Simplified Chinese", zh_stmt, 2, "（报告在这里列出了 2 项，在报告中查看）",
             f"暂缓：“{zh_stmt}”（报告在这里列出了 2 项，在报告中查看）"),
        )
        for language, statement, count, note, row_text in listed_cases:
            with self.subTest(kind="listed", language=language, count=count):
                rendered = self._card(_reply(statement=statement, follows=[], items=[], listed=count), language)
                self.assertEqual(rendered["card"]["listed"], note)
                self.assertEqual(rendered["line"]["text"], row_text)

        nested_cases = (
            ("English", en_stmt, ["Academic:"], "(The report has more under this point: see it in the report.)",
             f"DEFER: “{en_stmt} Academic:” (The report has more under this point: see it in the report.)"),
            ("English", en_stmt, ["Academic:", "Patents."], "(The report has more under these 2 points: see them in the report.)",
             f"DEFER: “{en_stmt} Academic: Patents.” (The report has more under these 2 points: see them in the report.)"),
            ("Simplified Chinese", zh_stmt, ["学术证据："], "（报告在这 1 项下还写了更多内容，在报告中查看）",
             f"暂缓：“{zh_stmt}学术证据：”（报告在这 1 项下还写了更多内容，在报告中查看）"),
            ("Simplified Chinese", zh_stmt, ["学术证据：", "专利。"], "（报告在这 2 项下还写了更多内容，在报告中查看）",
             f"暂缓：“{zh_stmt}学术证据：专利。”（报告在这 2 项下还写了更多内容，在报告中查看）"),
        )
        for language, statement, items, note, row_text in nested_cases:
            with self.subTest(kind="nested", language=language, count=len(items)):
                rendered = self._card(
                    _reply(statement=statement, follows=[], items=items, listed=len(items), nested=True), language)
                self.assertEqual(rendered["card"]["listed"], note)
                self.assertEqual(rendered["line"]["text"], row_text)

    def test_the_comparison_row_gives_the_conclusion_and_its_first_reason_not_the_conclusion_twice(self):
        """The comparison of 2026-11-20 showed `DEFER: "Conclusion: DEFER."` for a
        run whose card had its reasons: the row quoted the statement only."""
        line = lambda **over: self._card(_reply(**over))["line"]  # noqa: E731
        bare = line(statement="Conclusion: DEFER.", bare=True,
                    follows=["The office should defer a full licence until module data exist [A2].", "A second sentence."])
        self.assertEqual(bare, {"text": "DEFER: “The office should defer a full licence until module data exist [A2].”",
                                "tone": "warning"})
        # Nothing after it: the conclusion alone, not quoted again.
        self.assertEqual(line(statement="Conclusion: DEFER.", bare=True, follows=[]), {"text": "DEFER", "tone": "warning"})
        # A statement that says more than the verdict is its own first reason.
        self.assertEqual(line(), {"text": f"DEFER: “{_STATEMENT}”", "tone": "warning"})
        self.assertEqual(line(statement="Decision: DEFER until module data exist [A2].", bare=False, follows=["Next."]),
                         {"text": "DEFER: “Decision: DEFER until module data exist [A2].”", "tone": "warning"})
        # In Chinese the verdict and its quote are joined by the interface's full-width colon.
        chinese = self._card(_reply(statement="决策结论为暂缓许可 [A2]。", follows=[]), "Simplified Chinese")["line"]
        self.assertEqual(chinese, {"text": "暂缓：“决策结论为暂缓许可 [A2]。”", "tone": "warning"})

    def test_the_passage_is_found_by_its_text_then_by_its_heading(self):
        blocks = [{"tagName": "H2", "textContent": "Executive Summary"},
                  {"tagName": "P", "textContent": "Tandem cells exceed 33% [A1]."},
                  {"tagName": "P", "textContent": "Bankability is open.  In sum, the actor-specific conclusion is\nDEFER because module-scale validation, reliability A2"},
                  {"tagName": "H2", "textContent": "5. Recommendations"}]
        find = lambda needle, section: ResultReadabilityTests._run(  # noqa: E731
            self, passage={"blocks": blocks, "needle": needle, "section": section})["passage"]
        self.assertEqual(find("In sum, the actor-specific conclusion is DEFER because module-scale validation", "Executive Summary"), 2)
        # The paragraph is gone from the page: the section's heading, not another paragraph.
        self.assertEqual(find("a sentence the page does not hold", "5. Recommendations"), 3)
        self.assertEqual(find("a sentence the page does not hold", "No such section"), -1)
        # A heading that happens to contain the words is not the passage.
        self.assertEqual(find("Executive Summary", None), -1)
        self.assertEqual(find(None, None), -1)

    def test_the_passage_prefers_the_matching_nested_item_to_its_parent(self):
        blocks = [
            {"tagName": "LI", "textContent": "Gate 1 Evidence: Validate outdoors.", "descendants": [1]},
            {"tagName": "LI", "textContent": "Evidence: Validate outdoors."},
            {"tagName": "LI", "textContent": "Another item."},
        ]
        found = ResultReadabilityTests._run(self, passage={
            "blocks": blocks,
            "needle": "Evidence: Validate outdoors.",
            "section": None,
        })["passage"]
        self.assertEqual(found, 1)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class MarketFiguresUnavailableTests(unittest.TestCase):
    """Offline regression for #487: scorecard market figures when Sources fails or is malformed."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass()
        cls._work = ResultReadabilityTests._work

    @classmethod
    def tearDownClass(cls):
        ResultReadabilityTests.tearDownClass()

    @staticmethod
    def _scores():
        return {
            "overall_score": 68,
            "trl_score": 6,
            "mrl_score": 5,
            "patent_strength": 3,
            "market_accessibility": 4,
            "evidence_confidence": 3,
            "market_uncertainty": None,
        }

    def _run_scorecard(self, *, artifacts, sources_reply=None, sources_error=None, language="en"):
        progress = {
            "run_id": "run-487",
            "state": "completed",
            "artifacts": artifacts,
            "viewer_can_modify": False,
        }
        return ResultReadabilityTests._run(
            self,
            language=language,
            run_scorecard={
                "progress": progress,
                "scores": self._scores(),
                "sources_reply": sources_reply,
                "sources_error": sources_error,
            },
        )["run_scorecard"]

    def test_sources_http_503_shows_unavailable_message_in_both_languages(self):
        en = self._run_scorecard(artifacts=["scores", "sources"], sources_error="HTTP 503", language="English")
        self.assertTrue(en["caveat_present"])
        self.assertEqual(en["block"]["state"], "unavailable")
        self.assertEqual(en["block"]["lede"], "The saved market figures could not be read.")

        zh = self._run_scorecard(artifacts=["scores", "sources"], sources_error="HTTP 503", language="Simplified Chinese")
        self.assertTrue(zh["caveat_present"])
        self.assertEqual(zh["block"]["state"], "unavailable")
        self.assertEqual(zh["block"]["lede"], "无法读取已保存的市场规模数字。")

    def test_malformed_market_sources_shows_unavailable_not_empty(self):
        for bad_reply in ({}, {"market_sources": "not-a-list"}, {"market_sources": None}):
            res = self._run_scorecard(artifacts=["scores", "sources"], sources_reply=bad_reply)
            self.assertEqual(res["block"]["state"], "unavailable")
            self.assertEqual(res["block"]["lede"], "The saved market figures could not be read.")

    def test_valid_empty_and_valid_figures_preserve_existing_display(self):
        empty = self._run_scorecard(artifacts=["scores", "sources"], sources_reply={"market_sources": []})
        self.assertIsNone(empty["block"]["state"])
        self.assertEqual(empty["block"]["figures"], "0")
        self.assertEqual(empty["block"]["lede"], "The saved market sources state no market-size figure.")

        with_fig = self._run_scorecard(
            artifacts=["scores", "sources"],
            sources_reply={
                "market_sources": [{
                    "source_id": "M1",
                    "title": "Solid-State Battery Market",
                    "publisher": "Acme Research",
                    "evidence_summary": "Valued at $4.2 billion in 2026.",
                }],
            },
        )
        self.assertIsNone(with_fig["block"]["state"])
        self.assertEqual(with_fig["block"]["figures"], "1")
        self.assertEqual(with_fig["block"]["rows"], 1)
        self.assertEqual(with_fig["block"]["cites"], ["M1"])

    def test_run_without_sources_artifact_omits_market_figures_block(self):
        res = self._run_scorecard(artifacts=["scores"])
        self.assertTrue(res["caveat_present"])
        self.assertIsNone(res["block"])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TitleToggleTests(unittest.TestCase):
    """Shared title toggle used by Sources titles and the run heading."""

    @classmethod
    def setUpClass(cls):
        ResultReadabilityTests.setUpClass()
        cls._work = ResultReadabilityTests._work

    @classmethod
    def tearDownClass(cls):
        ResultReadabilityTests.tearDownClass()

    def test_resize_observer_tracks_overflow_focus_and_reset(self):
        res = ResultReadabilityTests._run(self, language="English", title_toggle={
            "resize_observer": True, "text": "x" * 100, "scroll_height": 102, "client_height": 51,
        })["title_toggle"]
        self.assertEqual(res["observed"], 1)
        self.assertTrue(res["initial"]["hidden"])
        self.assertEqual(res["initial"]["ariaControls"], "test-title")
        self.assertEqual(res["after_observe"], {
            "hidden": False, "text": "Show full title", "ariaExpanded": "false",
            "ariaControls": "test-title", "expanded": False,
        })
        self.assertEqual(res["after_expand"], {
            "hidden": False, "text": "Show less", "ariaExpanded": "true",
            "ariaControls": "test-title", "expanded": True,
        })
        self.assertFalse(res["after_widen_expanded"]["hidden"])
        self.assertTrue(res["after_widen_expanded"]["expanded"])
        self.assertFalse(res["after_collapse_focused"]["hidden"])
        self.assertFalse(res["after_collapse_focused"]["expanded"])
        self.assertTrue(res["after_blur"]["hidden"])
        self.assertFalse(res["after_refresh_clipped"]["hidden"])
        self.assertEqual(res["after_reset_zh"], {
            "hidden": False, "text": "显示完整标题", "ariaExpanded": "false",
            "ariaControls": "test-title", "expanded": False,
        })
        self.assertTrue(res["after_refresh_unclipped"]["hidden"])

    def test_without_resize_observer_falls_back_to_character_length(self):
        short = ResultReadabilityTests._run(self, language="English", title_toggle={
            "resize_observer": False, "text": "x" * 37, "scroll_height": 102, "client_height": 51,
        })["title_toggle"]
        long = ResultReadabilityTests._run(self, language="English", title_toggle={
            "resize_observer": False, "text": "x" * 300, "scroll_height": 51, "client_height": 51,
        })["title_toggle"]
        self.assertTrue(short["initial"]["hidden"])
        self.assertFalse(long["initial"]["hidden"])
        self.assertEqual(long["after_expand"]["text"], "Show less")
        self.assertEqual(long["after_reset_zh"]["text"], "显示完整标题")


if __name__ == "__main__":
    unittest.main()
