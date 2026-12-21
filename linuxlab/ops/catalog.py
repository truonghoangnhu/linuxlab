"""The one catalog of stable error codes (ADR-016 section 4).

Every code that an OperationRecord or Incident may carry is listed here
with its meaning, owning component, severity, whether retrying can help,
whether it opens an Incident, and the operator's first response. Codes
already defined by another module (sync ACK codes, Outbox failure
categories, diagnostic checks, release-gate exit codes) are listed under
the name that module already uses -- this catalog documents them, it does
not rename them.

A code is a contract: never reuse or repurpose one. Retire a code by
leaving its entry in place.

`python manage.py ops_lookup catalog` prints this table.
"""

from dataclasses import dataclass

INFO = "info"
WARNING = "warning"
ERROR = "error"
CRITICAL = "critical"


@dataclass(frozen=True)
class ErrorCode:
    code: str
    component: str
    severity: str
    retryable: bool
    opens_incident: bool
    operational: bool  # True: a normal operational event, not a software defect by itself
    meaning: str
    first_response_vi: str


_ENTRIES = (
    # --- raised by the ops boundary itself --------------------------------
    ErrorCode(
        "UNEXPECTED_ERROR", "ops", ERROR, False, True, False,
        "An exception nobody handled reached the operation boundary.",
        "Tra mã sự cố bằng ops_lookup; nếu lặp lại, mở hồ sơ bug bằng ops_bug open.",
    ),
    ErrorCode(
        "HTTP_SERVER_ERROR", "ops", ERROR, False, True, False,
        "A view returned HTTP 5xx without raising.",
        "Tra mã sự cố; đọc nhật ký dịch vụ (journalctl) quanh thời điểm đó.",
    ),
    ErrorCode(
        "SERVICE_UNAVAILABLE", "ops", WARNING, True, False, True,
        "The requested content or capability is not available right now (HTTP 503).",
        "Kiểm tra gói bài học đã được kích hoạt chưa (manage_node_package status).",
    ),
    ErrorCode(
        "PERMISSION_DENIED", "ops", INFO, False, False, True,
        "The actor is known but not allowed to do this (HTTP 403).",
        "Bình thường nếu người dùng thiếu quyền; xem ai, làm gì trong bản ghi tác vụ.",
    ),
    ErrorCode(
        "AUTHENTICATION_FAILED", "ops", INFO, False, False, True,
        "No valid identity was presented (HTTP 401).",
        "Với Node: kiểm tra định danh đồng bộ (diagnose_deployment --mode remote).",
    ),
    ErrorCode(
        "REQUEST_INVALID", "ops", INFO, False, False, True,
        "The request was malformed or failed validation (HTTP 400).",
        "Thường là nhập sai; không cần xử lý nếu không lặp lại hàng loạt.",
    ),
    ErrorCode(
        "NOT_FOUND", "ops", INFO, False, False, True,
        "The addressed object does not exist here (HTTP 404).",
        "Kiểm tra địa chỉ hoặc mã đối tượng.",
    ),
    ErrorCode(
        "CONFLICT", "ops", INFO, False, False, True,
        "The request conflicts with current state (HTTP 409).",
        "Ví dụ gói bài học không còn hoạt động; tải lại trang.",
    ),
    ErrorCode(
        "REQUEST_TOO_LARGE", "ops", INFO, True, False, True,
        "The request exceeded a size or count limit (HTTP 413).",
        "Với đồng bộ: tiến trình tự chia nhỏ lô; không cần thao tác.",
    ),
    ErrorCode(
        "COMMAND_FAILED", "ops", WARNING, False, False, True,
        "A management command ended with an expected, reported failure (CommandError).",
        "Đọc thông báo lệnh in ra; sửa tham số hoặc cấu hình rồi chạy lại.",
    ),
    ErrorCode(
        "TRACE_WRITE_FAILED", "ops", ERROR, True, False, False,
        "A best-effort trace record could not be stored; the operation itself continued.",
        "Xem dòng 'linuxlab.ops.fallback' trong nhật ký dịch vụ; kiểm tra cơ sở dữ liệu.",
    ),
    ErrorCode(
        "TRACE_ACCESS_DENIED", "ops", WARNING, False, False, True,
        "Someone without the permission tried to view, search or export trace records.",
        "Xác minh người thực hiện; cấp quyền nếu chính đáng.",
    ),
    # --- learning ---------------------------------------------------------
    ErrorCode(
        "SUBMISSION_REJECTED", "learning", INFO, False, False, True,
        "The submission was refused (invalid, or the attempt was already submitted); nothing changed.",
        "Bình thường khi bấm nộp hai lần; bài đã nộp trước đó vẫn nguyên. Nếu chưa nộp, kiểm tra lại câu trả lời.",
    ),
    # --- sync, Node side --------------------------------------------------
    ErrorCode(
        "SYNC_DISABLED", "sync", WARNING, False, False, True,
        "The result was saved on the Node but no sync event was created because sync is off.",
        "Kết quả chỉ nằm tại Node và không tự gửi sau này. Bật LINUXLAB_SYNC_ENABLED trước giờ học.",
    ),
    ErrorCode(
        "SYNC_EVENT_NOT_SYNCABLE", "sync", INFO, False, False, True,
        "This event type has no sync contract; it stays local by design.",
        "Không cần thao tác.",
    ),
    ErrorCode(
        "SYNC_DELIVERY_DEFERRED", "sync", INFO, True, False, True,
        "Central could not be reached or answered with a temporary failure; the events "
        "stay queued on the Node and are retried within the retry budget.",
        "Bình thường khi mất mạng. Xem số lần thử bằng ops_lookup; không chạy tiến trình "
        "đồng bộ liên tục trong lúc biết chắc đang mất mạng.",
    ),
    ErrorCode(
        "SYNC_DEAD_LETTER_TRANSIENT", "sync", WARNING, True, True, True,
        "A sync event used up its retry budget while Central was unreachable.",
        "Khi Central gọi được lại: sync_events requeue --event-id <mã> (hoặc requeue --all cho "
        "mọi sự kiện ngừng gửi vì mất kết nối), rồi sync_events --once.",
    ),
    ErrorCode(
        "SYNC_DEAD_LETTER_AUTH", "sync", ERROR, False, True, True,
        "Central rejected the Node credential; the attempted events were dead-lettered.",
        "Cấp lại hoặc xoay định danh Node (manage_sync_node), cập nhật node.env, rồi "
        "sync_events requeue --all --cause authentication.",
    ),
    ErrorCode(
        "SYNC_DEAD_LETTER_REJECTED", "sync", ERROR, False, True, False,
        "Central permanently rejected a sync event or request.",
        "Không requeue khi chưa rõ nguyên nhân. Kiểm tra phiên bản Node/Central có khớp không; "
        "nếu khớp, mở hồ sơ bug. Sửa xong mới requeue từng sự kiện bằng --event-id.",
    ),
    # --- sync, Central side (ACK codes of linuxlab.sync.ingestion) --------
    ErrorCode(
        "SOURCE_MISMATCH", "sync", ERROR, False, True, False,
        "An event names a source Node other than the authenticated Node.",
        "Kiểm tra cấu hình LINUXLAB_NODE_ID của Node gửi.",
    ),
    ErrorCode(
        "UNSUPPORTED_EVENT", "sync", WARNING, False, False, True,
        "Central has no contract for this event type.",
        "Central cũ hơn Node: nâng cấp Central trước.",
    ),
    ErrorCode(
        "UNSUPPORTED_SCHEMA", "sync", WARNING, False, False, True,
        "Central has no contract for this schema version of the event type.",
        "Central cũ hơn Node: nâng cấp Central trước.",
    ),
    ErrorCode(
        "INVALID_PAYLOAD", "sync", ERROR, False, True, False,
        "An event payload failed its contract validation at Central.",
        "Có khả năng là lỗi phần mềm ở Node: mở hồ sơ bug kèm mã sự kiện.",
    ),
    ErrorCode(
        "IDEMPOTENCY_CONFLICT", "sync", ERROR, False, True, False,
        "An event id arrived again with different content.",
        "Không gửi lại; giữ nguyên hai bản và mở hồ sơ bug.",
    ),
    ErrorCode(
        "EVENT_TOO_LARGE", "sync", ERROR, False, False, False,
        "A single event exceeds the batch byte limit.",
        "Mở hồ sơ bug; sự kiện này không tự gửi được.",
    ),
    # --- documented, owned and reported elsewhere -------------------------
    ErrorCode(
        "DIAGNOSTIC_CHECK_FAILED", "core", WARNING, False, False, True,
        "A diagnose_deployment check reported FAIL (DB_CONNECTIVITY, SCHEMA_STATE, "
        "SIGNING_KEY, TRUST_KEY, NODE_REGISTRATION, SYNC_RETRY_POLICY, "
        "CENTRAL_CONNECTIVITY, CENTRAL_AUTH_ACCEPTANCE). Reported on the command's own "
        "output; by design it writes nothing to the database.",
        "Chạy lại diagnose_deployment và đọc dòng FAIL; xem docs/operator/troubleshooting.md.",
    ),
    ErrorCode(
        "RELEASE_GATE_FAILURE", "release_gate", ERROR, False, False, False,
        "scripts/phase1_release_gate.py exited 2-5 (PRECHECK_FAILURE, STARTUP_FAILURE, "
        "SCENARIO_FAILURE, CLEANUP_FAILURE). Recorded in release-evidence.json, not here.",
        "Đọc release-evidence.md của lượt chạy; xem bảng mã thoát trong troubleshooting.md.",
    ),
)

CATALOG = {entry.code: entry for entry in _ENTRIES}

_UNKNOWN = ErrorCode(
    "UNCATALOGUED", "ops", ERROR, False, True, False,
    "A code that is not in the catalog was reported.",
    "Bổ sung mã vào linuxlab/ops/catalog.py; tra sự cố như UNEXPECTED_ERROR.",
)

# HTTP status -> catalog code for responses a view returned without naming one.
HTTP_STATUS_CODES = {
    400: "REQUEST_INVALID",
    401: "AUTHENTICATION_FAILED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    405: "REQUEST_INVALID",
    409: "CONFLICT",
    413: "REQUEST_TOO_LARGE",
    503: "SERVICE_UNAVAILABLE",
}


def describe(code: str) -> ErrorCode:
    """The catalog entry for `code`; an UNCATALOGUED placeholder (which
    opens an incident) if the code was never registered."""
    return CATALOG.get(code, _UNKNOWN)


def all_codes():
    return [CATALOG[code] for code in sorted(CATALOG)]
