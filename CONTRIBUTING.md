# Contributing

Read [AGENTS.md](AGENTS.md) first. It is a decision index: several seemingly
obvious changes have already been rejected on measured evidence. Use
[the documentation map](docs/README.md) for current guides and historical results.

For a first contribution, the map below is enough; read AGENTS.md before
changing pipeline, scoring or experiment code.

## Where newcomers can work

Look for issues labelled
[`good first issue`](https://github.com/shuxiachai/academic-commercialization-agent/labels/good%20first%20issue)
or [`help wanted`](https://github.com/shuxiachai/academic-commercialization-agent/labels/help%20wanted).
Comment on one and wait for the confirmation before you start, so two people
don't take the same issue. You can hold up to five at a time, counting the
ones whose pull request is still open, and at most two of them labelled
`good first issue`. Those are kept for people new to the project: once seven
of your pull requests have been merged here, take `help wanted` issues
instead. On an issue the maintainer opened with one of these labels, a
workflow answers a claim such as "I'd like to take this one" within a
minute or so: "it's yours" when the issue is free and these limits allow
it, or a short reply saying why not. Any other comment waits for the
maintainer, and only the maintainer or that workflow can confirm a claim.
If three days pass after your claim without an open pull request, or after
a review that asks for changes without a reply or a push, the issue goes
back to the pool; a maintainer may also finish an open pull request on its
branch, keeping you as its author. A pull request closed without being
merged no longer holds the issue, so the three days start again when it
closes. Another workflow checks these deadlines on a schedule, which GitHub
may run hours late: a review that asks for changes adds the label
`awaiting-contributor`, and your own comment, push or review answers it.
You need no API keys: the test suite and the browser smokes make no paid
requests.

| | Where |
|---|---|
| **Good for a first PR** | The main web client (`web/index.html`, `web/samples.html`, `web/static/`; new UI strings go in `web/static/js/i18n.js`, in English and Chinese); `ui/` readers and PDF export; current guides (`README*`, `CONTRIBUTING.md`, `docs/operating-guide.md`, `docs/README.md`); new tests in `tests/` and `e2e/`; new tools under `scripts/` |
| **Open an issue first** | Production pipeline and retrieval (`src/academic_agent/crew.py`, `source_pipeline.py`, `config/`); API access, BYOK and billing boundaries in `api/`; anything that changes scores, prompts or providers |
| **Do not change** | `src/academic_agent/evidence.py` (frozen experiments hash its bytes, and their tests fail on any edit; to change its behaviour, wrap it as `reviewer_plan_bounds.py` does); `AGENTS.md`, the maintainer's instructions to assistants; the experimental pages `web/saved-source-*/` and `web/source-locator/`; the experiment scripts under `experiments/` and the experimental modules in `src/academic_agent/` (their paths and bytes are bound the same way); dated documents `docs/prereg-*`, `docs/results-*`, `docs/errata-*`, `docs/protocol-*`; fixtures in `tests/fixtures/`, `evals/` and `benchmark_fixtures/`. Touch `pyproject.toml` and `uv.lock` only as far as your change needs |

If a change you need falls in the last row, open an issue and explain why;
the frozen material belongs to closed studies whose results depend on it.

### Proposing a change of your own

You can also propose something yourself: a bug you ran into, a gap in a
guide, a small improvement to a page. Open an issue first, and wait until
the maintainer accepts it before you write code, so that neither of you
spends time on a change that won't be merged.

A proposal is likely to be accepted when it

- says what you saw and where: the page, command or file, and how to
  reproduce or check it;
- is small enough for one focused pull request;
- stays out of the "Do not change" row above.

An accepted proposal is assigned to you rather than labelled
`good first issue`, a label kept for issues anyone can take, and it counts
towards the five you can hold at once. A change in the "Open an issue
first" row needs the evidence that row asks for, so it may take longer to
decide.

Proposals to connect a commercial service, such as a model, search or data
provider, are outside this process; the maintainer decides those
separately.

### Writing an issue for others to take

You don't need to write code to help. A clear issue about something wrong
or missing (a page that breaks at one width or in one language, a guide
that says something the code doesn't do, a test that lets a mistake
through) is a contribution in its own right, and it is where the
`good first issue` and `help wanted` issues come from.

Say in the issue whether you mean to fix it yourself. If you do, it is a
proposal, as above. If you don't, the maintainer may label it
`good first issue` or `help wanted` so that someone else can take it; only
the maintainer adds those labels. A claim on an issue you opened is
confirmed by the maintainer rather than by the workflow, so it can take
longer.

An issue someone else can pick up without having to ask you questions
usually has:

- **what you saw and where**: the page, with its width and interface
  language; the command; or the file and line. A permalink (on GitHub,
  "Copy permalink" in a line's menu) keeps pointing at the same code after
  `main` moves;
- **how to check it**: the steps, or a test that fails today. The
  [local UI demo](#local-ui-demo) shows the web client with finished runs
  and needs no API keys;
- **what done looks like**: the behaviour after the change, and the test or
  smoke that would show it;
- **a size one focused pull request can cover**: split a larger change into
  several issues.

Search the open and closed issues first; if one already covers it, add what
you found there. Report a security problem privately, as
[SECURITY.md](SECURITY.md) describes, not in an issue. A question about how
something works fits
[Discussions](https://github.com/shuxiachai/academic-commercialization-agent/discussions)
better.

## Setup

Manual setup requires installing Node.js separately and making `node` available
on `PATH`; the default tests use Node.js for browser-contract tests. Check the
Node.js installation before syncing the Python environment:

```bash
git clone https://github.com/shuxiachai/academic-commercialization-agent.git
cd academic-commercialization-agent
node --version
uv sync
```

Python 3.11.5 or later is required, because the fixed release of a locked
dependency (soupsieve 4) needs it; `uv sync` fetches a suitable interpreter if
yours is older. Python 3.11/3.12 are the CI-tested versions. Dependencies need network to
install; the default tests need neither provider keys nor paid requests.
Configure `.env` only when intentionally running real analysis. You can also
open the repository in GitHub Codespaces or VS Code Dev Containers
(`.devcontainer/devcontainer.json`). By contrast, the Dev Container already
includes Node.js and provisions Python 3.12, `uv`, and `fonts-wqy-zenhei`; it
runs `uv sync` automatically, so no separate Node.js installation is needed
inside it.

## Checks before and after a change

```bash
uv run pytest -q
uv run --with ruff ruff check .
uv run --with pylint pylint src/ ui/ api/ --disable=all --enable=bad-except-order,unreachable,used-before-assignment,undefined-variable --score=n
```

The Ruff invocation is intentional: CI resolves the latest release, while the
local pin can disagree. The narrow Pylint set catches specific correctness
failures; do not replace it with a general style cleanup.

To run both lint commands before every commit, turn on the optional hooks
once with `uvx pre-commit install`. `.pre-commit-config.yaml` runs them exactly
as the `lint` job writes them, over the whole tree rather than the staged
files, and `tests/test_ci_workflow.py` fails if the two drift apart. Nothing
else needs pre-commit: the test suite and CI run without it.

Locally you can add `-n auto` (pytest-xdist, in the dev group) to spread the
suite over your cores: it then takes minutes rather than about ten. Run it
inside the project environment (`uv run`), not with `uv run --with`: some
tests start a fresh interpreter that may only read the project's own
installed packages. CI still runs serially: on a saturated four-core runner
a few timing-sensitive concurrency tests fail intermittently in parallel, so
confirm a parallel-only failure with a serial rerun before chasing it.

What CI does instead is split each cell's tests by file over five runners,
each part serial on a runner of its own (`ACA_TEST_SHARD=2/5`, read by
`tests/conftest.py`; unset, as it is locally, the whole suite runs). A
file's tests stay together, and `tests/test_ci_sharding.py` holds that the
parts are a partition. The parts are balanced by how long each file took on
CI, from `tests/ci_test_durations.json`, which has one table per runner OS;
a file it does not list yet is estimated from its number of tests. The
table only moves files between parts, so a stale one makes the parts
uneven, never incomplete. When the parts of a cell finish far apart,
rewrite it from a few green runs of main:

```bash
uv run python scripts/ci_test_durations.py <run id> [<run id> ...]
```

To reproduce one part of a failing cell locally, set the variable to the
part named in the job's title, and on a machine of another OS also name the
cell's table (`ACA_TEST_SHARD_TIMES=linux` or `windows`): the two tables
split the same files differently. The coverage floor is applied to the five
parts' data combined, in the `coverage floor` job, not inside any one part.
The four check names the branch ruleset requires are kept by a job that is
green only when every part of every cell passed.

The seventeen browser journeys run in two parts on two runners, each part's
journeys in turn. The `browser smoke (Chromium, zero-provider)` check the
ruleset requires is a job that is green only when both parts passed, and
`tests/test_ci_workflow.py` holds that every journey runs exactly once.

The guides link to sites this repository does not control (provider docs, the
live app, commit permalinks). `tests/test_public_docs.py` resolves only
repository-relative paths and deliberately makes no network request, so check
the external ones before sending a documentation change:

```bash
uv run python scripts/check_external_links.py
```

It reads the same guides that test lists, requests every `http(s)` link with a
timeout and a short pause per host, prints what is broken, and exits non-zero
if anything is. A 403 or 429 is a warning, not a failure: those hosts block
bots, and a bot-blocked page is not a dead page.

Pass `--only PATH` (repeatable) to check only specific guides instead of all
nine, for example `uv run python scripts/check_external_links.py --only README.md`.

Tests of closed experiments, audits and probes are marked `experiment`
([list](tests/experiment_tests.txt)); they take about 80% of suite time for
code the app and pipeline never import. `uv run pytest -m "not experiment"`
runs the rest in a couple of minutes. On a pull request, the Ubuntu/Python
3.12 cell runs everything and the other cells skip `experiment`; the weekly
[full-suite workflow](.github/workflows/full-suite.yml) runs everything on
every cell. Add a new test of experiment code to the list;
`tests/test_experiment_suite.py` rejects a listed file that tests code the
app or pipeline uses. An unlisted test simply runs everywhere.

- Run the complete suite before editing and after the fix.
- Do not weaken assertions or add skips to make a failure disappear.
- Read the actual `UserWarning` before acting. A network-leak warning means
  test isolation is broken; an intentional domain warning needs an explicit
  assertion, not a global ignore.
- Use Node locally to execute JavaScript-backed contract tests. CI requires
  it instead of accepting a silently reduced browser-contract denominator.
- Assert at the API/status/progress/browser seam, not just internal fields.
- Re-inject the original defect and confirm the new regression test fails,
  then restore the fix.
- Update nearby explanations when behaviour changes. Bilingual benchmark
  tables and claims are checked independently in `tests/test_public_docs.py`.

If pytest fails to create its temporary directory because of local permissions,
choose a new writable temporary root; pytest may clear an explicitly supplied
`--basetemp`, so never point it at an existing data directory. For example:

```powershell
$testTemp = Join-Path (Get-Location).Path ("outputs/pytest-" + [guid]::NewGuid().ToString("N"))
uv run pytest -q --basetemp $testTemp
```

CI runs Linux/Windows × Python 3.11/3.12, lint, an 85% coverage floor,
zero-provider Chromium and Docker runtime checks. Historical test totals are
not a substitute for passing the current suite.

The Ubuntu Python 3.12 matrix cell measures coverage during its full test run;
the other three cells run the full suite without coverage. The existing
coverage status check aggregates matrix success, including that measurement,
rather than executing the suite a fifth time. It fails for failed, cancelled
or skipped matrix results. Verbose reporting remains enabled in every cell.

Every matrix cell also publishes its 40 slowest test phases with
`--durations=40`. Use `uv run pytest -q --durations=40` for a local profile before
optimizing fixtures. These timings locate expensive setup/calls/teardown, not
the cause of that cost, and cannot by themselves justify removing process or
default-off isolation checks. Preserve the collected suite and coverage scope
when comparing measurement overhead; concurrent workloads are a confounder.

Maintain failure coverage, not a target test count. Combine identical setup
when result and audit assertions protect the same scenario; assert nonempty
data at its delivery boundary and request parameters at the real call seam.
Replace brittle display-name/prose checks with the actual executable contract,
including a negative control that the replacement rejects. Reusable helpers
must still exercise each distinct adapter. Do not delete or relocate frozen
experiment tests, some of which are included in source identity hashes, merely
to shrink the default suite. Warning policy, full-suite collection and the
cross-platform/browser/container boundaries remain unchanged.

Keep source worktrees outside `outputs`: offline audit guards deliberately treat
that path as private runtime data, so a checkout there can fail while reading
its own source. Managed worktrees or the existing excluded `.claude/worktrees`
boundary avoid that layout conflict. A nested offline checkout should have an
empty ignored `.env` boundary to prevent discovery of its parent's real config,
and its own virtual environment so editable imports refer to the tested source.
See the [testing status and boundary map](docs/testing-status.md) for qualified
measurements and the current coverage targets.

Negative controls need an assertion path that raises directly. A `subTest`
records an assertion failure instead of propagating it into an outer
`assertRaises`; keep per-field subtests for positive delivery checks and use
the same underlying assertions directly for deliberate mutants. Mocking
`api.runs.subprocess.Popen` also patches the shared standard-library module.
Keep real, fixed Node harness launches separate from worker-launch mocks,
with explicit timeout termination and bounded stream cleanup.

### Cached report PDFs

A change to what a saved report shows in the PDF counts as a display change,
including shared rules in
[`report_display.py`](src/academic_agent/report_display.py) and summary or page
text in [`report_summary.py`](src/academic_agent/report_summary.py) when cached
pages should change. Raise [`DISPLAY_MARK`](ui/pdf_export.py) for such changes.
A PDF carrying an older mark is regenerated on its next download and then
served from the updated cache; see
[Artifacts and recovery](docs/operating-guide.md#artifacts-and-recovery) for the
explanation.
When raising it, update the version in
[Artifacts and recovery](docs/operating-guide.md#artifacts-and-recovery) and the
version-history comment above `DISPLAY_MARK`.

The separate `test_existing_pdf_is_served_without_re_rendering` in
[`tests/test_api_endpoints.py`](tests/test_api_endpoints.py) verifies cache reuse.
This focused check verifies that an older export is regenerated and the next
download returns identical bytes:

```bash
uv run pytest -q tests/test_pdf_for_readers.py::test_a_cached_export_from_before_the_summary_is_drawn_again
```

### Optional real-browser smoke

```bash
uv sync --group e2e
uv run --group e2e playwright install chromium
uv run --group e2e python -m e2e.browser_smoke
uv run --group e2e python -m e2e.composer_smoke
uv run --group e2e python -m e2e.keyboard_smoke
uv run --group e2e python -m e2e.language_smoke
uv run --group e2e python -m e2e.saved_source_smoke
uv run --group e2e python -m e2e.saved_source_receipt_smoke
uv run --group e2e python -m e2e.saved_source_receipt_qwen_canary
uv run --group e2e python -m e2e.saved_source_usage_smoke
uv run --group e2e python -m e2e.source_locator_production_smoke
uv run --group e2e python -m e2e.source_locator_production_smoke --proxy
uv run --group e2e python -m e2e.compare_smoke
uv run --group e2e python -m e2e.account_smoke
uv run --group e2e python -m e2e.account_settings_smoke
uv run --group e2e python -m e2e.account_start_smoke
uv run --group e2e python -m e2e.history_smoke
uv run --group e2e python -m e2e.cancel_smoke   # keyboard cancellation, refusals and read-only runs
uv run --group e2e python -m e2e.paper_smoke
uv run --group e2e python -m e2e.admin_smoke
uv run --group e2e python -m e2e.docs_smoke
```

This uses real Chromium and the real loopback application with fixture runs.
It blocks external and mutating requests: it cannot launch paid work and does
not establish Railway availability or model quality.

The separate composer journey serves the actual static client from a loopback
server that has no paid API routes. Browser-intercepted POST responses exercise
upload/submission races, accepted-run navigation and translated admission errors;
unexpected requests fail the audit. It does not relax the original journey's
read-only guard or contact any model/search provider.

The keyboard journey uses the same kind of server and presses only Tab,
Shift+Tab, Enter, Space and Escape, and Right and Left along a run's tabs, in
the light and the dark scheme. At desktop width it opens BYOK from the access
gate, types the keys and submits a run; at phone width it opens and closes the
menu; and a rail collapsed at desktop width is narrowed to 480 px, where the
page and the full menu must show, then widened back to the collapsed rail. It
also reads what a run leaves: a finished run's tabs, its Report tab and a
citation card; a comparison opened from More and Compare; and a sample report
in the reader, with every citation in it. It deletes runs from the list, in
full and filtered by the search box, and focus must land on the next row's
Delete button, the row above's, or New analysis when none is left. On the
landing page it presses the theme button, changes the language beside it, and
looks for the chosen theme after a reload, on `/samples` and in the workbench
after signing in. Focus must
stay inside the gate and the open menu, never land on a control that is off
screen or covered, and every focused control must show a ring that changes at
3:1 contrast. When you
add a control to these screens, run it: a ring that is too faint, or a control
the closed menu still lets Tab reach, fails it with the control's name.
`tests/test_keyboard_smoke.py` rejects a click, `fill()` or scripted focus in it.

The language journey opens the landing, the workbench, the sample reader and
the privacy page from a fresh browser in each of zh-CN, zh-TW, en-US and
fr-FR, and checks that each opens in the language i18n.js chooses for it, that
a stored choice wins over the browser, that switching the landing's language
redraws its scorecard and retention line without a reload, and that the
Chinese title ends its lines only between phrases at widths from 320 to
1440 px. The words it expects are read from the page's own modules. Chromium
under Playwright takes the system's language unless a context names one, so
every smoke that opens the main pages passes `locale=SMOKE_LOCALE`
(`e2e/browser_language.py`); `tests/test_interface_language.py` fails a
context that does not.

The compare journey writes three finished runs into the same isolated app as
the read-only journey and opens More, then Compare, on one of them. The picker
must offer the other two, and Cancel and Escape must give focus back to
Compare. It then checks `/compare/<a>/<b>`, B minus A, Swap, Back to run A,
the browser's Back and Forward, the same address opened as a shared link, and
no sideways scrolling at 390 px in English and Chinese. Run it when changing
the picker, the `/compare/` route or the comparison's layout.

The account journey serves the real static client and answers its account
requests inside Chromium, so it creates no account and sends no mail. In
English and Chinese it covers Enter-to-sign-in, sign-up modes and refusals,
forgotten-password confirmation, a reset-link page and the access-code
alternative; it also checks the sign-in card at 390 px. Run it when changing
the account forms, their error mapping or `/api/auth/*` requests.

The account-settings journey serves the real static client and answers its
signed-in account requests inside Chromium, so it saves no real key, changes
no account and calls no provider. In English and Chinese it covers saved and
tab-only keys, run notices, password changes and account deletion; it also
checks the complete journey at 390 px. Run it when changing those forms or
their `/api/auth/*` requests.

The account-start journey serves the real static client and answers its
signed-in account requests inside Chromium, so it starts no real run, sends no
mail and calls no provider. In English and Chinese it covers the verified and
key gates on Start, a remaining trial, verification links and resend replies.
It also checks that attaching a paper before verification sends no upload.
Run it when changing those gates or `/api/auth/verify*` requests.

The history journey serves the real static client and answers `/api/runs` from
a synthetic 460-run history inside Chromium. In English and Chinese (including
390 px mobile menu width), it covers `Show more` paging and focus transfer,
client-side search across all pages without leaking query terms on the wire,
clearing search, and `Try again` recovery after an offset read failure. Run it
when changing sidebar paging, search or retry handling.

The paper journey serves the real static client and answers `/api/papers` (with
`AUXILIARY_FIXTURE`) and `/api/runs` inside Chromium. In English and Chinese (at
390 px width), it covers keyboard file picking, held extraction locks and drop
refusals while reading, topic suggestion vs keeping a typed topic, non-PDF drop
refusal, `413` replacement preservation vs clear-on-fresh-upload, `429`
`rate_limited` handling, `Remove paper`, and `paper_id` on `POST /api/runs`.
Run it when changing composer attachments or `/api/papers` error handling.

The admin journey serves the real static console and answers every operator
request inside Chromium, so it changes no account and runs no provider probe.
In English and Chinese it covers the service, funnel, account, backup and link
tables; password-reset and disable/enable dialogs; and the non-admin and
signed-out refusals. Run it when changing the console or `/api/admin/*` requests.

The saved-source and production source-locator journeys cover different browser flows. Run the relevant commands for the changes below:

- `saved_source_smoke` takes Chromium through the isolated saved-source app and its bounded fixture loader. Run it when changing admission or the page's static assets.
- `saved_source_receipt_smoke` exercises the real isolated admission and journal, then drops the POST acknowledgement and recovers the receipt with synthetic callbacks. Run it when changing receipt recovery or polling.
- `saved_source_receipt_qwen_canary` runs the intercepted receipt rehearsal in Chromium. The CLI stays offline. Run it when changing the Qwen receipt workflow or its interception.
- `saved_source_usage_smoke` checks accounting delivery after the real operation has run and its acknowledgement is lost. Run it when changing usage reporting or how retries recover from failed reads.
- `source_locator_production_smoke` checks the main application's receipt recovery from a second page after the real route runs. It allows only the scripts and stylesheets listed in `assets` in `e2e/source_locator_production_smoke.py`. When a main page starts loading a new file under `web/static/js/` or `web/static/css/`, add the file to that list and run this smoke. Requests outside the list fail with “Unexpected SPA GET”.
- `source_locator_production_smoke --proxy` runs the additional proxy variant. Run it when changing proxy routing or the request and recovery flow through that path.

### Local UI demo

```bash
uv run python -m scripts.demos.ui_demo
```

Serves the real web client on loopback with three completed fixture runs and
prints the URL and the access code; Ctrl+C stops it and removes its temporary
directory. Static files are read from disk, so an edit under `web/` shows on
reload. It needs no `.env` and no keys: it refuses to start while a provider
key is set in the environment, blanks the keys before importing the app so
`.env` cannot load them, and answers only GET, HEAD and OPTIONS, so starting a
run, uploading a paper or signing up gets a 405 instead of reaching a
provider. It writes nothing under `outputs/`; `tests/test_ui_demo.py` checks
these in a child process.

## What to contribute

- Focused bug fixes with an observed failure, a boundary assertion and a
  re-injection check.
- UI/accessibility and translation improvements in `web/` and shared
  `ui/i18n.py`, preserving CSP and explicit unavailable states.
- Retrieval changes measured first on stored data. New source adapters need
  bounded transport, accounting, validation and independent source-value
  evidence before production connection.
- Documentation corrections that distinguish current behaviour from dated
  experiments, without rewriting failed studies.

Do **not** casually add scoring profiles, change the confidence floor, upgrade
CrewAI on main or wire experimental Tool Calling into the worker. The reasons
and required evidence are in [Do not redo these](AGENTS.md#do-not-redo-these).

## Pull requests and privacy

Keep each PR focused and describe the problem, alternatives, evidence,
limitations and validation. Keep it to one commit: when you change it after
a review, amend that commit (`git commit --amend`) and push with
`git push --force-with-lease` instead of adding another. If the branch
falls behind `main`, leave it; the maintainer brings it up to date before
merging. A pull request that arrives with several commits is squashed when
it is merged. Commit messages are deliberately substantive and in English;
end the message with `Fixes #<issue number>` when the pull request resolves
an issue, so the issue closes when it is merged, and do not add
Co-Authored-By or tool-signature lines. Preserve unrelated
worktree changes and raw reviewer files.

The project is licensed under the [MIT License](LICENSE). By submitting a
pull request you agree that your contribution is licensed under the same
terms, and that you have the right to submit it under them.

This public repository must not receive credentials, private review packets,
first-person resume notes or private run capability URLs. Resume notes are a
separate private repository. A paid test, production restart, publication of
private material or PR merge needs its own applicable authorization; a
documentation change is not that authorization.

## Code map

| Area | Entry |
|---|---|
| API and ownership/admission | `api/main.py`, `api/runs.py`, `api/papers.py`, `api/models.py` |
| Build-free web client | `web/` |
| Shared presentation/readers | `ui/i18n.py`, `ui/run_reader.py`, `ui/pdf_export.py` |
| Pipeline and source validation | `src/academic_agent/crew.py`, `source_pipeline.py`, `evidence.py` |
| Worker, recovery and terminal truth | `src/academic_agent/pipeline_worker.py`, `checkpoint_runtime.py`, `run_terminal.py` |
| Configured roles and tasks | `src/academic_agent/config/` |
| Zero-provider browser journey | `e2e/browser_smoke.py` |
| Local UI demo (no keys) | `scripts/demos/ui_demo.py`, sharing `e2e/isolated_app.py` with the smoke |

The detailed boundary map is in [AGENTS.md](AGENTS.md#layout-and-boundary-specific-reading).

New experiment runners, probes and audits belong under `scripts/` (offline
audits in `scripts/audits/`), not at the repository root. Existing root
runners stay where they are because their protocols bind paths and hashes;
see the [repository map](docs/README.md#repository-map).
