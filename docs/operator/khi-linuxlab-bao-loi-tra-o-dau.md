# Khi LinuxLab báo lỗi, tra ở đâu?

Trang này dành cho người trực vận hành Central và người phụ trách Node (giáo
viên phòng máy, quản trị viên). Quyết định thiết kế:
[ADR-016](../adr/ADR-016-operations-trace-incidents-bugs.md). Quy ước cho
người phát triển và bảng bao phủ:
[OPS_TRACEABILITY.md](../development/OPS_TRACEABILITY.md).

## 1. Ba câu trả lời ngắn

| Câu hỏi | Trả lời |
| --- | --- |
| Có lỗi thì vào đâu? | **Bắt đầu tại Central.** Chạy `manage.py ops_lookup <mã>` trên Central, hoặc mở “Tra cứu theo mã” tại `/django-admin/ops/operationrecord/lookup/`. Không cần biết trước việc xảy ra ở máy nào. |
| Tra bằng mã nào? | Chính mã giáo viên thấy trên màn hình: `OP-…` (mã tác vụ) hoặc `INC-…` (mã sự cố). Mã có sẵn phần định danh Node nơi nó được cấp. |
| Ai đang chịu trách nhiệm? | Sự cố: dòng “Đầu mối tiếp nhận” (đặt bằng `LINUXLAB_INCIDENT_INTAKE`) và “Người xử lý”. Bug đã xác nhận: dòng “Đang phụ trách” trong `ops_bug show BUG-…`, kèm đúng một GitHub Issue chính. |

## 2. Các loại mã

| Mã | Dạng hiển thị | Nghĩa |
| --- | --- | --- |
| Mã tác vụ `operation_id` | `OP-88E38E08-4907-73CC-856E` | Một việc cụ thể đã chạy trên một máy: một lần nộp bài, một lệnh quản trị, một chu kỳ đồng bộ |
| Mã sự cố `incident_id` | `INC-88E38E08-1788-055C-05E5` | Một lần có chuyện không ổn |
| Mã bug `bug_id` | `BUG-61DE-32B9` + số GitHub Issue | Một lỗi phần mềm. Một bug gom nhiều sự cố ở nhiều trường |

Nhóm đầu tiên sau `OP-`/`INC-` cho biết **nơi cấp mã**:

| Nhóm đầu | Nghĩa |
| --- | --- |
| 8 ký tự, ví dụ `88E38E08` | 8 ký tự đầu của mã Node (đúng như mã Node hiện trong đăng ký tại Central) |
| `C` | Mã do Central cấp |
| `L` | Mã do một Node chưa được cấp định danh đồng bộ cấp; Central không xác định được Node |
| không có (ví dụ `OP-4907-73CC-856E`) | Mã dạng cũ, cấp trước khi có phần Node. Vẫn tra được tại chỗ; tại Central chỉ tra được nếu Node đã gửi báo cáo |

Thêm một mã có sẵn từ trước: **mã sự kiện đồng bộ** (một UUID), Node và
Central dùng chung cho cùng một kết quả.

Mất mạng, nhập sai, bị từ chối quyền là **sự kiện vận hành bình thường**:
chúng được ghi thành tác vụ thất bại hoặc bị từ chối kèm mã lỗi, không tự
thành sự cố hay bug.

## 3. Cách tra

Tại Central (thay `central` bằng `node` khi ở Node):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup OP-88E38E08-4907-73CC-856E
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup INC-88E38E08-1788-055C-05E5
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup attempt:<mã bài làm>
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup <mã sự kiện đồng bộ>
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup --node <mã Node> --from 2026-12-08T18:00 --to 2026-12-08T19:00
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup --status new
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup catalog SYNC_DISABLED
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py ops_lookup intake
```

Trên web: `/django-admin/ops/operationrecord/lookup/` (“Tra cứu theo mã”) —
nhập mã, kết quả giống hệt lệnh trên. Cần quyền `ops.view_operationrecord`;
người không có quyền nhận trang 403 và lần thử đó được ghi lại.

Central trả lời một trong ba kiểu, và chỉ nói điều nó thực sự biết:

1. **Đã có báo cáo của Node** — in Node nguồn, thời điểm phát sinh, bước
   cuối đã biết, kết quả, đầu mối tiếp nhận tại Node và **tình trạng kết quả**.
2. **Chưa nhận gì về mã này** — in Node nguồn đọc từ mã, lần gần nhất Central
   nhận dữ liệu từ Node đó, nơi tra tại chỗ, và đầu mối của Node nếu Central
   từng được báo. Tiền tố Node chưa đủ để xác nhận tác vụ đã xảy ra.
3. **Không xác định được Node** (mã dạng cũ, mã `L`, hoặc không có Node đăng
   ký nào khớp) — in cách tìm bằng thông tin bổ sung.

**Tình trạng kết quả** luôn là một trong bốn:

| Dòng hiển thị | Nghĩa | Việc cần làm |
| --- | --- | --- |
| `Node ĐÃ LƯU; KHÔNG có sự kiện đồng bộ (đồng bộ tắt lúc thao tác)` | Kết quả chỉ nằm tại Node, sẽ không tự gửi | Bật `LINUXLAB_SYNC_ENABLED` trước giờ học lần sau; kết quả cũ đọc tại Node |
| `Node ĐÃ LƯU; ĐANG CHỜ GỬI lên Central` | Bình thường khi mất mạng | Chờ có mạng và tiến trình đồng bộ chạy |
| `Node ĐÃ LƯU; ĐÃ HẾT LƯỢT THỬ gửi (dead_letter)` | Kết quả ngừng tự gửi | Tại Node: `manage.py sync_events requeue --event-id <mã sự kiện>` (hoặc `requeue --all` cho mọi kết quả ngừng gửi vì mất kết nối; kết quả bị Central từ chối thì điều tra trước, không gửi lại nguyên trạng) rồi `sync_events --once` |
| `Central ĐÃ XÁC NHẬN` | Central đang giữ kết quả | Không |

Giờ nhập ở `--from`/`--to` không kèm múi giờ được hiểu theo giờ vận hành (mặc
định giờ Việt Nam). Kết quả luôn in cả giờ UTC và giờ vận hành. Mỗi lần tra
cứu cũng được ghi lại (ai tra, phạm vi nào).

Học sinh làm bài không cần tài khoản được ghi bằng **mã giả** của người học,
không có tên. Muốn biết mã giả đó là em nào, đối chiếu với mã bài làm
(`Attempt …`) mà giáo viên đã ghi lại trên lớp.

## 4. Ví dụ hoàn chỉnh đã chạy thật

Chạy ngày 08/12/2026 trên máy phát triển: một Node và một Central là hai dịch
vụ riêng với **hai cơ sở dữ liệu riêng**, dữ liệu giả (tên trường, tên người,
số điện thoại đều là giả). Mẫu ở bước 1 dùng câu thông báo hiện tại của Central.
Chỗ `…` là phần lược bớt.

**Tình huống.** Internet của trường đang mất. Một học sinh nộp quiz; trang
hiện `Mã tác vụ: OP-88E38E08-4907-73CC-856E`. Giáo viên nhắn cho người trực
Central: “học sinh đã nộp bài nhưng chưa thấy kết quả”, kèm mã đó.

### Bước 1 — tại Central, chỉ với mã, khi Node đang offline

```
$ manage.py ops_lookup OP-88E38E08-4907-73CC-856E
== OP-88E38E08-4907-73CC-856E: máy này (Central) không giữ bản ghi nào cho mã này ==
  Node nguồn (theo mã): Trường THPT Thử Nghiệm - phòng máy B2 — 88e38e08-d6f9-45bb-bb70-95754766e216 (đăng ký: active)
  Central CHƯA NHẬN dữ liệu nào từ Node này (chưa từng nhận gì).
  Central chưa thể xác nhận việc đã xảy ra hay lý do chưa có dữ liệu.
  Tra tại chỗ: trên Node đó chạy `manage.py ops_lookup OP-88E38E08-4907-73CC-856E`.
  Đầu mối tiếp nhận tại Node: Central chưa biết (Node chưa gửi báo cáo nào có đầu mối).
-- Đầu mối tiếp nhận của máy này (Central): Trực vận hành Central (giả) - 0000 000 000
```

Người trực biết ngay: trường nào, Node nào, và rằng Central chưa có gì — không
phải hỏi lại giáo viên “máy nào”.

Nếu Central đã nhận báo cáo của Node về mã đó nhưng bước xử lý gặp lỗi tạm thời,
dòng “CHƯA NHẬN” được thay bằng `Central ĐÃ NHẬN báo cáo của Node về mã này nhưng
CHƯA XỬ LÝ XONG`. Dòng này cho biết Node nguồn, giờ nhận và trạng thái xử lý.
Central sẽ thử lại từ Inbox ở các lượt tra cứu hoặc nhận dữ liệu sau.
Báo cáo được cập nhật đúng một lần dù Node đã nhận ACK và không gửi lại (Issue #6).

### Bước 2 — tại Node đó (bằng chứng nằm ở đây)

```
$ manage.py ops_lookup OP-88E38E08-4907-73CC-856E
== Tác vụ OP-88E38E08-4907-73CC-856E  (operation_id 490773cc-856e-4781-b48c-e715ab20014b) ==
  Ai:      guest 67880a85-4d6b-4b00-8597-a0a286b5d8a1
  Ở đâu:   node 88e38e08-d6f9-45bb-bb70-95754766e216 | POST learn-attempt-submit | phiên bản 0.1.0+demo
  Vì sao:  http_request
  Các bước:
    2026-12-08 11:57:47Z (18:57:47 +07)  learning     result.saved        submit  success  attempt 4ec1da22-a0f7-421a-ba72-282cc291a6d0
    2026-12-08 11:57:47Z (18:57:47 +07)  sync         sync.enqueued       sync    success  attempt 4ec1da22-a0f7-421a-ba72-282cc291a6d0
        sự kiện e0534105-fe21-4282-b287-4b943fe25bd0
    2026-12-08 11:57:47Z (18:57:47 +07)  learning     request.completed   submit  success  attempt 4ec1da22-a0f7-421a-ba72-282cc291a6d0
        54 ms
  Tình trạng kết quả: Node ĐÃ LƯU; ĐANG CHỜ GỬI lên Central
== Bài làm (attempt) 4ec1da22-a0f7-421a-ba72-282cc291a6d0 ==
  Người học (mã giả): 67880a85-4d6b-4b00-8597-a0a286b5d8a1
  Bắt đầu: 2026-12-08 11:57:47Z (18:57:47 +07)
  Máy này ĐÃ LƯU bài nộp lúc 2026-12-08 11:57:47Z (18:57:47 +07) (điểm 1/5).
== Sự kiện đồng bộ e0534105-fe21-4282-b287-4b943fe25bd0 ==
  Hàng gửi (Outbox) tại máy này: trạng thái pending, số lần gửi hỏng 2
    lỗi gần nhất: TRANSIENT_FAILURE
    lần gửi kế tiếp không sớm hơn: 2026-12-08 11:58:00Z (18:58:00 +07)
  Hộp nhận (Inbox) tại máy này: không có.
  Số lần Central được gửi sự kiện này: tra trên Central bằng `manage.py ops_lookup e0534105-fe21-4282-b287-4b943fe25bd0`.
  Kết luận tại máy này: Central CHƯA xác nhận sự kiện.
-- Hàng gửi của máy này theo trạng thái: pending 2
-- Đầu mối tiếp nhận của máy này (Node 88e38e08-d6f9-45bb-bb70-95754766e216): Cô Lan - phòng máy B2 (giả) - 0000 000 001
```

Ai nộp (mã giả), lúc nào (18:57:47), Node đã lưu (điểm 1/5), đã tạo sự kiện,
đã thử gửi 2 lần và hỏng vì không tới được Central. Mất mạng, không mất bài.

### Bước 3 — có mạng lại; tại Central, nhập lại đúng mã đó

Trong lượt chạy này, lần gửi đầu tiên sau khi có mạng tới được Central nhưng
câu trả lời bị rớt trên đường về (mất ACK), nên Node gửi lại.

```
$ manage.py ops_lookup OP-88E38E08-4907-73CC-856E
== Tác vụ OP-88E38E08-4907-73CC-856E tại Node Trường THPT Thử Nghiệm - phòng máy B2 — 88e38e08-d6f9-45bb-bb70-95754766e216  (theo báo cáo của Node) ==
  Node nguồn:        Trường THPT Thử Nghiệm - phòng máy B2 — 88e38e08-d6f9-45bb-bb70-95754766e216
  Phát sinh lúc:     2026-12-08 11:57:47Z (18:57:47 +07)
  Ai:                guest 67880a85-4d6b-4b00-8597-a0a286b5d8a1
  Việc:              submit attempt 4ec1da22-a0f7-421a-ba72-282cc291a6d0 | learning | POST learn-attempt-submit | phiên bản 0.1.0+demo
  Bước cuối đã biết: sync.enqueued — kết quả success
  Tình trạng kết quả: Central ĐÃ XÁC NHẬN
  Node báo cáo lúc:  2026-12-08 11:57:47Z (18:57:47 +07) (bản báo cáo số 1); Central ghi nhận 2026-12-08 11:58:18Z (18:58:18 +07)
  Đầu mối tiếp nhận tại Node: Cô Lan - phòng máy B2 (giả) - 0000 000 001
  Tra chi tiết tại chỗ: trên Node đó chạy `manage.py ops_lookup OP-88E38E08-4907-73CC-856E`.
== Tác vụ OP-C-1BD7-8717-8044  (operation_id 1bd78717-8044-4288-b841-e44ecb4a893b) ==
  Ai:      node 88e38e08-d6f9-45bb-bb70-95754766e216, vai trò node
  Ở đâu:   central | POST sync-events | phiên bản 0.1.0+demo
  Vì sao:  http_request
  Các bước:
    2026-12-08 11:58:17Z (18:58:17 +07)  sync         central.accepted    sync    success  sync_event e0534105-fe21-4282-b287-4b943fe25bd0
        số lượng 1 | sự kiện e0534105-fe21-4282-b287-4b943fe25bd0
== Tác vụ OP-C-EB69-7B45-450A  (operation_id eb697b45-450a-4594-a5d8-495b002f49d2) ==
  …
    2026-12-08 11:58:36Z (18:58:36 +07)  sync         central.duplicate   sync    success  sync_event e0534105-fe21-4282-b287-4b943fe25bd0
        số lượng 1 | sự kiện e0534105-fe21-4282-b287-4b943fe25bd0
== Sự kiện đồng bộ e0534105-fe21-4282-b287-4b943fe25bd0 ==
  Hàng gửi (Outbox) tại máy này: không có.
  Hộp nhận (Inbox) tại máy này: nhận từ Node 88e38e08-d6f9-45bb-bb70-95754766e216 lúc 2026-12-08 11:58:17Z (18:58:17 +07); xảy ra tại Node lúc 2026-12-08 11:57:47Z (18:57:47 +07)
  Số lần máy này (Central) được gửi sự kiện: 2 (nhận mới 1, trùng 1, từ chối 0)
  Kết luận tại máy này: Central ĐÃ xác nhận sự kiện.
-- Đầu mối tiếp nhận của máy này (Central): Trực vận hành Central (giả) - 0000 000 000
```

Cùng một mã, cùng một nơi tra: Node nguồn, lúc phát sinh, bước cuối, kết quả,
đầu mối. Central được gửi kết quả 2 lần (do mất ACK) và giữ một bản. Chạy thêm
một chu kỳ đồng bộ rồi tra lại cho đúng cùng kết quả.

### Biến thể — kết quả đã hết lượt thử (`dead_letter`)

Một bài nộp khác, mất mạng lâu tới mức kết quả hết lượt thử. Khi có mạng lại,
**không ai phải làm gì** để Central biết chuyện đó — báo cáo của Node tự tới:

```
$ manage.py ops_lookup OP-88E38E08-20D2-F31A-F7E6        (tại Central, chưa ai requeue)
== Tác vụ OP-88E38E08-20D2-F31A-F7E6 tại Node Trường THPT Thử Nghiệm - phòng máy B2 — 88e38e08-d6f9-45bb-bb70-95754766e216  (theo báo cáo của Node) ==
  …
  Bước cuối đã biết: sync.enqueued — kết quả success
  Tình trạng kết quả: Node ĐÃ LƯU; ĐÃ HẾT LƯỢT THỬ gửi (dead_letter) — cần requeue tại Node (số lần gửi hỏng theo báo cáo: 2)
  Node báo cáo lúc:  2026-12-08 11:58:47Z (18:58:47 +07) (bản báo cáo số 2); Central ghi nhận 2026-12-08 11:59:10Z (18:59:10 +07)
  Đầu mối tiếp nhận tại Node: Cô Lan - phòng máy B2 (giả) - 0000 000 001
  …
== Sự kiện đồng bộ 9aeeb396-7e3f-4eeb-b07e-d27d42c0fee4 ==
  Hàng gửi (Outbox) tại máy này: không có.
  Hộp nhận (Inbox) tại máy này: không có.
  Số lần máy này (Central) được gửi sự kiện: 0 (nhận mới 0, trùng 0, từ chối 0)
  Kết luận tại máy này: Central CHƯA xác nhận sự kiện.
```

Riêng **kết quả** thì vẫn cần người phụ trách Node gửi lại (theo mã sự kiện
in ở trên). Sau khi làm vậy trong lượt chạy này:

```
$ manage.py sync_events requeue --event-id 9aeeb396-7e3f-4eeb-b07e-d27d42c0fee4        (tại Node)
requeued 9aeeb396-7e3f-4eeb-b07e-d27d42c0fee4
$ manage.py ops_lookup OP-88E38E08-20D2-F31A-F7E6        (tại Central)
  Tình trạng kết quả: Central ĐÃ XÁC NHẬN
```

Suốt lúc mất mạng, hàng gửi của Node không phình ra và không sinh chuỗi sự cố:
cuối lượt chạy Node có đúng 1 sự cố `SYNC_DEAD_LETTER_TRANSIENT` (về kết quả
đó) và 3 báo cáo tác vụ, tất cả đã tới Central.

### Biến thể — mã dạng cũ, và người không đủ quyền

```
$ manage.py ops_lookup OP-1234-ABCD-5678        (tại Central; mã dạng cũ, Central chưa có dữ liệu)
== OP-1234-ABCD-5678: máy này (Central) không giữ bản ghi nào cho mã này ==
  Đây là mã dạng cũ, không chứa Node nguồn, nên không xác định được nơi phát sinh từ mã.
  Cách tìm:
    - hỏi giáo viên trường/phòng máy và giờ xảy ra, rồi tra tại Central bằng
      `manage.py ops_lookup --node <mã Node> --from <giờ> --to <giờ>`;
    - hoặc tra theo bài làm: `manage.py ops_lookup attempt:<mã Attempt trên trang>`;
    - hoặc chạy `manage.py ops_lookup OP-1234-ABCD-5678` ngay trên Node của trường đó.
```

Mã dạng cũ vẫn tra được tại chỗ trên Node, và tại Central một khi Node đã gửi
báo cáo (trong lượt chạy, `OP-4907-73CC-856E` cho ra đúng tác vụ ở bước 3).

Trang “Tra cứu theo mã” trên web, cùng lượt chạy: tài khoản nhân viên **không
có quyền** nhận 403 và lần thử được ghi lại (1 bản ghi bị từ chối); tài khoản
có quyền `ops.view_operationrecord` nhận 200 với tên Node và dòng
`Central ĐÃ XÁC NHẬN`.

## 5. Đầu mối tiếp nhận (`LINUXLAB_INCIDENT_INTAKE`)

Đầu mối tiếp nhận là người hoặc bộ phận mà giáo viên báo khi có lỗi. Đặt
**riêng cho Central và cho từng Node**.

| Việc | Cách làm |
| --- | --- |
| Cấu hình | Thêm dòng `LINUXLAB_INCIDENT_INTAKE=<tên và cách liên hệ>` vào `/etc/linuxlab/node.env` (mỗi Node) và `/etc/linuxlab/central.env` (Central), rồi khởi động lại dịch vụ. Xem [configuration.md](configuration.md). |
| Kiểm tra | `manage.py ops_lookup intake` trên máy đó. Tại Central, lệnh này còn liệt kê đầu mối mà từng Node đã báo. |
| Giáo viên thấy gì | Trang lỗi có dòng “Báo cho: …”. Mỗi sự cố ghi đầu mối tại thời điểm phát sinh. |
| Chưa cấu hình | Trang lỗi, kết quả tra cứu và lệnh kiểm tra đều ghi rõ **“chưa cấu hình đầu mối tiếp nhận (đặt LINUXLAB_INCIDENT_INTAKE)”**. LinuxLab không tự điền một cái tên thay thế. |

Trong lượt chạy thử (giá trị giả):

```
$ manage.py ops_lookup intake        (tại Central)
Máy này: Central
Đầu mối tiếp nhận (LINUXLAB_INCIDENT_INTAKE): Trực vận hành Central (giả) - 0000 000 000
Node Trường THPT Thử Nghiệm - phòng máy B2 (88e38e08-d6f9-45bb-bb70-95754766e216): Cô Lan - phòng máy B2 (giả) - 0000 000 001 — theo báo cáo lúc 2026-12-08 11:59:26Z (18:59:26 +07)
```

Giá trị thật của từng trường do Owner điền khi triển khai.

## 6. Sự cố và sổ bug

### Sự cố — làm được ở mọi máy, kể cả khi GitHub gián đoạn

```
manage.py ops_bug triage INC-… --status investigating --assign <người xử lý> [--intake …] [--cause "…"]
```

| Phân loại | Nghĩa |
| --- | --- |
| `new` | Chưa ai xem |
| `operational` | Sự kiện vận hành bình thường (ví dụ kết quả ngừng tự gửi do mất mạng) |
| `investigating` | Đang xác minh nguyên nhân |
| `bug_confirmed` | Thuộc một bug đã xác nhận |
| `resolved` | Đã xử lý, không phải lỗi phần mềm |

### Bug — chỉ ở Central

Từ lúc một hồ sơ ghi `confirmed` cho tới khi đóng, nó có **đúng một người phụ
trách và đúng một GitHub Issue chính** của repo `truonghoangnhu/linuxlab`.

| Việc | Lệnh |
| --- | --- |
| Ghi nhận nghi vấn lỗi từ một sự cố (bản nháp, có người phụ trách, **không cần GitHub**) | `ops_bug open INC-… --title "…" --owner <người phụ trách>` |
| Lấy nội dung đã khử dữ liệu nhạy cảm để tạo Issue | `ops_bug issue-body BUG-…` |
| **Xác nhận bug** (bản nháp → `confirmed`) | `ops_bug confirm BUG-… --issue <N>` |
| Bản nháp hoá ra không phải lỗi | `ops_bug withdraw BUG-… --reason "…"` |
| Xem; liệt kê | `ops_bug show BUG-…` (hoặc `#<N>`); `ops_bug list` |
| Đổi người phụ trách (lịch sử được giữ) | `ops_bug assign BUG-… --owner <người mới>` |
| Chuyển trạng thái | `ops_bug status BUG-… <trạng thái> [--root-cause …] [--fix …] [--test …] [--deployed …]` |
| Mở lại; gắn thêm sự cố; tách sự cố gom nhầm; gộp hai hồ sơ | `ops_bug reopen`, `link`, `split`, `merge` |
| Đối soát hồ sơ của phiên bản cũ | `ops_bug reconcile` hướng dẫn cách bổ sung từng trường còn thiếu. Dùng `ops_bug assign` nếu thiếu người phụ trách và `ops_bug issue` nếu thiếu Issue. |

`ops_bug confirm` hỏi GitHub (chỉ gửi số Issue) xem `<N>` có phải một Issue
**đang mở** của đúng repo không. Số của pull request, số không tồn tại, Issue
đã đóng, hoặc Issue đã thuộc một bug khác đều bị từ chối. Nếu không hỏi được
GitHub, hồ sơ **giữ nguyên bản nháp** — không ghi nhận gì theo lời khai.

Trong lượt chạy thử, với GitHub thật (chỉ đọc; không tạo Issue nào):

```
$ manage.py ops_bug open INC-C-5D13-0384-54F4 --title "Central từ chối kết quả có điểm lớn hơn điểm tối đa" --owner maintainer-a
== Hồ sơ bug BUG-61DE-32B9: Central từ chối kết quả có điểm lớn hơn điểm tối đa ==
  Đang phụ trách:      maintainer-a
  Trạng thái:          draft — BẢN NHÁP, chưa phải bug đã xác nhận
  GitHub Issue chính:  chưa có
  …
$ manage.py ops_bug confirm BUG-61DE-32B9 --issue 5
CommandError: #5 cannot be the main Issue: #5 is a pull request, not an Issue
$ manage.py ops_bug confirm BUG-61DE-32B9 --issue 99999
CommandError: #99999 cannot be the main Issue: #99999 is not an Issue of truonghoangnhu/linuxlab
$ manage.py ops_bug list
BUG-61DE-32B9  draft              phụ trách maintainer-a     Issue -      1 lần  Central từ chối kết quả có điểm lớn hơn điểm tối đa
```

Vòng đời: `draft → confirmed → in_progress → fixed_in_code → deployed_verified → closed`.

- `fixed_in_code` (đã sửa trong mã) bắt buộc nêu nguyên nhân đã xác minh,
  PR/commit sửa và test chứng minh.
- `deployed_verified` (đã triển khai và xác nhận) bắt buộc nêu phiên bản đã
  triển khai. Hai trạng thái này cố ý tách riêng.
- Cùng lỗi xảy ra lại ở trường khác hay phiên bản khác thì tự gom vào hồ sơ
  cũ, cộng số lần, cập nhật lần gần nhất và danh sách phiên bản.
- Lỗi tái diễn sau `deployed_verified` hoặc `closed` thì **mở lại chính hồ sơ
  đó**, giữ người phụ trách, Issue và lịch sử; lịch sử nhắc mở lại Issue.

**GitHub là công khai.** Chỉ dán lên Issue nội dung do `ops_bug issue-body`
in ra (mã lỗi, thành phần, phiên bản, số lần) và đặt một tiêu đề kỹ thuật
ngắn. Tiêu đề nội bộ và tên chức năng nhập lúc lập hồ sơ chỉ hiện trong sổ
bug. Giữ mã Node, mã tác vụ, mã sự cố, tên trường, tên người và ghi chú
phân loại trong LinuxLab.

## 7. Khi màn hình báo lỗi

Trang lỗi của LinuxLab ghi: việc chưa hoàn tất, **Mã sự cố `INC-…`**, **Mã tác
vụ `OP-…`** và **Báo cho: `<đầu mối tiếp nhận>`**. Giáo viên đọc hoặc chụp lại
và gửi cho đầu mối. Trang nộp quiz hiện mã tác vụ ngay dưới kết quả, kể cả khi
nộp thành công.

Nếu trang ghi “(không ghi được)” thay cho mã sự cố: chính việc ghi sự cố đã
hỏng (thường do cơ sở dữ liệu). Vẫn có mã tác vụ; tìm dòng `TRACE_WRITE_FAILED`
kèm mã đó trong nhật ký dịch vụ (`sudo journalctl -u linuxlab-node -n 200 --no-pager`),
rồi theo [troubleshooting.md](troubleshooting.md).

## 8. Những gì không nằm trong tra cứu này

- `/healthz`, `/readyz`, lệnh `diagnose_deployment` và phép kiểm tra kết nối
  Central (probe) **không ghi gì** vào cơ sở dữ liệu — đó là cam kết của các
  công cụ này và được giữ nguyên. Ai chạy một phép chẩn đoán thủ công, nếu cần
  truy trách nhiệm, được ghi ở công cụ gọi nó (ví dụ ghi vào sự cố bằng
  `ops_bug triage --cause`, hoặc bằng chứng của release gate).
- Thao tác trực tiếp vào cơ sở dữ liệu (`psql`, sao lưu/khôi phục),
  `manage.py shell`, và việc đọc tệp cấu hình, khoá, gói bài học trên đĩa
  không đi qua LinuxLab nên không có bản ghi tác vụ.
- Trang quản trị Wagtail chỉ được ghi ở mức chung (ai, lúc nào, địa chỉ nào,
  kết quả), chưa chi tiết tới từng trang bài học.
- Tác vụ chỉ đọc (xem trang) không được báo lên Central; tra tại Node.

Bảng đầy đủ: [OPS_TRACEABILITY.md](../development/OPS_TRACEABILITY.md), mục 2.

## 9. Quyền xem và thời hạn lưu

- Lệnh `ops_lookup` chạy bằng quyền của người có quyền vào máy chủ.
- Trên web: quyền xem, quyền xuất và quyền phân loại là ba quyền riêng, không
  ai có sẵn; quản trị viên cấp cho từng tài khoản.
- Bản ghi không chứa mật khẩu, khoá, đáp án, bài làm hay nội dung yêu cầu.
- Thời hạn lưu **đề xuất, đang chờ nhà trường đối chiếu và phê duyệt**: 180
  ngày cho lượt đọc thường, 5 năm cho phần còn lại. LinuxLab **không tự xoá**
  theo hai mốc này. Xoá chỉ qua `manage.py ops_retention`, phải nêu ngày mốc
  và lý do; lần xoá ghi lại người thực hiện, lý do và số bản ghi đã xoá. Sự cố
  và hồ sơ bug không bị xoá.
- Sao lưu: nằm trong bản sao lưu cơ sở dữ liệu thông thường
  ([backup-restore.md](backup-restore.md)).
