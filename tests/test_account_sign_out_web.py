"""Explicit account sign-out crosses tabs without changing the selected payer."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("case", [
    "same_session", "other_session", "server_ended", "replacement", "new_selection",
    "read_denied", "write_denied", "remove_denied", "late_pulse", "clear_storage",
])
def test_account_sign_out_storage_boundary(case):
    """A removal alone must not discard a draft; an explicit peer exit must."""
    _contract("account_sign_out_contract.mjs", case)


@pytest.mark.parametrize("case", [
    "form", "upload", "start", "resume", "server_ended", "verified_missing",
    "verified_replaced", "new_selection", "code", "late_401", "form_unknown", "upload_unanswered", "verified_link",
])
def test_account_sign_out_at_the_app_boundary(case):
    """A queued exit must drain before follow-up reads can open the expiry card."""
    _contract("composer_contract.mjs", "cross_tab_sign_out", case)


def _contract(script, *args):
    node = shutil.which("node")
    assert node, "Node is required for account sign-out contracts"
    result = subprocess.run(
        [node, str(Path(__file__).with_name("js") / script), *args],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout
