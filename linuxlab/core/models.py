import uuid
from typing import ClassVar

from django.db import models


class StableIdentityModel(models.Model):
    """Abstract base providing a stable cross-instance identity.

    The local database primary key stays a private implementation detail;
    public_id is the UUID used for Central<->Node exchange and any other
    cross-boundary reference (ADR-007, ADR-011).
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        abstract = True


class DomainEvent(models.Model):
    event_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    event_type = models.CharField(max_length=255)
    aggregate_id = models.UUIDField(null=True, blank=True)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)


_REVIEW_FIXED = "the review record is append-only: an entry is never changed or deleted"


class ReviewEventQuerySet(models.QuerySet):
    """Blocks every bulk write path of a review record (the
    ImmutableArtifactQuerySet pattern). Reads are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(_REVIEW_FIXED)

    def update(self, **kwargs):
        raise ValueError(_REVIEW_FIXED)

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError(_REVIEW_FIXED)

    def delete(self):
        raise ValueError(_REVIEW_FIXED)


class ReviewEvent(models.Model):
    """Abstract base of one step in the review of a version: written,
    submitted, returned or approved (Phase 2 backlog E15, requirement
    R05). The app that owns the version owns the concrete model, which adds
    `subject`, the reviewed version, with related_name "review_events".

    Append-only; linuxlab.core.review.record_review() is the only writer.
    The state of a version is its latest entry, so there is no state
    column that could disagree with the record. The actor is named by the
    account's public_id only. `content_hash` is the hash of what the
    version said at that step.
    """

    class Action(models.TextChoices):
        AUTHORED = "authored", "Authored"
        SUBMITTED = "submitted", "Submitted"
        RETURNED = "returned", "Returned"
        APPROVED = "approved", "Approved"

    sequence = models.PositiveIntegerField()
    action = models.CharField(max_length=20, choices=Action.choices)
    actor_public_id = models.UUIDField()
    role = models.CharField(max_length=100)
    reason = models.TextField(blank=True, default="")
    content_hash = models.CharField(max_length=64)
    # The operation of ADR-016 this entry was written in, when there is one.
    operation_id = models.UUIDField(null=True, blank=True)
    occurred_at = models.DateTimeField()

    objects = models.Manager.from_queryset(ReviewEventQuerySet)()

    class Meta:
        abstract = True
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["subject", "sequence"], name="unique_%(class)s_sequence"
            ),
        ]

    def save(self, *args, **kwargs):
        raise ValueError(_REVIEW_FIXED)

    def delete(self, *args, **kwargs):
        raise ValueError(_REVIEW_FIXED)
