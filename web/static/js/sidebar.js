/* Sidebar run list. */

import * as api from "./api.js";
import { locale, t } from "./i18n.js";
import { topicKey } from "./topic-key.js";

/* Runs are grouped by recency rather than shown as a flat list: with a few
 * dozen entries, "which of these did I run this morning" is the question
 * being asked, and a wall of timestamps does not answer it. */
function groupOf(startedAt) {
  const started = new Date(startedAt);
  if (Number.isNaN(started.getTime())) return "Earlier";

  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  if (started >= startOfToday) return "Today";

  const startOfYesterday = new Date(startOfToday);
  startOfYesterday.setDate(startOfYesterday.getDate() - 1);
  if (started >= startOfYesterday) return "Yesterday";

  return "Earlier";
}

const GROUP_ORDER = ["Today", "Yesterday", "Earlier"];

function startedText(startedAt, group) {
  const started = new Date(startedAt);
  if (Number.isNaN(started.getTime())) return "";
  const options = { hour: "2-digit", minute: "2-digit" };
  const time = started.toLocaleTimeString(locale(), options);
  if (group !== "Earlier") return time;
  const day = started.toLocaleDateString(locale(), { year: "numeric", month: "short", day: "numeric" });
  return `${day} · ${time}`;
}

// A run still in progress has no delete affordance in the list — DELETE on
// a live run stops it rather than removing it (see api/main.py delete_run),
// and surfacing that as a trash icon here would read as "delete" while
// actually just cancelling, leaving the item sitting right where it was.
// Stopping a run has its own explicit Cancel button in the run pane; once a
// run reaches one of these states, deleting it here means what it says.
const DELETABLE_STATES = new Set(["completed", "failed", "cancelled", "timeout"]);
// How much of a topic a delete button's name carries before it is cut with "…".
const DELETE_NAME_LIMIT = 60;
// The states the list colours (workbench.css .runitem__state), each with a word in i18n.js (run_state_*).
const STATE_WORDS = new Set(["running", "completed", "failed", "cancelled", "timeout"]);
// Which search the rows in a list represent. Keep this out of the DOM: search
// text can contain unpublished ideas and must remain only in page memory.
const drawnQueries = new WeakMap();

const TRASH_ICON = `
  <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M3 4.5h10M6.5 4.5V3a1 1 0 011-1h1a1 1 0 011 1v1.5M4.5 4.5l.6 8.4a1 1 0 001 .9h3.8a1 1 0 001-.9l.6-8.4"
          stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`;

/* A resumed run and the run it continues are one piece of work.
 *
 * The list showed them as two rows with one name, one failed and one
 * completed, and nothing to say which led to which (production, 2026-11-18).
 * Here the newest run of such a chain keeps its row and the runs it continues
 * are folded under it, nearest first.
 *
 * `runs` is newest first, as the list is; each may name the run it was
 * resumed from (`resumed_from`). Returns [{ run, earlier }] in the same
 * order. Only runs that are in the list can be folded: a parent on a page
 * not loaded yet stays where it is until it is. A run resumed twice goes
 * under its newest resume; the older resume keeps a row of its own, since
 * it is a separate attempt and not a step on the way to the newest. */
export function grouped(runs) {
  const byId = new Map(runs.map((run) => [run.run_id, run]));
  const folded = new Set();
  const earlierOf = new Map();
  for (const run of runs) {
    if (folded.has(run.run_id)) continue;
    const chain = [];
    let source = run.resumed_from;
    while (typeof source === "string" && byId.has(source) && !folded.has(source) && source !== run.run_id) {
      folded.add(source);
      chain.push(byId.get(source));
      source = byId.get(source).resumed_from;
    }
    if (chain.length) earlierOf.set(run.run_id, chain);
  }
  return runs.filter((run) => !folded.has(run.run_id))
    .map((run) => ({ run, earlier: earlierOf.get(run.run_id) ?? [] }));
}

/* What the rail shows before the history has answered, and when it could not
 * be read. `data-state` says which of the three the rail holds: "loading",
 * "failed" or "shown" (render). The markup opens on the same loading rows
 * (index.html #runlist). Until 2026-11-28 it opened on "No runs yet", which
 * every signed-in visit read before its own runs arrived: about a second on
 * production, 4.4 s on DevTools' Slow 4G (tests/test_boot_loading.py). */
export function loading(container) {
  container.innerHTML = "";
  container.dataset.state = "loading";
  const busy = document.createElement("div");
  busy.className = "runlist__loading";
  busy.setAttribute("role", "status");
  busy.setAttribute("aria-busy", "true");
  const said = document.createElement("span");
  said.className = "visually-hidden";
  said.textContent = t("runs_loading");
  busy.append(said);
  for (let row = 0; row < 4; row++) {
    const bar = document.createElement("span");
    bar.className = "runlist__loading-row";
    busy.append(bar);
  }
  container.append(busy);
}

/* A history not read is not an empty one. The button asks the page for the
 * list again (`onChange`, the page's refresh), showing the loading rows meanwhile. */
function unread(container, onChange) {
  container.innerHTML = "";
  container.dataset.state = "failed";
  const note = document.createElement("div");
  note.className = "runlist__empty runlist__failed";
  note.setAttribute("role", "status");
  const line = document.createElement("span");
  line.textContent = t("runs_read_failed");
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "runlist__retry";
  retry.textContent = t("runs_retry");
  retry.addEventListener("click", () => {
    loading(container);
    onChange();
  });
  note.append(line, retry);
  container.append(note);
}

/* How long a run ran, in the interface's language. The list carries the time
 * as the server writes it, "25m 38s" or "33s" (api/runs.py _format_duration),
 * and the Chinese rail said "失败 · 用时 25m 38s" (2026-11-30). A time of
 * another shape is shown as it came; "" for none. */
export function lastedText(duration) {
  if (typeof duration !== "string" || !duration || duration === "—") return "";
  const read = /^(?:(\d+)m )?(\d+)s$/.exec(duration);
  if (!read) return duration;
  const [, minutes, seconds] = read;
  const values = { m: Number(minutes), s: Number(seconds), ss: seconds.padStart(2, "0") };
  const said = t(minutes === undefined ? "run_lasted_seconds" : "run_lasted_minutes");
  return Object.entries(values).reduce((text, [name, value]) => text.replace(`{${name}}`, String(value)), said);
}

export function render(container, runs, {
  activeId, onSelect, onDelete, emptyKey = "no_runs", drawnQuery = "",
}) {
  container.innerHTML = "";
  container.dataset.state = "shown";
  drawnQueries.set(container, drawnQuery.toLocaleLowerCase());

  if (!runs.length) {
    const empty = document.createElement("div");
    empty.className = "runlist__empty";
    empty.textContent = t(emptyKey);
    container.append(empty);
    return;
  }

  // A chain is listed where its newest run belongs. Folded attempts do not
  // make the surviving row a duplicate: that attempt is already named by how
  // it ended, and the existing one-row chain stays compact.
  const entries = grouped(runs);
  const duplicateKey = (run) => typeof run.topic === "string" ? run.topic.trim().toLocaleLowerCase() : "";
  const topicCounts = new Map();
  for (const { run } of entries) {
    const key = duplicateKey(run);
    if (key) topicCounts.set(key, (topicCounts.get(key) ?? 0) + 1);
  }
  const groups = new Map(GROUP_ORDER.map((name) => [name, []]));
  for (const entry of entries) groups.get(groupOf(entry.run.started_at)).push(entry);

  /* One row. `earlier` marks a run folded under the run that continued it:
   * its topic is the row above's, so it is named by how it ended and how
   * long it had run. */
  const rowFor = (run, { earlier = false, group = "Earlier" } = {}) => {
    // A topic shared with another loaded run is told apart by its start time.
    const sharedTopic = !earlier && (topicCounts.get(duplicateKey(run)) ?? 0) > 1;
    const started = sharedTopic ? startedText(run.started_at, group) : "";
    const subject = started ? `${run.topic || run.run_id} · ${started}` : (run.topic || run.run_id);
    const row = document.createElement("div");
    row.className = earlier ? "runitem-row runitem-row--earlier" : "runitem-row";

    const item = document.createElement("button");
    item.type = "button";
    item.className = "runitem";
    item.dataset.runId = run.run_id;
    if (run.run_id === activeId) item.setAttribute("aria-current", "true");

    const dot = document.createElement("span");
    dot.className = "runitem__state";
    dot.dataset.state = run.state;
    // The dot says the state by colour alone. Every state gets its word:
    // as the dot's tooltip, and as text only a screen reader meets, after
    // the topic. The state nobody could read keeps the sentence it had.
    let spoken = null;
    if (run.state === "unknown") {
      dot.title = t("run_state_unknown");
      item.setAttribute("aria-label", `${subject} — ${t("run_state_unknown")}`);
    } else if (STATE_WORDS.has(run.state)) {
      dot.title = t(`run_state_${run.state}`);
      if (!earlier) {
        spoken = document.createElement("span");
        spoken.className = "visually-hidden";
        spoken.textContent = ` — ${t(`run_state_${run.state}`)}`;
      }
    }

    const label = document.createElement("span");
    label.className = "runitem__label";
    label.dir = "auto";
    const stateWord = STATE_WORDS.has(run.state) ? t(`run_state_${run.state}`) : t("run_state_unknown");
    const lasted = lastedText(run.duration);
    label.textContent = !earlier ? (run.topic || run.run_id)
      : lasted ? t("run_earlier_row").replace("{state}", stateWord).replace("{duration}", lasted) : stateWord;
    // The rail truncates aggressively, so the full topic lives in the title.
    item.title = subject;

    // Only ever present for an admin request (api/access.py owner_label) —
    // an unlabelled merge of every code's history answers "what ran", not
    // "who ran it", which is the entire reason to hold that code rather
    // than just leaving the gate unfiltered for everyone.
    let owner = null;
    if (run.owner_label && !earlier) {
      owner = document.createElement("span");
      owner.className = "runitem__owner";
      owner.textContent = run.owner_label;
      item.title = `${run.owner_label} · ${item.title}`;
    }
    let time = null;
    if (started) {
      time = document.createElement("span");
      time.className = "runitem__time";
      time.textContent = started;
    }
    if (owner || time) {
      // Under the topic rather than beside it: beside it, the badge and the
      // delete button left the topic about a dozen characters of the rail.
      const text = document.createElement("span");
      text.className = "runitem__text";
      text.append(label);
      if (owner && time) {
        // One second line for both, so an admin's shared-topic row stays two lines.
        const meta = document.createElement("span");
        const separator = document.createElement("span");
        separator.textContent = " · ";
        meta.append(owner, separator, time);
        text.append(meta);
      } else {
        text.append(owner || time);
      }
      item.className = "runitem runitem--owned";
      item.append(dot, text);
    } else {
      item.append(dot, label);
    }
    if (spoken) item.append(spoken);
    item.addEventListener("click", () => onSelect(run.run_id));
    row.append(item);

    // Buttons cannot nest inside a <button>, hence the wrapping row rather
    // than appending this into `item` itself.
    if (onDelete && DELETABLE_STATES.has(run.state)) {
      const del = document.createElement("button");
      del.type = "button";
      del.className = "runitem__delete icon-btn";
      // Named by the run it removes. Every button was "Delete", so a screen
      // reader's list of controls held one per run and nothing to tell them
      // apart (2026-11-20). An earlier attempt shares its topic with the row
      // above it and is told apart by how it ended.
      const topic = run.topic || run.run_id;
      const short = topic.length > DELETE_NAME_LIMIT ? `${topic.slice(0, DELETE_NAME_LIMIT - 1).trimEnd()}…` : topic;
      const namedTopic = earlier ? `${short} — ${label.textContent}` : started ? `${short} · ${started}` : short;
      const named = t("delete_run_named").replace("{topic}", namedTopic);
      del.setAttribute("aria-label", named);
      del.title = named;
      del.innerHTML = TRASH_ICON;
      del.addEventListener("click", (e) => {
        e.stopPropagation();
        onDelete(run.run_id, subject);
      });
      row.append(del);
    }
    return row;
  };

  for (const name of GROUP_ORDER) {
    const entries = groups.get(name);
    if (!entries.length) continue;

    const heading = document.createElement("div");
    heading.className = "runlist__group";
    heading.textContent = t(`group_${name.toLowerCase()}`);
    container.append(heading);

    for (const { run, earlier } of entries) {
      container.append(rowFor(run, { group: name }));
      if (!earlier.length) continue;
      // Folded by default: the newest run is the one to open. Open when the
      // run on screen is one of the folded ones, so the row that is current
      // is never out of sight.
      const fold = document.createElement("details");
      fold.className = "runitem-earlier";
      fold.open = earlier.some((older) => older.run_id === activeId);
      const summary = document.createElement("summary");
      summary.className = "runitem-earlier__summary";
      summary.textContent = earlier.length === 1 ? t("runs_earlier_one")
        : t("runs_earlier_many").replace("{count}", String(earlier.length));
      fold.append(summary);
      for (const older of earlier) fold.append(rowFor(older, { earlier: true }));
      container.append(fold);
    }
  }
}

/* How much of the history the rail shows, and what it is filtered by.
 *
 * The list used to stop at the newest fifty with no way past them. It now
 * grows a page at a time, and a search box filters it. The filter runs in
 * the page: a topic can be an unpublished idea, and words sent as a query
 * string would be written to the server's access log, so they are never
 * sent. Searching therefore needs the history loaded, and loads it, up to
 * a bound that is said on screen when a history is longer than it.
 */
const PAGE = 50;          // what the rail shows at first, and each "show more" adds
const FETCH_MAX = 200;    // the most one request may ask for
const SEARCH_CAP = 1000;  // the most a search loads
const SEARCH_FROM = 8;    // below this a search box is clutter

let wanted = PAGE;
let query = "";
// New input stays pending until its debounced setQuery call. Reads may repaint
// the list in that window, but must not announce their old search result.
let inputPending = false;

export function setQuery(text) {
  query = String(text ?? "").trim();
  inputPending = false;
}
export function showMore() { wanted += PAGE; }
export function resetView() {
  wanted = PAGE;
  query = "";
  inputPending = false;
  clearSearchAnnouncement();
}
export const matches = (run, text, prepared = null) => {
  const plainNeedle = prepared?.plainNeedle ?? String(text ?? "").toLocaleLowerCase();
  const foldedNeedle = prepared?.foldedNeedle ?? topicKey(text);
  // Punctuation-only input folds to empty. Fall back to the literal lowercase
  // search so it cannot silently match every topic.
  const topic = String(run.topic ?? "");
  const topicMatches = foldedNeedle
    ? topicKey(topic).includes(foldedNeedle)
    : topic.toLocaleLowerCase().includes(plainNeedle);
  return topicMatches || [run.owner_label, run.run_id]
    .some((value) => String(value ?? "").toLocaleLowerCase().includes(plainNeedle));
};

let announcedSearchQuery = null;
let announcedSearchText = null;
let pendingSearchAnnouncement = null;

function cancelPendingSearchAnnouncement() {
  if (pendingSearchAnnouncement !== null) clearTimeout(pendingSearchAnnouncement);
  pendingSearchAnnouncement = null;
}

export function cancelSearchAnnouncement() {
  inputPending = true;
  // A cancelled delayed write left the region empty, so that result was never
  // said: forget it, or returning to the same query would stay silent.
  if (pendingSearchAnnouncement !== null) {
    announcedSearchQuery = null;
    announcedSearchText = null;
  }
  cancelPendingSearchAnnouncement();
}

function clearSearchAnnouncement() {
  cancelPendingSearchAnnouncement();
  announcedSearchQuery = null;
  announcedSearchText = null;
  const status = document.querySelector("#run-search-status");
  if (!status) return;
  status.textContent = "";
}

function announceSearch(searchQuery, count, extraKey = null, extraCount = null) {
  if (inputPending) return;
  const status = document.querySelector("#run-search-status");
  if (!status) return;
  const result = count === 0 ? t("runs_no_match")
    : count === 1 ? t("runs_match_one")
      : t("runs_match_many").replace("{count}", String(count));
  const extra = extraKey ? t(extraKey).replace("{count}", String(extraCount ?? "")) : "";
  const message = count === 0 && extraKey === "runs_search_incomplete" ? extra
    : extra ? t("runs_match_with_note").replace("{result}", result).replace("{note}", extra) : result;
  if (announcedSearchQuery === searchQuery && announcedSearchText === message) return;

  const repeatsTextForNewQuery = announcedSearchQuery !== null
    && announcedSearchQuery !== searchQuery && announcedSearchText === message;
  cancelPendingSearchAnnouncement();
  announcedSearchQuery = searchQuery;
  announcedSearchText = message;
  if (!repeatsTextForNewQuery) {
    status.textContent = message;
    return;
  }

  // Assistive technology can ignore a rewrite to identical text. Empty the
  // live region first, then restore it in a later task so the new query speaks.
  status.textContent = "";
  pendingSearchAnnouncement = setTimeout(() => {
    pendingSearchAnnouncement = null;
    if (announcedSearchQuery === searchQuery && announcedSearchText === message) {
      status.textContent = message;
    }
  }, 100);
}

/* The first page, asked for before the rail is drawn: while the boot's
 * access check is still out (app.js startBootReads), since the list is asked
 * with the identity stored in this page whatever the check says, and the
 * check decides only whether the reply is drawn. It was asked after the check
 * until 2026-11-28, one round trip later (tests/test_boot_loading.py).
 *
 * The next refresh draws it only for the page it asked for and the identity
 * it was asked with; otherwise it is dropped and the page asked again, so a
 * reply cannot cross a sign-in, a sign-out or a search. app.js drops it when
 * the boot stops at the sign-in card, which may stay open for minutes. */
let early = null;

export function prefetch() {
  const limit = Math.min(wanted, FETCH_MAX);
  const reply = api.listRuns(limit);
  reply.catch(() => {});  // read by the refresh that takes it, or by nobody
  early = { limit, session: api.getSessionToken(), code: api.getAccessCode(), reply };
}

export function forgetPrefetch() { early = null; }

function takeEarly(limit) {
  const taken = early;
  early = null;
  if (!taken || taken.limit !== limit) return null;
  if (taken.session !== api.getSessionToken() || taken.code !== api.getAccessCode()) return null;
  return taken.reply;
}

/* The newest `count` runs. One request, exactly as before, unless more than
 * a request's worth is wanted. A run that starts between two requests moves
 * every later one down a place, so a repeat is dropped rather than shown twice.
 * During a search, a run deleted from an earlier page pulls later runs backward
 * across the boundary just read; when a later page reports a smaller total,
 * recover the shifted slice in a bounded number of requests, or mark the
 * search incomplete if the reported total changes again during recovery. */
async function load(count, { recoverShrink = false } = {}) {
  const limit = Math.min(count, FETCH_MAX);
  const first = await (takeEarly(limit) ?? api.listRuns(limit));
  const runs = [...(first?.runs ?? [])];
  let total = Number.isFinite(first?.total) ? first.total : runs.length;
  const seen = new Set(runs.map((run) => run.run_id));
  const add = (batch) => {
    for (const run of batch) {
      if (!seen.has(run.run_id)) { seen.add(run.run_id); runs.push(run); }
    }
  };
  let offset = runs.length;
  let recovered = false;
  let incomplete = false;
  while (offset < Math.min(count, total)) {
    const pageOffset = offset;
    const next = await api.listRuns(Math.min(FETCH_MAX, count - offset), pageOffset);
    const nextRuns = next?.runs ?? [];
    const nextTotal = Number.isFinite(next?.total) ? next.total : total;

    if (recoverShrink && nextTotal < total) {
      const drop = total - nextTotal;
      total = nextTotal;
      if (recovered) {
        add(nextRuns);
        incomplete = true;
        break;
      }
      recovered = true;
      let gapOffset = Math.max(0, pageOffset - drop);
      const gapEnd = Math.min(pageOffset, total);
      while (gapOffset < gapEnd) {
        const rec = await api.listRuns(Math.min(FETCH_MAX, gapEnd - gapOffset), gapOffset);
        const recRuns = rec?.runs ?? [];
        const recTotal = Number.isFinite(rec?.total) ? rec.total : total;
        add(recRuns);
        if (recTotal !== total) {
          total = recTotal;
          incomplete = true;
          break;
        }
        if (!recRuns.length) break;
        gapOffset += recRuns.length;
      }
      add(nextRuns);
      offset += nextRuns.length;
      if (incomplete) break;
      continue;
    }

    if (!nextRuns.length) break;
    add(nextRuns);
    offset += nextRuns.length;
  }
  // What the caller's own account has going, as the newest reply says it.
  return {
    runs,
    total,
    incomplete,
    activity: { activeRuns: first?.active_runs ?? [], atCapacity: first?.at_capacity === true },
  };
}

/* The run buttons a reader can reach, in list order: a folded chain's only
 * while its fold is open. */
const reachable = (container) => [...container.children].flatMap((node) => {
  if (node.className === "runitem-row") return [node.children[0]];
  if (node.className === "runitem-earlier" && node.open) return [...node.children].slice(1).map((row) => row.children[0]);
  return [];
});

export async function refresh(container, {
  activeId, onSelect, onDelete, onChange = () => {}, isCurrent = () => true, onActivity = () => {},
}) {
  const requestedQuery = query;
  const plainNeedle = requestedQuery.toLocaleLowerCase();
  const foldedNeedle = topicKey(requestedQuery);
  const preparedNeedles = { plainNeedle, foldedNeedle };
  try {
    const searching = Boolean(requestedQuery);
    const { runs, total, incomplete, activity } = await load(
      searching ? SEARCH_CAP : wanted,
      { recoverShrink: searching },
    );
    // A cancelled fetch is only an optimization; a late successful response
    // must independently prove it still belongs to this view and identity.
    if (!isCurrent()) return null;
    // Whether the account has a run going rides on the list (GET /api/runs):
    // handed on before the rows are drawn, so a list that fails to draw
    // cannot leave the composer saying the opposite of the server.
    onActivity(activity);
    const shown = searching ? runs.filter((run) => matches(run, requestedQuery, preparedNeedles)) : runs;
    // Drawing the list again removes the "show more" button, and focus on it
    // fell to the page: a keyboard reader had to find the list again. Read
    // before the redraw, so focus anywhere else is left where it is.
    const focused = document.activeElement;
    const fromMore = focused?.className === "runlist__more" && container.contains(focused);
    const before = new Set(fromMore ? reachable(container).map((item) => item.dataset.runId) : []);
    let more = null;
    if (searching && incomplete && !shown.length) {
      container.innerHTML = "";
      container.dataset.state = "shown";
      drawnQueries.set(container, plainNeedle);
    } else {
      render(container, shown, {
        activeId, onSelect, onDelete, emptyKey: searching ? "runs_no_match" : "no_runs", drawnQuery: plainNeedle,
      });
    }
    const box = document.querySelector("#run-search");
    if (box) box.hidden = !searching && total < SEARCH_FROM;
    if (searching && incomplete) {
      const note = document.createElement("div");
      note.className = shown.length ? "runlist__note runlist__incomplete" : "runlist__empty runlist__failed";
      const line = document.createElement("span");
      line.textContent = t("runs_search_incomplete");
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "runlist__retry";
      retry.textContent = t("runs_retry");
      retry.addEventListener("click", () => {
        clearSearchAnnouncement();
        onChange();
      });
      note.append(line, retry);
      container.append(note);
    } else if (searching && total > runs.length) {
      const note = document.createElement("div");
      note.className = "runlist__note";
      note.textContent = t("runs_search_capped").replace("{count}", String(runs.length));
      container.append(note);
    } else if (!searching && runs.length < total) {
      more = document.createElement("button");
      more.type = "button";
      more.className = "runlist__more";
      more.textContent = t("runs_show_more").replace("{left}", String(total - runs.length));
      more.addEventListener("click", () => { showMore(); onChange(); });
      container.append(more);
    }
    if (searching) {
      announceSearch(
        plainNeedle,
        shown.length,
        incomplete ? "runs_search_incomplete" : total > runs.length ? "runs_search_capped" : null,
        runs.length,
      );
    } else {
      clearSearchAnnouncement();
    }
    // It goes to the first run the redraw added; with none, to the new button,
    // or past the last page to the last run. A failed read redraws nothing, so
    // focus stays on the button it was on (the catch below).
    if (fromMore) {
      const items = reachable(container);
      (items.find((item) => !before.has(item.dataset.runId)) ?? more ?? items.at(-1))?.focus();
    }
    return runs;
  } catch {
    // Keep rows only when they belong under the words now in the search box;
    // rows drawn for another search would otherwise be mislabeled. A rail that
    // has drawn none yet says the history could not be read, while a late
    // failure for an older query or identity paints nothing.
    if (isCurrent()) {
      clearSearchAnnouncement();
      if (container.dataset.state !== "shown"
          || (requestedQuery === query && (drawnQueries.get(container) ?? "") !== plainNeedle)) {
        unread(container, onChange);
      }
    }
    return null;
  }
}
