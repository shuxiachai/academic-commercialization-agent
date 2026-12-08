/* #819: a toast lasts as long as its words, and waits while a pointer rests on it. */
import assert from 'node:assert/strict';
import { toastDuration, showToast } from '../../web/static/js/toast.js';

const words = (n) => Array.from({length: n}, (_, i) => `w${i}`).join(' ');

// ── How long it stays, in both interface languages ──────────────────────────
assert.equal(toastDuration('The run could not be deleted. Retry later.'), 4600); // 8 words
assert.equal(toastDuration(words(15)), 4600, 'up to 15 words keeps the old 4.6 s');
assert.equal(toastDuration(words(28)), 7368, '28/228*60000 = 7368 ms, the issue table');
assert.equal(toastDuration(words(400)), 20000, 'a long message stops at the cap');
assert.equal(toastDuration('运行无法删除，请稍后再试'), 4600, 'short Chinese keeps 4.6 s');
assert.equal(toastDuration('错'.repeat(53)), 12471, '53/255*60000 = 12471 ms, the issue table');
assert.equal(toastDuration('错'.repeat(500)), 20000, 'Chinese stops at the cap too');
assert.equal(toastDuration(''), 4600, 'nothing to read still leaves after 4.6 s');
assert.equal(toastDuration('上传失败: missing %PDF- header'), 5412,
  'any CJK in a mixed message switches to character timing: 23 characters, deliberately longer');

// ── A fake clock, fake timers, and a fake element ───────────────────────────
let now = 1000;   // non-zero on purpose: a bug that treats 0 as "unset" must show
let nextId = 1;
const timers = new Map();

function element() {
  const el = {className: '', textContent: '', removed: false, handlers: {}};
  el.addEventListener = (type, listener) => { el.handlers[type] = listener; };
  el.remove = () => { el.removed = true; };
  return el;
}

Date.now = () => now;
globalThis.setTimeout = (callback, ms) => {
  const id = nextId++;
  timers.set(id, {callback, at: now + ms});
  return id;
};
globalThis.clearTimeout = (id) => timers.delete(id);
globalThis.document = {createElement: () => element()};

const container = () => ({items: [], append(el) { this.items.push(el); }});
const only = () => [...timers.entries()][0][1];

// ── The pointer holds a toast, and the clock keeps running while it does ────
const one = container();
showToast(one, words(28), 'error');
const toast = one.items[0];
assert.equal(toast.className, 'toast toast--error');
assert.equal(toast.textContent, words(28));
assert.equal(timers.size, 1, 'a toast starts exactly one timer');
assert.equal(only().at, now + 7368, 'the timer is the reading time');

toast.handlers.mouseenter();
assert.equal(timers.size, 0, 'resting on the toast cancels its timer');

now += 1000;
toast.handlers.mouseleave();
assert.equal(timers.size, 1, 'leaving before time is up re-arms one timer');
assert.equal(only().at, 1000 + 7368, 'the re-armed timer still ends at the original deadline');
only().callback();
assert.equal(toast.removed, true);

// ── A pointer that stayed past the deadline loses the toast on leaving ──────
timers.clear();
const two = container();
showToast(two, 'short message');
const held = two.items[0];
held.handlers.mouseenter();
now += 60_000;
held.handlers.mouseleave();
assert.equal(held.removed, true, 'a pointer that outlasted the toast still removes it');
assert.equal(timers.size, 0, 'nothing is left armed');

// ── Two toasts keep their own timers ────────────────────────────────────────
timers.clear();
const three = container();
showToast(three, 'one');
showToast(three, words(40));
assert.equal(three.items.length, 2);
assert.equal(timers.size, 2, 'each toast keeps its own timer');

console.log('PASS toast timing');
