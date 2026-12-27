"""Tests for the CLI entry point registered in pyproject.toml.

This path had no test at all, and drifted a full generation behind the worker
because of it: no evidence artifacts, no token accounting, no citation screen,
no per-domain degradation, and a report selected by negative index long after
the worker had abandoned that as unsafe. Nothing failed, because nothing ran.

So these assert the property that keeps it from drifting again — that the CLI
starts the same worker every other entry point does — rather than re-testing
the pipeline through a second door.
"""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from academic_agent import main as cli
from tests.scripted_waits import SCENARIO


def _args(**over) -> argparse.Namespace:
    base = {"topic": "solid-state batteries", "language": "",
            "weight_profile": "", "paper_json": ""}
    base.update(over)
    return argparse.Namespace(**base)


class ModuleExecutionTests(TestCase):
    def test_python_module_execution_reaches_the_parser(self):
        """The documented module command used to exit zero without running.

        Python module execution runs top-level code rather than the console
        script registered in pyproject.toml. Exercising --help proves the
        module seam reaches run() without starting a paid worker.
        """
        completed = subprocess.run(
            [sys.executable, "-m", "academic_agent.main", "--help"],
            capture_output=True,
            text=True,
            check=False,
            timeout=SCENARIO,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("--topic", completed.stdout)


class CommandConstructionTests(TestCase):

    def test_it_launches_the_worker_module(self):
        """The whole point of the rewrite: one implementation of a run."""
        cmd = cli.build_command("20260101T000000Z-abc", _args())
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(cmd[1:3], ["-m", "academic_agent.pipeline_worker"])

    def test_run_id_and_topic_are_positional_in_that_order(self):
        cmd = cli.build_command("20260101T000000Z-abc", _args())
        self.assertEqual(
            cmd[-3:],
            ["--", "20260101T000000Z-abc", "solid-state batteries"],
        )

    def test_topic_is_stripped(self):
        """An unstripped topic reaches the retrieval layer as a different
        string and quietly changes what is searched for."""
        cmd = cli.build_command("r", _args(topic="  perovskite  "))
        self.assertEqual(cmd[-3:], ["--", "r", "perovskite"])

    def test_optional_flags_are_omitted_when_unset(self):
        """Passing --language '' would force an empty language rather than
        leaving detection to the worker."""
        cmd = cli.build_command("r", _args())
        for flag in ("--language", "--weight-profile", "--paper-json"):
            with self.subTest(flag=flag):
                self.assertNotIn(flag, cmd)

    def test_optional_flags_are_forwarded_when_set(self):
        cmd = cli.build_command("r", _args(
            language="Chinese", weight_profile="biomedical",
            paper_json="/tmp/paper.json"))
        for flag, value in (("--language", "Chinese"),
                            ("--weight-profile", "biomedical"),
                            ("--paper-json", "/tmp/paper.json")):
            with self.subTest(flag=flag):
                self.assertEqual(cmd[cmd.index(flag) + 1], value)

    def test_cli_arguments_round_trip_through_the_worker_parser(self):
        """Guards the seam with the worker's real parser: a renamed flag fails
        here, and a topic like -196°C used to be read as an option, so the
        worker exited before the assessment began."""
        import academic_agent.pipeline_worker as worker

        for topic in ("-196°C", "solid-state batteries", "--weird", "-x"):
            with self.subTest(topic=topic):
                cli_args = cli._parser().parse_args([
                    f"--topic={topic}",
                    "--language=Chinese",
                    "--weight-profile=biomedical",
                    "--paper-json=/tmp/paper.json",
                ])
                cmd = cli.build_command("20260101T000000Z-abc", cli_args)
                parsed = worker._parser().parse_args(cmd[3:])

                self.assertEqual(
                    cmd[-3:], ["--", "20260101T000000Z-abc", topic]
                )
                self.assertEqual(parsed.run_id, "20260101T000000Z-abc")
                self.assertEqual(parsed.topic, topic)
                self.assertEqual(parsed.language, "Chinese")
                self.assertEqual(parsed.weight_profile, "biomedical")
                self.assertEqual(parsed.paper_json, "/tmp/paper.json")


    def test_the_profile_names_match_the_scoring_module(self):
        """The names are spelled out in the CLI on purpose — importing
        `evidence` would load `.env` and start telemetry — so pin the copy to
        the source of truth it mirrors."""
        from academic_agent.evidence import _WEIGHT_PROFILES

        self.assertEqual(
            sorted(cli._WEIGHT_PROFILE_NAMES), sorted(_WEIGHT_PROFILES))

    def test_the_key_names_match_the_model_configuration(self):
        """Copied for the same reason. A provider added there and not here
        would have its key check skipped."""
        from academic_agent.llm_config import _PROVIDER_KEY_NAMES

        self.assertEqual(cli._MODEL_KEY_NAMES, _PROVIDER_KEY_NAMES)


_KEY_VARIABLES = ("LLM_PROVIDER", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY",
                  "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                  "TAVILY_API_KEY", "SERPER_API_KEY")


def _isolate_keys(case: TestCase, **values: str) -> Path:
    """Leave only `values` of the key variables set, and point the CLI at a
    .env that does not exist yet, so no test reads the developer's own."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    env_file = Path(tmp.name) / ".env"
    environment = mock.patch.dict(os.environ, values)
    environment.start()  # restores the whole environment, .env values included
    case.addCleanup(environment.stop)
    for name in _KEY_VARIABLES:
        if name not in values:
            os.environ.pop(name, None)
    patched = mock.patch.object(cli, "_ENV_FILE", env_file)
    patched.start()
    case.addCleanup(patched.stop)
    return env_file


class MissingKeyTests(TestCase):
    """Without keys the worker made a run directory and ended in a traceback
    that named one of the two search keys and no model key (#1420)."""

    def _refusal(self, **values: str) -> str:
        """The message of a run that must be refused before it exists."""
        _isolate_keys(self, **values)
        return self._refusal_as_set_up()

    def _refusal_as_set_up(self, *args: str) -> str:
        argv = ["academic_agent", *(args or ("--topic", "valid"))]
        with mock.patch.object(cli.subprocess, "run") as spawn, \
             mock.patch.object(cli, "create_run_id") as create, \
             mock.patch.object(sys, "argv", argv), \
             mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr, \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()
        self.assertEqual(exit_ctx.exception.code, 2)
        create.assert_not_called()
        spawn.assert_not_called()
        return stderr.getvalue()

    def _assert_starts(self) -> None:
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(sys, "argv", ["academic_agent", "--topic", "valid"]), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()
        self.assertEqual(exit_ctx.exception.code, 0)
        spawn.assert_called_once()

    def test_without_any_key_both_kinds_are_named(self):
        message = self._refusal()
        self.assertIn("- a model key: set one of DEEPSEEK_API_KEY, DASHSCOPE_API_KEY, "
                      "ANTHROPIC_API_KEY or OPENAI_API_KEY\n", message)
        self.assertIn("- a web search key: set TAVILY_API_KEY or SERPER_API_KEY\n", message)
        self.assertIn(".env", message)

    def test_with_only_a_model_key_only_the_search_keys_are_named(self):
        for name in ("DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY",
                     "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            with self.subTest(name=name):
                message = self._refusal(**{name: "made-up"})
                self.assertIn("a web search key", message)
                self.assertNotIn("a model key", message)

    def test_with_only_a_search_key_only_the_model_keys_are_named(self):
        for name in ("TAVILY_API_KEY", "SERPER_API_KEY"):
            with self.subTest(name=name):
                message = self._refusal(**{name: "made-up"})
                self.assertIn("a model key", message)
                self.assertNotIn("a web search key", message)

    def test_a_chosen_provider_is_told_the_keys_it_reads(self):
        message = self._refusal(LLM_PROVIDER="qwen", DEEPSEEK_API_KEY="made-up",
                                TAVILY_API_KEY="made-up")
        self.assertIn("LLM_PROVIDER=qwen: set DASHSCOPE_API_KEY or OPENAI_API_KEY\n", message)
        self.assertNotIn("DEEPSEEK_API_KEY", message)

    def test_a_chosen_provider_starts_with_any_key_it_reads(self):
        for name in ("DASHSCOPE_API_KEY", "OPENAI_API_KEY"):
            with self.subTest(name=name):
                _isolate_keys(self, LLM_PROVIDER=" Qwen ", SERPER_API_KEY="made-up",
                              **{name: "made-up"})
                self._assert_starts()

    def test_an_unknown_provider_is_left_to_the_worker(self):
        """The worker names the providers it knows; a key would not help."""
        _isolate_keys(self, LLM_PROVIDER="made-up", TAVILY_API_KEY="made-up")
        self._assert_starts()

    def test_keys_that_are_only_in_the_env_file_are_found(self):
        env_file = _isolate_keys(self)
        env_file.write_text(
            "DEEPSEEK_API_KEY=made-up\nTAVILY_API_KEY=made-up\n", encoding="utf-8")
        self._assert_starts()

    def test_the_environment_wins_over_the_env_file(self):
        """Also when it is empty: the worker would not see the file's value."""
        env_file = _isolate_keys(self, LLM_PROVIDER="qwen", TAVILY_API_KEY="")
        env_file.write_text(
            "LLM_PROVIDER=deepseek\nDEEPSEEK_API_KEY=made-up\nTAVILY_API_KEY=made-up\n",
            encoding="utf-8")
        message = self._refusal_as_set_up()
        self.assertIn("LLM_PROVIDER=qwen", message)
        self.assertIn("a web search key", message)

    def test_an_empty_value_counts_as_missing(self):
        env_file = _isolate_keys(self, OPENAI_API_KEY="  ")
        env_file.write_text("DEEPSEEK_API_KEY=\nTAVILY_API_KEY=\n", encoding="utf-8")
        message = self._refusal_as_set_up()
        self.assertIn("a model key", message)
        self.assertIn("a web search key", message)

    def test_no_value_is_ever_printed(self):
        env_file = _isolate_keys(self, LLM_PROVIDER="qwen",
                                 DEEPSEEK_API_KEY="value-in-environment")
        env_file.write_text("ANTHROPIC_API_KEY=value-in-file\n", encoding="utf-8")
        self.assertNotIn("value-in", self._refusal_as_set_up())

        # A key pasted into the wrong variable
        self.assertNotIn("value-in", self._refusal(LLM_PROVIDER="value-in-provider"))

    def test_help_and_argument_errors_need_no_keys(self):
        _isolate_keys(self)
        with mock.patch.object(sys, "argv", ["academic_agent", "--help"]), \
             mock.patch.object(sys, "stdout", new_callable=io.StringIO) as stdout, \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()
        self.assertEqual(exit_ctx.exception.code, 0)
        self.assertIn("--topic", stdout.getvalue())

        for args, expected in ((("--topci", "x"), "--topci"),
                               (("--topic", ""), "1 to 300 characters"),
                               (("--topic", "solid", "state"), "quotes")):
            with self.subTest(args=args):
                message = self._refusal_as_set_up(*args)
                self.assertIn(expected, message)
                self.assertNotIn("API keys", message)


class ExitBehaviourTests(TestCase):

    def setUp(self):
        _isolate_keys(self, DEEPSEEK_API_KEY="made-up", TAVILY_API_KEY="made-up")

    def _run_cli(self, returncode: int):
        completed = subprocess.CompletedProcess(args=[], returncode=returncode)
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(sys, "argv", ["academic_agent", "--topic", "x y z"]), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()
        return exit_ctx.exception.code, spawn

    def test_the_worker_exit_code_is_propagated(self):
        """A CLI that exits 0 on a failed run breaks every script wrapping it,
        and the worker is the only thing that knows whether the run worked."""
        self.assertEqual(self._run_cli(1)[0], 1)
        self.assertEqual(self._run_cli(0)[0], 0)

    def test_output_is_inherited_not_captured(self):
        """The worker's stage log is the only progress a terminal user sees;
        capturing it would make a three-minute run look like a hang."""
        _code, spawn = self._run_cli(0)
        kwargs = spawn.call_args.kwargs
        self.assertNotIn("capture_output", kwargs)
        self.assertNotIn("stdout", kwargs)

    def test_a_failure_is_not_rewrapped_in_another_exception(self):
        """It used to raise RuntimeError(...) from exc, which buried the
        worker's own diagnosis under a second traceback."""
        code, _spawn = self._run_cli(1)
        self.assertEqual(code, 1)

    def test_misspelled_topic_is_rejected_before_worker(self):
        """Regression: --topci launched the worker with the default topic."""
        with mock.patch.object(cli.subprocess, "run") as spawn, \
             mock.patch.object(sys, "argv", ["academic_agent", "--topci", "x"]), \
             mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr, \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertNotEqual(exit_ctx.exception.code, 0)
        self.assertIn("--topci", stderr.getvalue())
        spawn.assert_not_called()

    def test_misspelled_language_is_rejected_before_worker(self):
        """Regression: --langauge discarded the requested report language."""
        argv = ["academic_agent", "--topic", "valid", "--langauge", "Chinese"]
        with mock.patch.object(cli.subprocess, "run") as spawn, \
             mock.patch.object(sys, "argv", argv), \
             mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr, \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertNotEqual(exit_ctx.exception.code, 0)
        self.assertIn("--langauge", stderr.getvalue())
        spawn.assert_not_called()

    def test_unknown_weight_profile_is_rejected_before_worker(self):
        """Regression: the value was forwarded unchecked, dropped with a
        warning mid-run, and the profile detected from the topic was used
        instead — scoring a run against a rubric nobody asked for."""
        argv = ["academic_agent", "--topic", "valid",
                "--weight-profile", "biomedcial"]
        with mock.patch.object(cli.subprocess, "run") as spawn, \
             mock.patch.object(sys, "argv", argv), \
             mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr, \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertEqual(exit_ctx.exception.code, 2)
        self.assertIn("biomedcial", stderr.getvalue())
        spawn.assert_not_called()

    def test_unknown_language_is_rejected_before_worker(self):
        """Regression: unknown --language values ran the worker without fixed
        headings or an embedded CJK PDF font."""
        for bad in ("Chinse", "chinese", "zh-CN"):
            with self.subTest(language=bad):
                argv = ["academic_agent", "--topic", "valid", "--language", bad]
                with mock.patch.object(cli.subprocess, "run") as spawn, \
                     mock.patch.object(sys, "argv", argv), \
                     mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr, \
                     self.assertRaises(SystemExit) as exit_ctx:
                    cli.run()

                self.assertEqual(exit_ctx.exception.code, 2)
                err = stderr.getvalue()
                self.assertIn(bad, err)
                for expected in ("English", "Chinese", "Simplified Chinese", "Japanese"):
                    self.assertIn(expected, err)
                spawn.assert_not_called()

    def test_valid_languages_reach_the_worker(self):
        run_id = "20260101T000000Z-fixedcli"
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        for lang in ("English", "Chinese", "Simplified Chinese", "Japanese"):
            with self.subTest(language=lang):
                argv = ["academic_agent", "--topic", "valid", "--language", lang]
                with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
                     mock.patch.object(cli, "create_run_id", return_value=run_id), \
                     mock.patch.object(sys, "argv", argv), \
                     self.assertRaises(SystemExit) as exit_ctx:
                    cli.run()

                self.assertEqual(exit_ctx.exception.code, 0)
                command = spawn.call_args.args[0]
                self.assertEqual(command[command.index("--language") + 1], lang)

    def test_valid_topic_and_language_reach_the_worker(self):
        run_id = "20260101T000000Z-fixedcli"
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        argv = ["academic_agent", "--topic", "valid", "--language", "Chinese"]
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(cli, "create_run_id", return_value=run_id), \
             mock.patch.object(sys, "argv", argv), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertEqual(exit_ctx.exception.code, 0)
        command = spawn.call_args.args[0]
        self.assertEqual(command[-3:], ["--", run_id, "valid"])
        self.assertEqual(command[command.index("--language") + 1], "Chinese")

    def test_no_arguments_still_reach_the_worker_with_the_default_topic(self):
        run_id = "20260101T000000Z-fixedcli"
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(cli, "create_run_id", return_value=run_id), \
             mock.patch.object(sys, "argv", ["academic_agent"]), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertEqual(exit_ctx.exception.code, 0)
        self.assertEqual(
            spawn.call_args.args[0][-3:], ["--", run_id, cli._DEFAULT_TOPIC]
        )

    def test_equals_abbreviations_and_positionals_remain_accepted(self):
        run_id = "20260101T000000Z-fixedcli"
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        # A plain word is only accepted after `--`; before it, it is refused
        # as the rest of an unquoted topic (see the test of left-over words).
        argv = ["academic_agent", "--top=valid", "--lang=Chinese", "--", "ignored"]
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(cli, "create_run_id", return_value=run_id), \
             mock.patch.object(sys, "argv", argv), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertEqual(exit_ctx.exception.code, 0)
        command = spawn.call_args.args[0]
        self.assertEqual(command[-3:], ["--", run_id, "valid"])
        self.assertEqual(command[command.index("--language") + 1], "Chinese")

    def test_dash_prefixed_topic_reaches_the_worker_parser_through_run(self):
        """A -196°C topic was parsed as an option and exited before assessment."""
        import academic_agent.pipeline_worker as worker

        run_id = "20260101T000000Z-fixedcli"
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        argv = ["academic_agent", "--topic=-196°C", "--language", "Chinese"]
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(cli, "create_run_id", return_value=run_id), \
             mock.patch.object(sys, "argv", argv), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertEqual(exit_ctx.exception.code, 0)
        command = spawn.call_args.args[0]
        parsed = worker._parser().parse_args(command[3:])
        self.assertEqual(parsed.topic, "-196°C")
        self.assertEqual(parsed.language, "Chinese")
        self.assertEqual(parsed.run_id, run_id)

    def test_flag_shaped_positionals_are_ignored_without_hiding_long_typos(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        positionals = ["-1", "-0.5", "-.5", "-42", "-", "- some note"]
        argv = ["academic_agent", "--topic", "valid", *positionals]
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(sys, "argv", argv), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertEqual(exit_ctx.exception.code, 0)
        spawn.assert_called_once()

        for unknown_option in ("-x", "--langauge=Simplified Chinese"):
            with self.subTest(unknown_option=unknown_option), \
                 mock.patch.object(cli.subprocess, "run") as spawn, \
                 mock.patch.object(
                     sys, "argv",
                     ["academic_agent", "--topic", "valid", unknown_option],
                 ), \
                 mock.patch.object(
                     sys, "stderr", new_callable=io.StringIO,
                 ) as stderr, \
                 self.assertRaises(SystemExit) as exit_ctx:
                cli.run()

            self.assertNotEqual(exit_ctx.exception.code, 0)
            self.assertIn(unknown_option, stderr.getvalue())
            spawn.assert_not_called()

    def test_leftover_words_of_an_unquoted_topic_are_refused_before_worker(self):
        # (arguments, left-over words, the quoted --topic the error suggests)
        cases = (
            (["--topic", "solid", "state", "batteries"], "state batteries",
             '--topic "solid state batteries"'),
            (["--topic", "perovskite", "--language", "Chinese", "tandem"], "tandem",
             '--topic "perovskite tandem"'),
            (["--topic", "valid", "-1", "stray"], "stray", '--topic "valid stray"'),
            (["--top=solid", "state"], "state", '--topic "solid state"'),
            # Without --topic the default topic must not be joined to the words
            (["solid", "state"], "solid state", '--topic "solid state"'),
        )
        for args, leftover, suggestion in cases:
            with self.subTest(args=args), \
                 mock.patch.object(cli.subprocess, "run") as spawn, \
                 mock.patch.object(sys, "argv", ["academic_agent", *args]), \
                 mock.patch.object(
                     sys, "stderr", new_callable=io.StringIO,
                 ) as stderr, \
                 self.assertRaises(SystemExit) as exit_ctx:
                cli.run()

            self.assertNotEqual(exit_ctx.exception.code, 0)
            message = stderr.getvalue()
            self.assertIn(leftover, message)
            self.assertIn("quotes", message)
            self.assertTrue(message.rstrip().endswith(suggestion), message)
            self.assertNotIn(cli._DEFAULT_TOPIC, message)
            spawn.assert_not_called()

    def test_empty_or_over_long_topic_is_refused_before_a_run_exists(self):
        # RunSpec refused these in the worker, after the CLI had made a run
        for topic, length in (("", 0), ("   ", 0), ("x" * 301, 301)):
            with self.subTest(length=len(topic)), \
                 mock.patch.object(cli.subprocess, "run") as spawn, \
                 mock.patch.object(cli, "create_run_id") as create, \
                 mock.patch.object(sys, "argv", ["academic_agent", "--topic", topic]), \
                 mock.patch.object(
                     sys, "stderr", new_callable=io.StringIO,
                 ) as stderr, \
                 self.assertRaises(SystemExit) as exit_ctx:
                cli.run()

            self.assertEqual(exit_ctx.exception.code, 2)
            message = stderr.getvalue()
            self.assertIn("--topic", message)
            self.assertIn("1 to 300 characters", message)
            self.assertIn(f"got {length}", message)
            create.assert_not_called()
            spawn.assert_not_called()

    def test_topic_at_the_limit_or_padded_with_spaces_still_starts(self):
        import academic_agent.pipeline_worker as worker

        completed = subprocess.CompletedProcess(args=[], returncode=0)
        for topic, sent in (("x" * 300, "x" * 300),
                            ("  solid state batteries  ", "solid state batteries"),
                            ("  " + "y" * 300 + "  ", "y" * 300)):
            with self.subTest(length=len(topic)), \
                 mock.patch.object(
                     cli.subprocess, "run", return_value=completed,
                 ) as spawn, \
                 mock.patch.object(sys, "argv", ["academic_agent", "--topic", topic]), \
                 self.assertRaises(SystemExit) as exit_ctx:
                cli.run()

            self.assertEqual(exit_ctx.exception.code, 0)
            spawn.assert_called_once()
            parsed = worker._parser().parse_args(spawn.call_args.args[0][3:])
            self.assertEqual(parsed.topic, sent)

    def test_topic_limit_matches_run_spec(self):
        from academic_agent.run_spec import RunSpec

        limits = RunSpec.model_fields["topic"].metadata
        self.assertIn(cli._TOPIC_MAX_CHARS,
                      [getattr(limit, "max_length", None) for limit in limits])
        self.assertIn(1, [getattr(limit, "min_length", None) for limit in limits])

    def test_unknown_flag_is_still_named_when_words_are_left_over_too(self):
        argv = ["academic_agent", "--topic", "solid", "state", "--langauge=Chinese"]
        with mock.patch.object(cli.subprocess, "run") as spawn, \
             mock.patch.object(sys, "argv", argv), \
             mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr, \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertNotEqual(exit_ctx.exception.code, 0)
        self.assertIn("--langauge=Chinese", stderr.getvalue())
        spawn.assert_not_called()

    def test_quoted_topic_and_words_after_double_dash_still_start(self):
        import academic_agent.pipeline_worker as worker

        completed = subprocess.CompletedProcess(args=[], returncode=0)
        for args in (
            ["--topic", "solid state batteries"],
            ["--topic", "valid", "--", "stray", "words"],
        ):
            with self.subTest(args=args), \
                 mock.patch.object(
                     cli.subprocess, "run", return_value=completed,
                 ) as spawn, \
                 mock.patch.object(sys, "argv", ["academic_agent", *args]), \
                 self.assertRaises(SystemExit) as exit_ctx:
                cli.run()

            self.assertEqual(exit_ctx.exception.code, 0)
            spawn.assert_called_once()
            command = spawn.call_args.args[0]
            parsed = worker._parser().parse_args(command[3:])
            self.assertEqual(parsed.topic, args[1])

    def test_double_dash_keeps_flag_shaped_positionals_accepted(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        argv = ["academic_agent", "--topic", "valid", "--", "--not-a-flag"]
        with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
             mock.patch.object(sys, "argv", argv), \
             self.assertRaises(SystemExit) as exit_ctx:
            cli.run()

        self.assertEqual(exit_ctx.exception.code, 0)
        spawn.assert_called_once()

    def test_unusable_paper_json_is_rejected_before_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.json"
            directory = root / "paper_dir"
            directory.mkdir()
            for label, bad_path, expected in (
                ("missing", missing, "does not exist"),
                ("directory", directory, "directory"),
            ):
                with self.subTest(case=label):
                    argv = [
                        "academic_agent",
                        "--topic",
                        "valid",
                        "--paper-json",
                        str(bad_path),
                    ]
                    with mock.patch.object(cli.subprocess, "run") as spawn, \
                         mock.patch.object(sys, "argv", argv), \
                         mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr, \
                         self.assertRaises(SystemExit) as exit_ctx:
                        cli.run()

                    self.assertNotEqual(exit_ctx.exception.code, 0)
                    self.assertIn("--paper-json", stderr.getvalue())
                    self.assertIn(expected, stderr.getvalue())
                    spawn.assert_not_called()

    def test_valid_paper_json_file_reaches_the_worker(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        with tempfile.TemporaryDirectory() as tmp:
            paper_file = Path(tmp) / "paper.json"
            paper_file.write_text('{"title": "Study"}', encoding="utf-8")
            argv = [
                "academic_agent",
                "--topic",
                "valid",
                "--paper-json",
                str(paper_file),
            ]
            with mock.patch.object(cli.subprocess, "run", return_value=completed) as spawn, \
                 mock.patch.object(sys, "argv", argv), \
                 self.assertRaises(SystemExit) as exit_ctx:
                cli.run()

        self.assertEqual(exit_ctx.exception.code, 0)
        command = spawn.call_args.args[0]
        self.assertEqual(command[command.index("--paper-json") + 1], str(paper_file))


class NoSecondPipelineTests(TestCase):
    """The drift this file exists to prevent was possible because the CLI had
    its own copy of the run. It should now have none."""

    def test_the_cli_does_not_drive_the_crew_itself(self):
        import inspect

        source = inspect.getsource(cli)
        for symbol in ("AcademicAgent", "kickoff", "collect_source_collection",
                       "tasks_output"):
            with self.subTest(symbol=symbol):
                self.assertNotIn(f"{symbol}(", source)

    def test_only_one_module_starts_a_worker_besides_the_api(self):
        """If a third caller ever grows its own pipeline, this is where it
        shows up."""
        import inspect
        from pathlib import Path

        repo = Path(inspect.getfile(cli)).resolve().parents[2]
        starters = []
        for path in list((repo / "src").rglob("*.py")) + list((repo / "api").rglob("*.py")):
            if path.name == "pipeline_worker.py":
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if "academic_agent.pipeline_worker" in text and "subprocess" in text:
                starters.append(path.name)
        self.assertEqual(sorted(starters), ["main.py", "runs.py"])
