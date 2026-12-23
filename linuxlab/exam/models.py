"""Exam Engine models (spec section 14; ADR-017).

linuxlab.exam owns these models and nothing else writes them. Phase 2
backlog E2 adds Exam and ExamVersion, E3 ExamSession and ExamCandidate,
E4 ExamEvent, E6 ExamAttempt, E7 the attempt's state and deadline, E8
ExamResponse, E9 ExamSubmission and ExamGrading, E10 ExamStaffAccess and
ExamWorkstation, E11 ExamPackageImport and ExamPackageUnlockAttempt, E19
ExamKioskCredential.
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

    Written through linuxlab.exam.sessions, linuxlab.exam.access and
    linuxlab.exam.clock only. `state` moves forward only -- planned, open,
    closed -- and each move has its ExamEvent. Candidates can sign in only
    while it is open (ADR-018 point 2). `codes_issued_at` marks the moment
    the access codes were issued, from which the roster is frozen.

    Opening a session does not release its paper. `paper_released_at` is
    the moment the paper was released, by command or at
    `paper_release_scheduled_at`; no candidate receives a question before
    it (requirement R13), and every deadline counts from it.

    `purpose` and `protection_level` are the conditions the session is
    sat under (ADR-020 points 4 and 5): set when it is planned, never
    changed afterwards, and stated in its dossier. Which pairs a session
    may be planned and opened under is decided in
    linuxlab.exam.conditions.
    """

    class State(models.TextChoices):
        PLANNED = "planned", "Planned"
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    class Purpose(models.TextChoices):
        MOCK = "mock", "Mock"
        GRADED = "graded", "Graded"

    class ProtectionLevel(models.TextChoices):
        SUPERVISED = "supervised", "Supervised"
        KIOSK = "kiosk", "Kiosk"

    exam_version = models.ForeignKey(ExamVersion, on_delete=models.PROTECT, related_name="sessions")
    name = models.CharField(max_length=255)
    context = models.OneToOneField(
        "identity.LearningContext", on_delete=models.PROTECT, related_name="+"
    )
    state = models.CharField(max_length=20, choices=State.choices, default=State.PLANNED)
    purpose = models.CharField(max_length=20, choices=Purpose.choices, default=Purpose.MOCK)
    protection_level = models.CharField(
        max_length=20, choices=ProtectionLevel.choices, default=ProtectionLevel.SUPERVISED
    )
    codes_issued_at = models.DateTimeField(null=True, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    paper_release_scheduled_at = models.DateTimeField(null=True, blank=True)
    paper_released_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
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
    # The candidate's credential for this session (ADR-018 point 2): only
    # the hash of the access code, made by Django's password hasher. Empty
    # until codes are issued. The two fields after it throttle guessing.
    access_code_hash = models.CharField(max_length=255, blank=True, default="")
    failed_sign_ins = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    # The one client the candidate is signed in on (ADR-018 point 3): an
    # identifier drawn at sign-in and held by that browser's server-side
    # session. Empty before the first sign-in and after the invigilator
    # allowed a move. Written only by linuxlab.exam.access.
    active_client = models.UUIDField(null=True, blank=True)
    # The label of the registered workstation of the last sign-in (ADR-020
    # point 3), for the invigilator's screen.
    workstation = models.CharField(max_length=100, blank=True, default="")
    # The last request of that client, and since when the Node counts the
    # candidate as out of contact (ADR-020 point 2). Written only by
    # linuxlab.exam.signals.
    last_seen_at = models.DateTimeField(null=True, blank=True)
    contact_lost_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["session", "candidate_number"],
                name="unique_exam_candidate_number_per_session",
            ),
        ]


class ExamStaffAccess(models.Model):
    """The credential of one staff member for one session on this Node
    (ADR-018 point 4): the hash of a session-scoped access code, issued
    and stored exactly like a candidate's. No password of any account is
    involved (invariant 14). The staff member is named by the account's
    public_id; who holds which role stays in identity.

    Written only by linuxlab.exam.staff.
    """

    session = models.ForeignKey(ExamSession, on_delete=models.PROTECT, related_name="staff_access")
    account_public_id = models.UUIDField()
    access_code_hash = models.CharField(max_length=255)
    failed_sign_ins = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    issued_at = models.DateTimeField()

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["session", "account_public_id"],
                name="unique_exam_staff_access_per_session_account",
            ),
        ]


class ExamWorkstation(models.Model):
    """A machine of the room that was prepared for exam sessions (ADR-020
    point 3). It belongs to the Node, not to one session. Registration
    puts an opaque token in a long-lived cookie on the machine and keeps
    only the token's hash here; the label -- "M12" -- is what events
    record and what people say.

    Registration identifies a machine. It proves nothing about the state
    of that machine. Written only by linuxlab.exam.workstations.
    """

    label = models.CharField(max_length=20, unique=True)
    token_hash = models.CharField(max_length=64, unique=True)
    registered_at = models.DateTimeField()


_CREDENTIAL_KEPT = "an ExamKioskCredential is never deleted: revoking it is what ends it"


class ExamKioskCredentialQuerySet(models.QuerySet):
    def delete(self):
        raise ValueError(_CREDENTIAL_KEPT)


class ExamKioskCredential(StableIdentityModel):
    """One client certificate this Node issued to one workstation for the
    kiosk protection level (Phase 2 backlog E19; ADR-020 points 4 and 6).
    The Node keeps the SHA-256 fingerprint of the certificate and its
    dates; the private key never leaves the workstation and is not here.

    A workstation has at most one that is not revoked. A row is kept for
    good: an event of a session names it by public_id. Written only by
    linuxlab.exam.kiosk.
    """

    workstation_label = models.CharField(max_length=20, db_index=True)
    fingerprint = models.CharField(max_length=64, unique=True)
    not_before = models.DateTimeField()
    not_after = models.DateTimeField()
    issued_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.TextField(blank=True, default="")

    objects = models.Manager.from_queryset(ExamKioskCredentialQuerySet)()

    class Meta:
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["workstation_label"],
                condition=Q(revoked_at__isnull=True),
                name="unique_exam_kiosk_credential_in_force",
            ),
        ]

    def delete(self, *args, **kwargs):
        raise ValueError(_CREDENTIAL_KEPT)


class ExamEventQuerySet(models.QuerySet):
    """Blocks every bulk write path of ExamEvent (the
    ImmutableArtifactQuerySet pattern). Reads are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(
            "ExamEvent cannot be created through QuerySet.bulk_create(); "
            "linuxlab.exam.events.record_event() is the only writer"
        )

    def update(self, **kwargs):
        raise ValueError("ExamEvent is append-only: an event is never changed")

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError("ExamEvent is append-only: an event is never changed")

    def delete(self):
        raise ValueError("ExamEvent is append-only: an event is never deleted")


class ExamEvent(models.Model):
    """The exam's own audit record (ADR-017 point 7; requirement R39): who,
    in what role, did what to what, when by the Node's clock, from which
    workstation and why.

    Append-only. linuxlab.exam.events.record_event() is the only writer;
    every ordinary ORM write, update and delete is rejected here. Within a
    session, `sequence` runs from 1 without gaps and each event holds the
    hash of the one before it, so a changed or missing event shows in
    linuxlab.exam.events.verify_event_chain() and in any export.

    Distributed identity is ExamSession.public_id + sequence. Actor and
    target are named by kind and public_id only; no name or other personal
    detail is stored in an event.
    """

    session = models.ForeignKey(ExamSession, on_delete=models.PROTECT, related_name="events")
    sequence = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    occurred_at = models.DateTimeField()
    actor_kind = models.CharField(max_length=20)
    actor_public_id = models.UUIDField(null=True, blank=True)
    role = models.CharField(max_length=100, blank=True, default="")
    action = models.CharField(max_length=100)
    target_kind = models.CharField(max_length=50, blank=True, default="")
    target_public_id = models.UUIDField(null=True, blank=True)
    workstation = models.CharField(max_length=100, blank=True, default="")
    reason = models.TextField(blank=True, default="")
    # The operation of ADR-016 this event was written in, when there is one.
    operation_id = models.UUIDField(null=True, blank=True)
    details = models.JSONField(default=dict)
    previous_hash = models.CharField(max_length=64)
    event_hash = models.CharField(max_length=64)

    objects = models.Manager.from_queryset(ExamEventQuerySet)()

    class Meta:
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["session", "sequence"], name="unique_exam_event_sequence_per_session"
            ),
            models.CheckConstraint(condition=Q(sequence__gte=1), name="exam_event_sequence_gte_1"),
        ]

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(
                "ExamEvent cannot be created through ordinary application code; "
                "linuxlab.exam.events.record_event() is the only writer"
            )
        raise ValueError("ExamEvent is append-only: an event is never changed")

    def delete(self, *args, **kwargs):
        raise ValueError("ExamEvent is append-only: an event is never deleted")


_ATTEMPT_FIXED = (
    "an ExamAttempt's variant is fixed at creation, and its state and deadline "
    "change only through the services of linuxlab.exam.attempts"
)


class ExamAttemptQuerySet(models.QuerySet):
    """Blocks every bulk write path of ExamAttempt (the
    ImmutableArtifactQuerySet pattern). Reads are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(
            "ExamAttempt cannot be created through QuerySet.bulk_create(); it is "
            "created only when its candidate signs in"
        )

    def update(self, **kwargs):
        raise ValueError(_ATTEMPT_FIXED)

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError(_ATTEMPT_FIXED)

    def delete(self):
        raise ValueError("an ExamAttempt is fixed at creation and is never deleted")


class ExamAttempt(StableIdentityModel):
    """One candidate's sitting of the session's paper (ADR-017 point 4;
    spec section 14.1). There is exactly one per candidate: signing in
    again, or moving to another machine, resumes it.

    `variant` is everything needed to rebuild this candidate's paper: the
    seed, the exact question versions with their points, the order of the
    questions and of each question's choices, and the scoring policy. It
    holds no question text and no answer key. `variant_signature` is the
    SHA-256 of the order alone (without the seed), by which two candidates'
    papers can be told apart.

    The variant never changes. `state`, `started_at`, `deadline`,
    `paused_at`, `ended_at` and `end_reason` do (ADR-017 points 1 and 6):
    an attempt waits until the paper is released, is in progress until
    its deadline -- a moment on the Node's clock, the only clock -- and
    then is ended. An invigilator can move the deadline (extra time) and
    can pause the attempt; while it is paused its time does not run
    (ADR-020 point 7).

    linuxlab.exam.attempts is the only writer: ensure_attempt() creates
    the row and its state functions move it. Every ordinary ORM write,
    update and delete is rejected here.
    """

    class State(models.TextChoices):
        WAITING = "waiting", "Waiting for the paper"
        IN_PROGRESS = "in_progress", "In progress"
        PAUSED = "paused", "Paused"
        ENDED = "ended", "Ended"

    session = models.ForeignKey(ExamSession, on_delete=models.PROTECT, related_name="attempts")
    candidate = models.OneToOneField(
        ExamCandidate, on_delete=models.PROTECT, related_name="attempt"
    )
    variant = models.JSONField()
    variant_signature = models.CharField(max_length=64)
    state = models.CharField(max_length=20, choices=State.choices, default=State.WAITING)
    # When the paper became available to this candidate.
    started_at = models.DateTimeField(null=True, blank=True)
    deadline = models.DateTimeField(null=True, blank=True)
    # Set while the attempt is paused: the time left is deadline - paused_at.
    paused_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    # Why the attempt ended: "submitted" by the candidate, or "time_up".
    end_reason = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = models.Manager.from_queryset(ExamAttemptQuerySet)()

    class Meta:
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(
                "ExamAttempt cannot be created through ordinary application code; it "
                "is created only when its candidate signs in"
            )
        raise ValueError(_ATTEMPT_FIXED)

    def delete(self, *args, **kwargs):
        raise ValueError("an ExamAttempt is fixed at creation and is never deleted")


_RESPONSE_APPEND_ONLY = "ExamResponse is append-only: a save is never changed or deleted"
_RESPONSE_ONE_WRITER = (
    "ExamResponse cannot be created through ordinary application code; "
    "linuxlab.exam.responses.save_response() is the only writer"
)


class ExamResponseQuerySet(models.QuerySet):
    """Blocks every bulk write path of ExamResponse (the
    ImmutableArtifactQuerySet pattern). Reads are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(_RESPONSE_ONE_WRITER)

    def update(self, **kwargs):
        raise ValueError(_RESPONSE_APPEND_ONLY)

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError(_RESPONSE_APPEND_ONLY)

    def delete(self):
        raise ValueError(_RESPONSE_APPEND_ONLY)


class ExamResponse(models.Model):
    """One save of one answer (ADR-017 point 5; requirement R18). Every
    time a candidate answers, a row is added; the current answer to a
    question is its latest save, and the earlier ones stay as the record
    of how the paper was worked.

    Append-only. linuxlab.exam.responses.save_response() is the only
    writer; every ordinary ORM write, update and delete is rejected here.
    Within an attempt, `sequence` runs from 1 without gaps and each save
    holds the hash of the one before it, so an answer changed or removed
    outside the save path shows in
    linuxlab.exam.responses.verify_response_chain().

    `save_id` is the identifier the browser gave this save: the same save
    arriving twice is stored once. `received_at` is the Node's clock. The
    rows are local to the Node; what leaves it is the sealed submission.
    """

    attempt = models.ForeignKey(ExamAttempt, on_delete=models.PROTECT, related_name="responses")
    sequence = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    question_public_id = models.UUIDField()
    value = models.JSONField()
    save_id = models.UUIDField()
    received_at = models.DateTimeField()
    previous_hash = models.CharField(max_length=64)
    chain_hash = models.CharField(max_length=64)

    objects = models.Manager.from_queryset(ExamResponseQuerySet)()

    class Meta:
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["attempt", "sequence"], name="unique_exam_response_sequence_per_attempt"
            ),
            models.UniqueConstraint(
                fields=["attempt", "save_id"], name="unique_exam_response_save_id_per_attempt"
            ),
            models.CheckConstraint(
                condition=Q(sequence__gte=1), name="exam_response_sequence_gte_1"
            ),
        ]

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(_RESPONSE_ONE_WRITER)
        raise ValueError(_RESPONSE_APPEND_ONLY)

    def delete(self, *args, **kwargs):
        raise ValueError(_RESPONSE_APPEND_ONLY)


_SUBMISSION_SEALED = "an ExamSubmission is sealed: it is never changed or deleted"
_SUBMISSION_ONE_WRITER = (
    "ExamSubmission is created only by sealing an attempt, in linuxlab.exam.submissions"
)


class ExamSubmissionQuerySet(models.QuerySet):
    """Blocks every bulk write path of ExamSubmission (the
    ImmutableArtifactQuerySet pattern). Reads are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(_SUBMISSION_ONE_WRITER)

    def update(self, **kwargs):
        raise ValueError(_SUBMISSION_SEALED)

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError(_SUBMISSION_SEALED)

    def delete(self):
        raise ValueError(_SUBMISSION_SEALED)


class ExamSubmission(StableIdentityModel):
    """The sealed record of one attempt (ADR-017 point 5; requirement R40;
    invariant 15). There is exactly one per attempt, created when the
    candidate hands in or the time runs out.

    `payload` is the whole record -- the variant, the final answers, the
    count and last running hash of the saves, the timestamps and how it
    was sealed -- and `content_hash` the SHA-256 of its canonical
    serialization, so the hash can be recomputed from an export. It names
    the candidate by public_id only.

    Nothing edits a sealed submission. Any later administrative act -- a
    regrade, an annotation -- is a new record beside it and an ExamEvent.
    Every ordinary ORM write, update and delete is rejected here.
    """

    attempt = models.OneToOneField(ExamAttempt, on_delete=models.PROTECT, related_name="submission")
    payload = models.JSONField()
    content_hash = models.CharField(max_length=64)
    sealed_at = models.DateTimeField()
    # "submitted" or "time_up", as in the payload.
    sealed_how = models.CharField(max_length=20)

    objects = models.Manager.from_queryset(ExamSubmissionQuerySet)()

    class Meta:
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(_SUBMISSION_ONE_WRITER)
        raise ValueError(_SUBMISSION_SEALED)

    def delete(self, *args, **kwargs):
        raise ValueError(_SUBMISSION_SEALED)


_GRADING_FIXED = "an ExamGrading is never changed or deleted; a regrade adds a row"
_GRADING_ONE_WRITER = "ExamGrading is written only by the grading of linuxlab.exam.grading"


class ExamGradingQuerySet(models.QuerySet):
    """Blocks every bulk write path of ExamGrading (the
    ImmutableArtifactQuerySet pattern). Reads are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(_GRADING_ONE_WRITER)

    def update(self, **kwargs):
        raise ValueError(_GRADING_FIXED)

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError(_GRADING_FIXED)

    def delete(self):
        raise ValueError(_GRADING_FIXED)


class ExamGrading(models.Model):
    """One grading of one sealed submission (ADR-017 point 5; requirement
    R34). The first is made when the submission is sealed. A regrade --
    after a wrong answer key is corrected -- adds a row with the next
    `number` and its `reason`, and never touches an earlier row or the
    submission; the grading in force is the one with the highest number.

    `outcome` holds the result per question -- answered or not, correct or
    not, points earned, which question version it was graded by -- and
    the corrections applied. It holds no answer key. Every ordinary ORM
    write, update and delete is rejected here.

    Distributed identity is ExamSubmission.public_id + number.
    """

    submission = models.ForeignKey(
        ExamSubmission, on_delete=models.PROTECT, related_name="gradings"
    )
    number = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    graded_at = models.DateTimeField()
    reason = models.TextField(blank=True, default="")
    outcome = models.JSONField()
    score = models.DecimalField(max_digits=10, decimal_places=4)
    max_score = models.DecimalField(max_digits=10, decimal_places=4)

    objects = models.Manager.from_queryset(ExamGradingQuerySet)()

    class Meta:
        # _base_manager would otherwise be a bare, unguarded Manager
        # (Task 09 corrective).
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["submission", "number"], name="unique_exam_grading_number_per_submission"
            ),
            models.CheckConstraint(condition=Q(number__gte=1), name="exam_grading_number_gte_1"),
        ]

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(_GRADING_ONE_WRITER)
        raise ValueError(_GRADING_FIXED)

    def delete(self, *args, **kwargs):
        raise ValueError(_GRADING_FIXED)


_RECEIVED_READ_ONLY = (
    "an ExamReceivedSubmission is a read-only copy of what a Node sealed; "
    "it is never changed or deleted"
)
_RECEIVED_ONE_WRITER = (
    "ExamReceivedSubmission is written only by the receiving of linuxlab.exam.results"
)


class ExamReceivedSubmissionQuerySet(models.QuerySet):
    """Blocks every bulk write path of ExamReceivedSubmission (the
    ImmutableArtifactQuerySet pattern). Reads are untouched."""

    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(_RECEIVED_ONE_WRITER)

    def update(self, **kwargs):
        raise ValueError(_RECEIVED_READ_ONLY)

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError(_RECEIVED_READ_ONLY)

    def delete(self):
        raise ValueError(_RECEIVED_READ_ONLY)


class ExamReceivedSubmission(models.Model):
    """Central's copy of one submission a Node sealed (Phase 2 backlog
    E12; ADR-017 point 8; requirement R28; invariant 15). One row per
    submission `public_id` and per attempt, written once from the sync
    event `exam.submission.sealed` and never again: a second event for the
    same submission stores nothing, and one that disagrees with the copy
    is left unprocessed in the Inbox as evidence.

    `sealed` is the Node's ExamSubmission.payload as sent and
    `content_hash` its SHA-256, checked on receipt. `grading` is the
    outcome of the grading that was in force on the Node when the event
    was queued. The copy names the session, the candidate and the attempt
    by public_id only -- no name -- and refers to no local row, so a
    result is kept even where Central does not hold its session.

    Every ordinary ORM write, update and delete is rejected here.
    """

    submission_public_id = models.UUIDField(unique=True, editable=False)
    attempt_public_id = models.UUIDField(unique=True, editable=False)
    session_public_id = models.UUIDField(db_index=True, editable=False)
    candidate_public_id = models.UUIDField(editable=False)
    # The Node that sent it, as Central authenticated it, and the sync
    # event that carried it.
    source_node_id = models.UUIDField(editable=False)
    event_id = models.UUIDField(editable=False)
    content_hash = models.CharField(max_length=64)
    sealed = models.JSONField()
    sealed_at = models.DateTimeField()
    sealed_how = models.CharField(max_length=20)
    grading_number = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    graded_at = models.DateTimeField()
    grading = models.JSONField()
    score = models.DecimalField(max_digits=10, decimal_places=4)
    max_score = models.DecimalField(max_digits=10, decimal_places=4)
    received_at = models.DateTimeField()

    objects = models.Manager.from_queryset(ExamReceivedSubmissionQuerySet)()

    class Meta:
        base_manager_name = "objects"

    def save(self, *args, **kwargs):
        if self._state.adding:
            raise ValueError(_RECEIVED_ONE_WRITER)
        raise ValueError(_RECEIVED_READ_ONLY)

    def delete(self, *args, **kwargs):
        raise ValueError(_RECEIVED_READ_ONLY)


class ExamPackageImportQuerySet(models.QuerySet):
    def delete(self):
        raise ValueError("ExamPackageImport is never deleted: it is part of the session's record")


class ExamPackageImport(models.Model):
    """An exam package as the Node holds it (Phase 2 backlog E11; ADR-019
    points 1, 4 and 8). The row is the package file itself -- signed and
    still ENCRYPTED -- and the few facts its public manifest states. It
    holds nothing of the paper: until the package is unlocked the Node's
    database knows a session id, a time and ciphertext.

    LOCKED from import. UNLOCKED once the session unlock code was typed,
    not before `unlock_not_before`, and the session was installed.
    SUPERSEDED when a newer package of the same session was imported
    before this one was unlocked (a lost code: Central builds again).

    Written only by linuxlab.exam.packages. Never deleted.
    """

    class State(models.TextChoices):
        LOCKED = "locked", "Locked"
        UNLOCKED = "unlocked", "Unlocked"
        SUPERSEDED = "superseded", "Superseded"

    package_uuid = models.UUIDField(unique=True, editable=False)
    exam_session_public_id = models.UUIDField(db_index=True, editable=False)
    target_node_id = models.UUIDField(editable=False)
    unlock_not_before = models.DateTimeField()
    # The fingerprint of the Node key the package was encrypted to.
    recipient_key_sha256 = models.CharField(max_length=64)
    package_bytes = models.BinaryField()
    package_sha256 = models.CharField(max_length=64)
    state = models.CharField(max_length=20, choices=State.choices, default=State.LOCKED)
    imported_at = models.DateTimeField()
    unlocked_at = models.DateTimeField(null=True, blank=True)

    objects = models.Manager.from_queryset(ExamPackageImportQuerySet)()

    class Meta:
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(state__in=["locked", "unlocked", "superseded"]),
                name="exam_package_import_state_allowed_values",
            ),
            # One package waits for its code per session; one was opened.
            models.UniqueConstraint(
                fields=["exam_session_public_id"],
                condition=Q(state="locked"),
                name="unique_locked_exam_package_per_session",
            ),
            models.UniqueConstraint(
                fields=["exam_session_public_id"],
                condition=Q(state="unlocked"),
                name="unique_unlocked_exam_package_per_session",
            ),
        ]

    def delete(self, *args, **kwargs):
        raise ValueError("ExamPackageImport is never deleted: it is part of the session's record")


_UNLOCK_ATTEMPT_APPEND_ONLY = (
    "ExamPackageUnlockAttempt is append-only; linuxlab.exam.packages is the only writer"
)


class ExamPackageUnlockAttemptQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        raise ValueError(_UNLOCK_ATTEMPT_APPEND_ONLY)

    def update(self, **kwargs):
        raise ValueError(_UNLOCK_ATTEMPT_APPEND_ONLY)

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValueError(_UNLOCK_ATTEMPT_APPEND_ONLY)

    def delete(self):
        raise ValueError(_UNLOCK_ATTEMPT_APPEND_ONLY)


class ExamPackageUnlockAttempt(models.Model):
    """One attempt to unlock an exam package and how it ended (ADR-019
    point 8). Before a package is unlocked its session does not exist on
    the Node, so there is no session log to write to: attempts are kept
    here, and copied into the session's ExamEvent log, in order, at the
    moment the package is unlocked.

    `outcome` is "unlocked" or the reason of the refusal. The code that
    was typed is never stored. Append-only.
    """

    package = models.ForeignKey(
        ExamPackageImport, on_delete=models.PROTECT, related_name="unlock_attempts"
    )
    attempted_at = models.DateTimeField()
    outcome = models.CharField(max_length=30)
    workstation = models.CharField(max_length=100, blank=True, default="")

    objects = models.Manager.from_queryset(ExamPackageUnlockAttemptQuerySet)()

    class Meta:
        base_manager_name = "objects"

    def save(self, *args, **kwargs):
        raise ValueError(_UNLOCK_ATTEMPT_APPEND_ONLY)

    def delete(self, *args, **kwargs):
        raise ValueError(_UNLOCK_ATTEMPT_APPEND_ONLY)
