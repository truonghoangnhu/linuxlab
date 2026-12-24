"""Phase 2 backlog E15 (requirement R05; spec section 15.1): a question
version is written by one person and published by another, and every step
leaves a record.
"""

import threading

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.models import QuestionReviewEvent, QuestionVersion
from linuxlab.assessment.review import (
    approve_question_version,
    author_question_version,
    question_review_history,
    question_review_state,
    return_question_version,
    submit_question_version,
    unapproved_questions,
)
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    find_question_versions,
    publish_question_version,
)
from linuxlab.core.review import ReviewError
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role, create_learning_context

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
REGISTRY = build_default_question_registry()
FIELDS = {
    "type_key": "single_choice",
    "content": {
        "prompt": "Lệnh nào liệt kê tệp?",
        "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}],
    },
    "answer_key": {"correct_option_id": "a"},
    "scoring": {"max_score": 1},
    "classification": {"subject": "Tin học", "grade": "10", "topic": "T", "level": "recognition"},
}


def _account(name, *roles):
    account = Account.objects.create_user(username=name)
    for role in roles:
        assign_role(account=account, role=role, context=None)
    return account


@pytest.fixture
def author():
    return _account("soan", Role.CONTENT_EDITOR)


@pytest.fixture
def approver():
    return _account("duyet", Role.EXAM_SUPERVISOR)


def _draft(actor, question=None, **overrides):
    question = question or create_question(name="q")
    return author_question_version(
        question, actor=actor, registry=REGISTRY, **{**FIELDS, **overrides}
    )


def _submitted(actor):
    version = _draft(actor)
    submit_question_version(version, actor=actor)
    return version


def _is_published(version):
    return QuestionVersion.objects.get(pk=version.pk).is_published


# --- the way of a question from draft to published ------------------------------


def test_a_question_is_written_submitted_and_published_by_someone_else(author, approver):
    version = _draft(author)
    assert question_review_state(version) == "draft"
    assert not _is_published(version)

    submit_question_version(version, actor=author)
    assert question_review_state(version) == "in_review"
    assert not _is_published(version)
    assert find_question_versions(topic="T") == []

    published = approve_question_version(version, actor=approver, registry=REGISTRY)
    assert published.is_published
    assert question_review_state(version) == "approved"
    assert [found.pk for found in find_question_versions(topic="T")] == [version.pk]


def test_every_step_is_recorded_with_who_in_what_role_and_when(author, approver):
    version = _submitted(author)
    approve_question_version(version, actor=approver, registry=REGISTRY)

    history = question_review_history(version)
    assert [
        (e["sequence"], e["action"], e["actor_public_id"], e["role"], e["reason"]) for e in history
    ] == [
        (1, "authored", str(author.public_id), "content_editor", ""),
        (2, "submitted", str(author.public_id), "content_editor", ""),
        (3, "approved", str(approver.public_id), "exam_supervisor", ""),
    ]
    assert all(entry["occurred_at"] for entry in history)
    assert len({entry["content_hash"] for entry in history}) == 1


def test_a_returned_version_is_final_and_the_correction_is_a_new_version(author, approver):
    version = _submitted(author)
    return_question_version(version, actor=approver, reason="  Hai phương án đều đúng ")

    assert question_review_state(version) == "returned"
    assert question_review_history(version)[-1]["reason"] == "Hai phương án đều đúng"
    with pytest.raises(ReviewError, match="returned"):
        submit_question_version(version, actor=author)
    with pytest.raises(ReviewError, match="returned"):
        approve_question_version(version, actor=approver, registry=REGISTRY)
    assert not _is_published(version)

    corrected = _draft(author, question=version.question)
    assert corrected.version == version.version + 1
    submit_question_version(corrected, actor=author)
    approve_question_version(corrected, actor=approver, registry=REGISTRY)
    assert _is_published(corrected)


@pytest.mark.parametrize("reason", ["", "   ", None, 3, "x" * 1001])
def test_returning_needs_a_reason(author, approver, reason):
    version = _submitted(author)
    with pytest.raises(ValueError, match="reason"):
        return_question_version(version, actor=approver, reason=reason)
    assert question_review_state(version) == "in_review"


# --- R05: who may do what -------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
def test_only_authors_write_and_submit(role, author):
    actor = _account("someone", role)
    allowed = role in {Role.CONTENT_EDITOR, Role.INSTRUCTOR}
    draft = _draft(author)
    if allowed:
        _draft(actor)
        submit_question_version(draft, actor=actor)
        return
    before = QuestionVersion.objects.count()
    with pytest.raises(PermissionDenied):
        _draft(actor)
    with pytest.raises(PermissionDenied):
        submit_question_version(draft, actor=actor)
    assert QuestionVersion.objects.count() == before
    assert question_review_state(draft) == "draft"


@pytest.mark.parametrize("role", list(Role))
def test_only_the_approving_role_publishes_or_returns(role, author):
    actor = _account("someone", role)
    version = _submitted(author)
    if role == Role.EXAM_SUPERVISOR:
        approve_question_version(version, actor=actor, registry=REGISTRY)
        return_question_version(_submitted(author), actor=actor, reason="r")
        return
    with pytest.raises(PermissionDenied):
        approve_question_version(version, actor=actor, registry=REGISTRY)
    with pytest.raises(PermissionDenied):
        return_question_version(version, actor=actor, reason="r")
    assert question_review_state(version) == "in_review"
    assert not _is_published(version)


def test_the_school_leader_of_one_session_does_not_approve_the_bank(author):
    """A role in a session's context is worth nothing outside it."""
    actor = _account("someone")
    session = create_learning_context(kind="exam_session", name="Ca A")
    assign_role(account=actor, role=Role.EXAM_SUPERVISOR, context=session)
    with pytest.raises(PermissionDenied):
        approve_question_version(_submitted(author), actor=actor, registry=REGISTRY)


def test_nobody_reviews_what_they_wrote_even_when_someone_else_submitted_it(author):
    both = _account("ca-hai", Role.CONTENT_EDITOR, Role.EXAM_SUPERVISOR)
    version = _draft(both)
    submit_question_version(version, actor=author)
    with pytest.raises(PermissionDenied, match="own"):
        approve_question_version(version, actor=both, registry=REGISTRY)
    with pytest.raises(PermissionDenied, match="own"):
        return_question_version(version, actor=both, reason="r")
    assert not _is_published(version)


def test_nobody_reviews_what_they_submitted(author):
    both = _account("ca-hai", Role.CONTENT_EDITOR, Role.EXAM_SUPERVISOR)
    version = _draft(author)
    submit_question_version(version, actor=both)
    with pytest.raises(PermissionDenied, match="own"):
        approve_question_version(version, actor=both, registry=REGISTRY)


def test_writing_an_earlier_version_does_not_stop_someone_from_reviewing_a_later_one(author):
    both = _account("ca-hai", Role.CONTENT_EDITOR, Role.EXAM_SUPERVISOR)
    first = _draft(both)
    second = _draft(author, question=first.question)
    submit_question_version(second, actor=author)
    approve_question_version(second, actor=both, registry=REGISTRY)
    assert _is_published(second)


# --- no way around the review ---------------------------------------------------


def test_a_version_under_review_is_not_published_by_the_direct_function(author, approver):
    draft = _draft(author)
    submitted = _submitted(author)
    returned = _submitted(author)
    return_question_version(returned, actor=approver, reason="r")
    for version in (draft, submitted, returned):
        with pytest.raises(ValueError, match="review"):
            publish_question_version(version, REGISTRY)
        assert not _is_published(version)


def test_a_version_outside_the_workflow_is_published_as_before_and_is_not_approved(
    author, approver
):
    fields = dict(FIELDS)
    classification = fields.pop("classification")
    version = create_question_version(
        create_question(name="q"), **fields, classification=classification
    )
    assert question_review_state(version) is None
    with pytest.raises(ReviewError):
        submit_question_version(version, actor=author)
    with pytest.raises(ReviewError):
        approve_question_version(version, actor=approver, registry=REGISTRY)
    assert publish_question_version(version, REGISTRY).is_published
    assert question_review_state(version) is None


def test_a_draft_is_not_approved_before_it_is_submitted(author, approver):
    version = _draft(author)
    with pytest.raises(ReviewError, match="draft"):
        approve_question_version(version, actor=approver, registry=REGISTRY)
    assert not _is_published(version)


def test_a_version_is_submitted_and_approved_once(author, approver):
    version = _submitted(author)
    with pytest.raises(ReviewError, match="in_review"):
        submit_question_version(version, actor=author)
    approve_question_version(version, actor=approver, registry=REGISTRY)
    with pytest.raises(ReviewError, match="approved"):
        approve_question_version(version, actor=approver, registry=REGISTRY)
    assert len(question_review_history(version)) == 3


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("answer_key", {"correct_option_id": "b"}),
        ("content", {**FIELDS["content"], "prompt": "Khác?"}),
        ("scoring", {"max_score": 2}),
        ("type_key", "other"),
        ("subject", "Toán"),
        ("grade", "11"),
        ("topic", "Khác"),
        ("outcome", "Khác"),
        ("level", "application"),
    ],
)
def test_what_is_approved_is_what_was_submitted(author, approver, field, value):
    """The row of an unpublished version can still be written; a change
    after submission must not slip through under the approval."""
    version = _submitted(author)
    changed = QuestionVersion.objects.get(pk=version.pk)
    setattr(changed, field, value)
    changed.save()
    with pytest.raises(ReviewError, match="changed"):
        approve_question_version(version, actor=approver, registry=REGISTRY)
    assert not _is_published(version)
    assert question_review_state(version) == "in_review"
    # Sending it back is still possible: it is the way out.
    return_question_version(version, actor=approver, reason="đã bị sửa")


def test_a_draft_changed_before_submission_is_submitted_as_it_is(author, approver):
    version = _draft(author)
    version.answer_key = {"correct_option_id": "b"}
    version.save()
    submit_question_version(version, actor=author)
    approve_question_version(version, actor=approver, registry=REGISTRY)
    history = question_review_history(version)
    assert history[0]["content_hash"] != history[1]["content_hash"] == history[2]["content_hash"]


def test_a_malformed_question_is_refused_when_it_is_written(author):
    question = create_question(name="q")
    with pytest.raises(ValueError, match="correct_option_id"):
        _draft(author, question=question, answer_key={"correct_option_id": "z"})
    assert not QuestionVersion.objects.exists()
    assert not QuestionReviewEvent.objects.exists()


def test_when_the_record_cannot_be_written_nothing_is_published(author, approver, monkeypatch):
    version = _submitted(author)

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("linuxlab.assessment.review.record_review", broken)
    with pytest.raises(RuntimeError):
        approve_question_version(version, actor=approver, registry=REGISTRY)
    assert not _is_published(version)
    with pytest.raises(RuntimeError):
        _draft(author)
    assert QuestionVersion.objects.count() == 1


# --- the record itself ----------------------------------------------------------


def test_the_record_is_append_only(author):
    version = _draft(author)
    event = QuestionReviewEvent.objects.get(subject=version)
    event.reason = "x"
    attempts = [
        event.save,
        event.delete,
        lambda: QuestionReviewEvent(subject=version, sequence=2, action="approved").save(),
        lambda: QuestionReviewEvent.objects.update(reason="x"),
        lambda: QuestionReviewEvent.objects.all().delete(),
        lambda: QuestionReviewEvent.objects.bulk_create([event]),
        lambda: QuestionReviewEvent.objects.bulk_update([event], ["reason"]),
        lambda: QuestionReviewEvent._base_manager.update(reason="x"),
        lambda: version.review_events.all().delete(),
    ]
    for attempt in attempts:
        with pytest.raises(ValueError, match="append-only"):
            attempt()
    assert question_review_history(version)[0]["reason"] == ""


def test_unapproved_questions_names_exactly_those_without_an_approval(author, approver):
    approved = _submitted(author)
    approve_question_version(approved, actor=approver, registry=REGISTRY)
    waiting = _submitted(author)
    fields = dict(FIELDS)
    direct = publish_question_version(
        create_question_version(create_question(name="q"), **fields), REGISTRY
    )
    # Version 2 of an approved question is not approved with it.
    later = _draft(author, question=approved.question)

    references = [
        (str(version.question.public_id), version.version)
        for version in (approved, waiting, direct, later)
    ]
    assert unapproved_questions(references) == references[1:]
    assert unapproved_questions(references[:1]) == []


@pytest.mark.django_db(transaction=True)
def test_two_approvers_at_once_give_one_approval():
    author = _account("soan", Role.CONTENT_EDITOR)
    approvers = [_account(f"duyet-{n}", Role.EXAM_SUPERVISOR) for n in range(2)]
    version = _submitted(author)
    barrier = threading.Barrier(2)
    outcomes = []

    def approve(actor):
        try:
            barrier.wait(timeout=10)
            approve_question_version(version, actor=actor, registry=REGISTRY)
            outcomes.append("approved")
        except ReviewError:
            outcomes.append("refused")
        finally:
            connection.close()

    threads = [threading.Thread(target=approve, args=(actor,)) for actor in approvers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert sorted(outcomes) == ["approved", "refused"]
    assert [e["action"] for e in question_review_history(version)].count("approved") == 1
