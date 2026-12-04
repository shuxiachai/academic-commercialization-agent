/** A topic as it is compared: case, letter width, spacing and punctuation
 * aside, so "Hyperloop." and "hyperloop" are one topic. The suffixes that
 * name languages (C++, C#) are kept as words, so they do not collapse into
 * C. Nothing cleverer: two wordings of one subject are two topics here, and
 * the notice that follows from this says only that the topics differ.
 * Compare (compare.js) and the run search (sidebar.js) both use it. */
export const topicKey = (topic) => (typeof topic === "string"
  ? topic.normalize("NFKC").toLowerCase()
    .replace(/(\p{L})\s*\+\+/gu, "$1plusplus")
    .replace(/(\p{L})\s*#/gu, "$1sharp")
    .replace(/[\p{P}\p{S}\s]+/gu, " ").trim() : "");
