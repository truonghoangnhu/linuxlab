"""Phase 2 backlog E11, part 2 (ADR-018 point 4; invariant 14): what the
exam module asks of identity when a Node opens an exam package -- an
account for each staff member that carries a public_id and a display
name and NO usable password, and a context with the identity it had on
Central.
"""

import uuid

import pytest

from linuxlab.identity.models import Account, LearningContext
from linuxlab.identity.services import (
    create_learning_context,
    ensure_staff_account,
    get_account,
)

pytestmark = pytest.mark.django_db

PUBLIC_ID = uuid.UUID("9d2a7c1e-4b6f-4f3a-8a55-0c1d2e3f4a5b")


def test_a_staff_account_has_its_public_id_its_name_and_no_usable_password():
    account = ensure_staff_account(public_id=PUBLIC_ID, display_name="Phạm Thị Hoa")

    stored = get_account(PUBLIC_ID)
    assert stored.pk == account.pk
    assert stored.public_id == PUBLIC_ID
    assert f"{stored.last_name} {stored.first_name}".strip() == "Phạm Thị Hoa"
    assert not stored.has_usable_password()
    assert not stored.check_password("")
    assert not stored.is_staff
    assert not stored.is_superuser
    assert stored.email == ""


def test_the_sign_in_name_of_a_staff_account_says_nothing_about_the_person():
    account = ensure_staff_account(public_id=PUBLIC_ID, display_name="Phạm Thị Hoa")

    assert account.username == f"exam-staff-{PUBLIC_ID}"


def test_asking_again_returns_the_same_account_with_the_newer_name():
    first = ensure_staff_account(public_id=PUBLIC_ID, display_name="Phạm Thị Hoa")

    second = ensure_staff_account(public_id=str(PUBLIC_ID), display_name="Phạm Thị Hoà")

    assert second.pk == first.pk
    assert Account.objects.count() == 1
    assert get_account(PUBLIC_ID).last_name == "Phạm Thị Hoà"


def test_an_account_that_signs_in_with_a_password_is_left_alone():
    """On Central -- or a Node that has such an account -- a staff member
    named in a package is an existing person: nothing of the account is
    changed, least of all its password."""
    existing = Account.objects.create_user(
        username="giao-vien", password="mat-khau", first_name="Minh", last_name="Đỗ Văn"
    )

    account = ensure_staff_account(public_id=existing.public_id, display_name="Tên khác")

    account.refresh_from_db()
    assert account.pk == existing.pk
    assert account.username == "giao-vien"
    assert account.last_name == "Đỗ Văn"
    assert account.check_password("mat-khau")


@pytest.mark.parametrize("display_name", ["", "   ", None, "x" * 151])
def test_a_staff_account_needs_a_name_that_fits(display_name):
    with pytest.raises(ValueError, match="display name"):
        ensure_staff_account(public_id=PUBLIC_ID, display_name=display_name)

    assert not Account.objects.exists()


def test_a_staff_account_needs_a_uuid():
    with pytest.raises(ValueError, match="public_id"):
        ensure_staff_account(public_id="gt-01", display_name="Phạm Thị Hoa")


def test_a_context_can_be_created_with_the_identity_it_has_elsewhere():
    context = create_learning_context(kind="exam_session", name="Ca sáng", public_id=PUBLIC_ID)

    assert context.public_id == PUBLIC_ID
    assert LearningContext.objects.get(public_id=PUBLIC_ID).name == "Ca sáng"


def test_a_context_identity_is_used_once():
    create_learning_context(kind="exam_session", name="Ca sáng", public_id=PUBLIC_ID)

    with pytest.raises(ValueError, match="already exists"):
        create_learning_context(kind="exam_session", name="Ca sáng", public_id=PUBLIC_ID)


def test_a_context_identity_must_be_a_uuid():
    with pytest.raises(ValueError, match="public_id"):
        create_learning_context(kind="exam_session", name="Ca sáng", public_id="ca-sang")


def test_a_context_without_a_given_identity_gets_a_new_one():
    first = create_learning_context(kind="exam_session", name="Ca sáng")
    second = create_learning_context(kind="exam_session", name="Ca chiều")

    assert first.public_id != second.public_id
