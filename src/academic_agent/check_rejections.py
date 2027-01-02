"""Which agent's answer failed its guardrail on every attempt, and which check.

CrewAI's final error names neither the task nor the agent, and the guardrail's
message can quote the model's answer, so only the node, a fixed code for the
check and the number of calls are kept. The same goes for an answer that was
rejected once and passed on a later attempt.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Final

from academic_agent.checkpoint_runtime import TASK_NODES

_MARKERS: Final[tuple[tuple[str, str], ...]] = (
    ("Return exactly one valid JSON object", "analysis_format"),
    ("has no source_ids", "finding_without_sources"),
    ("references unknown sources", "unknown_source_ids"),
    ("Report body cites unknown source IDs", "unknown_source_ids"),
    ("duplicate source IDs", "duplicate_ids"),
    ("is duplicated", "duplicate_ids"),
    ("must state its limitations", "estimate_without_limitations"),
    ("Return only a JSON object with a corrections array", "correction_plan"),
    ("Report is too short", "report_shortened"),
    ("Report shrank too much", "report_shortened"),
    ("contains invalid source IDs", "score_source_ids"),
    ("references source IDs not present in the context", "score_source_ids"),
    ("Score prose references IDs absent from context", "score_source_ids"),
    ("Cite the IDs that drove this score", "score_without_sources"),
    ("has wrong domain", "score_wrong_domain"),
    ("Score prose contains malformed citations", "score_citation_form"),
    ("says the patent registry is empty", "score_patent_claim"),
    ("Patent search results cannot establish", "score_patent_claim"),
)

CHECK_CODES: Final[frozenset[str]] = frozenset({*(code for _, code in _MARKERS), "other"})


def check_code(message: str) -> str:
    """The code of the marker found earliest in a guardrail's message, else "other"."""

    found = [(message.find(marker), code) for marker, code in _MARKERS if marker in message]
    return min(found)[1] if found else "other"


class CheckRejectionRecorder:
    """Count each task's guardrail calls and rejections, and keep the one that ended its retries."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.failure: dict[str, Any] | None = None
        self.rejected: dict[tuple[str, str], int] = {}

    def rejected_answers(self) -> list[dict[str, Any]]:
        """How often each check rejected each agent's answer, retries that then passed included."""

        return [{"agent": agent, "check": check, "count": count}
                for (agent, check), count in self.rejected.items()]

    def take_failure(self, agent: str) -> dict[str, Any] | None:
        """Remove and return the recorded failure when it belongs to ``agent``."""

        if self.failure is not None and self.failure.get("agent") == agent:
            failure = self.failure
            self.failure = None
            return failure
        return None

    def _wrap(
        self,
        node: str,
        task: Any,
        guardrail: Callable[[Any], tuple[bool, Any]],
    ) -> Callable[[Any], tuple[bool, Any]]:
        def recorded(output: Any) -> tuple[bool, Any]:
            result = guardrail(output)
            calls = self.calls[node] = self.calls.get(node, 0) + 1
            passed, payload = result
            if not passed:
                check = check_code(str(payload))
                self.rejected[node, check] = self.rejected.get((node, check), 0) + 1
                if self.failure is None and calls == getattr(task, "guardrail_max_retries", 0) + 1:
                    self.failure = {"agent": node, "check": check, "attempts": calls}
            return result

        return recorded

    def instrument(self, tasks: Sequence[Any]) -> None:
        for node, task in zip(TASK_NODES, tasks, strict=False):
            guardrail = getattr(task, "guardrail", None)
            if not callable(guardrail):
                continue
            recorded = self._wrap(node, task, guardrail)
            task.guardrail = recorded
            # CrewAI 1.14.7 copies the public field into this private slot when
            # the Task is built and runs the private one; assigning the public
            # field later does not refresh it.
            if hasattr(task, "_guardrail"):
                task._guardrail = recorded
