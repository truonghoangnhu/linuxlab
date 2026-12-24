from django.db.models import Q

from linuxlab.identity.models import RoleAssignment

_Role = RoleAssignment.Role

# Exam session actions (Phase 2 backlog E3; ADR-018 points 4 and 5;
# requirement R08), per role:
#
# - the teacher (Instructor) plans the session -- its roster and staff --
#   and reads it and its reports;
# - the invigilator (ExamInvigilator) runs it: opens it, reissues a lost
#   access code, releases the paper, grants extra time, moves a candidate
#   to another workstation, pauses, collects, closes it, reads reports,
#   exports the dossier;
# - either of the two registers the workstations of the room (ADR-020
#   point 3);
# - the school leader (ExamSupervisor) reads the session, its reports and
#   its record and confirms the record, and changes nothing.
#
# No other role holds any of them; in particular a NodeAdministrator
# maintains the Node without any right over a session.
_EXAM_SESSION_ROLE_ACTIONS = {
    _Role.INSTRUCTOR: {
        "exam.session.plan",
        "exam.session.view",
        "exam.report.view",
        "exam.grading.regrade",
        "exam.workstation.register",
    },
    _Role.EXAM_INVIGILATOR: {
        "exam.session.view",
        "exam.workstation.register",
        "exam.session.open",
        "exam.candidate.reissue_code",
        "exam.paper.release",
        "exam.attempt.extend_time",
        "exam.candidate.move",
        "exam.session.pause",
        "exam.session.collect",
        "exam.session.close",
        "exam.report.view",
        "exam.dossier.export",
    },
    _Role.EXAM_SUPERVISOR: {
        "exam.session.view",
        "exam.report.view",
        "exam.dossier.export",
        "exam.record.confirm",
    },
}

# Every exam session action. These are bound to the session they are
# asked about: only an assignment in that session's own context grants
# them. A global assignment (context NULL) does not, and neither does an
# assignment in another session (R08, R10).
EXAM_SESSION_ACTIONS = frozenset().union(*_EXAM_SESSION_ROLE_ACTIONS.values())

# Role -> actions it grants. Only actions actually required so far are
# wired up; the remaining approved roles (ADR-012, spec 11.3) exist as
# RoleAssignment.Role choices without speculative action sets.
#
# "exam.plan" -- creating exam sessions (ADR-018 point 5) -- is asked
# before a session and its context exist, so it is an ordinary action: a
# teacher holds it through a global assignment.
ROLE_ACTIONS = {role: set(actions) for role, actions in _EXAM_SESSION_ROLE_ACTIONS.items()}
ROLE_ACTIONS[_Role.INSTRUCTOR] |= {"learning.review", "exam.plan", "assessment.author"}
# Writing and reviewing the bank and the papers (Phase 2 backlog E15,
# requirement R05), ordinary actions as well. Who approves is the school
# leader, held globally: that role in one session approves nothing. Nobody
# reviews their own work, whatever roles they hold
# (linuxlab.core.review.record_review).
ROLE_ACTIONS.setdefault(_Role.CONTENT_EDITOR, set()).add("assessment.author")
ROLE_ACTIONS[_Role.EXAM_SUPERVISOR] |= {"assessment.approve", "exam.approve"}


def granting_roles(actor, action, resource=None, context=None):
    """The roles, as sorted role values, under which `actor` is allowed
    `action` here; empty when the action is refused. A caller that records
    who did something uses it to record in what role."""
    allowed_roles = {role for role, actions in ROLE_ACTIONS.items() if action in actions}
    if not allowed_roles:
        return []

    assignments = RoleAssignment.objects.filter(account=actor, role__in=allowed_roles)
    if action in EXAM_SESSION_ACTIONS:
        if context is None:
            return []
        assignments = assignments.filter(context=context)
    elif context is not None:
        assignments = assignments.filter(Q(context=context) | Q(context__isnull=True))
    else:
        assignments = assignments.filter(context__isnull=True)

    return sorted(set(assignments.values_list("role", flat=True)))


def can(actor, action, resource=None, context=None):
    return bool(granting_roles(actor, action, resource=resource, context=context))
