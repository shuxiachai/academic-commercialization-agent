/* Toast lifetime: long enough to read, and held while a pointer rests on it.
 *
 * Every toast used to leave after 4.6 s however long its message was. Measured with
 * the IReST reading speeds (228 English words a minute, 255 Chinese characters a
 * minute), 10 English and 14 Chinese messages in this interface need longer than that;
 * the longest, paid_receipt_unknown, is 28 words / 53 characters — 7.4 s and 12.5 s.
 * WCAG 2.2.1 counts a message that removes itself as a time limit (#819).
 *
 * So a toast now lasts at least 4.6 s and as long as its message takes to read, capped
 * at 20 s. The time is clamp(reading time, 4.6 s, 20 s) rather than "4.6 s plus the
 * remainder": that reproduces the measurements above exactly (28 words -> 7.37 s,
 * 53 characters -> 12.47 s) and still gives 4.6 s to anything up to 15 words.
 *
 * On a device whose pointer hovers and is precise, the toast takes pointer events and
 * waits while that pointer rests on it, leaving once the pointer has gone and its time
 * is up. A phone never matches that media query, so the toast keeps pointer-events:
 * none and a tap still reaches the report beneath (#219).
 *
 * Kept out of app.js and admin.js because both pages need it and both had their own
 * copy: app.js's browser contracts strip and inject its imports, so a module this small
 * is far easier to test on its own (tests/js/toast_timing_contract.mjs) than a function
 * buried in 4,837 lines. It touches no DOM at load time, which is what lets that
 * contract import it directly.
 */

const BASE_MS = 4_600;
const CAP_MS = 20_000;
const EN_WORDS_PER_MINUTE = 228;
const ZH_CHARS_PER_MINUTE = 255;

/* One CJK character switches the whole message to character timing. Deliberately
 * conservative: a mixed "上传失败: missing %PDF- header" is then timed as characters and
 * stays longer than an English reading of the same sentence would ask for. */
const CJK = /[\u3400-\u9fff\uf900-\ufaff]/;

/** How long a toast carrying this message must stay, in milliseconds. */
export function toastDuration(message) {
  const text = String(message ?? "");
  const characters = CJK.test(text);
  const units = characters
    ? [...text].filter((ch) => /\S/.test(ch)).length
    : text.trim().split(/\s+/).filter(Boolean).length;
  const perMinute = characters ? ZH_CHARS_PER_MINUTE : EN_WORDS_PER_MINUTE;
  const reading = Math.round((units / perMinute) * 60_000);
  return Math.min(CAP_MS, Math.max(BASE_MS, reading));
}

/** Append a toast, then remove it when its time is up unless a pointer is holding it. */
export function showToast(container, message, variant = "") {
  const el = document.createElement("div");
  el.className = `toast${variant ? ` toast--${variant}` : ""}`;
  el.textContent = message;
  container.append(el);

  const total = toastDuration(message);
  const deadline = Date.now() + total;
  let timer = setTimeout(() => el.remove(), total);

  // The pointer can only reach the toast where the stylesheet re-enables pointer
  // events, which it does inside @media (hover: hover) and (pointer: fine).
  el.addEventListener("mouseenter", () => clearTimeout(timer));
  el.addEventListener("mouseleave", () => {
    const left = deadline - Date.now();
    if (left <= 0) el.remove();
    else timer = setTimeout(() => el.remove(), left);
  });
}
