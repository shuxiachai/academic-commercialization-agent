// The run list beyond its first page, and its search box.
//
// Runs the shipped sidebar.js against a fake history and records every
// request it makes. What matters most here is what is NOT in those requests:
// the words typed into the search box.
import assert from "node:assert/strict";
import fs from "node:fs";

process.env.TZ = "UTC";

const source = fs.readFileSync(new URL("../../web/static/js/sidebar.js", import.meta.url), "utf8")
  .replace(/^import .*;\r?\n/gm, "").replace(/export /g, "");
const topicKeySource = fs.readFileSync(new URL("../../web/static/js/topic-key.js", import.meta.url), "utf8")
  .replace(/export /g, "");
assert.ok(topicKeySource.includes("topicKey"), "The shared topic-key module was read");
const translate = (key) => key === "runs_match_with_note" ? "{result}. {note}" : key;

class Element {
  constructor() { Object.assign(this, { children: [], dataset: {}, hidden: false, textContent: "", listeners: {} }); }
  set innerHTML(_value) { this.children = []; }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(name, value) { (this.attributes ??= {})[name] = String(value); }
  addEventListener(name, handler) { this.listeners[name] = handler; }
  contains(node) { return flat(this).includes(node); }
  focus() { page.activeElement = this; }
}
// What has focus, for the scenarios that read it (show_more_focus).
const page = { activeElement: null };

function harness(history, words = null) {
  const requests = [];
  const box = new Element();
  const status = new Element();
  let statusText = "", statusWrites = 0;
  Object.defineProperty(status, "textContent", {
    get: () => statusText,
    set: (value) => { statusText = value; statusWrites += 1; },
  });
  box.hidden = true;
  const api = { listRuns: async (limit = 50, offset = 0) => {
    requests.push({ limit, offset });
    return { runs: history.slice(offset, offset + limit), total: history.length };
  } };
  const document = { createElement: () => new Element(), querySelector: (selector) => (
    selector === "#run-search" ? box : selector === "#run-search-status" ? status : null) };
  const t = (key) => (words && Object.hasOwn(words, key) ? words[key] : translate(key));
  const timers = new Map();
  let nextTimer = 0;
  const fakeSetTimeout = (callback) => { const id = ++nextTimer; timers.set(id, callback); return id; };
  const fakeClearTimeout = (id) => timers.delete(id);
  const runTimers = () => {
    const ready = [...timers.values()];
    timers.clear();
    for (const callback of ready) callback();
  };
  const module = new Function("api", "t", "locale", "document", "setTimeout", "clearTimeout",
    `${topicKeySource}\n${source}; return { render, refresh, setQuery, showMore, resetView, matches, grouped, cancelSearchAnnouncement };`)(
    api, t, () => "en-GB", document, fakeSetTimeout, fakeClearTimeout,
  );
  const list = new Element();
  const shown = () => list.children.filter((node) => node.className === "runitem-row")
    .map((row) => row.children[0].dataset.runId);
  const refresh = (options = {}) => module.refresh(list, { onSelect() {}, ...options });
  return { ...module, requests, box, status, statusWrites: () => statusWrites,
    pendingTimers: () => timers.size, runTimers, list, shown, refresh };
}

const run = (index, topic = `topic ${index}`) => ({
  run_id: `run-${String(index).padStart(4, "0")}`, topic, state: "completed", started_at: "2026-01-01T00:00:00Z" });
const many = (count) => Array.from({ length: count }, (_, index) => run(index));

const scenarios = {
  // A run's state was a coloured dot and nothing else: no word for a screen
  // reader, none for a reader who cannot tell red from green.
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
    history[8] = run(8, "Perovskite solar cells");
    history[9] = run(9, "Solar,   cells pilot");
    history[430] = run(430, "a much older HYPERLOOP study");
    const h = harness(history);
    h.setQuery("  hyperloop ");
    await h.refresh();
    // The whole history is loaded and filtered here; the words are never sent.
    assert.deepEqual(h.requests, [{ limit: 200, offset: 0 }, { limit: 200, offset: 200 }, { limit: 200, offset: 400 }]);
    assert.ok(!JSON.stringify(h.requests).toLowerCase().includes("hyperloop"));
    assert.deepEqual(h.shown(), ["run-0007", "run-0430"], "An old run is found, case ignored");
    assert.equal(h.status.textContent, "runs_match_many", "The completed redraw announces its count once");
    const writes = h.statusWrites();
    await h.refresh();
    assert.equal(h.statusWrites(), writes, "An identical completed redraw is not announced again");
    assert.equal(h.list.children.some((node) => node.className === "runlist__more"), false);
    for (const text of ["solar", "ｓｏｌａｒ", "solar cells", "solar  cells"]) {
      h.setQuery(text);
      await h.refresh();
      h.runTimers();
      assert.deepEqual(h.shown(), ["run-0008", "run-0009"], `${text} uses the shared topic folding`);
      assert.equal(h.status.textContent, "runs_match_many");
    }
    const plain = harness([
      { ...run(20, "other"), owner_label: "solar" },
      { ...run(21, "elsewhere"), owner_label: "ｓｏｌａｒ" },
    ]);
    plain.setQuery("solar");
    await plain.refresh();
    assert.deepEqual(plain.shown(), ["run-0020"], "The plain query matches only the plain owner label");
    plain.setQuery("ｓｏｌａｒ");
    await plain.refresh();
    assert.deepEqual(plain.shown(), ["run-0021"], "A query with the same topic fold can match a different owner");
    assert.equal(plain.pendingTimers(), 1, "Announcements are keyed by the plain query, not its topic fold");
    h.setQuery("0430");
    await h.refresh();
    assert.deepEqual(h.shown(), ["run-0430"], "Part of a run id is still searchable");
    assert.equal(h.status.textContent, "runs_match_one", "One result uses the singular form");
    h.setQuery("!!!");
    await h.refresh();
    assert.deepEqual(h.shown(), [], "A query that folds to empty never matches every topic");
    assert.equal(h.status.textContent, "runs_no_match");
    h.setQuery("nothing like this");
    await h.refresh();
    h.runTimers();
    assert.equal(h.list.children.length, 1);
    assert.equal(h.list.children[0].textContent, "runs_no_match");
    assert.equal(h.status.textContent, "runs_no_match");
    assert.equal(h.box.hidden, false, "The box stays while a search has no result, or it could not be cleared");
    // Clearing the box goes back to where the rail was.
    h.setQuery("");
    h.requests.length = 0;
    await h.refresh();
    assert.deepEqual(h.requests, [{ limit: 50, offset: 0 }]);
    assert.equal(h.shown().length, 50);
    assert.equal(h.status.textContent, "", "Clearing leaves no stale search result in the status region");
  },
  async announcements() {
    const h = harness([run(1, "Solar cat"), run(2, "Solar car"), run(3, "Solar cap")]);
    h.setQuery("solar");
    await h.refresh();
    assert.equal(h.status.textContent, "runs_match_many");
    const firstWrites = h.statusWrites();

    await h.refresh();
    assert.equal(h.statusWrites(), firstWrites, "A redraw of the same query and text makes no live-region write");

    h.setQuery("solar c");
    await h.refresh();
    assert.equal(h.status.textContent, "", "A new query with identical text empties the live region first");
    assert.equal(h.pendingTimers(), 1);
    h.setQuery("solar cat");
    await h.refresh();
    assert.equal(h.pendingTimers(), 0, "A newer announcement cancels the pending identical-text write");
    assert.equal(h.status.textContent, "runs_match_one");
    h.runTimers();
    assert.equal(h.status.textContent, "runs_match_one", "The cancelled older write cannot replace newer status");

    h.setQuery("solar car");
    await h.refresh();
    assert.equal(h.status.textContent, "", "A new query with the same singular text is emptied too");
    assert.equal(h.pendingTimers(), 1);
    h.runTimers();
    assert.equal(h.status.textContent, "runs_match_one", "The identical text is restored in a later task");

    h.setQuery("solar cap");
    await h.refresh();
    assert.equal(h.status.textContent, "");
    assert.equal(h.pendingTimers(), 1);
    h.cancelSearchAnnouncement();
    assert.equal(h.pendingTimers(), 0, "New input can cancel a pending identical-result rewrite");
    h.runTimers();
    assert.equal(h.status.textContent, "", "The cancelled rewrite leaves the live region empty");

    h.setQuery("solar car");
    await h.refresh();
    assert.equal(h.status.textContent, "runs_match_one", "After a cancelled write the region is empty, so the next result is written at once");
    assert.equal(h.pendingTimers(), 0);
    h.setQuery("solar cat");
    await h.refresh();
    assert.equal(h.pendingTimers(), 1);
    h.resetView();
    assert.equal(h.pendingTimers(), 0, "Resetting the view cancels a pending announcement write");
    assert.equal(h.status.textContent, "", "Resetting the view clears search status before another refresh");
    h.runTimers();
    assert.equal(h.status.textContent, "", "A cancelled write cannot restore stale search status");
  },
  async announcement_cancel_then_same_query() {
    const h = harness([run(1, "Solar cat"), run(2, "Solar car"), run(3, "Solar cap")]);
    h.setQuery("solar");
    await h.refresh();
    assert.equal(h.status.textContent, "runs_match_many");
    h.setQuery("solar c");
    await h.refresh();
    assert.equal(h.status.textContent, "", "Same text for a new query waits for a later task");
    assert.equal(h.pendingTimers(), 1);
    h.cancelSearchAnnouncement();
    assert.equal(h.pendingTimers(), 0, "New input cancels the pending write");
    h.setQuery("solar c");
    const before = h.statusWrites();
    await h.refresh();
    assert.equal(h.status.textContent, "runs_match_many", "Returning to the same query still announces its result");
    assert.equal(h.statusWrites(), before + 1, "It is written once");
    assert.equal(h.pendingTimers(), 0);
    await h.refresh();
    assert.equal(h.statusWrites(), before + 1, "and not again on the next redraw");
  },
  async announcement_input_race_empty() {
    let releaseRead;
    let calls = 0;
    const m = build({ listRuns: async () => {
      calls += 1;
      if (calls === 1) return new Promise((resolve) => { releaseRead = resolve; });
      return { runs: [run(2, "Lunar cell")], total: 1 };
    } });
    const list = new Element();

    m.setQuery("solar");
    const reading = m.refresh(list, { onSelect() {} });
    await tick();
    m.cancelSearchAnnouncement();
    releaseRead({ runs: [run(1, "Solar cell")], total: 1 });
    await reading;
    assert.deepEqual(list.children.filter((node) => node.className === "runitem-row")
      .map((row) => row.children[0].dataset.runId), ["run-0001"], "The in-flight list still repaints");
    assert.equal(m.status.textContent, "", "New input suppresses an in-flight search announcement");

    m.setQuery("lunar");
    await m.refresh(list, { onSelect() {} });
    assert.equal(m.status.textContent, "runs_match_one", "setQuery lets the new search announce");
  },
  async announcement_input_race_previous() {
    let releaseRead;
    let calls = 0;
    const m = build({ listRuns: async () => {
      calls += 1;
      if (calls === 1) return { runs: [run(1, "Alpha cell")], total: 1 };
      if (calls === 2) return new Promise((resolve) => { releaseRead = resolve; });
      return { runs: [run(3, "Lunar cell"), run(4, "Lunar panel")], total: 2 };
    } });
    const list = new Element();

    m.setQuery("alpha");
    await m.refresh(list, { onSelect() {} });
    assert.equal(m.status.textContent, "runs_match_one");
    m.setQuery("solar");
    const reading = m.refresh(list, { onSelect() {} });
    await tick();
    m.cancelSearchAnnouncement();
    releaseRead({ runs: [run(2, "Solar cell")], total: 1 });
    await reading;
    assert.equal(m.status.textContent, "runs_match_one", "New input preserves the previous announcement");
    assert.equal(m.pendingTimers(), 0, "The stale identical text is not scheduled for announcement");

    m.setQuery("lunar");
    await m.refresh(list, { onSelect() {} });
    assert.equal(m.status.textContent, "runs_match_many", "setQuery clears the pending-input mark");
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
    assert.equal(h.status.textContent, "runs_match_many. runs_search_capped",
      "The count and cap note share the one live region");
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
    const module = new Function("api", "t", "locale", "document", `${topicKeySource}\n${source}; return { refresh, showMore };`)(api, translate, () => "en-GB", document);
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
    const notice = list.children.find((node) => node.className?.includes("runlist__failed"));
    assert.ok(notice, "The incomplete search keeps its visible note");
    assert.equal(notice.attributes?.role, undefined, "Only the permanent search status is live");
    assert.equal(notice.children[0].textContent, "runs_search_incomplete");
    assert.equal(m.status.textContent, "runs_search_incomplete", "Incomplete is not announced as empty");
    const retry = notice.children[1];
    assert.equal(retry.className, "runlist__retry");
    assert.equal(retry.textContent, "runs_retry");
    retry.listeners.click();
    assert.equal(retried, 1, "Retry button triggers a fresh search");
    assert.equal(m.status.textContent, "", "Retry resets the prior announcement so the same text can be spoken again");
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

    m.setQuery("gamma");
    await m.refresh(list, options);
    assert.equal(m.pendingTimers(), 1, "The identical result for a new query has a pending rewrite");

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
    assert.equal(m.status.textContent, "", "A current failed read clears the old query's result");
    assert.equal(m.pendingTimers(), 0, "A current failed read cancels the old query's pending rewrite");
    m.runTimers();
    assert.equal(m.status.textContent, "", "The cancelled rewrite cannot restore stale status after failure");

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
};

// The new scenarios build the module themselves, naming only what exists, so
// that one missing export fails its scenario by assertion, not the file.
function build(api) {
  const box = new Element();
  const status = new Element();
  let statusText = "", statusWrites = 0;
  Object.defineProperty(status, "textContent", {
    get: () => statusText,
    set: (value) => { statusText = value; statusWrites += 1; },
  });
  box.hidden = true;
  const document = {
    createElement: () => new Element(), querySelector: (selector) => (
      selector === "#run-search" ? box : selector === "#run-search-status" ? status : null),
    get activeElement() { return page.activeElement; },
  };
  const timers = new Map();
  let nextTimer = 0;
  const fakeSetTimeout = (callback) => { const id = ++nextTimer; timers.set(id, callback); return id; };
  const fakeClearTimeout = (id) => timers.delete(id);
  const names = ["render", "refresh", "setQuery", "resetView", "loading", "prefetch", "forgetPrefetch",
    "cancelSearchAnnouncement"];
  const module = new Function("api", "t", "locale", "document", "setTimeout", "clearTimeout",
    `${topicKeySource}\n${source}; return { ${names.map((name) => `${name}: typeof ${name} === "function" ? ${name} : undefined`).join(", ")} };`,
  )({ getSessionToken: () => null, getAccessCode: () => null, ...api }, translate, () => "en-GB", document,
    fakeSetTimeout, fakeClearTimeout);
  module.status = status;
  module.statusWrites = () => statusWrites;
  module.pendingTimers = () => timers.size;
  module.runTimers = () => {
    const ready = [...timers.values()];
    timers.clear();
    for (const callback of ready) callback();
  };
  return module;
}
function flat(node) { return [node, ...(node.children ?? []).flatMap(flat)]; }
const tick = () => new Promise((resolve) => setImmediate(resolve));
assert.ok(scenarios[process.argv[2]], "Unknown scenario");
await scenarios[process.argv[2]]();
console.log(`PASS ${process.argv[2]}`);
