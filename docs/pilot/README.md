# Pilot PILOT-LAB — một buổi học có quiz qua LAN (Phase 1)

Tài liệu này để giáo viên tự dựng và tự chạy lại một buổi học thử: học sinh
mở bài và làm quiz trên Node qua mạng LAN, Internet bị ngắt giữa chừng, học
sinh vẫn nộp bài, sau khi có mạng lại thì kết quả được đồng bộ lên Central
và đối chiếu.

Mọi lệnh ở đây là lệnh và chức năng đã có trong repo. Kết quả ghi vào
[phieu-ghi-ket-qua.md](phieu-ghi-ket-qua.md).

## 0. Trạng thái kiểm chứng

| Ký hiệu | Nghĩa |
| --- | --- |
| **[DEV]** | Đã chạy thật ngày 07/12/2026 trên máy phát triển (MacBook Pro M4, macOS, PostgreSQL 18.1, Python 3.12, commit `4feb480`), Central và Node là hai tiến trình Gunicorn với hai cơ sở dữ liệu riêng. |
| **[CI]** | Được bộ kiểm thử tự động chạy trên Ubuntu 24.04 + PostgreSQL 16 (FAST CI). |
| **[CHƯA CHẠY]** | Chưa chạy trên Ubuntu VM hoặc tại phòng máy. Giáo viên thực hiện và ghi kết quả. |

Chưa có số liệu nào đo tại trường. Không ghi “pilot tại trường đạt” cho tới
khi phiếu ghi kết quả phần B được điền bằng số đo tại phòng máy.

## 1. Máy nào làm gì

| Thiết bị | Vai trò trong pilot | Ghi chú |
| --- | --- | --- |
| MacBook Pro M4 — Ubuntu VM (Parallels) | **Node** (máy chủ lớp học, cổng 8080) **và Central** (cổng 8000, chỉ nghe trên `127.0.0.1`) | Hai dịch vụ riêng, hai cơ sở dữ liệu riêng: `linuxlab_pilot_node`, `linuxlab_pilot_central`. |
| iMac 2015 | Máy học sinh 1 (chỉ dùng trình duyệt) | Không cài gì. |
| Surface Laptop 3 | Máy học sinh 2 (chỉ dùng trình duyệt) | Không cài gì. |
| MacBook Pro M4 — macOS | Máy giáo viên; chạy công cụ mô phỏng 50 phiên ở bước 8 | Cần Python 3 (đã có sẵn). |

Kiểm tra ngày 07/12/2026 từ máy phát triển: Parallels có VM tên
“Ubuntu Linux” đang ở trạng thái *suspended* (chưa bật, chưa cài LinuxLab);
không thấy iMac và Surface trên mạng mà máy đang nối. Vì vậy mọi bước trên
VM và trên hai máy học sinh đều là **[CHƯA CHẠY]**.

Hai điểm đơn giản hoá của pilot, khác với triển khai thật:

- Central đặt cùng VM với Node. Triển khai thật đặt Central trên một máy chủ
  riêng, truy cập qua HTTPS. Trong pilot, Node gọi Central qua
  `http://127.0.0.1:8000`, nên phải bật `LINUXLAB_SYNC_ALLOW_INSECURE_HTTP=true`.
- Vì cùng một máy nên khoá ký (bí mật) và khoá công khai nằm cạnh nhau.
  Triển khai thật chỉ chép khoá **công khai** sang Node.

“Ngắt Internet” trong pilot gồm hai thao tác làm cùng lúc: rút cáp WAN của
bộ định tuyến (máy học sinh mất Internet, LAN vẫn còn) và dừng dịch vụ
Central (Node không còn gọi được Central). Thao tác thứ hai cần thiết vì
Central của pilot nằm trong LAN.

## 2. Chuẩn bị Ubuntu VM — [CHƯA CHẠY]

Trong Parallels, đặt mạng của VM ở chế độ **Bridged** để VM có địa chỉ IP
trong LAN của phòng máy. Bật VM, rồi:

```
lsb_release -ds                      # nên là Ubuntu 24.04 (có sẵn Python 3.12)
sudo apt update
sudo apt install -y python3.12 python3.12-venv postgresql git openssl
hostname -I                          # ghi lại địa chỉ LAN của VM, gọi là <IP_NODE>
```

Lấy mã nguồn đúng commit đã nghiệm thu (thay `<SHA>` bằng SHA ứng viên phát
hành trong báo cáo nghiệm thu) và cài vào môi trường ảo riêng:

```
git clone https://github.com/truonghoangnhu/linuxlab.git ~/linuxlab
cd ~/linuxlab
git checkout <SHA>
python3.12 -m venv .venv
.venv/bin/pip install .
```

Tạo tài khoản và hai cơ sở dữ liệu PostgreSQL (thay `<MAT_KHAU_DB>` bằng mật
khẩu tự đặt, chỉ gồm chữ và số):

```
sudo -u postgres psql -c "CREATE ROLE linuxlab LOGIN PASSWORD '<MAT_KHAU_DB>'"
sudo -u postgres createdb -O linuxlab linuxlab_pilot_central
sudo -u postgres createdb -O linuxlab linuxlab_pilot_node
```

Tạo hai tệp cấu hình. Sinh mỗi `DJANGO_SECRET_KEY` bằng `openssl rand -hex 32`.

`~/linuxlab-pilot/central.env`:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central
DJANGO_SECRET_KEY=<chuoi-ngau-nhien-1>
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
POSTGRES_USER=linuxlab
POSTGRES_PASSWORD=<MAT_KHAU_DB>
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
POSTGRES_DB=linuxlab_pilot_central
```

`~/linuxlab-pilot/node.env` (ba dòng `LINUXLAB_NODE_ID`, `LINUXLAB_SYNC_SECRET`
điền ở bước 3):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node
DJANGO_SECRET_KEY=<chuoi-ngau-nhien-2>
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,<IP_NODE>
POSTGRES_USER=linuxlab
POSTGRES_PASSWORD=<MAT_KHAU_DB>
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
POSTGRES_DB=linuxlab_pilot_node
WAGTAILADMIN_BASE_URL=http://<IP_NODE>:8080
LINUXLAB_SYNC_ENABLED=true
LINUXLAB_NODE_ID=<dien-o-buoc-3>
LINUXLAB_SYNC_SECRET=<dien-o-buoc-3>
LINUXLAB_CENTRAL_URL=http://127.0.0.1:8000
LINUXLAB_SYNC_ALLOW_INSECURE_HTTP=true
```

```
mkdir -p ~/linuxlab-pilot && chmod 700 ~/linuxlab-pilot
chmod 600 ~/linuxlab-pilot/central.env ~/linuxlab-pilot/node.env
```

Thêm hai hàm tiện ích vào phiên terminal (dán lại mỗi khi mở terminal mới).
Mọi lệnh phía dưới bắt đầu bằng `central` hoặc `node` đều dùng hai hàm này:

```
central() { ( set -a; . ~/linuxlab-pilot/central.env; set +a; cd ~/linuxlab && "$@" ); }
node()    { ( set -a; . ~/linuxlab-pilot/node.env;    set +a; cd ~/linuxlab && "$@" ); }
```

Tạo bảng cho cả hai cơ sở dữ liệu — **[DEV]**, **[CI]**:

```
central .venv/bin/python manage.py migrate
node    .venv/bin/python manage.py migrate
```

Tạo cặp khoá ký gói bài học. LinuxLab không có lệnh sinh khoá; dùng OpenSSL.
Đường dẫn là cố định trong mã nguồn. **[DEV]**: khoá do đúng hai lệnh
`openssl` này sinh ra đã được LinuxLab chấp nhận khi ký và khi kiểm tra gói
(trên máy phát triển, qua công cụ kiểm thử trỏ tới thư mục tạm vì không có
quyền `sudo`); việc đặt khoá tại `/etc/linuxlab/keys` là **[CHƯA CHẠY]**.

```
sudo install -d -m 0750 -o "$USER" -g "$USER" /etc/linuxlab/keys
( umask 077 && openssl genpkey -algorithm ed25519 -out /etc/linuxlab/keys/package-signing.key )
openssl pkey -in /etc/linuxlab/keys/package-signing.key -pubout -out /etc/linuxlab/keys/package-signing-public.key
```

## 3. Khởi động Central, cấp định danh cho Node, khởi động Node

Terminal 1 — Central (để chạy suốt buổi) — **[DEV]**:

```
central .venv/bin/gunicorn --bind 127.0.0.1:8000 --workers 3 linuxlab.wsgi:application
```

Terminal 2 — cấp định danh đồng bộ cho Node — **[DEV]**:

```
curl -s http://127.0.0.1:8000/readyz          # phải in {"status": "ok"}
central .venv/bin/python manage.py manage_sync_node issue --name "PILOT-LAB"
```

Lệnh in `node_id` và `secret` **đúng một lần**. Chép hai giá trị vào
`LINUXLAB_NODE_ID` và `LINUXLAB_SYNC_SECRET` trong `node.env`. Không ghi
`secret` vào phiếu kết quả hay ảnh chụp màn hình.

Terminal 3 — Node (để chạy suốt buổi; nghe trên mọi địa chỉ để máy học sinh
truy cập được) — **[DEV]**:

```
node .venv/bin/gunicorn --bind 0.0.0.0:8080 --workers 3 linuxlab.wsgi:application
```

Kiểm tra từ Terminal 2 — **[DEV]**:

```
curl -s http://<IP_NODE>:8080/readyz                                  # {"status": "ok"}
node .venv/bin/python manage.py diagnose_deployment --mode remote      # mọi dòng PASS hoặc WARN
```

Nếu `ufw` đang bật trên VM: `sudo ufw allow 8080/tcp`.

> Quan trọng: tiến trình Node ở Terminal 3 phải được khởi động **sau khi**
> `node.env` đã có `LINUXLAB_SYNC_ENABLED=true`. Bài nộp trong lúc Node chạy
> với đồng bộ tắt sẽ không bao giờ được gửi lên Central và không có cách
> bù lại sau (**[DEV]**: 2 bài nộp qua một tiến trình Node tắt đồng bộ không
> sinh sự kiện đồng bộ nào).

## 4. Tạo bài học có quiz, phát hành, ký — thao tác thủ công

Phase 1 chưa có màn hình quản trị để soạn câu hỏi và hoạt động (Activity).
Tệp [author_pilot_lesson.py](author_pilot_lesson.py) gọi đúng các hàm dịch vụ
công khai của LinuxLab để tạo 5 câu hỏi một lựa chọn, một hoạt động quiz và
một bài học “Di chuyển và xem nội dung thư mục”. Nội dung là bài luyện tập
hư cấu, không chứa dữ liệu học sinh. — **[DEV]**

```
central .venv/bin/python manage.py shell < docs/pilot/author_pilot_lesson.py
```

Ghi lại ba dòng cuối: `LEARNING_PATH_PUBLIC_ID` (gọi là `<SOURCE>`),
`ACTIVITY_PUBLIC_ID` (gọi là `<ACTIVITY>`), `ACTIVITY_VERSION` (là `1`).

Phát hành (tạo bản chụp bất biến, in `Version: 1`) rồi dựng và ký gói —
**[DEV]**:

```
central .venv/bin/python manage.py manage_central_package publish --learning-path <SOURCE>
central .venv/bin/python manage.py manage_central_package build --learning-path <SOURCE> --version 1 --output ~/linuxlab-pilot/pilot-lesson-v1.llpkg
```

`build` không ghi đè: nếu tệp đầu ra đã tồn tại thì báo lỗi. Thiếu khoá ký
thì báo `signing configuration unavailable` (**[DEV]**).

## 5. Nhập và kích hoạt gói trên Node

**[DEV]** cho cả bốn lệnh (hai lệnh đầu qua công cụ kiểm thử trỏ khoá công
khai tới thư mục tạm; `status` và `activate` chạy trực tiếp):

```
node .venv/bin/python manage.py manage_node_package verify --file ~/linuxlab-pilot/pilot-lesson-v1.llpkg
node .venv/bin/python manage.py manage_node_package import --file ~/linuxlab-pilot/pilot-lesson-v1.llpkg
node .venv/bin/python manage.py manage_node_package status
node .venv/bin/python manage.py manage_node_package activate --package-type learning_path --source-public-id <SOURCE> --package-version 1
```

Kết quả mong đợi: `verify` in `PackageType: learning_path`; `import` in
`State: staged`; `activate` in `State: active`. Trước khi kích hoạt, trang
bài học trả mã 503; sau khi kích hoạt trả 200 (**[DEV]**). Một gói bị sửa
nội dung bị từ chối với `package verification failed` (**[DEV]**).

Hai địa chỉ dùng trong lớp:

- Trang bài học: `http://<IP_NODE>:8080/learn/<SOURCE>/`
- Trang quiz: `http://<IP_NODE>:8080/learn/<SOURCE>/activity/<ACTIVITY>/1/`

Trang bài học hiện chỉ liệt kê tên bài, chưa có liên kết sang quiz. Giáo
viên mở sẵn trang quiz trên từng máy học sinh, hoặc gửi địa chỉ qua một tệp
văn bản dùng chung.

## 6. Dữ liệu học sinh giả

Node cho học ngay không cần tài khoản: mỗi trình duyệt là một người học ẩn
danh, hệ thống **không lưu tên**. Trong pilot, phát cho mỗi máy một mã giả
(`HS01`, `HS02`, …) ghi trên giấy. Sau khi bấm **Start**, đầu trang hiện
`Attempt <mã>`; ghi 8 ký tự đầu của mã đó cạnh mã giả trong phiếu kết quả.
Đó là cách duy nhất để nối một bài làm với một học sinh ở Phase 1.

Không dùng tên thật, mã học sinh thật hay lớp thật trong pilot.

## 7. Trình tự buổi học thử (ít máy) — [CHƯA CHẠY] tại trường

Trong suốt buổi học **không** chạy tiến trình đồng bộ liên tục
(`sync_events` không có `--once`). Lý do: khi Central không gọi được, mỗi
lần gửi hỏng tính vào hạn mức 10 lần của từng kết quả; hết hạn mức thì kết
quả chuyển sang `dead_letter` và phải gửi lại thủ công từng cái (xem mục 9).
Chỉ dùng `sync_events --once` tại các bước ghi dưới đây.

| Bước | Thao tác | Kết quả mong đợi | Đã kiểm chứng |
| --- | --- | --- | --- |
| T1 | Trên iMac và Surface mở `http://<IP_NODE>:8080/readyz` | `{"status": "ok"}` trên cả hai máy | [CHƯA CHẠY] |
| T2 | Trên Node: `node .venv/bin/python manage.py sync_events --once` | `claimed=0 delivered=0 …` | [DEV] |
| T3 | Hai máy mở trang quiz, bấm **Start**; ghi mã `Attempt` | Mỗi máy hiện 5 câu hỏi, chưa nộp | [DEV] (2 phiên mô phỏng) |
| T4 | **Ngắt Internet**: rút cáp WAN của bộ định tuyến; ở Terminal 1 bấm Ctrl+C để dừng Central. Ghi giờ. | Máy học sinh không vào được trang Internet; `readyz` của Node vẫn `ok` | [DEV] (dừng Central) |
| T5 | Học sinh chọn đáp án, bấm **Submit** | Mỗi máy hiện điểm dạng `{"score": …, "max_score": 5}` | [DEV] (2/2 bài nộp khi Central dừng) |
| T6 | (Tuỳ chọn, tốn 1/10 lần thử) `node … sync_events --once` | `claimed=2 delivered=0 … released_transient=2` | [DEV] |
| T7 | **Nối lại**: cắm cáp WAN; khởi động lại Central ở Terminal 1; chờ `readyz` của Central `ok`. Ghi giờ. | — | [DEV] |
| T8 | `node … sync_events --once`, lặp lại mỗi 10 giây tới khi in `claimed=0` | Lần đầu `delivered=2`; lần sau `claimed=0` | [DEV] (1 chu kỳ, khoảng 1 giây) |
| T9 | Đối chiếu (mục 10) | `RECONCILIATION: MATCH`, không thiếu, không trùng | [DEV] |

Ghi vào phiếu: số phiên, số bài nộp, số kết quả đã đồng bộ, bài thiếu hoặc
trùng, thời gian từ lúc Central sẵn sàng tới lúc `claimed=0`.

## 8. Thử tải 50 phiên đồng thời (tham chiếu lớp 10A3) — [CHƯA CHẠY] tại trường

[simulate_learners.py](simulate_learners.py) tạo các phiên **mô phỏng** từ
một máy: mỗi phiên có cookie riêng và đi đúng luồng của trình duyệt (trang
quiz → Start → trang bài làm → Submit). Đây không phải 50 thiết bị thật và
không đo mạng Wi-Fi/LAN của 50 máy. Luôn ghi riêng “số thiết bị vật lý” và
“số phiên mô phỏng”.

Chạy từ macOS của MacBook (hoặc một máy khác trong LAN):

```
python3 docs/pilot/simulate_learners.py open --base-url http://<IP_NODE>:8080 \
    --source <SOURCE> --activity <ACTIVITY> --version 1 --sessions 50 --state ~/sessions.json
# ngắt Internet như bước T4
python3 docs/pilot/simulate_learners.py submit --state ~/sessions.json
# nối lại như bước T7, rồi đồng bộ và đối chiếu như T8–T9
```

Mỗi lệnh in số phiên thành công/thất bại và thời gian đáp ứng (trung vị,
p95, lớn nhất). Kết quả **[DEV]** ghi ở phần A của phiếu kết quả; đó là số
đo trên máy phát triển, công cụ và Node chạy cùng một máy.

Nên giữ hai máy học sinh thật làm bài cùng lúc với 48 phiên mô phỏng để có
cả hai loại số liệu trong một lượt.

## 9. Khi kết quả kẹt ở `dead_letter`

Đếm theo trạng thái và liệt kê các kết quả bị kẹt — **[DEV]**:

```
node .venv/bin/python manage.py shell -c \
  "from django.db.models import Count; from linuxlab.sync.models import OutboxMessage; \
   print(list(OutboxMessage.objects.values('state').annotate(n=Count('id')))); \
   print(list(OutboxMessage.objects.filter(state='dead_letter').values('event_id','attempts','last_failure_category','last_http_status')))"
```

Sau khi Central đã gọi được, gửi lại từng kết quả theo `event_id`, rồi chạy
một chu kỳ đồng bộ — **[DEV]** (3 kết quả hết hạn mức, gửi lại, đồng bộ đủ,
không trùng):

```
node .venv/bin/python manage.py sync_events requeue --event-id <EVENT_ID>
node .venv/bin/python manage.py sync_events --once
```

Kết quả không bị mất khi ở `dead_letter`; chúng chỉ không tự gửi lại.

## 10. Đối chiếu Node với Central

[dump_results.py](dump_results.py) chỉ đọc dữ liệu (mã bài làm và điểm,
không có đáp án). [compare_results.py](compare_results.py) so hai tệp. —
**[DEV]**

```
node    .venv/bin/python manage.py shell < docs/pilot/dump_results.py > ~/node.json
central .venv/bin/python manage.py shell < docs/pilot/dump_results.py > ~/central.json
python3 docs/pilot/compare_results.py ~/node.json ~/central.json
```

Báo cáo gồm: số bài đã bắt đầu, số bài đã nộp, số sự kiện Central nhận,
danh sách thiếu (`missing_on_central`), trùng (`duplicated_on_central`),
thừa (`extra_on_central`), lệch điểm (`score_mismatch`), và dòng kết luận
`RECONCILIATION: MATCH` hoặc `DIFFERENCES FOUND`.

## 11. Sau buổi thử

- Dừng ba terminal bằng Ctrl+C.
- Giữ `~/node.json`, `~/central.json` và phiếu kết quả; chúng không chứa
  khoá hay mật khẩu.
- Không gửi `node.env`, `central.env` hay thư mục `/etc/linuxlab/keys` cho
  ai. Để xoá hẳn dữ liệu pilot:
  `sudo -u postgres dropdb linuxlab_pilot_node; sudo -u postgres dropdb linuxlab_pilot_central`.

## 12. Giới hạn đã biết của Phase 1 liên quan tới buổi học

- Chưa có màn hình soạn câu hỏi; chưa có liên kết từ trang bài học sang quiz.
- Người học ẩn danh theo từng trình duyệt: đổi máy hoặc xoá cookie là mất
  quyền mở lại bài làm đang dở. Chưa có tự lưu, đồng hồ, trộn đề, giám thị.
  Đây là quiz học tập, không phải bài kiểm tra định kỳ — xem
  [../plans/Phase2-Exam-Requirements.md](../plans/Phase2-Exam-Requirements.md).
- Đồng bộ có hạn mức thử lại (mục 7 và 9).
