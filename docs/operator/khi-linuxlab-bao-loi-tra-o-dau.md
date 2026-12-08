# Khi LinuxLab báo lỗi, tra ở đâu?

Trang này dành cho người vận hành Central và Node (giáo viên phụ trách phòng
máy, quản trị viên). Quyết định thiết kế: [ADR-016](../adr/ADR-016-operations-trace-incidents-bugs.md).
Quy ước cho người phát triển và bảng bao phủ:
[OPS_TRACEABILITY.md](../development/OPS_TRACEABILITY.md).

## 1. Ba câu trả lời ngắn

| Câu hỏi | Trả lời |
| --- | --- |
| Có lỗi thì vào đâu? | Chạy `manage.py ops_lookup <mã>` trên máy nơi việc xảy ra (Node của trường, hoặc Central). Có giao diện web tương đương tại `/django-admin/ops/` cho người được cấp quyền. |
| Tra bằng mã nào? | Mã hiện trên màn hình: `INC-…` (mã sự cố) hoặc `OP-…` (mã tác vụ). Không có mã thì tra theo đối tượng (`attempt:<mã bài làm>`), hoặc theo Node và khoảng thời gian. |
| Ai đang chịu trách nhiệm? | Sự cố: dòng “Đầu mối tiếp nhận”. Bug đã xác nhận: dòng “Đang phụ trách” của hồ sơ bug (`manage.py ops_bug show BUG-…`), kèm một GitHub Issue chính. |

## 2. Ba loại mã

| Mã | Dạng hiển thị | Nghĩa | Sinh ra khi nào |
| --- | --- | --- | --- |
| Mã tác vụ `operation_id` | `OP-1A2B-3C4D-5E6F` | Một việc cụ thể đã chạy trên một máy: một lần nộp bài, một lệnh quản trị, một chu kỳ đồng bộ | Mọi yêu cầu web, mọi lệnh quản trị, mỗi chu kỳ đồng bộ có việc |
| Mã sự cố `incident_id` | `INC-1A2B-3C4D-5E6F` | Một lần có chuyện không ổn | Lỗi ngoài dự kiến; kết quả ngừng tự gửi; Central từ chối dữ liệu theo cách gợi ý lỗi phần mềm |
| Mã bug `bug_id` | `BUG-1A2B-3C4D` + số GitHub Issue | Một lỗi phần mềm đã xác nhận. Một bug gom nhiều sự cố ở nhiều trường | Người bảo trì xác nhận tại Central |

Thêm một mã có sẵn từ trước: **mã sự kiện đồng bộ** (một UUID). Node và
Central dùng chung mã này cho cùng một kết quả, nên đây là cầu nối khi cần
tra tiếp từ Node sang Central.

Mất mạng, nhập sai, bị từ chối quyền là **sự kiện vận hành bình thường**:
chúng được ghi thành tác vụ thất bại hoặc bị từ chối kèm mã lỗi, không tự
thành sự cố hay bug.

## 3. Cách tra

Trên Node hoặc Central, tại thư mục cài LinuxLab (thay `node` bằng `central`
khi ở Central):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py ops_lookup OP-1A2B-3C4D-5E6F
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py ops_lookup INC-1A2B-3C4D-5E6F
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py ops_lookup attempt:<mã bài làm>
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py ops_lookup <mã sự kiện đồng bộ>
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py ops_lookup --node <mã Node> --from 2026-12-08T16:00 --to 2026-12-08T17:00
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py ops_lookup --status new
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py ops_lookup catalog SYNC_DISABLED
```

- Giờ nhập ở `--from`/`--to` không kèm múi giờ được hiểu theo giờ vận hành
  (mặc định giờ Việt Nam). Kết quả luôn in cả giờ UTC và giờ vận hành.
- Bộ lọc khác: `--event`, `--object type:id`, `--outcome success|failure|denied|skipped`,
  `--error-code`, `--limit`. `--format json` xuất các bản ghi tác vụ.
- `ops_lookup catalog` in toàn bộ danh mục mã lỗi: ý nghĩa, thành phần phụ
  trách, mức độ, thử lại có ích không, và việc cần làm đầu tiên.
- Mã tác vụ chỉ có trên máy nơi việc xảy ra. Việc ở Node thì tra trên Node.
  Central chỉ có: các lần Node giao sự kiện, và các sự cố Node gửi lên.
- Mỗi lần tra cứu cũng được ghi lại (ai tra, phạm vi nào).

Mỗi bản ghi tác vụ trả lời: **Ai** (loại và mã giả của người/dịch vụ, vai
trò), **Khi nào** (lúc xảy ra, lúc máy này ghi nhận, thời lượng), **Ở đâu**
(Central/Node nào, thành phần, lệnh hoặc địa chỉ, phiên bản phần mềm),
**Làm gì** (thao tác, đối tượng, phạm vi, số lượng), **Vì sao** (nguồn kích
hoạt, lý do người có quyền nêu), **Kết quả** (bước, thành công/thất bại/bị
từ chối, mã lỗi, số lần thử, mã sự cố, mã sự kiện đồng bộ).

Học sinh làm bài không cần tài khoản được ghi bằng **mã giả** của người học,
không có tên. Muốn biết mã giả đó là em nào, đối chiếu với mã bài làm
(`Attempt …`) mà giáo viên đã ghi lại trên lớp.

## 4. Ví dụ hoàn chỉnh: “Học sinh đã nộp bài nhưng Central chưa thấy kết quả”

Ví dụ dưới đây đã chạy thật ngày 08/12/2026 trên máy phát triển, với một
Node và một Central là hai dịch vụ riêng, hai cơ sở dữ liệu riêng, dữ liệu
giả. Kết quả in nguyên văn; riêng tên tài khoản hệ điều hành của người chạy
lệnh được thay bằng `giaovien`.

**Tình huống.** Internet của trường đang mất. Một học sinh nộp quiz. Sau khi
nộp, trang hiện `Mã tác vụ: OP-AA68-A581-4186`. Giáo viên báo: Central chưa
có kết quả.

**Bước 1 — trên Node, tra bằng mã giáo viên đọc được.**

```
$ manage.py ops_lookup OP-AA68-A581-4186
== Tác vụ OP-AA68-A581-4186  (operation_id aa68a581-4186-46b9-bafa-84cffd203c1f) ==
  Ai:      guest 77e790d4-ac34-4d58-b959-4127bf2420a3
  Ở đâu:   node 94b5b5b9-09af-4340-94c7-fdabf584e754 | POST learn-attempt-submit | phiên bản 0.1.0+demo
  Vì sao:  http_request
  Các bước:
    2026-12-08 09:29:38Z (16:29:38 +07)  learning     result.saved        submit  success  attempt 6a5e0d47-03e3-4ff2-aae7-13f4e878ad87
    2026-12-08 09:29:38Z (16:29:38 +07)  sync         sync.enqueued       sync    success  attempt 6a5e0d47-03e3-4ff2-aae7-13f4e878ad87
        sự kiện 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3
    2026-12-08 09:29:38Z (16:29:38 +07)  learning     request.completed   submit  success  attempt 6a5e0d47-03e3-4ff2-aae7-13f4e878ad87
        52 ms
== Bài làm (attempt) 6a5e0d47-03e3-4ff2-aae7-13f4e878ad87 ==
  Người học (mã giả): 77e790d4-ac34-4d58-b959-4127bf2420a3
  Bắt đầu: 2026-12-08 09:29:38Z (16:29:38 +07)
  Máy này ĐÃ LƯU bài nộp lúc 2026-12-08 09:29:38Z (16:29:38 +07) (điểm 1/5).
== Sự kiện đồng bộ 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3 ==
  Hàng gửi (Outbox) tại máy này: trạng thái pending, số lần gửi hỏng 3
    lỗi gần nhất: TRANSIENT_FAILURE
    lần gửi kế tiếp không sớm hơn: 2026-12-08 09:30:09Z (16:30:09 +07)
  Hộp nhận (Inbox) tại máy này: không có.
  Số lần Central được gửi sự kiện này: tra trên Central bằng `manage.py ops_lookup 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3`.
  Kết luận tại máy này: Central CHƯA xác nhận sự kiện.
-- Hàng gửi của máy này theo trạng thái: pending 1
```

Đọc kết quả:

| Câu hỏi | Trả lời lấy từ đâu |
| --- | --- |
| Ai, phiên nào đã nộp? | `Ai: guest 77e790d4-…` — mã giả của người học; bài làm `6a5e0d47-…` |
| Lúc nào? | 16:29:38 giờ Việt Nam (09:29:38 UTC) |
| Node đã lưu chưa? | “Máy này ĐÃ LƯU bài nộp … (điểm 1/5)” và bước `result.saved` |
| Đồng bộ tới bước nào? | Đã tạo sự kiện (`sync.enqueued`), đang chờ gửi (`pending`) |
| Có thử lại không? | 3 lần gửi hỏng, lỗi `TRANSIENT_FAILURE` (không tới được Central) |
| Kết luận | Node đã lưu, Central chưa xác nhận. Đây là mất mạng, không phải mất bài. |

Không có mã thì tra theo Node và giờ, rồi tìm dòng nộp bài:
`manage.py ops_lookup --node 94b5b5b9-… --from 2026-12-08T16:25 --to 2026-12-08T16:35`.

**Bước 2 — có mạng lại.** Trong lượt chạy này, lần gửi đầu tiên sau khi có
mạng tới được Central nhưng câu trả lời bị rớt trên đường về, nên Node gửi
lại một lần nữa. Tra lại cùng mã trên Node (phần đầu giống bước 1, lược bớt):

```
$ manage.py ops_lookup OP-AA68-A581-4186
…
== Sự kiện đồng bộ 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3 ==
  Hàng gửi (Outbox) tại máy này: trạng thái delivered, số lần gửi hỏng 4
    lỗi gần nhất: TRANSIENT_FAILURE
    Central xác nhận lúc: 2026-12-08 09:30:26Z (16:30:26 +07)
  Hộp nhận (Inbox) tại máy này: không có.
  Số lần Central được gửi sự kiện này: tra trên Central bằng `manage.py ops_lookup 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3`.
  Kết luận tại máy này: Central ĐÃ xác nhận sự kiện.
-- Hàng gửi của máy này theo trạng thái: delivered 1
```

**Bước 3 — trên Central, tra theo bài làm (hoặc theo mã sự kiện).**

```
$ manage.py ops_lookup attempt:6a5e0d47-03e3-4ff2-aae7-13f4e878ad87
== Tác vụ OP-1826-802D-B131  (operation_id 1826802d-b131-4bdc-a78e-e33b35fc821e) ==
  Ai:      node 94b5b5b9-09af-4340-94c7-fdabf584e754, vai trò node
  Ở đâu:   central | POST sync-events | phiên bản 0.1.0+demo
  Vì sao:  http_request
  Các bước:
    2026-12-08 09:30:17Z (16:30:17 +07)  sync         central.accepted    sync    success  sync_event 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3
        số lượng 1 | sự kiện 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3
== Tác vụ OP-249D-6E87-70EC  (operation_id 249d6e87-70ec-489e-8ffc-65443dcb19b0) ==
  Ai:      node 94b5b5b9-09af-4340-94c7-fdabf584e754, vai trò node
  Ở đâu:   central | POST sync-events | phiên bản 0.1.0+demo
  Vì sao:  http_request
  Các bước:
    2026-12-08 09:30:26Z (16:30:26 +07)  sync         central.duplicate   sync    success  sync_event 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3
        số lượng 1 | sự kiện 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3
== Sự kiện đồng bộ 2fb8dd91-db1e-4cfd-8d39-fc6da5b51ee3 ==
  Hàng gửi (Outbox) tại máy này: không có.
  Hộp nhận (Inbox) tại máy này: nhận từ Node 94b5b5b9-09af-4340-94c7-fdabf584e754 lúc 2026-12-08 09:30:17Z (16:30:17 +07); xảy ra tại Node lúc 2026-12-08 09:29:38Z (16:29:38 +07)
  Số lần máy này (Central) được gửi sự kiện: 2 (nhận mới 1, trùng 1, từ chối 0)
  Kết luận tại máy này: Central ĐÃ xác nhận sự kiện.
```

Central đã được gửi kết quả này **2 lần** (16:30:17 nhận mới, 16:30:26 báo
trùng) và chỉ giữ **một** bản. Giờ xảy ra tại Node (16:29:38) và giờ Central
nhận (16:30:17) được ghi riêng.

**Bước 4 — khi xác nhận có lỗi phần mềm.** Cũng trong lượt chạy này, một sự
kiện giả vi phạm quy ước dữ liệu (điểm lớn hơn điểm tối đa) được gửi tới
Central. Central từ chối và mở sự cố; mã sự cố nằm trong câu trả lời.

```
$ manage.py ops_lookup INC-3EDE-F021-8A8F
== Sự cố INC-3EDE-F021-8A8F  (incident_id 3edef021-8a8f-4851-90ed-d4d9ae1a4d5e) ==
  Mã lỗi: INVALID_PAYLOAD | mức độ error | An event payload failed its contract validation at Central.
  Xảy ra: 2026-12-08 09:30:28Z (16:30:28 +07) tại central, liên quan Node 94b5b5b9-09af-4340-94c7-fdabf584e754 | sync | POST sync-events | phiên bản 0.1.0+demo
  Máy này ghi nhận lúc: 2026-12-08 09:30:28Z (16:30:28 +07)
  Phân loại: new | Đầu mối tiếp nhận: system-administrator
  Nguyên nhân: đang xác minh
  Xử lý ban đầu: Có khả năng là lỗi phần mềm ở Node: mở hồ sơ bug kèm mã sự kiện.
  Hồ sơ bug: chưa có
```

Người bảo trì xác nhận đây là bug, mở **một** hồ sơ và nêu người phụ trách,
gắn số GitHub Issue, rồi chuyển sang đang sửa. (Số `#5` dưới đây chỉ để minh
hoạ: lượt chạy thử không tạo Issue nào trên GitHub, và số này không liên quan
tới Issue hay pull request số 5 thật của repo.)

```
$ manage.py ops_bug open INC-3EDE-F021-8A8F --title "Central từ chối kết quả có điểm lớn hơn điểm tối đa" --owner maintainer-a
$ manage.py ops_bug issue BUG-F86D-0E3D --number 5
$ manage.py ops_bug status BUG-F86D-0E3D in_progress
$ manage.py ops_bug show BUG-F86D-0E3D
== Hồ sơ bug BUG-F86D-0E3D: Central từ chối kết quả có điểm lớn hơn điểm tối đa ==
  Đang phụ trách:      maintainer-a
  Trạng thái:          in_progress
  GitHub Issue chính:  https://github.com/truonghoangnhu/linuxlab/issues/5
  Phát hiện từ:        2026-12-08 16:30 +07 | gần nhất 2026-12-08 16:30 +07
  Chức năng ảnh hưởng: sync / POST sync-events
  Phiên bản ảnh hưởng: 0.1.0+demo
  Số lần xảy ra:       1 trên 1 Node
  Nguyên nhân:         đang xác minh
  Sửa tại (PR/commit): -
  Test chứng minh:     -
  Phiên bản đã triển khai và xác nhận: -
  Sự cố liên quan:
    INC-3EDE-F021-8A8F  2026-12-08 16:30 +07  Node 94b5b5b9-09af-4340-94c7-fdabf584e754  phiên bản 0.1.0+demo
  Lịch sử xử lý:
    2026-12-08 16:30 +07  giaovien: confirmed from INC-3EDE-F021-8A8F; 1 incident(s) grouped; owner maintainer-a
    2026-12-08 16:30 +07  giaovien: issue_linked #5
    2026-12-08 16:30 +07  giaovien: status confirmed -> in_progress
```

Từ lúc đó, tra bằng mã sự cố là thấy ngay hồ sơ và người phụ trách:

```
$ manage.py ops_lookup --status bug_confirmed
== Sự cố INC-3EDE-F021-8A8F  (incident_id 3edef021-8a8f-4851-90ed-d4d9ae1a4d5e) ==
  Hồ sơ bug: BUG-F86D-0E3D (GitHub Issue #5) | trạng thái in_progress | phụ trách maintainer-a
```

## 5. Phân loại sự cố và sổ bug

**Sự cố** (mọi máy):

```
manage.py ops_bug triage INC-… --status investigating --intake "Cô Lan" --cause "…"
```

| Phân loại | Nghĩa |
| --- | --- |
| `new` | Chưa ai xem |
| `operational` | Sự kiện vận hành bình thường (ví dụ kết quả ngừng tự gửi do mất mạng) |
| `investigating` | Đang xác minh nguyên nhân |
| `bug_confirmed` | Đã gắn vào một hồ sơ bug |
| `resolved` | Đã xử lý, không phải lỗi phần mềm |

Đầu mối tiếp nhận mặc định là `node-administrator` (Node) hoặc
`system-administrator` (Central); đặt tên người thật bằng biến
`LINUXLAB_INCIDENT_INTAKE` trong tệp cấu hình.

**Sổ bug** (chỉ ở Central, để không bao giờ có hai hồ sơ chính):

| Việc | Lệnh |
| --- | --- |
| Xác nhận bug từ một sự cố | `ops_bug open INC-… --title "…" --owner <người phụ trách>` |
| Xem hồ sơ; liệt kê bug đang mở | `ops_bug show BUG-…` (hoặc `#<số Issue>`); `ops_bug list` |
| Đổi người phụ trách | `ops_bug assign BUG-… --owner <người mới>` |
| Lấy nội dung đã khử dữ liệu nhạy cảm để tạo GitHub Issue | `ops_bug issue-body BUG-…` |
| Gắn số Issue chính | `ops_bug issue BUG-… --number <N>` |
| Chuyển trạng thái | `ops_bug status BUG-… <trạng thái> [--root-cause …] [--fix …] [--test …] [--deployed …]` |
| Mở lại; gắn thêm sự cố; tách sự cố gom nhầm; gộp hai hồ sơ | `ops_bug reopen`, `link`, `split`, `merge` |

Vòng đời: `confirmed → in_progress → fixed_in_code → deployed_verified → closed`.

- `fixed_in_code` (đã sửa trong mã) bắt buộc nêu nguyên nhân đã xác minh,
  PR/commit sửa và test chứng minh.
- `deployed_verified` (đã triển khai và xác nhận) bắt buộc nêu phiên bản đã
  triển khai. Hai trạng thái này cố ý tách riêng.
- Cùng lỗi xảy ra lại ở trường khác hay phiên bản khác thì tự gom vào hồ sơ
  cũ, cộng số lần, cập nhật lần gần nhất và danh sách phiên bản.
- Lỗi tái diễn sau khi đã `deployed_verified` hoặc `closed` thì **mở lại
  chính hồ sơ đó**, giữ nguyên lịch sử.

**GitHub là công khai.** Chỉ dán lên Issue nội dung do `ops_bug issue-body`
in ra (mã lỗi, thành phần, phiên bản, số lần). Không dán mã Node, mã tác vụ,
mã sự cố, tên trường, tên người hay ghi chú phân loại.

## 6. Khi màn hình báo lỗi

Trang lỗi của LinuxLab viết:

> LinuxLab gặp lỗi khi xử lý yêu cầu … Mã sự cố: **INC-…** — Mã tác vụ: **OP-…**

Học sinh hoặc giáo viên đọc hoặc chụp lại hai mã. Người vận hành chạy
`ops_lookup INC-…` trên Node đó. Với trang nộp quiz, hai mã hiện ngay dưới
kết quả, kể cả khi nộp thành công (chỉ có mã tác vụ).

Nếu trang ghi “(không ghi được)” thay cho mã sự cố: chính việc ghi sự cố đã
hỏng (thường do cơ sở dữ liệu). Vẫn có mã tác vụ; tìm dòng
`TRACE_WRITE_FAILED` kèm mã đó trong nhật ký dịch vụ
(`sudo journalctl -u linuxlab-node -n 200 --no-pager`), rồi theo
[troubleshooting.md](troubleshooting.md).

## 7. Những gì không nằm trong tra cứu này

- `/healthz`, `/readyz`, `diagnose_deployment` và lệnh kiểm tra kết nối
  Central (probe) không ghi gì vào cơ sở dữ liệu theo thiết kế; kết quả của
  chúng in ra tại chỗ.
- Thao tác trực tiếp vào cơ sở dữ liệu (`psql`, sao lưu/khôi phục),
  `manage.py shell`, và việc đọc tệp cấu hình, khoá, gói bài học trên đĩa
  không đi qua LinuxLab nên không có bản ghi tác vụ.
- Trang quản trị Wagtail chỉ được ghi ở mức chung (ai, lúc nào, địa chỉ nào,
  kết quả), chưa chi tiết tới từng trang bài học.

Bảng đầy đủ: [OPS_TRACEABILITY.md](../development/OPS_TRACEABILITY.md), mục 2.

## 8. Quyền xem và thời hạn lưu

- Lệnh `ops_lookup` chạy bằng quyền của người có quyền vào máy chủ.
- Trên web (`/django-admin/ops/`): quyền xem, quyền xuất và quyền phân loại
  là ba quyền riêng, không ai có sẵn; quản trị viên cấp cho từng tài khoản.
- Bản ghi không chứa mật khẩu, khoá, đáp án, bài làm hay nội dung yêu cầu.
- Xoá bản ghi cũ chỉ qua `manage.py ops_retention`, phải nêu ngày mốc và lý
  do; lần xoá cũng được ghi lại. Sự cố và hồ sơ bug không bị xoá. Thời hạn
  đề xuất: 180 ngày cho lượt đọc thông thường, 5 năm cho phần còn lại — chờ
  Owner xác nhận.
- Sao lưu: nằm trong bản sao lưu cơ sở dữ liệu thông thường
  ([backup-restore.md](backup-restore.md)).
