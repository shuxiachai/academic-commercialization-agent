/* The sources of a report as a BibTeX or RIS file, for a reference manager.
 *
 * Only what was saved goes into the file. A source has no authors here, so
 * neither has the file, and a field the source lacks is left out. Titles come
 * from other sites: toBibtex escapes what BibTeX reads as its own, and in both
 * formats a value stays on one line, so that none starts a field or an entry.
 *
 * A source is { id, title, publisher, date, doi, url, accessed, credibility };
 * only `id` and `title` are required. The letter of the ID tells its kind. */

const KINDS = {
  A: { bibtex: "article", ris: "JOUR" },
  P: { bibtex: "patent", ris: "PAT" },
};
const OTHER = { bibtex: "misc", ris: "ELEC" };
const kindOf = (id) => KINDS[id[0]] ?? OTHER;

/** One line: every run of white space and control characters is a space. */
const oneLine = (value) => String(value ?? "").replace(/[\s\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, " ").trim();

const BIBTEX_SPECIAL = {
  "\\": "\\textbackslash{}", "{": "\\{", "}": "\\}", "%": "\\%", "&": "\\&", "$": "\\$", "#": "\\#",
  "_": "\\_", "^": "\\textasciicircum{}", "~": "\\textasciitilde{}",
};
const bibtexText = (value) => oneLine(value).replace(/[\\{}%&$#_^~]/g, (char) => BIBTEX_SPECIAL[char]);
/** An address or a DOI is read as it stands, so a backslash before "_" or "%"
 * would become part of it. Only what could end the field is encoded. */
const bibtexVerbatim = (value) => oneLine(value).replace(/[\\{}]/g, encodeURIComponent);
/** What an entry's key can hold in both formats. */
const keyOf = (id) => oneLine(id).replace(/[^\w:-]/g, "");

/** The publisher of a paper is mostly its journal. These are not one. */
const PUBLISHERS = /^(?:Zenodo|arXiv|IEEE)$|Elsevier|Springer Science|Publishing|Preprints/;
/** Nor did these databases publish what they list. */
const DATABASES = ["OpenAlex", "Semantic Scholar"];
/** The same pattern as result.js PATENT_SITE_SUFFIX (the test compares the two). */
const PATENT_SITE_SUFFIX = /\s+-\s+Google Patents(?=\.\s|\.?$)/u;
/** "US9876543B2 - " before the title of a patent. */
const PATENT_NUMBER = /^([A-Z]{2}\d+(?:[A-Z]\d?)?)\s+-\s+/;

/** A patent's title without the site's name, and the number it started with. */
function patentTitle(saved) {
  const title = saved.replace(PATENT_SITE_SUFFIX, "");
  const number = PATENT_NUMBER.exec(title);
  const rest = number ? title.slice(number[0].length) : title;
  return rest.trim() ? { title: rest, number: number?.[1] } : { title: saved };
}

/** What a reference manager is told of a source: { title, number, journal, publisher }. */
function described(source) {
  const title = oneLine(source.title);
  const publisher = oneLine(source.publisher);
  if (source.id[0] === "P") {
    return { ...patentTitle(title), publisher: publisher === "Google Patents" ? "" : publisher };
  }
  if (source.id[0] !== "A" || PUBLISHERS.test(publisher)) return { title, publisher };
  return { title, journal: DATABASES.includes(publisher) ? "" : publisher };
}

/** "2024", "2024-05" or "2024-05-17", or null for anything else. */
const readDate = (value) => /^\d{4}(?:-\d{2}(?:-\d{2})?)?$/.exec(oneLine(value))?.[0] ?? null;
/** RIS writes a date as YYYY/MM/DD/, with nothing between the slashes for what is unknown. */
const risDate = (date) => {
  const [year, month = "", day = ""] = date.split("-");
  return `${year}/${month}/${day}/`;
};

export function toBibtex(sources) {
  return sources.map((source) => {
    const date = readDate(source.date);
    const { title, number, journal, publisher } = described(source);
    const fields = [
      ["title", bibtexText(title)],
      ["number", bibtexText(number)],
      ["journal", bibtexText(journal)],
      ["publisher", bibtexText(publisher)],
      ["date", date],
      ["year", date?.slice(0, 4)],
      ["doi", bibtexVerbatim(source.doi)],
      ["url", bibtexVerbatim(source.url)],
      ["urldate", readDate(source.accessed)],
      ["note", source.credibility && `Credibility: ${bibtexText(source.credibility)}`],
    ].filter(([, value]) => value);
    return `@${kindOf(source.id).bibtex}{${keyOf(source.id)},\n`
      + `${fields.map(([name, value]) => `  ${name} = {${value}}`).join(",\n")}\n}\n`;
  }).join("\n");
}

export function toRis(sources) {
  return sources.map((source) => {
    const date = readDate(source.date);
    const accessed = readDate(source.accessed);
    const { title, number, journal, publisher } = described(source);
    const fields = [
      ["TY", kindOf(source.id).ris],
      ["ID", keyOf(source.id)],
      ["TI", title],
      ["SN", number],
      ["T2", journal],
      ["PB", publisher],
      ["PY", date?.slice(0, 4)],
      ["DA", date && risDate(date)],
      ["DO", oneLine(source.doi)],
      ["UR", oneLine(source.url)],
      ["Y2", accessed && risDate(accessed)],
      ["N1", source.credibility && `Credibility: ${oneLine(source.credibility)}`],
    ].filter(([, value]) => value);
    return `${fields.map(([tag, value]) => `${tag}  - ${value}\r\n`).join("")}ER  - \r\n`;
  }).join("\r\n");
}

const FORMATS = [
  ["BibTeX", "bib", toBibtex, "application/x-bibtex"],
  ["RIS", "ris", toRis, "application/x-research-info-systems"],
];

function save(text, type, filename) {
  const href = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }));
  const link = document.createElement("a");
  link.href = href;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  // A browser may still be reading the object URL after the click returns.
  setTimeout(() => URL.revokeObjectURL(href), 60_000);
}

/** The two buttons under their label, or null when there is nothing to export.
 * `name` is the file's name without its extension. */
export function sourceExport(sources, name, label) {
  if (!sources.length) return null;
  const group = document.createElement("div");
  group.className = "source-export";
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", label);
  const words = document.createElement("span");
  words.className = "source-export__label";
  words.textContent = label;
  group.append(words);
  for (const [format, extension, write, type] of FORMATS) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "source-export__button";
    button.textContent = format;
    button.addEventListener("click", () => save(write(sources), type, `${name}.${extension}`));
    group.append(button);
  }
  return group;
}
