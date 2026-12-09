"""Who may read, search and export the trace -- and that looking is traced."""

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.test import Client

from linuxlab.identity.models import Account
from linuxlab.ops import lookup, trace
from linuxlab.ops.models import OperationRecord

pytestmark = pytest.mark.django_db


def _user(name, *permissions, staff=False):
    user = Account.objects.create_user(username=name, password="synthetic-pass", is_staff=staff)
    for codename in permissions:
        user.user_permissions.add(Permission.objects.get(content_type__app_label="ops", codename=codename))
    return Account.objects.get(pk=user.pk)


@pytest.fixture
def some_records():
    with trace.operation(component="learning", entry_point="test:entry", trigger="test"):
        trace.record_step("one", object_type="attempt", object_id="a-1")


def test_someone_without_permission_cannot_read_the_trace_and_the_attempt_is_recorded(some_records):
    intruder = _user("no-permission")

    with pytest.raises(PermissionDenied):
        lookup.authorized_picture(intruder, lookup.Filters(object_id="a-1"))

    denied = OperationRecord.objects.get(step="trace.searched")
    assert (denied.outcome, denied.error_code) == ("denied", "TRACE_ACCESS_DENIED")
    assert denied.actor_id == str(intruder.public_id)
    assert denied.scope == {"object_id": "a-1"}


def test_a_permitted_lookup_returns_the_records_and_is_itself_traced(some_records):
    operator = _user("operator", "view_operationrecord")

    picture = lookup.authorized_picture(operator, lookup.Filters(object_id="a-1"))

    assert [record.step for record in picture.operations] == ["one"]
    searched = OperationRecord.objects.get(step="trace.searched")
    assert (searched.action, searched.outcome, searched.object_count) == ("search", "success", 1)
    assert searched.actor_id == str(operator.public_id)


def test_export_needs_its_own_permission(some_records):
    viewer = _user("viewer", "view_operationrecord")
    exporter = _user("exporter", "view_operationrecord", "export_operationrecord")

    with pytest.raises(PermissionDenied):
        lookup.authorized_export(viewer, lookup.Filters(object_id="a-1"))
    rows = lookup.authorized_export(exporter, lookup.Filters(object_id="a-1"))

    assert len(rows) == 1 and rows[0]["operation_code"].startswith("OP-")
    assert OperationRecord.objects.filter(step="trace.exported", outcome="denied").count() == 1
    assert OperationRecord.objects.filter(step="trace.exported", outcome="success", action="export").count() == 1


def test_admin_lookup_is_closed_to_anonymous_and_unpermitted_staff_and_open_to_permitted(some_records):
    url = "/django-admin/ops/operationrecord/"

    assert Client().get(url).status_code == 302  # anonymous: sent to the login page

    _user("plain-staff", staff=True)
    plain = Client()
    plain.login(username="plain-staff", password="synthetic-pass")
    assert plain.get(url).status_code == 403

    _user("ops-staff", "view_operationrecord", staff=True)
    permitted = Client()
    permitted.login(username="ops-staff", password="synthetic-pass")
    response = permitted.get(url, {"q": "a-1"})
    assert response.status_code == 200
    assert "a-1" in response.content.decode()

    # Read-only: no add or change form exists even for the permitted user.
    assert permitted.get(url + "add/").status_code == 403
    looked = OperationRecord.objects.filter(entry_point="GET admin:ops_operationrecord_changelist").last()
    assert (looked.action, looked.scope["q"], looked.object_count) == ("search", "a-1", 1)
    assert looked.actor_kind == "user" and looked.actor_role == "staff"
