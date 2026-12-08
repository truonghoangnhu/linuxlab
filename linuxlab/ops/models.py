"""Operational traceability records (ADR-016).

Three identifiers, three models:

    operation_id  -> OperationRecord   one traced business operation; several
                                       records (steps) may share one id
    incident_id   -> Incident          one occurrence of something going wrong
    bug_id        -> BugRecord         one confirmed software defect; its main
                                       record is one GitHub Issue

Rows hold identifiers, classifications and fixed catalog text only -- never
passwords, tokens, keys, answer keys, submissions or request/response bodies.
"""

import uuid
from typing import ClassVar

from django.db import models


class AppendOnlyError(RuntimeError):
    """An append-only ops row was asked to change or disappear."""


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("ops records are append-only")

    def delete(self):
        raise AppendOnlyError("ops records are append-only")


class _AppendOnlyModel(models.Model):
    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("ops records are append-only")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("ops records are append-only")


class OperationRecord(_AppendOnlyModel):
    """One step of one traced operation: who, when, where, what, why, how."""

    class ActorKind(models.TextChoices):
        USER = "user", "Registered account"
        GUEST = "guest", "Anonymous learner (pseudonym)"
        NODE = "node", "Node principal"
        OPERATOR = "operator", "Operator at the command line"
        SERVICE = "service", "Background service"

    class Action(models.TextChoices):
        READ = "read", "Read"
        SEARCH = "search", "Search / list"
        EXPORT = "export", "Export"
        CREATE = "create", "Create"
        UPDATE = "update", "Update"
        DELETE = "delete", "Delete"
        GRADE = "grade", "Grade"
        SUBMIT = "submit", "Submit"
        SYNC = "sync", "Synchronize"
        ADMIN = "admin", "Administer"

    class Outcome(models.TextChoices):
        SUCCESS = "success", "Success"
        FAILURE = "failure", "Failure"
        DENIED = "denied", "Denied"
        SKIPPED = "skipped", "Skipped (by design)"

    record_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    operation_id = models.UUIDField()

    # Who
    actor_kind = models.CharField(max_length=16, choices=ActorKind.choices)
    actor_id = models.CharField(max_length=100, blank=True, default="")
    actor_role = models.CharField(max_length=64, blank=True, default="")
    on_behalf_of = models.CharField(max_length=140, blank=True, default="")

    # When -- UTC. occurred_at is when it happened where it happened;
    # recorded_at is when THIS database stored the row.
    occurred_at = models.DateTimeField()
    recorded_at = models.DateTimeField(auto_now_add=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)

    # Where
    origin_profile = models.CharField(max_length=16)
    origin_node_id = models.UUIDField(null=True, blank=True)
    component = models.CharField(max_length=64)
    entry_point = models.CharField(max_length=160)
    software_version = models.CharField(max_length=64)

    # What
    action = models.CharField(max_length=16, choices=Action.choices)
    object_type = models.CharField(max_length=64, blank=True, default="")
    object_id = models.CharField(max_length=100, blank=True, default="")
    scope = models.JSONField(default=dict, blank=True)
    object_count = models.PositiveIntegerField(null=True, blank=True)

    # Why
    trigger = models.CharField(max_length=64)
    reason = models.TextField(blank=True, default="")

    # How / outcome
    step = models.CharField(max_length=64)
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    error_code = models.CharField(max_length=64, blank=True, default="")
    retry_count = models.PositiveIntegerField(default=0)
    incident_id = models.UUIDField(null=True, blank=True)
    related_event_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["occurred_at", "id"]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["operation_id"], name="ops_op_operation_idx"),
            models.Index(fields=["occurred_at"], name="ops_op_occurred_idx"),
            models.Index(fields=["object_type", "object_id"], name="ops_op_object_idx"),
            models.Index(fields=["origin_node_id", "occurred_at"], name="ops_op_node_time_idx"),
            models.Index(fields=["related_event_id"], name="ops_op_event_idx"),
            models.Index(fields=["incident_id"], name="ops_op_incident_idx"),
            models.Index(fields=["outcome", "occurred_at"], name="ops_op_outcome_idx"),
        ]
        permissions: ClassVar[list[tuple[str, str]]] = [
            ("export_operationrecord", "Can export operation records"),
            ("purge_operationrecord", "Can purge operation records past retention"),
        ]

    def __str__(self):
        return f"{self.operation_id} {self.component}.{self.step} {self.outcome}"


class BugRecord(models.Model):
    """The operational side of ONE confirmed software defect. The main
    record of the defect itself is one GitHub Issue (`github_issue`)."""

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        IN_PROGRESS = "in_progress", "Being fixed"
        FIXED_IN_CODE = "fixed_in_code", "Fixed in code"
        DEPLOYED_VERIFIED = "deployed_verified", "Deployed and verified"
        CLOSED = "closed", "Closed"
        MERGED = "merged", "Merged into another bug"

    bug_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    code = models.CharField(max_length=20, unique=True, editable=False)
    title = models.CharField(max_length=200)
    github_issue = models.PositiveIntegerField(null=True, blank=True, unique=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED)
    owner = models.CharField(max_length=100)
    affected_feature = models.CharField(max_length=160, blank=True, default="")
    root_cause = models.TextField(blank=True, default="")
    fix_ref = models.CharField(max_length=200, blank=True, default="")
    test_ref = models.CharField(max_length=300, blank=True, default="")
    deployed_version = models.CharField(max_length=64, blank=True, default="")

    # Derived from the linked incidents; recomputed on every link change.
    occurrence_count = models.PositiveIntegerField(default=0)
    first_seen_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    affected_versions = models.JSONField(default=list, blank=True)
    affected_node_count = models.PositiveIntegerField(default=0)

    reopened_count = models.PositiveIntegerField(default=0)
    merged_into = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="merged_from"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["-created_at"]

    def __str__(self):
        return f"{self.code} {self.title}"


class Incident(models.Model):
    """One occurrence. Identity and facts are fixed at creation; only the
    triage fields (status, intake_owner, cause, bug) change afterwards."""

    class Status(models.TextChoices):
        NEW = "new", "New, not yet triaged"
        OPERATIONAL = "operational", "Normal operational event"
        INVESTIGATING = "investigating", "Cause being verified"
        BUG_CONFIRMED = "bug_confirmed", "Linked to a confirmed bug"
        RESOLVED = "resolved", "Resolved, not a software bug"

    class Severity(models.TextChoices):
        INFO = "info", "Info"
        WARNING = "warning", "Warning"
        ERROR = "error", "Error"
        CRITICAL = "critical", "Critical"

    incident_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    code = models.CharField(max_length=20, unique=True, editable=False)
    operation_id = models.UUIDField()
    error_code = models.CharField(max_length=64)
    fingerprint = models.CharField(max_length=64)
    severity = models.CharField(max_length=16, choices=Severity.choices)
    component = models.CharField(max_length=64)
    entry_point = models.CharField(max_length=160)
    exception_type = models.CharField(max_length=160, blank=True, default="")
    summary = models.CharField(max_length=300)
    origin_profile = models.CharField(max_length=16)
    origin_node_id = models.UUIDField(null=True, blank=True)
    software_version = models.CharField(max_length=64)
    object_type = models.CharField(max_length=64, blank=True, default="")
    object_id = models.CharField(max_length=100, blank=True, default="")
    related_event_id = models.UUIDField(null=True, blank=True)
    occurred_at = models.DateTimeField()
    recorded_at = models.DateTimeField(auto_now_add=True)
    received_from_node = models.BooleanField(default=False)

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    intake_owner = models.CharField(max_length=100)
    cause = models.TextField(default="under_investigation")
    bug = models.ForeignKey(
        BugRecord, null=True, blank=True, on_delete=models.PROTECT, related_name="incidents"
    )

    class Meta:
        ordering: ClassVar[list[str]] = ["-occurred_at", "-id"]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["operation_id"], name="ops_inc_operation_idx"),
            models.Index(fields=["fingerprint"], name="ops_inc_fingerprint_idx"),
            models.Index(fields=["origin_node_id", "occurred_at"], name="ops_inc_node_time_idx"),
            models.Index(fields=["status", "occurred_at"], name="ops_inc_status_idx"),
            models.Index(fields=["related_event_id"], name="ops_inc_event_idx"),
        ]
        permissions: ClassVar[list[tuple[str, str]]] = [
            ("triage_incident", "Can triage incidents"),
        ]

    def __str__(self):
        return f"{self.code} {self.error_code}"


class BugFingerprint(models.Model):
    """Grouping rule: incidents with this fingerprint belong to this bug.
    One fingerprint maps to at most one bug, so a recurrence can never be
    filed under two main records."""

    fingerprint = models.CharField(max_length=64, unique=True)
    bug = models.ForeignKey(BugRecord, on_delete=models.PROTECT, related_name="fingerprints")
    created_at = models.DateTimeField(auto_now_add=True)


class BugHistoryEntry(_AppendOnlyModel):
    """Append-only handling history of one bug, kept until it is closed."""

    bug = models.ForeignKey(BugRecord, on_delete=models.PROTECT, related_name="history")
    at = models.DateTimeField(auto_now_add=True)
    actor = models.CharField(max_length=100)
    event = models.CharField(max_length=32)
    detail = models.TextField(blank=True, default="")

    class Meta:
        ordering: ClassVar[list[str]] = ["at", "id"]
