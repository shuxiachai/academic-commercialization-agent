/* Application shell: view state, routing, and event wiring. */

import * as api from "./api.js";
import * as runView from "./run.js";
import * as compareView from "./compare.js";
import * as sidebar from "./sidebar.js";
import * as result from "./result.js";
import * as i18n from "./i18n.js";
import { markTopicLanguage, needsScopeWarning } from "./topic.js";
import { createPaidReceipts } from "./paid_receipts.js";
import { modelKind } from "./model_kind.js";
import { showToast } from "./toast.js";
import { createLimitTracker, fieldMaxLength } from "./field_limit.js";
import { keepFormLink, keptFormLink, readFormLink } from "./form_link.js";
import { findPassage, passageAt } from "./contents.js";
import { sourceExport } from "./source_export.js";
const t = i18n.t;

// For whoever is looking at a page that does not respond: "scripts" once
// this module runs, "ready" once the boot at the bottom has decided who the
// visitor is. A document without the attribute never ran this file. (The
// test harnesses' document has no element; they are not looking.)
const markBoot = (stage) => { if (document.documentElement) document.documentElement.dataset.boot = stage; };
markBoot("scripts");

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/* One follower at a time. Navigating away from a run must stop its poll loop,
 * or every visited run keeps polling for the life of the page. */
let follower = null;
let activeRunId = null;
// Requests from an old view/session cannot repaint the current identity's
// capability list. A generation also rejects older responses within one login.
let sidebarRevision = 0;
// The bound on the boot's access check, as long as a progress read may take
// (api.js getProgress). The page shows its loading view until the check
// answers; one that never does ends in the boot notice (paintBootFailure).
const BOOT_READ_TIMEOUT_MS = 15_000;
// A read of the run at this address, sent beside the boot's access check
// (startBootReads): { runId, reply }, taken once by openRun.
let bootRun = null;

function invalidateSidebar() {
  sidebarRevision++;
  // The next identity's history is being read, not empty: loading rows, as
  // the markup opens on, until its list answers (sidebar.js loading).
  sidebar.loading($("#runlist"));
  // What one identity searched for, and how far it had paged, is not the
  // next identity's starting point.
  sidebar.resetView?.();
  const search = $("#run-search");
  search.value = "";
  search.hidden = true;
}
// Button elements are disposable (polling, language changes, navigation).
// Paid resume intent belongs to the parent run, not the element clicked.
// This is tab-local exclusion, not cross-tab/server/provider idempotency.
const pendingResumes = new Set();
const paidReceipts = createPaidReceipts();
const INFLIGHT_NOTE_DELAY_MS = 3000;
let inflightNoticeTimer = null;
let inflightNoticeReady = false;
let receiptViewGeneration = 0;
let receiptLookupActive = false;

/* Capacity polling state. Declared here with the other module state rather
 * than beside the scheduler at the bottom: showRun/showCompose re-time the
 * poll and are defined far above it, so leaving these in the boot section
 * made correctness depend on nothing calling those before the module body
 * finished — true today, and not a property worth relying on. */
const CAPACITY_INTERVAL = 10_000;
let capacityTimer = null;
// Whether the run on screen has stopped changing for whoever is reading it:
// it has ended (or is not there), or the server says this reader may not
// change it. Set from the run's own reads (openRun); see scheduleCapacity.
let activeRunSettled = false;

/* ── Toasts ────────────────────────────────────────────────────────── */

function toast(message, variant = "") {
  showToast($("#toasts"), message, variant);
}

/** Localize client-generated errors without rewriting the server's words. */
function errorText(err) {
  if (err?.fallback && err.code !== "network_unreachable") return t("msg_http_fallback").replace("{status}", String(err.status));
  return err?.code === "network_unreachable" ? t("msg_network") : err.message;
}

// Mutation refusals keep their original API detail for older clients, while
// this interface uses stable codes and never repeats a run capability id.
function runMutationErrorMessage(err) {
  const key = {
    run_cancel_pending: "msg_run_cancel_pending",
    run_cancel_failed: "msg_run_cancel_failed",
    run_not_active: "msg_run_not_active",
    run_not_found: "msg_run_not_found",
    run_authorization_unavailable: "msg_run_authorization_unavailable",
    run_delete_active: "msg_run_delete_active",
    run_delete_failed: "msg_run_delete_failed",
  }[err.code];
  return key ? t(key) : errorText(err);
}

function operationErrorMessage(err) {
  if (err.code === "invalid_byok") return t("invalid_byok");
  if (err.code === "byok_required") return t("msg_byok_required");
  if (err.code === "sign_in_required") return t("msg_sign_in_required");
  if (err.code === "session_ended") return t("msg_session_ended");
  if (err.code === "email_unverified") return t("msg_email_unverified");
  if (err.code === "paid_ack_unknown") return t("msg_paid_ack_unknown");
  if (err.code === "paid_receipt_pending") return t("paid_receipt_unknown");
  if (err.code === "not_a_pdf") return t("msg_not_pdf");
  if (err.code === "pdf_no_text") return t("msg_pdf_no_text");
  if (err.code === "pdf_encrypted") return t("msg_pdf_encrypted");
  if (err.code === "paper_extraction_failed") return t("msg_paper_extraction_failed");
  if (err.code === "paper_storage_failed") return t("msg_paper_storage_failed");
  if (err.code === "paid_accounting_unavailable") return t("msg_paid_accounting_unavailable");
  if (err.code === "worker_start_failed") return t("msg_worker_start_failed");
  if (err.code === "run_still_running") return t("msg_run_still_running");
  if (err.code === "run_already_completed") return t("msg_run_already_completed");
  if (err.code === "run_progress_unusable") return t("msg_run_progress_unusable");
  if (err.code === "run_not_found") return t("msg_run_not_found");
  if (err.code === "run_authorization_unavailable") return t("msg_run_authorization_unavailable");
  const key = {
    concurrency_limit: "msg_busy",
    daily_quota_exceeded: "msg_daily_quota",
    account_busy: "msg_account_busy",
    account_daily_quota_exceeded: "msg_account_daily_quota",
    trial_daily_exhausted: "msg_trial_daily_exhausted",
    rate_limited: "msg_rate_limited",
    upload_capacity: "msg_upload_busy",
  }[err.code];
  // Unknown/legacy 429 responses retain the server's reason. Inferring a
  // capacity error from their status used to hide the daily UTC reset rule.
  // The reset is named in the reader's clock, as the quota line names it.
  return err.status === 429 && key
    ? t(key).replace("{time}", () => runView.quotaResetTime(lastQuota)) : errorText(err);
}

function rememberAcceptedRun(accepted) {
  // An account's BYOK runs are tagged to it server-side; only a code-less
  // visitor's runs need the session-only list.
  if (!byokMode || accountMode) return;
  try {
    api.addByokRun(accepted.run_id, accepted.topic);
  } catch {
    // A 202 is already a paid acceptance. Optional sidebar storage must not
    // turn it into a failed submit or keep the user on a retryable composer.
    toast(t("msg_history_unavailable"), "error");
  }
}

/* Whether the deployment pays for this account's operations: an administrator
 * on a deployment that says so (sign-in configuration `admin_funded`). Keys
 * saved here are still sent and used first; without them the server runs the
 * operation on its own keys instead of refusing it. */
function operatorPays() {
  return accountMode && accountAdmin && authConfig?.admin_funded === true;
}

/* Whether this account has keys to pay with: saved with the account on the
 * server (what the sign-in answer says; its requests then carry no keys and
 * the server uses the saved ones), or held in this tab because the account
 * chose not to save them. */
function accountHasKeys() {
  return accountKeysSaved || Boolean(api.getByok());
}

/* Whether this account's next assessment runs on its trial: a verified
 * account the server says still has one (`trial_runs_left`, which is 0 for
 * an administrator the deployment funds anyway). A new
 * assessment only; a resume or an upload asks for keys as before. The
 * server decides at the launch, so a count that is stale here costs a
 * refusal with byok_required, never a run nobody agreed to pay for. */
function trialPays() {
  return accountMode && accountVerified && accountTrialLeft > 0;
}

function paintTrialNote() {
  paintKeysNeeded();
  const note = $("#trial-note");
  if (!note) return;
  const show = trialPays() && !accountHasKeys();
  note.hidden = !show;
  note.textContent = show ? t("trial_note").replace("{n}", String(accountTrialLeft)) : "";
}

/* Whether this account cannot start anything yet: no keys, no trial, and
 * nobody else paying. The composer used to look ready in that state ("10 of
 * 10 runs left today", an arrow to press) and said nothing until Run was
 * pressed, which opened the key form. It says so now, beside the way to do
 * it, and the allowance, which is not what stands in the way, is dimmed.
 * Painted with the trial note: both follow the same facts, so every place
 * that repaints one repaints the other. */
function keysNeeded() {
  return accountMode && !accountHasKeys() && !operatorPays() && !trialPays();
}

function paintKeysNeeded() {
  const need = keysNeeded();
  $("#keys-needed").hidden = !need;
  $("#quota").classList?.toggle("composer__quota--muted", need);
  paintKeyFormDismiss();
  paintSamplesLink(need);
}

/* The composer's link to the samples. "Browse sample reports — no key
 * needed" is for someone the composer is about to ask for keys; it was shown
 * as well to an account whose keys were saved (2026-11-30). Painted with the
 * line above, from the same fact; the key goes on the element for the
 * language switch, as paintKeyFormDismiss does. */
function paintSamplesLink(need) {
  const link = $("#compose-samples");
  const key = need ? "compose_samples_no_key" : "compose_samples";
  link.dataset.i18n = key;
  link.textContent = t(key);
}

/* The key form's way out, worded by what leaving means. It read "Add keys
 * later" to an account whose keys were already saved. With keys, saved or
 * in the tab, it closes; without, the keys are for later. Painted with the
 * line above because both follow the same fact and every place that changes
 * it already repaints that line. The key goes on the element too, so the
 * language switch (i18n.apply) writes the same word. */
function paintKeyFormDismiss() {
  const button = $("#byok-skip");
  const key = accountHasKeys() ? "byok_close" : "byok_skip";
  button.dataset.i18n = key;
  button.textContent = t(key);
}

// Whether the browser has no network, and says so. Nothing was sent then, so
// nothing has to be marked as unconfirmed. Only `false` counts: a browser that
// is wrongly "online" locks after a failure, which is better than paying twice.
function toldOffline() {
  if (globalThis.navigator?.onLine !== false) return false;
  toast(t("msg_network"), "error");
  return true;
}

// `opener` is what was pressed: it gets focus back if the key form is closed.
async function performPaidRequest(request, deliver, operation = "run", opener = null) {
  if (pendingAccountSignOut || exitingCredentials) return false;
  if (toldOffline()) return false;
  if (accountMode && !accountVerified && !(await confirmVerified())) return false;
  // An account pays with its own keys. Ask for them here, once, rather than
  // letting the server refuse with byok_required after the intent is recorded.
  if (accountMode && !accountHasKeys() && !operatorPays() && !(operation === "run" && trialPays())) {
    await showGate(null, { keysOnly: true, opener });
    if (!accountHasKeys()) { toast(t("msg_byok_required"), "error"); return false; }
  }
  if (pendingAccountSignOut || exitingCredentials) return false;
  // Decided before the request: whether this one, if accepted, spent a trial.
  const onTrial = operation === "run" && !accountHasKeys() && trialPays();
  // Validate locally before recording intent; invalid BYOK cannot cause a
  // request, select operator billing, or manufacture an uncertain receipt.
  api.getByok();
  const settle = paidReceipts.begin();
  let received = false;
  let receiptKey = null;
  try {
    receiptKey = api.beginReceipt(operation);
    // The warning subscribed before this identity existed. Publish the new
    // lookup/storage state before fetch; a stalled reply must not hide it.
    paintPaidReceipt();
    const response = await request(receiptKey);
    received = true;
    // Even an explicit peer exit validates the acknowledgement before its
    // view is deliberately discarded and the caller's finally clears it.
    await deliver(response);
    // Parsing JSON is not delivery. Keep the marker until the run view or
    // extracted attachment actually receives the acknowledgement.
    api.forgetReceipt(receiptKey);
    settle(true);
    if (onTrial) {
      accountTrialLeft = Math.max(0, accountTrialLeft - 1);
      paintTrialNote();
    }
    return true;
  } catch (err) {
    // A definite client rejection is a known outcome, not proof of no cost
    // (PDF validation may follow extraction). Transport/5xx/timeouts and UI
    // handoff faults remain uncertain, and never auto-retry the paid POST.
    const definite = !receiptKey || (!received && err.status >= 400 && err.status < 500
      && err.status !== 408 && !err.code?.includes("receipt"));
    if (definite && receiptKey) api.forgetReceipt(receiptKey);
    settle(definite);
    // The server found no usable keys for this account although the page
    // believed some were saved (removed elsewhere, or no longer readable):
    // the next attempt asks for them instead of being refused again.
    if (err.code === "byok_required") { accountKeysSaved = false; paintTrialNote(); }
    throw err;
  }
}

function requirePaidIdentity(response, field) {
  if (!response || typeof response[field] !== "string" || !response[field].trim()) {
    throw new api.ApiError(0, "Paid acknowledgement has no usable identity.", "paid_ack_unknown");
  }
}

/* ── Views ─────────────────────────────────────────────────────────── */

function stopFollowing() {
  follower?.stop();
  follower = null;
  stopClock();
}

// The locator only receives a run capability in its fragment. Keep this
// stricter than a path-shaped string so an untrusted display value cannot
// become a link target, and never place an access code or receipt key here.
// Logical view state stays authoritative even when optional history writes fail.
const locatorRunPattern = /^[0-9]{8}T[0-9]{6}Z-[a-f0-9]{32}$(?![\s\S])/;
function syncSourceLocatorLink(runId = activeRunId) {
  const link = $("#source-locator-link");
  if (!link) return; // The default-off feature deliberately omits the link.
  link.href = `/source-locator${typeof runId === "string" && locatorRunPattern.test(runId) ? `#${runId}` : ""}`;
}

// The server injects an English label; follow the interface language.
function localizeSourceLocatorLink() {
  const link = $("#source-locator-link");
  if (!link) return;
  link.textContent = runView.headerLabel("source_locator");
  link.title = runView.headerLabel("source_locator_title");
}

/* One main pane at a time. "loading" is the one the markup opens on
 * (index.html #pane-loading), until the boot has decided what this visit is:
 * the composer, a run or a comparison. Until 2026-11-28 the markup opened on
 * the composer, and a shared link showed "What should we assess?" before its
 * report (tests/test_boot_loading.py). */
const PANES = ["loading", "compose", "run", "compare"];
function showPane(name) {
  for (const pane of PANES) $(`#pane-${pane}`).hidden = pane !== name;
  paintViewerNote(false);
}

/** A run's reading position is put back by the page, once the run is drawn
 * (returnTo); any other view, the landing among them, is the browser's. The
 * mode belongs to the entry on screen, so this is called for an entry the
 * page has just added or come to, never before pushState, which would set it
 * on the entry being left. */
function restoreScrollFor(view) {
  if ("scrollRestoration" in history) history.scrollRestoration = view === "run" ? "manual" : "auto";
}

/* The sentence on the bar over a shared link (enterViewer). "You are reading
 * a shared assessment" stood above "This assessment can no longer be opened"
 * (2026-11-30); on that page (showGone) the bar keeps only the way in, and any
 * pane drawn after it says the sentence again. The key goes on the element
 * too, so the language switch (i18n.apply) writes the same words. showPane
 * calls it for every view, so a page without the bar is left alone. */
function paintViewerNote(gone) {
  const note = $("#viewer-note");
  if (!note) return;
  // Someone whose own session ended is not told that a report was shared with them.
  const key = viewerSessionEnded ? "msg_session_ended" : gone ? "viewer_note_gone" : "viewer_note";
  if (note.dataset.i18n === key) return;
  note.dataset.i18n = key;
  note.textContent = t(key);
}

function showCompose() {
  stopFollowing();
  activeRunId = null;
  paintActiveRun();
  invalidateResumeNote();
  syncSourceLocatorLink();
  showPane("compose");
  document.title = currentTitle();
  try { history.pushState({}, "", "/"); restoreScrollFor("compose"); }
  catch { toast(t("msg_history_unavailable"), "error"); }
  refreshSidebar();
  // Re-time capacity polling: the pending timer was scheduled for whichever
  // state we just left, and a finished run's page had stopped asking at all
  // (scheduleCapacity), so without this the composer's line would not move.
  scheduleCapacity();
  refreshQuota();
  $("#topic").focus();
}

function showRun(runId) {
  activeRunId = runId;
  // The line about a run in progress is not shown on that run's own page.
  paintActiveRun();
  invalidateResumeNote();
  savedResumeModel = { runId: null, pending: null, known: false, model: null };
  syncSourceLocatorLink();
  showPane("run");
  refreshSidebar();
  scheduleCapacity();
}

/* ── Run pane ──────────────────────────────────────────────────────── */

/* The clock ticks locally rather than on poll responses.
 *
 * Elapsed time arrives with each poll, and the poll interval widens to four
 * seconds once a run settles in — so a clock painted only from responses
 * visibly jumped four seconds at a time. Each response re-anchors the local
 * clock instead, which keeps it accurate without tying it to network timing. */
let clock = null;

function stopClock() {
  if (clock) clearInterval(clock);
  clock = null;
}

function startClock(fromSeconds, format = runView.formatDuration, onTick) {
  stopClock();
  const now = () => globalThis.performance?.now() ?? Date.now();
  const anchor = now();
  const paint = () => {
    const sincePoll = Math.max(0, Math.floor((now() - anchor) / 1000));
    $("#run-elapsed").textContent = format(fromSeconds + sincePoll);
    onTick?.(sincePoll);
  };
  paint();
  clock = setInterval(paint, 1000);
}

function timingLine(id, text) {
  const line = $(id);
  line.textContent = text;
  line.hidden = !text;
}

const runTitleToggle = result.createTitleToggleTracker({ expandedClass: "pane__title--expanded" })
  .bind($("#run-title"), $("#run-title-toggle"));
document.fonts?.ready?.then?.(() => runTitleToggle.refresh());
document.fonts?.addEventListener?.("loadingdone", () => runTitleToggle.refresh());

function paintHeader(progress) {
  const {
    topic, state, elapsed_seconds, source_counts, usage, usage_accounting, auxiliary_usage, started_with_search_plan,
    terminal, status_record_state, checkpointing, recovery, runtime_metadata_unreadable, steps_read_state,
    stage_timings, eta, pipeline_revision, error_code, funded_by, daily_charge,
    llm_model, lineage, run_id, continued_by,
  } = progress;
  if (topic) {
    const title = $("#run-title");
    const changed = title.textContent !== topic;
    title.textContent = topic;
    markTopicLanguage(title, topic);
    if (changed) runTitleToggle.reset();
    else runTitleToggle.refresh();
  }
  document.title = currentTitle();

  // Whoever may not change this run reads it: someone it was shared with.
  // Its header was written for the person who ran it (token counts, "see
  // your provider's console", stage times, a paragraph about resuming) and
  // said "3:57" of an assessment that took 29 minutes over two runs. A
  // reader is told when it was assessed, on which model, and how long it
  // took in all (run.js readerHeader); the owner's screen keeps its own clock.
  // What the reads return is not changed either: only what is drawn.
  const reader = viewerMode || !mayModify(progress);
  const header = runView.readerHeader(progress);
  const view = reader ? header : null;

  const pill = $("#run-pill");
  pill.className = `pill pill--${state}`;
  pill.textContent = runView.stateLabel(state);

  const assessed = $("#run-assessed");
  assessed.textContent = header.assessed ?? "";
  assessed.title = header.title ?? "";
  assessed.classList?.toggle("run-assessed--print-only", !reader && Boolean(assessed.textContent));
  assessed.hidden = !reader || !assessed.textContent;
  const model = $("#run-model");
  model.textContent = view?.model ? `${view.assessed ? "· " : ""}${view.model}` : "";
  model.hidden = !model.textContent;

  // The owner's paper has the assessment date, so it needs the same wording
  // and complete duration as the reader's header, even for a resumed run.
  const elapsed = $("#run-elapsed");
  elapsed.classList?.toggle("run-elapsed--screen-only", !reader);
  $("#run-print-elapsed").textContent = !reader && header.seconds !== null
    ? `${header.assessed ? "· " : ""}${runView.readerTime(header.timeKey, header.seconds)}` : "";

  // The reader's time is the whole assessment's, and nothing where it is not known for certain.
  const lead = view && (view.assessed || view.model) ? "· " : "";
  const elapsedText = view
    ? (seconds) => (view.seconds === null ? "" : `${lead}${runView.readerTime(view.timeKey, seconds)}`)
    : runView.formatDuration;
  const live = state === "running" && !reader;
  const paintDeadline = (sincePoll) => {
    const { line, note } = runView.deadlineView(progress, sincePoll);
    timingLine("#run-deadline", line);
    timingLine("#run-deadline-note", note);
  };
  if (!live) {
    timingLine("#run-deadline", "");
    timingLine("#run-deadline-note", "");
  }
  if (state === "running" && view?.seconds !== null) {
    startClock(view ? view.seconds : elapsed_seconds ?? 0, elapsedText, live ? paintDeadline : null);
  } else {
    stopClock();
    elapsed.textContent = elapsedText(view ? view.seconds : elapsed_seconds);
  }

  // What recent runs on this model took from this step on, for a run still going.
  timingLine("#run-current-step", live ? runView.currentStep(progress.stage) : "");
  const etaText = live ? runView.etaSummary(eta, progress.stage) : "";
  timingLine("#run-eta", live ? `${runView.headerLabel("eta_heading")} · ${etaText || runView.headerLabel("eta_missing")}` : "");
  $("#run-eta").title = etaText ? runView.etaTitle(eta) : "";
  paintNotifyButton(state);

  const summary = reader ? "" : runView.sourceSummary(source_counts);
  const el = $("#run-sources");
  el.textContent = summary ? `· ${summary}` : "";

  // Which model and which code: the deployment swaps models without notice,
  // so a report must say what produced it rather than leave the reader to
  // assume today's model. Both values ride on the status payload already.
  // A reader has the model in the line above; the revision is a maintainer's.
  const identity = reader ? "" : runView.identitySummary(usage, pipeline_revision);
  const identityEl = $("#run-identity");
  identityEl.textContent = identity;
  identityEl.title = identity ? runView.headerLabel("identity_title") : "";

  // Shown for failed runs too: a run that died halfway still spent whatever
  // it spent, and that is the bill nobody can otherwise estimate. Not to a
  // reader: what the run used and cost is its owner's account. Said in two
  // sentences, the steps' and the helper calls': the two ledgers joined by
  // dots read as 33.5k tokens and then 0, "Crew nodes only" and then
  // "excludes Crew" (2026-11-30). The helpers' sum is said, never added.
  const spend = reader ? "" : runView.usageSummary(usage, usage_accounting, progress);
  const spendEl = $("#run-usage");
  const helpers = reader ? "" : runView.auxiliarySentence(auxiliary_usage, started_with_search_plan, state);
  spendEl.textContent = [spend, helpers].filter(Boolean).join(runView.headerLabel("usage_detail_join"));
  spendEl.title = reader ? "" : [runView.usageTitle(usage, usage_accounting, progress), helpers].filter(Boolean).join("\n");
  // Folded, never dropped: the full accounting text with its caveats stays in
  // the DOM and one click away, while the header leads with the outcome.
  $("#run-usage-details").hidden = !spendEl.textContent;
  // The fold is headed by what the run used and what that is estimated to
  // have cost; where nothing was counted it keeps its plain name. The text
  // above, with the helper ledger and every caveat, is the detail inside.
  const headline = reader ? "" : runView.usageHeadline(usage, usage_accounting, funded_by);
  $("#run-usage-label").textContent = `· ${headline || runView.headerLabel("usage_details")}`;

  // Where the time went, folded the same way. The stage list shows it while
  // the run is going; the finished view replaces that list.
  const timingEl = $("#run-timing");
  timingEl.textContent = reader ? "" : runView.timingSummary(stage_timings, recovery);
  $("#run-timing-details").hidden = !timingEl.textContent;
  $("#run-timing-label").textContent = `· ${runView.headerLabel("stage_timing")}`;

  // State alone cannot distinguish a worker failure from a watchdog stop, and
  // a missing/unreadable terminal record must not look like an ordinary clean
  // finish.  Consume the same projection returned by both public endpoints so
  // the last API-to-browser seam preserves the process reason as well.
  const terminalEl = $("#run-terminal");
  const terminalSummary = runView.terminalSummary(terminal, state, progress.error_code);
  terminalEl.textContent = terminalSummary ? `· ${terminalSummary}` : "";
  terminalEl.title = runView.terminalTitle(terminal, state, progress.error_code);

  // The model, the revision and a plain "worker completed" are for whoever
  // needs them, under one fold. The state pill already says COMPLETED; the
  // worker's word for it adds nothing a reader can use. Any other ending
  // (an exception, a timeout, a record that is missing or cannot be read)
  // is not folded: its reason stays in the line, where it always was. The
  // element and its text are the same either way; only its place differs.
  // "worker failed" beside a pill that reads FAILED and a line that says why
  // is the same thing a third time: folded too, like a plain completion.
  const ordinaryEnding = runView.isOrdinaryEnding(terminal, state);
  const tech = $("#run-tech-details");
  if (ordinaryEnding) tech.append?.(terminalEl);
  else $("#run-status-record").before?.(terminalEl);
  tech.hidden = reader || !(identity || ordinaryEnding);
  $("#run-tech-label").textContent = `· ${runView.headerLabel("tech_details")}`;

  // Why it ended and whether it spent one of today's runs, kept with the run
  // rather than in a toast that is gone before the page is read again.
  const outcomeEl = $("#run-outcome");
  // Whether it spent a daily run is said to the owner whose run it was.
  const outcome = runView.outcomeSummary({
    ...progress, ...resumeOffer(progress), daily_charge: reader ? null : daily_charge,
  });
  outcomeEl.textContent = outcome;
  outcomeEl.hidden = !outcome;
  paintRunHelp({ state, error_code, funded_by, run_id });
  // What a resume reused and the two runs' sums are the owner's; a reader has the total above.
  paintLineage(reader ? {} : { state, recovery, lineage, elapsed_seconds, usage, usage_accounting });
  paintContinued(continued_by);

  // A run takes minutes and does not need the page. Said to whoever started
  // it; an account that has not asked for the finish email is offered it.
  const leaving = state === "running" && !reader;
  $("#run-leave").hidden = !leaving;
  $("#run-leave-text").textContent = leaving ? runView.headerLabel(byokMode && !accountMode ? "leave_note_tab" : "leave_note") : "";
  const offer = $("#run-leave-notify");
  offer.hidden = !(leaving && accountMode && authConfig?.notices === true && !accountNotify);
  offer.textContent = runView.headerLabel("leave_notify");

  // Terminal success is still usable when its live projection is damaged,
  // but missing audit fields must not silently masquerade as a clean read.
  const statusRecordEl = $("#run-status-record");
  statusRecordEl.textContent = status_record_state === "unreadable"
    ? `· ${t("status_record_unreadable")}` : "";

  const runtimeFault = runView.runtimeMetadataSummary(runtime_metadata_unreadable ?? []);
  $("#run-step-record").textContent = ["partial", "unavailable"].includes(steps_read_state)
    ? `· ${t("steps_" + steps_read_state)}` : "";
  $("#run-runtime-record").textContent = runtimeFault ? `· ${runtimeFault}` : "";

  // What a resumed run reused is said in words under the header
  // (paintLineage), where it used to be a count of checkpoints here. This
  // badge is what is left: a run whose own checkpoints could not all be
  // saved, which a successful reuse must not hide.
  const recoveryEl = $("#run-recovery");
  const degraded = checkpointing?.state === "degraded";
  recoveryEl.textContent = degraded ? `· ${t("recovery_degraded_short")}` : "";
  recoveryEl.title = degraded ? (checkpointing.errors ?? []).join("\n") : "";
}

/* A resumed run, under its header line: what it took from the run it
 * continues, with that run one click away, and what the two took together
 * (run.js lineageSummary words it; the sums are the server's). */
function paintLineage(facts) {
  const line = $("#run-lineage");
  const view = runView.lineageSummary(facts);
  line.replaceChildren?.();
  const parts = view ? [view.reuse, view.totals, view.missing].filter(Boolean) : [];
  line.hidden = !parts.length;
  if (!parts.length) return;
  const space = i18n.language() === "Simplified Chinese" ? "" : " ";
  parts.forEach((text, index) => {
    if (index) line.append(space);
    const [before, after] = text.split("{earlier}");
    if (after === undefined) {
      line.append(text);
      return;
    }
    line.append(before);
    const name = runView.headerLabel("lineage_earlier");
    if (view.earlier) {
      // The earlier run is this reader's to open: its id is in this run's own record.
      const link = document.createElement("button");
      link.type = "button";
      link.className = "run-lineage__link";
      link.id = "run-lineage-earlier";
      link.textContent = name;
      link.addEventListener("click", () => openRun(view.earlier));
      line.append(link);
    } else {
      line.append(name);
    }
    line.append(after);
  });
}

/* On a run that stopped and was resumed later: that it was. The way to the
 * run that continued it is the main button in the row below (paintActions).
 * The server names that run only to whoever may modify this one, so a reader
 * of a shared link sees nothing here. */
function paintContinued(runId) {
  const line = $("#run-continued");
  const known = typeof runId === "string" && runId !== "";
  line.hidden = !known;
  $("#run-continued-text").textContent = known ? runView.headerLabel("continued_note") : "";
}

/* Under the reason a run failed, when it is one the reader cannot fix alone:
 * the run's ID, a button that copies it, and the operator's contact. The
 * contact is the deployment's own published line (OPERATOR_CONTACT), from
 * the sign-in configuration or the health reading; none is written here. */
const MAIL_ADDRESS = /^[^\s@<>"']+@[^\s@<>"']+\.[^\s@<>"']+$/;
// The facts the line was last drawn from, so a health reading that comes
// after the run's read draws it again with the contact it publishes
// (noteHealthFacts). A run's first read has gone out beside the boot's access
// check since 2026-11-28, before the reading is asked for.
let runHelpFacts = null;
function paintRunHelp({ state, error_code, funded_by, run_id }) {
  runHelpFacts = { state, error_code, funded_by, run_id };
  const help = $("#run-help");
  const runId = typeof run_id === "string" && run_id ? run_id : activeRunId;
  const shown = Boolean(runId) && runView.needsOperator({ state, error_code, funded_by });
  help.hidden = !shown;
  if (!shown) return;
  $("#run-help-label").textContent = runView.headerLabel("help_run_id");
  $("#run-help-id").textContent = runId;
  const copy = $("#run-help-copy");
  copy.textContent = runView.headerLabel("help_copy");
  copy.onclick = async () => {
    const copied = await copyText(runId);
    toast(runView.headerLabel(copied ? "help_copied" : "help_copy_failed"), copied ? "success" : "error");
  };
  const where = $("#run-help-contact");
  where.replaceChildren?.();
  const published = typeof authConfig?.contact === "string" && authConfig.contact.trim()
    ? authConfig.contact.trim() : deploymentContact;
  if (!published) {
    where.textContent = runView.headerLabel("help_no_contact");
    return;
  }
  const [before, after = ""] = runView.headerLabel("help_contact").split("{contact}");
  const who = document.createElement(MAIL_ADDRESS.test(published) ? "a" : "span");
  who.textContent = published;
  // A message already about this run: the ID is what the operator needs first.
  if (who.tagName === "A") who.href = `mailto:${published}?subject=${encodeURIComponent(`Run ${runId}`)}`;
  where.append(before, who, after);
}

/* The older way to copy, for where a page may not write to the clipboard
 * itself: the browser inside a chat app, an embedded view, a page not served
 * over HTTPS. The text goes into a field, is selected and copied, and the
 * field is gone before anything is drawn. Focus goes back where it was, so
 * a keyboard user is not left on nothing. True only if the browser said it
 * copied: a guess here would tell someone a link is on their clipboard when
 * what is there is whatever they copied last. */
function copyBySelection(text) {
  let field = null;
  let focused = null;
  try {
    focused = document.activeElement;
    field = document.createElement("textarea");
    field.value = text;
    // Read-only keeps a phone's keyboard down; fixed keeps the page from scrolling to it.
    field.setAttribute("readonly", "");
    field.setAttribute("aria-hidden", "true");
    Object.assign(field.style, { position: "fixed", top: "0", left: "0", opacity: "0" });
    document.body.append(field);
    field.select();
    field.setSelectionRange(0, text.length);
    return document.execCommand("copy") === true;
  } catch {
    return false;
  } finally {
    field?.remove();
    try {
      focused?.focus?.();
    } catch {
      // Restoring focus is best-effort if the previous node is no longer available.
    }
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return copyBySelection(text);
  }
}

/* A run's address is what opens it: anyone holding the link can read the
 * run without a code or an account. Copying it is therefore sharing it, and
 * the confirmation says so. Where the browser allows neither way of
 * copying, the address bar already holds the same link. */
function copyLinkButton() {
  const runId = activeRunId;
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "btn btn--secondary";
  copy.id = "run-copy-link";
  copy.textContent = t("copy_link");
  copy.addEventListener("click", async () => {
    const copied = await copyText(`${location.origin}/run/${runId}`);
    toast(t(copied ? "msg_link_copied" : "msg_link_copy_failed"), copied ? "success" : "error");
  });
  return copy;
}

/* A PDF is rendered on its first request, so a plain click on the link is
 * read here: a failed export leaves the report on screen and says where the
 * saved Markdown is. Every poll repaints the actions, so what failed is kept
 * here, by run. */
let failedPdfRun = null;
const pendingPdfDownloads = new Map();

function paintPdfDownloadError(topic) {
  const notice = $("#run-download-error");
  notice.innerHTML = "";
  // A failure belongs to the view it was asked from: painting another run
  // (openRun paints the actions as soon as it shows one) forgets it.
  if (failedPdfRun !== activeRunId) failedPdfRun = null;
  notice.hidden = !failedPdfRun;
  if (notice.hidden) return;
  notice.append(`${t("pdf_download_error")} `);
  const markdown = document.createElement("a");
  markdown.className = "run-shared__new";
  markdown.href = `/api/runs/${activeRunId}/report`;
  markdown.download = runView.markdownDownloadName(topic, activeRunId);
  markdown.textContent = t("pdf_download_markdown");
  notice.append(markdown);
}

function saveBlob(blob, filename) {
  const href = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = href;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  // A browser may still be reading the object URL after the click returns.
  setTimeout(() => URL.revokeObjectURL(href), 60_000);
}

async function downloadPdf(event, link, runId, topic) {
  const existing = pendingPdfDownloads.get(runId);
  if (existing) {
    event.preventDefault();
    existing.links.add(link);
    paintPdfDownloadBusy(link, true);
    return;
  }
  // Leave modified clicks, middle click and Save link as to the real href.
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const pending = { links: new Set([link]) };
  pendingPdfDownloads.set(runId, pending);
  paintPdfDownloadBusy(link, true);
  if (activeRunId === runId) {
    failedPdfRun = null;
    paintPdfDownloadError(topic);
  }
  let result = null;
  try {
    result = await api.getReportPdf(runId);
  } catch {
    // Report below in the still-visible run, or by toast after navigation.
  }
  pendingPdfDownloads.delete(runId);
  for (const pendingLink of pending.links) paintPdfDownloadBusy(pendingLink, false);
  if (result) {
    saveBlob(result.blob, result.filename);
    if (activeRunId !== runId || !$("#run-gone").hidden) {
      toast(t("pdf_download_saved_for_run").replace("{topic}", pdfRunName(topic, runId)), "success");
    }
    return;
  }
  if (activeRunId === runId && $("#run-gone").hidden) {
    failedPdfRun = runId;
    paintPdfDownloadError(topic);
  } else {
    toast(t("pdf_download_failed_for_run").replace("{topic}", pdfRunName(topic, runId)), "error");
  }
}

function pdfRunName(topic, runId) {
  return typeof topic === "string" && topic.trim() ? topic.trim() : runId;
}

function paintPdfDownloadBusy(link, busy) {
  const label = link.pdfLabel;
  if (busy) {
    link.setAttribute("aria-busy", "true");
    link.setAttribute("aria-disabled", "true");
    label.textContent = t("pdf_download_preparing");
  } else {
    link.removeAttribute("aria-busy");
    link.removeAttribute("aria-disabled");
    label.textContent = "PDF";
  }
}

/* Report languages the PDF export prints as black boxes: it does no letter
 * shaping or right-to-left layout. Their readers print from the browser, which
 * does both. Remove a language here once the exporter draws it. */
const NO_PDF_EXPORT_LANGUAGES = ["Arabic", "Hindi"];

function printReportButton() {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn btn--secondary run-print";
  button.textContent = t("print_or_save_pdf");
  button.addEventListener("click", async () => {
    // Only once the Report tab shows its text: a panel still loading prints blank.
    if (!await $("#run-body").openReport?.()) return;
    // Browsers built into some phone apps have no window.print. The button stays and says so (#1391).
    try { window.print(); }
    catch { toast(t("print_unavailable"), "error"); }
  });
  return button;
}

/* The ways a finished report leaves the browser. Markdown first: it is
 * instant, while the PDF renders on first request. */
function reportDownloads(topic = null, outputLanguage = null) {
  const icon = `
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path d="M8 2.5v8m0 0L4.5 7M8 10.5L11.5 7M3 12.5v.5a1 1 0 001 1h8a1 1 0 001-1v-.5"
              stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>`;
  return [
    ["report", runView.markdownDownloadName(topic, activeRunId), "Markdown"],
    ["report.pdf", `${activeRunId}.pdf`, "PDF"],
    ["report.docx", `${activeRunId}.docx`, t("download_word")],
  ].map(([path, filename, label]) => {
    if (path === "report.pdf" && NO_PDF_EXPORT_LANGUAGES.includes(outputLanguage)) return printReportButton();
    const link = document.createElement("a");
    link.className = "btn btn--secondary";
    link.href = `/api/runs/${activeRunId}/${path}`;
    link.download = filename;
    link.innerHTML = icon;
    const text = document.createElement("span");
    text.className = "run-download__label";
    text.textContent = label;
    link.pdfLabel = text;
    link.append(text);
    if (path === "report.pdf") {
      const runId = activeRunId;
      const pending = pendingPdfDownloads.get(runId);
      if (pending) {
        pending.links.add(link);
        paintPdfDownloadBusy(link, true);
      }
      link.addEventListener("click", (event) => downloadPdf(event, link, runId, topic));
    }
    return link;
  });
}

/* When the run on screen is deleted (run.js deletion): a quiet line under its
 * header, or in its last 14 days a notice with the downloads this page offers
 * anyway, the same for its owner and a reader of its link. */
function paintDeletion(state, facts) {
  const ends = runView.deletion({ deletes_after: facts?.deletes_after, state });
  timingLine("#run-kept", ends && !ends.soon ? t("run_kept_until").replace("{date}", ends.date) : "");
  const notice = $("#run-expiry");
  notice.innerHTML = "";
  notice.hidden = !ends?.soon;
  if (notice.hidden) return;
  const downloads = state === "completed" ? reportDownloads(facts.topic, facts.output_language) : [];
  const text = document.createElement("span");
  text.textContent = t(downloads.length ? "run_deleted_after_download" : "run_deleted_after").replace("{date}", ends.date);
  notice.append(text, ...downloads);
}

/* Runs whose cancel has been sent and not yet seen to take effect.
 *
 * Every poll repaints a run's actions, and the server takes a few seconds to
 * stop a worker. A Cancel that only disabled itself was replaced at the next
 * poll by a fresh, enabled one reading "Cancel": the page looked as if the
 * press had not registered, and invited a second. The state is kept here, by
 * run, so whichever button is on the page shows it. liveCancel is that
 * button; a refused cancel hands it back, not the one that was pressed. */
const cancelling = new Set();
let liveCancel = null;
// The run page and the list share this tab-local lock. A missing reply says
// nothing about whether the server removed the run; it is not idempotency.
const deleting = new Set();
let liveDelete = null;

function paintDelete() {
  if (liveDelete) {
    const pending = deleting.has(liveDelete.runId);
    liveDelete.button.setAttribute("aria-disabled", String(pending));
    liveDelete.button.textContent = t(pending ? "deleting_run" : "delete_run");
  }
  sidebar.paintDeleting($("#runlist"), deleting);
}

function paintCancel() {
  if (!liveCancel) return;
  const pressed = cancelling.has(liveCancel.runId);
  liveCancel.button.setAttribute("aria-disabled", String(pressed));
  liveCancel.button.textContent = t(pressed ? "cancelling" : "cancel");
}

/* Whether this visitor may change the run on screen: cancel it, delete it,
 * resume it. The server says so with the run's status (`viewer_can_modify`),
 * by the rule that guards those requests themselves, so this only decides
 * what to offer; a hidden button is a courtesy, not the boundary.
 *
 * Null means the run has no owner on record: a keys-only run, whose id is
 * its only credential. The server cannot say whose it is. This tab can, for
 * the runs it submitted itself, and treats any other as someone else's.
 * No answer at all (no status yet, or a server older than the field) leaves
 * things as they were before the field existed. */
function mayModify(progress) {
  const said = progress?.viewer_can_modify;
  if (typeof said === "boolean") return said;
  if (said === null) return api.getByokRuns().some((run) => run.run_id === activeRunId);
  return true;
}

/* "More": the actions a finished run needs rarely, behind one button.
 *
 * Six buttons in two rows filled a phone's header, with Delete beside Copy
 * link. The PDF and the link stay out; the rest are shown when More is
 * pressed, Delete last. A repaint (a poll, a change of language) keeps an
 * opened More open; another run starts closed.
 *
 * On a phone they join the header's grid. Above that width they are a menu
 * under the button, over the page: in the header's row they made it a line
 * higher, and the title and the page moved. Its keys are the account menu's,
 * and Enter or Space also puts focus on its first item. Choosing an item, a
 * click elsewhere and Tab close the menu. They leave the phone's grid as it
 * is, since closing that moves the page. */
let moreOpenFor = null;
let moreMenu = null;    // the last one painted: { runId, button, list, items }

function setMore(open, { focusItem = null, returnFocus = false } = {}) {
  const { runId, button, list, items } = moreMenu;
  moreOpenFor = open ? runId : null;
  list.hidden = !open;
  button.setAttribute("aria-expanded", String(open));
  if (open && focusItem !== null) items.at(focusItem)?.focus();
  if (!open && returnFocus) button.focus();
}

function behindMore(actions, items) {
  if (items.length < 2) {            // one extra action needs no button of its own
    actions.append(...items);
    return;
  }
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn btn--secondary run-more";
  button.id = "run-more";
  button.textContent = t("more_actions");
  button.setAttribute("aria-haspopup", "menu");
  button.setAttribute("aria-controls", "run-more-list");
  const list = document.createElement("div");
  list.className = "run-more__list";
  list.id = "run-more-list";
  list.setAttribute("role", "menu");
  list.setAttribute("aria-labelledby", "run-more");
  for (const item of items) item.setAttribute("role", "menuitem");
  list.append(...items);
  moreMenu = { runId: activeRunId, button, list, items };
  setMore(moreOpenFor === activeRunId);
  // A press on Enter or Space comes as a click with no press count.
  button.addEventListener("click", (event) => setMore(list.hidden, { focusItem: event?.detail === 0 ? 0 : null }));
  const onKey = (event) => {
    if (event.key === "Tab" && PHONE.matches) return;
    menuKeydown(event, !list.hidden, items, setMore);
  };
  button.addEventListener("keydown", onKey);
  list.addEventListener("keydown", onKey);
  // Ahead of the item's own handler: Compare's dialog gives focus back to what had it.
  list.addEventListener("click", (event) => {
    if (!PHONE.matches && event.target.closest('[role="menuitem"]')) setMore(false, { returnFocus: true });
  }, { capture: true });
  actions.append(button, list);
}

document.addEventListener("click", (event) => {
  if (!moreMenu || moreMenu.list.hidden || PHONE.matches) return;
  if (![moreMenu.button, moreMenu.list].some((part) => part.contains?.(event.target))) setMore(false);
});

/* Whether a stopped run can be offered Resume: it saved its retrieval, and
 * the reader may change it. Resuming restarts paid work on the owner's
 * account or keys. */
function offersResume(state, checkpointing, canModify) {
  return Boolean(canModify && new Set(["failed", "cancelled", "timeout"]).has(state)
    && checkpointing?.committed_nodes?.includes("retrieval"));
}

/* The same rule for the sentence that says why the run stopped (run.js
 * failureText), so that it names no checkpoint where there is no button. */
function resumeOffer(progress) {
  const canModify = !viewerMode && mayModify(progress);
  return { canModify, resumable: offersResume(progress.state, progress.checkpointing, canModify) };
}

function paintActions(state, checkpointing = null, canModify = true, facts = null) {
  // Any saved-key lookup in flight belongs to the controls being replaced.
  // A late answer must not write into the next run, or back into this one
  // after the server stopped offering Resume.
  invalidateResumeNote();
  const actions = $("#run-actions");
  // A poll replaces this button even while Cancel is awaiting its reply.
  // Preserve the reader's place only if it is still on this run's Cancel;
  // neither another run nor a control they moved to may lose focus to it.
  const keepCancelFocus = liveCancel?.runId === activeRunId
    && document.activeElement === liveCancel.button;
  const keepDeleteFocus = liveDelete?.runId === activeRunId
    && document.activeElement === liveDelete.button;
  // The same for More and what is behind it, by its place there.
  const keepMoreFocus = moreMenu?.runId === activeRunId
    ? [moreMenu.button, ...moreMenu.items].indexOf(document.activeElement) : -1;
  // And for the other buttons in the row, which a later reading of the same
  // run may draw in another order or another weight.
  const actionKey = (button) => (button.dataset?.resumeRun ? "resume" : button.id);
  const focused = lastActionFacts?.runId === activeRunId
    ? Array.from(actions.children).find((button) => button === document.activeElement) : null;
  const keepActionFocus = focused ? actionKey(focused) : null;
  liveDelete = null;
  actions.innerHTML = "";
  // What the run's record says, for the choice of main action below. Without
  // it (a run first seen by its state alone) the page offers what it always did.
  lastActionFacts = { state, checkpointing, canModify, facts, runId: activeRunId, canResume: false };
  $("#run-advice").hidden = true;
  $("#run-resume-note").hidden = true;
  // Said under the header to a signed-in reader of someone else's run. An
  // anonymous reader has the viewer bar, which says the same and offers the
  // way in.
  $("#run-shared").hidden = canModify || viewerMode;
  paintPdfDownloadError(facts?.topic);
  paintDeletion(state, facts);

  if (viewerMode) {
    // Someone else's run: read it, keep it, pass it on. Nothing that changes
    // it or starts a paid step is offered; the server would refuse a reader
    // those anyway, and a button that only fails is worse than none.
    if (state === "completed") actions.append(...reportDownloads(facts?.topic, facts?.output_language));
    if (state === "running" || runView.isTerminalState(state)) actions.append(copyLinkButton());
    return;
  }

  liveCancel = null;
  // What was pressed belongs to that stretch of running, and ends with it.
  if (runView.isTerminalState(state)) cancelling.delete(activeRunId);

  if (state === "running" && !canModify) {
    // Someone else's assessment, still going: the link, and nothing that stops it.
    actions.append(copyLinkButton());
    return;
  }
  if (state === "running") {
    const runId = activeRunId;
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn btn--danger";
    liveCancel = { runId, button: cancel };
    paintCancel();
    cancel.addEventListener("click", async () => {
      if (cancelling.has(runId)) return;
      // Ask before taking the pending lock; declining leaves the control untouched.
      const question = t("confirm_cancel_run")
        + (facts?.daily_charge === "charged" ? ` ${t("confirm_cancel_charged")}` : "");
      if (!confirm(`${question}\n\n"${facts?.topic ?? ""}"`)) return;
      cancelling.add(runId);
      paintCancel();
      try {
        await api.cancelRun(runId);
        toast(t("msg_cancelled"));
        // The header reads "running" until the next poll, up to four seconds
        // away; ask now, so the stop is seen as soon as the server has made it.
        if (activeRunId === runId) follower?.poll?.();
      } catch (err) {
        cancelling.delete(runId);
        paintCancel();
        if (err.code !== "session_ended") toast(err.code === "network_unreachable" ? t("msg_run_cancel_unknown") : runMutationErrorMessage(err), "error");
        // A missing reply can mean the stop already happened. Refusals can
        // race completion too; neither should leave the old Running header.
        if (activeRunId === runId && (err.code === "network_unreachable" || err.status === 409 || err.status === 503)) follower?.poll?.();
      }
    });
    actions.append(cancel, copyLinkButton());
    if (keepCancelFocus) cancel.focus();
    return;
  }

  // No destructive controls before a readable state arrives or while it is
  // unknown. The server separately enforces intent when a stale click races
  // completion; disabling controls alone cannot solve that request race.
  if (!runView.isTerminalState(state)) return;

  // Not another "New analysis" — that button already lives in the rail, one
  // click away and always visible. A finished run needs a way out of the
  // browser instead: PDF and Word stay in sight, Markdown goes behind More.
  const rare = [];
  if (state === "completed") {
    const [markdown, pdf, word] = reportDownloads(facts?.topic, facts?.output_language);
    actions.append(pdf, word);
    rare.push(markdown);
  }

  const canResume = offersResume(state, checkpointing, canModify);
  lastActionFacts.canResume = canResume;
  // Which action is the main one depends on why the run stopped and on whose
  // keys paid (run.js failureGuide, and the table it reads). Resuming a run whose model cannot do
  // the step repeats the failure for another of the day's runs.
  const ranOn = runView.runModel(facts?.usage);
  const guide = facts ? runView.failureGuide({
    state, error_code: facts.error_code, funded_by: facts.funded_by, usage: facts.usage, model: ranOn,
    otherKind: Boolean(modelKind(ranOn)), resumable: canResume, canModify, auxiliary_usage: facts.auxiliary_usage,
  }) : null;
  const main = guide ? guide.primary : (canResume ? "resume" : null);
  // A run that was resumed later has its work, perhaps finished, in the run
  // that continued it: opening that one is the main thing to do, and another
  // paid resume is not. The server does not say how the later run ended, so
  // the rest stays on offer, as secondary.
  const later = canModify && state !== "completed" && typeof facts?.continued_by === "string"
    ? facts.continued_by : "";
  const weight = (name) => (!later && main === name ? "btn btn--primary" : "btn btn--secondary");
  if (later) {
    const open = document.createElement("button");
    open.type = "button";
    open.className = "btn btn--primary";
    open.id = "run-continued-open";
    open.textContent = runView.headerLabel("continued_open");
    open.addEventListener("click", () => openRun(later));
    actions.append(open);
  }
  if (guide?.advice) {
    $("#run-advice").textContent = guide.advice;
    $("#run-advice").hidden = false;
  }
  if (main === "keys") {
    const fix = document.createElement("button");
    fix.type = "button";
    fix.className = weight("keys");
    fix.id = "run-fix";
    fix.textContent = runView.headerLabel(guide.keys === "keys" ? "fix_keys" : "fix_model");
    const reason = facts?.error_code === "provider_output_limit"
      ? { kind: "provider_output_limit", model: ranOn }
      : null;
    fix.addEventListener("click", reason ? () => openKeyForm(reason) : openKeyForm);
    actions.append(fix);
  }
  if (canResume) {
    const sourceRunId = activeRunId;
    const resume = document.createElement("button");
    resume.type = "button";
    // The main thing to do with a run that stopped short, unless its cause
    // says otherwise or a later run has continued it; what it costs is said
    // in the note beside it.
    resume.className = weight("resume");
    resume.textContent = t("resume");
    resume.dataset.resumeRun = sourceRunId;
    resume.disabled = pendingResumes.has(sourceRunId) || paidReceipts.state().uncertain;
    resume.addEventListener("click", async () => {
      if (pendingResumes.has(sourceRunId)) return;
      // What this run had saved when the reader asked: the toast says what the
      // resume does again from it, as the note beside this button did.
      const saved = checkpointing?.committed_nodes;
      const models = resumeModels;
      const hadFocus = document.activeElement === resume;
      pendingResumes.add(sourceRunId);
      resume.disabled = true;
      let accepted = false;
      try {
        await performPaidRequest((key) => api.resumeRun(sourceRunId, key), async (res) => {
          requirePaidIdentity(res, "run_id");
          accepted = true;
          rememberAcceptedRun(res);
          if (pendingAccountSignOut) return;
          await openRun(res.run_id, { known: res });
          toast(runView.resumedToast(saved, facts?.resume_preview, models), "success");
        }, "resume", resume);
      } catch (err) {
        if (err.code !== "session_ended") toast(operationErrorMessage(err), "error");
      } finally {
        pendingResumes.delete(sourceRunId);
        if (!finishAccountSignOut()) {
          resume.disabled = paidReceipts.state().uncertain;
          // A re-render may have replaced the element while fetch was pending.
          // Unlock only this parent's current controls, never another operation.
          let currentResume = null;
          $$('[data-resume-run]').forEach((button) => {
            if (button.dataset.resumeRun === sourceRunId) {
              button.disabled = paidReceipts.state().uncertain;
              if (!currentResume) currentResume = button;
            }
          });
          if (!accepted && hadFocus) {
            const active = document.activeElement;
            if (!active || active === document.body || active === resume) {
              const target = currentResume || resume;
              if (!target.disabled) target.focus();
            }
          }
        }
      }
    });
    actions.append(resume);
    paintResumeNote();
  }

  // An ended assessment can be edited with its original decision question,
  // language and profile: until #1268 only a failed one could, and running a
  // finished one again silently made an orientation brief of it.
  // Shared readers keep their topic-only action. Starting is a separate click.
  const retryFailed = state === "failed" && canModify;
  const again = document.createElement("button");
  again.type = "button";
  again.className = weight("again");
  again.id = "run-again";
  // On someone else's run it is named for what it does: a new assessment of
  // the reader's own, on this topic.
  const shortfall = retryFailed && facts?.error_code === "insufficient_evidence";
  again.textContent = t(canModify ? (shortfall ? "run_again_edit_topic" : "run_again") : "run_again_own");
  again.title = t(canModify ? "run_again_own_title" : "run_again_title");
  // The composer, filled with this run's topic and, for a run of the owner's,
  // what its saved request had besides. Nothing is started from here.
  const refill = () => {
    const previous = $("#run-title").textContent.trim();
    showCompose();
    if (previous && previous !== "…") topic.value = previous;
    hidePlanForChangedTopic();
    if (canModify) {
      hidePlan();
      const saved = facts?.saved_decision_context;
      const status = saved?.status ?? "unavailable";
      // Its status line is inside: opened for what it holds, and for saying
      // that the context could not be restored.
      $("#decision-context").open = retryFailed || status !== "empty";
      setDecisionContext(status === "available" ? saved.context : null, status);
      const language = fillSavedOption($("#language"), facts?.saved_language);
      const profile = fillSavedOption($("#profile"), facts?.saved_weight_profile);
      rerunLeftOut = [
        ...(language ? [] : ["rerun_language_unset"]), ...(profile ? [] : ["rerun_profile_unset"]),
        ...(facts?.saved_with_paper ? ["rerun_paper_left"] : []),
        ...(facts?.started_with_search_plan ? ["rerun_plan_left"] : []),
      ];
    } else if ($("#decision-context-status").dataset.retryStatus) {
      // A topic-only action after one of one's own should not inherit that run's request.
      setDecisionContext(null);
      $("#language").value = "";
      $("#profile").value = "";
    }
    syncComposer();
    draftHadPaper = false;
    saveComposerDraft();
  };
  again.addEventListener("click", () => { refill(); topic.focus(); });
  if (shortfall) {
    // Too few academic sources is not a wrong topic. The run that prompted
    // this (2026-11-25) offered only "Edit topic and retry"; its topic, run
    // again unchanged, collected eight sources. The same topic is the main
    // button and the edit sits beside it, neither behind More. Retrying
    // asks for the free reading of the topic where the deployment offers
    // one, as pressing the run button would; the run itself starts only
    // from that reading's Start, or from the run button, as always.
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = later ? "btn btn--secondary" : "btn btn--primary";
    retry.id = "run-retry";
    retry.textContent = t("run_retry_same");
    retry.title = t("run_retry_same_title");
    retry.addEventListener("click", () => {
      refill();
      if (previewApplies()) $("#compose-form").requestSubmit();
      else runBtn.focus();
    });
    again.className = "btn btn--secondary";
    actions.append(retry, again);
  } else if (main === "again") actions.append(again);
  // Behind More, unless it is the main thing to do with this run.
  else rare.push(again);
  actions.append(copyLinkButton());
  if (canModify) {
    // Only the known terminal states reaching here offer permanent removal,
    // and only to whoever the server would accept it from. Last in the row,
    // behind More, and still behind its own confirmation.
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn btn--danger";
    const runId = activeRunId;
    liveDelete = { runId, button: del };
    paintDelete();
    del.addEventListener("click", () => handleDeleteRun(runId, $("#run-title").textContent));
    // Comparing reads two reports. A run that produced none has nothing to compare.
    const hasReport = facts ? (facts.artifacts ?? []).includes("report") : true;
    if (hasReport) rare.push(compareButton());
    rare.push(del);
  }
  behindMore(actions, rare);
  if (keepDeleteFocus && liveDelete) liveDelete.button.focus();
  else if (keepMoreFocus >= 0) [moreMenu.button, ...moreMenu.items][keepMoreFocus]?.focus();
  else if (keepActionFocus) {
    Array.from(actions.children).find((button) => actionKey(button) === keepActionFocus)?.focus();
  }
}

/* Beside "Resume from checkpoint": what it costs, where it starts, and on
 * which model (run.js resumeNote). The model is the one a resume would use
 * now, which is not always the one the run used: an account's saved model
 * may have been changed since, and that is the point of changing it. Asked
 * of the server for an account, read from the tab for keys kept there, and
 * taken from the deployment's health for a run the deployment pays for. A
 * model the page cannot learn is left out of the sentence. */
let lastActionFacts = null;
let deploymentModel = null;
let resumeQuotaKnown = false;
// From the same health reading: the operator's published contact (paintRunHelp)
// and how long the newest completed runs here took (paintRunTimes).
let deploymentContact = null;
let runMinutes = null;
let healthFactsKnown = false;

function noteHealthFacts(reading) {
  const { llm_model, contact, run_minutes } = reading ?? {};
  // The model a run the deployment pays for would use now (paintResumeNote).
  const previousDeploymentModel = deploymentModel;
  deploymentModel = typeof llm_model === "string" && llm_model ? llm_model : null;
  deploymentContact = typeof contact === "string" && contact.trim() ? contact.trim() : null;
  const { low, high, runs } = run_minutes ?? {};
  runMinutes = [low, high, runs].every((n) => Number.isInteger(n) && n >= 1) && low <= high ? { low, high, runs } : null;
  healthFactsKnown = true;
  paintRunTimes();
  if (runHelpFacts && !$("#run-help").hidden) paintRunHelp(runHelpFacts);
  if (deploymentModel !== previousDeploymentModel) {
    repaintResumeNoteIfCurrentRun("deployment");
  }
}

/* "Here, the last 10 completed assessments took 5 to 25 minutes each."
 *
 * Three places said "a run takes 6 to 15 minutes": the landing, the sign-in
 * card and the key form. It was written once from a handful of runs on one
 * model; the deployment's model has changed several times since, and a run
 * on 2026-11-18 took 24 min 40 s. The sentence is now this deployment's own
 * newest completed runs, with how many they are, and is left out where
 * there are too few to say anything: no figure beats one from elsewhere. */
function paintRunTimes() {
  const text = !runMinutes ? ""
    : t(runMinutes.low === runMinutes.high ? "run_time_one" : "run_time")
      .replace("{runs}", String(runMinutes.runs)).replace("{low}", String(runMinutes.low))
      .replace("{high}", String(runMinutes.high));
  for (const node of $$("[data-run-time]")) {
    node.textContent = text;
    node.hidden = !text;
  }
}

/* For a card shown before any health reading: one read, made once. */
let healthFactsAsked = false;
function learnHealthFacts() {
  if (healthFactsKnown || healthFactsAsked) return;
  healthFactsAsked = true;
  api.health().then(noteHealthFacts).catch(() => { healthFactsAsked = false; });
}
let resumeNoteAsked = 0;
function invalidateResumeNote() {
  resumeNoteAsked += 1;
}

function currentResumeFacts() {
  if (!activeRunId || lastActionFacts?.runId !== activeRunId || lastActionFacts?.canResume !== true) return null;
  return lastActionFacts;
}

function repaintResumeNoteIfCurrentRun(fundedBy = null) {
  const current = currentResumeFacts();
  if (!current || (fundedBy && current.facts?.funded_by !== fundedBy)) return;
  paintResumeNote();
}

// The two models the note on screen was written from, for the toast.
let resumeModels = { model: null, ranOn: null };
let savedResumeModel = { runId: null, pending: null, known: false, model: null };
async function paintResumeNote() {
  const asked = ++resumeNoteAsked;
  const current = currentResumeFacts();
  if (!current) return;
  const { checkpointing, facts, runId } = current;
  const note = $("#run-resume-note");
  const say = (model) => {
    resumeModels = { model, ranOn: runView.runModel(facts?.usage) };
    const text = runView.resumeNote({
      committed: checkpointing?.committed_nodes, preview: facts?.resume_preview ?? null,
      quota: quotaEnabled && lastQuota !== null,
      ...resumeModels, error_code: facts?.error_code ?? null,
      funded_by: facts?.funded_by ?? null,
    });
    if (note.textContent !== text) note.textContent = text;
    if (note.hidden !== !text) note.hidden = !text;
  };
  let model = null;
  let tab = null;
  try { tab = api.getByok(); } catch { tab = null; }
  if (facts?.funded_by === "deployment") model = deploymentModel;
  else if (tab?.model) model = tab.model;
  else if (facts?.funded_by === "own_keys" && accountMode && accountKeysSaved) {
    if (savedResumeModel.runId !== runId) {
      savedResumeModel = { runId, pending: null, known: false, model: null };
    }
    if (savedResumeModel.known) {
      say(savedResumeModel.model);
      return;
    }
    say(null);
    const lookup = savedResumeModel;
    if (!lookup.pending) {
      lookup.pending = (async () => {
        try { return await api.savedKeys(); }
        catch { return null; }
      })();
    }
    const saved = await lookup.pending;
    if (savedResumeModel !== lookup) return;
    lookup.pending = null;
    lookup.known = saved !== null;
    lookup.model = saved?.saved === true ? (saved.llm_model ?? null) : null;
    if (asked !== resumeNoteAsked || !currentResumeFacts() || currentResumeFacts().runId !== runId) return;
    say(lookup.model);
    return;
  }
  say(model);
}

// The notice's way out: an assessment of the reader's own.
$("#run-shared-new").onclick = () => showCompose();

/* ── Finish notice ─────────────────────────────────────────────────────
 * A run takes ten to twenty minutes and people switch tabs. When a run this
 * page watched finishes in a background tab, the tab title says so, and a
 * browser notification appears if the user opted in from the run header.
 * Permission is asked only from that button, never unprompted. */

// The tab's name, from the strings: the served <title> is English whatever
// the reader chose, and stayed so until 2026-11-15.
const baseTitle = () => i18n.pageTitle();
/* The tab's name for the view on screen (#688): until 2026-12-04 every run
 * tab read only the product name, so three runs in three tabs, the history
 * and bookmarks could not be told apart. A run is named after its topic, the
 * Compare page after its title, anything else (New analysis, a run that can no
 * longer be opened, a run whose topic is still being read) after the product.
 * The heading is the source because every way of opening a run paints it;
 * "…" and the markup's "—" are placeholders, not topics, so while a run is
 * being read (also when a language switch reads it again) the tab keeps the
 * product name. The served <title> stays general (api/crawlers.py). */
function currentTitle() {
  if (!$("#pane-run").hidden && $("#run-gone").hidden) {
    const topic = String($("#run-title").textContent ?? "").trim();
    if (topic && topic !== "…" && topic !== "—") return i18n.pageTitle(topic);
  }
  if (!$("#pane-compare").hidden) return i18n.pageTitle(t("compare_title"));
  return baseTitle();
}
const notificationsAvailable = () => typeof Notification !== "undefined";
let notifyState = "";

function paintNotifyButton(state) {
  notifyState = state;
  const button = $("#run-notify");
  button.hidden = !(state === "running" && notificationsAvailable() && Notification.permission === "default");
  button.textContent = `· ${runView.headerLabel("notify")}`;
  button.title = runView.headerLabel("notify_title");
}

$("#run-notify").addEventListener("click", async () => {
  if (!notificationsAvailable()) return;
  try { await Notification.requestPermission(); }
  catch { /* A refused or unsupported prompt leaves the title notice. */ }
  paintNotifyButton(notifyState);
});

function announceFinish(progress) {
  if (!document.hidden) return;
  const label = runView.headerLabel(progress.state === "completed" ? "finished_ok" : "finished_bad");
  document.title = `${progress.state === "completed" ? "✓" : "✗"} ${label} · ${baseTitle()}`;
  if (notificationsAvailable() && Notification.permission === "granted") {
    try {
      const notice = new Notification(label, { body: progress.topic || "", tag: progress.run_id });
      notice.onclick = () => { window.focus(); notice.close(); };
    } catch {
      // Some mobile browsers allow notifications only from a service worker.
    }
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) document.title = currentTitle();
});

/* A link to a run that is not there: its owner deleted it, the deployment's
 * retention removed it, or the link was cut short when it was copied. Every
 * shared link comes to this once its run reaches the retention age. Until
 * 2026-11-21 the page kept the run's header, reading "…", UNKNOWN and "— ·
 * Usage & cost", over one line, "The server could not find this run.
 * Automatic polling has stopped.", and nothing else. It says now that the
 * assessment cannot be opened and why that may be, and offers the samples
 * and an assessment of one's own: plain links, the same for a reader and a
 * signed-in user. */
function showGone() {
  invalidateResumeNote();
  if (lastActionFacts?.runId === activeRunId) lastActionFacts.canResume = false;
  stopClock();
  failedPdfRun = null;
  paintPdfDownloadError();
  paintDeletion();
  // Nothing left to follow, and the retention period it quotes is already read.
  activeRunSettled = true;
  $("#run-head").hidden = true;
  // Emptied as well as hidden: a loading view left in it would go on saying,
  // to whatever reads the page's status regions, that the run is being read.
  $("#run-body").innerHTML = "";
  $("#run-body").hidden = true;
  $("#run-gone").hidden = false;
  document.title = currentTitle();
  paintViewerNote(true);
  paintGone();
}

/* The reason about age, in the deployment's own terms: its retention period
 * from /health (refreshCapacity, which paints this again when it reads one).
 * A deployment that keeps runs until they are deleted has no such reason to
 * give; before any reading it is said without a number. */
function paintGone() {
  const line = $("#run-gone-retention");
  const reading = capacityReading && capacityReading !== "offline" ? capacityReading : null;
  const days = reading?.retention_days;
  const kept = Number.isSafeInteger(days) && days > 0;
  line.hidden = Boolean(reading) && !kept;
  line.textContent = kept
    ? (days === 1 ? t("gone_retention_days_one") : t("gone_retention_days").replace("{days}", String(days)))
    : t("gone_retention");
}

/* The draft a running run offers once its review has begun
 * (runView.liveDraftWording): a fold under the stage list, closed until it is
 * asked for. On 2026-11-27 a run spent nine minutes in its review with its
 * writer's report saved, and its page showed that text only once the run had
 * failed.
 *
 * The text is read when the fold is opened, not on every poll, and the
 * notice above it says what it is before a line of it can be read as the
 * assessment. Each poll replaces only the stage list (renderStages) so the
 * fold stays in the page untouched, keeping keyboard focus and any selected
 * text in the draft. When what it is called changes (the reviewer's text
 * replacing the writer's, or scoring starting on a text the review did not
 * revise), the fold is built again under its new name, read again if it was
 * open, and focused on its summary if focus was inside it. It goes when the
 * run ends: a stopped run's draft is its own tab (result.js), and a finished
 * run has its report. */
let liveDraft = null;

function paintLiveDraft(body, runId, progress) {
  const wording = runView.liveDraftWording(progress);
  if (!wording) {
    dropLiveDraft();
    return;
  }
  if (liveDraft?.runId !== runId || liveDraft.label !== wording.label) {
    const wasOpen = liveDraft?.runId === runId && liveDraft.fold.open;
    const hadFocus = liveDraft?.runId === runId && liveDraft.fold.contains(document.activeElement);
    dropLiveDraft();
    liveDraft = {
      runId,
      label: wording.label,
      fold: liveDraftFold(runId, wording, progress.output_language),
    };
    // Opening it fires its toggle, which reads the new text.
    if (wasOpen) liveDraft.fold.open = true;
    body.append(liveDraft.fold);
    if (hadFocus) liveDraft.fold.querySelector("summary")?.focus();
  } else if (liveDraft.fold.parentElement !== body) {
    body.append(liveDraft.fold);
  }
}

function dropLiveDraft() {
  liveDraft?.fold.remove();
  liveDraft = null;
}

function liveDraftFold(runId, wording, outputLanguage = null) {
  const fold = document.createElement("details");
  fold.className = "live-draft";
  const summary = document.createElement("summary");
  summary.className = "live-draft__summary";
  summary.textContent = t(wording.label);
  const panel = document.createElement("div");
  panel.className = "live-draft__body";
  fold.append(summary, panel);
  const line = (className, key) => {
    const p = document.createElement("p");
    p.className = className;
    p.textContent = t(key);
    return p;
  };
  let reading = null;
  fold.addEventListener("toggle", () => {
    if (!fold.open || reading) return;
    panel.replaceChildren(line("live-draft__status", "live_draft_loading"));
    reading = api.getArtifact(runId, "draft").then((md) => {
      const article = document.createElement("article");
      article.className = "prose prose--draft";
      article.innerHTML = result.renderMarkdown(md);
      result.markArticleLanguage(article, outputLanguage);
      panel.replaceChildren(line("draft-note", wording.note), article);
    }, () => {
      // Closing and opening the fold again reads it again.
      reading = null;
      panel.replaceChildren(line("live-draft__status", "live_draft_failed"));
    });
  });
  return fold;
}

/* What a run's place shows until its first read answers: that it is being
 * read. Until 2026-11-28 it showed the run's header with "…" for a title, an
 * "Unknown" state and an empty page under it (tests/test_boot_loading.py). */
function runLoadingView() {
  const view = document.createElement("div");
  view.className = "loading-view";
  view.setAttribute("role", "status");
  view.setAttribute("aria-busy", "true");
  const said = document.createElement("span");
  said.className = "visually-hidden";
  said.textContent = t("run_loading");
  view.append(said);
  for (const variant of ["title", "meta", "", "", "short"]) {
    const line = document.createElement("span");
    line.className = variant ? `loading-view__line loading-view__line--${variant}` : "loading-view__line";
    view.append(line);
  }
  return view;
}

/* A first read that did not answer: said in the run's place, in the page's
 * words, while the poll goes on asking (run.js follow retries every failure
 * but a 404). Not the gone page: a run that could not be read is not one
 * that is not there. */
function runUnreadNote() {
  const note = document.createElement("p");
  note.className = "empty-note run-loading-failed";
  note.setAttribute("role", "status");
  note.textContent = t("run_loading_failed");
  return note;
}

/* ── Reading position ──────────────────────────────────────────────────
 * Back and Forward return a run's page to where its reader was (#698). The
 * browser's own attempt comes before the run has been read, and left the pane
 * at the top, so it is switched off for a run's entries (restoreScrollFor)
 * and each history entry carries its position instead: written before a click
 * is handled, since a click is how the page adds an entry (a run in the rail,
 * New analysis, a comparison), when the page is hidden, and at most every
 * 200 ms while the pane scrolls, because an entry left by Back can no longer
 * be written to.
 *
 * A run is drawn in pieces as its reads answer, the conclusion and the brief
 * above the tabs among them, so the position is put back after each piece.
 * That ends when the pane is found anywhere else, which is the reader moving
 * it, when the reader clicks or presses a key in the pane, since the page may
 * then change the pane and scroll it in one go (Show in Sources, a Sources
 * page), or when a run is opened again; until then the entry keeps the
 * position it has. */
// workbench.css: on a phone or a low window the whole pane scrolls, otherwise only its body.
const PHONE = window.matchMedia("(max-width: 640px)");
const WHOLE_RUN_SCROLL = window.matchMedia("(max-width: 640px), (max-height: 500px)");
const runScroller = () => $(WHOLE_RUN_SCROLL.matches ? "#pane-run" : "#run-body");
let scrollNote = 0;
let lastRunScroll = 0;
// While a position is being put back: what watches the run being drawn, and
// where the pane was last put.
let returning = null;

function rememberScroll() {
  clearTimeout(scrollNote);
  scrollNote = 0;
  // While a passage is being put back the entry has the position it had in the
  // other language: from where the passage stands again, the new one counts.
  if (!activeRunId || (returning && !(returning.place && returning.there))) return;
  try { history.replaceState({ ...history.state, scroll: runScroller().scrollTop }, ""); }
  catch { /* the entry keeps the position it last had */ }
}

/** The open tab belongs to the entry too, so Back, Forward and a reload open
 * the run on it (#766). The position is measured in that tab, so the two are
 * put back together, the tab first. */
function rememberTab(tab) {
  if (!activeRunId) return;
  try { history.replaceState({ ...history.state, tab }, ""); }
  catch { /* the entry keeps the tab it last had */ }
}

function stopReturning() {
  returning?.watch.disconnect();
  returning?.head.disconnect();
  returning = null;
}

/** Put the pane back at `top` as the run is drawn, or, once it is there, with
 * the passage `place` where it stood. A new entry has no position and starts
 * at the top. */
function returnTo(top, place = null) {
  stopReturning();
  if (!(top > 0)) return;
  const put = () => {
    const pane = runScroller();
    const passage = place && findPassage(pane, place);
    const off = () => passage.getBoundingClientRect().top - pane.getBoundingClientRect().top - place.offset;
    pane.scrollTop = passage ? pane.scrollTop + off() : top;
    // As far as the pane goes yet: a run half drawn is shorter than `top`.
    returning.at = pane.scrollTop;
    returning.there = passage ? Math.abs(off()) <= 1 : !place && Math.abs(pane.scrollTop - top) <= 1;
    lastRunScroll = pane.scrollTop;
    if (passage) scrollNote ||= setTimeout(rememberScroll, 200);
  };
  // On a phone the run's header scrolls with the pane, and its lines wrap anew
  // while it is filled. The browser moves the pane by that much, which would
  // pass for the reader's own scroll, so it is put back in the same frame. Not
  // when the window changes its width: the numbers are another layout's then.
  const width = $("#pane-run").offsetWidth;
  const head = new ResizeObserver(() => { if ($("#pane-run").offsetWidth === width) put(); });
  returning = { watch: new MutationObserver(put), head, at: runScroller().scrollTop, top, place, there: false };
  // The whole pane: on a phone the run's header scrolls with it.
  returning.watch.observe($("#pane-run"), { childList: true, subtree: true });
  head.observe($("#run-head"));
}

/** Where the reader of the open run is, for openRun() to bring back when the
 * same run is drawn again in another language. Taken before any words change. */
function readingPlace() {
  // Still on the way to a place: that one, not where the half-drawn run stands.
  if (returning && !returning.there) return { scroll: returning.top, place: returning.place };
  const pane = runScroller();
  const { top, bottom } = pane.getBoundingClientRect();
  return { scroll: pane.scrollTop, place: passageAt(pane, top, bottom) };
}

for (const pane of ["#pane-run", "#run-body"]) {
  $(pane).addEventListener("scroll", (event) => {
    if (event.currentTarget !== runScroller()) return;
    if (returning && runScroller().scrollTop !== returning.at) stopReturning();
    lastRunScroll = runScroller().scrollTop;
    scrollNote ||= setTimeout(rememberScroll, 200);
  }, { passive: true });
}

WHOLE_RUN_SCROLL.addEventListener?.("change", () => {
  const pane = $("#pane-run");
  const body = $("#run-body");
  if (!activeRunId || pane.hidden) return;
  const prev = lastRunScroll;
  const target = runScroller();
  if (!(prev > 0)) {
    target.scrollTop = 0;
    lastRunScroll = 0;
    rememberScroll();
    return;
  }
  const offset = Math.max(0, body.getBoundingClientRect().top - pane.getBoundingClientRect().top + pane.scrollTop);
  const next = WHOLE_RUN_SCROLL.matches ? prev + offset : Math.max(0, prev - offset);
  target.scrollTop = next;
  lastRunScroll = target.scrollTop;
  if (returning) {
    returning.at = target.scrollTop;
  } else {
    rememberScroll();
  }
});
// In capture, before the page acts on it: what the action changes in the pane
// must not be put back.
for (const type of ["click", "keydown"]) {
  $("#pane-run").addEventListener(type, stopReturning, { capture: true });
}
window.addEventListener("click", rememberScroll, { capture: true });
window.addEventListener("pagehide", rememberScroll);

// The furthest stage the page has seen of the run it is showing, kept across
// openRun() for the same run drawn again in another language.
let stageSeen = { runId: null, order: -1 };

async function openRun(runId, { known, push = true, scroll, place, tab, focusTitle = false } = {}) {
  stopFollowing();
  // Another run, or this one drawn again in another language.
  dropLiveDraft();
  // Not known to be settled until its reads say so (onUpdate, onDone, showGone).
  activeRunSettled = false;
  if (activeRunId !== runId) {
    failedPdfRun = null;
    paintPdfDownloadError();
  }
  showRun(runId);
  $("#run-connection").textContent = "";
  // Another run, or this one in another language: what was said is not said again.
  $("#run-stage-now").textContent = "";
  $("#run-gone").hidden = true;
  // A run the page has just submitted has a header to draw at once. One
  // opened by its address or its row is read first: its header waits for
  // that answer, and its place says it is being read.
  $("#run-head").hidden = !known;

  const body = $("#run-body");
  body.innerHTML = "";
  body.hidden = false;
  lastRunScroll = 0;
  if (!known) body.append(runLoadingView());
  returnTo(scroll, place);
  // The tab this entry was left on, when Back, Forward, a reload or a change
  // of language brings it back (#766, #589). The run's first draw selects
  // it, and then the position it was measured at applies to it. A run that
  // no longer has that tab opens as it opens now, at the top.
  let pendingTab = tab;
  let restoredTab = false;
  const onTab = (view) => {
    rememberTab(view);
    if (restoredTab) return;
    restoredTab = true;
    if (pendingTab && view !== pendingTab) {
      // The run no longer has the tab it was left on: open it as it opens
      // now, at the top.
      stopReturning();
      runScroller().scrollTop = 0;
    } else if (scroll > 0) {
      // The tab is on screen: the position measured in it goes back now, in
      // that order.
      returnTo(scroll, place);
    }
    pendingTab = null;
  };
  // For a caller whose own control went with the page it was on. The title is
  // hidden until the run's first answer, and a hidden heading takes no focus,
  // so this waits for the header, and leaves a reader who has moved on alone.
  const giveTitleFocus = () => {
    if (!focusTitle) return;
    focusTitle = false;
    const at = document.activeElement;
    if (!at || at === document.body || at.closest("[hidden]")) $("#run-title").focus();
  };
  runTitleToggle.reset();
  paintHeader({ topic: known?.topic ?? "…", state: known?.state ?? "unknown" });
  paintActions(known?.state ?? "unknown", known?.checkpointing, mayModify(known), known ?? null);
  // A route selected by Back, Forward or a direct link already has its URL.
  // Only a deliberate move to a different run adds a history entry.
  if (push && location.pathname !== `/run/${runId}`) {
    try { history.pushState({}, "", `/run/${runId}`); restoreScrollFor("run"); }
    catch {
      // Optional URL persistence cannot strand an accepted run before follow.
      toast(t("msg_history_unavailable"), "error");
    }
  }

  // A run first seen already finished is history, not news: announce only an
  // end this page watched happen.
  let watchedActive = false;
  let lastProgress = null;
  // The furthest stage (in pipeline order) any read of this run has shown, for
  // the announcement of a move. -1 until a read has shown one, so the first read
  // of a run says nothing. The same run drawn again in another language starts
  // from the stage the page had seen (stageSeen); another run starts from none.
  let furthest = stageSeen.runId === runId ? stageSeen.order : -1;
  follower = runView.follow(runId, {
    onConnection({ state, lastSuccessAt }) {
      // Connectivity is a fact about our read, not a new worker state. Stop
      // extrapolating elapsed time until a fresh progress response anchors it.
      // A run that is not there is said by the page in its place (showGone), not here.
      $("#run-connection").textContent = state === "stale"
        ? t(lastSuccessAt === null ? "run_connection_unconfirmed" : "run_connection_stale") : "";
      // Nothing read yet: the loading view would otherwise stay up for as
      // long as the reads keep failing.
      if (state === "stale" && lastSuccessAt === null && !known) {
        body.innerHTML = "";
        body.append(runUnreadNote());
      }
      if (state !== "connected") {
        stopClock();
        const last = state === "stale" && lastProgress?.state === "running" && !viewerMode && mayModify(lastProgress)
          ? lastProgress : null;
        timingLine("#run-current-step", last ? runView.currentStep(last.stage, { lastConfirmed: true }) : "");
        timingLine("#run-deadline", last ? runView.deadlineView(last, null).line : "");
        timingLine("#run-deadline-note", "");
        timingLine("#run-eta", "");
        $("#run-eta").title = "";
      }
    },
    onUpdate(progress) {
      if (progress.state === "running") watchedActive = true;
      // Someone else's run, going or not: nothing its reader can do here
      // changes with the deployment's health reading (scheduleCapacity).
      if (!mayModify(progress)) activeRunSettled = true;
      lastProgress = progress;
      $("#run-head").hidden = false;
      paintHeader(progress);
      giveTitleFocus();
      // The stage the stage list below marks as current, said to whoever reads
      // it, a shared run's reader included. Only a stage past the furthest seen
      // is said, so a stale read neither says an earlier stage nor lets the
      // later one be said again. The clock beside the step changes every second
      // and is not said. Completion and failure have their toasts; a
      // cancellation keeps its reason in the header.
      const order = progress.state === "running" ? runView.stageOrder(progress.stage) : -1;
      if (order > furthest) {
        if (furthest >= 0) $("#run-stage-now").textContent = runView.stageAnnouncement(progress.stage);
        furthest = order;
        stageSeen = { runId, order };
      }
      paintActions(progress.state, progress.checkpointing, mayModify(progress), progress);
      // The pane is the scroll container, and a reader may be partway down
      // the draft when the stage list is redrawn under it.
      const scrolled = body.scrollTop;
      runView.renderStages(body, runView.stageStates(
        progress.stage, progress.state, progress.stage_timings, progress.recovery, progress.resume_expected));
      paintLiveDraft(body, runId, progress);
      body.scrollTop = scrolled;
    },
    onDone(progress) {
      dropLiveDraft();
      // The run is over: no "Now" line left beside its result, and nothing new said.
      // A resumed run starts from no stage seen.
      $("#run-stage-now").textContent = "";
      stageSeen = { runId: null, order: -1 };
      $("#run-head").hidden = false;
      paintHeader(progress);
      paintActions(progress.state, progress.checkpointing, mayModify(progress), progress);
      runView.renderStages(body, runView.stageStates(
        progress.stage, progress.state, progress.stage_timings, progress.recovery, progress.resume_expected));
      refreshSidebar();

      if (progress.state === "completed") {
        if (watchedActive) toast(t("msg_complete"), "success");
      } else if (watchedActive && progress.state !== "cancelled" && progress.error) {
        // Cancel already acknowledged the request; the header keeps its
        // cancellation reason for everyone, including a later reader.
        // Why a failed or timed-out run stopped is in the header too, so a
        // page opened on one later does not say it a second time here.
        toast(runView.failureText({ ...progress, ...resumeOffer(progress) }), "error");
      }
      if (watchedActive) announceFinish(progress);
      // Ended: the page keeps the reading it has from here on. One that saw
      // the run go asks once more, as its slot has just been given back, so
      // the capacity line does not go on counting it.
      activeRunSettled = true;
      if (watchedActive) refreshCapacity();

      // A failed run keeps its stage list and may now expose a retrieval
      // diagnostic artifact. Where it stopped and what the search rejected
      // are both useful even though no report was produced.
      // The whole progress payload, not just the artifact list. The automated
      // checks it carries — consistency, claim grounding, failed domains, a
      // truncated audit trail — all qualify the score, and passing only the
      // artifact names is how they stayed invisible while being computed,
      // stored and returned on every run.
      if (progress.artifacts.length) {
        result.render(body, runId, progress, { tab: pendingTab, onTab, ownRun: mayModify(progress),
          exportSources: (sources) => sourceExport(
            sources, runView.markdownDownloadName(progress.topic, runId).replace(/\.md$/, ""), t("sources_export")) });
        if (progress.state === "completed" && progress.artifacts.includes("report") && viewerMode && !viewerSessionEnded
            && !mayModify(progress)) body.append(viewerNextStep());
      }
    },
    onError(err) {
      if (err.status === 404) showGone();
      else toast(errorText(err), "error");
    },
  }, { first: takeBootRun(runId) });
}

/* ── Sidebar ───────────────────────────────────────────────────────── */

// Run ids built with create_run_id() start with a UTC timestamp — parsed
// back out client-side so the BYOK sidebar can group "Today"/"Yesterday"
// the same way sidebar.js already does for the server-backed list, with no
// server round trip needed just to learn when a run the visitor just
// submitted was started.
function _startedAtFromRunId(runId) {
  const m = runId.match(/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z-/);
  return m ? `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}Z` : "";
}

async function handleDeleteRun(runId, topic) {
  if (deleting.has(runId)) return;
  // Which row of the list had focus, read before the confirmation: the list
  // is drawn again below, and focus goes back to the row now in that place
  // (sidebar.focusNear). -1 for a delete from the run's own More menu.
  const list = $("#runlist");
  const row = sidebar.rowIndex(list, document.activeElement);
  if (!confirm(`${t("confirm_delete_run")}\n\n"${topic}"`)) return;
  deleting.add(runId);
  paintDelete();
  toast(t("deleting_run"));
  let failure = null;
  try {
    await api.deleteRun(runId);
  } catch (err) {
    failure = err;
  } finally {
    deleting.delete(runId);
    paintDelete();
  }
  if (failure) {
    if (failure.code === "session_ended") return;
    const unknown = failure.code === "network_unreachable";
    toast(unknown ? t("msg_run_delete_unknown") : runMutationErrorMessage(failure), "error");
    // Do not remove a local BYOK entry or navigate as if deletion succeeded.
    // Read again so the list can show what the server actually knows.
    if (unknown) await refreshSidebar();
    return;
  }
  // BYOK history is a client-only list (see api.getByokRuns) — the server
  // has no owner tag to have deleted anything from in the first place, so
  // this is the only place that ever learns the run is gone.
  if (byokMode && !accountMode) api.removeByokRun(runId);
  toast(t("msg_deleted"));
  // The follower already stopped polling once this run reached a terminal
  // state (see run.js follow()), so nothing else will notice it vanished —
  // navigate away explicitly rather than leaving a dead run open.
  if (runId === activeRunId) {
    showCompose();
    return;
  }
  await refreshSidebar();
  if (row >= 0) sidebar.focusNear(list, row, $("#new-run-btn"));
}

/* ── The account's own run in progress ─────────────────────────────────
 * An account runs one assessment at a time. Whether one is going comes with
 * the run list (GET /api/runs `active_runs`, `at_capacity`), which the page
 * reads whenever it changes pane, starts a run or sees one end. While one is
 * going and its own page is not the one open, the list is asked again every
 * fifteen seconds, so the line clears and the button comes back by itself;
 * on that run's page the progress poll already sees it end and asks then. */
let accountActivity = { activeRuns: [], atCapacity: false };
let activityTimer = null;
const ACTIVITY_INTERVAL = 15_000;

const activeRunView = () => runView.activeRunNotice({ ...accountActivity, openRunId: activeRunId });

function paintActiveRun() {
  const view = activeRunView();
  const line = $("#active-run");
  line.hidden = !view.banner || viewerMode;
  $("#active-run-text").textContent = view.banner?.text ?? "";
  const open = $("#active-run-view");
  open.textContent = view.banner?.view ?? "";
  open.onclick = view.banner ? () => openRun(view.banner.runId) : null;
  const note = $("#busy-note");
  note.textContent = view.reason;
  note.hidden = !view.reason;
}

function noteAccountActivity(activity) {
  accountActivity = {
    activeRuns: Array.isArray(activity?.activeRuns) ? activity.activeRuns : [],
    atCapacity: activity?.atCapacity === true,
  };
  paintActiveRun();
  syncComposer();
  if (activityTimer) clearTimeout(activityTimer);
  activityTimer = null;
  const going = accountActivity.activeRuns.length > 0 || accountActivity.atCapacity;
  const followed = accountActivity.activeRuns.some((entry) => entry?.run_id === activeRunId);
  if (going && !followed && !document.hidden) activityTimer = setTimeout(refreshSidebar, ACTIVITY_INTERVAL);
}

/* The tab's BYOK run entries with each run's current state, read one by one
 * (api.getByokRuns has no server list): the sidebar and the Compare picker. */
function readTabRuns(entries) {
  return Promise.all(entries.map(async ({ run_id, topic }) => {
    try {
      const status = await api.getRun(run_id);
      return {
        run_id, topic: status.topic || topic, state: status.state,
        started_at: _startedAtFromRunId(run_id),
        deletes_after: status.deletes_after,
        // The run this one continues, so the list shows the two as one (sidebar.js grouped).
        resumed_from: status.lineage?.earlier?.[0]?.run_id ?? null,
      };
    } catch {
      // The run itself is still a capability URL even if this poll
      // failed transiently — keep it in the list rather than dropping it.
      // A transport/HTTP failure says nothing about the worker. Marking it
      // failed would expose Delete, which older servers interpreted as
      // cancellation if the run was actually still active.
      return {
        run_id, topic, state: "unknown", unread: true,
        started_at: _startedAtFromRunId(run_id),
      };
    }
  }));
}

async function refreshSidebar() {
  if (pendingAccountSignOut) return;
  // A reader has no identity whose history this would be; the list stays
  // behind the gate and asking would only earn a refusal.
  if (viewerMode) return;
  const revision = ++sidebarRevision;
  const isCurrent = () => revision === sidebarRevision;
  // GET /api/runs (the list) always stays behind the access code, scoped
  // server-side to that code's own runs (api/access.py owner_id). A BYOK
  // visitor has no code at all, so this builds the same view from the
  // session-only list of run ids api.addByokRun() has been recording —
  // gone once the tab closes, complete for as long as it's open.
  if (byokMode && !accountMode) {
    const list = $("#runlist");
    $("#run-search").hidden = true;
    const entries = api.getByokRuns();
    if (!entries.length) {
      list.innerHTML = "";
      // Read, and empty: the markup's loading rows are gone (sidebar.js render).
      list.dataset.state = "shown";
      const note = document.createElement("div");
      note.className = "runlist__empty";
      note.textContent = t("byok_no_history");
      list.append(note);
      return null;
    }
    const runs = await readTabRuns(entries);
    if (!isCurrent()) return null;
    sidebar.render(list, runs, {
      activeId: activeRunId,
      onSelect: (id) => openRun(id),
      onDelete: handleDeleteRun,
      deleting,
    });
    return runs;
  }
  return sidebar.refresh($("#runlist"), {
    isCurrent,
    activeId: activeRunId,
    onSelect: (runId) => openRun(runId),
    onDelete: handleDeleteRun,
    deleting,
    onChange: refreshSidebar,
    onActivity: noteAccountActivity,
  });
}

/* Filtering waits for a pause in typing: a search may load the rest of the
 * history, and doing that on every keystroke would ask for it several times. */
let searchTimer = null;
$("#run-search").addEventListener("input", (event) => {
  clearTimeout(searchTimer);
  const text = event.target.value;
  searchTimer = setTimeout(() => {
    sidebar.setQuery?.(text);
    refreshSidebar();
  }, 200);
});
$("#run-search").addEventListener("keydown", (event) => {
  if (event.key === "Escape" && event.target.value) {
    event.stopPropagation();
  }
});

/* ── Composer ──────────────────────────────────────────────────────── */

/* True only while an extraction is in flight. Submission is blocked for that
 * window: attachedPaper is null, or still the previous paper for a replacement,
 * until the response arrives, so a run started mid-extraction would quietly go
 * out without the paper the user just chose.
 *
 * Declared here rather than beside the upload handler because syncComposer
 * reads it and runs first — a `let` further down is a temporal dead zone, and
 * the boot-time call threw before anything rendered. */
let extracting = false;
// Identity flags, declared up here for the same reason: refreshSidebar and
// rememberAcceptedRun read them, and both can run before the gate section
// below has been evaluated.
let byokMode = false;
// A signed-in account (api/accounts.py). Its runs are paid for with the keys
// in the BYOK slot, so byokMode is true as well once keys are added; what
// differs is that the server tags and lists its runs, and that it never
// draws on the deployment's key (no plan preview, no operator quota).
let accountMode = false;
// Whether the signed-in account has keys saved with it on the server, as its
// sign-in answer said and as the key form has changed it since.
let accountKeysSaved = false;
let accountEmail = null;
let accountPendingEmail = null;
// False only for an account that has not yet opened its verification link.
// Such an account can sign in, save keys and preview; a run is refused, here
// before any intent is recorded and on the server with email_unverified.
let accountVerified = true;
// Which sign-in the page is on; an answer asked for under another one is dropped.
let accountGeneration = 0;
// A press of the run button is waiting to hear whether the address is verified.
let confirmingVerified = false;
// The signed-in account is an administrator (the console link, and on a
// deployment that funds administrators, runs without keys of their own).
let accountAdmin = false;
// Whether the account asked for an email when a run of its ends (Account panel).
let accountNotify = false;
// A visitor with no identity reading a run or a comparison someone shared
// (enterViewer). They see the report and a bar that offers the way in; no
// history is asked for and nothing that changes the run is offered.
let viewerMode = false;
// Assessments the account may still start without keys, on the deployment's
// own (a verified account's trial); the server's number, counted down here
// when one is accepted.
let accountTrialLeft = 0;
let authConfig = null;
// A disabled button is only a projection, not an operation lock: input events
// used to re-enable it while a paid POST was still awaiting acknowledgement.
// This is tab-local exclusion, not server/provider exactly-once delivery.
let submitting = false;
let uploadGeneration = 0;
// Search-plan preview: offered by the deployment (access check), for code
// holders only. previewing locks the run button while the reading is fetched;
// planState holds the reading the panel shows, for the topic it was read from.
let planPreviewEnabled = false;
let previewing = false;
let planState = null;
// The wait for a reading, while there is one: when it began, its one-second
// timer, the controller that cancels its request, and the nodes it repaints.
let planWaiting = null;
// The note beside the button that starts the run, while the panel has one.
let planStartNote = null;
// The line naming the report's language, while the panel has one.
let planLanguage = null;
let planDecision = null;
// The alias and part lists of the open preview, redrawn as the phrase is typed.
let planLists = null;
// Paid operations left today: shown when the deployment advertises a cap.
let quotaEnabled = false;
let quotaGeneration = 0;
let lastQuota = null;

const topic = $("#topic");
const count = $("#topic-count");
const limitLive = $("#composer-limit-live");
const topicLimit = createLimitTracker({ liveEl: limitLive, t });
const runBtn = $("#run-btn");
const composer = $("#composer");
const planPanel = $("#plan-panel");
const decisionContextInputs = $$('[data-context-field]');

function readDecisionContext() {
  const context = {};
  for (const input of decisionContextInputs) {
    const value = input.value.trim();
    if (value) context[input.dataset.contextField] = value;
  }
  // Null and an empty object must share one durable identity. Sending null
  // makes that boundary explicit to direct API clients and the browser alike.
  return Object.keys(context).length ? context : null;
}

/** One of the form's two choices as a saved request had it (api/models.py
 * SavedRunOption). False where the request does not say, or named something
 * the form does not offer; the choice is then left on automatic. */
function fillSavedOption(select, saved) {
  // The API takes the language's full name too; the form has one of the two.
  const value = saved?.status !== "chosen" ? "" : saved.value === "Simplified Chinese" ? "Chinese" : saved.value;
  select.value = value;
  if (saved && saved.status !== "unavailable" && select.value === value) return true;
  select.value = "";
  return false;
}

// What the form does not have of the run it was filled from, or that a link
// filled it in, as the keys of the sentences under the composer that say so.
let rerunLeftOut = [];
const COMPOSER_DRAFT_KEY = "composer-draft";
let draftReady = false;
let draftHadPaper = false;
let restoringDraft = false;

function currentDraftOwner() {
  if (accountMode) return accountEmail ? `account:${accountEmail.toLowerCase()}` : null;
  if (authConfig?.enabled) return null;
  return byokMode ? "byok" : "local";
}

function readComposerDraft() {
  try {
    const raw = sessionStorage.getItem(COMPOSER_DRAFT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || typeof parsed.owner !== "string") return null;
    return parsed;
  } catch {
    return null;
  }
}

function clearComposerDraft() {
  draftHadPaper = false;
  try { sessionStorage.removeItem?.(COMPOSER_DRAFT_KEY); } catch { /* storage unavailable */ }
  paintRerunNote();
}

function hasComposerInput() {
  return Boolean(
    topic.value.trim()
    || $("#language").value
    || $("#profile").value
    || readDecisionContext() !== null
    || attachedPaper
    || draftHadPaper,
  );
}

function saveComposerDraft() {
  if (!draftReady || restoringDraft) return;
  const owner = currentDraftOwner();
  if (!owner) return;
  if (!hasComposerInput()) {
    try { sessionStorage.removeItem?.(COMPOSER_DRAFT_KEY); } catch { /* storage unavailable */ }
    return;
  }
  const decisionContext = Object.fromEntries(
    decisionContextInputs.map((input) => [input.dataset.contextField, input.value]),
  );
  const draft = {
    owner,
    topic: topic.value,
    language: $("#language").value,
    profile: $("#profile").value,
    decision_context: decisionContext,
    had_paper: Boolean(attachedPaper) || draftHadPaper,
  };
  try { sessionStorage.setItem(COMPOSER_DRAFT_KEY, JSON.stringify(draft)); } catch { /* storage unavailable */ }
}

function resetComposerForm() {
  const prev = restoringDraft;
  restoringDraft = true;
  try {
    topic.value = "";
    $("#language").value = "";
    $("#profile").value = "";
    hidePlan();
    setDecisionContext(null);
    clearAttachment();
    clearComposerDraft();
    syncComposer();
  } finally {
    restoringDraft = prev;
  }
}

function setSelectIfValid(select, value) {
  if (typeof value !== "string" || !value) {
    select.value = "";
    return;
  }
  const valid = !select.options || Array.from(select.options).some((opt) => opt.value === value);
  select.value = valid ? value : "";
}

/* The values of a link that fills in the form (form_link.js), from the
 * moment the link opens until the form has been filled in; null without one.
 * Only the start page takes them: a run's page and the others leave the
 * fragment alone. The topic typed on the home page travels the same way, and
 * says where it came from (origin), because the form may not call it a link's
 * (fillFromLink). */
let formLink = null;

// Where the values kept for the form came from: a link, or the home page's box.
const LANDING_ORIGIN = "landing";
const LANDING_TOPIC_MIN = 3;

function takeFormLink() {
  // The Chinese home page has the same box, and its topic survives a reload too.
  if (location.pathname === "/zh") formLink = keptFormLink();
  if (location.pathname !== "/") return;
  const given = readFormLink(location.hash);
  if (!given) {
    formLink = keptFormLink();
    return;
  }
  // Out of the address at once, so that a reload, Back or a copied address
  // does not carry the topic on.
  try { history.replaceState({}, "", location.pathname + location.search); } catch { /* the form is still filled in */ }
  formLink = given.topic ? given : null;
  keepFormLink(formLink);
}

/** Keeps the topic in the home page's box for the form, the way a link's
 * values are kept (form_link.js): it waits in the tab until the form belongs
 * to somebody. Nothing is sent before that. An empty box forgets what the box
 * itself kept, and leaves a link's own values where they are. */
function keepLandingTopic() {
  const typed = String($("#landing-topic").value ?? "").trim();
  if (!typed) {
    if (formLink?.origin === LANDING_ORIGIN) {
      formLink = null;
      keepFormLink(null);
    }
    return;
  }
  formLink = { topic: typed, origin: LANDING_ORIGIN };
  keepFormLink(formLink);
}

// The addresses the preview looks a paper up by (api/paper_lookup.py).
const PAPER_ADDRESS = /^https?:\/\/(?:(?:dx\.|www\.)?doi\.org|(?:www\.|export\.)?arxiv\.org)\//i;

/** Why the box cannot carry a press yet, as the key of the words for it, or
 * null: one or two characters are not a topic, and a web page is not opened. */
function landingTopicProblem() {
  const typed = String($("#landing-topic").value ?? "").trim();
  if (typed.length > 0 && typed.length < LANDING_TOPIC_MIN) return "topic_too_short";
  return isBareWebAddress(typed) && !PAPER_ADDRESS.test(typed) ? "landing_topic_web_address" : null;
}

function paintLandingTopicNote(key) {
  const note = $("#landing-ask-short");
  note.hidden = !key;
  // The key goes with the words: a change of language repaints from it (i18n.apply).
  if (key) note.dataset.i18n = key;
  const text = key ? t(key) : "";
  // Written only when it changes, so a repaint is not announced again.
  if (note.textContent !== text) note.textContent = text;
  // The field is described by the note while it stands, as the composer's is by
  // its own (paintTopicShort): the hint, and the reason a press opened nothing.
  $("#landing-topic").setAttribute("aria-describedby",
    note.hidden ? "landing-ask-hint" : "landing-ask-hint landing-ask-short");
}

/* What the box's button and Enter do, before the page knows whether sign-up
 * is open and after: the same as "Create account", with the topic kept. */
function pressLandingAsk(event) {
  event.preventDefault();
  const problem = landingTopicProblem();
  paintLandingTopicNote(problem);
  if (problem) return false;
  keepLandingTopic();
  return true;
}

/** Whether the form can hold a value: one it could not is left out, not cut. */
function fitsField(field, value) {
  return typeof value === "string" && value.length <= (fieldMaxLength(field) || value.length);
}

/* Fills in the form once it belongs to somebody, and once only. It sets
 * values and nothing else: no preview and no start follows from a link. A
 * value the form could not hold is left out, not cut. A topic typed on the
 * home page is not a link's, so the note that says where it came from is
 * left out, and a form that already had text says why the topic stayed out. */
function fillFromLink() {
  if (!formLink) return;
  const given = formLink;
  const typed = given.origin === LANDING_ORIGIN;
  formLink = null;
  keepFormLink(null);
  if (!fitsField(topic, given.topic)) return;
  const filled = !hasComposerInput();
  if (filled) {
    fillComposer({
      topic: given.topic,
      language: given.language,
      profile: given.profile,
      decision_context: Object.fromEntries(decisionContextInputs
        .map((input) => [input.dataset.contextField, given[input.dataset.contextField], input])
        .filter(([, value, input]) => value && fitsField(input, value))),
    });
    saveComposerDraft();
  }
  rerunLeftOut = typed
    ? (filled ? [] : ["landing_topic_not_filled"])
    : [filled ? "form_link_filled" : "form_link_not_filled"];
  paintRerunNote();
}

function reconcileComposerDraft() {
  draftReady = true;
  if (!currentDraftOwner()) return;
  restoreComposerDraft();
  fillFromLink();
}

function restoreComposerDraft() {
  const owner = currentDraftOwner();
  const saved = readComposerDraft();
  if (saved && saved.owner !== owner) {
    resetComposerForm();
    return;
  }
  if (!saved) return;
  if (hasComposerInput()) return;
  fillComposer(saved);
}

function fillComposer(saved) {
  restoringDraft = true;
  try {
    topic.value = typeof saved.topic === "string" ? saved.topic : "";
    setSelectIfValid($("#language"), saved.language);
    setSelectIfValid($("#profile"), saved.profile);
    const context = saved.decision_context && typeof saved.decision_context === "object"
      ? saved.decision_context : null;
    setDecisionContext(context);
    const filledKeys = context
      ? Object.entries(context).filter(([, v]) => typeof v === "string" && v.trim() !== "").map(([k]) => k)
      : [];
    if (filledKeys.length) {
      const details = $("#decision-context");
      if (details) details.open = true;
      const core = new Set(["asset_description", "target_application", "decision_owner", "decision_type"]);
      if (filledKeys.some((k) => !core.has(k))) {
        const more = $(".decision-context__more");
        if (more) more.open = true;
      }
    }
    draftHadPaper = saved.had_paper === true;
    paintRerunNote();
    syncComposer();
  } finally {
    restoringDraft = false;
  }
}

function paintRerunNote() {
  const note = $("#rerun-note");
  // Once a paper is attached there is none to miss.
  const keys = [
    ...rerunLeftOut.filter((key) => key !== "rerun_paper_left" || !attachedPaper),
    ...(draftHadPaper && !attachedPaper && !rerunLeftOut.includes("rerun_paper_left") ? ["draft_paper_reattach"] : []),
  ];
  const text = keys.map((key) => t(key)).join(" ");
  note.hidden = !text;
  // Written only when it changes, so a repaint is not announced again.
  if (note.textContent !== text) note.textContent = text;
}

function setDecisionContext(context, retryStatus = "") {
  if (!retryStatus) {
    rerunLeftOut = [];
    paintRerunNote();
  }
  $("#decision-context-status").dataset.retryStatus = retryStatus;
  for (const input of decisionContextInputs) {
    input.value = context?.[input.dataset.contextField] ?? "";
    // Refresh the gate, quick picks and textarea heights just as typing would.
    input.dispatchEvent(new Event("input"));
  }
}


function autosize() {
  topic.style.height = "auto";
  topic.style.height = `${topic.scrollHeight}px`;
}

// Set while an input method is composing in the topic box.
let composingTopic = false;

// Says why one or two characters cannot be started. It never appears in the
// middle of a composition, whose letters are not the topic yet.
function paintTopicShort(short) {
  const note = $("#topic-short");
  note.hidden = !short || (composingTopic && note.hidden);
  const text = note.hidden ? "" : t("topic_too_short");
  // Written only when it changes, so a repaint is not announced again.
  if (note.textContent !== text) note.textContent = text;
  topic.setAttribute("aria-describedby", note.hidden ? "topic-count" : "topic-count topic-short");
}

/* Whether what this reader starts is counted against a daily allowance: an
 * account's always is, a visitor's on their own keys never. */
function allowanceApplies() {
  return quotaEnabled && !(byokMode && !accountMode);
}

/* Reading a paper uses one of the day's runs (api/main.py reserves a paid
 * operation for it), and choosing the file starts the reading, so the cost is
 * said before that. The text stays in place while a paper is read or attached
 * and only the line is hidden: it is also the Paper button's description, and
 * replacing the paper uses another run. */
function paintPaperRunNote() {
  const note = $("#paper-run-note");
  const left = lastQuota?.remaining;
  const text = !allowanceApplies() || left <= 0 ? ""
    : t(left === 1 ? "paper_uses_last_run" : "paper_uses_run");
  note.textContent = text;
  note.hidden = !text || extracting || Boolean(attachedPaper);
}

function syncComposer() {
  // The account's own assessment is going: a preview, a start or an upload
  // now would be refused (paintActiveRun says why beside the button).
  const busy = activeRunView().blocked;
  const typed = topic.value.trim().length;
  const short = typed > 0 && typed < 3;
  runBtn.disabled = typed < 3 || extracting || submitting || previewing
    || paidReceipts.state().uncertain || busy;
  runBtn.title = submitting ? t("msg_submitting")
    : previewing ? runView.planLabel("previewing")
    : extracting ? t("msg_wait_extract") : short && !busy ? t("topic_too_short")
    : busy ? activeRunView().reason : t("run_hint");
  paintTopicShort(short);
  planPanel.querySelectorAll("button, input").forEach((control) => {
    // "Change topic" stays: it starts nothing, and is the way back to the field.
    control.disabled = submitting || paidReceipts.state().uncertain || (busy && control.id === "plan-start");
  });
  attachBtn.disabled = submitting || paidReceipts.state().uncertain || busy;
  // Keep Attach focusable while a paper is read so keyboard/screen-reader focus
  // stays on the control; the click handler refuses a second pick while extracting.
  if (extracting && !attachBtn.disabled) {
    attachBtn.setAttribute("aria-disabled", "true");
  } else {
    attachBtn.removeAttribute("aria-disabled");
  }
  // What happens to a PDF's text, while there is a PDF: being read, or
  // attached. Before one is chosen it is the Paper button's description.
  $("#paper-privacy").hidden = !(extracting || attachedPaper);
  paintPaperRunNote();
  paintRerunNote();
  // Keep the submitted payload stable in the visible composer as well. The
  // handler guard still matters for programmatic submits and queued events.
  for (const input of [topic, $("#language"), $("#profile"), ...decisionContextInputs]) {
    input.disabled = submitting;
  }
  $$(".starter").forEach((button) => { button.disabled = submitting; });
  attachment.querySelectorAll("button, textarea").forEach((control) => { control.disabled = submitting; });
  topicLimit.sync(topic, count, 300);
  autosize();
  saveComposerDraft();
}

topic.addEventListener("beforeinput", (e) => topicLimit.noteBeforeInput(topic, e, 300));
topic.addEventListener("paste", (e) => topicLimit.noteBeforeInput(topic, e, 300));
topic.addEventListener("input", syncComposer);
$("#language").addEventListener("change", saveComposerDraft);
$("#profile").addEventListener("change", saveComposerDraft);
for (const input of decisionContextInputs) {
  input.addEventListener("input", saveComposerDraft);
  input.addEventListener("change", saveComposerDraft);
}
topic.addEventListener("compositionstart", () => { composingTopic = true; });
topic.addEventListener("compositionend", () => { composingTopic = false; syncComposer(); });
function hidePlanForChangedTopic() {
  if (planState && topic.value.trim() !== planState.topic) hidePlan();
}
topic.addEventListener("input", hidePlanForChangedTopic);
// An Enter that confirms an input method's text is not a shortcut;
// Safari sends it after the composition ends, marked only by keyCode 229.
function isPlainEnter(event) {
  return event.key === "Enter" && !event.isComposing && event.keyCode !== 229;
}

topic.addEventListener("keydown", (e) => {
  if (isPlainEnter(e) && !e.shiftKey) {
    e.preventDefault();
    if (!runBtn.disabled) $("#compose-form").requestSubmit();
  }
});

$$(".starter").forEach((btn) =>
  btn.addEventListener("click", () => {
    topic.value = btn.dataset.topic;
    draftHadPaper = false;
    hidePlanForChangedTopic();
    topic.focus();
    syncComposer();
    saveComposerDraft();
  })
);

$("#compose-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (submitting || extracting || previewing || confirmingVerified || topic.value.trim().length < 3) return;
  // Before the preview, not only before the start: an account that cannot
  // run yet should not spend a model call learning that.
  const submittedTopic = topic.value.trim();
  if (accountMode && !accountVerified) {
    if (toldOffline()) return;
    confirmingVerified = true;
    try {
      if (!(await confirmVerified())) return;
    } finally {
      confirmingVerified = false;
    }
    // The form was open while the server was asked: what was pressed must still
    // be what it says, and nothing else may have begun.
    if (submitting || extracting || previewing || topic.value.trim() !== submittedTopic) return;
  }
  // An invalid correction must not spend even the planner's model call.
  if (confirmedPaperChanges() === false) return;
  if (planState?.topic === submittedTopic && !planState.cancelled
    && planState.failure !== "paper_lookup_failed") {
    // The panel already shows this topic's reading; Enter must not re-read it.
    // A cancelled preview has no reading, nor has a paper whose record could
    // not be read just now: asked again, the topic is read again.
    $("#plan-start")?.focus();
    return;
  }
  if (previewApplies()) {
    await previewPlan(submittedTopic);
    return;
  }
  if (warnAboutScope(submittedTopic) && !confirm(t("confirm_broad_topic"))) return;
  await submitAssessment(submittedTopic, null);
});

function warnAboutScope(submittedTopic) {
  const context = readDecisionContext();
  return needsScopeWarning(submittedTopic, {
    hasPaper: Boolean(attachedPaper),
    hasScenario: Boolean(context?.asset_description && context.target_application),
  });
}

// Whether the run button first shows the planner's reading of the topic.
// A code holder previews on the deployment's key. An account previews on
// its own, which it has by now: the gate in the submit handler asked for
// keys; an administrator the deployment funds previews on the deployment's
// key, as a code holder does. A visitor whose keys are their only identity
// starts as before. Also asked by "Retry with the same topic", which
// submits the form only where this reading, not a paid start, comes next.
function previewApplies() {
  return planPreviewEnabled && (accountMode ? (accountHasKeys() || operatorPays() || trialPays()) : !byokMode);
}

async function submitAssessment(submittedTopic, searchPlan) {
  if (submitting || extracting) return;
  const paperOverrides = confirmedPaperChanges();
  if (paperOverrides === false) return;
  // Before the composer is locked, which takes focus from what was pressed.
  const opener = document.activeElement;
  submitting = true;
  syncComposer();

  try {
    await performPaidRequest((key) => api.startRun({
      topic: submittedTopic,
      language: $("#language").value,
      weight_profile: $("#profile").value,
      paper_id: attachedPaper?.paper_id,
      ...(paperOverrides ? { paper_overrides: paperOverrides } : {}),
      decision_context: readDecisionContext(),
      search_plan: searchPlan,
    }, key), async (accepted) => {
      requirePaidIdentity(accepted, "run_id");
      rememberAcceptedRun(accepted);
      if (pendingAccountSignOut) return;
      await openRun(accepted.run_id, { known: accepted });
      resetComposerForm();
    }, "run", opener);
  } catch (err) {
    // The listener has said that the session ended (handleSessionEnded).
    if (err.code !== "session_ended") toast(operationErrorMessage(err), "error");
  } finally {
    submitting = false;
    if (!finishAccountSignOut()) {
      syncComposer();
      refreshQuota();
    }
  }
}

/* ── Search-plan preview ───────────────────────────────────────────────
 * The planner's reading of a topic decides every query. A wrong reading
 * ("hyperloop" renamed, vertical farming drifting) used to show only after
 * the run had spent its stages and one of the code's daily runs. With a
 * code, the run button first shows that reading; the user confirms or edits
 * it, and the run searches exactly that. Unresolved topics stop here.
 *
 * An account gets the same step on its own model key, and is told so: a
 * wrong reading costs an account the whole run, on its own bill. When the
 * model gives no answer the reply says so, and the page says so too rather
 * than showing the topic as typed as if it were a reading. */

/* The planner takes seconds, and until 2026-11-11 the only sign that it had
 * been asked was the run button's tooltip: the press looked as if it had done
 * nothing. The panel says so at once, where the reading will appear, with
 * nothing to press yet. On a phone that place is below the fold, so the panel
 * is brought into view, here and again when the reading (which is taller, and
 * ends in the button that starts the run) replaces the line. "nearest" moves
 * the page no further than it has to, and not at all when the panel shows. */
function showPlanWaiting(controller) {
  hidePlan();
  planPanel.hidden = false;
  const nodes = { title: planNode("h2", "plan-panel__title"), lede: planNode("p", "plan-panel__lede"),
    wait: planNode("p", "plan-panel__wait") };
  nodes.wait.id = "plan-wait";
  // A timer's text changes each second; it is not read out each time.
  nodes.wait.setAttribute("role", "timer");
  planPanel.append(nodes.title, nodes.lede, nodes.wait);
  const now = () => globalThis.performance?.now() ?? Date.now();
  planWaiting = { started: now(), now, controller, nodes, timer: setInterval(paintPlanWait, 1000) };
  paintPlanWait();
  planPanel.scrollIntoView?.({ block: "nearest" });
}

/* The wait, said again: each second, and in the new language when it is
 * changed. On 2026-11-27 a preview took 55-60 s and the panel said only
 * "Reading the topic…" all along. It now counts the seconds against the
 * usual time (run.js PLAN_WAIT_USUAL_SECONDS); past that it says the topic
 * is still being read and offers Cancel. Counted from a monotonic clock,
 * not by ticks, so a tab the browser slowed in the background shows the
 * real time when it is looked at again. The text nodes are changed in
 * place, so a Cancel that has the focus keeps it. */
function paintPlanWait() {
  if (!planWaiting) return;
  const label = runView.planLabel;
  const { nodes } = planWaiting;
  const seconds = Math.max(0, Math.floor((planWaiting.now() - planWaiting.started) / 1000));
  const { text, slow } = runView.planWait(seconds);
  nodes.title.textContent = label("title");
  nodes.lede.textContent = label("previewing");
  nodes.wait.textContent = text;
  if (slow && !nodes.cancel) {
    nodes.cancel = planNode("button", "btn btn--secondary", label("cancel"));
    nodes.cancel.type = "button";
    nodes.cancel.id = "plan-cancel";
    nodes.cancel.addEventListener("click", () => planWaiting?.controller.abort());
    const actions = planNode("div", "plan-panel__actions");
    actions.append(nodes.cancel);
    planPanel.append(actions);
  }
  if (nodes.cancel) nodes.cancel.textContent = label("cancel");
}

function stopPlanWait() {
  if (planWaiting) clearInterval(planWaiting.timer);
  planWaiting = null;
}

async function previewPlan(submittedTopic) {
  previewing = true;
  syncComposer();
  const controller = new AbortController();
  showPlanWaiting(controller);
  // Whose key the check is made on, decided as the request is: an account's
  // keys are sent when the tab holds them, and then the check is on its
  // model key. An account with none gets here only where the deployment
  // pays (an administrator it funds, a newcomer's trial), and must not be
  // told the request was on "your model key", or to go and check a key it
  // does not have.
  const own = accountMode && accountHasKeys();
  const funded = accountMode && !own;
  let next;
  try {
    const asked = api.planTopic(submittedTopic, { ownKeys: accountMode, signal: controller.signal });
    // The start button will say what is left of today's runs: the server's
    // count, read again now in case another tab has used one since.
    refreshQuota();
    const plan = await asked;
    // How long a run takes and the limit it would have, for beside the start
    // button; undefined from a server that sends neither.
    const timing = { eta: plan?.run_eta, limit: plan?.time_limit_seconds, language: plan?.report_language };
    const paper = plan?.identified_paper?.title;
    next = plan?.planned === false
      ? { topic: submittedTopic, failure: runView.planFailure(plan, paper ?? submittedTopic, own), plan: null, paper, ...timing }
      : plan?.resolved
        ? { topic: submittedTopic, failure: null, own, funded, paper, ...timing, plan: {
          search_topic: plan.search_topic, aliases: [...plan.aliases], components: [...plan.components] } }
        : { topic: submittedTopic, failure: "unresolved", plan: null, paper };
  } catch (err) {
    if (controller.signal.aborted) {
      // Cancelled: the page stops waiting; the server's call may still finish,
      // on the account's own key where it was made on one, and a preview never
      // takes one of the day's runs (api/plan_preview.py).
      next = { topic: submittedTopic, plan: null, cancelled: true, failure: own ? "cancelled_own" : "cancelled" };
    } else if (err.status === 401) {
      hidePlan();
      if (err.code !== "session_ended") toast(operationErrorMessage(err), "error");
      return;
    } else {
      next = { topic: submittedTopic, plan: null, reason: operationErrorMessage(err).replace(/[.。]$/, ""),
        failure: err.code === "plan_preview_limit" ? "limit" : "unavailable" };
    }
  } finally {
    stopPlanWait();
    previewing = false;
    syncComposer();
  }
  // A reading of a topic the user has since changed would confirm the wrong one.
  if (topic.value.trim() !== submittedTopic) {
    hidePlan();
    return;
  }
  planState = next;
  renderPlan();
  (planState.plan ? $("#plan-topic") : $("#plan-start") ?? $("#plan-edit"))?.focus();
  planPanel.scrollIntoView?.({ block: "nearest" });
}

function hidePlan() {
  stopPlanWait();
  planState = null;
  planStartNote = null;
  planLanguage = null;
  planDecision = null;
  planLists = null;
  planPanel.hidden = true;
  planPanel.innerHTML = "";
}

/* Remaining daily runs, so a code holder learns of the cap before a
 * submission is refused rather than from the refusal. */
function paintQuota() {
  const quotaKnown = quotaEnabled && lastQuota !== null;
  const quotaBecameKnown = quotaKnown && !resumeQuotaKnown;
  resumeQuotaKnown = quotaKnown;
  const el = $("#quota");
  const summary = runView.quotaSummary(lastQuota);
  el.hidden = !summary.text;
  el.textContent = summary.text;
  el.title = summary.title;
  el.classList?.toggle("composer__quota--empty", summary.exhausted);
  paintPaperRunNote();
  paintPlanStartNote();
  if (quotaBecameKnown) repaintResumeNoteIfCurrentRun();
}

async function refreshQuota() {
  if (pendingAccountSignOut) return;
  const generation = ++quotaGeneration;
  // An account has an allowance of its own; a visitor on their own keys has none.
  if (!quotaEnabled || (byokMode && !accountMode)) {
    lastQuota = null;
    paintQuota();
    return;
  }
  try {
    const quota = await api.getQuota();
    if (generation !== quotaGeneration) return;
    lastQuota = quota;
  } catch {
    if (generation !== quotaGeneration) return;
    lastQuota = null;
  }
  paintQuota();
}

/* The parts Start sends as separate searches, with their index in the plan:
 * those other than the search phrase, and none when fewer than two remain
 * (one part on its own is just another alias, and run_spec.py drops it). The
 * preview shows exactly these, so it never lists a search Start will not make. */
function activeComponents(plan, searchTopic) {
  const components = otherThanTopic(plan.components, searchTopic);
  return components.length >= 2 ? components : [];
}

/* The aliases Start sends: those other than the search phrase, with their
 * index in the plan. An alias equal to the phrase would be searched twice. */
function activeAliases(plan, searchTopic) {
  return otherThanTopic(plan.aliases, searchTopic);
}

function otherThanTopic(phrases, searchTopic) {
  const topic = searchTopic.split(/\s+/).filter(Boolean).join(" ").toLowerCase();
  return phrases
    .map((phrase, index) => ({ phrase, index }))
    .filter(({ phrase }) => phrase.toLowerCase() !== topic);
}

function readConfirmedPlan() {
  const searchTopic = planState.plan.search_topic.split(/\s+/).filter(Boolean).join(" ");
  return {
    search_topic: searchTopic,
    aliases: activeAliases(planState.plan, searchTopic).map(({ phrase }) => phrase),
    components: activeComponents(planState.plan, searchTopic).map(({ phrase }) => phrase),
  };
}

function planNode(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function isBareWebAddress(value) {
  return /^https?:\/\/\S+$/i.test(String(value || "").trim());
}

function renderPlan() {
  if (!planState) return;
  const label = runView.planLabel;
  planPanel.innerHTML = "";
  planPanel.hidden = false;
  planPanel.append(planNode("h2", "plan-panel__title", label("title")));
  const failureKey = planState.failure === "unresolved" && isBareWebAddress(planState.topic)
    ? "unresolved_url"
    : planState.failure;
  const message = planState.failure === null
    ? label(planState.own ? "lede_own" : planState.funded ? "lede_funded" : "lede")
    : label(failureKey).replace("{reason}", planState.reason || "—");
  planPanel.append(planNode("p", "plan-panel__lede", message));
  if (warnAboutScope(planState.topic)) {
    planPanel.append(planNode("p", "plan-panel__lede", t("plan_broad_topic")));
  }
  if (planState.paper) {
    const paper = planNode("p", "plan-panel__lede", label("identified_paper").replace("{title}", () => planState.paper));
    paper.id = "plan-paper";
    planPanel.append(paper);
  }

  if (planState.plan) {
    const field = planNode("label", "plan-panel__group");
    const input = planNode("input");
    input.id = "plan-topic";
    input.type = "text";
    input.maxLength = 200;
    input.value = planState.plan.search_topic;
    input.addEventListener("input", () => {
      planState.plan.search_topic = input.value;
      // Only the lists are drawn again: replacing the field would move its
      // caret and end an input method's composition in it.
      paintPlanLists();
    });
    input.addEventListener("keydown", (e) => {
      // Inside the composer form, Enter would otherwise submit it again.
      if (isPlainEnter(e)) { e.preventDefault(); startFromPlan(); }
    });
    field.append(planNode("span", "plan-panel__label", label("search_topic")), input);
    planPanel.append(field);
    planLists = planNode("div");
    planPanel.append(planLists);
    paintPlanLists();
  } else {
    planLists = null;
  }

  planLanguage = null;
  if (runView.planCanStart(planState.failure) && planState.language) {
    planLanguage = planNode("p", "plan-panel__language");
    planLanguage.id = "plan-language";
    planPanel.append(planLanguage);
    paintPlanLanguage();
  }
  // Said right after the language: the same run costs the same with or
  // without the decision context, and only the context lets it give a GO / NO-GO.
  planDecision = null;
  if (planLanguage) {
    planDecision = planNode("p", "plan-panel__language");
    planDecision.id = "plan-decision";
    planPanel.append(planDecision);
    paintPlanDecision();
  }

  const actions = planNode("div", "plan-panel__actions");
  if (runView.planCanStart(planState.failure)) {
    const start = planNode("button", "btn btn--primary", label(planState.plan ? "start" : "start_without"));
    start.type = "button";
    start.id = "plan-start";
    start.addEventListener("click", startFromPlan);
    actions.append(start);
  }
  const edit = planNode("button", "btn btn--secondary", label("edit"));
  edit.type = "button";
  edit.id = "plan-edit";
  edit.addEventListener("click", () => { hidePlan(); topic.focus(); });
  actions.append(edit);
  planStartNote = null;
  if (runView.planCanStart(planState.failure)) {
    planStartNote = planNode("p", "plan-panel__note");
    planStartNote.id = "plan-start-note";
    actions.append(planStartNote);
  }
  planPanel.append(actions);
  paintPlanStartNote();
  syncComposer();
}

/* The alias and part lists, drawn as Start will send them: what equals the
 * search phrase is left out, and parts show only while two or more remain.
 * Drawn again on each keystroke in the phrase field, so it replaces the lists
 * alone and never the field, which would lose its caret and end an input
 * method's composition. Aliases left with nothing to show have no group; the
 * parts keep theirs, with a note on why they are not searched separately. */
function paintPlanLists() {
  if (!planLists || !planState?.plan) return;
  const label = runView.planLabel;
  planLists.innerHTML = "";
  for (const kind of ["aliases", "components"]) {
    const phrases = planState.plan[kind];
    if (!phrases.length) continue;
    const visible = kind === "components"
      ? activeComponents(planState.plan, planState.plan.search_topic)
      : activeAliases(planState.plan, planState.plan.search_topic);
    if (!visible.length && kind === "aliases") continue;
    const group = planNode("div", "plan-panel__group");
    group.dataset.planGroup = kind;
    const labelNode = planNode("span", "plan-panel__label", label(kind));
    if (!visible.length) {
      group.append(labelNode,
        planNode("p", "plan-panel__components-note", label("components_too_few")));
      planLists.append(group);
      continue;
    }
    const chips = planNode("ul", "plan-panel__chips");
    visible.forEach(({ phrase, index }) => {
      const chip = planNode("li", "plan-chip");
      const remove = planNode("button", null, "×");
      remove.type = "button";
      remove.setAttribute("aria-label", `${label("remove")}: ${phrase}`);
      remove.addEventListener("click", () => {
        planState.plan[kind].splice(index, 1);
        renderPlan();
      });
      chip.append(planNode("span", null, phrase), remove);
      chips.append(chip);
    });
    group.append(labelNode, chips);
    planLists.append(group);
  }
}

/* Beside the button that starts the run: how long a run takes, and that it
 * uses one of today's runs with what is left. Until 2026-11-30 the button
 * said neither, and the reader learned the time from the run page and the
 * cost from the composer's line further up. Repainted when the day's count
 * is read again (paintQuota), which a preview asks for as it starts. */
function paintPlanStartNote() {
  const note = planStartNote;
  if (!note || !planState) return;
  const { time, quota, title } = runView.planStartNote({
    eta: planState.eta, limitSeconds: planState.limit, quota: lastQuota,
    quotaApplies: allowanceApplies(), ownKeys: accountMode && accountHasKeys(),
  });
  note.innerHTML = "";
  for (const [id, text] of [["plan-start-time", time], ["plan-start-quota", quota]]) {
    if (!text) continue;
    const line = planNode("span", "plan-panel__note-line", text);
    line.id = id;
    note.append(line);
  }
  note.hidden = !time && !quota;
  note.title = title;
}

/* Characters that show a topic was typed in Traditional Chinese (#1782). None
 * is a character of Simplified Chinese (GB 2312), and none stands in six saved
 * Simplified reports. A topic without one may still be Traditional: detection
 * is unchanged, and this only decides whether the preview offers the choice. */
const TRADITIONAL_ONLY = new Set(
  "電動機車換應國與為對製產業實驗類藥醫療檢測轉開關體積濾傳輸導線網絡價億萬鋰鈉鈣鈦氫鋼鐵鑄診" +
  "斷細顯蝕塗層離島陽風發點熱壓縮學術專廠續營運輛儲設備環氣訊號習腦視區塊鏈農漁艦飛數據圖書館" +
  "節約減綠廢棄試劑紙纖維複證錄標準資確報無並結僅場灣決單項時統條屬評構論級計間經紀來該鎖兩筆" +
  "隊認務規請則進個樣長須現師賃將見門預歷種記載狀權態額範終獻蓋輪較質調",
);

/* Before the button that starts the run: the language the report will be in.
 * Left on "Auto language" that is the server's answer for this topic, and it is
 * English for a topic in German or French (language.py detect_language), which
 * the reader otherwise learned from the finished report. A language chosen in
 * the menu is named instead, so the line always says what Start will send.
 * A topic typed in Traditional Chinese gets Simplified on Auto, so there the
 * line names the script and offers the other one; nothing changes unpressed. */
function paintPlanLanguage() {
  if (!planLanguage || !planState) return;
  const chosen = $("#language").value;
  const offerTraditional = !chosen && planState.language === "Simplified Chinese"
    && [...planState.topic].some((character) => TRADITIONAL_ONLY.has(character));
  // The API names Simplified Chinese by its script; the menu calls it "Chinese".
  const value = chosen || (offerTraditional ? planState.language : planState.language.replace(/^Simplified /, ""));
  const key = `report_language_${value}`;
  const name = t(key);
  planLanguage.innerHTML = "";
  // A language this page has no name for: better no line than a key in it.
  planLanguage.hidden = name === key;
  if (planLanguage.hidden) return;
  const change = planNode("button", "gate__switch", t("report_language_change"));
  change.type = "button";
  change.id = "plan-language-change";
  change.addEventListener("click", openLanguageMenu);
  planLanguage.append(planNode("span", null, t("report_language_line").replace("{language}", name)));
  if (offerTraditional) {
    const traditional = planNode("button", "gate__switch", t("report_language_use_traditional"));
    traditional.type = "button";
    traditional.id = "plan-language-traditional";
    traditional.addEventListener("click", chooseTraditionalChinese);
    planLanguage.append(traditional);
  }
  planLanguage.append(change);
}

/* The four starred fields decide whether the report may give a GO / NO-GO
 * (decision_context.js gateLine, run_spec.DecisionContext); spaces alone are empty. */
const CORE_DECISION_FIELDS = ["asset_description", "target_application", "decision_owner", "decision_type"];

function emptyCoreDecisionFields() {
  return CORE_DECISION_FIELDS
    .map((name) => decisionContextInputs.find((input) => input.dataset.contextField === name))
    .filter((input) => input && String(input.value ?? "").trim() === "");
}

function paintPlanDecision() {
  if (!planDecision || !planState) return;
  const empty = emptyCoreDecisionFields();
  planDecision.innerHTML = "";
  // Said where the line for the language is; a language the page cannot name hides both.
  planDecision.hidden = Boolean(planLanguage?.hidden);
  planDecision.append(planNode("span", null, t(empty.length ? "plan_decision_none" : "plan_decision_ready")));
  if (!empty.length) return;
  const add = planNode("button", "gate__switch", t("plan_decision_add"));
  add.type = "button";
  add.id = "plan-decision-add";
  add.addEventListener("click", () => {
    $("#decision-context").open = true;
    emptyCoreDecisionFields()[0]?.focus();
  });
  planDecision.append(add);
}

for (const input of decisionContextInputs) input.addEventListener("input", paintPlanDecision);

function chooseTraditionalChinese() {
  const menu = $("#language");
  // Locked while a run is being submitted, as the menu itself is.
  if (menu.disabled) return;
  menu.value = "Traditional Chinese";
  // Setting a value fires nothing; the draft and the line listen for a choice.
  menu.dispatchEvent(new Event("change", { bubbles: true }));
  // The pressed button is gone from the repainted line; keep the focus in it.
  $("#plan-language-change")?.focus();
}

function openLanguageMenu() {
  const menu = $("#language");
  menu.focus();
  // Opens the choices where the browser can; elsewhere the menu has the focus.
  try { menu.showPicker?.(); } catch { /* focus is enough */ }
}

$("#language").addEventListener("change", paintPlanLanguage);

async function startFromPlan() {
  if (!planState || submitting) return;
  let searchPlan = null;
  if (planState.plan) {
    searchPlan = readConfirmedPlan();
    // Only the search phrase can be edited here; aliases and components come
    // from the planner, which drops ones in another script itself.
    const problem = runView.searchPhraseProblem(searchPlan.search_topic);
    if (problem) {
      toast(runView.planLabel(problem), "error");
      return;
    }
  }
  // A run started on a DOI or an arXiv link is named after its paper.
  await submitAssessment(planState.paper ?? planState.topic, searchPlan);
}

/* ── Attachment ─────────────────────────────────────────────────────
 * An uploaded paper becomes source A1 and the pipeline searches around its
 * specific contribution. Extraction takes a few seconds and involves an LLM
 * call, so the control reports progress rather than appearing to hang. */

let attachedPaper = null;
// Tab-local draft, never mixed into the upload answer or receipt-key storage.
let paperDraft = {};
let paperEditorOpen = false;
let failedReplacementUsage = null;
const attachment = $("#attachment");
const attachBtn = $("#attach-btn");
const pdfInput = $("#pdf-input");

function clearAttachment() {
  // Invalidating a response does not cancel its provider call. Keep the
  // extraction lock until that request settles, even if the view is cleared.
  uploadGeneration += 1;
  attachedPaper = null;
  draftHadPaper = false;
  paperDraft = {};
  paperEditorOpen = false;
  failedReplacementUsage = null;
  attachment.hidden = true;
  attachment.removeAttribute("data-loading");
  attachment.innerHTML = "";
  attachBtn.dataset.active = "false";
  pdfInput.value = "";      // so re-picking the same file still fires change
  syncComposer();
  saveComposerDraft();
}

/* What the model read from the paper goes into the run, so it can be checked
 * before the run is paid for (#1274). paintAttachment puts it in a fold. */
const PAPER_FIELDS = ["core_contribution", "application_domain", "key_metrics", "delta_from_prior"];
const PAPER_TEXT_LIMITS = { core_contribution: [20, 4000], application_domain: [3, 200], delta_from_prior: [10, 4000] };

function normalizedPaperField(field, text) {
  return field === "key_metrics" ? text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean) : text.trim();
}

function originalPaperText(field) {
  const value = attachedPaper?.[field];
  return field === "key_metrics" ? (Array.isArray(value) ? value.join("\n") : "") : typeof value === "string" ? value : "";
}

function paperChanges() {
  if (!attachedPaper) return null;
  const changes = {};
  for (const field of PAPER_FIELDS) {
    if (!(field in paperDraft)) continue;
    const value = normalizedPaperField(field, paperDraft[field]);
    if (JSON.stringify(value) !== JSON.stringify(normalizedPaperField(field, originalPaperText(field)))) changes[field] = value;
  }
  return Object.keys(changes).length ? changes : null;
}

function paperFieldProblem(field, value) {
  const length = (text) => Array.from(text).length;
  if (field === "key_metrics") return value.length > 50 || value.some((text) => length(text) > 500);
  const [min, max] = PAPER_TEXT_LIMITS[field];
  return length(value) < min || length(value) > max;
}

function invalidPaperFields(changes) {
  return Object.entries(changes ?? {}).filter(([field, value]) => paperFieldProblem(field, value))
    .map(([field]) => field);
}

function confirmedPaperChanges() {
  const changes = paperChanges();
  const [invalid] = invalidPaperFields(changes);
  if (invalid) {
    paperEditorOpen = true;
    repaintAttachment();
    attachmentFolds[0].open = true;
    $(`#paper-edit-${invalid}`)?.focus();
    toast(t("paper_check_corrections"), "error");
    return false;
  }
  return changes;
}

/** `flag` is on the fold's title line, which stays visible when it is folded. */
function paperEditor(flag) {
  const box = document.createElement("div");
  box.className = "attachment__corrections";
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "btn btn--secondary";
  toggle.id = "paper-edit-toggle";
  toggle.textContent = t(paperEditorOpen ? "paper_hide_editor" : "paper_edit");
  toggle.setAttribute("aria-expanded", String(paperEditorOpen));
  toggle.setAttribute("aria-controls", "paper-editor");
  const status = document.createElement("p");
  status.id = "paper-correction-status";
  status.setAttribute("role", "status");
  const editor = document.createElement("div");
  editor.id = "paper-editor";
  editor.hidden = !paperEditorOpen;
  const note = document.createElement("p");
  note.textContent = t("paper_correction_note");
  editor.append(note);
  toggle.addEventListener("click", () => {
    if (submitting) return;
    paperEditorOpen = !paperEditorOpen;
    editor.hidden = !paperEditorOpen;
    toggle.textContent = t(paperEditorOpen ? "paper_hide_editor" : "paper_edit");
    toggle.setAttribute("aria-expanded", String(paperEditorOpen));
  });
  const updateStatus = () => {
    const changes = paperChanges();
    const invalid = invalidPaperFields(changes);
    let text = "";
    if (invalid.length) {
      text = t("paper_corrections_invalid")
        .replace("{fields}", invalid.map((field) => t(`paper_${field}`)).join(t("list_sep")));
    } else if (changes) text = t("paper_corrections_used");
    // A screen reader reads the status out, so write it only when it changes.
    if (status.textContent !== text) status.textContent = text;
    flag.textContent = changes ? ` · ${t(invalid.length ? "paper_flag_check" : "paper_flag_corrected")}` : "";
  };
  for (const field of PAPER_FIELDS) {
    const row = document.createElement("div");
    const label = document.createElement("label");
    label.htmlFor = `paper-edit-${field}`;
    label.textContent = t(`paper_${field}`);
    const input = document.createElement("textarea");
    input.className = "attachment__edit-input";
    input.id = label.htmlFor;
    input.rows = field === "application_domain" ? 2 : 3;
    input.value = paperDraft[field] ?? originalPaperText(field);
    input.placeholder = t("paper_nothing_found");
    markTopicLanguage(input, input.value);
    const hint = document.createElement("div");
    hint.id = `${input.id}-hint`;
    hint.className = "attachment__edit-hint";
    const limits = PAPER_TEXT_LIMITS[field];
    hint.textContent = field === "key_metrics" ? t("paper_metric_limits")
      : t("paper_text_limits").replace("{min}", limits[0]).replace("{max}", limits[1]);
    if (field !== "application_domain") hint.textContent += ` ${t(`paper_summary_${field}`)}`;
    input.setAttribute("aria-describedby", hint.id);
    const restore = document.createElement("button");
    restore.type = "button";
    restore.className = "btn btn--secondary";
    restore.id = `paper-restore-${field}`;
    restore.textContent = t("paper_restore");
    restore.setAttribute("aria-label", `${t("paper_restore")}: ${t(`paper_${field}`)}`);
    const changed = () => {
      const value = paperChanges()?.[field];
      input.setAttribute("aria-invalid", String(value !== undefined && paperFieldProblem(field, value)));
      markTopicLanguage(input, input.value);
      updateStatus();
    };
    input.addEventListener("input", () => {
      if (submitting) return;
      paperDraft[field] = input.value;
      changed();
    });
    restore.addEventListener("click", () => {
      if (submitting) return;
      delete paperDraft[field];
      input.value = originalPaperText(field);
      changed();
    });
    changed();
    row.append(label, input, hint, restore);
    editor.append(row);
  }
  updateStatus();
  box.append(toggle, status, editor);
  return box;
}

function paperReading(paper) {
  const list = document.createElement("dl");
  list.className = "attachment__fields";
  for (const field of PAPER_FIELDS) {
    const name = document.createElement("dt");
    name.textContent = t(`paper_${field}`);
    const value = document.createElement("dd");
    const found = [paper[field]].flat().filter((text) => typeof text === "string" && text.trim());
    // Plain text, whatever the paper or the model put in it, and in the
    // language its characters settle, as a run's topic is.
    if (!found.length) value.textContent = t("paper_nothing_found");
    else if (field === "key_metrics") {
      const figures = document.createElement("ul");
      figures.append(...found.map((text) => {
        const figure = document.createElement("li");
        figure.textContent = text;
        return markTopicLanguage(figure, text);
      }));
      value.append(figures);
    } else {
      value.textContent = found[0];
      markTopicLanguage(value, found[0]);
    }
    list.append(name, value);
  }
  return list;
}

/** "1–3, 100, 101, 119 and 120". Three pages or more in a row are a range. */
function pageRanges(pages) {
  const rows = [];
  for (const page of pages) {
    const row = rows.at(-1);
    if (row && page === row.at(-1) + 1) row.push(page);
    else rows.push([page]);
  }
  const names = rows.flatMap((row) => (row.length > 2 ? [`${row[0]}–${row.at(-1)}`] : row.map(String)));
  if (names.length === 1) return names[0];
  return `${names.slice(0, -1).join(t("list_sep"))}${t("brief_dims_and")}${names.at(-1)}`;
}

/** Which of the paper's pages the model was given, from the server's own
 * record (#1312). Empty without a record, or where its numbers can't be right. */
function paperPages(coverage) {
  const { state, total_pages: total, included_pages: read, truncated_pages: cut } = coverage ?? {};
  if (state !== "recorded" || !Number.isInteger(total) || !Array.isArray(read) || !Array.isArray(cut)) return "";
  const rising = read.every((page, index) => Number.isInteger(page) && page > (read[index - 1] ?? 0));
  if (!read.length || !rising || read.at(-1) > total || !cut.every((page) => read.includes(page))) return "";
  if (total === 1) return t(cut.length ? "paper_pages_only_part" : "paper_pages_only");
  let key = "paper_pages_some";
  if (cut.length) key = read.length === 1 ? "paper_pages_one_part" : "paper_pages_some_part";
  else if (read.length === total) key = "paper_pages_all";
  return t(key).replace("{total}", String(total)).replace("{read}", String(read.length))
    .replace("{pages}", () => pageRanges(read));
}

function attachmentFold(label, text, ...rest) {
  const fold = document.createElement("details");
  fold.className = "attachment__fold";
  const summary = document.createElement("summary");
  summary.textContent = label;
  const line = document.createElement("p");
  line.textContent = text;
  fold.append(summary, line, ...rest);
  return fold;
}

let attachmentFolds = [];

function paintAttachment(paper, { suggestTopic = true } = {}) {
  attachment.hidden = false;
  attachment.removeAttribute("data-loading");
  attachment.innerHTML = "";

  const title = document.createElement("span");
  title.style.flex = "1";
  title.style.minWidth = "0";
  title.style.overflow = "hidden";
  title.style.textOverflow = "ellipsis";
  title.style.whiteSpace = "nowrap";
  title.textContent = paper.title;
  title.title = paper.title;

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "icon-btn";
  remove.setAttribute("aria-label", t("remove_paper"));
  remove.textContent = "×";
  remove.addEventListener("click", () => {
    if (submitting) return;
    const active = document.activeElement;
    const returnFocus = !active || active === document.body || active === remove || attachment.contains(active);
    clearAttachment();
    if (returnFocus && !attachBtn.disabled) attachBtn.focus();
  });

  const pages = paperPages(paper.input_coverage);
  const flag = document.createElement("span");
  flag.id = "paper-correction-flag";
  attachmentFolds = [
    attachmentFold(t("paper_reading"), t("paper_reading_note"),
      ...(pages ? [planNode("p", null, pages)] : []), paperReading(paper), paperEditor(flag)),
    attachmentFold(t("paper_tech"), runView.auxiliarySummary(paper.auxiliary_usage)),
  ];
  attachmentFolds[0].children[0].append(flag);
  if (failedReplacementUsage !== null) {
    // This belongs to the unsuccessful replacement, not the paper retained
    // above. A failed extraction may already have consumed provider tokens.
    const failed = planNode("div", "attachment__failed-usage");
    failed.id = "paper-replacement-usage";
    failed.append(planNode("strong", null, t("paper_replacement_usage")),
      planNode("p", null, runView.auxiliarySummary(failedReplacementUsage)));
    attachmentFolds[1].append(failed);
  }
  attachment.append(title, remove, ...attachmentFolds);
  attachBtn.dataset.active = "true";

  // Suggest a topic only for an empty composer. The user's existing topic
  // remains authoritative; a model's reading is a proposal, not a verdict.
  draftHadPaper = false;
  if (suggestTopic && paper.commercialization_topic && !topic.value.trim()) {
    topic.value = paper.commercialization_topic;
    syncComposer();
  }
  saveComposerDraft();
}

/** The attached paper in the language just chosen, with its folds as the
 * reader has them. While another PDF is read, its row is on screen instead. */
function repaintAttachment() {
  if (!attachedPaper || extracting) return;
  const open = attachmentFolds.map((fold) => fold.open);
  paintAttachment(attachedPaper, { suggestTopic: false });
  attachmentFolds.forEach((fold, index) => { fold.open = open[index]; });
  syncComposer();  // the remove button is a new one, and disabled while a run is sent
}

function refusedPaperUsage(usage) {
  // Only a readable, complete record can establish that no model ran.
  if (usage?.coverage === "complete" && usage.call_count === 0
      && usage.record_state === "recorded" && runView.auxiliaryState(usage) === "recorded") return null;
  return usage ?? null;
}

async function uploadPaper(file) {
  if (!file) return;
  // Serialize paid extraction, including drop/change events that bypass the
  // disabled attachment button. Aborting fetch would not cancel provider work.
  if (extracting || submitting) {
    toast(t(extracting ? "msg_wait_extract" : "msg_submitting"), "error");
    return;
  }
  if (!file.name.toLowerCase().endsWith(".pdf")) {
    toast(t("msg_not_pdf"), "error");
    return;
  }

  const focusOnAttach = document.activeElement === attachBtn || document.activeElement === pdfInput;
  extracting = true;
  const generation = ++uploadGeneration;
  attachment.hidden = false;
  attachment.dataset.loading = "true";
  attachment.innerHTML = "";
  const dot = document.createElement("span");
  dot.className = "attachment__dot";
  const label = document.createElement("span");
  label.textContent = `${t("msg_reading")} ${file.name}…`;
  attachment.append(dot, label);
  attachBtn.dataset.active = "true";
  syncComposer();

  try {
    const sent = await performPaidRequest((key) => api.uploadPaper(file, key), (paper) => {
      requirePaidIdentity(paper, "paper_id");
      if (pendingAccountSignOut) return;
      // Explicit attachment removal discards the returned selection, not
      // the knowledge that extraction finished. No automatic re-extraction.
      if (generation !== uploadGeneration) return;
      attachedPaper = paper;
      paperDraft = {};
      paperEditorOpen = false;
      failedReplacementUsage = null;
      paintAttachment(paper);
      toast(t("msg_paper_attached"), "success");
    }, "paper", attachBtn);
    if (!sent) {
      if (generation !== uploadGeneration) return;
      if (attachedPaper) {
        // Restore the paper that is still attached without repeating its topic suggestion.
        paintAttachment(attachedPaper, { suggestTopic: false });
        pdfInput.value = "";
      } else {
        clearAttachment();
      }
    }
  } catch (err) {
    if (generation !== uploadGeneration) return;
    if (err.code === "session_ended") {
      if (attachedPaper) {
        paintAttachment(attachedPaper, { suggestTopic: false });
        pdfInput.value = "";
      } else {
        clearAttachment();
      }
      return;
    }
    const usage = refusedPaperUsage(err.auxiliary_usage);
    if (attachedPaper && err instanceof api.ApiError) {
      // A refused replacement keeps the paper that is still attached. Its
      // topic suggestion was offered once already, so don't repeat it.
      failedReplacementUsage = usage;
      paintAttachment(attachedPaper, { suggestTopic: false });
      pdfInput.value = "";
    } else {
      clearAttachment();
      if (usage !== null) {
        attachment.hidden = false;
        const observation = document.createElement("span");
        observation.textContent = runView.auxiliarySummary(usage);
        attachment.append(observation);
      }
    }
    toast(err.status === 413
      ? t("msg_too_large")
      : operationErrorMessage(err), "error");
  } finally {
    extracting = false;
    if (!finishAccountSignOut()) {
      // Always update the control, even when an existing topic meant that
      // paintAttachment did not auto-fill it (and therefore did not sync it).
      syncComposer();
      if (focusOnAttach) {
        const active = document.activeElement;
        if (!active || active === document.body || active === attachBtn || active === pdfInput) {
          if (!attachBtn.disabled) attachBtn.focus();
        }
      }
      refreshQuota();
    }
  }
}

attachBtn.addEventListener("click", () => {
  if (extracting || submitting) return;
  pdfInput.value = "";
  pdfInput.click();
});

pdfInput.addEventListener("change", () => uploadPaper(pdfInput.files?.[0]));

const isFileDrag = (e) => Array.from(e.dataTransfer?.types ?? []).includes("Files");

["dragenter", "dragover"].forEach((evt) =>
  composer.addEventListener(evt, (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    composer.dataset.dragging = "true";
  })
);
["dragleave", "drop"].forEach((evt) =>
  composer.addEventListener(evt, (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    // dragleave also bubbles when the drag moves between parts of the composer, so clearing it flickers the highlight.
    if (evt === "dragleave" && e.relatedTarget && composer.contains(e.relatedTarget)) return;
    composer.dataset.dragging = "false";
    if (evt === "drop") uploadPaper(e.dataTransfer?.files?.[0]);
  })
);
// Cancel file drags outside the composer so dropping a PDF beside it does not navigate away from the page.
["dragover", "drop"].forEach((evt) =>
  window.addEventListener(evt, (e) => {
    if (!isFileDrag(e) || (e.target && composer.contains(e.target))) return;
    e.preventDefault();
    if (evt === "dragover") e.dataTransfer.dropEffect = "none";
  })
);

/* ── Sidebar chrome ────────────────────────────────────────────────── */

const workbench = $("#workbench");
const collapseBtn = $("#collapse-btn");
const NARROW = window.matchMedia("(max-width: 860px)");

const VERIFY_NOTICES = [
  { root: "#verify-notice", text: "#verify-text", resend: "#verify-resend", correct: "#verify-correct", inSidebar: true },
  { root: "#compose-verify-notice", text: "#compose-verify-text", resend: "#compose-verify-resend", correct: "#compose-verify-correct", inSidebar: false },
];

function sidebarOnScreen() {
  return NARROW.matches
    ? workbench.dataset.sidebarOpen === "true"
    : workbench.dataset.collapsed !== "true";
}

function syncCollapseButton() {
  collapseBtn.setAttribute("aria-expanded", String(sidebarOnScreen()));
  paintVerifyNotice();
}

collapseBtn.addEventListener("click", () => {
  if (NARROW.matches) {
    workbench.dataset.sidebarOpen = String(workbench.dataset.sidebarOpen !== "true");
  } else {
    const next = workbench.dataset.collapsed !== "true";
    workbench.dataset.collapsed = String(next);
    try { localStorage.setItem("sidebar-collapsed", String(next)); }
    catch { /* Sidebar persistence is optional; the current DOM already reflects the click. */ }
  }
  syncCollapseButton();
});

try {
  if (localStorage.getItem("sidebar-collapsed") === "true") {
    workbench.dataset.collapsed = "true";
  }
} catch { /* A default-open sidebar must not stop access checks or routing. */ }
syncCollapseButton();
if (typeof MutationObserver === "function") {
  new MutationObserver(syncCollapseButton).observe(workbench, {
    attributes: true,
    attributeFilter: ["data-sidebar-open", "data-collapsed"],
  });
}
NARROW.addEventListener?.("change", syncCollapseButton);

$("#new-run-btn").addEventListener("click", showCompose);

/* ── Keyboard ──────────────────────────────────────────────────────── */

const SHORTCUT_N_KEY = "aca-shortcut-n";

function readShortcutN() {
  try {
    return localStorage.getItem(SHORTCUT_N_KEY) !== "off";
  } catch {
    return true;
  }
}

function rememberShortcutN(enabled) {
  try {
    localStorage.setItem(SHORTCUT_N_KEY, enabled ? "on" : "off");
  } catch {
    /* The choice then lasts only for this page. */
  }
}

let shortcutNEnabled = readShortcutN();
const shortcutToggleBtn = $("#shortcut-toggle");
const newRunKbd = $("#new-run-btn .kbd");

function syncShortcutN() {
  if (document.documentElement?.dataset) {
    document.documentElement.dataset.shortcutN = shortcutNEnabled ? "on" : "off";
  }
  if (shortcutToggleBtn) shortcutToggleBtn.setAttribute("aria-checked", String(shortcutNEnabled));
  if (newRunKbd) newRunKbd.hidden = !shortcutNEnabled;
}

syncShortcutN();

shortcutToggleBtn?.addEventListener("click", () => {
  shortcutNEnabled = !shortcutNEnabled;
  rememberShortcutN(shortcutNEnabled);
  syncShortcutN();
});

document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
  if (e.key === "n" && shortcutNEnabled && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) {
    if (document.querySelector("dialog:modal")) return;
    e.preventDefault();
    showCompose();
  }
});

/* ── Capacity ──────────────────────────────────────────────────────── */

// The last /health reading, kept so a language switch can relabel the
// capacity line at once instead of leaving it in the old language until the
// next poll. null until the first reading; "offline" after a failed one.
let capacityReading = null;

async function refreshCapacity() {
  try {
    const reading = await api.health();
    const {
      active_runs,
      active_paid_operations = active_runs,
      max_concurrent,
      retention_days,
    } = reading;
    noteHealthFacts(reading);
    const dots = $("#capacity-dots");
    dots.innerHTML = "";
    for (let i = 0; i < max_concurrent; i += 1) {
      const dot = document.createElement("span");
      dot.className = "capacity__dot";
      dot.dataset.busy = String(i < active_paid_operations);
      dots.append(dot);
    }
    capacityReading = { active_paid_operations, max_concurrent, retention_days };
  } catch {
    capacityReading = "offline";
  }
  paintCapacityLabel();
  if (!$("#run-gone").hidden) paintGone();
}

function paintCapacityLabel() {
  if (capacityReading === null) return;
  const capacity = $("#capacity");
  const dots = $("#capacity-dots");
  const label = $("#capacity-label");
  if (capacityReading === "offline") {
    // Everyone's business: the page cannot reach the server.
    capacity.hidden = false;
    dots.hidden = true;
    label.textContent = t("offline");
    label.title = "";
    return;
  }
  const { active_paid_operations, max_concurrent, retention_days } = capacityReading;
  // The slots are the whole deployment's. An administrator watches them. To
  // anyone else "0/5 running" was a number about other people's work, cut
  // off in the phone's rail; they are told the one thing they can act on,
  // and only when it is so: every slot is taken, so a new assessment waits.
  if (!(accountMode && accountAdmin)) {
    const full = max_concurrent > 0 && active_paid_operations >= max_concurrent;
    capacity.hidden = !full;
    dots.hidden = true;
    label.textContent = t("capacity_busy");
    label.title = t("capacity_busy_title");
    return;
  }
  capacity.hidden = false;
  dots.hidden = false;
  label.textContent = `${active_paid_operations}/${max_concurrent} ${t("running_label")}`;
  // Someone who uploads an unpublished paper is entitled to know how long it
  // stays here — and a deletion nobody was told about reads as data loss
  // rather than as policy. Shown on the capacity line rather than in a
  // dialog because it is a standing fact about the deployment, not an event.
  label.title = retention_days
    ? (retention_days === 1 ? t("retention_note_one") : t("retention_note").replace("{days}", retention_days))
    : t("retention_forever");
}

/* ── Access gate ───────────────────────────────────────────────────────
 * Only deployments with ACCESS_CODE set (see api/access.py) ever show this —
 * elsewhere the boot-time check comes back ok with no header at all, and the
 * gate never becomes visible. Blocks routing/sidebar/capacity, all of which
 * hit endpoints the gate would otherwise reject anyway.
 *
 * Two ways through: the operator's access code, or a visitor's own LLM +
 * Serper keys (POST /api/runs accepts either — see api/access.py
 * authorizes_run). The second path is never verified up front — there is no
 * cheap way to check a BYOK key without spending a real call — so a bad key
 * only surfaces once a run actually fails, with the provider's own error. */


let sessionEndHandled = false;
let pendingAccountSignOut = null;
let exitingCredentials = false;

// A peer cannot abort accepted work to sign this tab out. The acknowledgement
// settles first; its finally consumes this exit before quota/view reads start.
function finishAccountSignOut() {
  if (!pendingAccountSignOut) return false;
  if (submitting || extracting || pendingResumes.size) return true;
  const options = pendingAccountSignOut;
  pendingAccountSignOut = null;
  void clearCredentials(options);
  return true;
}

api.onAccountSignOut?.(() => {
  if (exitingCredentials || (!accountMode && endedAccountEmail === null)) return;
  pendingAccountSignOut = { remote: true };
  finishAccountSignOut();
});
// Reauthentication may use the same account or another identity. Keep the
// paid paper in memory until that is known, even when storage is unavailable.
let endedAccountEmail = null;

function reconcileEndedComposer(email = null) {
  if (endedAccountEmail === null) return;
  if (email?.toLowerCase() !== endedAccountEmail) resetComposerForm();
  endedAccountEmail = null;
}

/* The stored session was refused before the page knew who is visiting: it
 * ended while no page was open. Any of the boot's early requests can be the
 * one that learns it, and api.js has removed the session by the time the
 * access check is read, so it is noted here, where the refusal is noticed.
 * decideAccess says it, once. The pages of an emailed link answer that link
 * and say nothing about a session; their address changes before the check. */
let endedBeforeBoot = false;
const signInEnded = () => endedBeforeBoot && Boolean(authConfig?.enabled);
const openedByEmail = location.pathname === "/verify" || location.pathname === "/reset";

/* Only api.js calls this, once for each session that ended. An error with the
 * code session_ended reaches its caller later, with the reply's body, and by
 * then the person may have signed in again: no caller may end that session. */
function handleSessionEnded() {
  if (pendingAccountSignOut || exitingCredentials) return;
  if (!accountMode && !openedByEmail) endedBeforeBoot = true;
  if (!accountMode || sessionEndHandled) return;
  sessionEndHandled = true;
  endedAccountEmail = accountEmail?.toLowerCase() ?? null;
  accountMode = false;
  accountEmail = null;
  accountTrialLeft = 0;
  accountKeysSaved = false;
  setAccountMenu(false);
  $("#account-badge").hidden = true;
  paintVerifyNotice();
  paintTrialNote();
  toast(t("msg_session_ended"), "error");
  void showGate();
}

api.onSessionEnded?.(handleSessionEnded);

function applyAccountMode(me) {
  pendingAccountSignOut = null;
  reconcileEndedComposer(me.email);
  sessionEndHandled = false;
  accountGeneration++;
  receiptViewGeneration++;
  $("#paid-receipt-results").innerHTML = "";
  invalidateSidebar();
  accountMode = true;
  accountEmail = me.email;
  accountPendingEmail = me.pending_email ?? null;
  api.setAccessCode(null);
  // Whether the account's keys are saved with it: then nothing asks for
  // keys, on this device or any other, and its requests carry none.
  accountKeysSaved = me.keys_saved === true;
  byokMode = Boolean(api.getByok());
  $("#byok-badge").hidden = true;
  $("#code-badge").hidden = true;
  paintAccountIdentity();
  setAccountMenu(false);
  $("#account-console").hidden = me.admin !== true;
  $("#account-badge").hidden = false;
  accountVerified = me.verified !== false;
  accountNotify = me.notify_done === true;
  accountAdmin = me.admin === true;
  accountTrialLeft = Number.isInteger(me.trial_runs_left) ? me.trial_runs_left : 0;
  paintVerifyNotice();
  paintTrialNote();
  // The slots line is an administrator's; who that is has just been learned.
  paintCapacityLabel();
  hidePlan();
  refreshQuota();
  reconcileComposerDraft();
}

// Keep the sidebar and start-page verify notices mutually exclusive via `hidden`,
// so the off-screen copy is absent from both layout and the accessibility tree (#1384).
function paintVerifyNotice() {
  const show = accountMode && !accountVerified;
  const onSidebar = sidebarOnScreen();
  const text = show ? t("verify_notice").replace("{email}", () => accountEmail ?? "") : "";
  for (const slot of VERIFY_NOTICES) {
    const notice = $(slot.root);
    if (!notice) continue;
    const active = show && (slot.inSidebar ? onSidebar : !onSidebar);
    notice.hidden = !active;
    const textEl = $(slot.text);
    if (textEl) textEl.textContent = text;
    const correctEl = $(slot.correct);
    if (correctEl) correctEl.hidden = !active || !authConfig?.notices;
  }
}

// Update the existing identity without resetting the composer, keys or history.
// Changing an address invalidates older requests even though the session survives.
function syncAccountEmail(me) {
  if (typeof me?.email !== "string") return;
  if (me.email !== accountEmail) accountGeneration++;
  accountEmail = me.email;
  accountPendingEmail = me.pending_email ?? null;
  accountVerified = me.verified !== false;
  accountAdmin = me.admin === true;
  accountNotify = me.notify_done === true;
  if (typeof me.keys_saved === "boolean") accountKeysSaved = me.keys_saved;
  $("#account-console").hidden = !accountAdmin;
  paintAccountIdentity();
  paintVerifyNotice();
  applyProvenTrial(me);
  paintCapacityLabel();
  $("#account-settings-email").textContent = t("account_badge").replace("{email}", () => accountEmail);
  $("#settings-notify-hint").textContent = t("account_notify_hint").replace("{email}", () => accountEmail);
  $("#settings-email-row").hidden = accountVerified || !authConfig?.notices;
  saveComposerDraft();
}

/* The link in the email opens in another tab, or on another device, and this
 * page is not told: it went on refusing a start, and sending the reader to
 * look for another email, until it was reloaded (#1320). So the server is
 * asked again when the tab is shown (below) and before a refusal
 * (confirmVerified); a verified account is asked only if its stored session
 * changed while it was away. Neither check runs on a timer.
 * An answer only ever lifts the refusal. One that comes after the page has
 * learned as much, or after a sign-out or another sign-in, changes nothing. */
async function askVerified() {
  const generation = accountGeneration;
  let me;
  try {
    me = await api.me();
  } catch {
    return; // Not known to be verified: the page stays as it was.
  }
  if (generation !== accountGeneration || !accountMode || accountVerified) return;
  // Another tab may have corrected the address while this tab was away.
  // Do not keep displaying the old mailbox or carry its privilege flags over.
  if (me?.email !== accountEmail || me?.verified === true) syncAccountEmail(me);
}

// A trial waits for the address to be proven: what the account has now.
function applyProvenTrial(me) {
  accountTrialLeft = Number.isInteger(me.trial_runs_left) ? me.trial_runs_left : 0;
  paintTrialNote();
}

/* Whether what an unverified account pressed may go on. Says why not, unless
 * the account that pressed it is no longer the one signed in. */
async function confirmVerified() {
  const generation = accountGeneration;
  await askVerified();
  if (generation !== accountGeneration || !accountMode) return false;
  if (!accountVerified) toast(t("msg_email_unverified"), "error");
  return accountVerified;
}

let shownTabAsking = false;
document.addEventListener("visibilitychange", async () => {
  if (document.hidden || !accountMode || pendingAccountSignOut || shownTabAsking) return;
  if (accountVerified && !api.sessionChangedElsewhere?.()) return;
  shownTabAsking = true;
  await askVerified();
  shownTabAsking = false;
});

let resendingVerification = false;
async function sendVerificationAgain(button) {
  if (resendingVerification || button.disabled) return;
  resendingVerification = true;
  const buttons = new Set([button, ...VERIFY_NOTICES.map((slot) => $(slot.resend)).filter(Boolean)]);
  for (const control of buttons) control.disabled = true;
  // The form's message is what sent the reader to this button; it is dealt with now.
  if (button === $("#settings-email-resend")) $("#settings-email-error").hidden = true;
  const generation = accountGeneration;
  try {
    await api.resendVerification();
    if (generation !== accountGeneration || !accountMode) return;
    if (button === $("#settings-email-resend")) {
      $("#settings-email-status").textContent = t("verify_sent");
      $("#settings-email-status").hidden = false;
    }
    toast(t("verify_sent"), "success");
  } catch (err) {
    if (generation !== accountGeneration || !accountMode) return;
    if (err.code === "already_verified" || err.code === "email_changed") {
      try {
        const me = await api.me();
        if (generation !== accountGeneration || !accountMode) return;
        syncAccountEmail(me);
        if (accountVerified) toast(t("verify_done"), "success");
      } catch { /* no response proves nothing; keep the last known state */ }
    } else {
      toast(t(err.code === "verification_cooldown" ? "verify_cooldown" : "verify_failed"), "error");
    }
  } finally {
    resendingVerification = false;
    for (const control of buttons) control.disabled = false;
  }
}
for (const slot of VERIFY_NOTICES) {
  $(slot.resend)?.addEventListener("click", () => sendVerificationAgain($(slot.resend)));
}
$("#settings-email-resend").addEventListener("click", () => sendVerificationAgain($("#settings-email-resend")));

/* The page a verification link opens. The token is sent from here, by POST,
 * so a mail client or scanner fetching the link on the reader's behalf does
 * not verify anything. Returns the message to show once the page is up, or
 * called only for such a visit. The address is removed from the location
 * either way: a token in the URL bar is not something to bookmark. */
async function consumeVerificationLink() {
  const token = new URLSearchParams(location.search).get("token");
  try { history.replaceState({}, "", "/"); } catch { /* keep the URL; the token has been read */ }
  if (!token) return { key: "verify_invalid", variant: "error" };
  try {
    await api.verifyEmail(token);
  } catch (err) {
    if (err.code === "verification_expired") return { key: "verify_expired", variant: "error" };
    if (err.code === "verification_invalid") return { key: "verify_invalid", variant: "error" };
    return { retryable: true, token, err };
  }
  return { key: "verify_done", variant: "success" };
}

/* What came of a verification link, until the boot knows who is visiting.
 * With a session stored it is said at once, in a short message, which also
 * says that a topic typed before signing up is in another tab. Without one
 * it goes into the sign-in card, where it stays: many people open the link in
 * another browser than the one they signed up in, and a message that leaves by
 * itself left them on a page for newcomers. A stored session that the access
 * check then refuses is no session, so that visit gets the card as well. */
let linkResult = null;

function noteLinkResult(key, variant) {
  const stored = Boolean(api.getSessionToken());
  linkResult = { key: key === "verify_done" ? "verify_done_sign_in" : key, variant, said: stored };
  if (stored) toast(t(key === "verify_done" ? "verify_done_signed_in" : key), variant);
}

/* The result as showGate's options, once. Where there is no sign-in card to
 * put it in, it is a short message after all, and this returns null. */
function takeLinkResult({ card = Boolean(authConfig?.enabled) } = {}) {
  const result = linkResult;
  linkResult = null;
  if (!result) return null;
  if (card) return { noteKey: result.key, noteTone: result.variant };
  if (!result.said) toast(t(result.key), result.variant);
  return null;
}

function showEmailLinkMissing() {
  for (const id of ["#gate-form", "#byok-form", "#account-form", "#forgot-form", "#reset-form", "#account-settings", "#email-change-confirm"]) $(id).hidden = true;
  $("#landing").hidden = $("#workbench").hidden = true;
  $("#email-link-missing").hidden = false;
  $("#gate").hidden = false;
  $("#email-link-missing-title").focus();
}

/* Once an email-change link has a result, the page shows that and nothing of
 * what was asked: a new heading, one text and the way to the sign-in card.
 * With another account signed in here, the same link opens that account's
 * page. The keys go on the elements, so that a change of the interface
 * language (i18n.apply) writes the result again. */
function showEmailChangeResult(title, box, key, text = t(key)) {
  for (const part of ["address", "sessions", "submit", "home", "error", "status"]) {
    $(`#email-change-confirm-${part}`).hidden = true;
  }
  const heading = $("#email-change-confirm-title");
  heading.dataset.i18n = title;
  heading.textContent = t(title);
  if (key) box.dataset.i18n = key;
  box.textContent = text;
  box.hidden = false;
  $("#email-change-confirm-sign-in").hidden = false;
  heading.focus();
}

/* The page an email-change link opens (/email-change?token=…). Opening it
 * changes nothing: only the button confirms. */
async function showEmailChangeConfirmation() {
  const token = new URLSearchParams(location.search).get("token") || "";
  try { history.replaceState({}, "", "/email-change"); } catch { /* still usable without history */ }
  if (!token) { showEmailLinkMissing(); return; }
  for (const id of ["#gate-form", "#byok-form", "#account-form", "#forgot-form", "#reset-form", "#account-settings"]) $(id).hidden = true;
  $("#landing").hidden = $("#workbench").hidden = true;
  $("#email-change-confirm").hidden = false;
  $("#gate").hidden = false;
  const button = $("#email-change-confirm-submit");
  const error = $("#email-change-confirm-error");
  // The server refused the link itself. Being told to wait says nothing about it.
  const refused = (err) => err.status >= 400 && err.status < 500 && err.status !== 429;
  const showRefused = (err) => showEmailChangeResult("email_change_unusable_title", error, emailChangeErrorKey(err), emailChangeError(err));
  button.disabled = true;
  try {
    const preview = await api.previewEmailChange(token);
    $("#email-change-confirm-address").textContent = t("email_change_confirm_address").replace("{email}", () => preview.email);
    button.disabled = false;
  } catch (err) {
    if (refused(err)) { showRefused(err); return; }
    error.textContent = emailChangeError(err);
    error.hidden = false;
  }
  $("#email-change-confirm-title").focus();
  button.onclick = async () => {
    if (button.disabled) return;
    button.disabled = true;
    error.hidden = true;
    try {
      const result = await api.confirmEmailChange(token);
      showEmailChangeResult("email_change_done_title", $("#email-change-confirm-status"),
        result.notice_sent === false ? "email_change_done_mail" : "email_change_done");
      // The server revokes the target account's sessions. Keep any unrelated
      // local identity untouched; this page never signs into the target.
    } catch (err) {
      // Do not retry an uncertain mutation or ask a scanner to spend proof:
      // the button stays disabled, and goes away with every result.
      if (refused(err)) showRefused(err);
      else if (err.status === 429) {
        error.textContent = emailChangeError(err);
        error.hidden = false;
      } else showEmailChangeResult("email_change_unknown_title", error, "email_change_confirm_unknown");
    }
  };
}

/* The page a reset link opens (/reset?token=…). Only the token is read here;
 * the gate asks for the new password and posts both. The address leaves the
 * location at once, keeping /reset so a reload knows what the page was. */
function takeResetToken() {
  const token = new URLSearchParams(location.search).get("token") || "";
  try { history.replaceState({}, "", "/reset"); } catch { /* keep the URL; the token has been read */ }
  return token;
}

function applyByokMode() {
  reconcileEndedComposer();
  receiptViewGeneration++;
  $("#paid-receipt-results").innerHTML = "";
  invalidateSidebar();
  byokMode = true;
  api.setAccessCode(null);
  $("#byok-badge").hidden = false;
  hidePlan();
  refreshQuota();
  reconcileComposerDraft();
}

function showStorageNotice(key = "storage_unavailable") {
  const notice = $("#storage-notice");
  notice.dataset.i18n = key;
  notice.textContent = t(key);
  notice.hidden = false;
}

async function clearCredentials({ remote = false, deleted = false } = {}) {
  // A pending paid reply may carry the only link to accepted work. Do not
  // discard it, relabel it as the next identity, or abort a provider request
  // merely to make logout immediate. This guards logout's own reload, not a
  // browser refresh, close, crash or navigation outside this handler.
  if (submitting || extracting || pendingResumes.size) {
    if (remote || deleted) {
      pendingAccountSignOut = { remote, deleted };
      return;
    }
    toast(t("logout_wait_paid"), "error");
    return;
  }
  if (exitingCredentials) return;
  exitingCredentials = true;
  const wasAccount = accountMode;
  endedAccountEmail = null;
  endedBeforeBoot = false;
  // A verification result belongs to the visit that explicit sign-out ends.
  linkResult = null;
  receiptViewGeneration++;
  accountGeneration++;
  $("#paid-receipt-results").innerHTML = "";
  const receiptsCleared = api.clearReceiptJournal();
  // An explicit account exit forgets its tab warning too, after every paid
  // reply has settled. It must not block the next account in this document.
  if (wasAccount || remote || deleted) paidReceipts.acknowledge();
  invalidateSidebar();
  resetComposerForm();
  const byokCleared = api.setByok(null);
  // Keys saved with the account stay with the account. Nothing of them is
  // in this browser; a copy left by the earlier design is removed here too.
  const rememberedCleared = api.discardBrowserKeys();
  accountKeysSaved = false;
  const codeCleared = api.setAccessCode(null);
  if (wasAccount && !remote && !deleted) {
    // Best effort: the token is forgotten locally either way, and the server
    // expires it on its own schedule if this request is lost.
    try { await api.logout(); } catch { /* already out, or unreachable */ }
  }
  const sessionCleared = api.setSessionToken(null);
  if (!remote && (wasAccount || deleted)) api.announceAccountSignOut();
  if (byokCleared && codeCleared && sessionCleared && receiptsCleared && rememberedCleared) {
    // A clean sign-out starts over at the front door. On a deployment with
    // accounts that is the landing at "/"; reloading in place would reopen
    // the run or comparison just left, under the sign-in card. A code
    // deployment has no landing and reloads where it is, as it always did.
    if (!remote) {
      if (authConfig?.enabled) location.replace("/");
      else location.reload();
      exitingCredentials = false;
      return;
    }
  }
  // A peer exit, failed removal or different shared selection must not be
  // undone by reloading into stale/other credentials. End this document's
  // identity before offering its anonymous landing or explicit sign-in.
  stopFollowing();
  stopClock();
  activeRunId = null;
  byokMode = false;
  accountMode = false;
  accountEmail = null;
  accountTrialLeft = 0;
  paintTrialNote();
  $("#byok-badge").hidden = true;
  $("#code-badge").hidden = true;
  $("#account-badge").hidden = true;
  paintVerifyNotice();
  $("#pane-run").hidden = true;
  $("#pane-compose").hidden = true;
  // The run that was open must not stay named in the tab behind the gate.
  document.title = currentTitle();
  if (remote && authConfig?.enabled) {
    // Stay in this document: a newer account may already be stored while a
    // paid reply was draining. Reloading would silently adopt that account.
    $("#runlist").innerHTML = "";
    $("#toasts").innerHTML = "";
    $("#gate").hidden = true;
    $("#account-settings").hidden = true;
    $("#compare-dialog").close();
    for (const id of ["#byok-form", "#account-form", "#settings-password-form", "#settings-delete-form"]) $(id).reset();
    setAccountMenu(false);
    noteAccountActivity(null);
    if (capacityTimer) clearTimeout(capacityTimer);
    capacityTimer = null;
    try { history.replaceState({}, "", "/"); } catch { /* anonymous even if history is unavailable */ }
    exitingCredentials = false;
    void showLanding().then(finishBoot);
    return;
  }
  showStorageNotice((api.accessCodeClearConflict() || api.sessionClearConflict()) && byokCleared
    ? "storage_other_identity" : "storage_logout_incomplete");
  await showGate();
  exitingCredentials = false;
  showCompose();
}

async function exitCredentials() {
  return clearCredentials();
}

$("#byok-exit").addEventListener("click", exitCredentials);

// Mutually exclusive with applyByokMode(): shown only when a stored code is
// what got the visitor past the gate, never when the gate is off entirely
// (nothing to log out of then) and never alongside the BYOK badge.
function applyCodeMode() {
  reconcileEndedComposer();
  receiptViewGeneration++;
  $("#paid-receipt-results").innerHTML = "";
  invalidateSidebar();
  api.setByok(null);
  byokMode = false;
  $("#byok-badge").hidden = true;
  $("#code-badge").hidden = false;
  hidePlan();
  reconcileComposerDraft();
}

$("#code-exit").addEventListener("click", exitCredentials);
$("#account-exit").addEventListener("click", exitCredentials);

/* ── Account menu ──────────────────────────────────────────────────────
 * One button at the foot of the rail: the address's initial and the address.
 * It opens a menu with the whole address, the account's settings, its API
 * keys, the console for an administrator, and Sign out. Before 2026-11-15
 * these were one line of text: "Signed in as" with a cut-off address and
 * three small underlined links, in English whatever the interface was in
 * once the language had been changed after signing in.
 *
 * The menu follows the menu-button pattern: Enter, Space or a click opens
 * it, Down and Up open it on the first or last item, Down, Up, Home and End
 * move within it, Escape closes it and puts focus back on the button, Tab
 * closes it and moves on, and choosing an item or clicking elsewhere closes
 * it. */
const accountMenuButton = $("#account-menu-button");
const accountMenu = $("#account-menu");
const accountMenuItems = () => [...(accountMenu.querySelectorAll?.('[role="menuitem"]') ?? [])].filter((item) => !item.hidden);

/** Which item a key moves to in the open menu, or null when the key is not
 * one of the menu's. `index` is the focused item's, -1 when none is. */
function menuKeyTarget(key, index, count) {
  if (!Number.isInteger(count) || count < 1) return null;
  if (key === "ArrowDown") return index < 0 ? 0 : (index + 1) % count;
  if (key === "ArrowUp") return index < 0 ? count - 1 : (index - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return null;
}

/** The keys of a menu and its button: the account menu's, and those of More
 * on a run's page. `set(open, options)` opens or closes the menu. */
function menuKeydown(event, open, items, set) {
  if (event.key === "Escape") {
    if (!open) return;
    event.preventDefault();
    set(false, { returnFocus: true });
    return;
  }
  if (event.key === "Tab") { if (open) set(false); return; }
  // Closed, only Down and Up are the menu's: they open it on its first or last item.
  if (!open && event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  const target = menuKeyTarget(event.key, items.indexOf(document.activeElement), items.length);
  if (target === null) return;
  event.preventDefault();
  if (!open) set(true);
  items[target].focus();
}

function setAccountMenu(open, { focusItem = null, returnFocus = false } = {}) {
  accountMenu.hidden = !open;
  accountMenuButton.setAttribute("aria-expanded", String(open));
  if (open && focusItem !== null) accountMenuItems().at(focusItem)?.focus();
  if (!open && returnFocus) accountMenuButton.focus();
}

/* The address on the button and in the menu, its initial, and the button's
 * name for a screen reader. Painted again on a change of language: the name
 * is a sentence, and the old badge kept the language it was first drawn in. */
function paintAccountIdentity() {
  const email = accountEmail ?? "";
  $("#account-avatar").textContent = (email.match(/[\p{L}\p{N}]/u)?.[0] ?? "?").toUpperCase();
  $("#account-email").textContent = email;
  $("#account-menu-email").textContent = email;
  accountMenuButton.setAttribute("aria-label", t("account_menu_label").replace("{email}", () => email));
  accountMenuButton.title = email;   // the button ellipsizes a long address
}

accountMenuButton.addEventListener("click", () => setAccountMenu(accountMenu.hidden));
// One listener for the button and the menu together: a menu opened with a
// click leaves focus on the button, and Escape pressed there must close it
// too. (Listening on the menu alone, it did not: seen in a real browser.)
$("#account-badge").addEventListener("keydown", (event) =>
  menuKeydown(event, !accountMenu.hidden, accountMenuItems(), setAccountMenu));
// Choosing an item closes the menu; the item's own handler does the rest.
accountMenu.addEventListener("click", (event) => {
  if (event.target?.closest?.('[role="menuitem"]')) setAccountMenu(false);
});
document.addEventListener("click", (event) => {
  if (!accountMenu.hidden && !$("#account-badge").contains?.(event.target)) setAccountMenu(false);
});
/* The key form covers the page and the page behind it is inert, so it is a
 * dialog, named by its heading, for as long as it is shown. The gate's other
 * forms are not marked. */
function markKeyDialog() {
  const gate = $("#gate");
  const shown = !gate.hidden && !$("#byok-form").hidden;
  for (const [name, value] of [["role", "dialog"], ["aria-modal", "true"], ["aria-labelledby", "byok-title"]]) {
    if (shown) gate.setAttribute(name, value);
    else gate.removeAttribute(name);
  }
}

/* Where focus goes when the key form closes: the control that opened it, or
 * the page's content when it opened by itself or that control is gone. The
 * account menu has closed over its item by then, so its button stands in, and
 * on a phone with the rail closed too, the button that opens the rail.
 *
 * In a task of its own: whoever was waiting for the form goes on first. By
 * then the page is no longer inert, a run button that a submission had
 * disabled can take focus again, and focus the page has put somewhere itself
 * (the topic after a boot, a run just opened) is left where it is. */
function focusAfterKeyForm(opener) {
  setTimeout(() => {
    const gate = $("#gate"), at = document.activeElement;
    if (!gate.hidden || (at && at !== document.body && !gate.contains(at))) return;
    const inMenu = Boolean(opener) && accountMenu.contains(opener);
    for (const control of [...(inMenu ? [accountMenuButton, $("#mobile-menu")] : [opener]), $("#main")]) {
      if (!control) continue;
      control.focus();
      if (document.activeElement === control) return;
    }
  }, 0);
}

// What "Add keys later" does, when it may be done now; set by showGate.
let leaveKeyForm = () => {};
// On the document: a click on the card's own text leaves focus on no control.
document.addEventListener("keydown", (event) => {
  // Escape while composing (an IME) belongs to the composition, as Enter does (isPlainEnter).
  if (event.key !== "Escape" || event.isComposing || event.keyCode === 229) return;
  if ($("#gate").hidden || $("#byok-form").hidden) return;
  // The press is the form's: the phone menu that may be open under it stays.
  event.stopImmediatePropagation();
  leaveKeyForm();
});

// Change or add keys without signing out; the account's history stays.
const openKeyForm = async (reason = null) => {
  if (submitting || extracting) return;
  // The button pressed. Not every browser focuses a button that is clicked.
  const opener = reason?.currentTarget ?? document.activeElement;
  // Click listeners pass a DOM Event as the first argument; only an explicit
  // reason object carries context from a failed run.
  const keyReason = reason && typeof reason.kind === "string" ? reason : null;
  await showGate(null, { keysOnly: true, reason: keyReason, opener });
  paintTrialNote();     // keys may have been added, replaced or removed in there
  // ...and the model: the note beside "Resume" names the one a resume would use now.
  savedResumeModel = { runId: null, pending: null, known: false, model: null };
  if (lastActionFacts && !$("#run-resume-note").hidden) {
    paintResumeNote();
  }
};
$("#account-keys").addEventListener("click", openKeyForm);
$("#keys-needed-add").addEventListener("click", openKeyForm);
const openAccountSettings = () => {
  if (submitting || extracting || pendingResumes.size) return;
  showAccountSettings();
};
$("#account-manage").addEventListener("click", openAccountSettings);
const openEmailCorrection = () => {
  if (!accountMode || accountVerified || !authConfig?.notices || submitting || extracting || pendingResumes.size) return;
  showAccountSettings();
  $("#settings-email").focus();
};
for (const slot of VERIFY_NOTICES) {
  $(slot.correct)?.addEventListener("click", openEmailCorrection);
}
// From a run that is going: where the finish email is turned on.
$("#run-leave-notify").addEventListener("click", openAccountSettings);

/* "Download all my assessments", in the Account panel and again beside the
 * deletion. The state is kept out here because the panel can be closed and
 * opened again while the file is being made. `place` is the button pressed:
 * what is said about the download is said beside that one. */
const EXPORT_BUTTONS = ["#settings-export", "#settings-delete-export"];
let accountExport = { place: null, running: false, error: null };

function paintAccountExport() {
  for (const place of EXPORT_BUTTONS) {
    const here = accountExport.place === place;
    const status = $(`${place}-status`), error = $(`${place}-error`);
    $(place).disabled = accountExport.running;
    status.textContent = here && accountExport.running ? t("account_export_running") : "";
    status.hidden = !status.textContent;
    error.textContent = here && accountExport.error ? accountExport.error : "";
    error.hidden = !error.textContent;
  }
}

function accountExportError(err) {
  const key = {
    export_running: "account_export_already", export_busy: "account_export_busy",
    rate_limited: "msg_rate_limited", session_ended: "msg_session_ended", network_unreachable: "msg_network",
  }[err.code];
  return t(key ?? "account_export_failed");
}

async function downloadAccount(place) {
  if (accountExport.running) return;
  const generation = accountGeneration;
  accountExport = { place, running: true, error: null };
  paintAccountExport();
  let file = null, error = null;
  try {
    file = await api.exportAccount();
  } catch (err) {
    error = accountExportError(err);
  }
  // Signed out meanwhile: the file belongs to nobody who is here now.
  if (generation !== accountGeneration) { file = null; error = null; }
  accountExport = { place, running: false, error };
  paintAccountExport();
  if (file) {
    saveBlob(file.blob, file.filename);
    toast(t("account_export_done"), "success");
  } else if (error && ($("#gate").hidden || $("#account-settings").hidden)) {
    toast(error, "error");
  }
}

for (const place of EXPORT_BUTTONS) $(place).addEventListener("click", () => downloadAccount(place));

/* Account self-service: change the password, or delete the account with
 * everything recorded under it. Shown on the gate card because it is the
 * same kind of moment: the page stops and asks who you are again. Both
 * actions send the password; the server refuses a session alone. */
let correctingEmail = false;
let changingEmail = false;
let emailChangeGeneration = 0;
let emailChangePanel = 0;

function emailChangeErrorKey(err) {
  return {
    invalid_credentials: "account_error_current", invalid_email: "account_error_email",
    email_taken: "email_taken_other", email_unchanged: "email_change_same",
    weak_password: "email_correct_password", locked: "account_error_locked", invite_required: "email_change_invite",
    email_change_limit: "email_change_limit", email_link_limit: "email_change_link_limit",
    verification_cooldown: "email_change_wait", email_change_unverified: "email_change_unverified",
    email_change_missing: "email_change_missing", email_change_invalid: "email_change_invalid",
    email_change_expired: "email_change_expired", mail_unavailable: "verify_failed",
  }[err.code];
}

function emailChangeError(err) {
  const key = emailChangeErrorKey(err);
  return key ? t(key).replace("{seconds}", String(err.retryAfter ?? 60)) : errorText(err);
}

function paintPendingEmail() {
  $("#settings-change-row").hidden = !accountMode || !accountVerified || !authConfig?.notices;
  $("#settings-change-admin").hidden = !accountAdmin;
  $("#settings-change-pending").hidden = !accountPendingEmail;
  $("#settings-change-pending-text").textContent = accountPendingEmail
    ? t("email_change_pending").replace("{email}", () => accountPendingEmail) : "";
  for (const id of ["submit", "resend", "cancel"]) $("#settings-change-" + id).disabled = changingEmail;
}

function setupEmailChange() {
  const generation = accountGeneration;
  const panelGeneration = ++emailChangePanel;
  const readGeneration = emailChangeGeneration;
  const current = () => generation === accountGeneration && panelGeneration === emailChangePanel && accountMode;
  const status = $("#settings-change-status"), error = $("#settings-change-error");
  $("#settings-change-form").reset();
  $("#settings-change-invite-row").hidden = true;
  status.hidden = error.hidden = true;
  paintPendingEmail();
  if (accountVerified && authConfig?.notices && !changingEmail) {
    api.me().then((me) => {
      if (!current() || changingEmail || readGeneration !== emailChangeGeneration) return;
      syncAccountEmail(me);
      paintPendingEmail();
    }).catch(() => {});
  }
  const mutate = async (action) => {
    if (!current() || changingEmail) return;
    changingEmail = true;
    // Invalidate the opening read before it can repaint an older pending state.
    const requestGeneration = ++emailChangeGeneration;
    const accepted = () => current() && requestGeneration === emailChangeGeneration;
    paintPendingEmail();
    status.hidden = error.hidden = true;
    try {
      const sent = action();
      $("#settings-change-password").value = $("#settings-change-invite").value = "";
      const me = await sent;
      if (!accepted()) return;
      if (me) syncAccountEmail(me);
      else accountPendingEmail = null;
      status.textContent = t(!me ? "email_change_dropped"
        : me.verification_sent === false || me.notice_sent === false ? "email_change_mail" : "email_change_sent");
      status.hidden = false;
    } catch (err) {
      if (!accepted()) return;
      if (err.code === "invite_required") $("#settings-change-invite-row").hidden = false;
      error.textContent = emailChangeError(err);
      if (!err.status) {
        error.textContent = t("email_change_unknown");
        try {
          const me = await api.me();
          if (!accepted()) return;
          syncAccountEmail(me);
        } catch { /* an unknown outcome never automatically repeats the mutation */ }
      }
      error.hidden = false;
    } finally {
      changingEmail = false;
      paintPendingEmail();
      // A panel reopened while this request was out skipped its initial
      // read. Reconcile that panel without erasing anything typed into it.
      if (!current() && accountMode && !$("#account-settings").hidden) {
        const panel = emailChangePanel, read = emailChangeGeneration, identity = accountGeneration;
        api.me().then((me) => {
          if (identity !== accountGeneration || panel !== emailChangePanel || read !== emailChangeGeneration || changingEmail) return;
          syncAccountEmail(me);
          paintPendingEmail();
        }).catch(() => {});
      }
    }
  };
  const run = async (action) => {
    if (!current() || changingEmail) return;
    await mutate(action);
  };
  $("#settings-change-form").onsubmit = (event) => {
    event.preventDefault();
    return run(() => api.requestEmailChange($("#settings-change-email").value, $("#settings-change-password").value,
      $("#settings-change-invite").value || null));
  };
  $("#settings-change-resend").onclick = () => run(api.resendEmailChange);
  $("#settings-change-cancel").onclick = () => run(api.cancelEmailChange);
}

function showAccountSettings() {
  const gate = $("#gate");
  const panel = $("#account-settings");
  const passwordForm = $("#settings-password-form");
  const deleteForm = $("#settings-delete-form");
  const passwordError = $("#settings-password-error");
  const deleteError = $("#settings-delete-error");
  for (const id of ["#gate-form", "#byok-form", "#account-form", "#forgot-form", "#reset-form"]) $(id).hidden = true;
  markKeyDialog();
  passwordForm.reset();
  deleteForm.reset();
  passwordError.hidden = true;
  deleteError.hidden = true;
  if (!accountExport.running) accountExport = { place: null, running: false, error: null };
  paintAccountExport();
  $("#account-settings-email").textContent = t("account_badge").replace("{email}", accountEmail ?? "");
  panel.hidden = false;
  gate.hidden = false;
  // The heading, not a field: opening the panel is not asking to change the
  // password, and a cursor in "Current password" said it was.
  $("#account-settings-title").focus();

  const close = () => {
    panel.hidden = true;
    gate.hidden = true;
    // The gate's observer removes inert before focus can return to the workbench.
    Promise.resolve().then(() => {
      if (!gate.hidden) return;
      for (const control of [accountMenuButton, $("#mobile-menu"), $("#collapse-btn")]) {
        control.focus();
        if (document.activeElement === control) break;
      }
    });
  };
  const message = (err) => {
    const key = {
      invalid_credentials: "account_error_current", weak_password: "account_error_same",
      locked: "account_error_locked", active_runs: "account_error_active_runs",
    }[err.code];
    return key ? t(key) : errorText(err);
  };
  $("#settings-close").onclick = close;
  setupEmailChange();
  const emailForm = $("#settings-email-form");
  const emailError = $("#settings-email-error");
  const emailStatus = $("#settings-email-status");
  const emailSubmit = $("#settings-email-submit");
  const emailResend = $("#settings-email-resend");
  const emailGeneration = accountGeneration;
  $("#settings-email-row").hidden = accountVerified || !authConfig?.notices;
  emailForm.reset();
  $("#settings-email").value = accountEmail ?? "";
  emailResend.hidden = true;
  emailResend.disabled = false;
  emailError.hidden = emailStatus.hidden = true;
  emailSubmit.disabled = correctingEmail;
  // Reopening after a lost response reconciles with the surviving session.
  if (!accountVerified && authConfig?.notices) {
    api.me().then((me) => {
      if (emailGeneration !== accountGeneration || !accountMode || panel.hidden || correctingEmail) return;
      syncAccountEmail(me);
    }).catch(() => {});
  }
  emailForm.onsubmit = async (event) => {
    event.preventDefault();
    if (correctingEmail || !accountMode || accountVerified) return;
    correctingEmail = true;
    emailSubmit.disabled = true;
    emailResend.hidden = true;
    emailError.hidden = emailStatus.hidden = true;
    // Stop pre-correction verification/resend replies, including replies that
    // arrive before this POST settles, from proving the replacement mailbox.
    let generation = ++accountGeneration;
    try {
      const sent = api.correctEmail($("#settings-email").value, $("#settings-email-password").value);
      $("#settings-email-password").value = "";
      const me = await sent;
      if (generation !== accountGeneration || !accountMode) return;
      syncAccountEmail(me);
      generation = accountGeneration;
      $("#settings-email").value = accountEmail;
      emailStatus.textContent = t(me.verification_sent === false ? "email_correct_mail" : "email_correct_done");
      emailStatus.hidden = false;
      emailResend.hidden = me.verification_sent !== false;
    } catch (err) {
      if (generation !== accountGeneration || !accountMode) return;
      let key = {
        invalid_credentials: "account_error_current", invalid_email: "account_error_email",
        email_taken: "email_taken_other", email_unchanged: "email_correct_same",
        address_reserved: "email_correct_reserved", weak_password: "email_correct_password", locked: "account_error_locked",
        mail_unavailable: "verify_failed", email_change_limit: "email_correct_limit",
        // Not verify_cooldown: this form also has to say that the address was not changed.
        verification_cooldown: !err.retryAfter ? "email_correct_wait_minute"
          : err.retryAfter === 1 ? "email_correct_wait_one" : "email_correct_wait",
      }[err.code];
      // The message names Send again, so the button has to be there.
      if (err.code === "email_unchanged") emailResend.hidden = false;
      // A lost reply can follow a committed address change. Delivery failures
      // have a definitive 202 state and are handled above without another read.
      if (err.code === "already_verified" || !err.status) {
        key = "email_correct_unknown";
        try {
          const me = await api.me();
          if (generation !== accountGeneration || !accountMode) return;
          syncAccountEmail(me);
          generation = accountGeneration;
          emailResend.hidden = accountVerified;
          key = err.code === "already_verified" ? "verify_done" : "email_correct_checked";
          if (accountVerified) $("#account-settings-title").focus();
        } catch { /* keep the unknown result visible; never repeat the POST */ }
      }
      emailError.textContent = key ? t(key).replace("{seconds}", String(err.retryAfter)) : errorText(err);
      emailError.hidden = false;
    } finally {
      correctingEmail = false;
      // No correction can start while the shared lock is held. Also unlock
      // a panel reopened for another account while the old reply was pending.
      emailSubmit.disabled = false;
    }
  };

  // The notice switch: only where the deployment can send mail. Saved on
  // change, and put back if the server did not take it, so the box never
  // shows a state the account does not have.
  const notifyRow = $("#settings-notify-row");
  const notifyBox = $("#settings-notify");
  notifyRow.hidden = !authConfig?.notices;
  notifyBox.checked = accountNotify;
  notifyBox.disabled = false;
  $("#settings-notify-hint").textContent = t("account_notify_hint").replace("{email}", accountEmail ?? "");
  notifyBox.onchange = async () => {
    const wanted = notifyBox.checked;
    notifyBox.disabled = true;
    try {
      await api.setNotify(wanted);
      accountNotify = wanted;
      toast(t(wanted ? "account_notify_on" : "account_notify_off"), "success");
    } catch {
      notifyBox.checked = accountNotify;
      toast(t("account_notify_failed"), "error");
    } finally {
      notifyBox.disabled = false;
    }
  };

  passwordForm.onsubmit = async (e) => {
    e.preventDefault();
    const submit = $("#settings-password-submit");
    if (submit.disabled) return;
    submit.disabled = true;
    passwordError.hidden = true;
    try {
      await api.changePassword($("#settings-current-password").value, $("#settings-new-password").value);
      toast(t("account_password_changed"), "success");
      close();
    } catch (err) {
      passwordError.textContent = message(err);
      passwordError.hidden = false;
    } finally {
      submit.disabled = false;
    }
  };

  deleteForm.onsubmit = async (e) => {
    e.preventDefault();
    const submit = $("#settings-delete-submit");
    if (accountExport.running) {
      // Deleting reloads the page, and the copy being made would be lost with the account.
      deleteError.textContent = t("account_export_wait");
      deleteError.hidden = false;
      return;
    }
    if (submit.disabled || !confirm(t("account_delete_confirm"))) return;
    submit.disabled = true;
    deleteError.hidden = true;
    try {
      await api.deleteAccount($("#settings-delete-password").value);
    } catch (err) {
      // Whether a delete that got no answer took effect is unknown; "try again" would be a guess.
      deleteError.textContent = err.code === "network_unreachable" ? t("account_delete_unknown") : message(err);
      deleteError.hidden = false;
      submit.disabled = false;
      return;
    }
    // The account is gone server-side. Forget everything that named it here,
    // then start over as a visitor; a failed local removal still ends up at
    // the gate, because the stored token no longer opens anything.
    await clearCredentials({ deleted: true });
  };
}

/* ── Landing ───────────────────────────────────────────────────────────
 * What an anonymous visitor to "/" sees on a deployment with accounts: a
 * page about the product, with the sign-in card opening from its buttons,
 * instead of the empty workbench with that card already over it. Only
 * there: a stored session goes straight to the workbench; a deep link to a
 * run, a comparison or a verification page meets the card directly, since
 * whoever followed it came for that and not for an introduction; and a
 * deployment without accounts is invite-only by access code, so its
 * visitors already know what they were sent to. Resolves once the card has
 * let someone in, when the workbench takes over. */
/* An address a link can share: one run, or two side by side. */
function sharedPath() {
  return /^\/run\/[^/]+$/.test(location.pathname) || /^\/compare\/[^/]+\/[^/]+$/.test(location.pathname);
}

/* A visitor with no identity who followed a link to a run.
 *
 * "Copy link" hands the address to someone else, and the server has always
 * answered a run's reads to whoever holds its id (api/main.py, the gate's
 * exemption for /api/runs/{id}/...). The page did not: it put the sign-in
 * card in front of the report, so the person a link was for had to create
 * an account to read one. They read it now. What they are not given is
 * anything that belongs to an identity: no history, no composer, nothing
 * that changes the run. The bar is the way in, through the same card.
 *
 * `sessionEnded`: this browser had a session and the server refused it. The
 * report may be the reader's own, so the bar says that instead and offers only
 * "Sign in". It is shown even if the other notice was closed in this tab. */
let viewerSessionEnded = false;

function enterViewer({ sessionEnded = false } = {}) {
  viewerMode = true;
  viewerSessionEnded = sessionEnded;
  $("#workbench").dataset.viewer = "true";
  $("#viewer-bar").hidden = !sessionEnded && noticeWasHidden();
  paintViewerNote(false);
  $("#viewer-close").onclick = hideViewerNotice;
  $("#viewer-create").hidden = sessionEnded || !authConfig?.signup_open;
  $("#viewer-sign-in").hidden = false;
  $("#viewer-sign-in").className = `btn btn--${sessionEnded ? "primary" : "secondary"}`;
  let opening = false;
  const open = (creating) => async () => {
    if (opening) return;
    opening = true;
    try {
      // "back" is the card put down again: the report stays, the bar too.
      if (await showGate(null, { creating, back: true }) !== "back") leaveViewer();
    } finally {
      opening = false;
    }
  };
  $("#viewer-create").onclick = open(true);
  $("#viewer-sign-in").onclick = open(false);
}

/* The end of a shared report, for whoever has just read it: a way to one of
 * their own, as a sample ends (samples.js nextStep). The bar may be closed by
 * then. Its button is the bar's, so the report stays open behind the card. */
function viewerNextStep() {
  const way = authConfig?.signup_open ? "create" : "sign_in";
  const block = document.createElement("aside");
  block.className = "viewer-next";
  const text = document.createElement("p");
  text.className = "viewer-next__text";
  text.textContent = t("viewer_next");
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn btn--primary";
  button.textContent = t(`viewer_${way}`);
  button.onclick = $(way === "create" ? "#viewer-create" : "#viewer-sign-in").onclick;
  block.append(text, button);
  return block;
}

/* The reader closed the bar: it stays closed until the tab does, or for this
 * page only where sessionStorage refuses. */
const NOTICE_HIDDEN_KEY = "viewer-notice-hidden";
let viewerNoticeHidden = false;
function noticeWasHidden() {
  try { viewerNoticeHidden ||= sessionStorage.getItem(NOTICE_HIDDEN_KEY) === "1"; }
  catch { /* this page's choice only */ }
  return viewerNoticeHidden;
}

function hideViewerNotice() {
  viewerNoticeHidden = true;
  try { sessionStorage.setItem(NOTICE_HIDDEN_KEY, "1"); }
  catch { /* this page's choice only */ }
  $("#viewer-bar").hidden = true;
  // The button went with the bar; the reader stays where they were reading.
  $("#main").focus({ preventScroll: true });
}

/* Signed in from the bar: the reader is a user of this deployment now. */
function leaveViewer() {
  viewerMode = false;
  $("#workbench").dataset.viewer = "false";
  $("#viewer-bar").hidden = true;
  routeFromLocation();
  refreshSidebar();
}

function workbenchShowing() {
  return !$("#workbench").hidden;
}

function landingWanted() {
  return Boolean(authConfig?.enabled) && (location.pathname === "/" || location.pathname === "/zh");
}

/* The landing on screen, with everything on it that no access check decides:
 * the samples, the scorecard, the retention line. Called once per visit,
 * either before the check answers (ensureAccess) or when it has (showLanding).
 *
 * Until the check answers, the page cannot open the sign-in card: it does not
 * know yet whether this deployment takes new accounts, or has accounts at all.
 * A button pressed in that moment is kept (the last one wins) and showLanding
 * acts on it, once: it then gives the buttons their real handlers, and
 * nothing reads the kept press again. Where the answer takes the landing
 * away instead, showLanding never runs and the press is never read at all. */
let landingPainted = false;
let landingPress = null;   // true: create account, false: sign in

function paintLanding() {
  $("#landing").hidden = false;
  $("#workbench").hidden = true;
  if (landingPainted) return;
  landingPainted = true;
  // The sidebar's language select is hidden with the workbench; this one
  // drives it, so every listener on the original still runs.
  const lang = $("#landing-lang");
  lang.value = i18n.language();
  lang.onchange = () => {
    langSelect.value = lang.value;
    langSelect.dispatchEvent(new Event("change"));
  };
  // The box above them takes its topic along, whichever of the three is
  // pressed; an empty box forgets what the box kept (keepLandingTopic).
  $("#landing-create").onclick = () => { keepLandingTopic(); landingPress = true; };
  $("#landing-sign-in").onclick = () => { keepLandingTopic(); landingPress = false; };
  $("#landing-sign-in-top").onclick = () => { keepLandingTopic(); landingPress = false; };
  // Before the check answers, the box's press is kept as a button's is, and
  // the topic waits in the tab for the form.
  $("#landing-ask").onsubmit = (event) => {
    if (pressLandingAsk(event)) landingPress = true;
  };
  $("#landing-topic").oninput = () => {
    // Any edit answers the note about an address; a topic still too short keeps its own.
    if ($("#landing-ask-short").dataset.i18n !== "topic_too_short"
      || landingTopicProblem() !== "topic_too_short") paintLandingTopicNote(null);
  };
  // After a reload the box is empty while the tab still holds its topic, and
  // an empty box forgets it. A link's topic stays out of the box.
  if (formLink?.origin === LANDING_ORIGIN) $("#landing-topic").value = formLink.topic;
  $("#landing-keys-link").onclick = openLandingKeyGuide;
  paintLandingSamples();
  paintLandingRetention();
  paintLandingPreview();
}

/* The link under the buttons: the key guide is folded and far down the page,
 * so it is opened, brought into view and given the focus. The address stays
 * "/": a fragment in it would run the popstate route behind the landing. */
function openLandingKeyGuide(event) {
  event.preventDefault();
  const guide = $("#landing-key-guide");
  guide.open = true;
  guide.scrollIntoView({ block: "start" });
  $("#landing-key-guide summary").focus({ preventScroll: true });
}

/* The screenshot of a finished assessment, further down the landing: the
 * sample run with a decision context (perovskite-silicon-tandem), at its
 * decision conclusion, as that sample's page shows it. Until 2026-11-21 it
 * was the glucose-monitoring sample's brief and scorecard: the same sample,
 * and the same scorecard, as the card beside the pitch, and no decision
 * conclusion anywhere on the landing. One file for each theme,
 * width and interface language (web/static/landing/), so the capture is in
 * the theme the visitor reads in and legible at a phone's width: the single
 * dark, 900 px picture this page had until 2026-11-13 was neither.
 *
 * The markup names no file. The pair for the theme and language in use is
 * named here, once the access check has said the landing stays (showLanding):
 * the picture is below the first screen, so nothing is seen later for it,
 * and a deployment that puts the landing away again never asks for it. The
 * browser takes the phone's file at a phone's width (the <source>'s media).
 * Each file's size in pixels is given with it, so the page under the picture
 * does not move when it arrives; tests/test_landing_page.py reads the sizes
 * back from the files. */
const LANDING_SHOT_SIZES = {
  en: { desktop: [1744, 836], phone: [764, 1416] },
  zh: { desktop: [1744, 836], phone: [764, 1336] },
};
let landingShotShown = false;

function themeInUse() {
  const chosen = document.documentElement?.dataset?.theme;
  if (chosen === "light" || chosen === "dark") return chosen;
  const system = typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: dark)");
  return system?.matches ? "dark" : "light";
}

function paintLandingShot() {
  landingShotShown = true;
  const picture = $("#landing-shot");
  const narrow = $("#landing-shot-phone");
  const language = i18n.language() === "Simplified Chinese" ? "zh" : "en";
  const theme = themeInUse();
  const file = (size) => `/static/landing/decision-conclusion-${size}-${theme}-${language}.png`;
  const sized = (node, [width, height]) => { node.width = width; node.height = height; };
  sized(narrow, LANDING_SHOT_SIZES[language].phone);
  sized(picture, LANDING_SHOT_SIZES[language].desktop);
  if (narrow.srcset !== file("phone")) narrow.srcset = file("phone");
  if (picture.dataset.file !== file("desktop")) {
    picture.dataset.file = file("desktop");
    picture.src = file("desktop");
  }
  picture.alt = t("landing_shot_alt");
}

/* The landing put away: for a visit the access check turned out to let in
 * or to send to the code card, and for one that signed in from it. The
 * scorecard it drew goes with it. Left in the document, hidden, it was a
 * second ".scorecard" beside the one a run's page draws (the browser smoke
 * met exactly that), and nobody can look at it again in this document. */
function leaveLanding() {
  $("#landing").hidden = true;
  $("#landing-preview").innerHTML = "";
}

async function showLanding() {
  const landing = $("#landing");
  const workbench = $("#workbench");
  paintLanding();
  paintLandingShot();
  // The system's theme may change while the page is open (a scheduled dark
  // mode): the capture follows it, as the page around it does.
  if (typeof window !== "undefined") {
    window.matchMedia?.("(prefers-color-scheme: dark)")?.addEventListener?.("change", paintLandingShot);
  }
  // So may the reader's own choice, with the theme button in the menu above,
  // which writes it to <html data-theme>: the capture follows that too.
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(paintLandingShot).observe(document.documentElement,
      { attributes: true, attributeFilter: ["data-theme"] });
  }
  // Without sign-up the button would only ever fail; sign-in stands alone.
  $("#landing-create").hidden = !authConfig?.signup_open;
  // Said only where the deployment pays for a newcomer's first assessment.
  $("#landing-trial").hidden = !(authConfig?.trial_runs > 0);
  // The line on the two keys to bring gives way to it there.
  $("#landing-keys").hidden = authConfig?.trial_runs > 0;
  // ...and there the three steps to two keys are for the assessments after
  // it: without this line they would read as needed before the free one.
  $("#landing-key-guide-trial").hidden = !(authConfig?.trial_runs > 0);
  let opening = false;
  await new Promise((resolve) => {
    const open = (creating, note = {}) => async () => {
      if (opening) return;
      opening = true;
      try {
        // "back" is the card put down again: the landing stays, buttons live.
        if (await showGate(null, { creating, back: true, ...note }) !== "back") resolve();
      } finally {
        opening = false;
      }
    };
    // Each of the three takes the topic in the box along too, and the box's
    // own button and Enter open the card for a new account.
    const pressed = (creating) => () => { keepLandingTopic(); return open(creating)(); };
    $("#landing-create").onclick = pressed(true);
    $("#landing-sign-in").onclick = pressed(false);
    $("#landing-sign-in-top").onclick = pressed(false);
    $("#landing-ask").onsubmit = (event) => {
      if (!pressLandingAsk(event)) return undefined;
      return pressed(true)();
    };
    // A link from elsewhere on the site that names the form it wants: the
    // sample reader's "Create account" and "Sign in". The fragment is taken
    // off the address so that Back, or a reload, does not open the form
    // again. A deployment that takes no new accounts shows the sign-in for
    // either: showGate opens its create mode only where sign-up is open.
    const named = { "#create-account": true, "#sign-in": false }[location.hash];
    if (named !== undefined) {
      try { history.replaceState({}, "", location.pathname); } catch { /* the form still opens */ }
    }
    // A button pressed while the check was out is the later wish of the two.
    const wanted = landingPress ?? named;
    const fromLink = takeLinkResult();
    // Someone whose session ended has an account: the sign-in, and why.
    // So has someone who opened a verification link.
    if (fromLink) open(false, fromLink)();
    else if (signInEnded()) open(false, { noteKey: "msg_session_ended" })();
    else if (wanted !== undefined) open(wanted)();
  });
  landing.hidden = true;
  workbench.hidden = false;
}

/* What a finished assessment looks like: the scorecard of one sample, drawn
 * by the function that draws a run's, from that sample's own scores. It was a
 * picture of a scorecard until 2026-11-13: 900 px wide and dark, so on a
 * phone its figures were a few pixels tall and in the light theme it was a
 * dark block. Drawn here it is text at the page's size in the page's theme.
 *
 * The sample is named, not "the first in the list": the caption under it
 * dates the run, and tests/test_landing_page.py holds the two together.
 * A scorecard that cannot be read leaves one quiet line and nothing else;
 * the sample list under it does not depend on this request. */
const LANDING_PREVIEW_SAMPLE = "continuous-glucose-monitoring";
// The scores as read, kept so a change of language draws the card again
// without asking again (drawLandingPreview): undefined while they are on
// their way, null when they could not be read.
let landingScores;
// Until they arrive the frame holds this card, unseen (landing.css), so it is
// as high as the card to come at every width and in both languages. These are
// the sample's figures: tests/test_landing_page.py holds them to its file.
const LANDING_PREVIEW_SHAPE = {
  overall_score: 74, trl_score: 9, mrl_score: 9, patent_strength: 2, market_accessibility: 3.5,
  evidence_confidence: 4, trl_label: "TRL 9 (actual system proven in operational environment)",
};

async function paintLandingPreview() {
  drawLandingPreview();
  try {
    landingScores = await api.sampleScores(LANDING_PREVIEW_SAMPLE);
  } catch {
    landingScores = null;  // unread, the note drawn below says so; never an error on the page
  }
  // The landing may have been put away while the scores were on their way.
  if ($("#landing").hidden) return;
  drawLandingPreview();
}

/* The card's words are the interface's ("Strong", "Technology readiness"...),
 * so it is drawn again when the language changes. Until 2026-11-21 it was
 * drawn once, and a visitor who switched the landing to Chinese read it in
 * English until a reload. */
function drawLandingPreview() {
  const frame = $("#landing-preview");
  const note = $("#landing-preview-note");
  const waiting = landingScores === undefined;
  const scores = waiting ? LANDING_PREVIEW_SHAPE : landingScores;
  let card = null;
  try {
    if (scores) card = result.renderScoreSummary(scores);
  } catch { /* undrawable, the note below says so */ }
  frame.innerHTML = "";
  if (card) frame.append(card);
  // "loading" keeps the card unseen; "missing" gives its place up.
  frame.dataset.state = waiting ? "loading" : card ? "shown" : "missing";
  note.hidden = waiting || Boolean(card);
}

/* The finished reports a visitor can read before signing in, by their real
 * titles. /api/samples needs no credentials and reads no deployment state.
 * Titles are placed as text; a slug becomes a path only when it has the
 * shape the server's allowlist uses. Failure leaves the "all samples"
 * link, which stands on its own. */
let landingSamples = null;   // the list as read, kept so a change of language redraws it without asking again
async function paintLandingSamples() {
  $("#landing-sample-list").innerHTML = "";
  let samples;
  try { samples = await api.listSamples(); } catch { return; }
  if (!Array.isArray(samples)) return;
  landingSamples = samples;
  drawLandingSamples();
}

/* What the landing draws itself rather than i18n.apply(), drawn again in the
 * language just chosen from what was already read: nothing is asked for
 * again. A scorecard still on its way is drawn when it arrives, and a
 * landing that was put away is not drawn into. */
function drawLandingInLanguage() {
  drawLandingSamples();
  if ($("#landing").hidden) return;
  drawLandingPreview();
  drawLandingRetention();
}

/* The names, the facts beside them and the order (result.js samplesInOrder)
 * follow the reader's language, so they are drawn again when it changes.
 * Until 2026-11-15 they were drawn once, and a visitor who switched language
 * on the landing kept the list in the language the page had loaded in. */
function drawLandingSamples() {
  if (!landingSamples) return;
  const list = $("#landing-sample-list");
  list.innerHTML = "";
  for (const sample of result.samplesInOrder(landingSamples).slice(0, 5)) {
    if (typeof sample?.slug !== "string" || !/^[a-z0-9-]+$/.test(sample.slug)) continue;
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = `/samples/${sample.slug}`;
    link.textContent = result.sampleTitle(sample);
    // What the sample reader's cards say too: the verdict, the readiness
    // level and the report's language, where the list carried them.
    const facts = result.sampleFacts(sample);
    const said = [facts.verdict, facts.trl, facts.language].filter(Boolean).join(" · ");
    if (said) {
      const note = document.createElement("span");
      note.className = "landing__sample-facts";
      note.textContent = said;
      if (facts.tone) note.dataset.tone = facts.tone;
      link.append(note);
    }
    // The sample whose report states a conclusion for a decision-maker says
    // so here, as its card on /samples does: until 2026-11-21 it was not in
    // this list at all, and nothing on the landing showed a conclusion.
    if (facts.decision) {
      const tag = document.createElement("span");
      tag.className = "landing__sample-decision";
      tag.textContent = facts.decision;
      link.append(tag);
    }
    item.append(link);
    list.append(item);
  }
  drawLandingCaption();
}

/* The caption under the scorecard names the sample it is, by its title in
 * the list, and links to it as the list does. Until #883 it said only
 * "A real run from November 2026", under a list that starts with another
 * report, and opened nothing. Without that sample in the list, the caption
 * is the markup's, put back by i18n.apply() on a change of language. */
function drawLandingCaption() {
  const sample = landingSamples.find((entry) => entry?.slug === LANDING_PREVIEW_SAMPLE);
  if (!sample) return;
  const caption = $("#landing-figure-caption");
  const link = document.createElement("a");
  link.href = `/samples/${LANDING_PREVIEW_SAMPLE}`;
  link.textContent = result.sampleTitle(sample);
  const [before, after = ""] = t("landing_figure_caption_named").split("{title}");
  caption.innerHTML = "";
  caption.append(before, link, after);
}

/* How long this deployment keeps what a visitor hands it, said next to who
 * pays, in the landing's questions: this is the moment a visitor decides to
 * sign up. The key form said the same until 2026-11-18. Silent on failure:
 * /health is unauthenticated, and an unreachable server must not leave a
 * claim on screen that nothing has confirmed. No line beats a wrong one. */
let landingRetention;   // the reading's retention_days, kept for a change of language; undefined until read
async function paintLandingRetention() {
  try {
    const reading = await api.health();
    noteHealthFacts(reading);
    landingRetention = reading.retention_days ?? null;
  } catch {
    landingRetention = undefined;
  }
  drawLandingRetention();
}

/* Drawn again on a change of language, as the scorecard is: until 2026-11-21
 * the first answer under "How long is my data kept?" stayed in the language
 * the page had loaded in. */
function drawLandingRetention() {
  const node = $("#landing-retention");
  if (landingRetention === undefined) node.textContent = "";
  else node.textContent = landingRetention
    ? (landingRetention === 1 ? t("byok_retention_one") : t("byok_retention").replace("{days}", landingRetention))
    : t("byok_retention_forever");
}

/* Whether this visit could end on the landing: at its address, with nothing
 * stored that would sign the visit in. Decided before the access check, so
 * the workbench is not painted for the length of one request and then
 * replaced by a page about it; a visitor the check does let in sees the
 * workbench one request later, exactly as before. Keys in this tab are a
 * third way in and are asked about separately (keysStored), because they
 * decide whether the landing may be shown early, not whether the workbench
 * is held back. */
function mayLand() {
  return (location.pathname === "/" || location.pathname === "/zh") && !api.getSessionToken() && !api.getAccessCode();
}

/* Keys saved in this tab boot without a request and without a sign-in, so a
 * landing painted first would ask such a visitor to sign in and then vanish.
 * Keys that cannot be read go to the card that says so. Either way: stored. */
function keysStored() {
  try { return api.getByok() !== null; } catch { return true; }
}

/* Until 2026-11-13 the landing waited for the access check, and an anonymous
 * visit to / was an empty page until it answered: 1.4 s to the first paint
 * from Sydney, longer from further away. Nothing stored means the check can
 * only say one of three things: this deployment has accounts (the landing
 * stays), it has none and is open (the workbench), or it has none and takes
 * codes (the card). The first is what the public deployment says, so the
 * landing is shown at once and put away again for the other two.
 *
 * No stored identity is read or changed by this: the check, its 401 and what
 * each may clear are api.js's, untouched (docs/results-2026-09-08-browser-
 * access-identity.md). */
async function ensureAccess() {
  if (mayLand()) {
    $("#workbench").hidden = true;
    if (!keysStored()) paintLanding();
  }
  try {
    await decideAccess();
  } finally {
    identityKnown();
    leaveLanding();
    if (bootFailure) paintBootFailure(bootFailure);
    else if ($("#email-link-missing").hidden) $("#workbench").hidden = false;
  }
}

/* The rail's foot holds a placeholder (index.html #identity-loading) until the
 * boot knows who is visiting: an account's badge, a code, keys, a reader or
 * nobody. Until 2026-11-28 the foot was empty for that time, and a signed-in
 * visitor saw a workbench with no account in it (tests/test_boot_loading.py). */
function identityKnown() {
  $("#identity-loading").hidden = true;
}

/* Reads sent beside the boot's access check, not after it, because their
 * answers do not depend on its answer.
 *
 * A run's progress is a capability read: api/main.py answers it for whoever
 * holds the link, with the same headers the check is sent with, and says in
 * the reply whether this caller may change the run (viewer_can_modify). The
 * check decides only how the page around the run is drawn. So on /run/<id>
 * the first poll goes out now and openRun takes it as its first answer.
 *
 * The history's first page is asked with the stored session or code, the same
 * identity the check is asked with. Whether the reply is used is the check's
 * call: the rail is drawn only once the boot has decided, and sidebar.js drops
 * a prefetched reply whose credentials have changed since (prefetch). Keys
 * alone have no server history, and nothing stored has none either.
 *
 * Neither changes what the server checks: the requests are the ones the page
 * sent before, each with the headers it always had, only earlier. Measured on
 * main on 2026-11-28 with DevTools' Slow 4G, each saved a full round trip
 * (about 0.6 s) before the run or the history appeared. */
function startBootReads() {
  if (["/reset", "/verify", "/email-change"].includes(location.pathname)) return;
  // The address as routeFromLocation reads it, so openRun asks for the same id.
  const shared = location.pathname.match(/^\/run\/([^/]+)$/);
  if (shared) {
    const runId = shared[1];
    const reply = api.getProgress(runId, 0);
    // Unwatched until openRun takes it; its failure is the first poll's then.
    reply.catch(() => {});
    bootRun = { runId, reply };
  }
  let keysOnly = false;
  try { keysOnly = Boolean(api.getByok()); }
  catch { keysOnly = false; }
  if (api.getSessionToken() || (api.getAccessCode() && !keysOnly)) sidebar.prefetch();
}

/* The early read of this run, once: a second openRun of it polls afresh. */
function takeBootRun(runId) {
  const early = bootRun?.runId === runId ? bootRun.reply : null;
  bootRun = null;
  return early;
}

/* The boot's access check, ended without an answer about the visitor.
 *
 * A 401 is an answer: sign in. Three things are not. The request limiter
 * told this page to wait (429); nothing answered; or the server answered
 * with a failure of its own. Until 2026-11-18 the boot threw all three past
 * the page: the landing was put away, the workbench was shown to someone
 * nobody had let in, with no history and no account in it, and nothing was
 * said. Since the limiter counts what the access gate refuses (api/main.py,
 * _rate_limit), a visitor without an identity whose address is out of
 * budget meets exactly that.
 *
 * So the page says which it was, in its own words (a proxy's error body is
 * not a visitor's business), and offers the page again. Again means a
 * reload: the boot runs whole, and the files it is made of are not counted
 * by the limiter. Nothing is retried on a timer; the limiter adds five
 * requests a second, so the wait is the visitor's few seconds.
 *
 * Only what api.js reports as the server's answer or its absence is said
 * this way. An error without a status came from the page itself; it is
 * thrown as before, where a console shows it, not blamed on the server. */
let bootFailure = null;

function paintBootFailure(err) {
  const key = err.status === 429 ? "boot_failure_rate_limited"
    : err.code === "network_unreachable" ? "msg_network"
    : "boot_failure_server";
  $("#workbench").hidden = true;
  $("#boot-failure-title").textContent = t(err.titleKey ?? "boot_failure_title");
  $("#boot-failure-text").textContent = t(err.textKey ?? key);
  const retry = $("#boot-failure-retry");
  retry.disabled = false;
  retry.onclick = err.onRetry ?? (() => location.reload());
  $("#boot-failure").hidden = false;
  retry.focus();
  markBoot("failed");
}

function finishBoot() {
  if (bootFailure) return;
  if (location.pathname === "/email-change" || !$("#email-link-missing").hidden) { markBoot("ready"); return; }
  if (api.storageDegraded()) showStorageNotice();
  reconcileComposerDraft();
  routeFromLocation();
  refreshSidebar();
  refreshCapacity();
  scheduleCapacity();
  markBoot("ready");
}

async function decideAccess() {
  if (location.pathname === "/email-change") {
    await showEmailChangeConfirmation();
    return;
  }
  if (location.pathname === "/reset") {
    // The person holding the link has no password, so no session decides
    // anything here: the gate opens on the new-password form, and signs
    // them in with it afterwards. The sign-in configuration comes from its
    // own request, since the boot's access check is skipped. A deployment
    // without accounts has no such page and falls through to its usual boot.
    const token = takeResetToken();
    if (!token) {
      showEmailLinkMissing();
      return;
    }
    const openReset = async () => {
      authConfig = await api.authConfig();
      if (authConfig?.enabled) {
        $("#boot-failure").hidden = true;
        $("#workbench").hidden = false;
        await showGate(null, { reset: token });
        return true;
      }
      try { history.replaceState({}, "", "/"); } catch { /* keep the current URL */ }
      return false;
    };
    try {
      if (await openReset()) return;
    } catch (err) {
      bootFailure = {
        status: err?.status,
        code: err?.code,
        titleKey: "reset_load_failed_title",
        textKey: "reset_load_failed_text",
        onRetry: async () => {
          const retry = $("#boot-failure-retry");
          retry.disabled = true;
          try {
            const opened = await openReset();
            bootFailure = null;
            $("#boot-failure").hidden = true;
            if (!opened) await ensureAccess();
            finishBoot();
            if (opened) $("#reset-password").focus();
          } catch {
            retry.disabled = false;
            retry.focus();
          }
        },
      };
      return;
    }
  }
  if (location.pathname === "/verify") {
    // Noted before the boot below, which waits at the gate when nobody is
    // signed in here: the card it opens then holds the answer. With a session
    // stored, the boot reads the account's state after the token was spent,
    // so the notice is already gone when the page appears.
    const verified = await consumeVerificationLink();
    if (verified.retryable) {
      bootFailure = {
        status: verified.err?.status,
        code: verified.err?.code,
        titleKey: "verify_retry_title",
        textKey: "verify_retry_text",
        onRetry: async () => {
          const retry = $("#boot-failure-retry");
          retry.disabled = true;
          try {
            await api.verifyEmail(verified.token);
            bootFailure = null;
            $("#boot-failure").hidden = true;
            noteLinkResult("verify_done", "success");
            await ensureAccess();
            finishBoot();
          } catch (err) {
            if (err.code === "verification_expired" || err.code === "verification_invalid") {
              bootFailure = null;
              $("#boot-failure").hidden = true;
              noteLinkResult(err.code === "verification_expired" ? "verify_expired" : "verify_invalid_after_retry", "error");
              await ensureAccess();
              finishBoot();
              return;
            }
            retry.disabled = false;
            retry.focus();
          }
        },
      };
      return;
    }
    noteLinkResult(verified.key, verified.variant);
  }
  // Keys in this tab decide the visit without asking about accounts.
  if (!api.getSessionToken() && keysStored()) takeLinkResult({ card: false });
  try {
    // Keys alone boot without a request, as they always have. With a session
    // stored, the access check below decides instead; on a deployment with
    // accounts, a keys-only visitor learns to sign in at their first paid
    // request and reaches the gate through the account menu.
    if (api.getByok() && !api.getSessionToken()) {
      applyByokMode();
      return;
    }
  } catch (err) {
    if (err.code !== "invalid_byok") throw err;
    // Even a valid residual access code cannot choose a different payer for
    // a corrupted BYOK session. Only an explicit gate submission can do so.
    await showGate("invalid_byok");
    return;
  }
  try {
    // One boot request, carrying the stored code and session, answers
    // everything: whether the deployment is gated, whether this is an
    // account, and what the gate should offer if it is not. Bounded: the
    // page waits on its loading view for this answer, and a check that never
    // comes back ends in the boot notice rather than that view for ever.
    const access = await api.checkAccess(api.getAccessCode(), { timeoutMs: BOOT_READ_TIMEOUT_MS });
    planPreviewEnabled = access?.plan_preview === true;
    quotaEnabled = access?.daily_quota === true;
    authConfig = access?.accounts ?? null;
    if (access?.account) {
      applyAccountMode(access.account);
      // Not over a run or a comparison: a report is read without keys.
      if (sharedPath()) return;
      // Not for an account about to use its trial: the keys card would be the
      // first thing a newcomer sees, in front of the one run that needs none.
      if (!accountHasKeys() && !operatorPays() && !trialPays()) await showGate(null, { keysOnly: true });
      return;
    }
    if (api.getAccessCode()) applyCodeMode();
    refreshQuota();
    // Let in by an access code, or by a deployment that asks for nothing, but
    // signed in to no account: the card, over the workbench it can go back to.
    const fromLink = takeLinkResult();
    if (fromLink) await showGate(null, { back: true, ...fromLink });
    return;
  } catch (err) {
    if (err.status !== 401) {
      takeLinkResult({ card: false });
      if (typeof err?.status !== "number") throw err;
      bootFailure = err;
      return;
    }
    // The refusal says what the gate may offer; no second request needed.
    authConfig = err.body?.accounts ?? null;
  }
  // A shared run or comparison is read without an identity; everything
  // else on a gated deployment is the workbench, which needs one.
  if (sharedPath()) {
    enterViewer({ sessionEnded: signInEnded() });
    return;
  }
  if (landingWanted()) await showLanding();
  else {
    leaveLanding();
    await showGate(null, takeLinkResult() ?? {});
  }
}

/* Beside the invite code field: who gives out codes.
 *
 * The operator's contact is whatever they chose to publish on the privacy
 * page, an address or a sentence, so it is placed as text and never as
 * markup. It becomes a mail link only when it is plainly an address. With
 * no contact published, the line says what the access code form has always
 * said: ask whoever shared the link.
 */
function paintInviteHint(shown) {
  const hint = $("#account-invite-hint");
  hint.hidden = !shown;
  hint.innerHTML = "";
  if (!shown) return;
  const contact = typeof authConfig?.contact === "string" ? authConfig.contact.trim() : "";
  if (!contact) {
    hint.append(t("account_invite_hint_ask"));
    return;
  }
  const [before, after = ""] = t("account_invite_hint").split("{contact}");
  const address = /^[^\s@<>"']+@[^\s@<>"']+\.[^\s@<>"']+$/.test(contact);
  const who = document.createElement(address ? "a" : "span");
  who.textContent = contact;
  if (address) who.href = `mailto:${contact}`;
  hint.append(before, who, after);
}

/* What to tell an account about keys a provider did not accept, or null.
 *
 * Names the service, never quotes it: provider error text can repeat part of
 * the key. A model the provider does not list is reported the same way, since
 * a misspelt model name fails a run exactly as a wrong key does. */
const PROVIDER_NAMES = { deepseek: "DeepSeek", qwen: "Alibaba Model Studio", openai: "OpenAI", anthropic: "Anthropic" };
const SEARCH_NAMES = { tavily: "Tavily", serper: "Serper" };
/** What a check found wrong with a key set, one sentence each; none when the
 * providers accepted it, gave no answer, or were not asked. */
function keyProblems(verdict, creds) {
  if (!verdict || verdict.checked === false) return [];
  const provider = PROVIDER_NAMES[creds.provider] ?? creds.provider;
  const service = SEARCH_NAMES[creds.search] ?? creds.search;
  const problems = [];
  if (verdict.llm === "rejected") problems.push(t("byok_rejected_llm").replace("{provider}", provider));
  else if (verdict.model === "not_listed") {
    problems.push(t("byok_model_not_listed").replace("{provider}", provider).replace("{model}", creds.model));
  }
  if (verdict.search === "rejected") problems.push(t("byok_rejected_search").replace("{service}", service));
  return problems;
}

function keyProblem(verdict, creds) {
  const problems = keyProblems(verdict, creds);
  // One line each (the element keeps line breaks): reads the same in every language.
  return problems.length ? [...problems, t("byok_problem_next")].join("\n") : null;
}

/* `creating` opens the account form ready to register, as the landing's
 * "Create account" promises; `back` shows a way to put the card down again,
 * resolving "back" instead of letting anyone in. Both are the landing's. */
// `reset` is the token from a reset link: the card opens on the new-password form.
// `opener` is the control the key form was opened from, which gets focus back.
// `noteKey` is a sentence over the sign-in form that says why the card is there;
// `noteTone` ("success" or "error") marks it as the result of something.
function showGate(errorKey = null, { keysOnly = false, creating: startCreating = false, back = false, reset = null, reason = null, opener = null, noteKey = null, noteTone = null } = {}) {
  // The card is who is visiting, as far as the page will know until it is
  // put down. What the boot asked for early is dropped: the card may stay
  // open for minutes, and the identity it ends with may be another one.
  identityKnown();
  bootRun = null;
  sidebar.forgetPrefetch();
  const gate = $("#gate");
  // The card says how long a run takes, from the health reading (paintRunTimes).
  learnHealthFacts();
  // The card always sits on one of the two pages. The boot may have kept the
  // workbench back in case this visit ended on the landing; it did not.
  if ($("#landing").hidden) $("#workbench").hidden = false;
  const codeForm = $("#gate-form");
  const codeInput = $("#gate-input");
  const codeError = $("#gate-error");
  const codeSubmit = $("#gate-submit");
  const byokForm = $("#byok-form");
  const accountForm = $("#account-form");
  const forgotForm = $("#forgot-form");
  const resetForm = $("#reset-form");
  const accountError = $("#account-error");
  const accountSubmit = $("#account-submit");
  const accountsOn = Boolean(authConfig?.enabled);
  // Whether the key form belongs to a signed-in account (keys saved, no
  // payer change) or to an anonymous visitor (keys are the identity).
  const forAccount = () => accountMode;
  let creating = startCreating && Boolean(authConfig?.signup_open);
  let inviteNeeded = false;
  // Shown only while there is a landing under the card to go back to: not
  // once an account is in, when the card has become its own key form.
  const backButton = $("#gate-back");
  // Each form calls this once it is the one shown.
  const syncBack = () => { backButton.hidden = !back || forAccount(); markKeyDialog(); };

  // Storage-denied logout reuses this document. Clear previous inputs and
  // replace the gate-owned handlers below instead of accumulating closures
  // that would validate one submission several times after repeated login.
  codeForm.reset();
  byokForm.reset();
  accountForm.reset();
  forgotForm.reset();
  resetForm.reset();
  $("#forgot-sent").hidden = true;
  $("#forgot-error").hidden = true;
  $("#reset-error").hidden = true;
  $("#account-settings").hidden = true;
  codeError.hidden = !errorKey;
  codeError.textContent = errorKey ? t(errorKey) : "";
  accountError.hidden = true;
  gate.hidden = false;

  const byokError = $("#byok-error");
  const byokSubmit = $("#byok-submit");
  // The key set a provider objected to and the person chose to keep anyway.
  let overridden = null;
  let checking = false;
  const byokLabel = () => t(overridden ? "byok_save_anyway" : forAccount() ? "byok_save" : "byok_submit");
  const clearKeyProblem = () => {
    overridden = null;
    byokError.hidden = true;
    byokError.textContent = "";
    if (!checking) byokSubmit.textContent = byokLabel();
  };
  byokError.hidden = true;
  byokSubmit.disabled = false;
  // Any edit asks for a fresh check: "save anyway" belongs to the exact keys
  // the provider was asked about, not to whatever is typed next.
  byokForm.oninput = clearKeyProblem;
  byokForm.onchange = clearKeyProblem;

  /* What is saved with the account, above the fields: which provider and
   * model, and the last four characters of each key, with a way to remove
   * them. The fields below stay empty; filling them replaces what is saved.
   * Asked of the server each time the form opens, so it is right after a
   * change made on another device. */
  let savedView = 0;
  let listed = null;       // what the server last said is saved, for the check's wording
  const locale = () => i18n.locale();
  const providerName = (id) => $("#byok-provider").querySelector?.(`option[value="${id}"]`)?.textContent || id;
  const searchName = (id) => $("#byok-search").querySelector?.(`option[value="${id}"]`)?.textContent || id;
  // A word joiner after the ellipsis, so a line never breaks inside "…abcd".
  const whole = (hint) => String(hint ?? "").replace(/…(?=.)/, "…\u2060");
  // The end of a key held in this tab, by the server's rule for a hint
  // (api/account_keys.py): the last four characters of a key of twelve or more.
  const tail = (key) => (typeof key === "string" && key.length >= 12 ? `…${key.slice(-4)}` : "…");
  const summary = (key, facts) => t(key).replace("{provider}", () => facts.provider).replace("{model}", () => facts.model)
    .replace("{llm}", () => whole(facts.llm)).replace("{search}", () => facts.search)
    .replace("{searchKey}", () => whole(facts.searchKey)).replace("{date}", () => facts.date ?? "");

  /* Keys this account chose not to save: in this tab. Shown from the tab's
   * own copy, of which only the ends are put on the page. */
  const paintTabKeys = (account) => {
    const block = $("#byok-tab");
    let keys = null;
    try { keys = account ? api.getByok() : null; } catch { keys = null; }
    block.hidden = !keys;
    if (!keys) return;
    $("#byok-tab-text").textContent = summary("byok_tab_summary", {
      provider: providerName(keys.provider), model: keys.model ?? "", llm: tail(keys.llmKey),
      search: searchName(keys.search ?? "serper"), searchKey: tail(keys.searchKey ?? keys.serperKey),
    });
  };
  $("#byok-tab-clear").onclick = () => {
    if (!api.setByok(null)) { toast(t("storage_unavailable"), "error"); return; }
    byokMode = false;
    paintTabKeys(forAccount());
    paintTrialNote();
    toast(t("byok_tab_cleared"));
  };

  /* The fields for a new set of keys (#byok-new), folded away while keys are
   * saved with the account. Such an account opens this form to check its
   * keys, change their model or remove them; the fields for typing a new set
   * stood open under all that, on the first provider in the list whatever
   * was saved. "Replace keys" opens them, on what is saved; pressed again it
   * folds them, and a key typed meanwhile does not wait in a hidden field.
   * They are open whenever nothing is listed as saved: no keys, keys that
   * were removed, or a listing that could not be read. */
  const replaceButton = $("#byok-replace");
  const fold = (folded) => {
    $("#byok-new").hidden = folded;
    byokSubmit.hidden = folded;       // in the form's foot, and nothing to save without the fields
    replaceButton.setAttribute("aria-expanded", String(!folded));
  };
  const told = (field, type) => {
    if (typeof Event === "function") field.dispatchEvent?.(new Event(type, { bubbles: true }));
  };
  replaceButton.onclick = () => {
    if (!listed) return;
    if (!$("#byok-new").hidden) {
      $("#byok-llm-key").value = "";
      $("#byok-search-key").value = "";
      fold(true);
      return;
    }
    // The provider before its model: byok_fields.js takes a model the page
    // offers only for another provider back out when the provider changes.
    const provider = $("#byok-provider"), search = $("#byok-search"), model = $("#byok-model");
    provider.value = listed.llm_provider ?? provider.value;
    told(provider, "change");
    search.value = listed.search ?? search.value;
    told(search, "change");
    model.value = listed.llm_model ?? "";
    told(model, "input");
    fold(false);
    $("#byok-llm-key").focus();
  };

  const paintSavedKeys = async (account) => {
    const view = ++savedView;
    const block = $("#byok-saved");
    block.hidden = true;
    $("#byok-saved-check").hidden = true;
    listed = null;
    paintTabKeys(account);
    // Folded from the start for an account that said at sign-in it has keys:
    // the fields do not show and then vanish when the listing arrives.
    fold(Boolean(account && accountKeysSaved));
    if (!account || !accountKeysSaved) return;
    let keys;
    try { keys = await api.savedKeys(); } catch { if (view === savedView) fold(false); return; }
    if (view !== savedView || byokForm.hidden) return;
    if (keys?.saved !== true) { accountKeysSaved = false; fold(false); paintAccountNote(account); paintTrialNote(); return; }
    showSaved(keys);
  };

  /* What is saved, as the server last said it: the summary, and the model
   * again in a field of its own, where it can be changed without the keys. */
  let changingModel = false;
  const syncModelSave = () => {
    const typed = String($("#byok-saved-model").value ?? "").trim();
    $("#byok-saved-model-save").disabled = changingModel || !listed || !typed || typed === listed.llm_model;
  };
  const showSaved = (keys) => {
    listed = keys;
    const when = new Date(keys.saved_at ?? "");
    $("#byok-saved-text").textContent = summary("byok_saved_summary", {
      provider: providerName(keys.llm_provider), model: keys.llm_model, llm: keys.llm_key_hint,
      search: searchName(keys.search), searchKey: keys.search_key_hint,
      date: Number.isNaN(when.getTime()) ? "" : when.toLocaleDateString(locale(), { year: "numeric", month: "short", day: "numeric" }),
    });
    const field = $("#byok-saved-model");
    field.value = keys.llm_model ?? "";
    field.dataset.provider = keys.llm_provider ?? "";
    // byok_fields.js listens for typing there and says when a name is not a
    // model that can write an assessment; a saved name is told to it the same way.
    if (typeof Event === "function") field.dispatchEvent?.(new Event("input", { bubbles: true }));
    syncModelSave();
    $("#byok-saved").hidden = false;
    if (reason?.kind === "provider_output_limit") field.focus();
  };

  /* "Check these keys": what the providers say about the saved set now, and
   * when they were asked. The page has only the ends of the keys, so the
   * server asks; nothing is stored, and a refusal changes nothing by itself. */
  const checkSaved = async () => {
    const button = $("#byok-saved-check-now");
    const line = $("#byok-saved-check");
    const keys = listed;
    if (!keys || button.disabled) return;
    button.disabled = true;
    line.textContent = t("byok_saved_checking");
    line.hidden = false;
    let said;
    try {
      const verdict = await api.checkSavedKeys();
      const time = new Date().toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
      const creds = { provider: keys.llm_provider, search: keys.search, model: keys.llm_model };
      const problems = keyProblems(verdict, creds);
      if (verdict?.checked === false) said = t("byok_saved_check_off");
      else if (problems.length) {
        said = [t("byok_saved_check_problem").replace("{time}", () => time), ...problems, t("byok_saved_check_next")].join("\n");
      } else if (verdict?.llm === "accepted" && verdict?.search === "accepted") {
        said = t("byok_saved_check_ok").replace("{time}", () => time)
          .replace("{provider}", () => PROVIDER_NAMES[keys.llm_provider] ?? keys.llm_provider)
          .replace("{service}", () => SEARCH_NAMES[keys.search] ?? keys.search);
      } else said = t("byok_saved_check_unverified").replace("{time}", () => time);
    } catch (err) {
      // Removed on another device since the form opened: say what is so, not that a check failed.
      if (err.code === "no_saved_keys") {
        accountKeysSaved = false;
        listed = null;
        $("#byok-saved").hidden = true;
        fold(false);
        paintAccountNote(forAccount());
        paintTrialNote();
        button.disabled = false;
        return;
      }
      said = err.code === "network_unreachable" ? errorText(err) : t("byok_saved_check_failed");
    }
    button.disabled = false;
    line.textContent = said;
  };
  $("#byok-saved-check-now").onclick = checkSaved;

  /* Another model for the saved keys, without typing them again. A model is
   * wrong far more often than a key is, and the form could only replace the
   * whole set. The server changes the model inside the sealed record
   * (PATCH /api/auth/keys); where this deployment checks keys, the provider
   * is then asked about the set as it now is, as saving a typed set asks. */
  const saveModel = async () => {
    const line = $("#byok-saved-check");
    const model = String($("#byok-saved-model").value ?? "").trim();
    if (changingModel || !listed || !model || model === listed.llm_model) return;
    changingModel = true;
    syncModelSave();
    line.hidden = true;       // what a check said was about the model before this one
    let said = null;
    try {
      const keys = await api.changeSavedModel(model);
      if (keys?.saved !== true) throw new Error("The reply does not say what is saved.");
      showSaved(keys);
      toast(t("byok_saved_model_changed").replace("{model}", () => keys.llm_model));
    } catch (err) {
      if (err.code === "no_saved_keys") {
        // Removed on another device since the form opened.
        changingModel = false;
        accountKeysSaved = false;
        listed = null;
        $("#byok-saved").hidden = true;
        fold(false);
        paintTrialNote();
        return;
      }
      if (err.code === "keys_changed") {
        // Replaced on another device, twice, while this was changing: show what is there.
        changingModel = false;
        await paintSavedKeys(forAccount());
        said = t("byok_saved_model_conflict");
      } else {
        said = err.code === "network_unreachable" ? errorText(err)
          : err.status === 422 ? t("byok_saved_model_invalid") : t("byok_saved_model_failed");
      }
    }
    changingModel = false;
    syncModelSave();
    if (said !== null) {
      line.textContent = said;
      line.hidden = false;
      return;
    }
    if (authConfig?.key_check === true) await checkSaved();
  };
  $("#byok-saved-model").oninput = syncModelSave;
  // The field is inside the key form: Enter there would submit the form for new keys.
  $("#byok-saved-model").onkeydown = (event) => {
    if (!isPlainEnter(event)) return;
    event.preventDefault();
    saveModel();
  };
  $("#byok-saved-model-save").onclick = saveModel;
  $("#byok-saved-remove").onclick = async () => {
    const button = $("#byok-saved-remove");
    button.disabled = true;
    try {
      await api.removeSavedKeys();
      accountKeysSaved = false;
      listed = null;
      $("#byok-saved").hidden = true;
      fold(false);
      paintAccountNote(forAccount());
      paintTrialNote();
      toast(t("byok_saved_removed"));
    } catch {
      toast(t("byok_saved_remove_failed"), "error");
    } finally {
      button.disabled = false;
    }
  };

  const paintAccountNote = (account) => {
    const note = $("#byok-account-note");
    note.hidden = !account;
    if (!account) return;
    const baseNote = t(operatorPays() ? "byok_admin_note" : trialPays() ? "byok_trial_note" : "byok_account_note");
    note.textContent = (
      operatorPays() ? baseNote : accountKeysSaved ? t("byok_account_saved_note") : baseNote
    ).replace("{email}", accountEmail);
  };

  const paintKeyReason = () => {
    const line = $("#byok-reason");
    if (!line) return;
    if (reason?.kind === "provider_output_limit") {
      const model = typeof reason.model === "string" && reason.model.trim() ? reason.model.trim() : "";
      line.textContent = model
        ? t("byok_reason_output_limit").replace("{model}", () => model)
        : t("byok_reason_output_limit_unnamed");
      line.hidden = false;
      return;
    }
    line.textContent = "";
    line.hidden = true;
  };

  const showKeys = () => {
    codeForm.hidden = true;
    accountForm.hidden = true;
    forgotForm.hidden = true;
    resetForm.hidden = true;
    byokForm.hidden = false;
    const account = forAccount();
    paintKeyReason();
    paintAccountNote(account);
    $("#byok-sub").hidden = account;
    // "Get both keys in 3 steps": with a free assessment still to use, the
    // steps are for the ones after it and one line says so.
    $("#byok-key-guide-trial").hidden = !(account && trialPays());
    // An account's keys are saved with the account, and the box that says so
    // starts ticked. It opens unticked only where this device was told not
    // to save keys (the box was unticked at an earlier save), unless keys
    // are in fact saved. A visitor with keys alone has no account to save
    // them with and is not offered it.
    $("#byok-save-row").hidden = !account;
    $("#byok-save").checked = account && (accountKeysSaved || api.keySavingWanted());
    paintSavedKeys(account);
    clearKeyProblem();
    $("#byok-to-gate").hidden = account || !authConfig?.access_codes && accountsOn;
    $("#byok-skip").hidden = !account;
    paintKeyFormDismiss();
    syncBack();
    // From a failed run's "Change the model", focus the model field (or wait
    // for showSaved() to focus #byok-saved-model once saved keys arrive).
    // Otherwise: the first thing to type, or the heading when folded away.
    if (reason?.kind === "provider_output_limit" && !$("#byok-new").hidden) {
      $("#byok-model").focus();
    } else {
      ($("#byok-new").hidden ? $("#byok-title") : $("#byok-llm-key")).focus();
    }
  };
  const showAccount = () => {
    codeForm.hidden = true;
    byokForm.hidden = true;
    forgotForm.hidden = true;
    resetForm.hidden = true;
    accountForm.hidden = false;
    // The key travels on each element with its text: a change of language
    // repaints every [data-i18n] from its key (i18n.apply), and a key left
    // at the markup's would turn a create form back into "Sign in".
    const say = (node, key) => { node.dataset.i18n = key; node.textContent = t(key); };
    say($("#account-title"), creating ? "account_title_create" : "account_title");
    say(accountSubmit, creating ? "account_create" : "account_sign_in");
    say($("#account-toggle"), creating ? "account_toggle_to_sign_in" : "account_toggle_to_create");
    // The topic that waits for the form, where the form can hold it (fillFromLink).
    const kept = $("#account-topic");
    kept.hidden = !formLink || !fitsField(topic, formLink.topic);
    kept.textContent = kept.hidden ? "" : t("account_topic_kept").replace("{topic}", () => formLink.topic);
    $("#account-toggle").hidden = !creating && !authConfig?.signup_open;
    $("#account-to-code").hidden = !authConfig?.access_codes;
    // Only when the deployment can send the link; a visitor creating an
    // account has no password to have forgotten.
    $("#account-forgot").hidden = creating || !authConfig?.password_reset;
    // What only a newcomer needs is shown only to one: how runs are paid
    // for, that creating an account accepts the terms, and the rule for a
    // password. Someone signing in has an account, has accepted them, and
    // has a password. With a first assessment on the deployment's keys the
    // sentence about paying must not say every run needs keys they bring.
    const trial = authConfig?.trial_runs > 0;
    $("#account-sub").hidden = !creating || trial;
    $("#account-sub-trial").hidden = !creating || !trial;
    $("#account-legal").hidden = !creating;
    const password = $("#account-password");
    password.autocomplete = creating ? "new-password" : "current-password";
    say($("#account-password-label"), creating ? "account_password_placeholder" : "account_password_plain");
    // Invite mode asks up front; a reserved address asks after the server
    // says so (invite_required), so the field stays hidden until needed.
    const inviteShown = creating && (authConfig?.signup === "invite" || inviteNeeded);
    showInvite(inviteShown);
    syncBack();
    // Not over the form for a new account, whose reader has no session to end.
    const note = $("#account-note");
    const noted = Boolean(noteKey) && !creating;
    note.hidden = !noted;
    note.dataset.tone = noteTone ?? "";
    if (noted) say(note, noteKey);
    // The card opens with the focus in this field: a screen reader reads the
    // sentence with it.
    if (noted) $("#account-email-input").setAttribute("aria-describedby", "account-note");
    else $("#account-email-input").removeAttribute("aria-describedby");
    $("#account-email-input").focus();
  };
  const showInvite = (shown) => {
    $("#account-invite-label").hidden = $("#account-invite").hidden = !shown;
    paintInviteHint(shown);
  };
  const showCode = () => {
    accountForm.hidden = true;
    byokForm.hidden = true;
    forgotForm.hidden = true;
    resetForm.hidden = true;
    codeForm.hidden = false;
    $("#gate-to-byok").hidden = accountsOn;
    $("#gate-to-account").hidden = !accountsOn;
    syncBack();
    codeInput.focus();
  };
  const showForgot = () => {
    codeForm.hidden = true;
    byokForm.hidden = true;
    accountForm.hidden = true;
    resetForm.hidden = true;
    forgotForm.hidden = false;
    // The address they were about to sign in with is the one they mean.
    if (!$("#forgot-email").value) $("#forgot-email").value = $("#account-email-input").value.trim();
    $("#forgot-sent").hidden = true;
    $("#forgot-error").hidden = true;
    syncBack();
    $("#forgot-email").focus();
  };
  const showReset = () => {
    codeForm.hidden = true;
    byokForm.hidden = true;
    accountForm.hidden = true;
    forgotForm.hidden = true;
    resetForm.hidden = false;
    $("#reset-error").hidden = true;
    syncBack();
    $("#reset-password").focus();
  };
  if (reset !== null) showReset();
  else if (keysOnly) showKeys();
  else if (accountsOn) showAccount();
  else showCode();

  return new Promise((resolve) => {
    let finished = false;
    const finish = () => {
      finished = true;
      gate.hidden = true;
      if (!byokForm.hidden) focusAfterKeyForm(opener);
      markKeyDialog();
      if (api.storageDegraded()) showStorageNotice();
      resolve();
    };
    // A save or a check that is running is not left by a key press; "Add keys
    // later" itself is still there to be pressed.
    leaveKeyForm = () => {
      const busy = byokSubmit.disabled || changingModel || $("#byok-saved-check-now").disabled;
      if (!$("#byok-skip").hidden && !busy) $("#byok-skip").onclick();
    };

    $("#gate-to-byok").onclick = () => {
      if (codeSubmit.disabled || finished) return;
      showKeys();
    };
    $("#gate-to-account").onclick = () => {
      if (codeSubmit.disabled || finished) return;
      showAccount();
    };
    $("#account-to-code").onclick = () => {
      if (accountSubmit.disabled || finished) return;
      showCode();
    };
    $("#account-toggle").onclick = () => {
      if (accountSubmit.disabled || finished) return;
      creating = !creating;
      accountError.hidden = true;
      showAccount();
    };
    $("#byok-to-gate").onclick = () => {
      if (codeSubmit.disabled || finished) return;
      if (accountsOn && !authConfig?.access_codes) showAccount();
      else showCode();
    };
    $("#byok-skip").onclick = () => {
      if (finished) return;
      finish();
    };
    backButton.onclick = () => {
      if (finished || backButton.hidden || accountSubmit.disabled || codeSubmit.disabled || checking) return;
      finished = true;
      gate.hidden = true;
      markKeyDialog();
      resolve("back");
    };

    $("#account-forgot").onclick = () => {
      if (accountSubmit.disabled || finished) return;
      showForgot();
    };
    const leaveToSignIn = () => {
      creating = false;
      accountError.hidden = true;
      showAccount();
    };
    $("#forgot-back").onclick = () => {
      if (finished || $("#forgot-submit").disabled) return;
      leaveToSignIn();
    };
    $("#reset-back").onclick = () => {
      if (finished || $("#reset-submit").disabled) return;
      if (location.pathname === "/reset") {
        try { history.replaceState({}, "", "/"); } catch { /* still leaves the form */ }
      }
      leaveToSignIn();
    };

    forgotForm.onsubmit = async (e) => {
      e.preventDefault();
      const email = $("#forgot-email").value.trim();
      const submit = $("#forgot-submit");
      const sent = $("#forgot-sent");
      const error = $("#forgot-error");
      if (!email || submit.disabled || finished) return;
      submit.disabled = true;
      sent.hidden = true;
      error.hidden = true;
      try {
        await api.forgotPassword(email);
        // The same words whether or not an account has the address: the
        // server said nothing either way, and neither does the page.
        sent.textContent = t("forgot_sent").replace("{email}", email);
        sent.hidden = false;
      } catch (err) {
        error.textContent = err.code === "mail_unavailable" ? t("forgot_unavailable") : errorText(err);
        error.hidden = false;
      } finally {
        submit.disabled = false;
      }
    };

    resetForm.onsubmit = async (e) => {
      e.preventDefault();
      const password = $("#reset-password").value;
      const submit = $("#reset-submit");
      const error = $("#reset-error");
      if (!password || submit.disabled || finished) return;
      submit.disabled = true;
      error.hidden = true;
      try {
        if (!reset) throw Object.assign(new Error(t("reset_invalid")), { code: "reset_invalid" });
        const done = await api.resetPassword(reset, password);
        // Every session of the account ended on the server, one stored in
        // this browser included; the new password is the way in now.
        api.setSessionToken(null);
        reset = null;
        if (location.pathname === "/reset") {
          try { history.replaceState({}, "", "/"); } catch { /* still leaves the form */ }
        }
        toast(t("reset_done"), "success");
        creating = false;
        showAccount();
        $("#account-email-input").value = done.email;
        $("#account-password").focus();
      } catch (err) {
        const key = {
          reset_invalid: "reset_invalid", reset_expired: "reset_expired",
          weak_password: "account_error_weak", disabled: "reset_disabled",
        }[err.code];
        error.textContent = key ? t(key) : errorText(err);
        error.hidden = false;
        $("#reset-password").select();
      } finally {
        submit.disabled = false;
      }
    };

    accountForm.onsubmit = async (e) => {
      e.preventDefault();
      const email = $("#account-email-input").value.trim();
      const password = $("#account-password").value;
      if (!email || !password || accountSubmit.disabled || finished) return;
      accountSubmit.disabled = true;
      accountError.hidden = true;
      try {
        const invite = $("#account-invite").value.trim() || null;
        const session = creating ? await api.register(email, password, invite) : await api.login(email, password);
        api.setSessionToken(session.token);
        applyAccountMode(session);
        // The boot's access check was refused, so it told the page nothing
        // about previews; the sign-in configuration that came with that
        // refusal does. Without this an account that had just signed in
        // started its first run with no preview, and one that reloaded got one.
        planPreviewEnabled = authConfig?.plan_preview === true;
        // Likewise the account's own daily allowance, so it shows from the first run.
        quotaEnabled = authConfig?.daily_quota === true;
        refreshQuota();
        // Keys next, on the same card, unless the account has them already
        // or the deployment pays for this administrator's runs.
        if (accountHasKeys() || operatorPays() || trialPays()) { finish(); return; }
        showKeys();
      } catch (err) {
        const key = {
          invalid_credentials: "account_error_credentials", email_taken: "account_error_taken",
          weak_password: "account_error_weak", invalid_email: "account_error_email",
          signup_closed: "account_error_closed", locked: "account_error_locked",
          invite_required: "account_error_invite", signup_throttled: "account_error_throttled",
        }[err.code];
        accountError.textContent = key ? t(key) : errorText(err);
        accountError.hidden = false;
        if (err.code === "invite_required") {
          inviteNeeded = true;
          showInvite(true);
          $("#account-invite").focus();
        } else {
          $("#account-password").select();
        }
      } finally {
        accountSubmit.disabled = false;
      }
    };

    codeForm.onsubmit = async (e) => {
      e.preventDefault();
      const code = codeInput.value.trim();
      if (!code || codeSubmit.disabled || finished) return;

      codeSubmit.disabled = true;
      codeError.hidden = true;
      try {
        const access = await api.checkAccess(code);
        planPreviewEnabled = access?.plan_preview === true;
        quotaEnabled = access?.daily_quota === true;
        api.setAccessCode(code);
        applyCodeMode();
        refreshQuota();
        finish();
      } catch (err) {
        codeError.textContent = err.status === 401 ? t("gate_error") : errorText(err);
        codeError.hidden = false;
        codeInput.select();
      } finally {
        codeSubmit.disabled = false;
      }
    };

    byokForm.onsubmit = async (e) => {
      e.preventDefault();
      if (codeSubmit.disabled || finished || checking) return;
      const provider = $("#byok-provider").value;
      const llmKey = $("#byok-llm-key").value.trim();
      // Required, like the keys: there is no default model to fall back on.
      const model = $("#byok-model").value.trim();
      const search = $("#byok-search").value;
      const searchKey = $("#byok-search-key").value.trim();
      if (!llmKey || !model || !searchKey) return;
      const creds = { provider, llmKey, search, searchKey, ...(model ? { model } : {}) };

      // An account saving keys has the providers asked about them first. Only
      // an account: for an anonymous visitor the keys are the identity and
      // saving them stays the single synchronous step it has always been.
      let unverified = false;
      const fingerprint = JSON.stringify(creds);
      if (forAccount() && authConfig?.key_check === true && overridden !== fingerprint) {
        checking = true;
        byokSubmit.disabled = true;
        byokSubmit.textContent = t("byok_checking");
        byokError.hidden = true;
        let verdict = null;
        try {
          verdict = await api.checkKeys(creds);
        } catch {
          // No answer is not a refusal: a check that cannot run never stands
          // between an account and keys that may be perfectly good.
          verdict = null;
        }
        checking = false;
        byokSubmit.disabled = false;
        byokSubmit.textContent = byokLabel();
        // The gate may have moved on while the providers were being asked.
        if (finished || byokForm.hidden || !forAccount()) return;
        const problem = keyProblem(verdict, creds);
        if (problem) {
          overridden = fingerprint;
          byokError.textContent = problem;
          byokError.hidden = false;
          // The card scrolls; keep what the provider said next to the button just pressed.
          byokError.scrollIntoView?.({ block: "nearest" });
          byokSubmit.textContent = byokLabel();
          return;
        }
        unverified = !verdict || verdict.checked === false
          || verdict.llm !== "accepted" || verdict.search !== "accepted";
      }

      // An account's keys go to the account: sent once, saved there sealed,
      // and not kept in this browser. With the box unticked they stay in
      // this tab and travel with each request, and keys saved earlier are
      // removed: the form holds the account's one set of keys, and "do not
      // save" must not leave an older set in use behind it.
      if (forAccount() && $("#byok-save").checked) {
        byokSubmit.disabled = true;
        byokError.hidden = true;
        try {
          await api.saveKeys(creds);
        } catch {
          // Nothing was saved and nothing is in the tab: say so and stay.
          byokSubmit.disabled = false;
          if (finished || byokForm.hidden) return;
          byokError.textContent = t("byok_to_account_failed");
          byokError.hidden = false;
          byokError.scrollIntoView?.({ block: "nearest" });
          return;
        }
        byokSubmit.disabled = false;
        accountKeysSaved = true;
        api.setKeySavingWanted(true);
        api.setByok(null);
        // Sent and saved: the keys have no further business in this page.
        $("#byok-llm-key").value = "";
        $("#byok-search-key").value = "";
        // The composer may be saying keys are needed. The form the composer's
        // own button opens repaints that line when it closes; the one that
        // opens after sign-in did not, and the line stayed until a reload.
        paintTrialNote();
        if (finished) return;
        invalidateSidebar();
        if (unverified) toast(t("byok_unverified"));
        finish();
        return;
      }
      try {
        api.setByok(creds);
      } catch (err) {
        toast(operationErrorMessage(err), "error");
        return;
      }
      if (forAccount()) {
        api.setKeySavingWanted(false);
        if (accountKeysSaved) {
          accountKeysSaved = false;
          api.removeSavedKeys().catch(() => toast(t("byok_saved_remove_failed"), "error"));
        }
        // Keys saved for the account; the identity and its history are unchanged.
        byokMode = true;
        paintTrialNote();     // in the tab: keys all the same, and the composer says so
        invalidateSidebar();
        if (unverified) toast(t("byok_unverified"));
        finish();
        return;
      }
      applyByokMode();
      finish();
    };
  });
}

/* ── Comparing two runs ────────────────────────────────────────────── */

/* The run page's "Compare": pick a second finished run, then the view at
 * /compare/<this>/<that>. No-account BYOK reads the current tab's complete
 * run list; account and access-code pickers read /api/runs and older pages. */
function compareButton() {
  const runId = activeRunId;
  const compare = document.createElement("button");
  compare.type = "button";
  compare.className = "btn btn--secondary";
  compare.id = "run-compare";
  compare.textContent = t("compare");
  compare.title = t("compare_title_hint");
  compare.addEventListener("click", () => pickComparison(runId));
  return compare;
}

// Each opening of the picker; a history reply belongs only to the latest one.
let comparePicking = 0;
let comparePage = null;

function addComparisonRows(page, runs) {
  page.rowsRead += runs.length;
  for (const run of runs) {
    const id = run && typeof run === "object" ? run.run_id : null;
    if (typeof id === "string" && id) {
      if (page.runIds.has(id)) continue;
      page.runIds.add(id);
    }
    page.runs.push(run);
  }
}

function renderComparisonChoices(page, focusFrom = null) {
  const list = $("#compare-choices");
  list.innerHTML = "";
  const others = compareView.pickerOrder(page.runs, page.runId, page.topic);
  const exhausted = page.exhausted;
  $("#compare-empty").hidden = page.tab || others.length > 0 || !exhausted;
  $("#compare-tab-empty").hidden = !page.tab || others.length > 0 || !exhausted;
  $("#compare-newest-empty").hidden = page.tab || others.length > 0 || exhausted;
  const older = $("#compare-older");
  older.hidden = exhausted;
  let firstNew = null;
  for (const { run, same } of others) {
    const item = document.createElement("li");
    const choose = document.createElement("button");
    choose.type = "button";
    choose.className = "picker__choice";
    choose.dataset.runId = run.run_id;
    if (same) choose.dataset.sameTopic = "true";
    const when = compareView.startedAt(run.run_id);
    const label = document.createElement("span");
    label.className = "picker__topic";
    label.dir = "auto";
    markTopicLanguage(label, run.topic);
    label.textContent = run.topic || run.run_id;
    const meta = document.createElement("span");
    meta.className = "picker__meta tabular";
    // In the interface's language, as the keys panel dates are; not the browser's.
    const day = when ? when.toLocaleDateString(i18n.locale(), { year: "numeric", month: "short", day: "numeric" }) : null;
    const time = when ? when.toLocaleTimeString(i18n.locale(), { hour: "2-digit", minute: "2-digit" }) : null;
    meta.textContent = [same ? t("compare_pick_same") : null, day, time, run.owner_label || null]
      .filter(Boolean).join(" · ");
    choose.append(label, meta);
    choose.addEventListener("click", () => {
      $("#compare-dialog").close();
      openCompare(page.runId, run.run_id, { push: true });
      // Closing the picker gave focus back to Compare, which went with the run's page.
      $("#compare-title").focus();
    });
    if (focusFrom && !focusFrom.has(run.run_id) && !firstNew) firstNew = choose;
    item.append(choose);
    list.append(item);
  }
  if (focusFrom) {
    if (firstNew) firstNew.focus();
    else if (!older.hidden) older.focus();
    else $("#compare-cancel").focus();
  }
}

async function loadOlderComparisons() {
  const page = comparePage;
  const dialog = $("#compare-dialog");
  const older = $("#compare-older");
  if (!page || page.loading || page.exhausted || !dialog.open) return;
  page.loading = true;
  older.disabled = true;
  const error = $("#compare-older-error");
  error.hidden = true;
  const before = new Set(compareView.pickerOrder(page.runs, page.runId, page.topic)
    .map(({ run }) => run.run_id));
  const offset = page.rowsRead;
  try {
    const reply = await api.listRuns(200, offset);
    if (page !== comparePage || page.picking !== comparePicking || !dialog.open) return;
    if (reply === null || typeof reply !== "object") {
      throw new TypeError("Run history reply is not an object");
    }
    const runs = Array.isArray(reply?.runs) ? reply.runs : [];
    const total = Number.isInteger(reply?.total) && reply.total >= 0 ? reply.total : null;
    const drop = total !== null && total < page.total ? page.total - total : 0;
    addComparisonRows(page, runs);
    if (total !== null) page.total = total;
    // A deletion can move an unread row behind the offset just requested.
    // Re-read one boundary per observed shrink; run_id de-duplication absorbs overlap.
    if (drop) page.rowsRead = Math.max(0, offset - drop);
    page.exhausted = page.rowsRead > 100_000
      || (!drop && (runs.length === 0 || page.rowsRead >= page.total));
    page.loading = false;
    older.disabled = false;
    error.hidden = true;
    renderComparisonChoices(page, before);
  } catch (err) {
    if (page !== comparePage || page.picking !== comparePicking || !dialog.open) return;
    page.loading = false;
    older.disabled = false;
    error.textContent = operationErrorMessage(err);
    error.hidden = false;
    older.focus();
  } finally {
    if (page === comparePage && page.picking === comparePicking && dialog.open) {
      page.loading = false;
      older.disabled = false;
    }
  }
}

async function pickComparison(runId) {
  const picking = ++comparePicking;
  const dialog = $("#compare-dialog");
  const list = $("#compare-choices");
  list.innerHTML = "";
  $("#compare-empty").hidden = true;
  $("#compare-tab-empty").hidden = true;
  $("#compare-newest-empty").hidden = true;
  $("#compare-older-error").hidden = true;
  const older = $("#compare-older");
  older.hidden = true;
  older.disabled = false;
  const title = String($("#run-title").textContent ?? "").trim();
  const page = { picking, runId, topic: title && title !== "—" ? title : null,
    runs: [], runIds: new Set(), rowsRead: 0, total: 0, exhausted: true, loading: false };
  comparePage = page;
  dialog.showModal();
  let reply;
  try {
    if (byokMode && !accountMode) {
      const seen = new Set([runId]);
      const entries = api.getByokRuns().filter(({ run_id }) => {
        if (seen.has(run_id)) return false;
        seen.add(run_id);
        return true;
      });
      const runs = await readTabRuns(entries);
      if (page !== comparePage || picking !== comparePicking || !dialog.open) return;
      page.tab = true;
      addComparisonRows(page, runs);
      page.total = page.rowsRead;
      page.exhausted = true;
      const unread = runs.some((run) => run.unread === true);
      $("#compare-older-error").textContent = unread ? t("compare_tab_unread") : "";
      $("#compare-older-error").hidden = !unread;
      renderComparisonChoices(page);
      return;
    }
    reply = await api.listRuns(200);
    // Keep malformed first-page handling inside this opening's error path.
    if (reply === null) throw new TypeError("Run history reply is null");
    if (page !== comparePage || picking !== comparePicking || !dialog.open) return;
    const runs = Array.isArray(reply?.runs) ? reply.runs : [];
    addComparisonRows(page, runs);
    page.total = Number.isInteger(reply?.total) && reply.total >= 0 ? reply.total : page.rowsRead;
    // A page can come back short when the server skips an unreadable run it
    // still counts, so only the total (or an empty page) ends the history.
    page.exhausted = runs.length === 0 || page.rowsRead >= page.total || page.rowsRead > 100_000;
    $("#compare-older-error").hidden = true;
    renderComparisonChoices(page);
  } catch (err) {
    if (page !== comparePage || picking !== comparePicking || !dialog.open) return;
    dialog.close();
    toast(operationErrorMessage(err), "error");
    return;
  }
}

$("#compare-older").addEventListener("click", loadOlderComparisons);
$("#compare-cancel").addEventListener("click", () => $("#compare-dialog").close());

let comparePair = null;      // [a, b] on screen
let compareModel = null;
// Each comparison load; its reads draw only while it is the newest one.
let compareLoad = 0;

function showCompare() {
  stopFollowing();
  activeRunId = null;
  syncSourceLocatorLink();
  showPane("compare");
  document.title = currentTitle();
  refreshSidebar();
  scheduleCapacity();
}

function renderCompare() {
  if (!compareModel) return;
  compareView.render($("#compare-body"), compareModel, { onOpen: (id) => openRun(id) });
}

async function openCompare(a, b, { push = false } = {}) {
  showCompare();
  const load = ++compareLoad;
  comparePair = [a, b];
  compareModel = null;
  const body = $("#compare-body");
  body.innerHTML = "";
  body.append(Object.assign(document.createElement("p"), { className: "empty-note", textContent: t("compare_loading") }));
  if (push) {
    try { history.pushState({}, "", `/compare/${a}/${b}`); restoreScrollFor("compare"); }
    catch { toast(t("msg_history_unavailable"), "error"); }
  }
  const [left, right] = await Promise.all([compareView.load(a), compareView.load(b)]);
  // The reader may have moved on while the reads were out. Matching the pair
  // is not enough: Swap twice comes back to the same A/B, and the first
  // load's late reply then replaced the newest one's scores.
  if (load !== compareLoad || !comparePair || comparePair[0] !== a || comparePair[1] !== b) return;
  compareModel = compareView.comparison(left, right);
  renderCompare();
}

$("#compare-swap").addEventListener("click", () => {
  if (!comparePair) return;
  const [a, b] = comparePair;
  openCompare(b, a, { push: true });
});
$("#compare-back").addEventListener("click", () => {
  if (comparePair) openRun(comparePair[0], { focusTitle: true });
});

/* ── Routing ───────────────────────────────────────────────────────── */

function routeFromLocation() {
  const match = location.pathname.match(/^\/run\/([^/]+)$/);
  const pair = location.pathname.match(/^\/compare\/([^/]+)\/([^/]+)$/);
  // The entry on screen: a first load, or one Back or Forward has come to.
  restoreScrollFor(match ? "run" : "other");
  if (match) {
    // An entry come back to, or reloaded, says where its reader was, and on
    // which tab.
    openRun(match[1], { push: false, scroll: history.state?.scroll, tab: history.state?.tab });
  } else if (pair) {
    openCompare(pair[1], pair[2]);
  } else {
    stopFollowing();
    activeRunId = null;
    syncSourceLocatorLink();
    showPane("compose");
    document.title = currentTitle();
    topic.focus();
  }
}

// Back and Forward leave the page the picker was opened over, so its choices
// no longer belong to what is on screen; close it as Cancel does. Only here,
// not in routeFromLocation: that also runs on a first load, where the picker
// need not exist yet (tests/test_saved_source_navigation.py runs the real
// function against a page without one). Closing first, because it hands focus
// back to the control that opened it and the page below should have the
// final say.
window.addEventListener("popstate", () => {
  $("#compare-dialog").close();
  routeFromLocation();
});

// A link that fills in the form, opened in a tab that already shows the start
// page: only the fragment changes, and the page is not loaded again.
window.addEventListener("hashchange", () => {
  if (location.pathname !== "/" || !readFormLink(location.hash)) return;
  takeFormLink();
  if (draftReady && currentDraftOwner()) fillFromLink();
});

/* ── Boot ──────────────────────────────────────────────────────────── */

/* ── Language ──────────────────────────────────────────────────────── */

const langSelect = $("#ui-lang");
langSelect.value = i18n.language();
function syncViewerLang() {
  const select = $("#viewer-lang");
  if (select) select.value = i18n.language();
}
const viewerLang = $("#viewer-lang");
if (viewerLang) {
  viewerLang.value = langSelect.value;
  viewerLang.addEventListener("change", () => {
    langSelect.value = viewerLang.value;
    langSelect.dispatchEvent(new Event("change"));
  });
}
langSelect.addEventListener("change", () => {
  const reading = activeRunId ? readingPlace() : null;
  i18n.setLanguage(langSelect.value);
  syncViewerLang();
  if (langSelect.value === "English" && typeof location !== "undefined" && location.pathname === "/zh") {
    location.assign?.("/" + (location.search ?? "") + (location.hash ?? ""));
    return;
  }
  document.title = currentTitle();
  paintAccountIdentity();
  // The notice embeds the account email, so it is not a data-i18n node.
  paintVerifyNotice();
  paintRunTimes();
  paintActiveRun();
  drawLandingInLanguage();
  // The capture of the interface is in the interface's language too.
  if (landingShotShown) paintLandingShot();
  paintTrialNote();
  paintRerunNote();
  repaintAttachment();
  localizeSourceLocatorLink();
  renderPlan();
  paintPlanWait();
  paintQuota();
  paintPaidReceipt();
  paintCapacityLabel();
  renderCompare();
  topic.placeholder = t("topic_placeholder");
  // Re-render whatever is on screen so switching mid-run does not leave a
  // half-translated pane behind. Only while the workbench is showing: on the
  // landing and the sign-in card there is no history to redraw, and asking
  // would earn a 401 (#954), as finishBoot() already avoids.
  if (workbenchShowing()) refreshSidebar();
  // The same run in the new language, on the tab it was on: the one its entry
  // keeps (rememberTab), as Back and Forward reopen it. Without it every
  // switch moved a reader off Sources to the first tab (#589). A tab the run
  // no longer has gives the first, as render() decides. And at the passage the
  // reader was at (#1456).
  if (activeRunId) openRun(activeRunId, { push: false, tab: history.state?.tab, ...reading });
});

/* ── Boot ──────────────────────────────────────────────────────────── */

i18n.apply();
// A copy of an account's keys left in this browser by the earlier design.
api.discardBrowserKeys();
document.title = currentTitle();
localizeSourceLocatorLink();
topic.placeholder = t("topic_placeholder");
syncComposer();

function paintPaidReceipt() {
  const state = paidReceipts.state();
  if (state.active) {
    if (!inflightNoticeReady && inflightNoticeTimer === null) {
      inflightNoticeTimer = setTimeout(() => {
        inflightNoticeTimer = null;
        inflightNoticeReady = true;
        paintPaidReceipt();
      }, INFLIGHT_NOTE_DELAY_MS);
    }
  } else {
    if (inflightNoticeTimer !== null) {
      clearTimeout(inflightNoticeTimer);
      inflightNoticeTimer = null;
    }
    inflightNoticeReady = false;
  }
  let saved = [], unreadable = false;
  try { saved = api.pendingReceiptKeys(); } catch { unreadable = true; }
  const degraded = state.unavailable || api.receiptStorageDegraded();
  const showInflight = Boolean(state.active) && inflightNoticeReady;
  const showSaved = saved.length > 0 && (!state.active || inflightNoticeReady);
  $("#paid-receipt-notice").hidden = !state.uncertain && !showInflight && !degraded && !showSaved && !unreadable;
  $("#paid-receipt-message").textContent = [
    state.uncertain ? t("paid_receipt_unknown") : showInflight ? t("paid_receipt_inflight") : "",
    state.unavailable ? t("paid_receipt_unavailable") : "",
  ].filter(Boolean).join(" ");
  $("#paid-receipt-helper").textContent = [
    api.receiptStorageDegraded() && !state.unavailable ? t("paid_receipt_unavailable") : "",
    unreadable ? t("receipt_history_unreadable") : showSaved ? t("receipt_lookup_hint") : "",
  ].filter(Boolean).join(" ");
  $("#paid-receipt-lookup").hidden = !saved.length;
  $("#paid-receipt-lookup").disabled = receiptLookupActive || Boolean(state.active);
  $("#paid-receipt-ack").hidden = !state.uncertain;
  $("#paid-receipt-ack").disabled = Boolean(state.active);
  syncComposer();
  $$('[data-resume-run]').forEach((button) => {
    button.disabled = state.uncertain || pendingResumes.has(button.dataset.resumeRun);
  });
}
$("#paid-receipt-lookup").addEventListener("click", async () => {
  if (receiptLookupActive || paidReceipts.state().active) return;
  const generation = receiptViewGeneration;
  const entries = api.pendingReceiptKeys();
  const container = $("#paid-receipt-results");
  container.innerHTML = "";
  receiptLookupActive = true;
  paintPaidReceipt();
  try {
    // Only bounded GETs; neither an absent receipt nor an unknown outcome
    // may become an automatic POST, resume, cancellation or quota refund.
    for (const entry of entries) {
      if (generation !== receiptViewGeneration) break;
      const row = document.createElement("p");
      container.append(row);
      try {
        const receipt = await api.getPaidReceipt(entry.key);
        if (generation !== receiptViewGeneration) break;
        if (receipt.state !== "accepted") {
          row.textContent = t(receipt.state === "failed" ? "receipt_failed" : "receipt_unresolved");
          if (receipt.operation === "paper") row.textContent += " · " + runView.auxiliarySummary(receipt.auxiliary_usage);
          continue;
        }
        const body = receipt.response;
        const paper = receipt.operation === "paper";
        requirePaidIdentity(body, paper ? "paper_id" : "run_id");
        if (receipt.operation !== entry.operation || receipt.resource_id !== body[paper ? "paper_id" : "run_id"])
          throw new api.ApiError(503, "Receipt identity mismatch", "receipt_unavailable");
        row.textContent = paper ? t("receipt_paper_found") : t("receipt_run_found");
        if (paper) row.textContent += " · " + runView.auxiliarySummary(receipt.auxiliary_usage);
        const open = document.createElement("button");
        open.type = "button";
        open.className = "btn btn--secondary";
        open.textContent = t("receipt_open");
        open.addEventListener("click", async () => {
          if (generation !== receiptViewGeneration || submitting || extracting || pendingResumes.size) return;
          open.disabled = true;
          try {
            if (paper) {
              showCompose();
              clearAttachment();
              attachedPaper = body;
              paintAttachment(body);
            } else {
              rememberAcceptedRun(body);
              await openRun(body.run_id, {known: body});
            }
            api.forgetReceipt(entry.key);
            row.remove();
            paintPaidReceipt();
          } catch (err) { toast(operationErrorMessage(err), "error"); open.disabled = false; }
        });
        row.append(open);
      } catch (err) {
        if (generation !== receiptViewGeneration) break;
        // 404 may also mean a different code, not a free or unstarted request.
        row.textContent = t("receipt_lookup_unavailable");
      }
    }
  } finally { receiptLookupActive = false; paintPaidReceipt(); }
});
paidReceipts.subscribe(paintPaidReceipt);
$("#paid-receipt-ack").addEventListener("click", () => {
  if (!paidReceipts.state().active && confirm(t("paid_receipt_confirm"))) paidReceipts.acknowledge();
});
window.addEventListener("beforeunload", (event) => {
  if (!paidReceipts.state().active) return;
  // Best effort only: forced close/mobile process death may skip this event.
  // Do not send cancellation, retry, or a beacon from the unload handler.
  event.preventDefault();
  event.returnValue = "";
});
paintPaidReceipt();

/* Capacity polling.
 *
 * A fixed 1s interval ran for as long as the tab existed, whether or not it
 * was visible and whether or not anything was running: a tab left open
 * overnight sent ~86k requests to say the deployment was idle, on a platform
 * that meters them.
 *
 * It backed off to 10s when no run was active, and it stops entirely while
 * the tab is hidden, resuming with an immediate refresh so a returning user
 * never reads a stale number.
 *
 * With a run open it still asked every second, until 2026-11-28: a reader
 * of a shared report finished weeks before sent 3,600 requests an hour, as
 * did every other tab left on a run. Nothing on a run's page needs that.
 * The run's own state, stage and estimate come from its progress poll
 * (run.js follow, every 1.2 to 4 s); what this reading gives is the
 * deployment's: the capacity line, the operator's contact under a failed
 * run, the retention period on the gone page, the model a resume would use.
 * So a running run's page asks every 10 s like every other, never more often
 * than its progress, and once more when it sees the run end (openRun
 * onDone), its slot being free from then.
 *
 * A page whose facts have stopped changing for its reader asks no more once
 * it has a reading (capacityCurrent): a run that has ended or is not there,
 * and whatever a reader is shown, who can start or change nothing from it.
 * One that could not be read is asked again on the same 10 s, so "offline"
 * does not stay on screen after the server is back.
 */
function scheduleCapacity() {
  if (capacityTimer) clearTimeout(capacityTimer);
  capacityTimer = null;
  if (document.hidden || capacityCurrent()) return;
  capacityTimer = setTimeout(async () => {
    capacityTimer = null;
    // Decided when the timer fires: a run's first read, which says whether
    // it has ended or is someone else's, comes after its page has scheduled this.
    if (capacityCurrent()) return;
    await refreshCapacity();
    scheduleCapacity();
  }, CAPACITY_INTERVAL);
}

/* The reading on screen is the last one this view needs: a visitor with a
 * link (viewerMode), or a run that is settled (activeRunSettled), and a
 * reading that answered. */
function capacityCurrent() {
  const settled = viewerMode || (activeRunId !== null && activeRunSettled);
  return settled && capacityReading !== null && capacityReading !== "offline";
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (capacityTimer) clearTimeout(capacityTimer);
    capacityTimer = null;
    if (activityTimer) clearTimeout(activityTimer);
    activityTimer = null;
  } else {
    if (!capacityCurrent()) refreshCapacity();
    scheduleCapacity();
    // A run may have ended while the tab was away: the list says.
    if (accountActivity.activeRuns.length || accountActivity.atCapacity) refreshSidebar();
  }
});

// The page opens on its loading view (index.html #pane-loading) and leaves it
// for the pane this visit is for once the access check has answered
// (routeFromLocation). What does not wait on that answer is asked for first.
takeFormLink();
startBootReads();
ensureAccess().then(() => {
  finishBoot();
});
