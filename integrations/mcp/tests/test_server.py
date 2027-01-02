import asyncio
import json
import logging
import re

import pytest

# The project's own `pytest` also finds this folder, but its environment does
# not have this package's dependencies. Skip there; run with --project.
pytest.importorskip("mcp.server.mcpserver")

import httpx2  # noqa: E402
from mcp import Client  # noqa: E402

import server as aca  # noqa: E402

SAMPLE = {
    "slug": "demo", "title": "Demo", "language": "English",
    "committed": "2026-11-20", "overall_score": 69.3, "trl_score": 7.3,
}


def fake_get(url, **kwargs):
    request = httpx2.Request("GET", url)
    if url.endswith("/api/samples"):
        return httpx2.Response(200, json=[SAMPLE], request=request)
    if url.endswith("/api/samples/demo"):
        return httpx2.Response(200, text="# Report", request=request)
    return httpx2.Response(404, request=request)


def call(tool, arguments):
    async def run():
        async with Client(aca.server) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(run())


def test_list_samples(monkeypatch):
    monkeypatch.setattr(httpx2, "get", fake_get)
    result = call("list_samples", {})
    assert result.structured_content["result"][0]["name"] == "demo"


def test_read_sample_starts_with_the_warning(monkeypatch):
    monkeypatch.setattr(httpx2, "get", fake_get)
    result = call("read_sample", {"name": "demo"})
    assert result.content[0].text.startswith(aca.WARNING)


def test_unknown_sample_is_an_error(monkeypatch):
    monkeypatch.setattr(httpx2, "get", fake_get)
    assert call("read_sample", {"name": "nope"}).is_error


RUN = "20261230T120000Z-ab12cd34"
RUNNING = "20261230T130000Z-99ff00aa"
RUN_REPLIES = {
    RUN: {"state": "completed", "stage": "done"},
    f"{RUN}/scores": {"overall_score": 69.3},
    f"{RUN}/sources": {"academic_sources": [{"source_id": "A1", "title": "A study"}]},
    f"{RUN}/decision": {"asked": False},
    RUNNING: {"state": "running", "stage": "writer"},
}


def fake_run_get(url, **kwargs):
    request = httpx2.Request("GET", url)
    body = RUN_REPLIES.get(url.split("/api/runs/")[-1])
    if body is None:
        return httpx2.Response(404, request=request)
    return httpx2.Response(200, json=body, request=request)


def test_completed_run(monkeypatch):
    monkeypatch.setattr(httpx2, "get", fake_run_get)
    answer = call("read_assessment", {"run": RUN}).content[0].text
    assert answer.startswith(aca.WARNING)
    assert "overall_score: 69.3" in answer
    assert "A1: A study" in answer


def test_unfinished_run(monkeypatch):
    monkeypatch.setattr(httpx2, "get", fake_run_get)
    answer = call("read_assessment", {"run": RUNNING}).content[0].text
    assert answer == "State: running\nStage: writer"


def test_unknown_run_error_hides_the_id(monkeypatch):
    monkeypatch.setattr(httpx2, "get", fake_run_get)
    unknown = "20260101T000000Z-deadbeef"
    result = call("read_assessment", {"run": unknown})
    assert result.is_error
    assert unknown not in result.content[0].text


def test_link_to_another_host_is_not_fetched(monkeypatch):
    def must_not_run(url, **kwargs):
        raise AssertionError("fetched")

    monkeypatch.setattr(httpx2, "get", must_not_run)
    result = call("read_assessment", {"run": f"https://example.com/run/{RUN}"})
    assert result.is_error
    assert "Only links to" in result.content[0].text


def test_the_report_comes_after_the_warning(monkeypatch):
    def fake(url, **kwargs):
        if url.endswith("/report?view=display"):
            return httpx2.Response(200, text="# Run report", request=httpx2.Request("GET", url))
        return fake_run_get(url, **kwargs)

    monkeypatch.setattr(httpx2, "get", fake)
    answer = call("read_assessment", {"run": RUN, "include_report": True}).content[0].text
    assert answer.startswith(aca.WARNING)
    assert "# Run report" in answer


def test_unknown_sample_names_the_problem(monkeypatch):
    monkeypatch.setattr(httpx2, "get", fake_get)
    for name in ("nope", "../runs/x"):
        result = call("read_sample", {"name": name})
        assert result.is_error
        assert aca.UNKNOWN_SAMPLE in result.content[0].text


def test_a_network_failure_does_not_show_the_run_id(monkeypatch, caplog):
    def broken(url, **kwargs):
        raise httpx2.ConnectError(f"cannot reach {url}")

    monkeypatch.setattr(httpx2, "get", broken)
    caplog.set_level(logging.INFO)
    result = call("read_assessment", {"run": RUN})
    assert result.is_error
    assert RUN not in result.content[0].text
    assert RUN not in caplog.text


def test_only_the_tools_that_spend_are_not_marked_read_only():
    async def run():
        async with Client(aca.server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(run())
    assert {tool.name for tool in tools if not tool.annotations.read_only_hint} == {
        "preview_topic", "start_assessment",
    }


# ── The tools that use the access token ────────────────────────────────────

TOKEN = "aca_" + "t0ken-" * 7
TOPIC = "solid-state batteries"
START = {"topic": TOPIC, "cost_accepted": True}
ACCEPTED = {"run_id": RUN, "state": "running", "topic": TOPIC, "assessment_mode": "orientation"}
QUOTA = {"limit": 5, "used": 2, "remaining": 3, "resets_at": "2027-01-03T00:00:00Z"}
ACCOUNT_TOOLS = (("list_assessments", {}), ("preview_topic", {"topic": TOPIC}), ("start_assessment", START))


class Service:
    """Recorded replies behind the real client, so the headers and the log lines are real."""

    def __init__(self):
        self.replies = {}
        self.requests = []
        self.proxies_used = None

    def handle(self, request):
        self.requests.append(request)
        reply = self.replies[request.method, request.url.path]
        reply = reply.pop(0) if isinstance(reply, list) else reply
        if isinstance(reply, Exception):
            raise reply
        status, body, *headers = reply
        return httpx2.Response(status, json=body, headers=headers[0] if headers else None)

    def request(self, method, url, trust_env=True, **kwargs):
        self.proxies_used = trust_env
        with httpx2.Client(transport=httpx2.MockTransport(self.handle)) as client:
            return client.request(method, url, **kwargs)

    def keys(self):
        return [request.headers.get("Idempotency-Key") for request in self.requests]


@pytest.fixture
def service(monkeypatch):
    service = Service()
    monkeypatch.setattr(httpx2, "request", service.request)
    monkeypatch.setenv("ACA_TOKEN", TOKEN)
    monkeypatch.delenv("ACA_BASE_URL", raising=False)
    monkeypatch.setattr(aca, "open_starts", {})
    return service


def refused(status, code, sentence="The service's own sentence."):
    return status, {"detail": sentence}, {"X-Error-Code": code}


def test_nothing_is_posted_before_the_cost_is_accepted(service):
    service.replies["GET", "/api/quota"] = (200, QUOTA)
    result = call("start_assessment", {"topic": TOPIC})
    answer = result.content[0].text
    assert not result.is_error
    assert answer.startswith("Nothing was started.")
    assert "billed to the API keys saved with the account" in answer
    assert "Left today: 3 of 5." in answer
    assert "Ask the user" in answer
    assert [request.method for request in service.requests] == ["GET"]


def test_an_accepted_start_sends_what_was_asked_for(service):
    service.replies["POST", "/api/runs"] = (202, ACCEPTED)
    plan = {"search_topic": "solid-state battery", "aliases": [], "components": []}
    context = {"decision_owner": "University technology transfer manager"}
    result = call("start_assessment", {**START, "decision_context": context, "search_plan": plan})
    assert f"Run ID: {RUN}" in result.content[0].text
    assert f"https://academic-agent.cc/run/{RUN}" in result.content[0].text
    (request,) = service.requests
    assert json.loads(request.content) == {"topic": TOPIC, "decision_context": context, "search_plan": plan}
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert re.fullmatch(r"v1\.[0-9]{10}\.[0-9a-f]{64}", request.headers["Idempotency-Key"])


LOST = (
    httpx2.ReadTimeout("no answer"),
    (502, None),
    (202, {"run_id": None}),
    (307, None, {"Location": "https://example.com/api/runs"}),
)


@pytest.mark.parametrize("lost", LOST, ids=("timeout", "gateway", "unreadable", "redirect"))
def test_a_start_whose_answer_is_lost_is_not_made_twice(service, lost):
    service.replies["POST", "/api/runs"] = [lost, (202, ACCEPTED), (202, ACCEPTED), (202, ACCEPTED)]
    first = call("start_assessment", START)
    assert first.is_error
    assert "may have started" in first.content[0].text and "list_assessments" in first.content[0].text
    assert len(service.requests) == 1

    call("start_assessment", {**START, "topic": "another topic"})
    assert f"Run ID: {RUN}" in call("start_assessment", START).content[0].text
    call("start_assessment", START)
    lost_key, other_key, same_start_key, next_start_key = service.keys()
    assert same_start_key == lost_key
    assert len({lost_key, other_key, next_start_key}) == 3


@pytest.mark.parametrize(("code", "status", "kept"), [
    ("account_busy", 429, False),
    ("byok_required", 401, False),
    ("worker_start_failed", 500, False),
    ("paid_receipt_pending", 409, True),
    ("receipt_unavailable", 503, True),
])
def test_a_refusal_is_shown_and_ends_the_key_unless_the_start_is_still_open(service, code, status, kept):
    service.replies["POST", "/api/runs"] = refused(status, code)
    for _ in range(2):
        result = call("start_assessment", START)
        assert result.is_error
        assert f"The service's own sentence. ({code})" in result.content[0].text
    first, second = service.keys()
    assert (first == second) is kept


def test_a_field_that_does_not_fit_is_named(service):
    problem = {"type": "string_too_short", "loc": ["body", "topic"], "msg": "String should have at least 3 characters"}
    service.replies["POST", "/api/plan"] = (422, {"detail": [problem]})
    answer = call("preview_topic", {"topic": "x"}).content[0].text
    assert "topic: String should have at least 3 characters" in answer


PLAN = {
    "planned": True, "no_plan_reason": None, "resolved": True, "search_topic": "solid-state battery",
    "aliases": ["all-solid-state battery"], "components": [], "identified_paper": None,
}


def test_a_preview_gives_the_plan_to_start_with(service):
    service.replies["POST", "/api/plan"] = (200, PLAN)
    answer = call("preview_topic", {"topic": TOPIC}).content[0].text
    assert answer.startswith("Search phrase: solid-state battery\nAliases: all-solid-state battery\nParts: none\n")
    plan = json.loads(answer.rsplit("search_plan: ", 1)[1])
    assert plan == {name: PLAN[name] for name in ("search_topic", "aliases", "components")}
    assert json.loads(service.requests[0].content) == {"topic": TOPIC}


def test_a_preview_of_a_paper_says_to_start_with_its_title(service):
    paper = {"title": "A study", "url": "https://doi.org/10.1/x", "source": "crossref"}
    service.replies["POST", "/api/plan"] = (200, {**PLAN, "identified_paper": paper})
    answer = call("preview_topic", {"topic": "10.1/x"}).content[0].text
    assert answer.startswith(aca.WARNING)
    assert "Paper: A study (https://doi.org/10.1/x)" in answer
    assert "start with the paper's title as the topic" in answer


@pytest.mark.parametrize("change", [
    {"planned": False, "no_plan_reason": "key_refused"}, {"resolved": False},
])
def test_a_topic_without_a_reading_gives_no_plan(service, change):
    service.replies["POST", "/api/plan"] = (200, {**PLAN, **change})
    answer = call("preview_topic", {"topic": TOPIC}).content[0].text
    assert "search_plan" not in answer
    assert change.get("no_plan_reason", "clearer") in answer


def test_list_assessments(service):
    run = {"run_id": RUN, "topic": TOPIC, "state": "running", "started_at": "2026-12-30T12:00:00Z", "duration": "2m"}
    service.replies["GET", "/api/runs"] = (200, {"runs": [run], "total": 1})
    result = call("list_assessments", {})
    assert result.structured_content["result"] == [
        {"run_id": RUN, "topic": TOPIC, "state": "running", "started": "2026-12-30T12:00:00Z"},
    ]


@pytest.mark.parametrize(("name", "value", "says"), [
    ("ACA_TOKEN", "", "Set ACA_TOKEN"),
    ("ACA_TOKEN", "sk-not-an-access-token", "Set ACA_TOKEN"),
    ("ACA_BASE_URL", "http://example.com", "only goes out over https"),
    ("ACA_BASE_URL", "http://localhost.example.com", "only goes out over https"),
])
def test_without_a_token_or_a_private_address_nothing_is_sent(service, monkeypatch, name, value, says):
    monkeypatch.setenv(name, value)
    for tool, arguments in (*ACCOUNT_TOOLS, ("start_assessment", {"topic": TOPIC})):
        result = call(tool, arguments)
        assert result.is_error and says in result.content[0].text, tool
        assert not value or value not in result.content[0].text
    assert service.requests == [] and aca.open_starts == {}


def test_this_computer_may_get_the_token_without_https(service, monkeypatch):
    monkeypatch.setenv("ACA_BASE_URL", "http://localhost:8000/")
    service.replies["GET", "/api/runs"] = (200, {"runs": [], "total": 0})
    assert call("list_assessments", {}).structured_content["result"] == []
    assert str(service.requests[0].url) == "http://localhost:8000/api/runs"
    assert service.proxies_used is False  # a proxy would see the token in the clear


def test_the_tools_that_need_no_account_never_send_the_token(service, monkeypatch):
    sent = []
    monkeypatch.setattr(httpx2, "get", lambda url, **kwargs: sent.append(kwargs) or fake_get(url))
    for tool, arguments in (("list_samples", {}), ("read_sample", {"name": "demo"}), ("read_assessment", {"run": RUN})):
        call(tool, arguments)
    assert sent and all("headers" not in kwargs for kwargs in sent)


@pytest.mark.parametrize("reply", ["refused", "unreachable"])
def test_no_answer_and_no_log_line_holds_the_token_or_a_key(service, caplog, reply):
    caplog.set_level(logging.DEBUG)

    def handle(request):
        secrets = " ".join(request.headers.get(name, "") for name in ("Authorization", "Idempotency-Key"))
        service.requests.append(request)
        if reply == "unreachable":
            raise httpx2.ConnectError(f"cannot send {secrets}")
        return httpx2.Response(403, json={"detail": f"Not with {secrets}."}, headers={"X-Error-Code": "token_not_allowed"})

    service.handle = handle
    shown = [call(tool, arguments).content[0].text for tool, arguments in ACCOUNT_TOOLS]
    key = service.keys()[-1]
    assert len(service.requests) == 3 and key
    assert "start_assessment" in caplog.text
    for text in (*shown, caplog.text):
        assert TOKEN not in text and key not in text
