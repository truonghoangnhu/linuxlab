"""An operator starts at CENTRAL with only the code from the teacher's
screen (review finding 1 on PR #5).

One test database plays both sides. "Central has received nothing" is
made true by removing the Node's operation records before looking up as
Central; what crosses over is only what the real Outbox -> HTTP view ->
Inbox path carries. The same flow was also run on two separate databases
(operator guide, section 4).
"""

import uuid
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import models
from django.test import Client
from django.utils import timezone

from linuxlab.ops import reports, trace
from linuxlab.ops.middleware import OPERATION_CODE_HEADER, OPERATION_HEADER
from linuxlab.ops.models import Incident, NodeOperationReport, OperationDigest, OperationRecord
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.configuration import load_sync_configuration
from linuxlab.sync.management.commands.sync_events import flush_cycle
from linuxlab.sync.models import InboxMessage, OutboxMessage, _insert_immutable_row
from linuxlab.sync.outbox import requeue_outbox_message

from ._world import NODE_ID, NODE_SETTINGS, HttpBridgeTransport, start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)

NODE_NAME = "Trường Synthetic — phòng B2"
NODE_INTAKE = "Cô Lan (synthetic) - 0000 000 001"
CENTRAL_INTAKE = "Trực vận hành Central (synthetic)"


def _as_node(settings):
    for name, value in NODE_SETTINGS.items():
        setattr(settings, name, value)
    settings.LINUXLAB_INCIDENT_INTAKE = NODE_INTAKE


def _as_central(settings):
    settings.LINUXLAB_PROFILE = "central"
    settings.LINUXLAB_NODE_ID = None
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = False
    settings.LINUXLAB_CAN_SERVE_LEARNER_CONTENT = False
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True
    settings.LINUXLAB_INCIDENT_INTAKE = CENTRAL_INTAKE


def _central_has_nothing_from_the_node():
    models.QuerySet.delete(OperationRecord.objects.all())


def _cycle(transport, minutes=0):
    """One real worker cycle -- the function `sync_events` itself runs --
    at a chosen moment, so backoff delays can be skipped."""
    return flush_cycle(
        transport, load_sync_configuration(purpose="worker"), now=timezone.now() + timedelta(minutes=minutes)
    )


def _lookup(*args):
    out = StringIO()
    call_command("ops_lookup", *args, stdout=out)
    return out.getvalue()


def _report_section(text):
    """The lines of the Node-report section, without receive timestamps."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if "(theo báo cáo của Node)" in line)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("==")), len(lines))
    return [line for line in lines[start:end] if "Central ghi nhận" not in line]


@pytest.fixture
def credential(node, settings):
    _as_node(settings)
    return issue_node_registration(NODE_NAME, node_id=NODE_ID)


def _submit_and_get_code(node):
    client = Client()
    response = submit(client, start_attempt(client, node), node)
    assert response.status_code == 200
    return response[OPERATION_CODE_HEADER], response


def test_offline_code_then_central_then_node_then_reconnect_then_central_again(node, settings, credential):
    code, response = _submit_and_get_code(node)
    assert code.startswith("OP-11111111-")  # the page shows a code that names the Node
    offline = HttpBridgeTransport(NODE_ID, credential.secret, offline=True)
    _cycle(offline)
    _cycle(offline, minutes=10)

    # --- 1. At Central, with only the code. Central has received nothing.
    at_node = _lookup(code)  # (kept for step 2; taken before the records are hidden)
    _central_has_nothing_from_the_node()
    _as_central(settings)
    first = _lookup(code)
    assert f"Node nguồn (theo mã): {NODE_NAME} — {NODE_ID}" in first
    assert "Central CHƯA NHẬN dữ liệu nào từ Node này" in first
    assert f"Tra tại chỗ: trên Node đó chạy `manage.py ops_lookup {code}`" in first
    assert "Đầu mối tiếp nhận tại Node: Central chưa biết" in first  # only what is actually known
    assert f"Đầu mối tiếp nhận của máy này (Central): {CENTRAL_INTAKE}" in first
    assert NODE_INTAKE not in first
    assert "Bài làm" not in first.split("==")[1]  # nothing is claimed about the result itself

    # --- 2. At the Node: the evidence.
    assert f"== Tác vụ {code}" in at_node
    assert "Tình trạng kết quả: Node ĐÃ LƯU; ĐANG CHỜ GỬI lên Central" in at_node
    assert "Máy này ĐÃ LƯU bài nộp" in at_node

    # --- 3. The link returns and the worker runs.
    _as_node(settings)
    online = HttpBridgeTransport(NODE_ID, credential.secret)
    for minutes in (60, 120, 180):
        _cycle(online, minutes)
    assert not OutboxMessage.objects.exclude(state="delivered").exists()

    # --- 4. The same code at Central again.
    _as_central(settings)
    again = _lookup(code)
    assert f"== Tác vụ {code} tại Node {NODE_NAME} — {NODE_ID}  (theo báo cáo của Node)" in again
    assert "Phát sinh lúc:" in again
    assert "Bước cuối đã biết: sync.enqueued — kết quả success" in again
    assert "Tình trạng kết quả: Central ĐÃ XÁC NHẬN" in again
    assert f"Đầu mối tiếp nhận tại Node: {NODE_INTAKE}" in again
    report = NodeOperationReport.objects.get()
    assert str(report.operation_id) == response[OPERATION_HEADER]
    # Three different times, kept apart: it happened, the Node reported it, Central stored the report.
    assert report.occurred_at <= report.reported_at <= report.updated_at


def test_a_dead_lettered_result_is_reported_without_a_loop_and_without_manual_requeue_of_reports(
    node, settings, credential
):
    settings.LINUXLAB_SYNC_RETRY_MAX_ATTEMPTS = 2
    code, _response = _submit_and_get_code(node)
    business_event = OutboxMessage.objects.get(event_type="activity.completed").event_id
    offline = HttpBridgeTransport(NODE_ID, credential.secret, offline=True)

    # A long outage with the worker running the whole time.
    for index in range(12):
        _cycle(offline, minutes=30 * index)
    assert OutboxMessage.objects.get(event_id=business_event).state == "dead_letter"
    rows_during_outage = OutboxMessage.objects.count()
    # Bounded: the result, the report "pending", the report "dead_letter". Nothing grows with time...
    assert rows_during_outage == 3
    for index in range(12, 20):
        _cycle(offline, minutes=30 * index)
    assert OutboxMessage.objects.count() == rows_during_outage
    # ...and exactly one incident (about the result), none about the reports themselves.
    assert list(Incident.objects.values_list("error_code", flat=True)) == ["SYNC_DEAD_LETTER_TRANSIENT"]

    at_node = _lookup(code)
    assert "Tình trạng kết quả: Node ĐÃ LƯU; ĐÃ HẾT LƯỢT THỬ gửi (dead_letter)" in at_node

    # The link returns. Nobody requeues anything: the reports still arrive.
    online = HttpBridgeTransport(NODE_ID, credential.secret)
    for index in range(20, 24):
        _cycle(online, minutes=30 * index)
    assert OutboxMessage.objects.get(event_id=business_event).state == "dead_letter"  # the result still needs the operator
    _central_has_nothing_from_the_node()
    _as_central(settings)
    at_central = _lookup(code)
    assert "Tình trạng kết quả: Node ĐÃ LƯU; ĐÃ HẾT LƯỢT THỬ gửi (dead_letter) — cần requeue tại Node" in at_central
    assert "(số lần gửi hỏng theo báo cáo: 2)" in at_central
    assert not InboxMessage.objects.filter(event_id=business_event).exists()

    # The operator requeues the result on the Node; Central then confirms it.
    _as_node(settings)
    requeue_outbox_message(business_event)
    for index in range(24, 27):
        _cycle(online, minutes=30 * index)
    _as_central(settings)
    assert "Tình trạng kết quả: Central ĐÃ XÁC NHẬN" in _lookup(code)
    assert NodeOperationReport.objects.count() == 1


def test_new_report_is_prepared_behind_a_full_batch_of_unresolved_results(node, settings):
    _as_node(settings)
    now = timezone.now()
    old = []
    for _ in range(500):
        event_id = uuid.uuid4()
        _insert_immutable_row(
            OutboxMessage,
            event_id=event_id,
            event_type="activity.completed",
            schema_version=1,
            source_node_id=NODE_ID,
            occurred_at=now,
            aggregate_type="attempt",
            aggregate_public_id=uuid.uuid4(),
            payload={},
            state="dead_letter",
        )
        operation_id = uuid.uuid4()
        old.append(
            OperationDigest(
                operation_id=operation_id,
                code=trace.operation_code(operation_id),
                occurred_at=now,
                actor_kind="learner",
                component="learning",
                entry_point="submit",
                action="create",
                last_step="result.saved",
                outcome="success",
                software_version="synthetic",
                related_event_id=event_id,
                revision=1,
                acknowledged_revision=1,
                reported_state="dead_letter",
            )
        )
    OperationDigest.objects.bulk_create(old)
    code, _ = _submit_and_get_code(node)

    reports.prepare_cycle()
    reports.prepare_cycle()

    new_digest = OperationDigest.objects.get(code=code)
    assert new_digest.report_event_id is not None
    report = OutboxMessage.objects.get(event_id=new_digest.report_event_id)
    assert report.payload["code"] == code
    assert OutboxMessage.objects.filter(event_type="activity.completed", state="dead_letter").count() == 500


def test_a_lost_acknowledgement_and_resends_give_the_same_lookup_result(node, settings, credential):
    code, _response = _submit_and_get_code(node)
    # Send 1 (the result) and send 3 (this Node's report) both reach Central,
    # and both acknowledgements are lost on the way back.
    transport = HttpBridgeTransport(NODE_ID, credential.secret, lose_acks_of_sends={1, 3})
    _cycle(transport)  # send 1: result stored by Central, ACK lost; reports wait (channel looks down)
    _cycle(transport, minutes=30)  # send 2: result again -> duplicate; send 3: report stored, ACK lost
    assert transport.sends == 3
    _central_has_nothing_from_the_node()

    _as_central(settings)
    after_first_delivery = _report_section(_lookup(code))

    _as_node(settings)
    for minutes in (90, 150, 210):
        _cycle(transport, minutes)  # the Node resends the report it believes undelivered
    assert transport.sends == 4
    assert not OutboxMessage.objects.exclude(state="delivered").exists()
    _central_has_nothing_from_the_node()

    _as_central(settings)
    after_resends = _report_section(_lookup(code))
    assert NodeOperationReport.objects.count() == 1
    assert InboxMessage.objects.filter(event_type="activity.completed").count() == 1
    assert InboxMessage.objects.filter(event_type="ops.operation.reported").count() == 1
    assert after_resends == after_first_delivery
    assert any("Central ĐÃ XÁC NHẬN" in line for line in after_resends)


def test_a_legacy_code_without_a_node_still_works_on_the_spot_and_central_says_how_to_find_it(
    node, settings, credential
):
    _code, response = _submit_and_get_code(node)
    import uuid

    legacy = trace._grouped("OP", uuid.UUID(response[OPERATION_HEADER]), 3, None)  # the form issued before origins
    assert legacy.count("-") == 3

    on_the_spot = _lookup(legacy)
    assert response[OPERATION_HEADER] in on_the_spot and "Máy này ĐÃ LƯU bài nộp" in on_the_spot

    _central_has_nothing_from_the_node()
    _as_central(settings)
    at_central = _lookup(legacy)
    assert "mã dạng cũ, không chứa Node nguồn" in at_central
    assert "--node <mã Node> --from <giờ> --to <giờ>" in at_central
    assert "attempt:<mã Attempt trên trang>" in at_central
    assert str(NODE_ID) not in at_central and NODE_NAME not in at_central  # no guess


def test_sync_switched_off_is_shown_where_the_evidence_is(node, settings, credential):
    settings.LINUXLAB_SYNC_ENABLED = False
    code, _response = _submit_and_get_code(node)

    at_node = _lookup(code)
    assert "Tình trạng kết quả: Node ĐÃ LƯU; KHÔNG có sự kiện đồng bộ (đồng bộ tắt lúc thao tác)" in at_node
    assert OutboxMessage.objects.count() == 0

    _central_has_nothing_from_the_node()
    _as_central(settings)
    assert "Central CHƯA NHẬN dữ liệu nào từ Node này" in _lookup(code)

    # Sync is switched on later: the Node reports what it has -- a saved result with no event.
    _as_node(settings)
    online = HttpBridgeTransport(NODE_ID, credential.secret)
    _cycle(online)
    _cycle(online, minutes=30)
    _as_central(settings)
    assert "Tình trạng kết quả: Node ĐÃ LƯU; KHÔNG có sự kiện đồng bộ" in _lookup(code)


def test_an_incident_code_leads_central_to_the_node_before_and_to_the_incident_after_sync(
    node, settings, credential
):
    from unittest.mock import patch

    client = Client()
    attempt = start_attempt(client, node)
    with patch("linuxlab.sync.views.submit", side_effect=RuntimeError("synthetic")):
        body = submit(client, attempt, node).json()
    incident_code, operation_code = body["incident"], body["operation"]
    assert body["intake"] == NODE_INTAKE  # what the teacher sees: whom to tell
    assert incident_code.startswith("INC-11111111-")
    original = Incident.objects.get()
    Incident.objects.all().delete()
    _central_has_nothing_from_the_node()

    _as_central(settings)
    before = _lookup(incident_code)
    assert f"Node nguồn (theo mã): {NODE_NAME} — {NODE_ID}" in before
    assert "Central CHƯA NHẬN" in before

    _as_node(settings)
    online = HttpBridgeTransport(NODE_ID, credential.secret)
    _cycle(online)
    _cycle(online, minutes=30)

    _as_central(settings)
    for code in (incident_code, operation_code):
        after = _lookup(code)
        assert f"== Sự cố {incident_code}" in after
        assert f"Đầu mối tiếp nhận: {NODE_INTAKE}" in after
        assert f"== Tác vụ {operation_code} tại Node {NODE_NAME}" in after
        assert "Bước cuối đã biết: incident.filed — kết quả failure | mã lỗi UNEXPECTED_ERROR" in after
    received = Incident.objects.get()
    assert (received.incident_id, received.code, received.occurred_at) == (
        original.incident_id, original.code, original.occurred_at,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("OP-ABCDEF01-1111-2222-3333", "Central không có Node đã đăng ký nào như vậy"),
        ("OP-L-1111-2222-3333", "Node CHƯA được cấp định danh đồng bộ"),
        ("OP-C-1111-2222-3333", "Mã do chính Central cấp, nhưng không còn bản ghi"),
    ],
)
def test_central_says_only_what_it_knows_about_codes_it_cannot_place(settings, code, expected):
    _as_central(settings)
    assert expected in _lookup(code)


def test_central_does_not_infer_an_operation_from_a_registered_node_prefix(settings):
    _as_central(settings)
    issue_node_registration(NODE_NAME, node_id=NODE_ID)
    code = trace.operation_code(uuid.uuid4(), origin=NODE_ID.hex[:8].upper())

    answer = _lookup(code)

    assert f"Node nguồn (theo mã): {NODE_NAME} — {NODE_ID}" in answer
    assert f"{code}: máy này (Central) không giữ bản ghi nào cho mã này" in answer
    assert "Central chưa thể xác nhận việc đã xảy ra hay lý do chưa có dữ liệu" in answer


def test_the_admin_lookup_gives_the_same_answer_and_is_closed_to_the_unpermitted(node, settings, credential):
    from django.contrib.auth.models import Permission

    from linuxlab.identity.models import Account

    code, _response = _submit_and_get_code(node)
    _central_has_nothing_from_the_node()
    _as_central(settings)
    url = "/django-admin/ops/operationrecord/lookup/"

    assert Client().get(url, {"q": code}).status_code == 302  # anonymous: to the login page

    Account.objects.create_user(username="plain-staff", password="synthetic-pass", is_staff=True)
    plain = Client()
    plain.login(username="plain-staff", password="synthetic-pass")
    assert plain.get(url, {"q": code}).status_code == 403
    assert plain.get(url).status_code == 403
    denied = OperationRecord.objects.get(step="trace.searched")
    assert (denied.outcome, denied.error_code) == ("denied", "TRACE_ACCESS_DENIED")

    operator = Account.objects.create_user(username="ops-staff", password="synthetic-pass", is_staff=True)
    operator.user_permissions.add(Permission.objects.get(content_type__app_label="ops", codename="view_operationrecord"))
    permitted = Client()
    permitted.login(username="ops-staff", password="synthetic-pass")
    page = permitted.get(url, {"q": code})
    assert page.status_code == 200
    shown = page.content.decode()
    assert f"{NODE_NAME} — {NODE_ID}" in shown
    assert "Central CHƯA NHẬN dữ liệu nào từ Node này" in shown
    assert permitted.get(url, {"q": "not a code"}).status_code == 200  # a typo is explained, not a crash
