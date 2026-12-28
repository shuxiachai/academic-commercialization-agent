"""A bring-your-own-key run must spend nothing of the operator's.

The deployment offers two ways in: an access code, billed to whoever runs the
service, or your own keys, billed to you. The second promise is the one these
pin, and it was not being kept.

as_env() used to copy the operator's whole environment and override three
names. Nothing that actually chooses a provider reads those three:

  * default_web_search_client() prefers Tavily whenever TAVILY_API_KEY is set,
    so a visitor's Serper key was never used and every BYOK search came out of
    the operator's Tavily quota;
  * create_llm() takes the api_key from the visitor and the base URL from the
    environment, and llm_config documents a supported setup where
    OPENAI_API_BASE points at DeepSeek — under which a visitor choosing
    "openai" had their own key sent to a host they never chose.

So the tests below assert the consequences (which client resolves, which host
a key would go to), not the presence of a variable name. The last one is the
one that matters in a year: it fails when a new credential is added to the
codebase without deciding which side of the line it falls on.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from api.runs import (
    _FREE_TO_SHARE_ENV,
    _OPERATOR_BILLED_ENV,
    BYOKCredentials,
)
from tests.test_pdf_extraction import pdf_bytes

_OPERATOR_ENV = {
    "PATH": "/usr/bin",
    "LLM_PROVIDER": "deepseek",
    "DEEPSEEK_API_KEY": "operator-deepseek",
    "DASHSCOPE_API_KEY": "operator-dashscope",
    "QWEN_API_BASE": "https://operator.invalid/v1",
    "QWEN_MODEL": "operator-qwen-model",
    "OPENAI_API_KEY": "operator-openai",
    "OPENAI_API_BASE": "https://api.deepseek.com",
    "OPENAI_MODEL_NAME": "deepseek-chat",
    "ANTHROPIC_API_KEY": "operator-anthropic",
    "SERPER_API_KEY": "operator-serper",
    "TAVILY_API_KEY": "operator-tavily",
    "LENS_API_KEY": "operator-lens",
    "NCBI_API_KEY": "operator-ncbi",
    "OPENALEX_API_KEY": "operator-openalex",
    "SEMANTIC_SCHOLAR_API_KEY": "operator-s2",
}

_GUEST = BYOKCredentials(
    llm_provider="openai",
    llm_api_key="guest-openai-key",
    serper_api_key="guest-serper-key",
    llm_model="gpt-4o",
)


_QWEN_GUEST = BYOKCredentials(
    llm_provider="qwen",
    llm_api_key="guest-qwen-key",
    serper_api_key="guest-serper-key",
    llm_model="qwen3.8-27b",
)

class NoOperatorCredentialSurvivesTests(unittest.TestCase):

    def test_no_operator_secret_appears_anywhere_in_the_subprocess_env(self):
        """Checked by value, not by variable name. A key copied into some
        other name is the same leak, and naming the variables here would only
        restate the implementation back to itself."""
        env = _GUEST.as_env(_OPERATOR_ENV)
        leaked = sorted(
            f"{name}={value}" for name, value in env.items()
            if isinstance(value, str) and value.startswith("operator-")
            and name not in _FREE_TO_SHARE_ENV
        )
        self.assertEqual(leaked, [])

    def test_every_billed_variable_is_neutralized_or_replaced(self):
        """Empty sentinels block dotenv from restoring a removed operator key."""

        env = _GUEST.as_env(_OPERATOR_ENV)
        expected = {
            "LLM_PROVIDER": "openai",
            "OPENAI_API_KEY": "guest-openai-key",
            "OPENAI_MODEL": "gpt-4o",  # the visitor's own model, required
            "SERPER_API_KEY": "guest-serper-key",
        }
        for name in _OPERATOR_BILLED_ENV:
            with self.subTest(name=name):
                self.assertEqual(env[name], expected.get(name, ""))

    def test_unrelated_environment_is_left_alone(self):
        """Scrubbing is targeted. A subprocess still needs PATH to start."""
        env = _GUEST.as_env(_OPERATOR_ENV)
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_free_rate_limit_keys_are_kept(self):
        """Deliberate, and the reason is cost: these raise a rate limit and
        charge nothing. Stripping them would slow every BYOK run to honour a
        promise about money they do not spend."""
        env = _GUEST.as_env(_OPERATOR_ENV)
        for name in _FREE_TO_SHARE_ENV:
            with self.subTest(name=name):
                self.assertEqual(env[name], _OPERATOR_ENV[name])


class GuestCredentialsAreTheOnesUsedTests(unittest.TestCase):

    def test_crewai_dotenv_side_effect_cannot_restore_operator_keys(self):
        """The child import must not repopulate names scrubbed before launch."""

        from dotenv import load_dotenv

        env = _GUEST.as_env(_OPERATOR_ENV)
        with TemporaryDirectory() as directory:
            dotenv_path = Path(directory) / ".env"
            dotenv_path.write_text(
                "TAVILY_API_KEY=operator-reloaded-tavily\n"
                "DASHSCOPE_API_KEY=operator-reloaded-qwen\n"
                "QWEN_API_BASE=https://operator-reloaded.invalid/v1\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, env, clear=True):
                load_dotenv(dotenv_path, override=False)
                self.assertEqual(os.environ["TAVILY_API_KEY"], "")
                self.assertEqual(os.environ["DASHSCOPE_API_KEY"], "")
                self.assertEqual(os.environ["QWEN_API_BASE"], "")
                self.assertEqual(
                    os.environ["OPENAI_API_KEY"], "guest-openai-key"
                )
    """Neutralizing operator keys is only half — the visitor's must be used."""

    def test_the_search_client_resolves_to_the_guest_provider(self):
        """The bug expressed as behaviour. With the operator's Tavily key in
        the environment this returned a TavilyClient, billing the operator,
        whatever the visitor supplied."""
        from academic_agent.source_clients import SerperClient, default_web_search_client

        env = _GUEST.as_env(_OPERATOR_ENV)
        with mock.patch.dict(os.environ, env, clear=True):
            client = default_web_search_client()
        self.assertIsInstance(client, SerperClient)
        self.assertEqual(client.api_key, "guest-serper-key")

    def test_the_llm_is_not_pointed_at_someone_elses_host(self):
        """OPENAI_API_BASE survived the old override, so a visitor's OpenAI
        key went to whatever host the operator had configured — DeepSeek, in
        the setup llm_config explicitly supports."""
        from academic_agent import llm_config

        env = _GUEST.as_env(_OPERATOR_ENV)
        captured: dict = {}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(llm_config, "LLM", lambda **kw: captured.update(kw)), \
                mock.patch.object(llm_config, "_wrap_with_retry", lambda x: x):
            llm_config.create_llm()

        self.assertEqual(captured["provider"], "openai")
        self.assertEqual(captured["api_key"], "guest-openai-key")
        self.assertEqual(captured["base_url"], "https://api.openai.com/v1")
        self.assertNotIn("deepseek", str(captured).lower())

    def test_the_guest_provider_wins_over_the_operators(self):
        """The operator runs DeepSeek; this visitor asked for OpenAI."""
        from academic_agent.llm_config import _detect_provider

        env = _GUEST.as_env(_OPERATOR_ENV)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(_detect_provider(), "openai")


class _FakeProc:
    """A subprocess that never exits, recording the env it was launched with."""

    launched: list[dict | None] = []


    def test_qwen_uses_official_key_name_and_fixed_request_contract(self):
        """Pin the environment-to-client seam to Alibaba's real key name."""

        from academic_agent import llm_config

        env = _QWEN_GUEST.as_env(_OPERATOR_ENV)
        self.assertEqual(env["DASHSCOPE_API_KEY"], "guest-qwen-key")
        self.assertNotIn("QWEN_API_KEY", env)

        captured: dict = {}
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(
                llm_config, "LLM", lambda **kw: captured.update(kw)
            ),
            mock.patch.object(llm_config, "_wrap_with_retry", lambda x: x),
        ):
            llm_config.create_llm(json_mode=True, temperature=0.0)

        self.assertEqual(captured["provider"], "openai")
        self.assertEqual(captured["model"], "qwen3.8-27b")
        self.assertEqual(captured["api_key"], "guest-qwen-key")
        self.assertEqual(
            captured["base_url"],
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
        self.assertEqual(
            captured["additional_params"],
            {"extra_body": {"enable_thinking": False}},
        )
        self.assertEqual(captured["temperature"], 0.0)
        self.assertNotIn("operator-", str(captured))
    def __init__(self, *args, **kwargs):
        type(self).launched.append(kwargs.get("env"))

    def poll(self):
        return None

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


class LaunchedEnvironmentTests(unittest.TestCase):
    """Asserted at the Popen call, not on as_env().

    The last defect of this shape was a value that was computed correctly and
    then never reached the caller. A unit test on as_env() alone would have
    passed through that too, so the assertion belongs where the subprocess is
    actually launched.
    """

    def setUp(self):
        from api import runs

        self._runs = runs
        self._tmp = TemporaryDirectory()
        self._root = runs.DEFAULT_OUTPUT_ROOT
        runs.DEFAULT_OUTPUT_ROOT = Path(self._tmp.name)
        _FakeProc.launched = []
        self.addCleanup(self._restore)

    def _restore(self):
        for handle in list(self._runs._registry.values()):
            if handle.log_file is not None:
                try:
                    handle.log_file.close()
                except OSError:
                    pass
        self._runs._registry.clear()
        self._runs.DEFAULT_OUTPUT_ROOT = self._root
        self._tmp.cleanup()

    def test_a_coded_run_still_inherits_the_operators_environment(self):
        """env=None means inherit. A code holder is meant to spend the
        operator's keys — the scrub must not have leaked into that path."""
        with mock.patch.object(self._runs.subprocess, "Popen", _FakeProc):
            self._runs.start_run("a topic")
        self.assertEqual(_FakeProc.launched, [None])

    def test_a_byok_run_is_launched_with_the_scrubbed_environment(self):
        with mock.patch.dict(os.environ, _OPERATOR_ENV, clear=True), \
                mock.patch.object(self._runs.subprocess, "Popen", _FakeProc):
            self._runs.start_run("a topic", byok=_GUEST)

        env = _FakeProc.launched[0]
        self.assertIsNotNone(env, "a BYOK run must never inherit the environment")
        self.assertEqual(env["TAVILY_API_KEY"], "")
        self.assertEqual(env["OPENAI_API_BASE"], "")
        self.assertEqual(env["SERPER_API_KEY"], "guest-serper-key")
        self.assertEqual(env["OPENAI_API_KEY"], "guest-openai-key")


class EveryCredentialIsClassifiedTests(unittest.TestCase):
    """The guard that outlives this change.

    A denylist is only correct on the day it is written. The next paid API

    def test_a_qwen_byok_run_launches_with_only_the_dashscope_key(self):
        with mock.patch.dict(os.environ, _OPERATOR_ENV, clear=True), \
                mock.patch.object(self._runs.subprocess, "Popen", _FakeProc):
            self._runs.start_run("a topic", byok=_QWEN_GUEST)

        env = _FakeProc.launched[0]
        self.assertEqual(env["DASHSCOPE_API_KEY"], "guest-qwen-key")
        self.assertNotIn("QWEN_API_KEY", env)
        self.assertEqual(env["OPENAI_API_KEY"], "")
        self.assertEqual(env["QWEN_MODEL"], "")
        self.assertEqual(env["QWEN_API_BASE"], "")
        self.assertEqual(env["SERPER_API_KEY"], "guest-serper-key")
    gets read with os.getenv like all the others, and nothing about adding it
    would prompt anyone to come back here — which is exactly how TAVILY_API_KEY
    came to be missing from the override in the first place.

    So this fails on an unclassified credential rather than on a leak. Adding a
    key means putting it on one side of the line on purpose.
    """

    _ROOT = Path(__file__).resolve().parent.parent
    _CREDENTIAL = re.compile(r'os\.getenv\(\s*"([A-Z0-9_]*(?:API_KEY|API_BASE))"')

    def test_no_credential_is_read_without_being_classified(self):
        found: dict[str, str] = {}
        for directory in ("src", "api"):
            for path in (self._ROOT / directory).rglob("*.py"):
                for name in self._CREDENTIAL.findall(path.read_text(encoding="utf-8")):
                    found.setdefault(name, str(path.relative_to(self._ROOT)))

        self.assertTrue(found, "the scan found nothing; the pattern is wrong")
        unclassified = sorted(
            f"{name} (read in {where})" for name, where in found.items()
            if name not in _OPERATOR_BILLED_ENV and name not in _FREE_TO_SHARE_ENV
        )
        self.assertEqual(
            unclassified, [],
            "A credential is read from the environment but is on neither list "
            "in api/runs.py. Decide: does it cost the operator money (add it "
            "to _OPERATOR_BILLED_ENV so BYOK runs cannot spend it), or is it a "
            "free rate-limit key (_FREE_TO_SHARE_ENV)?")

    def test_the_two_lists_do_not_overlap(self):
        self.assertEqual(_OPERATOR_BILLED_ENV & _FREE_TO_SHARE_ENV, frozenset())


if __name__ == "__main__":
    unittest.main()


class UploadIsBilledToWhoeverBroughtTheKeyTests(unittest.TestCase):
    """The other half of the BYOK path, which was closed off entirely.

    Uploading a paper makes an LLM call, so /api/papers could not simply be
    opened — but it was gated by the access code alone, which meant a visitor
    on their own keys could run a topic assessment and could not attach a
    paper. Half of what the composer offers, unavailable to the people the
    BYOK path exists for.

    The extraction runs in the API process, not in a run's subprocess, so
    there is no scrubbed environment for it to inherit. The credentials have
    to be passed in explicitly — and the test that matters is that no part of
    the operator's configuration reaches the call anyway.
    """

    def setUp(self):
        from api import papers

        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(papers, "PAPERS_ROOT",
                                    Path(self._tmp.name) / "_papers")
        patcher.start()
        self.addCleanup(patcher.stop)

    @property
    def _PDF(self):
        return {"file": ("p.pdf", pdf_bytes(), "application/pdf")}
    _CREDS = {"llm_provider": "openai", "llm_api_key": "guest-openai-key", "llm_model": "gpt-4o"}

    def _post(self, data=None, headers=None):
        from fastapi.testclient import TestClient

        from api.main import app

        with TestClient(app) as client:
            return client.post("/api/papers", files=self._PDF,
                               data=data or {}, headers=headers or {})

    def test_a_visitor_with_their_own_key_can_upload(self):
        from api import access

        captured: dict = {}

        def _extract(_text, _coverage, **kwargs):
            captured.update(kwargs)
            raise ValueError("stop here; the model call is not under test")

        with mock.patch.object(access, "ACCESS_CODE", "secret"), \
                mock.patch("api.main.extract_paper_contribution_from_text", _extract):
            response = self._post(self._CREDS)

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(captured["llm_provider"], "openai")
        self.assertEqual(captured["llm_api_key"], "guest-openai-key")

    def test_without_a_code_or_a_key_it_is_still_refused(self):
        """Opening it outright would let anyone spend the operator's tokens
        by uploading a PDF. Bringing a key is what replaces the code."""
        from api import access

        with mock.patch.object(access, "ACCESS_CODE", "secret"):
            self.assertEqual(self._post().status_code, 401)

    def test_a_qwen_visitor_with_their_own_key_can_upload(self):
        from api import access

        captured: dict = {}

        def _extract(_text, _coverage, **kwargs):
            captured.update(kwargs)
            raise ValueError("stop here; the model call is not under test")

        credentials = dict(self._CREDS)
        credentials["llm_provider"] = "qwen"
        credentials["llm_api_key"] = "guest-qwen-key"
        with mock.patch.object(access, "ACCESS_CODE", "secret"), \
                mock.patch("api.main.extract_paper_contribution_from_text", _extract):
            response = self._post(credentials)

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(captured["llm_provider"], "qwen")
        self.assertEqual(captured["llm_api_key"], "guest-qwen-key")

    def test_half_the_credentials_is_not_credentials(self):
        from api import access

        with mock.patch.object(access, "ACCESS_CODE", "secret"):
            self.assertEqual(
                self._post({"llm_provider": "openai"}).status_code, 422)

    def test_a_code_holder_uploads_on_the_deployments_keys(self):
        """The existing path, unchanged: no credentials in the form means the
        extraction runs on the operator's own configuration."""
        from api import access

        captured: dict = {}

        def _extract(_text, _coverage, **kwargs):
            captured.update(kwargs)
            raise ValueError("stop")

        with mock.patch.object(access, "ACCESS_CODE", "secret"), \
                mock.patch("api.main.extract_paper_contribution_from_text", _extract):
            response = self._post(headers={"X-Access-Code": "secret"})

        self.assertEqual(response.status_code, 422)
        self.assertIsNone(captured["llm_provider"])
        self.assertIsNone(captured["llm_api_key"])

    def test_the_guests_llm_reads_nothing_from_the_operators_environment(self):
        """The same redirect the subprocess scrubbing exists to stop. This
        call has no scrubbed environment to run in, so create_llm must ignore
        the environment entirely once it is handed explicit credentials —
        otherwise the operator's OPENAI_API_BASE sends a visitor's key to a
        host they never chose."""
        from academic_agent import llm_config

        captured: dict = {}
        with mock.patch.dict(os.environ, _OPERATOR_ENV, clear=True), \
                mock.patch.object(llm_config, "LLM", lambda **kw: captured.update(kw)), \
                mock.patch.object(llm_config, "_wrap_with_retry", lambda x: x):
            llm_config.create_llm(provider="openai", api_key="guest-openai-key", model="gpt-4o")

        self.assertEqual(captured["api_key"], "guest-openai-key")
        self.assertEqual(captured["base_url"], "https://api.openai.com/v1")
        self.assertEqual(captured["model"], "gpt-4o")
        self.assertNotIn("operator-", str(captured))

    def test_an_unknown_provider_is_refused_rather_than_defaulted(self):
        from academic_agent import llm_config

        with self.assertRaises(RuntimeError):
            llm_config.create_llm(provider="not-a-provider", api_key="k")

    def test_the_client_sends_the_key_it_holds(self):
        """The seam. Threading it through the server is worth nothing if the
        page never puts it in the form."""
        source = (Path(__file__).resolve().parent.parent
                  / "web" / "static" / "js" / "api.js").read_text(encoding="utf-8")
        upload = source[source.index("export function uploadPaper"):]
        self.assertIn('form.append("llm_provider"', upload)
        self.assertIn('form.append("llm_api_key"', upload)
        self.assertNotIn('form.append("serper_api_key"', upload)

    def test_byok_mode_keeps_the_paper_control_reachable(self):
        """api.js already sent the right key while app.js disabled the only
        button that could call it. Assert the browser-facing seam, not one half."""
        source = (Path(__file__).resolve().parent.parent
                  / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        start = source.index("function applyByokMode()")
        end = source.index('$("#byok-exit")', start)
        byok_mode = source[start:end]

        self.assertNotIn("attachBtn.disabled", byok_mode)
        self.assertNotIn("byok_no_attach", byok_mode)
        self.assertIn("api.setAccessCode(null)", byok_mode)


class QwenBrowserBoundaryTests(unittest.TestCase):

    def test_the_browser_exposes_the_provider_the_api_accepts(self):
        """A backend-only provider is unusable for BYOK visitors."""

        source = (
            Path(__file__).resolve().parent.parent / "web" / "index.html"
        ).read_text(encoding="utf-8")
        # The label no longer names one model: the visitor chooses the model.
        self.assertIn('<option value="qwen">', source)
