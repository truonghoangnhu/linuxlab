"""Exam Engine models (spec section 14; ADR-017).

linuxlab.exam owns these models and nothing else writes them. Phase 2
backlog E2 adds Exam and ExamVersion, E3 ExamSession and ExamCandidate;
attempts, responses, submissions, gradings and events arrive with their
own tasks.
"""

from typing import ClassVar

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from linuxlab.core.models import StableIdentityModel


class Exam(StableIdentityModel):
    """An exam identity/container (ADR-017 point 1): mutable metadata only.
    What a candidate is actually given is an ExamVersion."""

    name = models.CharField(max_length=255)


class ExamVersionQuerySet(models.QuerySet):
    """Blocks the bulk write paths that never call ExamVersion.save() or
    ExamVersion.delete() (the PublicationSnapshotQuerySet pattern). Reads
    are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(
            "ExamVersion cannot be created through QuerySet.bulk_create(); "
            "linuxlab.exam.services.freeze_exam_version() is the only writer"
        )

    def update(self, **kwargs):
        raise ValueError("a frozen ExamVersion is immutable; a change is a new version")

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError("a frozen ExamVersion is immutable; a change is a new version")

    def delete(self):
        raise ValueError("a frozen ExamVersion is immutable and is never deleted")


class ExamVersion(models.Model):
    """One frozen version of an Exam -- the "đề gốc" (ADR-017 point 4).

    Distributed identity is Exam.public_id + version; this model has no
    public_id of its own, like QuestionVersion and PublicationSnapshot
    (ADR-011).

    A row exists only frozen: it is written once by
    linuxlab.exam.services.freeze_exam_version() and never again. There is
    no draft state to protect; a change is a new version. `payload` is the
    whole frozen content -- exact question version references with their
    points, the section structure, the duration, the scoring policy, and
    the blueprint and seed it was drawn with -- and `content_hash` is the
    SHA-256 of its canonical JSON. It holds no question content and no
    answer key.
    """

    exam = models.ForeignKey(Exam, on_delete=models.PROTECT, related_name="versions")
    version = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    payload = models.JSONField()
    content_hash = models.CharField(max_length=64)
    frozen_at = models.DateTimeField(auto_now_add=True)

    objects = models.Manager.from_queryset(ExamVersionQuerySet)()

    class Meta:
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["exam", "version"], name="unique_exam_version"),
            models.CheckConstraint(condition=Q(version__gte=1), name="exam_version_number_gte_1"),
        ]

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(
                "ExamVersion cannot be created through ordinary application code; "
                "linuxlab.exam.services.freeze_exam_version() is the only writer"
            )
        raise ValueError("a frozen ExamVersion is immutable; a change is a new version")

    def delete(self, *args, **kwargs):
        raise ValueError("a frozen ExamVersion is immutable and is never deleted")


class ExamSession(StableIdentityModel):
    """One sitting of one exact ExamVersion by one roster of candidates
    (ADR-017 points 1 and 4).

    `context` is the session's own identity LearningContext, of kind
    "exam_session": staff hold their roles in it, so a role in one session
    is worth nothing in another (ADR-018 point 4). It is created through
    identity's public function and only read here.

    Written through linuxlab.exam.sessions only. The session's states and
    times arrive with the task that opens and closes a session.
    """

    exam_version = models.ForeignKey(ExamVersion, on_delete=models.PROTECT, related_name="sessions")
    name = models.CharField(max_length=255)
    context = models.OneToOneField(
        "identity.LearningContext", on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class ExamCandidate(StableIdentityModel):
    """A roster entry of exactly one ExamSession (ADR-018 point 1). It is
    neither an Account nor a Learner, and sitting a test creates neither.

    The personal fields are a fixed allow-list -- number, name, group, and
    the school's own student code when the school supplies it. Adding one
    needs a change to ADR-018. public_id is the only candidate identifier
    that ever leaves the Node.
    """

    session = models.ForeignKey(ExamSession, on_delete=models.PROTECT, related_name="candidates")
    # The exam number for this session ("số báo danh").
    candidate_number = models.CharField(max_length=20)
    display_name = models.CharField(max_length=200)
    group_label = models.CharField(max_length=100, blank=True, default="")
    external_ref = models.CharField(max_length=100, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["session", "candidate_number"],
                name="unique_exam_candidate_number_per_session",
            ),
        ]
