# Phase 2 — Exam: yêu cầu, tiêu chí nghiệm thu và backlog

**Trạng thái:** bản đề xuất để Owner xem xét (07/12/2026). Tài liệu dừng ở
đặc tả, tiêu chí nghiệm thu và backlog. Không có mã Phase 2 nào được viết.
Roadmap hiện hành (`docs/roadmap/ROADMAP.md`) giữ nguyên, kể cả Phase 1.5.

**Căn cứ kiến trúc:** `docs/architecture/LinuxLab-Architecture-Spec-v1.md`
mục 11.3, 13, 14, 19, 20, 21.4; ADR-013; ADR-008; ADR-010; ADR-012.

## 1. Nguồn văn bản và mức ràng buộc

### 1.1 Văn bản đã đọc

Công văn số **8709/BGDĐT-QLCL ngày 03/12/2026** của Bộ Giáo dục và Đào tạo,
“V/v hướng dẫn tổ chức kiểm tra, đánh giá định kỳ trên máy tính đối với học
sinh trung học cơ sở và trung học phổ thông”, gửi các sở GDĐT, do Thứ trưởng
Thường trực Phạm Ngọc Thưởng ký. Đã đọc đủ 9 trang:

| Phần | Trang | Nội dung |
| --- | --- | --- |
| Thân công văn, điểm 1–5 | 1–2 | Nguyên tắc; lựa chọn mô hình; chuẩn bị; thời hạn lưu trữ; báo cáo trước 30/4/2027 |
| Phụ lục I — Hướng dẫn chung, điểm 1–6 | 3 | Tính chất của các phụ lục; không phát sinh nghĩa vụ mua sắm; xử lý sự cố bất khả kháng |
| Phụ lục II — Một số mô hình kết nối | 4 | Ba phương án: tập trung, bán phân tán, phân tán |
| Phụ lục III — Cấu hình trang thiết bị CNTT | 5 | Máy học sinh, máy chủ, mạng |
| Phụ lục IV — Yêu cầu đối với phần mềm, mục 1–6 | 6–8 | Yêu cầu chung; ngân hàng câu hỏi và đề; tổ chức kiểm tra; chấm bài; phân tích dữ liệu; lưu trữ dữ liệu |
| Mẫu báo cáo (đề cương) | 9 | Trang này cũng được đánh số “Phụ lục IV” trong bản đã đọc |

**Giới hạn của nguồn — cần đối chiếu:**

- Bản đã đọc là bản quét có chữ ký và dấu, do báo Sài Gòn Giải Phóng đăng
  kèm bài viết ngày 03/12/2026 (tệp `8709-1825.pdf`); báo Giáo dục Việt Nam
  đăng một tệp cùng kích thước. Liên kết toàn văn trên
  xaydungchinhsach.chinhphu.vn trả lỗi 404 khi truy cập ngày 07/12/2026.
  Chưa lấy được bản từ cổng của Bộ GDĐT. Trước khi dùng tài liệu này làm căn
  cứ chính thức, **đối chiếu từng trích dẫn với bản Bộ gửi sở**.
- Chưa đọc: Thông tư 22/2021/TT-BGDĐT và Thông tư 89/2026/TT-BGDĐT ngày
  16/10/2026 (văn bản quy định việc đánh giá; công văn chỉ hướng dẫn tổ
  chức trên máy); pháp luật về giao dịch điện tử; quy định về bảo vệ dữ liệu
  cá nhân; quy định về thời hạn lưu trữ hồ sơ ngành giáo dục; Công văn
  519/BKHCN-CĐSQG ngày 28/01/2026 (được dẫn ở chú thích Phụ lục III). Mọi
  dòng trong bảng mục 3 dựa vào các văn bản này đều ghi **[CẦN ĐỐI CHIẾU]**.

### 1.2 Phân loại mức ràng buộc dùng trong tài liệu này

| Nhãn | Nghĩa | Căn cứ để gán nhãn |
| --- | --- | --- |
| **NT** — nguyên tắc/nghĩa vụ | Công văn nêu là việc phải bảo đảm hoặc phải làm | Thân công văn điểm 1, 3, 4, 5; Phụ lục I điểm 6 (“phải báo cáo ngay”) |
| **YC** — yêu cầu đối với phần mềm | Dòng trong Phụ lục IV viết ở dạng “có…”, “bảo đảm…”, “phải…” | Phụ lục I điểm 1 gọi đây là “các yêu cầu cơ bản đối với hệ thống phần mềm”; Phụ lục I điểm 4 viết “các đơn vị tham khảo yêu cầu đối với phần mềm tại Phụ lục IV” |
| **KK** — khuyến khích | Dòng bắt đầu bằng “Khuyến khích” | Phụ lục IV mục 1, 3a, 3b, 5; chú thích 2 Phụ lục III |
| **TK** — cấu hình/mô hình tham khảo | “có thể tham khảo”, “tham khảo cấu hình” | Thân công văn điểm 2; Phụ lục I điểm 3; Phụ lục II; Phụ lục III |

Lưu ý khi đọc nhãn **YC**: công văn không quy định một quy trình chứng nhận
phần mềm, và Phụ lục I điểm 4 dùng chữ “tham khảo”. Tài liệu này vẫn lấy
toàn bộ các dòng **YC** làm mục tiêu nghiệm thu của LinuxLab, vì sở GDĐT và
nhà trường sẽ dùng chính Phụ lục IV để đánh giá phần mềm.

Phụ lục I điểm 2: các yêu cầu kỹ thuật “không làm phát sinh nghĩa vụ bắt
buộc … trong việc mua sắm, thuê, thay thế hoặc nâng cấp máy tính, thiết bị
đầu cuối đang sử dụng”. Phụ lục I điểm 5: sở/cơ sở giáo dục “chủ động xây
dựng quy trình vận hành” theo phần mềm đã chọn — tức quy trình coi kiểm tra
là việc của nhà trường; phần mềm phải cung cấp chức năng để quy trình đó
chạy được.

### 1.3 LinuxLab ứng với mô hình nào (Phụ lục II — TK)

- **Phương án 2 — bán phân tán** (“Trung tâm kết nối đến máy chủ tại từng
  trường”): đúng với kiến trúc Central–Node. Node là “máy chủ trường”.
- **Phương án 3 — phân tán** (“Mỗi trường vận hành độc lập”): một Node chạy
  độc lập, nhập gói qua tệp, đồng bộ kết quả sau hoặc không đồng bộ.
- **Phương án 1 — tập trung** (trung tâm nối thẳng tới từng máy thí sinh):
  không phải mục tiêu; trái với bất biến “Node tiếp tục hoạt động khi mất
  Internet”.

## 2. Quiz học tập (Phase 1) khác bài kiểm tra định kỳ (Phase 2) ở đâu

| Khía cạnh | Quiz học tập — Phase 1, đã có | Kiểm tra định kỳ — Phase 2, cần phát triển |
| --- | --- | --- |
| Mục đích | Luyện tập, tự học; làm lại tuỳ ý | Lấy điểm đánh giá định kỳ; một bài, một lần |
| Danh tính | Ẩn danh theo trình duyệt; không lưu tên | Thí sinh có danh tính, thuộc một ca kiểm tra cụ thể |
| Đề | Mọi người cùng một Activity, cùng thứ tự | Mỗi thí sinh một mã đề riêng, tái lập được |
| Thời gian | Không giới hạn, không đồng hồ | Giờ mở đề, thời lượng, bù giờ, tự thu bài |
| Bài làm | Gửi một lần khi bấm Submit; không tự lưu | Tự lưu liên tục; khôi phục; đổi máy |
| Kết thúc | Kết quả tính ngay, hiện điểm | Bài nộp được niêm phong; công bố điểm theo quyết định của trường |
| Giám sát | Không có | Giám thị, nhật ký, xử lý bất thường |
| Hồ sơ | Sự kiện `activity.completed` (điểm) đồng bộ lên Central | Hồ sơ ca kiểm tra xuất được để lưu trữ và hậu kiểm |

Phase 2 **dùng lại** ngân hàng câu hỏi, cơ chế chấm phía máy chủ, gói ký số
và đồng bộ của Phase 1 (ADR-013: Exam điều phối, không viết lại cơ chế
chấm). Phase 2 **không** biến quiz học tập thành bài kiểm tra bằng cách
thêm cờ; Exam là một mô-đun riêng sở hữu dữ liệu riêng (đặc tả mục 14).

## 3. Bảng yêu cầu

Cột “Bằng chứng” ghi đường dẫn trong repo tại commit `4feb480`. “Không có”
nghĩa là đã tìm trong mã và không thấy chức năng tương ứng. Mức ưu tiên:
**P0** = bắt buộc cho ca thi thử đầu tiên tại một trường (mục 6);
**P1** = cần trước khi dùng cho kiểm tra định kỳ chính thức;
**P2** = sau đó.

### 3.1 Ngân hàng câu hỏi và ma trận đề

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R01 | Quản lý câu hỏi theo lớp, môn, chủ đề, yêu cầu cần đạt, mức độ | PL IV mục 2 gạch 1 — YC | `Question` có tên; `QuestionVersion` bất biến sau khi phát hành, có nội dung, đáp án, cách tính điểm. Không có thuộc tính phân loại. | `linuxlab/assessment/models.py`; `linuxlab/assessment/tests/test_models.py`, `test_services.py` | Thuộc tính phân loại (lớp, môn, chủ đề, yêu cầu cần đạt, mức độ) gắn với phiên bản câu hỏi; tìm và lọc theo thuộc tính | Tạo 40 câu thuộc 2 chủ đề × 4 mức độ; lọc theo từng tổ hợp trả đúng tập câu; sửa phân loại tạo phiên bản mới, phiên bản cũ không đổi | P0 (bản tối thiểu: chủ đề + mức độ) |
| R02 | Thêm loại câu hỏi ngoài một lựa chọn | Đặc tả mục 13 (nhiều lựa chọn, đúng/sai, đúng/sai 4 ý, trả lời ngắn, số); PL IV mục 4 nhắc cả tự luận | Chỉ có `single_choice` | `linuxlab/assessment/providers.py`; `linuxlab/assessment/tests/test_single_choice_provider.py` | Các provider còn lại; tự luận cần chấm tay (R19) | Mỗi loại: kiểm tra hợp lệ nội dung, chấm đúng/sai, không lộ đáp án ra trình duyệt | P1 (ca thi thử chỉ dùng một lựa chọn) |
| R03 | Xây dựng đề theo ma trận | PL IV mục 2 gạch 2 — YC | Không có. Activity quiz liệt kê cố định các phiên bản câu hỏi. | `linuxlab/activities/models.py` (`ActivityVersion.config`) | `Blueprint`/ma trận: số câu theo chủ đề × mức độ, điểm từng nhóm; kiểm tra ma trận khả thi với ngân hàng | Ma trận “2 chủ đề × 4 mức, tổng 20 câu” được chấp nhận khi ngân hàng đủ câu và bị từ chối kèm lý do khi thiếu | P0 |
| R04 | Rút đề tự động theo ma trận từ ngân hàng | PL IV mục 2 gạch 3 — YC | Không có | — | Thuật toán rút có hạt giống ghi lại; kết quả là một đề gốc bất biến (`ExamVersion`) | Cùng hạt giống cho cùng đề; mọi đề rút ra thoả ma trận; đề gốc không sửa được sau khi chốt | P0 |
| R05 | Phân quyền biên soạn, duyệt câu hỏi/đề | PL IV mục 2 gạch 4 — YC | Có khung vai trò theo ngữ cảnh; chỉ một hành động được nối (`learning.review`). Wagtail có quy trình biên tập cho trang bài học, không áp dụng cho câu hỏi. | `linuxlab/identity/models.py` (`RoleAssignment.Role`), `linuxlab/identity/policies.py` | Hành động `assessment.author`, `assessment.approve`, `exam.approve`; trạng thái nháp → chờ duyệt → đã duyệt cho câu hỏi và đề; người soạn không tự duyệt | Người có vai trò soạn không phát hành được câu hỏi; người duyệt phát hành được; mỗi lần duyệt có bản ghi nhật ký | P1 |
| R06 | Nhập, xuất câu hỏi/đề theo định dạng chuẩn | PL IV mục 2 gạch 4 — YC. Công văn không nêu tên định dạng — **[CẦN ĐỐI CHIẾU]** với hướng dẫn của sở | Không có nhập/xuất câu hỏi. Chỉ có gói `.llpkg` cho Node. | `linuxlab/publication/package.py` | Chọn định dạng (đề xuất: QTI hoặc bảng tính theo mẫu của sở) sau khi có hướng dẫn | Xuất rồi nhập lại 40 câu cho kết quả giống hệt (nội dung, đáp án, phân loại) | P2 |
| R07 | Bảo mật ngân hàng câu hỏi/đề | PL IV mục 2 gạch 4; mục 1 gạch 4 (mã hoá) — YC | Đáp án không bao giờ gửi ra trình duyệt. Gói `.llpkg` được ký nhưng **không mã hoá**: đáp án nằm ở dạng đọc được trong `payload.json`. | `linuxlab/quiz/tests/test_installed_assessment.py::test_serialize_installed_assessment_for_learner_has_no_answer_key_material`; `linuxlab/learning/tests/test_installed_attempt_service.py::test_submit_installed_attempt_does_not_expose_answer_key_in_result`; kiểm tra gói pilot 07/12/2026: khoá `server/questions[]/answer_key` | Gói đề thi mã hoá (R17); quyền đọc ngân hàng theo vai trò; nhật ký mỗi lần xem/xuất đề | Người không có quyền không đọc được đề trước giờ mở, kể cả khi có tệp gói; mọi lần truy cập đề có bản ghi | P0 (mã hoá gói), P1 (phần còn lại) |

### 3.2 Phân quyền giáo viên, giám thị, lãnh đạo

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R08 | Phân quyền theo chức năng, nhiệm vụ; tối thiểu các vai trò học sinh, giáo viên, lãnh đạo cơ sở giáo dục **theo từng bài kiểm tra riêng biệt** | PL IV mục 1 gạch 2 — YC | Mô hình vai trò gắn với ngữ cảnh (`RoleAssignment` + `LearningContext`), có sẵn các vai trò Learner, Instructor, ExamInvigilator, NodeAdministrator…; hàm `can(actor, action, resource, context)` | `linuxlab/identity/models.py`, `linuxlab/identity/policies.py`, `linuxlab/identity/tests/` | Ngữ cảnh “ca kiểm tra”; bảng hành động cho từng vai trò; vai trò lãnh đạo (xem báo cáo, phê duyệt, không sửa bài); tài khoản dùng được trên Node mà không chép mật khẩu Central | Ma trận quyền (vai trò × hành động × ca) được kiểm thử đủ ô: mỗi ô cho phép/từ chối đúng; quyền ở ca A không có hiệu lực ở ca B | P0 |
| R09 | Tạo đợt kiểm tra cho toàn trường hoặc từng lớp/nhóm | PL IV mục 3a gạch 1 — YC | Không có | — | `Exam`, `ExamSession` (đợt/ca), danh sách thí sinh theo ca (`ExamCandidate`); nhập danh sách từ tệp | Tạo một ca cho 1 nhóm 45 thí sinh từ tệp danh sách; thí sinh ngoài danh sách không vào được | P0 |
| R10 | Phân công người giám sát | PL IV mục 3a gạch 2 — YC | Có tên vai trò `EXAM_INVIGILATOR`, chưa có hành động nào | `linuxlab/identity/models.py` | Gán giám thị cho ca/phòng; màn hình giám thị (R13) | Chỉ giám thị được gán mới thao tác được trên ca đó; mọi thao tác ghi kèm danh tính giám thị | P0 |
| R11 | Danh tính thí sinh trên Node | Đặc tả mục 11.4, 20; bất biến “không chép mật khẩu Central sang Node” | Người học ẩn danh theo cookie; `Account` chỉ ở dạng tài khoản Django chung | `linuxlab/sync/views.py` (`_resolve_node_learner`), `linuxlab/identity/services.py` | Thông tin đăng nhập ca thi có phạm vi và thời hạn (mã dự thi + mã ca, hoặc phiếu do giám thị cấp); chỉ trường dữ liệu tối thiểu được đưa xuống Node | Thí sinh đăng nhập bằng thông tin của ca; thông tin đó vô hiệu ở ca khác và sau khi ca đóng; gói xuống Node không chứa mật khẩu Central | P0 |

### 3.3 Tạo và phát mã đề

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R12 | Trộn câu hỏi và phương án để mỗi học sinh trong phòng có một mã đề riêng, từ một hoặc nhiều đề gốc | PL IV mục 1 gạch 7 — YC | Không có trộn. Bài làm ghim đúng phiên bản Activity đã cài. | `linuxlab/runtime/tests/test_pinning.py`; `linuxlab/learning/tests/test_installed_attempt_service.py::test_start_installed_attempt_pins_the_installed_activity_version` | Sinh biến thể theo hạt giống cho từng `ExamAttempt`: lưu hạt giống, danh sách phiên bản câu hỏi, thứ tự câu, thứ tự phương án, phiên bản cách tính điểm (đặc tả mục 14.1) | Trong một phòng 45 thí sinh không có hai mã đề trùng thứ tự; từ dữ liệu đã lưu dựng lại đúng đề của bất kỳ thí sinh nào; mở lại hay đổi máy không sinh mã đề mới | P0 |
| R13 | Tự động phát đề khi đến giờ, hoặc phát theo lệnh của giáo viên | PL IV mục 3a gạch 2 và mục 3b gạch 5 — YC | Không có. Người học tự bấm Start. | `linuxlab/sync/views.py` (`ActivityStartView`) | Trạng thái ca: chưa mở → đã mở → đã đóng; phát theo giờ đặt hoặc theo lệnh giám thị; trước giờ mở, máy thí sinh không nhận nội dung đề | Trước giờ mở không có yêu cầu nào trả nội dung câu hỏi; sau lệnh phát, mọi thí sinh đã đăng nhập thấy đề | P0 |
| R14 | Độ trễ giữa các thí sinh khi phát theo lệnh ≤ 5 giây | PL IV mục 3b gạch 5 — KK | — | — | Đo và báo cáo độ trễ phát đề | Với 50 phiên, chênh lệch thời điểm nhận đề giữa phiên đầu và phiên cuối ≤ 5 giây, đo tại Node | P1 |
| R15 | Kiểm tra cấu hình máy học sinh trước khi vào làm bài; máy không đạt không tham dự được | PL IV mục 1 gạch 8 — YC | Không có | — | Trang kiểm tra trước giờ thi: trình duyệt, độ phân giải, kết nối tới Node, đồng hồ | Máy không đạt một điều kiện bị chặn ở bước kiểm tra với lý do rõ ràng; kết quả kiểm tra được ghi nhật ký | P1 |
| R16 | Học sinh tự kiểm tra thiết bị (chuột, bàn phím, các phím cần dùng) trước khi làm bài | PL IV mục 3b gạch 1 — YC | Không có | — | Bài thử thiết bị không tính điểm, chạy trước giờ mở đề | Thí sinh hoàn thành bài thử; kết quả hiện ở màn hình giám thị | P1 |
| R17 | Dữ liệu đề và bài làm khi truyền trên LAN/Internet được mã hoá theo từng máy tính | PL IV mục 1 gạch 4 — YC. “Mã hoá theo quy định” — **[CẦN ĐỐI CHIẾU]** quy định nào | Gói được ký Ed25519, không mã hoá. Node phục vụ lớp học qua HTTP trong LAN theo mẫu triển khai. Central dùng HTTPS. | `linuxlab/publication/package.py`; `deploy/caddy/Caddyfile.node.example`; `scripts/tests/test_package_operator_e2e.py` | (a) Gói đề thi mã hoá, khoá giải chỉ được cấp cho đúng Node và chỉ dùng được từ giờ mở; (b) HTTPS giữa máy thí sinh và Node; (c) làm rõ “theo từng máy tính”: đề xuất khoá phiên riêng cho từng máy thí sinh sau khi đăng nhập | Bắt gói tin trên LAN trong ca thi không đọc được đề hay bài làm; tệp gói đề không mở được nếu thiếu khoá của Node; mở trước giờ bị từ chối | P0 |

### 3.4 Tự lưu và khôi phục bài

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R18 | Không mất dữ liệu; khôi phục nguyên trạng bài làm và thông tin quá trình làm bài, kể cả khi mất kết nối mạng, mất điện | PL IV mục 1 gạch 5 — YC; thân công văn điểm 1(iii) — NT | Bài làm chỉ gửi một lần khi bấm Submit; trước đó câu trả lời chỉ nằm trong trang trình duyệt. Dữ liệu đã nộp bền vững ở Node và không sửa được. | `linuxlab/sync/templates/sync/learn_attempt.html`; `linuxlab/learning/tests/test_attempt_immutability.py`; kịch bản `n5_node_restart` của release gate | `ExamResponse` lưu từng câu ngay khi thí sinh trả lời (và định kỳ), có số thứ tự tăng dần; ghi bền vững ở Node trước khi báo “đã lưu”; hiển thị trạng thái lưu cho thí sinh | Tắt nguồn máy thí sinh bất kỳ lúc nào: mọi câu đã hiện “đã lưu” đều còn nguyên khi mở lại; khởi động lại Node giữa ca: không mất câu nào đã lưu | P0 |
| R19 | Trải nghiệm thông suốt khi kết nối mạng chập chờn | PL IV mục 1 gạch 6 — YC | Trang quiz không có hàng đợi phía trình duyệt | `linuxlab/sync/templates/sync/learn_attempt.html` | Hàng đợi gửi lại phía trình duyệt khi mất kết nối tới Node; thí sinh tiếp tục chọn đáp án; đồng bộ lại theo số thứ tự, không ghi đè câu mới bằng câu cũ | Ngắt LAN của một máy 60 giây giữa bài: thí sinh vẫn thao tác; khi nối lại, Node có đủ và đúng thứ tự mọi câu trả lời | P0 |
| R20 | Ghi nhận thời gian làm bài theo từng câu | PL IV mục 1 gạch 7 — YC | Không có | — | Sự kiện vào câu/rời câu có dấu thời gian phía Node | Tổng thời gian theo câu của một thí sinh lệch không quá vài giây so với thời gian làm bài; xuất được theo câu hỏi | P1 |
| R21 | Ghi chú, đánh dấu câu hỏi; đồng hồ đếm ngược; phóng to/thu nhỏ | PL IV mục 3b gạch 3, 4 — YC | Không có | — | Các chức năng giao diện tương ứng; trạng thái đánh dấu được tự lưu như câu trả lời | Đánh dấu và ghi chú còn nguyên sau khi đổi máy; đồng hồ khớp thời gian còn lại do Node tính | P0 (đồng hồ), P1 (phần còn lại) |
| R22 | Phản hồi của hệ thống với thao tác của học sinh ≤ 1 giây | PL IV mục 3b gạch 3 — KK | Đo trên máy phát triển, 50 phiên mô phỏng đồng thời: trang bài làm p95 0,51 giây, nộp bài p95 0,72 giây | `docs/pilot/phieu-ghi-ket-qua.md` phần A | Đo lại trên phần cứng Node của trường với tải của một ca thật | p95 thời gian lưu một câu ≤ 1 giây với số phiên bằng sĩ số ca, đo tại phòng máy | P1 |

### 3.5 Bù giờ và đổi máy

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R23 | Máy học sinh có sự cố thì chuyển sang máy khác, giữ nguyên nội dung bài làm và thời gian làm bài còn lại | PL IV mục 1 gạch 5 — YC; đặc tả mục 14.1, 21.4 | Không làm được: bài làm gắn với cookie của trình duyệt, máy khác bị từ chối | `linuxlab/sync/views.py` (`AttemptView` trả 403 “does not belong to the current session”); `linuxlab/sync/tests/test_activity_views.py` | Bài làm gắn với thí sinh của ca, không gắn với trình duyệt; thời gian còn lại do Node tính; chỉ một phiên làm bài hoạt động tại một thời điểm; giám thị cho phép đổi máy | Ca nghiệm thu mục 4 | P0 |
| R24 | Bù giờ cho học sinh gặp sự cố kỹ thuật | PL IV mục 3a gạch 2 — YC | Không có đồng hồ | — | Lệnh bù giờ của giám thị cho một thí sinh: số phút, lý do; hạn nộp của thí sinh đó thay đổi; ghi nhật ký | Bù 5 phút cho thí sinh A: hạn nộp của A dời đúng 5 phút, thí sinh khác không đổi; có bản ghi người bù, lúc bù, lý do | P0 |
| R25 | Tạm dừng/đình chỉ việc làm bài của học sinh | PL IV mục 3a gạch 2 — YC | Không có | — | Lệnh tạm dừng (đồng hồ dừng, không nhận câu trả lời), tiếp tục, đình chỉ (thu bài ngay, đánh dấu) | Trong lúc tạm dừng Node từ chối câu trả lời của thí sinh đó và thời gian còn lại không giảm; đình chỉ tạo bài nộp niêm phong có ghi lý do | P0 (tạm dừng), P1 (đình chỉ) |
| R26 | Học sinh báo cần trợ giúp kỹ thuật | PL IV mục 3b gạch 6 — YC | Không có | — | Nút yêu cầu trợ giúp; hiện trên màn hình giám thị | Yêu cầu của thí sinh hiện ở màn hình giám thị trong vòng vài giây và được ghi nhật ký | P1 |
| R27 | Tự kết thúc phiên làm bài và thu bài khi hết giờ | PL IV mục 3b gạch 5 — YC | Không có | — | Node tự niêm phong bài khi hết hạn nộp của từng thí sinh, kể cả khi trình duyệt đã đóng | Hết giờ: mọi bài chưa nộp đều được niêm phong với các câu đã lưu; yêu cầu lưu đến sau hạn bị từ chối | P0 |

### 3.6 Thu bài khi mất mạng

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R28 | Hỗ trợ thu bài khi mất mạng và khi khôi phục kết nối | PL IV mục 3a gạch 4 — YC | **Mất Internet (Node ↔ Central):** đã có. Node chấm và lưu tại chỗ; kết quả nằm trong Outbox và gửi khi có lại kết nối; Central nhận không trùng. **Mất LAN (máy thí sinh ↔ Node):** chưa có. | Release gate: `n3_ack_lost_real_proxy`, `n4_central_unavailable`, proof `outbox_to_inbox`; `linuxlab/sync/tests/test_task14_ingestion.py::test_exact_duplicate_returns_duplicate_with_one_inbox_row`; chạy thử 07/12/2026: 50 bài nộp khi Central dừng, đồng bộ đủ 50, không thiếu, không trùng | (a) Sự kiện đồng bộ cho bài thi niêm phong (hiện chỉ có `activity.completed`); (b) R19 cho mất LAN; (c) phương án thu bài khi máy thí sinh không nối lại được Node trước khi hết giờ: bài được niêm phong từ các câu đã tự lưu | Ngắt Internet suốt ca: thu đủ bài tại Node; nối lại: Central có đúng một bản ghi cho mỗi bài, điểm khớp | P0 |
| R29 | Kết quả không tự gửi lại sau khi hết hạn mức thử | Vận hành — phát hiện khi chạy thử; `docs/operator/sync-operations.md` | Sau 10 lần gửi hỏng (mặc định) một kết quả chuyển sang `dead_letter`; phải gửi lại thủ công từng cái | `linuxlab/sync/outbox.py` (`retry_budget_remaining`); chạy thử 07/12/2026 | Với kết quả thi: cấu hình hạn mức phù hợp ca thi hoặc lệnh gửi lại hàng loạt; cảnh báo cho quản trị Node khi có `dead_letter` | Mất Internet 4 giờ rồi nối lại: mọi kết quả thi tới Central mà không cần thao tác trên từng bản ghi | P1 |
| R30 | Sự cố bất khả kháng: báo cáo ngay người có thẩm quyền để xem xét tạm dừng hoặc tổ chức lại trên giấy | PL I điểm 6 — NT (nghĩa vụ của đơn vị tổ chức) | — | — | Phần mềm hỗ trợ: lệnh tạm dừng cả ca kèm lý do; xuất danh sách thí sinh và trạng thái bài làm tại thời điểm dừng để lập biên bản | Tạm dừng cả ca: không thí sinh nào bị trừ giờ; xuất được biên bản trạng thái | P1 |

### 3.7 Kiểm soát ứng dụng và thiết bị

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R31 | Khi làm bài: không thể mở ứng dụng khác để gian lận, không dùng thiết bị ngoại vi không hợp lệ, không dùng ứng dụng truy cập từ xa, không dùng màn hình phụ | PL IV mục 3b gạch 2 — YC | Không có. Đặc tả mục 14.4 xác định phần mềm web **không** tự bảo đảm được mức kiosk; việc này thuộc hồ sơ triển khai “exam mode” của máy trạm. | `docs/architecture/LinuxLab-Architecture-Spec-v1.md` mục 14.4 | Hồ sơ máy trạm chế độ thi (trình duyệt kiosk trên Linux, chặn USB/màn hình phụ/truy cập từ xa ở mức hệ điều hành); Node chỉ nhận thí sinh từ máy trạm đã vào chế độ thi | Trên máy trạm ở chế độ thi: không chuyển được sang ứng dụng khác, cắm USB lưu trữ không dùng được, màn hình phụ không hiển thị, phần mềm điều khiển từ xa không kết nối được; máy không ở chế độ thi không vào được ca | P1 (ca thi thử dùng giám sát trực tiếp của giám thị và ghi rõ giới hạn này) |
| R32 | Cảnh báo khi học sinh mở ứng dụng không được phép | PL IV mục 3a gạch 4 — YC | Không có | — | Trang làm bài báo về Node khi mất tiêu điểm/thoát toàn màn hình; cảnh báo hiện ở màn hình giám thị; ghi nhật ký. Ghi rõ đây là tín hiệu, không phải bằng chứng gian lận. | Chuyển cửa sổ trên máy thí sinh: cảnh báo hiện ở màn hình giám thị trong vòng vài giây, có bản ghi kèm thời điểm | P0 |
| R33 | Hỗ trợ xác minh danh tính, phát hiện dấu hiệu gian lận trong các bài có học sinh nhiều cơ sở giáo dục | PL IV mục 3a gạch 3 — KK; chú thích 2 PL III (webcam) — KK | Không có | — | Ngoài phạm vi Phase 2 ban đầu; xem xét sau khi có nhu cầu thi liên trường | — | P2 |

### 3.8 Chấm bài và phách

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R34 | Chấm tự động câu trắc nghiệm theo đáp án | PL IV mục 4 gạch 1 — YC | Đã có cho câu một lựa chọn: chấm tại máy chủ (Central hoặc Node), đúng phiên bản câu hỏi đã ghim; một bài chỉ có một kết quả | `linuxlab/runtime/tests/test_grading.py`; `linuxlab/quiz/tests/test_installed_assessment.py`; `linuxlab/learning/tests/test_concurrency.py::test_concurrent_finalization_of_the_same_attempt_yields_exactly_one_result`; `linuxlab/learning/tests/test_submit_attempt.py::test_submit_attempt_rejects_double_submission` | Chấm theo biến thể đã trộn (ánh xạ phương án về đáp án gốc); chấm lại có kiểm soát khi sửa đáp án: tạo kết quả mới kèm bản ghi, không sửa bản cũ | Chấm 45 bài đã trộn cho điểm bằng chấm tay theo đề gốc; chấm lại sau khi đính chính đáp án để lại cả hai kết quả và bản ghi lý do | P0 |
| R35 | Câu tự luận hoặc kỹ năng nói: hỗ trợ làm phách và chấm theo số phách trên hệ thống | PL IV mục 4 gạch 2 — YC, **áp dụng khi đề có phần tự luận/nói** | Không có loại câu tự luận; không có chấm tay | — | Loại câu tự luận; sinh số phách cho từng bài; màn hình chấm chỉ hiện số phách; bảng ghép phách–thí sinh chỉ mở sau khi chấm xong, có ghi nhật ký | Người chấm không thấy tên, mã dự thi hay phòng; ghép phách cho đúng 100% bài; mỗi lần mở bảng ghép có bản ghi | P2 (không áp dụng cho ca thi thử toàn trắc nghiệm) |
| R36 | Phân tích kết quả, xuất báo cáo theo yêu cầu quản lý | PL IV mục 5 gạch 1 — YC | Central nhận điểm từng bài (sự kiện `activity.completed`); chưa có báo cáo | `linuxlab/sync/enqueue.py` (trường của `activity.completed`); `docs/pilot/dump_results.py` (công cụ pilot) | Báo cáo theo ca/lớp: phổ điểm, tỉ lệ đúng theo câu | Báo cáo của một ca khớp với dữ liệu bài nộp niêm phong | P1 |
| R37 | Phân tích theo lý thuyết khảo thí | PL IV mục 5 gạch 2 — KK | Không có | — | Độ khó, độ phân biệt theo câu; cần R20 | — | P2 |
| R38 | Đồng bộ kết quả sang hệ thống quản lý trường học, học bạ | PL IV mục 1 gạch cuối — KK | Không có | — | Xuất theo mẫu trước; tích hợp sau khi biết hệ thống của sở | — | P2 |

### 3.9 Nhật ký, bảo mật, xuất hồ sơ và hậu kiểm

| # | Yêu cầu nghiệp vụ | Căn cứ | LinuxLab hiện có | Bằng chứng trong mã/test | Còn thiếu | Tiêu chí nghiệm thu | Ưu tiên |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R39 | Ghi nhật ký người dùng, đặc biệt các hoạt động có nguy cơ ảnh hưởng tới minh bạch, khách quan, công bằng | PL IV mục 1 gạch 3 — YC; đặc tả mục 19 | Có sự kiện miền `activity.completed`; hộp thư đến của Central là bản ghi bất biến. Không có nhật ký thao tác của người dùng. | `linuxlab/core/models.py` (`DomainEvent`); `linuxlab/sync/models.py` (`InboxMessage`) | `ExamEvent` chỉ thêm, không sửa/xoá: ai, vai trò, việc gì, đối tượng, thời điểm theo đồng hồ Node, máy trạm, lý do; phủ mọi thao tác của giám thị/quản trị và các mốc của thí sinh | Mọi thao tác trong ca nghiệm thu mục 4 đều có bản ghi; thử sửa hoặc xoá bản ghi bị từ chối ở tầng mô hình và có kiểm thử | P0 |
| R40 | Bài nộp cuối là bản ghi niêm phong, không bị sửa âm thầm | Đặc tả mục 14.2; bất biến số 15; thân công văn điểm 1(iii) (“toàn vẹn, xác thực”) — NT | Bài làm đã nộp và kết quả không sửa được qua mô hình | `linuxlab/learning/tests/test_attempt_immutability.py` | `ExamSubmission` niêm phong: nội dung câu trả lời, biến thể, thời điểm, mã băm; mọi thay đổi hành chính sau đó là sự kiện riêng | Mã băm của bài nộp tính lại từ dữ liệu xuất ra khớp với mã băm đã lưu; không có đường dẫn mã nào cập nhật bài đã niêm phong | P0 |
| R41 | Dữ liệu quan trọng được mã hoá theo quy định | PL IV mục 1 gạch 4 — YC — **[CẦN ĐỐI CHIẾU]** “theo quy định” | Mật khẩu và bí mật Node chỉ lưu dạng băm; gói ký số; khoá ký không rời Central | `linuxlab/sync/tests/test_task14_authentication.py::test_issue_returns_plaintext_secret_and_stores_only_a_hash`; release gate `n1_tampered_replacement`, `n2_revoked_credential` | Xem R07, R17; mã hoá bản sao lưu cơ sở dữ liệu của ca thi | Theo R07, R17 | P0 |
| R42 | Bảo vệ dữ liệu cá nhân phát sinh trong quá trình kiểm tra | PL IV mục 1 gạch 9 — YC (“phải bảo đảm”) — **[CẦN ĐỐI CHIẾU]** quy định hiện hành | Nguyên tắc tối thiểu dữ liệu: học không cần hồ sơ; Node chỉ nhận trường cần thiết | Đặc tả mục 20; `linuxlab/learning/tests/test_guest_first.py` | Danh mục dữ liệu cá nhân của ca thi (họ tên, mã dự thi, lớp, bài làm, nhật ký), mục đích, thời hạn, người được xem; xoá/ẩn danh sau thời hạn lưu | Có bảng kê dữ liệu cá nhân; gói xuống Node chỉ chứa các trường trong bảng kê; có thao tác xoá theo thời hạn kèm bản ghi | P1 |
| R43 | Trích xuất dữ liệu tổ chức kiểm tra (kết quả làm bài, đề…) theo biểu mẫu để lưu trữ và hậu kiểm | PL IV mục 6 — YC; thân công văn điểm 1(iii), 4 — NT. Biểu mẫu và thời hạn lưu — **[CẦN ĐỐI CHIẾU]** | Không có chức năng xuất. Bằng chứng release gate cho thấy cách làm: tệp JSON + bản đọc được, có mã băm. | `scripts/release_gate/evidence.py` (cách làm tham khảo) | Gói hồ sơ ca thi: đề gốc, biến thể từng thí sinh, bài nộp niêm phong, điểm, toàn bộ nhật ký, danh sách thí sinh, mã băm từng tệp, chữ ký của Node | Từ gói hồ sơ, không cần cơ sở dữ liệu gốc, dựng lại được đề và bài làm của một thí sinh bất kỳ và tính lại đúng điểm | P0 |
| R44 | Lưu trữ dữ liệu điện tử, truy cập và truy xuất được theo pháp luật về giao dịch điện tử | Thân công văn điểm 1(iii), 4 — NT — **[CẦN ĐỐI CHIẾU]** | Sao lưu/khôi phục cơ sở dữ liệu có quy trình và được kiểm thử | Release gate `backup_restore_smoke`; `docs/operator/backup-restore.md` | Quy trình lưu gói hồ sơ theo thời hạn của ngành; kiểm tra định kỳ khả năng đọc lại | Khôi phục một gói hồ sơ sau 1 kỳ và kiểm tra mã băm đạt | P1 |
| R45 | Giao diện thân thiện, dễ cài đặt, chuyển đổi giữa các kỳ kiểm tra | PL IV mục 1 gạch 1 — YC | Trang quiz tối giản bằng tiếng Anh; cài đặt qua dòng lệnh | `linuxlab/sync/templates/sync/`; `docs/pilot/README.md` | Giao diện làm bài tiếng Việt; trình cài đặt Node cho nhà trường | Giáo viên không chuyên dựng được ca thi theo hướng dẫn mà không cần hỗ trợ kỹ thuật | P1 |

### 3.10 Cấu hình tham khảo (Phụ lục III — TK)

| Hạng mục | Công văn nêu | Liên hệ với LinuxLab |
| --- | --- | --- |
| Máy học sinh | CPU ≥ 6 nhân hoặc tương đương; RAM ≥ 8 GB (dẫn Công văn 519/BKHCN-CĐSQG); webcam HD (khuyến khích khi dùng để nhận diện/giám sát trong đợt có học sinh nhiều cơ sở) | Máy trạm chỉ cần trình duyệt; cần đo trên máy cũ của trường (ví dụ iMac 2015) vì PL I điểm 2 không buộc nâng cấp |
| Máy chủ | ~500 học sinh đồng thời: ≥ 16 nhân, ≥ 32 GB RAM; ~1200: ≥ 32 nhân, ≥ 64 GB | Chưa có số đo của LinuxLab ở quy mô này. Số đo hiện có: 50 phiên mô phỏng trên máy phát triển. Cần thử tải 500 phiên trước khi khuyến nghị cấu hình Node. |
| Mạng | LAN nội bộ ≥ 1 Gbps | Ghi vào phiếu khảo sát phòng máy trước ca thi thử |

## 4. Ca nghiệm thu xuyên suốt: mất điện giữa bài, chuyển máy dự phòng

### 4.1 Bối cảnh

Một ca kiểm tra 45 phút tại một phòng máy, Node của trường không có
Internet trong suốt ca. Thí sinh **HS-017** làm bài trên máy **M12**. Giám
thị **GT-01** được phân công cho ca. Máy dự phòng **M31** đã vào chế độ thi.

### 4.2 Dữ liệu phải có ở Node **trước** khi sự cố xảy ra

Nếu thiếu bất kỳ mục nào dưới đây thì sau sự cố không thể chứng minh bài
được khôi phục đúng. Cột cuối là thứ sẽ đem ra đối chiếu.

| # | Dữ liệu | Ghi lúc nào | Dùng để đối chiếu điều gì |
| --- | --- | --- | --- |
| D1 | Ca thi: mã ca, phiên bản đề gốc (bất biến), giờ mở, thời lượng | Khi tạo và mở ca | Bài tiếp tục thuộc đúng ca và đúng đề gốc |
| D2 | Thí sinh HS-017 thuộc ca, trạng thái “đã đăng nhập” | Khi đăng nhập | Người tiếp tục là đúng thí sinh của ca |
| D3 | `ExamAttempt` của HS-017: mã bài làm, hạt giống, danh sách phiên bản câu hỏi, thứ tự câu, thứ tự phương án, phiên bản cách tính điểm | Khi phát đề cho HS-017 | Mã đề trên máy mới giống hệt mã đề trên máy cũ |
| D4 | Thời điểm bắt đầu theo đồng hồ Node và hạn nộp của HS-017 | Khi phát đề | Tính thời gian còn lại mà không dựa vào đồng hồ máy thí sinh |
| D5 | Từng câu trả lời đã lưu: câu nào, chọn gì, số thứ tự lưu, thời điểm Node nhận | Mỗi lần thí sinh trả lời | Nội dung bài trước và sau sự cố |
| D6 | Trạng thái đánh dấu/ghi chú, câu đang xem | Cùng D5 | “Nguyên trạng bài làm, thông tin về quá trình làm bài” |
| D7 | Phiên làm bài đang hoạt động: máy trạm M12, thời điểm tín hiệu cuối cùng Node nhận được | Định kỳ (ví dụ 10 giây) | Xác định lúc mất liên lạc; chỉ một phiên hoạt động |
| D8 | Nhật ký tới thời điểm đó (đăng nhập, phát đề, các lần lưu theo lô) | Liên tục, chỉ thêm | Chuỗi sự kiện liền mạch trước và sau sự cố |
| D9 | Mã băm tích luỹ của D5 sau mỗi lần lưu (hoặc theo mốc) | Cùng D5 | Phát hiện mọi thay đổi câu trả lời ngoài luồng |

D1–D9 nằm trong cơ sở dữ liệu của Node và đã được ghi bền vững trước khi
Node trả lời “đã lưu” cho trình duyệt. Không mục nào chỉ nằm ở máy thí sinh.

### 4.3 Trình tự và kết quả mong đợi

| Bước | Thời điểm | Sự việc | Hệ thống phải làm | Kiểm chứng |
| --- | --- | --- | --- | --- |
| 1 | T+0 | GT-01 phát đề | Tạo D3, D4 cho từng thí sinh; ghi nhật ký | Mỗi thí sinh có đúng một `ExamAttempt` |
| 2 | T+0 → T+18:40 | HS-017 trả lời 14/20 câu trên M12, đánh dấu câu 9 | Lưu từng câu (D5, D6, D9); màn hình thí sinh hiện “đã lưu” | Node có 14 câu, số thứ tự lưu liên tục |
| 3 | T+18:40 | M12 mất điện khi HS-017 vừa chọn đáp án câu 15 nhưng chưa hiện “đã lưu” | Không có gì đến Node | Câu 15 **không** có ở Node. Đây là kết quả đúng: chỉ cam kết giữ những gì đã báo “đã lưu”. |
| 4 | T+18:50 → T+19:10 | Node không còn nhận tín hiệu từ M12 | Màn hình giám thị báo HS-017 mất liên lạc kể từ T+18:40; ghi sự kiện | Có bản ghi “mất liên lạc” kèm thời điểm tín hiệu cuối |
| 5 | T+20:00 | GT-01 chọn HS-017 → “Đổi máy”, nhập lý do “mất điện máy M12” | Vô hiệu phiên trên M12; cấp quyền tiếp tục dùng một lần cho HS-017; ghi sự kiện gồm người thao tác, lý do, thời điểm | Phiên M12 bị thu hồi: nếu M12 có điện lại và gửi yêu cầu thì bị từ chối |
| 6 | T+21:30 | HS-017 đăng nhập tại M31 | Mở lại **đúng** `ExamAttempt` cũ: cùng thứ tự câu, cùng thứ tự phương án (D3); 14 câu đã chọn và dấu ở câu 9 hiện lại (D5, D6); không sinh bài làm mới | So D3 trước/sau: giống hệt. Số `ExamAttempt` của HS-017 vẫn là 1. |
| 7 | T+21:30 | Đồng hồ trên M31 | Thời gian còn lại = hạn nộp (D4) − giờ Node. Chưa bù giờ: 45:00 − 21:30 = **23:30** | Đồng hồ hiện 23:30 (sai số ≤ 2 giây) |
| 8 | T+22:00 | GT-01 bù 3 phút cho HS-017, lý do “thời gian mất do sự cố T+18:40 → T+21:30” | Hạn nộp của HS-017 dời 3 phút; ghi sự kiện; thí sinh khác không đổi | Đồng hồ HS-017 tăng đúng 3:00; hạn nộp của thí sinh khác không đổi |
| 9 | T+22:00 → T+40:00 | HS-017 làm tiếp, trả lời lại câu 15 và các câu còn lại, bấm Nộp bài | Niêm phong bài nộp: câu trả lời, biến thể, thời điểm, mã băm | Có đúng **một** `ExamSubmission` cho HS-017 |
| 10 | T+41:00 | M12 có điện lại, trình duyệt cũ tự gửi câu 15 còn trong bộ đệm và thử nộp | Từ chối cả hai (phiên đã thu hồi; bài đã niêm phong); ghi sự kiện | Bài niêm phong không đổi (mã băm như bước 9); vẫn một bài nộp |
| 11 | Sau ca | Node chấm; khi có Internet thì đồng bộ | Một kết quả cho HS-017 tại Node; Central nhận đúng một bản ghi | Đối chiếu Node–Central: không thiếu, không trùng |
| 12 | Sau ca | GT-01 mở “Lịch sử xử lý” của HS-017 | Hiện theo thứ tự thời gian: đăng nhập M12 → phát đề → mất liên lạc → đổi máy (ai, lý do) → đăng nhập M31 → bù giờ (ai, số phút, lý do) → nộp bài → yêu cầu bị từ chối từ M12 | Đủ 8 loại sự kiện, mỗi sự kiện có người thực hiện, thời điểm, máy trạm; xuất được ra hồ sơ ca |

### 4.4 Điều kiện đạt

Ca nghiệm thu đạt khi **tất cả** điều sau đúng, kiểm tra bằng dữ liệu xuất
từ Node (không bằng quan sát màn hình):

1. HS-017 có đúng 1 `ExamAttempt` và đúng 1 `ExamSubmission`.
2. Biến thể đề (D3) tại bước 6 trùng từng phần tử với D3 tại bước 1.
3. 14 câu trả lời đã lưu trước sự cố có mặt nguyên vẹn sau bước 6; mã băm
   tích luỹ (D9) tại bước 6 bằng giá trị cuối cùng trước T+18:40.
4. Thời gian còn lại tại bước 7 bằng 23:30 ± 2 giây; sau bù giờ tăng đúng
   180 giây.
5. Mọi yêu cầu từ M12 sau bước 5 bị từ chối và có bản ghi.
6. Nhật ký chứa đủ các sự kiện ở bước 12, không có khoảng trống thứ tự, và
   không sửa/xoá được.
7. Kết quả của HS-017 xuất hiện đúng một lần ở Central sau khi đồng bộ.
8. Từ gói hồ sơ ca (R43), không cần cơ sở dữ liệu của Node, dựng lại được
   đề của HS-017, bài làm và điểm, khớp với các mục trên.

Lặp lại ca nghiệm thu với hai biến thể: (a) Node khởi động lại ở T+25:00;
(b) giám thị không bù giờ. Cả hai phải thoả điều kiện 1–3 và 5–8.

## 5. Backlog theo thứ tự phụ thuộc

Mỗi mục là một đơn vị giao được, có kiểm thử riêng. Mục sau cần mục trước.
Số R là dòng trong mục 3.

| Thứ tự | Mục backlog | Phụ thuộc | Phủ yêu cầu |
| --- | --- | --- | --- |
| E0 | ADR cho Phase 2: mô-đun `exam` và dữ liệu nó sở hữu; danh tính thí sinh trên Node; mã hoá gói đề; ranh giới chế độ thi của máy trạm | — | Khung cho mọi mục; quyết định của Owner |
| E1 | Phân loại câu hỏi (chủ đề, mức độ, lớp, môn, yêu cầu cần đạt) trên phiên bản câu hỏi | E0 | R01 |
| E2 | Ma trận đề và rút đề có hạt giống → `ExamVersion` bất biến | E1 | R03, R04 |
| E3 | `Exam`, `ExamSession`, `ExamCandidate`; nhập danh sách thí sinh; ngữ cảnh quyền theo ca; bảng hành động cho giáo viên, giám thị, lãnh đạo | E0 | R08, R09, R10 |
| E4 | `ExamEvent` — nhật ký chỉ thêm, dùng chung cho mọi mục sau | E3 | R39 |
| E5 | Đăng nhập thí sinh theo ca trên Node (thông tin có phạm vi và thời hạn) | E3, E4 | R11 |
| E6 | `ExamAttempt` + biến thể theo hạt giống (trộn câu, trộn phương án), tái lập được | E2, E5 | R12 |
| E7 | Mở ca/phát đề theo giờ hoặc theo lệnh; đồng hồ do Node tính; tự thu bài khi hết giờ | E6 | R13, R21 (đồng hồ), R27 |
| E8 | Tự lưu từng câu (`ExamResponse`), số thứ tự, mã băm tích luỹ; hàng đợi phía trình duyệt khi chập chờn | E6 | R18, R19 |
| E9 | Niêm phong bài nộp (`ExamSubmission`) và chấm theo biến thể | E8 | R34, R40 |
| E10 | Màn hình giám thị: trạng thái thí sinh, mất liên lạc, đổi máy, bù giờ, tạm dừng, cảnh báo rời cửa sổ | E4, E7, E8 | R23, R24, R25, R32 |
| E11 | Gói đề thi ký + mã hoá cho Node; HTTPS giữa máy trạm và Node | E2, E0 | R07, R17, R41 |
| E12 | Sự kiện đồng bộ cho bài thi niêm phong; hạn mức gửi lại phù hợp ca thi | E9 | R28, R29 |
| E13 | Xuất gói hồ sơ ca thi có mã băm và chữ ký | E4, E9 | R43 |
| E14 | Ca nghiệm thu mục 4 chạy tự động trong bộ kiểm thử (kiểu release gate) | E7–E10, E13 | Mục 4 |
| — | *Ranh giới ca thi thử (mục 6)* | | |
| E15 | Quy trình soạn → duyệt câu hỏi/đề | E1, E3, E4 | R05 |
| E16 | Các loại câu hỏi còn lại | E1 | R02 |
| E17 | Kiểm tra cấu hình máy, bài thử thiết bị, yêu cầu trợ giúp | E5, E10 | R15, R16, R26 |
| E18 | Thời gian theo câu; báo cáo ca/lớp | E8, E9 | R20, R36 |
| E19 | Hồ sơ máy trạm chế độ thi (kiosk) | E0 | R31 |
| E20 | Dữ liệu cá nhân: bảng kê, thời hạn, xoá; lưu trữ gói hồ sơ | E13 | R42, R44 |
| E21 | Đình chỉ; tạm dừng cả ca và biên bản | E10 | R25, R30 |
| E22 | Giao diện tiếng Việt cho thí sinh; trình cài đặt Node | E7 | R45 |
| E23 | Tự luận, phách, chấm tay | E9, E15 | R35 |
| E24 | Nhập/xuất câu hỏi theo định dạng chuẩn; phân tích khảo thí; đồng bộ sang hệ thống quản lý trường học; xác minh danh tính liên trường | E1, E18 | R06, R37, R38, R33 |

## 6. Phạm vi nhỏ nhất cho một ca thi thử tại một trường

**Mục tiêu:** một ca kiểm tra thử không lấy điểm chính thức, toàn câu một
lựa chọn, một phòng máy, một Node, chạy được đủ ca nghiệm thu mục 4.

**Gồm:** E0 → E14.

**Giới hạn phải ghi rõ trong biên bản ca thi thử:**

- Chỉ câu một lựa chọn; không tự luận, không phách (R35 chưa áp dụng).
- Chưa có chế độ thi ở máy trạm (R31): chống gian lận dựa vào giám thị tại
  phòng và cảnh báo rời cửa sổ (R32). Vì vậy **chưa dùng cho bài lấy điểm**.
- Câu hỏi do một nhóm nhỏ nhập, chưa có quy trình duyệt trong phần mềm (R05).
- Danh sách thí sinh nhập từ tệp; chưa nối với hệ thống quản lý trường học.
- Thông báo cho học sinh và cha mẹ học sinh trước, và cho học sinh làm quen
  (thân công văn điểm 3) là việc của nhà trường; buổi pilot Phase 1
  (`docs/pilot/`) có thể dùng làm buổi làm quen.

**Điều kiện để bắt đầu Phase 2:** Phase 1 được Owner quyết định phát hành;
E0 (các ADR) được Owner duyệt. Thứ tự giữa Phase 1.5 và Phase 2 trong
roadmap là quyết định của Owner; tài liệu này không thay đổi roadmap.

## 7. Câu hỏi cần Owner hoặc nhà trường trả lời

1. Sở GDĐT của trường chọn mô hình nào trong Phụ lục II, và có ban hành
   biểu mẫu xuất dữ liệu, định dạng câu hỏi hay danh mục phần mềm không?
2. Thông tư 89/2026/TT-BGDĐT có quy định gì thêm về bài kiểm tra trên máy
   (số lần, thời lượng, hình thức câu hỏi) cần đưa vào ma trận đề?
3. “Mã hoá theo từng máy tính” (PL IV mục 1): nhà trường/sở hiểu là kênh
   truyền riêng cho từng máy hay đề riêng cho từng máy? Đề xuất ở R17 phủ
   cả hai cách hiểu.
4. Thời hạn lưu trữ hồ sơ kiểm tra định kỳ theo quy định của ngành là bao
   lâu (thân công văn điểm 4)?
5. Danh tính thí sinh: dùng mã học sinh của trường hay mã dự thi riêng cho
   từng ca? Ảnh hưởng tới R11 và R42.
