"""An issue claim is confirmed by fixed rules, and only when every rule holds.

The workflow's inline script is run in Node by tests/js/claim_confirm_contract.mjs
the way actions/github-script calls it, against an in-memory GitHub built here.
Each case asserts both what was posted and the reason the run summary gives,
because a run that posts nothing has to tell the maintainer why, and a claim
that cannot be granted has to tell the claimant why.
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
GOOD_FIRST = "good first issue"
HELP_WANTED = "help wanted"
GUIDE = ("See [Where newcomers can work](https://github.com/shuxiachai/academic-commercialization-agent/blob/main/"
         "CONTRIBUTING.md#where-newcomers-can-work) in CONTRIBUTING.md.")
FREE = "Any open issue nobody holds yet is free to take."


def _workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _script():
    (step,) = _workflow()["jobs"]["confirm"]["steps"]
    return step["with"]["script"]


def said(login, body, *, bot=False):
    return {"user": {"login": login, "type": "Bot" if bot else "User"}, "body": body}


def issue(number, *comments, author=MAINTAINER, state="open", assignees=(), labels=()):
    return {
        "number": number, "user": {"login": author, "type": "User"}, "state": state,
        "assignees": [{"login": login} for login in assignees], "labels": [{"name": name} for name in labels],
        "comments": [{"id": index, **comment} for index, comment in enumerate(comments, 1)],
    }


def pull(number, author, body, *, title="Change the reader", assignees=(), state="open", merged_at=None):
    return {"number": number, "user": {"login": author, "type": "User"}, "state": state, "title": title,
            "body": body, "assignees": [{"login": login} for login in assignees], "comments": [],
            "merged_at": merged_at}


def merged(author, *numbers):
    return [pull(number, author, "A change.", state="closed", merged_at="2026-11-30T00:00:00Z") for number in numbers]


def run(body, *, login="bob", bot=False, before=(), after=(), author=MAINTAINER, state="open", assignees=(),
        labels=(HELP_WANTED,), issues=(), pulls=()):
    """Comment `body` on issue #12 after `before` and ahead of `after`, which land while its run waits.

    Issue #12 is labelled help wanted unless `labels` says otherwise: only labelled issues take claims.
    """
    thread = issue(ISSUE, *before, said(login, body, bot=bot), *after, author=author, state=state, assignees=assignees,
                   labels=labels)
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


def assert_declined(result, reason, reply, *, login="bob"):
    """The claimant is told why, in a reply the workflow can recognise later and that confirms nothing."""
    first_line = f"Thanks for the interest, @{login} — {reply} {GUIDE}"
    body = f"{first_line}\n\n<!-- claim-confirm: declined @{login} -->"
    assert result["posted"] == [{"issue_number": ISSUE, "body": body}]
    assert f'declined, because {reason}; posted "{first_line}"' in result["summary"]
    assert "yours" not in body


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


def test_a_claim_on_a_closed_issue_is_told_so():
    assert_declined(run(CLAIM, state="closed"), "the issue is closed",
                    f"this issue is closed, so there is nothing left to take here. {FREE}")


@pytest.mark.parametrize("labels", [(), ("bug",), ("enhancement", "documentation")])
def test_an_issue_without_either_label_is_left_to_the_maintainer(labels):
    """One the maintainer opened to track their own work is theirs to hand out, not a claim to confirm."""
    assert_nothing_posted(run(CLAIM, labels=labels),
                          "the issue is labelled neither good first issue nor help wanted")


def test_an_issue_someone_else_opened_gets_no_reply():
    """A contributor's own proposal is accepted and assigned by the maintainer, not claimed."""
    assert_nothing_posted(run(CLAIM, author="alice"), "the issue was opened by @alice, not @shuxiachai")


def test_a_claim_on_an_issue_assigned_to_someone_else_is_told_so():
    assert_declined(run(CLAIM, assignees=["alice"]), "the issue is assigned to @alice",
                    f"this one is already assigned to someone else. {FREE}")


def test_the_assignee_claiming_their_own_issue_gets_no_reply():
    assert_nothing_posted(run(CLAIM, assignees=["Bob"]), "the issue is already assigned to @bob")


@pytest.mark.parametrize("confirmer", [said(MAINTAINER, "Thanks, @alice — it's yours."),
                                       said("github-actions[bot]", "Thanks, @alice — it's yours.", bot=True)])
def test_a_claim_on_an_issue_confirmed_for_someone_else_is_told_so(confirmer):
    result = run(CLAIM, before=[said("alice", CLAIM), confirmer])
    assert_declined(result, "it is already claimed: a comment confirms it for @alice",
                    f"this one is already taken. {FREE}")


@pytest.mark.parametrize("writer", ["bob", "carol"])
def test_the_confirmation_counts_only_from_the_maintainer_or_the_workflow(writer):
    """Typed by the claimant, or by anyone else, the words confirm nothing: the claim is answered as usual."""
    before = [said(writer, "Thanks, @bob — it's yours.")] if writer == "carol" else []
    result = run("I'd like to take this. @bob — it's yours", before=before)
    assert result["posted"] == [{"issue_number": ISSUE, "body": REPLY}]


def test_a_self_written_confirmation_still_comes_first_as_a_claim():
    """Bob asked first, so carol is told so; nobody but the workflow or the maintainer gave bob the issue."""
    result = run(CLAIM, login="carol", before=[said("bob", "I'd like to take this. @bob — it's yours")])
    assert_declined(result, "@bob claimed it first, and that claim has no confirmation yet",
                    f"someone else asked for this one first. {FREE}", login="carol")


def test_words_written_by_others_do_not_fill_someones_five():
    others = [issue(number, said("mallory", "lol @bob — it's yours")) for number in range(20, 25)]
    assert_confirmed(run(CLAIM, issues=others))


def test_a_second_claim_by_the_holder_gets_no_second_reply():
    result = run("Can I take this?", before=[said("bob", CLAIM), said(MAINTAINER, "Thanks, @bob — it's yours.")])
    assert_nothing_posted(result, "a comment already confirms it for @bob")


def test_an_earlier_unconfirmed_claim_comes_first():
    """Two claims a few seconds apart: the later one must not be handed the issue."""
    result = run(CLAIM, before=[said("alice", "Hi! I'd like to work on this issue.")])
    assert_declined(result, "@alice claimed it first, and that claim has no confirmation yet",
                    f"someone else asked for this one first. {FREE}")


def test_an_earlier_claim_the_workflow_declined_does_not_hold_the_issue():
    """Turned away at a limit, alice holds nothing here, so the next newcomer gets it."""
    declined = run(CLAIM, login="alice", labels=[GOOD_FIRST], issues=_held(21, 22, login="alice", labels=[GOOD_FIRST]))
    (reply,) = declined["posted"]
    before = [said("alice", CLAIM), said("github-actions[bot]", reply["body"], bot=True)]
    assert_confirmed(run(CLAIM, before=before, labels=[GOOD_FIRST]))


@pytest.mark.parametrize("decliner", [
    said("carol", "<!-- claim-confirm: declined @alice -->"),
    said("github-actions[bot]", "Thanks for the interest, @dave. <!-- claim-confirm: declined @dave -->", bot=True),
])
def test_only_the_workflows_own_decline_for_that_claimant_releases_an_earlier_claim(decliner):
    result = run(CLAIM, before=[said("alice", CLAIM), decliner])
    assert_declined(result, "@alice claimed it first, and that claim has no confirmation yet",
                    f"someone else asked for this one first. {FREE}")


# A claim this workflow is about to decline at a limit does not hold the issue either: its own run has
# not answered yet when a newcomer claims a few seconds later.

@pytest.mark.parametrize(("labels", "alices"), [
    ([GOOD_FIRST], {"pulls": merged("alice", 801, 802, 803, 804, 805, 806, 807)}),
    ([HELP_WANTED], {"issues": "five held"}),
    ([GOOD_FIRST], {"issues": "two good first issues held"}),
])
def test_an_earlier_claim_about_to_be_declined_does_not_block(labels, alices):
    issues = {"five held": _held(21, 22, 23, 24, 25, login="alice"),
              "two good first issues held": _held(21, 22, login="alice", labels=[GOOD_FIRST])}.get(
        alices.get("issues"), [])
    result = run(CLAIM, labels=labels, before=[said("alice", CLAIM)], issues=issues, pulls=alices.get("pulls", []))
    assert_confirmed(result)


def test_an_earlier_claim_within_its_limits_still_comes_first():
    """Seven merged move alice on from good first issues only; on help wanted her claim comes first."""
    result = run(CLAIM, labels=[HELP_WANTED], before=[said("alice", CLAIM)],
                 pulls=merged("alice", 801, 802, 803, 804, 805, 806, 807))
    assert_declined(result, "@alice claimed it first, and that claim has no confirmation yet",
                    f"someone else asked for this one first. {FREE}")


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
def test_someone_elses_open_pull_request_for_the_issue_is_named_in_the_reply(title, body):
    result = run(CLAIM, pulls=[pull(701, "alice", body, title=title)])
    assert_declined(result, "open pull request #701 by @alice already refers to it",
                    f"pull request #701 already covers this one. {FREE}")


@pytest.mark.parametrize("body", [
    "Fixes #12",
    "Resolves: https://github.com/shuxiachai/academic-commercialization-agent/issues/12",
])
def test_a_maintainer_pull_request_that_closes_the_issue_is_named_in_the_reply(body):
    result = run(CLAIM, pulls=[pull(706, MAINTAINER, body)])
    assert_declined(result, f"open pull request #706 by @{MAINTAINER} already refers to it",
                    f"pull request #706 already covers this one. {FREE}")


@pytest.mark.parametrize(("title", "body"), [
    ("Keep good first issues for newcomers", "Seven issues (#12, #13) were claimed within minutes."),
    ("Docs only, unlike #12", ""),
    ("Fix the sidebar", "Fixes #120; see issues/12 for the history."),
])
def test_a_maintainer_pull_request_that_only_mentions_the_issue_does_not_block(title, body):
    assert_confirmed(run(CLAIM, pulls=[pull(707, MAINTAINER, body, title=title)]))


def test_a_closed_pull_request_for_the_issue_does_not_block():
    assert_confirmed(run(CLAIM, pulls=[pull(705, "alice", "Fixes #12", state="closed")]))


def test_a_pull_request_for_another_issue_does_not_block():
    pulls = [pull(702, "bob", "Closes #120 and issues/123."), pull(703, "alice", "Escapes &#12; in titles.")]
    assert_confirmed(run(CLAIM, pulls=pulls))


def _held(*numbers, login="bob", labels=()):
    # The forms the maintainer has actually written, and the bot's own.
    forms = [said(MAINTAINER, f"Thanks, @{login} — it's yours."),
             said(MAINTAINER, f"Thanks, @{login.capitalize()} — it's yours. That makes two you hold."),
             said(MAINTAINER, f"Thanks, @{login} — it's yours, and I've assigned it to you."),
             said(MAINTAINER, f"Thanks for waiting, @{login} — #24 is yours."),
             said("github-actions[bot]", f"Thanks, @{login} — it's yours.", bot=True)]
    return [issue(number, said(login, CLAIM), forms[index % len(forms)], labels=labels)
            for index, number in enumerate(numbers)]


FIVE_HELD = "you already hold 5 issues ({}), and the limit is 5. Finish one of them first."


def test_a_contributor_holding_five_is_told_so():
    result = run(CLAIM, issues=_held(21, 22, 23, 24, 25))
    assert_declined(result, "@bob already holds 5 (#21, #22, #23, #24, #25), and the limit is 5",
                    FIVE_HELD.format("#21, #22, #23, #24, #25"))


def test_an_assigned_issue_counts_towards_the_five():
    proposal = issue(30, author="bob", assignees=["bob"])
    result = run(CLAIM, issues=[*_held(21, 22, 23, 24), proposal])
    assert_declined(result, "@bob already holds 5 (#21, #22, #23, #24, #30), and the limit is 5",
                    FIVE_HELD.format("#21, #22, #23, #24, #30"))


def test_a_queued_second_claim_counts_the_reply_the_first_one_posted():
    """One commenter's runs wait for each other, so that the second counts the first's reply.

    That only helps if the reply the workflow posts is one its own count recognises.
    """
    first = run(CLAIM, issues=_held(21, 22, 23, 24))
    assert_confirmed(first)
    (reply,) = first["posted"]
    just_confirmed = issue(13, said("bob", CLAIM), said("github-actions[bot]", reply["body"], bot=True))
    second = run(CLAIM, issues=[*_held(21, 22, 23, 24), just_confirmed])
    assert_declined(second, "@bob already holds 5 (#13, #21, #22, #23, #24), and the limit is 5",
                    FIVE_HELD.format("#13, #21, #22, #23, #24"))


def test_a_decline_posted_on_another_issue_is_not_a_holding():
    """The reply names the claimant and sits on an open issue of the maintainer's; it must not count as theirs."""
    declined = run(CLAIM, issues=_held(21, 22, 23, 24, 25))
    (reply,) = declined["posted"]
    turned_away = issue(13, said("bob", CLAIM), said("github-actions[bot]", reply["body"], bot=True))
    assert_confirmed(run(CLAIM, issues=[*_held(21, 22, 23), turned_away]))


# Good first issues are left to newcomers, and at most two are held at once.

GRADUATED = ("you have {} merged pull requests here, so issues labelled `good first issue` are now left to newcomers. "
             "Issues labelled [`help wanted`](https://github.com/shuxiachai/academic-commercialization-agent/labels/"
             "help%20wanted) are open to you.")


def test_seven_merged_pull_requests_move_a_contributor_on_from_good_first_issues():
    result = run(CLAIM, labels=[GOOD_FIRST], pulls=merged("bob", 801, 802, 803, 804, 805, 806, 807))
    assert_declined(result, "@bob has 7 merged pull requests here, and issues labelled good first issue are left to "
                            "people with fewer than 7", GRADUATED.format(7))


def test_six_merged_pull_requests_still_allow_a_good_first_issue():
    """Only the claimant's merged pull requests count: not a closed unmerged one, not someone else's."""
    pulls = [*merged("bob", 801, 802, 803, 804, 805, 806), pull(807, "bob", "A change.", state="closed"),
             *merged("alice", 808, 809, 810, 811, 812, 813, 814)]
    assert_confirmed(run(CLAIM, labels=[GOOD_FIRST], pulls=pulls))


def test_a_contributor_with_seven_merged_can_still_take_help_wanted():
    assert_confirmed(run(CLAIM, labels=[HELP_WANTED], pulls=merged("bob", 801, 802, 803, 804, 805, 806, 807)))


def test_the_newcomer_rule_is_explained_before_any_limit():
    """Holding five as well, the reply that helps them is the one that points to help wanted."""
    result = run(CLAIM, labels=[GOOD_FIRST], issues=_held(21, 22, 23, 24, 25),
                 pulls=merged("bob", 801, 802, 803, 804, 805, 806, 807, 808))
    assert_declined(result, "@bob has 8 merged pull requests here, and issues labelled good first issue are left to "
                            "people with fewer than 7", GRADUATED.format(8))


def test_a_contributor_holding_two_good_first_issues_is_told_so():
    result = run(CLAIM, labels=[GOOD_FIRST], issues=[*_held(21, 22, labels=[GOOD_FIRST]), *_held(23)])
    assert_declined(result, "@bob already holds 2 labelled good first issue (#21, #22), and the limit for those is 2",
                    "you already hold 2 issues labelled `good first issue` (#21, #22), and the limit for those is 2. "
                    "Finish one of them first.")


def test_two_good_first_issues_held_leave_room_for_other_issues():
    issues = [*_held(21, 22, labels=[GOOD_FIRST]), *_held(23, 24, labels=[HELP_WANTED])]
    assert_confirmed(run(CLAIM, labels=[HELP_WANTED], issues=issues))


def test_one_good_first_issue_held_allows_a_second():
    issues = [*_held(21, labels=[GOOD_FIRST]), *_held(22, 23, 24, labels=[HELP_WANTED])]
    assert_confirmed(run(CLAIM, labels=[GOOD_FIRST], issues=issues))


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
