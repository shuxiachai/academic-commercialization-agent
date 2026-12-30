"""The sample reader names the browser tab after the open sample (#284).

Every /samples/<slug> page used to keep the static "Sample reports" title, so
tabs, bookmarks and history entries for different samples looked identical.
The served reader modules run in Node against a minimal DOM built from the
served page (its <title> and element ids) and the served sample list. Only
result.js is replaced: its renderer has its own test in test_samples.py, and
it imports the credentialed api.js, which this page must never load.
"""

import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

from api.main import app

_SCRIPT = Path(__file__).with_name("js") / "samples_title_contract.mjs"
_RESULT_STUB = """\
export const renderMarkdown = (md) => md;
export const citationIndex = () => new Map();
export const decisionBrief = ({ scores, markdown }) =>
  (scores && typeof scores.overall_score === "number" ? { overall: scores.overall_score, markdown } : null);
export function renderDecisionBrief(data, { note = "" } = {}) {
  const node = document.createElement("section");
  node.className = "brief";
  Object.assign(node.dataset, { overall: String(data.overall), note, markdown: data.markdown });
  return node;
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
"""


@pytest.mark.parametrize("scenario", [
    "index", "each_sample", "history", "language", "order", "article_lang",
    "article_lang_unknown", "unknown_slug",
    "stale_response", "list_failed", "empty_list",
])
def test_tab_title_follows_the_open_sample(scenario):
    """Deep links, Back/Forward and a language switch keep the title on the visible report."""
    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing seam"
    client = TestClient(app)
    page = client.get("/samples")
    listed = client.get("/api/samples")
    assert page.status_code == 200 and listed.status_code == 200
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        for name in ("samples.js", "samples_i18n.js", "i18n.js", "contents.js", "source_export.js"):
            served = client.get(f"/static/js/{name}")
            assert served.status_code == 200, name
            (work / name).write_text(served.text, encoding="utf-8")
        (work / "result.js").write_text(_RESULT_STUB, encoding="utf-8")
        (work / "input.json").write_text(
            json.dumps({"html": page.text, "samples": listed.json()}, ensure_ascii=False), encoding="utf-8")
        result = subprocess.run([node, str(_SCRIPT), str(work), scenario], capture_output=True,
                                text=True, encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout
