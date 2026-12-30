"""Every cause the API can name is worded for every reader, in both places.

api/runs.py holds the English sentences and the codes; web/static/js/run.js
holds the other language, keyed by the same codes. A cause added on one side
only would reach a Chinese reader in English, or not at all, with no test
failing. This file is the only thing holding the two tables together.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from api import runs

_RUN_JS = Path(__file__).resolve().parents[1] / "web" / "static" / "js" / "run.js"


def _page_keys() -> dict[str, str]:
    source = _RUN_JS.read_text(encoding="utf-8")
    table = source[source.index("const FAILURE_STRINGS = {"):source.index("/** The sentence to show for why a run stopped")]
    return {key: value for key, value in re.findall(r'^\s+"?([a-z_]+(?::[a-z_]+)?)"?: "([^"]+)",$', table, re.M)}


def _api_keys() -> set[str]:
    keys = {runs._UNKNOWN_FAILURE[0], runs._SERVER_RESTART_FAILURE[0], "cancelled", "timeout_resumable"}
    for category in runs._PUBLIC_FAILURE_CATEGORIES:
        keys.add(category.code)
        if category.deployment:
            keys.add(f"{category.code}:deployment")
        if category.own_keys:
            keys.add(f"{category.code}:own_keys")
    return keys


class FailureWordingTests(unittest.TestCase):
    def test_the_page_words_exactly_the_causes_the_api_names(self):
        self.assertEqual(set(_page_keys()), _api_keys())

    def test_codes_are_unique_and_every_marker_is_lower_case(self):
        codes = [category.code for category in runs._PUBLIC_FAILURE_CATEGORIES]
        self.assertEqual(len(codes), len(set(codes)))
        for category in runs._PUBLIC_FAILURE_CATEGORIES:
            for marker in (*category.markers, *category.late_markers):
                # The raw reason is lower-cased before matching.
                self.assertEqual(marker, marker.lower(), category.code)

    def test_each_reader_is_told_something_they_can_act_on(self):
        for category in runs._PUBLIC_FAILURE_CATEGORIES:
            with self.subTest(code=category.code):
                if category.deployment:
                    # A code holder cannot change the deployment: say so, and who can.
                    self.assertTrue(category.deployment.endswith(runs._OPERATOR_SIDE))
                if category.own_keys:
                    # An account is the only one who can fix its own keys.
                    self.assertNotIn("operator", category.own_keys.lower())
                    self.assertNotIn("deployment", category.own_keys.lower())
                    self.assertRegex(category.own_keys, r"\b[Yy]our?\b")
                # A cause the deployment's reader cannot act on is one an account can.
                self.assertFalse(category.deployment and not category.own_keys, category.code)

    def test_the_same_holds_in_chinese(self):
        page = _page_keys()
        for key, sentence in page.items():
            with self.subTest(key=key):
                self.assertRegex(sentence, r"[\u4e00-\u9fff]")
                self.assertTrue(sentence.endswith("。"))
                if key.endswith(":deployment"):
                    self.assertIn("运营者", sentence)
                if key.endswith(":own_keys"):
                    self.assertIn("你", sentence)
                    self.assertNotIn("运营者", sentence)
                    self.assertNotIn("本站", sentence)

    def test_no_wording_can_carry_what_the_provider_said(self):
        raw = ("AuthenticationError: Error code: 401 - Incorrect API key provided: sk-SECRET-KEY-123 "
               "at C:\\\\Users\\\\someone\\\\project with prompt 'CONFIDENTIAL TOPIC'")
        for funded_by in (None, "deployment", "own_keys"):
            code, sentence = runs._public_failure(raw, funded_by=funded_by)
            self.assertEqual(code, "provider_auth")
            for leaked in ("SECRET", "someone", "CONFIDENTIAL", "401"):
                self.assertNotIn(leaked, sentence)

    def test_the_owner_marker_decides_whose_keys_and_nothing_else(self):
        import tempfile
        with tempfile.TemporaryDirectory() as raw:
            run_dir = Path(raw)
            self.assertIsNone(runs._funded_by(run_dir))
            for owner, expected in (("user:7", "own_keys"), ("code-hash", "deployment"), ("", "deployment")):
                (run_dir / ".owner").write_text(owner, encoding="utf-8")
                self.assertEqual(runs._funded_by(run_dir), expected, owner)


class ProviderFailureTests(unittest.TestCase):
    """Provider-format balance, fault and inspection errors used to read as unknown (#1515)."""

    def test_provider_errors_have_their_cause_for_every_reader(self):
        cases = (
            ("Error code: 402 - Insufficient Balance", "provider_billing"),
            ("Error code: 400 - Your credit balance is too low", "provider_billing"),
            ("Error code: 402 - billing_error", "provider_billing"),
            ("Error code: 500 - Internal server error", "provider_error"),
            ("Error code: 502 - Bad Gateway", "provider_error"),
            ("Error code: 503 - Server overloaded", "provider_error"),
            ("Error code: 529 - overloaded_error", "provider_error"),
            ("overloaded_error", "provider_error"),
            ("Error code: 400 - data_inspection_failed: blocked", "provider_content_blocked"),
            ("DataInspectionFailed", "provider_content_blocked"),
            ("Error code: 503 - Service Unavailable", "provider_unreachable"),
        )
        for raw, expected in cases:
            for funded_by in (None, "deployment", "own_keys"):
                with self.subTest(raw=raw, funded_by=funded_by):
                    self.assertEqual(runs._public_failure(raw, funded_by=funded_by)[0], expected)
                    self.assertEqual(runs._public_failure(raw.upper(), funded_by=funded_by)[0], expected)

    def test_numbers_and_unrelated_provider_errors_are_not_fault_markers(self):
        for raw in (
            "500 cycles", "402 cycles", "502 samples", "503 observations", "529 records",
            "request_id 7f5002", "request_id 7f4022", "request_id 7f5029",
            "context_length_exceeded", "unsupported_country_region_territory", "not_found_error",
            "Error code: 4020", "Error code: 5000", "Error code: 5021", "Error code: 5039", "Error code: 5290",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(runs._public_failure(raw)[0], "unknown")

    def test_new_provider_markers_do_not_take_an_existing_cause_or_refund(self):
        """A 5xx or inspection phrase beside an existing cause must not change its classification."""
        existing = (
            ("Request timed out.", "provider_unreachable"),
            ("APIConnectionError", "provider_unreachable"),
            ("Service Unavailable", "provider_unreachable"),
            ("The model declined to answer; nothing it sent was used", "provider_content_blocked"),
            ("answer was cut at the model's output limit", "provider_output_limit"),
            ("RunDeadlineExceeded: deadline exceeded", "timeout"),
            ("invalid api key", "provider_auth"),
            ("free quota", "provider_free_quota"),
            ("overdue payment", "provider_billing"),
            ("model_not_found", "provider_model_unavailable"),
            ("invalid_parameter_error", "provider_request_rejected"),
            ("rate limit", "provider_rate_limited"),
            ("no english search phrase", "topic_not_translated"),
            ("validated sources", "insufficient_evidence"),
            ("invalid json", "provider_response_format"),
            ("guardrail", "quality_checks"),
        )
        for raw, expected in existing:
            for addition in ("Error code: 500", "Error code: 503", "data_inspection_failed", "DataInspectionFailed",
                             "Insufficient Balance", "credit balance is too low", "billing_error", "Error code: 402"):
                with self.subTest(raw=raw, addition=addition):
                    self.assertEqual(runs._public_failure(f"{raw}; {addition}")[0], expected)

    def test_provider_fault_precedes_only_the_runs_remaining_time_limit(self):
        order = [category.code for category in runs._PUBLIC_FAILURE_CATEGORIES]
        self.assertLess(order.index("provider_unreachable"), order.index("provider_error"))
        self.assertEqual(order[-1], "run_time_limit")
        for raw, expected in (("Error code: 500", "provider_error"),
                              ("data_inspection_failed", "provider_content_blocked")):
            self.assertEqual(runs._public_failure(f"{raw}; a bounded provider attempt requires 300s")[0], expected)

    def test_provider_faults_and_content_blocks_are_not_operator_alerts(self):
        for code in ("provider_error", "provider_content_blocked"):
            category = next(c for c in runs._PUBLIC_FAILURE_CATEGORIES if c.code == code)
            self.assertIsNone(category.deployment)
            self.assertNotIn(code, runs.OPERATOR_FAILURE_CODES)


class CutAnswerFailureTests(unittest.TestCase):
    """A run that failed because a provider cut an answer says so, to each reader.

    Before, such a run failed as "quality_checks" or "provider_response_format"
    after paying for the cut answer two or three times, or did not fail."""

    def _raw(self, stage="Technology Commercialization Report Writer", reason="length") -> str:
        from academic_agent.llm_config import AnswerCutError
        from academic_agent.pipeline_worker import _error_text
        return _error_text(AnswerCutError(stage, reason))

    def test_each_reader_is_told_the_model_ran_out_of_room(self):
        for reason in ("length", "max_tokens"):
            for funded_by, phrase in ((None, "larger output limit"), ("deployment", "the operator"),
                                      ("own_keys", "under API keys")):
                with self.subTest(reason=reason, funded_by=funded_by):
                    code, sentence = runs._public_failure(self._raw(reason=reason), funded_by=funded_by)
                    self.assertEqual(code, "provider_output_limit")
                    self.assertIn("output limit", sentence)
                    self.assertIn(phrase, sentence)

    def test_the_own_keys_reader_is_told_the_room_the_report_needs(self):
        # A reader who can name the model is told why a bigger one is needed, and which button to press.
        code, sentence = runs._public_failure(self._raw(), funded_by="own_keys")
        self.assertEqual(code, "provider_output_limit")
        self.assertIn("median was 5,868 tokens and the longest 13,506", sentence)
        self.assertIn("then press Resume from checkpoint", sentence)

    def test_it_is_the_operators_to_fix_on_the_deployments_keys(self):
        self.assertIn("provider_output_limit", runs.OPERATOR_FAILURE_CODES)

    def test_no_other_category_claims_it_first(self):
        # Whatever a node is called, and whatever the framework writes around the error.
        for raw in (
            self._raw(stage="Guardrail timeout checker"),
            self._raw(stage="invalid json rate limit validated sources"),
            "Task failed guardrail validation: " + self._raw(),
            self._raw() + " (caused by JSONDecodeError: invalid json)",
        ):
            with self.subTest(raw=raw[:60]):
                self.assertEqual(runs._public_failure(raw)[0], "provider_output_limit")

    def test_the_failures_it_sits_beside_are_read_as_before(self):
        for raw, code in (
            ("Request timed out.", "provider_unreachable"),
            ("RunDeadlineExceeded: deadline exceeded with 12 s left", "timeout"),
            ("Task failed guardrail validation after 1 retries", "quality_checks"),
            ("JSONDecodeError: invalid json", "provider_response_format"),
            ("Error code: 429 - rate limit reached", "provider_rate_limited"),
            ("the output limit was mentioned by a model", "unknown"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(runs._public_failure(raw)[0], code)

    def test_the_api_documents_the_code_wherever_it_lists_the_others(self):
        from api import models
        listed = 0
        for model in (getattr(models, name) for name in dir(models)):
            fields = getattr(model, "model_fields", None) or {}
            description = getattr(fields.get("error_code"), "description", "") or ""
            if "provider_auth" in description:
                listed += 1
                for category in runs._PUBLIC_FAILURE_CATEGORIES:
                    self.assertIn(category.code, description, model.__name__)
        self.assertGreaterEqual(listed, 2)

    def test_the_operating_guide_lists_every_cause_that_is_the_operators(self):
        guide = (_RUN_JS.parents[3] / "docs" / "operating-guide.md").read_text(encoding="utf-8")
        start = guide.index("The operator's reasons are the codes")
        listed = set(re.findall(r"`([a-z_]+)`", guide[start:guide.index(":", start)]))
        self.assertEqual(listed, set(runs.OPERATOR_FAILURE_CODES))

    def test_an_attempt_that_was_cut_is_a_documented_outcome(self):
        from api import models
        self.assertIn("cut", models.StepEvent.model_fields["outcome"].description)


if __name__ == "__main__":
    unittest.main()
