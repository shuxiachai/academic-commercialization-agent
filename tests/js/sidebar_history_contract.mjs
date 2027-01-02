// The run list beyond its first page, and its search box.
//
// Runs the shipped sidebar.js against a fake history and records every
// request it makes. What matters most here is what is NOT in those requests:
// the words typed into the search box.
import assert from "node:assert/strict";
import fs from "node:fs";

process.env.TZ = "UTC";

// sidebar.js imports markTopicLanguage from topic.js and deletion from run.js;
// the shipped helpers are put in front of it, as the imports would provide them.
const read = (name) => fs.readFileSync(new URL(`../../web/static/js/${name}`, import.meta.url), "utf8")
  .replace(/^import .*;\r?\n/gm, "").replace(/export /g, "");
const source = `${read("run.js")}\n${read("topic.js")}\n${read("sidebar.js")}`;

class Element {
  constructor() { Object.assign(this, { children: [], dataset: {}, hidden: false, textContent: "", listeners: {} }); }
  // Focus on a node the redraw removes falls to the page, as in a browser.
  set innerHTML(_value) {
    if (page.activeElement !== this && this.contains(page.activeElement)) page.activeElement = page.body;
    this.children = [];
  }
  append(...nodes) {
    for (const node of nodes) if (node instanceof Element) node.parentElement = this;
    this.children.push(...nodes);
  }
  get classList() { return { contains: (name) => String(this.className ?? "").split(" ").includes(name) }; }
  closest(selector) {
    for (let node = this; node; node = node.parentElement) if (node.classList.contains(selector.slice(1))) return node;
    return null;
  }
  querySelector(selector) { return flat(this).slice(1).find((node) => node.classList?.contains(selector.slice(1))) ?? null; }
  setAttribute(name, value) { (this.attributes ??= {})[name] = String(value); }
  removeAttribute(name) { if (name === "lang") delete this.lang; else delete this.attributes?.[name]; }
  addEventListener(name, handler) { this.listeners[name] = handler; }
  contains(node) { return flat(this).includes(node); }
  querySelectorAll(selector) {
    assert.equal(selector, "[data-delete-run]");
    return flat(this).filter(node => node.dataset.deleteRun);
  }
  focus() { page.activeElement = this; }
}
// What has focus, for the scenarios that read it (show_more_focus, row_focus).
const page = { activeElement: null, body: { dataset: {} } };

function harness(history, words = null) {
  const requests = [];
  const box = new Element();
  box.hidden = true;
  const status = new Element();
  const api = { listRuns: async (limit = 50, offset = 0) => {
    requests.push({ limit, offset });
    return { runs: history.slice(offset, offset + limit), total: history.length };
  } };
  const document = {
    createElement: () => new Element(),
    querySelector: (selector) => (selector === "#run-search" ? box : selector === "#run-search-status" ? status : null),
  };
  const t = (key) => (words && Object.hasOwn(words, key) ? words[key] : key);
  const module = new Function("api", "t", "locale", "document",
    `${source}; return { render, refresh, setQuery, showMore, resetView, matches, grouped, paintDeleting };`)(api, t, () => "en-GB", document);
  const list = new Element();
  const shown = () => list.children.filter((node) => node.className === "runitem-row")
    .map((row) => row.children[0].dataset.runId);
  const refresh = (options = {}) => module.refresh(list, { onSelect() {}, ...options });
  return { ...module, requests, box, status, list, shown, refresh };
}

const run = (index, topic = `topic ${index}`) => ({
  run_id: `run-${String(index).padStart(4, "0")}`, topic, state: "completed", started_at: "2026-01-01T00:00:00Z" });
const many = (count) => Array.from({ length: count }, (_, index) => run(index));

const scenarios = {
  async deleting() {
    // A pending delete must remain visible after a list redraw, and must
    // not lock another row or erase the button's topic when it settles.
    const history = many(2), deleting = new Set([history[0].run_id]);
    const h = harness(history);
    const buttons = () => h.list.querySelectorAll('[data-delete-run]');
    await h.refresh({ onDelete() {}, deleting });
    const [pending, idle] = buttons();
    assert.equal(pending.textContent, 'deleting_run');
    assert.equal(pending.attributes['aria-disabled'], 'true');
    assert.equal(pending.attributes['aria-busy'], 'true');
    assert.match(pending.attributes['aria-label'], /deleting_run.*topic 0/);
    assert.equal(idle.attributes['aria-disabled'], 'false');
    await h.refresh({ onDelete() {}, deleting });
    assert.notEqual(buttons()[0], pending);
    assert.equal(buttons()[0].attributes['aria-disabled'], 'true', 'A redraw preserves pending deletion');
    deleting.clear();
    h.paintDeleting(h.list, deleting);
    assert.equal(buttons()[0].attributes['aria-disabled'], 'false');
    assert.equal(buttons()[0].attributes['aria-busy'], 'false');
    assert.equal(buttons()[0].className, 'runitem__delete icon-btn');
    assert.equal(buttons()[0].attributes['aria-label'], 'delete_run_named');
    // A click can mark an already drawn row pending without reading again.
    deleting.add(history[1].run_id);
    h.paintDeleting(h.list, deleting);
    assert.equal(buttons()[0].attributes['aria-disabled'], 'false');
    assert.equal(buttons()[1].attributes['aria-disabled'], 'true');
  },
  // A run's state was a coloured dot and nothing else: no word for a screen
  // reader, none for a reader who cannot tell red from green.
  // A topic is read in its own language where its characters settle one
  // (topic.js topicLanguage); a run id shown for a missing topic is not.
  async topic_language() {
    const history = [run(0, "钙钛矿太阳能电池的商业化"), run(1, "Perovskite solar cells"),
      run(2, "ペロブスカイト太陽電池"), { ...run(3), topic: "" }];
    const h = harness(history);
    await h.refresh();
    const labels = h.list.children.filter((node) => node.className === "runitem-row")
      .map((row) => flat(row).find((node) => node.className === "runitem__label"));
    assert.deepEqual(labels.map((label) => label.textContent), [history[0].topic, history[1].topic,
      history[2].topic, "run-0003"]);
    assert.deepEqual(labels.map((label) => label.lang), ["zh", undefined, "ja", undefined]);
    assert.ok(labels.every((label) => label.dir === "auto"), "lang sits beside dir, which stays");
    // A folded earlier attempt says its state in the interface's language,
    // so it keeps the interface's lang even when the topic is Chinese.
    const parent = { ...run(4, history[0].topic), state: "failed", duration: "33s" };
    const chain = harness([{ ...run(5, history[0].topic), resumed_from: parent.run_id }, parent]);
    await chain.refresh();
    const marked = (row) => flat(row).find((node) => node.className === "runitem__label").lang;
    const rows = flat(chain.list).filter((node) => node.className?.startsWith?.("runitem-row"));
    assert.deepEqual(rows.map((row) => [row.className, marked(row)]),
      [["runitem-row", "zh"], ["runitem-row runitem-row--earlier", undefined]]);
  },
  // Only a run in its last 14 days carries its date, in the row's own text.
  async deletion_marks() {
    const inDays = (days) => new Date(Date.now() + days * 86_400_000).toISOString();
    const history = [{ ...run(0), deletes_after: inDays(80) }, { ...run(1), deletes_after: inDays(10) },
      { ...run(2), deletes_after: null }, { ...run(3), state: "running", deletes_after: inDays(10) },
      { ...run(4), state: "unknown", deletes_after: inDays(10) }];
    const h = harness(history, { run_row_deleted_after: "Deleted after {date}" });
    await h.refresh();
    const marks = h.list.children.filter((node) => node.className === "runitem-row")
      .map((row) => flat(row.children[0]).find((node) => node.className === "runitem__expiry")?.textContent);
    const date = new Date(inDays(10)).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
    assert.deepEqual(marks, [undefined, `Deleted after ${date}`, undefined, undefined, `Deleted after ${date}`]);
    // An unknown run's row is named by its label, so the label says it as well.
    const unknown = flat(h.list).find((node) => node.dataset.runId === "run-0004");
    assert.ok(unknown.attributes["aria-label"].endsWith(`Deleted after ${date}`));
  },
  // Which access token started a run, under its topic (#1814).
  async started_by_token() {
    const soon = new Date(Date.now() + 10 * 86_400_000).toISOString();
    const older = { ...run(3), state: "failed", started_by_token: "first try" };
    const history = [{ ...run(0), started_by_token: "nightly <b>scan</b> $&" }, run(1),
      { ...run(2), state: "unknown", started_by_token: "nightly", deletes_after: soon },
      { ...run(4), resumed_from: older.run_id, started_by_token: null }, older];
    const h = harness(history, { run_row_started_by_token: "Started by the token “{name}”",
      run_row_deleted_after: "Deleted after {date}" });
    await h.refresh();
    const item = (index) => flat(h.list).find((node) => node.dataset.runId === run(index).run_id);
    const line = (index) => flat(item(index)).find((node) => node.className === "runitem__token");
    assert.equal(line(0).textContent, "Started by the token “nightly <b>scan</b> $&”", "The name is shown as typed");
    assert.equal(line(0).dir, "auto");
    assert.equal(line(1), undefined, "A run nobody's token started has no such line");
    assert.equal(line(4), undefined, "A resumed run says who resumed it...");
    assert.equal(line(3).textContent, "Started by the token “first try”", "...and the one below it who started that");
    // The label replaces the row's text, so it says both lines.
    assert.match(item(2).attributes["aria-label"],
      /^topic 2 — run_state_unknown — Started by the token “nightly” — Deleted after \d/);
    assert.equal(item(0).attributes?.["aria-label"], undefined);
  },
  async states() {
    const states = ["running", "completed", "failed", "cancelled", "timeout"];
    const history = states.map((state, index) => ({ ...run(index, `topic ${state}`), state }));
    history.push({ ...run(9, "topic unknown"), state: "unknown" });
    history.push({ ...run(10, "topic owned"), state: "failed", owner_label: "team" });
    const h = harness(history);
    await h.refresh();
    const items = h.list.children.filter((node) => node.className === "runitem-row").map((row) => row.children[0]);
    assert.equal(items.length, history.length);
    const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
    const part = (item, name) => flat(item).find((node) => node.className === name);
    for (const item of items) {
      assert.equal(part(item, "runitem__label").dir, "auto", "A right-to-left topic lays out in its own direction");
    }
    for (const [index, state] of states.entries()) {
      const item = items[index];
      const dot = part(item, "runitem__state"), spoken = part(item, "visually-hidden");
      assert.equal(dot.dataset.state, state);
      assert.equal(dot.title, `run_state_${state}`, "The word, on the dot, for a pointer");
      assert.ok(spoken, `${state} has a word for a screen reader`);
      assert.equal(spoken.textContent, ` \u2014 run_state_${state}`, "After the topic, as the unknown state reads");
      assert.equal(item.children.at(-1), spoken, "Read after the topic");
      assert.equal(item.attributes?.["aria-label"], undefined, "The topic stays the button's own text");
      assert.equal(item.title, `topic ${state}`, "The tooltip stays the topic, which the rail cuts short");
    }
    // The state nobody could read keeps the sentence it already had, and gets no second word.
    const unknown = items[5];
    assert.equal(unknown.attributes["aria-label"], "topic unknown \u2014 run_state_unknown");
    assert.equal(part(unknown, "visually-hidden"), undefined);
    // An administrator's row carries the owner too; the word still comes last.
    const owned = items[6];
    assert.equal(part(owned, "runitem__owner").textContent, "team");
    assert.equal(owned.children.at(-1).textContent, " \u2014 run_state_failed");
  },
  async first_page() {
    const h = harness(many(130));
    await h.refresh();
    assert.deepEqual(h.requests, [{ limit: 50, offset: 0 }], "The first page is the request it always was");
    assert.equal(h.shown().length, 50);
    const more = h.list.children.at(-1);
    assert.equal(more.className, "runlist__more");
    assert.equal(more.textContent, "runs_show_more");
    assert.equal(h.box.hidden, false);
    // Each click adds a page, in one request while one request can hold it.
    let changed = 0;
    await h.refresh({ onChange: () => { changed++; } });
    h.list.children.at(-1).listeners.click();
    assert.equal(changed, 1);
    h.requests.length = 0;
    await h.refresh();
    assert.deepEqual(h.requests, [{ limit: 100, offset: 0 }]);
    assert.equal(h.shown().length, 100);
    h.showMore();
    h.requests.length = 0;
    await h.refresh();
    assert.equal(h.shown().length, 130);
    assert.notEqual(h.list.children.at(-1).className, "runlist__more", "Nothing more to show at the end");
  },
  async beyond_one_request() {
    const h = harness(many(450));
    for (let i = 0; i < 6; i++) h.showMore();   // 350 wanted
    await h.refresh();
    assert.deepEqual(h.requests, [{ limit: 200, offset: 0 }, { limit: 150, offset: 200 }]);
    assert.equal(h.shown().length, 350);
  },
  async search() {
    const history = many(450);
    history[7] = run(7, "Hyperloop for freight");
    history[430] = run(430, "a much older HYPERLOOP study");
    const h = harness(history);
    h.setQuery("  hyperloop ");
    await h.refresh();
    // The whole history is loaded and filtered here; the words are never sent.
    assert.deepEqual(h.requests, [{ limit: 200, offset: 0 }, { limit: 200, offset: 200 }, { limit: 200, offset: 400 }]);
    assert.ok(!JSON.stringify(h.requests).toLowerCase().includes("hyperloop"));
    assert.deepEqual(h.shown(), ["run-0007", "run-0430"], "An old run is found, case ignored");
    assert.equal(h.list.children.some((node) => node.className === "runlist__more"), false);
    h.setQuery("nothing like this");
    await h.refresh();
    assert.equal(h.list.children.length, 1);
    assert.equal(h.list.children[0].textContent, "runs_no_match");
    assert.equal(h.box.hidden, false, "The box stays while a search has no result, or it could not be cleared");
    // Clearing the box goes back to where the rail was.
    h.setQuery("");
    h.requests.length = 0;
    await h.refresh();
    assert.deepEqual(h.requests, [{ limit: 50, offset: 0 }]);
    assert.equal(h.shown().length, 50);
  },
  async search_folding_and_status() {
    const history = many(12);
    history[1] = run(1, "Solar cells for roofs");
    history[4] = run(4, "Perovskite solar, cells!");
    history[7] = run(7, "SOLAR thermal storage");
    const words = {
      runs_no_match: "No run matches",
      runs_search_one: "1 run matches",
      runs_search_many: "{count} runs match",
      runs_search_capped: "Searched the {count} most recent runs; older ones are not included.",
      runs_search_incomplete: "The run list changed while searching, so results may be incomplete.",
    };
    const h = harness(history, words);

    // Full-width letters match the same runs as ASCII.
    h.setQuery("ｓｏｌａｒ");
    await h.refresh();
    assert.deepEqual(h.shown(), ["run-0001", "run-0004", "run-0007"]);
    assert.equal(h.status.textContent, "3 runs match");

    // Doubled spaces and punctuation fold like Compare's topicKey().
    h.setQuery("solar  cells");
    await h.refresh();
    assert.deepEqual(h.shown(), ["run-0001", "run-0004"]);
    assert.equal(h.status.textContent, "2 runs match");

    // Short terms should match the topic or account even when they also occur in other ids.
    const id = "20261103T141522Z-3d49abcdef0123456789abcdef015fa3";
    const other = { ...run(0, "Solar cells"), run_id: id };
    for (const term of ["3d", "49", "2026"]) {
      assert.equal(h.matches(other, term), false, term);
      assert.equal(h.matches({ ...other, topic: `Project ${term}` }, term), true);
      assert.equal(h.matches({ ...other, owner_label: `Team ${term}` }, term), true);
    }
    for (const term of ["5FA3", "20261103", id]) {
      assert.equal(h.matches(other, term), true, term);
    }

    // Partial run id still matches and announces the singular form.
    h.setQuery("0007");
    await h.refresh();
    assert.deepEqual(h.shown(), ["run-0007"]);
    assert.equal(h.status.textContent, "1 run matches");

    // No match announces runs_no_match.
    h.setQuery("zzz-nothing");
    await h.refresh();
    assert.deepEqual(h.shown(), []);
    assert.equal(h.status.textContent, "No run matches");

    // Clearing the box clears the status region.
    h.setQuery("");
    await h.refresh();
    assert.equal(h.shown().length, 12);
    assert.equal(h.status.textContent, "");

    // Capped search includes both the match count and the capped note.
    const capped = harness(many(1100), words);
    capped.setQuery("topic 12");
    await capped.refresh();
    assert.ok(capped.status.textContent.includes("runs match"), capped.status.textContent);
    assert.ok(capped.status.textContent.includes("Searched the 1000 most recent runs"), capped.status.textContent);
  },
  async capped() {
    const h = harness(many(1300));
    h.setQuery("topic 12");
    await h.refresh();
    assert.equal(h.requests.length, 5, "A search loads at most a thousand runs");
    assert.equal(h.requests.at(-1).offset, 800);
    const note = h.list.children.at(-1);
    assert.equal(note.className, "runlist__note");
    assert.equal(note.textContent, "runs_search_capped", "A search that did not reach the whole history says so");
  },
  async short_history() {
    const h = harness(many(5));
    await h.refresh();
    assert.equal(h.box.hidden, true, "A handful of runs needs no search box");
    assert.equal(h.shown().length, 5);
    assert.equal(h.list.children.some((node) => node.className === "runlist__more"), false);
    const empty = harness([]);
    await empty.refresh();
    assert.equal(empty.list.children[0].textContent, "no_runs");
  },
  async shifting() {
    // A run starts between two requests and moves every later one down a place.
    const history = many(260);
    const h = harness(history);
    const original = h.requests;
    let calls = 0;
    const real = h.refresh;
    for (let i = 0; i < 5; i++) h.showMore();   // 300 wanted
    const api = { listRuns: async (limit, offset = 0) => {
      original.push({ limit, offset });
      if (calls++ === 1) history.unshift(run(9999, "started just now"));
      return { runs: history.slice(offset, offset + limit), total: history.length };
    } };
    const document = { createElement: () => new Element(), querySelector: () => null };
    const module = new Function("api", "t", "locale", "document", `${source}; return { refresh, showMore };`)(api, (key) => key, () => "en-GB", document);
    for (let i = 0; i < 5; i++) module.showMore();
    await module.refresh(h.list, { onSelect() {} });
    const ids = h.shown();
    assert.equal(new Set(ids).size, ids.length, "No run is listed twice");
    void real;
  },
  async search_shrinking() {
    // 260 runs with the only match just past the first page; deleting one earlier
    // run before the second reply shifts the match into the range already read.
    const history = many(260);
    history[200] = run(200, "Rare hyperloop study");
    const requests = [];
    let calls = 0;
    const m = build({
      listRuns: async (limit = 50, offset = 0) => {
        requests.push({ limit, offset });
        if (calls++ === 1) history.splice(10, 1);
        return { runs: history.slice(offset, offset + limit), total: history.length };
      },
    });
    const list = new Element();
    m.setQuery("hyperloop");
    await m.refresh(list, { onSelect() {} });
    const ids = list.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId);
    assert.deepEqual(ids, ["run-0200"], "The shifted match is found once");
    assert.ok(requests.length <= 3, `Expected bounded reads, got ${requests.length}`);
    assert.ok(!JSON.stringify(requests).toLowerCase().includes("hyperloop"), "Search terms stay in the browser");
    assert.ok(!flat(list).some((node) => node.textContent === "runs_search_incomplete"));
    assert.ok(!flat(list).some((node) => node.textContent === "runs_search_capped"));
  },
  async search_shrinking_incomplete() {
    // When the reported total changes again during the recovery read, stop
    // within bounded reads, say the search is incomplete, and offer a retry.
    const history = many(260);
    history[200] = run(200, "Rare hyperloop study");
    const requests = [];
    let calls = 0;
    const m = build({
      listRuns: async (limit = 50, offset = 0) => {
        requests.push({ limit, offset });
        if (calls === 1) history.splice(10, 1);
        if (calls === 2) history.splice(20, 1);
        calls += 1;
        return { runs: history.slice(offset, offset + limit), total: history.length };
      },
    });
    const list = new Element();
    let retried = 0;
    const options = { onSelect() {}, onChange: () => { retried += 1; } };
    m.setQuery("hyperloop");
    await m.refresh(list, options);
    assert.ok(requests.length <= 4, `Expected bounded reads, got ${requests.length}`);
    assert.ok(!JSON.stringify(requests).toLowerCase().includes("hyperloop"), "Search terms stay in the browser");
    assert.ok(!flat(list).some((node) => node.textContent === "runs_no_match"), "Incomplete is not empty");
    const notice = list.children.find((node) => node.attributes?.role === "status");
    assert.ok(notice, "Incomplete search notice is rendered with role=status");
    assert.equal(notice.children[0].textContent, "runs_search_incomplete");
    const retry = notice.children[1];
    assert.equal(retry.className, "runlist__retry");
    assert.equal(retry.textContent, "runs_retry");
    retry.listeners.click();
    assert.equal(retried, 1, "Retry button triggers a fresh search");
    // Once stable, the retry finds the run cleanly without an incomplete note.
    await m.refresh(list, options);
    const ids = list.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId);
    assert.deepEqual(ids, ["run-0200"]);
    assert.ok(!flat(list).some((node) => node.textContent === "runs_search_incomplete"));

    // Partial matches found before the instability stay visible above the notice.
    const partialHistory = many(260);
    partialHistory[5] = run(5, "Early hyperloop note");
    partialHistory[200] = run(200, "Later hyperloop study");
    let partialCalls = 0;
    const m2 = build({
      listRuns: async (limit = 50, offset = 0) => {
        if (partialCalls === 1) partialHistory.splice(10, 1);
        if (partialCalls === 2) partialHistory.splice(20, 1);
        partialCalls += 1;
        return { runs: partialHistory.slice(offset, offset + limit), total: partialHistory.length };
      },
    });
    const list2 = new Element();
    m2.setQuery("hyperloop");
    await m2.refresh(list2, { onSelect() {}, onChange() {} });
    const partialIds = list2.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId);
    assert.deepEqual(partialIds, ["run-0005"]);
    const tail = list2.children.at(-1);
    assert.equal(tail.className, "runlist__note runlist__incomplete");
    assert.equal(tail.children[0].textContent, "runs_search_incomplete");
    assert.equal(tail.children[1].className, "runlist__retry");
  },
  // A resumed run and the run it continues were two rows with one name, one
  // failed and one completed, and nothing to say which led to which.
  async resumed() {
    const parent = { ...run(1, "sodium-ion storage"), state: "failed", duration: "25m 31s" };
    const child = { ...run(3, "sodium-ion storage"), resumed_from: parent.run_id, duration: "3m 48s" };
    const other = run(2, "something else");
    const h = harness([child, other, parent]);
    const opened = [];
    await h.refresh({ onSelect: (id) => opened.push(id), onDelete() {} });
    assert.deepEqual(h.shown(), [child.run_id, other.run_id], "The run that was continued has no row of its own");
    const [first, fold, second] = h.list.children.filter((node) => node.className !== "runlist__group");
    assert.equal(first.children[0].dataset.runId, child.run_id);
    assert.equal(fold.className, "runitem-earlier", "Directly under the run that continued it");
    assert.equal(second.children[0].dataset.runId, other.run_id);
    assert.equal(fold.open, false, "Folded: the newest run is the one to open");
    const [summary, row] = fold.children;
    assert.equal(summary.textContent, "runs_earlier_one");
    assert.equal(row.className, "runitem-row runitem-row--earlier");
    const item = row.children[0];
    assert.equal(item.dataset.runId, parent.run_id, "Still a row that opens the earlier run");
    const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
    const label = flat(item).find((node) => node.className === "runitem__label");
    // Named by how it ended and how long it ran: its topic is the row above's.
    assert.equal(label.textContent, "run_earlier_row");
    assert.equal(flat(item).find((node) => node.className === "runitem__state").dataset.state, "failed");
    assert.equal(item.title, "sodium-ion storage", "The tooltip stays the topic");
    assert.ok(row.children[1], "It can still be deleted on its own");
    item.listeners.click();
    assert.deepEqual(opened, [parent.run_id]);
    // Opened from a link or the fold: the row on screen is never out of sight.
    const again = harness([child, other, parent]);
    await again.refresh({ activeId: parent.run_id });
    assert.equal(again.list.children.find((node) => node.className === "runitem-earlier").open, true);
    assert.equal(again.list.children.find((node) => node.className === "runitem-earlier")
      .children[1].children[0].attributes["aria-current"], "true");
  },
  async chains() {
    const h = harness([]);
    const ids = (entries) => entries.map(({ run: top, earlier }) => [top.run_id, earlier.map((older) => older.run_id)]);
    const r = (id, from) => ({ run_id: id, resumed_from: from ?? null });
    // A resume of a resume: one row, the two it continues under it, nearest first.
    assert.deepEqual(ids(h.grouped([r("c", "b"), r("b", "a"), r("a")])), [["c", ["b", "a"]]]);
    // The run it continues is on a page not loaded yet: nothing to fold, nothing lost.
    assert.deepEqual(ids(h.grouped([r("c", "gone"), r("x")])), [["c", []], ["x", []]]);
    // Resumed twice: the earlier run goes under the newest resume, and the older resume keeps its row.
    assert.deepEqual(ids(h.grouped([r("c2", "a"), r("c1", "a"), r("a")])), [["c2", ["a"]], ["c1", []]]);
    // Runs that are no resume are untouched, in the order given.
    assert.deepEqual(ids(h.grouped([r("z"), r("y"), r("x")])), [["z", []], ["y", []], ["x", []]]);
    // A record naming itself, or two naming each other, folds nothing twice and never loops.
    assert.deepEqual(ids(h.grouped([r("s", "s")])), [["s", []]]);
    assert.deepEqual(ids(h.grouped([r("p", "q"), r("q", "p")])), [["p", ["q"]]]);
    // More than one earlier run is counted in the fold's line.
    const three = [{ ...run(3), resumed_from: "run-0002" }, { ...run(2), resumed_from: "run-0001", state: "failed" },
                   { ...run(1), state: "failed" }];
    const drawn = harness(three);
    await drawn.refresh();
    const fold = drawn.list.children.find((node) => node.className === "runitem-earlier");
    assert.equal(fold.children[0].textContent, "runs_earlier_many");
    assert.equal(fold.children.length, 3);
    // A search still finds both: they share the topic, and the fold holds the earlier one.
    const searched = harness([{ ...run(3, "sodium"), resumed_from: "run-0001" }, run(2, "other"), { ...run(1, "sodium"), state: "failed" }]);
    searched.setQuery("sodium");
    await searched.refresh();
    assert.deepEqual(searched.shown(), ["run-0003"]);
    assert.ok(searched.list.children.find((node) => node.className === "runitem-earlier"));
  },
  async reset() {
    const h = harness(many(130));
    h.showMore(); h.setQuery("topic 1");
    h.resetView();
    await h.refresh();
    assert.deepEqual(h.requests, [{ limit: 50, offset: 0 }], "A new identity starts from the first page, unfiltered");
    assert.equal(h.matches({ topic: "Hyperloop", owner_label: "for-alice", run_id: "r1" }, "alice"), true);
    assert.equal(h.matches({ topic: null, run_id: "r1" }, "zzz"), false);
  },
  // Every row's delete button was named "Delete": a screen reader's list of
  // controls held one per run and nothing to tell them apart (2026-11-20).
  async delete_names() {
    const words = { delete_run: "Delete", delete_run_named: "Delete: {topic}", run_state_failed: "Failed",
                    run_earlier_row: "{state} after {duration}", run_lasted_minutes: "{m}m {ss}s" };
    const long = "solid-state lithium-metal batteries for electric aircraft with a very long topic indeed";
    const parent = { ...run(1, "sodium-ion storage"), state: "failed", duration: "25m 31s" };
    const child = { ...run(3, "sodium-ion storage"), resumed_from: parent.run_id };
    const h = harness([child, { ...run(2, long), state: "failed" }, { ...run(4, ""), state: "completed" }, parent], words);
    await h.refresh({ onDelete() {} });
    const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
    const buttons = flat(h.list).filter((node) => node.className === "runitem__delete icon-btn");
    const names = buttons.map((node) => node.attributes["aria-label"]);
    assert.deepEqual(names, [
      "Delete: sodium-ion storage",
      "Delete: sodium-ion storage — Failed after 25m 31s",
      `Delete: ${long.slice(0, 59).trimEnd()}…`,
      "Delete: run-0004",
    ], "the topic says which run; an earlier attempt also says how it ended; a long topic is cut");
    assert.equal(new Set(names).size, names.length, "no two buttons share a name");
    assert.deepEqual(buttons.map((node) => node.title), names);
  },
  async same_topic() {
    const words = { delete_run_named: "Delete: {topic}", run_state_failed: "Failed",
                    run_earlier_row: "{state} after {duration}", run_lasted_minutes: "{m}m {ss}s" };
    const start = new Date();
    start.setUTCHours(0, 0, 0, 0);
    const at = (daysAgo, hours, minutes) => new Date(start.getTime() - daysAgo * 86_400_000
      + hours * 3_600_000 + minutes * 60_000).toISOString();
    const time = (stamp) => new Date(stamp).toLocaleTimeString("en-GB", {
      hour: "2-digit", minute: "2-digit", timeZone: "UTC",
    });
    const dateTime = (stamp) => `${new Date(stamp).toLocaleDateString("en-GB", {
      year: "numeric", month: "short", day: "numeric", timeZone: "UTC",
    })} · ${time(stamp)}`;
    const todayEarly = { ...run(10, " Perovskite tandem solar cells "), started_at: at(0, 1, 10) };
    const todayLate = { ...run(11, "perovskite TANDEM solar cells"), started_at: at(0, 4, 5), owner_label: "team" };
    const yesterdayEarly = { ...run(12, "Sodium storage"), started_at: at(1, 2, 20) };
    const yesterdayLate = { ...run(13, " sodium STORAGE "), started_at: at(1, 5, 45) };
    const earlierEarly = { ...run(14, "Carbon capture"), started_at: at(3, 6, 15) };
    const earlierLate = { ...run(15, "carbon capture"), started_at: at(2, 8, 35) };
    const single = { ...run(16, "Only once"), started_at: at(0, 9, 0) };
    const invalid = { ...run(19, "Invalid date"), started_at: "not-a-date" };
    const validPeer = { ...run(20, "invalid DATE"), started_at: at(4, 7, 25) };
    const parent = { ...run(17, "Resumed topic"), state: "failed", duration: "25m 31s", started_at: at(0, 10, 0) };
    const child = { ...run(18, "resumed topic"), resumed_from: parent.run_id, started_at: at(0, 11, 0) };
    const unknownEarly = { ...run(21, "Unread status"), state: "unknown", started_at: at(0, 2, 30) };
    const unknownLate = { ...run(22, "unread status"), state: "unknown", started_at: at(0, 3, 40) };
    const deleted = [];
    const history = [child, single, todayLate, todayEarly, yesterdayLate, yesterdayEarly,
      earlierLate, earlierEarly, invalid, validPeer, parent, unknownLate, unknownEarly];
    const h = harness(history, words);
    await h.refresh({ onDelete: (...args) => deleted.push(args) });
    const rows = new Map(flat(h.list).filter((node) => node.className?.startsWith("runitem-row"))
      .map((row) => [row.children[0].dataset.runId, row]));
    const part = (id, name) => flat(rows.get(id).children[0]).find((node) => node.className === name);

    assert.equal(part(todayEarly.run_id, "runitem__time").textContent, time(todayEarly.started_at));
    assert.equal(part(todayLate.run_id, "runitem__time").textContent, time(todayLate.started_at));
    assert.equal(part(todayLate.run_id, "runitem__owner").textContent, "team", "The admin badge stays");
    assert.equal(part(yesterdayEarly.run_id, "runitem__time").textContent, time(yesterdayEarly.started_at));
    assert.equal(part(yesterdayLate.run_id, "runitem__time").textContent, time(yesterdayLate.started_at));
    assert.equal(part(earlierEarly.run_id, "runitem__time").textContent, dateTime(earlierEarly.started_at));
    assert.equal(part(earlierLate.run_id, "runitem__time").textContent, dateTime(earlierLate.started_at));
    assert.equal(part(invalid.run_id, "runitem__time"), undefined, "An unreadable start does not invent a time");
    assert.equal(part(validPeer.run_id, "runitem__time").textContent, dateTime(validPeer.started_at));
    assert.equal(part(single.run_id, "runitem__time"), undefined, "A topic appearing once keeps its one-line row");
    assert.equal(part(child.run_id, "runitem__time"), undefined, "A folded parent does not make the surviving row shared");
    assert.equal(part(parent.run_id, "runitem__time"), undefined, "The folded earlier attempt stays named by its ending");
    assert.equal(part(parent.run_id, "runitem__label").textContent, "Failed after 25m 31s");

    // A row whose status could not be read is announced by its aria-label, so the time goes there too.
    assert.equal(rows.get(unknownEarly.run_id).children[0].attributes["aria-label"],
      `${unknownEarly.topic} · ${time(unknownEarly.started_at)} — run_state_unknown`);
    assert.equal(rows.get(unknownLate.run_id).children[0].attributes["aria-label"],
      `${unknownLate.topic} · ${time(unknownLate.started_at)} — run_state_unknown`);
    // An admin's shared-topic row keeps two lines: the badge and the time share the second.
    const text = part(todayLate.run_id, "runitem__text");
    assert.equal(text.children.length, 2, "topic, then one line holding badge and time");
    const [badge, separator, clock] = text.children[1].children;
    assert.equal(badge.className, "runitem__owner");
    assert.equal(separator.textContent, " · ");
    assert.equal(clock.className, "runitem__time");

    const earlyDelete = rows.get(todayEarly.run_id).children[1];
    const lateDelete = rows.get(todayLate.run_id).children[1];
    const earlySubject = `${todayEarly.topic} · ${time(todayEarly.started_at)}`;
    const lateSubject = `${todayLate.topic} · ${time(todayLate.started_at)}`;
    assert.equal(earlyDelete.attributes["aria-label"], `Delete: ${earlySubject}`);
    assert.equal(lateDelete.attributes["aria-label"], `Delete: ${lateSubject}`);
    assert.equal(earlyDelete.title, earlyDelete.attributes["aria-label"]);
    assert.equal(lateDelete.title, lateDelete.attributes["aria-label"]);
    earlyDelete.listeners.click({ stopPropagation() {} });
    lateDelete.listeners.click({ stopPropagation() {} });
    assert.deepEqual(deleted, [[todayEarly.run_id, earlySubject], [todayLate.run_id, lateSubject]],
      "The confirmation receives the same topic-and-time name as its row");
  },

  // ── Before the history has answered ────────────────────────────────
  // A signed-in reader with seven runs was shown "No runs yet" for about a
  // second on every visit (production, 2026-11-27): the page's own markup
  // said so until the list arrived. Nothing may say "no runs" before the
  // server has.
  async loading_until_answered() {
    let answer;
    const requests = [];
    const m = build({ listRuns: (limit = 50, offset = 0) => {
      requests.push({ limit, offset });
      return new Promise((resolve) => { answer = resolve; });
    } });
    assert.equal(typeof m.loading, "function", "sidebar.js paints a state for a history not read yet");
    const list = new Element();
    m.loading(list);
    assert.equal(list.dataset.state, "loading");
    const busy = list.children[0];
    assert.equal(busy.className, "runlist__loading");
    assert.equal(busy.attributes?.role, "status");
    assert.equal(busy.attributes?.["aria-busy"], "true");
    assert.equal(flat(busy).find((node) => node.className === "visually-hidden")?.textContent, "runs_loading",
      "Said to a screen reader, in the interface's words");
    const reading = m.refresh(list, { onSelect() {} });
    await tick();
    assert.deepEqual(requests, [{ limit: 50, offset: 0 }]);
    assert.equal(list.dataset.state, "loading", "Still asking: still loading");
    assert.ok(!flat(list).some((node) => node.textContent === "no_runs"), "Never an empty history before the answer");
    answer({ runs: [], total: 0 });
    await reading;
    assert.equal(list.dataset.state, "shown");
    assert.equal(list.children[0].textContent, "no_runs", "A history that is empty says so once the server has");
  },
  // A list that cannot be read says so, with a way to ask again. Until now a
  // failed read kept whatever was there, which before the first answer would
  // be the loading rows: a list loading for ever.
  async first_read_fails() {
    let fail = true;
    const m = build({ listRuns: async () => {
      if (fail) throw Object.assign(new Error("Service Unavailable"), { status: 503 });
      return { runs: [run(1)], total: 1 };
    } });
    const list = new Element();
    m.loading?.(list);
    let asked = 0;
    const options = { onSelect() {}, onChange: () => { asked++; } };
    assert.equal(await m.refresh(list, options), null);
    assert.equal(list.dataset.state, "failed", "An unread history is said to be unread, not left loading");
    assert.equal(list.children.length, 1);
    const note = list.children[0];
    assert.equal(note.className, "runlist__empty runlist__failed");
    assert.equal(note.attributes?.role, "status");
    assert.equal(note.children[0].textContent, "runs_read_failed");
    assert.ok(!flat(list).some((node) => node.textContent === "no_runs"), "Not read is not empty");
    const retry = note.children[1];
    assert.equal(retry.className, "runlist__retry");
    assert.equal(retry.textContent, "runs_retry");
    retry.listeners.click();
    assert.equal(asked, 1, "The button asks the page for the list again");
    fail = false;
    await m.refresh(list, options);
    assert.equal(list.dataset.state, "shown");
    assert.equal(list.children.filter((node) => node.className === "runitem-row").length, 1);
    // A list already drawn keeps its rows when a later read fails: an empty
    // rail would read as "your runs are gone".
    fail = true;
    await m.refresh(list, options);
    assert.equal(list.dataset.state, "shown");
    assert.equal(list.children.filter((node) => node.className === "runitem-row").length, 1);
    // A late failure that belongs to an older view paints nothing.
    const fresh = new Element();
    m.loading(fresh);
    await m.refresh(fresh, { ...options, isCurrent: () => false });
    assert.equal(fresh.dataset.state, "loading");
  },
  // A failed search must not leave the result of a different query under the
  // new words in the box. Unchanged and superseded reads still preserve the
  // list already on screen.
  async search_read_fails() {
    const history = many(9);
    history[4] = run(4, "beta battery study");
    const requests = [];
    let fail = false;
    let pendingFailure = null;
    const m = build({ listRuns: async (...args) => {
      requests.push(args);
      const [limit = 50, offset = 0] = args;
      if (pendingFailure) return new Promise((_resolve, reject) => { pendingFailure = reject; });
      if (fail) throw Object.assign(new Error("Service Unavailable"), { status: 503 });
      return { runs: history.slice(offset, offset + limit), total: history.length };
    } });
    const list = new Element();
    let retried = null;
    const options = { onSelect() {}, onChange: () => { retried = m.refresh(list, options); } };

    m.setQuery("alpha");
    await m.refresh(list, options);
    assert.equal(list.children[0].textContent, "runs_no_match");

    m.setQuery("beta");
    fail = true;
    requests.length = 0;
    assert.equal(await m.refresh(list, options), null);
    assert.equal(list.dataset.state, "failed");
    assert.equal(list.children.length, 1);
    const note = list.children[0];
    assert.equal(note.className, "runlist__empty runlist__failed");
    assert.equal(note.attributes?.role, "status");
    assert.equal(note.children[0].textContent, "runs_read_failed");
    assert.equal(note.children[1].textContent, "runs_retry");
    assert.ok(!flat(list).some((node) => node.textContent === "runs_no_match"));

    fail = false;
    requests.length = 0;
    note.children[1].listeners.click();
    await retried;
    assert.deepEqual(requests, [[200]]);
    assert.deepEqual(list.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId), ["run-0004"]);
    assert.ok(!JSON.stringify(requests).includes("alpha"));
    assert.ok(!JSON.stringify(requests).includes("beta"));

    // Case-only query edits use the same normalized filter and keep its rows.
    fail = true;
    m.setQuery("Beta");
    await m.refresh(list, options);
    assert.equal(list.dataset.state, "shown");
    assert.deepEqual(list.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId), ["run-0004"]);

    // Direct render is the BYOK path and represents an unfiltered list.
    m.setQuery("");
    const direct = new Element();
    m.render(direct, [run(7)], { onSelect() {} });
    await m.refresh(direct, { onSelect() {} });
    assert.equal(direct.dataset.state, "shown");
    assert.deepEqual(direct.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId), ["run-0007"]);

    // app.js can mark an empty BYOK history shown without calling render.
    const emptyByok = new Element();
    emptyByok.dataset.state = "shown";
    await m.refresh(emptyByok, { onSelect() {} });
    assert.equal(emptyByok.dataset.state, "shown");
    assert.equal(emptyByok.children.length, 0);

    // A failure from an older search cannot replace the current result, even
    // when its caller uses the default isCurrent callback.
    fail = false;
    m.setQuery("alpha");
    pendingFailure = true;
    const stale = m.refresh(list, options);
    await tick();
    const rejectStale = pendingFailure;
    pendingFailure = null;
    m.setQuery("beta");
    await m.refresh(list, options);
    rejectStale(Object.assign(new Error("Service Unavailable"), { status: 503 }));
    await stale;
    assert.deepEqual(list.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId), ["run-0004"]);
  },
  // Asked while the boot's access check is still out (app.js startBootReads),
  // and used by the first refresh only for the identity it was asked with.
  async prefetched_first_page() {
    const requests = [];
    const who = { session: "token-A", code: null };
    let failing = false;
    const m = build({
      listRuns: async (limit = 50, offset = 0) => {
        requests.push({ limit, offset, session: who.session });
        if (failing) throw Object.assign(new Error("Bad Gateway"), { status: 502 });
        return { runs: [run(1, who.session)], total: 1 };
      },
      getSessionToken: () => who.session,
      getAccessCode: () => who.code,
    });
    assert.equal(typeof m.prefetch, "function", "sidebar.js can ask for the first page before it is drawn");
    m.prefetch();
    assert.deepEqual(requests, [{ limit: 50, offset: 0, session: "token-A" }], "Asked at once, for the page the rail shows first");
    const list = new Element();
    await m.refresh(list, { onSelect() {} });
    assert.equal(requests.length, 1, "The first refresh draws that reply instead of asking again");
    assert.deepEqual(list.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId), ["run-0001"]);
    await m.refresh(list, { onSelect() {} });
    assert.equal(requests.length, 2, "Used once; the next refresh asks as before");
    // Another identity by the time the rail is drawn: the early reply is not theirs.
    m.prefetch();
    who.session = "token-B";
    await m.refresh(list, { onSelect() {} });
    assert.deepEqual(requests.slice(-2).map((r) => r.session), ["token-A", "token-B"]);
    // Nor is it when a code is stored or removed in between.
    m.prefetch();
    who.code = "code";
    await m.refresh(list, { onSelect() {} });
    assert.equal(requests.length, 6);
    who.code = null;
    // Forgotten (the boot stopped at the sign-in card): asked again afterwards.
    m.prefetch();
    m.forgetPrefetch();
    await m.refresh(list, { onSelect() {} });
    assert.equal(requests.length, 8);
    // A search wants more than the first page; the early reply is not used for it.
    m.prefetch();
    m.setQuery("token");
    await m.refresh(list, { onSelect() {} });
    assert.equal(requests.length, 10);
    m.setQuery("");
    // An early read that failed is a failed first read, said as one.
    failing = true;
    m.prefetch();
    const fresh = new Element();
    m.loading(fresh);
    await m.refresh(fresh, { onSelect() {} });
    assert.equal(requests.length, 11, "Not asked twice for one refresh");
    assert.equal(fresh.dataset.state, "failed");
  },
  // "Show more" pressed from the keyboard. Drawing the longer list removed
  // the button, and focus fell to the page with it.
  async show_more_focus() {
    let history = many(120);
    let fail = false;
    let reported = null;  // a total the server says, when it is not the history's length
    const m = build({ listRuns: async (limit = 50, offset = 0) => {
      if (fail) throw Object.assign(new Error("Bad Gateway"), { status: 502 });
      return { runs: history.slice(offset, offset + limit), total: reported ?? history.length };
    } });
    const list = new Element();
    const options = { onSelect() {}, onChange() {} };
    const more = () => list.children.at(-1);
    const focusedRun = () => page.activeElement?.dataset.runId;
    m.resetView();
    await m.refresh(list, options);
    // Loaded: to the first run the page added.
    more().focus();
    more().listeners.click();
    await m.refresh(list, options);
    assert.equal(focusedRun(), "run-0050", "The first run the page added");
    // Redrawn with nothing new: to the button that replaced the old one.
    const old = more();
    old.focus();
    await m.refresh(list, options);
    assert.notEqual(more(), old);
    assert.equal(page.activeElement, more(), "The replacement button");
    // A failed read draws nothing new: focus stays on the button.
    more().focus();
    const kept = more();
    fail = true;
    kept.listeners.click();
    assert.equal(await m.refresh(list, options), null);
    assert.equal(page.activeElement, kept);
    assert.ok(list.contains(kept), "Still the button in the list");
    fail = false;
    // Focus outside the list is left where it is.
    const box = new Element();
    box.focus();
    await m.refresh(list, options);
    assert.equal(page.activeElement, box, "A control outside the list keeps focus");
    // So is focus on a run: only the button's focus is moved.
    list.children.find((node) => node.className === "runitem-row").children[0].focus();
    await m.refresh(list, options);
    assert.equal(focusedRun(), "run-0000", "Not moved to the button or another run");
    // The last page with no run added: to the last run.
    history = many(60);
    m.resetView();
    await m.refresh(list, options);
    more().focus();
    history = many(50);
    await m.refresh(list, options);
    assert.notEqual(more().className, "runlist__more", "Nothing more to show");
    assert.equal(focusedRun(), "run-0049", "The last run on the last page");
    // The last page, with runs added: to the first of them.
    history = many(60);
    m.resetView();
    await m.refresh(list, options);
    more().focus();
    more().listeners.click();
    await m.refresh(list, options);
    assert.notEqual(more().className, "runlist__more", "The last page");
    assert.equal(focusedRun(), "run-0050", "The first run the last page added");
    // A load whose only new run is folded, closed, under a run already shown
    // (run-0010 continues run-0050): the fold hides it, so focus does not go there.
    history = many(51);
    history[10] = { ...history[10], resumed_from: history[50].run_id };
    const folded = () => list.children.find((node) => node.className === "runitem-earlier");
    // A page before the last: to the replacement button.
    reported = 200;
    m.resetView();
    await m.refresh(list, options);
    more().focus();
    more().listeners.click();
    await m.refresh(list, options);
    assert.equal(folded().open, false);
    assert.equal(folded().children[1].children[0].dataset.runId, "run-0050", "The added run is the folded one");
    assert.equal(more().className, "runlist__more");
    assert.equal(page.activeElement, more(), "The replacement button, not the closed fold");
    // The last page: to the last run a reader can reach.
    reported = null;
    m.resetView();
    await m.refresh(list, options);
    more().focus();
    more().listeners.click();
    await m.refresh(list, options);
    assert.equal(folded().open, false);
    assert.notEqual(more().className, "runlist__more", "The last page");
    assert.equal(focusedRun(), "run-0049", "The last visible run, not the closed fold");
  },
  // The list read again (every 15 s while a run is going) replaced the rows,
  // and a row that had keyboard focus went with them: focus fell to the
  // page and the next Tab started from the top (#785).
  async row_focus() {
    let history = many(5);
    const m = build({ listRuns: async (limit = 50, offset = 0) => (
      { runs: history.slice(offset, offset + limit), total: history.length }) });
    const list = new Element();
    const options = { onSelect() {}, onDelete() {}, onChange() {} };
    const row = (id) => list.children.find((node) => node.className === "runitem-row" && node.children[0].dataset.runId === id);
    const runButton = (id) => row(id).children[0];
    const deleteButton = (id) => row(id).querySelector(".runitem__delete");
    m.resetView();
    await m.refresh(list, options);
    // The same rows: the same run's button, in its new row.
    const old = runButton("run-0002");
    old.focus();
    await m.refresh(list, options);
    assert.notEqual(runButton("run-0002"), old, "The row was drawn anew");
    assert.equal(page.activeElement, runButton("run-0002"), "The same run's button");
    // Its Delete button: the same control, not the run.
    deleteButton("run-0002").focus();
    await m.refresh(list, options);
    assert.equal(page.activeElement, deleteButton("run-0002"), "The same run's Delete button");
    // A new run pushes the focused row down: focus goes with its run.
    runButton("run-0002").focus();
    history = [{ ...run(9, "new run"), state: "running" }, ...history];
    await m.refresh(list, options);
    const rows = list.children.filter((node) => node.className === "runitem-row");
    assert.equal(rows.indexOf(row("run-0002")), 3, "One place lower");
    assert.equal(page.activeElement, runButton("run-0002"), "Still the same run");
    // The focused run is gone: the row now in its place, by its Delete button.
    deleteButton("run-0002").focus();
    history = history.filter((item) => item.run_id !== "run-0002");
    await m.refresh(list, options);
    assert.equal(page.activeElement, deleteButton("run-0003"), "The run that followed it");
    // The last row gone: the row above it.
    deleteButton("run-0004").focus();
    history = history.filter((item) => item.run_id !== "run-0004");
    await m.refresh(list, options);
    assert.equal(page.activeElement, deleteButton("run-0003"), "The row above, past the end");
    // Focus elsewhere is left where it is.
    const box = new Element();
    box.focus();
    await m.refresh(list, options);
    assert.equal(page.activeElement, box, "A control outside the list keeps focus");
  },
};

// The new scenarios build the module themselves, naming only what exists, so
// that one missing export fails its scenario by assertion, not the file.
function build(api) {
  const box = new Element();
  box.hidden = true;
  const document = {
    createElement: () => new Element(), querySelector: (selector) => (selector === "#run-search" ? box : null),
    get activeElement() { return page.activeElement; },
    get body() { return page.body; },
  };
  const names = ["render", "refresh", "setQuery", "resetView", "loading", "prefetch", "forgetPrefetch"];
  const module = new Function("api", "t", "locale", "document",
    `${source}; return { ${names.map((name) => `${name}: typeof ${name} === "function" ? ${name} : undefined`).join(", ")} };`,
  )({ getSessionToken: () => null, getAccessCode: () => null, ...api }, (key) => key, () => "en-GB", document);
  return module;
}
function flat(node) { return [node, ...(node.children ?? []).flatMap(flat)]; }
const tick = () => new Promise((resolve) => setImmediate(resolve));
assert.ok(scenarios[process.argv[2]], "Unknown scenario");
await scenarios[process.argv[2]]();
console.log(`PASS ${process.argv[2]}`);
