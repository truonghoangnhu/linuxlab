"""The exam acceptance case, automated (Phase 2 backlog E14;
docs/plans/Phase2-Exam-Requirements.md section 4): power loss in the
middle of an exam, going on at a spare machine.

scripts/release_gate/exam_power_loss.py plays it on two real deployments,
three times: as written, with the Node restarted at T+25:00 (variation a)
and with no extra time given (variation b). Each test below is one
condition of section 4.4 or one step of section 4.3, judged on what the
Node's database and the exported dossier hold.
"""

import datetime
import html

import pytest

from linuxlab.exam.dossier_reader import read_dossier, rebuild_candidate, verify_dossier
from linuxlab.sync.dossier_keys import signing_public_key_from_pem
from scripts.release_gate.e2e_support import dual_deployment
from scripts.release_gate.exam_power_loss import (
    ANSWERED_BEFORE_THE_POWER_LOSS,
    WRONG_QUESTION_NUMBER,
    play_power_loss,
)

VARIATIONS = {
    "as-written": {},
    "node-restarted": {"restart_node": True},
    "no-extra-time": {"extra_time": False},
}


@pytest.fixture(scope="module", params=VARIATIONS.values(), ids=VARIATIONS.keys())
def played(request, tmp_path_factory):
    with dual_deployment(tmp_path_factory.mktemp("exam")) as deployment:
        evidence = play_power_loss(deployment, **request.param)
    return evidence, request.param


@pytest.fixture
def seen(played):
    return played[0]


def _attempt(state, number="HS-017"):
    (attempt,) = state["candidates"][number]["attempts"]
    return attempt


def _submission(state, number="HS-017"):
    (submission,) = _attempt(state, number)["submissions"]
    return submission


def _events(state, action):
    return [event for event in state["events"] if event["action"] == action]


def _time(text):
    return datetime.datetime.fromisoformat(text)


def _at(seen, minutes, seconds=0):
    return seen.started_at + datetime.timedelta(minutes=minutes, seconds=seconds)


def _order_of(variant):
    return [
        (item["question_public_id"], item["choice_order"])
        for section in variant["sections"]
        for item in section["items"]
    ]


# --- the ground the case stands on ----------------------------------------------------------


def test_the_session_ran_over_https_only_and_without_central(seen):
    assert seen.plain_http_status == 403
    assert seen.central_was_off
    # The result was sealed and queued all the same, and waits to be sent.
    assert "claimed=1 delivered=0 dead_lettered=0 released_transient=1" in seen.central_while_off


# --- 4.4, condition 1 -----------------------------------------------------------------------


def test_the_candidate_has_one_attempt_and_one_submission(seen):
    for state in (
        seen.node_after_release,
        seen.node_after_sign_in_on_m31,
        seen.node_after_late_requests,
        seen.node_at_the_end,
    ):
        assert [len(who["attempts"]) for who in state["candidates"].values()] == [1, 1]
    assert _attempt(seen.node_after_release)["submissions"] == []
    assert len(_attempt(seen.node_at_the_end)["submissions"]) == 1
    # And the other candidate, whose time ran out, has theirs.
    assert _attempt(seen.node_at_the_end, "HS-018")["end_reason"] == "time_up"
    assert len(_attempt(seen.node_at_the_end, "HS-018")["submissions"]) == 1


# --- 4.4, condition 2 -----------------------------------------------------------------------


def test_the_paper_on_the_spare_machine_is_the_paper_of_the_first(seen):
    before, after = _attempt(seen.node_after_release), _attempt(seen.node_after_sign_in_on_m31)

    assert after["public_id"] == before["public_id"]
    assert after["variant"] == before["variant"]
    assert len(seen.paper_on_m12.questions) == 20
    assert seen.paper_on_m31.questions == seen.paper_on_m12.questions
    # What was shown is what is stored.
    assert seen.paper_on_m12.questions == _order_of(before["variant"])


# --- 4.4, condition 3 -----------------------------------------------------------------------


def test_every_answer_reported_saved_survives_and_the_unsent_one_is_not_there(seen):
    before = _attempt(seen.node_at_power_loss)["responses"]
    after = _attempt(seen.node_after_sign_in_on_m31)["responses"]
    lost_question, _ = seen.lost_choice

    assert [save["sequence"] for save in before] == list(
        range(1, ANSWERED_BEFORE_THE_POWER_LOSS + 1)
    )
    assert after == before
    assert after[-1]["chain_hash"] == before[-1]["chain_hash"]
    assert lost_question not in {save["question"] for save in after}
    assert seen.paper_on_m31.ticked == {
        save["question"]: save["value"]["selected_option_id"] for save in before
    }
    assert _attempt(seen.node_at_the_end)["response_chain_problems"] == []


# --- step 4 ---------------------------------------------------------------------------------


def test_the_invigilator_sees_who_is_out_of_contact_and_since_when(seen):
    (lost,) = _events(seen.node_after_contact_lost, "candidate.contact_lost")

    assert lost["target_public_id"] == (
        seen.node_after_contact_lost["candidates"]["HS-017"]["public_id"]
    )
    assert _time(lost["details"]["last_seen_at"]) == _at(seen, 18, 40)
    assert _time(lost["occurred_at"]) == _at(seen, 19, 10)
    assert seen.board_after_power_loss.count("Mất liên lạc từ") == 1


# --- 4.4, condition 4 -----------------------------------------------------------------------


def test_the_time_left_is_the_nodes_and_extra_time_moves_one_deadline(played):
    seen, variation = played
    before, after = seen.node_after_sign_in_on_m31, seen.node_after_step_8

    assert seen.paper_on_m31.remaining_seconds == pytest.approx(23 * 60 + 30, abs=2)
    moved = _time(_attempt(after)["deadline"]) - _time(_attempt(before)["deadline"])
    extra = 180 if variation.get("extra_time", True) else 0
    assert moved.total_seconds() == extra
    assert seen.remaining_after_step_8 == pytest.approx(23 * 60 + extra, abs=2)
    assert _attempt(after, "HS-018")["deadline"] == _attempt(before, "HS-018")["deadline"]
    assert _time(_attempt(after, "HS-018")["deadline"]) == _at(seen, 45)


# --- variation (a) --------------------------------------------------------------------------


def test_a_restart_of_the_node_loses_nothing(played):
    seen, variation = played
    if not variation.get("restart_node"):
        pytest.skip("the Node is restarted in variation (a) only")

    assert _attempt(seen.node_after_restart) == _attempt(seen.node_before_restart)
    assert seen.node_after_restart["events"] == seen.node_before_restart["events"]
    # The candidate is still signed in on M31, on the same paper.
    assert seen.paper_after_restart.questions == seen.paper_on_m12.questions
    assert len(seen.paper_after_restart.ticked) == ANSWERED_BEFORE_THE_POWER_LOSS + 2


# --- 4.4, condition 5 -----------------------------------------------------------------------


def test_every_request_of_the_first_machine_after_the_move_is_refused_and_recorded(seen):
    refused = _events(seen.node_after_late_requests, "client.revoked_request_refused")

    assert _events(seen.node_after_hand_in, "client.revoked_request_refused") == []
    assert seen.late_requests_of_m12 == [403, 403]
    assert [(event["workstation"], event["details"]) for event in refused] == [
        ("M12", {"request": "save"}),
        ("M12", {"request": "hand_in"}),
    ]
    assert _attempt(seen.node_after_late_requests) == _attempt(seen.node_after_hand_in)
    assert _submission(seen.node_after_late_requests)["problems"] == []


# --- 4.4, condition 6, and step 12 ----------------------------------------------------------


def test_the_log_tells_the_whole_story_without_a_gap_and_cannot_be_changed(played):
    seen, variation = played
    state = seen.node_at_the_end
    who = state["candidates"]["HS-017"]["public_id"]
    concerned = {who, _attempt(state)["public_id"], _submission(state)["public_id"]}
    story = [
        (event["action"], event["actor_kind"], event["workstation"], event["reason"])
        for event in state["events"]
        if event["target_public_id"] in concerned
    ]
    expected = [
        ("candidate.signed_in", "candidate", "M12", ""),
        ("client.device_checked", "candidate", "M12", ""),
        ("attempt.started", "system", "", ""),
        ("candidate.contact_lost", "system", "", ""),
        ("candidate.move_allowed", "account", "", "mất điện máy M12"),
        ("candidate.signed_in", "candidate", "M31", ""),
        ("client.device_checked", "candidate", "M31", ""),
        ("attempt.time_extended", "account", "", "thời gian mất do sự cố T+18:40 → T+21:30"),
        ("attempt.ended", "candidate", "M31", ""),
        ("client.revoked_request_refused", "system", "M12", ""),
    ]
    if not variation.get("extra_time", True):
        expected = [entry for entry in expected if entry[0] != "attempt.time_extended"]

    remaining = iter(story)
    assert [entry for entry in expected if entry not in remaining] == []
    assert [event["sequence"] for event in state["events"]] == list(
        range(1, len(state["events"]) + 1)
    )
    assert state["event_chain_problems"] == []
    assert state["log_changes_not_refused"] == []
    # The invigilator reads the same story on the page.
    page = html.unescape(seen.history_page)
    for text in ("M12", "M31", "Phạm Giám Thị", "mất điện máy M12", "Từ chối yêu cầu", "nộp bài"):
        assert text in page


# --- 4.4, condition 7 -----------------------------------------------------------------------


def test_central_holds_each_result_exactly_once(seen):
    submission = _submission(seen.node_at_the_end)

    of_the_candidate = [
        line for line in seen.central_results if submission["public_id"] in line
    ]
    assert len(of_the_candidate) == 1
    assert len(seen.central_results) == 2
    assert "matched: 2, missing: 0, conflicting: 0, only on Central: 0" in seen.reconciliation
    assert "OK: the dossier and Central agree" in seen.reconciliation


# --- 4.4, condition 8 -----------------------------------------------------------------------


def test_paper_answers_and_score_can_be_rebuilt_from_the_dossier_alone(seen):
    # Read here, in a process that has no access to the Node's database.
    dossier = read_dossier(seen.dossier)
    verification = verify_dossier(
        dossier, trusted_public_key=signing_public_key_from_pem(seen.dossier_public_key)
    )
    rebuilt = rebuild_candidate(dossier, "HS-017")
    submission = _submission(seen.node_at_the_end)
    questions = [question for section in rebuilt["paper"] for question in section["questions"]]
    given = {
        question["question_public_id"]: question["answer"]["selected_option_id"]
        for question in questions
    }

    assert (verification.problems, verification.trusted) == ((), True)
    assert "OK: nothing wrong was found" in seen.dossier_verification
    assert [
        (question["question_public_id"], [choice["id"] for choice in question["choices"]])
        for question in questions
    ] == seen.paper_on_m12.questions
    assert rebuilt["submission"]["content_hash"] == submission["content_hash"]
    assert {q: {"selected_option_id": c} for q, c in given.items()} == submission["answers"]
    # 20 answers, one of them wrong, half a point each.
    wrong = [number for number, question in enumerate(questions, 1) if not question["correct"]]
    assert wrong == [WRONG_QUESTION_NUMBER]
    assert {q for q, c in given.items() if seen.answer_key[q] == c} == {
        question["question_public_id"] for question in questions if question["correct"]
    }
    assert float(rebuilt["score"]) == 9.5
    assert [float(score) for score in submission["scores"]] == [9.5]
    # The choice that never left M12 is nowhere: question 15 was answered anew.
    lost_question, lost_choice = seen.lost_choice
    assert given[lost_question] != lost_choice


def test_no_page_of_the_candidate_holds_the_answer_key(seen):
    for page in (seen.paper_on_m12, seen.paper_on_m31):
        assert "correct" not in page.text
