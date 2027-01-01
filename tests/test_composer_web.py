"""Request-level regressions for the paid composer, with no network or keys."""

from pathlib import Path
import re
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("outcome", ["accepted", "unknown", "mismatch", "late_identity"])
def test_durable_receipt_lookup_never_reposts_or_crosses_identity(outcome):
    node = shutil.which("node")
    assert node, "Node is required for the paid receipt delivery seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "durable_receipt_lookup", outcome], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS durable_receipt_lookup" in result.stdout


@pytest.mark.parametrize("mode", ["ordered", "code", "byok", "gate"])
def test_history_responses_belong_to_latest_view_and_identity(mode):
    """Old success responses previously re-exposed A's capabilities after B login."""
    node = shutil.which("node")
    assert node, "Node is required for the history delivery seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "sidebar_generation", mode], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS sidebar_generation" in result.stdout


@pytest.mark.parametrize("scenario", [
    "composer_drag_highlight", "composer_text_drag", "window_file_drag", "attach_paper_reopen",
    "pending_submit", "rejected_submit", "existing_topic_pdf", "empty_topic_pdf", "paper_privacy",
    "topic_enter_shortcut", "plan_topic_enter_shortcut", "missing_suggestion_pdf", "serialized_pdf", "stale_pdf_response", "failed_pdf",
    "replacement_pdf_too_large", "upload_stopped_before_send", "paper_reading", "paper_pages", "paper_corrections", "paper_correction_limits",
    "upload_during_submit", "classified_errors", "run_option_validation",
    "accepted_history_failure", "resume_rerender", "lost_acknowledgement", "malformed_history",
    "gate_pending", "gate_finished", "cross_tab_exit", "receipt_handoff", "receipt_storage_failure",
    "receipt_navigation_failure", "session_ended_on_start", "ended_session_mutations", "session_ended_on_plan_preview",
    "session_ended_then_signed_in_before_the_body", "coded_401_not_session_ended",
    "verified_in_another_tab", "verified_before_a_start", "verified_answer_too_late",
    "email_correction_late_replies", "email_correction_reconciles_unknown_reply",
    "email_change_late_replies", "email_change_unknown_reply",
    "topic_field_limit", "decision_context_field_limit", "topic_too_short",
    "composer_draft_persistence", "form_link", "paper_replacement_usage", "paper_summary_limits",
])
def test_composer_delivers_one_intended_operation(scenario):
    """Input events and delayed extraction cannot duplicate or change paid intent."""
    node = shutil.which("node")
    assert node is not None, "Node is required for the shipped client contract."
    script = Path(__file__).with_name("js") / "composer_contract.mjs"
    result = subprocess.run(
        [node, str(script), scenario], capture_output=True, text=True,
        encoding="utf-8", timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout


@pytest.mark.parametrize("identity", ["same", "other", "code", "byok"])
def test_ended_session_keeps_paper_corrections_only_for_the_same_account(identity):
    """A paid reading must survive #842 reauthentication without crossing identities."""
    node = shutil.which("node")
    assert node, "Node is required for the reauthentication boundary"
    script = Path(__file__).with_name("js") / "composer_contract.mjs"
    result = subprocess.run([node, str(script), "paper_session_relogin", identity],
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS paper_session_relogin" in result.stdout


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
@pytest.mark.parametrize("form", ["change", "correct", "signup"])
def test_a_taken_email_says_that_the_address_was_not_changed(form, language):
    """A signed-in person told to "sign in instead" for an address another account has (#1449).

    Changing and correcting the address say that the address stays as it was; creating an
    account keeps its own sentence. The typed address stays in the field.
    """
    node = shutil.which("node")
    assert node, "Node is required for the email seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "email_taken_message", form, language], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS email_taken_message" in result.stdout


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
@pytest.mark.parametrize("kind", ["same_address", "wait", "wait_unknown", "other_refusals"])
def test_a_refused_email_correction_says_what_to_do_next(kind, language):
    """The form named a button it had hidden, or a wait without saying that nothing was changed (#1385).

    `same_address`: "Send again" is there and its press takes the message away. `wait`: the
    seconds come from Retry-After. `wait_unknown`: without a usable number it is a minute.
    `other_refusals` keep their words and no button, also those that send a Retry-After.
    """
    node = shutil.which("node")
    assert node, "Node is required for the email-correction seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "email_correction_next_step", kind, language], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS email_correction_next_step" in result.stdout


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
@pytest.mark.parametrize("kind", ["many", "one", "none", "unread", "uncapped", "account_own_keys", "visitor_own_keys"])
def test_the_run_a_paper_uses_is_said_before_one_is_chosen(kind, language):
    """Only the start said it uses a run; the paper's own showed as a lower count afterwards (#1284).

    `many`: 9 left, then a paper read, attached and removed. `one`: the last run, which a paper
    would take from the assessment. `none`: nothing left to use. `unread`: the count could not
    be read, and a paper still uses a run. `account_own_keys` counts; `uncapped` and
    `visitor_own_keys` have no allowance.
    """
    node = shutil.which("node")
    assert node, "Node is required for the paper-run seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "paper_run_note", kind, language], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS paper_run_note" in result.stdout


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
@pytest.mark.parametrize("code", ["pdf_no_text", "pdf_encrypted"])
def test_an_unreadable_pdf_explains_the_free_refusal_and_how_to_act(code, language):
    node = shutil.which("node")
    assert node, "Node is required for the paper refusal seam"
    script = Path(__file__).with_name("js") / "composer_contract.mjs"
    result = subprocess.run([node, str(script), "unreadable_pdf", code, language],
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS unreadable_pdf" in result.stdout


def test_the_attached_papers_title_shares_its_line_with_the_remove_button_only():
    """The usage line shared it, and left the title 37 px of a phone's 390 (#1274)."""
    css = (Path(__file__).parents[1] / "web/static/css/workbench.css").read_text(encoding="utf-8")
    row = re.search(r"^\.composer__attachment \{([^}]*)\}", css, re.M)[1]
    assert "flex-wrap: wrap;" in row
    fold = re.search(r"^\.attachment__fold \{([^}]*)\}", css, re.M)[1]
    assert "flex: 0 0 100%;" in fold and "overflow-wrap: anywhere;" in fold
    # A long file name keeps to its line beside the dot while the PDF is read.
    reading = re.search(r'^\.composer__attachment\[data-loading="true"\] \{([^}]*)\}', css, re.M)[1]
    assert "flex-wrap: nowrap;" in reading


def test_the_page_has_a_status_line_for_a_topic_too_short_to_start():
    """"电池" left the start button grey with nothing on the page saying why (#1220)."""
    index = (Path(__file__).parents[1] / "web/index.html").read_text(encoding="utf-8")
    assert re.search(r'<p class="[^"]+" id="topic-short" role="status" hidden></p>', index)


def test_capacity_poll_asks_again_after_a_read_runs_out():
    """A held /health read used to leave the composer with its old capacity and no next poll."""
    node = shutil.which("node")
    assert node, "Node is required for the shipped capacity seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
                             "capacity_read_timeout"], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS capacity_read_timeout" in result.stdout


@pytest.mark.parametrize("operation", ["run", "pdf", "resume"])
def test_identity_switch_waits_for_paid_ack_and_clears_attachment(operation):
    """The previous A PDF reply attached to B's next paid request after logout."""
    node = shutil.which("node")
    assert node, "Node is required for the identity seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "pending_exit", operation], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS pending_exit" in result.stdout


@pytest.mark.parametrize("operation", ["run", "pdf", "resume"])
@pytest.mark.parametrize("outcome", ["refresh", "transport", "malformed", "handoff", "408", "500", "401", "422", "429"])
def test_refresh_preserves_unconfirmed_paid_intent(operation, outcome):
    """A fresh document previously sent another POST after losing the first reply."""
    node = shutil.which("node")
    assert node, "Node is required for the reload seam"
    scenario = "receipt_refresh" if outcome == "refresh" else "receipt_outcome"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        scenario, operation, outcome], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout


@pytest.mark.parametrize("operation", ["run", "pdf", "resume"])
def test_offline_a_paid_request_is_not_called_unconfirmed(operation):
    """With no network nothing was sent, but the page said it may have started, and locked."""
    node = shutil.which("node")
    assert node, "Node is required for the offline seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "offline_start", operation], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS offline_start" in result.stdout


@pytest.mark.parametrize("outcome", ["accepted", "rejected", "model", "unreachable", "unverified", "left", "off"])
def test_an_account_saving_keys_is_told_what_the_providers_said(outcome):
    """A wrong key was only discovered when the run it started failed."""
    node = shutil.which("node")
    assert node, "Node is required for the key-check seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "account_keys", outcome], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS account_keys" in result.stdout


@pytest.mark.parametrize("kind", ["saved", "checked", "signed_in", "tab_only", "declined_here", "listed", "removed",
                                  "replaced_untick", "save_failed", "refused_later", "visitor", "leftover", "sign_out",
                                  "sign_out_unanswered",
                                  "check_ok", "check_rejected", "check_model", "check_unverified", "check_off",
                                  "check_failed", "check_limited", "check_unreachable", "check_gone",
                                  "tab_listed", "needed", "needed_gate", "dismiss",
                                  "model_ok", "model_enter", "model_checked", "model_invalid", "model_empty", "model_failed",
                                  "model_unreachable", "model_gone", "model_conflict", "folded"])
def test_an_accounts_keys_are_saved_with_the_account(kind):
    """An account's keys lived in the browser, so the key form came up again
    in another browser, after signing out, and whenever the browser had
    cleared its data. They are saved with the account now: sent once, then
    used by the server, with nothing kept in the browser; an account that
    unticks the box keeps them in the tab as before.
    """
    node = shutil.which("node")
    assert node, "Node is required for the saved-keys seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "saved_keys", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS saved_keys" in result.stdout


@pytest.mark.parametrize("kind", ["account", "silent", "code", "off", "signin", "admin", "trial", "trial_silent"])
def test_an_account_previews_the_search_on_its_own_key(kind):
    """An account had to pay for a whole run to learn how its topic was read.

    `admin`, `trial` and `trial_silent` are an account with no keys whose
    preview the deployment pays for; the panel must not tell it the check
    was made on its model key, or to go and check a key it does not have.
    """
    node = shutil.which("node")
    assert node, "Node is required for the account-preview seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "account_preview", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS account_preview" in result.stdout


@pytest.mark.parametrize("kind", ["changed", "refused", "unavailable"])
def test_the_waiting_preview_does_not_outlive_its_question(kind):
    """The panel says the topic is being read; it must not stay saying so.

    A topic changed meanwhile and a refused request both end with no panel;
    a planner that could not be reached ends with its reason and a way on.
    """
    node = shutil.which("node")
    assert node, "Node is required for the preview-waiting seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_waiting", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_waiting" in result.stdout


@pytest.mark.parametrize("kind", ["network", "rate_limit", "disabled", "server_error", "html_502"])
def test_preview_failure_reason_uses_interface_language_and_punctuation(kind):
    """Client fallbacks are localized, server reasons stay intact, and the sentence owns the final stop."""
    node = shutil.which("node")
    assert node, "Node is required for the preview-error seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_error_reason", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_error_reason" in result.stdout


@pytest.mark.parametrize("kind", ["cancel", "answer", "unavailable", "limit"])
def test_the_preview_wait_is_counted_and_can_be_cancelled_past_its_usual_range(kind):
    """2026-11-27: the preview took 55-60 s and said only "Reading the topic…" all along.

    The waiting line counts the seconds against the usual range, each second;
    past that range it says the topic is still being read and offers Cancel,
    which aborts the request and leaves a start without the preview. A reply
    that comes after all, or a failure, stops the count; a failure says what
    it said before.
    """
    node = shutil.which("node")
    assert node, "Node is required for the preview-wait seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_wait_clock", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_wait_clock" in result.stdout


@pytest.mark.parametrize("kind", ["many", "one", "none", "unread", "own", "uncapped",
                                  "widened", "near", "high_only", "no_estimate", "old", "failed", "late_quota"])
def test_the_start_button_says_how_long_a_run_takes_and_what_it_uses(kind):
    """Beside the button that starts the run: the run-time range api/eta.py gives a run
    before its first stage, widened and said so when few runs are behind it, with the
    limit warning; and one of today's runs, with the server's own count of what is left.

    `many`/`one`/`none`/`unread` are the day's allowance with 9, 1 and 0 left and an
    unreadable count; `own` an account on its own keys, which counts too; `uncapped`
    a deployment with no daily allowance. `old` is a reply without the estimate
    and `failed` a refused preview: no time is said, the allowance still is.
    `late_quota`: the count comes after the reading, and the note is said again.
    """
    node = shutil.which("node")
    assert node, "Node is required for the start-note seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_start_note", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_start_note" in result.stdout


@pytest.mark.parametrize("kind", ["german", "chinese", "traditional", "chosen", "chosen_traditional", "old", "failed",
                                  "unresolved", "unnamed"])
def test_the_preview_names_the_report_language_before_the_start(kind):
    """`german`: left on Auto a topic in Latin letters gives an English report, said
    before the start, and one change sends German with no second preview. `chinese`: a
    Chinese topic is named Chinese, and `traditional` by its own name (#1315). `chosen`: a
    language already chosen is the one named, `chosen_traditional` too.
    No line without the server's answer (`old`, `failed`), with nothing to start
    (`unresolved`) or for a language the page has no name for (`unnamed`).
    """
    node = shutil.which("node")
    assert node, "Node is required for the report-language seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_report_language", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_report_language" in result.stdout


@pytest.mark.parametrize("kind", ["empty", "spaces", "other_only", "filled", "emptied", "unresolved"])
def test_the_preview_says_whether_the_report_can_give_a_go_no_go(kind):
    """`empty`, `other_only`: a decision context missing its four starred fields (the
    other fields do not count) gives the orientation-brief line and a button that opens
    the fold and focuses the first empty starred field. `spaces`: a field of spaces is
    empty, as in `gateLine`. `filled`: all four give the GO / NO-GO line and no button.
    `emptied`: emptying one while the preview is open, and a change of interface
    language, repaint the line. `unresolved`: no line when no topic was found (#1781).
    """
    node = shutil.which("node")
    assert node, "Node is required for the decision-line seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_decision_line", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_decision_line" in result.stdout


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
@pytest.mark.parametrize("kind", ["read", "call_failed", "paper_not_found", "paper_lookup_failed"])
def test_a_preview_of_an_identifier_names_the_paper_and_starts_on_its_title(kind, language):
    node = shutil.which("node")
    assert node, "Node is required for the identified-paper seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_identified_paper", kind, language], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_identified_paper" in result.stdout


@pytest.mark.parametrize("interface", ["English", "Simplified Chinese"])
@pytest.mark.parametrize("kind", ["offered", "simplified", "chosen", "other_answer"])
def test_the_preview_offers_traditional_chinese_for_a_topic_typed_in_it(kind, interface):
    """`offered`: 電動機車換電站 on Auto gave a Simplified report unannounced (#1782); the
    line now names the script, and one press sends Traditional Chinese with the start.
    No such button for a Simplified topic (`simplified`), for 太陽能 with Chinese chosen
    in the menu (`chosen`), or where the server names another language (`other_answer`).
    """
    node = shutil.which("node")
    assert node, "Node is required for the report-language seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_offers_traditional", kind, interface], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_offers_traditional" in result.stdout


def test_every_language_of_the_menu_has_a_name_in_both_interface_languages():
    root = Path(__file__).resolve().parents[1] / "web"
    index = (root / "index.html").read_text(encoding="utf-8")
    strings = (root / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    menu = index[index.index('id="language"'):]
    offered = re.findall(r'<option value="([^"]+)">', menu[:menu.index("</select>")])
    assert {"German", "Traditional Chinese"} <= set(offered)
    for value in offered:
        assert len(re.findall(rf"^    (\"?)report_language_{value}\1: ", strings, re.M)) == 2, value


@pytest.mark.parametrize("kind", ["different", "same", "run_again"])
def test_a_programmatic_topic_choice_keeps_only_its_own_preview(kind):
    """Starters and Run again used to leave another topic's Start visible."""
    node = shutil.which("node")
    assert node, "Node is required for the preview-ownership seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "preview_topic_choice", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS preview_topic_choice" in result.stdout


@pytest.mark.parametrize("kind", ["chinese", "mixed", "short", "english"])
def test_a_search_phrase_the_run_would_not_search_starts_nothing(kind):
    """A search phrase edited into Chinese used up a daily run that searched nothing.

    The worker stops before any search on a phrase in another script
    (topic_not_translated) and the stop still counts as the day's run, so
    the preview refuses it, as it refuses one too short, before a request.
    """
    node = shutil.which("node")
    assert node, "Node is required for the plan-phrase seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "plan_phrase", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS plan_phrase" in result.stdout


@pytest.mark.parametrize("kind", ["two", "three"])
def test_the_plan_shows_the_parts_start_will_search_separately(kind):
    """With one of two parts removed, the preview still listed the other as searched separately
    while Start sent no parts; with three, the two left must be the two sent."""
    node = shutil.which("node")
    assert node, "Node is required for the plan-components seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "plan_components", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS plan_components" in result.stdout


@pytest.mark.parametrize("kind", ["parts_two", "parts_three", "alias", "remove"])
def test_the_plan_lists_follow_the_phrase_as_it_is_edited(kind):
    """The lists were redrawn only when a chip was removed, so a phrase edited to equal an
    alias or a part left it listed (and "searched separately") while Start dropped it.
    The field must stay the same node: a redraw would take the caret and an input method's
    composition with it."""
    node = shutil.which("node")
    assert node, "Node is required for the plan-phrase-edit seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "plan_topic_edit", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS plan_topic_edit" in result.stdout


@pytest.mark.parametrize("kind", ["pending", "done", "failed", "unavailable", "moved", "left"])
def test_a_pressed_cancel_stays_pressed_until_the_run_stops(kind):
    """Each poll repainted Cancel as if it had never been pressed."""
    node = shutil.which("node")
    assert node, "Node is required for the cancel-feedback seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "cancel_feedback", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS cancel_feedback" in result.stdout


@pytest.mark.parametrize("scenario,language", [
    ("mutation_refusals", "English"), ("mutation_refusals", "Simplified Chinese"),
    ("terminal_toasts", "English"),
])
def test_run_mutations_report_refusals_and_cancellations_in_the_interface(scenario, language):
    """Cancel/Delete refusals leaked English IDs; cancelled runs toasted an error."""
    node = shutil.which("node")
    assert node, "Node is required for the run mutation feedback seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
                             scenario, language], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout


@pytest.mark.parametrize("scenario", ["asks_now", "not_twice_at_once", "not_after_stop"])
def test_the_run_follower_can_be_asked_to_poll_now(scenario):
    """After a cancel the header waited up to four seconds for the next poll."""
    node = shutil.which("node")
    assert node, "Node is required for the run-follower seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "run_follow_contract.mjs"),
        scenario], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout


def test_a_funded_preview_says_who_paid_in_both_languages():
    """The third sentence of the three: a code, the account's key, the site."""
    strings = (Path(__file__).parents[1] / "web" / "static" / "js" / "run.js").read_text(encoding="utf-8")
    assert strings.count("lede_funded:") == 2
    assert "This check was paid for by this site, not with a key of yours, and does not use a daily run." in strings
    assert "这一步的费用由本站承担，没有使用你的 API Key，也不占用每日运行次数。" in strings


def test_cancelling_is_said_in_both_languages():
    strings = (Path(__file__).parents[1] / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    assert 'cancelling: "Cancelling…"' in strings
    assert 'cancelling: "正在取消…"' in strings


@pytest.mark.parametrize("contact", ["address", "sentence", "none"])
def test_the_sign_up_form_says_who_gives_out_invite_codes(contact):
    """The invite code field was a dead end for anyone who arrived by a link."""
    node = shutil.which("node")
    assert node, "Node is required for the invite-hint seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "invite_hint", contact], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS invite_hint" in result.stdout


def test_compare_asks_which_run_and_only_navigates():
    """The second run is chosen from the rail's own list; the choice sends nothing."""
    node = shutil.which("node")
    assert node, "Node is required for the compare-picker seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "compare_pick"], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS compare_pick" in result.stdout


def test_swapping_twice_keeps_only_the_newest_comparison():
    """Swap twice returns to the same A/B; the first load's late failed read
    used to replace the newest scores and delta with dashes."""
    node = shutil.which("node")
    assert node, "Node is required for the compare seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "compare_swap_twice"], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS compare_swap_twice" in result.stdout


def test_byok_compare_offers_finished_runs_from_this_tab():
    """No-account BYOK read /api/runs, so two open finished tab runs looked absent."""
    node = shutil.which("node")
    assert node, "Node is required for the compare-picker seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "compare_pick_byok"], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS compare_pick_byok" in result.stdout


def test_compare_can_read_older_history_pages():
    """The first 200 rows may contain no other completed run while an older page does."""
    node = shutil.which("node")
    assert node, "Node is required for the compare-picker seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "compare_pick_older"], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS compare_pick_older" in result.stdout


def test_reopened_compare_ignores_the_previous_opening():
    """An old history reply previously populated or closed the reopened picker."""
    node = shutil.which("node")
    assert node, "Node is required for the compare-picker seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "compare_pick_reopened"], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS compare_pick_reopened" in result.stdout


@pytest.mark.parametrize("kind", ["full", "partial", "empty", "unavailable"])
def test_failed_run_keeps_its_decision_context_in_the_next_submission(kind):
    """Editing only a failed run's topic used to silently change its assessment mode."""
    node = shutil.which("node")
    assert node, "Node is required for the composer contract"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "failed_run_context", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("state", ["completed", "failed", "cancelled", "timeout"])
def test_an_ended_run_fills_the_form_with_its_saved_request(state):
    """Run again on a finished assessment kept its topic alone and said nothing of the rest."""
    node = shutil.which("node")
    assert node, "Node is required for the composer contract"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "rerun_restores_request", state], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS rerun_restores_request" in result.stdout


@pytest.mark.parametrize("kind", ["finished", "blocked", "running", "fallback", "refused", "throws"])
def test_a_run_offers_its_topic_again_and_its_link(kind):
    """An earlier topic had to be retyped, and a run's address copied by hand.

    `fallback`, `refused`, and `throws` are a browser that will not let the
    page write to the clipboard itself: the one inside a chat app, where a
    link to a run is most often opened. The older way of copying is tried,
    focus returns where it was, and the reader is told what the browser said.
    """
    node = shutil.which("node")
    assert node, "Node is required for the run-reuse seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
        "run_reuse", kind], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS run_reuse" in result.stdout


def test_the_paper_buttons_description_is_the_privacy_notice_and_the_paragraph_starts_hidden():
    """The notice was a paragraph under every visitor's composer. The Paper
    button now carries it as its description (read before a file is chosen,
    since choosing one starts the extraction), and the paragraph starts
    hidden; composer_contract.mjs paper_privacy holds when it shows."""
    index = (Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")
    button = re.search(r'<button[^>]*id="attach-btn"[^>]*>', index)[0]
    # The run the paper uses is read out with it (#1284).
    assert 'aria-describedby="paper-privacy-hint paper-run-note"' in button
    assert re.search(r'<p class="composer__privacy" id="paper-run-note" hidden></p>', index)
    assert re.search(r'<span id="paper-privacy-hint" class="visually-hidden" data-i18n="paper_privacy">', index)
    assert re.search(r'<p class="composer__privacy" id="paper-privacy" data-i18n="paper_privacy" hidden>', index)


def test_the_run_heading_takes_its_direction_from_its_topic():
    """A right-to-left topic inherited the page's left-to-right direction and
    put trailing punctuation such as '(2030)' at the right edge instead of the
    logical end."""
    index = (Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")
    heading = re.search(r'<h1[^>]*id="run-title"[^>]*>', index)[0]
    assert 'dir="auto"' in heading


def test_the_composer_says_six_agents_assess_the_sources():
    """#1282: a run shows source collection followed by four agent steps (six agents
    in all), so calling what follows retrieval 'a six-stage workflow' miscounted."""
    root = Path(__file__).resolve().parents[1]
    index = (root / "web" / "index.html").read_text(encoding="utf-8")
    i18n = (root / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    english = (
        "Sources are retrieved and validated before six AI agents assess "
        "commercialization potential. Reports show references, evidence gaps, "
        "and applicability limits."
    )
    chinese = "系统先检索并校验来源，再由六个 AI 智能体评估商业化潜力。报告展示引用、证据缺口与适用范围。"
    for forbidden in ("six-stage", "六阶段"):
        assert forbidden not in index
        assert forbidden not in i18n
    sub = re.search(r'<p class="compose__sub" data-i18n="compose_sub">(.*?)</p>', index, re.S)
    assert sub is not None
    assert " ".join(sub.group(1).split()) == english
    assert f'compose_sub: "{english}"' in i18n
    assert f'compose_sub: "{chinese}"' in i18n


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
@pytest.mark.parametrize("kind", ["cancel", "cancel_left", "cancel_moved", "cancel_terminal",
                                 "delete", "delete_list", "delete_other", "delete_left", "delete_done", "delete_refused"])
def test_unanswered_run_mutations_release_controls_and_reconcile(language, kind):
    """A held DELETE locked Cancel forever and let Delete send duplicates silently."""
    node = shutil.which("node")
    assert node, "Node is required for the run mutation deadline seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
                             "mutation_timeout", language, kind], capture_output=True, text=True,
                            encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS mutation_timeout" in result.stdout


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
def test_keyboard_focus_is_kept_across_attach_remove_and_refused_resume(language):
    """Issue #791: Attach stays focusable via aria-disabled while reading,
    removing a paper moves focus back to Attach, and a refused Resume returns
    focus to the current Resume button unless the reader moved focus away."""
    node = shutil.which("node")
    assert node, "Node is required for the focus preservation seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
                             "focus_preservation", language], capture_output=True, text=True,
                            encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS focus_preservation" in result.stdout


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
def test_verify_notice_moves_to_start_page_when_sidebar_is_off_screen(language):
    """Issue #1384: On a phone or a collapsed desktop sidebar, the verify-email
    notice appears on the start page with Send again and Wrong address? Change it,
    keeping only one notice unhidden and updating the refusal copy."""
    node = shutil.which("node")
    assert node, "Node is required for the verify-notice seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
                             "verify_notice_placement", language], capture_output=True, text=True,
                            encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS verify_notice_placement" in result.stdout


def test_start_page_verify_notice_markup_styles_and_refusal_wording():
    """Issue #1384: index.html carries the start-page notice, collapsed-sidebar CSS
    targets only the sidebar's notice, and refusal text names Send again, not sidebar."""
    root = Path(__file__).resolve().parents[1]
    index = (root / "web" / "index.html").read_text(encoding="utf-8")
    css = (root / "web" / "static" / "css" / "workbench.css").read_text(encoding="utf-8")
    i18n = (root / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")

    assert 'id="compose-verify-notice" role="status" hidden' in index
    assert 'id="compose-verify-text"' in index
    assert 'id="compose-verify-resend" data-i18n="verify_resend"' in index
    assert 'id="compose-verify-correct" data-i18n="email_correct_link" hidden' in index
    assert '.workbench[data-collapsed="true"] .sidebar .verify-notice { display: none; }' in css
    assert '.workbench[data-collapsed="true"] .verify-notice { display: none; }' not in css
    assert 'msg_email_unverified: "Verify your email address first: open the link we sent, or press Send again."' in i18n
    assert 'msg_email_unverified: "请先验证邮箱：打开我们发给你的链接，或点“重新发送”。"' in i18n


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
def test_unresolved_url_topic_says_page_is_not_opened(language):
    """Issue #1715: An unresolved preview for a bare http(s) URL explains that
    the page is not opened, hides Start, and leaves mixed or non-URL topics unchanged."""
    node = shutil.which("node")
    assert node, "Node is required for the unresolved-url seam"
    result = subprocess.run([node, str(Path(__file__).with_name("js") / "composer_contract.mjs"),
                             "unresolved_url_preview", language], capture_output=True, text=True,
                            encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS unresolved_url_preview" in result.stdout
