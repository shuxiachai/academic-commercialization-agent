# Model Studio output budgets

## Why the crew names a budget

Issue [#867](https://github.com/shuxiachai/academic-commercialization-agent/issues/867)
reported two Japanese report-writer answers cut at the output limit. A separate
synthetic comparison on 2026-12-09 found the same smaller omitted-request limit
in Singapore. The maintainer accepted Singapore validation while asking that
the region, endpoint and request settings remain explicit
([clarification](https://github.com/shuxiachai/academic-commercialization-agent/issues/867#issuecomment-7552890090)).

The logical `qwen` provider covers Model Studio calls, including DeepSeek model
IDs served there. It now requests 64,000 tokens for streamed crew calls and
16,000 for plain calls, matching the direct DeepSeek path. Streamed calls bound
the wait between chunks; plain calls must receive the whole answer within the
HTTP timeout. The plain-call value is that existing policy, not a live result
from this comparison. Other providers keep their existing policy.

A refusal that names a smaller output limit lowers the budget and retries.
Later calls reuse that ceiling for the same endpoint and model without raising
a smaller request. The existing fallback already implements this; the change
adds Model Studio request budgets and offline SDK-boundary coverage.

## Live comparison

Both calls used `ap-southeast-1` (Singapore), international account,
Default Workspace, and the Chat Completions base URL:

```text
https://ws-kwl6t0tyyk90xyrb.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1
```

Requested and returned model: exactly `deepseek-v4.1-flash`. Both calls set
`stream=true`, `stream_options.include_usage=true` and `enable_thinking=false`
(the last through SDK `extra_body`). The only supplied request-body difference
was omission versus `max_tokens=64000`. Sampling settings were omitted in both.
The omitted request ran first; each condition was sampled once.

| Requested max_tokens | HTTP | Finish reason | Input tokens | Cached input | Output tokens | Total tokens | Elapsed |
|---|---|---|---|---|---|---|---|
| omitted | 200 | length | 94 | 0 | 8,192 | 8,286 | 74.658 s |
| 64,000 | 200 | stop | 94 | 0 | 46,815 | 46,909 | 375.918 s |

These are provider-reported counts. Reasoning token details were not returned;
missing details were not converted to zero. Both calls finished before the
900-second timeout. SDK retries, redirects and inherited environment proxies
were disabled. Exactly two requests were sent for this comparison.

The [credential-free JSON evidence](data/model-studio-output-budget.json)
contains the exact SDK request parameters, fixed synthetic prompt, timestamps,
probe identity, SDK versions, observed usage and comparison arithmetic. The
prompt requests 200 Japanese sections about a fictional greenhouse, each at
least 200 characters. Its SHA-256 is
`a46835e135c35e36a291edbf4a995fa8b66147ea18502347d7e780b2dd4c7e0e`.
Generated prose was not saved; section completeness and quality were not judged.

## Requested-maximum probe

Following [the review request](https://github.com/shuxiachai/academic-commercialization-agent/pull/926#issuecomment-7570804781),
one additional request used the same Singapore endpoint and exact model with
`max_tokens=1000000`. The prompt was `Reply with OK.`, with streaming, usage
collection and thinking disabled as above. The JSON evidence retains the
original request and observed response metadata under `maximum_probe`.

| UTC start | Requested max_tokens | HTTP | Finish reason | Input tokens | Output tokens | Total tokens | Elapsed |
|---|---|---|---|---|---|---|---|
| 2026-12-10 01:52:47 | 1,000,000 | 200 | stop | 8 | 2 | 10 | 1.352 s |

The local date was 2026-12-09 in America/Vancouver. The requested and returned
model were both `deepseek-v4.1-flash`. The request was **accepted**: there was
no range refusal or error text to add as a captured fallback fixture.

This establishes acceptance of the requested 1,000,000 budget on this path,
not generation of a million-token answer or proof against silent server-side
clamping. The actual generated-output ceiling remains unmeasured. No second
request, retry, other-model probe or thinking fallback followed this response.

An offline SDK replay uses the observed model/finish/usage with synthetic SSE
framing and answer text. It checks that the million-token parameter reaches
the wire and that a successful response neither retries nor learns a ceiling.
The existing smaller-limit refusal tests remain explicitly synthetic.

## Interpretation and limits

The [DeepSeek API reference](https://www.alibabacloud.com/help/en/model-studio/deepseek-api)
lists 393,216 as the default `max_tokens`, and the
[model page](https://www.alibabacloud.com/help/en/model-studio/deepseek-v4-1-flash)
lists the same maximum output (both checked 2026-12-09). The omitted request
instead ended at 8,192 with `length`. Naming 64,000 let this prompt generate
46,815 output tokens before `stop`, about 5.71 times the omitted response.

This supports naming a larger budget in this exact Singapore streaming,
non-thinking configuration. The reason for the documentation/runtime difference
is unknown. It does not prove a universal default across regions or accounts,
nor reproduce the production Beijing endpoint. The explicit response stopped
naturally: neither the full 64,000 ceiling nor the documented 393,216 maximum
was generated. The policy values are request budgets, not measured model maxima.

No plain-call, thinking-enabled or other-model live comparison was performed.
`qwen3.8-max`, `deepseek-v4-pro`, `deepseek-v4.1-flash-1017` and `qwen3.7-plus`
have offline request coverage but remain unmeasured here. All three live
requests returned 200, so the smaller-limit HTTP 400 refusals in the fallback tests are
synthetic examples of the documented error format, not captured live refusals.

## Cost

The public list-price estimate is US$0.0049293 for the omitted request and
US$0.0281031 for the explicit request: **US$0.0330324 combined**. Both started
and finished during off-peak hours (22:00–08:00 UTC+8). The
[Singapore International price](https://www.alibabacloud.com/help/en/model-studio/deepseek-v4-1-flash)
checked on 2026-12-09 was US$0.15 uncached input, US$0.003 cached input and
US$0.60 output per million tokens:

```text
USD = ((input - cached_input) * 0.15 + cached_input * 0.003 + output * 0.60) / 1,000,000
```

Actual invoice cost, account discounts and free-quota application were not
verified. These two calls used 55,195 total tokens. Earlier 403 attempts and
the separate short access check are excluded from this comparison and estimate.
No key, real report, private source text or generated answer is in the evidence.

The additional requested-maximum probe ran during Singapore peak hours. Its
8 uncached input and 2 output tokens give a separate list-price estimate of
**US$0.0000048**, at US$0.30 input and US$1.20 output per million tokens.
The combined estimate for the three documented calls is **US$0.0330372**.
Invoice cost and free-quota application remain unverified.
