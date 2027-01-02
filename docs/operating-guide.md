# Operating guide

[Project overview](../README.md) · [中文概览](../README.zh-CN.md) · [Evidence status](evidence-status.md)

This guide describes the shipped interfaces, not permission to run a paid
experiment. Frozen experiments have separate identities and authorization gates.

- [Local setup and provider selection](#local-setup-and-provider-selection)
- [Web, CLI and HTTP API](#web-cli-and-http-api)
  - [Optional saved-source locator](#optional-saved-source-locator)
  - [What a search engine is told](#what-a-search-engine-is-told)
- [Artifacts and recovery](#artifacts-and-recovery)
- [Deploying publicly](#deploying-publicly)
  - [Privacy and terms page](#privacy-and-terms-page)
  - [Accounts](#accounts)
  - [Email verification](#email-verification)
  - [Password reset by email](#password-reset-by-email)
  - [Email when a run ends](#email-when-a-run-ends)
  - [Run history in the page](#run-history-in-the-page)
  - [Run links, BYOK and retention](#run-links-byok-and-retention)
  - [Backing up accounts](#backing-up-accounts)
  - [Alerts](#alerts)
  - [Docker and Railway](#docker-and-railway)
  - [Optional tracing](#optional-tracing)
  - [CrewAI's own usage reporting](#crewais-own-usage-reporting)
- [Paid-request receipts](#paid-request-receipts)
- [Benchmark](#benchmark)
- [Scoring](#scoring)
- [Development checks](#development-checks)

## Local setup and provider selection

Uploaded PDF `candidate_doi` / `candidate_url` fields are unverified locators,
not the document's public identity. A1 uses a synthetic upload identifier until
independent manuscript verification exists. Known extraction failures are
queryable through the receipt even after disconnection; receipt storage failure
still means unresolved, never permission for automatic resend. See the
[PDF/quantity/receipt contract](results-2026-09-11-pdf-numeric-receipt-seams.md).

Use `uv sync` with Python 3.11/3.12 to reproduce the CI-tested environment.
Copy [the public template](../.env.example) to `.env`; only real execution
requires keys. On PowerShell:

```powershell
Copy-Item .env.example .env
uv sync
```

`OPENALEX_MAILTO` and `CROSSREF_MAILTO` are optional contact addresses.
Without them, requests still work but carry no contact address. When set, the
address is sent in the `User-Agent` header of every request to that service,
as `AcademicAgentSourceCollector/1.0 (mailto:me@example.com)`, so use one you
are willing to give them. OpenAlex reads `OPENALEX_MAILTO`, then
`CROSSREF_MAILTO`; Crossref reads only `CROSSREF_MAILTO`, so an address set
for Crossref also goes to OpenAlex. Crossref gives requests that carry an
address [higher rate
limits](https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/).
OpenAlex [retired its polite
pool](https://help.openalex.org/api/deprecations/) in February 2026, so an
address there does not raise its limits and does not replace
`OPENALEX_API_KEY`.

For Qwen, explicitly set `LLM_PROVIDER=qwen`, `DASHSCOPE_API_KEY` and
`QWEN_MODEL`. The public deployment rotates through Model Studio's free-quota
models (1M tokens per model in the Beijing region, 90 days) by changing
`QWEN_MODEL` alone; `/health.llm_model` reports the current name and each run
page names the model that produced it. `qwen3.8-max` and `qwen3.8-27b` are
known to accept the pipeline's JSON Object output with thinking disabled; a
model listed as thinking-only may not. Held-out v2 measured `qwen3.8-max`;
no other deployed model has been measured. After a switch, run one short
topic and check three things before relying on it: the run completes, the
scorecard shows scores (the JSON contract held), and the run title is still
the topic you entered (the language helper did not rewrite it).
There is no built-in default model (removed 2026-10-20; it was `qwen3.5-plus`).
An unset `QWEN_MODEL` uses `OPENAI_MODEL_NAME` when that is set; otherwise
readiness reports the missing variable and every run fails before its first
model request. The same holds for each provider's model variable below. The built-in China-region compatible endpoint is
`https://dashscope.aliyuncs.com/compatible-mode/v1`; operators may override
`QWEN_API_BASE` for their account/region. The browser BYOK endpoint is fixed
by the provider contract rather than accepting arbitrary visitor URLs.

| Provider selector | Key | Required model, optional endpoint |
|---|---|---|
| `qwen` | `DASHSCOPE_API_KEY` | `QWEN_MODEL`, `QWEN_API_BASE` |
| `deepseek` | `DEEPSEEK_API_KEY` | `DEEPSEEK_MODEL`, `DEEPSEEK_API_BASE` |
| `anthropic` | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL`, `ANTHROPIC_API_BASE` |
| `openai` | `OPENAI_API_KEY` | `OPENAI_MODEL`, `OPENAI_API_BASE` |

An OpenAI-compatible gateway works through the `openai` row: set
`LLM_PROVIDER=openai`, point `OPENAI_API_BASE` at the gateway's `/v1` address
and name a model the gateway lists. This path sends no `max_tokens`, so the
gateway decides how long an answer may be. A gateway that also serves
Anthropic's Messages format can carry Claude models through the `anthropic`
row (`ANTHROPIC_API_BASE` without `/v1`), which keeps the output limit this
project sets for Claude. Token counts for such runs are what the gateway
reports, priced at the original provider's list price, and a gateway run is
not a measurement of that provider's own model. Checked on 2026-11-16 with
[Infistar](https://infistar.cc), which provided the credits: held-out topic
V01 completed with `claude-sonnet-5-5` through both rows and with `gpt-4.1`
through the `openai` row, and the token counts it reported did not match a
direct Anthropic run of the same topic.

Asked about the mismatch, Infistar said on 2026-11-17 that it adds no prompt
itself, but that its upstream adds a system prompt and prompt caching of its
own, and both are counted: the same prompt of about 13,850 tokens was counted
once as 13,849 input tokens and once as 42,015. The model therefore also reads
instructions this project did not write. Infistar also removes `temperature`
on its OpenAI-compatible format. With `claude-sonnet-5-5` that changes
nothing, because Anthropic's API refuses a `temperature` other than the
default and this project then sends the request without it. A model that
accepts `temperature` would lose the `0.0` that five of the six agents set.

Auto-selection is DeepSeek → Qwen → Anthropic → OpenAI; unused keys do not
force extra model calls, but they can change the selected provider if
`LLM_PROVIDER` is absent. Remove unused template placeholders. Qwen's
`enable_thinking=false` and JSON Object settings are code-owned pipeline
defaults, not optional prompt tweaks.

Not every model accepts them. `qwen3.7-max-preview` runs only in thinking
mode: it refused `enable_thinking=false` with HTTP 400, and every run failed
at its first agent call.

A provider 400 that names `enable_thinking`, `response_format` or
`temperature` now changes that parameter as the provider asks, and the call
is resent once. The change is remembered for that endpoint and model for the
rest of the worker process. The log line `[llm] <model> refused <parameter>`
records each change. Other refusals still fail the run. Its public error
then names the cause: a used-up free quota, an unbillable account, a model
the key cannot use, or a request the model rejected. For a run made under an
access code, the message says that the cause is on the deployment's side and
that nothing in the request caused it; a run on the visitor's own key keeps
the wording that says what to check, since the key and model are theirs.

The search planner and translation calls go through a separate helper. If
the connection fails before the request has been sent (a reset, a cut TLS
stream, or a connect that timed out), the helper sends it again, up to three
attempts in all. The log line
`[llm] search_planning: <error> before the request was sent` records each
retry. It does not resend after the request has gone out: a timeout or a
broken reply may come after the model has already started working, and a
resend could be billed twice. When the helper fails on an English topic, the
run still searches the topic as typed, without alias queries; that fallback
raises no error. A topic in Chinese (or another non-Latin script) is then
translated by a second call. When that fails too, the run stops before any
search with `topic_not_translated` ("nothing was searched"), because the
academic gates read only English words and would pass every paper found
for the untranslated text; four production runs on 2026-11-23 kept eight
unrelated papers that way. The stop still counts as the day's run.

**Before switching the model**, run
`railway run python scripts/check_llm_model.py --long`, or run it locally with
the same variables. It runs the real search planner, which must return
aliases (a plan that falls back to the typed topic has none). It translates
one phrase. It then sends one tiny request to the agents in JSON mode and in
free-text mode. It prints what had to be adapted.

It then times one long answer against the per-call budget. An estimate over
budget is a warning, because provider speed varies by the hour.

A thinking-only model reasons before every answer, so it gets more time:
- auxiliary calls get 120 seconds instead of 60, and 7,500 more output tokens
  than their answer needs, because some models count their reasoning in the
  same limit (this also applies when the model refused the thinking parameter
  and it is no longer sent, and to every Claude model, which counts its
  thinking in that limit and on the newest models cannot turn it off);
- each agent call gets 300 seconds instead of 150 (the report writer, whose
  ordinary answer already needs 300 on any model, gets 600), and the wait
  for one chunk of a streamed answer grows from 60 seconds to 120.

The longer bounds come from 2026-10-23. qwen3.7-max-preview took up to 29
seconds just to refuse a request. The report writer's 8,400-token answer ran
past 150 seconds once.

A thinking-only model also gets 40 minutes for the whole run instead of 30.
On 2026-11-28 `qwen3.8-2.4t-a95b` needed about 28 minutes at its stage
medians, and only one of its six runs that reached the writer delivered a
reviewed and scored report in 30
([measurement](results-2026-11-28-thinking-model-time-limit.md)). The limit is
fixed when the run starts, so it applies once the deployment knows the model
refuses non-thinking mode: from a topic preview in the same process, or from a
recent run of the model, whose `status.json` then carries
`thinking_required: true`. The first run of a new thinking-only model after a
restart, with no preview before it, still gets 30.

The factory and auxiliary planning/translation share model, key and endpoint
resolution. Endpoints require HTTPS without credentials/query/fragment; a known
vendor endpoint cannot contradict the selected provider. Explicit BYOK ignores
operator model/base settings, including SDK base defaults. Auxiliary requests
refuse redirects and keep their visible untranslated fallback on failure.
The installed CrewAI Anthropic extra is required for that advertised provider.
See [the routing regression](results-2026-09-10-provider-and-log-boundaries.md).

Set one web-search key: `TAVILY_API_KEY` or `SERPER_API_KEY`; Tavily wins
when both are configured. The project observed Serper rejection from Railway
while the same key worked locally, so an installed key is not a successful
production connectivity check. Provider plans and quotas are not guaranteed
by this repository.

Optional source credentials and their scope are documented in
[.env.example](../.env.example). The experimental credentialed OpenAlex/Lens
adapters are not required to enable production Tool Calling: that path is
not connected. Do not configure or purchase optional keys merely to run tests.

## Web, CLI and HTTP API

A completed run's result page opens with a decision brief above the tabs: the
band and score with both readiness levels, the strongest and weakest dimension,
the first sentence of the report's own executive summary (skipping an opener
that describes the report rather than the technology), the best-rated source
the strongest dimension cites, the scorecard's first risk, the first item or
bold-led paragraph of the recommendations section, and what would change the
verdict, read from the checks (evidence confidence, market comparability,
grounding, consistency, thin domains, a missing decision context). Every line
comes from an artifact the tabs show; nothing is a new judgement and no model
is called. A run without a readable scorecard has no brief. The first
recommended step is cut to fit like the summary, and like it offers the whole
sentence. Above these cards, a completed run with a report has a button, "Read
the full report", that opens the Report tab.

A run in decision-support mode (all four starred fields of the decision
context given) also shows a decision-conclusion card, under the scope line
and above the brief: the decision owner and the decision as they were entered,
and the conclusion the report itself states (GO, conditional GO, DEFER or
NO-GO) with the sentence that states it, up to two sentences that follow it
in the same paragraph, the section it stands in and a link that opens the
passage in the report tab. The conclusion is read from the saved report by
`decision_verdict.py` and served by `GET /api/runs/{id}/decision`; the page,
the comparison and the PDF all use that one answer. It is taken only from a
sentence that ties one of those words to the conclusion ("the conclusion is
DEFER", "Decision: NO_GO", "we recommend a conditional GO", "本报告给出 DEFER
（暂缓）结论"), never from a statement of what may be concluded, a criterion
("NO_GO if…", "If the pilot passes, the conclusion is GO") or the words in
another sense (graphene oxide is "GO"). A decision name the report quotes
("对“是否启动试点”这一决策") is read as a name, so its "whether" does not unsay
the conclusion. A report with no such sentence gets a
card saying the report states no clear conclusion; statements that disagree
are each quoted and none is chosen; a read that failed says so. Nothing is
inferred, no score changes, and the code-owned applicability paragraph is
left out of the reading. Runs in the other two modes, and runs that did not
complete, have no card. Where a report says its conclusion more than once,
the card quotes the report's own conclusion line if it has one ("Conclusion:
DEFER."), else the first place. Where the quoted passage ends with a colon
("…based on four evidence conditions:"), the list right under it in the report
follows it on the card, numbered as the report numbers it: every top-level
entry, the first four at once and the rest behind one press, with how many are
shown of how many until then. Entries nested under them are not quoted; the
card says the report has more under them. The PDF card lists every entry, and
the comparison row quotes them after the passage. Points numbered "(1) … (2) …"
in the conclusion's paragraph, or in the one right below a conclusion line, are
listed on both cards too: the passage ends before the first of them, and of the
last only the first sentence is taken. If a number is missing, or a later one
stands in text the card would leave out, the card quotes two sentences instead
of a list. The comparison row does not quote these points.
The card never shows part of
a list as if it were the whole. The rule was written against 1,797 saved
reports of the other modes, where it finds no conclusion, and then checked on
the one decision-support report that exists, read from production; it has not
been measured on a set of them.

Web-search patents are dated from their own Google Patents page, the one
already read for the applicant: the header's publication date replaces the
row's date whatever it was, because the row had at best the year out of the
publication number as 1 January, and on 60 pages sampled on 2026-10-29 none of
30 such dates matched the page and 10 had the wrong year. The `[Patent-Dates]`
audit row counts the pages read and lists the rows dated and every replacement.


For new scores, the historical numeric cap counts only amounts marked in
US dollars (including a bare `$`) in market claims, limitations and source
summaries. If the largest amount is more than five times the smallest, the
market score is limited to 3.5 out of 5. The rule makes no currency conversions.
Saved scores and their `market_uncertainty` records stay as written. Older
records may include counts and other currencies. The scorecard still marks
comparability as not assessed in `market_comparison`. A missing or null flag
does not establish that the estimates are comparable. See the
[delivery contract](results-2026-09-11-market-score-delivery-disclosure.md).
Inside that folded disclosure the result page now lists every market-size
figure the saved market sources state, each under the market its own source
names (read from the source title) with the publisher and the year written
beside it. Figures are compared only within one market, one year and one
currency, and only to say how far they differ; across markets they are listed,
never converted or compared, and the score is untouched. Somebody's own money,
such as a budget, a funding round or the price of a company, is left out unless
its sentence speaks of a market. Measured on 181 saved
runs before this was added: pooling every figure gave a median 157x spread, and
the same title-scope and year still differed 7x between firms.

New production-validated scores additionally carry `market_cap_audit`: the
normalized pre/post market score, actual market-point deduction, trigger and
reason. Triggered at an original 3.0 remains 3.0, with zero deduction; triggered
at 5.0 becomes 3.5, with 1.5 deducted. These are arithmetic observations, not
verified comparable market estimates or overall-score point deductions.
The browser validates the receipt against the saved score and flag. Historical
missing/inconsistent receipts remain unavailable; no old score is migrated or
recalculated. See [numeric/cap provenance](results-2026-09-12-numeric-token-and-cap-provenance.md).

```bash
uv run uvicorn api.main:app --reload
# CLI alternative: real provider work, not an offline smoke test
uv run academic_agent --topic "solid-state batteries for electric vehicles"
```

The web client is served at `http://localhost:8000`. `/docs` lists the API's
routes, from `/openapi.json`.
HTML/CSS/ES modules in `web/` have no frontend build step. The client supports
topic/PDF submission, optional Decision Context, languages, scoring profiles,
progress, history, scorecard/report/source views, reliability details and
Markdown, PDF and editable Word export. Word is offered for every report language,
with heading styles, tables, lists and linked references; it uses the displayed
report text and the same conclusion, scores and automated checks as the PDF.
Word exports final reports only: a run with just a draft returns 409.
PDF export doesn't support Arabic or Hindi reports yet, so
for those the page offers **Print or save as PDF**, which prints the Report tab
through the browser, instead of the PDF download.

In the **Sources** tab, enter a whole source ID such as `A1` or `[A1]` for
an exact match, or a literal keyword to search saved titles, publishers and
text. Search is case-insensitive and stays in this panel; it does not call a
model or search provider. Clear restores the list. Expand a source to read its
complete saved `evidence_summary`, including preserved whitespace. That field
may be a cleaned or truncated abstract, search snippet or fallback description:
it is **not paper full text or proof that a report claim is supported**.

Missing files, failed reads, empty lists and no keyword matches are distinct.
Malformed or oversized records leave an incomplete-search warning while healthy
records remain available. The display examines at most 1,000 records, admits at
most 16,384 UTF-16 units per text field and 2 Mi UTF-16 units in total, and shows
50 matches per page. These are post-JSON display limits, not HTTP-byte or JSON
parsing memory limits; search covers all admitted records, not only one page.
The existing run-read capability and artifact endpoint are unchanged. This
read-only viewer neither enables experimental Tool Calling nor rewrites saved
reports, citations or evidence.

The [saved-source entry lab](saved-source-entry.md) is separate from this shipped
viewer. It uses an explicit independent app factory and new assets, defaults to
disabled selection, and is not mounted or advertised by the production app.
Its scripted browser test has no native provider; billing and durable locator
receipts are not implemented. Do not configure keys or expose it as a paid route.

The [prepared backend controller](saved-source-paid-controller.md) has separate
shared-admission and locator-receipt logic, but is not connected to this lab or
the deployed application. It does not enable model calls, accept BYOK credentials
or provide a new public endpoint. Existing run/PDF receipt APIs are unchanged.

Its separate [receipt entry](saved-source-receipt-entry.md) is also an unmounted
factory, with its own browser and explicit GET recovery after a lost response.
It stores a random receipt key before submission, not the code or report text;
uncertain responses do not unlock another POST. The closed RQ experiment used a
fixed-case native adapter, not a generally configured provider or public feature
flag to activate on Railway.

The separate [usage delivery entry](saved-source-usage.md) adds an opt-in,
operation-bound accounting envelope and isolated page. It retains reported token
counts, unknown observations, estimate basis and reservation as separate facts.
It does not mount new production routes, discover provider keys or reopen RQ.
These original lab routes remain absent from the public application. A distinct,
default-off production wrapper is described below; it does not mount those apps.

### Optional saved-source locator

The production wrapper has a separate page, `/source-locator`, and separate
routes: `POST /api/runs/{run_id}/source-locator` and
`GET /api/source-locator/receipts`. They are absent with the default configuration.
Enabling the entry and allowing new executions are separate controls; receipt-only
mode retains manual recovery without starting another selection. Shipping this
code does **not** enable the feature or authorize a new provider experiment.

The sidebar entry follows the current report through client-side navigation,
including switching between reports; leaving the report clears its old ID.
Only a valid run ID is carried in the URL fragment, never an access code or
receipt key. This prefill is a convenience, not ownership or consent. A browser
history-write failure must not leave the link pointing at the previous report.

This is a source locator, not a question-answering agent. One bounded Qwen
request chooses at most one source ID from the saved title catalog or declines.
The catalog admits at most 32 entries, 256 Unicode code points per title and
6,144 ASCII JSON bytes. Returned/omitted counts and clipped-title counts remain
visible; a decline is not proof that the complete report has no relevant source.
The server then returns the exact saved excerpt, at most 1,500 Unicode code
points. It does not search, supplement evidence, modify the report, judge support
or generate a second answer. The existing Sources keyword/ID search remains free.

Execution requires both a currently valid access code and a readable report-owner
marker matching that code. A shared report URL, admin read privilege, historical
ownerless report or BYOK report cannot select operator funding. Owners are not
backfilled to make old examples eligible. The initial feature does not accept
BYOK, arbitrary providers, model names or endpoints.

The page explicitly asks before sending the unchanged question and saved source
IDs/titles to `qwen3.5-plus`. Report prose, saved excerpts and the access code are
not sent to that model. Native request journals contain question/title text and
therefore have bounded retention; they must not be described as hash-only logs.
The POST also requires `X-Source-Locator-Consent: question-catalog-v1`, alongside
`X-Access-Code` and `Idempotency-Key`. GET observes an existing receipt without
the consent header, key discovery, another admission or another model request.

Only the random receipt key is saved in tab-session storage before POST. Missing
consent or disabled execution creates no local intent. Refresh does not resend;
the user re-enters the code and explicitly queries the existing receipt. Unknown
delivery keeps resubmission blocked. Input changes invalidate consent and late
results. A changed, missing or unreadable saved registry cannot silently select
again to repair an old receipt.

The new entry preserves the strict `saved_source_receipt_usage_v1` envelope.

After receipt validation, the production page displays a fixed, readable reason
for a failed receipt without requiring expansion of its JSON. The explanation
does not override terminal state, clear an unresolved intent, alter accounting
or claim the failure was free. Reset/new observations clear stale explanations;
provider exception text is never interpolated into this notice.

Unknown usage is not zero; reservations, frozen-rate estimates and provider
invoices remain separate. Accounting damage does not hide an otherwise valid
saved excerpt. Report relevance and semantic support are still not assessed by
the runtime. Earlier RUQ's four-case observation remains a development result,
not independent accuracy, user benefit or public activation.

Use the explicit disabled settings in [.env.example](../.env.example) as the
configuration reference. New execution also requires valid finite feature
budgets and the existing shared paid-operation limits. Disabling execution is
the rollback path: retain the entry for authorized receipt GETs, drain actual
threads and preserve journals. Do not delete a ledger to enable a retry.
The deployment remains single-process/single-replica, with no provider-level
exactly-once, distributed quota or hard shutdown-time guarantee.

`SOURCE_LOCATOR_ENABLED` controls route/page registration;
`SOURCE_LOCATOR_EXECUTION_ENABLED` permits new attempts only when
`SOURCE_LOCATOR_DAILY_REQUEST_CAP`, `SOURCE_LOCATOR_DAILY_USD_CAP` and
`SOURCE_LOCATOR_MIN_INTERVAL_SECONDS` are valid and positive. Both switches
default false and all three limits default zero. Limits are global to this
single-process locator; unknown attempts retain their reservations. The USD
ceiling is an engineering reservation policy, not a provider-side spending cap.
Changing deployment environment requires a fresh process. No flag is enabled
by this implementation or its intercepted browser tests.

For TLS-terminating deployments where the backend sees HTTP, explicitly set
`SOURCE_LOCATOR_PUBLIC_ORIGIN` to the single browser-facing origin, for example
`https://academic-commercialization-agent.up.railway.app`. This setting affects
only the production locator routes, page and whitelisted assets. It does not
change Uvicorn, global proxy trust or the frozen lab helpers. Unset or exactly
empty retains ASGI-scheme + Host origin comparison; an invalid nonempty value
fails closed rather than reverting to that mode. Invalid configuration disables
execution and returns `503 execution_unavailable` for otherwise valid locator
requests, including page/asset and receipt-only access. Correct the pin while
keeping execution off; do not erase a receipt to work around this error.

The pin accepts one ASCII HTTP(S) origin, with an optional port in 1..65535.
Scheme/DNS case, IPv6 address spelling and omitted/default ports are compared
canonically. The production parser deliberately rejects URL-repair ambiguities:
userinfo, paths (including a trailing slash), even empty `?`/`#` delimiters,
whitespace/control characters, lists/commas, wildcard hosts, trailing DNS dots,
IPv6 zone IDs and malformed/abbreviated numeric addresses. This stricter syntax
is intentional; it is not a claim that every frozen parser decision is identical.
The original raw Host must match the configured hostname and effective public
port. A present Origin must match the configured scheme, hostname and effective
port. Missing Origin remains supported for existing non-browser/receipt clients,
but never removes the configured Host check. Duplicate critical headers, header
budgets, exact JSON media/body rules, explicit POST consent and current-code/
owner authorization remain enforced before paid admission. `Forwarded` and
`X-Forwarded-*` values cannot select either authority, even if they claim HTTPS.

Keep this valid pin during receipt-only rollback. It is configuration, not proof
of TLS or authentication: the operator still owns the HTTPS edge and backend
exposure, and non-browser callers can supply Host/Origin themselves. No access
code, budget or execution permission follows from a matching origin. Only the
locator page's trailing-slash route has an explicit relative
`307 Location: /source-locator`, so a backend HTTP scheme cannot downgrade that
page redirect; unrelated application's redirects remain unchanged.

The main page links to the locator only where the locator would open. The
link is added to the page for a request whose Host passes the same check the
locator's own page makes; at any other address the page is served without
it. Until 2026-11-15 the link was added whenever the feature was enabled, so
a deployment whose visitors use one address while the pin names another
(academic-agent.cc and the Railway address, on the public deployment) showed
every signed-in visitor a link that answered `403 origin_denied`. An invalid
pin, which opens no page, offers no link at any address; with no pin the link
is offered as before. No forwarding header takes part.

A person who opens `/source-locator` and is refused gets a page, not the
API's JSON: the same status and the code in `X-Error-Code`, a sentence in
Chinese and English, and a link back to the application. The page has no
script, loads nothing, and names neither the address asked for nor the
configured one. Which form a refusal takes follows how the request describes
itself (`Sec-Fetch-Mode: navigate`, or `text/html` in `Accept` from a browser
that does not send it) and decides nothing else. The API paths, the page's
assets and every other client are answered in JSON as before.

Serving the locator at a different address is a change of the pin, which
takes one origin: setting it to the visitors' address moves the locator
there and closes it at the old one. Accepting two origins at once would be a
change to the origin policy itself, with its own record like the one below,
not a configuration.

The [2026-09-23 qualified origin repair](results-2026-09-23-source-locator-public-origin.md)
records the original rejected pilot separately from offline engineering checks.
For the new browser seam, run
`uv run --group e2e python -m e2e.source_locator_production_smoke --proxy`.
The original command without `--proxy` retains the direct same-origin journey.
The proxy journey uses a real Chromium HTTPS origin with intercepted loopback
HTTP upstream requests, not a real TLS proxy or a paid provider validation.

The separate [2026-09-26 production acceptance](results-2026-09-26-production-source-locator-acceptance.md)
observed one native selection, exact saved-text delivery and unchanged receipt
accounting after execution closure and redeployment. New paid execution was
closed again with zero feature budgets. This prepared case is not a general
accuracy claim or permission to keep the feature enabled; original POST-body
capture was unavailable, while the delivered DOM and actual GET were compared.

Both health endpoints expose optional `source_locator` configuration observations,
separate from the existing maintenance result enum. These are not checks of the
provider credential, remaining allowance or model connectivity. When an active
operation defers cleanup, `deferred_maintenance` records that observation without
erasing the prior failure or refreshing its completion time. Cleanup advances a
durable clock watermark separately from admission spacing, so pruning cannot
reopen a consumed day after clock rollback or indefinitely delay the next call.

The implementation's Windows/Python 3.12 whole-tree regression passed 6,916 tests
and 1,619 subtests with 90.32% coverage, against the unchanged 85% floor. Seven
zero-provider Chromium journeys passed. The new main-app journey checked both
health endpoints, transfer consent before intent, one intercepted native POST
and paid admission, lost acknowledgement, then exact-text/accounting recovery
by GET after execution was closed. Independent review and defect reinjection
covered the health, clock, deferred-maintenance, malformed-code and consent
seams. These are offline engineering observations, not another native experiment,
provider exactly-once proof or production activation; CI/deployment are separate
release checks.

PDF extraction responses and stored metadata include `input_coverage` with the
actual scanned/included/truncated/omitted pages and character budget. This is
sampling visibility, not full-paper reading or section-level understanding.
`locator_status` describes a candidate or conflict, not a verified paper
identity; reachable upload locators no longer imply high credibility. See the
[input and identity contract](results-2026-09-10-evidence-pdf-terminal-boundaries.md).
When the text carries no DOI or arXiv identifier, the title is looked up once on
the arXiv query API (no key, 8-second bound); an exact title match whose first
author the extraction also read becomes `title_match_candidate` with the record
as `candidate_url`, and `public_record_lookup` says whether that lookup matched,
found nothing, or could not run. A1's credibility reason states the same in
words, so the report's reference list no longer paraphrases "no candidate" as
the paper lacking a DOI. The candidate is never A1's citation identity.

Before starting an assessment, expand **What was read from the paper** and
choose **Correct this reading**. The model's original reading stays above the
editor for comparison. You can correct the core contribution, application
domain, key figures and comparison with earlier work, or restore each field
with **Restore model reading**. Corrections apply to this assessment only;
the uploaded paper's stored extraction stays unchanged. Closing the editor or
changing the interface language keeps the corrections. A refused replacement
keeps the attached paper and its corrections; if the failure reports extraction
usage, Technical details shows it separately from the attached paper's usage.
A successful replacement, removal or sign-out clears them. An ended session
keeps the paper and corrections while asking for sign-in: the same account
keeps them after reauthentication; another account or access identity clears
the previous form before starting new work. Corrections remain in this page's
memory, not the tab's persisted composer draft.

`POST /api/runs` accepts an optional `paper_overrides` object beside `paper_id`,
containing only changed fields:

```json
{
  "topic": "Solid-state battery commercialization",
  "paper_id": "paper-<id returned by the upload>",
  "paper_overrides": {
    "application_domain": "Industrial backup power",
    "key_metrics": ["8 mS/cm", "500 h"]
  }
}
```

The allowed keys are `core_contribution` (20–4,000 characters),
`application_domain` (3–200), `delta_from_prior` (10–4,000), and `key_metrics`
(at most 50 nonempty strings, each at most 500 characters). Text is trimmed
before the length check. In the editor, write one figure per line; blank lines
are ignored. An empty list clears the figures. Omitted fields retain the
model's values; null field values, other keys, and corrections without a paper
are refused. A null object means no corrections; an empty object does too when
a paper is supplied. The paper must be accessible to the same owner, as for a
request without corrections. Invalid corrections are rejected before paid
admission. The title, authors and paper links are not editable here.

The full corrections are saved for this run, but the paper source cited by
the report uses a bounded summary: at most 400 characters for novelty and
500 characters for all figures together, including labels and separators.
Only whole figures that fit are included. Contribution shares the remaining
space in the total 1,500-character summary and may be shortened. These limits
are stated beside the corresponding editor fields before submission. The
application field is capped at 200 characters because it seeds search queries.

The saved `.run-spec.json` contains the effective `paper_contribution` and,
only for effective changes, a sparse `paper_overrides` record identifying the
uploader's fields. A recovery child keeps both even after the pending upload
is pruned. Without corrections, the request and saved input retain their old
shape. Corrections are part of the normalized paid-request receipt input:
repeating the same key and corrections replays the acceptance; changing the
corrections with that key returns 409 instead of launching another assessment.
The browser's receipt journal still stores only its random key and operation.

The composer permits one in-flight submission and one serial PDF extraction,
never both at once. It preserves an existing topic when a paper is attached;
only an empty topic is auto-filled. A second upload during extraction is rejected
locally without another paid POST. Clearing a selection invalidates its response
but does not cancel provider work or release the lock before the request settles.
These composer locks are tab-local. First-party paid requests additionally use
the durable receipt contract below. Requests are not automatically retried; a
lost acknowledgement does not prove no run started.

An accepted BYOK run opens even if its optional session-history write fails;
the UI asks the user to bookmark the capability URL. Resume exclusion is keyed
by parent run across language/poll re-renders in that tab. Transport loss or a
truncated successful paid response is explicitly an unknown acknowledgement,
not evidence that no billable operation began; BYOK history may lack that run.

Missing Decision Context does not reject a topic. The immutable RunSpec
derives its applicability mode and carries threshold provenance. When the
success criteria are marked as approved by the decision owner, the writer and
the reviewer are told to conclude NO_GO, not DEFER, if the cited sources show
that one of them is not met. An exploratory report must not be presented as an
owner-authorized GO/NO_GO instruction.
At save time, the code-owned applicability paragraph is reasserted from that
gate; a marker in model text cannot suppress it. Legacy reports with no gate
are not relabelled. This protects the reserved metadata paragraph, not the
semantic correctness of all report prose; see the
[delivery regression and limits](results-2026-09-06-report-applicability-authority.md).

`POST /api/runs` takes a report `language` and scoring `weight_profile` from
the shared `academic_agent.run_options` lists (the same lists the command line
uses). Case and spaces around a value are ignored, and the canonical spelling
is saved; a missing value, `null`, empty text or `"Auto (detect from topic)"`
means automatic detection and sends no worker flag. Any other value returns
422 naming the accepted choices before a worker starts or a daily run is
counted. Saved `RunSpec` records are not revalidated, so an older run with an
unusual saved value can still be read and resumed.

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | Liveness, capacity and the served `pipeline_revision`; not proof of report quality |
| GET | `/health/ready` | Explicit provider/configuration, output and paid-accounting readiness |
| GET | `/api/health/retrieval?window=20` | Per-lane counts of empty and refused retrieval across recent runs' audits; owner-filtered like `/api/runs`, no topics or run ids |
| POST | `/api/papers` | PDF contribution extraction; paid LLM admission applies |
| GET | `/api/quota` | Paid operations left today for the calling code or account; `null` when uncapped. An access token with a daily limit also gets `token` |
| GET, PUT, PATCH, DELETE | `/api/auth/keys` | The signed-in account's saved API keys: whether any are saved and which (never a key), save a set in place of any saved before, change the model the saved keys are used with (`PATCH`, body `llm_model` alone), remove them |
| POST | `/api/auth/keys/check` | Ask the providers whether they still accept the keys saved with the signed-in account; no body, the same answer and the same limit as `/api/keys/check`; 409 `no_saved_keys` when none are saved |
| GET | `/api/auth/export` | One ZIP file with the reports of the signed-in account, sent while it is made: `report.md`, `scores.json` and `sources.json` of each run, and `index.json`; 409 `export_running` while the account has one going, 503 `export_busy` when every place is taken |
| POST | `/api/plan` | Preview how the planner reads a topic; on the deployment's key for a code holder, on its own key set for an account; own daily cap, not a paid operation. Also returns the run-time estimate and time limit a run started now would have |
| GET | `/api/runs/{run_id}/feedback` | The caller's own answer about a delivered report, if any. Authorized like a mutation: a code-owned run answers to its code or the admin, an ownerless run to whoever holds its URL |
| POST | `/api/runs/{run_id}/feedback` | One click on a delivered report: did it change the reader's view (`yes`/`no`/`unsure`) and which part mattered. Fixed words, no text; one record per responder, replaced on a later answer; kept in the run's `feedback.json` for `scripts/ops_report.py`. Not a paid operation |
| POST | `/api/runs` | Start an assessment; shared capacity can return 429 |
| GET | `/api/receipts` | Read an acceptance receipt using the `Idempotency-Key` header; never dispatches work |
| GET | `/api/runs` | Owner-filtered run history when access control is enabled; `limit` (1–200) and `offset` page through it, `total` is the whole history. Each entry names the run it was resumed from (`resumed_from`). For an account the reply also says what that account has going: `active_runs` (its own live runs, newest first) and `at_capacity` (one more would be refused as `account_busy`) |
| GET | `/api/runs/{id}` | State, stage, execution identity and available artifacts, and `viewer_can_modify`: whether this caller passes the rule that guards Cancel, Delete and Resume (`null` when the run has no owner on record) |
| GET | `/api/runs/{id}/progress` | Progress plus the same observable runtime contract, and the same `viewer_can_modify` |
| GET | `/api/runs/{id}/result` | One run in one answer with a full schema, to poll from its start to its end: `poll_after_seconds` while it is going, `error` and `resumable` when it stopped, and for a completed run the conclusion, scores, main risk, first step, sources, checks and links. What cannot be read is `null` |
| GET | `/api/runs/{id}/report` | Final Markdown |
| GET | `/api/runs/{id}/report.docx` | Editable Word file of the displayed final report, in every report language including Arabic and Hindi; 404 for an unknown run, 409 without a final report (including draft-only runs), 500 if generation fails. Generated in memory; no stored Word cache |
| GET | `/api/runs/{id}/decision` | For a completed decision-support run: the decision owner and decision from its saved request, and the conclusion its report states (`stated`, `conflicting` or `not_stated`, with the statements as written). `asked: false` and nothing else for any other run. Read from the saved report on each request; no model call. Open to whoever can read the report |
| GET | `/api/runs/{id}/{artifact}` | Supported source, score, check and diagnostic artifacts; and `draft`, the saved report text of a run that stopped without a report: the reviewer's, else the writer's, as `draft_stage` says (listed in `artifacts` only then) |
| DELETE | `/api/runs/{id}?intent=cancel` or `?intent=delete` | Only the requested operation, subject to state and ownership rules |
| POST | `/api/runs/{id}/resume` | New immutable recovery child, not mutation of the old result |
| GET | `/api/samples` | Committed example reports (allowlist in `api/samples.py`); no access code needed |
| GET | `/api/samples/{slug}` | One example report as Markdown; unknown or missing samples return 404 |
| GET | `/api/samples/{slug}/decision` | For a sample whose run was given a decision context: the owner and decision its entry records and the conclusion its report states, in the shape of `/api/runs/{id}/decision`; `asked: false` for the others. Read from the committed report on each request |
| GET | `/api/samples/{slug}/result` | One example report in one answer, in the fields of `/api/runs/{id}/result` that a sample has: conclusion, scores, main risk, first step, sources and links. No `checks`, which a sample keeps no record of. What cannot be read is `null` |

The browser reader for these samples is `/samples`. It is a separate page
from `/` so that it renders on a gated deployment without the access gate. It
lists every sample as a card at every width, the sample with a decision
conclusion first (the order of `api/samples.py`, which the landing's list of
five follows too; in the Chinese interface both list the samples written in
Chinese right after the first), shows placeholders until the list arrives,
and opens the first sample when no slug is given.

### What a search engine is told

`api/crawlers.py` holds the rules and the reasons; this is the summary.

| Address | Indexable | How it is said |
|---|---|---|
| `/`, `/samples`, `/samples/{listed slug}`, `/privacy` | yes | Listed in `/sitemap.xml`; no robots header or tag |
| `/run/…`, `/compare/…` | no | `X-Robots-Tag: noindex, nofollow`, and the same tag in the page. **Not** disallowed in `/robots.txt` |
| `/history`, `/verify`, `/reset`, an unlisted `/samples/{name}` | no | Header and tag, as above |
| An address no route answers | no | Status 404; to a browser (`text/html` in Accept, outside `/api/`) the site's 404 page `web/not_found.html`, with the header and the tag; to anything else the JSON `{"detail":"Not Found"}` as before |
| `/api/` (run reads under `/api/runs/` included), `/admin`, `/source-locator` | no | Header, and `Disallow` in `/robots.txt` |

What may be indexed is one list (`crawlers.public_paths()`); the sitemap is
that list, and every response for an address not on it carries the header. A
new route is closed until it is added there.

A run address is the permission to read the run, so the run pages are left
fetchable on purpose: a crawler that is told not to fetch a page never reads
its noindex, and may then list the bare address once someone links to it. Do
not "tidy" `/run/` into the `Disallow` lines. The page a crawler fetches
there is a shell with no report in it; the report itself is under
`/api/runs/`, which is disallowed so that a crawler that keeps what it
fetches does not copy it. `/robots.txt` also allows
`/api/samples`, `/api/site` and `/api/access/check`, which the public pages
are drawn from by script; closing them leaves a rendering crawler with empty
pages.

The sitemap, the `Sitemap:` line and each sample's `og:url` use the address
the shipped pages name in their own `og:url` (`https://academic-agent.cc`). A
self-hosted copy changes that tag in `web/index.html` and `web/samples.html`,
and the rest follows; with no such tag, `/sitemap.xml` answers 404 and
`/robots.txt` names no sitemap. `/samples/{slug}` is served with the sample's
own title, description and address, in the language of its report; a shared
run keeps the site's general card. The list of samples, and a listed sample's
scores, stated conclusion and report, are in the served HTML
(`api/sample_html.py`), for a reader that runs no script.

After adding a public sample or changing its title, scores or stated
conclusion, run `uv run --group e2e python scripts/build_sample_cards.py`
(with Chromium installed) and commit the PNGs and `manifest.json` under
`web/static/brand/samples/`. The script names its font stack and records the
actual fonts used; Chinese needs Heiti SC/PingFang SC, WenQuanYi Zen Hei or
Microsoft YaHei/Noto Sans CJK SC. Check the cards at about 400 px wide.
Only public samples use these pictures; a sample with no picture, the list,
the home page and shared runs keep the general picture. No image is drawn
on a request.

Each indexable page also carries `<link rel="canonical">` with that same
address, so that a search engine reading it at a second host (this
deployment also answers at the address Railway issued) keeps one copy. The
link is written in `web/index.html`, `web/samples.html` and
`web/privacy.html`, and a self-hosted copy changes it together with `og:url`:
a copy that leaves it tells search engines its public pages are copies of
this deployment's. `tests/test_search_indexing.py` fails when the two name
different addresses. A run page, and every other address that says
`noindex`, is served without the link.

Every page, `/robots.txt` and `/sitemap.xml` answer `HEAD` as they answer
`GET`, with the same status and headers and no body, for the link checkers,
uptime monitors and sitemap validators that ask that way first. The API and
`/health` take `GET` only, as before.

Readiness performs an isolated real-file write per request; concurrent probes
do not share a filename. A cleanup-only failure is named separately from a
write failure. This is local readiness, not provider connectivity or model
quality verification. See the [maintenance contract](results-2026-09-06-maintenance-readiness-query-audit.md).

`/api/health/retrieval` reads the saved audits of the newest runs and counts,
per lane (`OA-Cited`, `S2`, `PubMed`, `market web search`, ...), the runs in
which that lane returned nothing and the runs in which it recorded a refusal
or failed request. `failing` lists lanes that failed in at least half of three
or more observed runs, usually a missing or exhausted key; `mostly_empty`
lists other lanes that returned nothing in at least 80% of them. S2, PubMed
and arXiv rows exist only when OpenAlex left slots open or the lane failed,
so their counts cover the runs that needed them.

`Patent-Pages` is the reading of patents' Google Patents pages. A run fails
there only when it asked for pages and read none. Its `pages` field counts the
pages asked for and read over the window, and why the others were not read, for
example `{"HTTP 429": 16, "timeout": 2}`. `not recorded` is a page of a run
saved before the reason was kept.

The Retrieval health workflow reads this endpoint once a day at 09:00 Sydney
time, using the repository secret `PRODUCTION_ADMIN_CODE`. That secret must hold
the admin access code, which sees every code's runs; without it the job
skips.
- **A lane is failing:** the job opens one `retrieval-health` issue (or comments on the open one) with each lane's counts and the key or quota to check. It then fails, so GitHub sends its failure email.
- **The lanes answer again:** the job comments on the issue and closes it.

Mostly-empty lanes are listed in the issue but never alert on their own.

`/health.llm_model` is the model name a run on the deployment's own key would
request, from the same resolution the worker uses; it changes with
`QWEN_MODEL` and is not proof that the provider serves that name.
`/health.pipeline_revision` is the code this process serves: `git:<commit>`
on Railway, otherwise a hash of the pipeline sources. A new commit alone does
not retire saved steps; see [checkpoint recovery](checkpoint-recovery.md). After each passing
Tests run on `main`, the Deploy check workflow polls it for up to 30
minutes and fails if production serves neither the merged commit nor a later
one that contains it, so a stalled Railway deploy shows as a red run instead
of going unnoticed. Set the repository variable `PRODUCTION_URL` to check
another deployment.

`/health.maintenance` separately reports the managed background task and its
last timeout/paper/retention/receipt checks. Initial `not_checked` is not success;
`running` describes task liveness, not a complete artifact audit. Each stage
recovers only after its next successful cycle. A cleanup exception is logged
and advisory; it does not remove timeout supervision or trigger unhealthy
readiness on its own. A failed managed watchdog or failed timeout stage makes
`/health/ready` return 503. Offline `readiness()` has no ASGI task prerequisite.
Shutdown attempts worker cleanup even if awaiting the supervisor raises.

Process waits and cleanup run off the ASGI loop, one maintenance stage at a
time. On `SIGTERM`, shutdown proceeds in order:

1. **Open HTTP connections (up to 10 s):** the container starts Uvicorn with
   `--timeout-graceful-shutdown 10` ([Dockerfile](../Dockerfile)). Uvicorn
   stops accepting new connections and waits up to 10 s for open requests and
   downloads to finish (ordinary requests and report PDF renders normally finish
   well inside that window; with no open connections, shutdown moves on
   immediately). After 10 s, Uvicorn logs one summary error line and cancels
   remaining request tasks so a stalled download or long account export cannot
   block application cleanup. A request whose work is already running inside a
   worker thread cannot be cancelled from outside: it keeps running until the
   process exits (on `SIGTERM`, Uvicorn re-raises the signal after lifespan
   shutdown so the process ends without waiting on those request threads,
   cutting short any unfinished thread work; on a non-signal exit, Python's
   executor teardown still waits for `asyncio.to_thread` work).
2. **Background maintenance drain (unbounded if storage hangs):** the lifespan
   cancels the maintenance supervisor and drains whichever single off-loop
   maintenance stage is in flight, including after repeated cancellation; no
   later stage is dispatched.
3. **Optional source locator close (only when `SOURCE_LOCATOR_ENABLED` is on):**
   new executions are refused and in-flight locator threads are drained before
   worker cleanup.
4. **Live assessment workers (up to 10 s per worker, sequentially):**
   `runs.shutdown_all()` runs even if awaiting the maintenance supervisor
   raises. Each live worker receives `SIGTERM` with a 5 s wait, followed by
   `SIGKILL` and up to another 5 s wait if it does not exit.

Compare your host's stop-grace period (the time between `SIGTERM` and a forced
kill) against the sum of these steps: `10 s` for open connections, plus any
in-flight maintenance drain (and locator close if enabled), plus up to `10 s`
per active assessment worker (default `API_MAX_CONCURRENT=2`, so up to `20 s`
worst case if every worker ignores `SIGTERM` and needs the full kill wait, or
much less when workers exit promptly on `SIGTERM`). What is still not
guaranteed: a stuck filesystem can still delay the maintenance drain and the
next watchdog cycle; neither shutdown duration nor check freshness has an SLO;
a host with a shorter stop-grace window can still kill the process before
cleanup finishes; and work still inside a request thread after the 10 s
connection cutoff is terminated abruptly when the process exits on `SIGTERM`
(cached PDF writes are published atomically via a sibling temporary file, so
an interrupted render does not leave a corrupt cache behind). See the
[offline scheduling verification](results-2026-09-06-maintenance-event-loop.md).

Both HTTP health endpoints expose `maintenance.observed_at` (snapshot UTC time)
and per-stage `timings`. `current_started_at`/`current_elapsed_seconds` describe
an unfinished dispatch, including queueing/drain; `last_started_at`,
`last_finished_at`, `last_duration_seconds` and `last_finished_age_seconds`
describe its last completed attempt. `checks` keeps that completed result
while a new attempt is in flight. Unknown facts are null, not zero; UTC labels
can shift with clock corrections, while durations/ages use monotonic time.
Use task state and observation age together: a past `ok` is not proof of current
freshness. There is no new stale cutoff or automatic readiness failure based
on age. Standalone configuration-only `readiness()` leaves maintenance null.
See the [exact field meanings and verification](results-2026-09-07-maintenance-observation-age.md).

Read `maintenance.cleanup.papers` and `maintenance.cleanup.retention` for
the last attempt's scanned/deleted/skipped/failed counts and fixed reason
categories. Legacy `checks=ok` means the operation returned normally, not
that every directory was deleted. Detail states distinguish complete, partial,
disabled, absent, not_checked and unavailable. No scan has null counts;
an empty completed scan has zero counts. Interrupted enumeration retains
observed lower-bound counts with `scan_complete=false`; a root failure is not
counted as an invented failed entry. Results remain paired with the last
completion clock while another attempt is running. Per-entry failures do not
abort peers or evict paid workers. See [cleanup counts and limits](results-2026-09-07-cleanup-outcome-observability.md).

Each uploaded PDF is read in a process of its own (`pdf_reader.py`), so two
uploads can be read at the same time. The process gets none of the server's
keys. Their subsequent LLM calls remain under normal paid admission.
PDF export uses a bounded per-run striped lock and sibling-file atomic publication.
Failed renders do not become downloadable caches; obvious old header/trailer-
incomplete caches are rebuilt on demand. This does not establish arbitrary PDF
validity or distributed locking. See the
[maintenance verification](results-2026-09-06-maintenance-runtime-paid-delivery.md).

The LLM readiness check validates the selected supported provider and its effective
non-empty credential using the same resolver as operator LLM construction. It
preserves legacy `OPENAI_API_KEY` fallback for Qwen/DeepSeek and does not expose
key values. It cannot verify balance, endpoint connectivity or report quality.

Admission errors retain their HTTP 429 and string `detail` for existing clients.
An additive `X-Error-Code` distinguishes `concurrency_limit` (wait for capacity),
`daily_quota_exceeded` and, for an access token with a daily limit of its own,
`token_daily_limit` (both 00:00 UTC reset), and `rate_limited` (short wait, existing
`Retry-After` guidance). The first two cover run, recovery and paper endpoints;
`token_daily_limit` covers run and recovery, as a token can't upload a paper.
The browser translates known reasons and keeps the original detail for unknown
or legacy errors rather than calling every 429 a full slot. See the
[composer/configuration regression](results-2026-09-06-composer-paid-operation-integrity.md).

For a local, ungated deployment, a JSON POST starts paid work:

```bash
curl -X POST http://localhost:8000/api/runs   -H "Content-Type: application/json"   -d '{"topic":"solid-state batteries for electric vehicles"}'
```

Read `run_id` from the actual response and use it in later requests; example
IDs are not credentials for real runs. On gated deployments, supply an
`X-Access-Code` header or the supported BYOK fields, never put keys or codes
in URLs. Consult the local OpenAPI schemas for exact field validation.

Always specify mutation intent. `intent=cancel` never deletes a report:
an inactive retained run returns 409, so refresh its status. `intent=delete`
never cancels a live run: that conflict also returns 409. Invalid explicit
values return 422; a missing run remains 404. For compatibility, omitting
intent still uses the legacy cancel-or-delete behaviour, so older callers
must adopt the parameter to avoid stale clicks changing the operation.

Starting or already-stopping runs also return 409 to a Cancel request; refresh
status instead of issuing a competing stop. A failed process stop returns a
sanitized 503 and retains the run and its capacity slot. Active counts include
launch reservations and stop finalization, not just executing subprocesses.
While external termination/terminal publication is owned, status stays Running,
progress stays unfinished, and Delete/retention cannot remove the artifacts.
This is single-process ownership, not provider cancellation or guaranteed audit
durability during a storage fault. See the
[stop-ownership contract](results-2026-09-06-run-stop-ownership.md).
Unknown or not-yet-read states do not expose mutation buttons in the shipped
client; a BYOK history read error is Unknown, not a failed worker.
See the [request and browser verification](results-2026-09-06-run-mutation-intent.md).

## Artifacts and recovery

Progress readers should pass `steps_next_cursor` back as `since`: it counts
complete physical log lines, including rejected rows, not returned events.
`steps_read_state=partial/unavailable` warns about the optional log without
changing task completion or blocking the report. Incomplete trailing rows are
held until newline publication. See the [delivery contract](results-2026-09-08-client-delivery-seams.md).

Score, grounding and consistency tabs validate downloaded display fields rather
than defaulting missing data to zero or agreement. This neither rewrites stored
artifacts nor changes scoring/heuristics. Healthy report tabs remain usable.
Normalized dimensions accept fractions in 1..maximum, not just rubric integers.

The report-versus-scorecard check reads English, Simplified Chinese and
Traditional Chinese conclusions. It finds the two conclusion sections by built-in heading stems and
by the run's own translated headings, so a Chinese run gets a verdict; a report
in a language without a phrase table is left unchecked, which the reliability
panel shows as "not run", never as consistent. See the
[Chinese calibration](results-2026-10-25-report-score-consistency-chinese.md).

The section headings of a report are a fixed set. In another language they
come from a table (`report_display.HEADING_TRANSLATIONS`: the eleven languages
a topic is detected among, and Hindi), so a run in one of those makes no
`heading_translation` call; a language outside the table is still translated by
that one auxiliary call. Until 2026-11-19 every non-English run made it, and
when it failed the report was written and saved under the English headings.
Such a report is shown under the table's headings on the page, in the PDF and
in the decision card; the saved file and its Markdown download keep the English
ones. A resumed run asks for its headings again only when the earlier run
committed no agent output, because the headings are part of every agent's
checkpoint identity. Where a report is still shown under English headings (a
language the table lacks), the report tab says so in one line. The page and the
PDF also write the report's "GO/NO_GO" as "GO / NO-GO", a mode code the
report repeats ("Assessment mode: decision_support") as words ("decision
support", 决策支持), each reference entry's source type as a phrase ("Type:
Market report", 类型：市场报告) and a patent's title without Google Patents'
" - Google Patents"; a PDF exported before any of these rules is rebuilt once
on its next download (`ui/pdf_export.DISPLAY_MARK`, now `report-display:v56`).
In v7, citation codes in the report link to their matching reference entries
inside the PDF. In v8, a list that starts on the line directly after a sentence
is printed as a list, as the web report shows it, not run into the sentence.
In v9, a report that concludes DEFER or NO_GO gives its gated plan's first gate
as the first recommended step, or, without one, its route led by "If the
decision is to proceed, the preferred route is:".
In v10, PDF viewers are told the report's language and show its title.
In v11, Korean and German reports show localized scope sentences, mode
words and missing-evidence terms in the prose and decision-card quotes.
In v12, a route that declines to proceed appears directly as the first step
when a DEFER or NO_GO report has no gate. The summary skips sentences that
restate the approved success criteria.
In v13, Portuguese, Hindi, Russian and Arabic reports show localized scope
sentences, mode words and "not established", and French reports say
"à établir" for the last. The decision card reads conclusion lines in French,
Korean, Japanese, Russian, German and Spanish, and shows a GO limited to a
small pilot as a conditional GO. The summary finds the first step in French,
Korean, Hindi and German gated plans.
In v14, the summary finds the route in Russian and Arabic reports and the first
gate in a Russian gate table, and does not take their assessment-mode line for
a finding.
In v15, an exponent is written with "^": "10⁻³" is printed as "10^-3" and "10⁶"
as "10^6", where Chinese, Japanese and Korean PDFs had "103" and "106". The
topic in the page header is written the same way. List items, and those the
decision card quotes, have "·" when the embedded font has no "•".
In v16, a table's columns take the width their text needs: a column of source
codes is narrow, and a word is broken only when the longest words of all
columns do not fit side by side.
In v17, a line of a Chinese or Japanese report no longer starts with "，", "；",
"：", "！", "？", "》", "”" or "’": the mark stays at the end of the line before,
as "、", "。" and "）" did already. Of two marks together, such as "），", the
second can still start a line.
In v18, a heading is on the page where the text or table under it starts, and
moves to the next page when none of that fits below it.
In v19, the brief's step row is labelled by what it holds: "First thing to
settle" (先要确认的事) for a gated plan's first gate, "Preferred route"
(首选路线) for a labelled route without a conditional lead, and "First
recommended step" (建议的第一步) for anything else.
In v20, the first page says what the automated checks found: "Automated checks"
(自动检查), after the source counts, with the sentence the page has above its
tabs and, in brackets, the checks that found a conflict or flagged something.
In v21, a Chinese dash "——" stays as written when the embedded face has "—",
in the body, the decision card, the summary and the page header; a face
without it keeps the hyphen.
In v22, a report saved before the worker cut the writer's notes above the title
(#1151) is shown without them. The page, the Markdown download and the decision
card leave them out too; the saved file keeps them.
In v23, under the summary score, a run that was given an asset reads that the
score rates the technology in the topic, not the asset described for that run;
the scorer was never given the asset.
In v24, code with a character that Courier does not have, such as Chinese, is
set in the report's own face, in the text and in a code block; it was printed
as black boxes. Other code is still set in Courier.
In v25, a Russian report is set in an embedded font that has Cyrillic letters:
DejaVu Sans in the image (`fonts-dejavu-core`), Arial where the server is
Windows or macOS. Its headings and text were black boxes, in the first page's
summary too. Each font file is registered under a name of its own, so a
server that exports a Russian report and then a Chinese one draws each in its
own font.
In v26, an uploaded paper's synthetic placeholder DOI link is shown as a phrase
with no link, without the sentence explaining the placeholder identifier.
In v27, a patent dated 1 January whose note gives only that same publication
year, without the applicant sentence, shows the year alone: "Published: 2017."
or 发布：2017. The saved date is unchanged.
In v28, a market source whose type was only guessed from its address says so:
"Company-style page (unverified)" or 公司类网页（未核实）, not "Company disclosure".
In v29, when patent pages could not be read, the reference list says how many
failed and names their source ids.
In v30, the reference lines of a Traditional Chinese report are in Chinese
throughout: 發布, 存取, 類型, 可信度, 依據, 個人發明人 and the credibility notes.
In v31, a report shows which fields of an uploaded paper the uploader corrected,
below the references. The decision card reads more conditions on a GO, and the
brief names the route from a line such as "Preferred route: license it.".
In v32, the scorecard's first opportunity, shown when the report names no step,
is labelled "An opportunity on the scorecard" (评分卡列出的一个机会), not "First
recommended step".
In v33, the decision card reads a Traditional Chinese conclusion written with 啓,
絶, 証, 録 or 祇 like one written with 啟, 絕, 證, 錄 or 只.
In v34, the decision card reads a French condition on a GO ("sous réserve",
"à condition", "si", "limité à") as a conditional GO, as it already did for
English and Chinese conditions.
In v35, the brief removes empty brackets, including （）, and extra spaces left
by citations such as `([A1])`. The report keeps its citations.
In v36, the decision card reads more conditions on a GO as a conditional GO: in
English "on the condition that", "provided", "dependent on", "as long as", "in
principle" and "with three conditions", in French "s'il", "à la condition",
"pourvu que" and "dès que", and any of them after "but" or "mais".
In v36, the decision card reads a Spanish, Portuguese, Italian, German, French or
Russian conclusion that goes on with a condition, a reason or an "until", such as
"Decisión: DEFER, hasta que haya datos", or that is a plain sentence, such as "La
conclusión es DEFER". An "if" after the verdict still gives no conclusion.
In v36, when the decision card finds no conclusion it can read, it says no
clear conclusion was found rather than that the report has none.
In v36, when `quality_review.status` is `fallback`, the PDF's automated-checks
line appends the page's sentence stating that the reviewer did not complete and
the validated writer draft was delivered unchanged.
In v36, the brief takes a whole group of citations off in one piece, so that no
comma, semicolon or 、 stays between two codes: `([A1]; [P2])`, `[A1] and [P2]`,
`[A1], [P2]` and `（[A1]、[A2]）` leave the sentence as if it had no citation.
A mark that ends up right after an opening bracket or right before a closing one
goes with them. The report keeps its citations.
In v36, the brief finds the summary sentence, the route and the first gate of a
Traditional Chinese report, as it does in Simplified Chinese.
In v37, the brief reads gates labelled 门槛, フェーズ or ステージ and evidence
labelled 必要証拠. When only the gate label is bold, the first sentence after
it can supply the step. The summary skips sentences beginning with 本レポートは.
In v38, the brief skips more multilingual report openings and treats the Hindi
danda (।) as a sentence end. Genuine findings, including 评估结果显示, remain.
Source coverage is flagged in the automated-checks summary when any evidence
domain returned zero sources, even if no search failed.
In v39, a conclusion, a sentence after it or a condition of more than 600
characters is cut on the decision card at the last space in the final 60
characters and ends with "…". With no space there, as in Chinese, Japanese or a
long URL, it is cut at any character. Before, it stopped at the 600th character,
often in the middle of a word, and nothing showed that text was missing. The
report below the card has the whole text.
Also in v39, a bracket remark right after a bold gate label stays part of the label,
trailing dashes inside the bold label and leading colons, dashes or arrows
before the step are stripped, a label followed only by a bracket remark names no
step, and gates labelled Milestone, Meilenstein, Hito, Marco, Этап, المرحلة,
단계 or 里程碑 are recognized.
In v40, the brief skips summary sentences that count the report's own sources in
French ("Le corpus validé compte …") or Spanish ("Ninguna de las tres bases …"),
and Hindi lines that give the assessment mode or the decision owner. The French
route label "Itinéraire principal" and a Hindi label that ends with "।" are read
as labels.
In v41, the decision card finds the conclusion of a Hindi report and of a French
one that names the mode ("Conclusion de mode decision_support : GO"). "Encadré
par … conditions", "assorti de … conditions" and "bounded by … conditions" after
a GO make it conditional. A report that says GO in one place and a conditional GO
in another gets a conditional GO, with the sentence that has the condition.
In v42, a Hindi report shows the patent disclaimer line in Hindi in place of the
exact English sentence, on the page and in the PDF, while the saved report and
the reference list stay as written.
In v43, points numbered "(1) … (2) …" in the paragraph of a conclusion, or in
the one right below a conclusion line, are listed on the decision card. Before,
the card quoted at most two sentences there and left the rest out. Of the last
point it lists only the first sentence, because nothing shows where that point
ends. List entries on the card are worded as the report shows them ("GO /
NO-GO", not "GO/NO_GO") in every language, not only in Korean and German.
In v44, the note above the reference list that counts the patent pages that could
not be read is in the report's language for ten more languages (Spanish,
Portuguese, French, German, Italian, Japanese, Korean, Russian, Arabic and
Hindi). Any other language still gets the English one.
In v45, the automated-checks line counts the checks that do not cover the report
(two of them never read a Spanish one, for example) apart from those that could
not give a result: "2 of 5 checks found no problem; 1 could not give a result;
2 don't cover this report".
In v46, the brief passes over Spanish and Arabic lines that give the assessment
mode or the decision owner ("Modo de evaluación", "Propietario de la decisión",
"مالك القرار"). "Ruta de comercialización primaria" and "المسار التجاري الأساسي"
are read as route labels, and "البوابة 1" as a gate.
In v47, the brief no longer gives the reader's own input as the result: where its
summary sentence only repeats the asset or the decision ("The asset under
assessment is …", in six languages), it shows the first sentence of the summary
that carries a citation. Without one, the sentence stays.
In v49, simplified Chinese mode words drop a repeated bracketed copy (for example
"决策支持（决策支持）" becomes "决策支持"), while keeping brackets that add new
words.
In v50, the brief keeps a group of source IDs when the sentence needs it — after
`只有`, `仅有`, `僅有`, `来自`, `來自`, `根据`, `根據` or the English words `by`,
`from`, `in`, `per` or `see`, or directly before `的` — while dropping all other
source IDs as before.
In v51, the brief finds the first gate of a plan that names its gates with a letter
("Gate A", "게이트 A"), and reads "게이트" as a word for a gate.

In v52, the brief skips additional German, Portuguese, Russian and Chinese
opening lines (`Gegenstand dieser Bewertung ist`, `Die Bewertung stützt sich`,
`Modo de avaliação`, `Оценка построена`, `评估采用…模式`, `Entscheider:`,
`Ответственный за решение`, `Стоимость и сроки`), appends a named gate's
inline step when no evidence is listed, and recognizes `G1`/`G2` and italic
gate lines with Russian `Необходимые доказательства`.

In v53, the entries in the list of sources have their labels, kinds of source
and credibility in the report's language in Japanese, Korean, German, French,
Spanish, Italian, Portuguese, Russian, Arabic and Hindi too ("発行：2024-05-02 ·
アクセス：…"). The sentence that gives the reason stays English.

In v54, the brief skips English openings about a missing decision owner or
context (`No decision owner`, `No decision context`) and Japanese mode lines
(`評価は…モード`, with at most twelve characters between). Japanese decision-owner
labels (`意思決定主体`, `意思決定者`, `意思決定責任者`, `意思決定権者`, optionally
preceded by `責任ある` or `最終`) are skipped only when followed by a colon; a
sentence such as `意思決定者は最初に費用を確認するべきである。` stays. A gate table's
evidence column also accepts `必要なエビデンス` alongside `必要な証拠`.

In v55, when a run was asked for a conclusion and the report's can't be read, or
it names two that contradict each other, the brief chooses the first step as
under DEFER: the first gate, else the route after "If the decision is to
proceed, the preferred route is:".

In v56, the brief reads the French route names `route primaire`, `route principale`
and their forms with `de commercialisation`, also followed by `retenue` or
`recommandée`. A gate table's columns can be headed `Jalon` or `Porte`, and
`Élément probant requis`, `Preuve requise` or their plurals. In every language, a
list entry that is only a quotation, with at most source codes and a full stop
after it, is not the first step.

The PDF is what a reader passes on, so since 2026-11-21 it carries what the
page shows beside the report (`academic_agent/report_summary.py`). Its first
page has, after the decision card or the scope paragraph, a summary: the
overall score and its grade (the thresholds of result.js `band()`), the five
dimensions (the TRL row naming its whole level and, for a score between two
levels, where the decimal comes from), the source counts, what the automated
checks found (`academic_agent/report_checks.py`, the page's rules held to them
in Node; a check that could not run is never counted as passed, and a draft has
no such row), the decision context, and the brief's three lines (the report's
own summary sentence, the biggest risk, the first recommended step), found by the page's own rules ported to
`academic_agent/report_brief.py` and held to them in Node. A run with no score
gets one line saying why instead. When a run with a saved report has the
recorded state `failed`, the first page states that status in the report's
output language without naming a cause; its score and saved report remain
separate. `ui/pdf_export.FAILED_STATUS_MARK` makes an older ordinary cache
refresh once. The cached notice is kept only while the run reads as failed;
this matters because a run without a terminal record can read as failed before
its final status is written. Cancelled and timed-out reports do not receive the
failed notice, and a checkpoint-only draft keeps only its existing draft
notice. Every page has a header ("ACA · topic") and a
footer with the run's link on the deployment's public address (the og:url of
`web/index.html`), the day the report was made (UTC), the model and "Page X of
Y". Reference addresses are links on a line of their own, broken only after
"/", "-" or "?". The document's Title is "ACA assessment: topic", its Subject a
sentence, and the cache marks are in Keywords. The download is named
`ACA-<topic>-<date>.pdf`, with the topic's own letters in an RFC 5987
`filename*` and an ASCII `filename` beside it. A run that stopped with a draft
(see the draft tab) is exported the same way as `ACA-<topic>-<date>-draft.pdf`,
the page's draft notice first; the run page offers no button for it.

The checks write their reasons into the artifacts as English sentences, and
artifacts are never rewritten. The page says each recognised sentence again in
the interface language from its parts: the report-versus-scorecard finding (its
phrase, score and floor), the three reasons a numeric claim could not be
checked, the search layer's rejection notes in a failed run's diagnostics (the
title or locator is left as written), and domain names in the check panel. In
English every recognised sentence is shown word for word; a sentence the page
does not recognise is shown as written in either language, never guessed at.

If browser storage is denied, credentials can be held only in page memory and
preferences use safe defaults. Bookmark accepted run links. A failed persistent
logout returns to the gate without reloading stale credentials; clear site data
before reopening when prompted. This does not erase inaccessible storage, revoke
capability URLs, or stop work on the server.

Malformed saved BYOK requires explicit credential selection before any paid
request; a residual access code is not an automatic fallback payer. Logout waits
for run, resume and PDF acknowledgements, then clears old attachment/context.
Do not treat closing a tab or aborting a request as provider cancellation.

Access-code selection is document-local after its first read: another tab's
login/logout does not change an open page's payer or history identity. A new
document reads the latest persisted code. A late/candidate 401 cannot clear a
newer local choice; logout preserves a different shared selection and returns
to an explicit gate instead of reloading into it. This is not global logout;
revoke credentials server-side if all open documents must lose access.
Compare-before-remove is not a storage transaction. Forced refresh/close can
still lose a paid reply. Opt-in receipt lookup can recover retained acceptances,
but losing its tab-session key or denying storage still loses lookup ability.
See the [verified identity boundary](results-2026-09-08-browser-access-identity.md).

The first-party composer now writes a constant, credential-free tab-session
warning before analysis, resume or PDF extraction. Refresh after an unconfirmed
request blocks new paid submissions and exposes a persistent warning. Check
saved receipts/history or contact the operator before explicitly acknowledging the risk; the
button only unlocks new intent and never retries or cancels. BYOK history may
not contain a lost run; PDF results can now be found through retained receipts. Read-only
navigation still works. Denied storage is explicitly memory-only; closing the
session or clearing storage can remove the warning. The warning alone is not
server idempotency or a guarantee against duplicate charges. See the
[tested refresh/settlement boundary](results-2026-09-08-paid-refresh-warning.md).

A progress read failing or exceeding its 15-second deadline shows either no
confirmed observation or a stale last state, separate from the worker outcome.
Successful polling clears the warning; 404 stops polling, and the page then
says in place of the run that the assessment cannot be opened (deleted by its
owner, past the deployment's retention, or a link cut short), with links to
the samples and to the home page. Other read requests
do not acquire this deadline except receipt lookup's separately bounded GET;
browser suspension can delay timers. See the
[combined boundary contract](results-2026-09-08-client-boundary-combinations.md).

Each run writes its own `outputs/<run_id>/` directory. Files depend on how
far the run progressed; a missing report on an early failure is not a completed
assessment.

| Artifact | Meaning |
|---|---|
| `validated_sources.json` | Frozen source registry and scoring profile |
| `academic_evidence.json`, `patent_evidence.json`, `market_evidence.json` | Source-linked findings, claim types, confidence and limitations |
| `commercialization_report.md` | Delivered report |
| `commercialization_scores.json` | Scorecard after deterministic validation |
| `commercialization_report.pdf` | PDF export when generated; embedded font for Chinese, Japanese, Korean and Russian. The first page has the summary, every page a header and footer. For a decision-support run it opens with the decision-conclusion card, in the report's language, and its document information's Keywords carry `decision-card:v1`; an export cached without that mark, or without the current `report-display` mark, is rendered once more |
| `commercialization_draft.pdf` | PDF export of a stopped run's draft, when one was asked for |
| `reviewer_notes.md` | Review changes separate from the main report |
| `status.json`, `steps.jsonl`, `meta.json` | Progress, events and run metadata |
| `terminal.json` | Write-once terminal truth for API runs |
| `evidence_gap_shadow.json` | Optional zero-call gap audit; not new evidence |
| `retrieval_diagnostics.json` | Early retrieval failure diagnostics where applicable |

A source-collection failure exposes canonical query, candidate counts and
rejection reasons instead of silently inventing evidence. Pydantic and local
guardrails validate structure and source identities; advisory checks cannot
guarantee factual entailment.

No domain lists one document twice. Two sources with one address (host, path
and query string; `http` and `https`, a closing slash and a `#fragment` do not
count) or one DOI are the same document, and the first is kept. The check on
the analysts' answers refuses such a pair, and a retry cannot remove it,
because the sources are given to the analyst. Each search path checks this
itself (`duplicate source: ...` in the audit). A last check runs before the
sources reach the analysts, and leaves a `[Duplicate-Check]` row only when it
removed something.

The market stage lists a story once and spreads its slots over sites:
- **One copy of a story.** Two results are one story when they are the same article address on one site (a regional host, a tracking parameter), when one site republishes the other's document whole, or when they carry one headline and either their dates fall together or their excerpts share text. At least one of the two must then be a host that carries other parties' releases. A similar title alone merges nothing. Of two copies the one nearer the issuer is kept.
- **Two slots a site.** A third result from one site, counting a publisher's regional hosts as one site, is held back. It is listed only if no other site's result fills the slot.
- **Two slots an issuer.** A third release by one issuer is held back the same way, whichever hosts carry its releases. The issuer is read only from what a release states about itself: the stock symbol a carrier files it under and the name printed beside it, the symbol or name that opens the release after the wire's mark, the name it gives itself beside "the Company", and the research firm it credits. A company a release merely mentions is not its issuer, and a result that states no issuer is never held for one.
- **No encyclopedia entry.**

The retrieval audit records each of these as a rejection note (`duplicate
story`, `deferred (site share: ...)`, `deferred (issuer share: ...)`,
`encyclopedia entry is not market evidence`). The rules and what they change
on saved runs are in the
[offline result](results-2026-11-13-market-selection-offline.md), and the
issuer share in [its own](results-2026-11-17-market-issuer-share.md). That
result also records what was measured and left without a rule: a report
beside the release announcing it, a news item beside the release it reports,
and dates for pages whose metadata gives none.

`academia.edu` and its subdomains are treated as a paper-hosting site rather
than a university, so market search rejects them as `market host is blocked or
not approved`. On any site, a market result whose whole title matches one of
the run's academic sources (after removing one leading `[PDF]` or `(PDF)`,
ignoring case, punctuation and spacing, and keeping every script) is dropped
as `duplicates academic title`. Titles shorter than five words (or ten Han/kana
characters) are not compared, and this rule never compares market sources with
each other.

Web search returns market sources undated. After the relevance filter, each
accepted market source is read once for the publication date its own page
states in metadata. A home page is not read, and neither is a market report on
its publisher's own page: a landing page keeps its first date while its
forecast years move on. A report announced as a release on a press wire or a
syndicating host is read like any release. The date comes from JSON-LD, a publication `<meta>` tag, `itemprop`, or
a full date in the URL path. Up to eight pages are read at a time, and the step
stops waiting after 20 seconds; a page not read by then stays "n.d.". A
`[Page-Dates]` row in the retrieval audit lists the sources dated this way and
notes why each other one was not; retrieval health does not count it as a
lane. The rule was registered and tested before adoption; see the
[result](results-2026-10-22-market-page-dates-v1.md).

Patent web search returns one row per publication, so one invention can
arrive several times: filed in several offices, or published and then
granted. A patent row is rejected as a duplicate when either holds:
- it is the same publication as one already accepted, on any host;
- its title matches once publication numbers and the site name are removed, and the two numbers come from different offices or are an application and a grant.

Same-kind publications from one office stay separate, even with one title.
The audit names the publication that was kept. Titles that differ, such as
translations or retitled continuations, are not merged. See the
[result](results-2026-10-22-patent-family-v1.md).

Web search also returns patent rows without an applicant. Each accepted
web-search patent's Google Patents page is read once, first 256 KB only:
- **Named holder.** The current assignee becomes the row's publisher and joins the assignee list the patent analyst receives.
- **Inventor-owned patent.** The inventors are named instead, and never listed as a company.

The pages are read one after another, with a 20-second deadline for all of
them. After HTTP 403, 429 or 503 the rest are not asked for: the refused page
keeps its status code and the others are noted `not asked after a refusal`.
After any other failure the next page is read. A
`[Patent-Applicants]` audit row counts the pages asked for, lists the rows
named and says why the others were not. A page that was not read is noted as
`P1: no applicant found (unreadable); HTTP 429, retry after 120 s`: the status
code, `timeout`, `connection failed`, `DNS lookup failed`, `not HTML`, `too
many redirects`, `redirect without an address`, `address not allowed`,
`unusable reply`, or `no patent content` for HTML that names nobody and states
no date, such as a page that checks for a human visitor. The site's text,
headers and redirect address are never saved. Retrieval health counts these
pages as `Patent-Pages`. See the
[check](results-2026-10-22-patent-applicants-check.md).

A patent found with a title in another script, such as Chinese, shares no word
with the English topic. When patent places are still free after the web
searches, the pages of at most six such patents are read, with the same rules
and a 20-second deadline of their own, and the English title decides. The patent
is then listed with its number and that title. A `[Patent-Titles]` audit row
says how many pages were asked for, how many gave a title, and why the others
did not. The applicant and the dates come from the same read. After a refusal
here the applicants' pages are not asked for either.

A patent title found by web search can have too few words of the topic and
still hold its proper name, such as "Hyperloop". The names come from the way
the titles of the papers write them. Such a patent waits, and takes a place
that is still free at the end. A `[Patent-Names]` audit row lists the names and
the patents they added, and says which were duplicates or found no free place.

The PDF-domain market prelude shares the ordinary query path's previous/current
calendar-year window. This avoids stale hard-coded years, not stale results in
general. The report-audit detail tab displays individual coverage counts and
abstention reasons; missing or malformed detail is unreadable, not a clean
report. Its read-only validation neither repairs the artifact nor blocks report
access. The heuristic remains English-only even when the UI is Chinese.

Failed, cancelled and timed-out runs with a usable retrieval checkpoint may
resume from the longest contiguous verified prefix. The child snapshots the
parent before launch, binds input/evidence/configuration/task/pipeline identity,
and requires fresh credentials. It enters the same admission boundary as a new
run. Successful local checkpoint reuse is not exactly-once external billing.
Read [the recovery design](checkpoint-recovery.md) before changing this path.

API-launched workers apply bounded provider deadlines and disable hidden SDK
retries. Defaults reserve closeout time before the 30-minute watchdog (40
for a model known to run only in thinking mode):
150-second ordinary provider calls, a 240-second Reviewer window and a
60-second closeout reserve. Each node's deadline is also where an attempt it
has begun ends: a streamed answer still arriving there is cut at its first
chunk past it, and a review cut that way takes the reviewer's fallback (the
draft unreviewed, then scoring). On a model known to run only in thinking
mode the scorer's window is 300 seconds, so the Reviewer's deadline sits 390
seconds before the limit instead of 240. Direct CLI runs are
operator-controlled and do not inherit the API watchdog. UI and both run
endpoints distinguish terminal reason, stop method and elapsed time.

The worker writes every provider attempt to `steps.jsonl` as an `llm_attempt`
row with the agent, attempt number, outcome, duration and whether a retry
followed; `/api/runs/{run_id}/progress` returns them with the other steps.
Usage counts successful requests only, so a stage that lasts twice as long as
its answer is read from these rows, not from the request count. The provider
may still charge for a request that timed out or broke and was sent again, so
the cost of a run with such an attempt is a lower limit (`cost_complete` is
`false`, and the page says "at least"). An attempt the provider refused, for a
rate limit or a parameter, doesn't change that. Retry notices
go to stderr, which the API keeps as `process.log` in the run directory.
Each row's `call` counts the calls on that node; a guardrail retry is a new
call whose attempts start at 1 again.

A call the wrapper gave up on is the node's last. CrewAI runs a task again
when its agent raised, up to twice in a run, which used to turn a rejected
key into three requests and a connection that timed out every time into
fifteen attempts instead of five. Once a call has used up its attempts, has
no time left for another, was refused outright, or had its answer cut, the
node raises the same error without sending anything, and `process.log` says
`[llm] <node>: not asked again after <error>`.

An attempt whose `outcome` is `refused` is an answer the model declined
(Anthropic's stop reason `refusal`, which still arrives with HTTP 200). Any
partial text is discarded and nothing from the provider's refusal is shown or
stored. The node fails at once after one request without retrying, for both
streamed and plain calls, and the run fails as `provider_content_blocked`.
The exception is the reviewer, whose failure delivers the writer's validated
draft unreviewed, as any other reviewer failure does.

An answer with no text is asked for again by the wrapper, at once and on the
same connection: a streamed node asks up to three times in all, inside its
five attempts. Each such attempt's `outcome` is `empty`, and a node that
never gets text fails the run as `provider_empty_answer` (before, CrewAI ran
the node again on its own, the attempts were recorded as `returned`, and the
run failed as `unknown`). An empty answer that was cut at the output limit is
a `cut`, which is the more exact name. A plain call returns an empty answer
as it always did.

A rate limit (429) is waited out. A streamed node, which every crew node
is, waits the seconds the provider's `retry-after` header gives (Anthropic
sends one; at most 60 are honoured) or, without a figure, 15, 30, 60 and 60
seconds before its second to fifth attempts, then asks again on the same
connection. The attempt row's `outcome` is `rate_limited` and `process.log`
says `[llm] <node>: rate limited on attempt N/5; asking again in Ns`. The
waits come out of the run's time: a run without room for one stops with the
rate limit as its cause. A 429 that waiting does not cure is not waited
for: a model's free quota used up, a budget exhausted, a bill overdue, a
product not bought (Model Studio's `Free allocated quota exceeded`,
`BudgetLimitExceeded`, `...BillOverdue`, `Arrearage`,
`CommodityNotPurchased`). A plain call, which the paper extractor makes
inside a web request, does not wait either. No model call in the saved runs
was ever rate-limited, so these rules are the providers' documented ones
and have not met a real refusal.

An attempt whose `outcome` is `cut` is an answer the provider ended at its
output limit (stop reason `length`, or `max_tokens` on Anthropic; DeepSeek's
own API does not deliver the reason for a streamed answer, and there a cut
is an answer that used every output token its request allowed). What
arrived is not used: the node fails at once and is not asked again, because
the same prompt at the same limit is cut at the same place, and the run
fails as `provider_output_limit`. The exception is the reviewer, whose
failure delivers the writer's validated draft unreviewed, as any other
reviewer failure does. Anthropic, DeepSeek and Model Studio requests name
output budgets of 64,000 tokens for streamed calls and 16,000 for plain calls
(`llm_config`). A model that refuses a budget and names a smaller limit is
asked again at that limit; later calls of the same model at the same endpoint
remember the ceiling without raising a smaller request. OpenAI requests keep
the model's default. These are request budgets, not model maxima.

In a 2026-12-09 Singapore comparison, streamed `deepseek-v4.1-flash` with
thinking disabled returned 8,192 output tokens and `length` when `max_tokens`
was omitted; the same prompt with `max_tokens=64000` returned 46,815 and
`stop`. The documented default is 393,216. This supports the explicit streamed
budget on that path; it does not measure the full maximum, the plain-call
budget or other models. A later short-prompt request naming
`max_tokens=1000000` was accepted and returned two output tokens with
`stop`; it supplied no range refusal or generated-output ceiling. See the
[request records and measurement limits](model-studio-output-budget.md).

Every crew node streams its answer. The first run with attempt rows
(2026-11-09) showed 72% of its wall time in requests that had stopped
delivering (302, 312 and 160 seconds) while the identical retries returned in
27 to 95 seconds. With streaming the SDK timeout bounds the wait for one chunk,
sixty seconds, so a dead connection is found in a minute; the usage record is
unchanged because CrewAI asks for it in the final chunk. The paper extractor,
which runs inline in the API process, keeps the plain request. Benchmark units
keep the same per-attempt record in `meta.json` under `llm_attempts`.

Before a transport retry the wrapper rebuilds the provider's SDK client, so
the resend opens a new connection rather than reusing the pool that held the
connection which had just failed. The first production run on streamed calls
(2026-11-09) had three nodes fail the same way: a cut stream, then a retry
that failed in 15–18 seconds with a connection error, then success. The
retry notice says `on a new connection` when the rebuild happened; a
provider that cannot rebuild keeps its client and retries anyway, with a
`the connection pool is kept` notice. A streamed node may make five
attempts where a plain one makes three, since a failed streamed attempt
costs about a minute instead of a whole window; each attempt still needs
its backoff plus a full window before the stage deadline, so the extra
attempts never extend a run.

The worker records when each stage began (`stage_timings` in `status.json`).
Both run endpoints return each stage's duration: until the next stage began,
until the terminal record's end, or so far (`active`) while the run is going.
Scoring's duration includes report finalization. The run header shows them
folded under "Stage timing"; the live stage list shows them per row. Runs
started before this field have none.

A running run also carries `eta`: a range, not one figure, built stage by
stage from earlier runs (`api/eta.py`). For each stage still ahead it takes
that stage's newest ten times, whatever model ran them. A stage's time counts
whenever a run finished that stage, whatever became of the run afterwards: a
run that failed or timed out lends every stage it got through, not the one it
stopped in, and a resume lends only the stages it ran itself. A stage seen
once or twice is widened, its fastest time divided and its slowest multiplied
by 1.5 for one time and 1.25 for two, and is named in `few_sample_stages`;
the header then says few runs here have finished those steps and the range
was widened.

`low_seconds` starts with the fastest times added up, `high_seconds` the
slowest, less the time spent in the current stage. Those fastest times
can come from different runs. Take the newest ten runs that finished
every remaining stage themselves. With at least three, the low end is at
least the fastest of their sums, less time in the current stage. Count
the later stages alone the same way, with their own three-run minimum
and no time taken off. This second floor applies from the start. The
high end still caps the low end. Its ceiling is the longest whole time
among runs supplying the individual stage times. Runs used only for a
floor count in `basis_runs` without raising that ceiling.

Within a stage neither end rises. A run slower at its stage than the
slowest (widened) time is `overdue`. The header says the remaining time
for the current stage cannot be estimated and names the later stages
the range covers (during review, scoring alone). Only the floor for
later stages still applies. A resumed run has no estimate during its
first stage. Until its worker has read the checkpoints, an estimate
would be for a whole run. The estimate also stops as soon as the worker
writes "Done" or "Error", even before the run is read as ended. The
newest 200 ended runs are read and cached for ten minutes. `eta` is
`null` when a stage ahead has no time on record.

The estimate does not depend on the run's model. Models differ by most of a
run's time, so the range is wider than one model's would be, and a model
slower than the recent runs can run past its slow end; the header's tooltip
says so. From 2026-11-27 to 2026-11-28 (#512) each stage went by the run's own
model first and by other models only where it had none, and the line said
which steps did. The deployment's model is changed often as free allowances
run out, and every change began that model's estimate again, so the user
asked on 2026-11-28 that a change of model not move it.

Before #512 the range was whole completed runs of the same model, with other
models' standing in below three, and only the runs whose current stage had
lasted at least as long as this one's were asked about the rest. A run of
2026-11-27 on a model with three runs on record (one completed, one failed in
scoring, one a resume) was told 1-16 minutes and 11-16 twenty seconds later,
then 7-8 and 5-6 with fourteen minutes still to go, all "going by runs on
other models". `tests/test_eta_replay.py` replays that run through the
current code.

The owner's live progress header separately shows the current stage and this
worker's configured time limit. The API reports the seconds left in the
current launch's watchdog window, including for a resumed run. The page
counts down between successful reads and waits for the server to confirm
the outcome when the window reaches zero. If a progress read fails, the
header keeps the known limit and labels the last confirmed stage. The countdown
and historical estimate return after a successful read. In the last fifth of the window
(up to five minutes), the page describes any recorded writer or reviewer
checkpoint, saved sources, or recovery information available at that point.
A readable checkpoint can supply a draft after a timeout. When the slowest
end of the estimate is more than the time left before the limit, the limit
line adds that, going by past runs, this run may come close to the limit; the
limit itself, the review reserve and the call windows are unchanged by it.

Once the review has begun, the writer's saved report is listed as the
artifact `draft` of the running run (`runs.draft_in_review`), and the
reviewer's once scoring has begun (`draft_stage`). The run page offers it
under the stage list, closed, as "Read the draft now (in review, not scored)"
("先读草稿（审查中、未评分）"), or "(reviewed, not scored)" during scoring. A
run scoring the writer's text, because the review left no revised version,
says "(not reviewed, not scored)" ("先读草稿（未经审查、未评分）"): on
2026-11-28 the run's time budget refused the review (0:00) after a writer
call of almost fifteen minutes, and the fold said the review was going on.
It is read only when opened, and a notice above the text says the review may
still change it, nothing is scored, and it is not the assessment's
conclusion. Before the review it is not offered: until then the writer has
not finished. A running run's draft has no PDF, since an export is cached for
good and this text changes when the review returns; the PDF of a draft is for
a run that stopped without a report.

`/health` carries `run_minutes`, the fastest and slowest
whole run of the newest ten in minutes with their count, which is the
sentence the landing and the sign-in card show about how long a run takes
(nothing is shown with fewer than three). Before 2026-11-19 the estimate was
one median over the last thirty completed runs of any model, and the pages
said "6 to 15 minutes": a run on 2026-11-18 was told "about 7 min" and took
24 min 40 s. When a run the page watched finishes in a background tab, the tab
title changes; a browser notification is added only if the user opted in
from the run header.

Usage snapshots only increase. `complete`, `lower_bound` and `unavailable`
are different accounting facts; an interrupted in-flight call can have spend
that no local counter captured. Cost uses a known price basis or stays
unpriced, rather than showing an unknown model as free. Operators may set
`LLM_PRICE_PER_MTOK=input:output[:cache_read]` in USD per million tokens;
this is an estimate, not an invoice. The rate is not per model: it replaces
the table for every model a worker prices, and a run on a visitor's own key
inherits it too (the variable is not among those `BYOKCredentials.as_env`
scrubs), so a visitor on another model would be priced at it. To price the
deployment's own model, add its row to `token_usage._PRICING` with its date
and source instead. A model with no price shows "no cost shown, as no unit
price is on record yet for …" on the run page, and points a reader who paid
with their own key to their provider's console. See
[runtime terminal integrity](runtime-terminal-integrity.md).

Crew usage payloads explicitly identify `accounting_scope=crew_nodes`, excluded
stages and `end_to_end_cost_complete=false`. Planning, translation, inline PDF
extraction and source retrieval are not collected here; exclusion is not proof
that a stage executed or was free. The browser displays this scope even when
the recorded nodes are fully priced; old payloads say the scope was not recorded.
Malformed/negative/nonfinite rate overrides retain the existing table fallback
but emit `invalid_price_override` without echoing configuration values. Overflow
or an entirely unpriced collection is unknown, never zero. Temporal completion
remains independent of scope and price validity. See the
[cost and benchmark contract](results-2026-09-10-cost-scope-and-benchmark-identity.md).

New runs and inline PDF operations also expose a separate `auxiliary_usage`
observation for planning/translation and extraction. It is not added to Crew
totals. Historical absence, failed storage and unknown usage stay explicit;
PDF SDK observations cannot count hidden retries or establish complete spend.
An attached PDF's prior extraction is `reference_only`, not a fresh charge in
each assessment or recovery child. Repeated receipt lookup/replay is read-only.
Estimates use the versioned model price table, not operator price overrides or
an invoice; full end-to-end completeness remains false. See the
[auxiliary accounting contract and limits](results-2026-09-27-auxiliary-llm-accounting.md).

The status/progress read projection isolates malformed reliability summaries
through `audit_metadata_unreadable`: the affected panel row says it cannot be
read, while a valid committed outcome and saved report remain available.
Absent historical fields remain distinct from a corrupt summary. This does
not rewrite artifacts or validate every nested schema; see the
[exact read contract](results-2026-09-05-nested-audit-metadata-integrity.md).

Likewise, `runtime_metadata_unreadable` identifies unreadable selected usage,
accounting, checkpoint or recovery summaries in the run header. Bad usage
shows unavailable, not a zero bill; readable usage with bad accounting is only
a lower bound. A malformed recovery list cannot be counted as reused stages
or used to display Resume. This does not repair storage or establish actual
recovery eligibility; see the [runtime-summary contract](results-2026-09-05-runtime-summary-read-integrity.md).

## Deploying publicly

Configure access control **before** exposing provider-funded POST routes.
Both an assessment and PDF extraction consume paid capacity.

```dotenv
ACCESS_CODE=replace-with-a-long-random-secret
API_DAILY_PAID_OPERATION_CAP=3
API_RATE_LIMIT_PER_MINUTE=300
RUN_RETENTION_DAYS=30
```

These are example policy values, not a cost/SLO guarantee.

- `ACCESS_CODES` supports multiple comma-separated codes;
- `API_RATE_LIMIT_PER_MINUTE` (default 300, 0 disables) bounds requests per
  client: per validated code or account, else per address. A request the
  access gate refuses is counted against the address like any other, so a
  wrong code or a missing sign-in is answered 401 while the address has
  budget and 429 after. `/health` and the
  page's own files (`/static/` and the documents that load them) are not
  counted: a page is seventeen modules confirmed with the server on every
  load, and one refused module leaves a visitor with a page that never ran
  its script.
- `ACCOUNTS_DB` turns on email-and-password accounts (next section);
- `FORWARDED_ALLOW_IPS=*` behind the platform proxy, so rate limits and
  sign-in lockout see the visitor's address rather than the proxy's;
  `ACCESS_CODE_ADMIN` additionally sees combined code-owned history.
  Histories are partitioned by hashed owner tags, not separate deployments.
- `API_DAILY_PAID_OPERATION_CAP` is per validated code and UTC day, including
  admin. A PDF followed by an assessment consumes two units. BYOK is exempt
  from operator-funded daily quota but not host capacity. Zero disables the
  cap; legacy `API_DAILY_RUN_CAP` is a fallback when the new name is unset.
  A run is charged when it is admitted and stays charged if its worker fails
  later, with three exceptions. A launch that never started a worker is
  refunded. So is a run that failed because the model provider could not be
  reached (a connection error, or a request the transport cut), since nothing
  in the request caused it and nothing the requester does would fix it: the
  unit is given back when the exited worker is reaped, at most three times a
  UTC day for each owner, because the run still spent what its earlier stages
  cost. A run's own reads (`GET /api/runs/{id}` and its `/progress`) reap its
  worker once it has exited and before they answer, as `/health` already
  did, so the first read that says `failed` already says whether the unit
  came back; until 2026-11-20 a page open through such a run read the charge
  in the moment between the exit and the reap and kept it. The same refund
  applies to an account's own daily allowance. The third is a run that a
  restart of the server stopped. When the server starts, before it answers
  anything, it gives back each run that was charged today (UTC), started
  before the server did, has no record of its end, and has no worker any
  more. A worker holds a lock on `.worker` in its run directory for as long
  as it works, from before it loads its libraries, so a run that another
  process still has is left alone, and so is one that was stopped even before
  the lock, or that began under a version without it. A worker that fails by
  itself removes the file, so its run is not taken for a stopped one. The limit is also three a UTC day for
  each owner, counted apart from the unreachable provider's and from the
  charges saved with the runs, so another restart neither starts it over nor
  gives a run back twice. If a record can't be read or written, the charge
  stays and the server starts all the same. Every other failure stays
  charged. Each run records which applied (`daily_charge`
  on its status, with `daily_charge_reason` of `launch_failed`,
  `provider_unreachable` or `server_restart` for a refund), and a failed run's page says whether
  it counted, why not when it did not, and that resuming uses another unit.
  The unreachable provider's three-a-day count lives in memory, so a restart
  resets it. A provider request the transport cut ("Request timed out.") is reported as
  `provider_unreachable`, not as the run's time limit, and a run that ran out
  of attempts records the transport error that used them up. A model call the
  run's own time budget refused before sending it (less time left than the
  window one attempt is planned for) is `run_time_limit` and stays charged;
  until 2026-11-27 it read as `unknown`, "The analysis failed". So is a
  writer, evidence or scoring call the budget cut at its node's deadline while
  it was still streaming (since 2026-11-28; before, such a call ran on until
  the watchdog ended the run as a timeout, which was charged too).
- `PLAN_PREVIEW_DAILY_LIMIT` (default 20, 0 disables) caps `POST /api/plan`
  per code or account and UTC day. A preview is one planner call and does not
  use a paid operation. The browser shows the reading before a code-funded
  run, and before an account's run; the confirmed or edited plan goes into
  the RunSpec as `search_plan`, and the worker searches it instead of
  planning again. The count lives in memory, so a restart resets it. A
  request that carries a complete key set is planned on that set's model key
  and can be billed to nobody else; an account must send one. When the model
  gives no answer, or no usable `SEARCH_TOPIC` line (a non-Latin script
  counts as unusable), the reply says `planned: false`, and the page says the
  search could not be previewed instead of showing the topic as typed. A
  confirmed plan with any phrase in a non-Latin script is not searched
  either: the worker stops as above. The page refuses such a search phrase
  before starting the run, as it refuses one under 3 characters.
  While the reading is awaited the panel counts the seconds against the
  usual 60 s at most (`run.js` `PLAN_WAIT_USUAL_SECONDS`; nothing records a
  preview's time, so the bound is from previews seen on production, 2 s to
  60 s, and the planner call's own wait: 60 s for a model that doesn't
  think, and 120 s for a Claude model or one that thinks).
  Past it, the panel says
  the topic is still being read and offers Cancel, which aborts the browser's
  request and leaves "Start without a preview". It does not stop the
  server: the endpoint is synchronous, its model call runs on in a worker
  thread to its answer, on whichever key it was made, and the preview's
  daily count was taken before the call. No daily run is used either way.
  The reply also carries `run_eta`, the running run's `eta` (under
  "Artifacts and recovery") for a run with every stage ahead
  (`eta.for_new_run`), and `time_limit_seconds`, the limit a run
  on the same keys would get (`runs.time_limit_for`; a thinking-only model
  the preview has just met gets its longer limit). The page puts both beside
  the start button, with the day's run it uses and GET `/api/quota`'s count of
  what is left, read again as the preview starts; an account's run counts on
  its own keys too, and the line says so.
- Counts are atomically persisted in
  `outputs/.paid-operation-ledger.json`; restart does not reset that day's
  budget. Unreadable accounting fails closed before paid work.
- `API_MAX_CONCURRENT` bounds the shared run/PDF pool (default two).
  `API_BYOK_MAX_CONCURRENT` bounds the BYOK share and normally reserves a
  slot for code holders. Inspect `/health` for the actual configured values.
- HTTP rate limits are separate from paid-operation counts. Arbitrary code
  text and raw forwarded headers are not trusted bucket identities; proxy
  trust must be configured at the ASGI/deployment boundary.
- Leaving all access-code variables unset disables the gate for local use.
  It is not a safe default for an operator-funded public demo.
- `GET /api/samples`, `GET /api/samples/{slug}` and its `/scores`,
  `/decision` and `/result` reads stay open on a gated deployment. They serve only the allowlisted files under `examples/`, read
  no deployment state and spend nothing; other methods on those paths are gated.

### Privacy and terms page

`/privacy` is served without credentials and says, in English and Chinese,
what a deployment stores (account email and password hash, assessments for the
retention period, extracted paper summaries, 24-hour receipts), what it never
stores (visitors' API keys), who else receives a topic (the chosen model and
search providers, the public literature and patent services), that a run link
is a read capability, and the terms of use. Every statement describes what the
code does; `tests/test_privacy_page.py` ties the stated periods and provider
names to the constants they come from, so a behaviour change that the page
does not follow fails a test. The retention period and the contact line are
read from `GET /api/site` (`RUN_RETENTION_DAYS`, `OPERATOR_CONTACT`), because
they belong to the deployment, not the page. Set `OPERATOR_CONTACT` on a
public deployment.

### Accounts

Setting `ACCOUNTS_DB` to a file path (on persistent storage; on Railway, under
the mounted volume) enables sign-up and sign-in at `/api/auth/*` and a sign-in
form on the gate. An account is an identity and a history scope: its runs,
uploads and receipts are tagged `user:<id>` and listed only to it, and it
pays for every paid operation with its own LLM and search keys.

Those keys are saved with the account. `PUT /api/auth/keys` takes the same
body as the key check and keeps it as one sealed record per account
(`api/account_keys.py`): the provider, the model and both keys are inside a
Fernet token, and the account database holds nothing readable about them.
A paid request from an account that brings no keys runs on the saved ones,
exactly as if it had carried them; keys in a request win and save nothing.
`GET /api/auth/keys` says whether keys are saved, which provider and model,
and the last four characters of each key, never a key; `DELETE` removes
them. Deleting the account removes them too, and restoring the account
database from a backup clears them, as it clears sessions.

The secret that opens the records is `ACCOUNT_KEYS_SECRET` where it is set
(any text; on Railway, a service variable). Where it is not, a random
secret is written once to `<ACCOUNTS_DB>.keys-secret`, beside the database.
That file is not part of a backup, so a copy of the database alone opens
nothing, but whoever holds the volume holds both; setting the variable
keeps the secret off the volume. If the secret is lost or changed, saved
keys cannot be opened: they read as not saved, each account is asked for
its keys once, and saving replaces the record. Changing from the file to
the variable has that effect, once.

Until 2026-11-15 an account's keys lived in the browser only: in the tab's
session storage, then for a few hours optionally in its local storage
(#407, #408). Each made the keys a property of one browser, and an account
was asked for them again elsewhere, after signing out, or when the browser
cleared its data. The page still offers that as a choice: with "Save these
keys to my account" unticked, the keys stay in the tab and travel with each
request, nothing is saved, and keys saved earlier are removed. A device
where the box was unticked opens the form unticked from then on (a mark in
local storage that holds no key).

A signed-in request with no keys, from an account that has saved none, is
refused with `byok_required`, never billed to the deployment. The daily
operator quota does not apply to accounts, because it meters the
deployment's key. A plan preview does apply: it is made on the account's
model key, saved or sent, and the page says so.

The one exception is the operator's own account. An address named in
`ACCOUNTS_ADMIN_EMAILS` may start runs, uploads and previews without keys
when the deployment has a model key and a search key of its own: the
operation runs on those keys, is counted against the deployment's daily cap
(`API_DAILY_PAID_OPERATION_CAP`, per owner) and the account's own caps, and
is tagged to the account as any account run is. The run records that the
deployment paid (`.funded` beside `.owner`), so a failure is worded for the
operator rather than for a key the visitor brought. `ACCOUNTS_ADMIN_FUNDED=0`
turns this off; the sign-in configuration reports it as `admin_funded`, and
the page stops asking an administrator for keys when it is on and shows them
the plan preview on the deployment's key, as it does a code holder. Keys an
administrator saves anyway are used instead, as for any account.

Setting `ACCOUNT_TOKENS=1` turns on programmatic access tokens for accounts
(off by default; read on demand, not at import). A signed-in browser session
for an account that has its own saved API keys can create up to 10 tokens with
`POST /api/auth/tokens` (re-checking the account's password; an account with no
usable saved keys answers 409 `no_saved_keys`), list them with
`GET /api/auth/tokens` without secrets, and revoke one with
`DELETE /api/auth/tokens/{id}`. Each token carries the
`aca_` prefix and at least 32 random bytes, is returned once at creation, and
is stored only as a SHA-256 hash; an `aca_` bearer value is never checked as a
session and a session is never checked as a token. Every `/api/` request
carrying a token is checked before routing against a fixed allowlist (`read`:
`GET /api/runs`, `GET /api/runs/{run_id}` and subpaths, `GET /api/quota`,
`GET /api/receipts`; `run`: those plus `POST /api/plan`, `POST /api/runs`,
`POST /api/runs/{run_id}/resume`, `DELETE /api/runs/{run_id}?intent=cancel`;
public `/api/samples*` and `/api/site` remain open; anything else answers 403
`token_not_allowed`, and an invalid/expired/revoked token answers 401
`token_invalid` wherever a sign-in is required). A token runs only on the
account's saved or supplied keys, never inherits administrator rights or
operator funding, never spends free-trial runs, and is revoked whenever the
password is changed or reset, the email address is changed, the account is
disabled or deleted, or the account database is restored from a backup.

A token can have a daily limit of its own, so that a script with a mistake in
a loop can't use the whole day: `daily_limit` in `POST /api/auth/tokens`, a
whole number from 1 and not above `API_ACCOUNT_DAILY_CAP` (422
`invalid_token_input`; any number when that cap is off). Left out, the token
has none, like every token made before the setting existed. Each run that the
token starts or resumes counts for it and for the account, in one write of
the paid-operation ledger, where the token's key is `token:<id>`. The
account's allowance is checked first (`account_daily_quota_exceeded`), then
the token's (429 `token_daily_limit`, until 00:00 UTC). Previews don't count.
A run that is given back to the account's day is given back to the token's
too: `.daily_charge` in the run's directory keeps the token's number for that.
`GET /api/quota`, asked with such a token, adds `token` with its `limit`,
`used` and `remaining`. The limit also holds with `API_ACCOUNT_DAILY_CAP=0`,
and the account's three numbers are then `null` beside it; such a run's
`daily_charge` says `charged`, as it used one of the token's.

Setting `ACCOUNT_WEBHOOKS=1` lets an account give one address that is told when
a run of its ends (off by default; read on demand). It needs `PUBLIC_URL`, which
the link in the request is built on. `PUT /api/auth/webhook` takes the address
and the account's password, in a signed-in session of an account with a verified
email address (403 `email_unverified`), and answers with the signing secret,
once; a second `PUT` replaces both. `GET` gives the address and when it was last
tried with what result, and `DELETE` removes it. An access token may call none
of them. The secret is sealed like saved keys, so a changed
`ACCOUNT_KEYS_SECRET` means nothing is sent until the address is saved again.
The address goes wherever the account's access tokens go.

A run that completed, failed, was cancelled, reached its time limit
(`timeout`) or was stopped by a restart of the server (`failed`) is sent as:

```json
{
  "type": "assessment.ended",
  "timestamp": "2026-12-31T08:00:00Z",
  "data": {
    "run_id": "<the run's ID>",
    "state": "completed",
    "result_url": "https://<the site>/api/runs/<the run's ID>/result"
  }
}
```

`timestamp` is when the run ended. A run that a restart stopped, or whose worker
was killed, left no such time: it is then when the server started again or
noticed. The signature follows
[Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md):
`webhook-id` is the run's ID and stays the same for every try, `webhook-timestamp`
is the time of the try in seconds, and `webhook-signature` is `v1,` and the
base64 of the HMAC-SHA256 of `{id}.{timestamp}.{body}`. Its key is the 32 bytes
behind `whsec_`, decoded from base64. Anyone with a run's ID can read the run, so
whoever runs the address can read the report.

An answer from 200 to 299 means received; its body isn't read. Otherwise there
are at most three tries: at once, at least 1 minute later, and at least 10
minutes after that, each with 10 seconds in all. The count is in the run's
directory (`.webhook`), so a restart doesn't begin again. A run that ended more
than a day ago, or before the address was saved, is not sent. An address that is
removed or replaced gets no further tries, and the new one isn't told about
earlier runs. The maintenance loop starts a round every 30 seconds unless one is
still going, and a round sends at most five requests at once. Tries that failed
are logged as warnings, with the account's number, the run and the result.

The server calls an address that a user typed in, so these rules are checked
when it is saved (422 `webhook_address_refused`) and again before every try:
`https`, port 443, no user name or password, at most 500 characters, and every
IPv4 address its name leads to is public. IPv6 isn't used. The request goes to
an address that was checked, the certificate has to be valid for the name, and
redirects are not followed.

A deployment may also pay for a newcomer's first assessment. Since sign-up
opened, an account has had to bring a model key and a search key from two
other services before its first run; `ACCOUNTS_TRIAL_RUNS` (0 by default,
which is off) is how many assessments each verified account may start
without keys, on the same path an administrator's runs take: the
deployment's keys, the deployment's and the account's daily caps, the run
tagged to the account and marked `.funded`. What bounds the bill is
`ACCOUNTS_TRIAL_DAILY` (default 20; 0 turns it off): trial assessments the
deployment starts in one UTC day across all accounts. An address is cheap
to make, the sign-up caps bound how many are made, and this bounds what
they can spend; when the day's number is used the refusal is 429
`trial_daily_exhausted` and the account's own trial is untouched. The
counts live in the account database (`users.trial_used`, `trial_days`), so
they survive a restart and go with a deleted account.

A trial covers a new assessment only. A resume or a PDF upload is refused
without keys as before (`byok_required`), and so is every assessment after
the account's number: the refusal a spent trial earns is the one every
account got before trials existed. A run on the account's own keys spends
no trial, and an administrator the deployment funds spends none. The
address must be proven first. A trial is given back when no worker started
(any refusal or launch failure), and, with the day's unit, when the run
failed because the model provider could not be reached or was stopped by a
restart of the server; the run directory's
`.trial` marker records whose it was and that it was released, so it is
given back once. Those two cases ride on the daily-unit refunds and their
three-a-day bounds, so a deployment with both daily caps at 0 does not give
a trial back for it. A trial that failed for any other reason is spent, and
resuming it needs keys. Sign-in answers carry `trial_runs_left`, the
sign-in configuration `trial_runs`; the page then does not put the keys
card in front of a newcomer and says how many free assessments are left.

Accounts and access codes coexist. A valid `X-Access-Code` header takes
precedence over a session token, keeps its operator billing and its own
history scope, and nothing changes for code holders. With accounts enabled an
anonymous visitor must sign in or present a code; the key-only path that an
ungated or code-gated deployment offers is closed, since keys alone are no
longer an identity. `ACCOUNTS_SIGNUP` is `open`, `invite` (registration
needs `ACCOUNTS_INVITE_CODE`) or `closed` (existing accounts keep working).
In any mode, one source address may create `ACCOUNTS_SIGNUPS_PER_HOUR`
accounts an hour (default 5) and the deployment `ACCOUNTS_SIGNUPS_PER_DAY` a
day (default 100); a refusal is 429 `signup_throttled`. Accounts actually
created are counted, not attempts; 0 turns a cap off. These are what stands
between an open sign-up and a table full of addresses: an address is proven
only after the account exists (see [Email verification](#email-verification)).
Keep `ACCOUNTS_INVITE_CODE` set even in `open` mode: it is still what an
address on the admin list needs to register.
Whenever the sign-up form asks for an invite code it says who gives codes
out: `OPERATOR_CONTACT` if it is set, as a mail link when it is an address,
and otherwise "ask whoever shared this link". The contact travels with the
configuration the gate already receives, so the form makes no extra request.
`ACCOUNTS_ADMIN_EMAILS` names accounts that see every owner's history,
labelled by email or code; it is read per request, so it can change without a
migration. Registration verifies an email only where the deployment sends
mail, so an address on the admin list
can be registered only with the invite code, in every mode: set the code and
register the operator's own address before opening sign-up, or whoever types
that address first becomes the administrator. Passwords are hashed with
scrypt; session tokens are stored as SHA-256 and expire after 30 days. Eight
failed sign-ins lock that email for that source address for fifteen minutes,
and fifty from anywhere lock the email itself, so a stranger cannot lock a
user out by guessing at their address while a guesser who rotates addresses
is still stopped. The source address is what the ASGI server reports after
its proxy-trust decision: behind Railway's proxy set `FORWARDED_ALLOW_IPS=*`
in the service environment, or every visitor shares one address, one lockout
and one rate-limit bucket. A signed-in account can change its password
(`POST /api/auth/password`; every other session ends) and delete itself
(`POST /api/auth/delete-account`), which removes its assessments, uploaded
papers and receipts before the account row and cannot be undone; both ask for
the password again, and a wrong one counts toward the same lockout as a
sign-in. A run that is still going must be cancelled before the account can
be deleted. Before that, "Download all my assessments" in the same panel gives
a copy (below). With mail set up (below), a forgotten password is reset from the
sign-in screen by a link sent to the account's address. Without mail, a
person who forgets their password asks the operator, who resets it
from the console (below) or runs
`python -m api.account_admin reset-password <email>` in the service's own
shell (on Railway, a shell in the running service such as `railway ssh`).
Either way it sets a random password, shows it once, ends every session of
the account and clears its sign-in lockout. Without mail, registration
verifies no email, so the operator is the check that the person asking owns
the account: send the new password to the account's own address. With mail,
verification and the self-service reset (both below) cover this; without
it, `invite` mode is the safer default for a public URL.

#### Downloading all of an account's reports

`GET /api/auth/export` answers a signed-in account with one ZIP file
(`api/account_export.py`); the Account panel offers it as "Download all my
assessments", and again beside the deletion. An access code, or keys without
an account, get 404 or 401. The file has:

- `index.json`: every run of the account, oldest first, with its topic, date
  (UTC), language and state, and the name of its folder and the files in it;
- a folder for each stopped run that has a report, named from the date and the
  topic, such as `2026-12-25-Solid-state-electrolytes`, with `report.md` (the
  text of the page's Markdown download), `scores.json` and `sources.json` (the
  validated sources). `missing` in the index names those the run did not write.

`sources.json` is the saved file. For a run with an uploaded paper, its `A1`
entry has the paper's title, its authors and a summary of up to 1,500
characters written by the model, but not the paper's text. The file also has
the search queries and why a result was turned down.

Nothing else goes in: no PDFs, logs, uploaded papers, reviewer notes or
account data, and no run ids, since an id is the permission to read its run.
A run without a folder says why in `left_out`: `still_running`, `no_report`
(it stopped before it had one), `damaged` (a file cannot be read, is a link,
or is over 16 MiB) or `deleted` (while the file was being made). Runs on the
server whose owner cannot be read are only counted, because they may be
anyone's.

The file is sent as it is made, a run at a time, and never written to disk.
An account can have one download going and the server three; a download ends
after 15 minutes at the latest. When the account is deleted or its session
ends meanwhile, it stops at the next run. A download that fails or is stopped
has its connection cut and no ZIP directory at its end, so no program opens it
and the page says that it failed.

#### What one account may do at once, and in a day

An account pays for its own tokens, so the deployment's daily budget does
not apply to it. The host's capacity does: without a cap of its own, one
account could hold every concurrent slot, and a script behind one could
run all day. `API_ACCOUNT_MAX_CONCURRENT` (default 1) is how many paid
operations an account may have going at once, and `API_ACCOUNT_DAILY_CAP`
(default 10) how many it may start per UTC day; 0 turns either off. They
count what the code caps count: a run, a resume and a PDF extraction are
each one. The page shows an account what it has left today, the same way
it shows a code holder, and a refusal says which cap it was
(`X-Error-Code: account_busy` or `account_daily_quota_exceeded`, both 429).
Admin accounts are not exempt; the operator raises the number instead.

An account is told it has an assessment going before it asks for another.
The run list carries `active_runs` and `at_capacity` for the calling account,
by the same count the admission makes and without admitting anything. The
page shows a line above the workbench with the way to that run (on a phone
too, where the history is off screen; not on that run's own page), and turns
off the run button, the plan's Start and the upload, with the reason beside
them; what was typed stays. While something is going the page reads the list
again every fifteen seconds, so the line clears by itself. Before 2026-11-19
the refusal was the first the page said: a second topic went through its plan
preview, a small request on the account's key, and was refused at Start.
Nothing is queued: a queue would change when a run is admitted and charged.

#### The console

`/admin` is the operator's page. It shows the service's state (revision,
maintenance loop, alerts, runs in progress), every account with when it was
created and last seen, its live sign-ins and its runs, and the scheduled
account backups, each opened and verified as `verify` would. It offers two
actions: reset an account's password, and disable or enable an account. A
link to it appears in the account menu of the app for admin accounts.

It also shows the newest helper calls made on the deployment's own key
(`GET /api/admin/helper-calls`): how many of the last 20 failed, the
consecutive failures, and the time and HTTP status of the last failure, or
what was wrong with an answer that did arrive: it could not be read, had no
text, had no text by the output limit, was cut at the limit, or the model
declined to answer (`answer_refused`). All of these
count as failures; a planner that says a topic names nothing to search does
not. For an empty, cut or refused answer the service log also has a line such as
`[llm] search_planning: answer_empty_at_limit (output limit ...)` with token
counts. This is memory in the API process only. A restart starts it over,
calls made with an account's own key are not in it, and a run's helper calls
happen in its worker process, so the row is not a complete history. It never
holds the provider's message or the model's answer. The public `/health`
does not carry it.

It shows a funnel (`GET /api/admin/funnel?days=30`, 1 to 365): of the
accounts created in the window, how many proved their address, how many
started an assessment and how many finished one, each step a subset of the
one before; then the runs started in the window by how they ended, the
failed ones by public failure code, and what became of the trial
assessments (started, completed, given back). It is counts only and no
address is in it. Accounts named as administrators are counted apart: they
are not newcomers, and their runs are one number of their own. The counts
come from what is kept, the account database and the run directories, so
a run its owner deleted or retention removed is in no number; the answer
says how far back the kept runs reach (`runs_kept_since`) and how many
could not be read (`unreadable`). The account list also marks an account
that has used its trial.

It also measures the path to the model provider from the host itself
(`POST /api/admin/link-probe`, the console's "Probe now"): chat requests
of 1, 10, 30 and 100 KB, the last the size of the report writer's and 30 KB
about an evidence agent's, posted with no key on new connections to the
configured endpoint and, for Bailian,
to its sibling across the border (`dashscope-intl.aliyuncs.com` beside
`dashscope.aliyuncs.com`). Both servers read the whole body before they
answer 401, so nothing is billed and the time to that answer is the time
the path takes; each reading shows when the socket connected, TLS came up,
the body was sent and the first byte came back, with a 30-second bound.
The targets are fixed: nothing in the request chooses where the server
posts. It exists because of 2026-11-09, when the writer's request failed on
eight new connections in a row from the host while the same request from
the maintainer's machine, outside the host's network, was answered in
seconds, and nothing could be measured from the host. A clean reading says the path carried the request at that
moment, not that it will for the next run. The first readings from the
host (2026-11-09, 09:08 UTC, 17:08 Beijing time) were the case in point: 1 KB to the
mainland host in 0.75 s, 100 KB uploaded in 25.7 s once and not within 30 s
the next time, while the international host took 40–57 ms for either, two
minutes after a reading on which the mainland host had taken 1.5 s. The
10 and 30 KB steps were added to find where the border starts to choke.

It answers only to an account named in `ACCOUNTS_ADMIN_EMAILS`; anyone else,
the admin access code included, gets 404 from `/api/admin/...`. The admin
code reads every run, which is what it is for; it cannot be asked for a
password and answers to nobody by name. Each action re-asks the admin's own
password, under the same lockout as a sign-in, so a session left open in a
browser is not enough. An admin cannot reset or disable their own account
from it. Each action is one line in the service log, by account id; an
email address is never put in a URL, where the access log would keep it.

The earlier rule that the reset is not an HTTP route (it would need a secret
of its own) is what the admin account now is. The command stays for an
operator who has the shell and not a browser. Restoring a backup remains a
shell operation on purpose: it replaces the live database and ends every
session, including the admin's.

When an account saves its keys, the page first asks the server what the
providers say about them (`POST /api/keys/check`). The server makes one
unbilled read per service: the model provider's model list, and the search
service's account or usage record. It requests no completion and runs no
search. Each request goes to the provider's own host, the one a run with
those keys would use; an operator gateway set through `QWEN_API_BASE` or
`OPENAI_API_BASE` never receives an account's key, and redirects are not
followed. There are three answers per key. `accepted` and `rejected` are
what the provider said. `unverified` covers everything that is not an answer
about the key: a timeout, a server error, a key that is real but may not
list models. A rejected key or a model the provider does not list is shown
in the form, and the same keys can still be saved with a second click, so
the check advises and never blocks. Without an answer the keys are saved
and the account is told they were not checked. The endpoint is for signed-in
accounts only, at most ten checks per account in ten minutes; keys are not
stored, logged or returned, and a malformed body is refused without
quoting it. `KEY_CHECK=off` turns the check off: the page stops asking and
keys are saved as they were before it existed. Visitors who use their own
keys without an account are not offered the check.

Saved keys can be checked again at any time. The page never has a saved key
again, only its last four characters, so it cannot send one to the check
above; "Check these keys" in the key form calls `POST /api/auth/keys/check`,
which takes no body, opens the account's sealed record and asks the same
two unbilled questions. It counts against the same ten checks in ten
minutes, answers in the same shape, and records nothing: a key a provider
now refuses stays saved until the account replaces or removes it, and the
form says when the answer was given because it is not kept anywhere. An
account with nothing saved gets 409 `no_saved_keys`. The form also lists
keys the account chose not to save, which are in that browser tab only, by
their last four characters, with a control that clears them from the tab.

While keys are saved with the account, the fields for typing a new set are
folded away: an account opens this form to check its keys, change their
model or remove them far more often than to replace them, and until
2026-11-18 the empty fields stood open under the saved set, on the first
provider in the list whatever was saved. "Replace keys" in the saved block
opens them on the saved provider, model and search service; pressed again
it folds them and clears a key typed meanwhile. The fields are open
whenever nothing is listed as saved: no keys, keys removed since sign-in,
or a listing the page could not read. The form no longer states the
retention period; the landing's questions and the privacy page do.

The model the saved keys are used with can be changed on its own. A model
is wrong far more often than a key is, and until 2026-11-16 correcting one
meant typing both keys again. The saved block of the key form has the model
in a field with "Save model" beside it, which calls `PATCH /api/auth/keys`
with `llm_model` and nothing else; a body that also carries a key or a
provider is refused whole, so a key is never thought changed by a request
that kept the old one. The server opens the sealed record, changes the model
and writes it back only if the record is still the one it read, so a whole
new set saved from another device in between is not overwritten with the old
keys (409 `keys_changed` if that happens twice running). Where keys are
checked, the page then asks `POST /api/auth/keys/check` about the set as it
now is.

Under each model field the form says when a name is, by its own words, not a
model that can write an assessment: an OCR, embedding, reranking, speech,
image, video, translation or moderation model. It is read from the name
alone (`web/static/js/model_kind.js`, `MODEL_KINDS`), so it is advice and
never a refusal: the name can still be saved, and the API accepts any plain
model name as before. It was added after an account saved
`qwen-vl-ocr-2025-11-20` and its run failed two minutes in with a sentence
about evidence quality; why that run failed was not read from its record,
and the note says "looks like" for that reason.

An account with no keys, no free first assessment and no operator paying
for it cannot start anything, and its workbench says so beside the run
button ("Add your API keys to start an assessment") with a button that
opens the key form. The day's allowance is still shown, dimmed, because it
is not what stands in the way.

A failed run says what its reader can act on. The API reports the recognised
cause as `error_code` and whose keys the run used as `funded_by`, beside the
sentence in `error`. An account's run is on the account's own keys
(`own_keys`): a refused key, a model its key cannot use, an exhausted free
quota or an unpaid balance is the account's to fix, and the sentence says
where. A run under an access code is on the deployment's keys
(`deployment`): the same causes are the operator's, and the sentence says
that nothing in the request caused them. A run nobody owns keeps the wording
written for whoever configured the deployment. A cause that is the server's
alone (an unreachable or faulty provider, the run's time limit, a watchdog timeout with
a checkpoint) says to every reader that nothing in their topic or keys caused
it, and leads to the resume. Where a time limit left nothing to resume from,
the page says so in place of the API's sentence and asks for a new run; to
someone the run was shared with it says only what happened. The sentence is always one of a fixed list; provider text, keys and prompts never reach it, and the raw
reason stays in the run's `error.log`. The page shows the API's English
sentence as sent and words the same code in Simplified Chinese;
`tests/test_failure_reasons.py` keeps the two lists complete.

An empty model-provider balance is `provider_billing`, including an
"Insufficient Balance", "credit balance is too low" or `billing_error`
reply. A provider fault is `provider_error`: status phrases for 500, 502,
503, 504 and 529, or `overloaded_error`, ask the reader to retry later and do
not blame the topic or keys. A 504 is this cause even when its text says
"timeout". A 403 is `provider_access_refused`: the key may not be allowed to
use the model, or the provider may not serve the region. When the provider's
text lacks the status, because it is a web page or the error came after the
answer had started, the worker records it on a line before the text. "503 - Service Unavailable" keeps its earlier
`provider_unreachable` cause. These are phrases, not bare numbers in a topic
or request ID, and an earlier recognised cause keeps its code.

The provider's `DataInspectionFailed` or `data_inspection_failed` content
check, like a model refusal, is `provider_content_blocked`: reword the topic
and start again, or choose another model under API keys when using your own
keys. Neither a content block nor a provider fault is an operator-alert
cause. Recognising these causes does not change which failures give the
day's run back: only the existing unreachable-provider rule applies here.

What the page offers next also depends on the cause. One table,
`FAILURE_NEXT` in `web/static/js/run.js`, names the main action for each
`error_code`, for a reader whose own keys paid and for anyone else: open the
key form (a refused key, refused access, an unpaid balance, a used-up free quota, a model the
key cannot use, a model that ran out of room), resume from the checkpoint
(an unreachable, faulty or rate-limited provider, an empty answer, a timeout with a
checkpoint, the run's time limit before a step could start, a cancellation), or start the topic again (a timeout with nothing
saved, too little evidence, blocked content on the deployment's keys). A
content block on one's own keys opens the model form. On the deployment's
keys the causes requiring a key or model setting change have no main action,
because the model and the key are the operator's.
The other actions stay in the row; only which one is prominent changes.
`tests/test_failure_next_steps.py` holds a row for every code the API names.

Two causes, `quality_checks` and `provider_response_format`, are what a model
that cannot do the work produces. For those the page also reads the run's own
record: if the model's name says it is another kind of model (the key form's
rule, `web/static/js/model_kind.js`), or every evidence analyst's answers
averaged under 500 tokens (no saved run's did: the least was 643 over the
269 on record on 2026-11-16), changing the model becomes the main action and
a line says why. Before this, a run that failed on an OCR model offered
"Resume from checkpoint" first: the same step on the same model, for another
of the day's runs. The cause's code and how a failure is classified are
unchanged, and so are resuming and charging on the server.

Beside "Resume from checkpoint" the page says what resuming means: that it
uses another of the day's runs where there is a daily allowance, which step
it starts again at, and which model it would run on now, which for an account
is the model saved with it at that moment and not the one the run used. The
steps it can name are the run page's stages (evidence, report, review,
scoring), so it names the step the resume will say it ran first; the review
and the scoring were one step until 2026-11-20, when a run that failed in
scoring with its review saved was said to start again "at the review and
scoring".

A run that stopped before it wrote a report shows no count of automated
checks, only "This run produced no report, so there are no check results",
and is not offered for comparison. The worker's own word for an ordinary
ending ("worker failed", "hard timeout") is under "Technical details", as
"worker completed" already was; a record that is missing, unreadable or at
odds with the state stays in the header line. While a run is going the page
says it can be closed, and offers the finish email to an account that has
not turned it on.

A run that stopped after its report writer had answered shows the report as
far as it got. The report file is written only after the reviewer and the
scorer have both returned, so such a run has none; the text is a checkpoint
a resume reuses, read through the artifact route as `draft` and listed in
`artifacts` only for a run that stopped without a report
(`runs.draft_report`), with `draft_stage` on both run reads saying which.
When the reviewer had answered it is the reviewer's checkpoint, which is the
report after the review (the reviewer's corrections applied, its notes at
the end), under a tab named "Draft (reviewed, not scored)"; otherwise it is
the writer's, under "Draft (not reviewed or scored)". A notice says the same
before the text. It opens to whoever can read the run, like every other
artifact, through the same route; a checkpoint that does not match its own
manifest is passed over. "This run produced no report" is said only where
there is no draft either.

Under a failure its reader cannot fix alone the page shows the run's ID with
a button that copies it, and the operator's contact: the cause the API could
not name (`unknown`), and, for a run the reader's own keys did not pay for,
the causes `FAILURE_NEXT` gives no next step. The contact is
`OPERATOR_CONTACT` as the sign-in configuration and `/health` carry it; where
none is set the line says the deployment has published none.

A resumed run says, directly under its header line, which stages it took
from the run it continues and which it ran, with that run one click away,
and what the two took together: time, and tokens under the usage rule. The
sum is said plainly only when every run's count is complete; a floor in any
run (a failed run's count nearly always is one) makes the sum "at least",
and a run whose record was deleted is said to be missing and left out. Both
run reads carry this as `lineage` (`earlier`, nearest first, and `combined`),
read from the earlier runs' own records on each request. In the stage list a
stage taken whole from the earlier run reads "reused from the earlier run"
in place of a time. The worker now records the stage of the first task that
really runs: before 2026-11-19 a resume with only scoring left read "Phase 1"
from its first second to its last, and its scoring time was filed under the
evidence stage. Until the worker has said where it starts (`recovery`), both
run reads carry `resume_expected`: the stages the parent saved, read from the
snapshot the API copied at launch, kept only while they bear today's date and
this deployment's revision, as the worker requires. A saved step is reused
only by the model that made it, so on another model the expectation is the
search results alone; before 2026-12-26 it named every saved stage and the
page took three of them back when the worker started. The API records the
name of the model it launches a resume on (`.launch_model` in the run's
directory, never a key) and compares it with the name in each saved step,
without a provider in front and without case; when either name is missing,
the step stays expected. The stage list marks those
from its first picture; before 2026-11-27 it showed all five stages not
started for about ten seconds and then four of them reused. The toast once a
resume has started says what it does again ("only the scoring runs again"),
in place of a line about fresh credentials nobody had entered. In the history a resumed run keeps its row and the runs it
continues are folded under it (`resumed_from` on each entry of
`GET /api/runs`).

A resume recorded before that change keeps its record, and the page reads it
with care: seconds recorded under a stage the run took whole from the
earlier run cannot have been spent there, so the timing fold and the stage
list show them under the first step the run did run, which its own record
names (`recovery.next_node`). The first stage's seconds, the run starting
up, are left where they are, and a record that does not name a first step
is shown as it stands.

The other direction is said too. A run that stopped and was later resumed
shows "This run was resumed later" with the way to the run that continued
it (`continued_by` on both run reads: the newest run resumed from it and
recorded under the same owner). Naming a run hands over its link, so it is
told only to a caller who may modify the run, its owner or an
administrator, never to a reader who holds the link alone or of a run with
no owner on record. For the same reader the draft's notice leaves out the
sentence about resuming, which they cannot do.

### Email verification

Give the service a way to send email and a new account must prove its
address before it may start paid work. It is sent one link at sign-up; until
the link is opened it can sign in, save keys, read its history and preview a
search plan, but a run, an upload or a resume is refused with 403
`email_unverified`, and the page says so under the account menu with a
"send again" button. The link is `PUBLIC_URL/verify?token=…`; it works once,
for 24 hours, and a newer link retires the older one. Opening it is a page
whose script posts the token to `POST /api/auth/verify`, so a mail client
or link scanner fetching the link on the reader's behalf verifies nothing.
`POST /api/auth/verify/resend` sends a fresh link to the signed-in account,
at most once a minute (429 `verification_cooldown`).

An account that mistyped its address can choose **Wrong address? Change it**
beside Send again, or use the correction form in Account settings. It asks
for the new address and current password. Reserved addresses are always
refused with 403 `address_reserved`.
`POST /api/auth/email/correct` takes `new_email` and `current_password`, and
returns 202 with the current account state and `verification_sent`, which
says whether its verification link was sent. Only an unverified account on a
deployment with mail configured can use it; a verified account gets 409 `already_verified`.
An unchanged address gets 422 `email_unchanged` and uses Send again instead.
Invalid addresses, taken addresses and wrong passwords follow sign-up's or
password-change's existing errors. The new address must differ from the
password (422 `weak_password`). The password and existing verification state
are checked first, then both limits, before anything about the new address.

The address is replaced immediately but remains unverified. Every earlier
email link, including password-reset links, stops working; only the new
address receives the fresh verification link. The account, all its sessions,
assessments, saved keys, settings and consumed trial allowance stay the same.
The correction cannot move an account to a reserved administrator address,
and the new address must be proven before a trial can be used.
The old address no longer signs in or receives password-reset messages.

Corrections are limited to three per account in a rolling 24 hours (429
`email_change_limit`), persisted by account ID across address changes and
server restarts. The existing 60-second verification-mail cooldown also
applies, including just after sign-up or resend; both limits return
`Retry-After`. Wrong passwords count toward the normal sign-in lockout,
and the client request and deployment mail limits still apply. Concurrent
requests cannot keep two working addresses or use an old link to prove a
replacement address.

The address and new token commit before the service sends the message. If
delivery fails afterwards, the address stays corrected and the request still
returns 202 with `verification_sent: false`; the correction counts toward the
daily limit. The page shows the returned address and offers Send again in the
form, without another account read. With no configured mail the request is
refused before any change with 503 `mail_unavailable`. A lost response is
checked by reading the account, without automatically repeating the correction.
If that read also fails, close and reopen Account before trying another change.

#### Changing a verified email address

With mail configured, Account settings shows a separate **Change email address**
form for verified accounts. `POST /api/auth/email-change` takes `new_email`,
`current_password`, and an optional `invite`. It confirms the password first,
then checks cooldown and limits before inspecting the address. Invalid,
unchanged, password-equal or taken addresses are refused without replacing an
existing pending request. A pending address does not reserve it against sign-up.
Only reserved administrator targets require sign-up's invite proof; closed or
invite-only sign-up does not prevent an existing account from changing address.
Only whether the invite was accepted is stored, never its code or hash. A target
that becomes reserved before confirmation requires that prior approval.

The response is 202 with private account state, `pending_email`, its Unix-second
`pending_email_expires_at`, `verification_sent` and `notice_sent`. `/api/auth/me`
and the boot account payload expose the same pending fields. The active email
stays unchanged for sign-in, password recovery, administrator rights and run
notices. A second accepted request replaces the pending address and token.
`POST /api/auth/email-change/resend` replaces its one-time, 24-hour proof without
repeating the old-address notice (`notice_sent: null`).
`DELETE /api/auth/email-change` idempotently drops pending state and proof, with
204. Neither action refunds a limit. An expired pending destination is removed
on the next account read; a direct expired-proof attempt returns 410
`email_change_expired`. Missing or retired proof returns 400 `email_change_invalid`.

The mail opens `/email-change?token=…`. GET of this page changes nothing, including
when a mail scanner executes its script. A read-only GET of
`/api/auth/email-change/confirm?token=…` previews the destination for its token
holder. Only the explicit button posts `{token}` to
`POST /api/auth/email-change/confirm`. The page works without a session and when
another account is signed in; it never signs that browser into the target account.
It shows the new destination and the session policy before the button.

Confirmation takes the shared email write lock, rechecks live account status,
target uniqueness and current reserved-address rules, then replaces the address
and keeps it verified. An intervening sign-up gets 409 `email_taken`, a newly
reserved target without approval gets 403 `invite_required`, and a disabled
account gets 403 `disabled`; the old address survives each refusal. Success
retires every existing email link and **all** sessions, including the requesting
device, and clears the old address's sign-in lockout rows. This is stricter than
a password change, which keeps the requesting session. Sign in again using the
new address. Permissions follow only the active address: an administrator moving
off the list loses access, even if they were the only administrator. The form
warns administrators before submitting. The account ID, run ownership, saved
keys, settings and consumed trial allowance stay intact.

Password change, operator password reset and reset-link redemption cancel pending
changes inside the same email write transaction; requesting a reset link does
not. Account deletion cascades pending records and both limit histories. Backup
restoration removes pending changes and their tokens so cancelled proof cannot
come back into use. Two confirmations have one winner; confirmation serializes
with cancellation and password replacement.

New-address requests share #1321's three-per-account rolling 24-hour correction
budget (`email_change_limit`). Requests and resends share a persistent ten-link
rolling window (`email_link_limit`) and a 60-second cooldown
(`verification_cooldown`), all with `Retry-After`; cancellation, replacement and
restart do not reset them. Password lockout, API and global mail caps also apply.
No more registered-address information is disclosed than sign-up's `email_taken`.

After an accepted request commits, the service attempts an old-address request
notice and a confirmation link to the new address. Resend attempts only the link.
Successful confirmation attempts one completion notice to the captured old
address. Both notices omit the replacement address: the request notice says to
sign in, drop the change and change the password if unauthorized; the completion
notice directs the recipient to the operator. All messages contain English and
Chinese, plain text and HTML. Notices contain no unauthenticated rollback link.
Mail runs outside the write transaction. Partial delivery still returns the
committed pending state with separate booleans; completion returns 200 with
`notice_sent: false` if its notice fails. There is no automatic retry of notices,
and no promise of exactly-once delivery by an external service. Unconfigured mail
refuses a request before mutation with 503 `mail_unavailable`. A lost mutation
reply is reconciled by reading state, never by automatically repeating the POST.
All private state and token responses use `Cache-Control: no-store`.

| Setting | Meaning |
|---|---|
| `MAIL_RESEND_API_KEY` | A [Resend](https://resend.com) sending key for the domain the sender is on. Production. |
| `MAIL_OUTBOX` | A directory: each message is written there as a JSON file instead of being sent. Development. |
| `MAIL_FROM` | The sender, `Name <address>` or a bare address, on a domain verified at Resend. |
| `PUBLIC_URL` | Where this deployment is reached (`https://example.com`), for the link in the message. Read from configuration and never from a request's `Host` header, so a request cannot choose where the link in someone's inbox points. |
| `MAIL_PER_DAY` | Messages the deployment sends per UTC day (default 100, Resend's free allowance); 0 is no cap. Counted in memory, like the sign-up caps. |

Set exactly one of the first two, with both of the next two. With neither,
mail is off and accounts are created verified, as they were before there
was mail; with an unusable setting it is `misconfigured`, which behaves the
same way, and `/health` says so under `mail`. Accounts that exist when the
column arrives are marked verified: they were created when there was no way
to send them a link. A sign-up succeeds whether or not its message leaves;
a failure is logged by account id, never by address, and the page's "send
again" is the retry. Delivery uses Resend's HTTPS API with the standard
library's connection, so the key is in one request header and in no log.
The message is the link in both languages and nothing about the person.
Check the setup from the host with `python -m api.mail test you@example.com`,
and mark an address verified without a link, for a person whose mail never
arrives, with `python -m api.account_admin verify them@example.com`; the
console lists unverified accounts as such.

To use Resend: create an account there, add the deployment's domain under
Domains, add the DNS records it shows (DKIM, SPF and the return-path MX) at
the DNS host with proxying off, click Verify, create an API key with
sending access, and set the four variables above. Leave click and open
tracking off: click tracking rewrites the verification link through a
tracking host, which mail clients treat as suspicious.

### Password reset by email

With mail set up, the sign-in screen offers "Forgot your password?". The
form takes an address and `POST /api/auth/password/forgot` answers 202
whether or not an account has it, so the form cannot be used to learn which
addresses do; when one does, a link goes to that address and nowhere else,
at most once a minute per address and within `MAIL_PER_DAY`. The link is
`PUBLIC_URL/reset?token=…`; it works once, for an hour, and a newer link
retires the older one. Opening it is a page that asks for the new password
and posts it with the token to `POST /api/auth/password/reset`, so a mail
client or scanner fetching the link spends nothing. Setting the password
ends every session of the account, clears its sign-in lockout and, since
the link reached the address, marks the address verified. A password the
policy refuses (422 `weak_password`) does not spend the link; a disabled
account is refused (403 `disabled`) and keeps it, since re-enabling is the
operator's decision. The message is the link in both languages and says
that ignoring it changes nothing. Without mail the button is absent, the
route answers 503 `mail_unavailable`, and the operator's reset (above) is
the way back.

### Email when a run ends

With mail set up, the Account panel offers "Email me when an assessment
finishes". It is off until the account turns it on (`POST /api/auth/notify`,
503 `mail_unavailable` without mail). The maintenance loop then sweeps the
newest run directories each cycle and, for a run that has ended since the
last sweep and belongs to an account that asked, sends one message to that
account's address: the run's topic, whether it completed or failed, how
long it took, and its link. A run the person cancelled, or that timed out,
is not announced. A run that a server restart stopped is announced as
failed, with that cause, once its worker process is gone. Each run
directory is decided once and marked (`.notice`), so a restart repeats
nothing and an account that turns the notice on later is not told about
older runs; a run that ended more than a day before a sweep saw it is
marked without a message, so a deployment that was down does not return
with a backlog of mail. A run stopped by a restart has no recorded end, so
its day counts from its start. A message that cannot be sent is logged by
account id and not retried; the run page is the same either way. The messages count toward `MAIL_PER_DAY`.

### Run history in the page

The rail shows the newest fifty runs and a "Show more" button adds fifty at
a time. Once a history has eight runs a search box appears. It filters in
the page, on topic, owner label and run ID: the words typed are never sent,
because a topic in a query string would be written to the access log, and
the list endpoint takes no search parameter for the same reason. A search
therefore loads the history first, two hundred runs per request and at most
a thousand, and says so when a history is longer than that. A finished run
offers "Run again", which returns its topic to the editable form, and "Copy
link". On any run that has ended, the form also restores the saved decision
fields, the report language and the scoring profile, when the server confirms
the caller may modify the run (`saved_decision_context`, `saved_language` and
`saved_weight_profile` on both run reads; null for anyone else and while the
run is going). It opens the decision context when there is something in it, so
the user can verify the assessment mode before submitting; on a failed run it
always does. An explicitly empty context shows an orientation brief.
Incomplete or unavailable context names the fields to fill for decision
support. A language or profile that the saved request does not have, from an
older run say, is left on automatic, and a line under the box says so. The
same line says when the run had an attached paper (`saved_with_paper`) or a
confirmed search plan, which are not carried over. After an academic-source
shortfall, the header shows the saved count and minimum when available, and
why: how many papers final filtering removed and whether they lacked the
setting the topic names, or, at the earlier validation gate, how many papers
with on-topic titles had no usable abstract. The API counts these from the
saved query audit when the run is read (`retrieval_shortfall`), so older runs
get them too; a row or note it cannot read leaves all four counts null. The
owner gets two buttons: "Retry with the same topic" (the main one) and "Edit
the topic". Both fill the form with the topic and decision context; the retry
also asks for the free topic reading where the deployment offers one. The
retrieval diagnostics tab shows the papers the queries passed, those final
filtering removed with each reason, and those kept; individual searches and
rejections are under "Query audit". A run with no report shows no
"Scope of this assessment" box and no note about a missing sources file.
Starting a new assessment still takes a separate submission. A running run offers "Copy link" too. Copying a
link is sharing a read capability, and the confirmation says that anyone who
has it can read the run. Where a browser refuses the page's own write to the
clipboard, as the one inside a chat app often does, the older selection copy
is tried; if that is refused too, the reader is told the link is the address
in the address bar.

A finished run's header shows "PDF", "Word", "Copy link" and "More"; "More" opens a
menu with the Markdown download, "Run again", "Compare" and, last and set
apart, "Delete". At 640 px and below they join the header's buttons in a grid
instead. Under the title are the state, the elapsed time and the source
count, then the folds for usage and cost, for stage timing and for
"Technical details", which holds the model, the code revision and the plain
"worker completed" ending; any other ending stays in the line. On a phone
the header scrolls away with the report.

That header is its owner's. Anyone else who opens the run (a visitor with
no identity, or a signed-in reader for whom `viewer_can_modify` is not
`true`) is shown under the title the state, the day it was assessed, the
model and how long it took: "Assessed 20 Nov 2026 · Model: … · took 29:19 in
all" (run.js `readerHeader`). The day is in UTC and is the day the
assessment began: for a resume, the start of the oldest run it continues,
since that is when its evidence was gathered, unless it could reuse nothing;
a chain over several days is said as a span. A resume's time is the
combined time of the chain, and is not written at all when the server does
not know every run's time (`elapsed_complete` false). A reader is not shown
the token count, the cost, the stage times, the technical details, the
source count in the header line, the paragraph about what a resume reused,
or whether a failed run spent its owner's daily run. Only what is drawn
differs: both reads return the same fields to everyone, as before.

The run's two status reads carry `viewer_can_modify`, the answer of the rule
that guards Cancel, Delete and Resume for the caller who asked. A signed-in
reader of someone else's run (the answer is `false`) is told under the
header that the assessment was shared and is read-only, is offered "Assess a
topic of your own", and of the actions keeps the downloads, "Copy link" and
"Assess this topic yourself", which copies only the topic;
such a reader is not asked for feedback either. This is what the page
offers, not what the server permits: the mutation endpoints apply the rule
themselves. A keys-only run has no owner on record (`null`), and the page
offers the owner's actions in the tab that started it. On a gated deployment,
that tab's local history cannot prove ownership to the server. Its failed-run
form therefore asks the user to re-enter the decision fields.

Whoever follows such a link reads the run without signing in. On a gated
deployment a visitor with no identity who opens `/run/<id>` or
`/compare/<a>/<b>` is shown the report, with a bar across the top that says
it is a shared assessment and offers "Create account" (where sign-up is
open) and "Sign in"; both open the usual card over the report, and it can be
put down again. A reader is given nothing that belongs to an identity: no
history, no composer, and of a run's actions only the downloads and "Copy
link". The page asks the server for nothing but the boot's access check and
the run's own reads. Until 2026-11-11 the page put the sign-in card in front
of the report although the server answered those reads to anyone, so a link
could not be read by the person it was sent to. Any other address still
meets the card, or the landing at `/`.

A finished run also offers "Compare", which asks for a second finished run
from the same history and opens `/compare/<a>/<b>`: the two scorecards in
one table with the difference beside them, then the sentences a decision
turns on from each (the decision context and the report's stated conclusion,
the summary lead, strongest and weakest dimension, biggest risk, and the
first step under the label it has on its own page) and the source counts. On
a phone a conclusion that lists its conditions is folded to the verdict and
its first sentence, each side with a button for the rest. A run that was not asked for a
conclusion says so in that row, so one run's DEFER beside another's blank is
not read as a difference in the evidence; runs from before the decision gate
have neither row. It is drawn from the reads the run page already makes;
there is no comparison endpoint, and a run that did not finish, or whose
scorecard is unreadable, shows a dash rather than a number.

The picker lists the finished runs on the same topic first, marked as such,
then the rest, each group newest first. Two topics are the same when they
match apart from case, letter width, spacing and punctuation; nothing
cleverer is attempted, so two wordings of one subject count as two topics.
When the two runs' topics differ, the view says above everything else that
the score differences are for reference only; it says nothing when either
topic is not on record. Each run's card carries its letter, A or B, and
stands over its own column of the table: the cards, the table and the
sentences under it share one set of column widths, and the two cards are
one height.

### Run links, BYOK and retention

A run ID contains 128 bits of randomness and acts as a read capability.
Code-owned cancel/delete/resume also needs its owner/admin code. Ownerless
BYOK has no second server-side identity, so its run ID is a mutation capability
as well; recovery still needs fresh complete credentials.

BYOK credentials are passed to the individual child environment, not merged
into the operator environment or persisted in run artifacts. Empty sentinels
prevent import-time dotenv loading from restoring operator keys. PDF extraction
uses the same isolated credential contract.

A BYOK visitor names the model for their own key (`llm_model`, required: there
is no default, and the form shows only an example). The name must be a plain identifier
(letters, digits and `. _ - :`). It fills only the selected provider's model
variable, while the endpoint stays the provider's fixed one, so it cannot
redirect the key. The operator's `QWEN_MODEL` never applies to a visitor's
run. The model must support the pipeline's JSON Object output. A model that
does not support it fails on the visitor's own key. A visitor searches with
exactly one of `tavily_api_key` or `serper_api_key`. The form recommends
Tavily because Serper rejected requests from Railway. Earlier `serper_api_key`
clients and stored browser credentials remain valid. Resuming with a
different model re-executes nodes, because checkpoint identity binds the model. The client keeps BYOK history in
session storage; closing a tab removes that client history, **not** an already
running server job or the persisted report.

Raw uploaded PDFs are deleted after successful extraction; unsuccessful uploads
without an accepted paper ID are discarded. Derived metadata and reports remain
subject to retention. Retention uses run timestamps rather than directory mtime,
does not delete live runs, and is visible in the UI: a run's page and its shared
link say until when it is kept, and in its last 14 days they and its row in the
list say when it will be deleted (`deletes_after` in the reads, null without a
limit). Avoid sharing capability links or extracted private material
unintentionally.

Upload preprocessing has a separate two-slot, single-process limit. Before
multipart parsing, the entire request is capped at 51 MiB (50 MiB PDF plus
1 MiB overhead), with 30-second idle and 120-second total body receive limits.
The per-file 50 MiB cap and BYOK/code authentication still apply. A 429 with
`upload_capacity` is not a daily quota charge; no extraction has started.
Upload slots release after local copying. At most two saved PDFs can wait for
or be in the text-reading stage. That stage also holds shared paid-operation
capacity, including the account and bring-your-own-key limits. If capacity is
full or the daily allowance is exhausted, PDF text extraction does not start.

Reading the text of a PDF may take at most 20 seconds. After that the upload is
refused with `paper_extraction_failed`. The reading process is ended then, and
it ends itself if the server stops.

A PDF with no readable text (`pdf_no_text`) or with a required password
(`pdf_encrypted`) returns 422 without using one of today's runs. The same receipt
replays the refusal. For a readable PDF, the worker checks today's allowance
again and counts the operation before calling the model. A later model failure
still counts.

A PDF that can't be read is free only when reading it took at most 3 seconds of
processor time (`_FREE_READ_SECONDS`), which is enough for scans, protected and
damaged files. One that took longer, or that reached the 20 seconds, uses one of
today's runs and gets `paper_extraction_failed`.

Cancelling an HTTP waiter does not kill its extraction thread. Queued work
cleans up without reading or charging. A cancellation observed during reading
stops the operation before the model call; it uses a run only when the reading
took more than those 3 seconds. The worker owns the shared slot and raw
file through finalization, including when a model call was already dispatched.
If cancellation arrives after successful
finalization, derived metadata may remain until the 24-hour pending-paper
expiry. Hard process death/storage failure remains a maintenance boundary;
cleanup failure is logged, not represented as successful erasure. History
refreshes are generation-bound and logout clears visible capability lists;
previously shared capability URLs are not thereby revoked. See the
[verified boundaries](results-2026-09-08-upload-history-cancellation-boundaries.md).

Scripts, stylesheets and the pages that load them are sent with
`Cache-Control: no-cache`: a browser keeps its copy and confirms it before
each use, which costs a 304 for an unchanged file. Without it the browser
guesses how long a copy stays good, and after a deploy a returning visitor
could run a new module beside an old one it imports. The main page is
`no-store` instead where the saved-source locator rewrites it. Nothing is
versioned by URL, so a CDN placed in front must honour the header rather
than apply its own lifetime.

Strict CSP and security headers constrain the static client and report rendering.
They do not replace source validation, access control or retention.

### Backing up accounts

Every account is one SQLite file, `ACCOUNTS_DB`. If it is lost or damaged,
every sign-in is gone with it and nothing in the product can bring it back.
Assessments can be run again at a cost; accounts cannot.

```bash
python -m api.account_backup backup  /app/outputs/backups/accounts-2026-11-05.sqlite3
python -m api.account_backup verify  <file>
python -m api.account_backup restore <file> --replace-live
```

Run them in the service's own shell, where `ACCOUNTS_DB` is set.

- **Backup** copies the live file through SQLite's backup interface, so the
  snapshot is consistent while the service is writing; a plain file copy is
  not. The copy is checked before it gets its final name, and an existing
  file is never overwritten. Give each backup a dated name.
- **Verify** opens a file read-only and reports whether it is a whole account
  database, how many accounts it holds and its SHA-256. It changes nothing.
- **Restore** refuses without `--replace-live`. It first sets the current
  file aside as `<name>.before-restore-<UTC time>`, damaged or not, so a
  restore from the wrong backup can itself be undone by restoring that file.
  It then copies the backup in and clears every session, every sign-in lockout
  and every saved API key. The service does not need to stop.

What a restore does to people: everyone signs in again, with the password
they had when the backup was made. An account that had saved its API keys
adds them once more, because saved keys are cleared as sessions are. A
password changed after the backup reverts. An account deleted after it comes
back, without its assessments.

Accounts created after the backup are gone, but the assessments they ran are
still under `outputs/` and are not given to anyone else. Records are kept
under an account's number, so a restore first finds the highest number used
in the database being replaced, in the files earlier restores set aside, in
the scheduled backups and in the records under `outputs/`, and numbers new
accounts after it. It prints that number. A person who registers again with
the same address gets a new number and does not see the earlier assessments;
an administrator still does.

If one of those files cannot be read, which is likely when the database was
replaced because it was damaged, the number comes from the others and the
command names the file. An account known only from an unreadable file may then
have its number given out again. Where the unreadable file is the database,
nothing on the volume is recorded under such a number. Where it is an owner
marker or a receipt file, repair it and restart the service before people
register.

The service makes the same check once each time it starts. That covers a
database restored before this check existed, copied into place by hand or
removed. It writes only when the number is too low, and it cannot separate
records that two accounts already share. Prefer the command to copying a file
by hand; after copying one by hand, restart the service.

The backup holds password hashes and session-token hashes. It is written
readable by its owner only; keep it that way, and keep a copy somewhere other
than the volume it protects. A copy on the same volume survives a bad change
or a deleted file, not the loss of the volume. The platform's own volume
backups, where the plan has them, cover that case and everything else under
`outputs/`.

The drill is `tests/test_account_backup.py`, and it runs with the suite: it
loses the live database three ways (deleted, damaged, changed for the worse)
and signs in from the restored one each time. Run it once by hand on the
real deployment too, because a backup nobody has restored is a hope: take a
backup, run `verify` on it, copy it off the volume, and run `verify` on the
copy. Restoring on the live deployment signs everyone out, so rehearse the
restore itself on a local copy: set `ACCOUNTS_DB` to an empty path, run
`restore <copy> --replace-live`, and sign in.

The service also takes a backup by itself. Every `ACCOUNTS_BACKUP_HOURS`
(default 24; 0 turns it off) the maintenance loop writes a checked snapshot
named `accounts-<UTC time>.sqlite3` into `ACCOUNTS_BACKUP_DIR` (default
`_account_backups` beside the database) and keeps the newest
`ACCOUNTS_BACKUP_KEEP` (default 14). Whether one is due is read from the
newest file's name, so a restart neither forgets the last backup nor takes
an extra one. Old ones are removed only after a new one has been written
and checked, and files with any other name in that directory are never
touched. `python -m api.account_backup list` shows them, and so does the
console at `/admin`, each verified; any of them can be given to `verify` or
`restore`. A backup that fails appears in `/health` as
`maintenance.checks.account_backup: failed` with the state `degraded`; it
does not make the service unready, because restarting cannot repair a full
disk.

These scheduled backups sit on the same volume as the database. They are for
a bad change or a deleted file. Losing the volume loses them too, so a copy
kept elsewhere, or the platform's volume backups, is still the operator's to
arrange.

A scheduled backup keeps what was true on its day, so a deleted account's
email and password hash remain in the backups until they age out: with the
defaults, fourteen days. The privacy page states this with the deployment's
own number, from `GET /api/site` (`account_backup_days`).

### Alerts

Everything above is visible in `/health` to someone who looks. Give the
service a group robot and it tells a group instead of waiting to be asked.
Use the one you read:

| Where | Setting | The robot |
|---|---|---|
| Feishu (飞书) or Lark | `ALERT_FEISHU_WEBHOOK` | In the group: Settings, Bots (群机器人), Add Bot, Custom Bot (自定义机器人). Copy the webhook address it shows |
| WeCom (企业微信) | `ALERT_WECOM_WEBHOOK` | In the group: add a group robot (群机器人). Copy the webhook address it shows |

Set one of the two to the address the robot shows, then check it from the
host:

```
python -m api.alerts test
```

`/health` shows which one is in use (`alerts.channel`). Setting both is
refused, as `misconfigured`: which group hears about a failure is not left
to an order of precedence.

A Feishu robot offers three security settings, and the service works with
each:

- Custom keywords (自定义关键词): use `告警` or `ACA`. Every message
  contains both, and a robot with a keyword set drops a message without it.
- Signature verification (签名校验): set `ALERT_FEISHU_SECRET` to the
  signing secret the robot shows. Feishu refuses a signature more than an
  hour from its own clock.
- IP allowlist (IP 白名单): only where the host's outbound address is
  fixed. A platform that does not promise one will be refused sooner or
  later.

If the test message is refused, the command says which of these it was.

It reports five things and nothing else:

| What | When |
|---|---|
| A maintenance stage failed (`maintenance.checks.<name>: failed`) | When it first fails, again every `ALERT_REPEAT_HOURS` (default 6) while it stays failed, and once when it is back |
| The maintenance loop ended | Once. The timeout watchdog is gone with it and `/health/ready` reports not ready; the service needs a restart |
| Helper calls on the deployment's key kept failing, or came back empty or cut at the output limit | After five failures in a row, again every `ALERT_REPEAT_HOURS` while it lasts, and once when a call succeeds again |
| Runs on the deployment's keys kept failing because the model's answers did not have the required form (`quality_checks` with the check `analysis_format`) | After three such failures in a row on the same model, again every `ALERT_REPEAT_HOURS` while it lasts, and once when a run on that model completes. Changing the model is what helps. The count is kept in memory only: a restart, such as the one that changes the model, forgets it |
| A run on the deployment's keys failed for an operator's reason | Per failure code, at most once every `ALERT_REPEAT_HOURS`, with the number of runs since the last message |

The operator's reasons are the codes `provider_auth`,
`provider_access_refused`, `provider_free_quota`, `provider_billing`,
`provider_model_unavailable`, `provider_request_rejected` and
`provider_output_limit`: the ones an access-code visitor is told were
not caused by their request. A run on an account's own keys is never
reported; the page tells its owner what to change.

A message names stages, failure codes, the deployment's model, counts and
the revision. It carries no run ID, topic, email address, path or provider
text, because a run ID opens the run and the group is not a party to any
assessment. The run IDs are in the service log
(`run <id> on the deployment's keys failed: <code>`).

The webhook address is a secret: whoever holds it can post to the group. It
is never logged or echoed, and neither is the signing secret. The request
always goes to the vendor's own host, so a mistyped value cannot send
alerts elsewhere; `/health` then shows `alerts.state: misconfigured`. `failing` means the last message was not
delivered; it is tried again on the next cycle, from what is true then.
What has been said is kept in memory only, so a problem that outlives a
restart is reported once more after it.

This cannot report the service being down: a process that is not running
sends nothing. That needs a monitor outside it, pointed at `/health/ready`.

### Docker and Railway

```bash
docker compose up --build
```

Set up the `outputs/` bind mount and runtime `.env` first. API keys must
not be baked into an image. The image uses embedded TrueType fonts for
Chinese, Japanese, Korean and Russian, verified during build, `tini` for
process supervision and one Uvicorn worker. The entrypoint fixes mounted
output ownership then drops privileges; it also sets the non-root HOME needed
by dependencies.

On Railway use a persistent volume at `/app/outputs`. The image respects
the platform PORT with a local default of 8000. Its entrypoint and Dockerfile
preserve the deployment workarounds documented in their comments; do not
replace them with a generic multi-worker command.

**Use one replica.** The process registry, task ownership, checkpoint writes
and paid ledger are not distributed transactions. More replicas require shared
transactional state and coordinated ownership before concurrency settings change.
See [Dockerfile](../Dockerfile), [entrypoint](../docker-entrypoint.sh) and
[compose configuration](../docker-compose.yml).

### Optional tracing

OpenTelemetry/OpenInference emits a redacted trace through retrieval, tasks,
providers and post-run screens. Phoenix is an optional collector, not the source
of run truth. Collector errors degrade observability rather than discarding a
paid report; disabled and degraded states remain visible.

The trace contract excludes raw topic/content, prompts, secrets and capability-
bearing run IDs. Tracing adds no model or search requests. Configure the correct
tenant/Space endpoint using [observability.md](observability.md), not an
account-root endpoint copied from an unrelated example.

### CrewAI's own usage reporting

This is separate from the tracing above, and it is off. CrewAI 1.14.7 reports
anonymous usage to telemetry.crewai.com from any process that imports it,
unless told not to. Nothing told it until 2026-11-16, so the worker of each
assessment sent the framework and Python versions, the number of agents and
tasks, and each agent's role name, model name and tool names. It did not send
the topic, a prompt, a report, a key or an email address: CrewAI sends those
only with `share_crew`, which this project never sets.

The pipeline now sets `CREWAI_DISABLE_TELEMETRY=true` when the variable is not
already set, at the moment CrewAI is about to be imported
(`src/academic_agent/__init__.py` watches for that import). So every process
that runs the pipeline starts with it off, and a process that never loads
CrewAI is left exactly as it was. An operator who wants
CrewAI to receive these reports sets `CREWAI_DISABLE_TELEMETRY=false` in the
service's environment; a value that is already set is kept. The API server
reads `.env` before it loads the pipeline, so the file works there too; a
worker started on its own takes the variable from its environment.

Do not use `OTEL_SDK_DISABLED` for this. It turns CrewAI's reporting off as
well, and with it the tracing above, which is this project's own and goes to
the collector the operator chose.

## Paid-request receipts

The shipped browser sends a new `Idempotency-Key` on each explicit analysis,
PDF extraction or recovery-child request. It stores only the random key and
operation in tab-session storage before dispatch, never the submitted topic,
PDF bytes or provider credentials. While the visitor is still editing an unsent
new-assessment form, the browser keeps the unsent form fields (and a boolean
flag when a paper was attached, never the PDF) in tab-session storage under
`composer-draft`, scoped to the signed-in account and cleared on accepted
start, sign-out, account switch or tab close. When a reply is lost or a document refreshes,
use **Find saved receipts (read only)**, then explicitly open the recovered run
or attach the recovered paper. This performs GETs only. Unknown/missing/unreadable
results are not proof of zero cost; acknowledging the warning is not a retry.

Direct HTTP clients may opt in with `v1.<UTC epoch seconds>.<64 random hex
characters>` (256 bits from a cryptographically secure generator). Initial
admission requires a timestamp within five minutes; replays and lookup expire
24 hours after that timestamp. Keep the same key, normalized input and BYOK
credentials for the same intent. A changed payload/operation is 409, unresolved
reservation is 409, expired key is 410, unavailable/full storage is 503. A
committed acceptance replays its original result without another worker/model
call. An original rejection retains its category, including distinct 429 causes;
`failed` does not mean unbilled. Clients omitting the header retain the legacy
non-idempotent contract. The browser never automatically retries a POST.

`GET /api/receipts` takes that same header, not a query parameter. Code-owned
receipts require the same currently valid access code (or administrator access).
Ownerless BYOK has no second server-side identity: treat the receipt key as a
private read capability like a run URL. Do not publish it in logs, links or traces.
Responses are `no-store`. `pending` means unresolved in this process;
`unknown` means its originating process is gone, not proof of execution or loss.
An intended resource ID can be present before a process was actually started.

The journal is `outputs/.paid-receipts.sqlite3`, included in the existing durable
output volume. It has a 5,000-row active bound and independent expiry maintenance;
readiness detects an existing unreadable/missing-schema journal. Do not delete,
replace or restore the live ledger as a retry mechanism. A whole lost volume or
restored old backup is outside the guarantee. Save/restore it consistently with
other run artifacts. SQLite transactions do not make quota/worker ownership
multi-process safe: keep one API process and one replica.

For the separate synthetic volume-copy/read rehearsal and the prerequisites
for an operator-led restore, see [offline volume restoration](offline-volume-restore.md).
That rehearsal is not a backup service, a latest-snapshot detector or permission
to replace live storage. A readable old copy cannot establish what was billed
after it was captured; all paid entry points must remain closed during a real
restore assessment, not only the saved-source locator.

Stored keys are hashed; input/credential identity uses a keyed fingerprint.
Accepted run responses contain the run ID/topic within the receipt lifetime.
PDF receipts contain only the paper ID and read its existing metadata store;
an expired/deleted result gives 410 and does not trigger extraction. The real
extraction thread retains completed derived metadata after HTTP abandonment;
raw PDF deletion and queued-abandonment protections remain in force. Expiry
does not control independent filesystem backups or provider retention.

Denied browser storage is visibly memory-only, so a fresh document cannot
recover those entries. Logout clears this tab's receipt keys; closing the tab,
clearing storage, losing keys or using a different origin can lose lookup
ability. This is bounded acceptance idempotency, not provider-level exactly-once,
automatic safe resend, automatic workflow recovery or a global cross-tab lock.
See the [offline result and fault coverage](results-2026-09-10-durable-paid-receipts.md).

## Benchmark

The ten advertised topics are identical in [English](../README.md#benchmark)
and [Chinese](../README.zh-CN.md#基准主题), with contracts against
`benchmark.TOPICS` and the committed baseline CSV. Start with the offline
scheduler preview:

```bash
uv run python benchmark.py --dry-run
```

Commands without `--dry-run` can incur search and model costs. A frozen
`--fixtures` evidence replay still calls the model; it is not a free offline
test. Confirm dataset, revision, provider, output destination and budget before
any authorized experiment. Do not overwrite the committed 30-run baseline.

For separately authorized batches, `--only`, `--repeat`, `--concurrency`
and `--force` control selection, repetitions, subprocess parallelism and
fresh measurements. New assessment batches live in
`outputs/benchmark-runs/<experiment-id>/`; `--experiment-id` names a new batch,
otherwise a unique ID is generated. `--force` never overwrites an existing
batch and cannot combine with `--resume-batch`.

`--resume-batch <id>` requires the same selected cases, raw fixture bytes,
source contents, commit, dependency lock/installed versions, Python/platform,
exact provider/model and recorded runtime settings. Each worker rechecks the
identity before paid dispatch. Intact successful units are reused without
another call; occupied failed/partial/corrupt units are refused, not retried.
Unstarted units can execute. A new measurement requires a new batch. Live-mode
reuse refers to the stored evidence snapshot, not a fresh search of today's web.

Live retrieval (assessment batches and `--freeze`) needs `OPENALEX_API_KEY` in
`.env`. `--allow-anonymous-openalex` waives that for a batch small enough for
the shared anonymous budget of about 15 runs a day. A run whose retrieval
recorded an OpenAlex refusal or failure is saved as `error_retrieval_refused`
before its crew stage, and the batch stops there so the remaining units can
run later under `--resume-batch`. See the
[2026-10-22 erratum](errata-2026-10-22-openalex-budget-outages.md) for the two
batches scored without OpenAlex before this check existed.
Benchmark resume is batch scheduling, not a production recovery child or
provider-level exactly-once guarantee. Credentials are not in manifests;
optional source credentials/contact settings are recorded only as presence.

`uv run python benchmark_check.py --batch <id>` reads that batch and exports
a new directory under `outputs/benchmark-summaries/`, with identity columns in
the CSV. Omitting `--batch` reads the historical archive but still creates a new
summary export; it does not replace the committed calibration CSVs. Neither
summary analysis nor `--dry-run` calls providers. `--freeze` remains a separately
authorized live retrieval/capture command; it is not an immutable assessment
batch or a free operation.

Evidence varies between live searches. Repeated observations are necessary to
separate output spread from an intervention, but repetition on consumed cases
is not fresh validation. Processes avoid CrewAI global-state cross-talk; more
parallelism can multiply provider RPM and does not guarantee a proportional
speedup. Inspect rate-limit counts before increasing concurrency.
`benchmark_check.py` aggregates formula, structure, TRL and numeric-citation
proxies; none is a substitute for source truth or user value.

## Scoring

The topic-selected profile is persisted with the source registry and displayed
in the scorecard. Domain matching prioritizes biomedical, material science,
clean tech, software/AI, then the industrial default. The exact markers and
rubrics live in [evidence.py](../src/academic_agent/evidence.py).

| Profile | Market | TRL | MRL | Patent | Evidence |
|---|---|---|---|---|---|
| industrial | 35% | 20% | 15% | 20% | 10% |
| biomedical | 25% | 20% | 30% | 15% | 10% |
| material_science | 20% | 30% | 20% | 20% | 10% |
| clean_tech | 25% | 30% | 20% | 15% | 10% |
| software_ai | 40% | 30% | 10% | 10% | 10% |

TRL is on a 1–9 scale, MRL 1–10, and the patent/market/evidence dimensions
1–5. Code recalculates the weighted total on a 100-point scale and retains
supporting source IDs. These profiles express project assumptions, not
independently validated investment utility. The confidence floor is knowingly
asymmetric. Do not change formula, floor or rubrics without confronting the
[measured exclusions](../AGENTS.md#do-not-redo-these).

## Development checks

Use [CONTRIBUTING.md](../CONTRIBUTING.md) for the exact test, Ruff, narrow
Pylint and optional browser commands. If local pytest temporary-root permissions
fail before a fixture can run, use a fresh writable `--basetemp`; do not
ignore warnings, skip assertions or mistake an environment failure for a pass.
