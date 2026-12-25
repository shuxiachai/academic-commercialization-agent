// run.js deletion(): the day a run's page and its row name, and from when the
// page makes a notice of it. TZ is the reader's zone, set by the test.
import assert from "node:assert/strict";

globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.sessionStorage = globalThis.localStorage;
globalThis.document = { documentElement: {}, querySelector: () => null, querySelectorAll: () => [] };
const i18n = await import("../../web/static/js/i18n.js");
const { deletion } = await import("../../web/static/js/run.js");

const deletes_after = "2027-03-03T23:30:00Z";
const at = Date.parse(deletes_after);
const day = 86_400_000;
const [english, chinese] = process.argv.slice(2);
const read = (now, state = "completed") => deletion({ deletes_after, state }, now);

i18n.setLanguage("English");
assert.deepEqual(read(at - 80 * day), { soon: false, date: english });
i18n.setLanguage("Simplified Chinese");
assert.deepEqual(read(at - 80 * day), { soon: false, date: chinese });

// The last 14 days begin exactly 14 days before the time, and last until the cleanup.
assert.equal(read(at - 14 * day - 1).soon, false);
assert.equal(read(at - 14 * day).soon, true);
assert.equal(read(at - 14 * day + 1).soon, true);
assert.equal(read(at + 1).soon, true);

assert.equal(read(at - day, "running"), null, "A run still going is not deleted");
for (const none of [null, undefined, "", "soon"]) assert.equal(deletion({ deletes_after: none, state: "completed" }), null);
assert.equal(deletion(), null);
console.log("PASS");
