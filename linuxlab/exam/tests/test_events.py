"""Phase 2 backlog E4 (ADR-017 point 7; requirement R39): ExamEvent, the
exam's own audit record. Append-only, numbered without gaps per session,
each event carrying the hash of the one before it, so a changed or missing
event shows.
"""

import hashlib
import itertools
import json
import uuid
from datetime import UTC

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.events import GENESIS_HASH, SYSTEM_ACTOR, record_event, verify_event_chain
from linuxlab.exam.models import ExamCandidate, ExamEvent, ExamSession
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    get_candidate,
    import_roster,
)
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role
from linuxlab.ops import trace

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
ROSTER = "candidate_number,display_name\n001,Nguyễn Văn An\n002,Trần Thị Bình\n"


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
def teacher():
    """A teacher allowed to plan exams (a global Instructor)."""
    account = Account.objects.create_user(username="giao-vien")
    assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


@pytest.fixture
def session(exam_version, teacher):
    return create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)


def _events(session):
    return list(ExamEvent.objects.filter(session=session).order_by("sequence"))


def _expected_hash(event, session):
    payload = {
        "session_public_id": str(session.public_id),
        "sequence": event.sequence,
        "occurred_at": event.occurred_at.astimezone(UTC).isoformat(timespec="microseconds"),
        "actor_kind": event.actor_kind,
        "actor_public_id": str(event.actor_public_id) if event.actor_public_id else None,
        "role": event.role,
        "action": event.action,
        "target_kind": event.target_kind,
        "target_public_id": str(event.target_public_id) if event.target_public_id else None,
        "workstation": event.workstation,
        "reason": event.reason,
        "operation_id": str(event.operation_id) if event.operation_id else None,
        "details": event.details,
        "previous_hash": event.previous_hash,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- what an event records ----------------------------------------------------------


def test_an_event_records_who_in_what_role_did_what_to_what_when_where_and_why(session, teacher):
    candidate = import_roster(session, ROSTER, actor=teacher)[0]
    before = len(_events(session))

    event = record_event(
        session,
        actor=teacher,
        role="exam_invigilator",
        action="attempt.time_extended",
        target=("candidate", candidate.public_id),
        workstation="may-07",
        reason="Mất điện 5 phút",
        details={"minutes": 5},
    )

    stored = ExamEvent.objects.get(pk=event.pk)
    assert stored.session_id == session.pk
    assert stored.sequence == before + 1
    assert (stored.actor_kind, stored.actor_public_id) == ("account", teacher.public_id)
    assert stored.role == "exam_invigilator"
    assert stored.action == "attempt.time_extended"
    assert (stored.target_kind, stored.target_public_id) == ("candidate", candidate.public_id)
    assert stored.workstation == "may-07"
    assert stored.reason == "Mất điện 5 phút"
    assert stored.details == {"minutes": 5}
    assert stored.occurred_at is not None
    assert stored.operation_id is None


def test_a_candidate_and_the_system_can_be_actors(session, teacher):
    candidate = import_roster(session, ROSTER, actor=teacher)[0]

    by_candidate = record_event(session, actor=candidate, action="attempt.started")
    by_system = record_event(session, actor=SYSTEM_ACTOR, action="attempt.collected_at_deadline")

    assert (by_candidate.actor_kind, by_candidate.actor_public_id) == ("candidate", candidate.public_id)
    assert (by_system.actor_kind, by_system.actor_public_id) == ("system", None)
    assert (by_system.target_kind, by_system.target_public_id) == ("", None)


def test_an_event_carries_the_operation_code_of_the_work_in_progress(session, teacher):
    with trace.operation(component="exam", entry_point="test", trigger="test") as operation:
        event = record_event(session, actor=teacher, action="session.viewed")

    assert event.operation_id == operation.operation_id


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"actor": None}, "actor"),
        ({"actor": "giao-vien"}, "actor"),
        ({"action": ""}, "action"),
        ({"action": "Session Opened"}, "action"),
        ({"action": "x" * 101}, "action"),
        ({"target": "candidate"}, "target"),
        ({"target": ("candidate", "not-a-uuid")}, "target"),
        ({"target": ("", uuid.uuid4())}, "target"),
        ({"role": None}, "role"),
        ({"reason": "x" * 1001}, "reason"),
        ({"workstation": "x" * 101}, "workstation"),
        ({"details": ["a"]}, "details"),
        ({"details": {"when": object()}}, "details"),
    ],
)
def test_an_invalid_event_is_refused_and_nothing_is_written(session, teacher, changes, message):
    fields = {"actor": teacher, "action": "session.viewed"}
    fields.update(changes)
    before = len(_events(session))

    with pytest.raises(ValueError, match=message):
        record_event(session, **fields)

    assert len(_events(session)) == before


def test_a_candidate_of_another_session_cannot_be_the_actor(exam_version, session, teacher):
    other = create_exam_session(exam_version=exam_version, name="Ca B", actor=teacher)
    stranger = import_roster(other, ROSTER, actor=teacher)[0]

    with pytest.raises(ValueError, match="another session"):
        record_event(session, actor=stranger, action="attempt.started")


# --- numbering and the hash chain -----------------------------------------------------


def test_events_are_numbered_per_session_without_gaps_and_chained(exam_version, session, teacher):
    other = create_exam_session(exam_version=exam_version, name="Ca B", actor=teacher)
    for _ in range(3):
        record_event(session, actor=teacher, action="session.viewed")
    record_event(other, actor=teacher, action="session.viewed")

    events = _events(session)
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert events[0].previous_hash == GENESIS_HASH == "0" * 64
    for previous, event in itertools.pairwise(events):
        assert event.previous_hash == previous.event_hash
    for event in events:
        assert event.event_hash == _expected_hash(event, session)
    # The other session has its own numbering and its own chain.
    assert [event.sequence for event in _events(other)] == list(range(1, len(_events(other)) + 1))
    assert _events(other)[0].previous_hash == GENESIS_HASH

    assert verify_event_chain(session) == []
    assert verify_event_chain(other) == []


def _raw(sql, params):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def test_an_event_changed_behind_the_model_shows_in_verification(session, teacher):
    for _ in range(3):
        record_event(session, actor=teacher, action="session.viewed", reason="lần đầu")
    victim = _events(session)[-2]

    _raw("UPDATE exam_examevent SET reason = %s WHERE id = %s", ["đã sửa", victim.pk])

    problems = verify_event_chain(session)
    assert [problem["sequence"] for problem in problems] == [victim.sequence]
    assert "does not match its content" in problems[0]["problem"]


def test_an_event_removed_behind_the_model_shows_in_verification(session, teacher):
    for _ in range(3):
        record_event(session, actor=teacher, action="session.viewed")
    events = _events(session)
    victim = events[-2]

    _raw("DELETE FROM exam_examevent WHERE id = %s", [victim.pk])

    problems = verify_event_chain(session)
    assert problems[0]["sequence"] == events[-1].sequence
    assert "missing" in problems[0]["problem"]


def test_an_event_replaced_with_a_recomputed_hash_breaks_the_next_link(session, teacher):
    """Someone who rewrites an event and recomputes its own hash still
    breaks the link held by the event after it."""
    for _ in range(3):
        record_event(session, actor=teacher, action="session.viewed", reason="lần đầu")
    events = _events(session)
    victim = events[-2]
    victim.reason = "đã sửa"
    forged = _expected_hash(victim, session)

    _raw(
        "UPDATE exam_examevent SET reason = %s, event_hash = %s WHERE id = %s",
        ["đã sửa", forged, victim.pk],
    )

    problems = verify_event_chain(session)
    assert [problem["sequence"] for problem in problems] == [events[-1].sequence]
    assert "previous event" in problems[0]["problem"]


# --- R39: "thử sửa hoặc xoá bản ghi bị từ chối ở tầng mô hình" ----------------------------


def test_an_event_cannot_be_changed_or_deleted_through_the_model(session, teacher):
    event = record_event(session, actor=teacher, action="session.viewed", reason="gốc")

    event.reason = "đã sửa"
    with pytest.raises(ValueError, match="append-only"):
        event.save()
    with pytest.raises(ValueError, match="append-only"):
        event.delete()
    with pytest.raises(ValueError, match="append-only"):
        ExamEvent.objects.filter(pk=event.pk).update(reason="đã sửa")
    with pytest.raises(ValueError, match="append-only"):
        ExamEvent.objects.bulk_update([event], ["reason"])
    with pytest.raises(ValueError, match="append-only"):
        ExamEvent.objects.filter(pk=event.pk).delete()
    with pytest.raises(ValueError, match="append-only"):
        ExamEvent._base_manager.filter(pk=event.pk).update(reason="đã sửa")
    with pytest.raises(ValueError, match="append-only"):
        ExamEvent._base_manager.filter(pk=event.pk).delete()

    assert ExamEvent.objects.get(pk=event.pk).reason == "gốc"
    assert verify_event_chain(session) == []


def test_an_event_is_written_only_by_record_event(session, teacher):
    before = len(_events(session))
    fields = {
        "session": session,
        "sequence": before + 1,
        "actor_kind": "account",
        "action": "session.viewed",
        "previous_hash": "0" * 64,
        "event_hash": "0" * 64,
    }

    with pytest.raises(ValueError, match="record_event"):
        ExamEvent(**fields).save()
    with pytest.raises(ValueError, match="record_event"):
        ExamEvent.objects.create(**fields)
    with pytest.raises(ValueError, match="record_event"):
        ExamEvent.objects.bulk_create([ExamEvent(**fields)])

    assert len(_events(session)) == before


# --- every change of a session has its event, in the same transaction -------------------


def test_creating_a_session_is_recorded_with_its_creator_as_the_session_teacher(exam_version, teacher):
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)

    created, assigned = _events(session)
    assert (created.sequence, created.action) == (1, "session.created")
    assert (created.actor_kind, created.actor_public_id, created.role) == (
        "account",
        teacher.public_id,
        "instructor",
    )
    assert (created.target_kind, created.target_public_id) == ("session", session.public_id)
    assert created.details == {
        "exam_public_id": exam_version.payload["exam_public_id"],
        "exam_version": exam_version.version,
        # ADR-020 point 4: the conditions the session is planned under.
        "purpose": "mock",
        "protection_level": "supervised",
    }
    assert (assigned.sequence, assigned.action) == (2, "staff.assigned")
    assert (assigned.target_kind, assigned.target_public_id) == ("account", teacher.public_id)
    assert assigned.details == {"role": "instructor"}
    # The creator plans this session from now on.
    assert RoleAssignment.objects.filter(
        account=teacher, role=Role.INSTRUCTOR, context=session.context
    ).exists()


def test_importing_a_roster_is_recorded_with_the_file_it_came_from(session, teacher):
    import_roster(session, ROSTER, actor=teacher)

    event = _events(session)[-1]
    assert event.action == "roster.imported"
    assert (event.actor_public_id, event.role) == (teacher.public_id, "instructor")
    assert (event.target_kind, event.target_public_id) == ("session", session.public_id)
    assert event.details == {
        "candidates": 2,
        "file_sha256": hashlib.sha256(ROSTER.encode("utf-8")).hexdigest(),
    }
    # No name or number of a candidate goes into the log.
    assert "Nguyễn" not in json.dumps(event.details, ensure_ascii=False)


def test_assigning_staff_is_recorded(session, teacher):
    invigilator = Account.objects.create_user(username="giam-thi")

    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)

    event = _events(session)[-1]
    assert event.action == "staff.assigned"
    assert (event.actor_public_id, event.role) == (teacher.public_id, "instructor")
    assert (event.target_kind, event.target_public_id) == ("account", invigilator.public_id)
    assert event.details == {"role": "exam_invigilator"}


def test_a_refused_roster_leaves_no_event_and_no_candidate(session, teacher):
    before = len(_events(session))

    with pytest.raises(ValueError):
        import_roster(session, "candidate_number,display_name\n001,\n", actor=teacher)

    assert len(_events(session)) == before
    assert not ExamCandidate.objects.filter(session=session).exists()


# --- only someone allowed makes the change ------------------------------------------------


def test_only_someone_allowed_to_plan_exams_creates_a_session(exam_version):
    nobody = Account.objects.create_user(username="ai-do", is_staff=True, is_superuser=True)
    invigilator_everywhere = Account.objects.create_user(username="giam-thi")
    assign_role(account=invigilator_everywhere, role=Role.EXAM_INVIGILATOR, context=None)

    for actor in (nobody, invigilator_everywhere):
        with pytest.raises(PermissionDenied):
            create_exam_session(exam_version=exam_version, name="Ca A", actor=actor)

    assert not ExamSession.objects.exists()
    assert not ExamEvent.objects.exists()


def test_only_the_teacher_of_the_session_changes_its_roster_and_staff(exam_version, session, teacher):
    invigilator = Account.objects.create_user(username="giam-thi")
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    other_teacher = Account.objects.create_user(username="gv-khac")
    assign_role(account=other_teacher, role=Role.INSTRUCTOR, context=None)
    create_exam_session(exam_version=exam_version, name="Ca B", actor=other_teacher)
    before = len(_events(session))

    # The session's invigilator does not plan it, and neither does the
    # teacher of another session.
    for actor in (invigilator, other_teacher):
        with pytest.raises(PermissionDenied):
            import_roster(session, ROSTER, actor=actor)
        with pytest.raises(PermissionDenied):
            assign_session_staff(session, actor, Role.EXAM_SUPERVISOR, actor=actor)

    assert len(_events(session)) == before
    assert not ExamCandidate.objects.filter(session=session).exists()
    with pytest.raises(ExamCandidate.DoesNotExist):
        get_candidate(session, "001")
