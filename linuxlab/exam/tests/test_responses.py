"""Phase 2 backlog E8 (ADR-017 point 5; requirements R18, R19): every
answer is saved on the Node the moment it is given, as a new row with a
sequence number and a running hash; "saved" is said only after the row is
stored; a save that is repeated or arrives late never replaces a newer
answer; and nothing is saved before the paper or after the time.
"""

import datetime
import json
import uuid

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.access import issue_access_codes, sign_in_candidate
from linuxlab.exam.attempts import get_attempt
from linuxlab.exam.clock import advance_clock, release_paper
from linuxlab.exam.invigilation import allow_move
from linuxlab.exam.models import ExamEvent, ExamResponse, ExamSession
from linuxlab.exam.responses import (
    GENESIS_HASH,
    SaveRefused,
    current_answers,
    save_response,
    verify_response_chain,
)
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    get_candidate,
    import_roster,
    open_session,
)
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
DURATION = datetime.timedelta(minutes=45)
ROSTER = "candidate_number,display_name\n001,Nguyễn Văn An\n002,Trần Thị Bình\n"


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def exam_version():
    registry = build_default_question_registry()
    for level in QUESTION_LEVELS:
        version = create_question_version(
            create_question(name="q"),
            "single_choice",
            {"prompt": f"Câu hỏi {level}?", "options": OPTIONS},
            {"correct_option_id": "a"},
            {"max_score": 1},
            classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": level},
        )
        publish_question_version(version, registry)
    blueprint = create_blueprint(
        name="m",
        subject="Tin học",
        grade="10",
        cells=[
            {"topic": "T", "level": level, "count": 1, "points_each": "2.5"}
            for level in QUESTION_LEVELS
        ],
    )
    return freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )


@pytest.fixture
def invigilator():
    return Account.objects.create_user(username="giam-thi")


@pytest.fixture
def opened(exam_version, invigilator):
    """An open session, paper not released; returns it and the plain
    access codes by exam number."""
    teacher = Account.objects.create_user(username="giao-vien")
    assign_role(account=teacher, role=Role.INSTRUCTOR, context=None)
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    issued = issue_access_codes(session, actor=teacher)
    open_session(session, actor=invigilator)
    return session, {candidate.candidate_number: code for candidate, code in issued}


@pytest.fixture
def running(opened, invigilator):
    """The session with both candidates signed in and the paper released."""
    session, codes = opened
    for number in ("001", "002"):
        sign_in_candidate(session, number, codes[number])
    release_paper(session, actor=invigilator)
    return session, codes


def _attempt(session, number="001"):
    return get_attempt(get_candidate(session, number))


def _questions(attempt):
    """The question public ids of the attempt, in the order of its variant."""
    return [
        item["question_public_id"]
        for section in attempt.variant["sections"]
        for item in section["items"]
    ]


def _pick(option):
    return {"selected_option_id": option}


def _save(attempt, question, option, **kwargs):
    return save_response(attempt, question, _pick(option), save_id=uuid.uuid4(), **kwargs)


def _rows(attempt):
    return list(ExamResponse.objects.filter(attempt=attempt).order_by("sequence"))


def _deadline(session):
    return ExamSession.objects.get(pk=session.pk).paper_released_at + DURATION


# --- R18: every answer is a stored row -----------------------------------------------------


def test_an_answer_is_stored_with_its_question_its_value_and_the_time_of_the_node(running):
    session, _ = running
    attempt = _attempt(session)
    question = _questions(attempt)[0]
    save_id = uuid.uuid4()
    before = timezone.now()

    response = save_response(attempt, question, _pick("b"), save_id=save_id)

    (row,) = _rows(attempt)
    assert row.pk == response.pk
    assert (row.sequence, str(row.question_public_id), row.value) == (1, question, _pick("b"))
    assert row.save_id == save_id
    assert before <= row.received_at <= timezone.now()
    assert current_answers(attempt) == {question: _pick("b")}


def test_saves_of_an_attempt_are_numbered_from_1_without_gaps(running):
    session, _ = running
    first, second = _attempt(session, "001"), _attempt(session, "002")
    questions = _questions(first)

    for question in questions[:3]:
        _save(first, question, "a")
    _save(second, _questions(second)[0], "c")

    assert [row.sequence for row in _rows(first)] == [1, 2, 3]
    assert [row.sequence for row in _rows(second)] == [1]


def test_the_current_answer_is_the_latest_save_and_the_earlier_ones_are_kept(running):
    session, _ = running
    attempt = _attempt(session)
    one, two = _questions(attempt)[:2]

    _save(attempt, one, "a")
    _save(attempt, two, "d")
    _save(attempt, one, "c")

    assert current_answers(attempt) == {one: _pick("c"), two: _pick("d")}
    assert [(str(row.question_public_id), row.value) for row in _rows(attempt)] == [
        (one, _pick("a")),
        (two, _pick("d")),
        (one, _pick("c")),
    ]


def test_saves_are_not_written_to_the_event_log_of_the_session(running):
    session, _ = running
    attempt = _attempt(session)
    before = ExamEvent.objects.filter(session=session).count()

    _save(attempt, _questions(attempt)[0], "a")

    assert ExamEvent.objects.filter(session=session).count() == before


# --- the running hash ---------------------------------------------------------------------


def test_each_save_holds_the_hash_of_the_one_before_it(running):
    session, _ = running
    attempt = _attempt(session)
    for question in _questions(attempt)[:3]:
        _save(attempt, question, "b")

    rows = _rows(attempt)

    assert rows[0].previous_hash == GENESIS_HASH
    assert [row.previous_hash for row in rows[1:]] == [row.chain_hash for row in rows[:-1]]
    assert len({row.chain_hash for row in rows}) == 3
    assert all(len(row.chain_hash) == 64 for row in rows)
    assert verify_response_chain(attempt) == []


def _raw(sql, params):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def test_an_answer_changed_outside_the_save_path_shows_in_the_chain(running):
    session, _ = running
    attempt = _attempt(session)
    for question in _questions(attempt)[:3]:
        _save(attempt, question, "b")
    second = _rows(attempt)[1]

    _raw(
        "UPDATE exam_examresponse SET value = %s WHERE id = %s",
        [json.dumps(_pick("a")), second.pk],
    )

    assert verify_response_chain(attempt) == [
        {"sequence": 2, "problem": "the save's hash does not match its content"}
    ]


def test_a_save_removed_from_the_middle_shows_in_the_chain(running):
    session, _ = running
    attempt = _attempt(session)
    for question in _questions(attempt)[:3]:
        _save(attempt, question, "b")

    _raw("DELETE FROM exam_examresponse WHERE id = %s", [_rows(attempt)[1].pk])

    problems = verify_response_chain(attempt)
    assert problems[0] == {"sequence": 3, "problem": "saves 2 to 2 are missing"}


def test_a_save_cannot_be_changed_or_deleted_or_created_by_ordinary_code(running):
    session, _ = running
    attempt = _attempt(session)
    row = _save(attempt, _questions(attempt)[0], "a")

    row.value = _pick("b")
    with pytest.raises(ValueError, match="append-only"):
        row.save()
    with pytest.raises(ValueError, match="append-only"):
        row.delete()
    with pytest.raises(ValueError, match="append-only"):
        ExamResponse.objects.filter(pk=row.pk).update(value=_pick("b"))
    with pytest.raises(ValueError, match="append-only"):
        ExamResponse.objects.filter(pk=row.pk).delete()
    with pytest.raises(ValueError, match="save_response"):
        ExamResponse.objects.bulk_create([ExamResponse(attempt=attempt, sequence=9)])
    with pytest.raises(ValueError, match="save_response"):
        ExamResponse(attempt=attempt, sequence=9).save()

    assert current_answers(attempt) == {str(row.question_public_id): _pick("a")}


# --- R19: a repeated or late save never replaces a newer answer -----------------------------


def test_the_same_save_sent_twice_is_stored_once(running):
    session, _ = running
    attempt = _attempt(session)
    question = _questions(attempt)[0]
    save_id = uuid.uuid4()

    first = save_response(attempt, question, _pick("b"), save_id=save_id)
    again = save_response(attempt, question, _pick("b"), save_id=save_id)

    assert again.pk == first.pk
    assert len(_rows(attempt)) == 1


def test_an_old_save_that_arrives_again_does_not_replace_the_newer_answer(running):
    session, _ = running
    attempt = _attempt(session)
    question = _questions(attempt)[0]
    old_id = uuid.uuid4()
    save_response(attempt, question, _pick("a"), save_id=old_id)
    _save(attempt, question, "b")

    late = save_response(attempt, question, _pick("a"), save_id=old_id)

    assert late.sequence == 1
    assert current_answers(attempt) == {question: _pick("b")}
    assert len(_rows(attempt)) == 2


def test_a_save_id_cannot_be_used_for_another_answer(running):
    session, _ = running
    attempt = _attempt(session)
    one, two = _questions(attempt)[:2]
    save_id = uuid.uuid4()
    save_response(attempt, one, _pick("a"), save_id=save_id)

    for question, option in ((one, "b"), (two, "a")):
        with pytest.raises(SaveRefused) as refused:
            save_response(attempt, question, _pick(option), save_id=save_id)
        assert refused.value.reason == "conflict"

    assert len(_rows(attempt)) == 1


def test_a_save_that_was_stored_is_still_confirmed_after_the_time_is_up(running):
    session, _ = running
    attempt = _attempt(session)
    question = _questions(attempt)[0]
    save_id = uuid.uuid4()
    first = save_response(attempt, question, _pick("b"), save_id=save_id)
    advance_clock(session, now=_deadline(session))

    again = save_response(_attempt(session), question, _pick("b"), save_id=save_id)

    assert again.pk == first.pk


# --- nothing is saved before the paper, after the time, or outside the paper ----------------


def _refused(attempt, question, value, **kwargs):
    with pytest.raises(SaveRefused) as refused:
        save_response(attempt, question, value, save_id=uuid.uuid4(), **kwargs)
    return refused.value.reason


def test_nothing_is_saved_before_the_paper_is_released(opened):
    session, codes = opened
    sign_in_candidate(session, "001", codes["001"])
    attempt = _attempt(session)

    assert _refused(attempt, _questions(attempt)[0], _pick("a")) == "not_in_progress"
    assert _rows(attempt) == []


def test_a_save_that_arrives_after_the_deadline_is_refused(running):
    session, _ = running
    attempt = _attempt(session)
    question = _questions(attempt)[0]
    deadline = _deadline(session)

    _save(attempt, question, "a", now=deadline - datetime.timedelta(seconds=1))
    # The clock has not been advanced: the attempt still reads "in
    # progress", and the save is refused all the same.
    assert _refused(attempt, question, _pick("b"), now=deadline) == "time_up"

    advance_clock(session, now=deadline)
    assert _refused(_attempt(session), question, _pick("b")) == "not_in_progress"
    assert current_answers(attempt) == {question: _pick("a")}


def test_only_a_question_of_the_candidates_own_paper_is_answered(running):
    session, _ = running
    attempt = _attempt(session)
    foreign = create_question(name="khác")

    assert _refused(attempt, str(foreign.public_id), _pick("a")) == "unknown_question"
    assert _refused(attempt, "not-a-uuid", _pick("a")) == "unknown_question"
    assert _rows(attempt) == []


@pytest.mark.parametrize(
    "value",
    [None, "a", {}, {"selected_option_id": "z"}, {"selected_option_id": "a", "correct": True}],
)
def test_a_malformed_answer_is_refused(running, value):
    session, _ = running
    attempt = _attempt(session)

    assert _refused(attempt, _questions(attempt)[0], value) == "invalid"
    assert _rows(attempt) == []


def test_a_save_needs_a_save_id(running):
    session, _ = running
    attempt = _attempt(session)

    for save_id in (None, "", "abc"):
        with pytest.raises(SaveRefused) as refused:
            save_response(attempt, _questions(attempt)[0], _pick("a"), save_id=save_id)
        assert refused.value.reason == "invalid"


def test_a_save_id_may_be_given_as_text(running):
    session, _ = running
    attempt = _attempt(session)
    save_id = uuid.uuid4()

    row = save_response(attempt, _questions(attempt)[0], _pick("a"), save_id=str(save_id))

    assert row.save_id == save_id


# --- the page and the save endpoint ----------------------------------------------------------


def _session_url(session):
    return reverse("exam-session", kwargs={"session_public_id": session.public_id})


def _responses_url(session):
    return reverse("exam-session-responses", kwargs={"session_public_id": session.public_id})


def _sign_in(client, session, number, code):
    url = reverse("exam-check-in", kwargs={"session_public_id": session.public_id})
    return client.post(url, {"candidate_number": number, "access_code": code})


def _post(client, session, question, option, save_id=None):
    body = {
        "question_public_id": question,
        "value": _pick(option),
        "save_id": str(save_id or uuid.uuid4()),
    }
    return client.post(_responses_url(session), json.dumps(body), content_type="application/json")


@pytest.fixture
def at_work(client, opened, invigilator):
    """A browser signed in as 001, with the paper released."""
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)
    return session, codes


def test_the_node_says_saved_only_with_the_row_stored(client, at_work):
    session, _ = at_work
    attempt = _attempt(session)
    question = _questions(attempt)[0]

    response = _post(client, session, question, "b")

    assert response.status_code == 200
    assert response.json() == {"saved": True, "sequence": 1, "question_public_id": question}
    assert "no-store" in response["Cache-Control"]
    assert current_answers(attempt) == {question: _pick("b")}


def test_the_paper_has_a_choice_to_tick_for_every_option_and_no_key(client, at_work):
    session, _ = at_work
    attempt = _attempt(session)

    page = client.get(_session_url(session)).content.decode()

    for question in _questions(attempt):
        for option in "abcd":
            assert f'type="radio" name="{question}" value="{option}"' in page
    assert " checked" not in page
    assert _responses_url(session) in page
    assert "csrfmiddlewaretoken" in page
    for forbidden in ("correct_option_id", "answer_key", "max_score"):
        assert forbidden not in page


def test_saved_answers_are_on_the_page_again_after_a_reload_or_on_another_machine(
    client, at_work, invigilator, register_machine
):
    session, codes = at_work
    attempt = _attempt(session)
    one, two = _questions(attempt)[:2]
    _post(client, session, one, "a")
    _post(client, session, two, "d")
    _post(client, session, one, "c")

    def shows_the_answers(browser):
        page = browser.get(_session_url(session)).content.decode()
        return (
            f'name="{one}" value="c" checked' in page
            and f'name="{two}" value="d" checked' in page
            and page.count(" checked") == 2
        )

    assert shows_the_answers(client)  # a reload
    # Another machine, once the invigilator has allowed the move (E10).
    other_machine = register_machine(client.__class__(), "M31")
    allow_move(get_candidate(session, "001"), actor=invigilator, reason="Máy M12 hỏng")
    _sign_in(other_machine, session, "001", codes["001"])
    assert shows_the_answers(other_machine)


def test_a_repeated_request_gets_the_same_answer_and_stores_nothing_new(client, at_work):
    session, _ = at_work
    attempt = _attempt(session)
    question = _questions(attempt)[0]
    save_id = uuid.uuid4()

    first = _post(client, session, question, "b", save_id)
    again = _post(client, session, question, "b", save_id)

    assert first.json() == again.json()
    assert len(_rows(attempt)) == 1


def test_a_save_before_the_paper_or_after_the_time_is_answered_not_saved(
    client, opened, invigilator
):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    attempt = _attempt(session)
    question = _questions(attempt)[0]

    early = _post(client, session, question, "a")
    release_paper(session, actor=invigilator)
    advance_clock(session, now=_deadline(session))
    late = _post(client, session, question, "a")

    for response in (early, late):
        assert response.status_code == 409
        assert response.json() == {"saved": False, "reason": "not_in_progress"}
    assert _rows(attempt) == []


def test_a_request_that_cannot_be_a_save_is_refused(client, at_work):
    session, _ = at_work
    attempt = _attempt(session)
    question = _questions(attempt)[0]
    url = _responses_url(session)

    not_json = client.post(url, "selected=a", content_type="application/json")
    not_an_object = client.post(url, "[1]", content_type="application/json")
    unknown_question = _post(client, session, str(uuid.uuid4()), "a")
    unknown_option = _post(client, session, question, "z")

    for response in (not_json, not_an_object, unknown_question, unknown_option):
        assert response.status_code == 400
        assert response.json()["saved"] is False
    assert unknown_question.json()["reason"] == "unknown_question"
    assert unknown_option.json()["reason"] == "invalid"
    assert _rows(attempt) == []


def test_saving_is_only_for_a_signed_in_candidate_on_a_node(client, opened, invigilator, settings):
    session, codes = opened
    stranger = client.__class__()
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)
    question = _questions(_attempt(session))[0]

    assert _post(stranger, session, question, "a").status_code == 403
    assert client.get(_responses_url(session)).status_code == 405

    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False
    assert _post(client, session, question, "a").status_code == 403
    assert _rows(_attempt(session)) == []
