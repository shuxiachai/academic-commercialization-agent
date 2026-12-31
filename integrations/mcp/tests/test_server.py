import asyncio
import logging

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


def test_every_tool_is_marked_read_only():
    async def run():
        async with Client(aca.server) as client:
            return (await client.list_tools()).tools

    assert all(tool.annotations.read_only_hint for tool in asyncio.run(run()))
