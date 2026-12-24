"""Phase 2 backlog E3, identity half (ADR-018 point 4; requirements R08 and
R10): the action table for the people around an exam session -- teacher,
invigilator, school leader -- and the rule that an assignment in one
session grants nothing in another.

The expected table below is written out by hand, independently of
linuxlab.identity.policies, so a change of either shows up here.
"""

import pytest

from linuxlab.identity.models import Account, LearningContext, RoleAssignment
from linuxlab.identity.policies import EXAM_SESSION_ACTIONS, can, granting_roles
from linuxlab.identity.services import assign_role, create_learning_context

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role

ALL_ACTIONS = {
    "exam.session.plan",
    "exam.session.view",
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
    "exam.record.confirm",
    "exam.grading.regrade",
    "exam.workstation.register",
}

# role -> the exam session actions it grants; every other cell is a refusal.
EXPECTED = {
    Role.INSTRUCTOR: {
        "exam.session.plan",
        "exam.session.view",
        "exam.report.view",
        "exam.grading.regrade",
        "exam.workstation.register",
    },
    Role.EXAM_INVIGILATOR: {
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
    Role.EXAM_SUPERVISOR: {
        "exam.session.view",
        "exam.report.view",
        "exam.dossier.export",
        "exam.record.confirm",
    },
    Role.LEARNER: set(),
    Role.CONTENT_EDITOR: set(),
    Role.NODE_ADMINISTRATOR: set(),
    Role.SYSTEM_ADMINISTRATOR: set(),
}


def _session_context(name):
    return create_learning_context(kind="exam_session", name=name)


def test_the_expected_table_covers_every_role_and_every_action():
    assert set(EXPECTED) == set(Role)
    assert set(EXAM_SESSION_ACTIONS) == ALL_ACTIONS
    assert Role.EXAM_SUPERVISOR.value == "exam_supervisor"


@pytest.mark.parametrize("role", list(Role))
def test_every_cell_of_role_by_action_by_session(role):
    session_a = _session_context("Ca A")
    session_b = _session_context("Ca B")
    account = Account.objects.create_user(username="staff")
    assign_role(account=account, role=role, context=session_a)

    for action in sorted(ALL_ACTIONS):
        expected = action in EXPECTED[role]
        assert can(account, action, context=session_a) is expected, (role, action, "own session")
        # An assignment in session A is worth nothing in session B, and
        # nothing without a session.
        assert can(account, action, context=session_b) is False, (role, action, "other session")
        assert can(account, action, context=None) is False, (role, action, "no session")


@pytest.mark.parametrize("role", list(Role))
def test_a_global_assignment_grants_no_exam_session_action(role):
    """Exam session actions are bound to the session: nobody holds them
    "everywhere" (R10: only the staff assigned to a session act on it)."""
    session = _session_context("Ca A")
    account = Account.objects.create_user(username="staff")
    assign_role(account=account, role=role, context=None)

    for action in sorted(ALL_ACTIONS):
        assert can(account, action, context=session) is False, (role, action)
        assert can(account, action, context=None) is False, (role, action)


def test_someone_with_no_assignment_is_refused_everything():
    session = _session_context("Ca A")
    account = Account.objects.create_user(username="nobody", is_staff=True, is_superuser=True)

    for action in sorted(ALL_ACTIONS):
        assert can(account, action, context=session) is False


def test_two_roles_in_one_session_add_up():
    session = _session_context("Ca A")
    account = Account.objects.create_user(username="teacher")
    assign_role(account=account, role=Role.INSTRUCTOR, context=session)
    assign_role(account=account, role=Role.EXAM_INVIGILATOR, context=session)

    allowed = {action for action in ALL_ACTIONS if can(account, action, context=session)}
    assert allowed == EXPECTED[Role.INSTRUCTOR] | EXPECTED[Role.EXAM_INVIGILATOR]


def test_learning_review_keeps_its_global_and_contextual_behaviour():
    classroom = create_learning_context(kind="classroom", name="10A1")
    globally = Account.objects.create_user(username="global")
    locally = Account.objects.create_user(username="local")
    assign_role(account=globally, role=Role.INSTRUCTOR, context=None)
    assign_role(account=locally, role=Role.INSTRUCTOR, context=classroom)

    assert can(globally, "learning.review", context=classroom) is True
    assert can(globally, "learning.review", context=None) is True
    assert can(locally, "learning.review", context=classroom) is True
    assert can(locally, "learning.review", context=None) is False


# --- the two public functions other modules use --------------------------------


def test_create_learning_context_gives_a_context_with_a_stable_id():
    context = create_learning_context(kind="exam_session", name="  Ca sáng 10A1  ")

    stored = LearningContext.objects.get(pk=context.pk)
    assert (stored.kind, stored.name) == ("exam_session", "Ca sáng 10A1")
    assert stored.public_id is not None


@pytest.mark.parametrize(
    ("kind", "name"),
    [("", "x"), ("exam_session", ""), ("exam_session", "   "), (None, "x"), ("exam_session", 5)],
)
def test_create_learning_context_needs_a_kind_and_a_name(kind, name):
    with pytest.raises(ValueError, match="kind|name"):
        create_learning_context(kind=kind, name=name)

    assert not LearningContext.objects.exists()


def test_assign_role_is_idempotent():
    session = _session_context("Ca A")
    account = Account.objects.create_user(username="staff")

    first = assign_role(account=account, role=Role.EXAM_INVIGILATOR, context=session)
    second = assign_role(account=account, role="exam_invigilator", context=session)

    assert first.pk == second.pk
    assert RoleAssignment.objects.filter(account=account).count() == 1


def test_assign_role_keeps_global_and_contextual_assignments_apart():
    session = _session_context("Ca A")
    account = Account.objects.create_user(username="staff")

    in_session = assign_role(account=account, role=Role.INSTRUCTOR, context=session)
    everywhere = assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    again = assign_role(account=account, role=Role.INSTRUCTOR, context=None)

    assert in_session.pk != everywhere.pk
    assert everywhere.pk == again.pk
    assert RoleAssignment.objects.filter(account=account).count() == 2


@pytest.mark.parametrize("role", ["headmaster", "", None, 3])
def test_assign_role_refuses_an_unknown_role(role):
    account = Account.objects.create_user(username="staff")

    with pytest.raises(ValueError, match="role"):
        assign_role(account=account, role=role, context=None)

    assert not RoleAssignment.objects.exists()


def test_assign_role_needs_an_account():
    with pytest.raises(ValueError, match="account"):
        assign_role(account=None, role=Role.INSTRUCTOR, context=None)


# --- E4: who may plan exams at all, and under which role an action is allowed ----


@pytest.mark.parametrize("role", list(Role))
def test_only_a_teacher_assigned_globally_plans_exams(role):
    """Creating a session happens before the session has a context, so
    "exam.plan" is an ordinary action: a global assignment grants it."""
    session = _session_context("Ca A")
    globally = Account.objects.create_user(username="global")
    in_session = Account.objects.create_user(username="local")
    assign_role(account=globally, role=role, context=None)
    assign_role(account=in_session, role=role, context=session)

    assert can(globally, "exam.plan") is (role == Role.INSTRUCTOR)
    # Being the teacher of one session does not let someone create others.
    assert can(in_session, "exam.plan") is False


# --- E15: who writes and who approves questions and papers (R05) -----------------


@pytest.mark.parametrize("role", list(Role))
def test_writing_and_approving_are_held_globally_and_by_different_roles(role):
    expected = {
        "assessment.author": {Role.CONTENT_EDITOR, Role.INSTRUCTOR},
        "assessment.approve": {Role.EXAM_SUPERVISOR},
        "exam.approve": {Role.EXAM_SUPERVISOR},
    }
    session = _session_context("Ca A")
    globally = Account.objects.create_user(username="global")
    in_session = Account.objects.create_user(username="local")
    assign_role(account=globally, role=role, context=None)
    assign_role(account=in_session, role=role, context=session)

    for action, roles in expected.items():
        assert can(globally, action) is (role in roles), (role, action)
        assert can(in_session, action) is False, (role, action)


def test_granting_roles_names_the_roles_under_which_an_action_is_allowed():
    session = _session_context("Ca A")
    other = _session_context("Ca B")
    account = Account.objects.create_user(username="staff")
    assign_role(account=account, role=Role.INSTRUCTOR, context=session)
    assign_role(account=account, role=Role.EXAM_INVIGILATOR, context=session)
    assign_role(account=account, role=Role.EXAM_SUPERVISOR, context=other)

    assert granting_roles(account, "exam.report.view", context=session) == [
        "exam_invigilator",
        "instructor",
    ]
    assert granting_roles(account, "exam.session.open", context=session) == ["exam_invigilator"]
    assert granting_roles(account, "exam.record.confirm", context=session) == []
    assert granting_roles(account, "exam.record.confirm", context=other) == ["exam_supervisor"]
    assert granting_roles(account, "no.such.action", context=session) == []
