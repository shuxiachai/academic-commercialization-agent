/* Field character-limit counter and polite screen-reader announcement.
 *
 * Shared by the main #topic composer (app.js) and the decision-context fields
 * (decision_context.js). Kept in its own module so both browser code and
 * composer_contract.mjs can exercise the same logic. */

export function fieldMaxLength(field, fallback = 0) {
  const attr = field?.getAttribute?.("maxlength");
  const raw = attr !== null && attr !== undefined ? attr : field?.maxLength;
  const max = Number(raw);
  if (Number.isFinite(max) && max > 0) return max;
  return Number.isFinite(fallback) && fallback > 0 ? fallback : 0;
}

export function nearLimit(length, max) {
  return max > 0 && length > Math.floor(max * 0.8);
}

export function remainingRoom(field, max = fieldMaxLength(field)) {
  if (!max) return Infinity;
  const value = String(field?.value ?? "");
  const start = typeof field?.selectionStart === "number" ? field.selectionStart : value.length;
  const end = typeof field?.selectionEnd === "number" ? field.selectionEnd : value.length;
  const selected = Math.max(0, end - start);
  return Math.max(0, max - (value.length - selected));
}

export function createLimitTracker({ liveEl = null, t }) {
  const states = new WeakMap();
  const stateFor = (field) => {
    let state = states.get(field);
    if (!state) {
      state = { reached: false, cut: false };
      states.set(field, state);
    }
    return state;
  };

  function noteBeforeInput(field, event, fallbackMax = 0) {
    const max = fieldMaxLength(field, fallbackMax);
    if (!max || !event) return;
    const isPaste = event.type === "paste" || event.inputType === "insertFromPaste" || event.inputType === "insertFromDrop";
    if (!isPaste) return;
    const inserted = event.type === "paste"
      ? String(event.clipboardData?.getData?.("text") ?? "")
      : String(event.data ?? event.dataTransfer?.getData?.("text") ?? "");
    if (inserted.length > remainingRoom(field, max)) {
      stateFor(field).cut = true;
    }
  }

  function sync(field, countEl, fallbackMax = 0) {
    const max = fieldMaxLength(field, fallbackMax);
    if (!max) return;
    const len = String(field?.value ?? "").length;
    const state = stateFor(field);
    if (len < max) {
      state.reached = false;
      state.cut = false;
      if (countEl) {
        countEl.textContent = nearLimit(len, max) ? `${len} / ${max}` : "";
        countEl.classList?.remove?.("is-limit");
      }
      return;
    }

    const wasReached = state.reached;
    const wasCut = state.cut;
    const notice = t(wasCut ? "field_limit_cut" : "field_limit_reached").replace("{limit}", String(max));
    if (countEl) {
      countEl.textContent = `${len} / ${max} · ${notice}`;
      countEl.classList?.add?.("is-limit");
    }
    if (liveEl && (!wasReached || wasCut)) {
      liveEl.textContent = notice;
    }
    state.reached = true;
    state.cut = false;
  }

  return { noteBeforeInput, sync };
}
