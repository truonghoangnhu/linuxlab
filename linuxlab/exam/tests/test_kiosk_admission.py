"""Phase 2 backlog E19 (ADR-020 points 4 to 6; requirement R31): a
session planned at the kiosk level takes a candidate only from a machine
that presents its own valid kiosk credential, never falls back to the
supervised level, and a graded session stays refused at every level."""

import json
import uuid

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from linuxlab.exam.access import SignInRefused, sign_in_candidate
from linuxlab.exam.board import candidate_history
from linuxlab.exam.clock import release_paper
from linuxlab.exam.conditions import SessionConditionsError, conditions_problem
from linuxlab.exam.dossier import export_session_dossier
from linuxlab.exam.dossier_reader import read_dossier, verify_dossier
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.invigilation import allow_move
from linuxlab.exam.kiosk import (
    KioskRefused,
    Presented,
    issue_credential,
    revoke_credential,
)
from linuxlab.exam.models import (
    ExamAttempt,
    ExamEvent,
    ExamKioskCredential,
    ExamResponse,
    ExamSession,
    ExamSubmission,
)
from linuxlab.exam.responses import current_answers
from linuxlab.exam.sessions import (
    SessionStateError,
    create_exam_session,
    get_candidate,
    open_session,
)
from linuxlab.exam.staff import issue_staff_code
from linuxlab.exam.staff_views import _ACTION_LABELS, STAFF_SESSION_KEY, _note
from linuxlab.exam.tests._dossier_world import (
    NODE_ID,
    World,
    make_paper,
    make_teacher,
    new_signing_key,
    private_pem,
)
from linuxlab.exam.tests._kiosk_world import install_key_files, make_request, through_proxy

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def node(settings, tmp_path, monkeypatch):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    directory = tmp_path / "keys"
    directory.mkdir()
    return install_key_files(directory, monkeypatch)


@pytest.fixture
def world():
    return World(protection_level="kiosk")


@pytest.fixture
def opened(world):
    open_session(world.session, actor=world.invigilator)
    return world


def _credential(label):
    return issue_credential(make_request(label))[0]


@pytest.fixture
def m01(client):
    """The registered machine M01 with its own credential."""
    return through_proxy(client, _credential("M01").fingerprint)


def _url(name, world, **kwargs):
    return reverse(name, kwargs={"session_public_id": world.session.public_id, **kwargs})


def _sign_in(client, world, number="001"):
    return client.post(
        _url("exam-check-in", world),
        {"candidate_number": number, "access_code": world.codes[number]},
    )


def _refusals(world):
    return [
        (event.workstation, event.details)
        for event in ExamEvent.objects.filter(
            session=world.session, action="kiosk.refused"
        ).order_by("sequence")
    ]


# --- the four pairs of ADR-020 --------------------------------------------------------------


def test_mock_supervised_is_run():
    assert conditions_problem("mock", "supervised") is None


def test_mock_kiosk_is_run():
    assert conditions_problem("mock", "kiosk") is None


def test_graded_supervised_is_refused():
    assert "ADR-020 point 5" in conditions_problem("graded", "supervised")


def test_graded_kiosk_is_refused_until_an_adr_says_otherwise():
    problem = conditions_problem("graded", "kiosk")
    assert "ADR-020 point 5" in problem
    assert "later ADR" in problem


@pytest.mark.parametrize("level", ["supervised", "kiosk"])
def test_a_graded_session_is_neither_planned_nor_opened(world, level):
    with pytest.raises(SessionConditionsError):
        create_exam_session(
            exam_version=make_paper()[0],
            name="Lấy điểm",
            actor=make_teacher("khac"),
            purpose="graded",
            protection_level=level,
        )
    ExamSession.objects.filter(pk=world.session.pk).update(purpose="graded", protection_level=level)
    with pytest.raises(SessionConditionsError):
        open_session(world.session, actor=world.invigilator)
    assert ExamSession.objects.get(pk=world.session.pk).state == "planned"


# --- opening --------------------------------------------------------------------------------


def test_a_kiosk_session_opens_and_keeps_its_level(opened):
    stored = ExamSession.objects.get(pk=opened.session.pk)
    assert (stored.state, stored.purpose, stored.protection_level) == ("open", "mock", "kiosk")


def test_a_kiosk_session_does_not_open_on_a_node_that_cannot_verify(world, node):
    (node / "kiosk-proxy.token").unlink()

    with pytest.raises(SessionStateError, match="kiosk"):
        open_session(world.session, actor=world.invigilator)

    stored = ExamSession.objects.get(pk=world.session.pk)
    assert (stored.state, stored.protection_level) == ("planned", "kiosk")


def test_the_invigilator_is_told_that_the_node_cannot_verify(world, node, client):
    (node / "kiosk-proxy.token").unlink()
    session = client.session
    session[STAFF_SESSION_KEY] = {
        "session": str(world.session.public_id),
        "account": str(world.invigilator.public_id),
    }
    session.save()
    issue_staff_code(world.session, world.invigilator, actor=world.teacher)

    page = client.post(_url("exam-invigilate-command", world), {"command": "open"}, follow=True)

    assert "chưa cấu hình" in page.content.decode()


def test_a_supervised_session_opens_without_any_kiosk_configuration(node):
    (node / "kiosk-proxy.token").unlink()
    world = World()
    assert open_session(world.session, actor=world.invigilator).state == "open"


# --- signing in -----------------------------------------------------------------------------


def test_a_machine_with_its_own_credential_signs_a_candidate_in(opened, m01):
    response = _sign_in(m01, opened)

    assert response.status_code == 303
    event = ExamEvent.objects.get(session=opened.session, action="candidate.signed_in")
    credential = ExamKioskCredential.objects.get()
    assert event.workstation == "M01"
    assert event.details == {"kiosk_credential": str(credential.public_id)}
    assert credential.fingerprint not in json.dumps(event.details)
    assert m01.get(_url("exam-session", opened)).status_code == 200


def _registered_without_credential(client):
    return through_proxy(client)


def _unknown(client):
    return through_proxy(client, "f" * 64)


def _of_another_machine(client):
    return through_proxy(client, _credential("M02").fingerprint)


def _revoked(client):
    credential = _credential("M01")
    revoke_credential("M01", reason="mất máy")
    return through_proxy(client, credential.fingerprint)


def _expired(client):
    credential = _credential("M01")
    ExamKioskCredential.objects.update(not_after=timezone.now())
    return through_proxy(client, credential.fingerprint)


def _past_the_proxy(client):
    return through_proxy(client, _credential("M01").fingerprint, token="guessed")


@pytest.mark.parametrize(
    ("machine", "reason", "category"),
    [
        (_registered_without_credential, "credential_missing", "credential"),
        (_unknown, "credential_unknown", "credential"),
        (_of_another_machine, "credential_other_workstation", "credential"),
        (_revoked, "credential_revoked", "credential"),
        (_expired, "credential_expired", "credential"),
        (_past_the_proxy, "proxy_not_trusted", "configuration"),
    ],
)
def test_a_machine_that_does_not_meet_the_level_signs_nobody_in(
    opened, client, machine, reason, category
):
    machine(client)

    response = _sign_in(client, opened)

    assert response.status_code == (503 if category == "configuration" else 403)
    assert "chế độ thi" in response.content.decode()
    assert _refusals(opened) == [
        ("M01", {"request": "sign_in", "reason": reason, "category": category})
    ]
    assert not ExamAttempt.objects.exists()
    assert get_candidate(opened.session, "001").active_client is None
    # Never a step down to the supervised level.
    assert ExamSession.objects.get(pk=opened.session.pk).protection_level == "kiosk"
    assert client.get(_url("exam-session", opened)).status_code == 302
    assert verify_event_chain(opened.session) == []


def test_a_machine_that_was_not_registered_signs_nobody_in(opened, client):
    client.cookies.clear()
    through_proxy(client, _credential("M01").fingerprint)

    response = _sign_in(client, opened)

    assert "chưa được đăng ký" in response.content.decode()
    # In the kiosk there is no address bar: the staff need a way there.
    assert _url("exam-workstation", opened) in response.content.decode()
    assert not ExamAttempt.objects.exists()


def test_a_machine_learns_what_is_wrong_with_its_credential_before_it_is_registered(
    opened, client
):
    # What the workstation's precheck relies on: it presents the
    # credential, and has no registration of its own to show.
    client.cookies.clear()
    credential = _credential("M01")
    through_proxy(client, credential.fingerprint)
    assert client.get(_url("exam-check-in", opened)).status_code == 200

    revoke_credential("M01", reason="mất máy")

    page = client.get(_url("exam-check-in", opened))
    assert page.status_code == 403
    assert "đã bị thu hồi" in page.content.decode()


def test_the_refusal_says_nothing_about_the_access_code_and_does_not_count_it(opened, client):
    through_proxy(client)
    url = _url("exam-check-in", opened)

    right = _sign_in(client, opened)
    wrong = client.post(url, {"candidate_number": "001", "access_code": "WRONG234"})

    assert right.status_code == wrong.status_code == 403
    assert get_candidate(opened.session, "001").failed_sign_ins == 0
    # The same machine for the same reason: written down once.
    assert len(_refusals(opened)) == 1


def test_the_check_in_page_says_what_is_missing_before_anyone_types(opened, client):
    through_proxy(client)
    page = client.get(_url("exam-check-in", opened))
    assert page.status_code == 403
    assert 'name="access_code"' not in page.content.decode()
    assert _refusals(opened) == []


def test_the_service_itself_refuses_when_its_caller_brings_no_credential(opened):
    with pytest.raises(KioskRefused) as refused:
        sign_in_candidate(opened.session, "001", opened.codes["001"], workstation="M01")
    assert refused.value.reason == "credential_missing"
    with pytest.raises(KioskRefused) as refused:
        sign_in_candidate(
            opened.session, "001", opened.codes["001"], kiosk=Presented(_credential("M01").fingerprint)
        )
    assert refused.value.reason == "not_registered"


def test_a_stored_level_nobody_knows_is_held_to_the_kiosk_rule(opened, client):
    ExamSession.objects.filter(pk=opened.session.pk).update(protection_level="none")
    through_proxy(client)
    assert _sign_in(client, opened).status_code == 403


def test_a_wrong_code_on_a_good_machine_is_still_a_wrong_code(opened, m01):
    with pytest.raises(SignInRefused):
        sign_in_candidate(
            opened.session,
            "001",
            "WRONG234",
            workstation="M01",
            kiosk=Presented(ExamKioskCredential.objects.get().fingerprint),
        )


def test_a_supervised_session_asks_for_no_credential(client):
    world = World()
    open_session(world.session, actor=world.invigilator)

    assert _sign_in(client, world).status_code == 303

    event = ExamEvent.objects.get(session=world.session, action="candidate.signed_in")
    assert event.details == {}
    assert client.get(_url("exam-session", world)).status_code == 200


# --- while the paper is out -----------------------------------------------------------------


def _save(client, world, option="a", question=None):
    return client.post(
        _url("exam-session-responses", world),
        json.dumps(
            {
                "question_public_id": question or next(iter(world.key)),
                "value": {"selected_option_id": option},
                "save_id": str(uuid.uuid4()),
            }
        ),
        content_type="application/json",
    )


@pytest.fixture
def working(opened, m01):
    """001 is at M01 with the paper out and one answer saved."""
    assert _sign_in(m01, opened).status_code == 303
    release_paper(opened.session, actor=opened.invigilator)
    assert _save(m01, opened).status_code == 200
    return opened


def test_a_credential_revoked_in_mid_exam_stops_the_machine_and_keeps_the_answers(working, m01):
    before = current_answers(working.attempt("001"))
    revoke_credential("M01", reason="máy bị tráo")

    assert _save(m01, working, "b").status_code == 403
    assert _save(m01, working, "b").status_code == 403
    assert m01.get(_url("exam-session-status", working)).status_code == 403
    assert m01.post(_url("exam-session-hand-in", working)).status_code == 403
    page = m01.get(_url("exam-session", working))
    assert page.status_code == 302

    # Once, not once per request.
    assert _refusals(working) == [
        ("M01", {"request": "save", "reason": "credential_revoked", "category": "credential"})
    ]
    attempt = working.attempt("001")
    assert current_answers(attempt) == before
    assert attempt.state == ExamAttempt.State.IN_PROGRESS
    assert not ExamSubmission.objects.exists()


def test_a_session_cookie_carried_to_a_browser_outside_the_kiosk_is_worth_nothing(working, m01):
    through_proxy(m01)
    assert _save(m01, working, "b").status_code == 403
    assert m01.get(_url("exam-session", working)).status_code == 302
    assert _refusals(working)[0][1]["reason"] == "credential_missing"


def test_while_the_node_cannot_verify_the_page_keeps_its_answers_and_goes_on_after(
    working, m01, node
):
    # 503 and not 403: the exam page then keeps what is not saved yet and
    # asks again, instead of loading itself anew.
    token = (node / "kiosk-proxy.token").read_text()
    (node / "kiosk-proxy.token").unlink()
    assert _save(m01, working, "b").status_code == 503
    assert m01.get(_url("exam-session-status", working)).status_code == 503
    assert m01.get(_url("exam-session", working)).status_code == 503
    assert ExamResponse.objects.count() == 1
    assert _refusals(working)[0][1]["category"] == "configuration"

    (node / "kiosk-proxy.token").write_text(token)
    assert _save(m01, working, "b").status_code == 200
    assert ExamResponse.objects.count() == 2
    # Refused again later is a new occurrence.
    (node / "kiosk-proxy.token").unlink()
    assert _save(m01, working, "b").status_code == 503
    assert len(_refusals(working)) == 2


# --- the spare machine ----------------------------------------------------------------------


def test_a_spare_machine_has_to_meet_the_level_itself(working, m01, register_machine):
    attempt = working.attempt("001")
    candidate = get_candidate(working.session, "001")
    allow_move(candidate, actor=working.invigilator, reason="mất điện")

    unprepared = through_proxy(register_machine(Client(), "M30"))
    assert _sign_in(unprepared, working).status_code == 403
    # The refusal used up nothing.
    spare = register_machine(Client(), "M31")
    through_proxy(spare, _credential("M31").fingerprint)
    assert _sign_in(spare, working).status_code == 303

    assert ExamAttempt.objects.get(candidate=candidate).pk == attempt.pk
    resumed = working.attempt("001")
    assert (resumed.variant, resumed.deadline) == (attempt.variant, attempt.deadline)
    assert len(current_answers(resumed)) == 1
    assert _save(m01, working, "c").status_code == 403


def test_the_invigilator_reads_the_refusal_in_the_candidates_history(working, m01):
    revoke_credential("M01", reason="máy bị tráo")
    _save(m01, working)

    (entry,) = [
        entry
        for entry in candidate_history(
            working.session, get_candidate(working.session, "001"), actor=working.invigilator
        )
        if entry["action"] == "kiosk.refused"
    ]
    assert "chế độ thi" in _ACTION_LABELS["kiosk.refused"]
    assert "thu hồi" in _note(entry)


# --- the dossier ----------------------------------------------------------------------------


def _played(world):
    for number, label in (("001", "M01"), ("002", "M02")):
        sign_in_candidate(
            world.session,
            number,
            world.codes[number],
            workstation=label,
            kiosk=Presented(_credential(label).fingerprint),
        )
    release_paper(world.session, actor=world.invigilator)
    world.hand_in("001")
    world.hand_in("002")
    world.close()


@pytest.fixture
def signing_key(tmp_path, monkeypatch):
    path = tmp_path / "dossier-signing.key"
    path.write_bytes(private_pem(new_signing_key()))
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", path)


def test_the_dossier_states_the_level_and_what_it_does_not_prove(opened, signing_key):
    _played(opened)
    dossier = read_dossier(
        export_session_dossier(opened.session, actor=opened.invigilator, node_id=NODE_ID).archive
    )

    assert verify_dossier(dossier).problems == ()
    assert dossier.manifest["conditions"] == {"purpose": "mock", "protection_level": "kiosk"}
    readme = " ".join(dossier.files["README.txt"].decode().split())
    assert "chế độ thi ở máy trạm (kiosk)" in readme
    assert "không chứng minh" in readme
    assert "không lấy điểm" in readme
