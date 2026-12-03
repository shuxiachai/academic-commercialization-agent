"""Expired claims go back to the pool by fixed rules, and nothing changes in report-only mode.

The workflow's inline scripts are run in Node by tests/js/claim_expiry_contract.mjs
the way actions/github-script calls them, against an in-memory GitHub built
here, with the clock fixed at NOW. Deleting a comment cannot be undone, so the
cases below hold three things apart from the rule itself: the deciding step
never writes, the deleting step needs act mode and a backup that was already
uploaded, and it deletes nothing that changed after that backup was taken.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "claim-expiry.yml"
CONFIRM_WORKFLOW = WORKFLOW.with_name("claim-confirm.yml")
HARNESS = Path(__file__).with_name("js") / "claim_expiry_contract.mjs"
REPO = {"owner": "shuxiachai", "repo": "academic-commercialization-agent"}
MAINTAINER = "shuxiachai"
BOT = "github-actions[bot]"
WAITING = "awaiting-contributor"
EXTENDED = "claim-extended"
ISSUE = 12
PULL = 700
HEAD = "4f1c2d9e8b7a6f5e4d3c2b1a0f9e8d7c6b5a4f3e"
BACKUP = "/home/runner/work/_temp/claim-expiry-backup.json"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
CLAIM = "I'd like to take this one."
NOTE = ("Closing this: three days passed after the review without a push or a reply, so #12 goes back to the pool "
        '(see "Where newcomers can work" in `CONTRIBUTING.md`).')


def ago(hours):
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def user(login):
    return {"login": login, "type": "Bot" if login.endswith("[bot]") else "User"}


def said(comment_id, login, body, hours, *, edited=None):
    comment = {"id": comment_id, "user": user(login), "created_at": ago(hours), "body": body}
    if edited is not None:
        comment["updated_at"] = ago(edited)
    return comment


def issue(number, *comments, author=MAINTAINER, state="open", labels=(), assignees=(), timeline=()):
    return {"number": number, "title": "Keep the reader's place", "body": "", "user": user(author), "state": state,
            "labels": list(labels), "assignees": list(assignees), "comments": list(comments),
            "timeline": list(timeline)}


def claimed(hours, *, number=ISSUE, claimant="bob", confirmer=MAINTAINER, extra=(), **kwargs):
    """Issue #12 (or `number`), claimed by `claimant` and confirmed `hours` ago."""
    first = 100 * (number - ISSUE) + 101
    return issue(number, said(first, claimant, CLAIM, hours + 1),
                 said(first + 1, confirmer, f"Thanks, @{claimant} — it's yours.", hours), *extra, **kwargs)


def pull(number, author, body, *, title="Keep the reader's place", state="open", labels=(), head=HEAD,
         comments=(), reviews=(), review_comments=(), commits=(), timeline=(), closed=None, merged=None):
    """`closed` and `merged` are hours ago; a merged pull request is closed as well."""
    if merged is not None:
        state, closed = "closed", merged if closed is None else closed
    return {"number": number, "title": title, "body": body, "user": user(author), "state": state,
            "labels": list(labels), "assignees": [], "head": head, "comments": list(comments),
            "reviews": list(reviews), "review_comments": list(review_comments), "commits": list(commits),
            "timeline": list(timeline), "closed_at": None if closed is None else ago(closed),
            "merged_at": None if merged is None else ago(merged)}


def labeled(hours, actor=MAINTAINER, name=WAITING):
    return {"event": "labeled", "actor": user(actor), "created_at": ago(hours), "label": {"name": name}}


def stalled(hours, *, author="alice", body="Closes #12.", **kwargs):
    """Pull request #700, labelled `awaiting-contributor` by the maintainer `hours` ago."""
    timeline = kwargs.pop("timeline", [labeled(hours)])
    return pull(PULL, author, body, labels=kwargs.pop("labels", [WAITING]), timeline=timeline, **kwargs)


def held_by(claimant, *, extra=(), **kwargs):
    """Issue #12 as its stalled pull request's author claimed it, days before."""
    return claimed(200, claimant=claimant, extra=extra, **kwargs)


def _workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(job):
    return _workflow()["jobs"][job]["steps"]


def _script(job, name):
    (step,) = [step for step in _steps(job) if step["name"] == name]
    return step["with"]["script"]


DECIDE = ("expire", "Decide, and back up every comment it would delete")
ACT = ("expire", "Act on the plan")
UNLABEL = ("unlabel", "Remove the label after the author's comment")


def _run(script, *, issues=(), pulls=(), mode="", files=None, event="schedule", payload=None):
    scenario = {"repo": REPO, "now": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "env": {"CLAIM_EXPIRY_MODE": mode, "BACKUP_FILE": BACKUP},
                "issues": list(issues), "pulls": list(pulls), "files": files or {},
                "eventName": event, "payload": payload or {}}
    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing check"
    result = subprocess.run([node, str(HARNESS)], input=json.dumps({"script": _script(*script), "scenario": scenario}),
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def decide(*, issues=(), pulls=(), mode=""):
    """The deciding step, which must never write, in either mode."""
    result = _run(DECIDE, issues=issues, pulls=pulls, mode=mode)
    assert result["error"] is None, result["error"]
    assert result["calls"] == [], "The deciding step wrote to GitHub"
    result["plan"] = json.loads(result["files"][BACKUP])["plan"]
    assert result["outputs"] == {"count": str(len(result["plan"]))}
    return result


def act(decided, *, mode="act", files=None):
    """The deleting step, on the backup file the deciding step wrote and the GitHub it left."""
    return _run(ACT, issues=decided["issues"], pulls=decided["pulls"], mode=mode,
                files=decided["files"] if files is None else files)


def kinds(result):
    return [item["kind"] for item in result["plan"]]


def section(summary, title):
    """The bullet lines of one summary section."""
    match = re.search(rf"^### {re.escape(title)}\n\n(.*?)(?=\n### |\Z)", summary, re.S | re.M)
    assert match, f"No section {title!r} in:\n{summary}"
    return match.group(1).strip()


# Case A: a confirmed claim with no pull request.

def test_a_claim_expires_at_exactly_72_hours():
    result = decide(issues=[claimed(72)])
    assert kinds(result) == ["claim"]
    (item,) = result["plan"]
    assert (item["issue"], item["claimant"], item["since"], item["unassign"]) == (ISSUE, "bob", ago(72), [])
    assert [comment["id"] for comment in item["comments"]] == [101, 102]
    assert section(result["summary"], "Would do") == (
        f"- #12: @bob's claim, no open pull request and no comment from them or @{MAINTAINER} for 72 hours since "
        f"{ago(72)}, so delete the 2 comments on #12.")


def test_a_claim_at_71_hours_is_left_alone():
    result = decide(issues=[claimed(71)])
    assert result["plan"] == []
    assert section(result["summary"], "Would do") == "None."
    assert section(result["summary"], "Left alone") == f"- #12: @bob's claim, last active {ago(71)}, due {ago(-1)}"


def test_a_released_claim_loses_every_comment_and_its_assignment_and_nothing_is_posted():
    thread = claimed(80, assignees=["bob"], extra=[said(103, "carol", "Is this still open?", 10)])
    result = act(decide(issues=[thread], mode="act"))
    assert result["error"] is None and result["failed"] is None
    assert result["calls"] == [
        {"method": "issues.deleteComment", "comment_id": 101},
        {"method": "issues.deleteComment", "comment_id": 102},
        {"method": "issues.deleteComment", "comment_id": 103},
        {"method": "issues.removeAssignees", "issue_number": ISSUE, "assignees": ["bob"]},
    ]
    (left,) = result["issues"]
    assert left["comments"] == [] and left["assignees"] == []
    assert section(result["summary"], "Done") == (
        "- #12: released @bob's claim; deleted the 3 comments on #12, and unassigned @bob")


def test_the_bots_confirmation_counts_as_the_maintainers_does():
    assert kinds(decide(issues=[claimed(72, confirmer=BOT)])) == ["claim"]


@pytest.mark.parametrize("confirmer", ["carol", "bob"])
def test_a_confirmation_written_by_anyone_else_is_no_claim(confirmer):
    result = decide(issues=[claimed(200, confirmer=confirmer)])
    assert result["plan"] == [] and "#12" not in result["summary"]


@pytest.mark.parametrize(("title", "body"), [
    ("Keep the reader's place", "Closes #12."),
    ("Keep the reader's place", "Fixes https://github.com/shuxiachai/academic-commercialization-agent/issues/12"),
    ("Keep the reader's place (#12)", ""),
])
def test_an_open_pull_request_by_the_claimant_keeps_the_claim(title, body):
    """A claim followed by an open pull request is no longer a claim with no pull request."""
    result = decide(issues=[claimed(200)], pulls=[pull(PULL, "bob", body, title=title)])
    assert result["plan"] == []
    assert section(result["summary"], "Left alone") == (
        "- #12: @bob's pull request #700 refers to it, so the claim stands")


def _crossed(number, author, *, state="open", closed=None, merged=None):
    """The cross-referenced event a pull request leaves on the issue it mentions in a commit or comment."""
    source = {"number": number, "user": user(author), "state": state,
              "closed_at": None if closed is None else ago(closed),
              "pull_request": {"merged_at": None if merged is None else ago(merged)}}
    return {"event": "cross-referenced", "created_at": ago(100), "actor": user(author),
            "source": {"type": "issue", "issue": source}}


def test_a_pull_request_that_mentions_the_issue_elsewhere_keeps_the_claim():
    """Mentioned in a commit or a comment only: the issue's timeline holds the cross-reference."""
    result = decide(issues=[claimed(200, timeline=[_crossed(PULL, "bob")])], pulls=[pull(PULL, "bob", "A first pass.")])
    assert result["plan"] == []
    assert section(result["summary"], "Left alone") == (
        "- #12: @bob's pull request #700 refers to it, so the claim stands")


# A pull request closed without merging keeps nothing: the three days run from its closing. Before this,
# a closed one kept the claim for good, so an issue whose pull request was closed by hand never came back.

def test_a_claim_whose_pull_request_was_closed_unmerged_lapses_three_days_after_the_closing():
    closed = pull(PULL, "bob", "Closes #12.", state="closed", closed=72)
    result = decide(issues=[claimed(500)], pulls=[closed])
    assert kinds(result) == ["claim"] and result["plan"][0]["since"] == ago(72)


def test_a_pull_request_closed_unmerged_less_than_three_days_ago_leaves_the_claim_waiting():
    closed = pull(PULL, "bob", "Closes #12.", state="closed", closed=10)
    result = decide(issues=[claimed(500)], pulls=[closed])
    assert result["plan"] == []
    assert section(result["summary"], "Left alone") == f"- #12: @bob's claim, last active {ago(10)}, due {ago(-62)}"


def test_a_closed_pull_request_beside_an_open_one_does_not_cost_the_claim():
    pulls = [pull(701, "bob", "Closes #12.", state="closed", closed=300), pull(PULL, "bob", "Fixes #12.")]
    result = decide(issues=[claimed(500)], pulls=pulls)
    assert section(result["summary"], "Left alone") == (
        "- #12: @bob's pull request #700 refers to it, so the claim stands")


@pytest.mark.parametrize("where", ["listed", "timeline"])
def test_a_merged_pull_request_whose_issue_stayed_open_is_left_to_the_maintainer(where):
    if where == "listed":
        issues, pulls = [claimed(500)], [pull(PULL, "bob", "Closes #12.", merged=200)]
    else:
        issues = [claimed(500, timeline=[_crossed(PULL, "bob", state="closed", closed=200, merged=200)])]
        pulls = [pull(PULL, "bob", "A first pass.", merged=200)]
    result = decide(issues=issues, pulls=pulls)
    assert result["plan"] == []
    assert section(result["summary"], "Skipped: for the maintainer to decide") == (
        "- #12: @bob's pull request #700 was merged, but the issue is still open")


def test_a_cross_referenced_pull_request_closed_unmerged_restarts_the_three_days():
    issues = [claimed(500, timeline=[_crossed(PULL, "bob", state="closed", closed=30)])]
    result = decide(issues=issues, pulls=[pull(PULL, "bob", "A first pass.", state="closed", closed=30)])
    assert result["plan"] == []
    assert section(result["summary"], "Left alone") == f"- #12: @bob's claim, last active {ago(30)}, due {ago(-42)}"


@pytest.mark.parametrize("pointer", [
    "Opened PR #700: https://github.com/shuxiachai/academic-commercialization-agent/pull/700",
    "The fix is in https://github.com/shuxiachai/academic-commercialization-agent/pull/700.",
])
def test_a_pull_request_the_claimant_pointed_to_from_the_issue_keeps_the_claim(pointer):
    """Contributors here post "Opened PR #620: <link>" on the issue; a body that forgets the issue still counts."""
    thread = claimed(200, extra=[said(103, "bob", pointer, 150)])
    result = decide(issues=[thread], pulls=[pull(PULL, "bob", "Let readers retry failed reads.")])
    assert section(result["summary"], "Left alone") == (
        "- #12: @bob's pull request #700 refers to it, so the claim stands")


def test_only_the_claimant_pointing_to_their_own_pull_request_keeps_the_claim():
    """Bob points to carol's pull request; carol points to bob's, which is for another issue."""
    thread = claimed(200, extra=[said(103, "bob", "Waiting for #700 to land first.", 150),
                                 said(104, "carol", "Does #702 cover this?", 150)])
    pulls = [pull(PULL, "carol", "Another change."), pull(702, "bob", "Closes #40.")]
    assert kinds(decide(issues=[thread], pulls=pulls)) == ["claim"]


def test_an_issue_the_claimant_opened_is_not_a_pull_request():
    follow_up = issue(40, author="bob")
    follow_up["body"] = "A follow-up to #12."
    assert kinds(decide(issues=[claimed(200), follow_up])) == ["claim"]


def test_a_claim_with_its_pull_request_is_reported_as_standing_before_it_is_due():
    result = decide(issues=[claimed(10)], pulls=[pull(PULL, "bob", "Closes #12.")])
    assert section(result["summary"], "Left alone") == (
        "- #12: @bob's pull request #700 refers to it, so the claim stands")


def test_someone_elses_pull_request_does_not_keep_the_claim():
    cross = _crossed(703, "carol")
    pulls = [pull(PULL, "carol", "Closes #12."), pull(701, "bob", "Closes #120 and issues/123."),
             pull(703, "carol", "Mentions it in a commit.")]
    assert kinds(decide(issues=[claimed(72, timeline=[cross])], pulls=pulls)) == ["claim"]


def test_a_comment_by_the_claimant_restarts_the_three_days():
    still = decide(issues=[claimed(200, extra=[said(103, "bob", "Still on it.", 71)])])
    assert still["plan"] == []
    assert section(still["summary"], "Left alone") == f"- #12: @bob's claim, last active {ago(71)}, due {ago(-1)}"
    lapsed = decide(issues=[claimed(200, extra=[said(103, "Bob", "Still on it.", 72)])])
    assert kinds(lapsed) == ["claim"] and lapsed["plan"][0]["since"] == ago(72)


def test_a_reply_by_the_maintainer_restarts_the_three_days():
    """The claimant asked and waited on the answer; they get three days from the answer."""
    thread = claimed(200, extra=[said(103, "bob", "Which file holds the strings?", 150),
                                 said(104, MAINTAINER, "web/static/js/i18n.js.", 30)])
    assert decide(issues=[thread])["plan"] == []


def test_comments_by_anyone_else_do_not_restart_it():
    thread = claimed(72, extra=[said(103, "carol", "Is anyone on this?", 1), said(104, BOT, "Noted.", 1)])
    result = decide(issues=[thread])
    assert kinds(result) == ["claim"]
    assert [comment["id"] for comment in result["plan"][0]["comments"]] == [101, 102, 103, 104]


def test_claim_extended_leaves_the_claim_alone():
    result = decide(issues=[claimed(500, labels=["good first issue", EXTENDED])])
    assert result["plan"] == []
    assert section(result["summary"], "Left alone") == f"- #12: @bob's claim is labelled `{EXTENDED}`"


@pytest.mark.parametrize(("thread", "reason"), [
    (claimed(200, extra=[said(103, MAINTAINER, "Thanks, @carol — it's yours.", 150)]),
     "#12: its comments confirm it for @bob, @carol"),
    (claimed(200, assignees=["carol"]), "#12: confirmed for @bob but assigned to @carol"),
])
def test_an_ambiguous_claim_is_skipped_with_its_reason(thread, reason):
    result = decide(issues=[thread])
    assert result["plan"] == []
    assert section(result["summary"], "Skipped: for the maintainer to decide") == f"- {reason}"


def test_only_open_issues_the_maintainer_opened_are_read():
    result = decide(issues=[claimed(200, state="closed"), claimed(200, author="carol")])
    assert result["plan"] == []
    assert "0 open issues opened by @shuxiachai have comments, and 0 of them a confirmation" in result["summary"]


# Case B: a stalled pull request.

def test_a_stalled_pull_request_is_due_at_exactly_72_hours():
    result = decide(issues=[held_by("alice")], pulls=[stalled(72)])
    assert kinds(result) == ["stalled"]
    (item,) = result["plan"]
    assert (item["pull"], item["author"], item["since"], item["head"], item["issue"]) == (PULL, "alice", ago(72), HEAD, ISSUE)
    assert [comment["id"] for comment in item["comments"]] == [101, 102]
    assert section(result["summary"], "Would do") == (
        f"- Pull request #700 by @alice: `{WAITING}` since {ago(72)} with no push or reply, so post the closing "
        "note, close it, remove the label, and delete the 2 comments on #12.")


def test_a_stalled_pull_request_at_71_hours_is_left_alone():
    result = decide(issues=[held_by("alice")], pulls=[stalled(71)])
    assert result["plan"] == []
    assert section(result["summary"], "Left alone").splitlines() == [
        "- #12: @alice's pull request #700 refers to it, so the claim stands",
        f"- Pull request #700 by @alice: `{WAITING}` since {ago(71)}, due {ago(-1)}"]


def test_closing_posts_the_note_closes_and_clears_the_issue():
    decided = decide(issues=[held_by("alice", assignees=["alice"])], pulls=[stalled(80)], mode="act")
    result = act(decided)
    assert result["error"] is None and result["failed"] is None
    assert result["calls"] == [
        {"method": "issues.createComment", "issue_number": PULL, "body": NOTE},
        {"method": "pulls.update", "pull_number": PULL, "state": "closed"},
        {"method": "issues.removeLabel", "issue_number": PULL, "name": WAITING},
        {"method": "issues.deleteComment", "comment_id": 101},
        {"method": "issues.deleteComment", "comment_id": 102},
        {"method": "issues.removeAssignees", "issue_number": ISSUE, "assignees": ["alice"]},
    ]
    (closed,) = result["pulls"]
    assert closed["state"] == "closed" and closed["labels"] == []
    assert result["issues"][0]["comments"] == []


def test_two_stalled_pull_requests_for_one_issue_close_one_run_apart():
    """The second finds its issue's thread changed by the first, so the next run closes it on the cleared thread."""
    second = stalled(90)
    second["number"] = 701
    first_run = act(decide(issues=[held_by("alice")], pulls=[stalled(100), second], mode="act"))
    assert [pull["state"] for pull in first_run["pulls"]] == ["closed", "open"]
    assert section(first_run["summary"], "Left for the next run") == (
        "- Pull request #701: the comments on #12 changed after the backup, so the next run looks again")
    next_run = decide(issues=first_run["issues"], pulls=first_run["pulls"], mode="act")
    assert next_run["plan"][0]["comments"] == []
    closed = act(next_run)
    assert closed["calls"][:2] == [{"method": "issues.createComment", "issue_number": 701, "body": NOTE},
                                   {"method": "pulls.update", "pull_number": 701, "state": "closed"}]


def test_the_label_counts_from_its_latest_addition():
    timeline = [labeled(300), {"event": "unlabeled", "actor": user(MAINTAINER), "created_at": ago(250),
                               "label": {"name": WAITING}}, labeled(10)]
    assert decide(issues=[held_by("alice")], pulls=[stalled(10, timeline=timeline)])["plan"] == []


@pytest.mark.parametrize(("pulls", "issues", "reason"), [
    ([stalled(100, timeline=[labeled(100, actor="alice")])], [held_by("alice")],
     f"Pull request #700: @alice added `{WAITING}`, not @{MAINTAINER}"),
    ([stalled(100, timeline=[])], [held_by("alice")],
     f"Pull request #700: its timeline shows no `{WAITING}` being added"),
    ([stalled(100, body="A first pass at the reader.")], [],
     "Pull request #700 by @alice is due, but it refers to no issue"),
    ([stalled(100, body="Fixes the reader. See #12 and #14.")], [held_by("alice"), issue(14)],
     "Pull request #700 by @alice is due, but it refers to several issues (#12, #14)"),
    ([stalled(100)], [held_by("alice", state="closed")],
     "Pull request #700 by @alice is due, but its issue #12 is closed"),
    ([stalled(100)], [held_by("alice", author="alice")],
     f"Pull request #700 by @alice is due, but its issue #12 was opened by @alice, and only @{MAINTAINER}'s "
     "issues go back to the pool"),
    ([stalled(100)], [claimed(10, claimant="carol")],
     "Pull request #700 by @alice is due, but its issue #12 is confirmed for @carol"),
    ([stalled(100)], [issue(ISSUE, assignees=["carol"])],
     "Pull request #700 by @alice is due, but its issue #12 is assigned to @carol"),
    ([stalled(100, author=MAINTAINER)], [], f"Pull request #700 is @{MAINTAINER}'s own"),
    ([], [issue(ISSUE, labels=[WAITING])], f"#12 is an issue, and `{WAITING}` is for pull requests"),
])
def test_an_ambiguous_pull_request_is_skipped_with_its_reason(pulls, issues, reason):
    result = decide(issues=issues, pulls=pulls)
    assert result["plan"] == [], result["plan"]
    assert section(result["summary"], "Skipped: for the maintainer to decide") == f"- {reason}"


def test_a_closing_keyword_names_the_issue_among_other_mentions():
    body = "Closes #12. Written the way #14 asked, and like #650 did."
    other = pull(650, "carol", "Earlier work.", state="closed")
    result = decide(issues=[held_by("alice"), issue(14)], pulls=[stalled(100, body=body), other])
    assert kinds(result) == ["stalled"] and result["plan"][0]["issue"] == ISSUE


@pytest.mark.parametrize("where", [[EXTENDED, WAITING], "issue"])
def test_claim_extended_on_the_pull_request_or_its_issue_leaves_it_alone(where):
    labels = where if isinstance(where, list) else [WAITING]
    issues = [held_by("alice", labels=[EXTENDED] if where == "issue" else [])]
    result = decide(issues=issues, pulls=[stalled(500, labels=labels)])
    assert result["plan"] == []
    assert f"is labelled `{EXTENDED}`" in section(result["summary"], "Left alone")


# What the unlabel job misses, the hourly run catches: a reply removes the label instead.
@pytest.mark.parametrize(("activity", "reply"), [
    ({"comments": [said(201, "alice", "Pushed the change.", 5)]}, f"@alice commented at {ago(5)}"),
    ({"reviews": [{"user": user("alice"), "submitted_at": ago(5), "state": "COMMENTED"}]},
     f"@alice posted a review at {ago(5)}"),
    ({"review_comments": [{"user": user("alice"), "created_at": ago(5)}]}, f"@alice commented on a line at {ago(5)}"),
    ({"timeline": [labeled(100), {"event": "head_ref_force_pushed", "actor": user("alice"), "created_at": ago(5)}]},
     f"@alice force-pushed at {ago(5)}"),
    ({"commits": [{"sha": "abcdef1234", "committer": {"login": "alice"}, "commit": {"committer": {"date": ago(5)}}}]},
     f"commit abcdef1, dated {ago(5)}, is on the branch"),
    ({"commits": [{"sha": "abcdef1234", "committer": None, "commit": {"committer": {"date": ago(5)}}}]},
     f"commit abcdef1, dated {ago(5)}, is on the branch"),
])
def test_an_answer_after_the_label_removes_it_instead_of_closing(activity, reply):
    result = decide(issues=[held_by("alice")], pulls=[stalled(100, **activity)])
    assert result["plan"] == [{"kind": "reply", "pull": PULL, "author": "alice", "since": ago(100), "reply": reply}]
    done = act(result)
    assert done["calls"] == [{"method": "issues.removeLabel", "issue_number": PULL, "name": WAITING}]


@pytest.mark.parametrize("activity", [
    {"comments": [said(201, "alice", "Will do.", 101), said(202, MAINTAINER, "Any news?", 5),
                  said(203, "carol", "+1", 5)]},
    {"reviews": [{"user": user(MAINTAINER), "submitted_at": ago(5), "state": "CHANGES_REQUESTED"},
                 {"user": user("alice"), "submitted_at": None, "state": "PENDING"}]},
    {"commits": [{"sha": "1111111aaa", "committer": {"login": "web-flow"}, "commit": {"committer": {"date": ago(5)}}},
                 {"sha": "2222222bbb", "committer": {"login": MAINTAINER}, "commit": {"committer": {"date": ago(4)}}},
                 {"sha": "3333333ccc", "committer": {"login": "alice"}, "commit": {"committer": {"date": ago(101)}}}]},
])
def test_activity_that_is_not_the_authors_answer_leaves_it_due(activity):
    """The maintainer's nudge, someone else's +1, "Update branch", and the author's work from before the label."""
    assert kinds(decide(issues=[held_by("alice")], pulls=[stalled(100, **activity)])) == ["stalled"]


# Report-only mode and the backup.

@pytest.mark.parametrize("mode", ["", "report", "dry-run"])
def test_report_only_mode_decides_and_says_so_and_the_deleting_step_refuses(mode):
    issues = [claimed(80), claimed(200, number=13, claimant="alice")]
    pulls = [stalled(100, body="Closes #13."), stalled(100, body="Closes #12.", comments=[said(1, "dan", "Done.", 5)])]
    pulls[1].update(number=701, user=user("dan"))
    decided = decide(issues=issues, pulls=pulls, mode=mode)
    assert kinds(decided) == ["claim", "stalled", "reply"]
    assert decided["summary"].startswith("## Claim expiry: report only\n\nNothing was changed. To apply this plan, "
                                         "set the repository variable `CLAIM_EXPIRY_MODE` to `act`.")
    result = act(decided, mode=mode)
    assert result["calls"] == []
    assert result["error"] == "CLAIM_EXPIRY_MODE is not act, so this step changed nothing."


@pytest.mark.parametrize("mode", ["act", "ACT"])
def test_act_mode_is_read_as_the_workflow_condition_reads_it(mode):
    """`vars.CLAIM_EXPIRY_MODE == 'act'` ignores case in a GitHub expression; the scripts must agree."""
    decided = decide(issues=[claimed(80)], mode=mode)
    assert decided["summary"].startswith("## Claim expiry: acting\n")
    assert section(decided["summary"], "To do").startswith("- #12: @bob's claim")
    assert len(act(decided, mode=mode)["calls"]) == 2


def test_the_backup_holds_every_comment_in_full_and_is_what_gets_deleted():
    body = "I'd like to take this.\n\n```js\nconst a = 1 < 2 && 3 > 2;\n```\n</pre><script>alert(1)</script>"
    thread = issue(ISSUE, said(101, "bob", body, 90, edited=89), said(102, BOT, "Thanks, @bob — it's yours.", 80))
    decided = decide(issues=[thread], mode="act")
    saved = json.loads(decided["files"][BACKUP])
    assert (saved["repository"], saved["mode"], saved["limit_hours"]) == (
        "shuxiachai/academic-commercialization-agent", "act", 72)
    assert saved["plan"][0]["comments"] == [
        {"id": 101, "author": "bob", "created_at": ago(90), "updated_at": ago(89),
         "url": "https://github.com/shuxiachai/academic-commercialization-agent/issues/12#issuecomment-101", "body": body},
        {"id": 102, "author": BOT, "created_at": ago(80), "updated_at": ago(80),
         "url": "https://github.com/shuxiachai/academic-commercialization-agent/issues/12#issuecomment-102",
         "body": "Thanks, @bob — it's yours."},
    ]
    backup = section(decided["summary"], "Backup of every comment to be deleted")
    escaped = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    assert f"Comment 101 by @bob, {ago(90)}, edited {ago(89)}:\n\n<pre>{escaped}</pre>" in backup
    assert f"Comment 102 by @{BOT}, {ago(80)}:\n\n<pre>Thanks, @bob — it's yours.</pre>" in backup
    assert "<script>" not in backup and "</pre><script>" not in backup
    deleted = [call["comment_id"] for call in act(decided)["calls"] if call["method"] == "issues.deleteComment"]
    assert deleted == [comment["id"] for comment in saved["plan"][0]["comments"]]


def test_without_the_backup_file_nothing_is_deleted():
    decided = decide(issues=[claimed(80)], mode="act")
    result = act(decided, files={})
    assert result["calls"] == [] and "ENOENT" in result["error"]


@pytest.mark.parametrize("change", ["new comment", "edited comment", "assigned", "extended", "closed"])
def test_a_thread_that_moved_after_the_backup_is_left_for_the_next_run(change):
    decided = decide(issues=[claimed(80)], mode="act")
    (thread,) = decided["issues"]
    if change == "new comment":
        thread["comments"].append(said(103, "bob", "Sorry, on it now!", 0))
    elif change == "edited comment":
        thread["comments"][0]["updated_at"] = ago(0)
    elif change == "assigned":
        thread["assignees"] = ["bob"]
    elif change == "extended":
        thread["labels"] = [EXTENDED]
    else:
        thread["state"] = "closed"
    result = act(decided)
    assert result["calls"] == [] and result["failed"] is None
    assert section(result["summary"], "Done") == "None."
    assert section(result["summary"], "Left for the next run").endswith(", so the next run looks again")


@pytest.mark.parametrize("change", ["pushed", "commented", "unlabelled", "closed"])
def test_a_pull_request_that_moved_after_the_backup_is_not_closed(change):
    decided = decide(issues=[held_by("alice")], pulls=[stalled(80)], mode="act")
    (stalled_pull,) = decided["pulls"]
    if change == "pushed":
        stalled_pull["head"] = "0" * 40
    elif change == "commented":
        stalled_pull["comments"].append(said(301, "alice", "Done, see the new commit.", 0))
    elif change == "unlabelled":
        stalled_pull["labels"] = []
    else:
        stalled_pull["state"] = "closed"
    result = act(decided)
    assert result["calls"] == []


def test_a_failure_part_way_fails_the_run_and_the_rest_still_runs():
    decided = decide(issues=[claimed(80), issue(13, said(201, "carol", CLAIM, 90),
                                                said(202, MAINTAINER, "Thanks, @carol — it's yours.", 80))],
                     mode="act")
    decided["files"][BACKUP] = decided["files"][BACKUP].replace('"kind": "claim",\n      "issue": 12',
                                                                '"kind": "unknown",\n      "issue": 12')
    result = act(decided)
    assert result["calls"] == [{"method": "issues.deleteComment", "comment_id": 201},
                                {"method": "issues.deleteComment", "comment_id": 202}]
    assert section(result["summary"], "Failed") == "- #12: unknown kind unknown"
    assert result["failed"] == "1 of 2 cases failed part-way; the backup artifact holds every comment."


def test_a_quiet_run_says_what_it_checked():
    result = decide(issues=[issue(20, said(1, "carol", "Does this happen on Firefox?", 5))])
    assert result["plan"] == [] and result["outputs"] == {"count": "0"}
    assert ("1 open issues opened by @shuxiachai have comments, and 0 of them a confirmation; 0 open items carry "
            f"`{WAITING}`.") in result["summary"]
    for title in ("Would do", "Skipped: for the maintainer to decide", "Left alone"):
        assert section(result["summary"], title) == "None."


# The unlabel job: the author's comment takes the label off as it happens. Their push is read by the
# scheduled run (test_an_answer_after_the_label_removes_it_instead_of_closing).

def _pull_payload(author, labels):
    return {"number": PULL, "user": user(author), "labels": [{"name": name} for name in labels]}


def unlabel(actor, *, mode="act", author="alice", labels=(WAITING,), on_pull=True, pull_labels=None):
    thread = _pull_payload(author, labels)
    if on_pull:
        thread["pull_request"] = {"url": f"pulls/{PULL}"}
    payload = {"issue": thread, "comment": {"user": user(actor), "body": "Done."}}
    pulls = [pull(PULL, author, "Closes #12.", labels=list(labels if pull_labels is None else pull_labels))]
    result = _run(UNLABEL, pulls=pulls, mode=mode, event="issue_comment", payload=payload)
    assert result["error"] is None, result["error"]
    return result


def test_the_authors_comment_removes_the_label():
    result = unlabel("Alice")
    assert result["calls"] == [{"method": "issues.removeLabel", "issue_number": PULL, "name": WAITING}]
    assert result["summary"] == f"Pull request #700: @alice commented, so `{WAITING}` was removed.\n"


@pytest.mark.parametrize(("actor", "reason"), [
    (MAINTAINER, f"@{MAINTAINER} commented, and only the author, @alice, answers a change request"),
    ("carol", "@carol commented, and only the author, @alice, answers a change request"),
])
def test_anyone_elses_comment_leaves_the_label(actor, reason):
    """The maintainer following up on a stalled pull request is not the contributor answering."""
    result = unlabel(actor)
    assert result["calls"] == []
    assert result["summary"] == f"Pull request #700: left `{WAITING}` alone, because {reason}.\n"


@pytest.mark.parametrize(("labels", "on_pull", "reason"), [
    ((), True, f"it does not carry `{WAITING}`"),
    ((WAITING,), False, "the comment is on an issue"),
])
def test_the_script_checks_what_the_job_condition_already_filters(labels, on_pull, reason):
    """The job's `if` keeps these out; the script holds the same line if that condition is ever loosened."""
    result = unlabel("alice", labels=labels, on_pull=on_pull)
    assert result["calls"] == []
    assert result["summary"] == f"Pull request #700: left `{WAITING}` alone, because {reason}.\n"


def test_in_report_only_mode_the_label_stays_on():
    result = unlabel("alice", mode="")
    assert result["calls"] == []
    assert result["summary"] == (
        f"Pull request #700: @alice commented, so this would remove `{WAITING}`. Report only: nothing was changed "
        "(set the repository variable `CLAIM_EXPIRY_MODE` to `act` to apply).\n")


def test_a_label_already_gone_is_not_an_error():
    result = unlabel("alice", pull_labels=())
    assert result["calls"] == [{"method": "issues.removeLabel", "issue_number": PULL, "name": WAITING}]


# The workflow around the scripts.

def test_the_workflow_runs_hourly_and_on_the_authors_answer_only():
    workflow = _workflow()
    # YAML 1.1 reads the bare key `on` as True. No pull_request_target: since 2026-12-03 GitHub refuses it
    # on public repositories unless an Actions policy allows it, and every such run failed to start.
    assert workflow[True] == {"schedule": [{"cron": "41 * * * *"}], "workflow_dispatch": None,
                              "issue_comment": {"types": ["created"]}}
    assert workflow["permissions"] == {"contents": "read", "issues": "write", "pull-requests": "write"}
    # One expiry run at a time per repository; each label run in a group of
    # its own, so that a queued label removal is never dropped.
    assert workflow["concurrency"] == {
        "group": "claim-expiry-${{ (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') "
                 "&& github.repository || format('label-{0}', github.run_id) }}",
        "cancel-in-progress": False}
    jobs = workflow["jobs"]
    assert set(jobs) == {"expire", "unlabel"}
    assert all("permissions" not in job and "continue-on-error" not in job for job in jobs.values())
    assert " ".join(jobs["expire"]["if"].split()) == (
        "github.repository == 'shuxiachai/academic-commercialization-agent' "
        "&& (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')")
    assert " ".join(jobs["unlabel"]["if"].split()) == (
        "github.repository == 'shuxiachai/academic-commercialization-agent' "
        "&& github.event_name == 'issue_comment' && github.event.issue.pull_request "
        "&& contains(github.event.issue.labels.*.name, 'awaiting-contributor')")


def test_the_deleting_step_runs_only_in_act_mode_and_only_after_the_backup_is_uploaded():
    """Steps run in order and a failed one skips the rest, so the upload must come between and must not be optional."""
    decide_step, upload, act_step = _steps("expire")
    mode = {"CLAIM_EXPIRY_MODE": "${{ vars.CLAIM_EXPIRY_MODE }}"}
    backup = "${{ runner.temp }}/claim-expiry-backup.json"
    assert decide_step["id"] == "decide" and "if" not in decide_step
    assert decide_step["env"] == {**mode, "BACKUP_FILE": backup}
    assert upload["uses"].startswith("actions/upload-artifact@")  # pinned and reviewed in test_ci_workflow.py
    assert upload["if"] == "steps.decide.outputs.count != '0'"
    assert upload["with"] == {"name": "claim-expiry-backup-${{ github.run_id }}-${{ github.run_attempt }}",
                              "path": backup, "if-no-files-found": "error", "retention-days": 90}
    assert act_step["name"] == "Act on the plan"
    assert act_step["if"] == "steps.decide.outputs.count != '0' && vars.CLAIM_EXPIRY_MODE == 'act'"
    assert act_step["env"] == {**mode, "BACKUP_FILE": backup}
    for step in (decide_step, upload, act_step):
        assert "continue-on-error" not in step
        assert not re.search(r"always\(\)|failure\(\)|cancelled\(\)", str(step.get("if", "")))
    (unlabel_step,) = _steps("unlabel")
    assert unlabel_step["env"] == mode


def test_the_workflow_runs_no_repository_code_and_holds_no_secret():
    """No checkout and no run step: nothing from a branch or a pull request executes with this token."""
    text = WORKFLOW.read_text(encoding="utf-8")
    for absent in ("secrets.", "actions/checkout", "getOctokit", "run:", "github-token"):
        assert absent not in text, absent
    for job in _workflow()["jobs"].values():
        for step in job["steps"]:
            assert step["uses"].split("@")[0] in {"actions/github-script", "actions/upload-artifact"}
            if step["uses"].startswith("actions/github-script@"):
                assert set(step["with"]) == {"script"}, "The default token only; no other token or input"
                # GitHub would expand an expression inside the script text before it runs.
                assert "${{" not in step["with"]["script"]
                assert re.findall(r"require\('([^']+)'\)", step["with"]["script"]) in ([], ["fs"])


@pytest.mark.parametrize("name", ["CONFIRMATION", "CONFIRMERS"])
def test_both_workflows_read_a_confirmation_alike(name):
    """The pattern and who may write it: a claim one workflow counts as held, the other can release."""
    def line(text):
        (found,) = [line.strip() for line in text.splitlines() if line.strip().startswith(f"const {name} = ")]
        return found
    assert line(_script(*DECIDE)) == line(CONFIRM_WORKFLOW.read_text(encoding="utf-8"))
