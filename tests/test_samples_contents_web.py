"""The sample reader links each report section from a contents list (#285).

A report runs to eight sections and the reader showed it as one long scroll.
The served reader modules run in Node against a minimal DOM built from the
served page and the served samples; result.js is replaced by a renderer that
emits only the <h2> headings, as test_samples_title_web.py explains. Layout,
print and keyboard behaviour need a real browser and are covered by
e2e/browser_smoke.py.

The fragment scenario guards a trap: a contents link changes only the URL's
fragment, and Chromium fires popstate for that, which the reader treated as
Back/Forward and answered by reading and rendering the sample again.
"""

import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

from api.main import app

_SCRIPT = Path(__file__).with_name("js") / "samples_contents_contract.mjs"
_RESULT_STUB = """\
export const renderMarkdown = (md) => [...md.matchAll(/^## (.*)$/gm)].map(([, text]) => `<h2>${text}</h2>`).join("");
export const citationIndex = () => (globalThis.lastIndex = new Map(globalThis.referenceList));
export const decisionBrief = ({ scores, markdown, references, ...rest }) =>
  (scores && typeof scores.overall_score === "number"
    ? { overall: scores.overall_score, markdown, references, extra: Object.keys(rest),
        verdict: String(rest.conclusion?.verdict) } : null);
export function renderDecisionBrief(data, { note = "" } = {}) {
  const node = document.createElement("section");
  node.className = "brief";
  Object.assign(node.dataset, { overall: String(data.overall), note, markdown: data.markdown,
    references: data.references === globalThis.lastIndex ? "the report's own" : String(data.references),
    extra: data.extra.join(","), verdict: data.verdict });
  return node;
}
// The card's name as the real sampleTitle chooses it: the Chinese name in the Chinese interface.
import { language as uiLanguage } from "./i18n.js";
export function sampleTitle(sample) {
  const named = uiLanguage() === "Simplified Chinese" && typeof sample?.title_zh === "string" && sample.title_zh.trim();
  return named ? sample.title_zh.trim() : String(sample?.title ?? sample?.slug ?? "");
}
// The order as the real samplesInOrder gives it: in the Chinese interface the Chinese reports follow the first.
export function samplesInOrder(samples) {
  if (uiLanguage() !== "Simplified Chinese") return samples;
  const inChinese = (sample) => sample?.language === "Simplified Chinese";
  const rest = samples.slice(1);
  return [...samples.slice(0, 1), ...rest.filter(inChinese), ...rest.filter((sample) => !inChinese(sample))];
}
// The card's facts as the real sampleFacts shapes them, in words a test can tell apart.
export function sampleFacts(sample) {
  const scored = typeof sample?.overall_score === "number";
  return {
    verdict: scored ? `verdict ${sample.overall_score}` : null,
    tone: scored ? (sample.overall_score >= 70 ? "success" : "warning") : null,
    trl: typeof sample?.trl_score === "number" ? `TRL ${sample.trl_score}` : null,
    language: sample?.language ? `in ${sample.language}` : null,
  };
}
export function renderScorecard(scores, sources = null) {
  const node = document.createElement("section");
  node.className = "scorecard";
  Object.assign(node.dataset, { overall: String(scores.overall_score), sources: String(sources) });
  return node;
}
export function attachCitations(node) { globalThis.cited?.push(node.className); }
// The conclusion card as the real decisionVerdict and renderDecisionVerdict
// shape it, in values a test can read: undefined (a failed read) is a card
// saying so, a reply not asked is no card.
export const decisionVerdict = (reply) => (reply === undefined ? { state: "unread", verdict: null }
  : reply?.asked === true ? { state: reply.conclusion?.status ?? "unread", verdict: reply.conclusion?.verdict ?? null,
    section: reply.conclusion?.section ?? null, needle: reply.conclusion?.needle ?? null } : null);
export function renderDecisionVerdict(view, { onOpen = null } = {}) {
  const node = document.createElement("section");
  node.className = "verdict-card";
  Object.assign(node.dataset, { state: view.state, verdict: String(view.verdict), opens: String(typeof onOpen) });
  node.open = () => onOpen(view.needle, view.section);
  return node;
}
// The block of the article holding the passage, by its heading here: the stub renderer draws only headings.
export const passageIn = (blocks, _needle, section) => blocks.findIndex((block) => block.textContent === section);
"""


@pytest.mark.parametrize("scenario", [
    "each_sample", "rebuilt", "fragment", "failed_read", "failed_read_stale",
    "sample_read_timeout:report", "sample_read_timeout:scorecard",
    "sample_read_timeout:decision", "sample_list_timeout",
    "deep_link:initial", "deep_link:back", "deep_link:delayed", "deep_link:retry",
    "deep_link:no_fragment", "deep_link:unknown",
    "wide", "narrow", "no_headings",
    "scorecard", "scorecard_missing",
    "cards", "cards_without_scores", "evidence",
    "next_create", "next_sign_in", "next_without_accounts", "next_when_sign_up_is_not_said",
    "next_pending:success", "next_pending:failure",
    "decision", "decision_with_scores", "decision_open", "decision_not_asked", "first_card_is_the_decision",
    "skeleton", "skeleton_empty", "skeleton_failed", "notice", "dates", "neighbours", "focus", "marking", "marking_without_observer",
    "reading_position:remembered", "reading_position:back", "reading_position:overtaken",
    "reading_position:section", "reading_position:within",
    "others:named", "others:list", "others:choose", "others:position", "others:unknown", "others:failed", "others:wide",
    "served:ready", "served:other", "served:read_failed", "served:all_failed", "served:list_failed",
    "export", "name:open", "name:loading", "name:failed", "name:list_failed",
    *(f"decision_unread:{number}" for number in range(3)),
    *(f"next_when_the_question_fails:{number}" for number in range(6)),
])
def test_contents_follow_the_open_sample(scenario):
    """Counter ids, one list per render, and fragment links that do not reload the sample.

    #539 left shared-section focus on the page body.
    #603 left card and Previous/Next activation focus on the page body after redraw.
    #698 left a reader who came Back from another sample at the top of this one.
    #1277 opened a phone on the cards of every sample at the address of one.
    #1326 left a phone's first screen without the name of the sample on it.
    """
    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing seam"
    client = TestClient(app)
    page = client.get("/samples")
    listed = client.get("/api/samples")
    assert page.status_code == 200 and listed.status_code == 200
    markdown = {}
    decisions = {}
    for sample in listed.json():
        served = client.get(f"/api/samples/{sample['slug']}")
        assert served.status_code == 200, sample["slug"]
        markdown[sample["slug"]] = served.text
        answered = client.get(f"/api/samples/{sample['slug']}/decision")
        assert answered.status_code == 200, sample["slug"]
        decisions[sample["slug"]] = answered.json()
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name in ("samples.js", "samples_i18n.js", "i18n.js", "contents.js", "source_export.js"):
            served = client.get(f"/static/js/{name}")
            assert served.status_code == 200, name
            (work / name).write_text(served.text, encoding="utf-8")
        (work / "result.js").write_text(_RESULT_STUB, encoding="utf-8")
        (work / "input.json").write_text(
            json.dumps({"html": page.text, "samples": listed.json(), "markdown": markdown, "decisions": decisions},
                       ensure_ascii=False),
            encoding="utf-8")
        name, _, variant = scenario.partition(":")
        result = subprocess.run([node, str(_SCRIPT), str(work), name, *([variant] if variant else [])],
                                capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {name}" in result.stdout
