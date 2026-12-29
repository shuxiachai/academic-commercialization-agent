"""Per-run token accounting and cost estimation.

This collector observes Crew nodes only. Planning, translation, inline PDF
extraction and source retrieval are outside its scope. Explicit exclusions
do not establish that any of those stages ran or that they were free.

Two things this module keeps separate on purpose.

**Tokens are measured; cost is estimated.** Token counts come from the
provider's own usage reporting and are facts. Turning them into dollars needs
a price the program cannot verify, and published prices change. So tokens are
always reported, cost only when a price is available, and every cost carries
the basis it was computed from. A cost of $0.00 for a model with no known
price would be the worst possible output: a confident number that reads as
"this run was free".

**`prompt_tokens` does not mean the same thing across providers.** CrewAI
merges every provider into one UsageMetrics shape, but fills it from APIs that
disagree:

    OpenAI / DeepSeek / Qwen  prompt_tokens is the whole input, and
                              cached_prompt_tokens is a *subset* of it
    Anthropic           input_tokens *excludes* cache reads and cache writes,
                        which are reported as separate disjoint counters

Billing both at full rate under the OpenAI reading, or subtracting cache reads
under the Anthropic one, produces a wrong number in the direction nobody
checks — cache hits are cheap, so the error is small per request and
compounds silently across a long run. `_billable_prompt_tokens` is where that
distinction lives.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

# USD per 1,000,000 tokens: (input, cached_input, output).
#
# NOT AUTHORITATIVE. Provider prices change, and a stale entry here reports a
# confident wrong number rather than failing — the exact failure mode this
# module exists to avoid. Most estimates are stamped with PRICES_AS_OF; models
# added after that shared census carry their own date rather than falsely
# restamping every older row. LLM_PRICE_PER_MTOK overrides the table without a
# code change. Verify against the provider's pricing page before quoting a
# figure from this project.
PRICES_AS_OF = "2026-05"

_PRICING: dict[str, tuple[float, float, float]] = {
    # DeepSeek's own API, read from api-docs.deepseek.com/quick_start/pricing
    # on 2026-11-12. The page lists deepseek-flash and deepseek-v4-pro, each at
    # a peak price (01:00-04:00 and 06:00-10:00 UTC on working days) and half
    # of it otherwise. A node's usage does not say when it ran, so the row is
    # the peak price: the figure can overstate and cannot understate.
    # deepseek-chat is not on the page. The API still accepts it and its
    # responses name deepseek-flash as the model that answered, so it is
    # priced as that; its row from 2026-05 (0.27 / 0.07 / 1.10) was under the
    # peak price on input and output.
    # deepseek-v4-pro ($1.32 / $0.044 / $3.96 there) has no row on purpose:
    # the same name is a Model Studio model at Alibaba's own price, which this
    # table does not have, and a row keyed by name alone would price both.
    "deepseek-flash":     (0.30, 0.006, 1.20),
    "deepseek-chat":      (0.30, 0.006, 1.20),
    "deepseek-reasoner":  (0.55, 0.14, 2.19),
    # DeepSeek V4 pricing varies by time. Use published peak rates so a fixed
    # soft stop never understates a request made during the expensive window.
    "deepseek-v4-flash":  (0.44, 0.014, 1.32),
    "gpt-4o":             (2.50, 1.25, 10.00),
    # Qwen3.5 Plus is tiered by context length and region. Use the highest
    # published China/global standard tier so a soft stop cannot understate a
    # long request; deployments can replace it with LLM_PRICE_PER_MTOK.
    "qwen3.5-plus":       (0.573, 0.115, 3.44),
    # Newer Qwen models, priced from third-party listings only: Alibaba's
    # official page could not be retrieved. Each row takes the highest figure
    # found, and cached input is charged at the full input rate, so a soft
    # stop can only overstate. qwen3.7-plus: China long-context tier
    # ¥6/¥24 per Mtok at ~¥7.1/USD. qwen3.8-max: the international $2/$6
    # list rate, above the China ¥12/¥36. qwen3.8-27b: Alibaba's page lists
    # Beijing ¥3/¥12 and Singapore ¥3.646/¥21.875 (~$0.51/$3.08); third-party
    # listings give up to $0.50/$3.20. The row takes the higher of each.
    "qwen3.7-plus":       (0.85, 0.85, 3.40),
    "qwen3.8-max":        (2.00, 2.00, 6.00),
    "qwen3.8-27b":        (0.52, 0.52, 3.20),
    # The public deployment rotates through Model Studio's free-quota models
    # (1M tokens per model, Beijing region, 90 days), so the rows below cover
    # that catalogue rather than one chosen model. Read from Alibaba's own
    # price pages on 2026-10-23, ¥ at ~7.1/USD, highest listed tier or region
    # so a soft stop can only overstate; cached input at the full input rate
    # where no cache price is printed. A free-quota run still shows the list
    # price: that is what the tokens would cost, not what was charged, and
    # the browser says so next to the figure.
    # qwen3.7-max: Singapore ¥18.736/¥56.207, cache hit ¥3.747, above the
    # Beijing ¥12/¥36. Matches qwen3.7-max-preview and the dated snapshots
    # by prefix; the preview is listed at the Beijing rate without caching.
    "qwen3.7-max":        (2.64, 0.53, 7.92),
    # qwen3.7-flash: Beijing top tier (256K<tokens≤1M) ¥1.2/¥4.8.
    "qwen3.7-flash":      (0.17, 0.17, 0.68),
    # qwen3.8-flash: Beijing ¥0.8/¥2.7, one tier.
    "qwen3.8-flash":      (0.12, 0.12, 0.38),
    "gpt-4o-mini":        (0.15, 0.075, 0.60),
    "gpt-4.1":            (2.00, 0.50, 8.00),
    "gpt-4.1-mini":       (0.40, 0.10, 1.60),
    # Anthropic, read from platform.claude.com/docs/en/about-claude/pricing on
    # 2026-12-29: base input, cache hit, output. Before the 2026-11-12 refresh,
    # this table had three Claude rows from 2026-05: none of the models the key
    # form suggests was priced, a current Opus resolved to the "claude-opus-4"
    # row at three times its rate, and Haiku 4.5 below its rate.
    # Each model now has its own row, even where prices agree. Only recognised
    # snapshot, alias and version suffixes may inherit a known model's price.
    # An unknown model must not borrow an older model's rate.
    "claude-fable-5-2":   (8.00, 0.20, 40.00),
    "claude-mythos-5-2":  (8.00, 0.20, 40.00),
    "claude-fable-5-1":   (10.00, 0.25, 50.00),
    "claude-mythos-5-1":  (10.00, 0.25, 50.00),
    "claude-fable-5":     (10.00, 1.00, 50.00),
    "claude-mythos-5":    (10.00, 1.00, 50.00),
    "claude-opus-5-6":    (4.00, 0.20, 20.00),
    "claude-opus-5-5":    (4.00, 0.20, 20.00),
    "claude-opus-5":      (5.00, 0.50, 25.00),
    "claude-opus-4-8":    (5.00, 0.50, 25.00),
    "claude-opus-4-7":    (5.00, 0.50, 25.00),
    "claude-opus-4-6":    (5.00, 0.50, 25.00),
    "claude-opus-4-5":    (5.00, 0.50, 25.00),
    "claude-opus-4-1":    (15.00, 1.50, 75.00),
    "claude-opus-4":      (15.00, 1.50, 75.00),
    "claude-sonnet-5-6":  (2.00, 0.10, 10.00),
    "claude-sonnet-5-5":  (2.00, 0.10, 10.00),
    "claude-sonnet-5":    (2.00, 0.20, 10.00),
    "claude-sonnet-4-6":  (3.00, 0.30, 15.00),
    "claude-sonnet-4-5":  (3.00, 0.30, 15.00),
    "claude-sonnet-4":    (3.00, 0.30, 15.00),
    # Haiku 5.5 is $0.10/$0.50 for prompts up to 100,000 tokens and
    # $0.50/$2.50 over. A node's usage is a sum over its requests and does not
    # say how long each prompt was, so this is the higher tier, like the
    # tiered Qwen rows: the figure can overstate and cannot understate.
    "claude-haiku-5-5":   (0.50, 0.05, 2.50),
    "claude-haiku-4-5":   (1.00, 0.10, 5.00),
}

_ANTHROPIC_PRICES_AS_OF = "2026-12-29"

_DEEPSEEK_PRICES_AS_OF = "2026-11-12"

_PRICING_BASIS_OVERRIDES = {
    "deepseek-flash": f"built-in DeepSeek Flash peak price, DeepSeek list price (as of {_DEEPSEEK_PRICES_AS_OF})",
    "deepseek-chat": (
        "built-in DeepSeek Flash peak price: deepseek-chat is answered by deepseek-flash "
        f"(as of {_DEEPSEEK_PRICES_AS_OF})"
    ),
    "deepseek-v4-flash": "built-in DeepSeek peak table (as of 2026-08-30)",
    "qwen3.5-plus": "built-in Qwen3.5 Plus peak tier (as of 2026-08-30)",
    "qwen3.7-plus": "built-in Qwen3.7 Plus upper bound, third-party listings (as of 2026-10-18)",
    "qwen3.8-max": "built-in Qwen3.8 Max upper bound, third-party listings (as of 2026-10-18)",
    "qwen3.8-27b": "built-in Qwen3.8 27B upper bound, Alibaba and third-party listings (as of 2026-10-19)",
    "qwen3.7-max": "built-in Qwen3.7 Max upper bound, Alibaba Singapore list price (as of 2026-10-23)",
    "qwen3.7-flash": "built-in Qwen3.7 Flash upper bound, Alibaba Beijing top tier (as of 2026-10-23)",
    "qwen3.8-flash": "built-in Qwen3.8 Flash upper bound, Alibaba Beijing list price (as of 2026-10-23)",
    **{
        name: f"built-in Anthropic list price (as of {_ANTHROPIC_PRICES_AS_OF})"
        for name in _PRICING if name.startswith("claude-")
    },
    "claude-haiku-5-5": f"built-in Claude Haiku 5.5 upper tier, Anthropic list price (as of {_ANTHROPIC_PRICES_AS_OF})",
}

# Anthropic bills a cache *write* above the normal input rate. Cache reads are
# already covered by the cached_input column above.
_CACHE_WRITE_MULTIPLIER = 1.25


class _Price:
    __slots__ = ("input", "cached", "output", "basis")

    def __init__(self, input_: float, cached: float, output: float, basis: str) -> None:
        self.input = input_
        self.cached = cached
        self.output = output
        self.basis = basis


def _normalize_model(model: str) -> str:
    """Strip the provider prefix while retaining model and snapshot suffixes.

    Model ids may arrive with a provider prefix or as bare names. The pricing
    lookup, not normalisation, decides whether a suffix may inherit a rate.
    """
    name = (model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[1]
    return name


def _is_price_suffix(key: str, suffix: str) -> bool:
    """Recognise aliases and snapshot dates, not distinct model generations."""
    if suffix in ("latest", "preview") or re.fullmatch(r"v[0-9]+", suffix):
        return True

    # Qwen and DeepSeek also use MMDD snapshot names. Use a leap year
    # for validation because the model name does not specify a year.
    if key.startswith(("qwen", "deepseek-")) and re.fullmatch(r"[0-9]{4}", suffix):
        suffix = "2000" + suffix

    if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", suffix):
        return False

    try:
        date.fromisoformat(suffix)
    except ValueError:
        return False
    return True


def _price_from_env() -> _Price | None:
    """LLM_PRICE_PER_MTOK as "input:output" or "input:output:cached"."""
    raw = os.getenv("LLM_PRICE_PER_MTOK", "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) not in (2, 3):
        return None
    try:
        values = [float(p) for p in parts]
    except ValueError:
        return None
    if any(not math.isfinite(v) or v < 0 for v in values):
        return None
    input_, output = values[0], values[1]
    # Default the cache-read rate to the full input rate rather than to zero:
    # guessing that cache reads are free would understate the bill, and a
    # deployer who cares about the distinction can pass the third field.
    cached = values[2] if len(values) == 3 else input_
    return _Price(input_, cached, output, "env LLM_PRICE_PER_MTOK")


def price_for(
    model: str,
    *,
    allow_env_override: bool = True,
) -> _Price | None:
    """Rates for `model`, or None when the model is not priced.

    None is a real answer here, not an error: it makes the caller report
    tokens without a dollar figure instead of inventing one.
    """
    if allow_env_override:
        env = _price_from_env()
        if env is not None:
            return env
    name = _normalize_model(model)
    if name in _PRICING:
        basis = _PRICING_BASIS_OVERRIDES.get(
            name,
            f"built-in table (as of {PRICES_AS_OF})",
        )
        return _Price(*_PRICING[name], basis=basis)
    # Prefer the longest matching model name, but only when the remainder
    # is a recognised suffix rather than a different model or generation.
    for key in sorted(_PRICING, key=len, reverse=True):
        if name.startswith(key + "-") and _is_price_suffix(key, name[len(key) + 1:]):
            basis = _PRICING_BASIS_OVERRIDES.get(
                key,
                f"built-in table (as of {PRICES_AS_OF})",
            )
            return _Price(*_PRICING[key], basis=basis)
    return None


def _is_anthropic_shaped(model: str, llm: Any = None) -> bool:
    """Whether cache tokens are reported *outside* prompt_tokens."""
    if llm is not None:
        module = type(llm).__module__ or ""
        if "anthropic" in module or "bedrock" in module:
            return True
    return "claude" in _normalize_model(model)


def _billable_prompt_tokens(
    prompt_tokens: int, cached_tokens: int, *, anthropic_shaped: bool
) -> int:
    """Input tokens charged at the full rate, cache reads excluded.

    See the module docstring: subtracting under the wrong convention is the
    silent error this function exists to prevent.
    """
    if anthropic_shaped:
        return max(prompt_tokens, 0)
    return max(prompt_tokens - cached_tokens, 0)


def _total_tokens(metrics: Any, *, anthropic_shaped: bool) -> int:
    """Every token the provider processed for one agent.

    CrewAI's total_tokens is input plus output. On the OpenAI-shaped providers
    that is everything, cached input being a part of the input. On Anthropic
    the input counter leaves out what was written to or read from the prompt
    cache, and CrewAI turns that cache on: in the first run through Anthropic
    (2026-11-12) each node's whole prompt was a cache write and its "input"
    four tokens, so the run was recorded as 30,701 tokens of the 155,654 it
    was billed for. The cost formula above already added the two counters;
    the total, which is the number the page shows, did not.
    """
    reported = int(getattr(metrics, "total_tokens", 0) or 0)
    if not anthropic_shaped:
        return reported
    return sum(int(getattr(metrics, name, 0) or 0) for name in (
        "prompt_tokens", "cached_prompt_tokens", "cache_creation_tokens", "completion_tokens"))


@dataclass(frozen=True)
class AgentUsage:
    """What one agent spent. `cost_usd` is None when the model has no price."""

    role: str
    model: str
    prompt_tokens: int = 0
    cached_prompt_tokens: int = 0
    cache_creation_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    requests: int = 0
    cost_usd: float | None = None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "role": self.role,
            "model": self.model,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "requests": self.requests,
            "cost_usd": self.cost_usd,
        }
        # Omitted when zero so the common case stays readable; a reader who
        # sees no cache line can conclude there was no caching.
        if self.cached_prompt_tokens:
            data["cached_prompt_tokens"] = self.cached_prompt_tokens
        if self.cache_creation_tokens:
            data["cache_creation_tokens"] = self.cache_creation_tokens
        if self.reasoning_tokens:
            data["reasoning_tokens"] = self.reasoning_tokens
        return data


@dataclass(frozen=True)
class RunUsage:
    """Observed Crew-node usage, not an end-to-end provider invoice."""

    agents: tuple[AgentUsage, ...] = ()
    total_tokens: int = 0
    total_requests: int = 0
    cost_usd: float | None = None
    #: False when a node has no usable price/usage or configured pricing fails.
    #: This flag is only about the observed Crew-node scope. The cost above is
    #: then a partial sum, and presenting it as the total would understate the
    #: bill by an unknown amount.
    cost_complete: bool = True
    unpriced_models: tuple[str, ...] = ()
    price_basis: str = ""
    collection_error: str | None = field(default=None)
    pricing_warnings: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "total_tokens": self.total_tokens,
            "total_requests": self.total_requests,
            "cost_usd": self.cost_usd,
            "cost_complete": self.cost_complete,
            "agents": [a.as_dict() for a in self.agents],
            # Scope is independent of temporal completeness and price coverage.
            # Excluded stages may not have run; these are omissions from this
            # collector, not fabricated observations of additional spending.
            "accounting_scope": "crew_nodes",
            "excluded_stages": ["search_planning", "translation", "pdf_extraction", "source_retrieval"],
            "end_to_end_cost_complete": False,
        }
        if self.pricing_warnings:
            data["pricing_warnings"] = list(self.pricing_warnings)
        if self.price_basis:
            data["price_basis"] = self.price_basis
        if self.unpriced_models:
            data["unpriced_models"] = list(self.unpriced_models)
        if self.collection_error:
            data["collection_error"] = self.collection_error
        return data


def cost_for(
    model: str,
    metrics: Any,
    *,
    llm: Any = None,
    allow_env_override: bool = True,
) -> float | None:
    """USD for one agent's usage, or None when the model has no price."""
    price = price_for(model, allow_env_override=allow_env_override)
    if price is None:
        return None

    prompt = int(getattr(metrics, "prompt_tokens", 0) or 0)
    cached = int(getattr(metrics, "cached_prompt_tokens", 0) or 0)
    created = int(getattr(metrics, "cache_creation_tokens", 0) or 0)
    completion = int(getattr(metrics, "completion_tokens", 0) or 0)
    # Reasoning tokens are billed as output and are already inside
    # completion_tokens for every provider CrewAI supports, so adding them
    # again would double-charge the most expensive category.

    billable = _billable_prompt_tokens(
        prompt, cached, anthropic_shaped=_is_anthropic_shaped(model, llm)
    )
    usd = (
        billable * price.input
        + cached * price.cached
        + created * price.input * _CACHE_WRITE_MULTIPLIER
        + completion * price.output
    ) / 1_000_000
    # Finite rates can still overflow when multiplied or summed. Unknown is
    # safer than Infinity, which survives json.dumps defaults but fails HTTP.
    return round(usd, 6) if math.isfinite(usd) and usd >= 0 else None


def collect_usage(crew: Any) -> RunUsage:
    """Read per-agent token usage off a finished (or failed) crew.

    Never raises. A crash while accounting for a run must not destroy the run
    it was accounting for, and this is called on the failure path too — where
    the numbers matter most, because a run that died halfway still spent
    whatever it spent before dying.
    """
    try:
        return _collect_usage(crew)
    except Exception as exc:  # noqa: BLE001 - accounting must never fail a run
        return RunUsage(cost_complete=False, collection_error=f"{type(exc).__name__}: {exc}"[:200])


def _collect_usage(crew: Any) -> RunUsage:
    agents: list[AgentUsage] = []
    unpriced: list[str] = []
    bases: list[str] = []
    total_cost = 0.0
    complete = True
    warnings: list[str] = []
    if os.getenv("LLM_PRICE_PER_MTOK", "").strip() and _price_from_env() is None:
        # Retain the existing documented table fallback for malformed overrides,
        # but never silently call that the configured, complete estimate. Values
        # are deliberately absent from this diagnostic and from the browser.
        warnings.append("invalid_price_override")
        complete = False

    for agent in getattr(crew, "agents", None) or ():
        llm = getattr(agent, "llm", None)
        summarize = getattr(llm, "get_token_usage_summary", None)
        if summarize is None:
            # getattr rather than attribute access throughout: `crew` is a
            # duck-typed seam in tests, and an agent whose llm cannot report
            # usage should drop out of the accounting rather than abort it.
            complete = False
            warnings.append("missing_node_usage")
            continue
        metrics = summarize()
        model = str(getattr(llm, "model", "") or "")
        cost = cost_for(model, metrics, llm=llm)
        if cost is None:
            complete = False
            if model not in unpriced:
                unpriced.append(model or "(unnamed model)")
        else:
            total_cost += cost
            price = price_for(model)
            if price is not None and price.basis not in bases:
                bases.append(price.basis)

        agents.append(AgentUsage(
            # Stripped: roles come from a YAML block scalar and keep its
            # trailing newline, which then lands inside a JSON string and
            # breaks every table that lines these up in a column.
            role=str(getattr(agent, "role", "") or "").strip(),
            model=model,
            prompt_tokens=int(getattr(metrics, "prompt_tokens", 0) or 0),
            cached_prompt_tokens=int(getattr(metrics, "cached_prompt_tokens", 0) or 0),
            cache_creation_tokens=int(getattr(metrics, "cache_creation_tokens", 0) or 0),
            completion_tokens=int(getattr(metrics, "completion_tokens", 0) or 0),
            reasoning_tokens=int(getattr(metrics, "reasoning_tokens", 0) or 0),
            total_tokens=_total_tokens(metrics, anthropic_shaped=_is_anthropic_shaped(model, llm)),
            requests=int(getattr(metrics, "successful_requests", 0) or 0),
            cost_usd=cost,
        ))

    if not math.isfinite(total_cost):
        warnings.append("nonfinite_total")
        complete = False
    known_costs = any(agent.cost_usd is not None for agent in agents)
    return RunUsage(
        agents=tuple(agents),
        total_tokens=sum(a.total_tokens for a in agents),
        total_requests=sum(a.requests for a in agents),
        # A partial sum is still worth reporting -- it is a floor on the bill
        # -- but only next to the flag saying it is a floor.
        cost_usd=round(total_cost, 6) if known_costs and math.isfinite(total_cost) else None,
        cost_complete=complete and bool(agents),
        unpriced_models=tuple(unpriced),
        price_basis=" + ".join(bases),
        pricing_warnings=tuple(dict.fromkeys(warnings)),
    )
