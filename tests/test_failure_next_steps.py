"""What the run page offers when a run did not finish, cause by cause.

A run on the live site (2026-11-15) used an OCR model. It failed two minutes
in, at the evidence step, after nine requests and 44,338 tokens whose answers
were 250 to 300 tokens each. The page said "did not pass the evidence-quality
checks. Retry the analysis.", and its one prominent button was "Resume from
checkpoint": the same step, on the same model, for another of the day's runs.

The cause's code and how a failure is classified are the API's and are not
touched here (api/runs.py). What is held here is display: one table,
``FAILURE_NEXT`` in web/static/js/run.js, that says for each code which
action is the main one, and the functions that read it. The page's own run.js
and i18n.js run in Node.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import get_args

import pytest

from academic_agent import check_rejections, checkpoint_runtime
from api import models, runs

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "web" / "static" / "js"
RUN_JS = (JS / "run.js").read_text(encoding="utf-8")

_HARNESS = """
    globalThis.localStorage = { getItem: () => null, setItem: () => {} };
    globalThis.document = { querySelectorAll: () => [], documentElement: {} };
    const run = await import("./run.mjs");
    const i18n = await import("./i18n.js");
    const out = JSON.parse(process.argv[2]).map(([language, call, args]) => {
      i18n.setLanguage(language);
      if (call === "table") return run.FAILURE_NEXT;
      if (call === "constants") return { short: run.SHORT_EVIDENCE_ANSWER, roles: run.EVIDENCE_ROLES, steps: run.RESUME_STEPS, checks: [...run.QUALITY_CHECKS] };
      const value = run[call](...args);
      return value instanceof Set ? [...value] : value;
    });
    console.log(JSON.stringify(out));
"""

EN, ZH = "English", "Simplified Chinese"
OCR = "qwen-vl-ocr-2025-11-20"
ROLES = ("Academic Literature Analyst for x\n", "Patent Landscape Analyst for x\n",
         "Market and Competitive Intelligence Analyst for x\n", "Commercialization Readiness Scorer for x",
         "Technology Commercialization Report Writer", "Scientific Report Quality Reviewer")


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    node = shutil.which("node")
    assert node, "Node must execute the page's own module; skipping loses the seam"
    work = tmp_path_factory.mktemp("failure-next")
    (work / "run.mjs").write_text(RUN_JS.replace('import * as api from "./api.js";', "const api = {};"), encoding="utf-8")
    shutil.copy2(JS / "i18n.js", work / "i18n.js")
    (work / "harness.mjs").write_text(textwrap.dedent(_HARNESS), encoding="utf-8")

    def ask(*calls):
        done = subprocess.run([node, "harness.mjs", json.dumps(list(calls))], capture_output=True, text=True,
                              encoding="utf-8", cwd=work, check=False)
        assert done.returncode == 0, done.stderr[-1500:]
        return json.loads(done.stdout)

    return ask


def usage(per_answer=(280, 270, 290), requests=3, model=OCR, later=0):
    """A run's usage as the status carries it: three evidence analysts, then the three that follow."""
    answers = [*per_answer, later, later, later]
    return {"agents": [{"role": role, "model": model, "requests": requests if index < 3 or later else 0,
                        "completion_tokens": answer * (requests if index < 3 or later else 0)}
                       for index, (role, answer) in enumerate(zip(ROLES, answers, strict=True))]}


def guide(page, language=EN, **facts):
    facts = {"state": "failed", "funded_by": "own_keys", "resumable": True, "canModify": True, **facts}
    return page([language, "failureGuide", [facts]])[0]


# ── The table ──────────────────────────────────────────────────────────────

#: For each cause: the main action for a reader whose own keys paid, and for anyone else.
EXPECTED = {
    "quality_checks": ("resume", "resume"),
    "provider_response_format": ("resume", "resume"),
    "provider_content_blocked": ("keys", "again"),
    "provider_empty_answer": ("resume", "resume"),
    "provider_auth": ("keys", None),
    "provider_access_refused": ("keys", None),
    "provider_billing": ("keys", None),
    "provider_free_quota": ("keys", None),
    "provider_model_unavailable": ("keys", None),
    "provider_request_rejected": ("keys", None),
    "provider_output_limit": ("keys", None),
    "provider_rate_limited": ("resume", "resume"),
    "provider_unreachable": ("resume", "resume"),
    "provider_error": ("resume", "resume"),
    "topic_not_translated": ("keys", "again"),
    "insufficient_evidence": ("again", "again"),
    "timeout": ("again", "again"),
    "timeout_resumable": ("resume", "resume"),
    "run_time_limit": ("resume", "resume"),
    "server_restart": ("resume", "resume"),
    "cancelled": ("resume", "resume"),
    "unknown": ("resume", "resume"),
}


def test_the_table_has_a_row_for_every_cause_the_api_can_name(page):
    table = page([EN, "table", []])[0]
    api = {runs._UNKNOWN_FAILURE[0], runs._SERVER_RESTART_FAILURE[0], "cancelled", "timeout_resumable",
           *(category.code for category in runs._PUBLIC_FAILURE_CATEGORIES)}
    assert set(table) == api == set(EXPECTED)
    assert {code: tuple(row) for code, row in table.items()} == EXPECTED
    # One table, in one place: the page's other modules do not decide this again.
    assert RUN_JS.count("export const FAILURE_NEXT = {") == 1
    for name in ("app.js", "result.js"):
        assert "FAILURE_NEXT" not in (JS / name).read_text(encoding="utf-8"), name


@pytest.mark.parametrize("code", sorted(EXPECTED))
def test_each_cause_has_its_main_action_for_each_reader(page, code):
    own, other = EXPECTED[code]
    state = "cancelled" if code == "cancelled" else "timeout" if code.startswith("timeout") else "failed"
    mine = guide(page, state=state, error_code=code)
    assert mine["primary"] == own, code
    assert mine["keys"] == ({"provider_auth": "keys", "provider_billing": "keys"}.get(code, "model") if own == "keys" else None)
    # The deployment's keys: its model and its key are not the reader's to change.
    theirs = guide(page, state=state, error_code=code, funded_by="deployment")
    assert theirs["primary"] == other and theirs["keys"] is None
    # A run nobody's markers describe is read as the cautious one.
    assert guide(page, state=state, error_code=code, funded_by=None)["primary"] == other
    # Nothing to resume from: the same topic as a new run stands in for it.
    cold = guide(page, state=state, error_code=code, resumable=False)
    assert cold["primary"] == ("again" if own == "resume" else own)
    # Someone else's run: nothing here is theirs to do.
    assert guide(page, state=state, error_code=code, canModify=False) == {"primary": None, "keys": None, "suspect": None, "advice": ""}


@pytest.mark.parametrize("language", [EN, ZH])
@pytest.mark.parametrize("funded_by", ["deployment", "own_keys"])
@pytest.mark.parametrize(("raw", "code", "own", "site", "english", "chinese"), [
    ("Error code: 500 - Internal server error", "provider_error", "resume", "resume",
     ("The model provider had a fault of its own. Nothing in your topic or keys caused this. Retry later.",
      "Your model provider had a fault of its own. Nothing in your topic or keys caused this. Retry later."),
     ("模型服务商暂时出错，与你的课题和 API Key 无关。请稍后重试。",
      "你的模型服务商暂时出错，与你的课题和 API Key 无关。请稍后重试。")),
    ("Error code: 400 - data_inspection_failed", "provider_content_blocked", "keys", "again",
     ("The model provider's content check blocked this request. Reword the topic, then start again.",
      "Your model provider's content check blocked this request. Reword the topic, or name another model under API keys, then start again."),
     ("模型服务商的内容检查拦下了这次请求。请换一种说法描述课题，再重新开始。",
      "你的模型服务商的内容检查拦下了这次请求。请换一种说法描述课题，或在 API Key 里换一个模型，再重新开始。")),
    ("Error code: 403 - Forbidden", "provider_access_refused", "keys", None,
     ("The model provider refused access to this deployment. Nothing in your request caused this; the operator can find it by the run ID.",
      "Your model provider refused access. Your key may not be allowed to use this model, or the provider may not serve your region. Check both with the provider, then start again."),
     ("模型服务商拒绝了本站的访问。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
      "你的模型服务商拒绝了访问。你的 Key 可能无权使用这个模型，或者服务商不支持你所在的地区。请向服务商确认这两点，然后重新开始。")),
    ("Error code: 402 - Insufficient Balance", "provider_billing", "keys", None,
     ("The deployment's model provider account cannot be billed. Nothing in your request caused this; the operator can find it by the run ID.",
      "Your model provider account cannot be billed. Check its balance with the provider, then start again."),
     ("本站的模型服务商账户无法扣费。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。",
      "你的模型服务商账户无法扣费。请在服务商处检查余额，然后重新开始。")),
])
def test_provider_failures_reach_the_page_with_the_sentence_and_main_action(
    page, language, funded_by, raw, code, own, site, english, chinese,
):
    """The provider's error reaches the real page module in both languages and funding modes."""
    actual_code, sentence = runs._public_failure(raw, funded_by=funded_by)
    assert actual_code == code
    reader = int(funded_by == "own_keys")
    assert sentence == english[reader]
    facts = {"state": "failed", "error_code": actual_code, "error": sentence,
             "funded_by": funded_by, "resumable": True, "canModify": True}
    text, action = page([language, "failureText", [facts]], [language, "failureGuide", [facts]])
    assert text == (english if language == EN else chinese)[reader]
    assert action["primary"] == (own if reader else site)


def test_a_cause_the_table_does_not_know_is_treated_as_unknown(page):
    assert guide(page, error_code="a_code_from_the_future")["primary"] == "resume"
    assert guide(page, error_code=None)["primary"] == "resume"
    for state in ("running", "completed", "unknown", None):
        assert page([EN, "failureGuide", [{"state": state, "error_code": "quality_checks"}]])[0] is None, state


def test_a_cancelled_run_is_read_by_its_state_whatever_cause_it_carries(page):
    # The reader stopped it. A cause left on its record (a refusal met just before, a time limit) is
    # not why it ended, and must not send them to the key form or to a new run.
    for code in ("provider_auth", "timeout", "insufficient_evidence", "quality_checks", None):
        stopped = guide(page, state="cancelled", error_code=code, usage=usage())
        assert (stopped["primary"], stopped["keys"], stopped["suspect"]) == ("resume", None, None), code


def test_the_rule_about_a_models_name_is_written_once():
    kinds = (JS / "model_kind.js").read_text(encoding="utf-8")
    assert kinds.count("export const MODEL_KINDS = [") == 1 and "import " not in kinds
    pair = re.compile(r'\[\s*"[a-z]+",\s*/')          # ["ocr", /.../]: a kind beside its pattern
    assert len(pair.findall(kinds)) >= 8
    for path in sorted(JS.glob("*.js")):
        if path.name != "model_kind.js":
            assert not pair.search(path.read_text(encoding="utf-8")), f"{path.name} holds a copy of the rule"
    fields = (JS / "byok_fields.js").read_text(encoding="utf-8")
    assert 'import { MODEL_KINDS, modelKind } from "./model_kind.js";' in fields
    assert fields.count("MODEL_KINDS") == 2 + fields.count("MODEL_KINDS.")   # the import and the re-export, and its uses


# ── A model that cannot do the step ────────────────────────────────────────

@pytest.mark.parametrize("code", ["quality_checks", "provider_response_format"])
def test_a_model_of_another_kind_makes_changing_it_the_main_action(page, code):
    """Resuming would run the same step on the same model: for another of the
    day's runs, and most likely to the same end."""
    said = guide(page, error_code=code, model=OCR, otherKind=True, usage=usage(per_answer=(900, 950, 1000)))
    assert (said["primary"], said["keys"], said["suspect"]) == ("keys", "model", "kind")
    assert said["advice"] == (f"The model this run used, {OCR}, does not look like a general chat model. Change to a model "
                              "this project has measured before trying again: resuming repeats the same step on the model "
                              "that is saved now.")
    chinese = guide(page, ZH, error_code=code, model=OCR, otherKind=True)["advice"]
    assert chinese == f"这次运行用的模型 {OCR} 看起来不是通用对话模型。请先换成本项目实测过的模型再试：续跑会在当前保存的模型上重做同一步。"
    # Not the reader's model: no advice to change what they cannot change.
    theirs = guide(page, error_code=code, model=OCR, otherKind=True, funded_by="deployment")
    assert (theirs["primary"], theirs["suspect"], theirs["advice"]) == ("resume", None, "")
    # Another cause is not explained by the model's name.
    assert guide(page, error_code="provider_unreachable", model=OCR, otherKind=True)["suspect"] is None


@pytest.mark.parametrize("code", ["quality_checks", "provider_response_format"])
def test_answers_far_shorter_than_any_saved_run_point_at_the_model_too(page, code):
    said = guide(page, error_code=code, model="some-model", usage=usage())
    assert (said["primary"], said["keys"], said["suspect"]) == ("keys", "model", "short")
    assert said["advice"] == ("Each answer some-model gave in the evidence step was under 500 tokens, where every run this "
                              "project has saved wrote more. Change to a model this project has measured before trying "
                              "again: resuming repeats the same step on the model that is saved now.")
    assert "不到 500 token" in guide(page, ZH, error_code=code, model="some-model", usage=usage())["advice"]
    # Answers of ordinary length: the model is not the suspect, and resuming stays the main action.
    ordinary = guide(page, error_code=code, model="some-model", usage=usage(per_answer=(900, 700, 1200)))
    assert (ordinary["primary"], ordinary["suspect"], ordinary["advice"]) == ("resume", None, "")
    # The name is the plainer reason where both hold.
    assert guide(page, error_code=code, model=OCR, otherKind=True, usage=usage())["suspect"] == "kind"


def test_short_answers_are_read_from_the_three_evidence_analysts_only(page):
    def short(value):
        return page([EN, "shortEvidenceAnswers", [value]])[0]

    assert short(usage()) is True
    assert short(usage(per_answer=(499, 499, 499))) is True
    # One analyst at the measure is enough to say "not short": the rule is about a model that cannot do the step.
    assert short(usage(per_answer=(499, 499, 500))) is False
    assert short(usage(per_answer=(900, 700, 1200))) is False
    # Nothing said where the record says nothing: no usage, no requests, an analyst missing, other roles only.
    for silent in (None, {}, {"agents": []}, {"agents": "damaged"}, usage(requests=0),
                   {"agents": usage()["agents"][:2]}, {"agents": usage()["agents"][3:]}):
        assert short(silent) is None, silent
    # A run that reached the later steps is judged on its evidence answers all the same.
    assert short(usage(later=4000)) is True


def test_the_measure_and_the_roles_are_the_ones_measured():
    """Over the 269 saved runs with all three analysts on record
    (outputs/, 2026-11-16), no analyst averaged under 643 completion tokens
    a request; the run that prompted this averaged 250 to 300."""
    assert re.search(r"^export const SHORT_EVIDENCE_ANSWER = 500;", RUN_JS, re.M)
    roles = re.search(r"^export const EVIDENCE_ROLES = \[(.*?)\];", RUN_JS, re.M | re.S)[1]
    named = re.findall(r'"([^"]+)"', roles)
    assert named == ["Academic Literature Analyst", "Patent Landscape Analyst", "Market and Competitive Intelligence Analyst"]
    # The names are the crew's own: a renamed agent must fail here, not go unread.
    agents = (ROOT / "src" / "academic_agent" / "config" / "agents.yaml").read_text(encoding="utf-8")
    for name in named:
        assert re.search(rf"^\s+{re.escape(name)} for \{{research_topic\}}$", agents, re.M), name
    assert "643" in RUN_JS and "269" in RUN_JS, "The comment says what was measured"


# ── Beside "Resume from checkpoint" ────────────────────────────────────────

def test_the_note_beside_resume_says_what_it_costs_where_it_starts_and_on_which_model(page):
    def note(language=EN, **facts):
        return page([language, "resumeNote", [{"committed": ["retrieval"], **facts}]])[0]

    def same(language=EN, **facts):
        return note(language, model="qwen3.8-max", ranOn="qwen3.8-max", **facts)

    assert note(quota=True, model="qwen3.8-max", ranOn="qwen3.8-max") == (
        "Resuming uses one more of today's runs. It starts again at the evidence analysis and reuses what was saved "
        "before it. It will run on qwen3.8-max.")
    # A model changed since: the new one, and that it is not the one this run used.
    assert note(quota=True, model="qwen3.8-max", ranOn=OCR).endswith(
        f"It will run on qwen3.8-max, not on {OCR}, which this run used.")
    # No daily allowance on this deployment: nothing is said about one.
    assert note(quota=False, model="qwen3.8-max", ranOn="qwen3.8-max").startswith("Resuming starts again at the evidence analysis")
    # The model is not known to the page: no model is named, and the words hold on either one.
    assert note(quota=True, model=None, ranOn=OCR) == (
        "Resuming uses one more of today's runs. On the same model it starts again at the evidence analysis and reuses "
        "what was saved before it; on another model only the search results are reused.")
    # Further along.
    evidence = ["retrieval", "academic", "patent", "market"]
    assert "starts again at writing the report" in same(quota=True, committed=evidence)
    assert "starts again at the review and reuses" in same(quota=True, committed=[*evidence, "writer"])
    # Production, 2026-11-20: the run failed in scoring with the reviewer's
    # answer saved, and this line said "the review and scoring" while its
    # resume said "Run here: Scoring".
    assert "starts again at the scoring and reuses" in same(quota=True, committed=[*evidence, "writer", "reviewer"])
    assert same(ZH, quota=True, committed=[*evidence, "writer", "reviewer"]) == (
        "续跑会再用 1 次今日额度。它从评分重新开始，之前已保存的部分会沿用。它会在 qwen3.8-max 上运行。")
    assert same(ZH, quota=True, committed=[*evidence, "writer"]).startswith("续跑会再用 1 次今日额度。它从核查重新开始")
    assert "starts again at the evidence analysis" in same(quota=True, committed=["retrieval", "academic"])
    # Nothing to resume from: no note.
    for nothing in ([], None, ["academic"], "retrieval"):
        assert same(quota=True, committed=nothing) == "", nothing
    chinese = note(ZH, quota=True, model="qwen3.8-max", ranOn=OCR)
    assert chinese == (f"续跑会再用 1 次今日额度。会沿用已保存的检索结果，之后的每一步都要重做，因为保存的步骤只能由原来的模型沿用。"
                       f"它会在 qwen3.8-max 上运行，而不是这次运行所用的 {OCR}。")


# Where a run stopped, as the checkpoints it had saved: evidence, report, scoring.
STOPPED = {
    "evidence": ["retrieval", "academic"],
    "writing": ["retrieval", "academic", "patent", "market"],
    "scoring": ["retrieval", "academic", "patent", "market", "writer", "reviewer"],
}
SEARCH_ONLY = {
    EN: "The search results are reused. Every step after them runs again, because saved steps can only be reused on "
        "the model that made them.",
    ZH: "会沿用已保存的检索结果，之后的每一步都要重做，因为保存的步骤只能由原来的模型沿用。",
}
EITHER = {
    EN: "On the same model it starts again at {} and reuses what was saved before it; on another model only the "
        "search results are reused.",
    ZH: "如果仍用同一个模型，它从{}重新开始，并沿用之前已保存的部分；如果换了模型，则只沿用检索结果。",
}
STEP_NAMES = {
    EN: {"evidence": "the evidence analysis", "writing": "writing the report", "scoring": "the scoring"},
    ZH: {"evidence": "证据分析", "writing": "撰写报告", "scoring": "评分"},
}
AFTER = {EN: ("Resumed from the checkpoint.", " "), ZH: ("已从检查点续跑。", "")}
AS_BEFORE = {
    EN: {"evidence": "Resumed from the checkpoint: it starts again at the evidence analysis.",
         "writing": "Resumed from the checkpoint: it starts again at writing the report.",
         "scoring": "Resumed from the checkpoint: only the scoring runs again."},
    ZH: {"evidence": "已从检查点续跑，从证据分析重新开始。", "writing": "已从检查点续跑，从撰写报告重新开始。",
         "scoring": "已从检查点续跑，只重做评分。"},
}


@pytest.mark.parametrize("language", [EN, ZH])
@pytest.mark.parametrize("stopped", list(STOPPED))
def test_the_note_and_the_toast_say_what_another_model_reuses(page, language, stopped):
    """Saved steps are reused only by the model that made them. Both lines said
    only one step ran again when every step after the search did."""
    saved, step = STOPPED[stopped], STEP_NAMES[language][stopped]

    def both(model, ran_on):
        return page([language, "resumeNote", [{"committed": saved, "model": model, "ranOn": ran_on}]],
                    [language, "resumedToast", [saved, None, {"model": model, "ranOn": ran_on}]])

    started, gap = AFTER[language]
    note, toast = both("model-b", "model-a")
    assert note.startswith(SEARCH_ONLY[language]) and step not in note
    assert "model-b" in note and "model-a" in note
    assert toast == started + gap + SEARCH_ONLY[language]

    for model, ran_on in ((None, "model-a"), ("model-b", None), (None, None)):
        note, toast = both(model, ran_on)
        assert note.startswith(EITHER[language].format(step)), (model, ran_on)
        assert toast == started + gap + EITHER[language].format(step), (model, ran_on)

    note, toast = both("model-a", "model-a")
    assert step in note and SEARCH_ONLY[language] not in note and EITHER[language].format(step) not in note
    assert toast == AS_BEFORE[language][stopped]


@pytest.mark.parametrize("language", [EN, ZH])
def test_a_run_that_can_reuse_nothing_reads_the_same_on_any_model(page, language):
    saved, cold = STOPPED["scoring"], {"reused_nodes": [], "reason": "pipeline_revision"}
    for model in ("model-a", "model-b", None):
        note, toast = page(
            [language, "resumeNote", [{"committed": saved, "preview": cold, "model": model, "ranOn": "model-a"}]],
            [language, "resumedToast", [saved, cold, {"model": model, "ranOn": "model-a"}]])
        assert SEARCH_ONLY[language] not in note
        assert ("every step again" if language == EN else "从头重做每一步") in note
        assert toast == ("Resumed: every step runs again." if language == EN else "已续跑，将从头重做每一步。")


def test_the_own_keys_output_limit_sentence_names_the_room_and_points_at_resume(page):
    """A reader who can name the model learns how much room the report needs, then goes to the
    button that keeps the work already done: it is named as the button reads, in both languages."""
    code, sentence = runs._public_failure(
        "Technology Commercialization Report Writer: answer was cut at the model's output limit", funded_by="own_keys")
    facts = {"state": "failed", "error": sentence, "error_code": code, "funded_by": "own_keys"}
    english, chinese = page([EN, "failureText", [facts]], [ZH, "failureText", [facts]])
    assert english == sentence
    assert chinese == (
        "你填写的模型没写完回答就到了输出上限。撰写报告这一步要在一次回答里写出整篇报告："
        "实测的 436 份里，中位数 5,868 个 token，最长 13,506 个。"
        "请在“API Key”里换一个输出上限更大的模型，然后点“从检查点续跑”。")
    for text, button in ((english, "then press Resume from checkpoint"), (chinese, "然后点“从检查点续跑”")):
        assert "5,868" in text and "13,506" in text
        assert button in text


def test_output_limit_failure_line_adds_writer_tokens_only_when_recorded(page):
    """Issue #912: when the report writer's completion_tokens are on record,
    say how much it had written when it stopped (EN and ZH); without them,
    say nothing new."""
    code, sentence = runs._public_failure(
        "Technology Commercialization Report Writer: answer was cut at the model's output limit", funded_by="own_keys")
    base = {"state": "failed", "error": sentence, "error_code": code, "funded_by": "own_keys"}
    with_writer = {
        **base,
        "usage": {
            "agents": [
                {"role": ROLES[0], "model": "deepseek-v4.1-flash", "requests": 2, "completion_tokens": 1800},
                {"role": ROLES[4], "model": "deepseek-v4.1-flash", "requests": 1, "completion_tokens": 4096},
            ],
        },
    }
    en_with, zh_with = page([EN, "failureText", [with_writer]], [ZH, "failureText", [with_writer]])
    assert en_with == f"{sentence} This run's writer had written 4,096 tokens when it stopped."
    assert zh_with.endswith("这次运行的报告撰写步骤在停下时已写出 4,096 个 token。")

    # Without writer tokens (missing usage, missing writer entry, or zero tokens): say nothing new.
    for empty_usage in (
        None,
        {"agents": [{"role": ROLES[0], "model": "deepseek-v4.1-flash", "requests": 2, "completion_tokens": 1800}]},
        {"agents": [{"role": ROLES[4], "model": "deepseek-v4.1-flash", "requests": 1, "completion_tokens": 0}]},
    ):
        facts = {**base, "usage": empty_usage}
        en_no, zh_no = page([EN, "failureText", [facts]], [ZH, "failureText", [facts]])
        assert en_no == sentence
        assert "已写出" not in zh_no

    # outcomeSummary carries the same failure line.
    summary = page([EN, "outcomeSummary", [with_writer]])[0]
    assert "4,096 tokens" in summary


def test_a_quality_checks_failure_names_the_agent_and_the_check(page):
    """#1181: the page said only that the answers did not pass the checks."""
    code, sentence = runs._public_failure(
        "Task failed guardrail validation after 2 retries. Last error: Evidence validation failed")
    base = {"state": "failed", "error": sentence, "error_code": code, "funded_by": "deployment"}
    unknown = {**base, "quality_check_failure": {"agent": "academic", "check": "unknown_source_ids", "attempts": 3}}
    other = {**base, "quality_check_failure": {"agent": "writer", "check": "other", "attempts": 2}}
    own = {**unknown, "funded_by": "own_keys"}
    english = page(*([EN, "failureText", [facts]] for facts in (unknown, other, own, base)))
    chinese = page(*([ZH, "failureText", [facts]] for facts in (unknown, other, own, base)))
    assert english == [
        "The academic analyst's answer did not pass the analysis's checks in 3 attempts: "
        "a finding cited a source ID that is not among the run's sources.",
        "The report writer's answer did not pass the analysis's checks in 2 attempts.",
        "The academic analyst's answer did not pass the analysis's checks in 3 attempts: "
        "a finding cited a source ID that is not among the run's sources. "
        "If it happens again, name another model under API keys.",
        sentence,
    ]
    assert chinese == [
        "学术分析员的回答 3 次都没有通过评估的检查：有结论引用了本次来源里没有的编号。",
        "报告撰写员的回答 2 次都没有通过评估的检查。",
        "学术分析员的回答 3 次都没有通过评估的检查：有结论引用了本次来源里没有的编号。"
        "如果再次出现，请在“API Key”里换一个模型。",
        "模型的回答没有按要求的格式返回，因此没有通过评估的检查。",
    ]


def test_every_check_code_is_known_to_api_and_page_in_both_languages(page):
    """#1586: check_rejections.py, api/models.py and run.js must name the same codes."""
    api_codes = set(get_args(models.QualityCheckFailure.model_fields["check"].annotation))
    page_codes = set(page([EN, "constants", []])[0]["checks"])
    assert check_rejections.CHECK_CODES == api_codes == page_codes

    code, sentence = runs._public_failure(
        "Task failed guardrail validation after 1 retries. Last error: Reviewer output has blocking issues")
    base = {"state": "failed", "error": sentence, "error_code": code, "funded_by": "deployment"}
    for check in sorted(check_rejections.CHECK_CODES):
        facts = {**base, "quality_check_failure": {"agent": "reviewer", "check": check, "attempts": 2}}
        en, zh = page([EN, "failureText", [facts]], [ZH, "failureText", [facts]])
        assert en != sentence and "2 attempts" in en, check
        assert zh != "模型的回答没有按要求的格式返回，因此没有通过评估的检查。" and "2 次" in zh, check
        if check != "other":
            assert ": " in en and f"quality_check_{check}" not in en, check
            assert "：" in zh and f"quality_check_{check}" not in zh, check

    form = {**base, "quality_check_failure": {"agent": "scorer", "check": "score_citation_form", "attempts": 3}}
    assert page([EN, "failureText", [form]], [ZH, "failureText", [form]]) == [
        "The scorer's answer did not pass the analysis's checks in 3 attempts: "
        "a source ID in the reasons was not written in the required form.",
        "评分员的回答 3 次都没有通过评估的检查：评分理由里有来源编号没有按要求书写。",
    ]

    plan = {**base, "quality_check_failure": {"agent": "reviewer", "check": "correction_plan", "attempts": 2}}
    short = {**base, "quality_check_failure": {"agent": "reviewer", "check": "report_shortened", "attempts": 2}}
    assert page([EN, "failureText", [plan]], [ZH, "failureText", [plan]]) == [
        "The reviewer's answer did not pass the analysis's checks in 2 attempts: "
        "the list of corrections could not be used.",
        "审查员的回答 2 次都没有通过评估的检查：更正清单无法使用。",
    ]
    assert page([EN, "failureText", [short]], [ZH, "failureText", [short]]) == [
        "The reviewer's answer did not pass the analysis's checks in 2 attempts: "
        "the reviewed report was much shorter than the draft.",
        "审查员的回答 2 次都没有通过评估的检查：复核后的报告比草稿短得多。",
    ]


def test_a_resume_that_would_stop_at_the_same_output_limit_says_so(page):
    """A run that stopped at provider_output_limit stopped there because of
    its model, not of the request: the same model, resumed, stops there
    again (2026-12-09, issue #866). The note asks for another model first —
    and says so also where the page cannot tell which model a resume would
    use, rather than leaving the reader to walk into the same limit. Where
    the saved model is known to differ, the change has been made and the
    note keeps today's sentence. Only a run the reader's own key paid for
    carries it: a deployment run's model is the operator's, cannot be
    changed from the page, and its guide already gives it no action."""
    def note(language=EN, **facts):
        return page([language, "resumeNote", [{"committed": ["retrieval"], **facts}]])[0]

    limit = ("This run stopped at its model's output limit, and a resume is likely to stop there again: "
             "change the model under API keys first.")
    own = {"funded_by": "own_keys", "error_code": "provider_output_limit"}
    # The model the run used is the one a resume would use: the same limit.
    assert note(quota=True, model=OCR, ranOn=OCR, **own).endswith(limit)
    # The page cannot learn which model a resume would use: said, not left out.
    assert note(quota=False, model=None, ranOn=OCR, **own).endswith(limit)
    # Another model is saved since: what the sentence asked for is done.
    changed = note(quota=True, model="qwen3.8-max", ranOn=OCR, **own)
    assert limit not in changed and SEARCH_ONLY[EN] in changed
    # The deployment's key paid: no model for the reader to change here, so nothing said.
    for quota, model in ((True, OCR), (False, None)):
        assert limit not in note(quota=quota, model=model, ranOn=OCR, funded_by="deployment",
                                 error_code="provider_output_limit"), quota
    # Only this cause: the other endings keep the note they had.
    for code in (None, "timeout", "quality_checks", "provider_empty_answer", "provider_auth"):
        assert limit not in note(quota=True, model=OCR, ranOn=OCR, funded_by="own_keys", error_code=code), code
    assert note(ZH, quota=True, model=OCR, ranOn=OCR, **own).endswith(
        "这次运行是撞上模型的输出上限停下的，续跑很可能再次停在这里：请先在“API Key”里换一个模型。")


def test_the_steps_a_resume_can_start_at_are_the_checkpoints_own(page):
    steps = page([EN, "constants", []])[0]["steps"]
    assert [name for group in steps for name in group["nodes"]] == list(checkpoint_runtime.TASK_NODES), \
        "A node added to the pipeline needs a place here"
    assert [group["label"] for group in steps] == [
        "resume_step_evidence", "resume_step_writing", "resume_step_review", "resume_step_scoring"]


def test_a_resume_is_said_to_start_where_the_resumed_run_says_it_started(page):
    """The note beside Resume and the resumed run's own "Run here" line are
    two readings of one fact. On 2026-11-20 they disagreed: the note grouped
    the reviewer with the scorer and said "the review and scoring" for a run
    whose reviewer was saved; the resume reused it and said "Run here:
    Scoring". So the steps are the run page's stages, one for one, and for
    every point a run can stop at, the step named is the first stage the
    resume does not take whole from it (reusedStages)."""
    rows = page([EN, "stageStates", ["", "failed"]])[0]
    stages = [(row["id"], row["nodes"]) for row in rows if row["id"] != "sources"]
    steps = page([EN, "constants", []])[0]["steps"]
    assert [(step["stage"], step["nodes"]) for step in steps] == stages
    order = [row["id"] for row in rows]
    for saved in range(len(checkpoint_runtime.TASK_NODES)):
        committed = ["retrieval", *checkpoint_runtime.TASK_NODES[:saved]]
        step, reused = page([EN, "resumeStep", [committed]],
                            [EN, "reusedStages", [{"state": "reused", "reused_nodes": committed}]])
        first_run_here = next(stage for stage in order if stage not in reused)
        assert step["stage"] == first_run_here, committed
        label = {"evidence": "the evidence analysis", "report": "writing the report",
                 "review": "the review", "scoring": "the scoring"}[first_run_here]
        # Even if the summary lists every task, the API's actual prefix
        # determines the note's first stage.
        note = page([EN, "resumeNote", [{"committed": ["retrieval", *checkpoint_runtime.TASK_NODES],
            "preview": {"reused_nodes": committed, "reason": None}}]])[0]
        assert f"starts again at {label}" in note
    # Everything saved (a run that stopped after its scorer had answered): the last step.
    assert page([EN, "resumeStep", [["retrieval", *checkpoint_runtime.TASK_NODES]]])[0]["stage"] == "scoring"


def test_the_outcome_line_no_longer_carries_the_resume_sentence(page):
    """It is beside the button now, with the rest of what resuming means."""
    line = page([EN, "outcomeSummary", [{"state": "failed", "error": "The API's sentence.", "error_code": "quality_checks",
                                         "funded_by": "own_keys", "daily_charge": "charged",
                                         "checkpointing": {"committed_nodes": ["retrieval"]}}]])[0]
    assert line == "The API's sentence. This run counted toward today's quota."
    assert "outcome_charged_resume" not in RUN_JS


# ── A time limit with nothing saved ────────────────────────────────────────

TIME_LIMIT = {
    EN: ("The analysis reached its time limit. Nothing in your topic or keys caused this.",
         " Nothing was saved to resume from, so start a new run."),
    ZH: ("评估超出了时间限制。这不是你的课题或 API Key 的问题。", "没有保存下可以续跑的进度，请重新开始一次运行。"),
}


@pytest.mark.parametrize(("state", "code"), [("timeout", "timeout_resumable"), ("failed", "run_time_limit")])
def test_a_time_limit_names_the_checkpoint_only_where_there_is_one(page, state, code):
    """The API gives every timed-out run the same code and sentence. A run
    that saved nothing said "Resume from the last validated checkpoint" over
    buttons with no Resume among them (#1219)."""
    facts = {"state": state, "error_code": code, "error": "The API's sentence."}
    for language, (happened, advice) in TIME_LIMIT.items():
        cold, shared, warm, today = page(
            [language, "failureText", [{**facts, "resumable": False}]],
            [language, "failureText", [{**facts, "resumable": False, "canModify": False}]],
            [language, "failureText", [{**facts, "resumable": True}]],
            [language, "failureText", [facts]],
        )
        assert cold == happened + advice
        assert shared == happened
        # With a checkpoint, the sentence it had: the API's in English, the table's in Chinese.
        assert warm == today
        assert warm == "The API's sentence." if language == EN else "检查点" in warm
    # No other cause reads the argument.
    for other in sorted(set(EXPECTED) - {"timeout_resumable", "run_time_limit"}):
        for language in (EN, ZH):
            with_one, without = page(*([language, "failureText", [{**facts, "error_code": other, "resumable": resumable}]]
                                       for resumable in (True, False)))
            assert with_one == without, other


def test_the_page_draws_the_sentence_and_the_buttons_from_one_rule():
    """app.js's own openRun, on the reply that ends a run: the line, the toast and the actions."""
    node = shutil.which("node")
    assert node, "Node must execute the page's own module; skipping loses the seam"
    done = subprocess.run([node, str(ROOT / "tests/js/composer_contract.mjs"), "time_limit_without_a_checkpoint"],
                          capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASS time_limit_without_a_checkpoint" in done.stdout


def test_the_resume_toast_uses_the_model_pair_drawn_beside_its_button():
    app = (ROOT / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    handler = app[app.index("  if (canResume) {", app.index("function paintActions")):
                   app.index("  // An ended assessment can be edited", app.index("function paintActions"))]
    painter = app[app.index("async function paintResumeNote"):
                  app.index("// The notice's way out", app.index("async function paintResumeNote"))]
    assert "resumeModels = { model, ranOn: runView.runModel(facts?.usage) };" in painter
    assert "const models = resumeModels;" in handler
    assert "runView.resumedToast(saved, facts?.resume_preview, models)" in handler


# ── The page ───────────────────────────────────────────────────────────────

def test_the_running_note_names_the_history_without_assuming_the_sidebar_is_open(page):
    english, chinese = page([EN, "headerLabel", ["leave_note"]], [ZH, "headerLabel", ["leave_note"]])
    assert "history" in english.lower() and "left" not in english.lower()
    assert "历史" in chinese and "左" not in chinese


def test_the_running_note_respects_session_mode_and_language():
    """The actual header warns an anonymous key user to retain the link before leaving."""
    node = shutil.which("node")
    assert node, "Node must execute the page's own module; skipping loses the seam"
    done = subprocess.run([node, str(ROOT / "tests/js/composer_contract.mjs"), "running_leave_note"],
                          capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASS running_leave_note" in done.stdout


def test_the_lines_under_a_stopped_run_are_in_the_page_and_start_hidden():
    index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "web" / "static" / "css" / "workbench.css").read_text(encoding="utf-8")
    order = [index.index(f'id="{name}"') for name in ("run-outcome", "run-advice", "run-resume-note", "run-leave", "run-actions")]
    assert order == sorted(order), "Why it stopped, what its record suggests, what resuming means; then the buttons"
    for name in ("run-advice", "run-resume-note", "run-leave"):
        assert re.search(rf'<p class="run-outcome [a-z-]+" id="{name}" hidden>', index), name
    assert re.search(r'<button type="button" class="gate__switch" id="run-leave-notify" hidden></button>', index)
    # The advice is a caution. Its colour must be named with the pane, or the outcome line's own rule wins.
    assert re.search(r"^#pane-run \.run-advice \{ color: var\(--warning\); \}", css, re.M)
    assert not re.search(r"^\.run-advice \{", css, re.M)
    # On a phone the main action takes a row to itself, as "Resume" does.
    phone = css[css.index("#pane-run .pane__actions [data-resume-run] { grid-column: 1 / -1; }"):][:500]
    assert "#pane-run .pane__actions #run-fix," in phone and "#run-again.btn--primary { grid-column: 1 / -1; }" in phone
    app = (JS / "app.js").read_text(encoding="utf-8")
    # The rule about a model's name is the form's own, read from one module.
    assert 'import { modelKind } from "./model_kind.js";' in app
    assert "otherKind: Boolean(modelKind(ranOn))" in app
    assert app.count("runView.failureGuide(") == 1 and app.count("runView.resumeNote(") == 1


def test_the_operating_guide_says_what_the_page_offers_and_what_it_reads():
    guide = (ROOT / "docs" / "operating-guide.md").read_text(encoding="utf-8")
    for said in ("`FAILURE_NEXT` in `web/static/js/run.js`", "`quality_checks` and `provider_response_format`",
                 "`web/static/js/model_kind.js`", "averaged under 500 tokens", "the least was 643 over the\n269 on record",
                 "The cause's code and how a failure is classified are\nunchanged",
                 "This run produced no report, so there are no check results", '"worker failed", "hard timeout"',
                 "the model saved with it at that moment and not the one the run used"):
        assert said in guide, said
    # The figures in the prose are the module's.
    assert re.search(r"^export const SHORT_EVIDENCE_ANSWER = 500;", RUN_JS, re.M)


# ── The words ──────────────────────────────────────────────────────────────

def test_the_two_format_causes_say_what_happened_and_do_not_say_retry():
    """ "Retry the analysis." after a failure the model caused sends the
    reader back to the same failure. The sentence says what happened; what
    to do next is the page's buttons and the note beside them."""
    by_code = {category.code: category for category in runs._PUBLIC_FAILURE_CATEGORIES}
    for code in ("quality_checks", "provider_response_format"):
        category = by_code[code]
        for sentence in (category.message, category.own_keys):
            assert sentence and "Retry the analysis" not in sentence and "retry" not in sentence.lower(), sentence
        assert "did not come back in the form" in category.message
        assert "API keys" in category.own_keys and "another model" in category.own_keys
        # Still nobody's alert but the reader's: the operator is paged for causes only the operator can remove.
        assert category.deployment is None and code not in runs.OPERATOR_FAILURE_CODES
    table = RUN_JS[RUN_JS.index("const FAILURE_STRINGS = {"):RUN_JS.index("/** The sentence to show for why a run stopped")]
    for code in ("quality_checks", "provider_response_format"):
        for key in (code, f'"{code}:own_keys"'):
            sentence = re.search(rf'^\s+{re.escape(key)}: "([^"]+)",$', table, re.M)[1]
            assert "请重试" not in sentence and "没有按要求的格式返回" in sentence, sentence


def test_the_markers_and_codes_are_as_they_were():
    """Display only: which raw reason means which cause is not this change's."""
    by_code = {category.code: category.markers for category in runs._PUBLIC_FAILURE_CATEGORIES}
    assert by_code["quality_checks"] == ("guardrail", "blocking validation errors", "evidence validation failed",
                                         "final report validation failed")
    assert by_code["provider_response_format"] == ("response_format", "failed to convert text into a pydantic model",
                                                   "not json serializable", "jsondecodeerror", "invalid json")
    assert runs._public_failure("Evidence validation failed for the academic task")[0] == "quality_checks"
    assert runs._REFUND_REASONS == frozenset({"launch_failed", "provider_unreachable", "server_restart"}), \
        "what is given back is decided beside the rule itself (#1317 added the restart)"


def test_every_new_string_is_in_both_languages():
    english = RUN_JS[RUN_JS.index("const HEADER_STRINGS = {"):RUN_JS.index('  "Simplified Chinese": {', RUN_JS.index("const HEADER_STRINGS = {"))]
    chinese = RUN_JS[RUN_JS.index('  "Simplified Chinese": {', RUN_JS.index("const HEADER_STRINGS = {")):RUN_JS.index("export function headerLabel")]
    keys = ("advice_model_kind", "advice_model_short", "resume_note_quota", "resume_note_step", "resume_note_step_first",
            "resume_note_model", "resume_note_model_changed", "resume_note_output_limit", "resume_step_evidence",
            "resume_step_writing",
            "resume_step_review", "fix_model", "fix_keys", "leave_note", "leave_note_tab", "leave_notify")
    for key in keys:
        for table, pattern in ((english, r"[一-鿿]"), (chinese, None)):
            found = re.search(rf'^\s+{key}: "((?:[^"\\]|\\.)*)",$', table, re.M)
            assert found, key
            if pattern:
                assert not re.search(pattern, found[1]), key
            else:
                assert re.search(r"[一-鿿]", found[1]), key
        slots = [set(re.findall(r"\{(\w+)\}", re.search(rf'^\s+{key}: "((?:[^"\\]|\\.)*)",$', table, re.M)[1]))
                 for table in (english, chinese)]
        assert slots[0] == slots[1], key


def test_a_topic_never_turned_into_english_is_said_so_in_each_language(page):
    """Four production runs (2026-11-23) searched a Chinese topic as typed, then failed as "unknown".
    The stop that replaces them names itself, and is not worded as a count of papers found."""
    for funded_by in (None, "deployment", "own_keys"):
        code, sentence = runs._public_failure(
            "Topic planning produced no English search phrase: the topic was not translated", funded_by=funded_by)
        facts = {"state": "failed", "error": sentence, "error_code": code, "funded_by": funded_by,
                 "artifacts": ["retrieval"],
                 "retrieval_shortfall": {"stage": "topic_planning", "accepted_sources": 0, "required_sources": 3}}
        english, chinese = page([EN, "failureText", [facts]], [ZH, "failureText", [facts]])
        assert code == "topic_not_translated"
        assert english == sentence and "nothing was searched" in english
        assert chinese.startswith("课题没有被转成英文检索词，所以没有进行任何检索。")
        assert ("API Key" in chinese) == (funded_by == "own_keys")
        assert "已校验证据" not in chinese


def test_the_page_refuses_the_scripts_the_worker_refuses(page):
    """The preview refuses a search phrase the run would stop on, and no other.

    A run stops before any search when its phrase is in a script
    detect_language reads as not English (topic_not_translated), and the stop
    counts as the day's run. The page's own test must draw the line in the
    same place: checked at each end of each of the worker's ranges, and one
    code point beyond.
    """
    from academic_agent.language import detect_language

    ranges = ((0x0400, 0x052F), (0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF), (0x0900, 0x097F),
              (0x1100, 0x11FF), (0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF),
              (0xFB50, 0xFDFF), (0xFE70, 0xFEFF))
    probes = sorted({point for low, high in ranges for point in (low - 1, low, high, high + 1)})
    phrases = ["drowning rescue " + chr(point) for point in probes]
    said = page(*([EN, "searchPhraseProblem", [phrase]] for phrase in phrases))
    for point, phrase, problem in zip(probes, phrases, said, strict=True):
        worker_refuses = not detect_language(phrase).startswith("en")
        assert (problem == "not_english") == worker_refuses, hex(point)
    assert any(problem == "not_english" for problem in said)
    assert page([EN, "searchPhraseProblem", ["drowning rescue"]]) == [None]
    assert page([EN, "searchPhraseProblem", ["ab"]]) == ["too_short"]


def test_resume_note_uses_the_validated_prefix_and_explains_a_cold_preview(page):
    """Old revision/day checkpoints must not promise a scoring-only resume."""
    saved = ["retrieval", "academic", "patent", "market", "writer", "reviewer"]
    for language, all_again, revision, day in (
        (EN, "every step again", "analysis has been updated", "different UTC day"),
        (ZH, "从头重做每一步", "评估程序更新过", "UTC 日期"),
    ):
        for reason, explanation in (("pipeline_revision", revision), ("as_of_date", day)):
            note = page([language, "resumeNote", [{"committed": saved, "quota": True, "model": "fixture-model",
                "preview": {"reused_nodes": [], "reason": reason}}]])[0]
            assert all_again in note and explanation in note
            assert "scoring" not in note and "评分" not in note
            assert "fixture-model" in note
        valid = page([language, "resumeNote", [{"committed": saved, "quota": True,
            "preview": {"reused_nodes": saved, "reason": None}}]])[0]
        legacy = page([language, "resumeNote", [{"committed": saved, "quota": True}]])[0]
        assert valid == legacy
    # A saved reviewer beyond a gap is not part of the reusable prefix.
    note = page([EN, "resumeNote", [{"committed": saved,
        "preview": {"reused_nodes": ["retrieval", "academic"], "reason": "checkpoint_unavailable"}}]])[0]
    assert "starts again at the evidence analysis" in note
    for reason in (None, "unknown", "checkpoint_unavailable"):
        note = page([EN, "resumeNote", [{"committed": saved, "preview": {"reused_nodes": [], "reason": reason}}]])[0]
        assert "every step again" in note
        assert "updated" not in note and "UTC" not in note


@pytest.mark.parametrize("journey", ["resume_preview", "resume_toast_on_another_model"])
def test_resume_preview_reaches_the_shipped_app_note_and_accepted_toast(journey):
    """The new API field must reach both view calls, not disappear in app.js."""
    node = shutil.which("node")
    assert node, "Node must execute the shipped application"
    done = subprocess.run([node, str(ROOT / "tests/js/composer_contract.mjs"), journey],
                          capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def _helper_record(*outcomes):
    """A run's helper-call record as the status carries it (auxiliary_usage.project)."""
    from academic_agent import auxiliary_usage as aux

    calls = [aux.Call(sequence=index, stage=stage, unit="http_attempt", state="settled", outcome=outcome)
             for index, (stage, outcome) in enumerate(zip(("search_planning", "translation"), outcomes, strict=True))]
    return aux.project(aux.Ledger(calls=calls, operation_complete=True))


def test_a_topic_left_untranslated_because_the_model_never_answered_says_so(page):
    """#974: during about ten minutes on 2026-12-13 every call to the site's model
    failed. A Chinese topic stopped with topic_not_translated, its two helper
    calls (planning and translation) both call_failed, and the page said the
    topic was not turned into English and offered Run again first: while the
    model keeps failing, that run fails the same way."""
    failed, answered = _helper_record("call_failed", "call_failed"), _helper_record("call_failed", "returned")
    for funded_by in (None, "deployment", "own_keys"):
        code, sentence = runs._public_failure(
            "Topic planning produced no English search phrase: the topic was not translated", funded_by=funded_by)
        facts = {"state": "failed", "error": sentence, "error_code": code, "funded_by": funded_by,
                 "artifacts": ["retrieval"], "auxiliary_usage": failed}
        english, chinese = page([EN, "failureText", [facts]], [ZH, "failureText", [facts]])
        assert english.startswith(("The model did not answer the request to translate the topic",
                                   "Your model did not answer the request to translate the topic"))
        assert "write the topic in english" in english.lower() and "try again later" in english
        assert "译成英文的请求" in chinese and "用英文填写课题" in chinese and "稍后再试" in chinese
        assert ("API Key" in chinese) == ("API keys" in english) == (funded_by == "own_keys")
        # Not Run again first; on the reader's own keys the key form stays first.
        assert guide(page, error_code=code, funded_by=funded_by, auxiliary_usage=failed)["primary"] == (
            "keys" if funded_by == "own_keys" else None)
        # A record with a call that was answered, or none at all, reads as before.
        for record in (answered, None):
            before = {**facts, "auxiliary_usage": record}
            english, chinese = page([EN, "failureText", [before]], [ZH, "failureText", [before]])
            assert english == sentence
            assert chinese.startswith("课题没有被转成英文检索词，所以没有进行任何检索。")
            assert guide(page, error_code=code, funded_by=funded_by, auxiliary_usage=record)["primary"] == (
                "keys" if funded_by == "own_keys" else "again")
    # Another cause with the same record is not touched.
    assert guide(page, error_code="insufficient_evidence", funded_by="deployment",
                 auxiliary_usage=failed)["primary"] == "again"


def test_a_preview_whose_request_failed_says_so_and_warns_for_a_topic_it_cannot_search(page):
    """#974: the preview said "The model did not answer" for a request that
    failed within a second, and told a Chinese topic's reader the run would
    choose its own search terms: it has to translate the topic with the same
    model first, and stops before any search when that fails, as one of the
    day's runs."""
    failed = {"planned": False, "no_plan_reason": "call_failed"}
    unread = {"planned": False, "no_plan_reason": "no_search_phrase"}
    cases = [
        (failed, "帮我评估 hyperloop 的商业潜力", False, "call_failed_unsearched"),
        (failed, "समुद्री जल विलवणीकरण के लिए ग्राफीन झिल्ली", False, "call_failed_unsearched"),
        (failed, "hyperloop for freight", False, "call_failed"),
        (failed, "帮我评估 hyperloop 的商业潜力", True, "call_failed_own_unsearched"),
        (failed, "hyperloop for freight", True, "call_failed_own"),
        (unread, "帮我评估 hyperloop 的商业潜力", False, "no_search_phrase_unsearched"),
        ({"planned": False}, "帮我评估 hyperloop 的商业潜力", False, "no_answer"),
        ({"planned": False}, "hyperloop for freight", True, "no_answer_own"),
    ]
    keys = page(*([EN, "planFailure", [plan, topic, own]] for plan, topic, own, _ in cases))
    assert keys == [key for *_, key in cases]
    for language, failed_words, count, english_words in (
        (EN, "request to the model failed", "one of today's runs", "write the topic in English"),
        (ZH, "调用模型的请求失败", "今日额度", "用英文填写课题"),
    ):
        unsearched, searched = page([language, "planLabel", ["call_failed_unsearched"]],
                                    [language, "planLabel", ["call_failed"]])
        assert failed_words in unsearched and count in unsearched and english_words in unsearched
        assert failed_words in searched and count not in searched
        for text in (unsearched, searched):
            assert "did not answer" not in text and "没有应答" not in text
        assert "choose its own search terms" not in unsearched and "自动确定检索词" not in unsearched


@pytest.mark.parametrize("own", [False, True], ids=["deployment", "own-keys"])
@pytest.mark.parametrize(("topic", "searched"), [("hyperloop for freight", True), ("钠离子电池硬碳负极", False)],
                         ids=["english-topic", "chinese-topic"])
def test_a_preview_without_a_search_phrase_says_so_and_warns_for_a_topic_it_cannot_search(page, topic, searched, own):
    """#1383: for an answer without a usable search phrase the page said "The model
    did not answer", sent an account on its own keys to check a key that works,
    and told a Chinese topic's reader the run would choose its own search terms."""
    [key] = page([EN, "planFailure", [{"planned": False, "no_plan_reason": "no_search_phrase"}, topic, own]])
    english, chinese = page([EN, "planLabel", [key]], [ZH, "planLabel", [key]])
    assert english.startswith(f"{'Your' if own else 'The'} model gave no usable search phrase")
    assert chinese.startswith(f"{'你的' if own else ''}模型没有给出可用的检索词")
    assert "did not answer" not in english and "没有应答" not in chinese
    # The answer shows that the key and the model name work.
    assert "API key" not in english and "API Key" not in chinese
    assert ("choose its own search terms" in english) == ("自动确定检索词" in chinese) == searched
    for warning, text in (("most likely stop before searching", english), ("one of today's runs", english),
                          ("Write the topic in English", english), ("很可能在检索前就停止", chinese),
                          ("仍会占用一次今日额度", chinese), ("用英文填写课题", chinese)):
        assert (warning in text) == (not searched), warning


def test_a_preview_distinguishes_key_refused_and_provider_fault_for_own_and_site_keys(page):
    """#1562: key_refused tells the user to fix the key without suggesting to start;
    provider_fault tells them their key is not blamed and warns for non-English topics."""
    refused = {"planned": False, "no_plan_reason": "key_refused"}
    fault = {"planned": False, "no_plan_reason": "provider_fault"}
    future = {"planned": False, "no_plan_reason": "future_reason"}
    cases = [
        (refused, "hyperloop for freight", False, "key_refused"),
        (refused, "钠离子电池硬碳负极", False, "key_refused"),
        (refused, "hyperloop for freight", True, "key_refused_own"),
        (refused, "钠离子电池硬碳负极", True, "key_refused_own"),
        (fault, "hyperloop for freight", False, "provider_fault"),
        (fault, "钠离子电池硬碳负极", False, "provider_fault_unsearched"),
        (fault, "hyperloop for freight", True, "provider_fault_own"),
        (fault, "钠离子电池硬碳负极", True, "provider_fault_own_unsearched"),
        (future, "hyperloop for freight", False, "no_answer"),
        (future, "hyperloop for freight", True, "no_answer_own"),
    ]
    keys = page(*([EN, "planFailure", [plan, topic, own]] for plan, topic, own, _ in cases))
    assert keys == [key for *_, key in cases]

    expected = {
        "key_refused": (
            "The model provider did not accept this site's key, so the search could not be previewed. "
            "A run started now would fail too. Try again later, or use your own keys under API keys.",
            "模型服务商不接受本站的 Key，无法预览检索方向。现在开始的运行也会失败。请稍后再试，或在 API Key 里使用你自己的 Key。",
        ),
        "key_refused_own": (
            "Your model provider did not accept your key, so the search could not be previewed. "
            "A run started now would fail too. Correct the key under API keys, then try again.",
            "你的模型服务商不接受这个 Key，无法预览检索方向。现在开始的运行也会失败。请在 API Key 里改正后再试。",
        ),
        "provider_fault": (
            "The model provider had a fault, was too busy or did not answer in time, so the search could not be previewed. "
            "Try again in a few minutes, or start anyway.",
            "模型服务商出错、繁忙或没有及时应答，无法预览检索方向。请过几分钟再试，也可以直接开始。",
        ),
        "provider_fault_own": (
            "Your model provider had a fault, was too busy or did not answer in time, so the search could not be previewed. "
            "That does not mean your key is wrong. Try again in a few minutes, or start anyway.",
            "你的模型服务商出错、繁忙或没有及时应答，无法预览检索方向。这不代表你的 Key 有问题。请过几分钟再试，也可以直接开始。",
        ),
    }
    for key, (en_text, zh_text) in expected.items():
        got_en, got_zh = page([EN, "planLabel", [key]], [ZH, "planLabel", [key]])
        assert got_en == en_text, key
        assert got_zh == zh_text, key

    for key, is_own in (("provider_fault_unsearched", False), ("provider_fault_own_unsearched", True)):
        got_en, got_zh = page([EN, "planLabel", [key]], [ZH, "planLabel", [key]])
        assert ("That does not mean your key is wrong." in got_en) == is_own
        assert ("这不代表你的 Key 有问题。" in got_zh) == is_own
        assert "A run started now would most likely stop before searching" in got_en
        assert "write the topic in English" in got_en
        assert "现在开始的运行很可能在检索前就停止" in got_zh
        assert "用英文填写课题" in got_zh
        assert "API keys" not in got_en and "API Key" not in got_zh
