/* Two runs side by side.
 *
 * The same topic run twice, or two topics near each other: the question is
 * what changed, and a reader with two reports open in two tabs answers it by
 * eye. This puts the two scorecards in one table with the difference beside
 * them, and under it the few sentences a decision turns on, one from each.
 *
 * `comparison` is pure: it takes what was loaded for each run and returns
 * rows. `render` draws them. Nothing here starts a run or sends anything
 * but the reads the run page itself makes. */

import * as api from "./api.js";
import { locale, t } from "./i18n.js";
import { DIMENSIONS, assetGiven, comparedDimensions, decisionAsked, decisionBrief, decisionVerdict, expandButton, markReportText,
  nextStepLabel, reportLanguageTag, shortCitations, verdictLine } from "./result.js";
import { stateLabel } from "./run.js";
import { markTopicLanguage, topicKey } from "./topic.js";

const record = value => value !== null && typeof value === "object" && !Array.isArray(value);

const number = (value, max) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= max;

// These are the choices in the profile menu. An unfamiliar name is still
// shown from the record, but cannot establish which weights the score used.
const PROFILE_NAMES = new Set(["industrial", "material_science", "biomedical", "clean_tech", "software_ai"]);

function scoringProfile(sources) {
  if (!record(sources)) return { state: "unreadable" };
  const name = sources.weight_profile;
  if (typeof name !== "string" || !name.trim()) return { state: "not_recorded" };
  return { state: PROFILE_NAMES.has(name) ? "recorded" : "unknown", name };
}

/** When a run started, from its id: 20261021T022241Z-… is the start in UTC. */
export function startedAt(runId) {
  const match = /^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z-/.exec(String(runId ?? ""));
  if (!match) return null;
  const [, y, mo, d, h, mi, s] = match.map(Number);
  const date = new Date(Date.UTC(y, mo - 1, d, h, mi, s));
  return Number.isNaN(date.getTime()) ? null : date;
}

/** True or false for two topics on record; null when either is not, since a
 * run whose topic is unknown cannot be said to differ from anything. */
export function sameTopic(a, b) {
  const [left, right] = [topicKey(a), topicKey(b)];
  return left && right ? left === right : null;
}

/** The runs the picker offers for `runId`, in its order: the finished runs on
 * the same topic first, since comparing those is what the view is for, then
 * the rest, each group in the order the list gave them (newest first). The
 * run's own topic is read from the list; `topic` stands in when the run is
 * not in it. Until 2026-11-18 the list was by date alone, and a second run of
 * a topic stood wherever its date put it among unrelated ones. */
export function pickerOrder(runs, runId, topic = null) {
  const listed = Array.isArray(runs) ? runs.filter(run => record(run) && typeof run.run_id === "string" && run.run_id) : [];
  const own = listed.find(run => run.run_id === runId)?.topic ?? topic;
  const others = listed.filter(run => run.state === "completed" && run.run_id !== runId)
    .map(run => ({ run, same: sameTopic(run.topic, own) === true }));
  return [...others.filter(entry => entry.same), ...others.filter(entry => !entry.same)];
}

/** Everything the comparison reads about one run. Reads only; any read that
 * fails leaves that part empty and the rest still compares. */
export async function load(runId) {
  // Sources can be much larger than the scorecard. Start this read now,
  // keeping its promise separate so the rest of the comparison can render.
  const profile = api.getArtifact(runId, "sources").then(scoringProfile, () => ({ state: "unreadable" }));
  // The server answers 404 for a run that is not there (any more). Every other
  // error leaves open whether it is.
  let gone = false;
  const reading = api.getRun(runId).catch(error => {
    gone = error?.status === 404;
    return null;
  });
  // The report's conclusion is read only for a run that was asked for one.
  // `undefined` is a read that failed, which the row says; null is no row.
  const deciding = reading.then(status => (decisionAsked(status)
    ? api.getDecision(runId).catch(() => undefined) : null));
  const [status, scores, markdown, decision] = await Promise.all([
    reading,
    api.getArtifact(runId, "scores").catch(() => null),
    api.getReport(runId).catch(() => ""),
    deciding,
  ]);
  return { id: runId, gone, status, decision, profile,
    scores: record(scores) ? scores : null, markdown: typeof markdown === "string" ? markdown : "" };
}

/** Whether a run in this state may still get its scores. */
const goingOn = state => state === "running" || state === "queued";

const CONTEXT_MODES = { orientation: "compare_context_orientation", decision_context_incomplete: "compare_context_incomplete" };

/** What the "Decision context" and "Decision conclusion" rows say of one run.
 * A run from before the gate has neither: nothing is known, and a dash says
 * so. A run that was not asked for a conclusion says that, not a dash, so a
 * reader does not take the other run's DEFER for a difference in the evidence. */
function decisionSide(run, status) {
  const gate = record(status.decision_gate) ? status.decision_gate : null;
  if (!gate) return { context: null, verdict: null };
  if (!decisionAsked(status)) {
    const unfinished = gate.mode === "decision_support" && gate.go_no_go_allowed === true;
    return {
      context: { key: unfinished ? "compare_context_given" : CONTEXT_MODES[gate.mode] ?? "compare_context_unknown" },
      verdict: { key: !unfinished ? "compare_verdict_not_asked"
        : goingOn(status.state) ? "compare_verdict_running" : "compare_verdict_unfinished", tone: "muted" },
    };
  }
  const view = decisionVerdict(run.decision === null ? undefined : run.decision);
  if (!view) return { context: { key: "compare_context_given" }, verdict: { key: "verdict_unread", tone: "muted" } };
  return {
    context: view.asked.length ? { asked: view.asked } : { key: "compare_context_given" },
    verdict: verdictLine(view),
  };
}

function side(run) {
  const status = record(run.status) ? run.status : {};
  const scores = run.scores;
  const finished = status.state === "completed";
  // A run that did not finish may still have left a scores file behind, from
  // a stage before the one that failed. Numbers from a run that did not
  // complete are not its result, and are not compared.
  const scored = finished ? scores : null;
  const overall = scored && number(scored.overall_score, 100) ? scored.overall_score : null;
  const dims = {};
  for (const dim of DIMENSIONS) {
    const value = scored ? scored[dim.key] : undefined;
    dims[dim.key] = number(value, dim.max) && value >= 1 ? value : null;
  }
  const models = [...new Set((status.usage?.agents ?? []).map(a => a?.model).filter(Boolean))];
  return {
    id: run.id,
    profile: run.profile,
    topic: typeof status.topic === "string" && status.topic ? status.topic : run.id,
    // Whether `topic` is the run's topic or its id standing in for one.
    named: typeof status.topic === "string" && status.topic.trim() !== "",
    gone: run.gone === true,
    state: typeof status.state === "string" ? status.state : "unknown",
    finished,
    hasScorecard: record(scores),
    startedAt: startedAt(run.id),
    model: models.join(", ") || null,
    sources: record(status.source_counts) ? status.source_counts : null,
    overall,
    dims,
    brief: scored ? decisionBrief({ scores: scored, markdown: run.markdown, conclusion: decisionVerdict(run.decision) })
      : null,
    // The language its report is written in, for the rows that quote it; null
    // when the run does not say or names one the page has no tag for.
    reportLang: reportLanguageTag(status.output_language),
    assetGiven: assetGiven(status.decision_gate),
    decision: decisionSide(run, status),
  };
}

const delta = (a, b) => (a === null || b === null ? null : Math.round((b - a) * 10) / 10);

/** Pure: two loaded runs in, rows out. `same` says the two ids are one run.
 * `fromB`: on one topic the difference is always the later run minus the
 * earlier one, so it is A − B when A is the later run, and B − A otherwise. */
export function comparison(left, right) {
  const sides = [side(left), side(right)];
  const oneTopic = sides.every(s => s.named) ? sameTopic(sides[0].topic, sides[1].topic) : null;
  const [startA, startB] = sides.map(s => s.startedAt);
  const fromB = oneTopic === true && startA !== null && startB !== null && startA > startB;
  const difference = ([a, b]) => (fromB ? delta(b, a) : delta(a, b));
  const rows = [{
    key: "overall_score", label: "compare_overall", max: 100,
    values: sides.map(s => s.overall), delta: difference(sides.map(s => s.overall)),
  }];
  for (const dim of DIMENSIONS) {
    const values = sides.map(s => s.dims[dim.key]);
    rows.push({ key: dim.key, label: dim.label, max: dim.max, values, delta: difference(values) });
  }
  // Rows nobody scored on either side say nothing about the difference.
  const kept = rows.filter(row => row.key === "overall_score" || row.values.some(value => value !== null));
  return { sides, rows: kept, fromB, same: String(left.id) === String(right.id),
    assetGiven: sides.some(s => s.assetGiven),
    // false: two topics, which the view says before it shows a difference.
    sameTopic: oneTopic };
}

/* ── Drawing ───────────────────────────────────────────────────────── */

const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

const fmt = (value, max) => (value === null ? "—" : max === 100 ? value.toFixed(1) : `${value} / ${max}`);
const signed = (value) => (value > 0 ? `+${value}` : String(value));
// The start in the interface's language (not the browser's) and on the
// reader's own clock, which the card says: the run ID next to it is in UTC.
const dateText = (date) => (date
  ? t("compare_local_time").replace("{time}", date.toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" }))
  : "—");

function sourcesText(counts) {
  if (!counts) return "—";
  const { academic = 0, patent = 0, market = 0 } = counts;
  return `${academic + patent + market} · ${academic} ${t("academic")} · ${patent} ${t("patent")} · ${market} ${t("market")}`;
}

/** A run's card, over its column of the table. The letter is the column's:
 * the table's heading said "A" and "B" and no card said which it was. */
function runCard(s, letter, onOpen) {
  const card = el("div", "compare__run");
  card.dataset.side = letter.toLowerCase();
  card.append(el("span", "compare__letter", letter));
  if (s.gone) {
    // Nothing is left to open or to name: the run's id would say nothing, and
    // its state is not unknown.
    card.append(el("div", "compare__topic", t("gone_title")));
    return card;
  }
  const title = el("a", "compare__topic", s.topic);
  title.dir = "auto";
  // An id standing in for a missing topic is not in any language.
  markTopicLanguage(title, s.named ? s.topic : null);
  title.href = `/run/${s.id}`;
  title.addEventListener("click", (event) => {
    // Modified clicks keep the real link so the browser can open another tab or window.
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    onOpen(s.id);
  });
  const meta = el("div", "compare__meta");
  const pill = el("span", `pill pill--${s.state}`, stateLabel(s.state));
  meta.append(pill, el("span", "compare__when tabular", dateText(s.startedAt)));
  if (s.model) meta.append(el("span", "compare__model tabular", s.model));
  card.append(title, meta);
  if (!s.finished) {
    // Unknown means the status read failed, the API could not project it, or
    // the record had no state. Only a confirmed other state means unfinished.
    const message = s.state === "unknown" ? t("compare_status_unavailable")
      : goingOn(s.state) ? t("compare_still_running") : t("compare_not_finished");
    card.append(el("p", "empty-note", message));
  } else if (!s.hasScorecard) {
    card.append(el("p", "empty-note", t("compare_scorecard_unavailable")));
  }
  return card;
}

/** One row under the table. A cell is text, or `{ text, whole, tone, label,
 * lead }`: with `whole` the text was cut to fit and one press shows the rest;
 * `label` says what this side's text is, where the two sides may differ;
 * `own` is the page's own words in front of a labelled text; and
 * with `lead`, the text's beginning, a phone shows that much until its reader
 * asks for the rest (foldedCell). `langs` gives
 * each side's report language for a row that quotes the report: only the
 * report's words get it, not the button or the "—" of a missing value. */
function briefRow(label, cells, langs = []) {
  const shown = cells.map(cell => (typeof cell === "string" ? { text: cell } : cell));
  if (shown.every(cell => !cell?.text)) return null;
  const row = el("div", "compare__brief-row");
  row.dataset.row = label;
  row.append(el("div", "compare__brief-label", t(label)));
  shown.forEach((cell, i) => {
    // Text straight on the cell, as every row had it; a cut or labelled one
    // gets a span for its text, beside the button that completes it or under
    // the label.
    const plain = !cell?.whole && !cell?.label && !cell?.lead;
    const node = el("div", "compare__brief-cell", plain ? cell?.text || "—" : null);
    if (cell?.tone) node.dataset.tone = cell.tone;
    if (cell?.label) node.append(el("span", "compare__brief-kind", cell.label));
    if (cell?.own) node.append(el("span", "compare__brief-own", cell.own));
    if (cell?.lead) foldedCell(node, cell);
    else if (!plain) {
      const text = markReportText(el("span", "compare__brief-text", cell.text), langs[i]);
      node.append(text);
      if (cell.whole) node.append(expandButton(text, cell.whole));
    } else if (cell?.text) markReportText(node, langs[i]);
    row.append(node);
  });
  return row;
}

/** A conclusion with its conditions, which made one side of the row 651 px
 * high on a phone beside a side with nothing to say. The whole text is on the
 * page at every width; the style sheet folds what follows `lead`, and shows
 * the button, on a phone only. */
function foldedCell(node, { text, lead }) {
  const more = el("button", "brief__expand compare__brief-more", t("compare_verdict_whole"));
  more.type = "button";
  more.setAttribute("aria-expanded", "false");
  more.onclick = () => {
    node.dataset.open = "true";
    more.setAttribute("aria-expanded", "true");
  };
  node.append(el("span", "compare__brief-lead", lead),
    el("span", "compare__brief-rest", text.slice(lead.length)), more);
}

const contextText = (context) => (!context ? null : context.key ? t(context.key)
  : context.asked.map(item => `${t(item.label)}${t("verdict_label_colon")}${item.value}`).join(" · "));
function verdictText(verdict) {
  if (!verdict) return null;
  if (verdict.key) return { text: t(verdict.key), tone: verdict.tone };
  const { text, tone, lead } = verdict;
  // The same text shortened in two parts: a citation never stands across them.
  return lead ? { text: shortCitations(lead) + shortCitations(text.slice(lead.length)), tone, lead: shortCitations(lead) }
    : { text: shortCitations(text), tone };
}
const quote = (text) => (text ? shortCitations(text) : null);
/** The first step under the label it has on the run's own page: two runs may
 * name two different things, a gate and a route. */
const nextText = (brief) => {
  if (!brief.next) return null;
  const words = (text) => quote(text?.slice(brief.nextLead?.length ?? 0));
  return { label: t(nextStepLabel(brief.nextKind)), own: brief.nextLead, text: words(brief.next), whole: words(brief.nextWhole) };
};

/** Draw each profile as its own read completes. The nodes belong to this
 * rendering only, so a reply for a previous pair can update only detached
 * nodes after the comparison has been replaced. */
function profileRows(body, sides) {
  const row = el("tr", "compare__profile-row");
  row.append(el("th", "", t("aria_profile")));
  const cells = sides.map(() => el("td", "", t("compare_profile_loading")));
  row.append(...cells, el("td"));
  const noteRow = el("tr", "compare__profile-note-row");
  const noteCell = el("td");
  noteCell.colSpan = 4;
  const note = el("p", "compare__profile-note");
  note.setAttribute("role", "note");
  noteRow.hidden = true;
  note.hidden = true;
  noteCell.append(note);
  noteRow.append(noteCell);
  body.append(noteRow, row);

  const profiles = [null, null];
  sides.forEach((side, index) => {
    Promise.resolve(side.profile ?? { state: "not_recorded" }).then(profile => {
      profiles[index] = profile;
      if (profile.state === "recorded") cells[index].textContent = t(`profile_${profile.name}`);
      else if (profile.state === "unknown") {
        cells[index].dataset.unknown = "true";
        cells[index].textContent = t("compare_profile_unknown").replace("{profile}", () => profile.name);
      } else cells[index].textContent = t(profile.state === "unreadable"
        ? "compare_profile_unreadable" : "compare_profile_not_recorded");
      // A missing or unfamiliar profile cannot establish that the weights
      // differ, even when the other profile is known.
      if (sides.every(side => side.overall !== null) && profiles.every(item => item?.state === "recorded")
          && profiles[0].name !== profiles[1].name) {
        note.textContent = t("compare_profile_weights_differ");
        note.hidden = false;
        noteRow.hidden = false;
      }
    });
  });
}

export function render(container, model, { onOpen = () => {} } = {}) {
  container.innerHTML = "";
  if (model.same) {
    container.append(el("p", "empty-note", t("compare_same_run")));
    return;
  }
  const [a, b] = model.sides;
  if (model.sameTopic === false) {
    // Before the cards and the table: a difference between two topics is not
    // a change in one. Not said when a topic is unknown.
    const notice = el("p", "compare__notice", t("compare_different_topics"));
    notice.setAttribute("role", "note");
    container.append(notice);
  }
  // Four cells, as the table has four columns: each card stands over its own.
  const heads = el("div", "compare__heads");
  heads.append(el("div", "compare__corner", ""), runCard(a, "A", onOpen), runCard(b, "B", onOpen), el("div", "compare__corner", ""));
  container.append(heads);

  const table = el("table", "compare__table");
  // The widths the cards above and the rows below are laid out on (result.css).
  const columns = el("colgroup");
  for (const name of ["label", "run", "run", "delta"]) columns.append(el("col", `compare__col--${name}`));
  table.append(columns);
  const thead = el("thead");
  const headRow = el("tr");
  const heading = model.fromB ? t("compare_delta_from_b") : t("compare_delta");
  for (const text of [t("compare_metric"), "A", "B", heading]) headRow.append(el("th", "", text));
  thead.append(headRow);
  table.append(thead);
  const body = el("tbody");
  for (const row of model.rows) {
    const tr = el("tr", row.key === "overall_score" ? "compare__row--overall" : "");
    tr.append(el("th", "", t(row.label)));
    for (const value of row.values) tr.append(el("td", "tabular", fmt(value, row.max)));
    const diff = el("td", "tabular compare__delta");
    if (row.delta === null) diff.textContent = "—";
    else {
      diff.textContent = row.delta === 0 ? "0" : signed(row.delta);
      diff.dataset.sign = row.delta > 0 ? "up" : row.delta < 0 ? "down" : "same";
    }
    tr.append(diff);
    body.append(tr);
    if (row.key === "overall_score") profileRows(body, model.sides);
  }
  table.append(body);
  const wrap = el("div", "table-wrap");
  wrap.append(table);
  container.append(wrap);
  // Once, under the table, not per side: neither score rates the asset either
  // run was given, and the reader here may not be the one who described it.
  if (model.assetGiven) container.append(el("p", "compare__asset-note", t("score_asset_note_shared")));
  // A readable scorecard that cannot be compared (an unreadable status, a run
  // that did not finish) is explained by its own card; the table-wide note is
  // only for the case it names: neither scorecard was read (#782).
  if (model.rows.length === 1 && model.rows[0].values.every(value => value === null)
      && model.sides.every(side => !side.hasScorecard)) {
    container.append(el("p", "empty-note", t("compare_no_scores")));
  }

  const briefs = el("div", "compare__briefs");
  const pick = (fn) => model.sides.map(s => (s.brief ? fn(s.brief) : null));
  // The rows that quote each report are read in that report's language.
  const reportLangs = model.sides.map(s => s.reportLang);
  for (const row of [
    // What each run was asked and what its report answered, ahead of the rest:
    // two runs asked different questions are not two answers to one.
    briefRow("compare_context", model.sides.map(s => contextText(s.decision.context))),
    briefRow("compare_verdict", model.sides.map(s => verdictText(s.decision.verdict))),
    briefRow("compare_summary", pick(brief => quote(brief.summary)), reportLangs),
    // As the brief says them, TRL as a level and a score (result.js trlReading),
    // every tied dimension named and marked as tied (result.js dimensionsLine).
    briefRow("compare_strongest", pick(brief => comparedDimensions(brief.strongestTied))),
    briefRow("compare_weakest", pick(brief => comparedDimensions(brief.weakestTied))),
    briefRow("compare_risk", pick(brief => quote(brief.risk)), reportLangs),
    briefRow("compare_next", pick(nextText), reportLangs),
    briefRow("compare_sources", model.sides.map(s => (s.sources ? sourcesText(s.sources) : null))),
  ]) if (row) briefs.append(row);
  if (briefs.children.length) container.append(briefs);
}
