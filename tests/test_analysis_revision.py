"""Saved steps outlive a release that left the analysis alone, and nothing else (#1318)."""

from __future__ import annotations

import ast
import functools
import json
import platform
import shutil
from pathlib import Path

import pytest

from academic_agent import checkpoint_runtime
from academic_agent.checkpoint_runtime import (
    _ANALYSIS_CONFIG,
    _ANALYSIS_MODULES,
    _DEPENDENCY_FILES,
    TASK_NODES,
    analysis_revision,
    pipeline_revision,
)
from academic_agent.run_spec import RESUME_SNAPSHOT_DIRECTORY
from api import runs
from tests.test_checkpoint_worker import _FakeCrew, _run_worker, _source_collection

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "academic_agent"
ALL_NODES = ["retrieval", *TASK_NODES]
OLD_COMMIT, NEW_COMMIT = "a" * 40, "b" * 40
_IMPORTERS = {"importlib", "runpy"}


def _module_file(name: str) -> Path | None:
    """The repository file of a dotted module name, or None for a dependency's."""
    relative = Path(*name.split("."))
    for base in (ROOT / "src", ROOT):
        for candidate in (base / relative / "__init__.py", base / relative.with_suffix(".py")):
            if candidate.is_file():
                return candidate
    return None


def _imported(path: Path, name: str) -> set[str]:
    """Every name a module's imports could load, also those inside functions."""
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parents = package.split(".")
                base = ".".join([*parents[:len(parents) - node.level + 1], *filter(None, [node.module])])
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


@functools.cache
def _worker_files() -> frozenset[Path]:
    """The repository files the worker can load, from its import statements."""
    files: dict[str, Path] = {}
    waiting = {"academic_agent.pipeline_worker"}
    while waiting:
        name = waiting.pop()
        path = _module_file(name)
        if name in files or path is None:
            continue
        files[name] = path
        # Importing a.b.c also runs a and a.b.
        waiting.update({name.rpartition(".")[0]} - {""}, _imported(path, name))
    return frozenset(files.values())


def _uncovered(modules: tuple[str, ...]) -> list[str]:
    covered = {PACKAGE / name for name in modules}
    return sorted(path.relative_to(ROOT).as_posix() for path in _worker_files() - covered)


def test_the_hash_covers_every_module_the_worker_can_import():
    assert _uncovered(_ANALYSIS_MODULES) == []


def test_a_module_taken_out_of_the_hash_is_reported():
    """The control for the test above: it must see each one, not just some."""
    for name in _ANALYSIS_MODULES:
        left = tuple(module for module in _ANALYSIS_MODULES if module != name)
        assert _uncovered(left) == [f"src/academic_agent/{name}"]


def _computed_imports(source: str) -> list[int]:
    """Lines that could import by a computed name, which the walk can't follow.

    The import itself is refused, not the call: a call can go by any name.
    """
    lines = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            refused = any(alias.name.split(".")[0] in _IMPORTERS for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            refused = (not node.level and node.module.split(".")[0] in _IMPORTERS
                       and (node.module, names) != ("importlib.util", {"find_spec"}))
        else:
            refused = "__import__" in (getattr(node, "id", None), getattr(node, "attr", None))
        if refused:
            lines.append(node.lineno)
    return lines


def test_no_covered_module_imports_by_a_computed_name():
    found = {path.name: _computed_imports(path.read_text(encoding="utf-8")) for path in _worker_files()}
    assert {name: lines for name, lines in found.items() if lines} == {}


@pytest.mark.parametrize("source", [
    "import importlib",
    "import importlib.util",
    "import importlib as loader",
    "from importlib import import_module as load\nload(name)",
    "from importlib import util",
    "from importlib.util import find_spec, module_from_spec",
    "import runpy\nrunpy.run_module(name)",
    "from runpy import run_path as run",
    "def later():\n    import runpy",
    "__import__(name)",
    "load = __import__",
    "import builtins\nbuiltins.__import__(name)",
])
def test_each_way_to_import_by_a_computed_name_is_refused(source):
    assert _computed_imports(source)


def test_looking_for_a_package_without_loading_it_is_allowed():
    assert _computed_imports("from importlib.util import find_spec\nfind_spec(name)") == []


def _data_files(package: Path) -> set[str]:
    return {path.relative_to(package).as_posix() for path in package.rglob("*")
            if path.is_file() and path.suffix != ".py" and "__pycache__" not in path.parts}


def test_every_file_of_the_package_that_is_not_python_is_covered():
    assert _data_files(PACKAGE) == set(_ANALYSIS_CONFIG)


@pytest.mark.parametrize("name", ["rules.json", "config/more.yaml", "observability/prompt.txt"])
def test_a_new_data_file_is_reported_wherever_it_is(tmp_path, name):
    package = tmp_path / "academic_agent"
    for existing in (*_ANALYSIS_CONFIG, "language.py", "__pycache__/language.cpython-313.pyc", name):
        (package / existing).parent.mkdir(parents=True, exist_ok=True)
        (package / existing).touch()
    assert _data_files(package) == {*_ANALYSIS_CONFIG, name}


def test_the_value_is_stable_and_is_not_the_commit(monkeypatch):
    """A listed file that no longer exists would make every call differ."""
    before = analysis_revision()
    assert before == analysis_revision()
    assert before.startswith("analysis:") and "unreadable" not in before
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", NEW_COMMIT)
    assert analysis_revision() == before
    assert pipeline_revision() == f"git:{NEW_COMMIT}"


def test_line_endings_do_not_change_the_value(monkeypatch):
    before = analysis_revision()
    read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: read(path).replace(b"\n", b"\r\n"))
    assert analysis_revision() == before


def test_every_hashed_file_changes_the_value(monkeypatch):
    before = analysis_revision()
    read = Path.read_bytes
    seen = {before}
    for name in (*_ANALYSIS_MODULES, *_ANALYSIS_CONFIG, *_DEPENDENCY_FILES):
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes",
                          lambda path, end=f"/{name}": read(path) + (b"#" if path.as_posix().endswith(end) else b""))
            seen.add(analysis_revision())
    assert len(seen) == 1 + len(_ANALYSIS_MODULES) + len(_ANALYSIS_CONFIG) + len(_DEPENDENCY_FILES)


@pytest.fixture
def resume(tmp_path, monkeypatch):
    """Run a parent on one commit, resume it on another, and return what was reused.

    `between` is called after the parent has finished: what changed with the
    release. The preview is asked about the same snapshot the worker reads.
    """
    for name in checkpoint_runtime._REVISION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    def run(between=lambda: None):
        parent, child = "20261225T010101Z-parent", "20261225T020202Z-child"
        monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", OLD_COMMIT)
        parent_directory = _run_worker(tmp_path, parent, _source_collection(), _FakeCrew())
        snapshot = tmp_path / child / RESUME_SNAPSHOT_DIRECTORY
        shutil.copytree(parent_directory / "checkpoints", snapshot / "checkpoints")

        monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", NEW_COMMIT)
        between()
        crew = _FakeCrew()
        preview = runs._checkpoint_reuse(snapshot)
        # A collection of its own, as a new search would return.
        child_directory = _run_worker(tmp_path, child, _source_collection(), crew, resume_from=parent)
        status = json.loads((child_directory / "status.json").read_text(encoding="utf-8"))
        assert status["pipeline_revision"] == f"git:{NEW_COMMIT}", "the run record keeps the commit"
        assert crew.executed == [node for node in TASK_NODES if node not in status["recovery"]["reused_nodes"]]
        return preview, status["recovery"]

    return run


def _appended(monkeypatch, end: str):
    read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: read(path) + (b"\n" if path.as_posix().endswith(end) else b""))


def test_two_commits_with_the_same_analysis_share_their_saved_steps(resume):
    preview, recovery = resume()
    assert recovery["state"] == "reused"
    assert recovery["reused_nodes"] == preview.reused_nodes == ALL_NODES
    assert preview.reason is None


@pytest.mark.parametrize("end", [
    "/academic_agent/source_clients.py",
    "/academic_agent/language.py",
    "/academic_agent/config/tasks.yaml",
    "/academic_agent/config/agents.yaml",
    "/uv.lock",
    "/pyproject.toml",
])
def test_one_changed_byte_retires_every_saved_step(resume, monkeypatch, end):
    preview, recovery = resume(lambda: _appended(monkeypatch, end))
    assert recovery["state"] == "cold_start"
    assert recovery["reused_nodes"] == preview.reused_nodes == []
    assert recovery["inspections"]["retrieval"]["reasons"] == ["identity.pipeline_revision"]
    assert preview.reason == "pipeline_revision"


def test_another_python_version_retires_every_saved_step(resume, monkeypatch):
    preview, recovery = resume(lambda: monkeypatch.setattr(platform, "python_version", lambda: "3.99.0"))
    assert recovery["reused_nodes"] == preview.reused_nodes == []
    assert preview.reason == "pipeline_revision"


def test_a_file_that_cannot_be_read_matches_nothing(resume, monkeypatch):
    """Unreadable for both runs: equal markers would call the two the same."""
    read = Path.read_bytes

    def refuse(path):
        if path.name == "uv.lock":
            raise PermissionError(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    assert analysis_revision() != analysis_revision()
    preview, recovery = resume()
    assert recovery["reused_nodes"] == preview.reused_nodes == []
    assert preview.reason == "pipeline_revision"


def test_a_checkpoint_from_before_this_rule_is_not_reused(resume, monkeypatch):
    """Those hold the commit, and the commit alone no longer says anything here."""
    with monkeypatch.context() as patch:
        patch.setattr(checkpoint_runtime, "analysis_revision", lambda: f"git:{NEW_COMMIT}")
        preview, recovery = resume(patch.undo)
    assert recovery["reused_nodes"] == preview.reused_nodes == []
    assert preview.reason == "pipeline_revision"
