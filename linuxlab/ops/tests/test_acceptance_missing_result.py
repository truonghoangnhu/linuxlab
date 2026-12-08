"""ADR-016 acceptance: "the student submitted but Central has no result".

Starting from nothing but the code on the teacher's screen -- or from the
Node and a time window -- the operator reads off: who submitted and when,
whether the Node saved it, how far sync got, how many retries, how many
times Central was handed it, and the final state. When a defect is
confirmed, exactly one bug record opens and names its owner.
"""

import re
import uuid
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from linuxlab.ops import trace
from linuxlab.ops.middleware import OPERATION_HEADER
from linuxlab.ops.models import BugRecord, Incident
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.models import InboxMessage, OutboxMessage
from linuxlab.sync.outbox import flush_outbox

from ._world import NODE_ID, HttpBridgeTransport, start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)


def _flush(transport, minutes):
    return flush_outbox(
        transport, max_events=100, max_bytes=1_000_000, lease_seconds=300,
        now=timezone.now() + timedelta(minutes=minutes),
    )  # fmt: skip


def _lookup(*args):
    out = StringIO()
    call_command("ops_lookup", *args, stdout=out)
    return out.getvalue()


def test_from_the_teachers_code_to_the_final_state(node):
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    client = Client()
    attempt = start_attempt(client, node)
    started = timezone.now()

    # The student submits; the page shows this operation code.
    response = submit(client, attempt, node)
    code = trace.operation_code(uuid.UUID(response[OPERATION_HEADER]))
    event_id = OutboxMessage.objects.get().event_id

    # The Internet is down: three delivery attempts fail.
    offline = HttpBridgeTransport(NODE_ID, credential.secret, offline=True)
    for minutes in (0, 10, 30):
        assert _flush(offline, minutes).released_transient == 1

    # --- "Central has no result": the operator types the teacher's code on the Node.
    report = _lookup(code)
    assert f"== Tác vụ {code}" in report
    assert f"Ai:      guest {attempt.learner.public_id}" in report  # who (pseudonym)
    assert f"node {NODE_ID}" in report and "POST learn-attempt-submit" in report  # where
    assert re.search(r"learning +result\.saved +submit +success", report)  # how far
    assert re.search(r"sync +sync\.enqueued +sync +success", report)
    assert "Máy này ĐÃ LƯU bài nộp" in report and "điểm 1/1" in report  # the Node saved it
    assert "trạng thái pending, số lần gửi hỏng 3" in report  # retries
    assert "lỗi gần nhất: TRANSIENT_FAILURE" in report
    assert "Số lần máy này (Central) được gửi sự kiện: 0" in report
    assert "Tình trạng kết quả: Node ĐÃ LƯU; ĐANG CHỜ GỬI lên Central" in report
    assert "Central CHƯA xác nhận sự kiện" in report  # "Node saved" != "Central confirmed"
    assert re.search(r"\d{2}:\d{2}:\d{2}Z \(\d{2}:\d{2}:\d{2} \+07\)", report)  # UTC and local time

    # The same picture without any code: this Node, this time window.
    window = _lookup(
        "--node", str(NODE_ID),
        "--from", (started - timedelta(minutes=1)).isoformat(),
        "--to", (timezone.now() + timedelta(minutes=1)).isoformat(),
    )  # fmt: skip
    assert code in window and str(attempt.public_id) in window

    # --- The link returns. The first acknowledgement is lost, so the Node resends.
    online = HttpBridgeTransport(NODE_ID, credential.secret, lose_first_ack=True)
    _flush(online, 60)
    assert _flush(online, 180).delivered == 1

    final = _lookup(code)
    assert "trạng thái delivered, số lần gửi hỏng 4" in final
    assert "(nhận mới 1, trùng 1, từ chối 0)" in final  # Central was handed it twice...
    assert InboxMessage.objects.filter(event_id=event_id).count() == 1  # ...and holds one result
    assert f"nhận từ Node {NODE_ID}" in final
    assert "Central ĐÃ xác nhận sự kiện" in final

    # The affected object alone leads to the same place (what Central would be asked).
    by_object = _lookup(f"attempt:{attempt.public_id}")
    assert str(event_id) in by_object and "Central ĐÃ xác nhận sự kiện" in by_object


def test_a_confirmed_defect_opens_exactly_one_bug_record_with_its_owner(node, settings, github):
    settings.LINUXLAB_INCIDENT_INTAKE = "Cô Lan (synthetic)"
    codes = []
    for _ in range(2):  # the same defect bites two students, each at their own machine
        client = Client()
        attempt = start_attempt(client, node)
        with patch("linuxlab.sync.views.submit", side_effect=RuntimeError("synthetic defect")):
            response = client.post(
                f"/learn/attempt/{attempt.public_id}/submit/", data="{}", content_type="application/json"
            )
        codes.append(response.json()["incident"])  # what each teacher can read off the screen

    # From the code on the screen the operator opens the chain of events...
    report = _lookup(codes[0])
    assert f"== Sự cố {codes[0]}" in report
    assert "Mã lỗi: UNEXPECTED_ERROR" in report
    assert "Phân loại: new | Đầu mối tiếp nhận: Cô Lan (synthetic)" in report
    assert "Người xử lý: chưa giao" in report
    assert "Nguyên nhân: đang xác minh" in report
    assert "Hồ sơ bug: chưa có" in report
    assert re.search(r"learning +request\.completed +submit +failure", report)

    # ...and, on Central, records the suspected defect. GitHub is down right
    # now: intake, classification and hand-over still work; confirmation waits.
    settings.LINUXLAB_PROFILE = "central"
    github.go_down()
    call_command("ops_bug", "triage", codes[0], "--assign", "maintainer-a", "--status", "investigating", stdout=StringIO())
    out = StringIO()
    call_command(
        "ops_bug", "open", codes[0], "--title", "Submit fails on Node", "--owner", "maintainer-a", stdout=out
    )
    bug = BugRecord.objects.get()
    assert "BẢN NHÁP, chưa phải bug đã xác nhận" in out.getvalue()
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="GitHub could not be asked"):
        call_command("ops_bug", "confirm", bug.code, "--issue", "103", stdout=StringIO())
    bug.refresh_from_db()
    assert (bug.status, bug.github_issue) == ("draft", None)

    # GitHub is back: one owner and one main Issue, recorded together.
    github.come_back()
    out = StringIO()
    call_command("ops_bug", "confirm", bug.code, "--issue", "103", stdout=out)
    bug.refresh_from_db()
    assert (bug.status, bug.owner, bug.github_issue) == ("confirmed", "maintainer-a", 103)
    assert "ĐÃ XÁC NHẬN | phụ trách maintainer-a" in out.getvalue()
    assert bug.occurrence_count == 2  # both occurrences, one record
    assert {incident.code for incident in bug.incidents.all()} == set(codes)

    with pytest.raises(CommandError, match="already belongs to"):
        call_command(
            "ops_bug", "open", codes[1], "--title", "Second record", "--owner", "maintainer-b", stdout=StringIO()
        )
    assert BugRecord.objects.count() == 1

    # Either teacher's code now shows the record and who is responsible.
    after = _lookup(codes[1])
    assert f"Hồ sơ bug: {bug.code} (GitHub Issue #103) | trạng thái confirmed | phụ trách maintainer-a" in after
    assert Incident.objects.filter(status="bug_confirmed").count() == 2
