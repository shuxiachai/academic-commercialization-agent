/* HTTP client.
 *
 * Every network call the interface makes goes through here, so error shape and
 * base URL are decided once. Callers see either a resolved value or an
 * ApiError carrying the server's own message.
 */

export class ApiError extends Error {
  constructor(status, detail, code = null, auxiliary_usage = null, body = null, retryAfter = null) {
    super(detail || `Request failed (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.fallback = !detail;
    this.code = code;
    this.auxiliary_usage = auxiliary_usage;
    // The parsed JSON refusal, when there was one: a 401 from the access
    // check carries the sign-in options the gate needs.
    this.body = body;
    // The seconds the server asks to wait, or null when it named none.
    this.retryAfter = retryAfter;
  }
}

// Retry-After may also hold a date, or be missing: only a whole number of
// seconds above 0 can be put into a sentence.
function retryAfterSeconds(headers) {
  const value = headers.get("Retry-After") ?? "";
  const seconds = /^\d+$/.test(value) ? Number(value) : 0;
  return seconds > 0 && Number.isSafeInteger(seconds) ? seconds : null;
}

/* ── Access code ───────────────────────────────────────────────────────
 * Set only when a deployment defines ACCESS_CODE (see api/access.py). Stored
 * so the gate is not re-prompted on every reload; a wrong/rotated code is
 * discovered when a request for the current selection comes back 401. A
 * candidate check or a late response from an earlier selection cannot log
 * out a newer one. Existing documents do not adopt another tab's payer. */

const ACCESS_KEY = "access-code";
const sessionEndedListeners = new Set();

export function onSessionEnded(listener) {
  sessionEndedListeners.add(listener);
  return () => sessionEndedListeners.delete(listener);
}

// Storage is an optional persistence mechanism, not the authority to send a
// request. Latch a failing slot into page-local memory: retrying a failed
// remove on the next read could resurrect a stale credential. Nothing here
// bypasses server authentication or retries a paid POST. A reload ends this
// fallback; callers must not auto-reload after a failed credential removal.
function credentialSlot(storageName, key, snapshot = false) {
  let memory = null, volatile = false, initialized = false, clearConflict = false;
  return {
    read() {
      if (!volatile && (!snapshot || !initialized)) {
        try { memory = globalThis[storageName].getItem(key); }
        catch { volatile = true; }
        initialized = true;
      }
      return memory;
    },
    write(value) {
      const previous = this.read();
      memory = value;
      initialized = true;
      clearConflict = false;
      if (volatile) return false;
      try {
        const storage = globalThis[storageName];
        // localStorage is shared, whereas the selected payer and attachment
        // belong to this document. Preserve a different persisted selection
        // and keep logout on-page, so reload cannot silently sign in as it.
        // This compare-before-remove is not a cross-tab transaction/lock.
        if (value === null && snapshot && storage.getItem(key) !== previous) {
          clearConflict = true;
          return false;
        }
        if (value === null) storage.removeItem(key);
        else storage.setItem(key, value);
        return true;
      } catch { volatile = true; return false; }
    },
    degraded: () => volatile,
    clearConflict: () => clearConflict,
  };
}

// Pin only the shared access code. BYOK remains session-scoped and retains
// per-request schema checking; freezing its raw bytes would hide corruption.
const accessSlot = credentialSlot("localStorage", ACCESS_KEY, true);
let accessSelection = 0;
export const getAccessCode = () => accessSlot.read();
export const accessCodeClearConflict = () => accessSlot.clearConflict();

export function setAccessCode(code) {
  accessSelection += 1;
  return accessSlot.write(code || null);
}

/* ── Account session ──────────────────────────────────────────────────
 * Set only when a deployment enables accounts (see api/accounts.py). The
 * token is a bearer credential the server returned once at sign-in; like the
 * access code it is kept in localStorage so a reload stays signed in, and
 * forgotten when the server answers 401 to a request that carried it. An
 * account never carries API keys: those stay in the BYOK slot below and go
 * out with each request, as they always did, or are saved with the account
 * on the server, in which case the requests carry none. */

const SESSION_KEY = "session-token";
const sessionSlot = credentialSlot("localStorage", SESSION_KEY, true);
let sessionSelection = 0;
const accountSignOutListeners = new Set();
let removedSession = null;
export const getSessionToken = () => sessionSlot.read();
export const sessionClearConflict = () => sessionSlot.clearConflict();

export function setSessionToken(token) {
  sessionSelection += 1;
  // A late pulse belongs to the old sign-in, even when this page chose A again.
  if (token) removedSession = null;
  return sessionSlot.write(token || null);
}

export function onAccountSignOut(listener) {
  accountSignOutListeners.add(listener);
  return () => accountSignOutListeners.delete(listener);
}

// A bare 401 also removes the session, but preserves the person's draft.
// Only the explicit sign-out/deletion path sends this identity-free pulse.
export function announceAccountSignOut() {
  if (sessionSlot.degraded()) return;
  try {
    localStorage.setItem("signed-out", "1");
    localStorage.removeItem("signed-out");
  } catch { /* blocked storage keeps sign-out local to this document */ }
}

// Read the persisted selection only to compare it, never to adopt its payer.
// This also catches events a browser did not deliver while a tab was paused.
export function sessionChangedElsewhere() {
  const session = getSessionToken();
  if (!session || sessionSlot.degraded()) return false;
  try { return localStorage.getItem(SESSION_KEY) !== session; }
  catch { return false; }
}

globalThis.addEventListener?.("storage", (event) => {
  // sessionStorage changes and localStorage.clear() are not explicit exits.
  try { if (event.storageArea !== localStorage) return; }
  catch { return; }
  if (event.key === SESSION_KEY) {
    removedSession = event.oldValue && event.oldValue === getSessionToken() && event.newValue === null
      ? event.oldValue : null;
  } else if (event.key === "signed-out" && event.newValue && removedSession) {
    // Keep a matching removal across a concurrent 401, but not a fresh login.
    const session = getSessionToken();
    const matches = session === removedSession || session === null;
    removedSession = null;
    if (matches) for (const listener of accountSignOutListeners) listener();
  }
});

/* ── Bring-your-own-key ───────────────────────────────────────────────
 * The open alternative to the access code: a visitor's own LLM + Serper
 * keys, billed to them. sessionStorage rather than localStorage — these are
 * live third-party credentials, not a code minted for this deployment, so
 * they do not outlive the tab. An account's keys are normally not here at
 * all: they are saved with the account (see "An account's keys" below). */

const BYOK_KEY = "byok-credentials";
const byokSlot = credentialSlot("sessionStorage", BYOK_KEY);
export const storageDegraded = () => accessSlot.degraded() || byokSlot.degraded() || sessionSlot.degraded();

// Absence selects operator billing; corruption must never mean absence.
// Keep this allowlist aligned with API models and the visible provider select.
export const BYOK_PROVIDERS = ["deepseek", "qwen", "openai", "anthropic"];
const BYOK_SEARCH = ["tavily", "serper"];
// The shape of llm_config.BYOK_MODEL_PATTERN; the server checks it again.
const BYOK_MODEL = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$/;
const filled = value => typeof value === "string" && value.trim() !== "";

// Two stored shapes are valid: the current {search, searchKey, model?} and
// the earlier {serperKey}, which an open tab may still hold. Either is kept as
// stored; only byokBody translates it into request fields. A mixed or partial
// object is corrupt, and corruption must never read as "no BYOK".
function validateByok(creds) {
  const current = creds && BYOK_SEARCH.includes(creds.search) && filled(creds.searchKey)
    && creds.serperKey === undefined;
  const legacy = creds && filled(creds.serperKey)
    && creds.search === undefined && creds.searchKey === undefined && creds.model === undefined;
  const model = creds && (creds.model === undefined
    || (typeof creds.model === "string" && BYOK_MODEL.test(creds.model)));
  if (!creds || typeof creds !== "object" || Array.isArray(creds)
    || !BYOK_PROVIDERS.includes(creds.provider) || !filled(creds.llmKey)
    || !(current || legacy) || !model) {
    throw new ApiError(0, "The API keys saved in this browser can't be read. Enter them again, or use an access code. Nothing was started or charged.", "invalid_byok");
  }
  return creds;
}

/** Request fields for validated BYOK credentials, current or earlier shape. */
export function byokBody(byok) {
  const search = byok.searchKey !== undefined
    ? { [`${byok.search}_api_key`]: byok.searchKey }
    : { serper_api_key: byok.serperKey };
  return {
    llm_provider: byok.provider,
    llm_api_key: byok.llmKey,
    ...search,
    ...(byok.model ? { llm_model: byok.model } : {}),
  };
}

export function getByok() {
  const raw = byokSlot.read();
  if (raw === null) return null;
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    // JSON syntax and schema failures share a safe error, never secret bytes.
    return validateByok(null);
  }
  return validateByok(parsed);
}

export function setByok(creds) {
  return byokSlot.write(creds === null ? null : JSON.stringify(validateByok(creds)));
}

/* ── An account's keys ────────────────────────────────────────────────
 * Saved with the account on the server (api/account_keys.py): the page sends
 * them once, when they are saved (saveKeys below), and from then on the
 * account's requests carry no keys and the server uses the saved ones. The
 * browser keeps none. The server says that keys are saved, which provider
 * and model, and the last four characters of each; never a key.
 *
 * The key form's box, "Save these keys to my account", starts ticked. An
 * account that unticks it keeps its keys in the tab's slot above and sends
 * them with each request, as every account did before; nothing is saved.
 * Someone who unticks the box has decided for this device, so the form opens
 * unticked there from then on, or their next save would store keys they
 * declined to store. The decision is a mark with no key in it: a setting,
 * not a credential, so signing out leaves it and ticking the box again
 * removes it. A browser whose storage cannot be read has recorded no such
 * decision, and the box is ticked there: saving to the account needs no
 * browser storage. */
const SAVE_OFF_KEY = "byok-remember-off";    // named when the box kept keys in the browser (#407, #408)

/** Whether the form's box should start ticked on this device. */
export function keySavingWanted() {
  try { return globalThis.localStorage.getItem(SAVE_OFF_KEY) === null; }
  catch { return true; }
}

/** Record the choice made at a save: ticked removes the mark, unticked sets it. */
export function setKeySavingWanted(wanted) {
  try {
    if (wanted) globalThis.localStorage.removeItem(SAVE_OFF_KEY);
    else globalThis.localStorage.setItem(SAVE_OFF_KEY, "1");
  } catch { /* The choice is then not remembered; the keys were handled already. */ }
}

/* For a few hours on 2026-11-15 (#407, #408) the box kept a copy of the keys
 * in this browser's local storage. Nothing writes or reads that copy any
 * more: a browser is the wrong place for an account's settings and a poor
 * place for a credential. This removes one left behind, at boot and at
 * sign-out. False when the browser refused the removal. */
const LEFTOVER_KEY = "byok-remembered-v1";
export function discardBrowserKeys() {
  try { globalThis.localStorage.removeItem(LEFTOVER_KEY); return true; }
  catch { return false; }
}

/* A BYOK run gets no owner tag server-side (see api/access.py) and so never
 * appears in GET /api/runs for anyone. Its opt-in acceptance receipt is a
 * separate expiring read capability, not an owner directory. The sidebar still needs *something*
 * to show, so this keeps a session-only list of the run ids they submitted:
 * gone the moment the tab closes (sessionStorage, not localStorage), fully
 * populated for as long as it's open. */

const BYOK_RUNS_KEY = "byok-runs";

export function getByokRuns() {
  try {
    const entries = JSON.parse(sessionStorage.getItem(BYOK_RUNS_KEY));
    // Browser storage can contain stale but valid JSON. A non-array must not
    // crash accepted-run navigation/refresh merely because parsing succeeded.
    return Array.isArray(entries) ? entries.filter((entry) => entry
      && typeof entry.run_id === "string" && typeof entry.topic === "string") : [];
  } catch {
    return [];
  }
}

export function addByokRun(runId, topic) {
  const runs = getByokRuns();
  runs.unshift({ run_id: runId, topic });
  sessionStorage.setItem(BYOK_RUNS_KEY, JSON.stringify(runs));
}

// Called after a successful deleteRun() so a removed BYOK run does not
// reappear in the sidebar on the next refresh — the server-side directory
// is gone, but this session list is a separate, client-only record of it.
export function removeByokRun(runId) {
  const runs = getByokRuns().filter((r) => r.run_id !== runId);
  sessionStorage.setItem(BYOK_RUNS_KEY, JSON.stringify(runs));
}

/* What a refused request said, when the refusal is a list of field problems.
 *
 * A malformed request is refused with one entry per problem: where, which
 * rule, and a sentence. Handed to Error as it is, that list became the text
 * "[object Object]". The sentences are the server's own and name no value,
 * so they can be shown; the validator's "Value error, " prefix is dropped
 * because it is about the validator, not about what to change. Anything
 * that is not such a list is left for the caller to read as before.
 */
function validationText(detail) {
  if (!Array.isArray(detail)) return null;
  const sentences = detail
    .map((problem) => {
      if (typeof problem?.msg !== "string" || !problem.msg) return "";
      // A rule about one field says which; a rule about the whole body speaks for itself.
      const field = Array.isArray(problem.loc) && problem.loc.length > 1 ? `${problem.loc.at(-1)}: ` : "";
      return field + problem.msg.replace(/^Value error, /, "");
    })
    .filter(Boolean);
  return sentences.length ? [...new Set(sentences)].join(" ") : null;
}

async function request(path, options = {}, responseBody = "auto") {
  const paidPost = options.method === "POST"
    && (/^\/api\/(runs|papers)$/.test(path) || /^\/api\/runs\/[^/]+\/resume$/.test(path));
  const acknowledgementUnknown = () => new ApiError(0,
    "The paid request may have been accepted, but its acknowledgement was not received. Look up saved receipts/history before submitting again.",
    "paid_ack_unknown");
  const stored = getAccessCode();
  const selection = accessSelection;
  const session = getSessionToken();
  const sessionAt = sessionSelection;
  const headers = {
    ...(stored ? { "X-Access-Code": stored } : {}),
    ...(session ? { Authorization: `Bearer ${session}` } : {}),
    ...(options.headers || {}),
  };

  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch (cause) {
    // Losing the response does not prove a paid POST never reached the server.
    // Never retry automatically or describe that ambiguous outcome as free.
    if (paidPost) throw acknowledgementUnknown();
    // The page says this in the reader's language by its code (app.js
    // errorText, result.js failureText). The English here is for whoever
    // shows the message as it is; it used to end by asking whether the
    // server was running, a question for someone who runs it themselves.
    throw new ApiError(0, "Cannot reach the server. Check your connection and try again.", "network_unreachable");
  }

  if (!response.ok) {
    // Compare both identity and generation: even selecting A -> B -> A is a
    // new choice, not authority for an old A response to clear that choice.
    if (response.status === 401 && stored && headers["X-Access-Code"] === stored
      && selection === accessSelection) setAccessCode(null);
    // A 401 that names a reason other than the session (an account without
    // keys, say) is a refusal of this request, not a sign-out.
    const reason = response.headers.get("X-Error-Code");
    const sessionDropped = Boolean(
      response.status === 401 && session && headers.Authorization === `Bearer ${session}`
      && sessionAt === sessionSelection && !reason
    );
    if (sessionDropped) {
      // Told before the body is read: another request refused meanwhile finds
      // no session to end, and the page it draws has to know why.
      setSessionToken(null);
      for (const listener of sessionEndedListeners) listener();
    }
    let detail = "";
    let auxiliary = null;
    let parsed = null;
    try {
      const body = await response.json();
      parsed = body && typeof body === "object" ? body : null;
      detail = validationText(body.detail) ?? body.detail ?? "";
      auxiliary = body.auxiliary_usage ?? null;
    } catch {
      detail = await response.text().catch(() => "");
    }
    // Additive response metadata keeps the legacy string detail contract.
    // Status 429 alone cannot distinguish daily quota from transient capacity.
    const code = sessionDropped ? "session_ended" : reason;
    throw new ApiError(response.status, detail, code, auxiliary, parsed, retryAfterSeconds(response.headers));
  }

  if (response.status === 204) return null;
  if (responseBody === "blob") return { body: await response.blob(), headers: response.headers };
  const type = response.headers.get("content-type") ?? "";
  try {
    return type.includes("application/json") ? await response.json() : await response.text();
  } catch (cause) {
    // A truncated 202 body loses the run capability just like a transport
    // failure. This is distinct from the explicit rejected HTTP path above.
    if (paidPost) throw acknowledgementUnknown();
    throw cause;
  }
}

const json = (body, receiptKey) => ({
  method: "POST",
  headers: { "Content-Type": "application/json", ...(receiptKey ? { "Idempotency-Key": receiptKey } : {}) },
  body: JSON.stringify(body),
});

/* Random receipt capabilities, not payloads or provider/access credentials.
 * Persistence is tab-session only. Denied storage latches into memory; the
 * caller must disclose that refresh cannot recover those entries. Unknown
 * saved bytes are never silently replaced with an empty, supposedly safe list.
 */
const receiptSlot = credentialSlot("sessionStorage", "paid-receipt-keys-v1");
export const receiptStorageDegraded = () => receiptSlot.degraded();
export function pendingReceiptKeys() {
  const raw = receiptSlot.read();
  if (raw === null) return [];
  try {
    const entries = JSON.parse(raw);
    if (!Array.isArray(entries) || entries.length > 256 || entries.some(entry => !entry
      || !/^v1\.[0-9]{10}\.[0-9a-f]{64}$/.test(entry.key)
      || !["run", "resume", "paper"].includes(entry.operation))) throw Error();
    return entries.map(({key, operation}) => ({key, operation}));
  } catch {
    throw new ApiError(0, "Saved receipt identities are unreadable; no paid request was sent.", "receipt_storage_corrupt");
  }
}
export function beginReceipt(operation = "run") {
  const entries = pendingReceiptKeys();
  if (entries.length >= 256 || !globalThis.crypto?.getRandomValues) {
    throw new ApiError(0, "A secure paid receipt cannot be created; no paid request was sent.", "receipt_creation_failed");
  }
  const random = globalThis.crypto.getRandomValues(new Uint8Array(32));
  const key = `v1.${Math.floor(Date.now() / 1000)}.${Array.from(random, n => n.toString(16).padStart(2, "0")).join("")}`;
  receiptSlot.write(JSON.stringify([...entries, {key, operation}]));
  return key;
}
export function forgetReceipt(key) {
  const remaining = pendingReceiptKeys().filter(entry => entry.key !== key);
  return receiptSlot.write(remaining.length ? JSON.stringify(remaining) : null);
}
export const clearReceiptJournal = () => receiptSlot.write(null);
export async function getPaidReceipt(key) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15_000);
  try {
    return await request("/api/receipts", {headers: {"Idempotency-Key": key}, signal: controller.signal});
  } finally { clearTimeout(timer); }
}

/* ── Runs ──────────────────────────────────────────────────────────── */

export const health = () => boundedRead("/health");
// Committed example reports; readable by anyone, so the landing can list them.
export const listSamples = () => boundedRead("/api/samples");
/** One sample's scorecard, as its run wrote it. Needs no credentials. */
export const sampleScores = (slug) => boundedRead(`/api/samples/${encodeURIComponent(slug)}/scores`);

// Verifies a code without storing it — the gate calls this with a candidate
// before persisting it, and once at boot with whatever is already stored (or
// none) to find out whether the deployment is gated at all. `timeoutMs` is the
// boot's bound (app.js BOOT_READ_TIMEOUT_MS): the page shows a loading view
// until it answers, and a check that never answers ends as one that could not
// reach the server. A code typed into the gate gets the 20 seconds of a write.
export const checkAccess = (code, { timeoutMs = 20000 } = {}) =>
  request("/api/access/check", { headers: code ? { "X-Access-Code": code } : {},
    signal: AbortSignal.timeout(timeoutMs) });

/* ── Accounts ─────────────────────────────────────────────────────────
 * Ungated: tells the gate what to offer. Sign-up and sign-in return the
 * session token once; the caller stores it with setSessionToken. */
export const authConfig = () => boundedRead("/api/auth/config");
export const register = (email, password, invite = null) =>
  request("/api/auth/register", { ...json({ email, password, ...(invite ? { invite } : {}) }), signal: AbortSignal.timeout(20000) });
export const login = (email, password) =>
  request("/api/auth/login", { ...json({ email, password }), signal: AbortSignal.timeout(20000) });
// Bounded, so a server that never answers cannot keep the page signed in:
// exitCredentials() forgets the token however this request ends.
export const logout = () => request("/api/auth/logout", {
  method: "POST",
  signal: AbortSignal.timeout(5000),
});
export const me = () => boundedRead("/api/auth/me");
// The token from a verification link; ungated, since the browser that opens
// the link need not be the one that signed up.
export const verifyEmail = (token) => request("/api/auth/verify", json({ token }));
export const correctEmail = (new_email, current_password) =>
  request("/api/auth/email/correct", {
    ...json({ new_email, current_password }), signal: AbortSignal.timeout(20000),
  });
export const resendVerification = () =>
  request("/api/auth/verify/resend", { method: "POST", signal: AbortSignal.timeout(20000) });
export const requestEmailChange = (new_email, current_password, invite = null) =>
  request("/api/auth/email-change", { ...json({ new_email, current_password, invite }), signal: AbortSignal.timeout(20000) });
export const resendEmailChange = () =>
  request("/api/auth/email-change/resend", { method: "POST", signal: AbortSignal.timeout(20000) });
export const cancelEmailChange = () =>
  request("/api/auth/email-change", { method: "DELETE", signal: AbortSignal.timeout(5000) });
export const previewEmailChange = (token) => boundedRead(`/api/auth/email-change/confirm?token=${encodeURIComponent(token)}`);
export const confirmEmailChange = (token) =>
  request("/api/auth/email-change/confirm", { ...json({ token }), signal: AbortSignal.timeout(20000) });
/* The two halves of a password reset by email: the address, answered the
 * same way whether or not an account has it; then the token from the link
 * with the new password. Neither needs a session. */
export const forgotPassword = (email) =>
  request("/api/auth/password/forgot", { ...json({ email }), signal: AbortSignal.timeout(20000) });
export const resetPassword = (token, new_password) =>
  request("/api/auth/password/reset", json({ token, new_password }));
/* Whether the account wants an email when one of its runs ends. */
export const setNotify = (enabled) =>
  request("/api/auth/notify", { ...json({ enabled }), signal: AbortSignal.timeout(20000) });
// What the providers say about a key set an account is about to save. One
// unbilled read per service; the answer carries no key. Bounded here as well
// as on the server, so a silent network cannot hold the form open.
export const checkKeys = (creds) => request("/api/keys/check", {
  ...json(byokBody(validateByok(creds))),
  signal: AbortSignal.timeout(20000),
});
// The keys saved with the signed-in account: what the server says about them
// (never a key), saving a set in place of any saved before, and removing them.
export const savedKeys = () => boundedRead("/api/auth/keys");
export const saveKeys = (creds) => request("/api/auth/keys", {
  ...json(byokBody(validateByok(creds))),
  method: "PUT",
  signal: AbortSignal.timeout(20000),
});
export const removeSavedKeys = () =>
  request("/api/auth/keys", { method: "DELETE", signal: AbortSignal.timeout(20000) });
// Another model for the saved keys. The model alone: the keys are not sent, and the page has none to send.
export const changeSavedModel = (model) => request("/api/auth/keys", {
  ...json({ llm_model: model }),
  method: "PATCH",
  signal: AbortSignal.timeout(20000),
});
// What the providers say about the saved set now: the page cannot send keys it never has again.
export const checkSavedKeys = () => request("/api/auth/keys/check", {
  method: "POST",
  signal: AbortSignal.timeout(20000),
});
// Both need the password again: a session alone cannot change or erase an account.
// The operator's console: answered only to an admin account (404 to anyone else).
export const adminAccounts = () => boundedRead("/api/admin/accounts");
export const adminBackups = () => boundedRead("/api/admin/backups");
export const adminFunnel = (days) => boundedRead(`/api/admin/funnel?days=${encodeURIComponent(days)}`);
export const adminLinkProbe = () => request("/api/admin/link-probe", { method: "POST" });
export const adminHelperCalls = () => boundedRead("/api/admin/helper-calls");
export const adminResetPassword = (userId, password) =>
  request(`/api/admin/accounts/${encodeURIComponent(userId)}/password-reset`, {
    ...json({ password }), signal: AbortSignal.timeout(20000),
  });
export const adminSetDisabled = (userId, password, disabled) =>
  request(`/api/admin/accounts/${encodeURIComponent(userId)}/disabled`, {
    ...json({ password, disabled }), signal: AbortSignal.timeout(20000),
  });
export const changePassword = (current_password, new_password) =>
  request("/api/auth/password", { ...json({ current_password, new_password }), signal: AbortSignal.timeout(20000) });
/* Every report of the signed-in account as one ZIP file. The server sends it
 * while it makes it and ends it after 15 minutes (api/account_export.py), so
 * this waits as long. A download that fails after a good answer has its
 * connection cut, and the body then fails to read. A proxy in between may
 * still end it normally, so the 22 bytes that close a ZIP file's directory
 * are looked for too, and a file without them is not handed on. */
export async function exportAccount() {
  try {
    const { body, headers } = await request("/api/auth/export", { signal: AbortSignal.timeout(15 * 60_000) }, "blob");
    if (!(await body.slice(-22).text()).startsWith("PK\x05\x06")) throw new Error("The file has no end.");
    const name = /filename="([\w.-]+)"/.exec(headers.get("Content-Disposition") ?? "")?.[1];
    return { blob: body, filename: name ?? "assessments.zip" };
  } catch (cause) {
    if (cause instanceof ApiError) throw cause;
    throw new ApiError(0, "The download was interrupted.", "export_interrupted");
  }
}
export const deleteAccount = (password) =>
  request("/api/auth/delete-account", { ...json({ password }), signal: AbortSignal.timeout(20000) });

// The first page keeps the address it always had; later pages add an offset.
// Bounded as a progress read is: the rail shows loading rows until it answers
// (sidebar.js), and a read that never answers must end as one that failed.
export const listRuns = (limit = 50, offset = 0) =>
  request(`/api/runs?limit=${limit}${offset ? `&offset=${offset}` : ""}`, { signal: AbortSignal.timeout(15_000) });

// Paid operations left today for the stored code; null when uncapped.
export const getQuota = () => boundedRead("/api/quota");
// Reader feedback on a delivered report: the caller's own answer, and one click to set it.
export const getFeedback = (runId) => boundedRead(`/api/runs/${runId}/feedback`);
export const sendFeedback = (runId, answer) => request(`/api/runs/${runId}/feedback`, {
  ...json(answer),
  signal: AbortSignal.timeout(15000),
});

// How the planner reads a topic. One small model call, outside the daily run
// quota; not a paid POST, so never receipted. With an access code it runs on
// the deployment's key. An account sends its own key set, as it does with a
// run, and the call is made on that set's model key.
// `signal` lets the page stop waiting (its Cancel). It ends this request
// only: the server's model call, a synchronous one in a worker thread, goes
// on to its answer, which nobody reads.
export const planTopic = (topic, { ownKeys = false, signal } = {}) => {
  const byok = ownKeys ? getByok() : null;
  return request("/api/plan", { ...json({ topic, ...(byok ? byokBody(byok) : {}) }), ...(signal ? { signal } : {}) });
};

export const startRun = ({
  topic,
  language,
  weight_profile,
  paper_id,
  paper_overrides,
  decision_context,
  search_plan,
}, receiptKey) => {
  const byok = getByok();
  return request("/api/runs", json({
    topic,
    // The API distinguishes "auto-detect" (null) from a forced value; the
    // empty string a <select> yields is neither.
    language: language || null,
    weight_profile: weight_profile || null,
    paper_id: paper_id || null,
    ...(paper_overrides && Object.keys(paper_overrides).length ? { paper_overrides } : {}),
    decision_context: decision_context || null,
    // Present only when the user confirmed a preview; omitted, the worker plans.
    ...(search_plan ? { search_plan } : {}),
    // Present only in BYOK mode — omitted (not null) so a plain run without
    // these keys still authorizes on the access code alone server-side.
    ...(byok ? byokBody(byok) : {}),
  }, receiptKey));
};

export const resumeRun = (runId, receiptKey) => {
  // Credentials are intentionally supplied again. The source run retains no
  // BYOK secret, and an access-code run is authorized by the normal header.
  const byok = getByok();
  return request(`/api/runs/${runId}/resume`, json({
    ...(byok ? byokBody(byok) : {}),
  }, receiptKey));
};

// Run-result and main-page reads share getProgress()'s 15-second bound,
// including the body: a read that never answers leaves a page waiting forever
// (#664, #818). A timeout reaches callers as an unreachable server so they
// show their existing failed-read state instead of the raw abort text.
// getProgress() keeps its own copy because its poller reads the abort as it is.
const READ_TIMEOUT_MS = 15_000;
async function boundedRead(path) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), READ_TIMEOUT_MS);
  try {
    return await request(path, { signal: controller.signal });
  } catch (cause) {
    // Before the headers, fetch itself rejects and request() already says
    // network_unreachable; after them, the body reader throws the abort.
    if (controller.signal.aborted) {
      throw new ApiError(0, "Cannot reach the server. Check your connection and try again.", "network_unreachable");
    }
    throw cause;
  } finally {
    clearTimeout(timer);
  }
}

export const getRun = (runId) => boundedRead(`/api/runs/${runId}`);

export async function getProgress(runId, since = 0) {
  // Bound only this idempotent read, including its response body. Aborting a
  // paid POST would not cancel provider work and must not share this timeout.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15_000);
  try {
    return await request(`/api/runs/${runId}/progress?since=${since}`, { signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export const cancelRun = (runId) =>
  request(`/api/runs/${runId}?intent=cancel`, { method: "DELETE", signal: AbortSignal.timeout(20000) });

// The state can change after the last poll. An explicit intent makes a stale
// button conflict instead of becoming a different destructive operation.
// A second GET before DELETE would still leave that race open.
export const deleteRun = (runId) =>
  request(`/api/runs/${runId}?intent=delete`, { method: "DELETE", signal: AbortSignal.timeout(20000) });

// For display; the Markdown download links to the saved file without ?view.
export const getReport = (runId) => boundedRead(`/api/runs/${runId}/report?view=display`);

/* The PDF endpoint emits one exact Content-Disposition shape: an ASCII
 * fallback followed by RFC 5987 UTF-8. This is deliberately not a general
 * header parser; an absent, changed or malformed header keeps the link's
 * run-id fallback instead of guessing at a file name. */
export function reportPdfName(disposition, fallback) {
  const match = /^attachment; filename="[^"]+"; filename\*=UTF-8''([^;]+)$/.exec(disposition ?? "");
  if (!match) return fallback;
  try { return decodeURIComponent(match[1]) || fallback; }
  catch { return fallback; }
}

// The checked-in CI timing history puts the full tests/test_pdf_for_readers.py
// file at 1.6 s on Linux and 3.0 s on Windows, including multiple cold builds
// and reads. A 120 s request deadline is 40 times that Windows suite runtime;
// it is a wide margin, not a claim about the slowest possible production PDF.
const REPORT_PDF_READ_TIMEOUT_MS = 120_000;
export async function getReportPdf(runId) {
  const fallback = `${runId}.pdf`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REPORT_PDF_READ_TIMEOUT_MS);
  try {
    const response = await request(`/api/runs/${runId}/report.pdf`, { signal: controller.signal }, "blob");
    return {
      blob: response.body,
      filename: reportPdfName(response.headers.get("Content-Disposition"), fallback),
    };
  } finally {
    clearTimeout(timer);
  }
}

export const getArtifact = (runId, name) =>
  boundedRead(`/api/runs/${runId}/${name}`);

// The question a decision-support run was asked and what its report states.
// A read of the saved report, like the two above; nothing is computed by a model.
export const getDecision = (runId) => boundedRead(`/api/runs/${runId}/decision`);

/* ── Papers ────────────────────────────────────────────────────────── */

export function uploadPaper(file, receiptKey) {
  const form = new FormData();
  form.append("file", file);
  // Extraction is an LLM call, so it is billed to somebody. A visitor on
  // their own keys sends them here for the same reason they send them with a
  // run: without this the endpoint answered 401 to everyone without a code,
  // and attaching a paper — half of what the composer offers — was closed to
  // exactly the people the BYOK path exists for.
  //
  // No search key is sent: extraction reads the PDF and calls the model,
  // and never searches. The visitor's chosen model applies here too.
  const byok = getByok();
  if (byok) {
    form.append("llm_provider", byok.provider);
    form.append("llm_api_key", byok.llmKey);
    if (byok.model) form.append("llm_model", byok.model);
  }
  // No Content-Type header: the browser must set it so the multipart
  // boundary matches the body it generates.
  return request("/api/papers", { method: "POST", body: form,
    headers: receiptKey ? {"Idempotency-Key": receiptKey} : {} });
}
