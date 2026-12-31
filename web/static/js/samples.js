/* Sample-report reader: list committed examples and render one.
 *
 * Plain fetch rather than api.js: that client attaches the stored access code
 * and BYOK credentials, and this page must not send either. The sample
 * endpoints serve committed files and need neither; the one other read,
 * /api/site, is the deployment's public facts, of which this page wants one:
 * whether it has accounts and takes new ones.
 *
 * Rendering goes through result.js's renderMarkdown, the same escaping path a
 * real report takes (and the one tests/test_web_markdown.py exercises), so a
 * sample cannot reach innerHTML by a less-checked route. */

import {
  attachCitations, citationIndex, decisionBrief, decisionVerdict, passageIn, renderDecisionBrief, renderDecisionVerdict,
  renderMarkdown, renderScorecard, sampleFacts, samplesInOrder, sampleTitle,
} from "./result.js";
import { contentsFor, findPassage, passageAt, watchHeadings } from "./contents.js";
import * as i18n from "./i18n.js";
import { applySamples, st as t } from "./samples_i18n.js";
import { sourceExport } from "./source_export.js";

const $ = (sel) => document.querySelector(sel);
const listNode = $("#sample-list");
const others = $("#sample-others");
const nameNode = $("#sample-name");
const reader = $("#sample-reader");

let samples = [];
let current = null;
// The sample whose report is on screen, null while one loads or after a failure.
let rendered = null;
// Where the report being read from the server is to come back to.
let opening = {};
// A slow response for a sample the visitor has already left must not paint
// over the one they chose next.
let generation = 0;
// Only the route that brought this document here may move keyboard focus.
// Back/Forward and language changes also re-render a fragment target, but
// their existing scroll must not become a new focus jump.
let initialRoute = true;
// Whether the sample list arrived: a list that never came leaves its failure
// note on screen, and a language switch redraws that note rather than
// reopening a sample that was never chosen.
let listFailed = false;
// From this width the contents sit beside the report and start open; below
// it they are a block above the report and start closed. samples.css uses
// the same width.
const wide = window.matchMedia?.("(min-width: 1280px)");
let contents = null;
// The run's scorecard, in a block above the report. It follows the same
// width: open where the contents beside the report make the report one press
// away, closed on a narrow screen, where it is two screens of its own between
// the reader and the report they came for.
let scorecard = null;
wide?.addEventListener?.("change", () => {
  if (contents) contents.open = wide.matches;
  if (scorecard) scorecard.open = wide.matches;
});
// What this deployment offers someone who has read a sample and wants a
// report of their own: null until the server has said, and for good when it
// could not be asked.
let accounts = null;
let nextLink = null;
// The tab's name for /samples, and again whenever no sample matches, so an
// unknown slug does not keep the last sample's name. From the strings, not
// from the served <title>, which is English whatever the reader chose.
const defaultTitle = () => i18n.pageTitle(t("samples_title"));

// The run page's result reads share a 15-second bound (#664, #801), body
// included. The reader's four reads had no deadline: one that never answered
// left the loading placeholder up for good, and a stalled scorecard or
// conclusion also held back a report that had already arrived (#812).
const SAMPLE_READ_TIMEOUT_MS = 15_000;

async function boundedSampleRead(url, consume) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), SAMPLE_READ_TIMEOUT_MS);
  try {
    return await consume(await fetch(url, { signal: controller.signal }));
  } finally {
    clearTimeout(timer);
  }
}

/* Back and Forward return to where the reader was (#698). The browser's own
 * attempt comes before the report has been read, and left a reader who came
 * back from the next sample at the top of this one, so it is switched off and
 * each history entry carries its position instead: written before the page
 * adds an entry, on every click (a contents link adds one before any timer
 * fires), when the page is hidden, and at most every 200 ms while the page
 * scrolls, because an entry left by Back can no longer be written to. Not
 * while a report loads: the page is short then, and the entry still holds
 * the position to come back to. An entry left with the list unfolded says so,
 * because its position counts from under the cards. */
if ("scrollRestoration" in history) history.scrollRestoration = "manual";
let scrollNote = 0;
function rememberScroll() {
  clearTimeout(scrollNote);
  scrollNote = 0;
  if (!rendered) return;
  const { list, ...state } = history.state ?? {};
  try { history.replaceState({ ...state, scroll: window.scrollY, ...(unfolded && !others.hidden ? { list: true } : {}) }, ""); }
  catch { /* the entry keeps the position it last had */ }
}
window.addEventListener("scroll", () => { scrollNote ||= setTimeout(rememberScroll, 200); }, { passive: true });
window.addEventListener("click", rememberScroll, { capture: true });
window.addEventListener("pagehide", rememberScroll);

const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

function slugFromLocation() {
  const match = location.pathname.match(/^\/samples\/([^/]+)$/);
  return match ? decodeURIComponent(match[1]) : null;
}

/** A note in the reader, with the way on where there is one: a list or a
 * report that failed to load offers "Try again" under the failure, so the
 * reader is not left to reload the page by hand. The button is a sibling
 * of the note, so the print sheet's rule for the note still reaches it. */
function note(key, retry) {
  delete reader.dataset.served;
  const text = el("p", "empty-note", t(key));
  if (!retry) { reader.replaceChildren(text); return; }
  const button = el("button", "samples__retry", t("samples_try_again"));
  button.type = "button";
  button.addEventListener("click", retry);
  reader.replaceChildren(text, button);
}

/** Where the cards will be, until the list arrives, as the served markup
 * has them: until 2026-11-21 the reader said "Choose a report above." while
 * nothing was above it yet. The server writes the list into the page, and a
 * named sample's report (api/sample_html.py): `data-served` says so, and what
 * it marks stays on screen until the script's own is ready. */
const PLACEHOLDERS = 4;
function placeholders() {
  if (!listNode.dataset.served) {
    listNode.setAttribute("aria-busy", "true");
    listNode.replaceChildren(...Array.from({ length: PLACEHOLDERS }, () => {
      const card = el("span", "sample-card sample-card--placeholder");
      card.setAttribute("aria-hidden", "true");
      return card;
    }));
  }
  if (!reader.dataset.served) reader.replaceChildren(el("div", "skeleton", ""));
}

/** The list did not come. A served report stays, and so does a served list,
 * whose links open the served reports; without one the page's way on is a
 * reload, as the main page's boot failure does (#427). */
function noteListFailed() {
  if (reader.dataset.served) return;
  if (listNode.dataset.served) note("samples_choose");
  else note("samples_list_failed", () => location.reload());
}

/** The sample's commit date, in the reader's language: "20 Nov 2026" in
 * English, "2026年11月20日" in Chinese — the way a run page writes a date
 * (run.js), not the raw "2026-11-20" the list carries. Read in UTC: the
 * commit is a bare date, midnight UTC, and without it a reader west of
 * Greenwich sees the day before. A date that cannot be parsed is shown as
 * it is. */
function committedDate(sample) {
  const parsed = new Date(sample.committed);
  if (Number.isNaN(parsed.getTime())) return sample.committed;
  return new Intl.DateTimeFormat(i18n.locale(), { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })
    .format(parsed);
}

/** The report's own language, as a BCP 47 tag for the article's `lang`:
 * "en" for an English report, "zh-CN" for the one Simplified Chinese
 * report. The catalog names the language the way the interface selector
 * does ("English" / "Simplified Chinese"), so the map is by that name —
 * the same names `result.js` `sampleFacts` reads for the card. An entry
 * with no recognized language has none, so the article inherits the
 * page's: the interface language, the best guess there is. */
const REPORT_LANGUAGES = { English: "en", "Simplified Chinese": "zh-CN", Arabic: "ar" };
function reportLang(sample) {
  return REPORT_LANGUAGES[sample?.language] ?? null;
}

function markReportText(node, lang) {
  if (!lang) return node;
  node.lang = lang;
  if (lang === "ar") node.dir = "rtl";
  return node;
}

/** Mark a sample's name with the report's language, unless it is the Chinese
 * interface's own translation. */
function markName(node, sample) {
  const translated = i18n.language() === "Simplified Chinese" && typeof sample?.title_zh === "string" && sample.title_zh.trim();
  return translated ? node : markReportText(node, reportLang(sample));
}

/* Where the address names a sample, a phone shows the list as one line above
 * its report, "Other samples (6)", and pressing it shows the cards (#1277):
 * a shared link used to open on seven cards, the report's title two screens
 * down. The line and its state are set at every width; samples.css shows the
 * line, and folds the list under it, only below 768 px. */
let unfolded = false;
let foldedAt = null;
function unfoldList(open) {
  unfolded = open;
  others.setAttribute("aria-expanded", String(open));
}
function foldList() {
  // An unknown name keeps the cards: they are the way on from its message.
  others.hidden = slugFromLocation() === null || current === null || samples.length < 2;
  others.textContent = t("samples_others").replace("{count}", String(samples.length - 1));
  showName();
  // A language switch or a section link leaves the list as the reader has it;
  // another entry has it folded, unless it was left unfolded.
  if (location.pathname === foldedAt) return;
  foldedAt = location.pathname;
  unfoldList(history.state?.list === true);
}
others.addEventListener("click", () => { unfoldList(!unfolded); rememberScroll(); });

/** The open sample's name above its report, where the address names one:
 * folding the list took the card that said it off a phone's first screen
 * (#1326). Set with the list, not after the fetch, so that no other sample's
 * name stands over a report that is loading or could not be read. The words
 * are in a new element each time: a language mark must not outlive its name. */
function showName() {
  const sample = slugFromLocation() === null ? null : samples.find((item) => item.slug === current);
  nameNode.hidden = !sample;
  nameNode.replaceChildren(...(sample ? [markName(el("span", null, sampleTitle(sample)), sample)] : []));
}

/** Keyboard focus on the open sample's card, or on the line the list is
 * folded into. The line first: whichever of the two is not shown takes no
 * focus, and a card that had it when it was folded still counts as having it. */
function focusOpenCard() {
  others.focus({ preventScroll: true });
  listNode.querySelector('.sample-card[aria-current="page"]')?.focus({ preventScroll: true });
}

/* Every card is on the page at every width (samples.css): until 2026-11-21 a
 * screen under 768 px wide showed them as one row that scrolled sideways, and
 * at 717 px two and a half showed. */
function paintList() {
  listNode.removeAttribute("aria-busy");
  delete listNode.dataset.served;
  listNode.replaceChildren(...samplesInOrder(samples).map((sample) => {
    const card = el("a", "sample-card");
    card.href = `/samples/${encodeURIComponent(sample.slug)}`;
    if (sample.slug === current) card.setAttribute("aria-current", "page");
    // The verdict, the readiness level and the report's language, where the
    // list carried them. The samples run from 48.6 to 74.9; before
    // 2026-11-13 a visitor had to open each one to learn that.
    const facts = sampleFacts(sample);
    card.append(markName(el("span", "sample-card__title", sampleTitle(sample)), sample));
    if (facts.verdict) {
      const verdict = el("span", "sample-card__verdict", facts.verdict);
      verdict.dataset.tone = facts.tone;
      card.append(verdict);
    }
    // The one kind of sample that shows a conclusion for a decision-maker
    // says so on its card: otherwise a visitor finds it by opening each.
    if (decisionOf(sample)) card.append(el("span", "sample-card__decision", t("samples_card_decision")));
    card.append(
      // The commit stays in the notice above the report; a visitor reading the
      // list needs only how old the sample is.
      el("span", "sample-card__meta", [facts.trl, facts.language, t("samples_added").replace("{date}", committedDate(sample))].filter(Boolean).join(" · ")),
    );
    card.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
      event.preventDefault();
      unfoldList(false);
      rememberScroll();
      try { history.pushState({}, "", card.href); } catch { /* still render */ }
      open(sample.slug);
      // open() has redrawn the list; keep keyboard focus on the chosen card.
      focusOpenCard();
    });
    return card;
  }));
  foldList();
}

/** Name the tab after the open sample, so tabs, bookmarks and history entries
 * for different samples can be told apart. Set when the selection changes,
 * like the list's aria-current, not after the fetch: a slow response for a
 * sample already left is dropped by `generation` and must not leave its name
 * behind either. */
function showTitle(sample) {
  document.title = sample ? `${sampleTitle(sample)} · ${t("samples_title")}` : defaultTitle();
  // The list's name for a screen reader: the same words as the page's.
  listNode.setAttribute("aria-label", t("samples_title"));
}

let contentsObserver = null;

/** A plain same-origin link to the committed Markdown, so a visitor can keep
 * the file. No extra fetch and no credentials: the browser saves what
 * /api/samples/<slug>?view=saved serves. That is the file as committed, not the
 * display text the reader renders. Built per open sample, so it follows the one
 * on screen and, with the reader reopened on a language switch, the language. */
function downloadLink(sample) {
  const link = el("a", "samples__download", t("samples_download"));
  link.href = `/api/samples/${encodeURIComponent(sample.slug)}?view=saved`;
  link.download = `${sample.slug}.md`;
  return link;
}

/** The sources of the report's own reference list, which is all a sample keeps
 * of them. It runs the title and the publisher together, as `label`. */
const exportSources = (sample, index) => sourceExport([...index].map(([id, source]) => ({
  id, title: source.label, date: source.published, url: source.url,
  accessed: source.accessed, credibility: source.credibility,
})), sample.slug, t("samples_export"));

/** When and with which model the sample was made, and what it is not. The
 * pipeline's commit is a term to a reader ("on pipeline 9bd948c", until
 * 2026-11-21): it is under "Technical details", one press away. */
function historicalNotice(sample) {
  const text = t("samples_historical")
    .replace("{date}", () => committedDate(sample))
    .replace("{model}", () => sample.model);
  const notice = el("div", "samples__notice");
  const tech = el("details", "samples__tech");
  tech.append(el("summary", null, t("samples_tech")),
    el("p", null, t("samples_revision").replace("{commit}", () => sample.commit)));
  notice.append(el("p", "samples__notice-text", text), tech);
  return notice;
}

/** The decision context a sample's run was given, as the list carries it:
 * its four fields, each a line of text, or null. A list from before the
 * field, or an entry that carries something else, is a sample without one. */
const DECISION_FIELDS = ["asset_description", "target_application", "decision_owner", "decision_type"];
function decisionOf(sample) {
  const given = sample?.decision;
  if (!given || typeof given !== "object") return null;
  return DECISION_FIELDS.every((field) => typeof given[field] === "string" && given[field].trim()) ? given : null;
}

/** Whether the sample's run was given an asset, from its decision: the asset
 * alone counts, though decisionOf asks for all four fields before a
 * conclusion is shown. Its text is not read here, and never shown for this. */
function assetOf(sample) {
  const given = sample?.decision;
  return typeof given?.asset_description === "string" && given.asset_description.trim() !== "";
}

/** What the run was asked, in the reader's language around the words as they
 * were entered: the asset and the application, which appear nowhere else on
 * the page; without them "License the technology" does not say which
 * technology. The owner and the decision are the conclusion card's, under
 * it; until 2026-11-21 this sentence said them too, and the page twice. */
function decisionContext(given) {
  const text = t("samples_decision_context")
    .replace("{asset}", () => given.asset_description.trim())
    .replace("{application}", () => given.target_application.trim());
  return el("p", "samples__context", text);
}

/** What the sample's report concludes for the decision its run was asked
 * about: the answer of /api/samples/<slug>/decision, or undefined when it
 * could not be read. The card then says the read failed, as a run's page
 * does; an empty space would read as "the report concluded nothing". */
async function readDecision(slug) {
  try {
    return await boundedSampleRead(`/api/samples/${encodeURIComponent(slug)}/decision`,
      async (response) => (response.ok ? await response.json() : undefined));
  } catch {
    return undefined;
  }
}

/** The run page's decision-conclusion card, for a sample whose run was given
 * a decision context. Its link opens the quoted passage in the report under
 * it: the paragraph, else its section's heading, else the top of the report,
 * as the run page's does in its report tab. */
function decisionCard(reply, article, index, lang) {
  const view = decisionVerdict(reply);
  if (!view) return null;
  let found = null;
  const card = renderDecisionVerdict(view, {
    reportLang: lang,
    onOpen: (needle, section) => {
      const blocks = [...article.querySelectorAll("p, li, td, h2, h3, h4")];
      const target = blocks[passageIn(blocks, needle, section)] ?? article;
      found?.classList.remove("prose__found");
      found = target === article ? null : target;
      found?.classList.add("prose__found");
      // Focus goes with the reader, so a keyboard continues from the passage.
      target.tabIndex = -1;
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: found ? "center" : "start" });
    },
  });
  attachCitations(card, () => Promise.resolve(index));
  return card;
}

/** The scorecard of the sample's run, or null. The report is the sample: a
 * scorecard that is missing, refused or unreadable costs the brief and the
 * card, never the report, so every failure here is the same null. */
async function readScores(slug) {
  try {
    return await boundedSampleRead(`/api/samples/${encodeURIComponent(slug)}/scores`,
      async (response) => (response.ok ? await response.json() : null));
  } catch {
    return null;
  }
}

/** What a run delivers beside its report: the decision brief and the
 * scorecard, built by the functions the run page uses, from the scorecard the
 * sample's run wrote. Until 2026-11-11 a sample was the report alone, so a
 * visitor deciding whether to sign up never saw the verdict, the five
 * dimensions or the reasons for them. A sample keeps no checks and no source
 * registry, so the brief's lines that come from those are absent and its
 * closing note says so; without a readable verdict neither block is shown. */
function scoreBlocks(scores, markdown, index, given, lang, decision, assetGiven) {
  // The report's own reference list rates its sources, so the brief can name
  // the best-rated one the strongest dimension cites, with its title. It is
  // used for that and nothing else: no line that needs the run's checks or
  // its registry appears because of it.
  //
  // A run that was given a decision context says that one thing more. The
  // brief otherwise closes with "a decision context turns this into a
  // GO / NO-GO", which is false of the one sample that had one.
  // Its brief is also given the conclusion the card quotes: under a DEFER
  // the first step is the report's first gate, not its route.
  const context = given
    ? { progress: { decision_gate: { mode: "decision_support" } }, conclusion: decisionVerdict(decision) } : {};
  // Only a sample that has an asset hands the key at all: the brief reads
  // absence as no asset, and a sample without one has nothing to say here.
  const data = scores ? decisionBrief({ scores, markdown, references: index, ...context,
    ...(assetGiven ? { assetGiven } : {}) }) : null;
  if (!data) return [];
  // A sample is read by someone else, so the line says "this run", not "you".
  const brief = renderDecisionBrief(data, { note: t("samples_brief_note"), reportLang: lang, assetNoteKey: "score_asset_note_shared" });
  const card = renderScorecard(scores, null, { reportLang: lang });
  for (const node of [brief, card]) attachCitations(node, () => Promise.resolve(index));
  const block = el("details", "samples__scorecard");
  block.open = wide?.matches ?? false;
  block.append(el("summary", null, t("samples_scorecard")), card);
  scorecard = block;
  return [brief, block];
}

/** Whether this deployment has accounts and takes new ones, from its public
 * facts. Not the access check: this page sends no credential, so that would
 * refuse it, and a refusal is an error in the console of everyone who reads a
 * sample. Any answer that is not those facts, or none, is null. Never rejects. */
async function readAccounts() {
  try {
    const response = await fetch("/api/site");
    const site = response.ok ? await response.json() : null;
    if (!site || typeof site !== "object" || typeof site.accounts !== "boolean") return null;
    return { enabled: site.accounts, signup_open: site.signup_open === true };
  } catch {
    return null;
  }
}
readAccounts().then((answer) => { accounts = answer; updateNextLink(); });

function updateNextLink() {
  if (!nextLink) return;
  const offer = !accounts?.enabled ? "open" : accounts.signup_open ? "create" : "signin";
  const home = location.pathname === "/zh/samples" ? "/zh" : "/";
  nextLink.textContent = t(`samples_next_${offer}`);
  nextLink.href = { create: `${home}#create-account`, signin: `${home}#sign-in`, open: home }[offer];
}

/** Where a reader goes next. Until 2026-11-13 the page ended with the
 * report's last reference and no way on but the back link in its head. The
 * link names what this deployment offers: an account where it takes new
 * ones, the sign-in where it has accounts and takes none, and otherwise just
 * the app, whose own first screen says what it needs. */
function nextStep() {
  nextLink = el("a", "samples__next-link");
  updateNextLink();
  const block = el("aside", "samples__next");
  block.append(el("p", "samples__next-text", t("samples_next")), nextLink);
  return block;
}

/** The samples either side of the open one, named as links, between the
 * report and the sign-up block: at the end of a report the only way to
 * another sample was back up past the whole report to the list, many
 * screens on a phone. The order is the list's (samplesInOrder), never one of
 * this block's own. A link is followed as a card is, so Back returns to the
 * sample the reader came from; and the reader is brought back into view,
 * because the link sits at the foot of the old report, which is not where
 * the new one starts. It is given keyboard focus too, without a second
 * scroll: the focused link goes with the old report. The first sample has no
 * previous and the last no next; a list of one gets no block. */
function neighbours(sample) {
  const listed = samplesInOrder(samples);
  const index = listed.findIndex((item) => item.slug === sample.slug);
  const links = [];
  const add = (neighbour, key) => {
    if (!neighbour) return;
    const link = el("a", "samples__neighbour", t(key).replace("{title}", () => sampleTitle(neighbour)));
    link.href = `/samples/${encodeURIComponent(neighbour.slug)}`;
    link.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
      event.preventDefault();
      rememberScroll();
      try { history.pushState({}, "", link.href); } catch { /* still render */ }
      open(neighbour.slug);
      reader.focus({ preventScroll: true });
      reader.scrollIntoView();
    });
    links.push(link);
  };
  add(listed[index - 1], "samples_previous");
  add(listed[index + 1], "samples_next_sample");
  if (!links.length) return null;
  const block = el("nav", "samples__neighbours");
  block.setAttribute("aria-label", t("samples_neighbours"));
  block.append(...links);
  return block;
}

async function open(slug, focusLinkedSection = false, scroll = null, place = null) {
  const sample = samples.find((item) => item.slug === slug);
  current = sample ? slug : null;
  rendered = null;
  opening = { scroll, place };
  contents = null;
  // The old report is going away, whether this one loads or not: its
  // observer must not keep marking links that are gone.
  contentsObserver?.disconnect();
  contentsObserver = null;
  paintList();
  showTitle(sample);
  if (!sample) { note("samples_missing"); return; }

  const mine = ++generation;
  // The served report of this sample stays until its own is ready, and for good if that read fails.
  const served = reader.dataset.served === slug;
  if (!served) {
    delete reader.dataset.served;
    reader.replaceChildren(el("div", "skeleton", ""));
  }
  let markdown;
  // Asked for at the same time as the report and awaited after it; readScores
  // never rejects, nor does readDecision. A sample whose run was given no
  // decision context is not asked what it concluded.
  const scoresRead = readScores(slug);
  const given = decisionOf(sample);
  const decisionRead = given ? readDecision(slug) : null;
  try {
    const response = await boundedSampleRead(`/api/samples/${encodeURIComponent(slug)}`,
      async (reply) => ({ ok: reply.ok, status: reply.status, text: reply.ok ? await reply.text() : "" }));
    if (!response.ok) throw new Error(String(response.status));
    markdown = response.text;
  } catch {
    // The retry reads the same sample again, through open(): the list and
    // the chosen language stay as they are, and the generation check still
    // drops a slow answer for a sample the reader has since left.
    // Keep keyboard focus in the reader while the retry reads, as the run
    // page's retry keeps it in its panel; the button is about to be removed.
    if (mine === generation && !served) note("samples_read_failed", () => {
      reader.focus({ preventScroll: true });
      open(slug, focusLinkedSection, scroll, place);
    });
    return;
  }
  const scores = await scoresRead;
  const decision = await decisionRead;
  if (mine !== generation) return;

  const article = el("article", "prose");
  // The report's own language, not the interface's: a screen reader
  // otherwise pronounces a Chinese report by English rules, and the
  // reverse. Set when the catalog names it; without one the article
  // inherits the page root, which follows the interface selector.
  const lang = reportLang(sample);
  markReportText(article, lang);
  article.innerHTML = renderMarkdown(markdown);
  // The sample's own reference list feeds the citation cards; there is no
  // source registry behind a sample, so there is no "show in Sources" either.
  const index = citationIndex(markdown);
  attachCitations(article, () => Promise.resolve(index));
  const toc = contentsFor(article, {
    label: t("samples_contents"), open: wide?.matches ?? false, className: "samples__toc",
  });
  if (toc && lang) toc.links.forEach((link) => { markReportText(link, lang); });
  contents = toc?.details ?? null;
  contentsObserver = toc ? watchHeadings(toc.headings, toc.links) : null;
  // Under the notice, in a run page's order: what was asked, the conclusion
  // the report states, then the brief and the scorecard.
  const verdict = given ? decisionCard(decision, article, index, lang) : null;
  const beside = neighbours(sample);
  const exports = exportSources(sample, index);
  // Someone already reading the served report goes on from the same passage.
  if (served && typeof scroll !== "number" && window.scrollY > 0) place ??= passageAt(reader, 0, window.innerHeight);
  delete reader.dataset.served;
  reader.replaceChildren(
    historicalNotice(sample), downloadLink(sample), ...(exports ? [exports] : []),
    ...(given ? [decisionContext(given)] : []), ...(verdict ? [verdict] : []),
    ...scoreBlocks(scores, markdown, index, given, lang, decision, assetOf(sample)),
    ...(toc ? [toc.nav] : []), article, ...(beside ? [beside] : []), nextStep(),
  );
  rendered = slug;
  // The browser looked for a #section-N target before the report existed:
  // a shared link to a section, or Back to one from another sample.
  const anchor = location.hash ? location.hash.slice(1) : "";
  const target = toc?.headings.find((heading) => heading.id === anchor);
  // An entry the reader has been in says where they were, and that comes
  // before its section: they may have read on from the heading. After a change
  // of language that is a passage, where it can be found again (#1456).
  const passage = place && findPassage(reader, place);
  if (passage) window.scrollBy({ top: passage.getBoundingClientRect().top - place.offset, behavior: "instant" });
  else if (typeof scroll === "number") window.scrollTo({ top: scroll, behavior: "instant" });
  else target?.scrollIntoView();
  // The report arrives asynchronously. Do not steal focus from a control the
  // reader reached while waiting, and prevent focus from replacing the
  // fragment scroll that has already positioned the heading. The reader is
  // where Try again leaves focus, so a retried deep link still moves it on to
  // the linked heading.
  if (focusLinkedSection && target
    && (!document.activeElement || document.activeElement === document.body
      || document.activeElement === reader)) {
    target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
  }
  // An entry that is never scrolled has a position too: the top, or where
  // the lines above put it.
  rememberScroll();
}

function route() {
  // No slug: open the first sample so the page shows a report at once
  // rather than an empty reader the visitor has to work out how to fill.
  const slug = slugFromLocation() ?? samples[0]?.slug ?? null;
  const focusLinkedSection = initialRoute;
  initialRoute = false;
  // A new entry has no position; one come back to, or reloaded, has its own.
  if (slug) open(slug, focusLinkedSection, history.state?.scroll);
  else { paintList(); showTitle(null); note("samples_choose"); }
}

const langSelect = $("#ui-lang");
langSelect.value = i18n.language();
langSelect.addEventListener("change", () => {
  // Before any words change. While a report loads, where it was to come back to.
  const { scroll, place } = !rendered ? opening : {
    scroll: window.scrollY,
    place: window.scrollY > 0 ? passageAt(reader, 0, window.innerHeight) : null,
  };
  i18n.setLanguage(langSelect.value);
  if (langSelect.value === "English" && location.pathname === "/zh/samples") {
    location.assign?.("/samples" + (location.search ?? "") + (location.hash ?? ""));
    return;
  }
  applySamples();
  if (listFailed) noteListFailed();
  else if (current) open(current, false, scroll, place);
  else showTitle(null);
});
window.addEventListener("popstate", () => {
  const focusInList = document.activeElement === others || Boolean(document.activeElement?.closest?.(".sample-card"));
  // Following a contents link changes only the fragment, and Chromium fires
  // popstate for it. The browser has already scrolled to the heading, so
  // re-reading the sample would only throw the position away. Its new entry
  // has no position yet; one that has is Back or Forward inside the sample,
  // where the browser no longer moves the page itself.
  if (rendered && (slugFromLocation() ?? samples[0]?.slug) === rendered) {
    // Between /samples and its first sample, only the list changes.
    if (location.pathname !== foldedAt) {
      foldList();
      if (focusInList) focusOpenCard();
    }
    const scroll = history.state?.scroll;
    if (typeof scroll === "number") window.scrollTo({ top: scroll, behavior: "instant" });
    else rememberScroll();
    return;
  }
  route();
  if (focusInList) focusOpenCard();
});
i18n.apply();
applySamples();
placeholders();
try {
  samples = await boundedSampleRead("/api/samples", async (response) => {
    if (!response.ok) throw new Error(String(response.status));
    const body = await response.json();
    if (!Array.isArray(body)) throw new Error("not a list");
    return body;
  });
  route();
} catch {
  // No placeholder is left standing for a list that will not come.
  samples = [];
  listNode.removeAttribute("aria-busy");
  if (!listNode.dataset.served) listNode.replaceChildren();
  listFailed = true;
  noteListFailed();
}
