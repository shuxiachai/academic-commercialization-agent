/* Two runs side by side: the rows are right, and what is missing is shown
 * as missing rather than as a number. Runs the shipped module with a fake
 * document; nothing here opens a socket. */
import assert from "node:assert/strict";

globalThis.localStorage = { getItem: () => null, removeItem: () => {}, setItem: () => {} };
globalThis.sessionStorage = { getItem: () => null };

class Element {
  constructor(tag) {
    Object.assign(this, { tag, children: [], listeners: {}, dataset: {}, className: "", textContent: "", hidden: false });
  }
  append(...nodes) { this.children.push(...nodes); }
  addEventListener(event, handler) { this.listeners[event] = handler; }
  setAttribute(name, value) { (this.attributes ??= {})[name] = value; }
  removeAttribute(name) { if (name === "lang") delete this.lang; else delete this.attributes?.[name]; }
  set innerHTML(value) { this.children = []; }
  get text() { return this.children.length ? this.children.map((c) => c.text).join("|") : this.textContent; }
  find(pred) {
    if (pred(this)) return this;
    for (const child of this.children) { const hit = child.find(pred); if (hit) return hit; }
    return null;
  }
  all(pred, out = []) {
    if (pred(this)) out.push(this);
    for (const child of this.children) child.all(pred, out);
    return out;
  }
}
globalThis.document = { createElement: (tag) => new Element(tag) };

const compare = await import("../../web/static/js/compare.js");

const SCORES_A = { overall_score: 48.6, trl_score: 5, mrl_score: 5, patent_strength: 3, market_accessibility: 2,
  key_risks: ["Lack of field data"], trl_source_ids: ["A1"] };
const SCORES_B = { overall_score: 61.2, trl_score: 6, mrl_score: 5, patent_strength: 4, market_accessibility: 3,
  key_risks: ["Manufacturing scale"], trl_source_ids: ["A2"] };
const REPORT = "# Report\n\n## Executive summary\n\nThe technology is at pilot stage. More follows.\n\n## Commercialization Opportunities\n\n1. Run a field trial.\n";
const run = (id, state, scores, markdown = REPORT, extra = {}) => ({
  id, scores, markdown,
  status: { state, topic: `Topic ${id.slice(-2)}`, source_counts: { academic: 3, patent: 2, market: 4 },
    usage: { agents: [{ model: "qwen3.8-flash" }] }, ...extra },
});
const A = "20261021T022241Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const B = "20261105T090000Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

const response = (status, body) => {
  const json = typeof body !== "string";
  return { ok: status < 400, status,
    headers: { get: (name) => (String(name).toLowerCase() === "content-type"
      ? (json ? "application/json" : "text/markdown") : null) },
    json: async () => body, text: async () => (json ? JSON.stringify(body) : body) };
};

const scenarios = {
  rows() {
    const model = compare.comparison(run(A, "completed", SCORES_A), run(B, "completed", SCORES_B));
    assert.equal(model.same, false);
    assert.deepEqual(model.rows.map((r) => [r.key, ...r.values, r.delta]), [
      ["overall_score", 48.6, 61.2, 12.6],
      ["trl_score", 5, 6, 1],
      ["mrl_score", 5, 5, 0],
      ["patent_strength", 3, 4, 1],
      ["market_accessibility", 2, 3, 1],
    ], "the difference is B minus A, to a tenth; a dimension neither run scored is left out");
    const [a, b] = model.sides;
    assert.equal(a.topic, "Topic aa");
    assert.equal(a.startedAt.toISOString(), "2026-10-21T02:22:41.000Z", "the start is read from the id, in UTC");
    assert.equal(b.model, "qwen3.8-flash");
    assert.equal(a.brief.summary, "The technology is at pilot stage.");
    assert.equal(a.brief.risk, "Lack of field data");
    assert.equal(a.brief.next, "Run a field trial.");
    assert.equal(a.brief.weakest.key, "market_accessibility");
  },
  asset_note() {
    // A run given an asset: neither score rates that asset, so the table
    // carries the line once, under it, in the shared words. The asset alone
    // in provided_fields counts; no gate, or a context without one, does not.
    const withAsset = { decision_gate: { mode: "decision_context_incomplete", provided_fields: ["asset_description"] } };
    const model = compare.comparison(run(A, "completed", SCORES_A, REPORT, withAsset), run(B, "completed", SCORES_B));
    assert.equal(model.assetGiven, true);
    assert.deepEqual(model.sides.map((s) => s.assetGiven), [true, false]);
    const container = new Element("div");
    compare.render(container, model);
    const notes = container.all((n) => n.className === "compare__asset-note");
    assert.equal(notes.length, 1, "once under the table, not once per side");
    assert.equal(notes[0].textContent,
      "This score rates the technology in the topic, not the asset described for this run.");
    const tableAt = container.children.findIndex((n) => n.className === "table-wrap");
    assert.ok(container.children.indexOf(notes[0]) > tableAt, "under the table");

    const both = compare.comparison(
      run(A, "completed", SCORES_A, REPORT, withAsset),
      run(B, "completed", SCORES_B, REPORT, withAsset));
    const bothBox = new Element("div");
    compare.render(bothBox, both);
    assert.equal(bothBox.all((n) => n.className === "compare__asset-note").length, 1, "still once when both were given one");

    for (const extra of [{}, { decision_gate: { mode: "orientation", provided_fields: [] } },
      { decision_gate: { mode: "decision_support", provided_fields: ["decision_owner"] } }]) {
      const plain = compare.comparison(run(A, "completed", SCORES_A, REPORT, extra), run(B, "completed", SCORES_B));
      assert.equal(plain.assetGiven, false, JSON.stringify(extra));
      const box = new Element("div");
      compare.render(box, plain);
      assert.equal(box.all((n) => n.className === "compare__asset-note").length, 0, JSON.stringify(extra));
    }
  },
  unfinished() {
    // A failed run has no scorecard: dashes, never zeros, and no difference.
    const failed = { id: B, scores: null, markdown: "", status: { state: "failed", topic: "Broken" } };
    const model = compare.comparison(run(A, "completed", SCORES_A), failed);
    assert.equal(model.sides[1].finished, false);
    assert.equal(model.sides[1].brief, null);
    assert.equal(model.rows[0].values[1], null);
    assert.equal(model.rows[0].delta, null);
    assert.equal(model.rows.length, 5, "A's dimensions still show");
    // A run that failed after scoring left a scores file: not its result, not compared.
    const leftover = { id: B, scores: SCORES_B, markdown: REPORT, status: { state: "failed", topic: "Broken late" } };
    const late = compare.comparison(run(A, "completed", SCORES_A), leftover);
    assert.equal(late.sides[1].brief, null);
    assert.deepEqual(late.rows.map((r) => r.values[1]), [null, null, null, null, null]);
    assert.deepEqual(late.rows.map((r) => r.delta), [null, null, null, null, null]);
    // A scorecard with impossible numbers is unreadable, not a score.
    const odd = run(B, "completed", { overall_score: 140, trl_score: 0, mrl_score: "4", patent_strength: 9 });
    const strange = compare.comparison(run(A, "completed", SCORES_A), odd);
    assert.deepEqual(strange.rows.map((r) => r.values[1]), [null, null, null, null, null]);
  },
  async unreadable_status() {
    // A scorecard can still be read when its status cannot. It is not a
    // confirmed result, and the card must not describe the run as unfinished.
    const seen = [];
    const fetchWithStatus = (status, body) => async (url) => {
      const path = String(url);
      seen.push(path);
      return path.endsWith("/scores") ? response(200, SCORES_A)
        : path.includes("/report") ? response(200, REPORT)
        : response(status, body);
    };
    globalThis.fetch = fetchWithStatus(503, { detail: "temporarily unavailable" });

    const loaded = await compare.load(A);
    assert.equal(seen.some((path) => path.endsWith(`/api/runs/${A}`)), true, "the intercepted status read returned 503");
    assert.deepEqual(loaded.scores, SCORES_A, "the scorecard read still succeeds for the same run");
    const model = compare.comparison(loaded, run(B, "completed", SCORES_B));
    assert.equal(model.rows[0].values[0], null, "an unconfirmed score stays unavailable");
    assert.equal(model.rows[0].values[1], SCORES_B.overall_score, "the confirmed run keeps its score");
    assert.equal(model.rows[0].delta, null);
    const container = new Element("div");
    compare.render(container, model);
    const unknown = container.find((n) => n.className === "pill pill--unknown");
    assert.ok(unknown, "an unreadable status keeps the existing unknown-state pill");
    const notes = container.all((n) => n.className === "empty-note").map((n) => n.textContent);
    assert.deepEqual(notes, ["This run's status could not be read, so its scores cannot be compared."]);

    globalThis.fetch = fetchWithStatus(200, { state: "unknown", error: "Run status is temporarily unreadable" });
    const unknownLoaded = await compare.load(A);
    assert.deepEqual(unknownLoaded.scores, SCORES_A, "the successful scorecard read remains separate from unknown status");
    const unknownModel = compare.comparison(unknownLoaded, run(B, "completed", SCORES_B));
    assert.equal(unknownModel.rows[0].values[0], null, "a 200 unknown status cannot confirm its score");
    assert.equal(unknownModel.rows[0].delta, null);
    const unknownContainer = new Element("div");
    compare.render(unknownContainer, unknownModel);
    assert.deepEqual(unknownContainer.all((n) => n.className === "empty-note").map((n) => n.textContent),
      ["This run's status could not be read, so its scores cannot be compared."],
      "a 200 unknown status is unavailable, not confirmed unfinished");

    const unfinished = new Element("div");
    compare.render(unfinished, compare.comparison(run(A, "failed", SCORES_A), run(B, "completed", SCORES_B)));
    assert.deepEqual(unfinished.all((n) => n.className === "empty-note").map((n) => n.textContent),
      ["This run did not finish, so it has no scores to compare."], "a readable unfinished status keeps its explanation");

    // The table-wide note is only for the case it names: neither scorecard was
    // read. A readable scorecard that cannot be compared is explained by its
    // own card, and the table note must not contradict it (#782).
    const notesOf = (left, right) => {
      const box = new Element("div");
      compare.render(box, compare.comparison(left, right));
      return box.all((n) => n.className === "empty-note").map((n) => n.textContent);
    };
    assert.deepEqual(
      notesOf(run(A, "unknown", SCORES_A), run(B, "unknown", SCORES_B)),
      ["This run's status could not be read, so its scores cannot be compared.",
        "This run's status could not be read, so its scores cannot be compared."],
      "two unreadable statuses: the cards say why, the table note is not added");
    assert.deepEqual(
      notesOf(run(A, "failed", SCORES_A), run(B, "failed", SCORES_B)),
      ["This run did not finish, so it has no scores to compare.",
        "This run did not finish, so it has no scores to compare."],
      "two failed runs with leftover scorecards: the cards say why");
    assert.deepEqual(
      notesOf(run(A, "unknown", SCORES_A), run(B, "failed", SCORES_B)),
      ["This run's status could not be read, so its scores cannot be compared.",
        "This run did not finish, so it has no scores to compare."],
      "one unreadable status, one failed: the cards say why");
    assert.deepEqual(
      notesOf(run(A, "completed", null), run(B, "completed", null)),
      ["This run's scorecard could not be read.",
        "This run's scorecard could not be read.",
        "Neither run has a readable scorecard."],
      "neither scorecard read: the table note is true and added");
  },
  async why_no_scores() {
    // One run has no scores to compare: its card and the conclusion row say
    // why, and the run beside it is shown as ever.
    const i18n = await import("../../web/static/js/i18n.js");
    Object.assign(globalThis.document, { querySelectorAll: () => [], documentElement: {} });
    const gate = { decision_gate: { mode: "decision_support", go_no_go_allowed: true } };
    const said = {
      English: { gone: "This assessment can no longer be opened",
        going: ["This run is still running, so it has no scores yet.", "None yet: this run is still running"],
        ended: ["This run did not finish, so it has no scores to compare.", "None: this run did not finish"],
        unread: "This run's status could not be read, so its scores cannot be compared." },
      "Simplified Chinese": { gone: "这份评估已无法打开",
        going: ["这次评估仍在运行，还没有分数。", "暂无：这次运行仍在进行"],
        ended: ["这次评估没有完成，没有可对比的分数。", "无：这次运行没有完成"],
        unread: "无法读取这次评估的状态，因此无法对比分数。" },
    };
    try {
      for (const [language, words] of Object.entries(said)) {
        i18n.setLanguage(language);
        const cases = [
          [() => response(404, { detail: "Run not found" }), { topic: words.gone, notes: [], pill: null }],
          ...["running", "queued"].map((state) => [() => response(200, { state, topic: "Going", ...gate }),
            { topic: "Going", notes: [words.going[0]], pill: state, verdict: words.going[1] }]),
          ...["failed", "cancelled"].map((state) => [() => response(200, { state, topic: "Ended", ...gate }),
            { topic: "Ended", notes: [words.ended[0]], pill: state, verdict: words.ended[1] }]),
          [() => response(503, { detail: "temporarily unavailable" }), { topic: A, notes: [words.unread], pill: "unknown" }],
          [() => { throw new TypeError("Failed to fetch"); }, { topic: A, notes: [words.unread], pill: "unknown" }],
        ];
        for (const [answer, expected] of cases) {
          globalThis.fetch = async (url) => {
            const path = String(url);
            if (path.includes(A)) return path.endsWith(`/api/runs/${A}`) ? answer() : response(404, { detail: "Not found" });
            return path.endsWith("/scores") ? response(200, SCORES_B)
              : path.includes("/report") ? response(200, REPORT)
              : response(200, { state: "completed", topic: "Beside it" });
          };
          const where = `${language}: ${JSON.stringify(expected)}`;
          const model = compare.comparison(...await Promise.all([compare.load(A), compare.load(B)]));
          const container = new Element("div");
          compare.render(container, model);
          const [card, beside] = container.all((n) => n.className === "compare__run");
          const title = card.find((n) => n.className === "compare__topic");
          assert.equal(title.textContent, expected.topic, where);
          assert.deepEqual(card.all((n) => n.className === "empty-note").map((n) => n.textContent), expected.notes, where);
          assert.equal(card.find((n) => n.className.startsWith("pill"))?.className ?? null,
            expected.pill && `pill pill--${expected.pill}`, where);
          if (expected.pill === null) {
            assert.equal(card.all((n) => n.tag === "a" || n.href).length, 0, "nothing to open, so no link");
            assert.ok(!card.text.includes(A), "the id of a run that is gone is not shown");
          } else assert.equal(title.href, `/run/${A}`, where);
          const verdict = container.find((n) => n.dataset.row === "compare_verdict");
          assert.equal(verdict?.children[1].textContent, expected.verdict, where);
          // The other run is not affected by the one that cannot be compared.
          assert.equal(beside.find((n) => n.className === "compare__topic").textContent, "Beside it", where);
          assert.deepEqual(beside.all((n) => n.className === "empty-note"), [], where);
          assert.deepEqual(model.rows.map((r) => r.values), [[null, 61.2], [null, 6], [null, 5], [null, 4], [null, 3]], where);
        }
      }
    } finally {
      i18n.setLanguage("English");
    }
  },
  async unreadable_scorecard() {
    for (const failedSide of ["a", "b"]) {
      globalThis.fetch = async (url) => {
        const path = String(url);
        const side = path.includes(A) ? "a" : "b";
        if (path.endsWith("/scores")) {
          return side === failedSide ? response(503, { detail: "temporarily unavailable" })
            : response(200, side === "a" ? SCORES_A : SCORES_B);
        }
        if (path.includes("/report?")) return response(200, REPORT);
        return response(200, { state: "completed", topic: "Same topic" });
      };

      const [left, right] = await Promise.all([compare.load(A), compare.load(B)]);
      const container = new Element("div");
      compare.render(container, compare.comparison(left, right));

      const cells = container.all((n) => n.tag === "td").slice(0, 3).map((n) => n.textContent);
      assert.deepEqual(cells, failedSide === "a" ? ["—", "61.2", "—"] : ["48.6", "—", "—"],
        "the readable score stays visible and the delta is unavailable");
      const cards = container.all((n) => n.className === "compare__run");
      assert.deepEqual(cards.map((card) => [
        card.dataset.side,
        card.all((n) => n.className === "empty-note").map((n) => n.textContent),
      ]), ["a", "b"].map((side) => [
        side, side === failedSide ? ["This run's scorecard could not be read."] : [],
      ]), "only the affected completed run explains the failed scorecard read");
    }
  },
  nothing_to_compare() {
    const bare = { id: B, scores: null, markdown: "", status: null };
    const model = compare.comparison(bare, { ...bare, id: A });
    assert.equal(model.rows.length, 1, "only the overall row stays when nothing was scored");
    assert.equal(model.sides[0].topic, B, "with no status, the id names the run");
    assert.equal(model.sides[0].state, "unknown");
    const same = compare.comparison(run(A, "completed", SCORES_A), run(A, "completed", SCORES_A));
    assert.equal(same.same, true);
  },
  later_minus_earlier() {
    const on = (id, overall, topic = "hyperloop") =>
      run(id, "completed", { ...SCORES_A, overall_score: overall }, REPORT, { topic });
    const shown = (left, right) => {
      const container = new Element("div");
      compare.render(container, compare.comparison(left, right));
      const row = container.find((n) => n.className === "compare__row--overall");
      return { letters: container.all((n) => n.className === "compare__letter").map((n) => n.textContent),
        heading: container.find((n) => n.tag === "thead").children[0].children.at(-1).textContent,
        cells: row.children.slice(1).map((n) => n.textContent), sign: row.children.at(-1).dataset.sign };
    };
    const [earlier, later] = [on(A, 59.2), on(B, 55.7)];
    assert.deepEqual(shown(later, earlier),
      { letters: ["A", "B"], heading: "A − B", cells: ["55.7", "59.2", "-3.5"], sign: "down" },
      "A is the later run on the same topic: the score fell by 3.5");
    assert.deepEqual(shown(earlier, later),
      { letters: ["A", "B"], heading: "B − A", cells: ["59.2", "55.7", "-3.5"], sign: "down" },
      "after a swap the sides and the heading change, and the number stays");
    const dims = (left, right) => compare.comparison(left, right).rows.map((r) => r.delta);
    const [low, high] = [run(A, "completed", SCORES_A, REPORT, { topic: "hyperloop" }),
      run(B, "completed", SCORES_B, REPORT, { topic: "Hyperloop." })];
    assert.deepEqual(dims(high, low), [12.6, 1, 0, 1, 1], "every row, not the overall score alone");
    assert.deepEqual(dims(low, high), [12.6, 1, 0, 1, 1]);
    // Two topics, a run without a start time, and a run without a topic stay at B minus A.
    const up = { heading: "B − A", cells: ["55.7", "59.2", "+3.5"], sign: "up", letters: ["A", "B"] };
    assert.deepEqual(shown(on(B, 55.7, "sodium batteries"), earlier), up);
    assert.deepEqual(shown(later, on("no-start-time", 59.2)), up);
    assert.deepEqual(shown(on("no-start-time", 55.7), earlier), up);
    assert.deepEqual(shown(on(B, 55.7, ""), on(A, 59.2, "")), up);
  },
  drawn() {
    const container = new Element("div");
    const opened = [];
    compare.render(container, compare.comparison(run(A, "completed", SCORES_A), run(B, "completed", SCORES_B)),
      { onOpen: (id) => opened.push(id) });
    const cells = container.all((n) => n.tag === "tr" && !n.className.startsWith("compare__profile-"))
      .flatMap((row) => row.children.filter((n) => n.tag === "td")).map((n) => n.textContent);
    assert.deepEqual(cells.slice(0, 6), ["48.6", "61.2", "+12.6", "5 / 9", "6 / 9", "+1"]);
    const deltas = container.all((n) => n.className.includes("compare__delta"));
    assert.deepEqual(deltas.map((n) => n.dataset.sign), ["up", "up", "same", "up", "up"]);
    // Each run's card stands over its column of the table and says which it is.
    const heads = container.find((n) => n.className === "compare__heads");
    assert.deepEqual(heads.children.map((n) => n.className),
      ["compare__corner", "compare__run", "compare__run", "compare__corner"],
      "four cells, as the table has four columns: the label's, A's, B's and the difference's");
    assert.deepEqual(heads.children.slice(1, 3).map((card) => [card.dataset.side, card.children[0].className, card.children[0].textContent]),
      [["a", "compare__letter", "A"], ["b", "compare__letter", "B"]]);
    const columns = container.find((n) => n.tag === "colgroup").children.map((col) => col.className);
    assert.deepEqual(columns, ["compare__col--label", "compare__col--run", "compare__col--run", "compare__col--delta"]);
    assert.deepEqual(container.all((n) => n.tag === "thead")[0].children[0].children.map((th) => th.textContent),
      ["Score", "A", "B", "B − A"]);
    // "Topic aa" and "Topic bb" are two topics, which is said before anything else (see `topics`).
    assert.deepEqual(container.children.slice(0, 2).map((n) => n.className), ["compare__notice", "compare__heads"]);
    const link = container.find((n) => n.tag === "a");
    assert.equal(link.href, `/run/${A}`);
    link.listeners.click({ button: 0, preventDefault() {} });
    assert.deepEqual(opened, [A], "the topic opens its run in the page, not a new document");
    const briefRows = container.all((n) => n.className === "compare__brief-row");
    assert.equal(briefRows.length, 6, "runs from before the decision gate get no decision rows");
    assert.equal(briefRows[0].children[1].textContent, "The technology is at pilot stage.");
    assert.equal(briefRows[5].children[1].textContent, "9 · 3 academic · 2 patent · 4 market");
    // No markup from data: every value is a text node on its own element.
    assert.equal(container.all((n) => typeof n.textContent !== "string").length, 0);

    const again = new Element("div");
    compare.render(again, compare.comparison(run(A, "completed", SCORES_A), run(A, "completed", SCORES_A)));
    assert.equal(again.children.length, 1);
    assert.equal(again.children[0].textContent, "These are the same run. Choose another to compare with.");
  },
  // Three dimensions at 3 / 5 were compared as "Patent position 3 / 5", the
  // first of them in scorecard order (2026-11-30): the row names every tied one.
  tied() {
    const tied = { overall_score: 54, trl_score: 5, mrl_score: 4, patent_strength: 3, market_accessibility: 3,
      evidence_confidence: 3, key_risks: ["Cycle life"] };
    const container = new Element("div");
    compare.render(container, compare.comparison(run(A, "completed", tied), run(B, "completed", SCORES_B)));
    const row = (label) => container.all((n) => n.className === "compare__brief-row")
      .find((n) => n.children[0].textContent === label);
    assert.deepEqual(row("Strongest dimension").children.slice(1, 3).map((n) => n.textContent),
      ["Patent position, Market accessibility and Evidence confidence, each 3 / 5 (tied)", "Patent position 4 / 5"]);
    assert.deepEqual(row("Weakest dimension").children.slice(1, 3).map((n) => n.textContent),
      ["Manufacturing readiness 4 / 10", "Manufacturing readiness 5 / 10"]);
  },
  // Until #524, Ctrl/Cmd/Shift-click on a comparison card's topic was swallowed here instead of opening a new tab or window.
  modified_clicks() {
    const container = new Element("div");
    const opened = [];
    compare.render(container, compare.comparison(run(A, "completed", SCORES_A), run(B, "completed", SCORES_B)),
      { onOpen: (id) => opened.push(id) });
    const link = container.find((n) => n.tag === "a");
    let prevented = 0;
    const click = (extra = {}) => link.listeners.click({ button: 0, preventDefault() { prevented += 1; }, ...extra });

    click();
    assert.deepEqual(opened, [A], "a plain primary click opens A in the page exactly once");
    assert.equal(prevented, 1, "in-app navigation prevents the link's default action");
    for (const modifier of ["ctrlKey", "metaKey", "shiftKey"]) {
      click({ [modifier]: true });
      assert.deepEqual(opened, [A], `${modifier} leaves in-app navigation alone`);
      assert.equal(prevented, 1, `${modifier} leaves the real link's default action intact`);
    }
    click({ button: 1 });
    assert.deepEqual(opened, [A], "a middle click leaves in-app navigation alone");
    assert.equal(prevented, 1, "a middle click leaves the real link's default action intact");
  },
  // Each column's topic is marked with the language its characters settle
  // (topic.js); the run id that stands in for a missing topic is not.
  topic_language() {
    const on = (id, topic) => ({ ...run(id, "completed", SCORES_A), status: { state: "completed", topic } });
    const marks = (left, right) => {
      const container = new Element("div");
      compare.render(container, compare.comparison(left, right));
      return container.all((n) => n.className === "compare__topic").map((n) => [n.textContent, n.lang]);
    };
    assert.deepEqual(marks(on(A, "钙钛矿太阳能电池的商业化"), on(B, "Perovskite solar cells")),
      [["钙钛矿太阳能电池的商业化", "zh"], ["Perovskite solar cells", undefined]]);
    const [unnamed, korean] = marks(on(A, undefined), on(B, "페로브스카이트 태양전지"));
    assert.deepEqual(unnamed, [A, undefined], "The run id stands in for a missing topic, unmarked");
    assert.equal(korean[1], "ko");
  },
  topics() {
    // Two runs on different topics can be laid side by side, and until
    // 2026-11-18 nothing said that their scores are not two readings of one thing.
    const on = (id, topic, scores = SCORES_A) => ({ ...run(id, "completed", scores), status: { state: "completed", topic } });
    const notice = (left, right) => {
      const container = new Element("div");
      const model = compare.comparison(left, right);
      compare.render(container, model);
      const found = container.find((n) => n.className === "compare__notice");
      return { same: model.sameTopic, first: container.children[0].className, text: found?.textContent ?? null,
        role: found?.attributes?.role ?? null };
    };
    assert.deepEqual(notice(on(A, "hyperloop"), on(B, "space-based solar power")), { same: false, first: "compare__notice",
      text: "These two assessments are on different topics; the score differences are for reference only.", role: "note" },
      "said first, above the cards and the table");
    assert.deepEqual(notice(on(A, "hyperloop"), on(B, "hyperloop")), { same: true, first: "compare__heads", text: null, role: null });
    const heads = new Element("div");
    compare.render(heads, compare.comparison(on(A, "hyperloop"), on(B, "space-based solar power")));
    assert.deepEqual(heads.all((n) => n.className === "compare__topic").map((n) => n.dir), ["auto", "auto"],
      "both column topics take their direction from their own letters");
    // The same topic typed a little differently is the same topic.
    for (const [left, right] of [["Hyperloop", "hyperloop."], ["  solid-state   batteries ", "Solid-State Batteries"],
      ["特高压直流输电", "特高压直流输电。"], ["ＣＧＭ for diabetes", "cgm for diabetes"]]) {
      assert.equal(compare.sameTopic(left, right), true, `${left} / ${right}`);
    }
    for (const [left, right] of [["hyperloop", "hyperloop for freight"], ["CRISPR", "CRISPR-Cas9"], ["特高压直流输电", "特高压交流输电"]]) {
      assert.equal(compare.sameTopic(left, right), false, `${left} / ${right}`);
    }
    // The symbols in C++ and C# are part of the name, not punctuation.
    for (const [left, right] of [["C++ toolchains for embedded devices", "C toolchains for embedded devices"],
      ["C# toolchains for embedded devices", "C toolchains for embedded devices"],
      ["C++ toolchains for embedded devices", "C# toolchains for embedded devices"]]) {
      assert.equal(compare.sameTopic(left, right), false, `${left} / ${right}`);
    }
    assert.equal(notice(on(A, "C++ toolchains for embedded devices"), on(B, "C toolchains for embedded devices")).same, false,
      "the different-topic warning is shown for C++ against C");
    // A run whose topic is not on record is not said to differ from anything.
    const unnamed = { id: B, scores: SCORES_B, markdown: REPORT, status: { state: "completed" } };
    assert.deepEqual(notice(on(A, "hyperloop"), unnamed), { same: null, first: "compare__heads", text: null, role: null });
    assert.deepEqual(notice(unnamed, { ...unnamed, id: A }).same, null);
    for (const empty of ["", "   ", "。", null, undefined, 7]) assert.equal(compare.sameTopic(empty, "hyperloop"), null, String(empty));
  },
  picker_order() {
    // Which run to compare with: the ones on this run's topic are what the
    // comparison is for, and they stood wherever their dates put them.
    const listed = [
      { run_id: "20261116T110000Z-f", state: "completed", topic: "pig kidney xenotransplantation" },
      { run_id: "20261114T160000Z-e", state: "completed", topic: "Continuous glucose monitoring for diabetes." },
      { run_id: "20261112T081000Z-d", state: "failed", topic: "continuous glucose monitoring for diabetes" },
      { run_id: "20261110T140500Z-c", state: "completed", topic: "space-based solar power" },
      { run_id: "20261108T101500Z-a", state: "completed", topic: "continuous glucose monitoring for diabetes" },
      { run_id: "20261107T101500Z-0", state: "completed" },
    ];
    const order = (runId, topic) => compare.pickerOrder(listed, runId, topic).map((entry) => [entry.run.run_id.slice(-1), entry.same]);
    assert.deepEqual(order("20261108T101500Z-a"), [["e", true], ["f", false], ["c", false], ["0", false]],
      "the same topic first, then the rest in the order the list gave them; only finished runs, never the run itself");
    assert.deepEqual(order("20261116T110000Z-f"), [["e", false], ["c", false], ["a", false], ["0", false]],
      "no other run on this topic: the list as it was");
    // The run being compared is not in the list (another account's, or past the list's end): its topic is handed in.
    assert.deepEqual(order("20261201T000000Z-z", "continuous glucose monitoring for diabetes"),
      [["e", true], ["a", true], ["f", false], ["c", false], ["0", false]]);
    assert.deepEqual(order("20261201T000000Z-z"), [["f", false], ["e", false], ["c", false], ["a", false], ["0", false]],
      "a run whose topic is not known has no same-topic group");
    // A newer run on a different language does not outrank a same-topic run.
    const languageListed = [
      { run_id: "20261116T110000Z-f", state: "completed", topic: "C++ toolchains for embedded devices" },
      { run_id: "20261114T160000Z-e", state: "completed", topic: "C toolchains for embedded devices." },
      { run_id: "20261108T101500Z-a", state: "completed", topic: "c toolchains for embedded devices" },
    ];
    assert.deepEqual(compare.pickerOrder(languageListed, "20261108T101500Z-a").map((entry) => [entry.run.run_id.slice(-1), entry.same]),
      [["e", true], ["f", false]], "the same-topic C run first, the newer C++ run after it");
    assert.deepEqual(compare.pickerOrder(null, "x"), []);
    assert.deepEqual(compare.pickerOrder([null, 7, { state: "completed" }], "x").length, 0, "an entry without an id cannot be opened");
  },
  decision_rows() {
    // What each run was asked and what its report answered, ahead of the rest.
    const row = (model, name) => {
      const container = new Element("div");
      compare.render(container, model);
      const rows = container.all((n) => n.className === "compare__brief-row");
      const found = rows.find((n) => n.dataset.row === name);
      return found && { at: rows.indexOf(found), label: found.children[0].textContent,
        cells: found.children.slice(1).map((n) => [n.text, n.dataset.tone ?? null]) };
    };
    const asked = { decision_gate: { mode: "decision_support", go_no_go_allowed: true } };
    const orientation = { decision_gate: { mode: "orientation", go_no_go_allowed: false } };
    const stated = { run_id: A, asked: true,
      question: { decision_owner: "Technology transfer office", decision_type: "License the technology" },
      conclusion: { status: "stated", verdict: "defer", statement: "The conclusion is DEFER because module data are missing [A2].",
        section: "Executive Summary", follows: [], needle: "The conclusion is DEFER", statements: [] } };
    const left = { ...run(A, "completed", SCORES_A, REPORT, asked), decision: stated };
    const model = compare.comparison(left, run(B, "completed", SCORES_B, REPORT, orientation));
    assert.deepEqual(row(model, "compare_context"), { at: 0, label: "Decision context", cells: [
      ["Decision owner: Technology transfer office · Decision to make: License the technology", null],
      ["None given: an orientation brief", null]] });
    assert.deepEqual(row(model, "compare_verdict"), { at: 1, label: "Decision conclusion", cells: [
      ["DEFER: “The conclusion is DEFER because module data are missing [A2].”", "warning"],
      // Not a dash: the other run's DEFER is not a difference in the evidence.
      ["Not asked for: this run gives no GO / NO-GO", "muted"]] });

    const cell = (decision, extra = asked, state = "completed") =>
      row(compare.comparison({ ...run(A, state, SCORES_A, REPORT, extra), decision }, run(B, "completed", SCORES_B)), "compare_verdict").cells;
    const none = { ...stated, conclusion: { status: "not_stated", verdict: null, statement: null, section: null,
      follows: [], needle: null, statements: [] } };
    assert.deepEqual(cell(none), [["No clear conclusion was found in the report", "muted"], ["—", null]],
      "said, not left as a dash; the run from before the gate has nothing to say");
    // The read failed, or was never made: said as that, never as "no conclusion".
    assert.deepEqual(cell(undefined)[0], ["The report's conclusion could not be read", "muted"]);
    assert.deepEqual(cell(null)[0], ["The report's conclusion could not be read", "muted"]);
    // A reply for a run the server says was not asked contradicts its own status: nothing is claimed.
    assert.deepEqual(cell({ run_id: A, asked: false, question: null, conclusion: null })[0],
      ["The report's conclusion could not be read", "muted"]);
    // A decision-support run that failed has an unreviewed report: no conclusion is shown from it.
    assert.deepEqual(cell(stated, asked, "failed")[0], ["None: this run did not finish", "muted"]);
    const incomplete = { decision_gate: { mode: "decision_context_incomplete", go_no_go_allowed: false } };
    const partial = compare.comparison(run(A, "completed", SCORES_A, REPORT, incomplete), run(B, "completed", SCORES_B, REPORT, orientation));
    assert.deepEqual(row(partial, "compare_context").cells.map((c) => c[0]),
      ["Incomplete: not all four required fields were given", "None given: an orientation brief"]);
  },
  next_step_expand() {
    const long = "License the architecture to an established module manufacturer under a field-limited agreement, "
      + "because the patent family covers the recombination junction and the passivation stack while the remaining "
      + "encapsulation and scale-up questions may be the licensee's to answer in its own pilot line over two years.";
    const report = `## Commercialization Opportunities\n\n1. ${long} More.\n`;
    const container = new Element("div");
    compare.render(container, compare.comparison(run(A, "completed", SCORES_A, report), run(B, "completed", SCORES_B)));
    const next = container.all((n) => n.className === "compare__brief-row").find((n) => n.dataset.row === "compare_next");
    const [cut, whole] = next.children.slice(1);
    const [, text, button] = cut.children;
    assert.ok(text.textContent.endsWith("…") && text.textContent.length <= 240);
    assert.equal(button.textContent, "Show the whole sentence");
    button.onclick();
    assert.equal(text.textContent, long, "one press shows the sentence as the report has it");
    assert.equal(button.hidden, true);
    assert.deepEqual(whole.children.map((n) => n.textContent), ["First recommended step", "Run a field trial."],
      "a step that fits has its label and no button");
  },
  // The row called every first step "First recommended step", while a run's
  // own page says a gate is the first thing to settle and a route the
  // preferred one: the same sentence had two labels.
  async next_step_label() {
    const i18n = await import("../../web/static/js/i18n.js");
    const result = await import("../../web/static/js/result.js");
    Object.assign(globalThis.document, { querySelectorAll: () => [], documentElement: {} });
    const under = (lines) => `# Report\n\n## 5. Commercialization Opportunities & Recommendations\n\n${lines}\n`;
    const gate = under("| Gate | Evidence required |\n|---|---|\n| G1. Asset definition | Performance data |");
    const route = under("- **Primary commercialization route:** License to a module maker [A1].");
    const step = under("1. Run a field trial.");
    const stated = { asked: true, question: {}, conclusion: { status: "stated", verdict: "defer",
      statement: "The conclusion is DEFER.", follows: [], items: [] } };
    const kinds = {
      gate: { ...run(A, "completed", SCORES_A, gate), decision: stated },
      route: run(A, "completed", SCORES_A, route),
      step: run(A, "completed", SCORES_A, step),
      // No step in the report: the scorecard's first opportunity stands in.
      opportunity: run(A, "completed", { ...SCORES_A, key_opportunities: ["Premium roofs are an early market."] }, under("")),
    };
    const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
    const onItsPage = (loaded) => {
      const brief = result.decisionBrief({ scores: loaded.scores, markdown: loaded.markdown,
        conclusion: result.decisionVerdict(loaded.decision) });
      const card = flat(result.renderDecisionBrief(brief)).find((n) => n.className === "brief__card" && n.dataset.card === "next");
      return card.children[0].textContent;
    };
    const inCompare = (left, right) => {
      const container = new Element("div");
      compare.render(container, compare.comparison(left, { ...right, id: B }));
      const row = container.all((n) => n.className === "compare__brief-row").find((n) => n.dataset.row === "compare_next");
      return [row.children[0].textContent, ...row.children.slice(1).map((cell) =>
        [cell.children[0].className, cell.children[0].textContent])];
    };
    const kind = (text) => ["compare__brief-kind", text];
    try {
      for (const [language, name, labels] of [
        ["English", "Next", { gate: "First thing to settle", route: "Preferred route", step: "First recommended step",
          opportunity: "An opportunity on the scorecard" }],
        ["Simplified Chinese", "下一步", { gate: "先要确认的事", route: "首选路线", step: "建议的第一步",
          opportunity: "评分卡列出的一个机会" }],
      ]) {
        i18n.setLanguage(language);
        for (const [left, one] of Object.entries(kinds)) {
          assert.equal(onItsPage(one), labels[left], `${left} on its own page, ${language}`);
          for (const [right, other] of Object.entries(kinds)) {
            assert.deepEqual(inCompare(one, other), [name, kind(labels[left]), kind(labels[right])], `${left} | ${right}`);
          }
        }
      }
    } finally {
      i18n.setLanguage("English");
    }
    // A side without a first step has no label over its dash.
    const container = new Element("div");
    compare.render(container, compare.comparison(kinds.step, run(B, "completed", SCORES_B, "")));
    const row = container.all((n) => n.className === "compare__brief-row").find((n) => n.dataset.row === "compare_next");
    assert.deepEqual([row.children[2].textContent, row.children[2].children.length], ["—", 0]);
  },
  // At 390 px a conclusion with four conditions made its half of the row
  // 651 px high. What follows its first sentence is in a part of its own, which
  // the style sheet folds on a phone (test_run_comparison.py reads the rules).
  async folded_conclusion() {
    const i18n = await import("../../web/static/js/i18n.js");
    Object.assign(globalThis.document, { querySelectorAll: () => [], documentElement: {} });
    const asked = { decision_gate: { mode: "decision_support", go_no_go_allowed: true } };
    const conditions = ["Module data [A1, A2, A3].", "Freedom to operate [P1, P3].", "A buyer.", "A budget."];
    const conclude = (id, items, statement = "The conclusion is DEFER, on these conditions [P1, P2, P3]:") => ({
      ...run(id, "completed", SCORES_A, REPORT, asked),
      decision: { asked: true, question: {}, conclusion: { status: "stated", verdict: "defer", statement,
        follows: [], items, listed: items.length } } });
    const cells = (left, right) => {
      const container = new Element("div");
      compare.render(container, compare.comparison(left, right));
      return container.all((n) => n.className === "compare__brief-row")
        .find((n) => n.dataset.row === "compare_verdict").children.slice(1);
    };
    const [a, b] = cells(conclude(A, conditions), conclude(B, conditions));
    const [lead, rest, more] = a.children;
    assert.deepEqual(a.children.map((n) => n.className),
      ["compare__brief-lead", "compare__brief-rest", "brief__expand compare__brief-more"]);
    assert.equal(lead.textContent, "DEFER: “The conclusion is DEFER, on these conditions [P1–P3]:");
    assert.equal(rest.textContent, " Module data [A1–A3]. Freedom to operate [P1, P3]. A buyer. A budget.”");
    assert.equal(a.dataset.tone, "warning");
    // A button of its own, so a press and Enter do the same.
    assert.deepEqual([more.tag, more.type, more.textContent, more.attributes["aria-expanded"]],
      ["button", "button", "Show the whole conclusion", "false"]);
    assert.equal(a.dataset.open, undefined);
    more.onclick();
    assert.deepEqual([a.dataset.open, more.attributes["aria-expanded"]], ["true", "true"]);
    assert.equal(b.dataset.open, undefined, "the other side stays folded");
    assert.equal(b.children[2].attributes["aria-expanded"], "false");

    // Nothing under the first sentence: nothing to fold.
    const [plain] = cells(conclude(A, [], "The conclusion is DEFER until data exist [A2]."), conclude(B, conditions));
    assert.deepEqual([plain.children.length, plain.textContent],
      [0, "DEFER: “The conclusion is DEFER until data exist [A2].”"]);
    try {
      i18n.setLanguage("Simplified Chinese");
      const [zh] = cells(conclude(A, conditions), conclude(B, conditions));
      assert.equal(zh.children[2].textContent, "显示完整结论");
    } finally {
      i18n.setLanguage("English");
    }
  },
  // The rows wrote "[P1, P2, P3, P4, P5, P6, P7, P8]" where the page has "[P1–P8]".
  citations() {
    const scores = { ...SCORES_A, key_risks: ["Lack of field data [P1, P2, P3], costs [P1, P3] and scale [A1, A2, M3]"],
      key_opportunities: ["License to a module maker [M1，M2，M3，M4]."] };
    const container = new Element("div");
    compare.render(container, compare.comparison(run(A, "completed", scores, ""), run(B, "completed", SCORES_B)));
    const cell = (name) => container.all((n) => n.className === "compare__brief-row")
      .find((n) => n.dataset.row === name).children[1];
    assert.equal(cell("compare_risk").textContent, "Lack of field data [P1–P3], costs [P1, P3] and scale [A1, A2, M3]");
    assert.equal(cell("compare_next").children[1].textContent, "License to a module maker [M1–M4].");
  },
  // The words before a deferred route are the page's: they stay out of the
  // report's language, and the press that completes the route leaves them.
  async next_step_lead() {
    const i18n = await import("../../web/static/js/i18n.js");
    Object.assign(globalThis.document, { querySelectorAll: () => [], documentElement: {} });
    const lead = "如果决定推进，首选路线是：";
    const route = "ترخيص التقنية لشركة مصنعة للوحدات.";
    const long = `${"ترخيص التقنية لشركة مصنعة للوحدات ".repeat(12)}في السوق.`;
    const on = (id, words, verdict) => ({
      ...run(id, "completed", SCORES_A, `# Report\n\n## Commercialization Opportunities\n\n- **Primary commercialization route:** ${words}\n`,
        { output_language: "Arabic", decision_gate: { mode: "decision_support", go_no_go_allowed: true } }),
      decision: { asked: true, question: {}, conclusion: { status: "stated", verdict, statement: "The conclusion.", follows: [], items: [] } },
    });
    const cells = (left, right) => {
      const container = new Element("div");
      compare.render(container, compare.comparison(left, right));
      return container.all((n) => n.className === "compare__brief-row").find((n) => n.dataset.row === "compare_next")
        .children.slice(1).map((cell) => cell.children.slice(1));
    };
    const view = (n) => [n.className, n.lang, n.dir, n.textContent];
    i18n.setLanguage("Simplified Chinese");
    try {
      const [deferred, go] = cells(on(A, route, "defer"), on(B, route, "go"));
      assert.deepEqual(deferred.map(view), [["compare__brief-own", undefined, undefined, lead],
        ["compare__brief-text", "ar", "rtl", route]]);
      assert.deepEqual(go.map(view), [["compare__brief-text", "ar", "rtl", route]], "no words of the page, no piece for them");
      const [[own, text, button]] = cells(on(A, long, "defer"), on(B, route, "go"));
      assert.ok(text.textContent.endsWith("…") && long.startsWith(text.textContent.slice(0, -1)));
      button.onclick();
      assert.deepEqual([own, text].map(view), [["compare__brief-own", undefined, undefined, lead],
        ["compare__brief-text", "ar", "rtl", long]]);
    } finally {
      i18n.setLanguage("English");
    }
  },
  // Each side's summary, key risk and next step quote its own report, so they
  // carry that report's language; the labels, the button that completes a cut
  // step and the "—" of a missing value stay in the interface's (#788).
  report_language() {
    // One sentence, longer than a cell shows (as `next_step_expand`'s).
    const long = `${"许可给一家成熟的组件制造商，签订限定领域的协议，因为专利族覆盖复合结与钝化层，".repeat(6)}`
      + "而封装和放大问题可以由被许可方在其自己的中试线上回答。";
    const zhReport = "# 报告\n\n## Executive summary\n\n该技术处于中试阶段。更多内容如下。\n\n"
      + `## Commercialization Opportunities\n\n1. ${long}\n`;
    const zhScores = { ...SCORES_A, key_risks: ["缺少现场数据"] };
    const on = (id, scores, report, language) => run(id, "completed", scores, report,
      language === undefined ? {} : { output_language: language });
    const rows = (left, right) => {
      const container = new Element("div");
      compare.render(container, compare.comparison(left, right));
      const byRow = {};
      for (const row of container.all((n) => n.className === "compare__brief-row")) {
        byRow[row.dataset.row] = { label: row.children[0].lang, cells: row.children.slice(1) };
      }
      return byRow;
    };
    const marks = (cell) => [cell.lang, cell.dir];

    const mixed = rows(on(A, zhScores, zhReport, "Simplified Chinese"), on(B, SCORES_B, REPORT, "English"));
    assert.deepEqual(mixed.compare_summary.cells.map(marks), [["zh-CN", undefined], ["en", undefined]]);
    assert.deepEqual(mixed.compare_risk.cells.map(marks), [["zh-CN", undefined], ["en", undefined]]);
    assert.deepEqual(mixed.compare_risk.cells.map((n) => n.textContent), ["缺少现场数据", "Manufacturing scale"]);
    // A's next step was cut: its words carry the language, the cell and its button do not.
    const [cut, fits] = mixed.compare_next.cells;
    const [kind, text, button] = cut.children;
    assert.equal(button.textContent, "Show the whole sentence");
    assert.deepEqual([marks(cut), marks(kind), marks(text), marks(button)],
      [[undefined, undefined], [undefined, undefined], ["zh-CN", undefined], [undefined, undefined]]);
    assert.deepEqual([marks(fits), marks(fits.children[1])], [[undefined, undefined], ["en", undefined]]);
    for (const row of Object.values(mixed)) assert.equal(row.label, undefined, "a row's label is the interface's");
    // Rows that do not quote the report are left alone.
    for (const name of ["compare_strongest", "compare_weakest", "compare_sources"]) {
      assert.deepEqual(mixed[name].cells.map(marks), [[undefined, undefined], [undefined, undefined]], name);
    }

    // A side with nothing to say shows the interface's "—", unmarked.
    const empty = rows(on(A, { ...SCORES_A, key_risks: [] }, REPORT, "English"), on(B, zhScores, zhReport, "Simplified Chinese"));
    assert.deepEqual(empty.compare_risk.cells.map((n) => [n.textContent, n.lang]), [["—", undefined], ["缺少现场数据", "zh-CN"]]);

    // An unknown language adds nothing; Arabic also reads right to left.
    const other = rows(on(A, SCORES_A, REPORT, undefined), on(B, SCORES_B, REPORT, "Arabic"));
    assert.deepEqual(other.compare_summary.cells.map(marks), [[undefined, undefined], ["ar", "rtl"]]);
    assert.deepEqual(rows(on(A, SCORES_A, REPORT, "Klingon"), on(B, SCORES_B, REPORT, "constructor"))
      .compare_summary.cells.map(marks), [[undefined, undefined], [undefined, undefined]]);
  },
  async scoring_profiles() {
    Object.assign(globalThis.document, { querySelectorAll: () => [], documentElement: {} });
    const i18n = await import("../../web/static/js/i18n.js");
    const loaded = async (id, sources) => {
      globalThis.fetch = async (url) => {
        const path = String(url);
        if (path.endsWith("/sources")) return sources instanceof Error
          ? Promise.reject(sources) : response(200, sources);
        if (path.endsWith("/scores")) return response(200, SCORES_A);
        if (path.includes("/report?")) return response(200, REPORT);
        return response(200, { state: "completed", topic: "Same topic" });
      };
      return compare.load(id);
    };
    const cases = [
      [{ weight_profile: "industrial" }, { weight_profile: "biomedical" }, true,
        ["Industrial", "Biomedical"], ["工业制造", "生物医药"]],
      [{ weight_profile: "material_science" }, { weight_profile: "clean_tech" }, true,
        ["Materials", "Clean tech"], ["材料", "清洁技术"]],
      [{ weight_profile: "software_ai" }, { weight_profile: "software_ai" }, false,
        ["Software / AI", "Software / AI"], ["软件 / AI", "软件 / AI"]],
      [{}, { weight_profile: "materials_future" }, false,
        ["Not recorded", "Unrecognized profile (materials_future)"], ["未记录", "无法识别的领域（materials_future）"]],
      [new Error("offline"), { weight_profile: "clean_tech" }, false,
        ["Could not be read", "Clean tech"], ["无法读取", "清洁技术"]],
    ];
    for (const [leftSources, rightSources, different, english, chinese] of cases) {
      const left = await loaded(A, leftSources);
      const right = await loaded(B, rightSources);
      await Promise.all([left.profile, right.profile]);
      for (const [language, labels, title, notice] of [
        ["English", english, "Scoring profile", "These two scores use different weights, so part of the difference comes from the weights and not from the ratings. Compare the single dimensions instead."],
        ["Simplified Chinese", chinese, "评分所用的领域", "两个总分使用的权重不同，差值有一部分来自权重，而不是评级。请对照各项评级。"],
      ]) {
        i18n.setLanguage(language);
        const box = new Element("div");
        compare.render(box, compare.comparison(left, right));
        await Promise.resolve();
        const row = box.find((n) => n.className === "compare__profile-row");
        assert.ok(row, "a profile row is shown");
        assert.deepEqual(row.children.slice(0, 3).map((n) => n.textContent), [title, ...labels]);
        const notes = box.all((n) => n.className === "compare__profile-note" && !n.hidden);
        assert.deepEqual(notes.map((n) => n.textContent), different ? [notice] : []);
        const overall = box.find((n) => n.className === "compare__row--overall");
        assert.deepEqual(overall.children.slice(1).map((n) => n.textContent), ["48.6", "48.6", "0"],
          "profiles do not change scores or differences");
      }
    }
    i18n.setLanguage("English");
    const unfinished = { ...await loaded(A, { weight_profile: "industrial" }),
      status: { state: "failed" } };
    const other = await loaded(B, { weight_profile: "biomedical" });
    await Promise.all([unfinished.profile, other.profile]);
    const box = new Element("div");
    compare.render(box, compare.comparison(unfinished, other));
    await Promise.resolve();
    assert.equal(box.find((n) => n.className === "compare__profile-note").hidden, true,
      "a run without a score cannot establish a difference between scores");
  },
  async late_scoring_profiles() {
    let release;
    const delayed = new Promise((resolve) => { release = resolve; });
    const seen = [];
    globalThis.fetch = async (url) => {
      const path = String(url);
      seen.push(path);
      if (path.endsWith("/sources")) return path.includes(A) ? delayed : response(200, { weight_profile: "industrial" });
      if (path.endsWith("/scores")) return response(200, SCORES_A);
      if (path.includes("/report?")) return response(200, REPORT);
      return response(200, { state: "completed", topic: "Same topic" });
    };
    const timeout = new Promise((_, reject) => setTimeout(() => reject(Error("profile blocked the table")), 1000).unref());
    const [left, right] = await Promise.race([Promise.all([compare.load(A), compare.load(B)]), timeout]);
    assert.ok(seen.includes(`/api/runs/${A}/sources`), "the sources read was started");
    const box = new Element("div");
    compare.render(box, compare.comparison(left, right));
    await Promise.resolve();
    assert.ok(box.find((n) => n.className === "compare__row--overall"), "scores are drawn before sources arrive");
    const oldRow = box.find((n) => n.className === "compare__profile-row");
    assert.ok(oldRow);
    assert.equal(oldRow.children[1].textContent, "Loading…");
    assert.equal(oldRow.children[2].textContent, "Industrial");
    // Draw a different pair before the first sources request returns. The old
    // response may update its detached row but cannot change the current pair.
    const replacement = { ...left, id: "other", profile: Promise.resolve({ state: "recorded", name: "clean_tech" }) };
    compare.render(box, compare.comparison(replacement, right));
    await Promise.resolve();
    const current = box.find((n) => n.className === "compare__profile-row");
    release(response(200, { weight_profile: "biomedical" }));
    await left.profile;
    await Promise.resolve();
    assert.deepEqual(current.children.slice(1, 3).map((n) => n.textContent), ["Clean tech", "Industrial"]);
    assert.equal(box.find((n) => n.className === "compare__profile-note").textContent,
      "These two scores use different weights, so part of the difference comes from the weights and not from the ratings. Compare the single dimensions instead.");
  },
  async loads_the_decision_only_when_asked() {
    // The reads the comparison makes, through the shipped api.js and a scripted fetch.
    const asked = { decision_gate: { mode: "decision_support", go_no_go_allowed: true } };
    const seen = [];
    const scripted = (answers) => { globalThis.fetch = async (url) => {
      const path = String(url);
      seen.push(path);
      const [status, body] = answers(path);
      const json = typeof body !== "string";
      return { ok: status < 400, status, headers: { get: () => (json ? "application/json" : "text/markdown") },
        json: async () => body, text: async () => (json ? JSON.stringify(body) : body) };
    }; };
    const answers = (status, decision) => (path) => (path.endsWith("/decision") ? decision
      : path.endsWith("/scores") ? [200, SCORES_A] : path.includes("/report") ? [200, REPORT]
      : [200, { run_id: A, state: "completed", topic: "T", ...status }]);
    const reply = { run_id: A, asked: true, question: null, conclusion: { status: "not_stated" } };

    scripted(answers(asked, [200, reply]));
    const loaded = await compare.load(A);
    assert.deepEqual(loaded.decision, reply);
    assert.equal(seen.filter((path) => path.endsWith(`/api/runs/${A}/decision`)).length, 1);

    seen.length = 0;
    scripted(answers({ decision_gate: { mode: "orientation", go_no_go_allowed: false } }, [200, reply]));
    assert.equal((await compare.load(A)).decision, null);
    assert.equal(seen.some((path) => path.endsWith("/decision")), false, "a run that was not asked is not asked about");

    scripted(answers(asked, [500, { detail: "boom" }]));
    const failed = await compare.load(A);
    assert.equal(failed.decision, undefined, "a failed read is kept apart from no conclusion");
    assert.equal(compare.comparison(failed, run(B, "completed", SCORES_B)).sides[0].decision.verdict.text,
      "The report's conclusion could not be read");
  },
  async dates() {
    // An English interface in a Chinese browser showed "2026年11月18日 19:34"
    // here and "16 Nov 2026" in the keys panel (2026-11-20): this card asked
    // the browser's locale, the panel the interface's. The time is the
    // reader's own clock, and the card says so.
    const i18n = await import("../../web/static/js/i18n.js");
    // setLanguage repaints the marked-up page; this one has none.
    Object.assign(globalThis.document, { querySelectorAll: () => [], documentElement: {} });
    const original = Date.prototype.toLocaleString;
    const asked = [];
    Date.prototype.toLocaleString = function (locale, options) { asked.push(locale); return original.call(this, locale, options); };
    try {
      const when = (language) => {
        i18n.setLanguage(language);
        const container = new Element("div");
        compare.render(container, compare.comparison(run(A, "completed", SCORES_A), run(B, "completed", SCORES_B)));
        return container.all((n) => n.className === "compare__when tabular").map((n) => n.textContent);
      };
      const options = { dateStyle: "medium", timeStyle: "short" };
      const started = compare.startedAt(A);
      assert.deepEqual(when("English")[0], `${original.call(started, "en-GB", options)} (your local time)`);
      assert.deepEqual(when("Simplified Chinese")[0], `${original.call(started, "zh-CN", options)}（本地时间）`);
      assert.deepEqual([...new Set(asked)], ["en-GB", "zh-CN"], "never the browser's own locale");
    } finally {
      Date.prototype.toLocaleString = original;
      i18n.setLanguage("English");
    }
  },
};
assert.ok(scenarios[process.argv[2]], "Unknown contract scenario");
await scenarios[process.argv[2]]();
console.log(`PASS ${process.argv[2]}`);
