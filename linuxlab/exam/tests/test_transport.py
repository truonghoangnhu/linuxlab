"""Phase 2 backlog E11, part 3 (ADR-019 point 6; requirement R17): on a
Node every exam route answers only a request that arrived over TLS, and
the cookies of an exam page are never sent in the clear.
"""

import uuid

import pytest
from django.conf import settings as django_settings
from django.http import HttpResponse
from django.test import Client, RequestFactory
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
from linuxlab.core.health import healthz
from linuxlab.exam import urls as exam_urls
from linuxlab.exam.access import issue_access_codes
from linuxlab.exam.models import ExamEvent, ExamWorkstation
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    import_roster,
    open_session,
)
from linuxlab.exam.staff import issue_staff_code
from linuxlab.exam.transport import ExamTransportMiddleware
from linuxlab.exam.views import CheckInView
from linuxlab.exam.workstations import WORKSTATION_COOKIE
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
ROSTER = "candidate_number,display_name\n001,Nguyễn Văn An\n"
TRANSPORT = "linuxlab.exam.transport.ExamTransportMiddleware"
ROUTE_NAMES = sorted(pattern.name for pattern in exam_urls.urlpatterns)


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def plain(register_machine):
    """The registered machine M02, talking plain HTTP."""
    machine = register_machine(Client(), "M02")
    machine.plain_http = True
    return machine


@pytest.fixture
def opened():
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
    exam_version = freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )
    teacher = Account.objects.create_user(username="giao-vien")
    assign_role(account=teacher, role=Role.INSTRUCTOR, context=None)
    invigilator = Account.objects.create_user(username="giam-thi")
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    ((_, code),) = issue_access_codes(session, actor=teacher)
    staff_code = issue_staff_code(session, invigilator, actor=teacher)
    open_session(session, actor=invigilator)
    session.candidate_code = code
    session.invigilator = invigilator
    session.staff_code = staff_code
    return session


def _url(name, session_public_id=None):
    arguments = {}
    if name != "exam-unlock":
        arguments["session_public_id"] = session_public_id or uuid.uuid4()
    if name == "exam-invigilate-history":
        arguments["candidate_public_id"] = uuid.uuid4()
    return reverse(name, kwargs=arguments)


def _sign_in(client, session):
    return client.post(
        _url("exam-check-in", session.public_id),
        {"candidate_number": "001", "access_code": session.candidate_code},
    )


# --- a request that did not arrive over TLS is refused ------------------------------------------


@pytest.mark.parametrize("name", ROUTE_NAMES)
@pytest.mark.parametrize("method", ["get", "post"])
def test_no_exam_route_answers_plain_http(plain, name, method):
    response = getattr(plain, method)(_url(name))

    assert response.status_code == 403
    assert "HTTPS" in response.content.decode()


def test_every_exam_route_is_known_to_this_test():
    assert len(ROUTE_NAMES) == len(set(ROUTE_NAMES)) >= 14
    assert all(
        pattern.callback.__module__.startswith("linuxlab.exam.")
        for pattern in exam_urls.urlpatterns
    )


def test_a_candidate_cannot_sign_in_over_plain_http(plain, opened):
    response = _sign_in(plain, opened)

    assert response.status_code == 403
    assert "sessionid" not in response.cookies
    assert not ExamEvent.objects.filter(session=opened, action="candidate.signed_in").exists()
    assert not ExamEvent.objects.filter(
        session=opened, action="candidate.sign_in_refused"
    ).exists()


def test_the_refusal_says_what_to_do_in_the_candidates_language(plain, opened):
    response = plain.get(_url("exam-check-in", opened.public_id))

    assert response.status_code == 403
    assert "https://" in response.content.decode()
    assert response["Content-Type"].startswith("text/plain")
    assert "utf-8" in response["Content-Type"].lower()


def test_the_same_request_over_tls_is_answered(client, opened):
    assert client.get(_url("exam-check-in", opened.public_id)).status_code == 200
    assert _sign_in(client, opened).status_code == 303
    assert client.get(_url("exam-unlock")).status_code == 200


def test_where_exams_are_not_conducted_the_profile_answers_first(plain, client, opened, settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    for browser in (plain, client):
        response = browser.get(_url("exam-check-in", opened.public_id))
        assert response.status_code == 403
        assert "not conducted" in response.content.decode()


def test_other_routes_still_answer_plain_http(plain):
    assert plain.get("/healthz").status_code == 200


# --- cookies of an exam page are never sent in the clear ------------------------------------------


def _is_protected(cookie):
    return bool(cookie["secure"]) and bool(cookie["httponly"]) and cookie["samesite"] in {
        "Lax",
        "Strict",
    }


def test_the_sign_in_cookie_is_secure_http_only_and_same_site(client, opened):
    response = _sign_in(client, opened)

    assert _is_protected(response.cookies["sessionid"])


def test_the_form_token_cookie_is_secure_http_only_and_same_site(client, opened):
    response = client.get(_url("exam-check-in", opened.public_id))

    assert _is_protected(response.cookies["csrftoken"])


def test_the_workstation_cookie_is_secure_http_only_and_same_site(opened):
    machine = Client()
    machine.post(
        _url("exam-staff-sign-in", opened.public_id),
        {"account": str(opened.invigilator.public_id), "access_code": opened.staff_code},
    )

    response = machine.post(_url("exam-workstation", opened.public_id), {"label": "M31"})

    assert ExamWorkstation.objects.filter(label="M31").exists()
    assert _is_protected(response.cookies[WORKSTATION_COOKIE])


def test_cookies_of_other_pages_are_left_as_they_were(client):
    response = client.get("/django-admin/login/")

    assert response.status_code == 200
    assert not response.cookies["csrftoken"]["secure"]
    assert not response.cookies["csrftoken"]["httponly"]


def _through_the_rule(view, **cookie):
    """One HTTPS request for `view`, whose answer sets a cookie "note"."""

    def get_response(request):
        response = HttpResponse("ok")
        response.set_cookie("note", "1", **cookie)
        return response

    rule = ExamTransportMiddleware(get_response)
    request = RequestFactory().get("/", secure=True)
    assert rule.process_view(request, view, (), {}) is None
    return rule(request).cookies["note"]


@pytest.mark.parametrize(
    ("given", "expected"),
    [({}, "Lax"), ({"samesite": "None"}, "Lax"), ({"samesite": "Strict"}, "Strict")],
)
def test_any_cookie_an_exam_page_sets_is_protected(given, expected):
    cookie = _through_the_rule(CheckInView.as_view(), **given)

    assert _is_protected(cookie)
    assert cookie["samesite"] == expected


def test_a_view_of_another_module_keeps_its_cookie_as_it_set_it():
    cookie = _through_the_rule(healthz)

    assert not cookie["secure"]
    assert not cookie["httponly"]


# --- where the rule sits ---------------------------------------------------------------------------


def test_the_rule_sits_outside_the_session_and_form_token_middleware():
    """It must see the cookies those two add on the way out, and refuse
    before either reads anything on the way in."""
    order = django_settings.MIDDLEWARE

    assert order.count(TRANSPORT) == 1
    assert order.index(TRANSPORT) < order.index(
        "django.contrib.sessions.middleware.SessionMiddleware"
    )
    assert order.index(TRANSPORT) < order.index("django.middleware.csrf.CsrfViewMiddleware")


def test_the_rule_is_part_of_every_profile():
    from linuxlab.settings import base, central, node

    for profile in (base, central, node):
        assert TRANSPORT in profile.MIDDLEWARE
