# The stated conclusion: two Chinese forms the rule missed, and gates it read as conclusions

**Date:** 2026-12-01 (UTC).
**Status:** offline, plus ten production reports read signed out with the
maintainer's own run IDs (`GET /api/runs/{id}/report` and `/decision`, and
the run record for four of them). No search or model request was made.
**Production:** the rule in `decision_verdict.py` changes in the change that
carries this file; the card, the comparison rows and the PDF card read its
answer through `GET /api/runs/{id}/decision` and change with it. No prompt,
score or applicability rule changed.
**Follows:** [the conclusion a decision-support report states](results-2026-11-18-decision-conclusion-wording.md).

## Why

Production run `20261130T232558Z-8246…` (2026-11-30) was the first
decision-support run of `deepseek-v4.1-flash`, the production default since
that day. It was a Chinese report asked for an R&D head (企业研发负责人)
deciding whether to start a pilot (是否启动试点). The report states its
conclusion twice:

- at the end of the executive summary: 关键结论（决策支持模式）：对"是否启动试点"这一决策，本报告给出 **DEFER（暂缓）** 结论——原因并非机会不存在，而是……
- at the end of the recommendations, followed by its four evidence
  conditions: **决策适用性结论：** 对"是否启动试点"，本报告给出 **DEFER（暂缓）**。

`GET /decision` answered `not_stated`, and the card said 报告没有给出明确结论.

## Why the rule missed them

Read by taking each sentence apart under the rule of `origin/main` (`b1ade35`):

1. **The first label carries an aside.** "关键结论（决策支持模式）：" puts a
   bracketed note between the noun and its colon, and the Chinese label
   allowed none. No other tie was in the sentence: "本报告给出 X 结论" (this
   report gives an X conclusion) was not one.
2. **"是否" in the decision's own name.** Both sentences quote the decision as
   the reader typed it, "是否启动试点". "是否" (whether) is one of the words
   that, standing between a tie and the verdict word, unsay it. The second
   sentence's label was read, and this alone hid its DEFER: with the quoted
   name written without "是否", the old rule reads it. The word standing after
   the label rather than at its head was not a cause.

## What the rule now reads

- **A label may carry an aside before its colon**, in Chinese and in English
  ("Key conclusion (decision-support mode): DEFER"), unless the label or the
  aside is a condition ("关键结论（若试点获批）：GO").
- **A quotation closed before the verdict word counts as its marks**, both for
  what unsays the word and for how far the word may stand from its tie. Its
  words are mentioned, not said. A quotation still open at the word holds the
  word, and is read as it stands ("结论：“不建议 DEFER”的说法……" states nothing).
- **"本报告给出 X" is a tie:** this report, this assessment, this text or "we",
  at most an adverb (最终, 明确, 据此, 因此, 在此), then 给出, 作出, 做出 or 得出.
  "本报告可给出 NO_GO" says what it may give and is not read; "不给出",
  "未给出" and "允许给出" were refused before and still are.

## Gates it read as conclusions

Writing the new tie meant asking what else in its shape is not a conclusion.
Five forms were, under the old rule, and are now refused. They are sentences
written for the tests in the shape of the gated plan the writer's contract asks
for, not lines from any report: none of the reports below contains one.

| Sentence | Old rule | Now | Why |
|---|---|---|---|
| 本报告的结论不是 GO。 / 该决策结论不会是 NO_GO。 | GO / NO_GO | none | the negation stood inside the tie (结论…是), where nothing was checked |
| 本报告给出的结论是否为 DEFER，取决于…… | DEFER | none | as above, "是否" inside the tie |
| If the pilot passes, the conclusion is GO. / However, when module data arrive, the recommendation is GO. | GO | none | a condition opening the clause makes it a gate |
| 如果证据满足，结论为 GO。 / 若阶段 2 通过，决策建议为 GO。 | GO | none | the same, in Chinese |
| 决策结论为 NO_GO（否决）的触发条件：…… | NO_GO | none | "the trigger conditions of NO_GO" names a gate |

A gate read as a conclusion beside a report's real DEFER turns the card into
"the report states conclusions that disagree", which is the worse error; the
[2026-11-18 rule](results-2026-11-18-decision-conclusion-wording.md) already
refused the mirror form, "NO_GO if…".

The condition is looked for in the clause before the tie, which ends at a
semicolon. In Chinese 如果, 假如, 倘若, 若 (not 若干), 一旦 and 只要 count
anywhere in that clause; in English if, when, whenever, once (not "once
again"), should, in case and in the event count where they open the clause or
follow a comma or a bracket, so "Given that efficiency drops when modules
heat up, the conclusion is DEFER" is still read. "Unless" and "until" are not
conditions, as before: "Unless freedom to operate is confirmed, the
recommendation is NO_GO" concludes now.

## The reports, read by both rules

Old rule: `origin/main` at `b1ade35`, the deployed revision. New rule: this
change. Every statement each rule lists was compared, not only the status.

| Reports | Count | Decision-support | Stated, old → new | Changed |
|---|---|---|---|---|
| Production, read signed out on 2026-12-01 | 10 | 4 | 3 → 4 | 1: the run above, not stated → DEFER, both of its statements |
| Saved locally under `outputs/` | 1,879 | 1 | 1 → 1 | 0 |
| Public samples (`examples/`: 12 reports and one reviewer-notes file) | 13 | 1 | 1 → 1 | 0 |
| Report fixtures (`tests/fixtures/`) | 1 | 0 | 0 → 0 | 0 |

The four production decision-support reports: two English and one Chinese
from `qwen3.8-2.4t-a95b` (2026-11-18, -20, -27), all DEFER and unchanged, and
the Chinese one above. The six others are not in decision-support mode and
state nothing under either rule.

**Which statement the card quotes.** Both statements of the run above are
lines of their own (a label), so the card quotes the first, in the executive
summary, as it would for any report; its reason is in the same sentence. The
second, with its four evidence conditions and the sentence after them ("在该
门槛满足前，GO 不成立，NO_GO 亦不成立", which states neither), is listed among
the statements.

**Putting each defect back.** 23 defects, one for each new guard and for each
condition word with a test of its own, were put back one at a time; each time
at least one test assertion failed.

## What this does not show

- **Recall is still not measured.** Four decision-support reports from two
  models exist to read, and the rule now takes all four. No English report
  from `deepseek-v4.1-flash` has been read.
- **A decision name written without quotation marks** that contains "是否"
  or "whether" ("对是否启动试点这一决策，本报告给出 DEFER") is still read as
  unsaid. The rule cannot tell that name from the writer asking.
- **A framing clause that opens with "when" or "if"** ("When all the
  evidence is weighed, the conclusion is DEFER") is now read as a gate and
  states nothing. A report that says its conclusion only that way gets the
  "no clear conclusion" card; the reports read here each say it at least
  twice.
- The [fixed conclusion line](results-2026-11-18-decision-conclusion-wording.md#a-fixed-conclusion-line-proposed-not-done)
  proposed on 2026-11-18 would make reading exact. It is still not done: it
  is a prompt change, and it needs a pre-registered paid comparison.
