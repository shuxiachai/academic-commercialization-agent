/* Topic-shape checks used before a paid run starts, and the language a shown
 * topic is marked with. */

const EAST_ASIAN_SCRIPT_RE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;

// These patterns intentionally recognise requests, not subject domains. A
// topic about poetry-generation technology is valid research; an imperative
// asking this assessment service to write a poem is almost certainly a wrong
// task. Keeping the anchor and output nouns narrow favours precision over
// catching every possible non-research request.
const ENGLISH_CONTENT_REQUEST_RE = /^(?:please\s+)?(?:write|tell|make|create|compose)\s+(?:me\s+)?(?=.{0,64}\b(?:poem|joke|story|recipe|song|email|essay)\b)/iu;
const EAST_ASIAN_CONTENT_REQUEST_RE = /^(?:请|帮我|给我)(?=.{0,24}(?:写|讲|编|创作|生成))(?=.{0,24}(?:诗|笑话|故事|菜谱|食谱|歌曲|邮件|作文))/u;

/**
 * Return true only for topics that are very likely too broad for three-domain
 * retrieval. This is a confirmation prompt, not validation: two-word topics
 * can be legitimate, while silently spending a search quota on "AI education"
 * already produced zero validated academic sources in production.
 *
 * A paper supplies the missing scope, so its extracted topic is never warned
 * on length alone. Different thresholds are intentional because languages
 * without spaces encode a useful phrase in characters rather than tokens.
 */
export function needsScopeWarning(value, { hasPaper = false } = {}) {
  const topic = String(value ?? "").trim();
  if (
    ENGLISH_CONTENT_REQUEST_RE.test(topic)
    || EAST_ASIAN_CONTENT_REQUEST_RE.test(topic)
  ) return true;

  // A paper supplies scope for a short title, but it cannot turn an explicit
  // content-generation command into a commercialization research question.
  if (hasPaper) return false;
  if (EAST_ASIAN_SCRIPT_RE.test(topic)) {
    const compact = topic.replace(/[\p{P}\p{S}\s]/gu, "");
    return compact.length < 8;
  }

  const tokens = topic.match(/[\p{L}\p{N}]+/gu) ?? [];
  return tokens.length < 3;
}

// The scripts whose letters settle a topic's language (WCAG 3.1.2, Language of
// Parts). Nothing records the language a topic was typed in, and the report
// language is not a stand-in for it, so only the topic's own characters count.
const KANA_RE = /[\p{Script=Hiragana}\p{Script=Katakana}]/u;
const HANGUL_RE = /\p{Script=Hangul}/u;
const HAN_RE = /\p{Script=Han}/u;
const ARABIC_LETTER_RE = /(?=\p{Script=Arabic})\p{L}/gu;
// The letters of the Arabic alphabet (hamza to yeh, and the tatweel). Persian,
// Urdu, Pashto, Kurdish and others write in the same script but add letters of
// their own (پ چ ژ گ ک ی ٹ ڈ ے ...), so a topic carrying one is not Arabic.
const ARABIC_ALPHABET_RE = /^[\u0621-\u063A\u0640-\u064A]$/u;
// Two Latin words in a row: an English (or French...) phrase beside the rest,
// not an acronym or a name such as "LLM" or "CRISPR-Cas9" inside Chinese text.
const LATIN_PHRASE_RE = /\p{Script=Latin}[\p{Script=Latin}\p{N}\p{Pd}'’.]*\s+\p{Script=Latin}/u;

/**
 * The language tag a topic's characters settle, or null when they do not.
 *
 * - Kana is Japanese ("ja"), with or without the Han characters beside it.
 *   Hangul is Korean ("ko"), Hanja included. Han characters alone are "zh":
 *   they do not tell Simplified from Traditional Chinese (the report's zh-CN
 *   and zh-TW), and a Japanese topic written only in kanji reads as Chinese.
 * - Arabic letters are "ar" while every one of them is in the Arabic alphabet;
 *   a Persian or Urdu letter makes it null.
 * - Latin letters do not say which language they spell: null, so the element
 *   keeps the interface's language. That is "en" in the English interface and
 *   "zh-CN" in the Chinese one, where an English topic is then marked Chinese.
 * - A mixed topic, an English phrase beside a Chinese one or kana beside
 *   Hangul or Arabic, is null for the same reason. A Latin acronym or name
 *   inside a Chinese, Japanese, Korean or Arabic topic does not make it mixed.
 * - An empty or missing topic is null. A run id shown in its place is not a
 *   topic: callers pass the topic, never the text that stands in for it.
 */
export function topicLanguage(value) {
  if (typeof value !== "string") return null;
  const topic = value.trim();
  if (!topic || LATIN_PHRASE_RE.test(topic)) return null;
  const kana = KANA_RE.test(topic);
  const hangul = HANGUL_RE.test(topic);
  const han = HAN_RE.test(topic);
  const arabic = topic.match(ARABIC_LETTER_RE) ?? [];
  if (arabic.length) {
    if (kana || hangul || han) return null;
    return arabic.every((letter) => ARABIC_ALPHABET_RE.test(letter)) ? "ar" : null;
  }
  if (kana && hangul) return null;
  if (kana) return "ja";
  if (hangul) return "ko";
  return han ? "zh" : null;
}

/** Mark an element that shows a topic with the topic's language, or remove a
 * mark an earlier topic left (the run heading is reused by every run). */
export function markTopicLanguage(element, topic) {
  const tag = topicLanguage(topic);
  if (tag) element.lang = tag;
  else element.removeAttribute("lang");
  return element;
}

/** A topic as it is compared or searched: case, letter width, spacing and
 * punctuation aside, so "Hyperloop." and "ｈｙｐｅｒｌｏｏｐ" match "hyperloop".
 * The suffixes that name languages (C++, C#) are kept as words, so they do not
 * collapse into C. */
export function topicKey(topic) {
  return typeof topic === "string"
    ? topic.normalize("NFKC").toLowerCase()
      .replace(/(\p{L})\s*\+\+/gu, "$1plusplus")
      .replace(/(\p{L})\s*#/gu, "$1sharp")
      .replace(/[\p{P}\p{S}\s]+/gu, " ").trim()
    : "";
}
