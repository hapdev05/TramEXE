# Trạm kiểm Claude (ClaudeStation.exe)

**Tải về:** [release/ClaudeStation.exe](https://github.com/hapdev05/TramEXE/raw/main/release/ClaudeStation.exe) (~11 MB, Windows 10/11 64-bit, không cần cài Python). Lần đầu Windows có thể cảnh báo vì exe chưa ký số — bấm "More info → Run anyway".

Một chương trình nhỏ chạy trên một máy Windows có **TaoThaoCloud**. Nó nối vào **Fleet**, nhận lệnh "kiểm usage
Claude" từ thẻ **Tài khoản Claude** trên dashboard, mở hồ sơ trình duyệt tương ứng trong TaoThaoCloud, đọc
% usage tuần / 5 giờ trên claude.ai rồi gửi kết quả về Fleet.

- Chỉ làm đúng một việc đó. Fleet không giao render hay việc khác cho trạm (dashboard hiện chip "Trạm kiểm Claude").
- Không cần cài Python: `ClaudeStation.exe` là một file duy nhất, chạy trên Windows 10/11 64-bit.
- Không cần cài Tool Story trên máy trạm.

## 1. Cài TaoThaoCloud

1. Cài app TaoThaoCloud trên máy trạm, đăng nhập, rồi **để app mở** (trạm gọi API hồ sơ local của app,
   chỉ nghe `127.0.0.1`).
2. Trong TaoThaoCloud, mỗi tài khoản Claude cần kiểm là **một hồ sơ** đã đăng nhập claude.ai sẵn. Tên hồ sơ phải
   **khác nhau**. Đây là tên bạn sẽ gõ ở dashboard (không phân biệt hoa thường), ví dụ `user@example.com`.
3. Trạm tự đọc cổng API của app trong `%APPDATA%\taothao-app-browser\config.json`. Không cần nhập cổng.

## 2. Tạo máy trên Fleet, lấy key

1. Mở dashboard Fleet, ví dụ `https://fleet.quinnpl.duckdns.org`.
2. Vào trang **Máy**, bấm **Thêm máy**, đặt tên, ví dụ `Tram Claude`.
3. Chép **key máy** dashboard hiện ra. Key chỉ hiện một lần, và là bí mật: đừng gửi qua chat công khai,
   đừng commit lên git.

## 3. Chạy exe lần đầu

1. Chép `ClaudeStation.exe` vào một thư mục cố định, ví dụ `C:\ClaudeStation\`.
2. Bấm đúp `ClaudeStation.exe`. Lần đầu, nó hỏi:
   - **URL Fleet**: dán `https://fleet.quinnpl.duckdns.org` (chỉ tên miền, không có `/` hay `?` ở cuối).
   - **Key máy**: dán key vừa chép.
3. Cấu hình được lưu ở `%APPDATA%\ClaudeStation\config.json`. Khi chạy đúng, cửa sổ hiện:
   `Đã nối Fleet ✓ (máy 'Tram Claude') · TaoThaoCloud cổng ... ✓`. Từ đây **giữ cửa sổ mở**; đóng cửa sổ hoặc
   bấm Ctrl+C là dừng trạm.
4. Trên dashboard, ở thẻ **Tài khoản Claude**, nhập tên hồ sơ rồi bấm **Kiểm tra**. Cửa sổ trạm sẽ hiện
   `Kiểm hồ sơ ...` rồi `✓ ...: ok · tuần ..%`.

Các lệnh khác, chạy trong `cmd` tại thư mục chứa exe:

| Lệnh | Làm gì |
|---|---|
| `ClaudeStation.exe --setup` | Nhập lại URL Fleet + key máy (đổi Fleet, đổi key) |
| `ClaudeStation.exe --selftest` | Kiểm Fleet, key và TaoThaoCloud rồi thoát. Trả mã 0 nếu tất cả ổn, 1 nếu có lỗi |
| `ClaudeStation.exe --version` | In phiên bản |

Nhật ký nằm ở `%APPDATA%\ClaudeStation\station.log` (tối đa 1 MB × 3 file, key máy đã bị che).

## 4. Tự chạy khi bật máy (Startup)

1. Bấm `Win + R`, gõ `shell:startup`, Enter. Thư mục Startup sẽ mở ra.
2. Chuột phải `ClaudeStation.exe` (ở `C:\ClaudeStation\`), chọn **Send to → Desktop (create shortcut)**, rồi kéo
   shortcut đó vào thư mục Startup. Chỉ để **shortcut** ở đó, đừng chép exe vào.
3. Đăng xuất rồi đăng nhập lại để thử: cửa sổ trạm phải tự mở. Nhớ cho TaoThaoCloud tự mở cùng Windows.
   Không cần mở TaoThaoCloud trước trạm, vì trạm kiểm lại app mỗi lần có lệnh.

Mỗi máy chỉ chạy được **một** trạm. Mở cái thứ hai sẽ báo "đang chạy ở một cửa sổ khác" rồi thoát.

## 5. Lỗi thường gặp

| Thông báo | Cách xử lý |
|---|---|
| `Thiếu cấu hình ... chạy ClaudeStation --setup` | Chưa nhập URL/key: chạy `ClaudeStation.exe --setup` |
| `URL Fleet không hợp lệ` | Nhập dạng `https://fleet.quinnpl.duckdns.org`, không có đường dẫn, `?` hay `#` |
| `Key máy quá ngắn` / `không được có khoảng trắng` | Dán lại đủ key, không thừa dấu cách hay xuống dòng |
| `Fleet từ chối key máy` | Key sai hoặc máy đã bị xoá / thu hồi trên dashboard: tạo máy mới lấy key, rồi chạy `--setup` |
| `Không nối được Fleet` / `Mất kết nối Fleet — nối lại sau N s` | Kiểm mạng và URL Fleet. Trạm tự nối lại, không cần mở lại |
| `Máy này chưa cài / chưa mở TaoThaoCloud` | Mở app TaoThaoCloud (đăng nhập) trên máy trạm rồi kiểm lại |
| `Không kết nối được API hồ sơ TaoThaoCloud` | App đang tắt hoặc vừa đổi cổng: mở lại TaoThaoCloud |
| `Không thấy hồ sơ tên '...'` | Tên gõ ở dashboard khác tên hồ sơ trong TaoThaoCloud: sửa cho khớp |
| `Có N hồ sơ trùng tên` | Đổi tên các hồ sơ cho khác nhau |
| `API hồ sơ báo lỗi ... (khoá ...)` | Hồ sơ đang mở ở máy khác: đóng ở máy kia rồi kiểm lại |
| `chưa đăng nhập` (trạng thái `not_logged_in`) | Mở hồ sơ trong TaoThaoCloud, đăng nhập claude.ai rồi đóng hồ sơ |
| `Trang claude.ai chưa tải xong sau 60 s` | Mạng chậm, hoặc claude.ai đòi xác minh: mở hồ sơ bằng tay xem trang |
| `Trạm kiểm Claude đang chạy ở một cửa sổ khác` | Đã có một trạm đang chạy: dùng cửa sổ đó |
| Windows SmartScreen chặn exe | Bấm **More info → Run anyway** (exe chưa ký số) |

Hồ sơ đã mở sẵn thì trạm dùng luôn và **không đóng**. Hồ sơ do trạm tự mở thì trạm luôn đóng sau khi đọc xong.

## 6. Build exe (dành cho người phát triển)

Bạn cần Python 3 64-bit có `pyinstaller`, `httpx`, `websockets`.

- **Repo chính (tool-veo-story)**: chạy `claude_station\build_station.cmd`. Script tự dùng
  `backend\.venv\Scripts\python.exe`. Module kiểm lấy thẳng từ `backend/app/services/claude_usage.py`.
- **Repo riêng (TramEXE)**:
  ```
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  build_station.cmd
  .venv\Scripts\python.exe -m pytest tests
  ```
- Muốn dùng Python khác, đặt biến `STATION_PYTHON=đường\dẫn\python.exe` trước khi build.
- Kết quả: `dist\ClaudeStation.exe`. `dist/` và `build/` không commit.

Chạy từ mã nguồn (không build), tại gốc repo chính:
`backend\.venv\Scripts\python.exe claude_station\station.py [--setup|--selftest|--version]`.
Trong repo riêng: `.venv\Scripts\python.exe station.py`.

**Repo riêng TramEXE** do script sinh ra từ repo chính:
`backend\.venv\Scripts\python.exe claude_station\export_repo.py <thư mục clone TramEXE>`.
Script chép `station.py`, `claude_usage.py`, spec, cmd, `tests/`, `requirements.txt` (ghim phiên bản) và `.gitignore`.
`claude_usage.py` trong TramEXE chỉ là **bản chép**: muốn sửa thì sửa ở repo chính rồi chạy lại export.
