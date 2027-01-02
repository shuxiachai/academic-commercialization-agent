"""Keep every refusal raised by an API route visible in OpenAPI."""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

import pytest

from api import account_tokens, main


app = main.app


SOURCE = Path(__file__).parents[1] / "api" / "main.py"
_UNRESOLVED_STATUS_ALLOWLIST = {
    ("_upload_paper_bytes", "exc.status"): (
        "ReceiptError is defined outside main.py and its statuses are asserted "
        "by test_out_of_route_refusal_sources_are_documented"
    ),
}

# Codes the walker finds through a shared helper on a route that can never answer them.
_UNREACHABLE_CODES = {
    # _admission_code serves every paid route, but no access token may upload a paper.
    ("POST", "/api/papers"): {"token_daily_limit"},
}

_POST_RECEIPT_CODES = {
    400: {"invalid_receipt_key"},
    404: {"receipt_not_found"},
    409: {"paid_receipt_pending", "receipt_conflict"},
    410: {"receipt_expired"},
    503: {"receipt_capacity", "receipt_unavailable"},
}
_RECEIPT_ROUTE_CODES = {
    ("GET", "/api/receipts"): {
        400: {"invalid_receipt_key"},
        404: {"receipt_not_found"},
        410: {"receipt_expired", "receipt_result_expired"},
        503: {"receipt_unavailable"},
    },
    ("POST", "/api/runs"): _POST_RECEIPT_CODES,
    ("POST", "/api/runs/{run_id}/resume"): _POST_RECEIPT_CODES,
    ("POST", "/api/papers"): {
        **_POST_RECEIPT_CODES,
        410: {"receipt_expired", "receipt_result_expired"},
    },
}
_UPLOAD_CODES = {
    400: {"upload_disconnected"},
    408: {"upload_timeout"},
    413: {"upload_too_large"},
    429: {"upload_capacity"},
}

# AccountError is raised in api/accounts.py, outside the same-file walker. These
# are the codes that can escape each route's particular calls. In particular,
# the 422 entries name codes absent from _account_refusal's mapping rather than
# treating its default status as an unexplained empty set.
_ACCOUNT_ROUTE_CODES = {
    ("POST", "/api/auth/register"): {
        401: {"invalid_credentials"},
        403: {"disabled", "invite_required", "signup_closed"},
        404: {"accounts_disabled"},
        409: {"email_taken"},
        422: {"invalid_email", "weak_password"},
        429: {"locked", "signup_throttled"},
    },
    ("POST", "/api/auth/login"): {
        401: {"invalid_credentials"}, 403: {"disabled"},
        404: {"accounts_disabled"}, 429: {"locked"},
    },
    ("POST", "/api/auth/verify"): {
        400: {"verification_invalid"}, 404: {"accounts_disabled"},
        410: {"verification_expired"},
    },
    ("POST", "/api/auth/verify/resend"): {
        403: {"disabled"}, 404: {"accounts_disabled"}, 409: {"already_verified", "email_changed"},
        422: {"unknown_account"}, 429: {"verification_cooldown"},
    },
    ("POST", "/api/auth/email/correct"): {
        401: {"invalid_credentials"}, 403: {"disabled", "address_reserved"},
        404: {"accounts_disabled"}, 409: {"already_verified", "email_taken"},
        422: {"invalid_email", "email_unchanged", "weak_password", "unknown_account"},
        429: {"locked", "verification_cooldown", "email_change_limit"},
        503: {"mail_unavailable"},
    },
    ("POST", "/api/auth/password/reset"): {
        400: {"reset_invalid"}, 403: {"disabled"},
        404: {"accounts_disabled"}, 410: {"reset_expired"},
        422: {"weak_password"},
    },
    ("POST", "/api/auth/password"): {
        401: {"invalid_credentials"}, 404: {"accounts_disabled"},
        403: {"disabled"}, 409: {"email_changed"},
        422: {"weak_password", "unknown_account"}, 429: {"locked"},
    },
    ("POST", "/api/auth/delete-account"): {
        401: {"invalid_credentials"}, 404: {"accounts_disabled"},
        429: {"locked"},
    },
    ("POST", "/api/auth/tokens"): {
        401: {"invalid_credentials"}, 404: {"accounts_disabled"},
        429: {"locked"},
    },
    ("PUT", "/api/auth/webhook"): {
        401: {"invalid_credentials"}, 404: {"accounts_disabled"},
        429: {"locked"},
    },
    ("POST", "/api/admin/accounts/{user_id}/password-reset"): {
        401: {"invalid_credentials"},
        404: {"accounts_disabled", "unknown_account"},
        409: {"own_account"}, 422: {"unknown_account"}, 429: {"locked"},
    },
    ("POST", "/api/admin/accounts/{user_id}/disabled"): {
        401: {"invalid_credentials"},
        404: {"accounts_disabled", "unknown_account"},
        409: {"own_account"}, 429: {"locked"},
    },
}

_ACCOUNT_ROUTE_CODES.update({
    ("POST", "/api/auth/email-change"): {
        401: {"invalid_credentials"}, 403: {"disabled", "invite_required"}, 404: {"accounts_disabled"},
        409: {"email_change_unverified", "email_taken"},
        422: {"invalid_email", "email_unchanged", "weak_password", "unknown_account"},
        429: {"locked", "verification_cooldown", "email_change_limit", "email_link_limit"}, 503: {"mail_unavailable"},
    },
    ("POST", "/api/auth/email-change/resend"): {
        403: {"disabled"}, 404: {"accounts_disabled"}, 409: {"email_change_missing"}, 422: {"unknown_account"},
        429: {"verification_cooldown", "email_link_limit"}, 503: {"mail_unavailable"},
    },
    ("DELETE", "/api/auth/email-change"): {
        403: {"disabled"}, 404: {"accounts_disabled"}, 422: {"unknown_account"},
    },
    ("GET", "/api/auth/email-change/confirm"): {
        400: {"email_change_invalid"}, 403: {"disabled"}, 404: {"accounts_disabled"},
        410: {"email_change_expired"}, 422: {"unknown_account"},
    },
    ("POST", "/api/auth/email-change/confirm"): {
        400: {"email_change_invalid"}, 403: {"disabled", "invite_required"}, 404: {"accounts_disabled"},
        409: {"email_taken", "email_change_unverified"}, 410: {"email_change_expired"}, 422: {"unknown_account"},
    },
})


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    return {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _route(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, str] | None:
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
            continue
        owner = decorator.func.value
        if not isinstance(owner, ast.Name) or owner.id not in {"app", "router"}:
            continue
        if decorator.func.attr not in {"get", "post", "put", "patch", "delete"}:
            continue
        if not decorator.args or not isinstance(decorator.args[0], ast.Constant):
            continue
        path = decorator.args[0].value
        if not isinstance(path, str) or not path.startswith("/api"):
            continue
        included = next(
            (keyword.value for keyword in decorator.keywords if keyword.arg == "include_in_schema"),
            None,
        )
        if isinstance(included, ast.Constant) and included.value is False:
            return None
        return decorator.func.attr.upper(), path
    return None


def _reachable(
    start: ast.FunctionDef | ast.AsyncFunctionDef,
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
) -> set[str]:
    pending = [start.name]
    reached: set[str] = set()
    while pending:
        name = pending.pop()
        if name in reached:
            continue
        reached.add(name)
        for call in (item for item in ast.walk(functions[name]) if isinstance(item, ast.Call)):
            if isinstance(call.func, ast.Name) and call.func.id in functions:
                pending.append(call.func.id)
            threaded_arg = None
            if isinstance(call.func, ast.Attribute) and call.func.attr == "to_thread" and call.args:
                threaded_arg = call.args[0]
            elif isinstance(call.func, ast.Attribute) \
                    and call.func.attr == "run_in_executor" and len(call.args) >= 2:
                threaded_arg = call.args[1]
            if isinstance(threaded_arg, ast.Name) and threaded_arg.id in functions:
                pending.append(threaded_arg.id)
    return reached


def _assignments(node: ast.AST, name: str) -> list[ast.AST]:
    values = []
    for item in ast.walk(node):
        if isinstance(item, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in item.targets
        ):
            values.append(item.value)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) \
                and item.target.id == name and item.value is not None:
            values.append(item.value)
    return values


def _constants(
    expression: ast.AST,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    kind: type[int] | type[str],
) -> set[int] | set[str]:
    if isinstance(expression, ast.Constant) and type(expression.value) is kind:
        return {expression.value}
    if isinstance(expression, ast.Name):
        found = set()
        for value in _assignments(node, expression.id):
            found.update(_constants(value, node, functions, kind))
        return found
    if isinstance(expression, ast.IfExp):
        return (
            _constants(expression.body, node, functions, kind)
            | _constants(expression.orelse, node, functions, kind)
        )
    if isinstance(expression, ast.Call):
        if isinstance(expression.func, ast.Name) and expression.func.id in functions:
            found = set()
            helper = functions[expression.func.id]
            for returned in (item for item in ast.walk(helper) if isinstance(item, ast.Return)):
                if returned.value is not None:
                    found.update(_constants(returned.value, helper, functions, kind))
            return found
    return set()


def _mapped_status_codes(
    expression: ast.AST,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[int, set[str]] | None:
    """Read a ``{code: status}.get(exc.code, default)`` contract from the AST."""
    if isinstance(expression, ast.Name):
        mappings = [
            found
            for value in _assignments(node, expression.id)
            if (found := _mapped_status_codes(value, node)) is not None
        ]
        if not mappings:
            return None
        merged: dict[int, set[str]] = defaultdict(set)
        for mapping in mappings:
            for status, codes in mapping.items():
                merged[status].update(codes)
        return dict(merged)
    if not (
        isinstance(expression, ast.Call)
        and isinstance(expression.func, ast.Attribute)
        and expression.func.attr == "get"
        and isinstance(expression.func.value, ast.Dict)
        and expression.args
        and isinstance(expression.args[0], ast.Attribute)
        and expression.args[0].attr == "code"
    ):
        return None
    result: dict[int, set[str]] = defaultdict(set)
    mapping = expression.func.value
    for key, value in zip(mapping.keys, mapping.values, strict=True):
        if not (
            isinstance(key, ast.Constant) and isinstance(key.value, str)
            and isinstance(value, ast.Constant) and type(value.value) is int
        ):
            return None
        result[value.value].add(key.value)
    if len(expression.args) >= 2:
        default = expression.args[1]
        if not isinstance(default, ast.Constant) or type(default.value) is not int:
            return None
        raise AssertionError(
            f"Walker needs explicit codes outside the mapping for the default "
            f"status in {node.name}: {default.value}"
        )
    return dict(result)


def _header_codes(
    call: ast.Call,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
) -> set[str]:
    headers = next((keyword.value for keyword in call.keywords if keyword.arg == "headers"), None)
    if headers is None:
        return set()
    if not isinstance(headers, ast.Dict):
        raise AssertionError(
            f"Walker could not resolve HTTPException headers in {node.name}: "
            f"{ast.unparse(headers)}"
        )
    codes = set()
    for key, value in zip(headers.keys, headers.values, strict=True):
        if isinstance(key, ast.Constant) and key.value.lower() == "x-error-code":
            found = _constants(value, node, functions, str)
            if not found:
                raise AssertionError(
                    f"Walker could not resolve X-Error-Code in {node.name}: "
                    f"{ast.unparse(value)}"
                )
            codes.update(found)
    return codes


def _refusals(source: str) -> dict[tuple[str, str], dict[int, set[str]]]:
    tree = ast.parse(source)
    functions = _functions(tree)
    routes: dict[tuple[str, str], dict[int, set[str]]] = {}
    for node in functions.values():
        route = _route(node)
        if route is None:
            continue
        statuses: dict[int, set[str]] = defaultdict(set)
        for status, codes in _ACCOUNT_ROUTE_CODES.get(route, {}).items():
            statuses[status].update(codes)
        for name in _reachable(node, functions):
            if name in {"_account_refusal", "_admin_refusal"}:
                continue
            helper = functions[name]
            for call in (item for item in ast.walk(helper) if isinstance(item, ast.Call)):
                if not isinstance(call.func, ast.Name) or call.func.id != "HTTPException":
                    continue
                status_expression = call.args[0] if call.args else next(
                    (keyword.value for keyword in call.keywords if keyword.arg == "status_code"),
                    None,
                )
                if status_expression is None:
                    raise AssertionError(
                        f"Walker found HTTPException without a status in {helper.name}"
                    )
                mapped = _mapped_status_codes(status_expression, helper)
                if mapped is not None:
                    for status, codes in mapped.items():
                        statuses[status].update(codes)
                    continue
                found_statuses = _constants(status_expression, helper, functions, int)
                if not found_statuses:
                    key = (helper.name, ast.unparse(status_expression))
                    if key in _UNRESOLVED_STATUS_ALLOWLIST:
                        continue
                    raise AssertionError(
                        f"Walker could not resolve HTTPException status in {helper.name}: "
                        f"{ast.unparse(status_expression)}"
                    )
                found_codes = _header_codes(call, helper, functions)
                for status in found_statuses:
                    statuses[status].update(found_codes - _UNREACHABLE_CODES.get(route, set()))
        routes[route] = dict(statuses)
    return routes


def test_walker_follows_only_bare_helpers_and_skips_hidden_routes():
    """Catch drift that follows attribute calls or includes hidden/non-API routes."""
    sample = '''
def leaf():
    raise HTTPException(418, headers={"X-Error-Code": "leaf"})

def thread_leaf():
    raise HTTPException(429, headers={"X-Error-Code": "thread_leaf"})

def executor_leaf():
    raise HTTPException(503, headers={"X-Error-Code": "executor_leaf"})

async def middle():
    leaf()

def ignored():
    raise HTTPException(status_code=500, headers={"X-Error-Code": "attribute_call"})

@app.get("/api/visible")
async def visible():
    middle()
    await asyncio.to_thread(thread_leaf)
    await loop.run_in_executor(None, executor_leaf)
    service.ignored()
    raise HTTPException(status_code=409)

@router.post("/api/hidden", include_in_schema=False)
def hidden():
    raise HTTPException(status_code=500, headers={"X-Error-Code": "hidden"})

@app.get("/not-api")
def not_api():
    raise HTTPException(status_code=500)
'''

    assert _refusals(sample) == {("GET", "/api/visible"): {
        409: set(),
        418: {"leaf"},
        429: {"thread_leaf"},
        503: {"executor_leaf"},
    }}


def test_walker_resolves_local_status_and_code_choices():
    """Catch drift that loses conditional statuses or helper-returned header codes."""
    sample = '''
def code_for(_exc):
    if one:
        return "first"
    return "second"

@app.put("/api/choice")
def choice():
    status: int = 400 if reason else 410
    code = code_for(reason)
    raise HTTPException(status_code=status, headers={"X-Error-Code": code})
'''

    assert _refusals(sample) == {
        ("PUT", "/api/choice"): {
            400: {"first", "second"},
            410: {"first", "second"},
        }
    }


def test_walker_fails_loudly_on_an_unresolved_status_or_header():
    """Catch silent passes when a refusal expression is outside the walker's grammar."""
    unresolved_status = '''
@app.get("/api/status")
def status_route():
    raise HTTPException(status_code=exc.status)
'''
    with pytest.raises(AssertionError, match="could not resolve HTTPException status"):
        _refusals(unresolved_status)

    unresolved_header = '''
@app.get("/api/header")
def header_route():
    raise HTTPException(status_code=409, headers=dynamic_headers)
'''
    with pytest.raises(AssertionError, match="could not resolve HTTPException headers"):
        _refusals(unresolved_header)

    unresolved_default_codes = '''
@app.post("/api/default")
def default_route(exc):
    status = {"known": 400}.get(exc.code, 422)
    raise HTTPException(status_code=status, headers={"X-Error-Code": exc.code})
'''
    with pytest.raises(AssertionError, match="explicit codes outside the mapping"):
        _refusals(unresolved_default_codes)


def test_openapi_lists_every_refusal_and_error_code():
    """Catch a route refusal added without matching OpenAPI status and code metadata."""
    refusals = _refusals(SOURCE.read_text(encoding="utf-8"))
    schema = app.openapi()

    assert len(refusals) >= 45
    assert sum(len(codes) for statuses in refusals.values() for codes in statuses.values()) >= 30
    assert refusals[("POST", "/api/runs")][403] == {"email_unverified"}
    assert "run_delete_failed" in refusals[("DELETE", "/api/runs/{run_id}")][500]
    assert refusals[("POST", "/api/papers")][415] == {"not_a_pdf"}

    missing = []
    for (method, path), statuses in refusals.items():
        documented = schema["paths"][path][method.lower()].get("responses", {})
        for status, codes in statuses.items():
            response = documented.get(str(status))
            if response is None:
                missing.append(f"{method} {path}: status {status}")
                continue
            enum = (
                response.get("headers", {})
                .get("X-Error-Code", {})
                .get("schema", {})
                .get("enum", [])
            )
            for code in sorted(codes - set(enum)):
                missing.append(f"{method} {path}: status {status} code {code}")

    assert not missing, "OpenAPI is missing refusals:\n" + "\n".join(missing)


def _documented_codes(schema: dict, route: tuple[str, str], status: int) -> set[str]:
    method, path = route
    return set(
        schema["paths"][path][method.lower()]["responses"][str(status)]
        .get("headers", {})
        .get("X-Error-Code", {})
        .get("schema", {})
        .get("enum", [])
    )


def test_only_the_routes_an_access_token_may_start_runs_on_name_its_daily_limit():
    """Catch the token's limit missing from a route that counts for it, or named where no token gets in."""
    schema = app.openapi()
    named = {
        (method.upper(), path)
        for path, operations in schema["paths"].items()
        for method, operation in operations.items()
        if "429" in operation.get("responses", {})
        and "token_daily_limit" in _documented_codes(schema, (method.upper(), path), 429)
    }

    assert named == {("POST", "/api/runs"), ("POST", "/api/runs/{run_id}/resume")}
    for method, path in _UNREACHABLE_CODES:
        assert not account_tokens.allows("run", method, path), (method, path)


def test_out_of_route_refusal_sources_are_documented():
    """Catch drift in receipt, upload, and global rate-limit refusal sources."""
    schema = app.openapi()

    for route, statuses in _RECEIPT_ROUTE_CODES.items():
        for status, codes in statuses.items():
            assert codes <= _documented_codes(schema, route, status), (route, status, codes)

    paper_route = ("POST", "/api/papers")
    for status, codes in _UPLOAD_CODES.items():
        assert codes <= _documented_codes(schema, paper_route, status), (status, codes)

    documented_429_routes = {
        (method.upper(), path)
        for path, operations in schema["paths"].items()
        if path.startswith("/api")
        for method, operation in operations.items()
        if isinstance(operation, dict) and "429" in operation.get("responses", {})
    }
    assert len(documented_429_routes) >= 10
    for route in documented_429_routes:
        assert "rate_limited" in _documented_codes(schema, route, 429), route


def test_account_routes_do_not_document_unreachable_codes():
    """Catch account catch-all metadata that advertises another flow's refusal codes."""
    refusals = _refusals(SOURCE.read_text(encoding="utf-8"))
    schema = app.openapi()

    for route in _ACCOUNT_ROUTE_CODES:
        method, path = route
        responses = schema["paths"][path][method.lower()]["responses"]
        for status, response in responses.items():
            documented = set(
                response.get("headers", {}).get("X-Error-Code", {})
                .get("schema", {}).get("enum", [])
            )
            allowed = set(refusals[route].get(int(status), set()))
            if status == "429":
                allowed.add("rate_limited")
            assert documented <= allowed, (route, status, documented - allowed)


def test_account_validation_responses_keep_fastapi_schema():
    """Distinguish validation 422 bodies from the resend account-only refusal."""
    schema = app.openapi()
    validation_routes = {
        ("POST", "/api/auth/register"),
        ("POST", "/api/auth/password/reset"),
        ("POST", "/api/auth/password"),
        ("POST", "/api/admin/accounts/{user_id}/password-reset"),
        ("POST", "/api/papers"),
    }

    for method, path in validation_routes:
        one_of = schema["paths"][path][method.lower()]["responses"]["422"] \
            ["content"]["application/json"]["schema"]["oneOf"]
        assert {"$ref": "#/components/schemas/HTTPValidationError"} in one_of
        assert any(item.get("properties", {}).get("detail") == {"type": "string"}
                   for item in one_of)

    resend = schema["paths"]["/api/auth/verify/resend"]["post"]["responses"]["422"]
    assert "content" not in resend


def test_account_refusal_mapping_codes_are_assigned_to_routes():
    """Catch new account/admin mapping entries missing from route metadata."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    functions = _functions(tree)
    assigned = {
        code
        for statuses in _ACCOUNT_ROUTE_CODES.values()
        for codes in statuses.values()
        for code in codes
    }

    mapped = set()
    for helper_name in ("_account_refusal", "_admin_refusal"):
        helper = functions[helper_name]
        for call in (item for item in ast.walk(helper) if isinstance(item, ast.Call)):
            if not (isinstance(call.func, ast.Attribute) and call.func.attr == "get"
                    and isinstance(call.func.value, ast.Dict)):
                continue
            for key in call.func.value.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    mapped.add(key.value)

    assert mapped
    assert mapped <= assigned, mapped - assigned


def test_merge_refusal_responses_preserves_metadata_and_deduplicates_sentences():
    """Catch response merging that drops metadata or repeats whole descriptions."""
    merged = main._merge_refusal_responses(
        {410: {
            "description": "Expired; request a new link",
            "content": {"application/json": {"schema": {"type": "object"}}},
            "headers": {"Retry-After": {"schema": {"type": "integer"}}},
        }},
        {410: {
            "description": "Observe the old result",
            "headers": {"X-Error-Code": {"schema": {"type": "string", "enum": ["expired"]}}},
        }},
        {410: {"description": "Observe the old result"}},
    )[410]

    assert merged["description"] == "Expired; request a new link. Observe the old result"
    assert "application/json" in merged["content"]
    assert set(merged["headers"]) == {"Retry-After", "X-Error-Code"}
    assert "headers" not in main._merge_refusal_responses({404: {"description": "Missing"}})[404]


def test_run_operations_are_described_including_paid_ones():
    """Catch a schema that does not warn a client before it starts paid work."""
    paths = app.openapi()["paths"]

    for path, operations in paths.items():
        if path == "/api/runs" or path.startswith("/api/runs/"):
            for method, operation in operations.items():
                assert operation.get("description"), f"{method.upper()} {path}"

    for path, cost in (("/api/runs", "spends money"),
                       ("/api/runs/{run_id}/resume", "pays for the rest")):
        description = paths[path]["post"]["description"]
        for phrase in (cost, "runs for the day", "Idempotency-Key"):
            assert phrase in description, f"{path}: {phrase}"
