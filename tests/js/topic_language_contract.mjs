// The language a shown topic is marked with (WCAG 3.1.2, Language of Parts).
//
// Runs the shipped topicLanguage() and markTopicLanguage() from topic.js. The
// rule they follow is written in the helper's comment; each case below is one
// line of it.
import assert from "node:assert/strict";
import fs from "node:fs";

const { markTopicLanguage, topicLanguage } = await import("../../web/static/js/topic.js");

// The browser smokes' own topic, read from where they define it so the two
// cannot drift apart: an English phrase followed by a Chinese one.
const smoke = fs.readFileSync(new URL("../../e2e/isolated_app.py", import.meta.url), "utf8");
const FIXTURE_TOPIC = [...smoke.match(/FIXTURE_TOPIC = \(([\s\S]*?)\)/)[1].matchAll(/"([^"]*)"/g)]
  .map((part) => part[1]).join("");
assert.match(FIXTURE_TOPIC, /^Browser smoke fixture .*\p{Script=Han}/u, "The fixture topic was read");

const scenarios = {
  scripts() {
    assert.equal(topicLanguage("钙钛矿太阳能电池的商业化"), "zh", "Han characters alone");
    assert.equal(topicLanguage("鈣鈦礦太陽能電池"), "zh", "Traditional characters are plain zh too");
    assert.equal(topicLanguage("ペロブスカイト太陽電池の商業化"), "ja", "Kana beside kanji");
    assert.equal(topicLanguage("ペロブスカイト"), "ja", "Kana alone");
    assert.equal(topicLanguage("페로브스카이트 태양전지 상용화"), "ko", "Hangul");
    assert.equal(topicLanguage("خلايا شمسية من البيروفسكايت"), "ar", "Arabic letters");
    assert.equal(topicLanguage("سلول خورشیدی پروسکایت"), null, "Persian letters are not Arabic");
  },
  latin() {
    assert.equal(topicLanguage("Perovskite solar cells for rooftops"), null, "Latin letters do not settle it");
    assert.equal(topicLanguage("Cellules solaires pérovskites"), null);
  },
  mixed() {
    assert.equal(topicLanguage(FIXTURE_TOPIC), null, "The fixture: an English phrase, then a Chinese one");
    assert.equal(topicLanguage("ペロブスカイト 페로브스카이트"), null, "Kana beside Hangul");
    assert.equal(topicLanguage("钙钛矿 خلايا"), null, "Han beside Arabic");
    assert.equal(topicLanguage("基于LLM的专利检索"), "zh", "An acronym inside Chinese text is not a second language");
    assert.equal(topicLanguage("CRISPR-Cas9 基因编辑的商业化"), "zh", "Nor is a name before it");
  },
  empty() {
    for (const value of ["", "   ", null, undefined, 42]) {
      assert.equal(topicLanguage(value), null, `${JSON.stringify(value)} has no language`);
    }
  },
  run_id() {
    assert.equal(topicLanguage("run-0001"), null);
    assert.equal(topicLanguage("3f2a9c1e-7b4d-4e8a-9f10-2c6d8e4b5a71"), null);
  },
  // The run heading is one element every run reuses: a later topic whose
  // language is not settled must not keep the earlier topic's mark.
  marking() {
    const element = { removeAttribute(name) { if (name === "lang") delete this.lang; } };
    assert.equal(markTopicLanguage(element, "钙钛矿太阳能电池"), element);
    assert.equal(element.lang, "zh");
    markTopicLanguage(element, "ペロブスカイト");
    assert.equal(element.lang, "ja");
    markTopicLanguage(element, "Perovskite solar cells");
    assert.equal("lang" in element, false, "The earlier mark is removed");
    markTopicLanguage(element, "");
    assert.equal("lang" in element, false);
  },
};

assert.ok(scenarios[process.argv[2]], "Unknown scenario");
await scenarios[process.argv[2]]();
console.log(`PASS ${process.argv[2]}`);
