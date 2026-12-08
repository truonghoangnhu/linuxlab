"""Incident triage and the bug register (ADR-016 section 5).

Incidents can be received, classified and handed to a person at any time,
on any instance, with or without GitHub.

A bug is different. From the moment a record says `confirmed` until it is
closed, it has EXACTLY ONE owner and EXACTLY ONE main GitHub Issue of this
project's repository:

* a suspected defect starts as a `draft` (owner assigned, incidents
  grouped). A draft is not a confirmed bug and needs no Issue -- this is
  what makes work possible while GitHub is unreachable;
* confirm_bug() is the ONLY way into `confirmed`. Under a row lock it
  requires an owner, asks the configured verifier (linuxlab.ops.github)
  that the number is an open Issue of the repository, and records it.
  If GitHub cannot be asked, nothing is confirmed;
* the database itself refuses a confirmed-or-later record without owner or
  Issue (check constraint), and one Issue for two bugs (unique column) --
  so the rule also holds for concurrent operators and for any code path
  that forgets it;
* existing records from an earlier version that lack an owner or Issue
  are flagged `legacy_missing_issue`. They stay in reconcile_list() until
  they have both an owner and a main Issue.

Lifecycle, with what each step must state:

    draft -> confirmed          (owner + verified main Issue)
          -> in_progress
          -> fixed_in_code      (root cause, fix PR/commit, proving test)
          -> deployed_verified  (deployed version)
          -> closed

"Fixed in code" and "deployed and verified" are different states on
purpose. An occurrence that arrives after `deployed_verified` or `closed`
reopens the SAME record -- back to `confirmed`, same owner, same Issue,
`reopened_count` incremented -- so the maintainer sees the whole story.

Bug records live on Central only, so there is never a second main record.
Every change appends a BugHistoryEntry; nothing here edits history.
"""

import uuid

from django.conf import settings
from django.db import IntegrityError, transaction

from . import github, trace
from .models import BugFingerprint, BugHistoryEntry, BugRecord, Incident, OperationRecord

_ORDER = [
    BugRecord.Status.CONFIRMED,
    BugRecord.Status.IN_PROGRESS,
    BugRecord.Status.FIXED_IN_CODE,
    BugRecord.Status.DEPLOYED_VERIFIED,
    BugRecord.Status.CLOSED,
]
_REOPEN_ON_RECURRENCE = {BugRecord.Status.DEPLOYED_VERIFIED, BugRecord.Status.CLOSED}
_CONFIRMED = set(BugRecord.CONFIRMED_STATUSES)
ISSUE_URL = github.ISSUE_URL


class BugError(ValueError):
    """A bug-register rule was violated; the message is safe to show."""


def _require_register():
    if getattr(settings, "LINUXLAB_PROFILE", "") == "node":
        raise BugError("bug records are kept on Central; a Node only files and triages incidents")


def _clean(value, what, limit):
    value = (value or "").strip()
    if not value:
        raise BugError(f"{what} is required")
    return value[:limit]


def _history(bug, actor, event, detail=""):
    BugHistoryEntry.objects.create(bug=bug, actor=str(actor)[:100], event=event, detail=detail)


def _audit(step, *, object_type, object_id, actor, reason="", outcome=OperationRecord.Outcome.SUCCESS):
    # Register changes are privileged: their trace is written in the same
    # transaction as the change (required=True).
    trace.record_step(
        step,
        required=True,
        component="ops",
        action=OperationRecord.Action.ADMIN,
        object_type=object_type,
        object_id=object_id,
        reason=reason,
        outcome=outcome,
        **({} if trace.current_operation() else {"actor_kind": "operator", "actor_id": str(actor)}),
    )


def recompute(bug):
    """Refresh the figures a bug derives from its incidents."""
    incidents = list(bug.incidents.all().order_by("occurred_at"))
    bug.occurrence_count = len(incidents)
    bug.first_seen_at = incidents[0].occurred_at if incidents else None
    bug.last_seen_at = incidents[-1].occurred_at if incidents else None
    bug.affected_versions = sorted({incident.software_version for incident in incidents})
    bug.affected_node_count = len(
        {incident.origin_node_id for incident in incidents if incident.origin_node_id}
    )
    bug.save(
        update_fields=[
            "occurrence_count", "first_seen_at", "last_seen_at", "affected_versions",
            "affected_node_count", "updated_at",
        ]
    )  # fmt: skip


def _resolve(bug):
    while bug.status == BugRecord.Status.MERGED and bug.merged_into_id:
        bug = bug.merged_into
    return bug


def _link(bug, incident):
    incident.bug = bug
    incident.status = (
        Incident.Status.BUG_CONFIRMED if bug.status in _CONFIRMED else Incident.Status.INVESTIGATING
    )
    incident.save(update_fields=["bug", "status"])


# --- incidents ------------------------------------------------------------


@transaction.atomic
def triage_incident(incident, *, actor, status=None, intake_owner=None, cause=None, assigned_to=None):
    """Receive and classify an incident and hand it to a person. Works on
    every instance and needs nothing outside LinuxLab."""
    # The incident may have been linked or split since the caller fetched it.
    incident.refresh_from_db(from_queryset=Incident.objects.select_for_update())
    changes = []
    if assigned_to is not None:
        incident.assigned_to = _clean(assigned_to, "assignee", 100)
        changes.append(f"assigned_to={incident.assigned_to}")
    if status is not None:
        if status not in Incident.Status.values:
            raise BugError(f"unknown incident status: {status}")
        if status == Incident.Status.BUG_CONFIRMED and (
            incident.bug_id is None or incident.bug.status not in _CONFIRMED
        ):
            raise BugError("the incident must be linked to a confirmed bug before setting bug_confirmed")
        incident.status = status
        changes.append(f"status={status}")
    if intake_owner is not None:
        incident.intake_owner = _clean(intake_owner, "intake owner", 100)
        changes.append(f"intake_owner={incident.intake_owner}")
    if cause is not None:
        incident.cause = _clean(cause, "cause", 2000)
        changes.append("cause updated")
    if not changes:
        raise BugError("nothing to change")
    incident.save(update_fields=["status", "intake_owner", "cause", "assigned_to"])
    _audit(
        "incident.triaged", object_type="incident", object_id=incident.code, actor=actor,
        reason="; ".join(changes),
    )  # fmt: skip
    return incident


def attach_to_known_bug(incident):
    """Called for every new incident: if its fingerprint already belongs
    to a bug, file it there -- and reopen that bug if it was thought to be
    deployed or closed. Returns the bug or None."""
    mapping = BugFingerprint.objects.select_related("bug").filter(fingerprint=incident.fingerprint).first()
    if mapping is None:
        return None
    bug = _resolve(mapping.bug)
    _link(bug, incident)
    if bug.status in _REOPEN_ON_RECURRENCE:
        previous = bug.status
        bug.status = BugRecord.Status.CONFIRMED
        bug.reopened_count += 1
        bug.save(update_fields=["status", "reopened_count", "updated_at"])
        issue = f"; reopen GitHub issue #{bug.github_issue}" if bug.github_issue else ""
        _history(
            bug, "system", "reopened",
            f"recurrence {incident.code} on version {incident.software_version} after status {previous}{issue}",
        )  # fmt: skip
    else:
        _history(bug, "system", "occurrence", f"{incident.code} on version {incident.software_version}")
    recompute(bug)
    return bug


# --- bugs -----------------------------------------------------------------


def _verify_issue(issue_number, verifier):
    if type(issue_number) is not int or issue_number < 1:
        raise BugError("issue number must be a positive integer")
    verify = verifier or github.current_verifier()
    try:
        verify(issue_number)
    except github.IssueRejected as exc:
        raise BugError(f"#{issue_number} cannot be the main Issue: {exc}") from None
    except github.IssueCheckUnavailable:
        raise BugError(
            f"GitHub could not be asked about #{issue_number}; nothing was confirmed. "
            "The record stays as it is -- try again when GitHub is reachable"
        ) from None


def _record_issue(bug, issue_number):
    """Write the Issue number; the unique column is the final arbiter when
    two operators race for the same Issue."""
    clash = BugRecord.objects.filter(github_issue=issue_number).exclude(pk=bug.pk).first()
    if clash is not None:
        raise BugError(f"issue #{issue_number} is already the main record of {clash.code}")
    bug.github_issue = issue_number
    try:
        with transaction.atomic():
            bug.save()
    except IntegrityError:
        raise BugError(f"issue #{issue_number} is already the main record of another bug") from None


def open_bug(*, incident, title, owner, actor, affected_feature="", github_issue=None, verifier=None):
    """Record a suspected defect from one incident, as a DRAFT with its
    owner, and file every unassigned incident of the same signature under
    it. Needs nothing from GitHub. With `github_issue` the draft is
    confirmed in the same call (see confirm_bug)."""
    _require_register()
    try:
        with transaction.atomic():
            bug = _open_draft(incident, title, owner, actor, affected_feature)
    except IntegrityError:
        # Two operators opened a record for the same signature at once; the
        # unique fingerprint let exactly one through.
        raise BugError("another record was just opened for this failure signature; link to it instead") from None
    if github_issue is not None:
        bug = confirm_bug(bug, github_issue, actor=actor, verifier=verifier)
    return bug


def _open_draft(incident, title, owner, actor, affected_feature):
    # Lock every incident of this signature, always in the same order, before
    # anything else: two operators opening a record for the same defect then
    # queue up instead of deadlocking, and the second one sees the first's
    # record.
    locked = list(
        Incident.objects.select_for_update().filter(fingerprint=incident.fingerprint).order_by("pk")
    )
    incident = next(row for row in locked if row.pk == incident.pk)
    if incident.bug_id is not None:
        raise BugError(f"{incident.code} already belongs to {incident.bug.code}")
    existing = BugFingerprint.objects.select_related("bug").filter(fingerprint=incident.fingerprint).first()
    if existing is not None:
        raise BugError(
            f"this failure signature already belongs to {_resolve(existing.bug).code}; "
            "link the incident to it instead of opening a second record"
        )
    bug_id = uuid.uuid4()
    bug = BugRecord.objects.create(
        bug_id=bug_id,
        code=trace.bug_code(bug_id),
        title=_clean(title, "title", 200),
        owner=_clean(owner, "owner", 100),
        status=BugRecord.Status.DRAFT,
        affected_feature=(affected_feature or f"{incident.component} / {incident.entry_point}")[:160],
    )
    BugFingerprint.objects.create(fingerprint=incident.fingerprint, bug=bug)
    count = 0
    for sibling in Incident.objects.filter(fingerprint=incident.fingerprint, bug__isnull=True):
        sibling.bug = bug
        sibling.status = Incident.Status.INVESTIGATING  # grouped under a draft: not yet a confirmed bug
        sibling.save(update_fields=["bug", "status"])
        count += 1
    recompute(bug)
    _history(bug, actor, "drafted", f"from {incident.code}; {count} incident(s) grouped; owner {bug.owner}")
    _audit("bug.drafted", object_type="bug", object_id=bug.code, actor=actor, reason=f"from {incident.code}")
    return bug


def confirm_bug(bug, issue_number, *, actor, verifier=None):
    """The one way a record becomes a confirmed bug: one owner and one
    verified main GitHub Issue, recorded together under a row lock. Two
    operators confirming the same draft at once: the second finds it
    already confirmed and is refused."""
    _require_register()
    _verify_issue(issue_number, verifier)  # before taking the lock: it is a network call
    with transaction.atomic():
        bug = BugRecord.objects.select_for_update().get(pk=bug.pk)
        if bug.status != BugRecord.Status.DRAFT:
            issue = f" with main issue #{bug.github_issue}" if bug.github_issue else ""
            raise BugError(f"{bug.code} is already {bug.status}{issue}")
        if not bug.owner.strip():
            raise BugError("a bug needs an owner before it can be confirmed")
        bug.status = BugRecord.Status.CONFIRMED
        _record_issue(bug, issue_number)
        Incident.objects.filter(bug=bug).update(status=Incident.Status.BUG_CONFIRMED)
        _history(bug, actor, "confirmed", f"main issue #{issue_number}; owner {bug.owner}")
        _audit(
            "bug.confirmed", object_type="bug", object_id=bug.code, actor=actor,
            reason=f"#{issue_number}; owner {bug.owner}",
        )  # fmt: skip
    return bug


@transaction.atomic
def withdraw_bug(bug, *, actor, reason):
    """A draft that turned out not to be a defect: release its incidents
    and its signature. Only a draft can be withdrawn."""
    _require_register()
    bug = BugRecord.objects.select_for_update().get(pk=bug.pk)
    if bug.status != BugRecord.Status.DRAFT:
        raise BugError(f"{bug.code} is {bug.status}; only a draft can be withdrawn")
    reason = _clean(reason, "reason", 500)
    Incident.objects.filter(bug=bug).update(bug=None, status=Incident.Status.INVESTIGATING)
    BugFingerprint.objects.filter(bug=bug).delete()
    bug.status = BugRecord.Status.WITHDRAWN
    bug.save(update_fields=["status", "updated_at"])
    recompute(bug)
    _history(bug, actor, "withdrawn", reason)
    _audit("bug.withdrawn", object_type="bug", object_id=bug.code, actor=actor, reason=reason)
    return bug


@transaction.atomic
def assign_owner(bug, owner, *, actor):
    """Hand the bug to another person. There is always exactly one owner;
    every hand-over is kept in the history."""
    _require_register()
    bug = BugRecord.objects.select_for_update().get(pk=bug.pk)
    previous = bug.owner
    bug.owner = _clean(owner, "owner", 100)
    if bug.github_issue is not None:
        bug.legacy_missing_issue = False
    bug.save(update_fields=["owner", "legacy_missing_issue", "updated_at"])
    _history(bug, actor, "assigned", f"{previous} -> {bug.owner}")
    _audit("bug.assigned", object_type="bug", object_id=bug.code, actor=actor, reason=f"{previous} -> {bug.owner}")
    return bug


def attach_issue(bug, issue_number, *, actor, verifier=None):
    """Attach the real main Issue to a record that an earlier version
    confirmed without one (`legacy_missing_issue`). Clears the flag for
    good; from then on the record is under the full rule."""
    _require_register()
    _verify_issue(issue_number, verifier)
    with transaction.atomic():
        bug = BugRecord.objects.select_for_update().get(pk=bug.pk)
        if bug.github_issue is not None:
            raise BugError(f"{bug.code} already has main issue #{bug.github_issue}")
        if not bug.legacy_missing_issue:
            raise BugError(f"{bug.code} is {bug.status}; use `confirm` for a draft")
        if not bug.owner.strip():
            raise BugError("assign an owner first")
        bug.legacy_missing_issue = False
        _record_issue(bug, issue_number)
        _history(bug, actor, "issue_linked", f"#{issue_number} (reconciled record of an earlier version)")
        _audit("bug.issue_linked", object_type="bug", object_id=bug.code, actor=actor, reason=f"#{issue_number}")
    return bug


def reconcile_list():
    """Records that say they are confirmed bugs but lack an owner or a
    main Issue -- the leftovers of an earlier version, for the Owner to
    reconcile. An empty list is the healthy state."""
    from django.db.models import Q

    return list(
        BugRecord.objects.filter(status__in=BugRecord.CONFIRMED_STATUSES)
        .filter(Q(github_issue__isnull=True) | Q(owner="") | Q(legacy_missing_issue=True))
        .order_by("created_at")
    )


@transaction.atomic
def set_status(bug, status, *, actor, root_cause=None, fix_ref=None, test_ref=None, deployed_version=None, note=""):
    """Advance a bug exactly one lifecycle step, with the facts that step
    requires. Going back happens only by recurrence (attach_to_known_bug)
    or reopen()."""
    _require_register()
    bug = BugRecord.objects.select_for_update().get(pk=bug.pk)
    if bug.status == BugRecord.Status.MERGED:
        raise BugError(f"{bug.code} was merged into {_resolve(bug).code}")
    if bug.status in (BugRecord.Status.DRAFT, BugRecord.Status.WITHDRAWN):
        raise BugError(f"{bug.code} is {bug.status}; confirm it with its main GitHub Issue first")
    if status not in _ORDER:
        raise BugError(f"unknown bug status: {status}")
    if _ORDER.index(status) != _ORDER.index(bug.status) + 1:
        raise BugError(
            f"{bug.code} is {bug.status}; the next step is "
            f"{_ORDER[min(_ORDER.index(bug.status) + 1, len(_ORDER) - 1)]}"
        )
    if root_cause is not None:
        bug.root_cause = root_cause.strip()[:4000]
    if fix_ref is not None:
        bug.fix_ref = fix_ref.strip()[:200]
    if test_ref is not None:
        bug.test_ref = test_ref.strip()[:300]
    if deployed_version is not None:
        bug.deployed_version = deployed_version.strip()[:64]
    if status == BugRecord.Status.FIXED_IN_CODE and not (bug.root_cause and bug.fix_ref and bug.test_ref):
        raise BugError("fixed_in_code needs the verified root cause, the fix PR/commit and the proving test")
    if status == BugRecord.Status.DEPLOYED_VERIFIED and not bug.deployed_version:
        raise BugError("deployed_verified needs the deployed version")
    previous = bug.status
    bug.status = status
    bug.save()
    _history(bug, actor, "status", f"{previous} -> {status}" + (f"; {note}" if note else ""))
    _audit("bug.status", object_type="bug", object_id=bug.code, actor=actor, reason=f"{previous} -> {status}")
    return bug


@transaction.atomic
def reopen(bug, *, actor, reason):
    _require_register()
    if bug.status not in (BugRecord.Status.FIXED_IN_CODE, *_REOPEN_ON_RECURRENCE):
        raise BugError(f"{bug.code} is {bug.status}; nothing to reopen")
    previous = bug.status
    bug.status = BugRecord.Status.CONFIRMED
    bug.reopened_count += 1
    bug.save(update_fields=["status", "reopened_count", "updated_at"])
    _history(bug, actor, "reopened", f"after {previous}: {_clean(reason, 'reason', 500)}")
    _audit("bug.reopened", object_type="bug", object_id=bug.code, actor=actor, reason=reason)
    return bug


@transaction.atomic
def link_incident(bug, incident, *, actor, adopt_signature=False):
    """File one more incident under a bug by hand. With adopt_signature the
    incident's fingerprint is added to the bug so later occurrences group
    automatically."""
    _require_register()
    bug = _resolve(bug)
    if incident.bug_id == bug.pk:
        raise BugError(f"{incident.code} already belongs to {bug.code}")
    if incident.bug_id is not None:
        raise BugError(f"{incident.code} belongs to {incident.bug.code}; split it from there first")
    _link(bug, incident)
    if adopt_signature:
        mapping, created = BugFingerprint.objects.get_or_create(
            fingerprint=incident.fingerprint, defaults={"bug": bug}
        )
        if not created and mapping.bug_id != bug.pk:
            raise BugError(f"that failure signature already belongs to {_resolve(mapping.bug).code}")
    recompute(bug)
    _history(bug, actor, "incident_linked", incident.code)
    _audit("bug.incident_linked", object_type="bug", object_id=bug.code, actor=actor, reason=incident.code)
    return bug


@transaction.atomic
def split_incident(incident, *, actor, reason, release_signature=False):
    """Undo a wrong grouping: take one incident out of its bug. With
    release_signature the fingerprint stops pointing at that bug, so the
    next occurrence is triaged afresh."""
    _require_register()
    if incident.bug_id is None:
        raise BugError(f"{incident.code} is not grouped under any bug")
    bug = incident.bug
    incident.bug = None
    incident.status = Incident.Status.INVESTIGATING
    incident.save(update_fields=["bug", "status"])
    if release_signature:
        BugFingerprint.objects.filter(fingerprint=incident.fingerprint, bug=bug).delete()
    recompute(bug)
    detail = f"{incident.code}: {_clean(reason, 'reason', 500)}"
    _history(bug, actor, "incident_split", detail + ("; signature released" if release_signature else ""))
    _audit("bug.incident_split", object_type="bug", object_id=bug.code, actor=actor, reason=detail)
    return bug


@transaction.atomic
def merge_bugs(source, target, *, actor, reason):
    """Two records turned out to be one defect: move everything from
    `source` into `target`. `source` stays as a pointer (status merged) so
    its code and its GitHub Issue number still resolve."""
    _require_register()
    source, target = _resolve(source), _resolve(target)
    if source.pk == target.pk:
        raise BugError("cannot merge a bug into itself")
    for record in (source, target):
        if record.status == BugRecord.Status.WITHDRAWN:
            raise BugError(f"{record.code} was withdrawn")
    if source.status in _CONFIRMED and target.status not in _CONFIRMED:
        raise BugError(
            f"{source.code} is a confirmed bug with its own Issue and {target.code} is not; "
            "merge the draft into the confirmed record instead"
        )
    reason = _clean(reason, "reason", 500)
    moved = 0
    for incident in source.incidents.all():
        _link(target, incident)
        moved += 1
    BugFingerprint.objects.filter(bug=source).update(bug=target)
    source.status = BugRecord.Status.MERGED
    source.merged_into = target
    source.save(update_fields=["status", "merged_into", "updated_at"])
    recompute(source)
    recompute(target)
    duplicate = f"; close issue #{source.github_issue} as a duplicate" if source.github_issue else ""
    _history(source, actor, "merged", f"into {target.code}: {reason}{duplicate}")
    _history(target, actor, "merged_from", f"{source.code} ({moved} incident(s)): {reason}")
    _audit("bug.merged", object_type="bug", object_id=target.code, actor=actor, reason=f"{source.code}: {reason}")
    return target


def issue_body(bug) -> str:
    """A sanitized technical description for the PUBLIC GitHub Issue: codes,
    components, versions and counts only. No Node or school identity, no
    learner or account identifier, no incident or operation id, no free
    text typed during triage."""
    incidents = list(bug.incidents.all())
    signatures = sorted(
        {
            (item.error_code, item.component, item.entry_point, item.exception_type or "-")
            for item in incidents
        }
    )
    lines = [
        "### LinuxLab defect",
        "",
        f"- LinuxLab bug record: `{bug.code}`",
        f"- Occurrences: {bug.occurrence_count} on {bug.affected_node_count} Node(s)",
        f"- Affected versions: {', '.join(bug.affected_versions) or '-'}",
        "",
        "| Error code | Component | Entry point | Exception type |",
        "| --- | --- | --- | --- |",
    ]
    lines += [f"| `{code}` | {component} | `{entry}` | `{exc}` |" for code, component, entry, exc in signatures]
    lines += [
        "",
        "Operational detail (which Node, which operation, when) stays in the LinuxLab",
        "operations lookup, which is access-controlled. Do not paste it here.",
    ]
    return "\n".join(lines) + "\n"
