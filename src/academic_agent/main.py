#!/usr/bin/env python
"""Command-line entry point for the commercialization assessment crew.

Delegates to `pipeline_worker` rather than driving the crew itself.

It used to drive the crew inline, and drifted a full generation behind: no
evidence artifacts, no token accounting, no citation screen, no per-domain
degradation, and no way to pass a language or an uploaded paper. Every one of
those was added to the worker and none reached here, because nothing exercised
this path — a shipped entry point that no test and no user ran.

It was also still selecting the report with `tasks_output[-2]`, which the
worker abandoned deliberately: with negative indices, inserting a task in the
middle of the pipeline silently changes which output is persisted as the
report, and nothing raises. The indices happen to coincide at six tasks, which
is exactly why the divergence survived.

Delegating removes the class of problem rather than this instance of it. There
is one implementation of a run, and every entry point starts the same
subprocess against the same outputs directory — which is what the architecture
already claimed.
"""

import argparse
import os
import re
import subprocess
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv

from academic_agent.report_display import HEADING_TRANSLATIONS
from academic_agent.run_output import DEFAULT_OUTPUT_ROOT, create_run_id

warnings.filterwarnings("ignore", category=SyntaxWarning, module="pysbd")

_DEFAULT_TOPIC = "CRISPR gene editing applications in agriculture"
# RunSpec.topic's limit, counted after trimming (the API's minimum of 3 is its own)
_TOPIC_MAX_CHARS = 300
_NEGATIVE_NUMBER = re.compile(r"^-\d+$|^-\d*\.\d+$")

# The five rubric names `--weight-profile` accepts. Spelled out here rather than
# imported from `evidence`: that module imports CrewAI, which loads `.env` and
# starts telemetry as it is imported, and this entry point imports neither.
_WEIGHT_PROFILE_NAMES = (
    "biomedical",
    "clean_tech",
    "industrial",
    "material_science",
    "software_ai",
)

# The variables each model provider reads its key from, in the order in which a
# provider is chosen when LLM_PROVIDER is not set. A copy of `llm_config`'s
# table, for the same reason as the names above.
_MODEL_KEY_NAMES = {
    "deepseek": ("DEEPSEEK_API_KEY", "OPENAI_API_KEY"),
    "qwen": ("DASHSCOPE_API_KEY", "OPENAI_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}
_SEARCH_KEY_NAMES = ("TAVILY_API_KEY", "SERPER_API_KEY")
# The same file api/main.py loads.
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


_LANGUAGE_NAMES = ("English", "Chinese", *HEADING_TRANSLATIONS.keys())


def _language_name(value: str) -> str:
    """Reject a language name the report headings and PDF font table cannot use."""
    if not value or value in _LANGUAGE_NAMES:
        return value
    raise argparse.ArgumentTypeError(
        f"unknown language {value!r}; expected one of: "
        + ", ".join(_LANGUAGE_NAMES))


def _weight_profile_name(value: str) -> str:
    """Reject a rubric name the worker cannot use.

    The worker does not fail on an unknown name: it drops it with a warning and
    detects the profile from the topic instead, so a typo here would quietly
    score the run against a rubric the caller never asked for.
    """
    if not value or value in _WEIGHT_PROFILE_NAMES:
        return value
    raise argparse.ArgumentTypeError(
        f"unknown weight profile {value!r}; expected one of: "
        + ", ".join(_WEIGHT_PROFILE_NAMES))


def build_command(run_id: str, args: argparse.Namespace) -> list[str]:
    """The worker invocation for `args`. Separated so it can be tested without
    starting a run that costs money."""
    cmd = [sys.executable, "-m", "academic_agent.pipeline_worker"]
    if args.language:
        cmd += ["--language", args.language]
    if args.weight_profile:
        cmd += ["--weight-profile", args.weight_profile]
    if args.paper_json:
        cmd += ["--paper-json", args.paper_json]
    # Keep option-shaped topics on the positional side of argparse's boundary.
    cmd += ["--", run_id, args.topic.strip()]
    return cmd


def _paper_json_path_error(raw: str) -> str | None:
    """Return a CLI error message when `--paper-json` does not name an existing file."""
    if not raw.strip():
        return "--paper-json must name an existing file, got an empty path."
    path = Path(raw)
    if not path.exists():
        return f"--paper-json file does not exist: {path}"
    if path.is_dir():
        return f"--paper-json must name a file, got a directory: {path}"
    if not path.is_file():
        return f"--paper-json path is not a regular file: {path}"
    return None


def _missing_keys_error() -> str | None:
    """Return a CLI error message naming every kind of API key that is not set.

    Only names are ever printed, never a value. Whether a key is right is not
    checked: only a request could tell.
    """
    def any_set(names: tuple[str, ...]) -> bool:
        return any(os.getenv(name, "").strip() for name in names)

    missing = []
    provider = os.getenv("LLM_PROVIDER", "").lower().strip()
    if not provider:
        # Each provider's own variable; the fallbacks repeat OpenAI's.
        names = tuple(own for own, *_ in _MODEL_KEY_NAMES.values())
        if not any_set(names):
            missing.append(
                f"- a model key: set one of {', '.join(names[:-1])} or {names[-1]}")
    # The worker refuses an unknown provider itself, and names the known ones.
    elif provider in _MODEL_KEY_NAMES and not any_set(_MODEL_KEY_NAMES[provider]):
        missing.append(f"- a model key for LLM_PROVIDER={provider}: set "
                       + " or ".join(_MODEL_KEY_NAMES[provider]))
    if not any_set(_SEARCH_KEY_NAMES):
        missing.append("- a web search key: set " + " or ".join(_SEARCH_KEY_NAMES))
    if not missing:
        return None
    return "\n".join([
        "A run needs API keys that are not set:",
        *missing,
        "Put them in a file named .env in the project's folder. "
        'See "Run a new analysis" in the README.',
    ])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Academic commercialization assessment")
    parser.add_argument(
        "--topic", default=_DEFAULT_TOPIC,
        help="Research topic to analyse (default: %(default)s)")
    parser.add_argument(
        "--language", default="", type=_language_name,
        help="Force the report language instead of detecting it from the topic "
             "(one of: " + ", ".join(_LANGUAGE_NAMES) + ")")
    parser.add_argument(
        "--weight-profile", default="", type=_weight_profile_name,
        help="Force the scoring weight profile instead of detecting it "
             "(one of: " + ", ".join(_WEIGHT_PROFILE_NAMES) + ")")
    parser.add_argument(
        "--paper-json", default=None,
        help="Path to a JSON file holding an extracted PaperContribution")
    return parser


def run() -> None:
    parser = _parser()
    # Start from no topic so the left-over word check below can tell whether
    # --topic was given (argparse only fills in defaults that are missing).
    args, unknown = parser.parse_known_args(
        namespace=argparse.Namespace(topic=None))
    topic_given = args.topic is not None
    if not topic_given:
        args.topic = parser.get_default("topic")
    # Before `--`, reject option-shaped leftovers except argparse-style negative
    # numbers, `-`, and single-dash strings containing a space.
    option_boundary = unknown.index("--") if "--" in unknown else len(unknown)
    unknown_options = [
        value for value in unknown[:option_boundary]
        if (value.startswith("-")
            and value != "-"
            and not _NEGATIVE_NUMBER.fullmatch(value)
            and (value.startswith("--") or " " not in value))
    ]
    if unknown_options:
        parser.error(f"unrecognized arguments: {' '.join(unknown_options)}")
    # A left-over plain word is usually the rest of an unquoted topic: the
    # shell splits `--topic solid state batteries` and `--topic` takes only
    # "solid". Refuse it rather than run, and bill, an assessment of "solid".
    leftover_words = [
        value for value in unknown[:option_boundary]
        if not value.startswith("-")
    ]
    if leftover_words:
        words = " ".join(leftover_words)
        # Without --topic, args.topic is the default topic: the words alone
        # are what the user meant.
        example = f"{args.topic} {words}" if topic_given else words
        parser.error(
            f"unrecognized arguments: {words}\n"
            "A topic of several words must be in quotes, for example: "
            f'--topic "{example}"')
    # The worker trims the topic and RunSpec refuses it outside 1 to 300
    # characters, after a run folder exists: refuse it here instead.
    topic_length = len(args.topic.strip())
    if not 1 <= topic_length <= _TOPIC_MAX_CHARS:
        parser.error(
            f"--topic must be 1 to {_TOPIC_MAX_CHARS} characters long, not "
            f"counting spaces around it; got {topic_length}.")
    if args.paper_json is not None:
        paper_error = _paper_json_path_error(args.paper_json)
        if paper_error is not None:
            parser.error(paper_error)
    # Keys usually live in .env, which only the worker used to load. Loaded
    # here and not at import, because the worker imports this module. A value
    # already in the environment wins, as it does in the worker.
    load_dotenv(_ENV_FILE)
    keys_error = _missing_keys_error()
    if keys_error is not None:
        parser.error(keys_error)

    run_id = create_run_id()
    run_dir = DEFAULT_OUTPUT_ROOT / run_id
    print(f"Run {run_id} starting. Output directory: {run_dir}", flush=True)

    # stdout and stderr are inherited on purpose: the worker's stage log is the
    # only progress a terminal user gets, and swallowing it would make a
    # three-minute run look like a hang.
    completed = subprocess.run(build_command(run_id, args), check=False)

    if completed.returncode == 0:
        print(f"Run {run_id} completed. Report saved to "
              f"{run_dir / 'commercialization_report.md'}")
    else:
        # The worker already wrote error.log and printed the traceback; adding
        # another wrapper exception on top would bury it.
        print(f"Run {run_id} failed. See {run_dir / 'error.log'}",
              file=sys.stderr)
    sys.exit(completed.returncode)


# The CrewAI scaffold also ships train/replay/test entry points. They were
# removed rather than fixed: each called a _build_collection() helper that never
# existed, so every one raised NameError on invocation — they had never been
# run. `benchmark.py` covers the evaluation need this project actually has.


if __name__ == "__main__":
    run()
