"""Tell an analyst that answered with a JSON array to send one object."""

# No `from __future__ import annotations`: CrewAI checks a guardrail's return
# annotation at runtime and rejects a string where it expects Tuple[bool, Any].
import json
from collections.abc import Callable
from typing import Any

from crewai import TaskOutput


def name_json_array(
    guardrail: Callable[[TaskOutput], tuple[bool, Any]],
) -> Callable[[TaskOutput], tuple[bool, Any]]:
    """Wrap an evidence guardrail to append a shape hint when a rejected answer is a JSON array."""

    def validate_with_array_hint(output: TaskOutput) -> tuple[bool, Any]:
        ok, result = guardrail(output)
        if ok or not isinstance(result, str):
            return ok, result
        raw = getattr(output, "raw", None)
        if not isinstance(raw, str):
            return ok, result
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return ok, result
        if not isinstance(parsed, list):
            return ok, result
        hint = (
            f"Your answer was a JSON array of {len(parsed)} items, not one object. "
            'Return one JSON object with three keys: "scope_summary" (a string), '
            '"findings" (the array of findings) and "limitations" (a list of strings).'
        )
        separator = "" if result.endswith(" ") else " "
        return False, f"{result}{separator}{hint}"

    return validate_with_array_hint
