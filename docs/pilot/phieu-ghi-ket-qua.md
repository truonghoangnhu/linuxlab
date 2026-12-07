# Phiếu ghi kết quả pilot PILOT-LAB

Phiếu có hai phần tách biệt. **Phần A** là số đo trên máy phát triển, đã
điền. **Phần B** là số đo tại phòng máy, giáo viên điền; hiện mọi dòng ở
phần B đều **CHƯA CHẠY**. Không lấy số ở phần A để kết luận cho phần B.

Hướng dẫn thao tác: [README.md](README.md).

---

## Phần A — Chạy thử trên máy phát triển (đã đo, 07/12/2026)

### A.0 Môi trường

| Mục | Giá trị |
| --- | --- |
| Ngày giờ (UTC) | 2026-12-07, 07:36 → 08:17 |
| Mã nguồn | commit `4feb4809cee185cc115e8cef83d4d1d7c59c66ce` (nhánh `feature/phase1-learning-foundation`) |
| Máy | MacBook Pro M4 (Mac16,1), 10 nhân, 24 GB RAM, macOS |
| Phần mềm | Python 3.12.14, PostgreSQL 18.1, Gunicorn 23 (3 worker đồng bộ cho mỗi dịch vụ) |
| Central | `127.0.0.1:8100`, cơ sở dữ liệu `linuxlab_pilot_central` |
| Node | `0.0.0.0:8180`, truy cập qua địa chỉ LAN của máy, cơ sở dữ liệu `linuxlab_pilot_node`, đồng bộ bật |
| Số thiết bị vật lý | **1** (Node, Central và công cụ mô phỏng cùng một máy; lưu lượng không đi qua dây mạng hay Wi-Fi) |
| Thiết bị học sinh thật | **0** |
| Cách tạo tải | `docs/pilot/simulate_learners.py`: mỗi phiên một cookie riêng, đi đủ luồng trang quiz → Start → trang bài làm → Submit; các phiên xuất phát cùng lúc |
| Cách “ngắt Internet” | Dừng tiến trình Central (Node không còn gọi được Central); Node vẫn phục vụ qua địa chỉ LAN |
| Bài học | 1 bài, quiz 5 câu một lựa chọn, tạo bằng `docs/pilot/author_pilot_lesson.py`; gói `learning_path` phiên bản 1, 1.878 byte |

Khác với hướng dẫn cho phòng máy: máy phát triển không có quyền `sudo`, nên
khoá ký và khoá công khai đặt trong thư mục tạm và được trỏ tới bằng công cụ
kiểm thử `scripts/tests/_package_operator_subprocess.py` (cho `build`,
`verify`, `import`). Chạy trực tiếp ba lệnh đó khi chưa có khoá tại
`/etc/linuxlab/keys` cho đúng thông báo lỗi mong đợi.

### A.1 Dựng, ký, nhập, kích hoạt gói

| Phép thử | Kết quả đo |
| --- | --- |
| `author_pilot_lesson.py` trên Central | Tạo 5 câu hỏi, 1 hoạt động, 1 lộ trình/mô-đun/bài học |
| `manage_central_package publish` | `Kind: learning_path`, `Version: 1` |
| `manage_central_package build` khi chưa có khoá | Từ chối: `signing configuration unavailable` |
| `manage_central_package build` có khoá Ed25519 sinh bằng OpenSSL | Tạo gói; `PackageVersion: 1` |
| `manage_central_package publish` trên cấu hình Node | Từ chối: không được phép trên cấu hình này |
| `manage_node_package verify` khi chưa có khoá công khai | Từ chối: `trust anchor unavailable` |
| `manage_node_package verify` | Đạt |
| `verify` với gói bị đổi 1 bit ở giữa tệp | Từ chối: `package verification failed: corrupt archive member` |
| `verify` với gói bị nối thêm 1 byte sau cuối tệp | **Vẫn đạt** — phần nối thêm nằm ngoài cấu trúc gói; ba thành phần được ký không đổi (ghi nhận, xem báo cáo) |
| `manage_node_package import` | `State: staged` |
| Trang bài học trước khi kích hoạt | HTTP 503 |
| `manage_node_package activate` | `State: active`; trang bài học HTTP 200 qua địa chỉ LAN |
| `manage_node_package status` trên cấu hình Central | Từ chối: không được phép trên cấu hình này |

### A.2 Lượt ít phiên: mở bài → ngắt → nộp → nối lại → đối chiếu

| Chỉ số | Kết quả đo |
| --- | --- |
| Số phiên mô phỏng | 2 |
| Phiên mở bài và bắt đầu làm (Central đang chạy) | 2/2 |
| Central dừng lúc (UTC) | 07:39:44 |
| `diagnose_deployment --mode remote` khi Central dừng | `CENTRAL_CONNECTIVITY: FAIL` (`PROBE_UNREACHABLE`) |
| Bài nộp tại Node khi Central dừng | 2/2, tổng điểm 4/10 |
| Một chu kỳ đồng bộ khi Central dừng | `claimed=2 delivered=0 released_transient=2`; Outbox: 2 chờ, mỗi sự kiện 1 lần thử |
| Central sẵn sàng lại lúc (UTC) | 07:40:03 |
| Chu kỳ đồng bộ cần để gửi hết | 1 (`claimed=2 delivered=2`) |
| Thời gian đồng bộ lại (từ lúc chạy lệnh tới khi Outbox hết chờ, gồm cả khởi động lệnh) | 1,0 giây |
| Chu kỳ đồng bộ lặp lại | `claimed=0` |
| Đối chiếu Node ↔ Central | 2 nộp, 2 nhận, 2 khớp; thiếu 0; trùng 0; thừa 0; lệch điểm 0 |

### A.3 Lượt 50 phiên đồng thời (mô phỏng)

| Chỉ số | Kết quả đo |
| --- | --- |
| Số thiết bị vật lý / số phiên mô phỏng | 1 / 50 |
| Mở bài: phiên thành công | 50/50 trong 1,22 giây |
| Mở trang quiz: trung vị / p95 / lớn nhất | 0,29 / 0,49 / 0,50 giây |
| Bấm Start: trung vị / p95 / lớn nhất | 0,59 / 0,70 / 0,70 giây |
| Central dừng lúc (UTC) | 07:44:00 |
| Nộp bài khi Central dừng: phiên thành công | 50/50 trong 1,27 giây, tổng điểm 64/250 |
| Mở trang bài làm: trung vị / p95 / lớn nhất | 0,29 / 0,51 / 0,53 giây |
| Nộp bài: trung vị / p95 / lớn nhất | 0,67 / 0,72 / 0,72 giây |
| Một chu kỳ đồng bộ khi Central dừng | `claimed=50 delivered=0 released_transient=50` |
| Central sẵn sàng lại lúc (UTC) | 07:44:21 |
| Chu kỳ đồng bộ cần để gửi hết | 1 (`claimed=50 delivered=50`) |
| Thời gian đồng bộ lại | 0,87 giây cho chu kỳ gửi; 1,33 giây tới khi xác nhận Outbox hết chờ |
| Lỗi 5xx trong nhật ký truy cập của Node | 1, là mã 503 mong đợi của trang bài học trước khi kích hoạt gói |
| Đối chiếu Node ↔ Central (cộng dồn tới thời điểm đó) | 56 nộp, 56 nhận, 56 khớp; thiếu 0; trùng 0; thừa 0; lệch điểm 0 |

Các số thời gian ở A.3 đo khi công cụ tải, Node và PostgreSQL dùng chung một
máy; chúng không dự báo được thời gian đáp ứng trên Ubuntu VM hay qua mạng
phòng máy.

### A.4 Định danh Node và hạn mức gửi lại

| Phép thử | Kết quả đo |
| --- | --- |
| Hạn mức gửi lại đặt 3 lần, Central không gọi được, 3 sự kiện | Chu kỳ 1–2: `released_transient=3`; chu kỳ 3: `dead_lettered=3` |
| Chu kỳ đồng bộ thường sau khi Central gọi được lại | `claimed=0` — sự kiện `dead_letter` không tự gửi lại |
| `sync_events requeue --event-id …` cho 3 sự kiện, rồi một chu kỳ | `delivered=3`; đối chiếu khớp, không trùng |
| `manage_sync_node revoke`, rồi một chu kỳ đồng bộ với 1 sự kiện | `dead_lettered=1 auth_fault=True`; `CENTRAL_AUTH_ACCEPTANCE: FAIL` |
| `manage_sync_node rotate` với Node đã bị thu hồi | Từ chối |
| `manage_sync_node issue --node-id <cũ>`, `requeue`, một chu kỳ | `CENTRAL_AUTH_ACCEPTANCE: PASS`; `delivered=1` |
| `manage_sync_node rotate`: bí mật cũ / bí mật mới gọi `/api/v1/sync/probe/` | 401 ngay sau khi xoay / 200 |
| 2 bài nộp qua một tiến trình Node chạy với `LINUXLAB_SYNC_ENABLED=false` (và `DJANGO_DEBUG=false`) | Nộp được, có điểm; **không** sinh sự kiện đồng bộ nào — đúng thiết kế, không bù lại được |
| Tiến trình đồng bộ liên tục, hạn mức mặc định (10 lần, lùi 5 giây → 3600 giây), Central không gọi được | 4 sự kiện; mỗi sự kiện chuyển sang `dead_letter` ở lần thử thứ 10, sau 16,5 / 23,0 / 27,7 / 28,7 phút tính từ lần gửi hỏng đầu tiên (tiến trình chạy 07:44:46 → 08:13:47 UTC). Sau đó `requeue` 4 sự kiện và một chu kỳ: `delivered=4` |

### A.5 Tổng kết phần A

| Chỉ số (cộng dồn mọi lượt ở phần A) | Giá trị |
| --- | --- |
| Số thiết bị vật lý / thiết bị học sinh thật | 1 / 0 |
| Số phiên mô phỏng đã mở bài | 62 (2 + 50 + 10 phiên của các phép thử ở A.4) |
| Số bài nộp tại Node | 62 |
| Số bài nộp trong lúc Central không gọi được | 2 + 50 + 3 + 3 = 58 |
| Số sự kiện đồng bộ Node sinh ra | 60 |
| Số kết quả Central nhận | 60, khớp điểm 60 |
| Trùng / thừa / lệch điểm trên Central | 0 / 0 / 0 |
| Thiếu trên Central | 2 — đúng 2 bài nộp qua tiến trình Node tắt đồng bộ (A.4); không phải mất dữ liệu khi truyền |
| Sự kiện phải gửi lại thủ công (`requeue`) | 8 (3 do hạn mức đặt 3 lần, 1 do thu hồi định danh, 4 do hạn mức mặc định) |
| Kết luận của `compare_results.py` lần cuối | `DIFFERENCES FOUND` vì 2 bài thiếu nêu trên; ở các lượt A.2 và A.3 là `MATCH` |

Phần A cho thấy luồng dựng gói → học → mất kết nối Central → nộp tại Node →
đồng bộ lại → đối chiếu chạy đúng trên máy phát triển. Phần A **không** cho
biết gì về Ubuntu VM, mạng LAN của phòng máy, iMac 2015 hay Surface Laptop 3.

---

## Phần B — Tại phòng máy PILOT-LAB (giáo viên điền) — CHƯA CHẠY

### B.0 Môi trường

| Mục | Giá trị |
| --- | --- |
| Ngày, giờ bắt đầu – kết thúc | |
| Người thực hiện | |
| Mã nguồn (kết quả `git rev-parse HEAD` trên VM) | |
| Ubuntu VM: phiên bản Ubuntu, số nhân, RAM cấp cho VM | |
| Chế độ mạng của VM (phải là Bridged) và `<IP_NODE>` | |
| PostgreSQL (`psql --version`) | |
| Bộ định tuyến/switch; mạng dây hay Wi-Fi | |
| Máy học sinh 1 (iMac 2015): hệ điều hành, trình duyệt, dây/Wi-Fi | |
| Máy học sinh 2 (Surface Laptop 3): hệ điều hành, trình duyệt, dây/Wi-Fi | |

### B.1 Dựng hệ thống

| Bước (mục trong README) | Đạt / Không đạt / CHƯA CHẠY | Ghi chú, thông báo lỗi nếu có |
| --- | --- | --- |
| 2 — cài gói, tạo cơ sở dữ liệu, `migrate` hai cấu hình | CHƯA CHẠY | |
| 2 — sinh cặp khoá tại `/etc/linuxlab/keys` | CHƯA CHẠY | |
| 3 — Central `readyz` = ok | CHƯA CHẠY | |
| 3 — cấp định danh Node, điền `node.env` | CHƯA CHẠY | |
| 3 — Node `readyz` = ok qua `<IP_NODE>`; `diagnose_deployment --mode remote` | CHƯA CHẠY | |
| 4 — tạo bài, `publish`, `build` | CHƯA CHẠY | |
| 5 — `verify`, `import`, `activate` | CHƯA CHẠY | |

### B.2 Truy cập LAN từ máy học sinh (trước khi bắt đầu)

| Máy | `http://<IP_NODE>:8080/readyz` hiện `{"status": "ok"}`? | Trang quiz mở được? | Giờ kiểm tra |
| --- | --- | --- | --- |
| iMac 2015 | CHƯA CHẠY | CHƯA CHẠY | |
| Surface Laptop 3 | CHƯA CHẠY | CHƯA CHẠY | |

### B.3 Lượt ít máy (README mục 7)

| Mã giả | Máy | 8 ký tự đầu của `Attempt` | Điểm hiện trên máy | Có trên Central sau đồng bộ? |
| --- | --- | --- | --- | --- |
| HS01 | iMac 2015 | | | |
| HS02 | Surface Laptop 3 | | | |

| Chỉ số | Giá trị đo |
| --- | --- |
| Số thiết bị vật lý của học sinh / số phiên | CHƯA CHẠY |
| T2 — chu kỳ đồng bộ trước giờ học | CHƯA CHẠY |
| T4 — giờ ngắt Internet (rút WAN + dừng Central) | CHƯA CHẠY |
| T4 — máy học sinh có còn vào được trang Internet không; `readyz` của Node | CHƯA CHẠY |
| T5 — số bài nộp được khi đang ngắt | CHƯA CHẠY |
| T6 — dòng kết quả `sync_events --once` khi đang ngắt (nếu chạy) | CHƯA CHẠY |
| T7 — giờ Central sẵn sàng lại | CHƯA CHẠY |
| T8 — số chu kỳ và giờ in `claimed=0` | CHƯA CHẠY |
| Thời gian đồng bộ lại (T8 − T7) | CHƯA CHẠY |
| T9 — số bài nộp ở Node / số sự kiện ở Central / khớp | CHƯA CHẠY |
| T9 — thiếu / trùng / thừa / lệch điểm | CHƯA CHẠY |
| Kết luận của `compare_results.py` | CHƯA CHẠY |

### B.4 Lượt 50 phiên (README mục 8)

| Chỉ số | Giá trị đo |
| --- | --- |
| Số thiết bị vật lý của học sinh tham gia cùng lúc | CHƯA CHẠY |
| Số phiên mô phỏng; chạy từ máy nào; nối dây hay Wi-Fi | CHƯA CHẠY |
| Mở bài: số phiên thành công; trung vị / p95 / lớn nhất của “landing” và “start” | CHƯA CHẠY |
| Nộp bài khi đang ngắt: số phiên thành công; trung vị / p95 / lớn nhất của “submit” | CHƯA CHẠY |
| Số chu kỳ đồng bộ và thời gian đồng bộ lại sau khi nối | CHƯA CHẠY |
| Đối chiếu: nộp / nhận / khớp / thiếu / trùng | CHƯA CHẠY |
| Tải CPU và RAM của VM trong lúc nộp (`top`, ghi giá trị cao nhất) | CHƯA CHẠY |
| Cảm nhận trên 2 máy thật trong lúc 48 phiên mô phỏng chạy (chậm, lỗi, bình thường) | CHƯA CHẠY |

### B.5 Sự cố và nhận xét

| Giờ | Việc xảy ra | Cách xử lý | Kết quả |
| --- | --- | --- | --- |
| | | | |

### B.6 Kết luận tại trường

Chỉ đánh dấu khi B.2, B.3 đã có số đo:

- [ ] Hai máy học sinh truy cập được Node qua LAN.
- [ ] Học sinh nộp được bài khi Internet bị ngắt.
- [ ] Sau khi nối lại, kết quả ở Central khớp Node, không thiếu, không trùng.
- [ ] (Nếu chạy B.4) 50 phiên hoàn thành, đối chiếu khớp.

Người ghi: ………………………  Ngày: ………………………
