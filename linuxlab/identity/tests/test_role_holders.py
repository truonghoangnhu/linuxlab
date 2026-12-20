"""Phase 2 backlog E10 (ADR-018 point 4): what the exam module asks of
identity to let staff sign in on a Node -- who holds a role in a context,
and the account behind a public_id -- without reading identity's models
itself (ADR-011)."""

import uuid

import pytest

from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import (
    assign_role,
    create_learning_context,
    get_account,
    get_account_by_username,
    role_holders,
)

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role


def test_role_holders_are_the_accounts_with_a_role_in_that_context_and_no_other():
    here = create_learning_context(kind="exam_session", name="Ca sáng")
    there = create_learning_context(kind="exam_session", name="Ca chiều")
    teacher = Account.objects.create_user(username="giao-vien")
    invigilator = Account.objects.create_user(username="giam-thi")
    elsewhere = Account.objects.create_user(username="ca-khac")
    assign_role(account=teacher, role=Role.INSTRUCTOR, context=None)
    assign_role(account=teacher, role=Role.INSTRUCTOR, context=here)
    assign_role(account=teacher, role=Role.EXAM_INVIGILATOR, context=here)
    assign_role(account=invigilator, role=Role.EXAM_INVIGILATOR, context=here)
    assign_role(account=elsewhere, role=Role.EXAM_INVIGILATOR, context=there)

    holders = role_holders(here)

    assert [(account.pk, roles) for account, roles in holders] == [
        (teacher.pk, ["exam_invigilator", "instructor"]),
        (invigilator.pk, ["exam_invigilator"]),
    ]


def test_get_account_finds_an_account_by_its_public_id_or_nothing():
    account = Account.objects.create_user(username="giam-thi")

    assert get_account(account.public_id).pk == account.pk
    assert get_account(str(account.public_id)).pk == account.pk
    assert get_account(uuid.uuid4()) is None
    assert get_account("khong-phai-uuid") is None
    assert get_account(None) is None


def test_an_account_is_found_by_its_exact_sign_in_name_or_not_at_all():
    account = Account.objects.create_user(username="giao-vien")

    assert get_account_by_username("giao-vien").pk == account.pk
    assert get_account_by_username("Giao-Vien") is None
    assert get_account_by_username("nguoi-la") is None
    assert get_account_by_username("") is None
    assert get_account_by_username(None) is None
