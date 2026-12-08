"""Text rendering of a lookup, shared by `manage.py ops_lookup` and the
admin lookup page so that both always say the same thing.

Every line states something this instance actually holds. Where it holds
nothing, it says so and says where the evidence is -- it never guesses.
"""

from django.conf import settings

from . import catalog, lookup, trace


def when(value) -> str:
    if value is None:
        return "-"
    local = value.astimezone(lookup.display_zone())
    return f"{value:%Y-%m-%d %H:%M:%S}Z ({local:%H:%M:%S} {local.tzname()})"


def _is_central() -> bool:
    return bool(getattr(settings, "LINUXLAB_CAN_RECEIVE_SYNC_EVENTS", False))


def _here() -> str:
    if getattr(settings, "LINUXLAB_PROFILE", "") == "node":
        return f"Node {getattr(settings, 'LINUXLAB_NODE_ID', None) or '(chưa có mã Node)'}"
    return "Central"


def render_catalog(codes) -> list[str]:
    lines = []
    entries = [catalog.describe(code.upper()) for code in codes] if codes else catalog.all_codes()
    for entry in entries:
        lines.append(f"{entry.code}")
        lines.append(f"  thành phần: {entry.component} | mức độ: {entry.severity}")
        lines.append(
            f"  thử lại có ích: {'có' if entry.retryable else 'không'} | "
            f"mở sự cố: {'có' if entry.opens_incident else 'không'} | "
            f"sự kiện vận hành bình thường: {'có' if entry.operational else 'không'}"
        )
        lines.append(f"  ý nghĩa: {entry.meaning}")
        lines.append(f"  xử lý ban đầu: {entry.first_response_vi}")
    return lines


def render_intake() -> list[str]:
    """`ops_lookup intake`: the contact this deployment shows to people."""
    lines = [f"Máy này: {_here()}"]
    lines.append(f"Đầu mối tiếp nhận (LINUXLAB_INCIDENT_INTAKE): {trace.intake_display(trace.configured_intake())}")
    if not trace.configured_intake():
        lines.append(
            "  Đặt biến LINUXLAB_INCIDENT_INTAKE trong tệp cấu hình của dịch vụ "
            "(/etc/linuxlab/node.env hoặc /etc/linuxlab/central.env) rồi khởi động lại dịch vụ."
        )
    if _is_central():
        from .models import NodeOperationReport

        seen = {}
        for report in NodeOperationReport.objects.order_by("-reported_at")[:2000]:
            seen.setdefault(report.node_id, report)
        for node_id, report in seen.items():
            name = lookup.describe_node(node_id)
            label = f"{name['display_name']} " if name else ""
            lines.append(
                f"Node {label}({node_id}): {trace.intake_display(report.intake_owner)} "
                f"— theo báo cáo lúc {when(report.reported_at)}"
            )
        if not seen:
            lines.append("Chưa có Node nào gửi báo cáo, nên Central chưa biết đầu mối của Node nào.")
    return lines


def render(picture) -> list[str]:
    lines = []
    if picture.empty:
        lines += _render_nothing_held(picture)
    else:
        lines += _render_node_reports(picture)  # the answer to "what about this code?" comes first
        lines += _render_local_operations(picture)
        lines += _render_attempts(picture)
        lines += _render_events(picture)
        lines += _render_incidents(picture)
        from linuxlab.sync.status import outbox_state_counts

        counts = outbox_state_counts()
        if counts:
            summary = ", ".join(f"{state} {count}" for state, count in sorted(counts.items()))
            lines.append(f"-- Hàng gửi của máy này theo trạng thái: {summary}")
    lines.append(f"-- Đầu mối tiếp nhận của máy này ({_here()}): {trace.intake_display(trace.configured_intake())}")
    return lines


# --- nothing held here ------------------------------------------------------


def _render_nothing_held(picture) -> list[str]:
    origin = picture.origin
    reference = picture.filters.reference
    if origin is None:
        return [
            "Không tìm thấy bản ghi nào tại máy này cho điều kiện đã nêu.",
            "Nếu đang tra một việc xảy ra ở Node, hãy tra bằng mã hiển thị trên màn hình (OP-… hoặc INC-…).",
        ]
    code = origin.code
    lines = [f"== {reference}: máy này ({_here()}) không giữ bản ghi nào cho mã này =="]
    if code.origin is None:
        lines += [
            "  Đây là mã dạng cũ, không chứa Node nguồn, nên không xác định được nơi phát sinh từ mã.",
            "  Cách tìm:",
            "    - hỏi giáo viên trường/phòng máy và giờ xảy ra, rồi tra tại Central bằng",
            "      `manage.py ops_lookup --node <mã Node> --from <giờ> --to <giờ>`;",
            "    - hoặc tra theo bài làm: `manage.py ops_lookup attempt:<mã Attempt trên trang>`;",
            f"    - hoặc chạy `manage.py ops_lookup {reference}` ngay trên Node của trường đó.",
        ]
        return lines
    if code.origin == trace.UNIDENTIFIED_NODE_ORIGIN:
        lines += [
            "  Mã do một Node CHƯA được cấp định danh đồng bộ cấp ra, nên không xác định được Node nào.",
            "  Node như vậy không gửi dữ liệu lên Central.",
            f"  Tra tại chỗ: trên Node của trường đó chạy `manage.py ops_lookup {reference}`.",
        ]
        return lines
    if code.origin == trace.CENTRAL_ORIGIN:
        if origin.here:
            lines.append("  Mã do chính Central cấp, nhưng không còn bản ghi (có thể đã quá thời hạn lưu).")
        else:
            lines.append(f"  Mã do Central cấp. Tra tại Central: `manage.py ops_lookup {reference}`.")
        return lines
    if origin.here:
        lines.append("  Mã do chính Node này cấp, nhưng không còn bản ghi (có thể đã quá thời hạn lưu).")
        return lines
    if not _is_central():
        lines += [
            f"  Mã do một Node khác cấp (mã Node bắt đầu bằng {code.node_prefix}).",
            "  Tra tại Central, hoặc trên chính Node đó.",
        ]
        return lines
    if not origin.nodes:
        lines += [
            (
                f"  Mã cho biết Node nguồn có mã bắt đầu bằng {code.node_prefix}, "
                "nhưng Central không có Node đã đăng ký nào như vậy."
            ),
            "  Kiểm tra lại mã (đọc/chép sai?), hoặc Node đó chưa từng được Central cấp định danh.",
        ]
        return lines
    for node in origin.nodes:
        node_id = node["node_id"]
        lines.append(f"  Node nguồn (theo mã): {node['display_name']} — {node_id} (đăng ký: {node['state']})")
        last = origin.last_received.get(node_id)
        unprocessed = origin.unprocessed.get(node_id)
        if unprocessed:
            first = unprocessed[0]
            lines += [
                (
                    "  Central ĐÃ NHẬN báo cáo của Node về mã này nhưng CHƯA XỬ LÝ XONG "
                    f"(nhận lúc {when(first['received_at'])}; trạng thái xử lý: {first['processing_state']})."
                ),
                "  Central sẽ xử lý lại ở lần tra cứu hoặc lần nhận dữ liệu tiếp theo; Node không cần gửi lại.",
                "  Nếu vẫn thấy dòng này sau vài lần tra, báo đầu mối vận hành Central.",
            ]
        elif last is None:
            lines.append("  Central CHƯA NHẬN dữ liệu nào từ Node này (chưa từng nhận gì).")
        else:
            lines.append(
                f"  Central CHƯA NHẬN dữ liệu về mã này từ Node. Lần gần nhất Central nhận dữ liệu "
                f"từ Node này: {when(last)}."
            )
        if not unprocessed:
            lines.append("  Central chưa thể xác nhận việc đã xảy ra hay lý do chưa có dữ liệu.")
        lines.append(f"  Tra tại chỗ: trên Node đó chạy `manage.py ops_lookup {reference}`.")
        known = origin.known_intake.get(node_id)
        if known is not None:
            lines.append(f"  Đầu mối tiếp nhận tại Node: {known[0]} (theo báo cáo gần nhất của Node, {when(known[1])})")
        else:
            lines.append("  Đầu mối tiếp nhận tại Node: Central chưa biết (Node chưa gửi báo cáo nào có đầu mối).")
    if len(origin.nodes) > 1:
        lines.append("  Lưu ý: có hơn một Node trùng phần đầu mã; hỏi thêm tên trường để chọn đúng Node.")
    return lines


# --- held here -----------------------------------------------------------------


def _local_verdict(records, picture):
    """Where the result of a locally recorded operation stands, from what
    this instance itself holds."""
    if any(record.step == "sync.not_enqueued" for record in records):
        return lookup.NODE_SAVED
    for record in records:
        # Only the operation that produced the result has a "result status";
        # a worker cycle or a hand-over that merely mentions the event does not.
        if record.step == "sync.enqueued" and record.related_event_id:
            status = picture.event_status(record.related_event_id)
            if status is not None and (status.outbox or status.inbox):
                state = status.outbox["state"] if status.outbox else ""
                return lookup.verdict_for(state, central_holds_event=status.inbox is not None)
    return None


def _render_local_operations(picture) -> list[str]:
    lines = []
    operations = {}
    for record in picture.operations:
        operations.setdefault(record.operation_id, []).append(record)
    for operation_id, records in operations.items():
        first = records[0]
        code = trace.operation_code(operation_id, origin=trace.code_origin_of(first))
        lines.append(f"== Tác vụ {code}  (operation_id {operation_id}) ==")
        actor = first.actor_id or "(chưa có định danh)"
        role = f", vai trò {first.actor_role}" if first.actor_role else ""
        behalf = f", thay mặt {first.on_behalf_of}" if first.on_behalf_of else ""
        lines.append(f"  Ai:      {first.actor_kind} {actor}{role}{behalf}")
        node = f" {first.origin_node_id}" if first.origin_node_id else ""
        lines.append(
            f"  Ở đâu:   {first.origin_profile}{node} | {first.entry_point} | phiên bản {first.software_version}"
        )
        lines.append(f"  Vì sao:  {first.trigger}" + (f" | lý do: {first.reason}" if first.reason else ""))
        lines.append("  Các bước:")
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
                extras.append(f"sự cố {trace.incident_code(record.incident_id, origin=trace.code_origin_of(record))}")
            lines.append(
                f"    {when(record.occurred_at)}  {record.component:<12} {record.step:<19} "
                f"{record.action:<7} {record.outcome:<8} {subject}"
            )
            if extras:
                lines.append(f"        {' | '.join(extras)}")
        verdict = _local_verdict(records, picture)
        if verdict is not None:
            lines.append(f"  Tình trạng kết quả: {lookup.VERDICT_TEXT[verdict]}")
    return lines


def _render_node_reports(picture) -> list[str]:
    lines = []
    for report in picture.reports:
        name = picture.node_name(report.node_id)
        label = f"{name} — {report.node_id}" if name else str(report.node_id)
        lines.append(f"== Tác vụ {report.code} tại Node {label}  (theo báo cáo của Node) ==")
        lines.append(f"  Node nguồn:        {label}")
        lines.append(f"  Phát sinh lúc:     {when(report.occurred_at)}")
        lines.append(f"  Ai:                {report.actor_kind} {report.actor_id or '(chưa có định danh)'}")
        subject = f"{report.object_type} {report.object_id}".strip()
        lines.append(
            f"  Việc:              {report.action} {subject} | {report.component} | "
            f"{report.entry_point} | phiên bản {report.software_version}"
        )
        code = f" | mã lỗi {report.error_code}" if report.error_code else ""
        lines.append(f"  Bước cuối đã biết: {report.last_step} — kết quả {report.outcome}{code}")
        if report.incident_code:
            lines.append(f"  Sự cố:             {report.incident_code}")
        status = picture.event_status(report.related_event_id) if report.related_event_id else None
        holds = status is not None and status.inbox is not None
        verdict = lookup.verdict_for(report.delivery_state, central_holds_event=holds)
        attempts = ""
        if report.delivery_attempts and verdict != lookup.CENTRAL_CONFIRMED:
            attempts = f" (số lần gửi hỏng theo báo cáo: {report.delivery_attempts})"
        lines.append(f"  Tình trạng kết quả: {lookup.VERDICT_TEXT[verdict]}{attempts}")
        lines.append(
            f"  Node báo cáo lúc:  {when(report.reported_at)} (bản báo cáo số {report.revision}); "
            f"Central ghi nhận {when(report.updated_at)}"
        )
        lines.append(f"  Đầu mối tiếp nhận tại Node: {trace.intake_display(report.intake_owner)}")
        lines.append(f"  Tra chi tiết tại chỗ: trên Node đó chạy `manage.py ops_lookup {report.code}`.")
    return lines


def _render_attempts(picture) -> list[str]:
    lines = []
    for state in picture.attempts:
        lines.append(f"== Bài làm (attempt) {state['attempt_public_id']} ==")
        lines.append(f"  Người học (mã giả): {state['learner_public_id']}")
        lines.append(f"  Bắt đầu: {when(state['started_at'])}")
        if state["submitted_at"] is None:
            lines.append("  Máy này CHƯA lưu bài nộp nào cho bài làm này.")
        else:
            saved = f"điểm {state['score']}/{state['max_score']}" if state["result_saved"] else "CHƯA có kết quả"
            lines.append(f"  Máy này ĐÃ LƯU bài nộp lúc {when(state['submitted_at'])} ({saved}).")
    return lines


def _render_events(picture) -> list[str]:
    lines = []
    for status in picture.events:
        lines.append(f"== Sự kiện đồng bộ {status.event_id} ==")
        if status.outbox is None:
            lines.append("  Hàng gửi (Outbox) tại máy này: không có.")
        else:
            box = status.outbox
            lines.append(
                f"  Hàng gửi (Outbox) tại máy này: trạng thái {box['state']}, số lần gửi hỏng {box['attempts']}"
            )
            if box["last_failure_category"]:
                http = f", HTTP {box['last_http_status']}" if box["last_http_status"] else ""
                lines.append(f"    lỗi gần nhất: {box['last_failure_category']}{http}")
            if box["state"] == "pending":
                lines.append(f"    lần gửi kế tiếp không sớm hơn: {when(box['next_attempt_at'])}")
            if box["state"] == "delivered":
                lines.append(f"    Central xác nhận lúc: {when(box['delivered_at'])}")
            if box["state"] == "dead_letter":
                lines.append(
                    "    ĐÃ NGỪNG TỰ GỬI. Sau khi xử lý nguyên nhân: "
                    f"manage.py sync_events requeue --event-id {status.event_id}"
                )
        if status.inbox is None:
            lines.append("  Hộp nhận (Inbox) tại máy này: không có.")
        else:
            box = status.inbox
            lines.append(
                f"  Hộp nhận (Inbox) tại máy này: nhận từ Node {box['source_node_id']} "
                f"lúc {when(box['received_at'])}; xảy ra tại Node lúc {when(box['occurred_at'])}"
            )
        if _is_central():
            receipts = status.receipts
            lines.append(
                f"  Số lần máy này (Central) được gửi sự kiện: {status.central_received_times} "
                f"(nhận mới {receipts['accepted']}, trùng {receipts['duplicate']}, từ chối {receipts['rejected']})"
            )
        else:
            lines.append(
                f"  Số lần Central được gửi sự kiện này: tra trên Central bằng `manage.py ops_lookup {status.event_id}`."
            )
        confirmed = "ĐÃ xác nhận" if status.central_confirmed else "CHƯA xác nhận"
        lines.append(f"  Kết luận tại máy này: Central {confirmed} sự kiện.")
    return lines


def _render_incidents(picture) -> list[str]:
    lines = []
    for incident in picture.incidents:
        lines.append(f"== Sự cố {incident.code}  (incident_id {incident.incident_id}) ==")
        entry = catalog.describe(incident.error_code)
        lines.append(f"  Mã lỗi: {incident.error_code} | mức độ {incident.severity} | {incident.summary}")
        if incident.origin_node_id and incident.origin_profile == "node":
            name = picture.node_name(incident.origin_node_id)
            where = f"Node {name + ' — ' if name else ''}{incident.origin_node_id}"
        elif incident.origin_node_id:
            where = f"{incident.origin_profile}, liên quan Node {incident.origin_node_id}"
        else:
            where = incident.origin_profile
        lines.append(
            f"  Xảy ra: {when(incident.occurred_at)} tại {where} | "
            f"{incident.component} | {incident.entry_point} | phiên bản {incident.software_version}"
        )
        lines.append(f"  Máy này ghi nhận lúc: {when(incident.recorded_at)}")
        if incident.exception_type:
            lines.append(f"  Loại lỗi: {incident.exception_type}")
        cause = "đang xác minh" if incident.cause == trace.UNDER_INVESTIGATION else incident.cause
        lines.append(f"  Phân loại: {incident.status} | Đầu mối tiếp nhận: {trace.intake_display(incident.intake_owner)}")
        lines.append(f"  Người xử lý: {incident.assigned_to or 'chưa giao'}")
        lines.append(f"  Nguyên nhân: {cause}")
        lines.append(f"  Xử lý ban đầu: {entry.first_response_vi}")
        if incident.bug_id:
            bug = incident.bug
            issue = f"GitHub Issue #{bug.github_issue}" if bug.github_issue else "chưa có GitHub Issue"
            lines.append(f"  Hồ sơ bug: {bug.code} ({issue}) | trạng thái {bug.status} | phụ trách {bug.owner}")
        else:
            lines.append("  Hồ sơ bug: chưa có")
    return lines
