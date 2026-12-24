from typing import ClassVar

from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Q

from linuxlab.core.models import ReviewEvent, StableIdentityModel


class Question(StableIdentityModel):
    """A question identity/container (ADR-013). Question is mutable metadata
    only; it must never own interpretation semantics such as provider type,
    content, grading, or scoring. Those belong entirely to QuestionVersion,
    so that a published version's meaning can never drift out from under it
    (Task 06 correction).
    """

    name = models.CharField(max_length=255)


class QuestionVersion(models.Model):
    """An exact, eventually-immutable version of one Question.

    Distributed identity is Question.public_id + version; this model
    intentionally has no public_id of its own (ADR-011, ADR-014).

    type_key, content, answer_key, and scoring are ALL required (no default):
    an empty/underspecified question is never a valid domain state, unlike
    Task 05's Activity config/capabilities. type_key lives here (not on
    Question) so the provider that interprets a published version can never
    change after the fact; version N+1 may legitimately use a different
    type_key than N, since that creates a new immutable version rather than
    reinterpreting an existing one.
    """

    question = models.ForeignKey(
        Question,
        on_delete=models.PROTECT,
        related_name="versions",
    )
    version = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    type_key = models.CharField(max_length=100)
    content = models.JSONField()
    answer_key = models.JSONField()
    scoring = models.JSONField()
    # Classification (Phase 2 backlog E1, ADR-017 section 2): part of the
    # version, so it is frozen with it -- reclassifying a question creates a
    # new version. An empty value means "not classified"; a learning quiz
    # question needs none. Values are written only through
    # linuxlab.assessment.services.create_question_version(), which
    # validates them (the level against QUESTION_LEVELS).
    subject = models.CharField(max_length=100, blank=True, default="")
    grade = models.CharField(max_length=20, blank=True, default="")
    topic = models.CharField(max_length=200, blank=True, default="")
    outcome = models.CharField(max_length=300, blank=True, default="")
    level = models.CharField(max_length=32, blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["question", "version"],
                name="unique_question_version",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="question_version_number_gte_1",
            ),
        ]

    @property
    def is_published(self) -> bool:
        return self.published_at is not None

    def save(self, *args, **kwargs):
        # Every field on this model is part of the published snapshot, so once
        # the persisted row is published, any further save is rejected outright
        # rather than diffed field-by-field (ADR-014). The published-state
        # check and the write happen under the same row lock: an unlocked
        # SELECT-then-UPDATE would let a stale in-memory instance overwrite a
        # row published concurrently by another transaction (Task 05 lesson).
        #
        # self.pk is None is NOT equivalent to Django's insertion state
        # (self._state.adding): an unsaved instance can carry an explicit pk
        # (unused, or colliding with an existing row), and Django's save()
        # decides UPDATE-vs-INSERT purely from whether pk is set, not from
        # _state.adding. Using pk-is-None here would let such an object fall
        # into the existing-row branch below and either insert with a
        # caller-chosen local PK or silently overwrite an existing
        # unpublished row it never actually loaded (cross-task Task 07
        # lesson). Local PK is a private implementation detail (ADR-007,
        # ADR-011); no accepted caller ever supplies it explicitly.
        if self._state.adding:
            if self.pk is not None:
                raise ValueError(
                    "QuestionVersion's local primary key is assigned by the "
                    "database and cannot be supplied by ordinary application code"
                )
            super().save(*args, **kwargs)
            return

        with transaction.atomic():
            persisted_row = (
                QuestionVersion.objects.select_for_update()
                .filter(pk=self.pk)
                .values("published_at")
                .first()
            )
            if persisted_row is None:
                # A persisted-state object whose row no longer exists must
                # not be silently resurrected via INSERT fallback.
                raise ValueError("QuestionVersion no longer exists")
            if persisted_row["published_at"] is not None:
                raise ValueError("published QuestionVersion is immutable")
            super().save(*args, **kwargs)


class QuestionReviewEvent(ReviewEvent):
    """One step in the review of a question version (Phase 2 backlog E15,
    requirement R05). Written only through linuxlab.assessment.review."""

    subject = models.ForeignKey(
        QuestionVersion, on_delete=models.PROTECT, related_name="review_events"
    )

    class Meta(ReviewEvent.Meta):
        pass


class BlueprintQuerySet(models.QuerySet):
    """Blocks the bulk write paths that never call Blueprint.save() or
    Blueprint.delete() (the PublicationSnapshotQuerySet pattern). Reads are
    untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(
            "Blueprint cannot be created through QuerySet.bulk_create(); "
            "linuxlab.assessment.blueprints.create_blueprint() is the only writer"
        )

    def update(self, **kwargs):
        raise ValueError("Blueprint is immutable; a different matrix is a new Blueprint")

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError("Blueprint is immutable; a different matrix is a new Blueprint")

    def delete(self):
        raise ValueError("Blueprint is immutable and is never deleted")


class Blueprint(StableIdentityModel):
    """A "ma trận đề" (Phase 2 backlog E2; spec section 13; ADR-017
    section 2): how many questions an exam takes from the bank per topic
    and level, and what each is worth.

    The pool a blueprint draws from is the bank's published questions of
    its subject and grade; there is no QuestionPool table until a task
    needs a curated pool.

    cells = [{"topic": str, "level": one of QUESTION_LEVELS,
              "count": positive int, "points_each": decimal text}, ...]

    A frozen ExamVersion names the blueprint it was drawn from (ADR-017
    point 4), so a blueprint never changes after it is created: a different
    matrix is a new Blueprint with its own public_id. Ordinary ORM writes
    are rejected; linuxlab.assessment.blueprints.create_blueprint() is the
    only writer and validates everything it stores.
    """

    name = models.CharField(max_length=255)
    subject = models.CharField(max_length=100)
    grade = models.CharField(max_length=20)
    cells = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    objects = models.Manager.from_queryset(BlueprintQuerySet)()

    class Meta:
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(
                "Blueprint cannot be created through ordinary application code; "
                "linuxlab.assessment.blueprints.create_blueprint() is the only writer"
            )
        raise ValueError("Blueprint is immutable; a different matrix is a new Blueprint")

    def delete(self, *args, **kwargs):
        raise ValueError("Blueprint is immutable and is never deleted")
