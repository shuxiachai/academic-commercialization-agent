/* Live run: stage model, polling, and the progress view. */

import * as api from "./api.js";
import { t, language as uiLanguage, locale } from "./i18n.js";

/* ── Stage model ───────────────────────────────────────────────────────
 * The worker reports one free-text stage string at a time. The UI shows the
 * whole pipeline at once so a waiting user can see what is done and what is
 * left, which means mapping that string onto a fixed sequence.
 *
 * Matching is by substring against the worker's own labels
 * (pipeline_worker.py). Exact equality would break on any wording change,
 * and the labels carry en dashes and interpuncts that are easy to mistype.
 */
const STAGES = [
  { id: "sources",  match: "Source Collection", key: "stage_sources",  nodes: ["retrieval"] },
  { id: "evidence", match: "Phase 1",           key: "stage_evidence", nodes: ["academic", "patent", "market"] },
  { id: "report",   match: "Agent 4",           key: "stage_report",   nodes: ["writer"] },
  { id: "review",   match: "Agent 5",           key: "stage_review",   nodes: ["reviewer"] },
  { id: "scoring",  match: "Agent 6",           key: "stage_scoring",  nodes: ["scorer"] },
];

/* The stages a resumed run took whole from the run it continues: every
 * checkpoint behind the stage was reused (the node names are the
 * checkpoints' own, checkpoint_runtime.TASK_NODES plus "retrieval"; a test
 * holds the lists together). A stage of which only part was reused ran here
 * and is not one of these. Empty for a run that reused nothing. */
export function reusedStages(recovery) {
  const reused = recovery?.state === "reused" && Array.isArray(recovery.reused_nodes) ? recovery.reused_nodes : [];
  return new Set(STAGES.filter((s) => s.nodes.every((node) => reused.includes(node))).map((s) => s.id));
}

// "unknown" is absent on purpose: a runtime record was unreadable, which says
// nothing about whether the run finished. Treating it as terminal would stop
// polling and show a still-running analysis as over.
const TERMINAL = new Set(["completed", "failed", "cancelled", "timeout"]);

// A read failure or an initial request still in flight is not a terminal
// outcome. Share this boundary with actions rather than treating all states
// except running as permission to delete retained artifacts.
export const isTerminalState = (state) => TERMINAL.has(state);

/** Index of the stage a status string refers to, or -1 when unrecognised. */
function stageIndex(stage) {
  if (!stage) return -1;
  return STAGES.findIndex((s) => stage.includes(s.match));
}

/**
 * Seconds spent in each stage, by stage id, from the API's stage_timings.
 *
 * With `recovery`, a resumed run's seconds are shown where they were spent.
 * Until 2026-11-19 the worker left a resume's stage on the evidence phase
 * until its first task completed, so a resume that only scored recorded its
 * scoring time under "Phase 1": the production resume of 2026-11-18 still
 * read "Evidence 3:33" in its timing fold. Those records are not rewritten.
 * But a stage a run took whole from the earlier run ran nothing in it, so
 * seconds recorded under one were spent in the first step the run did run,
 * which its own record names (`recovery.next_node`), and are shown there.
 * The first stage is left alone: its seconds are the run starting up, under
 * that label then and now. A record written since has no seconds under a
 * reused stage, and a run that reused nothing has no reused stage: for
 * both, nothing moves.
 */
function stageSeconds(timings, recovery = null) {
  const seconds = {};
  for (const timing of Array.isArray(timings) ? timings : []) {
    const index = stageIndex(timing?.stage);
    if (index === -1 || !Number.isFinite(timing.duration_seconds)) continue;
    const { id } = STAGES[index];
    seconds[id] = (seconds[id] ?? 0) + timing.duration_seconds;
  }
  const reused = reusedStages(recovery);
  const began = STAGES.find((s) => s.nodes.includes(recovery?.next_node));
  if (began && !reused.has(began.id)) {
    for (const stage of STAGES.slice(1)) {
      if (!reused.has(stage.id) || seconds[stage.id] == null) continue;
      seconds[began.id] = (seconds[began.id] ?? 0) + seconds[stage.id];
      delete seconds[stage.id];
    }
  }
  return seconds;
}

/**
 * Per-stage state for the current status, with the time each stage took.
 *
 * "Done" is reported as its own stage rather than as the last one, so a
 * completed run marks every stage done instead of leaving the final one
 * looking stuck.
 *
 * `expected` is the API's `resume_expected`: for a resumed run whose worker
 * has not yet said where it starts, the stages it is expected to take from
 * the run it continues. The API stops sending it once the worker has said,
 * and the worker's own `recovery` is then read alone. Until 2026-11-27 a
 * resume's page showed all five stages as not started for its first ten
 * seconds or so, then marked four of them reused, which read as a run
 * starting over and then changing its mind.
 */
export function stageStates(stage, state, timings = [], recovery = null, expected = null) {
  // The mutable stage can still say Done when a stronger outcome is damaged
  // or the process failed during finalization. Only verified completion may
  // paint every stage green; unknown cannot certify even a partial prefix.
  const done = state === "completed";
  const failed = state === "failed" || state === "timeout";
  const current = stageIndex(stage);
  const seconds = stageSeconds(timings, recovery);
  const running = state === "running";
  const cancelled = state === "cancelled";
  // While the API still sends an expectation, the worker has not said where
  // it starts: its own record then names at most the retrieval it has
  // checked (written while its stage is still the first one), and taken
  // alone would draw three reused stages as not started for that second.
  const expecting = running && Array.isArray(expected?.reused_nodes) ? expected.reused_nodes : null;
  const checked = recovery?.state === "reused" && Array.isArray(recovery.reused_nodes) ? recovery.reused_nodes : [];
  const reused = reusedStages(expecting ? { state: "reused", reused_nodes: [...expecting, ...checked] } : recovery);

  const stateOf = (i) => {
    if (state === "unknown") return "pending";
    // A stage a running or cancelled resume takes from the earlier run is
    // that run's wherever the worker's stage line is: it is not run here, so
    // it is neither this run's current step nor one still to come. A
    // cancelled resume keeps those markers: cancelling did not undo the
    // earlier run's work, and the row it stopped in is the first one it ran.
    if ((running || cancelled) && reused.has(STAGES[i].id)) return "reused";
    // A finished stage this run did not run itself is said to be the earlier
    // run's: "done" with a time beside it would claim work that was not done
    // here. Only a finished row: past the reused rows above, the stage a run
    // is in, or stopped in, is its own.
    const finished = reused.has(STAGES[i].id) ? "reused" : "done";
    if (done) return finished;
    if (current === -1) return "pending";
    if (i < current) return finished;
    if (i > current) return "pending";
    if (failed) return "failed";
    return cancelled ? "stopped" : "active";
  };
  // A pending row shows no time, even when an unverifiable outcome has
  // repainted stages the worker did record as finished. Nor does a reused
  // one: the seconds it took were the earlier run's.
  return STAGES.map((s, i) => {
    const rowState = stateOf(i);
    const timed = rowState !== "pending" && rowState !== "reused";
    return { ...s, state: rowState, seconds: timed ? seconds[s.id] ?? null : null };
  });
}

/* ── Polling ───────────────────────────────────────────────────────────
 * Intervals widen as a run settles in. Source collection produces visible
 * changes every few seconds; the agent phase can sit on one stage for a
 * minute, and polling it at the same rate is wasted traffic.
 */
function intervalFor(elapsedMs) {
  if (elapsedMs < 20_000) return 1200;
  if (elapsedMs < 90_000) return 2500;
  return 4000;
}

/**
 * Follow a run to completion.
 *
 * Returns a handle with stop(); the caller must call it when leaving the
 * view, or a poll loop outlives the run it was watching.
 *
 * The handle's poll() asks now rather than at the next interval, for the
 * moment the page has just changed the run itself: after a cancel, a run
 * past its first ninety seconds went on reading "running" for up to four.
 * One question is out at a time. If one is already out, its answer may have
 * been formed before the change, so one more follows it at once.
 *
 * `first`, when given, is a getProgress(runId, 0) promise sent before the
 * follow began; its answer (or failure) is taken as the first poll's.
 */
export function follow(runId, { onUpdate, onDone, onError, onConnection }, { first = null } = {}) {
  let stopped = false;
  let ended = false;
  let asking = false;
  let askAgain = false;
  let seenSteps = 0;
  let timer = null;
  let lastSuccessAt = null;
  const startedAt = Date.now();

  /* One question. Resolves to whether the run is still worth asking about. */
  async function ask() {
    try {
      // `first` is a read of this run already sent, from the start of the
      // log (app.js startBootReads, beside the boot's access check): it is
      // the first question's answer, and every later one is asked here.
      const reply = first ?? api.getProgress(runId, seenSteps);
      first = null;
      const progress = await reply;
      if (stopped) return false;

      lastSuccessAt = Date.now();
      onConnection?.({ state: "connected", lastSuccessAt });

      // A rejected physical line still advances the server cursor. Fall back
      // only for old deployments which have not introduced this field yet.
      seenSteps = Number.isSafeInteger(progress.steps_next_cursor)
        && progress.steps_next_cursor >= seenSteps
        ? progress.steps_next_cursor : seenSteps + progress.steps.length;
      onUpdate?.(progress);

      if (TERMINAL.has(progress.state)) {
        onDone?.(progress);
        return false;
      }
    } catch (err) {
      if (stopped) return false;
      // Retry reads, but never present silence as evidence that the worker
      // still runs. A later successful poll clears this independent warning.
      onConnection?.({ state: err.status === 404 ? "missing" : "stale", lastSuccessAt });
      // A transient failure should not end the run view: the worker may
      // still be fine and the next tick may well succeed. Only a 404 means
      // the run genuinely is not there.
      if (err.status === 404) {
        onError?.(err);
        return false;
      }
    }
    return true;
  }

  async function tick() {
    if (stopped || ended) return;
    timer = null;
    asking = true;
    const goOn = await ask();
    asking = false;
    if (stopped) return;
    if (!goOn) {
      ended = true;
      return;
    }
    if (askAgain) {
      askAgain = false;
      tick();
      return;
    }
    timer = setTimeout(tick, intervalFor(Date.now() - startedAt));
  }

  tick();

  return {
    stop() {
      stopped = true;
      if (timer) clearTimeout(timer);
    },
    poll() {
      if (asking) {
        askAgain = true;
        return;
      }
      if (timer) clearTimeout(timer);
      tick();
    },
  };
}

/* ── Formatting ────────────────────────────────────────────────────── */

const UNSAFE_FILENAME_CHARS = /[/\\:*?"<>|\x00-\x1f\x7f]/g;
const DOWNLOAD_NAME_LIMIT = 60;

export function markdownDownloadName(topic, runId) {
  const raw = String(topic ?? "").trim();
  if (!raw || raw === "…") return `${runId}.md`;
  const cleaned = raw
    .replace(UNSAFE_FILENAME_CHARS, "-")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^[-.]+|[-.]+$/g, "");
  if (!cleaned) return `${runId}.md`;
  let cut = cleaned;
  if (cut.length > DOWNLOAD_NAME_LIMIT) {
    const head = cut.slice(0, DOWNLOAD_NAME_LIMIT);
    const at = head.lastIndexOf("-");
    cut = (at >= DOWNLOAD_NAME_LIMIT / 2 ? head.slice(0, at) : head).replace(/^[-.]+|[-.]+$/g, "");
  }
  return cut ? `${cut}-${runId}.md` : `${runId}.md`;
}

export function formatDuration(seconds) {
  if (seconds == null) return "—";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function sourceSummary(counts) {
  if (!counts) return "";
  const { academic = 0, patent = 0, market = 0 } = counts;
  const total = academic + patent + market;
  if (!total) return "";
  return `${total} ${t("sources_suffix")} · ${academic} ${t("academic")}`
       + ` · ${patent} ${t("patent")} · ${market} ${t("market")}`;
}

/* "$0.0123" for the detail inside the fold, which keeps four places where
 * the heading rounds to two; a positive sum too small for four is not "$0". */
function detailMoney(value) {
  return value > 0 && value < 0.00005 ? say("usage_detail_under", { cost: "$0.0001" }) : `$${value.toFixed(4)}`;
}

/**
 * What the assessment's own steps used and cost, as the first sentence
 * inside a run's "Usage & cost" fold (app.js paintHeader); "" where nothing was
 * counted and nothing says the count is short.
 *
 * Tokens are measured and always said. Cost is an estimate from a price the
 * server cannot verify, so it is said only when there is one, and a partial
 * total is said as a floor rather than a figure that looks authoritative. A
 * run whose model has no price says its tokens and no dollar figure at all
 * (the fold's heading says why), which is the reason this is not simply
 * `cost ?? 0`. An unavailable record, or a zero that may be short, is said as
 * one, never as zero.
 *
 * It said "105.5k tokens · Crew nodes only" until 2026-11-30: the pipeline's
 * name for its steps, which, followed by the helper ledger's "excludes
 * Crew", read as the page contradicting itself (tests/test_owner_look_findings.py).
 */
function endedBeforeAnyStep(usage, accounting, run) {
  if (!run || typeof run !== "object") return false;
  if (accounting?.state !== "unavailable"
    || accounting.in_flight_request_may_have_spent !== false
    || usage?.collection_error
    || usage?.total_tokens) {
    return false;
  }
  if (!TERMINAL.has(run.state) || run.state === "completed") return false;
  if (Array.isArray(run.runtime_metadata_unreadable) && run.runtime_metadata_unreadable.includes("usage")) {
    return false;
  }
  if (run.status_record_state === "unreadable" || run.status_record_state === "missing") return false;
  if (run.steps_read_state === "partial" || run.steps_read_state === "unavailable") return false;
  const hasProgress = Array.isArray(run.steps)
    || Number.isSafeInteger(run.steps_next_cursor)
    || typeof run.stage === "string"
    || Array.isArray(run.stage_timings);
  if (!hasProgress) return false;
  if (Array.isArray(run.steps) && run.steps.length > 0) return false;
  if (Number.isSafeInteger(run.steps_next_cursor) && run.steps_next_cursor > 0) return false;
  if (run.stage === "Done" || stageIndex(run.stage) > 0) return false;
  if (Array.isArray(run.stage_timings) && run.stage_timings.some((item) => stageIndex(item?.stage) > 0)) {
    return false;
  }
  if (Array.isArray(run.artifacts) && run.artifacts.some((name) => name !== "sources")) return false;
  if (Array.isArray(run.checkpointing?.committed_nodes)
    && run.checkpointing.committed_nodes.some((node) => node !== "retrieval")) {
    return false;
  }
  return true;
}

export function usageSummary(usage, accounting = null, run = "") {
  // An unavailable collector can still leave numeric defaults in its payload.
  // Honor the accounting fact before looking at either tokens or prices.
  if (endedBeforeAnyStep(usage, accounting, run)) return say("usage_detail_steps_none");
  if (accounting?.state === "unavailable") return say("usage_detail_steps_unread");
  const floor = accounting?.state === "lower_bound";
  if (!usage || !usage.total_tokens) {
    // Zero observed counters can still be a lower bound when a provider
    // accepted an in-flight request but never returned its usage payload.
    return floor ? say("usage_detail_steps_partial") : "";
  }
  const cost = Number.isFinite(usage.cost_usd) && usage.cost_usd > 0
    ? say(floor || !usage.cost_complete ? "usage_detail_cost_floor" : "usage_detail_cost", { cost: detailMoney(usage.cost_usd) })
    : "";
  const scope = usage.accounting_scope === "crew_nodes" ? "" : say("usage_detail_scope_unknown");
  return say(floor ? "usage_detail_steps_floor" : "usage_detail_steps",
    { tokens: tokenAmount(usage.total_tokens), cost: cost + scope });
}

/**
 * The helper calls' sentence inside the fold: search planning, translation
 * and reading a PDF, which the assessment's steps do not count, and what
 * neither figure includes. The ledger is read exactly as auxiliarySummary
 * reads it (one check of its shape), and a record that is missing or cannot
 * be read is said as such, never as none. Its sum is said beside the steps',
 * never added to it. A run started with a preview's search plan says so after
 * it: the preview was a request made before the run existed, which neither
 * ledger counts. Only `true` says it; false and unknown read as before.
 */
export function auxiliarySentence(value, searchPlan = null, state = "") {
  const fromPreview = searchPlan === true;
  const ended = TERMINAL.has(state);
  const limits = (helpers) => say("usage_detail_limits", { helpers })
    + (fromPreview ? say("usage_detail_search_plan") : "");
  const recordState = auxiliaryState(value);
  if (recordState !== "recorded") return limits(say(`usage_detail_helpers_${recordState}`));
  const writeFailed = value.record_state === "write_failed" ? say("usage_detail_helpers_write_failed") : "";
  const pdf = value.pdf_reference?.relation === "reference_only" ? say("usage_detail_helpers_pdf") : "";
  if (value.call_count === 0) {
    if (value.coverage === "complete" || ended) {
      return limits(say(fromPreview ? "usage_detail_helpers_none_run" : "usage_detail_helpers_none") + writeFailed + pdf);
    }
    return limits(say(fromPreview ? "usage_detail_helpers_none_run_so_far" : "usage_detail_helpers_none_so_far")
      + writeFailed + pdf);
  }
  const recordedCalls = Array.isArray(value.calls) ? value.calls : [];
  const failedCount = recordedCalls.filter((call) => call?.outcome === "call_failed").length;
  if (typeof value.call_count === "number" && failedCount > 0 && failedCount === value.call_count && value.observed_tokens === null) {
    const failed = say(failedCount === 1 ? "usage_detail_helpers_failed_one" : "usage_detail_helpers_failed_many", {
      calls: failedCount,
    });
    return limits(failed + writeFailed + pdf);
  }
  const otherCount = typeof value.call_count === "number" ? value.call_count - failedCount : null;
  const tokens = value.observed_tokens === null
    ? say("usage_detail_helper_tokens_unknown")
    : say("usage_detail_helper_tokens", { tokens: tokenAmount(value.observed_tokens) });
  let partial = value.coverage !== "complete" || !value.cost_complete;
  if (failedCount > 0 && otherCount > 0 && recordedCalls.length === value.call_count
      && value.coverage !== "pending" && value.record_state !== "write_failed") {
    const nonFailed = recordedCalls.filter((call) => call?.outcome !== "call_failed");
    const allAccounted = nonFailed.every((call) => call?.state === "settled" && call?.total_tokens != null);
    const allPriced = allAccounted && nonFailed.every((call) => Number.isFinite(call?.observed_cost_usd));
    partial = !(allAccounted && allPriced);
  }
  const cost = value.observed_cost_usd > 0
    ? say(partial ? "usage_detail_cost_floor" : "usage_detail_cost", { cost: detailMoney(value.observed_cost_usd) }) : "";
  const calls = value.call_count === null
    ? say("usage_detail_helpers_uncounted", { usage: tokens + cost })
    : say("usage_detail_helpers", {
      calls: otherCount,
      requests: say(otherCount === 1 ? "usage_detail_request_one" : "usage_detail_request_many"),
      usage: tokens + cost,
    }) + (failedCount > 0 ? say("usage_detail_helpers_and_failed", { failed: failedCount }) : "");
  return limits(calls + (partial ? say("usage_detail_helpers_partial") : "") + writeFailed + pdf);
}

/**
 * The line that heads the header's "Usage & cost" fold: what the run used
 * and what that is estimated to have cost, in a reader's words.
 *
 * The fold was headed by its name alone, and opened on the full accounting:
 * "105.5k tokens · Crew nodes only · Auxiliary LLM only · Invocations: 0 ·
 * Observed tokens: 0 · Observed cost estimate: $0 · ...". The only sum in
 * sight was the helper ledger's $0, on a run that had used a hundred
 * thousand tokens. That text is the record and stays inside the fold; this
 * line is what a reader gets without opening it.
 *
 * No sum is ever invented: a run whose model has no price says no cost is
 * shown and names the model, and one whose recorded cost is zero says the
 * cost cannot be estimated; a partial sum is a floor and is said as one. ""
 * where no tokens are on record or the collector says its record is
 * unavailable: the fold then keeps its plain name, and the text inside says
 * why.
 *
 * `fundedBy` is the run's `funded_by`. "cost cannot be estimated: no price
 * on record for qwen3.8-2.4t-a95b" headed every run on the account's saved
 * model and on the deployment's default (production, 2026-11-20): a sentence
 * about this site's price table. A reader who paid with their own key is
 * told where the exact amount is; a run the site paid for is not sent to a
 * console its reader does not have.
 */
export function usageHeadline(usage, accounting = null, fundedBy = null) {
  if (accounting?.state === "unavailable") return "";
  const tokens = usage?.total_tokens;
  if (!Number.isFinite(tokens) || tokens <= 0) return "";
  const floor = accounting?.state === "lower_bound";
  const head = say(floor ? "usage_head_tokens_floor" : "usage_head_tokens", { tokens: tokenAmount(tokens) });

  const names = (list) => [...new Set((Array.isArray(list) ? list : []).filter((name) => typeof name === "string" && name))];
  const models = names((usage.agents ?? []).map((agent) => agent?.model));
  const unpriced = names(usage.unpriced_models);
  const priced = Number.isFinite(usage.cost_usd) && usage.cost_usd > 0;
  let cost;
  if (!priced) {
    // A record from before unpriced_models was kept says nothing but a null
    // cost; its models are the unpriced ones. A zero is not "no price".
    const missing = unpriced.length ? unpriced : usage.cost_usd == null ? models : [];
    const key = fundedBy === "own_keys" ? "usage_head_no_price_own" : "usage_head_no_price";
    cost = missing.length ? say(key, { models: missing.join(", ") }) : say("usage_head_no_cost_plain");
  } else {
    const sum = usage.cost_usd < 0.01 ? say("usage_head_under_a_cent") : `$${usage.cost_usd.toFixed(2)}`;
    if (usage.cost_complete === false && unpriced.length) {
      cost = say("usage_head_cost_missing", { cost: sum, models: unpriced.join(", ") });
    } else {
      const key = floor || usage.cost_complete === false ? "usage_head_cost_floor" : "usage_head_cost";
      cost = models.length ? say(key, { cost: sum, models: models.join(", ") }) : say(key + "_plain", { cost: sum });
    }
  }
  return `${head} · ${cost}`;
}

/* The stage each step's line is named by in the usage tooltip, matched on
 * the start of the crew's role (agents.yaml) as shortEvidenceAnswers() does:
 * the role ends in the run's topic, which read as "Academic Literature
 * Analyst for <topic>: 4986 · —" (production, 2026-12-09). The three
 * analysts share the evidence stage, so each also says which part it is. */
const STEP_STAGES = [
  ["Academic Literature Analyst", "stage_evidence", "group_academic"],
  ["Patent Landscape Analyst", "stage_evidence", "group_patents"],
  ["Market and Competitive Intelligence Analyst", "stage_evidence", "group_market"],
  ["Technology Commercialization Report Writer", "stage_report", null],
  ["Scientific Report Quality Reviewer", "stage_review", null],
  ["Commercialization Readiness Scorer", "stage_scoring", null],
];

function stepName(role) {
  const text = typeof role === "string" ? role.trim() : "";
  const hit = STEP_STAGES.find(([start]) => text.startsWith(start));
  if (!hit) return role;
  const [, stage, part] = hit;
  return part ? t("usage_step_part").replace("{stage}", t(stage)).replace("{part}", t(part)) : t(stage);
}

/**
 * Tooltip spelling out where the cost figure came from, if anywhere.
 *
 * `state` is the run's state: a lower bound on a finished run is a request
 * cut off when the run stopped, not one in flight. The "partial estimate"
 * line needs a model with a price beside one without; where none had one,
 * the fold's heading already says so.
 */
export function usageTitle(usage, accounting = null, run = "") {
  const state = typeof run === "string" ? run : (run?.state ?? "");
  const lines = [];
  if (accounting?.state === "lower_bound") {
    lines.push(t(TERMINAL.has(state) ? "usage_partial_detail_finished" : "usage_partial_detail"));
  } else if (endedBeforeAnyStep(usage, accounting, run)) {
    lines.push(say("usage_detail_steps_none"));
  } else if (accounting?.state === "unavailable") {
    lines.push(t("usage_unavailable_detail"));
  }
  if (!usage || accounting?.state === "unavailable") return lines.join("\n");
  lines.push(t(usage.accounting_scope === "crew_nodes" ? "usage_scope_detail" : "usage_scope_unknown"));
  if (usage.pricing_warnings?.length) lines.push(t("usage_pricing_warning"));
  if (usage.price_basis) lines.push(`${t("price_basis")}: ${usage.price_basis}`);
  const somePriced = usage.agents?.length
    ? usage.agents.some((agent) => Number.isFinite(agent.cost_usd))
    : Number.isFinite(usage.cost_usd);
  if (usage.cost_complete === false && usage.unpriced_models?.length && somePriced) {
    lines.push(t("cost_partial").replace("{models}", usage.unpriced_models.join(", ")));
  }
  for (const agent of usage.agents ?? []) {
    const cost = agent.cost_usd == null ? t("usage_step_no_price") : `$${agent.cost_usd.toFixed(4)}`;
    lines.push(`${stepName(agent.role)}: ${agent.total_tokens} · ${cost}`);
  }
  return lines.join("\n");
}

// Production-only labels written while i18n.js was hash-locked by the SLC
// comparison. That comparison now reads a snapshot (evals/
// source_locator_observer_v1), so new labels may also go in i18n.js.
const AUXILIARY_STRINGS = {
  English: {
    aux_not_recorded: "Auxiliary LLM usage not recorded (not zero)",
    aux_unreadable: "Auxiliary LLM usage unreadable (not zero)",
    aux_scope: "Auxiliary LLM only",
    aux_calls: "Invocations",
    aux_tokens: "Observed tokens",
    aux_estimate: "Observed cost estimate",
    aux_partial: "Incomplete / lower bound",
    aux_write_failed: "Accounting storage failed",
    aux_reference: "PDF extraction is a historical reference, not a new charge",
    aux_limits: "Excludes Crew/search-provider costs; not a full invoice",
  },
  "Simplified Chinese": {
    aux_not_recorded: "辅助 LLM 用量未记录（并非零费用）",
    aux_unreadable: "辅助 LLM 用量不可读（并非零费用）",
    aux_scope: "仅辅助 LLM",
    aux_calls: "调用次数",
    aux_tokens: "已观测 token",
    aux_estimate: "已观测估算费用",
    aux_partial: "不完整／下界",
    aux_write_failed: "用量记录存储失败",
    aux_reference: "PDF 提取仅为历史引用，不是新费用",
    aux_limits: "不含 Crew／搜索提供商费用；不是完整账单",
  },
};

// Run-header labels, kept beside AUXILIARY_STRINGS.
const HEADER_STRINGS = {
  English: {
    usage_details: "Usage & cost",
    tech_details: "Technical details",
    // The fold's heading when the run has tokens on record (usageHeadline).
    usage_head_tokens: "About {tokens} tokens",
    usage_head_tokens_floor: "At least {tokens} tokens",
    usage_head_cost: "estimated cost {cost} at the price on record for {models}",
    usage_head_cost_plain: "estimated cost {cost}",
    usage_head_cost_floor: "estimated cost at least {cost} at the price on record for {models}",
    usage_head_cost_floor_plain: "estimated cost at least {cost}",
    usage_head_cost_missing: "estimated cost at least {cost}; no price on record for {models}",
    usage_head_under_a_cent: "under $0.01",
    usage_head_no_price: "no cost shown, as no unit price is on record yet for {models}",
    usage_head_no_price_own: "no cost shown, as no unit price is on record yet for {models}; see your provider's console for the exact amount",
    usage_head_no_cost_plain: "cost cannot be estimated",
    // Inside the fold (usageSummary, then auxiliarySentence): the assessment's steps, then the helper calls.
    usage_detail_join: " ",
    usage_detail_steps: "This assessment's steps used {tokens} tokens{cost}.",
    usage_detail_steps_floor: "This assessment's steps used at least {tokens} tokens{cost}, as some requests returned no usage.",
    usage_detail_steps_unread: "The usage of this assessment's steps could not be read (which does not mean none).",
    usage_detail_steps_none: "No step of this assessment ran.",
    usage_detail_steps_partial: "The usage of this assessment's steps is only partly on record; the real figure may be higher.",
    usage_detail_cost: ", an estimated {cost}",
    usage_detail_cost_floor: ", an estimated {cost} or more",
    usage_detail_under: "under {cost}",
    usage_detail_scope_unknown: " (what was counted is not on record)",
    usage_detail_helpers_none: "There were no helper calls for search planning, translation or reading a PDF",
    // After a run started with a preview's plan (auxiliarySentence): the planning happened before the run.
    usage_detail_helpers_none_run: "There were no helper calls during the run for search planning, translation or reading a PDF",
    usage_detail_helpers_none_so_far: "No helper calls for search planning, translation or reading a PDF so far",
    usage_detail_helpers_none_run_so_far: "No helper calls during the run for search planning, translation or reading a PDF so far",
    usage_detail_helpers: "Helper calls for search planning, translation or reading a PDF made {calls} more {requests}{usage}",
    usage_detail_helpers_failed_one: "1 helper call for search planning, translation or reading a PDF failed",
    usage_detail_helpers_failed_many: "{calls} helper calls for search planning, translation or reading a PDF failed",
    usage_detail_helpers_and_failed: ", and {failed} failed",
    usage_detail_helpers_uncounted: "Helper calls for search planning, translation or reading a PDF were made, how many is not on record{usage}",
    usage_detail_request_one: "request",
    usage_detail_request_many: "requests",
    usage_detail_helper_tokens: " using {tokens} tokens",
    usage_detail_helper_tokens_unknown: " with no token count on record",
    usage_detail_helpers_partial: " (incomplete; a lower bound)",
    usage_detail_helpers_write_failed: " (saving this record failed)",
    usage_detail_helpers_pdf: "; reading the uploaded paper's PDF was counted when it was read, not again here",
    usage_detail_helpers_not_recorded: "Helper calls for search planning, translation or reading a PDF left no usage record (which does not mean none)",
    usage_detail_helpers_unreadable: "The usage record of helper calls for search planning, translation or reading a PDF could not be read (which does not mean none)",
    usage_detail_limits: "{helpers}; the search services' charges are not counted here, so this is not a full bill.",
    usage_detail_search_plan: " The search terms (and any translation of the topic) came from the search preview "
      + "before the run started: one request on the same key, not counted here.",
    stage_timing: "Stage timing",
    eta_left: "about {range} left",
    // Why a range is as wide as it is, after it in brackets (etaSummary).
    eta_with_why: "{text} ({why})",
    eta_why_few: "few runs here have finished these steps yet, so the range is widened",
    eta_range: "{low}–{high} min",
    eta_range_one: "{high} min",
    eta_soon: "under a minute left",
    eta_over: "The remaining time for the current step cannot yet be estimated.",
    eta_over_later: "In the last {runs} runs, the subsequent steps ({steps}) took {range} in total.",
    eta_minutes_short: "under a minute",
    eta_heading: "Historical estimate",
    eta_missing: "No historical estimate is available yet.",
    deadline_stage: "Current step · {stage}",
    deadline_last_stage: "Last confirmed step · {stage}",
    // Said once to a screen reader when a running run moves to another stage (stageAnnouncement).
    stage_now: "Now: {stage}",
    deadline_limit: "Run limit {limit} · up to {left} remaining (min:sec)",
    // After the limit line when the estimate's slow end needs more than is left (deadlineView).
    deadline_near: "Going by past runs, this run may come close to the {minutes}-minute limit",
    deadline_pending: "Run limit {limit} (min:sec) reached. Waiting for the server to confirm the outcome.",
    deadline_unknown: "Time limit for this run is unavailable.",
    deadline_cap_only: "Run limit {limit} (min:sec). Remaining time until the limit is unavailable.",
    deadline_unbounded: "This run has no configured time limit.",
    deadline_writer: "If the run times out, the saved writer checkpoint may provide a draft.",
    deadline_reviewer: "If the run times out, the saved review checkpoint may provide a reviewed draft.",
    deadline_sources: "The saved sources may still be available if the run times out.",
    deadline_checkpoints: "Completed checkpoints may be reused if the run times out.",
    deadline_partial: "Some checkpoints were saved. Recovery after a timeout depends on which checkpoints remain usable.",
    deadline_no_saved: "No completed checkpoint or saved sources have been confirmed yet.",
    eta_title: "Going by recent runs here, whatever model they ran on. Each step uses up to 10 recent times, including runs that later failed or timed out. We add the fastest times and the slowest times separately. With at least three runs that finished all remaining steps, the low end is at least the fastest of their last 10 totals minus time in this step. Later steps also count together under the same rule, with no time taken off. Only later steps count once this step runs over. The estimate comes from {runs} runs, with the upper end capped at the longest whole elapsed time among those runs supplying individual step times. The limit warning appears only when the middle of the range exceeds the time left. A different model can take much more or much less time. Not a guarantee.",
    eta_title_few: "A step finished fewer than three times has its range widened by how much past runs varied.",
    // A resumed run, under its header (lineageSummary).
    stage_reused: "reused from the earlier run",
    lineage_reused: "This run continues {earlier}. Reused from it: {reused}. Run here: {ran}.",
    lineage_reused_all: "This run continues {earlier}. Everything was reused from it: {reused}.",
    lineage_cold: "This run was started to continue {earlier}, but nothing that run had saved could be reused, so every step ran again.",
    lineage_earlier: "an earlier run",
    lineage_sep: ", ",
    lineage_total: "In all: {time} ({own} here + {before} before){usage}.",
    lineage_total_running: "Before this run: {before}{usage}.",
    lineage_usage: " · {tokens} tokens ({own} here + {before} before)",
    lineage_usage_before: " · {before} tokens",
    lineage_usage_none: " · token use before this run is not on record",
    lineage_cost: " · estimated cost {cost}",
    lineage_at_least: "at least {value}",
    lineage_missing: "The earlier run's record has been deleted, so these figures cover this run only.",
    // On the run a resume continued (the reads' continued_by).
    continued_note: "This run was resumed later.",
    continued_open: "Open the run that continued it",
    // The header a reader of someone else's run is shown (readerHeader).
    reader_assessed: "Assessed {date} (UTC)",
    reader_started: "Started {date} (UTC)",
    reader_assessed_range: "Assessed {from} – {to} (UTC)",
    reader_started_range: "Started {from} – {to} (UTC)",
    reader_dates_title: "Dates are in UTC.",
    reader_model: "Model: {model}",
    reader_models: "Models: {models}",
    reader_took: "took {time}",
    reader_took_all: "took {time} in all",
    reader_ran: "ran for {time}",
    reader_ran_all: "ran for {time} in all",
    reader_running: "running for {time}",
    reader_running_all: "running for {time} in all",
    // While the account's own assessment is going (activeRunNotice).
    busy_banner: "You have an assessment in progress: {topic}.",
    busy_banner_plain: "You have an assessment in progress.",
    busy_view: "View it",
    busy_reason: "Your account cannot preview or start another assessment while one is in progress. Wait for it to finish, or cancel it; what you typed stays here.",
    busy_reason_other: "Your account has an operation in progress, such as an uploaded paper being read. Another can be previewed or started when it has finished; what you typed stays here.",
    // A failure the reader cannot fix alone (operatorHelp).
    help_run_id: "Run ID",
    help_copy: "Copy",
    help_copied: "Run ID copied.",
    help_copy_failed: "The run ID could not be copied. Select it and copy it by hand.",
    help_contact: "Operator: {contact}",
    help_no_contact: "This deployment has published no operator contact.",
    notify: "Notify me when done",
    notify_title: "Shows a browser notification when this run finishes while the tab is in the background.",
    finished_ok: "Assessment complete",
    finished_bad: "Assessment did not finish",
    quota_left: "{remaining} of {limit} runs left today",
    quota_none: "No runs left today · resets {time}",
    quota_title: "Each run and each PDF extraction uses one. Resets at 00:00 UTC ({time} your time).",
    source_locator: "Saved-source locator",
    source_locator_title: "Experimental: pick the saved source behind a question about a report and read its saved text",
    identity_title: "The model this run's stages requested and the pipeline code that served it. The deployment changes models without notice; neither name is a quality measurement.",
    // Beside a failed run's reason: a code holder has three runs a day and
    // should not have to guess whether a failure spent one of them.
    outcome_charged: "This run counted toward today's quota.",
    // A time limit on a run its reader cannot resume (failureText).
    time_limit_reached: "The analysis reached its time limit. Nothing in your topic or keys caused this.",
    time_limit_start_new: "Nothing was saved to resume from, so start a new run.",
    shortage_validation: "Academic sources fell short after validation ({accepted} passed, minimum {required}).",
    shortage_relevance: "Academic sources fell short after final filtering ({accepted} retained, minimum {required}).",
    shortage_before_report: "The assessment stopped before a report was written.",
    shortage_no_report: "No report is available.",
    // Why final filtering took back what the queries had accepted (shortageCause).
    // "made no mention" agrees with one paper and with several.
    shortage_removed_off_setting: "The {removed} {papers} it removed made no mention of the setting named in the topic.",
    shortage_removed_low: "The {removed} {papers} it removed scored too low for relevance to the topic.",
    shortage_removed_mixed: "Of the {removed} papers it removed, {off} made no mention of the setting named in the topic.",
    shortage_abstracts: "{n} more {papers} with on-topic titles could not be used because no usable abstract was available.",
    shortage_abstracts_one: "1 more paper with an on-topic title could not be used because no usable abstract was available.",
    paper_one: "paper",
    paper_many: "papers",
    // Under a run that did not finish: what the model's own record suggests (failureGuide).
    advice_model_kind: "The model this run used, {model}, does not look like a general chat model. Change to a model this project has measured before trying again: resuming repeats the same step on the model that is saved now.",
    advice_model_short: "Each answer {model} gave in the evidence step was under {limit} tokens, where every run this project has saved wrote more. Change to a model this project has measured before trying again: resuming repeats the same step on the model that is saved now.",
    // Beside "Resume from checkpoint" (resumeNote): what it costs, where it starts, on which model.
    resume_note_cold: "Resuming runs every step again; none of the saved steps can be reused.",
    resume_note_revision: "The analysis has been updated since this run, so its saved steps can't be reused.",
    resume_note_date: "This run's checkpoints were saved on a different UTC day; saved steps can only be reused on the day they were saved.",
    lineage_cold_revision: "The analysis was updated between the two runs, so the saved steps could not be reused.",
    lineage_cold_date: "The two runs were on different UTC days; saved steps can only be reused on the day they were saved.",
    resumed_toast_cold: "Resumed: every step runs again.",
    resume_note_quota: "Resuming uses one more of today's runs.",
    resume_note_step: "It starts again at {step} and reuses what was saved before it.",
    resume_note_step_first: "Resuming starts again at {step} and reuses what was saved before it.",
    resume_note_either_model: "On the same model it starts again at {step} and reuses what was saved before it; on another model only the search results are reused.",
    resume_note_search_only: "The search results are reused. Every step after them runs again, because saved steps can only be reused on the model that made them.",
    resume_note_model: "It will run on {model}.",
    resume_note_model_changed: "It will run on {model}, not on {ranOn}, which this run used.",
    resume_note_output_limit: "This run stopped at its model's output limit, and a resume is likely to stop there again: change the model under API keys first.",
    output_limit_writer_tokens: "This run's writer had written {tokens} tokens when it stopped.",
    // quality_checks with the API's quality_check_failure (failureText); the
    // check phrases themselves live in i18n.js so result.js shares them.
    quality_check_own_keys: "If it happens again, name another model under API keys.",
    // topic_not_translated with every helper call failed (helperCallsFailed), #974.
    untranslated_call_failed: "The model did not answer the request to translate the topic, so nothing was searched. "
      + "Write the topic in English, or try again later.",
    untranslated_call_failed_own: "Your model did not answer the request to translate the topic, so nothing was searched. "
      + "Check its key and name under API keys, write the topic in English, or try again later.",
    resume_step_evidence: "the evidence analysis",
    resume_step_writing: "writing the report",
    resume_step_review: "the review",
    resume_step_scoring: "the scoring",
    // The toast once a resume has started (resumedToast).
    resumed_toast: "Resumed from the checkpoint: it starts again at {step}.",
    resumed_toast_last: "Resumed from the checkpoint: only {step} runs again.",
    resumed_toast_plain: "Resumed from the checkpoint.",
    // The main action when the cause is the reader's model or key.
    fix_model: "Change the model",
    fix_keys: "Check your API keys",
    // While a run is going: it does not need the page.
    leave_note: "You can close this page. Find the finished assessment in your run history.",
    leave_note_tab: "You can close this page, but copy its link first: this assessment is listed only in this browser tab.",
    leave_notify: "Email me when it finishes",
    outcome_refunded: "This run did not count toward today's quota: it failed before any work began.",
    outcome_refunded_unreachable: "This run did not count toward today's quota: the model provider could not be reached, which nothing in your request caused.",
    outcome_refunded_restart: "This run did not count toward today's quota: the server restarted while it was going.",
    outcome_not_charged: "This run did not use the daily quota.",
  },
  "Simplified Chinese": {
    usage_details: "用量与费用",
    tech_details: "技术信息",
    usage_head_tokens: "约 {tokens} token",
    usage_head_tokens_floor: "至少 {tokens} token",
    usage_head_cost: "估算费用 {cost}（按 {models} 的记录价格）",
    usage_head_cost_plain: "估算费用 {cost}",
    usage_head_cost_floor: "估算费用至少 {cost}（按 {models} 的记录价格）",
    usage_head_cost_floor_plain: "估算费用至少 {cost}",
    usage_head_cost_missing: "估算费用至少 {cost}；{models} 没有记录价格",
    usage_head_under_a_cent: "不到 $0.01",
    usage_head_no_price: "{models} 还没有登记单价，所以不显示费用",
    usage_head_no_price_own: "{models} 还没有登记单价，所以不显示费用；准确金额请看你的服务商控制台",
    usage_head_no_cost_plain: "费用无法估算",
    usage_detail_join: "",
    usage_detail_steps: "本次评估各步骤共用了 {tokens} token{cost}。",
    usage_detail_steps_floor: "本次评估各步骤至少用了 {tokens} token{cost}，有的请求没有返回用量。",
    usage_detail_steps_unread: "本次评估各步骤的用量记录无法读取（不代表为零）。",
    usage_detail_steps_none: "这次运行没有进入任何步骤。",
    usage_detail_steps_partial: "本次评估各步骤的用量只记下了一部分，实际可能更多。",
    usage_detail_cost: "，估算费用 {cost}",
    usage_detail_cost_floor: "，估算费用至少 {cost}",
    usage_detail_under: "不到 {cost}",
    usage_detail_scope_unknown: "（没有记录统计了哪些部分）",
    usage_detail_helpers_none: "本次没有规划搜索、翻译或读取 PDF 的辅助调用",
    usage_detail_helpers_none_run: "本次运行期间没有规划搜索、翻译或读取 PDF 的辅助调用",
    usage_detail_helpers_none_so_far: "至今尚无规划搜索、翻译或读取 PDF 的辅助调用",
    usage_detail_helpers_none_run_so_far: "本次运行期间至今尚无规划搜索、翻译或读取 PDF 的辅助调用",
    usage_detail_helpers: "另有 {calls} 次规划搜索、翻译或读取 PDF 的辅助调用{usage}",
    usage_detail_helpers_failed_one: "规划搜索、翻译或读取 PDF 的辅助调用失败了 1 次",
    usage_detail_helpers_failed_many: "规划搜索、翻译或读取 PDF 的辅助调用失败了 {calls} 次",
    usage_detail_helpers_and_failed: "，另有 {failed} 次失败",
    usage_detail_helpers_uncounted: "另有规划搜索、翻译或读取 PDF 的辅助调用，次数没有记录{usage}",
    usage_detail_request_one: "",
    usage_detail_request_many: "",
    usage_detail_helper_tokens: "，用了 {tokens} token",
    usage_detail_helper_tokens_unknown: "，token 数没有记录",
    usage_detail_helpers_partial: "（不完整，只是下限）",
    usage_detail_helpers_write_failed: "（这份记录保存失败）",
    usage_detail_helpers_pdf: "；上传论文的 PDF 在读取时已计过用量，这里不重复计算",
    usage_detail_helpers_not_recorded: "规划搜索、翻译或读取 PDF 的辅助调用没有留下用量记录（不代表为零）",
    usage_detail_helpers_unreadable: "规划搜索、翻译或读取 PDF 的辅助调用用量记录无法读取（不代表为零）",
    usage_detail_limits: "{helpers}；检索服务的费用不在这里统计，所以这不是完整账单。",
    usage_detail_search_plan: "检索词（以及课题的翻译，如有）来自开始前的搜索预览：用同一个 API Key 发出的一次请求，未计入这里。",
    stage_timing: "阶段耗时",
    eta_left: "预计还需约 {range}",
    eta_with_why: "{text}（{why}）",
    eta_why_few: "本站完成过这些步骤的运行还少，区间已放宽",
    eta_range: "{low}–{high} 分钟",
    eta_range_one: "{high} 分钟",
    eta_soon: "预计不到 1 分钟",
    eta_over: "当前阶段剩余时间暂时无法估计。",
    eta_over_later: "最近 {runs} 次运行中，后续步骤（{steps}）合计用时 {range}。",
    eta_minutes_short: "不到 1 分钟",
    eta_heading: "历史耗时估算",
    eta_missing: "暂时没有可用的历史耗时估算。",
    deadline_stage: "当前阶段 · {stage}",
    deadline_last_stage: "上次确认的阶段 · {stage}",
    stage_now: "现在：{stage}",
    deadline_limit: "本次运行时限 {limit} · 最多还可运行 {left}（分:秒）",
    deadline_near: "按以往的运行估计，可能接近 {minutes} 分钟时限",
    deadline_pending: "已达到本次运行时限 {limit}（分:秒），正在等待服务器确认结果。",
    deadline_unknown: "暂未取得本次运行的时限。",
    deadline_cap_only: "本次运行时限 {limit}（分:秒）。暂未取得距时限的剩余时间。",
    deadline_unbounded: "本次运行未设置时限。",
    deadline_writer: "撰写阶段已保存检查点。如果超时，仍可能从中读取报告草稿。",
    deadline_reviewer: "审查阶段已保存检查点。如果超时，仍可能从中读取已审查的草稿。",
    deadline_sources: "如果超时，仍可能查看已保存的来源。",
    deadline_checkpoints: "如果超时，仍可能从已保存的检查点恢复运行。",
    deadline_partial: "已有部分检查点保存。如果超时，可恢复的内容取决于哪些检查点仍然有效。",
    deadline_no_saved: "暂未确认有已完成的检查点或已保存的来源。",
    eta_title: "按本站最近的运行估计，不分模型。每一步取最近最多 10 次完成时的用时（包括后来失败或超时的运行），最快的相加到最慢的相加。若至少有 3 次运行完成了全部剩余步骤，下限不低于其中最近 10 次里这些步骤合计的最短用时减去这一步已用的时间。后续步骤也单独按同样的规则计算，不扣时间。这一步超出预计用时后，只看后续步骤。共参考 {runs} 次运行。上限只看提供单步用时的运行，区间上限不超过这些运行中最长的整次用时。仅当区间中点超过剩余可运行时间时才提示可能接近时限。用的模型不同，实际用时可能相差很多。仅供参考，不是保证。",
    eta_title_few: "完成次数少于 3 次的步骤，区间已按以往运行的波动放宽。",
    stage_reused: "沿用上次结果",
    lineage_reused: "这是一次续跑，接着{earlier}做。沿用上次结果：{reused}。本次重做：{ran}。",
    lineage_reused_all: "这是一次续跑，接着{earlier}做。全部沿用上次结果：{reused}。",
    lineage_cold: "这次运行本来要接着{earlier}做，但那次保存的结果都用不上，所以每一步都重做了。",
    lineage_earlier: "上一次运行",
    lineage_sep: "、",
    lineage_total: "合计用时 {time}（本次 {own} + 之前 {before}）{usage}。",
    lineage_total_running: "在这次之前：{before}{usage}。",
    lineage_usage: "；合计 {tokens} token（本次 {own} + 之前 {before}）",
    lineage_usage_before: "，{before} token",
    lineage_usage_none: "；之前的 token 用量没有记录",
    lineage_cost: "；估算费用 {cost}",
    lineage_at_least: "至少 {value}",
    lineage_missing: "上一次运行的记录已被删除，所以这些数字只包含本次运行。",
    continued_note: "这次运行后来已被续跑。",
    continued_open: "打开接着它做的那次运行",
    reader_assessed: "评估于 {date}（UTC）",
    reader_started: "开始于 {date}（UTC）",
    reader_assessed_range: "评估于 {from}至{to}（UTC）",
    reader_started_range: "开始于 {from}至{to}（UTC）",
    reader_dates_title: "日期按 UTC 计。",
    reader_model: "模型：{model}",
    reader_models: "模型：{models}",
    reader_took: "用时 {time}",
    reader_took_all: "合计用时 {time}",
    reader_ran: "运行了 {time}",
    reader_ran_all: "合计运行了 {time}",
    reader_running: "已运行 {time}",
    reader_running_all: "合计已运行 {time}",
    busy_banner: "你有一份评估正在进行：{topic}。",
    busy_banner_plain: "你有一份评估正在进行。",
    busy_view: "查看",
    busy_reason: "有评估在进行时，你的账号不能预览或开始另一份。等它结束，或先取消它；已输入的内容会保留。",
    busy_reason_other: "你的账号有一项操作正在进行，比如正在读取上传的论文。等它结束后才能预览或开始另一份；已输入的内容会保留。",
    help_run_id: "运行 ID",
    help_copy: "复制",
    help_copied: "运行 ID 已复制。",
    help_copy_failed: "运行 ID 没能复制。请手动选中后复制。",
    help_contact: "运营者：{contact}",
    help_no_contact: "本站没有公布运营者的联系方式。",
    notify: "完成时提醒我",
    notify_title: "标签页在后台时，运行结束后弹出浏览器通知。",
    finished_ok: "评估已完成",
    finished_bad: "评估未完成",
    quota_left: "今日剩余 {remaining}/{limit} 次",
    quota_none: "今日次数已用完 · {time} 重置",
    quota_title: "每次运行和每次 PDF 提取各占 1 次。每天 UTC 0 点重置（你的当地时间 {time}）。",
    source_locator: "已保存来源定位",
    source_locator_title: "实验功能：针对报告中的问题，找出对应的已保存来源并显示其原文",
    identity_title: "本次运行各阶段请求的模型，以及产出它的流水线代码版本。本站会不定期更换模型；两者都不是质量指标。",
    outcome_charged: "本次运行已计入今日额度。",
    time_limit_reached: "评估超出了时间限制。这不是你的课题或 API Key 的问题。",
    time_limit_start_new: "没有保存下可以续跑的进度，请重新开始一次运行。",
    shortage_validation: "有 {accepted} 条学术来源通过验证，至少需要 {required} 条。",
    shortage_relevance: "最终筛选后保留了 {accepted} 条学术来源，至少需要 {required} 条。",
    shortage_before_report: "评估在写报告前停止。",
    shortage_no_report: "没有可查看的报告。",
    shortage_removed_off_setting: "被筛掉的 {removed} 篇论文没有提到课题里的使用场景。",
    shortage_removed_low: "被筛掉的 {removed} 篇论文与课题的相关度不够。",
    shortage_removed_mixed: "被筛掉的 {removed} 篇论文中，有 {off} 篇没有提到课题里的使用场景。",
    shortage_abstracts: "另有 {n} 篇标题对题的论文因为拿不到摘要没有采用。",
    shortage_abstracts_one: "另有 1 篇标题对题的论文因为拿不到摘要没有采用。",
    paper_one: "篇",
    paper_many: "篇",
    advice_model_kind: "这次运行用的模型 {model} 看起来不是通用对话模型。请先换成本项目实测过的模型再试：续跑会在当前保存的模型上重做同一步。",
    advice_model_short: "{model} 在证据分析这一步的每次回答都不到 {limit} token，而本项目保存的每一次运行都比这长。请先换成本项目实测过的模型再试：续跑会在当前保存的模型上重做同一步。",
    resume_note_cold: "续跑会从头重做每一步，已保存的步骤都无法沿用。",
    resume_note_revision: "这次运行之后评估程序更新过，保存的步骤不能再沿用。",
    resume_note_date: "检查点保存时的 UTC 日期与今天不同，保存的步骤只能在保存当天沿用。",
    lineage_cold_revision: "评估程序在两次运行之间更新过，保存的步骤不能沿用。",
    lineage_cold_date: "两次运行的 UTC 日期不同，保存的步骤只能在保存当天沿用。",
    resumed_toast_cold: "已续跑，将从头重做每一步。",
    resume_note_quota: "续跑会再用 1 次今日额度。",
    resume_note_step: "它从{step}重新开始，之前已保存的部分会沿用。",
    resume_note_step_first: "续跑从{step}重新开始，之前已保存的部分会沿用。",
    resume_note_either_model: "如果仍用同一个模型，它从{step}重新开始，并沿用之前已保存的部分；如果换了模型，则只沿用检索结果。",
    resume_note_search_only: "会沿用已保存的检索结果，之后的每一步都要重做，因为保存的步骤只能由原来的模型沿用。",
    resume_note_model: "它会在 {model} 上运行。",
    resume_note_model_changed: "它会在 {model} 上运行，而不是这次运行所用的 {ranOn}。",
    resume_note_output_limit: "这次运行是撞上模型的输出上限停下的，续跑很可能再次停在这里：请先在“API Key”里换一个模型。",
    output_limit_writer_tokens: "这次运行的报告撰写步骤在停下时已写出 {tokens} 个 token。",
    quality_check_own_keys: "如果再次出现，请在“API Key”里换一个模型。",
    untranslated_call_failed: "模型没有应答把课题译成英文的请求，所以没有进行任何检索。请用英文填写课题，或稍后再试。",
    untranslated_call_failed_own: "你的模型没有应答把课题译成英文的请求，所以没有进行任何检索。"
      + "请在“API Key”里检查模型 Key 和名称，用英文填写课题，或稍后再试。",
    resume_step_evidence: "证据分析",
    resume_step_writing: "撰写报告",
    resume_step_review: "核查",
    resume_step_scoring: "评分",
    resumed_toast: "已从检查点续跑，从{step}重新开始。",
    resumed_toast_last: "已从检查点续跑，只重做{step}。",
    resumed_toast_plain: "已从检查点续跑。",
    fix_model: "更换模型",
    fix_keys: "检查 API Key",
    leave_note: "可以关掉这个页面，评估完成后可在历史记录中查看。",
    leave_note_tab: "可以关掉这个页面，但请先复制链接：这次评估只列在当前标签页里。",
    leave_notify: "完成时发邮件给我",
    outcome_refunded: "本次运行未计入今日额度：它在开始工作前就失败了。",
    outcome_refunded_unreachable: "本次运行未计入今日额度：模型服务暂时无法连接，与你的请求无关。",
    outcome_refunded_restart: "本次运行未计入今日额度：运行期间服务器重启了。",
    outcome_not_charged: "本次运行不占用每日额度。",
  },
};

// English keeps the API's own state words (the pill uppercases them, and the
// browser tests read them); Chinese readers get words rather than codes.
const STATE_LABELS = {
  "Simplified Chinese": {
    running: "运行中", completed: "已完成", failed: "失败",
    cancelled: "已取消", timeout: "已超时", unknown: "状态未知",
  },
};

export function headerLabel(key) {
  return (HEADER_STRINGS[uiLanguage()] ?? HEADER_STRINGS.English)[key] ?? HEADER_STRINGS.English[key];
}

/**
 * "qwen3.7-max · git:1b69b06": which model and which code produced a run.
 *
 * The public deployment rotates models without a code change, so two runs a
 * week apart can come from different models while the page looks the same.
 * The model names come from the usage record (one per Crew node, usually all
 * the same), so a run still going shows only its revision until usage lands.
 * Nothing here is a quality claim; the tooltip says so.
 */
export function identitySummary(usage, pipelineRevision) {
  const models = [...new Set((usage?.agents ?? []).map((a) => a?.model).filter(Boolean))];
  const parts = [models.join(", ")];
  if (typeof pipelineRevision === "string" && pipelineRevision) {
    // git:<40 hex> reads as its short form; any other revision string
    // (a source hash) is kept whole, since no prefix of it is conventional.
    const git = /^git:([0-9a-f]{7})[0-9a-f]*$/.exec(pipelineRevision);
    parts.push(git ? `git:${git[1]}` : pipelineRevision);
  }
  return parts.filter(Boolean).join(" · ");
}

/* Header text with its {names} filled in. A function as the replacement, so
 * a "$" in a model name or a contact line is text and not a pattern. */
function say(key, values = {}) {
  return Object.entries(values).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, () => String(value)), headerLabel(key));
}

/* "12–25 min" from a range in seconds. The low end is rounded down and the
 * high end up, so the range said is never narrower than the one measured. */
function minutesRange(low, high) {
  const from = Math.max(1, Math.floor(low / 60));
  const to = Math.max(from, Math.ceil(high / 60));
  return from === to ? say("eta_range_one", { high: to }) : say("eta_range", { low: from, high: to });
}

/**
 * "about 12–25 min left" for a running run; "" without an estimate.
 *
 * The range is what recent runs took from this step to their end
 * (api/eta.py), not one typical figure: the page said "about 7 min" at the
 * start of a run that took 24 min 40 s. A run slower at its step than every
 * recent one is told that, with what the later steps took, instead of a
 * countdown that has run out.
 *
 * It is built stage by stage from every model's recent runs. From 2026-11-27
 * (#512) it was the run's own model's first, and the line said in brackets
 * which steps went by other models; the deployment's model is changed often,
 * and on 2026-11-28 the user asked that a change not move the estimate. So no
 * line speaks of models, even beside a reply from before that change. What is
 * said after the range, in brackets, is that it was widened because few runs
 * here have finished those steps yet.
 */
export function etaSummary(eta, stage) {
  const low = eta?.low_seconds;
  const high = eta?.high_seconds;
  if (!Number.isFinite(low) || !Number.isFinite(high) || low < 0 || high < low) return "";
  const runs = Number.isFinite(eta.basis_runs) ? eta.basis_runs : "";
  if (eta.overdue) {
    const unknown = headerLabel("eta_over");
    const current = stageIndex(stage);
    if (eta.basis !== "stages" || current < 0 || current === STAGES.length - 1) return unknown;
    const labels = STAGE_SHORT_LABELS[uiLanguage()] ?? STAGE_SHORT_LABELS.English;
    const steps = STAGES.slice(current + 1).map((s) => labels[s.id]).join(" → ");
    const range = high < 60 ? headerLabel("eta_minutes_short") : minutesRange(low, high);
    return unknown + " " + say("eta_over_later", { runs, steps, range });
  }
  if (high < 60) return headerLabel("eta_soon");
  const text = say("eta_left", { range: minutesRange(low, high) });
  return widened(eta) ? say("eta_with_why", { text, why: headerLabel("eta_why_few") }) : text;
}

function widened(eta) {
  return Array.isArray(eta.few_sample_stages) && eta.few_sample_stages.length > 0;
}

// Derive the same integer midpoint as api/eta.py from the displayed range,
// including older replies without remaining_seconds. Invalid ranges cannot
// raise a deadline warning.
function etaMiddle(eta) {
  const low = eta?.low_seconds;
  const high = eta?.high_seconds;
  return Number.isFinite(low) && Number.isFinite(high) && low >= 0 && high >= low
    ? Math.floor((low + high) / 2) : NaN;
}

/** How the range is drawn, and that a different model can take much more or less. */
export function etaTitle(eta) {
  if (!Number.isFinite(eta?.basis_runs)) return "";
  const parts = [say("eta_title", { runs: eta.basis_runs })];
  if (widened(eta)) parts.push(headerLabel("eta_title_few"));
  return parts.join(" ");
}

/**
 * What to call the draft a running run offers, as i18n keys; null when it offers none.
 *
 * On 2026-11-27 a run spent nine minutes in its review with its writer's
 * report saved, and the page showed that text only after the run failed.
 * The server lists the saved text as `draft` once the review has begun
 * (runs.draft_in_review): the writer's during the review, the reviewed one
 * during scoring (`draft_stage`), or the writer's still when the review left
 * no revised version, which is said as such. Both the label and the notice above the
 * text say it is a draft, unscored, and not the assessment's conclusion. A
 * run that has stopped keeps its Draft tab (result.js hasDraft) instead.
 */
export function liveDraftWording(progress) {
  if (progress?.state !== "running" || !(progress.artifacts ?? []).includes("draft")) return null;
  if (progress.draft_stage === "reviewer") return { label: "live_draft_reviewed", note: "live_draft_reviewed_note" };
  // The writer's text while the run scores: the review left no revised version. On 2026-11-28
  // the run's time budget refused the review (0:00), and for five minutes of scoring the fold
  // still said the review was going on.
  if (STAGES[stageIndex(progress.stage)]?.id === "scoring") {
    return { label: "live_draft_unreviewed", note: "live_draft_unreviewed_note" };
  }
  return { label: "live_draft", note: "live_draft_note" };
}

export function currentStep(stage, { lastConfirmed = false } = {}) {
  const known = STAGES[stageIndex(stage)];
  return known ? say(lastConfirmed ? "deadline_last_stage" : "deadline_stage", { stage: t(known.key) }) : "";
}

/* Where a status string's stage comes in the pipeline (0 for the first), or -1
 * when it names none the page knows. */
export function stageOrder(stage) {
  return stageIndex(stage);
}

/* What a screen reader is told when a running run moves to this stage:
 * "Now: Scoring commercialization readiness". Empty for a stage not known. */
export function stageAnnouncement(stage) {
  const known = STAGES[stageIndex(stage)];
  return known ? say("stage_now", { stage: t(known.key) }) : "";
}

// Only the server can anchor the countdown for this run. Between polls the
// caller supplies monotonic seconds since that observation, never time spent
// by a parent run or time inferred from a historical sample. A null offset
// means the observation is stale: only the configured limit still applies.
export function deadlineView(progress, sincePoll = 0) {
  const budget = progress.runtime_budget;
  const limit = budget?.hard_timeout_seconds;
  const observed = budget?.remaining_seconds;
  if (budget?.state !== "active" || !Number.isSafeInteger(limit) || limit <= 0) {
    return { line: headerLabel(budget?.state === "unbounded_cli" ? "deadline_unbounded" : "deadline_unknown"), note: "" };
  }
  if (sincePoll === null || !Number.isSafeInteger(observed) || observed < 0 || observed > limit) {
    return { line: say("deadline_cap_only", { limit: formatDuration(limit) }), note: "" };
  }
  const remaining = Math.max(0, observed - sincePoll);
  let line = say(remaining ? "deadline_limit" : "deadline_pending", {
    limit: formatDuration(limit), left: formatDuration(remaining),
  });
  // The run of 2026-11-27 needed 20 to 25 of its 30 minutes for writing and
  // review alone, as its model's runs before it had, and the page never
  // said the limit was in reach. When the middle of the estimate needs
  // more than is left, this line says so. Compare both figures from the
  // same reading so the warning holds steady between polls, even while
  // the remaining budget counts down. The estimate is every model's (etaSummary), so the
  // warning is said of past runs, not of this run's model.
  if (remaining && etaMiddle(progress.eta) > observed) {
    line = `${line} · ${say("deadline_near", { minutes: Math.round(limit / 60) })}`;
  }
  if (remaining > Math.min(300, limit / 5)) return { line, note: "" };
  const nodes = progress.checkpointing?.committed_nodes;
  const saved = Array.isArray(nodes) ? nodes : [];
  const notes = [];
  if (saved.includes("reviewer")) notes.push(headerLabel("deadline_reviewer"));
  else if (saved.includes("writer")) notes.push(headerLabel("deadline_writer"));
  else if (saved.includes("retrieval")) notes.push(headerLabel("deadline_checkpoints"));
  else if (saved.length) notes.push(headerLabel("deadline_partial"));
  if (progress.artifacts?.includes("sources")) notes.push(headerLabel("deadline_sources"));
  return { line, note: notes.join(" ") || headerLabel("deadline_no_saved") };
}

/* A token count as a reader says it: 105,500 is "105.5k" in English and
 * "10.6 万" in Chinese; small counts are said as they are. */
export function tokenAmount(tokens) {
  if (uiLanguage() === "Simplified Chinese") {
    return tokens >= 10_000 ? `${(tokens / 10_000).toFixed(1)} 万` : String(tokens);
  }
  return tokens >= 1000 ? `${(tokens / 1000).toFixed(1)}k` : String(tokens);
}

/* The first refused node owns the cold-start explanation. Later diagnostics
 * cannot explain why retrieval was refused. Unknown shapes/reasons remain the
 * general cold sentence; arbitrary worker text never becomes translated copy. */
function coldStartReason(recovery) {
  const inspections = recovery?.inspections;
  if (!inspections || typeof inspections !== "object" || Array.isArray(inspections)) return null;
  for (const node of ["retrieval", "academic", "patent", "market", "writer", "reviewer", "scorer"]) {
    if (!Object.hasOwn(inspections, node)) continue;
    const inspection = inspections[node];
    if (inspection?.state === "reusable") continue;
    if (inspection?.state !== "mismatch" || !Array.isArray(inspection.reasons)) return null;
    if (inspection.reasons.includes("identity.pipeline_revision")) return "pipeline_revision";
    if (inspection.reasons.includes("identity.as_of_date")) return "as_of_date";
    return null;
  }
  return null;
}


/**
 * What a resumed run says under its header: what it took from the run it
 * continues, and what the two took together.
 *
 * The header used to end in "6 checkpoint stages reused", a count of
 * checkpoints in the pipeline's own word, set after the model name and the
 * usage fold; and the time and tokens beside it were the resume's alone,
 * 3:48 and about 35,000 for a report that had taken 29 minutes and at least
 * 176,000 (production, 2026-11-18).
 *
 * Returns { reuse, earlier, totals, missing }: `reuse` is the sentence about
 * the stages, with "{earlier}" where the link to the earlier run goes and
 * `earlier` that run's id (null when it cannot be opened); `totals` is the
 * sum, and `missing` the sentence for an earlier run whose record is gone.
 * Each "" when there is nothing to say; null for a run that is not a resume.
 *
 * The usage rule is the server's (runs._lineage) and is only worded here: a
 * sum that is a floor is said as "at least", a count that is not on record
 * is said to be missing, and neither is ever shown as a plain total.
 */

export function lineageSummary({ state, recovery, lineage, elapsed_seconds, usage, usage_accounting } = {}) {
  const requested = ["reused", "cold_start"].includes(recovery?.state) && typeof recovery?.source_run_id === "string";
  if (!requested && !lineage) return null;
  const labels = STAGE_SHORT_LABELS[uiLanguage()] ?? STAGE_SHORT_LABELS.English;
  const list = (ids) => ids.map((id) => labels[id]).join(headerLabel("lineage_sep"));

  let reuse = "";
  if (recovery?.state === "cold_start") {
    reuse = headerLabel("lineage_cold");
    const reason = coldStartReason(recovery);
    if (reason) reuse += (uiLanguage() === "Simplified Chinese" ? "" : " ")
      + headerLabel(reason === "pipeline_revision" ? "lineage_cold_revision" : "lineage_cold_date");
  } else if (recovery?.state === "reused") {
    const reused = reusedStages(recovery);
    const taken = STAGES.filter((s) => reused.has(s.id)).map((s) => s.id);
    const ran = STAGES.filter((s) => !reused.has(s.id)).map((s) => s.id);
    if (taken.length) {
      reuse = ran.length ? say("lineage_reused", { reused: list(taken), ran: list(ran) })
        : say("lineage_reused_all", { reused: list(taken) });
    }
  }

  const nearest = lineage?.earlier?.[0];
  const earlier = nearest?.record === "available" ? nearest.run_id : null;
  const combined = lineage?.combined;
  if (!combined) return { reuse, earlier, totals: "", missing: "" };

  const rows = Array.isArray(lineage.earlier) ? lineage.earlier : [];
  const missing = rows.some((row) => row.record !== "available") ? headerLabel("lineage_missing") : "";
  const atLeast = (value, floor) => (floor ? say("lineage_at_least", { value }) : value);
  const number = (value) => Number.isFinite(value) && value >= 0;

  // Time: this run's and the earlier runs', each said only where it is known.
  const beforeTimes = rows.map((row) => row.elapsed_seconds).filter(number);
  const beforeTime = beforeTimes.length
    ? atLeast(formatDuration(beforeTimes.reduce((a, b) => a + b, 0)), beforeTimes.length < rows.length) : null;

  // Tokens: a floor in any run makes that part, and the sum, a floor.
  const counted = rows.filter((row) => number(row.total_tokens));
  const beforeFloor = counted.length < rows.length || counted.some((row) => row.usage_state !== "complete");
  const beforeTokens = counted.length
    ? atLeast(tokenAmount(counted.reduce((sum, row) => sum + row.total_tokens, 0)), beforeFloor) : null;
  const ownCounted = usage_accounting?.state !== "unavailable" && number(usage?.total_tokens);
  const ownTokens = ownCounted ? atLeast(tokenAmount(usage.total_tokens), usage_accounting?.state !== "complete") : null;

  const running = !isTerminalState(state);
  let usageText = "";
  if (running) {
    usageText = beforeTokens ? say("lineage_usage_before", { before: beforeTokens }) : headerLabel("lineage_usage_none");
  } else if (number(combined.total_tokens) && combined.usage_state !== "unavailable" && ownTokens && beforeTokens) {
    usageText = say("lineage_usage", {
      tokens: atLeast(tokenAmount(combined.total_tokens), combined.usage_state !== "complete"),
      own: ownTokens, before: beforeTokens,
    });
    if (number(combined.cost_usd) && combined.cost_usd > 0) {
      const sum = combined.cost_usd < 0.01 ? headerLabel("usage_head_under_a_cent") : `$${combined.cost_usd.toFixed(2)}`;
      usageText += say("lineage_cost", {
        cost: atLeast(sum, !(combined.cost_complete && combined.usage_state === "complete")),
      });
    }
  } else if (!beforeTokens) {
    usageText = headerLabel("lineage_usage_none");
  }

  let totals = "";
  if (running) {
    if (beforeTime) totals = say("lineage_total_running", { before: beforeTime, usage: usageText });
  } else if (number(combined.elapsed_seconds) && number(elapsed_seconds) && beforeTime) {
    totals = say("lineage_total", {
      time: atLeast(formatDuration(combined.elapsed_seconds), combined.elapsed_complete === false),
      own: formatDuration(elapsed_seconds), before: beforeTime, usage: usageText,
    });
  }
  // Chinese sets no space between a word and the "至少" that follows it.
  return { reuse, earlier, totals: totals.replace(/([一-鿿]) (?=至少)/g, "$1"), missing };
}

/* When a run was started, from its id: create_run_id() begins every id with
 * that moment in UTC. null for an id that does not. */
export function runStartedAt(runId) {
  const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z-/.exec(typeof runId === "string" ? runId : "");
  if (!m) return null;
  const when = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]));
  return Number.isNaN(when.getTime()) ? null : when;
}

const DELETION_NOTICE_MS = 14 * 24 * 60 * 60 * 1000;

/**
 * When a run is deleted, for its page and its row in the list: null, or
 * { soon, date }. `deletes_after` is the server's (runs.deletes_after), null
 * where nothing is deleted; `soon` is its last 14 days. A run still going is
 * not deleted however old it is. The day is the one the moment itself falls
 * on in the reader's time zone, so never a later one.
 */
export function deletion({ deletes_after, state } = {}, now = Date.now()) {
  const when = typeof deletes_after === "string" ? new Date(deletes_after) : null;
  if (!when || Number.isNaN(when.getTime()) || state === "running") return null;
  const day = when.toLocaleDateString(locale(), { day: "numeric", month: "long", year: "numeric" });
  // Chinese dates come without the spaces the page's own sentences put around numbers.
  const date = locale().startsWith("zh") ? day.replace(/(\d+)([年月日])/g, "$1 $2").replace(/([年月])(\d)/g, "$1 $2") : day;
  return { soon: when.getTime() - now <= DELETION_NOTICE_MS, date };
}

/**
 * The header a reader of someone else's run is shown: when it was assessed,
 * on which model, and how long it took. The header under the title was
 * written for whoever ran it, and a shared link is how a report travels: a
 * colleague it was forwarded to read token counts, "see your provider's
 * console", the stage times and a paragraph about resuming, and "3:57" for
 * an assessment that had taken 29 minutes over two runs (production run
 * 20261120T131247Z, 2026-11-21). app.js shows this instead of those to
 * anyone who may not modify the run; its owner's header is unchanged.
 *
 * Returns { assessed, title, model, seconds, timeKey }, each "" or null when
 * there is nothing sure to say:
 *  - `assessed`: the day the assessment began, which is when its evidence
 *    was gathered. A resume takes its evidence from the run it continues,
 *    so a chain begins with its oldest run (every id in `lineage`, which the
 *    reads give any reader), unless this run could reuse nothing and
 *    gathered its own (`cold_start`); a chain over several days is said as
 *    a span. In UTC, as the ids are, and the title says so.
 *  - `model`: the model the run was configured with, else its usage record's.
 *  - `seconds` and `timeKey`: how long it took, in all for a resume. The
 *    total follows the server's rule (runs._lineage): written only when it
 *    knows every run's time (`elapsed_complete`), never a partial sum.
 */
export function readerHeader({ run_id, state, llm_model, usage, elapsed_seconds, lineage, recovery, stage_timings } = {}) {
  const firstStage = Array.isArray(stage_timings) ? new Date(stage_timings[0]?.started_at ?? NaN) : null;
  const own = runStartedAt(run_id) ?? (firstStage && !Number.isNaN(firstStage.getTime()) ? firstStage : null);
  const earlier = Array.isArray(lineage?.earlier) ? lineage.earlier : [];
  let from = own;
  if (own && recovery?.state !== "cold_start") {
    for (const row of earlier) {
      const began = runStartedAt(row?.run_id);
      if (began && began < from) from = began;
    }
  }
  const day = (when) => new Intl.DateTimeFormat(locale(), { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })
    .format(when);
  const done = state === "completed";
  let assessed = "";
  if (own) {
    assessed = day(from) === day(own)
      ? say(done ? "reader_assessed" : "reader_started", { date: day(own) })
      : say(done ? "reader_assessed_range" : "reader_started_range", { from: day(from), to: day(own) });
  }

  const configured = typeof llm_model === "string" ? llm_model.trim() : "";
  const recorded = [...new Set((usage?.agents ?? []).map((agent) => agent?.model).filter((name) => typeof name === "string" && name))];
  const ownModels = configured ? [configured] : recorded;
  const earlierModels = recovery?.state === "cold_start" ? [] : [...earlier].reverse()
    .map((row) => (typeof row?.model === "string" ? row.model.trim() : ""))
    .filter(Boolean);
  const models = [...new Set([...earlierModels, ...ownModels])];
  const separator = locale().startsWith("zh") ? "、" : ", ";
  const modelText = models.length > 1
    ? say("reader_models", { models: models.join(separator) })
    : models.length === 1 ? say("reader_model", { model: models[0] }) : "";

  const known = (value) => Number.isFinite(value) && value >= 0;
  const all = Boolean(lineage);
  const combined = lineage?.combined;
  const seconds = !all ? (known(elapsed_seconds) ? elapsed_seconds : null)
    : combined?.elapsed_complete === true && known(combined.elapsed_seconds) ? combined.elapsed_seconds : null;
  const verb = state === "running" ? "reader_running" : done ? "reader_took" : "reader_ran";
  return {
    assessed,
    title: assessed ? headerLabel("reader_dates_title") : "",
    model: modelText,
    seconds,
    timeKey: all ? `${verb}_all` : verb,
  };
}

/** "took 29:28 in all": a reader's time line for `seconds`, by readerHeader's key. */
export function readerTime(timeKey, seconds) {
  return say(timeKey, { time: formatDuration(seconds) });
}

/**
 * What the workbench says while the account already has an assessment going.
 *
 * An account runs one assessment at a time, and the refusal was the first
 * the page said of it: a second topic went through its plan preview, one
 * small request on the account's key, and was told only when Start was
 * pressed (production, 2026-11-18). Nothing on the workbench showed a run in
 * progress, and on a phone the history is off screen.
 *
 * `activeRuns` and `atCapacity` are the server's (GET /api/runs), the same
 * count its admission makes. Returns:
 *  - `banner`: the line above the panes, { runId, text, view }, for the
 *    newest run in progress; null when there is none or its own page is the
 *    one open (`openRunId`), where the header already says "running";
 *  - `blocked`: whether another preview, start or upload would be refused;
 *  - `reason`: the sentence said beside the controls that are off, "" when
 *    nothing is. The server can be at capacity with no run to point at (an
 *    uploaded paper being read holds the slot), and says that instead.
 */
export function activeRunNotice({ activeRuns, atCapacity = false, openRunId = null } = {}) {
  const going = (Array.isArray(activeRuns) ? activeRuns : [])
    .filter((entry) => typeof entry?.run_id === "string" && entry.run_id);
  const first = going[0] ?? null;
  const topic = typeof first?.topic === "string" ? first.topic.trim() : "";
  const banner = first && first.run_id !== openRunId ? {
    runId: first.run_id,
    text: topic ? say("busy_banner", { topic }) : headerLabel("busy_banner_plain"),
    view: headerLabel("busy_view"),
  } : null;
  const blocked = atCapacity === true;
  return { banner, blocked, reason: blocked ? headerLabel(first ? "busy_reason" : "busy_reason_other") : "" };
}

/* Whether a run's failure is one its reader cannot fix alone, so the page
 * shows the run's ID to copy and the operator's contact.
 *
 * The sentence for an unrecognised failure has always ended "contact the
 * operator with the run ID", on a page that showed neither the ID nor a
 * contact (production, 2026-11-18). Those are: a cause the API could not
 * name (`unknown`, or a code this page does not know), and, for a run the
 * reader's own keys did not pay for, the causes only the operator can act
 * on, which FAILURE_NEXT marks with no next step. A cancelled run is the
 * reader's own doing and needs no one. */
export function needsOperator({ state, error_code, funded_by } = {}) {
  if (state !== "failed" && state !== "timeout") return false;
  if (!Object.hasOwn(FAILURE_NEXT, error_code ?? "") || error_code === "unknown") return true;
  return funded_by !== "own_keys" && FAILURE_NEXT[error_code][1] === null;
}

/* When the day's allowance resets, in the reader's own clock. With no quota
 * reading it is the next 00:00 UTC, the server's reset rule. */
export function quotaResetTime(quota) {
  const midnight = new Date(); midnight.setUTCHours(24, 0, 0, 0);
  const reset = quota ? new Date(quota.resets_at) : midnight;
  return Number.isNaN(reset.getTime()) ? "00:00 UTC"
    : reset.toLocaleTimeString(uiLanguage() === "Simplified Chinese" ? "zh-CN" : "en", { hour: "2-digit", minute: "2-digit" });
}

function readableQuota(quota) {
  return Boolean(quota) && Number.isFinite(quota.limit) && Number.isFinite(quota.remaining);
}

/** Composer line for GET /api/quota; text "" when the deployment has no cap. */
export function quotaSummary(quota) {
  if (!readableQuota(quota)) {
    return { text: "", title: "", exhausted: false };
  }
  const time = quotaResetTime(quota);
  const exhausted = quota.remaining <= 0;
  const text = headerLabel(exhausted ? "quota_none" : "quota_left")
    .replace("{remaining}", String(quota.remaining)).replace("{limit}", String(quota.limit))
    .replace("{time}", time);
  return { text, title: headerLabel("quota_title").replace("{time}", time), exhausted };
}

export function stateLabel(state) {
  return STATE_LABELS[uiLanguage()]?.[state] ?? state;
}

// Search-plan preview panel.
const PLAN_STRINGS = {
  English: {
    title: "Check the search before starting",
    lede: "Papers, patents and market sources will be searched with these terms. "
      + "Edit them if the topic was read wrongly; this check does not use a daily run.",
    // An account: the check was made on the account's own key, and says so.
    lede_own: "Papers, patents and market sources will be searched with these terms. "
      + "Edit them if the topic was read wrongly. This check was one small request on your model key.",
    // An account with no keys whose check the deployment made: an
    // administrator it funds, or a newcomer on a trial assessment.
    lede_funded: "Papers, patents and market sources will be searched with these terms. "
      + "Edit them if the topic was read wrongly. "
      + "This check was paid for by this site, not with a key of yours, and does not use a daily run.",
    // Above the search phrase, when the topic is only a DOI or an arXiv ID (#1714).
    identified_paper: "This link is for: {title}",
    paper_not_found: "No paper was found for this DOI or arXiv ID. Check it, or type the paper's title.",
    paper_lookup_failed: "The paper's record could not be read just now. Try again, or type the paper's title.",
    search_topic: "Search phrase",
    aliases: "Also searched as",
    components: "Parts searched separately",
    // In place of the chips once fewer than two parts are left (app.js activeComponents).
    components_too_few: "Fewer than two parts are left, so none is searched separately.",
    remove: "Remove",
    start: "Start assessment",
    edit: "Change topic",
    start_without: "Start without a preview",
    previewing: "Reading the topic…",
    // Under "Reading the topic…", each second (planWait).
    waited: "Waiting {seconds} s · usually within {usual} s",
    waited_long: "Waiting {seconds} s, longer than the usual {usual} s. "
      + "The topic is still being read: keep waiting, or cancel.",
    cancel: "Cancel preview",
    cancelled: "Preview cancelled; it uses none of today's runs. You can start without it "
      + "(the run will choose its own search terms), or submit the topic again for a new preview.",
    // An account previewing on its own key: the request it sent goes on at the provider.
    cancelled_own: "Preview cancelled; it uses none of today's runs. The request already sent may still "
      + "finish on your model key. You can start without it (the run will choose its own search terms), "
      + "or submit the topic again for a new preview.",
    // Beside the button that starts the run (planStartNote).
    takes: "Takes about {range}",
    takes_unknown: "No time estimate yet: some steps have not been finished by any run here",
    quota_uses: "Uses 1 of today's runs ({remaining} left now)",
    quota_last: "Uses today's last run",
    quota_out: "No runs left today (resets {time}): starting now will be refused",
    quota_unread: "Uses 1 of today's runs (how many are left could not be read)",
    quota_own: "{text}; runs on your own keys count too",
    unresolved: "No technology or research subject could be identified in this description. "
      + "Name the technology, for example “sodium-ion batteries for grid storage”.",
    unresolved_url: "This is a web address, and the page behind it is not opened here. "
      + "Type the title of the paper or the name of the technology instead, or attach the PDF.",
    unavailable: "The search preview is unavailable ({reason}). You can start anyway; the run will choose its own search terms.",
    limit: "Today's search previews are used up. You can start anyway; the run will choose its own search terms.",
    no_answer: "The model did not answer, so the search could not be previewed. "
      + "You can start anyway; the run will choose its own search terms.",
    no_answer_own: "Your model did not answer, so the search could not be previewed. "
      + "If your key or model name is wrong the run will fail too: check them under API keys. You can also start anyway.",
    // The request itself failed (POST /api/plan no_plan_reason "call_failed"), #974.
    call_failed: "The request to the model failed, so the search could not be previewed. "
      + "You can start anyway; the run will choose its own search terms.",
    call_failed_unsearched: "The request to the model failed, so the search could not be previewed. "
      + "A run started now would most likely stop before searching, since the topic has to be translated "
      + "by the same model first, and it would still count as one of today's runs. "
      + "Try again later, or write the topic in English.",
    call_failed_own: "The request to your model failed, so the search could not be previewed. "
      + "If your key or model name is wrong the run will fail too: check them under API keys. You can also start anyway.",
    call_failed_own_unsearched: "The request to your model failed, so the search could not be previewed. "
      + "A run started now would most likely stop before searching and still count as one of today's runs: "
      + "check your key and model name under API keys, try again later, or write the topic in English.",
    // Provider refused the key (HTTP 401, "key_refused") or had a fault/rate-limit/timeout ("provider_fault"), #1562.
    key_refused: "The model provider did not accept this site's key, so the search could not be previewed. "
      + "A run started now would fail too. Try again later, or use your own keys under API keys.",
    key_refused_own: "Your model provider did not accept your key, so the search could not be previewed. "
      + "A run started now would fail too. Correct the key under API keys, then try again.",
    // Model declined the topic ("content_blocked") or account balance is empty ("balance_empty"), #1636.
    content_blocked: "The model declined this topic, so the search could not be previewed. "
      + "A run started now would probably stop for the same reason. Reword the topic, then try again.",
    content_blocked_own: "Your model declined this topic, so the search could not be previewed. "
      + "A run started now would probably stop for the same reason. Reword the topic, or name another model under API keys, then try again.",
    balance_empty: "This site's account with the model provider has no balance left, so the search could not be previewed. "
      + "A run started now would fail too. Try again later, or use your own keys under API keys.",
    balance_empty_own: "Your account with the model provider has no balance left, so the search could not be previewed. "
      + "A run started now would fail too. Top up the account, then try again.",
    provider_fault: "The model provider had a fault, was too busy or did not answer in time, so the search could not be previewed. "
      + "Try again in a few minutes, or start anyway.",
    provider_fault_unsearched: "The model provider had a fault, was too busy or did not answer in time, so the search could not be previewed. "
      + "A run started now would most likely stop before searching, since the topic has to be translated "
      + "by the same model first, and it would still count as one of today's runs. "
      + "Try again later, or write the topic in English.",
    provider_fault_own: "Your model provider had a fault, was too busy or did not answer in time, so the search could not be previewed. "
      + "That does not mean your key is wrong. Try again in a few minutes, or start anyway.",
    provider_fault_own_unsearched: "Your model provider had a fault, was too busy or did not answer in time, so the search could not be previewed. "
      + "That does not mean your key is wrong. A run started now would most likely stop before searching, since the topic has to be translated "
      + "by the same model first, and it would still count as one of today's runs. "
      + "Try again later, or write the topic in English.",
    // The model answered, without a usable search phrase ("no_search_phrase"), #1383:
    // a key that got an answer works, so it is not sent to be checked.
    no_search_phrase: "The model gave no usable search phrase, so there is no preview. "
      + "You can start anyway; the run will choose its own search terms.",
    no_search_phrase_unsearched: "The model gave no usable search phrase, so there is no preview. "
      + "A run started now would most likely stop before searching, since the topic has to be translated "
      + "by the same model first, and it would still count as one of today's runs. "
      + "Write the topic in English, or try again later.",
    no_search_phrase_own: "Your model gave no usable search phrase, so there is no preview. "
      + "You can start anyway; the run will choose its own search terms.",
    no_search_phrase_own_unsearched: "Your model gave no usable search phrase, so there is no preview. "
      + "A run started now would most likely stop before searching, since the topic has to be translated "
      + "by the same model first, and it would still count as one of today's runs. "
      + "Write the topic in English, or try again later.",
    too_short: "The search phrase needs at least 3 characters.",
    not_english: "Write the search phrase in English: a phrase in another script is not searched.",
  },
  "Simplified Chinese": {
    title: "开始前确认检索方向",
    lede: "系统将用以下检索词查找论文、专利和市场资料。如果理解有误，可以直接修改；这一步不占用每日运行次数。",
    lede_own: "系统将用以下检索词查找论文、专利和市场资料。如果理解有误，可以直接修改。这一步用你的模型 Key 发了一次很小的请求。",
    lede_funded: "系统将用以下检索词查找论文、专利和市场资料。如果理解有误，可以直接修改。这一步的费用由本站承担，没有使用你的 API Key，也不占用每日运行次数。",
    identified_paper: "这个链接对应的论文：{title}",
    paper_not_found: "没有找到这个 DOI 或 arXiv 编号对应的论文。请核对，或直接填论文标题。",
    paper_lookup_failed: "暂时读不到这篇论文的记录。请重试，或直接填论文标题。",
    search_topic: "检索词",
    aliases: "同时检索",
    components: "分别检索的组成部分",
    components_too_few: "剩余的组成部分不足两个，因此不再分别检索。",
    remove: "移除",
    start: "开始评估",
    edit: "修改课题",
    start_without: "跳过预览直接开始",
    previewing: "正在理解课题…",
    waited: "已等待 {seconds} 秒 · 通常 {usual} 秒内",
    waited_long: "已等待 {seconds} 秒，超过通常的 {usual} 秒。仍在处理，可以继续等，也可以取消。",
    cancel: "取消预览",
    cancelled: "已取消预览，不占今日额度。可以跳过预览直接开始（由系统自动确定检索词），也可以重新提交课题，再预览一次。",
    cancelled_own: "已取消预览，不占今日额度。已经发出的那次小请求仍可能在你的模型 Key 上完成。"
      + "可以跳过预览直接开始（由系统自动确定检索词），也可以重新提交课题，再预览一次。",
    takes: "预计用时约 {range}",
    takes_unknown: "暂时无法估计用时：有的步骤本站还没有运行完成过",
    quota_uses: "使用 1 次今日额度（当前剩 {remaining} 次）",
    quota_last: "使用今日最后 1 次额度",
    quota_out: "今日额度已用完（{time} 重置），现在开始会被拒绝",
    quota_unread: "使用 1 次今日额度（剩余次数暂时读不到）",
    quota_own: "{text}；自带 API Key 的运行也计入",
    unresolved: "没能从描述中识别出可评估的技术或研究对象。请写明具体技术，例如“钠离子电池用于电网储能”。",
    unresolved_url: "这是一个网址，这里不会打开它指向的网页。请改填论文标题或技术名称，或者附加 PDF。",
    unavailable: "检索方向预览暂不可用（{reason}）。可以直接开始，由系统自动确定检索词。",
    limit: "今天的检索预览次数已用完。可以直接开始，由系统自动确定检索词。",
    no_answer: "模型没有应答，无法预览检索方向。可以直接开始，由系统自动确定检索词。",
    no_answer_own: "你的模型没有应答，无法预览检索方向。如果模型 Key 或模型名称有误，运行同样会失败：请在“API Key”里检查。也可以直接开始。",
    call_failed: "调用模型的请求失败，无法预览检索方向。可以直接开始，由系统自动确定检索词。",
    call_failed_unsearched: "调用模型的请求失败，无法预览检索方向。现在开始的运行很可能在检索前就停止（课题要先由同一个模型译成英文），"
      + "并且仍会占用一次今日额度。请稍后再试，或用英文填写课题。",
    call_failed_own: "调用你的模型的请求失败，无法预览检索方向。如果模型 Key 或模型名称有误，运行同样会失败：请在“API Key”里检查。也可以直接开始。",
    call_failed_own_unsearched: "调用你的模型的请求失败，无法预览检索方向。现在开始的运行很可能在检索前就停止，并且仍会占用一次今日额度："
      + "请在“API Key”里检查模型 Key 和模型名称，稍后再试，或用英文填写课题。",
    key_refused: "模型服务商不接受本站的 Key，无法预览检索方向。现在开始的运行也会失败。请稍后再试，或在 API Key 里使用你自己的 Key。",
    key_refused_own: "你的模型服务商不接受这个 Key，无法预览检索方向。现在开始的运行也会失败。请在 API Key 里改正后再试。",
    content_blocked: "模型拒绝处理这个课题，无法预览检索方向。现在开始的运行很可能因同样的原因停止。请换一种说法描述课题后再试。",
    content_blocked_own: "你的模型拒绝处理这个课题，无法预览检索方向。现在开始的运行很可能因同样的原因停止。请换一种说法描述课题，或在 API Key 里换一个模型后再试。",
    balance_empty: "本站在模型服务商的账户余额不足，无法预览检索方向。现在开始的运行也会失败。请稍后再试，或在 API Key 里使用你自己的 Key。",
    balance_empty_own: "你在模型服务商的账户余额不足，无法预览检索方向。现在开始的运行也会失败。请充值后再试。",
    provider_fault: "模型服务商出错、繁忙或没有及时应答，无法预览检索方向。请过几分钟再试，也可以直接开始。",
    provider_fault_unsearched: "模型服务商出错、繁忙或没有及时应答，无法预览检索方向。现在开始的运行很可能在检索前就停止（课题要先由同一个模型译成英文），"
      + "并且仍会占用一次今日额度。请稍后再试，或用英文填写课题。",
    provider_fault_own: "你的模型服务商出错、繁忙或没有及时应答，无法预览检索方向。这不代表你的 Key 有问题。请过几分钟再试，也可以直接开始。",
    provider_fault_own_unsearched: "你的模型服务商出错、繁忙或没有及时应答，无法预览检索方向。这不代表你的 Key 有问题。"
      + "现在开始的运行很可能在检索前就停止（课题要先由同一个模型译成英文），并且仍会占用一次今日额度。请稍后再试，或用英文填写课题。",
    no_search_phrase: "模型没有给出可用的检索词，因此没有预览。可以直接开始，由系统自动确定检索词。",
    no_search_phrase_unsearched: "模型没有给出可用的检索词，因此没有预览。现在开始的运行很可能在检索前就停止（课题要先由同一个模型译成英文），"
      + "并且仍会占用一次今日额度。请用英文填写课题，或稍后再试。",
    no_search_phrase_own: "你的模型没有给出可用的检索词，因此没有预览。可以直接开始，由系统自动确定检索词。",
    no_search_phrase_own_unsearched: "你的模型没有给出可用的检索词，因此没有预览。现在开始的运行很可能在检索前就停止（课题要先由同一个模型译成英文），"
      + "并且仍会占用一次今日额度。请用英文填写课题，或稍后再试。",
    too_short: "检索词至少需要 3 个字符。",
    not_english: "检索词请用英文填写：含中文等其他文字的检索词不会被检索。",
  },
};

export function planLabel(key) {
  return (PLAN_STRINGS[uiLanguage()] ?? PLAN_STRINGS.English)[key] ?? PLAN_STRINGS.English[key];
}

function planSay(key, values = {}) {
  return Object.entries(values).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, () => String(value)), planLabel(key));
}

/* How long a preview usually takes at most, in seconds. Nothing on the
 * server records a preview's time (it is one planner call,
 * api/plan_preview.py, with no stage record like a run's), so this is a
 * fixed bound from what has been seen, stated as such:
 * - on production, qwen3.8-2.4t-a95b: 55-60 s in the page review of
 *   2026-11-27, and 14 s the next day for another topic;
 * - 28-42 s on qwen3.7-max-preview with thinking on (2026-10-23, the comment
 *   on language._llm_call's timeout);
 * - 2 s on production on 2026-11-30, the deployment's key.
 * Until 2026-11-30 the page said "usually 10-60 s", and a 2 s answer showed
 * that for a second or two, below its own low end; only the top is said now.
 * It is also how long the server waits for one planner answer from a
 * model that doesn't think (60 s, language._llm_call); a Claude model or one
 * that thinks gets 120 s. Past it the server is on a second request (a
 * resend after a refused parameter, or the plain translation a Chinese topic
 * falls back to) or that longer wait, so the page says the wait is longer
 * than usual and offers Cancel.
 * Not by model, as the run's estimate is not (api/eta.py). */
export const PLAN_WAIT_USUAL_SECONDS = 60;

/** The line under "Reading the topic…" after `seconds`, and whether that is past the usual time. */
export function planWait(seconds) {
  const slow = seconds > PLAN_WAIT_USUAL_SECONDS;
  return { text: planSay(slow ? "waited_long" : "waited", { seconds, usual: PLAN_WAIT_USUAL_SECONDS }), slow };
}

/* How long the run takes, from api/eta.py's range for a run with every stage
 * ahead (POST /api/plan run_eta): "" when the reply carried none (a refused
 * or cancelled preview, or a server from before the field), the reason
 * when a stage has no time on record. Widened ranges say so, and a midpoint
 * past the run's limit says that, in the run page's own words. */
function startTime(eta, limitSeconds) {
  if (eta === undefined) return "";
  const low = eta?.low_seconds;
  const high = eta?.high_seconds;
  if (!Number.isFinite(low) || !Number.isFinite(high) || low < 0 || high < low) return planLabel("takes_unknown");
  let text = planSay("takes", { range: minutesRange(low, high) });
  if (widened(eta)) text = say("eta_with_why", { text, why: headerLabel("eta_why_few") });
  if (Number.isSafeInteger(limitSeconds) && limitSeconds > 0 && etaMiddle(eta) > limitSeconds) {
    text = `${text} · ${say("deadline_near", { minutes: Math.round(limitSeconds / 60) })}`;
  }
  return text;
}

/* One of today's runs, with the server's own count of what is left (GET
 * /api/quota), never counted down here. An account's run counts whether it
 * runs on its own keys or not (api/runs.py, the account's own cap), which
 * is said, since a key of one's own suggests otherwise. */
function startQuota(quota, ownKeys) {
  let text;
  if (!readableQuota(quota)) text = planLabel("quota_unread");
  else if (quota.remaining <= 0) text = planSay("quota_out", { time: quotaResetTime(quota) });
  else if (quota.remaining === 1) text = planLabel("quota_last");
  else text = planSay("quota_uses", { remaining: quota.remaining });
  return ownKeys ? planSay("quota_own", { text }) : text;
}

/**
 * What the button that starts the run says beside it: { time, quota, title }.
 *
 * `eta` and `limitSeconds` are the preview reply's run_eta and
 * time_limit_seconds (eta undefined when there was no reply with them);
 * `quotaApplies` whether this reader has a daily allowance at all (a
 * visitor on keys alone has none, and gets no preview either); `quota` the
 * last GET /api/quota answer, null when it could not be read; `ownKeys` an
 * account on its own keys. `title` is how the range is drawn and when the
 * allowance resets, as the run page and the composer's line say them.
 */
export function planStartNote({ eta, limitSeconds, quota = null, quotaApplies = false, ownKeys = false } = {}) {
  const time = startTime(eta, limitSeconds);
  const quotaText = quotaApplies ? startQuota(quota, ownKeys) : "";
  const title = [time && eta ? etaTitle(eta) : "", quotaText ? quotaSummary(quota).title : ""]
    .filter(Boolean).join(" ");
  return { time, quota: quotaText, title };
}

// The code points language.py's _detect_script reads as Korean, Japanese,
// Chinese, Arabic, Russian or Hindi. A run stops before searching a phrase with any
// of them (topic_not_translated), and the stop still counts as the day's run;
// said here, before the run is started, it costs nothing.
const NON_ENGLISH_SCRIPT_RE = /[\u0400-\u052F\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\u0900-\u097F\u1100-\u11FF\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\uFB50-\uFDFF\uFE70-\uFEFF]/u;

/** The planLabel key for a preview with no reading (POST /api/plan planned false).
 * A failed request is said as one, and so is an answer without a search phrase
 * (#1383), not as a model that did not answer; and for a topic in a script the
 * run does not search, a run started now would have to translate it with the
 * same model, so it is not said to choose its own terms (#974). `own`: the
 * preview was made on the account's own keys. */
export function planFailure(plan, topic, own = false) {
  const reason = plan?.no_plan_reason;
  if (reason === "paper_not_found" || reason === "paper_lookup_failed") return reason;
  if (reason === "key_refused" || reason === "content_blocked" || reason === "balance_empty") {
    return own ? `${reason}_own` : reason;
  }
  if (reason !== "call_failed" && reason !== "provider_fault" && reason !== "no_search_phrase") {
    return own ? "no_answer_own" : "no_answer";
  }
  const unsearched = NON_ENGLISH_SCRIPT_RE.test(String(topic ?? "")) ? "_unsearched" : "";
  return `${reason}${own ? "_own" : ""}${unsearched}`;
}

/** Whether a run can be started from the panel: not when nothing says what the topic is. */
export function planCanStart(failure) {
  return !["unresolved", "paper_not_found", "paper_lookup_failed"].includes(failure);
}

/** Why a confirmed search phrase cannot start a run: a planLabel key, or null. */
export function searchPhraseProblem(phrase) {
  const text = String(phrase ?? "");
  if (text.length < 3) return "too_short";
  return NON_ENGLISH_SCRIPT_RE.test(text) ? "not_english" : null;
}

// Short stage names for the one-line timing summary; the stage list keeps the
// long ones from i18n.js.
const STAGE_SHORT_LABELS = {
  English: { sources: "Sources", evidence: "Evidence", report: "Report", review: "Review", scoring: "Scoring" },
  "Simplified Chinese": { sources: "来源", evidence: "证据分析", report: "报告撰写", review: "审查", scoring: "评分" },
};

/** "Sources 0:40 · Evidence 1:00 · Report 0:25…" from stage_timings; "" without any. */
export function timingSummary(timings, recovery = null) {
  const labels = STAGE_SHORT_LABELS[uiLanguage()] ?? STAGE_SHORT_LABELS.English;
  // `recovery` puts a resume's seconds under the step it ran (stageSeconds).
  const seconds = stageSeconds(timings, recovery);
  const active = new Set((Array.isArray(timings) ? timings : [])
    .filter((timing) => timing?.active)
    .map((timing) => STAGES[stageIndex(timing.stage)]?.id));
  return STAGES
    .filter((s) => seconds[s.id] != null)
    .map((s) => `${labels[s.id]} ${formatDuration(seconds[s.id])}${active.has(s.id) ? "…" : ""}`)
    .join(" · ");
}

/* Whether a helper ledger can be read: "not_recorded", "unreadable", or
 * "recorded" (which includes a record whose saving failed). Its shape is
 * checked once, here, for both ways of saying it. */
export function auxiliaryState(value) {
  if (value == null || value?.record_state === "not_recorded") return "not_recorded";
  const count = v => v === null || (Number.isSafeInteger(v) && v >= 0);
  const cost = v => v === null || (typeof v === "number" && Number.isFinite(v) && v >= 0);
  if (typeof value !== "object" || Array.isArray(value) || value.schema_version !== 1
      || value.accounting_scope !== "auxiliary_llm" || value.end_to_end_cost_complete !== false
      || !["recorded", "write_failed", "unreadable"].includes(value.record_state)
      || !["complete", "partial", "pending", "unavailable"].includes(value.coverage)
      || typeof value.cost_complete !== "boolean"
      || ![value.call_count, value.provider_attempt_count, value.total_tokens, value.observed_tokens].every(count)
      || !cost(value.observed_cost_usd)) return "unreadable";
  return value.record_state === "unreadable" ? "unreadable" : "recorded";
}

/** Independent helper observations; never folded into Crew's numeric total.
 * The record as one line, beside an uploaded paper and its receipt; a run's
 * header says the same ledger in a sentence (auxiliarySentence). */
export function auxiliarySummary(value) {
  const labels = AUXILIARY_STRINGS[uiLanguage()] ?? AUXILIARY_STRINGS.English;
  const t = key => labels[key];
  const state = auxiliaryState(value);
  if (state === "not_recorded") return t("aux_not_recorded");
  if (state === "unreadable") return t("aux_unreadable");
  const parts = [t("aux_scope"), `${t("aux_calls")}: ${value.call_count ?? "—"}`,
    `${t("aux_tokens")}: ${value.observed_tokens ?? "—"}`,
    `${t("aux_estimate")}: ${value.observed_cost_usd === null ? "—" : "$" + String(value.observed_cost_usd)}`];
  if (value.coverage !== "complete" || !value.cost_complete) parts.push(t("aux_partial"));
  if (value.record_state === "write_failed") parts.push(t("aux_write_failed"));
  if (value.pdf_reference?.relation === "reference_only") parts.push(t("aux_reference"));
  parts.push(t("aux_limits"));
  return parts.join(" · ");
}

/** Code-owned read faults, not inferred billing or checkpoint success. */
export function runtimeMetadataSummary(fields = []) {
  const labels = {
    usage: "runtime_usage", usage_accounting: "runtime_accounting",
    checkpointing: "runtime_checkpointing", recovery: "runtime_recovery",
  };
  const names = fields.filter(field => Object.hasOwn(labels, field)).map(field => t(labels[field]));
  return names.length ? t("runtime_metadata_unreadable").replace("{fields}", names.join(", ")) : "";
}

/**
 * Human-readable cause for an immutable terminal outcome.
 *
 * The state pill already says completed/failed/cancelled/timeout, but that is
 * only a lifecycle category.  The terminal record says *why* the process
 * entered it.  Keep the known reasons translated and preserve an unknown
 * code verbatim: hiding a future reason behind a generic state would make the
 * browser less inspectable than the API, while textContent keeps it inert.
 */
/* Why a run stopped, in the reader's language.
 *
 * The fallback in English is the API's own allowlisted sentence. A saved
 * academic shortfall supplies the counts for a more specific reason. For
 * another language the API's `error_code` names the cause and `funded_by`
 * says who can act on it, and this table words the pair. A code this table
 * does not know, or a reply without one, keeps the API's sentence rather
 * than a guess; tests/test_failure_reasons.py keeps the table complete.
 *
 * Three readers, as in api/runs.py: `deployment` is a run under an access
 * code, whose reader cannot change the model or the key; `own_keys` is an
 * account's run, whose reader is the only one who can.
 */
const FAILURE_STRINGS = {
  "Simplified Chinese": {
    cancelled: "已按请求取消。",
    provider_content_blocked: "模型服务商的内容检查拦下了这次请求。请换一种说法描述课题，再重新开始。",
    "provider_content_blocked:own_keys": "你的模型服务商的内容检查拦下了这次请求。请换一种说法描述课题，或在 API Key 里换一个模型，再重新开始。",
    provider_empty_answer: "模型在某一步连续三次没有返回任何文字，评估无法完成。请重试，或换一个模型。",
    "provider_empty_answer:own_keys": "你填写的模型在某一步连续三次没有返回任何文字。请重新开始，或在“API Key”里换一个模型。",
    provider_output_limit: "模型没写完回答就到了输出上限，评估无法完成。请换用输出上限更大的模型后重试。",
    "provider_output_limit:deployment": "本站所用的模型没写完回答就到了输出上限。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
    "provider_output_limit:own_keys": "你填写的模型没写完回答就到了输出上限。撰写报告这一步要在一次回答里写出整篇报告：实测的 436 份里，中位数 5,868 个 token，最长 13,506 个。请在“API Key”里换一个输出上限更大的模型，然后点“从检查点续跑”。",
    timeout: "评估超出了时间限制。请缩小课题范围后重试。",
    timeout_resumable: "评估超出了时间限制。这不是你的课题或 API Key 的问题。可以从最近一个已校验的检查点续跑，或重新开始一次运行。",
    provider_auth: "上游服务商拒绝了身份验证。请检查已配置的凭据。",
    "provider_auth:deployment": "本站的模型服务商拒绝了本站的凭据。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
    "provider_auth:own_keys": "有一个服务商拒绝了你的 Key。请在“API Key”里检查模型 Key 和检索 Key，然后重新开始。",
    provider_access_refused: "模型服务商拒绝了访问。所配置的 Key 可能无权使用这个模型，或者服务商不支持当前地区。请向服务商确认这两点，然后重试。",
    "provider_access_refused:deployment": "模型服务商拒绝了本站的访问。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
    "provider_access_refused:own_keys": "你的模型服务商拒绝了访问。你的 Key 可能无权使用这个模型，或者服务商不支持你所在的地区。请向服务商确认这两点，然后重新开始。",
    provider_free_quota: "所配置模型的免费额度已用完。请换一个模型或开通付费后重试。",
    "provider_free_quota:deployment": "本站所用模型的免费额度已用完。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
    "provider_free_quota:own_keys": "你填写的模型的免费额度已用完。请在“API Key”里换一个模型，或在服务商处开通付费，然后重新开始。",
    provider_billing: "模型服务商账户无法扣费。请检查余额后重试。",
    "provider_billing:deployment": "本站的模型服务商账户无法扣费。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
    "provider_billing:own_keys": "你的模型服务商账户无法扣费。请在服务商处检查余额，然后重新开始。",
    provider_model_unavailable: "所配置的模型对本站的 API Key 不可用。请检查模型设置。",
    "provider_model_unavailable:deployment": "本站设置的模型对它的 API Key 不可用。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
    "provider_model_unavailable:own_keys": "你的模型 Key 不能使用你填写的模型。请在“API Key”里检查模型名称，然后重新开始。",
    provider_request_rejected: "所配置的模型拒绝了请求。请确认模型设置填写的是本流程支持的模型。",
    "provider_request_rejected:deployment": "本站设置的模型拒绝了请求。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
    "provider_request_rejected:own_keys": "你填写的模型拒绝了请求。请在“API Key”里换成支持 JSON 输出的模型，然后重新开始。",
    provider_rate_limited: "上游服务商的速率或额度限制已触发。请稍后重试。",
    "provider_rate_limited:own_keys": "你的某个服务商触发了速率或额度限制。请稍后重试，或在服务商处检查额度。",
    topic_not_translated: "课题没有被转成英文检索词，所以没有进行任何检索。",
    "topic_not_translated:own_keys": "课题没有被转成英文检索词，所以没有进行任何检索。如果是你的模型没有应答，请在“API Key”里检查模型 Key 和模型名称，然后重新开始。",
    insufficient_evidence: "系统未能为这个课题收集到足够的已校验证据。请稍后重试或调整课题。",
    provider_response_format: "模型的回答没有按要求的格式返回（需要结构化的 JSON），无法读取。",
    "provider_response_format:own_keys": "你填写的模型的回答没有按要求的格式返回（需要结构化的 JSON），无法读取。如果再次出现，请在“API Key”里换一个模型。",
    quality_checks: "模型的回答没有按要求的格式返回，因此没有通过评估的检查。",
    "quality_checks:own_keys": "你填写的模型的回答没有按要求的格式返回，因此没有通过评估的检查。如果再次出现，请在“API Key”里换一个模型。",
    provider_unreachable: "无法连接上游服务。这不是你的课题或 API Key 的问题。请稍后重试。",
    provider_error: "模型服务商暂时出错，与你的课题和 API Key 无关。请稍后重试。",
    "provider_error:own_keys": "你的模型服务商暂时出错，与你的课题和 API Key 无关。请稍后重试。",
    run_time_limit: "本次运行在下一步完成前到了运行时限，这一步被中途停下或没有开始。这不是你的课题或 API Key 的问题。已完成的步骤都已保存。仍用同一个模型时，从检查点续跑只做剩下的部分；如果换了模型，则只沿用检索结果。",
    server_restart: "运行期间服务器更新重启，这次运行被中断。这不是你的课题或 API Key 的问题。",
    unknown: "评估失败。请重试，或把运行 ID 发给运营者。",
  },
};

// The causes whose sentence sends the reader to the checkpoint. The API gives
// them to every run its time limit stopped, whatever that run had saved.
const TIME_LIMIT_CAUSES = new Set(["timeout_resumable", "run_time_limit"]);

/** The sentence to show for why a run stopped; "" when there is nothing to say.
 *
 * `resumable` is whether the page offers this reader Resume (app.js
 * resumeOffer). Without it a time limit is not said to have left a
 * checkpoint. `canModify` is whether the run is theirs to change; someone
 * it was shared with is told what happened and not what to do about it. */
export function failureText({
  state, error, error_code, funded_by, retrieval_shortfall, quality_check_failure, artifacts, usage,
  auxiliary_usage, resumable = true, canModify = true,
} = {}) {
  if (!resumable && TIME_LIMIT_CAUSES.has(error_code)) {
    const said = headerLabel("time_limit_reached");
    if (!canModify) return said;
    return `${said}${uiLanguage() === "Simplified Chinese" ? "" : " "}${headerLabel("time_limit_start_new")}`;
  }
  // A topic left untranslated because the model never answered: said as that,
  // not as a topic that could not be turned into English (#974).
  if (state === "failed" && error_code === "topic_not_translated" && helperCallsFailed(auxiliary_usage)) {
    return headerLabel(funded_by === "own_keys" ? "untranslated_call_failed_own" : "untranslated_call_failed");
  }
  const table = FAILURE_STRINGS[uiLanguage()];
  const localized = table?.[`${error_code}:${funded_by}`] ?? table?.[error_code];
  const reason = typeof localized === "string" ? localized : typeof error === "string" ? error : "";
  if (state === "failed" && error_code === "quality_checks") {
    const checked = qualityCheckText(quality_check_failure);
    if (checked) {
      if (funded_by !== "own_keys") return checked;
      return `${checked}${uiLanguage() === "Simplified Chinese" ? "" : " "}${headerLabel("quality_check_own_keys")}`;
    }
  }
  if (state === "failed" && error_code === "provider_output_limit" && reason) {
    const written = writerCompletionTokens(usage);
    if (written !== null) {
      const extra = headerLabel("output_limit_writer_tokens").replace("{tokens}", () => written.toLocaleString("en-US"));
      return `${reason}${uiLanguage() === "Simplified Chinese" ? "" : " "}${extra}`;
    }
    return reason;
  }
  if (state !== "failed" || error_code !== "insufficient_evidence") return reason;

  const { stage, accepted_sources: accepted, required_sources: required } = retrieval_shortfall ?? {};
  const hasCounts = (stage === "academic_validation" || stage === "academic_relevance_filter")
    && Number.isSafeInteger(accepted) && Number.isSafeInteger(required) && accepted >= 0 && accepted < required;
  const sentences = [hasCounts
    ? headerLabel(stage === "academic_validation" ? "shortage_validation" : "shortage_relevance")
      .replace("{accepted}", accepted).replace("{required}", required)
    : reason];
  if (hasCounts) sentences.push(shortageCause(retrieval_shortfall));
  if (Array.isArray(artifacts) && !artifacts.includes("report") && !artifacts.includes("draft")) {
    sentences.push(headerLabel(hasCounts ? "shortage_before_report" : "shortage_no_report"));
  }
  return sentences.filter(Boolean).join(uiLanguage() === "Simplified Chinese" ? "" : " ");
}

const QUALITY_AGENTS = new Set(["academic", "patent", "market", "writer", "reviewer", "scorer"]);
export const QUALITY_CHECKS = new Set([
  "analysis_format", "finding_without_sources", "unknown_source_ids", "duplicate_ids",
  "estimate_without_limitations", "correction_plan", "report_shortened",
  "score_source_ids", "score_without_sources", "score_wrong_domain", "score_citation_form", "score_patent_claim", "other",
]);

/* Which agent's answer failed which check, from the API's quality_check_failure; "" without one. */
function qualityCheckText(failure) {
  const { agent, check, attempts } = failure ?? {};
  if (!QUALITY_AGENTS.has(agent) || !QUALITY_CHECKS.has(check)
    || !Number.isSafeInteger(attempts) || attempts < 1) return "";
  const other = check === "other";
  return t(other ? "quality_check_failed_other" : "quality_check_failed")
    .replace("{agent}", () => t(`quality_agent_${agent}`))
    .replace("{n}", attempts)
    .replace("{check}", () => (other ? "" : t(`quality_check_${check}`)));
}

/* Why the academic sources fell short, from the API's counts of the saved
 * audit (api/runs.py _academic_tally); "" where the counts do not say.
 *
 * The run that prompted this (2026-11-25, "passive daytime radiative cooling
 * coatings for warehouse roofs") showed its owner "2 retained, minimum 3"
 * and one button, "Edit topic and retry". Its two OpenAlex queries showed
 * 4 accepted each, so final filtering took back 6. Rerun locally on
 * 2026-11-27, the same topic had final filtering remove 12 of 15, every one
 * for naming neither "warehouse" nor "roofs". Seven on-topic papers in the
 * failed run had no abstract, and a reader took those for the cause, but
 * the queries had filled their slots without them. Before final filtering
 * every acceptable paper is taken, so missing abstracts are named as the
 * reason only for a shortfall at that earlier gate. */
function shortageCause({ stage, filter_removed: removed, filter_removed_off_setting: off,
  abstract_unavailable: thin } = {}) {
  const count = (n) => Number.isSafeInteger(n) && n >= 0;
  const papers = (n) => headerLabel(n === 1 ? "paper_one" : "paper_many");
  if (stage === "academic_relevance_filter") {
    if (!count(removed) || !count(off) || off > removed || removed === 0) return "";
    const key = off === removed ? "shortage_removed_off_setting" : off === 0 ? "shortage_removed_low" : "shortage_removed_mixed";
    return headerLabel(key).replace("{removed}", removed).replace("{papers}", papers(removed)).replace("{off}", off);
  }
  if (!count(thin) || thin === 0) return "";
  return thin === 1 ? headerLabel("shortage_abstracts_one")
    : headerLabel("shortage_abstracts").replace("{n}", thin).replace("{papers}", papers(thin));
}

/** Whether a run's helper-call record (auxiliary_usage) holds calls and
 * every one of them failed: the model never answered them. false where the
 * record is missing or cannot be read. */
export function helperCallsFailed(auxiliary) {
  if (auxiliaryState(auxiliary) !== "recorded") return false;
  const calls = Array.isArray(auxiliary.calls) ? auxiliary.calls : [];
  return calls.length > 0 && calls.every((call) => call?.outcome === "call_failed");
}

/* What to do next, cause by cause: the page's one table for it.
 *
 * A run on the live site (2026-11-15) failed at the evidence step on an OCR
 * model, and the page's one prominent button was "Resume from checkpoint":
 * the same step, on the same model, for another of the day's runs. Which
 * action is the main one depends on the cause, and on whose keys paid.
 *
 * Each row: the main action for a reader whose own keys paid, then for anyone
 * else. `keys` opens the key form (the model can be changed there alone),
 * `resume` continues from the checkpoint, `again` is the same topic as a new
 * run, and null is nothing the reader can do: the deployment's model and key
 * are the operator's. The cause's code is the API's (api/runs.py) and is not
 * decided here; a code this table does not know is read as `unknown`.
 * tests/test_failure_next_steps.py holds a row for every code the API names. */
export const FAILURE_NEXT = {
  quality_checks: ["resume", "resume"],
  provider_response_format: ["resume", "resume"],
  provider_content_blocked: ["keys", "again"],
  provider_empty_answer: ["resume", "resume"],
  provider_auth: ["keys", null],
  provider_access_refused: ["keys", null],
  provider_billing: ["keys", null],
  provider_free_quota: ["keys", null],
  provider_model_unavailable: ["keys", null],
  provider_request_rejected: ["keys", null],
  provider_output_limit: ["keys", null],
  provider_rate_limited: ["resume", "resume"],
  provider_unreachable: ["resume", "resume"],
  provider_error: ["resume", "resume"],
  // Nothing was searched. On an account's own keys it is their model that did
  // not answer; for anyone else the same topic again is what there is to do.
  topic_not_translated: ["keys", "again"],
  insufficient_evidence: ["again", "again"],
  timeout: ["again", "again"],
  timeout_resumable: ["resume", "resume"],
  // The run's own time limit came before a step could start; the steps it
  // finished are saved, so a resume does the rest (2026-11-27: resumed
  // unchanged, the scoring finished in 3:38).
  run_time_limit: ["resume", "resume"],
  server_restart: ["resume", "resume"],
  cancelled: ["resume", "resume"],
  unknown: ["resume", "resume"],
};
// Where the key form is the main action because a key is the trouble, not the model.
const KEY_CAUSES = new Set(["provider_auth", "provider_billing"]);
// The causes a model that cannot do the step produces: its answers fail the checks or cannot be read.
const MODEL_CAUSES = new Set(["quality_checks", "provider_response_format"]);

/* An evidence answer shorter than this, from every analyst that answered,
 * is not one a model that can do the step writes. Measured on outputs/
 * (2026-11-16): over the 269 saved runs with all three analysts on record,
 * no analyst averaged under 643 completion tokens a request, failures
 * included; the run that prompted this averaged 250 to 300. */
export const SHORT_EVIDENCE_ANSWER = 500;
// The crew's own names for the three (config/agents.yaml), each followed there by the topic.
export const EVIDENCE_ROLES = ["Academic Literature Analyst", "Patent Landscape Analyst", "Market and Competitive Intelligence Analyst"];
export const WRITER_ROLE = "Technology Commercialization Report Writer";

/** Completion tokens the report writer wrote when recorded in usage; null otherwise. */
export function writerCompletionTokens(usage) {
  const agents = Array.isArray(usage?.agents) ? usage.agents : [];
  const agent = agents.find((row) => typeof row?.role === "string" && row.role.trim().startsWith(WRITER_ROLE));
  const written = Number(agent?.completion_tokens);
  if (!agent || !Number.isFinite(written) || written <= 0) return null;
  return Math.round(written);
}

/** Whether every evidence analyst answered far shorter than any saved run; null where the usage does not say. */
export function shortEvidenceAnswers(usage) {
  const agents = Array.isArray(usage?.agents) ? usage.agents : [];
  const averages = [];
  for (const name of EVIDENCE_ROLES) {
    const agent = agents.find((row) => typeof row?.role === "string" && row.role.trim().startsWith(name));
    const requests = Number(agent?.requests);
    const written = Number(agent?.completion_tokens);
    if (!agent || !(requests > 0) || !Number.isFinite(written)) return null;
    averages.push(written / requests);
  }
  return averages.every((average) => average < SHORT_EVIDENCE_ANSWER);
}

/**
 * What a run that did not finish offers first, and what its record suggests.
 *
 * `primary` is "keys", "resume", "again" or null; `keys` says which the key
 * form is opened for ("model" or "keys"); `suspect` is "kind" when the
 * model's name says it is another kind of model (`otherKind`, the caller's
 * reading of the name), "short" when its evidence answers were far shorter
 * than any saved run's, and `advice` is the sentence for either. The model
 * is a suspect only for the causes such a model produces, and only to the
 * reader who can change it. null for a run that is not over or that finished.
 */
export function failureGuide({
  state, error_code, funded_by, usage, model, otherKind = false, resumable = false, canModify = true,
  auxiliary_usage = null,
} = {}) {
  if (!["failed", "timeout", "cancelled"].includes(state)) return null;
  const nothing = { primary: null, keys: null, suspect: null, advice: "" };
  if (!canModify) return nothing;
  const code = state === "cancelled" ? "cancelled"
    : Object.hasOwn(FAILURE_NEXT, error_code ?? "") ? error_code : "unknown";
  const own = funded_by === "own_keys";
  let primary = FAILURE_NEXT[code][own ? 0 : 1];
  let suspect = null;
  if (own && MODEL_CAUSES.has(code)) {
    suspect = otherKind ? "kind" : shortEvidenceAnswers(usage) === true ? "short" : null;
    if (suspect) primary = "keys";
  }
  // The model did not answer the translation request: the same topic again
  // fails the same way while it keeps failing, so Run again is not the main
  // action (#974). On the reader's own keys the key form stays first.
  if (code === "topic_not_translated" && primary === "again" && helperCallsFailed(auxiliary_usage)) primary = null;
  if (primary === "resume" && !resumable) primary = "again";
  const advice = suspect
    ? headerLabel(suspect === "kind" ? "advice_model_kind" : "advice_model_short")
      .replace("{model}", () => model || "?").replace("{limit}", () => String(SHORT_EVIDENCE_ANSWER))
    : "";
  return { primary, keys: primary === "keys" ? (KEY_CAUSES.has(code) ? "keys" : "model") : null, suspect, advice };
}

/* Where a resumed run starts again: the first of these whose nodes are not
 * all saved. The node names are the checkpoints' own
 * (checkpoint_runtime.TASK_NODES), and the steps are the stages above, one
 * for one, so this note and the resumed run's own "Run here" line name the
 * same step; a test holds all three together. The reviewer and the scorer
 * were one step until 2026-11-20, when a run that failed in scoring with its
 * reviewer saved was said to start again "at the review and scoring" and its
 * resume ran the scoring alone. */
export const RESUME_STEPS = [
  { stage: "evidence", label: "resume_step_evidence", nodes: ["academic", "patent", "market"] },
  { stage: "report", label: "resume_step_writing", nodes: ["writer"] },
  { stage: "review", label: "resume_step_review", nodes: ["reviewer"] },
  { stage: "scoring", label: "resume_step_scoring", nodes: ["scorer"] },
];

/** The step a resume from these saved checkpoints starts at (the last one when all are saved). */
export function resumeStep(committed) {
  const saved = Array.isArray(committed) ? committed : [];
  return RESUME_STEPS.find((step) => !step.nodes.every((node) => saved.includes(node))) ?? RESUME_STEPS.at(-1);
}

/* What a resume does with saved steps when the model may differ from the
 * run's: a saved step is reused only by the model that made it, the search
 * results by any. "" when both models are known to be the same. */
function modelReuse(step, model, ranOn) {
  if (model && ranOn) return model === ranOn ? "" : headerLabel("resume_note_search_only");
  return headerLabel("resume_note_either_model").replace("{step}", () => headerLabel(step.label));
}

/**
 * The toast once a resume has started: what it is expected to do again,
 * from the same preview the note beside the button read.
 * Until 2026-11-27 it said a recovery run had started "with fresh
 * credentials", when nobody had changed any.
 */
export function resumedToast(committed, preview = null, { model = null, ranOn = null } = {}) {
  if (!Array.isArray(committed) || !committed.includes("retrieval")) return headerLabel("resumed_toast_plain");
  const expected = Array.isArray(preview?.reused_nodes) ? preview.reused_nodes : committed;
  if (!expected.length) return headerLabel("resumed_toast_cold");
  const next = resumeStep(expected);
  const otherwise = modelReuse(next, model, ranOn);
  if (otherwise) {
    return [headerLabel("resumed_toast_plain"), otherwise].join(uiLanguage() === "Simplified Chinese" ? "" : " ");
  }
  if (next === RESUME_STEPS.at(-1)) return headerLabel("resumed_toast_last").replace("{step}", () => headerLabel(next.label));
  return headerLabel("resumed_toast").replace("{step}", () => headerLabel(next.label));
}

/**
 * Beside "Resume from checkpoint": what it costs, where it starts, on which model.
 *
 * `preview` is the API's inspection of the run's own checkpoints for this
 * analysis code and UTC day. Its empty prefix means every step runs again; the
 * worker's eventual validation remains authoritative. `committed` alone is
 * the legacy fallback, not a freshness check.
 *
 * `quota` is whether this reader has a daily allowance at all; `model` is
 * what a resume would run on now and `ranOn` what this run used. A part the
 * page does not know is left out, never guessed. "" when nothing was saved
 * to resume from.
 *
 * `error_code` is the API's code for why the run stopped. A run that stopped
 * at its model's output limit (provider_output_limit) stops there because of
 * the model, so a resume on that same model is likely to stop there again:
 * the note says so, and asks for the model to be changed first. It says it
 * whenever the resume is known not to run on another model, which is also
 * when the page cannot tell which model the resume would use; it says
 * nothing when the saved model is known to differ from the run's, since
 * changing it is what the reader already did.
 *
 * `funded_by` is whose key paid for the run, and the sentence is only for
 * the reader's own. On a run the deployment paid for the model is the
 * operator's, a resume cannot change it, and the guide beside the run
 * already gives such a run no action (#866 asks for the sentence on
 * own-keys runs): telling that reader to change the model first would send
 * them to a setting that cannot affect the run.
 */
export function resumeNote({ committed, quota = false, model = null, ranOn = null, error_code = null,
                             funded_by = null, preview = null } = {}) {
  if (!Array.isArray(committed) || !committed.includes("retrieval")) return "";
  // The API inspects the actual prefix, not the saved-node summary. Older
  // responses without a preview retain the existing note.
  const expected = Array.isArray(preview?.reused_nodes) ? preview.reused_nodes : committed;
  const next = resumeStep(expected);
  const parts = [];
  if (quota) parts.push(headerLabel("resume_note_quota"));
  if (!expected.length) {
    parts.push(headerLabel("resume_note_cold"));
    if (preview?.reason === "pipeline_revision") parts.push(headerLabel("resume_note_revision"));
    else if (preview?.reason === "as_of_date") parts.push(headerLabel("resume_note_date"));
  } else {
    parts.push(modelReuse(next, model, ranOn)
      || headerLabel(quota ? "resume_note_step" : "resume_note_step_first").replace("{step}", () => headerLabel(next.label)));
  }
  if (model) {
    parts.push(headerLabel(ranOn && ranOn !== model ? "resume_note_model_changed" : "resume_note_model")
      .replace("{model}", () => model).replace("{ranOn}", () => ranOn ?? ""));
  }
  const anotherModel = Boolean(model) && Boolean(ranOn) && model !== ranOn;
  if (error_code === "provider_output_limit" && funded_by === "own_keys" && !anotherModel) {
    parts.push(headerLabel("resume_note_output_limit"));
  }
  return parts.join(uiLanguage() === "Simplified Chinese" ? "" : " ");
}

/** The model a run's steps asked for, as its usage records it; null when it records none. */
export function runModel(usage) {
  const agents = Array.isArray(usage?.agents) ? usage.agents : [];
  const named = agents.find((row) => typeof row?.model === "string" && row.model);
  return named ? named.model : null;
}

/**
 * Why a run ended, and whether it spent one of today's runs; "" otherwise.
 *
 * A toast with the reason disappears, and a run opened from the list later
 * never had one. This line stays with the run. The quota sentence comes
 * only from the API's launch-time record: an old run without one, or a
 * damaged one, gets the reason alone rather than a guess.
 */
export function outcomeSummary(progress = {}) {
  const { state, daily_charge, daily_charge_reason } = progress;
  if (!["failed", "timeout", "cancelled"].includes(state)) return "";
  const parts = [];
  const reason = failureText(progress);
  if (reason) parts.push(reason);
  if (daily_charge === "charged") {
    // What resuming would cost is said beside the button that does it (resumeNote).
    parts.push(headerLabel("outcome_charged"));
  } else if (daily_charge === "refunded") {
    // A refund recorded before reasons were keeps the sentence it always had.
    parts.push(headerLabel({ provider_unreachable: "outcome_refunded_unreachable",
      server_restart: "outcome_refunded_restart" }[daily_charge_reason] ?? "outcome_refunded"));
  } else if (daily_charge === "not_charged") {
    parts.push(headerLabel("outcome_not_charged"));
  }
  return parts.join(uiLanguage() === "Simplified Chinese" ? "" : " ");
}

export function terminalSummary(terminal, state = "", errorCode = "") {
  if (state === "running") return "";
  const terminalStates = new Set(["completed", "failed", "cancelled", "timeout"]);
  if (!terminal) {
    if (state === "failed" && errorCode === "server_restart") return "";
    return terminalStates.has(state) ? t("terminal_missing") : "";
  }
  if (terminal.record_state === "unreadable") return t("terminal_unreadable");

  const known = {
    worker_completed: "terminal_worker_completed",
    worker_exception: "terminal_worker_exception",
    user_cancelled: "terminal_user_cancelled",
    hard_timeout: "terminal_hard_timeout",
  };
  const key = known[terminal.reason_code];
  if (terminal.reason_code === "worker_exception" && state === "failed" && errorCode && errorCode !== "unknown") {
    return t("terminal_worker_stopped");
  }
  if (key) return t(key);
  if (terminal.reason_code) {
    return t("terminal_other_reason").replace("{reason}", terminal.reason_code);
  }
  return t("terminal_missing");
}

/** Whether a run simply finished: completed, by the worker's own record, with nothing else to tell.
 *  Only then may the header fold the terminal reason away; every other
 *  ending, and a record that is missing or unreadable, stays in sight. */
/* Whether the worker's word for how a run ended belongs under "Technical
 * details". It does when it says what the state already says: a failed run
 * whose worker raised, a cancelled one the user stopped, a timeout the clock
 * ended, a completion. "worker failed" stood in the header of every failed
 * run, beside a pill that reads FAILED and a line that says why. Anything
 * else stays in the line: a record that is missing or unreadable, a reason
 * this page does not know, or one that disagrees with the state. */
const ORDINARY_ENDINGS = {
  completed: "worker_completed", failed: "worker_exception", cancelled: "user_cancelled", timeout: "hard_timeout",
};
export function isOrdinaryEnding(terminal, state = "") {
  return Boolean(terminal) && terminal.record_state !== "unreadable"
    && Object.hasOwn(ORDINARY_ENDINGS, state) && terminal.reason_code === ORDINARY_ENDINGS[state];
}

export function isPlainCompletion(terminal, state = "") {
  return state === "completed" && Boolean(terminal) && terminal.record_state !== "unreadable"
    && terminal.reason_code === "worker_completed";
}

const TERMINAL_REASON_DETAILS = {
  worker_completed: "terminal_detail_completed",
  worker_exception: "terminal_detail_exception",
  user_cancelled: "terminal_detail_cancelled",
  hard_timeout: "terminal_detail_timeout",
};

const TERMINAL_METHOD_DETAILS = {
  worker_exit: "terminal_detail_worker_exit",
  terminate: "terminal_detail_terminate",
  kill: "terminal_detail_kill",
  already_exited: "terminal_detail_already_exited",
};

/** Explain the terminal record while keeping unfamiliar values inspectable. */
export function terminalTitle(terminal, state = "", errorCode = "") {
  if (state === "running") return "";
  if (!terminal) {
    if (state === "failed" && errorCode === "server_restart") return "";
    return new Set(["completed", "failed", "cancelled", "timeout"]).has(state)
      ? t("terminal_missing_detail")
      : "";
  }
  if (terminal.record_state === "unreadable") return t("terminal_unreadable_detail");

  const lines = [];
  if (terminal.reason_code) {
    const code = terminal.reason_code;
    const reason = Object.hasOwn(TERMINAL_REASON_DETAILS, code) ? t(TERMINAL_REASON_DETAILS[code]) : code;
    lines.push(t("terminal_reason_detail").replace("{reason}", () => reason));
  }
  if (terminal.termination_method) {
    const code = terminal.termination_method;
    const method = Object.hasOwn(TERMINAL_METHOD_DETAILS, code) ? t(TERMINAL_METHOD_DETAILS[code]) : code;
    lines.push(t("terminal_method_detail").replace("{method}", () => method));
  }
  return lines.join("\n");
}

/* ── Rendering ─────────────────────────────────────────────────────── */

const STAGE_STATE_KEYS = {
  done: "stage_state_done",
  active: "stage_state_active",
  stopped: "stage_state_stopped",
  pending: "stage_state_pending",
  failed: "stage_state_failed",
};

export function renderStages(container, stages) {
  const list = document.createElement("div");
  list.className = "stages";

  for (const stage of stages) {
    const row = document.createElement("div");
    row.className = "stage";
    row.dataset.state = stage.state;

    const dot = document.createElement("span");
    dot.className = "stage__dot";

    const label = document.createElement("span");
    label.className = "stage__label";
    label.textContent = t(stage.key);

    row.append(dot, label);
    if (stage.state === "reused") {
      // In place of a time: the stage was the earlier run's, not done here.
      const note = document.createElement("span");
      note.className = "stage__meta stage__meta--reused";
      note.textContent = headerLabel("stage_reused");
      row.append(note);
    } else {
      const stateDescription = document.createElement("span");
      stateDescription.className = "visually-hidden";
      stateDescription.textContent = t(STAGE_STATE_KEYS[stage.state]);
      row.append(stateDescription);

      if (stage.seconds != null) {
        const time = document.createElement("span");
        time.className = "stage__meta";
        time.textContent = formatDuration(stage.seconds);
        row.append(time);
      }
    }
    list.append(row);
  }
  const existing = container.querySelector?.(":scope > .stages");
  if (existing) {
    existing.replaceWith(list);
  } else {
    container.innerHTML = "";
    container.append(list);
  }
}
