"""Sample reports readable without credentials (api/samples.py, /samples).

The point of the feature is that a visitor with no access code can see a
finished report, so the gate exemption is the behaviour under test. The
exemption is also the risk: it must cover only GET on the allowlisted
sample paths, and a slug must never become a filesystem path.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
import unittest
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from academic_agent.report_display import report_for_display
from api import access, sample_html, samples
from api.main import app

_REPO = Path(__file__).resolve().parent.parent


def _expected_scorecard(test, name, original):
    scores = json.loads(original)

    def replace(text, old, new):
        test.assertEqual(text.count(old), 1)
        return text.replace(old, new)

    if name == "pig-kidney-xenotransplantation.scores.json":
        scores["key_opportunities"][1] = replace(
            scores["key_opportunities"][1], "patents (PF4, PF5).", "patents."
        )
    elif name == "uhvdc-transmission-zh.scores.json":
        scores["patent_rationale"] = replace(
            scores["patent_rationale"], "PF2、PF3和PF4的分析也指出了", "分析也指出了"
        )
        scores["key_opportunities"][3] = replace(
            scores["key_opportunities"][3], "专利分析PF2也指出了", "专利分析也指出了"
        )
    return scores


class SampleCatalogTests(unittest.TestCase):

    def test_every_allowlisted_file_exists_and_is_a_report(self):
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                text = samples.read_sample(sample.slug)
                self.assertTrue(text.startswith("# "), text[:40])

    def test_listing_does_not_expose_file_paths(self):
        listed = samples.list_samples()
        self.assertEqual([item["slug"] for item in listed], [s.slug for s in samples.SAMPLES])
        for item in listed:
            self.assertNotIn("file", item)
            self.assertEqual(set(item), {"slug", "title", "title_zh", "topic", "committed", "commit", "model",
                                         "language", "decision", "overall_score", "trl_score"})

    def test_unknown_slug_is_a_key_error_not_a_path_lookup(self):
        for slug in ("nope", "../pyproject.toml", "..\\README.md", "README"):
            with self.subTest(slug=slug), self.assertRaises(KeyError):
                samples.read_sample(slug)
            with self.subTest(slug=slug, what="scores"), self.assertRaises(KeyError):
                samples.read_sample_scores(slug)

    def test_every_sample_has_the_scorecard_of_its_own_run(self):
        """A report without its score is half of what a run delivers.

        The scorecard is the file the run wrote beside the report. That it is
        this report's and not another run's is checked against the one place
        that recorded both at the time: examples/README.md, written when each
        sample was added, states every sample's readiness level and overall.
        """
        readme = (_REPO / "examples" / "README.md").read_text(encoding="utf-8")
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                scores = samples.read_sample_scores(sample.slug)
                self.assertIsInstance(scores, dict)
                section = readme.split(f"]({sample.file})", 1)[1].split("\n---", 1)[0]
                recorded = re.search(r"TRL (\d+).*?overall ([\d.]+) / 100", section, re.S)
                self.assertEqual(f"{scores['overall_score']:.1f}", recorded[2])
                self.assertEqual(int(scores["trl_score"]), int(recorded[1]))
                # What the brief and the scorecard read.
                for key in ("mrl_score", "patent_strength", "market_accessibility", "evidence_confidence"):
                    self.assertIsInstance(scores[key], float, key)
                self.assertTrue(scores["key_risks"] and scores["key_opportunities"])

    def test_the_scorecard_sits_beside_its_report_and_nowhere_else(self):
        """Its name is the report's with another ending: no second list to keep in step."""
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                self.assertTrue(sample.file.endswith(".md"))
                path = _REPO / "examples" / (sample.file[:-3] + ".scores.json")
                expected = _expected_scorecard(self, path.name, path.read_bytes())
                self.assertEqual(expected, samples.read_sample_scores(sample.slug))
        listed = {p.name for p in (_REPO / "examples").glob("*.scores.json")}
        self.assertEqual(listed, {s.file[:-3] + ".scores.json" for s in samples.SAMPLES},
                         "a scorecard here belongs to a listed sample")

    def test_scorecard_cleanup_preserves_source_ids_and_unexpected_values(self):
        sample = samples.SAMPLES[0]
        name = Path(sample.file).with_suffix(".scores.json").name
        original = {
            "trl_rationale": "Readiness AF6.",
            "mrl_rationale": {"text": "MF5"},
            "patent_rationale": "Patents (P2, PF1).",
            "market_rationale": None,
            "scoring_rationale": "A7 supports this (AF1; MF2).",
            "key_risks": ["Review PF5 now.", 4, None, {"text": "PF8"}],
            "key_opportunities": {"text": "PF9"},
            "source_ids": ["A7", "P2", "PF1"],
            "metadata": {"patent_rationale": "PF2"},
            "overall_score": 42.0,
        }
        expected = {
            **original,
            "trl_rationale": "Readiness.",
            "patent_rationale": "Patents (P2).",
            "scoring_rationale": "A7 supports this.",
            "key_risks": ["Review now.", 4, None, {"text": "PF8"}],
        }
        with TemporaryDirectory() as directory, patch.object(samples, "_EXAMPLES_ROOT", Path(directory)):
            (Path(directory) / name).write_text(json.dumps(original), encoding="utf-8")
            self.assertEqual(expected, samples.read_sample_scores(sample.slug))


class SampleHttpTests(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(app)

    def test_list_and_read_need_no_code_on_a_gated_deployment(self):
        with patch.object(access, "ACCESS_CODE", "secret123"):
            listed = self.client.get("/api/samples")
            first = listed.json()[0]["slug"]
            report = self.client.get(f"/api/samples/{first}")
            # Control: the exemption did not open the rest of /api/.
            history = self.client.get("/api/runs")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(report.status_code, 200)
        self.assertTrue(report.headers["content-type"].startswith("text/markdown"))
        self.assertTrue(report.text.startswith("# "))
        self.assertEqual(history.status_code, 401)

    def test_the_list_carries_each_samples_score_readiness_and_language_to_the_page(self):
        """What a card shows beside the title comes with the list, in one
        request, from the scorecard the sample's run wrote. Asserted on the
        HTTP answer: a field the response model did not declare would be
        dropped here and nowhere else."""
        with patch.object(access, "ACCESS_CODE", "secret123"):
            listed = self.client.get("/api/samples")
        self.assertEqual(listed.status_code, 200)
        by_slug = {item["slug"]: item for item in listed.json()}
        self.assertEqual(list(by_slug), [sample.slug for sample in samples.SAMPLES])
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                scores = samples.read_sample_scores(sample.slug)
                item = by_slug[sample.slug]
                self.assertEqual(item["overall_score"], scores["overall_score"])
                self.assertEqual(item["trl_score"], scores["trl_score"])
                # The language is the report's own: Chinese exactly where its headings are.
                headings = re.findall(r"^## (.+)$", samples.read_sample(sample.slug), re.M)
                chinese = any(re.search(r"[\u4e00-\u9fff]", heading) for heading in headings)
                self.assertEqual(item["language"], "Simplified Chinese" if chinese else "English")
                self.assertNotIn("band", item, "the grade is the scorecard's function in the page, not a second copy here")
        overalls = [item["overall_score"] for item in by_slug.values()]
        self.assertLess(min(overalls), 50)
        self.assertGreater(max(overalls), 70, "the samples span an early technology and a mature one")
        self.assertEqual(sum(item["language"] == "Simplified Chinese" for item in by_slug.values()), 1)

    def test_the_list_declares_what_it_returns(self):
        schema = app.openapi()
        answer = schema["paths"]["/api/samples"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        self.assertEqual(answer["type"], "array")
        model = schema["components"]["schemas"][answer["items"]["$ref"].rsplit("/", 1)[-1]]
        self.assertEqual(set(model["properties"]),
                         {"slug", "title", "title_zh", "topic", "committed", "commit", "model", "language",
                          "decision", "overall_score", "trl_score"})
        self.assertNotIn("file", model["properties"])

    def test_a_sample_whose_scorecard_cannot_be_read_is_listed_without_a_score(self):
        """Missing from the image, not JSON, not an object, or holding something
        that is not a score: the card shows the title alone, and the list is
        still a 200."""
        bodies = {
            "missing": None, "not-json": "<html>no</html>", "a-list": "[74.0]", "words": '{"overall_score": "high", "trl_score": "9"}',
            "out-of-range": '{"overall_score": 150, "trl_score": 12}', "booleans": '{"overall_score": true, "trl_score": false}',
            "not-finite": '{"overall_score": NaN, "trl_score": Infinity}', "negative": '{"overall_score": -1, "trl_score": 0}',
            "whole": '{"overall_score": 61, "trl_score": 6.5}', "half": '{"overall_score": 48.6}',
        }
        listed = [samples.Sample(name, f"{name}.md", name, name, "2026-01-01", "0000000", "model-x") for name in bodies]
        with TemporaryDirectory() as tmp:
            for name, body in bodies.items():
                if body is not None:
                    (Path(tmp) / f"{name}.scores.json").write_text(body, encoding="utf-8")
            with patch.object(samples, "_EXAMPLES_ROOT", Path(tmp)), patch.object(samples, "SAMPLES", tuple(listed)), \
                    patch.object(samples, "_BY_SLUG", {sample.slug: sample for sample in listed}):
                answer = self.client.get("/api/samples")
        self.assertEqual(answer.status_code, 200)
        shown = {item["slug"]: (item["overall_score"], item["trl_score"]) for item in answer.json()}
        for name in ("missing", "not-json", "a-list", "words", "out-of-range", "booleans", "not-finite", "negative"):
            self.assertEqual(shown[name], (None, None), name)
        self.assertEqual(shown["whole"], (61, 6.5))
        self.assertEqual(shown["half"], (48.6, None))
        self.assertEqual({item["language"] for item in answer.json()}, {"English"}, "an entry that names no language is English")

    def test_samples_show_the_applicability_paragraph_without_its_markup(self):
        """The newer production samples carry the code-owned paragraph, which
        the shared renderer would show behind a raw comment and a stray '>'."""
        marker = "<!-- decision-applicability:v1 -->"
        self.assertIn(marker, samples.read_sample("hyperloop"))
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                served = self.client.get(f"/api/samples/{sample.slug}").text
                self.assertNotIn(marker, served)
                self.assertTrue(served.startswith("# "))
        served = self.client.get("/api/samples/hyperloop").text
        self.assertIn("\n\n**Scope of this assessment:** An orientation brief: no decision context", served)
        self.assertNotIn("`orientation`", served.split("## Executive Summary", 1)[0])

    def test_saved_view_is_the_committed_file_for_every_sample(self):
        """The download link asks for view=saved. Served display text differs
        from the committed file for all five samples (rewritten applicability
        paragraph, cleaned references, localized labels), so a download that
        used the default would not be the file the issue asks for."""
        with patch.object(access, "ACCESS_CODE", "secret123"):
            for sample in samples.SAMPLES:
                with self.subTest(slug=sample.slug):
                    served = self.client.get(f"/api/samples/{sample.slug}", params={"view": "saved"})
                    self.assertEqual(served.status_code, 200)
                    self.assertTrue(served.headers["content-type"].startswith("text/markdown"))
                    self.assertEqual(served.text, samples.read_sample(sample.slug))

    def test_display_stays_the_default_view_the_reader_fetches(self):
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                expected = report_for_display(samples.read_sample(sample.slug))
                default = self.client.get(f"/api/samples/{sample.slug}")
                explicit = self.client.get(f"/api/samples/{sample.slug}", params={"view": "display"})
                self.assertEqual(default.text, expected)
                self.assertEqual(explicit.text, expected)

    def test_unknown_view_is_rejected_not_silently_displayed(self):
        served = self.client.get("/api/samples/hyperloop", params={"view": "raw"})
        self.assertEqual(served.status_code, 422)

    def test_only_get_is_exempt(self):
        with patch.object(access, "ACCESS_CODE", "secret123"):
            r = self.client.post("/api/samples", json={})
        self.assertEqual(r.status_code, 401)

    def test_unknown_and_traversal_slugs_are_404(self):
        for path in ("/api/samples/nope", "/api/samples/..%2Fpyproject.toml",
                     "/api/samples/..%5CREADME.md"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_missing_file_on_this_deployment_is_404_not_500(self):
        missing = samples.Sample("gone", "does-not-exist.md", "t", "t", "2026-01-01", "0000000", "model-x")
        with patch.object(samples, "_BY_SLUG", {"gone": missing}):
            self.assertEqual(self.client.get("/api/samples/gone").status_code, 404)

    def test_a_samples_scorecard_needs_no_code_and_only_cleans_narratives(self):
        root = _REPO / "examples"
        originals = {path: path.read_bytes() for path in root.iterdir() if path.is_file()}
        narrative_fields = (
            "trl_rationale", "mrl_rationale", "patent_rationale", "market_rationale",
            "evidence_rationale", "scoring_rationale", "key_risks", "key_opportunities",
        )
        with patch.object(access, "ACCESS_CODE", "secret123"):
            for sample in samples.SAMPLES:
                with self.subTest(slug=sample.slug):
                    path = (root / sample.file).with_suffix(".scores.json")
                    served = self.client.get(f"/api/samples/{sample.slug}/scores")
                    self.assertEqual(served.status_code, 200)
                    self.assertTrue(served.headers["content-type"].startswith("application/json"))
                    actual = served.json()
                    self.assertEqual(actual, _expected_scorecard(self, path.name, originals[path]))
                    for field in narrative_fields:
                        value = actual.get(field)
                        for text in value if isinstance(value, list) else [value]:
                            if isinstance(text, str):
                                self.assertNotRegex(text, r"[APM]F\d", field)
            # Control: a run's scorecard is still behind the gate's own rules,
            # and nothing but GET is let through.
            self.assertEqual(self.client.post("/api/samples/hyperloop/scores", json={}).status_code, 401)
            self.assertEqual(self.client.get("/api/runs").status_code, 401)
        for path, original in originals.items():
            self.assertEqual(path.read_bytes(), original, path.name)

    def test_no_scorecard_is_a_404_whatever_the_reason(self):
        """Unknown sample, a path instead of a name, a file missing from the
        image, a file that is not a scorecard: the page shows the report
        without a brief for each, so each must be a plain 404, never a 500."""
        for path in ("/api/samples/nope/scores", "/api/samples/..%2Fpyproject.toml/scores",
                     "/api/samples/hyperloop/other", "/api/samples/hyperloop/scores/extra"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
        missing = samples.Sample("gone", "does-not-exist.md", "t", "t", "2026-01-01", "0000000", "model-x")
        with patch.object(samples, "_BY_SLUG", {"gone": missing}):
            self.assertEqual(self.client.get("/api/samples/gone/scores").status_code, 404)
        with TemporaryDirectory() as tmp:
            for body in ("[1, 2]", "not json", '"a string"'):
                (Path(tmp) / "broken.scores.json").write_text(body, encoding="utf-8")
                broken = samples.Sample("broken", "broken.md", "t", "t", "2026-01-01", "0000000", "model-x")
                with self.subTest(body=body), patch.object(samples, "_EXAMPLES_ROOT", Path(tmp)), \
                        patch.object(samples, "_BY_SLUG", {"broken": broken}):
                    self.assertEqual(self.client.get("/api/samples/broken/scores").status_code, 404)

    def test_a_sample_carries_a_decision_context_exactly_where_its_report_was_permitted_a_conclusion(self):
        """The entry is the only record of what the run was asked, so it is held
        to the report's own code-written applicability paragraph: decision
        support with a GO / NO-GO permitted where the entry has a context, and
        not otherwise. The owner it names is the one the report names."""
        decided = [sample for sample in samples.SAMPLES if sample.decision is not None]
        self.assertEqual([sample.slug for sample in decided], ["perovskite-silicon-tandem"])
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                report = samples.read_sample(sample.slug)
                block = report.split("## ", 1)[0]
                permitted = "Mode `decision_support`" in block and "`GO/NO_GO` is permitted" in block
                self.assertEqual(permitted, sample.decision is not None)
                if sample.decision is not None:
                    for field in ("asset_description", "target_application", "decision_owner", "decision_type"):
                        self.assertTrue(getattr(sample.decision, field).strip(), field)
                    self.assertIn(sample.decision.decision_owner.lower(), report.lower())

    def test_the_conclusion_is_read_from_the_committed_report_and_needs_no_code(self):
        """What the run page's card shows for a run, on the committed file: the
        owner and the decision the entry records, and the conclusion the
        report states, found in it now by the run page's reader. A sample run
        without a decision context is answered `asked: false` and nothing else."""
        from academic_agent.decision_verdict import find_verdict
        from academic_agent.report_display import conclusion_for_display

        with patch.object(access, "ACCESS_CODE", "secret123"):
            answers = {sample.slug: self.client.get(f"/api/samples/{sample.slug}/decision") for sample in samples.SAMPLES}
            # Control: nothing but GET is let through.
            self.assertEqual(self.client.post("/api/samples/perovskite-silicon-tandem/decision", json={}).status_code, 401)
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                answer = answers[sample.slug]
                self.assertEqual(answer.status_code, 200)
                body = answer.json()
                if sample.decision is None:
                    self.assertEqual(body, {"asked": False, "question": None, "conclusion": None})
                    continue
                self.assertTrue(body["asked"])
                self.assertEqual(body["question"], {"decision_owner": sample.decision.decision_owner,
                                                    "decision_type": sample.decision.decision_type})
                report = samples.read_sample(sample.slug)
                self.assertEqual(body["conclusion"], json.loads(json.dumps(
                    conclusion_for_display(find_verdict(report), report))))
        perovskite = answers["perovskite-silicon-tandem"].json()["conclusion"]
        self.assertEqual((perovskite["status"], perovskite["verdict"]), ("stated", "defer"))
        self.assertEqual(perovskite["statement"], "Decision applicability and conclusion: DEFER.")
        # The section is named as the displayed report heads it, so the card's
        # link finds it on the page the reader draws.
        self.assertIn(f"## {perovskite['section']}\n", self.client.get("/api/samples/perovskite-silicon-tandem").text)
        self.assertEqual({item["verdict"] for item in perovskite["statements"]}, {"defer"})

    def test_the_card_quotes_words_the_served_report_contains(self):
        """The rule the card's link depends on: the statement, its needle and
        its section are in the words of the report the page draws, which is
        the display text, not the committed bytes. The committed sample reads
        the same either way, so a report whose display text differs stands in:
        "GO/NO_GO" is shown as "GO / NO-GO", and a quote of the saved bytes
        would match nothing on the page."""
        report = ("# T\n\n## Executive Summary\n\nText here.\n\n"
                  "## 5. Commercialization Opportunities & Recommendations\n\n"
                  "Conclusion: DEFER, pending evidence for each GO/NO_GO gate.\n")
        entry = samples.Sample("shown", "shown.md", "t", "t", "2026-01-01", "0000000", "model-x",
                               decision=samples.SampleDecision("a", "b", "Owner", "Decide"))
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "shown.md").write_text(report, encoding="utf-8")
            with patch.object(samples, "_EXAMPLES_ROOT", Path(tmp)), patch.object(samples, "_BY_SLUG", {"shown": entry}):
                conclusion = self.client.get("/api/samples/shown/decision").json()["conclusion"]
                served = self.client.get("/api/samples/shown").text
        flat = " ".join(served.split())
        self.assertEqual(conclusion["status"], "stated")
        self.assertIn("GO / NO-GO", conclusion["statement"])
        for key in ("statement", "needle"):
            self.assertIn(" ".join(conclusion[key].split()), flat, key)
        self.assertIn(f"## {conclusion['section']}\n", served)

    def test_no_conclusion_is_a_404_for_an_unknown_or_missing_sample(self):
        for path in ("/api/samples/nope/decision", "/api/samples/..%2Fpyproject.toml/decision",
                     "/api/samples/perovskite-silicon-tandem/decision/extra"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
        gone = samples.Sample("gone", "does-not-exist.md", "t", "t", "2026-01-01", "0000000", "model-x",
                              decision=samples.SampleDecision("a", "b", "c", "d"))
        with patch.object(samples, "_BY_SLUG", {"gone": gone}):
            self.assertEqual(self.client.get("/api/samples/gone/decision").status_code, 404)

    def test_the_conclusion_endpoint_declares_what_it_returns(self):
        """Declared, so a field the model left out cannot be dropped silently
        on its way to the page (AGENTS.md: test the seam)."""
        schema = app.openapi()
        answer = schema["paths"]["/api/samples/{slug}/decision"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        model = schema["components"]["schemas"][answer["$ref"].rsplit("/", 1)[-1]]
        self.assertEqual(set(model["properties"]), {"asked", "question", "conclusion"})
        listed = self.client.get("/api/samples").json()
        self.assertEqual(listed[0]["decision"], {
            "asset_description": "Lab-scale perovskite-silicon tandem solar cell technology from a university research group",
            "target_application": "Utility-scale photovoltaic modules",
            "decision_owner": "Technology transfer office",
            "decision_type": "License the technology",
        })
        self.assertEqual([item["slug"] for item in listed if item["decision"] is None],
                         [sample.slug for sample in samples.SAMPLES if sample.decision is None])

    def test_reader_page_is_served_for_list_and_deep_links(self):
        with patch.object(access, "ACCESS_CODE", "secret123"):
            for path in ("/samples", "/samples/solid-state-batteries-ev"):
                with self.subTest(path=path):
                    r = self.client.get(path)
                    self.assertEqual(r.status_code, 200)
                    self.assertIn("/static/js/samples.js", r.text)
                    self.assertIn("script-src 'self'", r.headers["content-security-policy"])


class SampleClientTests(unittest.TestCase):
    """Static checks on the shipped client files."""

    def test_reader_does_not_use_the_credentialed_api_client(self):
        source = (_REPO / "web/static/js/samples.js").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"from\s+[\"']\./api\.js[\"']")
        self.assertNotIn("X-Access-Code", source)

    def test_the_reader_tells_the_brief_whether_an_asset_was_described(self):
        source = (_REPO / "web/static/js/samples.js").read_text(encoding="utf-8")
        body = re.search(r"function assetOf\(sample\) \{(.+?)\n\}", source, re.S)[1]
        # The asset alone counts, even where the other decision fields are
        # missing (decisionOf still asks for all four for a conclusion).
        self.assertIn("given?.asset_description", body)
        self.assertIn("scoreBlocks(scores, markdown, index, given, lang, decision, assetOf(sample))", source)
        self.assertIn('assetNoteKey: "score_asset_note_shared"', source)

    def test_cards_show_when_a_sample_was_added_not_its_commit(self):
        source = (_REPO / "web/static/js/samples.js").read_text(encoding="utf-8")
        meta = re.search(r'el\("span", "sample-card__meta", (.+)\),', source)[1]
        self.assertIn('t("samples_added")', meta)
        self.assertNotRegex(meta, r"sample\.commit\b")

    def test_each_sample_offers_its_markdown_as_a_plain_download_link(self):
        source = (_REPO / "web/static/js/samples.js").read_text(encoding="utf-8")
        body = re.search(r"function downloadLink\(sample\) \{(.+?)\n\}", source, re.S)[1]
        # The committed file, not the display text the reader renders, saved
        # under the sample's name.
        self.assertIn("`/api/samples/${encodeURIComponent(sample.slug)}?view=saved`", body)
        self.assertIn("link.download = `${sample.slug}.md`", body)
        self.assertIn('t("samples_download")', body)
        # A plain same-origin anchor: no extra request, nothing credentialed.
        self.assertNotIn("fetch(", body)
        self.assertNotIn("X-Access-Code", body)
        # Built with the report, so it follows the sample on screen.
        self.assertRegex(
            source,
            r"reader\.replaceChildren\(\s*historicalNotice\(sample\), downloadLink\(sample\)",
        )

    def test_download_filenames_are_clean_and_the_target_needs_no_code(self):
        client = TestClient(app)
        with patch.object(access, "ACCESS_CODE", "secret123"):
            for sample in samples.SAMPLES:
                with self.subTest(slug=sample.slug):
                    self.assertRegex(f"{sample.slug}.md", r"^[a-z0-9-]+\.md$")
                    served = client.get(f"/api/samples/{sample.slug}?view=saved")
                    self.assertEqual(served.status_code, 200)
                    self.assertTrue(served.headers["content-type"].startswith("text/markdown"))

    def test_main_page_links_to_samples_from_gate_and_composer(self):
        page = (_REPO / "web/index.html").read_text(encoding="utf-8")
        gate = page[page.index('id="gate"'):]
        self.assertIn('href="/samples"', gate)
        compose = page[page.index('id="pane-compose"'):page.index('id="compose-form"')]
        self.assertIn('href="/samples"', compose)

    def test_both_languages_define_every_sample_string(self):
        # A separate table, written while i18n.js was hash-locked; see the
        # header of samples_i18n.js.
        source = (_REPO / "web/static/js/samples_i18n.js").read_text(encoding="utf-8")
        english, chinese = source.split('"Simplified Chinese": {', 1)
        keys = set(re.findall(r"^\s+(samples_\w+):", english, re.M))
        self.assertGreaterEqual(len(keys), 5)
        self.assertEqual(keys, set(re.findall(r"^\s+(samples_\w+):", chinese, re.M)))

        used = set()
        for page in ("web/index.html", "web/samples.html"):
            html = (_REPO / page).read_text(encoding="utf-8")
            used |= set(re.findall(r'data-samples-i18n="(\w+)"', html))
        for script in ("web/static/js/samples.js",):
            js = (_REPO / script).read_text(encoding="utf-8")
            used |= set(re.findall(r'\bt\("(samples_\w+)"\)', js))
            used |= set(re.findall(r'\bnote\("(samples_\w+)"\)', js))
        self.assertTrue(used)
        self.assertLessEqual(used, keys)

    def test_the_intro_names_no_way_in_that_a_deployment_may_not_have(self):
        # The page said "without an access code". A deployment signs visitors in
        # by account, by access code or by their own keys, and production has
        # used accounts alone since 2026-11-07: a visitor there has never been
        # offered a code, and was told they need none. "Without an account" is
        # what the landing page's link to this page says, and it holds in every
        # mode. Five places carry the sentence: both languages, the text served
        # before the script runs, and the two descriptions a search result or a
        # link preview shows.
        page = (_REPO / "web/samples.html").read_text(encoding="utf-8")
        strings = (_REPO / "web/static/js/samples_i18n.js").read_text(encoding="utf-8")
        english, chinese = strings.split('"Simplified Chinese": {', 1)
        english_sub = re.search(r'samples_sub: "([^"]+)"', english)[1]
        chinese_sub = re.search(r'samples_sub: "([^"]+)"', chinese)[1]
        served = re.search(r'data-samples-i18n="samples_sub">([^<]+)<', page)[1]
        description = re.search(r'<meta name="description" content="([^"]+)">', page)[1]
        preview = re.search(r'<meta property="og:description" content="([^"]+)">', page)[1]

        for name, text in (("english", english_sub), ("served", served),
                           ("description", description), ("preview", preview)):
            with self.subTest(place=name):
                self.assertNotRegex(text, r"(?i)access code|invit")
                self.assertIn("without an account or API keys", text)
        self.assertNotRegex(chinese_sub, r"访问口令|访问码|邀请")
        self.assertIn("无需账号或 API Key", chinese_sub)
        # The served text is the opening of the string that replaces it, so the
        # sentence does not change under a reader when the script runs.
        self.assertTrue(english_sub.startswith(served))
        self.assertEqual(description, preview)

    def test_the_page_says_what_a_sample_is_not_once(self):
        """The introduction also said "Opening one makes no model or search
        request", and the note under the brief said "no new model call" and
        "by the same code as a run's page": the builder's assurances, to a
        reader who has no reason to wonder. What a sample is not (a measure
        of accuracy, a current market view, re-verified) is said once, in the
        dated notice over each report, which names the date, the model and
        the pipeline. The note under the brief says only why it is shorter
        than a run's."""
        strings = (_REPO / "web/static/js/samples_i18n.js").read_text(encoding="utf-8")
        english, chinese = strings.split('"Simplified Chinese": {', 1)
        caution = re.compile(r"not a measure|historical|not current|up-to-date|re-verified|model call|model or search"
                             r"|same code|不代表|历史|最新|核验|模型调用|模型或检索|同一段代码")
        for name, table in (("english", english), ("chinese", chinese)):
            with self.subTest(language=name):
                found = dict(re.findall(r'^\s+(samples_\w+): "((?:[^"\\]|\\.)*)",?\s*$', table, re.M))
                self.assertGreaterEqual(len(found), 14)
                self.assertEqual([key for key, text in found.items() if caution.search(text)], ["samples_historical"])
                for part in ("{date}", "{model}"):
                    self.assertIn(part, found["samples_historical"])
                # "On pipeline 9bd948c" was a term to a reader: the commit is
                # under "Technical details" (samples_revision), not in the sentence.
                self.assertNotIn("{commit}", found["samples_historical"])
                self.assertNotRegex(found["samples_historical"], r"(?i)pipeline|流水线")
                self.assertIn("{commit}", found["samples_revision"])
        self.assertEqual(re.search(r'samples_sub: "([^"]+)"', english)[1],
                         "Finished assessments you can read without an account or API keys.")
        self.assertEqual(re.search(r'samples_sub: "([^"]+)"', chinese)[1], "无需账号或 API Key 即可阅读的完整评估。")


class SampleListLayoutTests(unittest.TestCase):
    """Seen at 717 px on 2026-11-21: the cards were one row that scrolled
    sideways, two and a half of them showed, and the one sample with a
    decision conclusion was the seventh. The page also said "Choose a report
    above." before there was anything above to choose."""

    def test_the_sample_with_a_decision_conclusion_comes_first(self):
        self.assertIsNotNone(samples.SAMPLES[0].decision)
        self.assertEqual(samples.list_samples()[0]["slug"], "perovskite-silicon-tandem")
        self.assertEqual(sum(1 for sample in samples.SAMPLES if sample.decision), 1)

    def test_every_card_is_on_the_page_at_every_width(self):
        css = (_REPO / "web/static/css/samples.css").read_text(encoding="utf-8")
        listing = css[css.index(".samples__list {"):]
        self.assertNotRegex(css, r"\.samples__list \{[^}]*overflow-x", "no row that scrolls sideways")
        self.assertNotIn("scroll-snap", css)
        self.assertRegex(listing, r"^\.samples__list \{\s*display: grid;")
        narrow = css[css.index("@media (max-width: 767px)"):]
        narrow = narrow[:narrow.index("\n}\n")]
        self.assertRegex(narrow, r"\.samples__list \{[^}]*grid-template-columns: repeat\(auto-fill, minmax\(")
        reader = (_REPO / "web/static/js/samples.js").read_text(encoding="utf-8")
        self.assertNotIn("scrollLeft", reader, "nothing scrolls sideways to bring a card into view")

    def test_a_phone_folds_the_list_where_the_address_names_a_sample(self):
        # #1277: the cards ran from 193 to 727 px of a phone's first screen, and
        # the brief of the sample a link named began at 932. When the line shows
        # is samples.js's (tests/js/samples_contents_contract.mjs, "others").
        page = (_REPO / "web/samples.html").read_text(encoding="utf-8")
        line = re.search(r'<button[^>]*id="sample-others"[^>]*>', page)[0]
        for attribute in ('type="button"', 'aria-expanded="false"', 'aria-controls="sample-list"', " hidden>"):
            self.assertIn(attribute, line)
        css = (_REPO / "web/static/css/samples.css").read_text(encoding="utf-8")
        start = css.index("@media (max-width: 767px)")
        end = css.index("\n}\n", start)
        fold = '.samples__others[aria-expanded="false"]:not([hidden]) + .samples__list { display: none; }'
        self.assertEqual(css.count(fold), 1)
        self.assertIn(fold, css[start:end])
        self.assertRegex(css[start:end], r"\.samples__others \{[^}]*display: flex;[^}]*min-height: 44px;")
        self.assertIn(".samples__others { display: none; }", css[:start], "every wider window shows the cards alone")
        self.assertRegex(css[css.index("@media print"):], r"\.samples__others,[^{}]*\{\s*display: none;")
        # The selector joins the two elements: nothing may come between them.
        self.assertRegex(re.sub(r"<!--.*?-->", "", page, flags=re.S), r'id="sample-others"[^>]*></button>\s*<nav class="samples__list"')
        strings = (_REPO / "web/static/js/samples_i18n.js").read_text(encoding="utf-8")
        self.assertIn('samples_others: "Other samples ({count})"', strings)
        self.assertIn('samples_others: "其他示例（{count}）"', strings)

    def test_a_phone_names_the_sample_whose_card_is_folded_away(self):
        # #1326: folding the list took the open sample's name off a phone's
        # first screen. Which name, and when, is samples.js's
        # (tests/js/samples_contents_contract.mjs, "name").
        page = re.sub(r"<!--.*?-->", "", (_REPO / "web/samples.html").read_text(encoding="utf-8"), flags=re.S)
        self.assertRegex(page, r'</nav>\s*<h2 class="samples__name" id="sample-name" hidden></h2>\s*<main ')
        self.assertEqual(page.count("<h1"), 1)
        css = (_REPO / "web/static/css/samples.css").read_text(encoding="utf-8")
        start = css.index("@media (max-width: 767px)")
        narrow = css[start:css.index("\n}\n", start)]
        self.assertIn(".samples__name { display: none; }", css[:start], "a wider window's card says it")
        self.assertRegex(narrow, r"\.samples__name \{\s*display: block;")
        self.assertIn(".samples__intro:has(~ .samples__name:not([hidden])) p { display: none; }", narrow)
        self.assertRegex(css[css.index("@media print"):], r"\.samples__name,[^{}]*\{\s*display: none;")

    def test_the_page_holds_placeholders_until_the_list_arrives(self):
        page = (_REPO / "web/samples.html").read_text(encoding="utf-8")
        listing = page[page.index('id="sample-list"'):page.index("</nav>")]
        self.assertIn('aria-busy="true"', listing)
        self.assertEqual(listing.count('class="sample-card sample-card--placeholder" aria-hidden="true"'), 4)
        reader = page[page.index('id="sample-reader"'):]
        reader = reader[:reader.index("</main>")]
        self.assertNotIn("samples_choose", reader)
        self.assertIn('<div class="skeleton"></div>', reader)
        css = (_REPO / "web/static/css/samples.css").read_text(encoding="utf-8")
        self.assertIn(".sample-card--placeholder", css)

    def test_the_reader_is_the_main_landmark_with_a_skip_link(self):
        # #446: no <main> meant a screen reader could not jump to the report
        # and a keyboard Tabbed through the header, the language selector and
        # every sample card first. The privacy page has the same shape: its
        # two policy articles sit in one <main>.
        for name in ("web/samples.html", "web/privacy.html"):
            page = (_REPO / name).read_text(encoding="utf-8")
            self.assertEqual(page.count("<main"), 1, name)
            self.assertEqual(page.count("</main>"), 1, name)
        page = (_REPO / "web/samples.html").read_text(encoding="utf-8")
        body = page[page.index("<body>") + len("<body>"):]
        first = re.search(r"<(\w+)[ >]", body).group(1)
        self.assertEqual(first, "a", "the skip link is the first element in the body")
        link = re.search(r'<a class="samples__skip"[^>]*>([^<]+)</a>', body)
        self.assertIsNotNone(link, "no skip link found")
        self.assertIn('href="#sample-reader"', link.group(0))
        self.assertIn('data-samples-i18n="samples_skip"', link.group(0))
        self.assertEqual(link.group(1), "Skip to the report")
        # Following the link must move focus to the reader: a plain anchor
        # only scrolls to a target it cannot focus, so the reader carries
        # tabindex="-1" (focusable, not in the Tab order) and keeps its id
        # and class.
        reader = re.search(r'<main class="samples__reader" id="sample-reader"[^>]*>', page)
        self.assertIsNotNone(reader)
        self.assertIn('tabindex="-1"', reader.group(0))
        css = (_REPO / "web/static/css/samples.css").read_text(encoding="utf-8")
        self.assertIn(".samples__skip", css)
        self.assertIn(".samples__skip:focus-visible", css)


_ALLOWED_TAGS = {
    "p", "strong", "em", "code", "ul", "ol", "li", "h1", "h2", "h3", "h4",
    "div", "table", "thead", "tbody", "tr", "th", "td", "span", "a",
    "button",  # citation chips, which open the source cards
    "details", "summary",  # the fold around the reviewer's notes
}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class SampleRenderingTests(unittest.TestCase):
    """Every committed sample through the shipped renderer, as the page does."""

    def test_samples_render_with_only_renderer_tags(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = (_REPO / "web/static/js/result.js").read_text(encoding="utf-8")
            source = source.replace('import * as api from "./api.js";', "const api = {};")
            source = source.replace('import { language, phraseIn, t } from "./i18n.js";',
                                    'const t = (k) => k; const language = () => "English"; const phraseIn = () => null;')
            (work / "renderer.mjs").write_text(source, encoding="utf-8")
            shutil.copy2(_REPO / "web/static/js/contents.js", work / "contents.js")
            (work / "run.mjs").write_text(textwrap.dedent("""
                import { readFileSync } from "node:fs";
                import { renderMarkdown } from "./renderer.mjs";
                const inputs = JSON.parse(readFileSync(process.argv[2], "utf-8"));
                console.log(JSON.stringify(inputs.map((md) => renderMarkdown(md))));
            """), encoding="utf-8")
            # As served by /api/samples/{slug}, which the reader renders.
            reports = [report_for_display(samples.read_sample(s.slug)) for s in samples.SAMPLES]
            (work / "inputs.json").write_text(json.dumps(reports), encoding="utf-8")
            result = subprocess.run(
                [shutil.which("node"), str(work / "run.mjs"), str(work / "inputs.json")],
                capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
            )
        self.assertEqual(result.returncode, 0, result.stderr[:400])
        for sample, html in zip(samples.SAMPLES, json.loads(result.stdout), strict=True):
            with self.subTest(slug=sample.slug):
                tags = {m.lower() for m in re.findall(r"<\/?([a-zA-Z0-9]+)", html)}
                self.assertFalse(tags - _ALLOWED_TAGS)
                self.assertIn("<h2>", html)
                self.assertIn('class="cite"', html)


    def test_the_chinese_interface_lists_the_chinese_reports_after_the_first(self):
        """The served list through the shipped samplesInOrder, which the landing
        and the cards on /samples both use (#1215)."""
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = (_REPO / "web/static/js/result.js").read_text(encoding="utf-8")
            source = source.replace('import * as api from "./api.js";', "const api = {};")
            (work / "result.mjs").write_text(source, encoding="utf-8")
            shutil.copy2(_REPO / "web/static/js/contents.js", work / "contents.js")
            shutil.copy2(_REPO / "web/static/js/i18n.js", work / "i18n.js")
            (work / "run.mjs").write_text(textwrap.dedent("""
                import { readFileSync } from "node:fs";
                globalThis.localStorage = { getItem: () => null, setItem: () => {} };
                globalThis.document = { querySelectorAll: () => [], documentElement: {} };
                const { setLanguage } = await import("./i18n.js");
                const { samplesInOrder } = await import("./result.mjs");
                const listed = JSON.parse(readFileSync(process.argv[2], "utf-8"));
                console.log(JSON.stringify(Object.fromEntries(["English", "Simplified Chinese"].map((language) => {
                  setLanguage(language);
                  return [language, [samplesInOrder(listed).map((sample) => sample.slug), samplesInOrder([])]];
                }))));
            """), encoding="utf-8")
            (work / "inputs.json").write_text(json.dumps(samples.list_samples()), encoding="utf-8")
            result = subprocess.run(
                [shutil.which("node"), str(work / "run.mjs"), str(work / "inputs.json")],
                capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
            )
        self.assertEqual(result.returncode, 0, result.stderr[:400])
        shown = json.loads(result.stdout)
        listed = [sample.slug for sample in samples.SAMPLES]
        chinese = [sample.slug for sample in samples.SAMPLES[1:] if sample.language == "Simplified Chinese"]
        self.assertIn("uhvdc-transmission-zh", chinese)
        self.assertEqual(shown["English"], [listed, []])
        self.assertEqual(shown["Simplified Chinese"],
                         [[listed[0], *chinese, *(slug for slug in listed[1:] if slug not in chinese)], []])

    def test_every_sample_yields_a_brief_and_a_scorecard_through_the_shipped_renderer(self):
        """The run page's own functions on the committed files: the verdict,
        the report's first sentence, a risk and a first step for every sample, and
        five readable dimensions each with its reason."""
        harness = textwrap.dedent("""
            import { readFileSync } from "node:fs";
            globalThis.localStorage = { getItem: () => null, setItem: () => {} };
            class Node {
              constructor(tag) { Object.assign(this, { tagName: tag.toUpperCase(), children: [], dataset: {},
                attributes: {}, style: {}, className: "", textContent: "", open: false, title: "", type: "" }); }
              append(...items) { for (const item of items) this.children.push(typeof item === "string" ? { text: item } : item); }
              setAttribute(name, value) { this.attributes[name] = value; }
              addEventListener() {}
            }
            globalThis.document = { createElement: (tag) => new Node(tag), createTextNode: (text) => ({ text }),
              querySelectorAll: () => [], documentElement: {} };
            const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
            const cls = (node) => node.className ?? "";
            const mod = await import("./result.mjs");
            const inputs = JSON.parse(readFileSync(process.argv[2], "utf-8"));
            console.log(JSON.stringify(inputs.map(({ scores, markdown, decided, asset }) => {
              // As samples.js does for a sample whose run was given a decision context;
              // the brief also carries the shared asset line, from the sample's decision.
              const progress = decided ? { decision_gate: { mode: "decision_support" } } : null;
              const data = mod.decisionBrief({ scores, markdown, progress, assetGiven: asset });
              const brief = flat(mod.renderDecisionBrief(data, { note: "said by the sample page", assetNoteKey: "score_asset_note_shared" }));
              const card = flat(mod.renderScorecard(scores));
              return {
                verdict: brief.find((n) => cls(n) === "brief__verdict").textContent,
                summary: data.summary, risk: data.risk, next: data.next,
                changers: data.changers.map((c) => c.key),
                empty: brief.filter((n) => cls(n).includes("brief__empty")).length,
                note: brief.find((n) => cls(n) === "brief__note").textContent,
                asset_note: brief.find((n) => cls(n) === "brief__asset-note")?.textContent ?? null,
                value: card.find((n) => cls(n).startsWith("scorecard__value")).textContent,
                dims: card.filter((n) => cls(n).startsWith("dim__value")).map((n) => n.textContent),
                why: card.filter((n) => cls(n) === "dim__why").length,
                lists: card.filter((n) => cls(n) === "notes__list").map((n) => n.children.length),
              };
            })));
        """)
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = (_REPO / "web/static/js/result.js").read_text(encoding="utf-8")
            source = source.replace('import * as api from "./api.js";', "const api = {};")
            (work / "result.mjs").write_text(source, encoding="utf-8")
            shutil.copy2(_REPO / "web/static/js/contents.js", work / "contents.js")
            shutil.copy2(_REPO / "web/static/js/i18n.js", work / "i18n.js")
            (work / "run.mjs").write_text(harness, encoding="utf-8")
            inputs = [{"scores": samples.read_sample_scores(s.slug),
                       "markdown": report_for_display(samples.read_sample(s.slug)),
                       "decided": s.decision is not None,
                       "asset": bool(s.decision and s.decision.asset_description.strip())}
                      for s in samples.SAMPLES]
            (work / "inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
            result = subprocess.run(
                [shutil.which("node"), str(work / "run.mjs"), str(work / "inputs.json")],
                capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
            )
        self.assertEqual(result.returncode, 0, result.stderr[:600])
        for sample, shown, given in zip(samples.SAMPLES, json.loads(result.stdout), inputs, strict=True):
            with self.subTest(slug=sample.slug):
                overall = f"{given['scores']['overall_score']:.1f}"
                self.assertIn(f"{overall} / 100", shown["verdict"])
                self.assertEqual(shown["value"], overall)
                for line in ("summary", "risk", "next"):
                    self.assertTrue(shown[line], line)
                # Every one opens its recommendations by naming the assessment
                # mode; that sentence was each one's "first recommended step".
                self.assertNotRegex(shown["next"], r"(?i)^(assessment mode|decision owner|评估模式)")
                self.assertNotRegex(shown["next"], r"[:：]$")
                self.assertEqual(shown["empty"], 0, "no card of the brief is left saying there is nothing")
                # A sample keeps no checks, so the context line is what tells
                # a reader what a decision context would add; the one run
                # that was given a context is not told it would help.
                if sample.decision is None:
                    self.assertIn("brief_change_context", shown["changers"])
                    self.assertIsNone(shown["asset_note"], "no asset was described, so the score needs no such line")
                else:
                    self.assertNotIn("brief_change_context", shown["changers"])
                    # The perovskite sample's asset is lab-scale; its 69.3 and
                    # TRL 7 rate the technology in the topic, not that asset.
                    self.assertEqual(shown["asset_note"],
                                     "This score rates the technology in the topic, not the asset described for this run.")
                self.assertEqual(shown["note"], "said by the sample page")
                self.assertEqual(len(shown["dims"]), 5)
                self.assertNotIn("—", shown["dims"])
                self.assertEqual(shown["why"], 5, "each dimension says why")
                self.assertEqual(len(shown["lists"]), 2, "risks and opportunities")
                self.assertTrue(all(shown["lists"]))


class _Served(HTMLParser):
    """The text, the tags and the addresses of served HTML, as a program that runs no script reads them."""

    def __init__(self, page):
        super().__init__()
        self.words, self.tags, self.links = [], [], []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, sorted(name for name, _ in attrs)))
        if tag == "a":
            self.links.append(dict(attrs).get("href"))

    def handle_data(self, data):
        self.words.append(data)

    @property
    def text(self):
        return _squeezed("".join(self.words))


def _squeezed(text):
    """Text without its spaces and without Markdown's marks."""
    return re.sub(r"[\s*`\\]", "", text)


class ServedSampleTests(unittest.TestCase):
    """What /samples and /samples/<slug> hold before any script runs (#1708)."""

    def setUp(self):
        self.client = TestClient(app)

    def _reader(self, slug):
        page = self.client.get(f"/samples/{slug}").text
        return page[page.index("<main "):page.index("</main>")]

    def test_each_sample_is_served_with_its_scores_and_its_whole_report(self):
        listed = {entry["slug"]: entry for entry in self.client.get("/api/samples").json()}
        for sample in samples.SAMPLES:
            with self.subTest(sample=sample.slug):
                reader = self._reader(sample.slug)
                served = _Served(reader)
                self.assertIn(f'data-served="{sample.slug}"', reader)
                self.assertNotIn("noscript", reader)
                self.assertNotIn("skeleton", reader)
                self.assertIn(_squeezed(f"{listed[sample.slug]['overall_score']:.1f} / 100"), served.text)
                self.assertEqual(reader[reader.index('class="samples__scores"'):reader.index("<article")].count("<li>"), 5)
                self.assertIn(sample.committed, served.text)
                self.assertIn(sample.model, served.text)
                # Every line of the displayed report is there, so its first and last paragraph and its references are.
                report = self.client.get(f"/api/samples/{sample.slug}").text
                references = 0
                for line in report.splitlines():
                    if re.fullmatch(r"[\s|:-]*", line):
                        continue
                    for cell in line.split("|") if line.startswith("|") else [line]:
                        words = re.sub(r"^\s*(#+|>|[-*]|\d+\.)\s+", "", cell)
                        words = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r"\1", words)
                        self.assertIn(_squeezed(words), served.text)
                    address = re.search(r"^\[[APM]\d+\].*(https?://\S+)$", line)
                    if address:
                        references += 1
                        self.assertIn(address[1], served.links)
                self.assertGreater(references, 5)

    def test_the_stated_conclusion_is_served_where_the_run_was_asked_for_one(self):
        for sample in samples.SAMPLES:
            with self.subTest(sample=sample.slug):
                self.assertEqual("verdict-card" in self._reader(sample.slug), sample.decision is not None)
        conclusion = self.client.get("/api/samples/perovskite-silicon-tandem/decision").json()["conclusion"]
        card = _Served(self._reader("perovskite-silicon-tandem").split("<article", 1)[0]).text
        self.assertIn("DEFER", card)
        self.assertIn(_squeezed(conclusion["statement"]), card)

    def test_markup_in_a_report_is_served_as_text(self):
        hostile = textwrap.dedent("""\
            # Report <script>alert(0)</script>

            <script>alert(1)</script>

            <div onclick="alert(2)">

            A <img src=x onerror=alert(3)> and ![picture](https://example.org/a.png) and <b>bold</b>.

            [one](javascript:alert(4)) [two](JaVaScRiPt:alert(5)) <javascript:alert(6)> [three](data:text/html,x)
            [four](//example.org/x) [five][ref] [six](https://example.org/six "onmouseover=alert(7)")

            [ref]: javascript:alert(8)

            | a |
            |--:|
            | <iframe src=x></iframe> https://example.org/a_b_c). |

            ```html
            <script>alert(9)</script>
            ```

            [A1] A "><script>alert(10)</script> title. https://example.org/"><script>alert(11)</script>
            """)
        entry = samples.sample_summary("hyperloop")
        page = (_REPO / "web/samples.html").read_text(encoding="utf-8")
        with patch.object(samples, "read_sample", return_value=hostile):
            page = sample_html.with_report(page, entry)
        served = _Served(page[page.index("<article"):page.index("</article>")])
        self.assertFalse({tag for tag, _ in served.tags} - _ALLOWED_TAGS - {"article", "pre"})
        self.assertFalse({name for _, names in served.tags for name in names} - {"class", "lang", "href", "target", "rel"})
        self.assertEqual(served.links, ["https://example.org/a.png", "https://example.org/six",
                                        "https://example.org/a_b_c", "https://example.org/"])
        # What was markup is read as text. The addresses of links that are none (4, 5) and a link's title (7) are gone.
        for number in (0, 1, 2, 3, 6, 8, 9, 10, 11):
            self.assertIn(f"alert({number})", served.text)

    def test_a_report_is_rendered_once_and_not_on_every_request(self):
        self._reader("hyperloop")
        with patch.object(sample_html, "_report_html", side_effect=AssertionError("rendered again")):
            self._reader("hyperloop")

    def test_an_unlisted_name_and_a_run_hold_no_report(self):
        for path in ("/samples", "/samples/no-such-sample"):
            page = self.client.get(path).text
            self.assertNotIn("<article", page)
            self.assertIn('<div class="skeleton"></div>', page)
            self.assertEqual(page.count('<a class="sample-card"'), len(samples.SAMPLES))
        run = self.client.get("/run/20261106T000000Z-" + "a" * 32).text
        self.assertNotIn("data-served", run)

    def test_a_deployment_without_the_reports_serves_the_reader_as_before(self):
        with TemporaryDirectory() as tmp, patch.object(samples, "_EXAMPLES_ROOT", Path(tmp)):
            page = self.client.get("/samples/hyperloop").text
        self.assertIn('<div class="skeleton"></div>', page)
        self.assertIn('href="/samples/hyperloop"', page)


class SampleProvenanceTests(unittest.TestCase):
    """The page and the folder tell the same story about where each sample came from."""

    def test_the_examples_readme_documents_every_listed_sample(self):
        readme = (_REPO / "examples" / "README.md").read_text(encoding="utf-8")
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                self.assertIn(f"]({sample.file})", readme, "a listed sample is described in examples/README.md")
                self.assertIn(f"`{sample.model}`", readme, "...with the model it was run on")
        self.assertIn("Seven complete", readme)

    def test_every_sample_names_a_model_and_a_revision(self):
        for sample in samples.SAMPLES:
            with self.subTest(slug=sample.slug):
                self.assertRegex(sample.commit, r"^[0-9a-f]{7}$")
                self.assertRegex(sample.model, r"^[a-z0-9][a-z0-9.-]+$")
                self.assertRegex(sample.committed, r"^\d{4}-\d{2}-\d{2}$")
        # The notice on the page says all three: the date and the model in its
        # sentence, the revision under "Technical details".
        strings = (_REPO / "web/static/js/samples_i18n.js").read_text(encoding="utf-8")
        self.assertEqual(strings.count("{model}"), 2)
        self.assertEqual(strings.count("{commit}"), 2)
        source = (_REPO / "web/static/js/samples.js").read_text(encoding="utf-8")
        self.assertIn('.replace("{model}", () => sample.model)', source)
        self.assertIn('t("samples_revision").replace("{commit}", () => sample.commit)', source)
