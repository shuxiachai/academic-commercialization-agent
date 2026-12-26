# Current evidence status

Current ledger, updated 2026-10-24. The initial documentation consolidation
used public main `0fdaa76a107cf034c16c1ffa6e3ae623e4c63fe2` on 2026-09-05;
its dated baseline is historical, not the identity of every later entry.
This page separates implemented contracts from observed behaviour and claims
that have not been established.
It does not change an experiment's result, threshold or authorization.

The [testing status and boundary map](testing-status.md) distinguishes the
current audit's local baseline from contributor-fork CI, describes the test
layers and their limits, and records the bounded contract improvements being
verified. The local complete regression is 7,417 passed, one existing skipped
benchmark-dependent test and 1,677 subtests passed; this is not a new remote
CI or native model observation. Historical totals below retain their original
revision and date. On 2026-10-22, main's local complete regression was 7,790
passed and 2,959 subtests passed.

## Production capability

The shipped system is an evidence-constrained six-stage LLM workflow, with
deterministic retrieval before CrewAI. It supports topic/PDF input, optional
Decision Context, validated references, scoring, bounded review, single-replica
paid admission, checkpoint recovery and explicit terminal/accounting states.

Qwen3.5 Plus, DeepSeek, Anthropic and OpenAI configuration paths exist. A
provider being configurable is not proof of equivalent quality or cost.
Supplementary Tool Calling remains **zero-call shadow mode**.

The [RFID evidence-boundary repair](results-2026-09-30-rfid-evidence-boundaries.md)
separates deterministic retrieval/provenance fixes from semantic mitigation.
The saved-candidate replay removes two off-topic patents, preserves all 240
frozen patents and 219 market records, and qualifies first-party attribution.
Writer/Reviewer comparison instructions and scripted delivery controls do not
establish native prevention of factual misinterpretation. The motivating normal
run completed and exposed auxiliary costs in the browser; that is not source
truth, a complete bill, or general semantic validation.

A separate [Reviewer comparison protocol](prereg-2026-09-30-reviewer-comparison.md)
has [frozen offline preparation](results-2026-09-30-reviewer-comparison-preparation.md)
and a [pre-dispatch closeout](results-2026-09-30-reviewer-comparison-preflight.md).
The one claimed batch stopped on selected-credential syntax, with zero request
reservations, native calls or delivered reports. Blind semantic judgment is
`not_run`, not a pass. Preparation stays outside main; this does not measure
model quality or diagnose production credentials. The occupied batch is closed.

The separate [Reviewer v2 protocol](prereg-2026-09-30-reviewer-comparison-v2.md)
has a [closed native observation](results-2026-10-01-reviewer-comparison-v2.md):
one HTTP 200 response, 3,625 recorded tokens and USD 0.002965895 estimated at
frozen rates. Its two reasons exceeded a local 300-character constraint absent
from the actual request, so no report was applied and five requests remain
unrun. This exposes a direct-experiment output-contract gap; it does not show
semantic gain, candidate failure on unrun cases or production activation.
No retry or post hoc clipping rescued the batch. Preparation remains outside main.

The [offline common Reviewer output contract](../evals/reviewer_output_contract_v1/README.md)
prepares an identical complete caller-supplied schema for both instruction arms.
Explicit checks exercise real-model limits and full bytes at a local intercepted
HTTP boundary. The function has no provider, live runner or production caller;
this does not establish native delivery, compliance or semantic gain. Inspection
of the current production factory/task configuration shows JSON Object mode
without supplying the complete schema; that separate integration has not been
changed by this preparation or validated by a new production HTTP observation.

The [Reviewer v3 closeout](results-2026-10-10-reviewer-comparison-v3.md) records
all eight ordinary checks and four preparation cells passing before the one
authorized native request. Its HTTP 200 response violated the transmitted
300-code-point reason bound, so local validation delivered zero reports and the
semantic comparison is `not_run`. The consumed batch is closed without repair
or retry.

The later [Reviewer follow-up closeout](results-2026-10-11-reviewer-follow-up-closeout.md)
records the separate reason-schema batch and the subsequent offline local-rule
diagnostic. The batch stopped with RSP01 `observation_unavailable` before a
schema/control observation; RSP02/RSP03 are `not_run`, actual POST count and
usage are unknown, and its single authorized invocation is consumed. The
offline diagnostic made no provider call and found that the unchanged local
parser still rejects the observed snapshot under rule R5; it neither proves
provider authentication nor explains the historical native failure. The
original [reason-schema probe proposal](prereg-2026-10-10-reviewer-reason-schema-probe.md)
retains its original design-only status. These records do not establish provider
field enforcement, model compatibility, semantic gain, production activation or
permission to run a successor study.

A separate [saved-source production wrapper](operating-guide.md#optional-saved-source-locator)
is default-off. Its gated page/API reuses the bounded one-selection locator,
owner authorization, shared admission and durable receipt/accounting contracts.
It is not automatic supplementary retrieval, report generation or proof of
source truth. The earlier four-case RUQ native observation remains isolated;
shipping the wrapper does not repeat that batch or activate paid production use.

The first authorized production-browser pilot on 2026-09-23 stopped on one
`403 origin_denied`, before controller admission or Qwen dispatch. Refresh did
not resend, and the subsequent receipt GET returned `receipt_not_found`.
Execution was closed again with zero feature budgets; this was not a successful
native production observation. An HTTPS request also produced an HTTP redirect,
exposing the TLS-termination boundary missing from the original loopback smoke.
See the [production-origin repair and validation limits](results-2026-09-23-source-locator-public-origin.md).

A new [bounded production acceptance on 2026-09-26](results-2026-09-26-production-source-locator-acceptance.md)
completed one native selection from 16 saved titles and delivered the exact
saved text. After disabling execution and redeploying, one manual receipt GET
preserved the same text and accounting without another selection. Reported
usage was 1199 tokens; the frozen-rate estimate was USD 0.000764436, not an
invoice. The original POST body was unavailable to the independent browser
observer; comparison used the delivered DOM and subsequent actual GET body.
This is one prepared production acceptance, not unseen accuracy or user value.
Execution is again disabled with zero feature budgets; the earlier failed pilot
and all isolated batch limits remain unchanged.

A separate [positive saved-source development batch is closed](results-2026-09-27-positive-source-selection-closeout.md):
four native title-only selections passed mechanical checks, but matched only
3/4 frozen LLM reference sets. Three saved texts were delivered; the last case
declined without a read. Its reference text contains details absent from the
visible title, a plausible visibility limitation rather than proven causality.
Reported use was 5,777 tokens, estimated USD 0.003559650 at frozen rates, not an
invoice. The reference-aware closeout audit is not a new blind evaluation.
The failed batch and preparation revision stay archived, without another run,
production activation or importing its dedicated executor into main.

The Sources panel separately supports local exact-ID/literal-keyword lookup
and expansion of saved text through the existing artifact read. It does not
run an LLM, supplement evidence or judge claim support. Text can have been
cleaned, truncated or supplied as a fallback description during collection;
missing/malformed/over-budget fields are not a negative evidence finding.
See the [viewer scope and limits](operating-guide.md#web-cli-and-http-api).

A separate [offline candidate-search library](saved-source-candidate-search.md)
preserves literal lookup and adds a case-preserving ASCII word-separator lane.
An explicitly injected synchronous callback may propose one query using only
the question and fixed policy; results are candidate metadata, not selected
evidence or an answer. It has no native provider, public route or production
connection. Mechanical controls do not establish unseen query quality, semantic
support or user benefit; the viewer and gated locator above are unchanged.

A distinct [Qwen query wire adapter](prereg-2026-09-26-candidate-query-qwen-transport.md)
has a separate one-request ledger and question-only native request. Its initial
fake-key/intercepted-HTTP verification remains distinct from the NQ provider
observation below. No saved source metadata/text enters the request, and the
adapter alone supplies no live allowance or production connection.

Its separate [NQ synthetic batch](prereg-2026-09-26-candidate-query-synthetic-canary.md)
is now [closed with a failed coverage gate](results-2026-09-27-candidate-query-synthetic-canary.md).
Four native requests passed mechanical/accounting checks, but only one of three
positive questions reached an acceptable candidate; the explicit no-search
decline passed. The English keyword combinations missed the unchanged literal
search contract. Reported use was 1,996 tokens, estimated USD 0.001421807 under
frozen rates, not a bill. These synthetic, LLM-reviewed development references
are not unseen accuracy or human gold. No retry, repair or production activation
followed; the pre-live diagnostic and actual native misses remain distinct.

A [zero-provider ordered-window comparison](results-2026-09-27-ordered-window-conjunction-offline.md)
then tested a fixed local-query successor on twelve fictional development tasks
(eleven positive, one uncertain). Old and combined positive coverage were both
1/11, with zero added candidates; the gain gate failed. Complete baseline
delivery and 101 engineering controls passed, including three actual defect
reinjections. The rejected initial self-test had already computed the cohort,
so this is explicitly not pristine unseen evidence. The failed candidate is
archived outside production and default test collection; no paid allowance or
activation follows.

Planning/translation now shares complete provider configuration with the main
factory; fixed BYOK destinations and narrow credential/content-safe diagnostics
are offline-tested. Historical node usage totals still exclude auxiliary calls.
An [independent auxiliary observation ledger](results-2026-09-27-auxiliary-llm-accounting.md)
now records new language-helper attempts and inline PDF invocation summaries,
with safe sidecar/status delivery and reference-only prior PDF observations.
This does not reconstruct history, include search-service charges, establish
hidden SDK retry costs or make the Crew total an end-to-end invoice.
See the [verified repair and limits](results-2026-09-10-provider-and-log-boundaries.md).

The documentation audit reran the unmodified code and obtained 2071 tests plus
678 subtests. CI includes four OS/Python cells, lint, an 85% coverage floor,
zero-provider Chromium and Docker. Test totals are revision snapshots, not
an accuracy metric. Installation/lint resolution can need network even though
the default test execution uses no provider calls.

Subsequent maintenance also preserves explicit Cancel/Delete intent across
the first-party browser and API, and withholds mutation controls for unknown
states. Legacy unqualified DELETE remains dual-purpose for compatibility;
this is an offline-verified contract, not an observed data-loss rate. See the
[stale-click regression and limits](results-2026-09-06-run-mutation-intent.md).

The delivered applicability paragraph is also rebound to the current code-owned
gate even when generated prose contains a copied or forged internal marker.
Persistence, report download and Chromium are covered; this is not general
semantic verification or evidence of an observed production forgery. See the
[authority regression and 110-report diagnostic](results-2026-09-06-report-applicability-authority.md).

Readiness probes are isolated across concurrent requests, PDF market queries
share the rolling year window, and report-audit details distinguish coverage
and malformed data. These are offline-verified delivery fixes, not measured
production incident rates or improved report accuracy. See the
[maintenance record](results-2026-09-06-maintenance-readiness-query-audit.md).

## What an assessment costs

The landing page and the keys form say what one assessment cost in model
fees, per provider. They say it only for a provider with a figure in this
table, and `tests/test_run_costs.py` holds every sum on the page to a row
here. Since 2026-11-18 the landing shows it as a table of its own, a row
for each row here with the model and the day it was measured, and the keys
form keeps to one line. The line under the landing's buttons names the
lowest sum only. These are sums recorded for particular runs at the prices in the
project's table on that day, not a quote; a provider bills by its own meter.

| Provider | Model | Measured | Runs | Model fees per run | Said on the page as | Source |
|---|---|---|---|---|---|---|
| DeepSeek | `deepseek-chat` | 2026-11-12 | 2 | USD 0.0408 and USD 0.0485, each a complete record | $0.05 | `outputs/benchmark-runs/deepseek-direct-run-2026-11-12-deepseek-chat` and `outputs/benchmark-runs/deepseek-direct-second-run-2026-11-12-deepseek-chat-with-limit` (99,571 and 106,371 tokens) |
| Model Studio (Qwen) | `qwen3.7-plus` | 2026-10-18 | 30 | USD 2.86 for the batch, at an upper-bound price | $0.10 | [held-out v1](results-2026-10-18-heldout-trl-v1.md) |
| Model Studio (Qwen) | `qwen3.8-max` | 2026-10-19 | 30 | USD 7.17 for the batch (28 completed, 2 failed part-way), at an upper-bound price | $0.25 | [held-out v2](results-2026-10-19-heldout-trl-v2.md) |
| Anthropic | `claude-sonnet-5-5` | 2026-11-12 | 1 | USD 0.5484, a complete record | $0.55 | `outputs/benchmark-runs/anthropic-second-run-2026-11-12-claude-sonnet-5-5-no-cache-marks` (153,410 tokens) |

- **No figure for OpenAI.** No run here has gone through it, so the page gives it none.
- **The saved runs are on the maintainer's machine**, not in the repository: `outputs/` is not tracked. The sums are what each run's `meta.json` holds under `usage.cost_usd` with `cost_complete: true`. Anthropic's first run the same day cost USD 0.62 because of cache writes that were then removed; `tests/test_token_usage.py` holds that run's token rows and its sum.
- **One and two runs are not a range.** The DeepSeek and Anthropic rows are single runs of one topic (V01). The Model Studio rows are batches of thirty over ten topics; in the saved runs a single assessment cost USD 0.08 to 0.13 on `qwen3.7-plus` and USD 0.22 to 0.32 on `qwen3.8-max`.
- **Search is not in these sums.** Each search service bills its own account. What the page says of their free allowances is each provider's own statement, read on 2026-11-14: Tavily, "You get 1,000 free API Credits every month. No credit card required." (<https://docs.tavily.com/documentation/api-credits>; a basic search, which is what this project sends, costs one credit); Serper, "Get 2,500 free queries" and "No credit card required" (<https://serper.dev>). The thirty runs of held-out v2 made about 220 searches between them.

## Main evaluation ledger

**Patent relevance v1 (2026-10-22).** No word rule separates off-topic
patents. Of 134 accepted development patents, 14 were off-topic, and R5 on
the title (or the title and abstract) removed as many relevant ones; patent
titles describe the technology generically. The gate is unchanged and the
test split was not read. A model reading the abstract is the open route.
Justia listing pages are now rejected as non-records. See the
[development comparison](results-2026-10-22-patent-relevance-v1-dev.md).

**Patent applicants (2026-10-22).** Web search returned patent rows without an
applicant: 66 of 69 saved runs named no patent holder. Each web-search
patent's current assignee is now read from its Google Patents page, and an
inventor-owned patent names its inventors. The parser was checked on 276
cached pages:
- the original assignees and inventors it reads agree with each page's own metadata tags on every page;
- 87% of pages name a company or institution, and 13% are inventor-owned.

This is a parser check, not a registered experiment. The data is Google's,
which notes it may be inaccurate. No report-quality effect is claimed. See
the [check](results-2026-10-22-patent-applicants-check.md).

**Patent family v1 (2026-10-22).** The collector's duplicate-patent check
compared whole titles, and Google Patents titles carry the publication
number, so one invention filed in several offices took several slots.
`same_invention` merges rows that are one publication, or whose titles match
without numbers and whose numbers come from different offices or are an
application and a grant. It was shaped on the held-out v2 registries and
tested once on 46 others, against Google Patents DOCDB families:
- the current check rejected none of 33 duplicates;
- the rule rejected 29 rows, with precision 0.93 and recall 0.82.

Both bars hold, so the web-search patent path now uses it. The
two wrong rejections are one pair, with the same inventor and priority, that
Google Patents places in different families. No TRL effect is claimed. See
the [result](results-2026-10-22-patent-family-v1.md).

**Market selection (2026-11-13).** Measured on the 95 saved runs since
2026-10-01 that list market sources:
- 27 list one story twice, taking 38 slots;
- 41 let one site hold more than two market slots, and yahoo.com holds 32% of all 698 sources;
- 13 cite an encyclopedia entry;
- 92% of sources are undated (61% in the 19 runs since page dating began).

The market stage now keeps one copy of a story, holds a site's third result
for a slot nothing else fills, lists no encyclopedia entry, and reads the page
date of report releases on press wires and syndicating hosts. A title match
alone merges nothing: 62 of the 95 pairs with alike titles are different
sources. Replayed on those runs the rules remove 51 sources and hold 65; which
sources replace them is not on disk. No effect on any score is shown, and none
is predicted for the market cap. See the
[offline result](results-2026-11-13-market-selection-offline.md).

The registered before-and-after comparison ran on 2026-11-14, twelve cases
with both arms answered from one record of every request:
- market sources were 88 in each arm, the same count in every case;
- cases listing a story twice fell from 7 to 0, and cases with a site over two slots from 7 to 0;
- all nine merged pairs were read as one story, and the six new dates agree with their releases;
- the new arm made 16% more searches.

On five v2 topics the crew gave the same TRL in every pair, inside its frozen
range, and the market cap triggered in every unit of both arms. The model's
allowance ended the scoring after one repeat, so no difference between the
arms is separated from run-to-run variation, and no score is shown to
improve. Every registered bar holds. See the
[result](results-2026-11-14-market-selection-v1.md), including its deviations.

Since 2026-11-17 the market stage also holds a third release by one issuer,
wherever it is carried, for a slot nothing else fills. The issuer is read
only from what a release states about itself. On 132 saved runs the share
holds back 8 of 967 sources, 5 beyond what the site share already held, all
of one company; the 29 pairs the signs tie were each read as one issuer.
What takes a freed slot is not on disk, and the registered live comparison
has not run. A report beside the release announcing it, a news item beside
its release, and dates for pages whose metadata gives none were measured and
left without a rule. No effect on any score is shown or predicted. See the
[result](results-2026-11-17-market-issuer-share.md) and the
[protocol](prereg-2026-11-17-market-issuer-share-v1.md).

**Market page dates v1 (2026-10-22).** Web search returns market sources
undated. `page_dates.py` reads a page's own publication metadata, excluding
market reports, Wikipedia and home pages. It was registered on the held-out v2
sources and tested once on 109 admitted URLs from five other batches:
- coverage was 0.78 (85 dated);
- precision was 0.88 (the date found within a day on the rendered page);
- contradictions were 0.024 (two pages print another date of their own).

All three bars hold, so the collector now applies it to each run's accepted
market sources, and a `[Page-Dates]` audit row records which were dated this
way. The labels
are by an AI assistant who was not blind, and P2's margin is two
contradictions. No TRL effect is claimed. See the
[result](results-2026-10-22-market-page-dates-v1.md). Since 2026-11-13 the
collector also reads market reports that are releases on a press wire or a
syndicating host, which that test had left out with the landing pages; the
check behind it is in the
[market selection result](results-2026-11-13-market-selection-offline.md).

**Academic title gate v1 (2026-10-20).** An offline replay of 494 saved
title-gate decisions. The rule R5 anchors academic acceptance on the user's
own words. It was registered on the v2 topics and evaluated once on the v1
topics: precision rose from 83.5% to 88.9%, recall stayed at 78.0%, and
off-topic acceptances fell from 19 to 12 (supported; AI labels, 11 deciding
rows). It is deployed with two declared changes, an anchor guard for
request-like inputs and a plural stemmer, and the maintainer delegated the
registered human check. No TRL effect is shown. See the
[result](results-2026-10-20-academic-title-gate-v1.md) and the
[deployment erratum](errata-2026-10-20-academic-title-gate-v1-deployment.md).
A follow-up on two-word inputs found no adjacency rule worth registering:
on dev, the removals were off-topic only where the first word has several
senses ("fusion", "wave"), and R5 stays as deployed. See the
[development comparison](results-2026-10-22-two-word-gate-v1-dev.md).

**Held-out spot checks on two later models (2026-11-08, 2026-11-11).** The v2
topics and their frozen ranges, one live run a topic, each batch under its own
protocol registered before its runs. `deepseek-v4-pro` on all ten topics in
two parts: 10/10 completed and **8/10 in range**, both misses below floor
(量子密钥分发网络 6.7 against 7–9, vertical farming 7.0 against 8–9). The rule
written before the batch did not recommend the model for a thirty-run batch
on that reading. `deepseek-v4.1-flash-1017` on five topics: 5/5 completed and
**4/5 in range**, the miss below floor (hyperloop 3.0 against 4–6); its rule
did not fire. Neither is a calibration measure: one run a topic does not
separate the model from the day's evidence, and the second batch's completion
depended on the five-attempt cap on streamed calls. See the
[ten-topic result](results-2026-11-08-heldout-spot-check-deepseek-v4-pro-b.md)
and the [five-topic result](results-2026-11-11-heldout-spot-check-deepseek-v4.1-flash.md).
With `qwen3.7-plus` and `qwen3.8-max` below, these are the four models the
key form shows a figure for; `tests/test_byok_fields_web.py` holds each
figure there, here and in both READMEs to its result document.

**Held-out TRL calibration v2 (2026-10-19).** Ten further topics, registered
before any run, measured with `qwen3.8-max` and the revised market retrieval
(#213, #215). **25/30 runs fell in range**; 28 completed. Eleven runs scored
8–9 on proven technologies, so v1's compression did not recur. No low-maturity
topic was inflated, but all three misses that delivered a TRL fell below their
floor (hyperloop, space-based solar power). Topics and model changed alongside
retrieval, so no single cause is established. See the
[result and limits](results-2026-10-19-heldout-trl-v2.md). **Erratum:** the
last five runs were scored with no OpenAlex evidence, because the anonymous
daily budget ran out mid-batch and refusals were not yet recorded. Two of the
three below-floor misses are among them; without those five runs, 22/25 are
in range and one falls below its floor. See the
[erratum](errata-2026-10-22-openalex-budget-outages.md).

**Held-out TRL calibration (2026-10-18).** Ten topics never run before, with
ranges fixed from external evidence before any run. Batch `heldout-trl-v1-c`
ran `qwen3.7-plus`, the production model on that date. **21/30 runs fell in
range**, which is the registered "supported" threshold. Scores were
compressed, though: only 4, 6 and 7 occurred, no run scored above 7, and
misses leaned below the floor (6 of 9), a registered directional bias.
Mature, deployed technologies (drone medical delivery, floating offshore
wind) were under-scored, and fusion power was over-scored. A constant-7 scorer
would reach 15/30 (exploratory). The 30-run baseline below remains
the tuned calibration set. See the [result and limits](results-2026-10-18-heldout-trl-v1.md);
the topics are now consumed.

Test maintenance consolidates weak/repeated feature scenarios and checks actual
launch/workflow commands. The canonical matrix cell now measures coverage in
its single full-suite execution; the existing coverage check is an explicit
matrix-result gate rather than a fifth test run. All four environments, the
85% floor, browser/container checks and frozen experiments remain. See the
[maintenance evidence and limits](results-2026-09-17-test-maintenance.md).

The PDF failure-receipt test observer no longer consumes the executor slot
needed by its worker. A single-slot control reproduced ten entry failures;
event-loop notification preserves all twenty default/single-slot failure and
cancellation cases without relaxing timeouts. Both observer and missing-receipt
mutations were caught. Production is unchanged, and the earlier CI incident's
exact timing cause remains unproven. See the
[test isolation result and limits](results-2026-09-13-pdf-receipt-observer-isolation.md).

Complete numeric tokens now prevent scientific/sign/compound suffixes from
earning false support. Ninety-artifact replay moves nine range-bearing findings
to unverifiable (32 -> 23 checked), not improved independent accuracy. New
validated scores record actual pre/post cap arithmetic through checkpoints,
HTTP and the browser; legacy missing records cannot be reconstructed. Scoring
and source-comparability policy stay unchanged. See the
[repair, controls and tradeoff](results-2026-09-12-numeric-token-and-cap-provenance.md).

Market scores now disclose that same-definition estimates are **not assessed**,
including historical artifacts viewed in the current browser. Fresh/restored
score JSON reasserts this limitation instead of trusting generated verification.
Thirty local score replays preserve all previous fields and 183 historical
JSON/CSV hashes. The 3.5 cap and scoring formula remain unchanged; this fixes
missing disclosure, not the known untyped comparison policy. See the
[delivery contract and regression](results-2026-09-11-market-score-delivery-disclosure.md).

Agent-only inspection now covers all 20 saved market candidates over two dates.
The first six retain their [original observations](results-2026-09-11-market-source-spot-check.md);
the [remaining 14](results-2026-09-12-market-source-followup.md) add seven pairs:
three explicit scope/time/year mismatches and four insufficient-information
outcomes. Across ten pairs, five are explicitly incompatible and five lack
sufficient information; no fully comparable real pair is established. One
same-page market-size/funding negative is separate, not another pair. Missing
pricing and revenue boundaries remain unknown; original drafts stay unreviewed.
This is not independent human review, market accuracy or a scoring-policy change.

A local merged-tree upload test failed before any parser file opened, despite
green CI. Deadline injection now follows actual file creation and separately
asserts wait selection, cancellation, cleanup and capacity recovery. Production
limits are unchanged. See the [ordering failure and regression](results-2026-09-11-upload-deadline-parser-order.md).

Market-estimate preparation now separates 16 synthetic comparison controls
from 20 unreviewed local source-summary candidates. Literal anchors and hashes
are checked; unknown dimensions stay null, and no real comparisons or expert
accuracy are claimed. Scoring is unchanged. See the
[sample contract and remaining evidence gate](results-2026-09-11-market-estimate-sample-contract.md).

An existing upload test leaked its injected 20ms timeout into a normal capacity
probe and failed one main Windows CI job. Scoped fault injection retains exact
408/401 assertions and now uses one slot to expose leakage. Runtime limits are
unchanged. See the [CI failure and behavioral repair](results-2026-09-11-upload-timeout-test-isolation.md).

An offline market-metric audit reproduces the untyped >5 spread in 30/30
current local units, but their metadata is 29 live + 1 fixture, unlike the
archived all-live CSV. Strict typed comparison finds no fully attributable
pairs, so all 30 are `not_assessed`, not verified agreement. This does not
change market scores or establish penalty counts. See the
[qualified snapshot and next gate](results-2026-09-11-market-metric-comparability.md).

PDF candidate locators are now separate from A1 citation identity, including
legacy extraction conversion. Signed quantities and milli/mega symbols remain
distinct; unsupported unit notation abstains. The actual PDF thread publishes
known failure receipts after HTTP cancellation. Read-only 90-artifact replay
moves 18 previously checked findings to unverifiable; it is not an accuracy
gain. See the [repair and explicit limits](results-2026-09-11-pdf-numeric-receipt-seams.md).

Run/PDF/resume acceptance now supports opt-in durable idempotency and read-only
receipt lookup. Fresh-document Chromium recovery for all three first-party
operations uses intercepted POSTs, not paid-provider calls; unknown and corrupt
receipts do not dispatch again. This is not provider exactly-once or measured
cost savings. See the [receipt evidence and limits](results-2026-09-10-durable-paid-receipts.md).

Crew-node cost scope and invalid-rate/overflow states are explicit at HTTP and
browser delivery. New general benchmark batches bind execution identities and
preserve archived results; this fixes provenance, not model accuracy or complete
provider billing. See the [cost/batch contract](results-2026-09-10-cost-scope-and-benchmark-identity.md).

Decimal grounding, production score-citation admission, bounded PDF page
coverage/candidate identity and terminal-authoritative ops outcomes have new
offline behavioral regressions. The 30-score replay is unchanged, not new
calibration. Remaining audit gaps are explicit in the
[repair and scope record](results-2026-09-10-evidence-pdf-terminal-boundaries.md).

Upload ingress also bounds bytes/time/preprocessing slots before multipart
parsing; delayed history replies cannot repaint a newer view or login; actual
extraction threads finalize raw PDF cleanup even after waiter cancellation.
These are offline HTTP/Node/Chromium contracts, not incident-rate or cost-savings
claims. See the [boundary result and retention limits](results-2026-09-08-upload-history-cancellation-boundaries.md).

Composer maintenance now excludes overlapping tab-local submissions/extractions,
binds attachment responses to the current selection, and preserves distinct 429
reasons in the UI. LLM readiness shares effective credential resolution with
operator construction. HTTP/Node/Chromium regressions are offline evidence, not
an observed reduction in bills, server exactly-once delivery or a quality gain.
See the [verified scope](results-2026-09-06-composer-paid-operation-integrity.md).

Further maintenance isolates recurring cleanup faults from timeout supervision,
serializes native PDF parsing/closure, preserves paid acceptance through browser
storage failures and resume re-renders, and atomically publishes single-flight PDF
exports. These are fault-injected offline contracts, not measured production
incident reductions, exact-once billing or PDF semantic validation. See the
[runtime/paid-delivery maintenance record](results-2026-09-06-maintenance-runtime-paid-delivery.md).

Stop ownership also spans process termination and terminal publication: capacity,
status/progress, deletion and retention share that boundary. Failed termination
retains the worker; concurrent stops cannot acknowledge two successful owners.
Event-held HTTP tests and local child-process tests establish the bounded offline
contract, not a production incident rate or remote-provider cancellation. See the
[stop-ownership verification](results-2026-09-06-run-stop-ownership.md).

Synchronous maintenance is also offloaded from the ASGI loop without abandoning
an active stage on cancellation. Held-stage HTTP requests and ordered shutdown
are offline-tested; this is not a probe-latency SLO, freshness guarantee or proof
that a stuck filesystem can be interrupted. See the
[event-loop/drain contract](results-2026-09-06-maintenance-event-loop.md).

Both health endpoints additionally expose UTC dispatch/completion times and
monotonic duration/age facts. A current attempt preserves the previous result;
polling does not refresh it. This is observation metadata, not a new stale
threshold or readiness eviction rule. See the
[time-qualified snapshot contract](results-2026-09-07-maintenance-observation-age.md).

Cleanup now exposes per-attempt deleted/skipped/failed counts at both health
endpoints, with partial/unavailable scan states rather than inferring full
deletion from a normal return. Unknown inventory is not zero; cleanup-only
faults remain advisory. This is not proof of a production storage failure or
complete erasure; see the [outcome contract](results-2026-09-07-cleanup-outcome-observability.md).

Optional step-log failures now stay separate from run completion and report
delivery. Physical-line cursors prevent replay after rejected events; detail
tabs reject fake zero/pass states, and denied browser storage degrades to
page-local identity with explicit persistence/logout limits. These are
offline HTTP/Chromium contracts, not production incident rates or semantic
report validation. See the [delivery seam audit](results-2026-09-08-client-delivery-seams.md).

The follow-up corrects integer-only score display against 109 stored score
files (64 contain fractions). Malformed BYOK no longer chooses operator billing;
pending acknowledgements retain their identity, and stale progress reads have a
separate visible state. These are bounded offline request/browser regressions,
not measured production charge errors or an uptime SLO. See the
[combined client-boundary audit](results-2026-09-08-client-boundary-combinations.md).

Open documents now retain their selected access-code identity across other
tabs' storage changes; late/candidate 401s cannot clear a newer choice, and a
conflicting logout returns to explicit credential selection. Seventeen new
offline tests and a five-POST intercepted two-tab journey establish the narrow
contract, not global logout, cross-tab deduplication or durable receipt recovery.
See the [identity maintenance record](results-2026-09-08-browser-access-identity.md).

| Question | Observed evidence | Boundary / decision |
|---|---|---|
| Can the frozen baseline complete with consistent mechanics? | 30/30 completed; 26/30 TRL-range hits; 30/30 correct formula and structure; zero uncited numeric lines; 7/10 topics hit their range in every repetition | Expected ranges were revised after early observations. Not independent accuracy or full hallucination measurement. [CSV](../outputs/benchmark/benchmark_summary.csv), [stability](../outputs/benchmark/benchmark_stability.csv) |
| Are six nodes necessary? | 90 cells across 1/4/6-node arms; four-node median tokens -54.89%, median cost -47.03% against six-node | Supports examining decomposition, not a universal six-node benefit. [Protocol and analysis](prereg-2026-08-21-agent-topology-ablation.md) |
| Does that hold on current main with Qwen? | 90 cells, `qwen3.8-flash`, 2026-10-23. Four nodes again much cheaper than six (paired tokens -60.05%, cost -54.41%), but no quality gain over the monolith: fewer contract findings for the monolith (41 against 169), the numeric screen level, no writer retries anywhere. Six-node completion 23/30: the reviewer broke its output contract 7 times | Model, code, writer template and both screens changed together; not attributable to topology. Not the production model. The uncited-claim count includes the new decision-contract lines, and the numeric screen counts unknown-notation figures as unsupported. [Result](results-2026-10-24-agent-topology-ablation-qwen.md) |
| Does the reviewer keep to its correction-plan contract? | On `qwen3.8-flash`, the six-node reviewer broke the unstated 300-character `reason` bound on 21/30 first attempts. With the bound stated in the prompt, 3/30, on the same 30 blocks; terminal reviewer failures went from 7 to 2 | One small model; production's other models unmeasured. Fewer corrections per plan afterwards (median 9 → 5.5), edits unjudged. [Result](results-2026-10-24-reviewer-reason-bound-qwen.md) |
| Does the Reviewer add value? | Two 9-pair reviews; registered retention gate passed, but citation agreement 8/9 and decision agreement 3/9 | Small text-based review, no external-source checks; not source truth. [Result](results-2026-08-23-reviewer-value-audit.md) |
| Do users prefer the full workflow? | Five reviewers, 20 eligible judgments; each round decision preference 6:4; information gain favoured the monolith 11:5 | Registered success rule failed. Only one actual target user. [Result](results-2026-08-23-user-utility-audit.md) |
| Does the report help a target decision? | Two users, same frozen topic/report; both retained DEFER, confidence 3→4/5; median usefulness/information gain 3/5 and actionability/trust/acceptance 2/5; both MAYBE on reuse | Estimated revision effort is not observed time saved. No external-source checks, cross-topic validation or adoption. Closed two-slot pilot. [Result](results-2026-08-26-target-user-decision-pilot.md) |
| Can a killed process resume committed nodes? | 30/30 offline child runs completed; 90 task executions skipped, zero duplicate committed-task executions | Zero-network fault injection, not provider exactly-once. [Result](results-2026-08-23-checkpoint-fault-recovery.md) |
| Has real recovery been observed? | One production child reused four nodes, made no new evidence-agent requests and completed its suffix | Interrupted-source usage unavailable; total spend and savings cannot be computed. [Result](results-2026-08-24-paid-same-revision-recovery-post-fix.md) |
| Does the Qwen transport work? | One completed canary: 7 requests, 79,261 tokens, conservative USD 0.075657, 306 seconds; all roles qwen3.5-plus | One live delivery/accounting path, not cross-topic quality or DeepSeek equivalence. Narrow internal-x10 prose defect was fixed separately. [Result](results-2026-08-30-qwen35-plus-first-paid-canary.md) |
| Does Decision Context constrain prose? | Three-mode canary completed three roots, primary result 7/10 (fail) | Later deterministic applicability and advisory checks do not retrospectively turn this into a pass. [Original result](results-2026-08-26-decision-context-paid-canary.md), [report seams](results-2026-09-03-report-decision-and-citation-seams.md) |
| Does terminal truth reach the actual browser? | RTI02 normal completion passed 12/12 primary checks: 6 requests, 69,932 tokens, USD 0.067922 estimate, 885 seconds | Minor read-only polling-cadence deviation disclosed; no timeout/fallback/cancellation/recovery lane or general quality claim. [Result](results-2026-09-04-runtime-terminal-integrity-post-browser-seam-paid-canary.md) |
| Did the threshold screen become more precise on stored reports? | 110-report replay: seven known false positives removed, six qualifying RTI02 candidates retained | Development replay; zero baseline candidates does not establish precision. [Result](results-2026-09-04-decision-threshold-warning-precision.md) |
| Does handheld-ultrasound applicability preserve unrelated domains? | 1/110 profile changes for the exact observed phrase; other 109 unchanged | Narrow lexical fix, not general device classification or better source truth. [Result](results-2026-09-04-handheld-ultrasound-authority-applicability.md) |

Do not combine these denominators. Offline tests, mechanical proxies, blinded
preferences, provider requests and target-user decisions answer different
questions. Cost estimates are not invoice reconciliation, and complete local
accounting does not make incomplete source-run spending inspectable.

## Tool Calling experiments

New semantic evaluations follow the [LLM-only review policy](llm-review-policy.md).
No new human panel is required. Independent AI judgment remains distinct from
structural validation, historical human declarations and observed user adoption.
The [new offline claim-relation protocol](prereg-2026-09-16-followup-claim-relation.md)
uses caller-owned propositions and code-derived delivery for support, refutation,
insufficiency and unavailable reads. It does not alter frozen transports or
authorize a provider run or production connection.
The [offline implementation record](results-2026-09-16-followup-claim-relation.md)
keeps scripted contract evidence separate from model semantic quality.
The [separate native claim transport protocol](prereg-2026-09-16-claim-qwen-transport.md)
binds first-turn claim identity and complete native tool history. Its scope is
offline HTTP/accounting validation, not another paid batch or production hook.
The [intercepted-wire result](results-2026-09-16-claim-qwen-transport.md) records
88 new controls, four targeted defect reinjections and 60 local intercepted
requests; none is a real model response or evidence of semantic accuracy.

The separate [CLQ synthetic protocol](prereg-2026-09-16-claim-qwen-canary.md)
was executed once after exact-tree CI and independent implementation review.
Its [closed result](results-2026-09-16-claim-qwen-canary.md) records six requests,
USD 0.006361992 estimated known use, three per-case mechanical passes and
2/3 frozen-label matches: the batch failed. A fresh blind LLM judged all three
answers supported, including refutation of a claim that a flow was recorded
when the text explicitly says no measurement was made. This exposes a
reference/proposition mismatch, not permission to revise the consumed label.
The intended nonempty-insufficiency lane remains unproven live; unavailable
remains offline-only. No private-data grant or production admission follows.

The [PCQ successor preparation](results-2026-09-17-claim-proposition-contrast.md)
separates physical-value and record-content propositions using new synthetic
controls. A fresh blind LLM's three proposals match the prewritten references;
these are AI-reviewed development labels, not independent gold. Offline scripted
receipt checks are separate from semantics. No new Qwen request is included,
and the live insufficiency lane remains unproven.
The [separate PCQ native executor](results-2026-09-17-claim-proposition-contrast-qwen-runner.md)
now has 208 offline tests, three dispatch-count defect reinjections and distinct
mechanical/label/publication gates. Its fixed-output identity is not the closed
CLQ batch; no new paid observation or production admission follows.

The subsequent [single PCQ native observation](results-2026-09-17-claim-proposition-contrast-qwen-canary.md)
is closed and failed after two requests, estimated USD 0.002044425. PCQ01 read
the complete source and passed mechanics but declared refuted instead of the
frozen insufficient label (0/1 checked matches); PCQ02/03 were unrun. A label-blinded
LLM with inherited project context inferred insufficient and judged the answer mixed, distinguishing
missing measurement from physical contradiction. Runtime unverified flags and
the old failed batches are unchanged. This is not a general accuracy estimate;
the intended native insufficiency lane and production admission remain unproven.

The [explicit relation-policy successor](results-2026-09-17-claim-relation-policy.md)
is offline-only: seven text-bearing development references and one missing-text
control received label-blinded, context-limited LLM review. Its implementation
contract separates policy-to-callback delivery from frozen inner facts and
does not correct a model's semantic label or add a native/production path.

Its [separate native wire successor](results-2026-09-17-relation-policy-qwen-transport.md)
binds the frozen policy and trusted claim/snapshot through intercepted HTTP
and an independent ledger. Callback entry, reserved wire intent and observed
response remain separate. No new provider result or production admission.
The [CI follow-up](results-2026-09-17-relation-policy-ci-isolation.md) preserves
the subsequent verbose-reporting failure and test-only isolation correction;
local suite success must not be substituted for exact-head CI.

The [RPQ batch protocol](prereg-2026-09-18-relation-policy-qwen-canary.md)
froze RP01-RP03 for a separately identified synthetic native experiment.
Its three cases are dependent development controls, not fresh unseen evidence.
The [dedicated runner verification](results-2026-09-18-relation-policy-qwen-runner.md)
records intercepted HTTP and targeted stop/guard mutations, not native answers.
The [closed native result](results-2026-09-18-relation-policy-qwen-canary.md)
records one request and an early unavailable final with no tool call. The batch
failed before evidence delivery: zero label checks, semantic not_reviewable,
RP02/RP03 unrun. Estimated usage cost is USD 0.001229421; no retry or production
activation occurred. The occupied batch and frozen bytes must not be reused.

The separately [registered read-first candidate](prereg-2026-09-18-read-first-followup.md)
narrows the task to zero/one short saved source. It preserves the original RP
callback and audits a declared named-read transformation on the native request,
rather than repairing an early model final. RF01-RF03 are new dependent synthetic
development controls with context-limited LLM reference review, not unseen gold.
The native compatibility gate remains separate from offline engineering; this
candidate neither adds sources nor enables production follow-up.
The [offline engineering record](results-2026-09-18-read-first-followup-implementation.md)
retains two independent-review findings, their delivery/error-path repairs and
defect-reinjection evidence rather than treating a green test count as proof.
Its [single native result](results-2026-09-18-read-first-qwen-canary.md) is closed
and failed: two requests, one actual complete read, one mechanical pass, but
zero matches in one frozen-label check. RF02/RF03 are unrun. A later
context-limited LLM review judged the answer mixed; estimated known usage is
USD 0.002436429. No retry, follow-on batch or production activation follows.

A separate [saved-source locator](prereg-2026-09-18-saved-source-locator.md)
now narrows the next offline path to one selection callback, one actual local
read and code-owned saved-text JSON. It does not generate an answer, judge
support/refutation or reuse the old CQ native contract. Fresh local capacity
inspection found 632 of 632 saved texts fit the existing catalog/read bounds
across 30 snapshots; this is not model-selection accuracy or benchmark
revalidation. A post-implementation scripted replay through the actual selector,
reader and JSON renderer preserved all 632 saved texts, with 632 observed
callback entries and local reads; its maximum callback envelope was 4,867 ASCII
bytes. IDs were prescribed, not selected by an LLM, so this is delivery/capacity
evidence, not 100% selection accuracy. A separate
[single-selection Qwen transport](prereg-2026-09-18-source-locator-qwen-transport.md)
now prepares the native boundary using intercepted HTTP, not provider calls.
It binds question/catalog/schema identity, complete wire bytes and a dedicated
one-request durable ledger; it does not send the locally read text back to a
model. Before implementation, the same 30-snapshot fixed-question inspection
measured maximum complete native bodies of 4,990 bytes, below 12,288 bytes.
This is not arbitrary-question coverage or a live compatibility result. A new
[SLQ batch protocol](prereg-2026-09-19-source-locator-qwen-canary.md) freezes four
synthetic development controls and a dedicated executor. Default identity checks
have no credential/output side effects; native admission has aggregate four-
request/USD 0.05 bounds and first-failure stop. Reference labels received a
context-limited LLM blind review, not human expert validation. The separate
[single native SLQ observation](results-2026-09-19-source-locator-qwen-canary.md)
then completed four requests with 4/4 mechanical and 4/4 development-reference
checks, two nonempty saved-text deliveries, explicit decline and preserved
missing text. Known-use estimate was USD 0.001656723; conservative reservation
consumption was USD 0.044597248, not an invoice. Separate label-blinded LLM
inspection supported the narrow location/delivery observations. The batch is
closed; this is neither independent accuracy nor production admission.

A [public-bibliography comparison](prereg-2026-09-19-public-source-search-comparison.md)
now prepares six fresh questions over twenty historical public ID/title entries,
without reconstructing unavailable saved abstracts. It observes the shipped
Sources filter under a minimal DOM, separating whole-question diagnostics from
author-assisted keyword queries and set coverage from unique hits. The twelve
paired condition observations are not twelve independent samples. No model
comparison or production admission follows from this offline preparation.
The [observed keyword baseline](results-2026-09-19-public-source-search-baseline.md)
found acceptable titles for 5/5 positive cases (four unique, one valid pair),
and no titles for its one no-fit control. Author-supplied queries and whole-
question diagnostic misses cannot establish a model advantage or human savings;
the model lane remains `not_run` with null quality/benefit and no provider calls.

The separate [SLCQ native protocol](prereg-2026-09-19-public-source-locator-qwen-comparison.md)
prepares a comparison on the same six questions and public-title scope, with a
fresh fixed output, six-request/USD 0.10 ceiling and first-failure stop. It does
not rewrite SLC's historical model lane or send unavailable original summaries.
An acceptable selection with `missing_text` remains location, not evidence
delivery; refusal is not successful no-fit abstention. No native outcome is
established by this preparation.
The [baseline encoding erratum](erratum-2026-09-19-slc-baseline-encoding.md)
retains the earlier hash and its missing normalization qualifier while binding
the new runner to the directly reproducible, unmodified Python-output identity.
The baseline hit sets and references did not change.
The [separate native SLCQ result](results-2026-09-19-public-source-locator-qwen-comparison.md)
completed six requests and 6/6 mechanical/reference checks, with five acceptable
locations and one explicit decline. The assisted baseline also passed; native
selection reduced the valid patent pair to P5 without proving human savings.
Five reads returned missing text and delivered zero evidence. Reported-use
estimate was USD 0.004639290, reservation consumption USD 0.066895872; separate
blind LLM inspection supports only title location. The batch is closed and no
production route is enabled.

The separate [saved-source HTTP/browser entry](saved-source-entry.md) is an
unmounted callback integration shell, default-disabled, with bounded saved-data
loading and a dedicated scripted Chromium journey. It does not enable the
production endpoint, native provider dispatch, BYOK or paid receipts. Before
edits, prescribed-ID callbacks delivered 632/632 saved texts from 30 current
local snapshots exactly; that is neither model selection nor original benchmark
identity. Browser validation is a separate engineering boundary.

A separate [backend paid controller](saved-source-paid-controller.md) prepares
shared paid-operation admission and durable, code-owned locator receipts. Its
[isolated receipt entry](saved-source-receipt-entry.md) adds HTTP/browser recovery,
not a connection to the original lab, production API or a provider. The journal
binds saved identities without duplicating private excerpts; replay and unknown
acknowledgement are distinct from another selector call. This is billing-boundary
preparation, not a native result or production admission.

The separate [RQ protocol](prereg-2026-09-20-saved-source-receipt-qwen-canary.md)
prepares two fictional native receipt/browser controls under a fresh two-request
USD 0.05 ceiling. The old locator/transport and receipt wire remain unchanged;
first-failure stopping and separate native accounting protect the pilot. The
[closed native result](results-2026-09-20-saved-source-receipt-qwen-canary.md)
passed 2/2 mechanical/reference gates and actual lost-ack browser recovery,
without another selector request or daily charge on replay. Known-use estimate
was USD 0.000799403; HTTP accounting remains unobserved and separate. These
fictional development controls do not establish real-report value or production
capability.

The [usage delivery successor](saved-source-usage.md) keeps that historical wire
unchanged and adds opt-in operation-bound accounting to a separate envelope and
isolated page. It distinguishes reported use, estimates, reservations and absent
observations. Its implementation and intercepted tests are not new native results,
provider invoices, real-report utility or public activation.

The separate [RU preparation](prereg-2026-09-22-real-source-usage-offline.md)
binds two complete historical source registries and four new title-location
questions for a private local packet. It separates title-only keyword observation
from scripted usage delivery, and keeps reference blind review and native efficacy
`not_run`. Neither new questions nor an intercepted response make consumed
benchmark material an unseen or paid-model evaluation.
Its [offline result](results-2026-09-22-real-source-usage-offline.md) records
four scripted receipt/usage passes and zero external provider calls. Assisted
keywords cover all three positive draft cases; one returns multiple candidates.
This does not establish model superiority, completed reference review or actual
model costs on these real inputs.

The [RUQ successor protocol](prereg-2026-09-22-real-source-usage-qwen.md)
separates a later private LLM reference review from those historical RU fields.
Its planned native-to-HTTP usage observation binds both the immutable original
packet and the new execution code. The proposed fixed four-request/USD 0.05
batch is not permission to transmit data or evidence of model effectiveness;
production remains disconnected.

A subsequent [fresh-context LLM review](results-2026-09-22-real-source-usage-reference-review.md)
agreed with all four candidate-set drafts and retained the ambiguous pair and
catalog-level no-fit. The raw judgment lives in a separate private sidecar;
the old packet remains unchanged. This is title-location reference agreement,
not native selection accuracy, verified article type, source truth or user value.

The later [RUQ native batch](results-2026-09-22-real-source-usage-qwen.md) is now
closed: four authorized Qwen requests delivered three exact saved excerpts and
one explicit decline through isolated ASGI POST/GET. All four mechanical and
fallible title-reference checks passed, with complete reported usage and a
USD 0.003321282 frozen-rate estimate (invoice unobserved). GET added no native
request or paid admission. This is a real native accounting observation, not
unseen accuracy, a native browser journey, keyword-baseline superiority or public
feature activation; the occupied batch and allowance cannot be reused.

Real saved-report follow-up now has a separate [offline preparation protocol](prereg-2026-09-16-report-evidence-real-saved-offline.md).
Its candidate is one historical live-report snapshot with all 20 saved sources
and two newly authored questions. Labels are kept outside model inputs and
reference review is distinct from mechanical rehearsal. No real-report model
call, privacy grant, production route or new general-accuracy result follows
from this preparation; CQ remains a closed synthetic-only observation.
The [offline rehearsal result](results-2026-09-16-report-evidence-real-saved-offline.md)
records four intercepted scripted HTTP requests, not four provider calls.

This is the completed research history, **not completed production Tool Calling**.
Compatibility, source relevance, role coverage, novelty, planner triggering and
report value have independent gates. A provider request succeeding is not a
value pass.

| Version / stage | Frozen observation | Decision and evidence |
|---|---|---|
| Execution kernel, phase 2 | 14/14 synthetic dispositions and deterministic replays; six valid delta rows, no unexpected rows | Contract proof only. [Result](results-2026-08-25-evidence-gap-tool-execution-phase2.md) |
| Generic Tavily, phase 3 | 5 requests, 25 candidates, conservative USD 0.040; returned labels describe 5 relevant / 20 irrelevant | Substantive AI use excluded the review; legacy packet hid the novelty baseline. Not a human-value pass; even descriptive labels would fail the 5% wrong-source ceiling. [Result](results-2026-08-26-evidence-gap-human-review-phase3.md) |
| Credentialed domain adapters, phase 4 | OpenAlex/Lens offline contracts and source-locked runner/review implemented | No credentialed live phase-4 execution; no production eligibility. [Result](results-2026-08-26-evidence-gap-domain-live-phase4-implementation.md) |
| Anonymous OpenAlex / v1, D | 4 requests, USD 0.004 reported anonymous usage; 9 retained candidates, 4 irrelevant (44.4%); coverage 4/4 | Eligible superseding human review failed after a disclosed declaration correction. [Result](results-2026-08-27-evidence-gap-anonymous-openalex-review.md) |
| Conjunctive precision v2, U | 8 requests, USD 0.008; five accepted candidates in 3/8 cases, below 6/8 coverage | Mechanical failure before human review; source value not evaluated. Development success did not generalize. [Result](results-2026-08-27-openalex-precision-v2-unseen-live.md) |
| Provider-assisted claim-scope v3, V | 8 requests, USD 0.008; 13 candidates across 7/8 cases; one irrelevant, 7.69% wrong-source rate | Human review failed the frozen 5% maximum. [Result](results-2026-08-27-openalex-claim-scope-v3-review.md) |
| Same-segment Scope-Link v4, W | 8 requests, USD 0.008; all 64 candidates ABSTAIN, 0/8 coverage | Mechanical fail. Post-outcome human diagnostic found 28 relevant / 36 noise and missed semantic links; this cannot rescue v4. [Live result](results-2026-08-29-openalex-scope-link-v4-live.md), [diagnostic](results-2026-08-29-openalex-scope-link-v4-abstention-diagnostic-review.md) |
| Two-pass evidence-set v5, consumed W development | DeepSeek identity and earlier Qwen timeout runs remained incomplete; separately authorized Qwen schema-4 completed 16 calls for USD 0.113971, 38/64 disposition agreement (59.375%), zero KEEP | Execution completed but mechanical development gate failed. X unseen cohort not opened. [Complete-run result](results-2026-08-31-openalex-evidence-set-v5-qwen-schema4-development.md), [diagnostic](results-2026-08-31-openalex-evidence-set-v5-qwen-failure-diagnostic.md) |
| Three-pass role-slot consensus v6, Y | 8 OpenAlex requests and 21/24 Qwen calls before soft stop; USD 0.008 + USD 0.204363 known spend; gates already mathematically unreachable | Failed/partial execution, not a 24-call completion. Diagnostic: 13/64 relevant, only 3/8 human-coverable cases. Z unopened. [Live result](results-2026-09-01-openalex-role-slot-consensus-v6-development-live.md), [diagnostic](results-2026-09-01-openalex-role-slot-v6-failure-diagnostic-review.md) |
| Retrieval-first role-directed v7, AA | 16 requests, USD 0.016; 79 unique rows, 37 relevant/novel; relevant evidence 8/8, union coverability 5/8, gain 0 | Human review failed coverage and incremental coverage gates. AB unopened. [Result](results-2026-09-02-openalex-role-directed-v7-human-review.md) |
| Adaptive Role-Gap v8, AC development | 15 requests, USD 0.015; 64 unique rows, 31 relevant; all six development gates passed | Development qualification only. [Result](results-2026-09-03-openalex-adaptive-role-gap-v8-human-review.md) |
| Adaptive Role-Gap v8, AD unseen | 15 requests, USD 0.015; 67 unique rows, 33 relevant; routing 5/8, closure-role value 2/7, coverable gain +1 | Three of six gates failed. AD consumed, v8 sealed, no production connection. [Final result](results-2026-09-03-openalex-adaptive-role-gap-v8-ad-human-review.md) |

Anonymous OpenAlex amounts above are provider-reported budget usage, not a
claim that an invoice was charged. Review source-check coverage and corrected
declarations differ between studies; consult each linked methodology. Most
labels are title/abstract judgments, not full-text ground truth.

The AD failure showed that the second request often targeted a role already
covered by the anchor, and it added a complete role set in only one new case.
A subsequent method must change that hypothesis on fresh development evidence
before a separately frozen unseen evaluation. None of this authorizes a new
paid run, a new reviewer packet, reserved-cohort access or production insertion.

## Separate saved-evidence conversation prototype

The [report evidence follow-up](report-evidence-followup.md) implements two
read-only tools over one supplied snapshot, with a native-shaped assistant/tool
round trip through a scripted transport. The 127 new offline tests and synthetic
demo establish bounded dispatch and content-bound evidence delivery, not actual
model behavior. A separate pinned Qwen transport and single-owner canary ledger
are governed by a [two-control, six-request protocol](prereg-2026-09-14-report-evidence-followup-qwen.md).
The synthetic allowance is not production authorization; no paid endpoint or
production hook exists.
Semantic support remains `not_assessed`; reader benefit versus direct source
browsing is unmeasured. This is not v9 and does not change the failed v8 gates.
See the [protocol and validation result](results-2026-09-14-report-evidence-followup-phase1.md).

The [first real Qwen canary](results-2026-09-15-report-evidence-followup-qwen-canary.md)
received three valid native responses with complete reported usage, but failed
closure after two lookups exhausted the tool budget. No read/final answer was
delivered; the second synthetic case was not run. Conservative known-usage
estimate: USD 0.001813194, not an invoice. No retry or production activation.

The separate [offline stage policy](report-evidence-followup.md#separate-offline-stage-policy)
restricts both advertised actions and local dispatch, retaining the original
two-tool/three-turn ceilings and frozen modules. It distinguishes entering the
legacy callback from actually forwarding evidence to the injected transport.
This is control-boundary work, not a fresh model observation or a reversal of
FQ01/v8 failures. Its [offline protocol](prereg-2026-09-15-report-evidence-stage-policy.md)
does not grant new paid requests or a production route.
The [offline result](results-2026-09-15-report-evidence-stage-policy.md) records
43 new tests, the repeated-lookup defect reinjection and the remaining live
adapter/semantic limits; scripted closure is not a new Qwen success rate.

The separate [stage-aware Qwen transport](report-evidence-followup.md#stage-aware-qwen-transport)
preserves explicit final-only wire semantics and uses a distinct journal
identity. Its [offline protocol](prereg-2026-09-15-report-evidence-stage-qwen-transport.md)
covers intercepted HTTP and failure accounting, not a new live runner, paid
allowance or general semantic validation. Both earlier failures remain binding.
The [transport result](results-2026-09-15-report-evidence-stage-qwen-transport.md)
retains the Windows test-isolation failure and distinguishes code deployment
from successful live closure or production follow-up.

A [separately preregistered stage-aware canary](prereg-2026-09-15-report-evidence-stage-qwen-canary.md)
has independent commit/fixture identity and default-off execution. Its
[preparation result](results-2026-09-15-stage-qwen-canary-preparation.md) retains
81 new offline tests and the first-failure dispatch counterexample.
The [subsequent live batch](results-2026-09-15-stage-qwen-canary-live.md) made
three requests: lookup and saved-text read reached final-only HTTP, but SQ01
failed because prose plus fenced JSON violated the strict final envelope.
SQ02 was not run. Reported usage was 2529 input / 401 output tokens;
USD 0.002828557 is a frozen conservative estimate, not an invoice. No retry,
accepted final answer, general semantic verification or production activation
is claimed; the original failed batch and sealed retrieval results stay intact.

The [separate final-only JSON candidate](report-evidence-followup.md#separate-final-only-json-candidate)
has a [new JQ synthetic protocol](prereg-2026-09-16-report-evidence-final-json-qwen.md).
It requests JSON Object output only after tools are disabled, keeping strict
local parsing and the old failed batches intact. Its [single live JQ batch](results-2026-09-16-report-evidence-final-json-qwen.md)
made two requests: the multi-concept contiguous lookup missed an existing source,
then strict JSON abstention passed formatting but failed the positive read gate.
JQ02 was unrun. Estimated usage cost USD 0.000937594 is not an invoice.
This is neither native read closure, semantic correctness nor production authorization.

A separate [bounded metadata catalog](report-evidence-followup.md#bounded-metadata-catalog-candidate)
addresses discovery offline, preserving the closed JQ result. The candidate gives
unranked titles/IDs, restricts the first action to one visible-ID read, and keeps
actual read receipts separate from metadata. It is not a silent replacement for
literal lookup, a live adapter or evidence of source selection accuracy.
The [new protocol](prereg-2026-09-16-report-evidence-catalog.md) preserves old
frozen bytes and forbids additional paid requests in this phase.
The [local capacity result](results-2026-09-16-report-evidence-catalog.md) covers
30 snapshots / 632 source rows without omitted metadata; it does not establish
which source answers a question or revalidate the original benchmark identity.

A separate [catalog-native transport contract](report-evidence-followup.md#catalog-native-qwen-wire-contract)
now carries the 32-ID declaration and final-only JSON through an independently
identified, snapshot-bound adapter. Its [offline protocol](prereg-2026-09-16-report-evidence-catalog-qwen-transport.md)
keeps the full HTTP byte cap, actual request/journal identity and unknown-usage
stop rule. Intercepted HTTP is not a live Qwen result; no production follow-up
route is added. Callback forwarding is not HTTP delivery.
The [offline result](results-2026-09-16-report-evidence-catalog-qwen-transport.md)
keeps pre-change capacity, actual intercepted transport, failure controls and
review findings in separate denominators; none establishes model selection quality.

The separate [CQ protocol](prereg-2026-09-16-report-evidence-catalog-qwen-canary.md)
freezes two new synthetic cases and an independently bounded runner: at most four
sequential requests, USD 0.10, first failure stops. A sixth-ID read and its actual
paired HTTP delivery precede strict final JSON; the missing-text case must read
before abstaining. The adapter's offline manifest is not live authorization.
The [one CQ batch](results-2026-09-16-report-evidence-catalog-qwen-canary.md)
passed both controls with four requests and complete reported usage; estimated
cost USD 0.002839152 is not an invoice. This demonstrates native read-to-final
closure on these easy invented cases, not general source selection, semantic
correctness or user benefit. It is closed and production remains disabled;
old failed batches and production gates retain their original meaning.

## Negative findings that remain binding

[AGENTS.md](../AGENTS.md#do-not-redo-these) retains the six measured exclusions:
scoring formula/floor edits, maturity-language checks, blocking uncited claims,
prompt caching, extra academic abstract scraping and main-branch CrewAI upgrades.

The separate patent candidate improved selective precision to 94.6% but
dropped six truly relevant patents, so it was rejected. The
[patent candidate protocol and outcome](prereg-2026-08-22-patent-relevance-candidate-screen-v1.md)
does not establish recall, FTO coverage or inter-rater agreement.

The release, historical result documents and exact fixture/dependency hashes
remain unchanged. Browse the [full experiment index](experiment-index.md).

## Highest-value next work

First-party run/PDF/resume intent now has durable, authenticated receipt lookup,
not just the historical tab-session warning. The journal binds accepted work
and refuses unresolved redispatch; refresh/GET do not start another operation.
See the [current receipt contract and limits](results-2026-09-10-durable-paid-receipts.md).
The [earlier warning-only observation](results-2026-09-08-paid-refresh-warning.md)
remains historical. Neither mechanism proves provider exactly-once billing,
disk-loss recovery or measured user savings.

Independent auxiliary-call observations now have their own delivery contract;
planning, translation and inline PDF extraction are still not part of Crew-node
totals. Full auxiliary/provider billing remains unestablished. Keep unknown use
explicit and do not reconstruct historical bills.
Real deployment backup/restore preparation is conditional on continuing to
retain user data; the existing synthetic restore rehearsal is not an observed
Railway recovery. Neither item requires reopening a consumed paid experiment.

The [auxiliary restoration extension](results-2026-09-29-auxiliary-volume-restore.md)
now checks copied helper/PDF observations through actual handlers and models,
with the original synthetic source unavailable and caches cleared. Unknown use,
known fault lower bounds and historical PDF references remain distinct; repeated
reads neither repair nor accumulate observations. This is not an HTTP/browser,
process-restart or live-backup result, and real backup metadata remains unverified.

1. The core metadata read fault path is now hardened through both HTTP endpoints,
   history and Chromium; see the [measured scope and limits](results-2026-09-05-runtime-metadata-integrity.md).
   Nine reliability-summary fields now have field-local read isolation and
   explicit unreadable rows; see the [nested fault verification](results-2026-09-05-nested-audit-metadata-integrity.md).
   Selected usage/accounting/checkpoint/recovery summaries now also have
   [read isolation and browser fault tests](results-2026-09-05-runtime-summary-read-integrity.md).
   Report-audit, score, grounding and consistency detail renderers now validate
   their displayed shapes/counters locally; optional step logs have separate
   availability and cursor contracts. Other artifacts and nested payloads remain
   outside these contracts; reproduce their client failure before proposing changes.
2. New decision-utility research should target the already observed low trust
   and actionability, use a new protocol and disclose external-source checks.
   Do not append new reviewers to completed panels or claim estimated
   correction effort as measured time savings.
3. If supplementary Tool Calling is reopened, start a genuinely new retrieval/
   routing hypothesis. Do not tune AD or simply add more model calls to a
   candidate pool that lacks role-complete evidence.

These are proposals, not authorization. Distributed infrastructure, more agents
and code-package ingestion remain lower priority unless a concrete use case
changes the tradeoff.
