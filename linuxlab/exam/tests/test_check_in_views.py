"""Phase 2 backlog E5, the check-in page on a Node (ADR-018 point 2;
requirement R11): a candidate signs in on the session's own page; the
sign-in lives in the server-side session and dies with the exam session.
"""

import uuid

import pytest
from django.urls import reverse

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.access import issue_access_codes
from linuxlab.exam.models import ExamEvent
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    close_session,
    create_exam_session,
    import_roster,
    open_session,
)
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
ROSTER = "candidate_number,display_name,group_label\n001,Nguyễn Văn An,10A1\n002,Trần Thị Bình,10A1\n"


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def exam_version():
    registry = QuestionRegistry()
    registry.register(SingleChoiceProvider())
    for level in QUESTION_LEVELS:
        version = create_question_version(
            create_question(name="q"),
            "single_choice",
            {"prompt": "?", "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}]},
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


def _make_session(exam_version, invigilator, name):
    teacher, created = Account.objects.get_or_create(username="giao-vien")
    if created:
        assign_role(account=teacher, role=Role.INSTRUCTOR, context=None)
    session = create_exam_session(exam_version=exam_version, name=name, actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    issued = issue_access_codes(session, actor=teacher)
    return session, {candidate.candidate_number: code for candidate, code in issued}


@pytest.fixture
def planned(exam_version, invigilator):
    return _make_session(exam_version, invigilator, "Ca sáng 10A1")


@pytest.fixture
def opened(planned, invigilator):
    session, codes = planned
    open_session(session, actor=invigilator)
    return session, codes


def _check_in_url(session):
    return reverse("exam-check-in", kwargs={"session_public_id": session.public_id})


def _session_url(session):
    return reverse("exam-session", kwargs={"session_public_id": session.public_id})


def _sign_in(client, session, number, code):
    return client.post(_check_in_url(session), {"candidate_number": number, "access_code": code})


def test_the_check_in_page_asks_for_the_exam_number_and_the_access_code(client, opened):
    session, _ = opened

    response = client.get(_check_in_url(session))

    assert response.status_code == 200
    page = response.content.decode()
    assert "Ca sáng 10A1" in page
    assert 'name="candidate_number"' in page
    assert 'name="access_code"' in page
    assert "csrfmiddlewaretoken" in page
    # Nothing about the paper or the roster is on this page.
    assert "Nguyễn Văn An" not in page


def test_signing_in_leads_to_the_candidates_own_waiting_page(client, opened):
    session, codes = opened

    response = _sign_in(client, session, "001", codes["001"])

    assert response.status_code == 303
    assert response["Location"] == _session_url(session)
    page = client.get(_session_url(session))
    assert page.status_code == 200
    text = page.content.decode()
    assert "001" in text
    assert "Nguyễn Văn An" in text
    assert "10A1" in text
    # The access code is never shown back or kept in the session.
    assert codes["001"] not in text
    assert codes["001"] not in str(dict(client.session))
    assert ExamEvent.objects.filter(session=session, action="candidate.signed_in").count() == 1


def test_the_session_key_changes_at_sign_in(client, opened):
    session, codes = opened
    client.get(_check_in_url(session))
    client.session.save()
    before = client.session.session_key

    _sign_in(client, session, "001", codes["001"])

    assert client.session.session_key != before


def test_a_refused_sign_in_shows_the_form_again_without_saying_which_part_was_wrong(client, opened):
    session, codes = opened

    wrong_code = _sign_in(client, session, "001", "AAAAAAAA")
    unknown_number = _sign_in(client, session, "999", codes["001"])

    for response in (wrong_code, unknown_number):
        assert response.status_code == 200
        assert "Số báo danh hoặc mã truy cập không đúng" in response.content.decode()
        assert 'name="access_code"' in response.content.decode()
    assert wrong_code.content.decode().count("không đúng") == unknown_number.content.decode().count("không đúng")
    # Not signed in: the waiting page sends back to check-in.
    back = client.get(_session_url(session))
    assert (back.status_code, back["Location"]) == (302, _check_in_url(session))


def test_a_locked_candidate_is_told_to_ask_the_invigilator(client, opened, settings):
    settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES = 2
    session, codes = opened

    _sign_in(client, session, "001", "AAAAAAAA")
    locked = _sign_in(client, session, "001", "BBBBBBBB")
    still = _sign_in(client, session, "001", codes["001"])

    for response in (locked, still):
        assert response.status_code == 200
        assert "tạm khoá" in response.content.decode()
    assert client.get(_session_url(session)).status_code == 302


def test_before_the_session_is_opened_the_page_has_no_form_and_refuses_a_post(client, planned):
    session, codes = planned

    page = client.get(_check_in_url(session))
    posted = _sign_in(client, session, "001", codes["001"])

    for response in (page, posted):
        assert response.status_code == 200
        assert "chưa mở" in response.content.decode()
        assert 'name="access_code"' not in response.content.decode()
    assert client.get(_session_url(session)).status_code == 302


def test_a_sign_in_dies_when_the_session_is_closed(client, opened, invigilator):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    assert client.get(_session_url(session)).status_code == 200

    close_session(session, actor=invigilator)

    after = client.get(_session_url(session))
    assert (after.status_code, after["Location"]) == (302, _check_in_url(session))
    closed_page = client.get(_check_in_url(session))
    assert "đã đóng" in closed_page.content.decode()
    assert 'name="access_code"' not in closed_page.content.decode()
    assert _sign_in(client, session, "001", codes["001"]).status_code == 200
    assert client.get(_session_url(session)).status_code == 302


def test_a_sign_in_is_for_one_session_only(client, exam_version, opened, invigilator):
    session, codes = opened
    other, _ = _make_session(exam_version, invigilator, "Ca chiều 10A2")
    open_session(other, actor=invigilator)

    _sign_in(client, session, "001", codes["001"])

    assert client.get(_session_url(session)).status_code == 200
    # Signed in to session A is not signed in to session B, and A's code
    # does not open B.
    assert client.get(_session_url(other)).status_code == 302
    refused = _sign_in(client, other, "001", codes["001"])
    assert "không đúng" in refused.content.decode()
    assert client.get(_session_url(other)).status_code == 302


def test_an_unknown_session_is_not_found(client):
    unknown = uuid.uuid4()

    for name in ("exam-check-in", "exam-session"):
        url = reverse(name, kwargs={"session_public_id": unknown})
        assert client.get(url).status_code == 404


def test_the_pages_exist_only_where_exams_are_conducted(client, opened, settings):
    session, codes = opened
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    assert client.get(_check_in_url(session)).status_code == 403
    assert _sign_in(client, session, "001", codes["001"]).status_code == 403
    assert client.get(_session_url(session)).status_code == 403
    assert not ExamEvent.objects.filter(session=session, action="candidate.signed_in").exists()


def test_exams_are_conducted_on_a_node_and_not_on_central():
    from linuxlab.settings import base, central, node

    assert base.LINUXLAB_CAN_CONDUCT_EXAMS is False
    assert central.LINUXLAB_CAN_CONDUCT_EXAMS is False
    assert node.LINUXLAB_CAN_CONDUCT_EXAMS is True
