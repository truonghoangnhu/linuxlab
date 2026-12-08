"""Incident triage and the bug register (ADR-016 section 5).

One confirmed defect = one BugRecord = one GitHub Issue = one owner at a
time. Incidents are occurrences; many incidents, on many Nodes and
versions, group under one bug through its fingerprints. Every change to a
bug appends a BugHistoryEntry; nothing here edits history.

Bug records live on Central only: a Node files and triages incidents, and
Central -- where incidents from every Node arrive -- is the one place a
bug can be confirmed, so there is never a second "main record".

Lifecycle, in order, with what each step must state:

    confirmed -> in_progress -> fixed_in_code   (root cause, fix PR/commit, proving test)
              -> deployed_verified              (deployed version)
              -> closed

"Fixed in code" and "deployed and verified" are different states on
purpose. An occurrence that arrives after `deployed_verified` or `closed`
reopens the SAME record (status back to `confirmed`, `reopened_count`
incremented, history entry naming the incident) instead of starting a new
one, so the maintainer sees the whole story.
"""

import uuid

from django.conf import settings
from django.db import transaction

from . import trace
from .models import BugFingerprint, BugHistoryEntry, BugRecord, Incident, OperationRecord

_ORDER = [
    BugRecord.Status.CONFIRMED,
    BugRecord.Status.IN_PROGRESS,
    BugRecord.Status.FIXED_IN_CODE,
    BugRecord.Status.DEPLOYED_VERIFIED,
    BugRecord.Status.CLOSED,
]
_REOPEN_ON_RECURRENCE = {BugRecord.Status.DEPLOYED_VERIFIED, BugRecord.Status.CLOSED}
ISSUE_URL = "https://github.com/truonghoangnhu/linuxlab/issues/{number}"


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
    incident.status = Incident.Status.BUG_CONFIRMED
    incident.save(update_fields=["bug", "status"])


# --- incidents ------------------------------------------------------------


@transaction.atomic
def triage_incident(incident, *, actor, status=None, intake_owner=None, cause=None):
    """Classify an incident: who takes it, what it is, what caused it."""
    changes = []
    if status is not None:
        if status not in Incident.Status.values:
            raise BugError(f"unknown incident status: {status}")
        if status == Incident.Status.BUG_CONFIRMED and incident.bug_id is None:
            raise BugError("link the incident to a bug instead of setting bug_confirmed by hand")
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
    incident.save(update_fields=["status", "intake_owner", "cause"])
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
        _history(
            bug, "system", "reopened",
            f"recurrence {incident.code} on version {incident.software_version} after status {previous}",
        )  # fmt: skip
    else:
        _history(bug, "system", "occurrence", f"{incident.code} on version {incident.software_version}")
    recompute(bug)
    return bug


# --- bugs -----------------------------------------------------------------


@transaction.atomic
def open_bug(*, incident, title, owner, actor, affected_feature="", github_issue=None):
    """Confirm a defect from one incident. Creates the single BugRecord for
    the incident's fingerprint and files every unassigned incident with the
    same fingerprint under it."""
    _require_register()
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
        affected_feature=(affected_feature or f"{incident.component} / {incident.entry_point}")[:160],
        github_issue=github_issue,
    )
    BugFingerprint.objects.create(fingerprint=incident.fingerprint, bug=bug)
    siblings = Incident.objects.filter(fingerprint=incident.fingerprint, bug__isnull=True)
    count = 0
    for sibling in siblings:
        _link(bug, sibling)
        count += 1
    recompute(bug)
    _history(bug, actor, "confirmed", f"from {incident.code}; {count} incident(s) grouped; owner {bug.owner}")
    _audit("bug.opened", object_type="bug", object_id=bug.code, actor=actor, reason=f"from {incident.code}")
    return bug


@transaction.atomic
def assign_owner(bug, owner, *, actor):
    _require_register()
    previous = bug.owner
    bug.owner = _clean(owner, "owner", 100)
    bug.save(update_fields=["owner", "updated_at"])
    _history(bug, actor, "assigned", f"{previous} -> {bug.owner}")
    _audit("bug.assigned", object_type="bug", object_id=bug.code, actor=actor, reason=f"{previous} -> {bug.owner}")
    return bug


@transaction.atomic
def link_issue(bug, issue_number, *, actor):
    """Record the bug's one main GitHub Issue. The unique constraint on
    `github_issue` keeps one Issue from serving two bugs."""
    _require_register()
    if not isinstance(issue_number, int) or issue_number < 1:
        raise BugError("issue number must be a positive integer")
    clash = BugRecord.objects.filter(github_issue=issue_number).exclude(pk=bug.pk).first()
    if clash is not None:
        raise BugError(f"issue #{issue_number} is already the main record of {clash.code}")
    if bug.github_issue not in (None, issue_number):
        raise BugError(f"{bug.code} already has main issue #{bug.github_issue}")
    bug.github_issue = issue_number
    bug.save(update_fields=["github_issue", "updated_at"])
    _history(bug, actor, "issue_linked", f"#{issue_number}")
    _audit("bug.issue_linked", object_type="bug", object_id=bug.code, actor=actor, reason=f"#{issue_number}")
    return bug


@transaction.atomic
def set_status(bug, status, *, actor, root_cause=None, fix_ref=None, test_ref=None, deployed_version=None, note=""):
    """Advance a bug exactly one lifecycle step, with the facts that step
    requires. Going back happens only by recurrence (attach_to_known_bug)
    or reopen()."""
    _require_register()
    if bug.status == BugRecord.Status.MERGED:
        raise BugError(f"{bug.code} was merged into {_resolve(bug).code}")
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
    reason = _clean(reason, "reason", 500)
    moved = 0
    for incident in source.incidents.all():
        incident.bug = target
        incident.save(update_fields=["bug"])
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
        f"### {bug.title}",
        "",
        f"- LinuxLab bug record: `{bug.code}`",
        f"- Affected feature: {bug.affected_feature}",
        f"- Occurrences: {bug.occurrence_count} on {bug.affected_node_count} Node(s)",
        f"- First seen: {bug.first_seen_at:%Y-%m-%d}" if bug.first_seen_at else "- First seen: -",
        f"- Last seen: {bug.last_seen_at:%Y-%m-%d}" if bug.last_seen_at else "- Last seen: -",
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
