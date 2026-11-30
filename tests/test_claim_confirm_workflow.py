"""An issue claim is confirmed by fixed rules, and only when every rule holds.

The workflow's inline script is run in Node by tests/js/claim_confirm_contract.mjs
the way actions/github-script calls it, against an in-memory GitHub built here.
Each case asserts both what was posted and the reason the run summary gives,
because a run that posts nothing has to tell the maintainer why.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "claim-confirm.yml"
HARNESS = Path(__file__).with_name("js") / "claim_confirm_contract.mjs"
REPO = {"owner": "shuxiachai", "repo": "academic-commercialization-agent"}
MAINTAINER = "shuxiachai"
ISSUE = 12
CLAIM = "I'd like to take this one."
REPLY = "Thanks, @bob — it's yours."


def _workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _script():
    (step,) = _workflow()["jobs"]["confirm"]["steps"]
    return step["with"]["script"]


def said(login, body, *, bot=False):
    return {"user": {"login": login, "type": "Bot" if bot else "User"}, "body": body}


def issue(number, *comments, author=MAINTAINER, state="open", assignees=()):
    return {
        "number": number, "user": {"login": author, "type": "User"}, "state": state,
        "assignees": [{"login": login} for login in assignees],
        "comments": [{"id": index, **comment} for index, comment in enumerate(comments, 1)],
    }


def pull(number, author, body, *, title="Change the reader", assignees=()):
    return {"number": number, "user": {"login": author, "type": "User"}, "state": "open", "title": title,
            "body": body, "assignees": [{"login": login} for login in assignees], "comments": []}


def run(body, *, login="bob", bot=False, before=(), after=(), author=MAINTAINER, state="open", assignees=(),
        issues=(), pulls=()):
    """Comment `body` on issue #12 after `before` and ahead of `after`, which land while its run waits."""
    thread = issue(ISSUE, *before, said(login, body, bot=bot), *after, author=author, state=state, assignees=assignees)
    trigger = thread["comments"][len(before)]
    trigger["html_url"] = f"https://github.com/shuxiachai/academic-commercialization-agent/issues/{ISSUE}#issuecomment-{trigger['id']}"
    scenario = {"repo": REPO, "issues": [thread, *issues], "pulls": list(pulls), "issueNumber": ISSUE, "comment": trigger}
    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing check"
    result = subprocess.run([node, str(HARNESS)], input=json.dumps({"script": _script(), "scenario": scenario}),
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def assert_confirmed(result):
    assert result["posted"] == [{"issue_number": ISSUE, "body": REPLY}]
    assert f'posted "{REPLY}"' in result["summary"]


def assert_nothing_posted(result, reason):
    assert result["posted"] == []
    assert f"posted nothing, because {reason}. Answer it by hand" in result["summary"]


def test_a_claim_gets_the_maintainers_exact_reply():
    """The text the maintainer has been typing by hand, em dash and all."""
    result = run(CLAIM)
    assert_confirmed(result)
    assert "—" in result["posted"][0]["body"]
    assert f"issues/{ISSUE}#issuecomment-1) by @bob on #{ISSUE}" in result["summary"]


# Real claims from this repository's issues, with the issue number changed.
@pytest.mark.parametrize("body", [
    "Hi, I'd like to take this issue.",
    "Hi, I’d like to take this. I’ll add `config.yml` with links to the keyless samples.",
    "I'd like to take this on — working on it now.",
    "Taking this issue and opening a PR with `.devcontainer/devcontainer.json`.",
    "I’d like to work on #12. I’ll add print-only rules in `web/static/css/samples.css`.",
    "Hi, I'd like to pick this up: a bilingual `<noscript>` notice at the top of `web/index.html`.",
    "Hey @shuxiachai can u assign this issue to me.",
    "Can I take #12. I'll keep the fix to the topic field's Enter shortcut.",
    "I will take #12. I will keep the patch to dismissing a desktop citation card.",
    "I would like to work on this issue.",
    "Hi! I'm interested in working on this issue.",
    "Could I take this one?",
    "/claim",
])
def test_claims_as_contributors_write_them_are_confirmed(body):
    assert_confirmed(run(body))


@pytest.mark.parametrize("body", [
    "The changes are done. Can you please verify the changes",
    "Hi, I have sent a merge request, kindly verify it",
    "Does this also happen on the Chinese page?",
    "Can I ask which file holds the Chinese strings?",
    "Is anyone working on this?",
    "What's your take on this?",
    "My take on this: the Chinese page has the same bug.",
    "I can't take this one after all, sorry.",
    "> I'd like to take this one.\n\nThe same thing happens on Firefox.",
])
def test_a_question_or_remark_is_not_a_claim(body):
    assert_nothing_posted(run(body), "the comment does not read as a claim")


def test_the_maintainers_own_comment_gets_no_reply():
    assert_nothing_posted(run(CLAIM, login=MAINTAINER), "the comment is @shuxiachai's own")


def test_a_bot_gets_no_reply():
    assert_nothing_posted(run(CLAIM, login="dependabot[bot]", bot=True), "@dependabot[bot] is a bot")


def test_a_closed_issue_gets_no_reply():
    assert_nothing_posted(run(CLAIM, state="closed"), "the issue is closed")


def test_an_issue_someone_else_opened_gets_no_reply():
    """A contributor's own proposal is accepted and assigned by the maintainer, not claimed."""
    assert_nothing_posted(run(CLAIM, author="alice"), "the issue was opened by @alice, not @shuxiachai")


def test_an_assigned_issue_gets_no_reply():
    assert_nothing_posted(run(CLAIM, assignees=["alice"]), "the issue is assigned to @alice")


@pytest.mark.parametrize("confirmer", [said(MAINTAINER, "Thanks, @alice — it's yours."),
                                       said("github-actions[bot]", "Thanks, @alice — it's yours.", bot=True)])
def test_an_issue_already_confirmed_for_someone_else_gets_no_reply(confirmer):
    result = run(CLAIM, before=[said("alice", CLAIM), confirmer])
    assert_nothing_posted(result, "it is already claimed: a comment confirms it for @alice")


def test_a_second_claim_by_the_holder_gets_no_second_reply():
    result = run("Can I take this?", before=[said("bob", CLAIM), said(MAINTAINER, "Thanks, @bob — it's yours.")])
    assert_nothing_posted(result, "a comment already confirms it for @bob")


def test_an_earlier_unconfirmed_claim_comes_first():
    """Two claims a few seconds apart: the later one must not be handed the issue."""
    result = run(CLAIM, before=[said("alice", "Hi! I'd like to work on this issue.")])
    assert_nothing_posted(result, "@alice claimed it first, and that claim has no confirmation yet")


def test_earlier_comments_that_are_not_another_claim_do_not_block():
    before = [said("alice", "Does this also happen on the Chinese page?"), said("bob", "I'd like to work on this."),
              said("dependabot[bot]", "I'd like to take this one.", bot=True)]
    assert_confirmed(run(CLAIM, before=before))


def test_a_claim_made_after_this_one_does_not_block_it():
    """The run waits its turn; a claim posted meanwhile is the later one."""
    assert_confirmed(run(CLAIM, after=[said("alice", CLAIM)]))


def test_a_claim_with_its_own_pull_request_already_open_needs_no_reply():
    result = run(CLAIM, pulls=[pull(700, "bob", "Closes #12.")])
    assert_nothing_posted(
        result, "@bob's open pull request #700 already refers to it, and a claim followed by a pull request needs no "
                "confirmation")


@pytest.mark.parametrize(("title", "body"), [
    ("Change the reader", "Fixes #12"),
    ("Change the reader", "See https://github.com/shuxiachai/academic-commercialization-agent/issues/12 for why."),
    ("Keep the attached paper (#12)", ""),
])
def test_someone_elses_open_pull_request_for_the_issue_blocks_the_reply(title, body):
    result = run(CLAIM, pulls=[pull(701, "alice", body, title=title)])
    assert_nothing_posted(result, "open pull request #701 by @alice already refers to it")


def test_a_pull_request_for_another_issue_does_not_block():
    pulls = [pull(702, "bob", "Closes #120 and issues/123."), pull(703, "alice", "Escapes &#12; in titles.")]
    assert_confirmed(run(CLAIM, pulls=pulls))


def _held(*numbers):
    # The forms the maintainer has actually written, and the bot's own.
    forms = [said(MAINTAINER, "Thanks, @bob — it's yours."),
             said(MAINTAINER, "Thanks, @Bob — it's yours. That makes two you hold."),
             said(MAINTAINER, "Thanks, @bob — it's yours, and I've assigned it to you."),
             said(MAINTAINER, "Thanks for waiting, @bob — #24 is yours."),
             said("github-actions[bot]", "Thanks, @bob — it's yours.", bot=True)]
    return [issue(number, said("bob", CLAIM), forms[index % len(forms)]) for index, number in enumerate(numbers)]


def test_a_contributor_holding_five_gets_no_reply():
    result = run(CLAIM, issues=_held(21, 22, 23, 24, 25))
    assert_nothing_posted(result, "@bob already holds 5 (#21, #22, #23, #24, #25), and the limit is 5")


def test_an_assigned_issue_counts_towards_the_five():
    proposal = issue(30, author="bob", assignees=["bob"])
    result = run(CLAIM, issues=[*_held(21, 22, 23, 24), proposal])
    assert_nothing_posted(result, "@bob already holds 5 (#21, #22, #23, #24, #30), and the limit is 5")


def test_a_queued_second_claim_counts_the_reply_the_first_one_posted():
    """One commenter's runs wait for each other, so that the second counts the first's reply.

    That only helps if the reply the workflow posts is one its own count recognises.
    """
    first = run(CLAIM, issues=_held(21, 22, 23, 24))
    assert_confirmed(first)
    (reply,) = first["posted"]
    just_confirmed = issue(13, said("bob", CLAIM), said("github-actions[bot]", reply["body"], bot=True))
    second = run(CLAIM, issues=[*_held(21, 22, 23, 24), just_confirmed])
    assert_nothing_posted(second, "@bob already holds 5 (#13, #21, #22, #23, #24), and the limit is 5")


def test_only_open_maintainer_issues_and_assigned_issues_count():
    """Four held; a closed issue, someone else's issue and an assigned pull request are not holdings."""
    closed = issue(26, said(MAINTAINER, "Thanks, @bob — it's yours."), state="closed")
    not_maintainers = issue(27, said(MAINTAINER, "Thanks, @bob — it's yours."), author="carol")
    others = _held(28, 29)
    for held in others:
        held["comments"][-1]["body"] = held["comments"][-1]["body"].replace("@bob", "@bobby").replace("@Bob", "@bob-2")
    assigned_pull = pull(704, "bob", "Closes #21.", assignees=["bob"])
    result = run(CLAIM, issues=[*_held(21, 22, 23, 24), closed, not_maintainers, *others], pulls=[assigned_pull])
    assert_confirmed(result)


def test_the_workflow_answers_new_issue_comments_and_nothing_else():
    workflow = _workflow()
    # YAML 1.1 reads the bare key `on` as True.
    assert workflow[True] == {"issue_comment": {"types": ["created"]}}
    assert workflow["permissions"] == {"issues": "write", "pull-requests": "read"}
    # Keyed by the commenter, not the issue: two claims by one person on two
    # issues must run one after the other, or both count the same holdings and
    # together pass the five. A pull request comment never shares a claim's group.
    assert workflow["concurrency"] == {
        "group": "claim-confirm-${{ github.event.issue.pull_request && format('pull-request-comment-{0}', "
                 "github.run_id) || github.event.comment.user.login }}",
        "cancel-in-progress": False}
    (job,) = workflow["jobs"].values()
    assert "permissions" not in job
    assert " ".join(job["if"].split()) == (
        "github.repository == 'shuxiachai/academic-commercialization-agent' && !github.event.issue.pull_request")


def test_the_workflow_runs_no_repository_code_and_holds_no_secret():
    """No checkout and no run step: nothing from a branch or a pull request can execute with this token."""
    text = WORKFLOW.read_text(encoding="utf-8")
    (job,) = _workflow()["jobs"].values()
    (step,) = job["steps"]
    assert step["uses"].startswith("actions/github-script@")  # pinned and reviewed in test_ci_workflow.py
    assert set(step["with"]) == {"script"}, "The default token only; no other token or input"
    for absent in ("secrets.", "pull_request_target", "actions/checkout", "require(", "getOctokit"):
        assert absent not in text, absent
