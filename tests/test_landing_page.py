"""An anonymous visit to "/" lands on a home page, not on an empty workbench.

Production has been accounts-only with open sign-up since 2026-11-07, which
makes "/" the address a stranger arrives at from a link or a search result.
It used to render the workbench with the sign-in card over it: a blurred
tool with nothing in it, and no word on what the tool is for or who pays.
The landing says that first; the card opens from its buttons; the workbench
appears once someone is signed in. A stored session skips the landing, a
deep link still meets the card directly, and a deployment without accounts
(invite-only, by access code) keeps the card it always had.

The behaviour is exercised in tests/js/landing_contract.mjs with the shipped
app.js and api.js; the checks here keep the markup, strings and wiring that
harness relies on in place.
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from academic_agent.language import LANGUAGE_REGISTRY, detect_language

_ROOT = Path(__file__).resolve().parents[1]
_WEB = _ROOT / "web"
_INDEX = (_WEB / "index.html").read_text(encoding="utf-8")
_APP = (_WEB / "static/js/app.js").read_text(encoding="utf-8")
_STRINGS = (_WEB / "static/js/i18n.js").read_text(encoding="utf-8")
_SCRIPT = Path(__file__).with_name("js") / "landing_contract.mjs"

SCENARIOS = (
    "anonymous_root", "anonymous_root_signup_closed", "anonymous_deep_link", "anonymous_codes_only",
    "signed_in", "ungated", "logout_goes_home", "logout_without_accounts_reloads",
    # Password reset by email (tests/test_password_reset.py): the page a link
    # opens, a refused link, the forgot form, and its absence without mail.
    "reset_link", "reset_link_refused", "email_link_missing", "reset_link_without_accounts",
    "forgot_from_sign_in", "forgot_absent_without_mail",
    # The Account panel's run-finished notice switch (tests/test_run_notices.py).
    "the_account_menu_names_the_account_and_opens_on_request",
    "the_slots_are_an_administrators_and_everyone_else_is_told_only_when_full",
    "opening_the_account_panel_does_not_put_the_cursor_in_a_password_field",
    "notice_switch", "notice_switch_refused", "notice_switch_absent_without_mail",
    # "Download all my assessments" (tests/test_account_export.py has the route).
    "account_export", "account_export_fails", "account_export_and_sign_out",
    # Nor is an account without keys asked over a report it came to read.
    "a_signed_in_account_without_keys_reads_a_report_without_the_key_form",
    # An administrator the deployment funds is not asked for keys (tests/test_admin_funded.py).
    "signed_in_admin_funded",
    # A shared run or comparison is read by whoever holds its link, with a bar
    # that offers the way in; and what the way in says when a first
    # assessment is free.
    "anonymous_deep_link_signup_closed", "anonymous_compare_link", "anonymous_other_path_still_meets_the_card",
    # Someone whose own session ended is told that, on the page they opened.
    "a_session_that_ended_is_said_once_on_the_page_it_was_opened_for",
    "a_session_that_ended_is_said_before_the_refusal_has_been_read",
    "a_session_that_ended_is_not_said_after_another_answer",
    "viewer_signs_in", "a_shared_report_ends_with_a_way_to_ones_own", "trial_said_on_the_way_in", "the_link_under_the_buttons_opens_the_key_guide",
    # The sample reader's "Create account" and "Sign in" are links to / that
    # name the form; and what the landing's own sample list says of each.
    "create_account_link", "sign_in_link", "create_account_link_when_sign_up_is_closed",
    "another_fragment_opens_nothing",
    # The landing is shown before the access check answers, and corrected by it.
    "landing_before_the_check_answers", "a_button_pressed_before_the_answer_opens_its_form_after_it",
    "the_last_press_before_the_answer_is_the_one_kept", "a_press_before_the_answer_where_sign_up_is_closed",
    "the_link_from_a_sample_waits_for_the_answer_too", "early_landing_gives_way_to_an_open_deployment",
    "early_landing_gives_way_to_the_code_card",
    "keys_in_this_tab_never_see_the_landing", "unreadable_keys_never_see_the_landing",
    # A boot whose access check got no answer about the visitor says so
    # (tests/test_boot_failure_notice.py).
    "a_boot_told_to_wait_says_so_and_can_be_tried_again", "a_boot_that_cannot_reach_the_server_says_so",
    "a_boot_the_server_could_not_answer_says_so", "a_signed_in_boot_told_to_wait_keeps_the_session",
    "a_shared_link_whose_boot_was_told_to_wait_says_so",
    "a_boot_that_broke_in_the_page_is_not_blamed_on_the_server",
    # A sample's scorecard, drawn by the page, where a picture of one used to be.
    "preview_that_cannot_be_read_is_a_quiet_line", "a_scorecard_that_arrives_after_the_landing_left_is_not_drawn",
    # The card's sign-in mode, without what only creating an account needs.
    "the_card_in_sign_in_mode_says_only_what_signing_in_needs",
    # The run header's fold for the model, the revision and a plain completion.
    "a_change_of_language_renames_the_tab_and_redraws_the_landing_samples",
    "a_run_topic_names_the_tab_in_each_language_and_other_panes_reset_it",
    # The Chinese landing lists the sample written in Chinese second (#1215).
    "the_chinese_sample_is_second_on_the_chinese_landing",
    # The two parts of the landing the page draws itself follow a change of language too.
    "a_change_of_language_redraws_the_scorecard_and_the_retention_line",
    # The caption under the scorecard names its sample and links to it (#883).
    "the_scorecard_caption_names_its_sample_and_links_to_it",
    # The screenshot of a finished assessment further down the landing.
    "the_screenshot_is_asked_for_once_the_landing_stays_in_the_theme_and_language_in_use",
    "a_run_that_did_not_finish_offers_what_fits_its_cause",
    "resume_note_waits_for_late_facts_without_touching_other_runs",
    "resume_note_refreshes_saved_model_when_run_reopened",
    "resume_note_retries_failed_saved_key_reads",
    "a_run_that_is_going_says_the_page_can_be_closed",
    "the_header_folds_what_only_a_maintainer_reads",
    # Whose run it is: the owner's actions, and a signed-in reader's.
    "the_owners_actions_keep_the_rare_ones_behind_more",
    "more_is_a_menu_with_the_account_menus_keys",
    "a_pdf_read_that_times_out_clears_busy_and_can_be_retried",
    "a_signed_in_reader_of_someone_elses_run_is_told_so_and_offered_no_owner_action",
    # When a deployment deletes the run (tests/test_run_deletion_date.py).
    "the_page_says_when_a_run_is_deleted_and_puts_its_downloads_beside_the_notice",
    "what_the_server_says_decides_and_a_run_with_no_owner_is_this_tabs_or_not",
    # What a reader of a shared link is shown: a header for them, and a page
    # that says so when the run is gone (tests/test_shared_link_pages.py).
    "a_reader_of_a_shared_run_is_shown_a_header_written_for_them",
    "a_link_to_a_run_that_is_gone_says_so_and_offers_a_way_on",
    # Before the reads answer: a loading view, never the composer or an empty
    # history; the reads that do not need the access check's answer are sent
    # beside it; a read that fails or never answers says so
    # (tests/test_boot_loading.py).
    "a_shared_link_waits_on_a_loading_view_and_asks_for_the_run_at_once",
    "a_signed_in_visit_asks_for_its_history_beside_the_check",
    "a_boot_that_stops_at_the_card_asks_again_after_it",
    "a_first_read_that_fails_says_so_in_place_of_the_loading_view",
    "a_boot_check_that_never_answers_ends_in_the_notice",
    # The run's read now answers before the health reading: the operator's
    # contact under a failed run is drawn again when the reading comes.
    "a_failed_runs_contact_comes_when_the_health_reading_does",
    # How often /health is asked for: once for a run that has ended or a
    # reader's page, no faster than the progress poll on a running run's,
    # and not at all from a hidden tab (tests/test_health_polling.py).
    "a_finished_run_reads_the_health_once_not_every_second",
    "a_reader_reads_the_health_once_whether_the_run_is_going_or_done",
    "a_reading_that_failed_is_asked_again_until_one_answers",
    "a_running_runs_page_reads_the_health_no_faster_than_its_progress",
    "a_running_runs_page_still_shows_what_the_health_reading_says",
    # A failed run's toast is for a page that saw it going (#1231).
    "a_run_that_ended_earlier_opens_with_its_reason_in_the_header_and_no_toast",
    "a_run_that_fails_while_its_page_is_open_says_why_in_the_header_and_once_in_a_toast",
    # A running run says its next stage to a screen reader, once (#769).
    "a_running_run_says_its_next_stage_once_and_nothing_else",
    "a_stage_reached_just_as_the_language_changes_is_still_said",
    "a_reader_of_a_shared_running_run_is_told_its_next_stage_too",
    "a_stale_read_is_not_said_and_does_not_say_the_stage_again",
    "the_stage_announcement_is_worded_in_both_languages",
    "a_hidden_tab_asks_for_no_health_reading_until_it_is_back",
    "nothing_stored_asks_for_no_history",
    # "Get both keys in 3 steps" where the first assessment is free.
    "the_key_guide_under_the_keys_form_knows_a_free_run_is_left",
    # The topic typed above the landing's buttons, kept for the form (#1817).
    "the_home_page_box_keeps_its_topic_for_the_form",
    "the_home_page_box_forgets_only_what_it_kept",
    "the_home_page_topic_stays_out_of_a_form_that_has_text",
    # ...still there after a reload, and never the address of a web page (#1868).
    "the_home_page_topic_is_back_after_a_reload",
    "the_home_page_box_refuses_the_address_of_a_web_page",
)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_which_view_each_visitor_is_shown(scenario):
    node = shutil.which("node")
    assert node, "Node is required for the landing seam"
    result = subprocess.run([node, str(_SCRIPT), scenario], capture_output=True, text=True,
                            encoding="utf-8", cwd=_ROOT)
    assert result.returncode == 0, result.stderr or result.stdout
    assert f"PASS {scenario}" in result.stdout


def _landing_markup() -> str:
    start = _INDEX.index('id="landing"')
    return _INDEX[start:_INDEX.index('id="workbench"', start)]


def test_the_landing_is_in_the_page_before_the_workbench():
    """The landing is the first thing in the document and hidden until the boot decides."""
    assert re.search(r'<section class="landing" id="landing" hidden>', _INDEX)
    landing = _landing_markup()
    for control in ('id="landing-create"', 'id="landing-sign-in"', 'id="landing-sign-in-top"',
                    'id="landing-lang"', 'id="landing-sample-list"'):
        assert control in landing, control
    # The two things a visitor can do without an account, and the terms they would accept.
    assert landing.count('href="/samples"') >= 2
    assert 'href="/privacy"' in landing
    # The buttons are buttons: the card they open is in this document, not another page.
    assert re.search(r'<button type="button"[^>]*id="landing-create"', landing)
    assert re.search(r'<button type="button"[^>]*id="landing-sign-in"', landing)
    # What a finished report looks like, in the card beside the pitch: a place
    # for one sample's scorecard, which app.js draws when the landing shows,
    # and a line for when it cannot. It was a 900 px picture of a dark
    # scorecard until 2026-11-13, and this card still holds no picture. The
    # screenshot further down the page is another figure with its own tests
    # below: one file for each theme, width and language, which is what the
    # single picture lacked.
    figure = landing[landing.index('<figure class="landing__figure">'):landing.index("</figure>")]
    assert re.search(r'<div class="landing__preview" id="landing-preview" data-state="loading"></div>', figure)
    assert re.search(r'<p class="landing__preview-note" id="landing-preview-note" data-i18n="landing_preview_unavailable" hidden>', figure)
    assert "<img" not in figure and "report-preview" not in _INDEX
    assert not (_WEB / "static/brand/report-preview.png").exists()
    assert figure.index('id="landing-preview"') < figure.index("<figcaption")
    assert 'id="landing-retention"' in landing


def _landing_strings(language: str) -> dict[str, str]:
    """key -> text, for one interface language, as i18n.js states them."""
    english, chinese = _STRINGS.split('"Simplified Chinese": {', 1)
    table = english if language == "English" else chinese
    return {key: text.replace('\\"', '"')
            for key, text in re.findall(r'^\s+(landing_\w+): "((?:[^"\\]|\\.)*)",?\s*$', table, re.M)}


# What a report is not, in the words the three places used.
_CAUTION = re.compile(r"not a measure|historical|not current|not replace|makes no model"
                      r"|不代表|历史运行|不是当前|不代替|不会发起")


def test_the_chinese_title_breaks_only_between_its_phrases():
    """At 1280 px the Chinese title broke as "输入一篇论文，得到一份带 /
    引用的商业化初筛报告。" (measured 2026-11-21): a Chinese line may break
    between any two characters, and text-wrap: balance picked the most even
    split, which fell inside "带引用的". A phone's width happened to break it
    at its phrases.

    The string now says where a line may end, with a zero-width space between
    its phrases, and in a Chinese interface the stylesheet keeps a phrase's
    characters together (word-break: keep-all), with overflow-wrap: anywhere
    as the last resort for a phrase wider than the screen. The English title
    has no such marks and is styled as before. e2e/language_smoke.py measures
    the lines in Chromium at desktop and phone widths."""
    # As i18n.js spells it: the escape, so the marks can be seen in the source.
    chinese = _landing_strings("Simplified Chinese")["landing_title"]
    assert chinese.split("\\u200b") == ["输入一篇论文，", "得到一份", "带引用的", "商业化初筛报告。"]
    english = _landing_strings("English")["landing_title"]
    assert "\\u" not in english and "\u200b" not in english
    css = (_WEB / "static/css/landing.css").read_text(encoding="utf-8")
    rule = re.search(r":lang\(zh\) \.landing__pitch h1 \{([^}]*)\}", css)
    assert rule, "A rule for the Chinese title only"
    assert re.search(r"word-break:\s*keep-all;", rule.group(1))
    assert re.search(r"overflow-wrap:\s*anywhere;", rule.group(1))
    plain = re.search(r"\n\.landing__pitch h1 \{([^}]*)\}", css).group(1)
    assert "word-break" not in plain and "overflow-wrap" not in plain, "English keeps its own breaking"


def test_the_landing_says_what_a_report_is_not_once():
    """Until 2026-11-13 three places on the landing each said it: under the
    picture ("One result, not a measure of accuracy."), over the sample list
    ("…makes no model or search request; they are historical runs, not
    current market advice.") and in the footer. Said three times it reads as
    hedging and none of the three is read. The footer's is the one that is
    about every report, so it stays; the picture's caption keeps its date and
    the sample list keeps what a visitor needs to know, that no account is
    needed. Each sample still carries its own dated notice on the sample page."""
    for language in ("English", "Simplified Chinese"):
        strings = _landing_strings(language)
        assert len(strings) >= 18, language
        assert [key for key, text in strings.items() if _CAUTION.search(text)] == ["landing_disclaimer"], language
    assert _landing_strings("English")["landing_figure_caption"] == (
        "A real run from November 2026, opened in the current interface.")
    assert _landing_strings("English")["landing_sample_body"] == "Finished assessments you can read without an account."
    assert _landing_strings("Simplified Chinese")["landing_figure_caption"] == "2026 年 11 月的一次真实运行，在当前界面中打开。"
    assert _landing_strings("Simplified Chinese")["landing_sample_body"] == "无需账号即可阅读的完整评估。"


def test_the_landing_text_served_before_the_script_is_the_text_that_replaces_it():
    """The markup carries the English text for the moment before i18n.apply()
    runs, and for a reader without scripts. On 2026-11-13 the caption under
    the picture was served as "A real run from August 2026… A historical
    result, not a current one." and replaced a moment later by a sentence
    about November: the picture and its string had been changed and the
    markup had not."""
    english = _landing_strings("English")
    served = re.findall(r'data-i18n="(landing_\w+)"[^>]*>([^<]+)<', _landing_markup())
    assert len(served) >= 15, served
    for key, text in served:
        assert " ".join(html.unescape(text).split()) == english[key], key


def test_the_eyebrow_names_the_researchers_who_use_the_tool_in_both_languages():
    """Issue #1239: the line above the title named three audiences and left
    out the researchers whose work the report is about."""
    english = _landing_strings("English")["landing_eyebrow"]
    chinese = _landing_strings("Simplified Chinese")["landing_eyebrow"]
    for group in ("researchers", "technology transfer offices", "founders", "investors"):
        assert group in english, group
    for group in ("科研团队", "技术转移办公室", "创业者", "投资人"):
        assert group in chinese, group
    served = re.search(r'data-i18n="landing_eyebrow"[^>]*>([^<]+)<', _INDEX)
    assert served and " ".join(html.unescape(served.group(1)).split()) == english


def test_the_landing_does_not_say_every_claim_is_cited():
    """In 30 delivered reports, 20 had claims without a citation (AGENTS.md),
    so the first paragraph says what the citations and the automated checks
    do. The start page dropped the same promise earlier (e2e/composer_smoke.py)."""
    english, chinese = (_landing_strings(language)["landing_lede"] for language in ("English", "Simplified Chinese"))
    served = html.unescape(re.search(r'data-i18n="landing_lede">([^<]+)<', _INDEX)[1])
    assert served == english
    for text in (english, served, *_landing_strings("English").values()):
        assert not re.search(r"\b(?:every|each|all) (?:claim|conclusion)s?\b", text, re.IGNORECASE), text
    for text in (chinese, *_landing_strings("Simplified Chinese").values()):
        assert not re.search(r"(?:每[条个项]|所有|全部)(?:结论|论断)", text), text
    assert "sources cited for its main conclusions" in english and "automated checks" in english
    assert "主要结论注明来源" in chinese and "自动检查" in chinese


def test_the_waiting_scorecard_frame_is_the_card_itself_left_unseen():
    """Fixed heights went out of date as the card grew: the English page moved
    by up to 93 px when the scores arrived (#1327). The frame holds the card
    instead, hidden, which takes it from a screen reader too."""
    assert not re.search(r"\.landing__preview \{[^}]*height", _CSS)
    assert re.search(r'^\.landing__preview\[data-state="loading"\] \.scorecard \{ visibility: hidden; \}', _CSS, re.M)


def test_the_placeholder_scorecard_has_the_shape_of_the_samples():
    """The unseen card is as high as the card to come only while it says the
    same things: the overall score, the five figures and the readiness level."""
    from api import samples

    literal = re.search(r"const LANDING_PREVIEW_SHAPE = \{(.*?)\};", _APP, re.S)[1]
    shape = {key: json.loads(value) for key, value in re.findall(r'(\w+): ("[^"]*"|[\d.]+)', literal)}
    slug = re.search(r'const LANDING_PREVIEW_SAMPLE = "([a-z0-9-]+)";', _APP)[1]
    scores = samples.read_sample_scores(slug)
    assert set(shape) == {"overall_score", "trl_score", "mrl_score", "patent_strength",
                          "market_accessibility", "evidence_confidence", "trl_label"}
    assert shape == {key: scores[key] for key in shape}


def test_the_scorecard_on_the_landing_is_the_run_its_caption_dates():
    """The caption says "A real run from November 2026". The scorecard above
    it is one named sample's, so the two are held together here: a different
    sample, or that sample replaced by a later run, fails until the caption
    is looked at again."""
    from api import samples

    slug = re.search(r'const LANDING_PREVIEW_SAMPLE = "([a-z0-9-]+)";', _APP)[1]
    sample = next(entry for entry in samples.SAMPLES if entry.slug == slug)
    assert sample.committed.startswith("2026-11-"), sample
    assert "November 2026" in _landing_strings("English")["landing_figure_caption"]
    assert "2026 年 11 月" in _landing_strings("Simplified Chinese")["landing_figure_caption"]
    # Where the sample list holds it, the caption names that sample and links
    # to it (app.js drawLandingCaption, #883): the same sentence, with its title.
    assert _landing_strings("English")["landing_figure_caption_named"] == (
        "{title}: a real run from November 2026, opened in the current interface.")
    assert _landing_strings("Simplified Chinese")["landing_figure_caption_named"] == (
        "{title}：2026 年 11 月的一次真实运行，在当前界面中打开。")
    assert re.search(r'<figcaption id="landing-figure-caption" data-i18n="landing_figure_caption">', _INDEX)
    # The scores it draws are the ones the sample page serves, and they are readable.
    scores = samples.read_sample_scores(slug)
    assert isinstance(scores.get("overall_score"), int | float) and 0 <= scores["overall_score"] <= 100


def test_every_repaint_of_a_runs_actions_is_told_whose_run_it_is():
    """The scenarios above call the painter with the answer in hand. What
    gives it the answer on the page is the three places that repaint a run's
    actions, each passing what the status just said (`mayModify`). One of
    them painting without it would offer a reader the owner's buttons until
    the next poll, or for good on a finished run, which is polled once."""
    calls = re.findall(r"^\s+paintActions\(([^;]*)\);$", _APP, re.M)
    assert calls == ['known?.state ?? "unknown", known?.checkpointing, mayModify(known), known ?? null',
                     "progress.state, progress.checkpointing, mayModify(progress), progress",
                     "progress.state, progress.checkpointing, mayModify(progress), progress"], calls
    # The notice is in the page, hidden until a reader's status says to show it.
    assert re.search(r'<p class="run-shared" id="run-shared" hidden>', _INDEX)
    assert re.search(r'<button type="button" class="run-shared__new" id="run-shared-new" data-i18n="shared_new">', _INDEX)
    english, chinese = _STRINGS.split('"Simplified Chinese": {', 1)
    for table, words in ((english, ("shared with you", "only its owner can change it")), (chinese, ("分享给你", "只有它的所有者可以改动"))):
        note = re.search(r'^\s+shared_note: "([^"]+)"', table, re.M)[1]
        for word in words:
            assert word in note, note


def test_the_card_is_served_in_its_sign_in_mode():
    """The form is one for both modes and app.js paints the mode. What the
    markup carries before that is the sign-in mode, so nothing that belongs
    to creating an account can show for the moment the script has not run."""
    form = _INDEX[_INDEX.index('<form id="account-form"'):]
    form = form[:form.index("</form>")]
    for element in ("account-sub", "account-sub-trial", "account-legal"):
        assert re.search(rf'<p class="gate__(?:sub|hint)" id="{element}"[^>]*\shidden>', form), element
    assert re.search(r'<label [^>]*for="account-password"[^>]*data-i18n="account_password_plain">Password</label>', form)
    assert re.search(r'id="account-password"[^>]*autocomplete="current-password"', form)
    english, chinese = _STRINGS.split('"Simplified Chinese": {', 1)
    assert '    account_password_plain: "Password",' in english
    assert '    account_password_plain: "密码",' in chinese
    # The rule is still said where a password is chosen.
    assert '    account_password_placeholder: "Password (at least 10 characters)",' in english


def test_every_card_error_is_announced_when_it_appears():
    """An error line is revealed while focus sits on a field, so without
    role="alert" a screen reader never reads the reason. Every one is checked,
    so a new one cannot be added without it."""
    errors = re.findall(r'<p\b[^>]*class="[^"]*\bgate__error\b[^>]*>', _INDEX)
    assert len(errors) >= 7, errors
    for tag in errors:
        assert 'role="alert"' in tag, tag


def test_the_card_can_be_put_down_again_from_the_landing():
    gate = _INDEX[_INDEX.index('id="gate"'):]
    assert re.search(r'<button type="button"[^>]*id="gate-back"[^>]*hidden>', gate)


def test_email_link_missing_markup_and_strings():
    """Opening /email-change or /reset without a token shows a standalone notice, not a form."""
    start = _INDEX.index('<section id="email-link-missing"')
    section = _INDEX[start:_INDEX.index("</section>", start)]
    opening = section.split(">", 1)[0]
    assert " hidden" in opening
    assert 'aria-labelledby="email-link-missing-title"' in opening
    assert re.search(r'<h2 class="gate__title" id="email-link-missing-title" tabindex="-1" '
                     r'data-i18n="email_link_missing_title">([^<]+)</h2>', section)
    assert re.search(r'<p class="gate__sub" data-i18n="email_link_missing_text">([^<]+)</p>', section)
    assert re.search(r'<a class="btn btn--primary" id="email-link-missing-home" href="/" '
                     r'data-i18n="email_link_missing_home">([^<]+)</a>', section)
    assert "<form" not in section and "<button" not in section
    expected = {
        "email_link_missing_title": ("Open the link in your email again", "请从邮件里重新打开链接"),
        "email_link_missing_text": (
            "This page needs the link from the email. Opening it again is safe if you have not finished yet.",
            "这个页面需要邮件里的链接。如果还没有完成操作，可以放心再打开一次。",
        ),
        "email_link_missing_home": ("Go to the start page", "返回首页"),
    }
    english, chinese = _strings_of("English"), _strings_of("Simplified Chinese")
    for key, (en, zh) in expected.items():
        assert _STRINGS.count(f"    {key}: ") == 2, key
        assert english[key] == en, key
        assert chinese[key] == zh, key
        assert f'data-i18n="{key}">{en}<' in section, key


def test_every_landing_string_is_in_both_interface_languages():
    """i18n.apply() shows the key itself for a string one language lacks."""
    keys = set(re.findall(r'data-i18n="(landing_\w+)"', _landing_markup())) | {
        "gate_back", "landing_topic_web_address", "account_topic_kept"}
    assert len(keys) >= 18, sorted(keys)
    for key in sorted(keys):
        assert _STRINGS.count(f"    {key}: ") == 2, key


def test_the_box_above_the_buttons_is_a_labelled_form_that_says_why_it_refuses():
    """The topic box's markup: a real form, so Enter does what the button does,
    and the reason a press opened nothing is tied to the field and announced
    (review of #1857: the note was neither)."""
    landing = _landing_markup()
    form = landing[landing.index('<form class="landing__ask" id="landing-ask"'):landing.index("</form>")]
    assert 'id="landing-topic"' in form and 'maxlength="300"' in form
    assert re.search(r'<label[^>]*for="landing-topic"[^>]*data-i18n="compose_title"', form)
    assert re.search(r'<button type="submit"[^>]*id="landing-ask-button"', form)
    # The field names the hint as its description, and the note is a live region
    # whose text app.js adds to that description while it stands.
    assert re.search(r'id="landing-topic"[^>]*aria-describedby="landing-ask-hint"', form, re.S)
    assert re.search(r'<p[^>]*id="landing-ask-short"[^>]*role="status"[^>]*hidden', form)
    assert 'id="landing-ask-hint"' in form
    assert "landing-ask-hint landing-ask-short" in _APP, "app.js moves the description onto the note"
    # A label and a hint are readable without the script, as the rest of the page is.
    assert "What should we assess?" in form


def test_the_landing_stylesheet_loads_with_the_page_and_the_focus_fix_covers_it():
    sheets = re.findall(r'<link rel="stylesheet" href="/static/css/(\w+)\.css">', _INDEX)
    assert "landing" in sheets and sheets.index("landing") > sheets.index("workbench")
    # While the card is up the landing is under its scrim, like the workbench:
    # neither may take a Tab stop or a click (gate_focus.js, e2e/keyboard_smoke.py).
    focus = (_WEB / "static/js/gate_focus.js").read_text(encoding="utf-8")
    assert '"#landing"' in focus


def test_the_boot_keeps_the_shape_the_other_harnesses_strip():
    """Several contracts cut the boot block with a regex on this exact call."""
    assert _APP.count("\nensureAccess().then(") == 1
    assert "function showLanding(" in _APP


def test_the_page_has_what_a_reader_of_a_shared_run_is_shown():
    """The bar a visitor without an identity sees above someone else's report."""
    for control in ('id="viewer-bar"', 'id="viewer-sign-in"', 'id="viewer-create"'):
        assert control in _INDEX, control
    assert re.search(r'<div class="viewer-bar" id="viewer-bar" hidden>', _INDEX), "hidden until the boot decides"
    css = (_WEB / "static/css/workbench.css").read_text(encoding="utf-8")
    assert '[data-viewer="true"] .sidebar' in css, "the rail belongs to an identity; a reader has none"
    for key in ("viewer_note", "viewer_sign_in", "viewer_create"):
        assert _STRINGS.count(f"    {key}: ") == 2, key


def test_the_way_in_says_what_a_run_takes_and_what_a_trial_spares():
    """Measured 2026-11-09 to 2026-11-11: 343 to 833 seconds a run, about
    105,000 tokens. The card said "about 15 minutes" and "about 70,000"; and
    with a first assessment on the deployment's keys it must not still say
    that every run is paid for with keys the newcomer brings. Since
    2026-11-14 the cost is said in money, not tokens (tests/test_run_costs.py).
    Since 2026-11-19 no time is written by hand either: "6 to 15 minutes"
    stood on the page the day a run took 24 min 40 s on a slower model, and
    the three places now show the deployment's own newest completed runs
    (`/health` `run_minutes`; tests/test_run_progress_page.py)."""
    assert "about 15 minutes" not in _STRINGS and "about 15 minutes" not in _INDEX
    assert "约 15 分钟" not in _STRINGS
    assert "6 to 15 minutes" not in _STRINGS + _INDEX and "6 到 15 分钟" not in _STRINGS
    assert _INDEX.count("data-run-time hidden") == 3
    assert _STRINGS.count("    run_time: ") == 2
    assert "about 70,000" not in _STRINGS and "model tokens" not in _STRINGS
    assert _STRINGS.count("    landing_pay_cost: ") == 2
    for element in ('id="landing-trial"', 'id="account-sub"', 'id="account-sub-trial"'):
        assert element in _INDEX, element
    for key in ("landing_trial", "account_sub_trial"):
        assert _STRINGS.count(f"    {key}: ") == 2, key
    assert "authConfig?.trial_runs > 0" in _APP


# ── What was added on 2026-11-18: points, a screenshot, sources, questions ──

_CSS = (_WEB / "static/css/landing.css").read_text(encoding="utf-8")
_PRIVACY = (_WEB / "privacy.html").read_text(encoding="utf-8")
_PRIVACY_EN, _PRIVACY_ZH = _PRIVACY.split('data-lang-block="zh"', 1)
_SHOTS = _WEB / "static" / "landing"
_SHOT_NAMES = sorted(f"decision-conclusion-{size}-{theme}-{language}.png"
                     for size in ("desktop", "phone") for theme in ("light", "dark") for language in ("en", "zh"))


def test_the_pitch_has_three_points_under_its_buttons():
    """Measured at 1440 px on 2026-11-18: the pitch ended at its buttons, 419
    px down, and the card beside it at 782. Three points fill the column.
    Each repeats what the page's steps or the privacy page already say."""
    landing = _landing_markup()
    pitch = landing[landing.index('<div class="landing__pitch">'):landing.index('<aside class="landing__card landing__sample"')]
    assert pitch.index('class="landing__actions"') < pitch.index('<ul class="landing__points">')
    points = re.findall(r"<li>\s*<strong data-i18n=\"(landing_point\d_title)\">[^<]+</strong>\s*"
                        r"<span data-i18n=\"(landing_point\d_body)\">[^<]+</span>\s*</li>", pitch)
    assert points == [(f"landing_point{n}_title", f"landing_point{n}_body") for n in (1, 2, 3)]
    assert re.search(r"\.landing__points \{[^}]*list-style: none", _CSS)
    english, chinese = _landing_strings("English"), _landing_strings("Simplified Chinese")
    # The first two are the second step's own facts, and the third is the privacy page's.
    assert "before any agent writes" in english["landing_point1_body"] and "then freezes them" in english["landing_step2_body"]
    assert "computed by code, not by the model" in english["landing_point2_body"]
    assert "computed by code, not by the model" in english["landing_step2_body"]
    assert "where it is weakest" in english["landing_point3_body"]
    assert "the automated checks shown with each report say where it is weakest" in _PRIVACY_EN
    assert "由代码计算，不由模型给出" in chinese["landing_point2_body"] and "由代码计算，不由模型给出" in chinese["landing_step2_body"]


def test_the_two_keys_and_the_cost_are_said_under_the_buttons():
    """A visitor learned that they need two API keys only further down the
    page, or after signing up. The line follows the buttons and the free
    assessment's line, which it gives way to; its link leads to the guide
    and has the guide's own title. What the link does and when the line is
    hidden is in tests/js/landing_contract.mjs."""
    pitch = _landing_markup()
    order = [pitch.index(mark) for mark in ('class="landing__actions"', 'id="landing-trial"', 'id="landing-keys"',
                                            '<ul class="landing__points">')]
    assert order == sorted(order)
    line = re.search(r'<p class="landing__keys" id="landing-keys">(.*?)</p>', pitch, re.S)[1]
    assert re.search(r'<a id="landing-keys-link" href="#landing-key-guide" data-i18n="key_guide_title">([^<]+)</a>', line)[1] == (
        re.search(r'<summary data-i18n="key_guide_title">([^<]+)</summary>', pitch)[1])
    # How long an assessment takes is the deployment's own reading, never written by hand.
    for language in ("English", "Simplified Chinese"):
        assert not re.search(r"minute|分钟", _landing_strings(language)["landing_keys"]), language


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", path.name
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def test_the_screenshot_of_a_finished_assessment_is_one_file_for_each_theme_width_and_language():
    """The landing showed a scorecard's verdict and bars and nothing of the
    brief. It now shows a screenshot of one sample's page. The single picture
    this page had until 2026-11-13 was dark in the light theme and a few
    pixels a letter on a phone, so there is a file for each case, and the
    page tells the browser each file's real size before it loads."""
    assert sorted(path.name for path in _SHOTS.iterdir()) == _SHOT_NAMES, "eight files, and nothing else beside them"
    declared = re.search(r"const LANDING_SHOT_SIZES = \{\s*en: \{ desktop: \[(\d+), (\d+)\], phone: \[(\d+), (\d+)\] \},"
                         r"\s*zh: \{ desktop: \[(\d+), (\d+)\], phone: \[(\d+), (\d+)\] \},\s*\};", _APP)
    assert declared, "the sizes the page gives the picture"
    numbers = [int(value) for value in declared.groups()]
    sizes = {("en", "desktop"): tuple(numbers[0:2]), ("en", "phone"): tuple(numbers[2:4]),
             ("zh", "desktop"): tuple(numbers[4:6]), ("zh", "phone"): tuple(numbers[6:8])}
    for name in _SHOT_NAMES:
        _, _, size, theme, language = name.removesuffix(".png").split("-")
        path = _SHOTS / name
        assert _png_size(path) == sizes[(language, size)], name
        assert path.stat().st_size < 200_000, f"{name}: a picture a phone has to fetch"
    # A phone's file is a phone's capture (two device pixels a CSS pixel), not a desk's made small.
    assert sizes[("en", "phone")][0] < 800 < sizes[("en", "desktop")][0]
    assert "/static/landing/decision-conclusion-${size}-${theme}-${language}.png" in _APP
    # The markup names no file: a page that never shows the landing asks for none.
    landing = _landing_markup()
    figure = landing[landing.index('<figure class="landing__shot-figure">'):]
    figure = figure[:figure.index("</figure>")]
    picture = re.search(r"<img id=\"landing-shot\"([^>]*)>", figure)[1]
    source = re.search(r"<source id=\"landing-shot-phone\"([^>]*)>", figure)[1]
    assert " src=" not in picture and "srcset=" not in source and "/static/landing/" not in _INDEX
    assert 'loading="lazy"' in picture and re.search(r'alt="[^"]{40,}"', picture)
    assert f'width="{sizes[("en", "desktop")][0]}" height="{sizes[("en", "desktop")][1]}"' in picture
    assert f'width="{sizes[("en", "phone")][0]}" height="{sizes[("en", "phone")][1]}"' in source
    assert 'media="(max-width: 640px)"' in source
    # It is asked for once the access check has said the landing stays, never before.
    shown = _APP[_APP.index("async function showLanding()"):]
    assert "paintLandingShot();" in shown[:shown.index("await new Promise")]
    early = _APP[_APP.index("function paintLanding() {"):_APP.index("function themeInUse()")]
    assert "paintLandingShot()" not in early.split("\n}\n", 1)[0]


def test_the_screenshot_is_of_the_sample_it_opens_and_says_when_it_was_taken():
    """Until 2026-11-21 the landing showed no decision conclusion from top to
    bottom: its capture was the glucose-monitoring sample's brief and
    scorecard, the scorecard the card beside the pitch draws as well, and on a
    phone 1,510 px tall. It is now the sample run with a decision context, at
    its conclusion card (DEFER, who decides, what, the four conditions), and
    neither a scorecard, which the card above shows, nor the brief, which the
    sample's page has one press away."""
    from api import samples

    preview = re.search(r'const LANDING_PREVIEW_SAMPLE = "([a-z0-9-]+)";', _APP)[1]
    landing = _landing_markup()
    figure = landing[landing.index('<figure class="landing__shot-figure">'):]
    slug = re.search(r'<a class="landing__shot-link" href="/samples/([a-z0-9-]+)">', figure)[1]
    sample = next(entry for entry in samples.SAMPLES if entry.slug == slug)
    assert sample.decision is not None, "the capture shows a decision conclusion"
    assert slug != preview, "and not the scorecard the card beside the pitch draws"
    conclusion = samples.sample_decision(slug)["conclusion"]
    assert conclusion["status"] == "stated" and conclusion["verdict"] == "defer"
    scores = samples.read_sample_scores(slug)
    english, chinese = _landing_strings("English"), _landing_strings("Simplified Chinese")
    # What the picture's description says is in it is what that sample's page shows.
    assert len(conclusion["items"]) == 4, "the four conditions the description names"
    for said in ("DEFER", sample.decision.decision_owner, sample.decision.decision_type, "four conditions"):
        assert said in english["landing_shot_alt"], said
    for said in ("暂缓", "Technology transfer office", "License the technology", "四个条件"):
        assert said in chinese["landing_shot_alt"], said
    for absent in (f'{scores["overall_score"]:.1f}', "scorecard", "brief headed"):
        assert absent not in english["landing_shot_alt"], absent
    assert "评分卡" not in chinese["landing_shot_alt"]
    assert "November 2026" in english["landing_shot_caption"] and "2026 年 11 月" in chinese["landing_shot_caption"]
    assert sample.title.lower() in english["landing_shot_caption"].lower()
    assert sample.title_zh in chinese["landing_shot_caption"]
    assert "decision context" in english["landing_shot_caption"] and "决策场景" in chinese["landing_shot_caption"]
    assert re.search(r'alt="([^"]+)"', figure)[1] == english["landing_shot_alt"], "served as it is then painted"
    assert re.search(r'data-i18n="landing_shot_caption">([^<]+)<', figure)[1] == english["landing_shot_caption"]


def test_the_landing_lists_the_sample_with_a_decision_conclusion_and_says_so():
    """The landing lists the first five samples (app.js drawLandingSamples);
    the one with a decision conclusion was the seventh and never among them."""
    from api import samples

    assert "result.samplesInOrder(landingSamples).slice(0, 5)" in _APP
    assert any(sample.decision for sample in samples.SAMPLES[:5])
    english, chinese = _strings_of("English"), _strings_of("Simplified Chinese")
    assert english["sample_decision"] == "With a decision conclusion" and chinese["sample_decision"] == "含决策结论"
    reader = (_WEB / "static/js/samples_i18n.js").read_text(encoding="utf-8")
    assert f'samples_card_decision: "{english["sample_decision"]}"' in reader, "the reader's card says the same"
    assert f'samples_card_decision: "{chinese["sample_decision"]}"' in reader


def test_the_pictures_are_served_and_revalidated_like_every_page_file():
    from fastapi.testclient import TestClient

    from api.main import app

    with TestClient(app) as client:
        for name in _SHOT_NAMES:
            reply = client.get(f"/static/landing/{name}")
            assert reply.status_code == 200 and reply.headers["content-type"] == "image/png", name
            assert reply.headers["cache-control"] == "no-cache", name


# The services the landing may name as where evidence comes from: each with
# the thing in the code that asks it.
_SOURCE_CLIENTS = {"OpenAlex": "class OpenAlexClient", "Crossref": "class CrossrefClient", "PubMed": "class PubMedClient",
                   "arXiv": "class ArxivClient", "Semantic Scholar": "class SemanticScholarClient"}


def test_the_landing_names_only_sources_the_pipeline_asks():
    """A line of names is a claim about each. Every service named is one the
    retrieval code has a client for and constructs in the default run, or,
    for patents, the Google Patents pages the pipeline searches and reads;
    and each is in the privacy page's list of who receives a query. Lens is
    in the code but asked only with a key this deployment does not have, so
    it is not named."""
    clients = (_ROOT / "src/academic_agent/source_clients.py").read_text(encoding="utf-8")
    pipeline = (_ROOT / "src/academic_agent/source_pipeline.py").read_text(encoding="utf-8")
    services = re.search(r"<strong>Public literature and patent services</strong> \(([^)]+)\)", _PRIVACY_EN)[1]
    for language in ("English", "Simplified Chinese"):
        line = _landing_strings(language)["landing_sources"]
        named = [name for name in (*_SOURCE_CLIENTS, "Google Patents", "Lens", "Scopus", "Web of Science", "Google Scholar",
                                   "USPTO", "Espacenet", "PatentsView", "Europe PMC") if name in line]
        assert named == [*_SOURCE_CLIENTS, "Google Patents"], (language, named)
        for name in named:
            assert name in services, f"{name} is not in the privacy page's list of who receives a query"
    for name, definition in _SOURCE_CLIENTS.items():
        assert definition in clients, name
        constructor = definition.removeprefix("class ") + "("
        assert constructor in pipeline, f"{name}: the pipeline never builds its client"
    assert "site:patents.google.com/patent" in pipeline
    # Market sources come through the visitor's own search service, which the line says without a name of its own.
    assert "web search service you choose" in _landing_strings("English")["landing_sources"]
    assert "The web search service you choose" in _PRIVACY_EN
    assert 'data-i18n="landing_sources"' in _landing_markup()
    # Nothing on the landing says the raw data is public: the saved runs are not in the repository.
    for language in ("English", "Simplified Chinese"):
        for key, text in _landing_strings(language).items():
            assert not re.search(r"raw data|原始数据", text), key


def test_the_key_guide_says_a_key_may_need_a_balance_before_it_can_call():
    """A new user's first run could stop on a provider that wants a balance
    before a new key can call, and nothing before it said so. Both guides
    (the landing's and the key form's) say it once, after the steps, without a
    sum or one provider's rule: those change, and the provider's terms apply."""
    english, chinese = _strings_of("English"), _strings_of("Simplified Chinese")
    for guide in ("landing-key-guide", "byok-key-guide"):
        block = _INDEX[_INDEX.index(f'id="{guide}"'):]
        block = block[:block.index("</details>")]
        assert block.index("</ol>") < block.index('data-i18n="key_guide_balance"'), guide
        served = re.search(r'data-i18n="key_guide_balance">([^<]+)<', block)[1]
        assert served == english["key_guide_balance"], guide
    for text in (english["key_guide_balance"], chinese["key_guide_balance"]):
        assert not re.search(r"\d|\$|¥|€|USD|美元|元", text), text
    assert "balance" in english["key_guide_balance"] and "current terms" in english["key_guide_balance"]
    assert "余额" in chinese["key_guide_balance"] and "当前的规则为准" in chinese["key_guide_balance"]
    # The failure a run meets then says the same thing in its own words.
    from api import runs
    billing = next(category for category in runs._PUBLIC_FAILURE_CATEGORIES if category.code == "provider_billing")
    assert "balance" in billing.own_keys


def test_the_key_guide_says_deepseek_was_measured_for_cost_and_not_for_quality():
    """The guide sent a newcomer to DeepSeek as "the cheapest provider measured
    here", and the key form then said no quality check had gone through it. The
    step now says both, and names the choice that was checked (the form's note:
    tests/test_byok_fields_web.py)."""
    english = _strings_of("English")["key_guide_step1"]
    chinese = _strings_of("Simplified Chinese")["key_guide_step1"]
    assert re.findall(r'data-i18n="key_guide_step1">([^<]+)<', _INDEX) == [english, english], "in both guides"
    assert "cost the least of the providers measured here" in english
    assert "report quality has not been checked" in english and "choose Qwen (Alibaba Model Studio)" in english
    assert "费用最低" in chinese and "报告质量还没有抽检过" in chinese and "请选 Qwen（阿里云百炼）" in chinese


def _strings_of(language: str) -> dict[str, str]:
    """Every string of one language's table in i18n.js."""
    english, chinese = _STRINGS.split('"Simplified Chinese": {', 1)
    table = english if language == "English" else chinese
    return {key: json.loads(text) for key, text in re.findall(r'^    (\w+): (".*"),$', table, re.M)}


def _faq() -> list[tuple[str, str]]:
    landing = _landing_markup()
    section = landing[landing.index('<section class="landing__faq" id="landing-faq"'):]
    section = section[:section.index("</section>")]
    return re.findall(r'<details class="landing__question">\s*<summary data-i18n="(landing_faq_q\d)">[^<]+</summary>'
                      r'\s*<div class="landing__answer">.*?<p data-i18n="(landing_faq_a\d)">[^<]+</p>\s*</div>\s*</details>',
                      section, re.S)


def test_the_landing_answers_six_questions_and_each_answer_is_already_written_down_somewhere():
    """How long data is kept, which languages, what a decision context is,
    whether a paper can be uploaded, how fees are worked out, and (since
    2026-11-21) what happens when a run fails partway. An answer on a landing
    page is the easiest place for a claim nobody checked, so each is held
    here to the page, the constant or the document it repeats."""
    from api import papers

    assert _faq() == [(f"landing_faq_q{n}", f"landing_faq_a{n}") for n in range(1, 7)]
    assert "<details class=\"landing__question\" open" not in _INDEX, "closed until asked"
    english, chinese = _landing_strings("English"), _landing_strings("Simplified Chinese")

    # 1. Kept how long: the deployment's own period, read from /health into
    # the answer's first line, then what the privacy page says can be deleted.
    landing = _landing_markup()
    first = landing[landing.index('data-i18n="landing_faq_q1"'):landing.index('data-i18n="landing_faq_q2"')]
    assert first.index('id="landing-retention"') < first.index('data-i18n="landing_faq_a1"')
    assert landing.count('id="landing-retention"') == 1
    assert not re.search(r"\d+ days|\d+ 天", english["landing_faq_a1"] + chinese["landing_faq_a1"]), (
        "the period is the deployment's, never written into the page")
    assert "You can delete any assessment from its page at any time." in _PRIVACY_EN
    assert "Delete your account from the Account panel." in _PRIVACY_EN
    assert "The original file is deleted as soon as extraction succeeds." in _PRIVACY_EN
    assert "You can remove them at any time" in _PRIVACY_EN
    for said in ("delete any assessment from its page", "your whole account", "deleted as soon as", "until you remove them"):
        assert said in english["landing_faq_a1"], said

    # 2. Languages: the two the interface has, and every language the composer offers for a report.
    select = _INDEX[_INDEX.index('<select class="chip-select" id="language"'):]
    select = select[:select.index("</select>")]
    offered = re.findall(r'<option value="(\w+)">', select)
    assert len(offered) == 11
    for name in offered:
        assert name in english["landing_faq_a2"], name
    assert len(re.findall(r"[^；。，、或]+语|中文", chinese["landing_faq_a2"].split("报告可以用", 1)[1].split("撰写", 1)[0])) == 11
    interface = _INDEX[_INDEX.index('<select class="bare-select" id="ui-lang"'):]
    assert re.findall(r'<option value="([^"]+)">', interface[:interface.index("</select>")]) == ["English", "Simplified Chinese"]
    assert "English and Simplified Chinese" in english["landing_faq_a2"]
    automatic = re.search(r'auto_lang: "([^"]+)"', _STRINGS)[1]
    assert f"“{automatic}”" in english["landing_faq_a2"], "the option's own name"
    # What "Auto language" does is what the run's own detection does (#1314).
    # A topic, and the name in each answer, for every language with a script of its own.
    detected = {"zh-cn": ("固态电池", "Chinese", "中文"), "ja": ("全固体電池の用途", "Japanese", "日语"),
                "ko": ("전고체 배터리", "Korean", "韩语"), "ar": ("بطاريات الحالة الصلبة", "Arabic", "阿拉伯语"),
                "ru": ("Твердотельные аккумуляторы", "Russian", "俄语"),
                "hi": ("समुद्री जल विलवणीकरण के लिए ग्राफीन झिल्ली", "Hindi", "印地语")}
    # A new language in the registry belongs in one of these, and in both answers if it has its own script.
    in_latin_letters = {"en", "de", "fr", "es", "it", "pt"}
    covered_by_chinese = {"zh-tw"}
    assert set(LANGUAGE_REGISTRY) == set(detected) | in_latin_letters | covered_by_chinese
    follows, in_english = english["landing_faq_a2"].split("it follows a topic in ", 1)[1].split(", and is in English for ", 1)
    assert re.findall(r"[A-Z]\w+", follows) == [name for _, name, _ in detected.values()]
    for code, (topic, name, _) in detected.items():
        assert detect_language(topic) == code, name
        assert name in LANGUAGE_REGISTRY[code]["name"], name
    assert in_english == "a topic in Latin letters, such as German or French."
    for topic in ("Festkörperbatterien für Elektrofahrzeuge", "Batteries à l'état solide"):
        assert detect_language(topic) == "en", topic
    automatic_zh = re.findall(r'auto_lang: "([^"]+)"', _STRINGS)[1]
    said_zh = chinese["landing_faq_a2"].split(f"保持“{automatic_zh}”时，", 1)[1]
    follows_zh, in_english_zh = said_zh.split("课题的报告使用课题的语言；", 1)
    assert re.split("、|或", follows_zh) == [name for _, _, name in detected.values()]
    assert in_english_zh == "用拉丁字母书写的课题（例如德语或法语），报告用英语撰写。"

    # 3. Decision context: the four starred fields, and what the form's own line says of them.
    labels = [re.search(rf'    {key}: "([^"*]+) \*"', _STRINGS)[1].lower()
              for key in ("decision_asset", "decision_application", "decision_owner", "decision_type")]
    for label in labels:
        assert label.split(" or ")[0] in english["landing_faq_a3"].lower(), label
    ready = re.search(r'    decision_status_ready: "([^"]+)"', _STRINGS)[1]
    assert "the report may give a GO / NO-GO for this decision, bounded by its evidence" in ready
    assert "may give a GO / NO-GO for that decision, bounded by its evidence" in english["landing_faq_a3"]
    assert "orientation brief" in english["landing_faq_a3"] and "optional" in english["landing_faq_a3"].lower()
    # The form's title and the question call it by one name in Chinese.
    title = re.findall(r'    decision_context_title: "([^"]+)"', _STRINGS)[1]
    assert "决策场景" in title and "决策场景" in chinese["landing_faq_q3"] and "决策上下文" not in _STRINGS

    # 4. Papers: the size the upload route enforces, and the two deletions the privacy page states.
    megabytes = papers.MAX_UPLOAD_BYTES // 1024 // 1024
    assert f"up to {megabytes} MB" in english["landing_faq_a4"] and f"不超过 {megabytes} MB" in chinese["landing_faq_a4"]
    assert "within 24 hours" in english["landing_faq_a4"] and "24 小时内" in chinese["landing_faq_a4"]
    assert "if no assessment uses it, it is deleted within 24 hours" in _PRIVACY_EN
    assert "Upload only papers you are allowed to send to the model provider you chose." in _PRIVACY_EN
    assert "Upload only papers you are allowed to send to that provider" in english["landing_faq_a4"]
    assert 'accept=".pdf,application/pdf"' in _INDEX and "PDF" in english["landing_faq_a4"]

    # 5. Fees: the privacy page's term, and no sum of its own (the table has them).
    assert "This service does not charge you and cannot refund them." in _PRIVACY_EN
    assert "charges nothing and cannot refund" in english["landing_faq_a5"]
    assert "不收费" in chinese["landing_faq_a5"]
    faq_at, table_at = landing.index('id="landing-faq"'), landing.index('id="landing-costs"')
    assert table_at < faq_at and "table above" in english["landing_faq_a5"] and "上面的表格" in chinese["landing_faq_a5"]
    # 6. A run that fails partway: what the run page does and the refund rule (#418, #438).
    from api import runs
    # run.js's own English strings (its tables say the same in Chinese).
    run_en = (_WEB / "static/js/run.js").read_text(encoding="utf-8")
    a6, a6_zh = english["landing_faq_a6"], chinese["landing_faq_a6"]
    assert english["landing_faq_q6"] == "What if an assessment fails partway? Am I charged?"
    assert chinese["landing_faq_q6"] == "评估中途失败了怎么办？会扣费吗？"
    # The draft a stopped run keeps, as its notice words it.
    page = _strings_of("English")
    assert "unreviewed" in page["draft_note"] and "no score" in page["draft_note"]
    assert "draft" in a6 and "unreviewed or unscored" in a6 and "草稿" in a6_zh
    # Resume: the button's name, where it starts and what it costs, as the run page says.
    assert page["resume"] == "Resume from checkpoint" and "resume the run from its last checkpoint" in a6
    assert "starts again at {step} and reuses what was saved before it" in run_en
    assert ("on the same model it starts again at the step that failed and reuses what was saved "
            "before it; on another model only the search results are reused") in a6
    assert ("如果仍用同一个模型，它从失败的那一步重新开始，并沿用之前已保存的部分；"
            "如果换了模型，则只沿用检索结果") in a6_zh
    assert "Resuming uses one more of today's runs." in run_en and "uses one more of today's runs" in a6
    assert "续跑" in a6_zh and "再用 1 次今日额度" in a6_zh
    # The provider's charge is the provider's: the privacy page's term.
    assert "cannot refund them" in _PRIVACY_EN and "this service cannot refund them" in a6
    assert "无法退还" in a6_zh
    # The one refund after a worker has run: an unreachable model service, three a day.
    assert runs.UNREACHABLE_REFUNDS_PER_DAY == 3
    assert "the model provider could not be reached" in run_en
    assert "could not be reached" in a6 and "does not count toward today's runs" in a6
    assert "up to three such runs a day per account" in a6
    # The other one: a restart that stopped the run, with a limit of its own.
    assert runs.RESTART_REFUNDS_PER_DAY == 3
    assert "the server restarted while it was going" in run_en
    assert "a restart of this service stopped does not count either, also up to three a day per account" in a6
    assert "被本服务重启打断的运行同样不计入，每个账户每天也最多 3 次" in a6_zh
    assert "连不上模型服务" in a6_zh and "这样不计入的运行，每个账户每天最多 3 次" in a6_zh

    # Each question is a control a finger can press.
    assert re.search(r"\.landing__question > summary \{[^}]*min-height: 48px", _CSS)


def test_the_start_page_content_is_a_main_landmark_between_the_header_and_the_footer():
    # #1448: a screen reader jumps to the main content of a page that marks it.
    # The workbench keeps id="main"; the start page's own <main> is never seen
    # while the workbench is, because the page hides one of the two.
    main = re.search(r'<main class="landing__main">', _INDEX)
    assert main is not None
    assert "<main" not in _INDEX[:main.start()].split('id="landing"')[1], "only one <main> before the start page's own"
    closing = _INDEX.index("</main>", main.end())
    assert _INDEX.rindex("</header>", 0, main.start()) < main.start()
    assert _INDEX.rindex("</header>", 0, main.start()) > _INDEX.index('id="landing"'), "the header stays outside"
    assert _INDEX.index('<footer class="landing__foot">', closing) > closing, "the footer stays outside"
    assert _INDEX.count('<main class="main" id="main"') == 1, "the workbench keeps its own landmark"
