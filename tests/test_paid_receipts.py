"""Browser-session settlement, delayed in-flight note, and receipt wording."""
import json
from pathlib import Path
import shutil
import subprocess

_ROOT = Path(__file__).resolve().parents[1]


def test_receipt_settlement_and_storage_boundaries():
    """One successful peer previously had no durable way to retain lost intent."""
    node = shutil.which("node")
    assert node, "Node is required for the receipt contract"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "paid_receipts_contract.mjs")],
        capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS paid receipt" in result.stdout


def test_inflight_note_waits_for_delay_and_shows_after():
    """A Start answered within ~3s shows no note; one answered later shows the reworded note."""
    node = shutil.which("node")
    assert node, "Node is required for the composer receipt contract"
    result = subprocess.run(
        [node, str(_ROOT / "tests/js/composer_contract.mjs"), "inflight_note_delay"],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS inflight_note_delay" in result.stdout


def test_receipt_strings_omit_paid_and_receipt_key_in_both_languages():
    """No user-facing receipt string says 'paid' or 'receipt key' in either language."""
    node = shutil.which("node")
    assert node, "Node is required for the i18n receipt contract"
    keys = [
        "msg_paid_ack_unknown",
        "paid_receipt_unknown",
        "receipt_lookup",
        "receipt_lookup_hint",
        "receipt_history_unreadable",
        "receipt_failed",
        "receipt_unresolved",
        "receipt_paper_found",
        "receipt_run_found",
        "receipt_open",
        "receipt_lookup_unavailable",
        "paid_receipt_inflight",
        "paid_receipt_unavailable",
        "paid_receipt_ack",
        "paid_receipt_confirm",
    ]
    script = f"""
import * as i18n from "./web/static/js/i18n.js";
globalThis.document = {{ querySelectorAll: () => [], documentElement: {{}} }};
const out = {{}};
for (const lang of ["English", "Simplified Chinese"]) {{
  i18n.setLanguage(lang);
  out[lang] = Object.fromEntries({json.dumps(keys)}.map((k) => [k, i18n.t(k)]));
}}
console.log(JSON.stringify(out));
"""
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=_ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    translated = json.loads(result.stdout)
    forbidden = ("paid", "receipt key", "\u4ed8\u8d39", "\u56de\u6267\u6807\u8bc6")
    for lang, strings in translated.items():
        for key, value in strings.items():
            lowered = value.lower()
            for term in forbidden:
                assert term not in lowered, f"{lang}.{key} contains forbidden term {term!r}: {value!r}"
        for key in ("paid_receipt_inflight", "receipt_lookup", "receipt_lookup_hint"):
            assert "acknowledgement" not in strings[key].lower(), f"{lang}.{key} mentions acknowledgement"
