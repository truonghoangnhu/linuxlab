"""Phase 2 backlog E15 (requirement R05), exam half: a paper is drawn by
one person and approved by another, and a paper that waits for approval
or was sent back is not given to anyone.
"""

import datetime
import threading
import uuid

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.review import (
    approve_question_version,
    author_question_version,
    submit_question_version,
)
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.core.review import ReviewError
from linuxlab.exam.access import issue_access_codes
from linuxlab.exam.models import ExamEvent, ExamSession, ExamVersion, ExamVersionReviewEvent
from linuxlab.exam.packaging import export_session_for_node
from linuxlab.exam.review import (
    approve_exam_version,
    author_exam_version,
    exam_version_review_history,
    exam_version_review_state,
    paper_problem,
    return_exam_version,
    submit_exam_version,
)
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    PaperNotApproved,
    assign_session_staff,
    create_exam_session,
    import_roster,
)
from linuxlab.exam.staff import issue_staff_code
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
REGISTRY = build_default_question_registry()
QUESTION = {
    "type_key": "single_choice",
    "content": {"prompt": "?", "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}]},
    "answer_key": {"correct_option_id": "a"},
    "scoring": {"max_score": 1},
    "classification": {"subject": "Tin học", "grade": "10", "topic": "T", "level": "recognition"},
}
OPENING = datetime.datetime(2027, 3, 12, 1, 0, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def fast_hashing(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


def _account(name, *roles):
    account = Account.objects.create_user(username=name)
    for role in roles:
        assign_role(account=account, role=role, context=None)
    return account


@pytest.fixture
def teacher():
    return _account("giao-vien", Role.INSTRUCTOR)


@pytest.fixture
def approver():
    return _account("lanh-dao", Role.EXAM_SUPERVISOR)


def _blueprint():
    return create_blueprint(
        name="m",
        subject="Tin học",
        grade="10",
        cells=[{"topic": "T", "level": "recognition", "count": 2, "points_each": "5"}],
    )


@pytest.fixture
def reviewed_bank(teacher, approver):
    for _ in range(2):
        version = author_question_version(
            create_question(name="q"), actor=teacher, registry=REGISTRY, **QUESTION
        )
        submit_question_version(version, actor=teacher)
        approve_question_version(version, actor=approver, registry=REGISTRY)
    return _blueprint()


@pytest.fixture
def unreviewed_bank():
    for _ in range(2):
        publish_question_version(
            create_question_version(create_question(name="q"), **QUESTION), REGISTRY
        )
    return _blueprint()


def _draw(actor, blueprint, exam=None):
    return author_exam_version(
        exam or create_exam(name="Giữa kỳ"),
        actor=actor,
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )


def _direct(blueprint):
    return freeze_exam_version(
        create_exam(name="Giữa kỳ"), blueprint_public_id=blueprint.public_id, duration_minutes=45
    )


def _plan(paper, actor, **conditions):
    return create_exam_session(exam_version=paper, name="Ca A", actor=actor, **conditions)


# --- the way of a paper ---------------------------------------------------------


def test_a_paper_is_drawn_submitted_and_approved_by_someone_else(teacher, approver, reviewed_bank):
    paper = _draw(teacher, reviewed_bank)
    assert exam_version_review_state(paper) == "draft"
    submit_exam_version(paper, actor=teacher)
    assert exam_version_review_state(paper) == "in_review"
    approve_exam_version(paper, actor=approver)
    assert exam_version_review_state(paper) == "approved"

    history = exam_version_review_history(paper)
    assert [(e["action"], e["actor_public_id"], e["role"]) for e in history] == [
        ("authored", str(teacher.public_id), "instructor"),
        ("submitted", str(teacher.public_id), "instructor"),
        ("approved", str(approver.public_id), "exam_supervisor"),
    ]
    assert {e["content_hash"] for e in history} == {paper.content_hash}


@pytest.mark.parametrize("role", list(Role))
def test_who_draws_and_who_approves(role, teacher, reviewed_bank):
    actor = _account("someone", role)
    waiting = _draw(teacher, reviewed_bank)
    if role == Role.INSTRUCTOR:
        submit_exam_version(waiting, actor=actor)
        _draw(actor, reviewed_bank)
    else:
        with pytest.raises(PermissionDenied):
            submit_exam_version(waiting, actor=actor)
        with pytest.raises(PermissionDenied):
            _draw(actor, reviewed_bank)
        assert ExamVersion.objects.count() == 1
        submit_exam_version(waiting, actor=teacher)

    if role == Role.EXAM_SUPERVISOR:
        approve_exam_version(waiting, actor=actor)
        return
    with pytest.raises(PermissionDenied):
        approve_exam_version(waiting, actor=actor)
    with pytest.raises(PermissionDenied):
        return_exam_version(waiting, actor=actor, reason="r")
    assert exam_version_review_state(waiting) == "in_review"


def test_nobody_approves_the_paper_they_drew(teacher, reviewed_bank):
    both = _account("ca-hai", Role.INSTRUCTOR, Role.EXAM_SUPERVISOR)
    paper = _draw(both, reviewed_bank)
    submit_exam_version(paper, actor=teacher)
    with pytest.raises(PermissionDenied, match="own"):
        approve_exam_version(paper, actor=both)


def test_a_returned_paper_is_final_and_the_next_draw_is_a_new_version(
    teacher, approver, reviewed_bank
):
    paper = _draw(teacher, reviewed_bank)
    submit_exam_version(paper, actor=teacher)
    return_exam_version(paper, actor=approver, reason="Trùng ý")
    with pytest.raises(ReviewError, match="returned"):
        submit_exam_version(paper, actor=teacher)
    assert _draw(teacher, reviewed_bank, exam=paper.exam).version == paper.version + 1


def test_a_paper_with_an_unreviewed_question_is_not_approved(teacher, approver, unreviewed_bank):
    paper = _draw(teacher, unreviewed_bank)
    submit_exam_version(paper, actor=teacher)
    first = paper.payload["sections"][0]["items"][0]["question_public_id"]
    with pytest.raises(ReviewError, match="2 questions") as refused:
        approve_exam_version(paper, actor=approver)
    assert first in str(refused.value)
    assert exam_version_review_state(paper) == "in_review"


def _steps(paper):
    return [entry["action"] for entry in exam_version_review_history(paper)]


def _one_approved_question(teacher, approver):
    version = author_question_version(
        create_question(name="q"), actor=teacher, registry=REGISTRY, **QUESTION
    )
    submit_question_version(version, actor=teacher)
    approve_question_version(version, actor=approver, registry=REGISTRY)
    return {"question_public_id": str(version.question.public_id), "question_version": 1}


@pytest.mark.parametrize("held", ["no questions", "approved questions", "no sections"])
def test_a_paper_is_approved_for_what_is_stored_not_for_what_the_caller_holds(
    held, teacher, approver, unreviewed_bank
):
    """E15-F01: the object in the caller's hands may say anything about
    its questions; the paper that sessions will sit is the stored one."""
    paper = _draw(teacher, unreviewed_bank)
    submit_exam_version(paper, actor=teacher)
    stored = [
        item["question_public_id"] for item in paper.payload["sections"][0]["items"]
    ]
    if held == "no questions":
        paper.payload["sections"][0]["items"] = []
    elif held == "approved questions":
        approved = _one_approved_question(teacher, approver)
        paper.payload["sections"][0]["items"] = [
            {**item, **approved} for item in paper.payload["sections"][0]["items"]
        ]
    else:
        paper.payload = {**paper.payload, "sections": []}

    with pytest.raises(ReviewError, match="2 questions") as refused:
        approve_exam_version(paper, actor=approver)

    assert all(public_id in str(refused.value) for public_id in stored)
    kept = ExamVersion.objects.get(pk=paper.pk)
    assert exam_version_review_state(kept) == "in_review"
    assert _steps(kept) == ["authored", "submitted"]
    assert paper_problem(kept, ExamSession.Purpose.MOCK) == "the paper is in_review, not approved"


def test_a_paper_whose_stored_questions_are_approved_is_approved_whatever_the_caller_holds(
    teacher, approver, reviewed_bank
):
    paper = _draw(teacher, reviewed_bank)
    submit_exam_version(paper, actor=teacher)
    paper.payload["sections"][0]["items"][0]["question_public_id"] = str(uuid.uuid4())
    paper.content_hash = "0" * 64

    approve_exam_version(paper, actor=approver)

    kept = ExamVersion.objects.get(pk=paper.pk)
    assert exam_version_review_state(kept) == "approved"
    assert exam_version_review_history(kept)[-1]["content_hash"] == kept.content_hash


def test_every_step_records_the_hash_of_the_stored_paper(teacher, approver, reviewed_bank):
    paper = _draw(teacher, reviewed_bank)
    stored = ExamVersion.objects.get(pk=paper.pk).content_hash
    paper.content_hash = "0" * 64
    submit_exam_version(paper, actor=teacher)
    paper.content_hash = "1" * 64
    return_exam_version(paper, actor=approver, reason="Thiếu câu vận dụng")

    assert [entry["content_hash"] for entry in exam_version_review_history(paper)] == [stored] * 3


def test_a_refused_approval_leaves_no_entry_even_inside_a_larger_transaction(
    teacher, approver, unreviewed_bank
):
    paper = _draw(teacher, unreviewed_bank)
    submit_exam_version(paper, actor=teacher)

    with transaction.atomic():
        with pytest.raises(ReviewError, match="2 questions"):
            approve_exam_version(paper, actor=approver)
        # The caller goes on in its own transaction and commits it.
        assert _steps(paper) == ["authored", "submitted"]

    assert _steps(paper) == ["authored", "submitted"]
    assert not ExamVersionReviewEvent.objects.filter(action="approved").exists()


def _at_once(*steps):
    """Run the steps at the same moment, each on a connection of its own;
    what each came to, in the order given."""
    barrier = threading.Barrier(len(steps))
    outcomes = [None] * len(steps)

    def run(index, step):
        try:
            barrier.wait(timeout=10)
            step()
            outcomes[index] = "done"
        except ReviewError:
            outcomes[index] = "refused"
        finally:
            connection.close()

    threads = [
        threading.Thread(target=run, args=(index, step)) for index, step in enumerate(steps)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    return outcomes


@pytest.mark.django_db(transaction=True)
def test_two_approvers_at_once_give_one_approval_of_a_paper(teacher, approver, reviewed_bank):
    second = _account("lanh-dao-2", Role.EXAM_SUPERVISOR)
    paper = _draw(teacher, reviewed_bank)
    submit_exam_version(paper, actor=teacher)

    outcomes = _at_once(
        lambda: approve_exam_version(paper, actor=approver),
        lambda: approve_exam_version(paper, actor=second),
    )

    assert sorted(outcomes) == ["done", "refused"]
    assert _steps(paper) == ["authored", "submitted", "approved"]


@pytest.mark.django_db(transaction=True)
def test_an_approval_and_a_return_at_once_leave_one_final_step(teacher, approver, reviewed_bank):
    second = _account("lanh-dao-2", Role.EXAM_SUPERVISOR)
    paper = _draw(teacher, reviewed_bank)
    submit_exam_version(paper, actor=teacher)

    outcomes = _at_once(
        lambda: approve_exam_version(paper, actor=approver),
        lambda: return_exam_version(paper, actor=second, reason="Câu 2 trùng câu 1"),
    )

    assert sorted(outcomes) == ["done", "refused"]
    steps = _steps(paper)
    assert steps[:2] == ["authored", "submitted"]
    assert len(steps) == 3
    assert exam_version_review_state(paper) == steps[2]


@pytest.mark.django_db(transaction=True)
def test_two_approvers_at_once_do_not_approve_a_paper_with_unreviewed_questions(
    teacher, approver, unreviewed_bank
):
    second = _account("lanh-dao-2", Role.EXAM_SUPERVISOR)
    paper = _draw(teacher, unreviewed_bank)
    submit_exam_version(paper, actor=teacher)

    outcomes = _at_once(
        lambda: approve_exam_version(paper, actor=approver),
        lambda: approve_exam_version(paper, actor=second),
    )

    assert outcomes == ["refused", "refused"]
    assert _steps(paper) == ["authored", "submitted"]


def test_a_refused_draw_records_nothing(teacher):
    with pytest.raises(ValueError, match="cannot fill"):
        _draw(teacher, _blueprint())
    assert not ExamVersionReviewEvent.objects.exists()
    assert not ExamVersion.objects.exists()


# --- what a session may sit -----------------------------------------------------


def test_a_paper_in_the_workflow_is_planned_only_once_approved(teacher, approver, reviewed_bank):
    paper = _draw(teacher, reviewed_bank)
    with pytest.raises(PaperNotApproved, match="draft"):
        _plan(paper, teacher)
    submit_exam_version(paper, actor=teacher)
    with pytest.raises(PaperNotApproved, match="in_review"):
        _plan(paper, teacher)
    assert not ExamSession.objects.exists()
    approve_exam_version(paper, actor=approver)
    assert _plan(paper, teacher).exam_version_id == paper.pk


def test_a_returned_paper_is_not_planned(teacher, approver, reviewed_bank):
    paper = _draw(teacher, reviewed_bank)
    submit_exam_version(paper, actor=teacher)
    return_exam_version(paper, actor=approver, reason="r")
    with pytest.raises(PaperNotApproved, match="returned"):
        _plan(paper, teacher)


def test_a_mock_on_a_paper_outside_the_workflow_works_as_before(teacher, unreviewed_bank):
    """The accepted limit of the first mock session (requirements,
    section 6)."""
    paper = _direct(unreviewed_bank)
    assert exam_version_review_state(paper) is None
    assert paper_problem(paper, "mock") is None
    assert _plan(paper, teacher).purpose == "mock"


def test_a_graded_session_needs_an_approved_paper(
    teacher, approver, reviewed_bank, monkeypatch
):
    """Graded sessions are refused altogether today (ADR-020 point 5). With
    that guard out of the way, the paper is still asked for."""
    monkeypatch.setattr("linuxlab.exam.sessions.check_conditions", lambda *pair: None)
    direct = _direct(reviewed_bank)
    assert "approved" in paper_problem(direct, "graded")
    with pytest.raises(PaperNotApproved):
        _plan(direct, teacher, purpose="graded")

    paper = _draw(teacher, reviewed_bank)
    submit_exam_version(paper, actor=teacher)
    approve_exam_version(paper, actor=approver)
    assert paper_problem(paper, "graded") is None
    assert _plan(paper, teacher, purpose="graded").purpose == "graded"


def test_approval_does_not_open_graded_sessions(teacher, approver, reviewed_bank):
    paper = _draw(teacher, reviewed_bank)
    submit_exam_version(paper, actor=teacher)
    approve_exam_version(paper, actor=approver)
    with pytest.raises(ValueError, match="graded"):
        _plan(paper, teacher, purpose="graded")


def test_a_paper_that_is_not_approved_does_not_leave_central(
    teacher, approver, reviewed_bank, monkeypatch
):
    """Asked again at the export: a session row written by other means does
    not carry an unapproved paper to a Node."""
    paper = _draw(teacher, reviewed_bank)
    with monkeypatch.context() as patch:
        patch.setattr("linuxlab.exam.sessions.paper_problem", lambda *args: None)
        session = _plan(paper, teacher)
    import_roster(session, "candidate_number,display_name\nHS-1,An\n", actor=teacher)
    invigilator = _account("giam-thi")
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    issue_access_codes(session, actor=teacher)
    issue_staff_code(session, invigilator, actor=teacher)

    def export():
        return export_session_for_node(
            session, actor=teacher, target_node_id=uuid.uuid4(), planned_opening_at=OPENING
        )

    with pytest.raises(PaperNotApproved, match="draft"):
        export()
    assert not ExamEvent.objects.filter(action="package.exported").exists()

    submit_exam_version(paper, actor=teacher)
    approve_exam_version(paper, actor=approver)
    assert "review" not in str(sorted(export().payload))


def test_the_record_is_append_only(teacher, reviewed_bank):
    paper = _draw(teacher, reviewed_bank)
    event = ExamVersionReviewEvent.objects.get(subject=paper)
    for attempt in (event.save, event.delete, ExamVersionReviewEvent.objects.all().delete):
        with pytest.raises(ValueError, match="append-only"):
            attempt()
