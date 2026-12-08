"""The one operations lookup, at the command line (ADR-016 section 2).

    manage.py ops_lookup OP-1A2B-3C4D-5E6F          one operation
    manage.py ops_lookup INC-1A2B-3C4D-5E6F         one incident
    manage.py ops_lookup attempt:<uuid>             everything about one object
    manage.py ops_lookup <uuid>                     an operation, incident or sync event id
    manage.py ops_lookup --node <uuid> --from 2026-12-07T08:00 --to 2026-12-07T09:00
    manage.py ops_lookup --status new               incidents nobody has triaged
    manage.py ops_lookup catalog [CODE]             the error-code catalog

Works the same on Central and on a Node, and needs no web server. Times
are stored in UTC and shown in UTC and in the operations time zone.
`--format json` exports the matching operation records. Running a lookup
is itself traced.
"""

import json
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from linuxlab.ops import catalog, lookup, trace
from linuxlab.ops.commands import traced_command
from linuxlab.ops.models import Incident, OperationRecord
from linuxlab.sync.status import outbox_state_counts


def _uuid(text, what):
    try:
        return uuid.UUID(text)
    except ValueError:
        raise CommandError(f"{what} is not a UUID: {text}") from None


class Command(BaseCommand):
    help = "Look up operations, incidents and sync status by code, object, Node, time or status."

    def add_arguments(self, parser):
        parser.add_argument("reference", nargs="*", help="OP-…, INC-…, type:id, a UUID, or 'catalog [CODE]'")
        parser.add_argument("--node", help="Node id (UUID)")
        parser.add_argument("--event", help="sync event id (UUID)")
        parser.add_argument("--object", dest="object_ref", help="type:id, for example attempt:<uuid>")
        parser.add_argument("--from", dest="since", help="start of the time window")
        parser.add_argument("--to", dest="until", help="end of the time window")
        parser.add_argument("--outcome", choices=OperationRecord.Outcome.values)
        parser.add_argument("--status", choices=Incident.Status.values, help="incident triage status")
        parser.add_argument("--error-code")
        parser.add_argument("--limit", type=int, default=lookup.DEFAULT_LIMIT)
        parser.add_argument("--format", choices=["text", "json"], default="text")

    @traced_command(component="ops", action=OperationRecord.Action.SEARCH)
    def handle(self, *args, **options):
        reference = options["reference"]
        if reference and reference[0] == "catalog":
            trace.annotate(object_type="error_catalog", action=OperationRecord.Action.READ)
            self._catalog(reference[1:])
            return
        if len(reference) > 1:
            raise CommandError("give one reference, or use the filters")

        try:
            filters = lookup.filters_for_reference(reference[0]) if reference else lookup.Filters()
            if options["node"]:
                filters.node_id = _uuid(options["node"], "--node")
            if options["event"]:
                filters.event_id = _uuid(options["event"], "--event")
            if options["object_ref"]:
                kind, value = lookup.parse_reference(options["object_ref"])
                if kind != "object":
                    raise CommandError("--object takes type:id")
                filters.object_type, filters.object_id = value
            if options["since"]:
                filters.since = lookup.parse_when(options["since"])
            if options["until"]:
                filters.until = lookup.parse_when(options["until"])
        except lookup.LookupProblem as exc:
            raise CommandError(str(exc)) from None
        filters.outcome = options["outcome"]
        filters.status = options["status"]
        filters.error_code = options["error_code"]
        filters.limit = max(1, options["limit"])
        if not filters.described():
            raise CommandError("give a reference or at least one filter (see --help)")

        picture = lookup.build_picture(filters)
        trace.annotate(
            object_type="trace",
            scope=filters.described(),
            object_count=len(picture.operations) + len(picture.incidents),
        )
        if options["format"] == "json":
            trace.annotate(action=OperationRecord.Action.EXPORT)
            self.stdout.write(json.dumps(lookup.export_rows(picture), indent=2, sort_keys=True))
            return
        self._render(picture)

    # --- text rendering ---------------------------------------------------

    def _when(self, value):
        if value is None:
            return "-"
        local = value.astimezone(lookup.display_zone())
        return f"{value:%Y-%m-%d %H:%M:%S}Z ({local:%H:%M:%S} {local.tzname()})"

    def _catalog(self, codes):
        entries = [catalog.describe(code.upper()) for code in codes] if codes else catalog.all_codes()
        for entry in entries:
            self.stdout.write(f"{entry.code}")
            self.stdout.write(f"  thành phần: {entry.component} | mức độ: {entry.severity}")
            self.stdout.write(
                f"  thử lại có ích: {'có' if entry.retryable else 'không'} | "
                f"mở sự cố: {'có' if entry.opens_incident else 'không'} | "
                f"sự kiện vận hành bình thường: {'có' if entry.operational else 'không'}"
            )
            self.stdout.write(f"  ý nghĩa: {entry.meaning}")
            self.stdout.write(f"  xử lý ban đầu: {entry.first_response_vi}")

    def _render(self, picture):
        write = self.stdout.write
        if picture.empty:
            write("Không tìm thấy bản ghi nào tại máy này cho điều kiện đã nêu.")
            write(
                "Mã tác vụ (OP-…) được ghi tại nơi tác vụ diễn ra: nếu việc xảy ra ở một Node, "
                "hãy chạy cùng lệnh này trên Node đó."
            )
            return

        operations = {}
        for record in picture.operations:
            operations.setdefault(record.operation_id, []).append(record)
        for operation_id, records in operations.items():
            first = records[0]
            write(f"== Tác vụ {trace.operation_code(operation_id)}  (operation_id {operation_id}) ==")
            actor = first.actor_id or "(chưa có định danh)"
            role = f", vai trò {first.actor_role}" if first.actor_role else ""
            behalf = f", thay mặt {first.on_behalf_of}" if first.on_behalf_of else ""
            write(f"  Ai:      {first.actor_kind} {actor}{role}{behalf}")
            node = f" {first.origin_node_id}" if first.origin_node_id else ""
            write(
                f"  Ở đâu:   {first.origin_profile}{node} | {first.entry_point} | "
                f"phiên bản {first.software_version}"
            )
            write(f"  Vì sao:  {first.trigger}" + (f" | lý do: {first.reason}" if first.reason else ""))
            write("  Các bước:")
            for record in records:
                subject = f"{record.object_type} {record.object_id}".strip()
                extras = []
                if record.error_code:
                    extras.append(f"mã lỗi {record.error_code}")
                if record.retry_count:
                    extras.append(f"số lần thử {record.retry_count}")
                if record.object_count is not None:
                    extras.append(f"số lượng {record.object_count}")
                if record.duration_ms is not None:
                    extras.append(f"{record.duration_ms} ms")
                if record.related_event_id:
                    extras.append(f"sự kiện {record.related_event_id}")
                if record.incident_id:
                    extras.append(f"sự cố {trace.incident_code(record.incident_id)}")
                write(
                    f"    {self._when(record.occurred_at)}  {record.component:<12} {record.step:<19} "
                    f"{record.action:<7} {record.outcome:<8} {subject}"
                )
                if extras:
                    write(f"        {' | '.join(extras)}")

        for state in picture.attempts:
            write(f"== Bài làm (attempt) {state['attempt_public_id']} ==")
            write(f"  Người học (mã giả): {state['learner_public_id']}")
            write(f"  Bắt đầu: {self._when(state['started_at'])}")
            if state["submitted_at"] is None:
                write("  Máy này CHƯA lưu bài nộp nào cho bài làm này.")
            else:
                saved = f"điểm {state['score']}/{state['max_score']}" if state["result_saved"] else "CHƯA có kết quả"
                write(f"  Máy này ĐÃ LƯU bài nộp lúc {self._when(state['submitted_at'])} ({saved}).")

        for status in picture.events:
            write(f"== Sự kiện đồng bộ {status.event_id} ==")
            if status.outbox is None:
                write("  Hàng gửi (Outbox) tại máy này: không có.")
            else:
                box = status.outbox
                write(
                    f"  Hàng gửi (Outbox) tại máy này: trạng thái {box['state']}, "
                    f"số lần gửi hỏng {box['attempts']}"
                )
                if box["last_failure_category"]:
                    http = f", HTTP {box['last_http_status']}" if box["last_http_status"] else ""
                    write(f"    lỗi gần nhất: {box['last_failure_category']}{http}")
                if box["state"] == "pending":
                    write(f"    lần gửi kế tiếp không sớm hơn: {self._when(box['next_attempt_at'])}")
                if box["state"] == "delivered":
                    write(f"    Central xác nhận lúc: {self._when(box['delivered_at'])}")
                if box["state"] == "dead_letter":
                    write(
                        "    ĐÃ NGỪNG TỰ GỬI. Sau khi xử lý nguyên nhân: "
                        f"manage.py sync_events requeue --event-id {status.event_id}"
                    )
            if status.inbox is None:
                write("  Hộp nhận (Inbox) tại máy này: không có.")
            else:
                box = status.inbox
                write(
                    f"  Hộp nhận (Inbox) tại máy này: nhận từ Node {box['source_node_id']} "
                    f"lúc {self._when(box['received_at'])}; xảy ra tại Node lúc {self._when(box['occurred_at'])}"
                )
            if getattr(settings, "LINUXLAB_CAN_RECEIVE_SYNC_EVENTS", False):
                receipts = status.receipts
                write(
                    f"  Số lần máy này (Central) được gửi sự kiện: {status.central_received_times} "
                    f"(nhận mới {receipts['accepted']}, trùng {receipts['duplicate']}, từ chối {receipts['rejected']})"
                )
            else:
                write(
                    "  Số lần Central được gửi sự kiện này: tra trên Central bằng "
                    f"`manage.py ops_lookup {status.event_id}`."
                )
            verdict = "ĐÃ xác nhận" if status.central_confirmed else "CHƯA xác nhận"
            write(f"  Kết luận tại máy này: Central {verdict} sự kiện.")

        for incident in picture.incidents:
            write(f"== Sự cố {incident.code}  (incident_id {incident.incident_id}) ==")
            entry = catalog.describe(incident.error_code)
            write(f"  Mã lỗi: {incident.error_code} | mức độ {incident.severity} | {incident.summary}")
            if incident.origin_node_id and incident.origin_profile == "node":
                where = f"Node {incident.origin_node_id}"
            elif incident.origin_node_id:
                where = f"{incident.origin_profile}, liên quan Node {incident.origin_node_id}"
            else:
                where = incident.origin_profile
            write(
                f"  Xảy ra: {self._when(incident.occurred_at)} tại {where} | "
                f"{incident.component} | {incident.entry_point} | phiên bản {incident.software_version}"
            )
            write(f"  Máy này ghi nhận lúc: {self._when(incident.recorded_at)}")
            if incident.exception_type:
                write(f"  Loại lỗi: {incident.exception_type}")
            cause = "đang xác minh" if incident.cause == trace.UNDER_INVESTIGATION else incident.cause
            write(f"  Phân loại: {incident.status} | Đầu mối tiếp nhận: {incident.intake_owner}")
            write(f"  Nguyên nhân: {cause}")
            write(f"  Xử lý ban đầu: {entry.first_response_vi}")
            if incident.bug_id:
                bug = incident.bug
                issue = f"GitHub Issue #{bug.github_issue}" if bug.github_issue else "chưa gắn GitHub Issue"
                write(f"  Hồ sơ bug: {bug.code} ({issue}) | trạng thái {bug.status} | phụ trách {bug.owner}")
            else:
                write("  Hồ sơ bug: chưa có")

        counts = outbox_state_counts()
        if counts:
            summary = ", ".join(f"{state} {count}" for state, count in sorted(counts.items()))
            write(f"-- Hàng gửi của máy này theo trạng thái: {summary}")
