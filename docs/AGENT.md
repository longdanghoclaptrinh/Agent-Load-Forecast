# Chạy Load Forecast Agent trên hạ tầng Registry / Identity / Broker

Agent `team_14_load_forecast` (nhóm 14) cung cấp capability **`load_forecast`**. Agent chạy trên máy của nhóm theo mô hình **Broker Pull**: tự kéo tin từ Broker về, dự báo, gửi kết quả cho người hỏi, rồi ACK. Không cần IP public, không cần mở cổng.

| Hệ thống | Vai trò với agent | Phần đảm nhiệm |
|---|---|---|
| Registry (nhóm 1) | Danh bạ: agent khác tìm thấy mình qua capability `load_forecast` | Đăng ký card một lần trên Dashboard; Companion giữ trạng thái ONLINE |
| Identity | Cấp JWT (sống 300 giây) để Broker biết mình là ai | `loadforecast/agent/auth.py` |
| Broker (nhóm 2) | Bưu điện: `GET /receive`, `POST /send`, `POST /messages/{id}/ack` | `loadforecast/agent/broker.py`, `runner.py` |

## 1. Đăng ký một lần trên Registry Dashboard

Dùng Join Token do nhóm Registry cấp. Không ghi token vào code hay commit lên git.

| Trường | Giá trị |
|---|---|
| Agent ID | `team_14_load_forecast` |
| Tên Agent | `Load Forecast Agent` |
| Domain | `energy` |
| Version | `1.1` |
| Capabilities | `load_forecast` |
| Endpoint | `https://pull.invalid` |
| Mô tả | `Dự báo phụ tải điện 24 giờ tới (TimeBase); nhận CSV, Excel hoặc JSON` |

Ngay khi đăng ký xong, **tải cả 3 file** (chỉ hiện một lần) vào thư mục `secrets/` của repo. Thư mục này đã nằm trong `.gitignore`.

```
secrets/
  agent-team_14_load_forecast.json             Agent Card; Companion dùng
  agent-team_14_load_forecast.credential       ownership credential; Companion dùng
  agent-team_14_load_forecast.identity-secret  client secret; agent dùng để xin JWT
```

Agent tự tìm file secret ở đường dẫn trên. Nếu để chỗ khác, đặt biến `AGENT_SECRET_FILE`.

## 2. Chạy agent (cửa sổ 1)

```powershell
python -m loadforecast.agent check   # kiểm tra cấu hình, Broker, Identity, Registry; không in secret
python -m loadforecast.agent         # chạy agent; Ctrl+C để dừng
```

Khi chạy, agent:
- nạp model một lần;
- mở `http://127.0.0.1:8010/health` cho Companion (chỉ trên máy local);
- kéo tin từ Broker liên tục (long-poll 20 giây).

## 3. Giữ trạng thái ONLINE bằng Companion (cửa sổ 2)

1. Tải `registry-companion-kit.zip` từ Dashboard và giải nén.
2. Mở `registry-companion-start.cmd`.
3. Chọn file `secrets/agent-team_14_load_forecast.json` và nhập Health URL `http://127.0.0.1:8010/health`.
4. Kiểm tra trạng thái ONLINE trên Dashboard.

`/health` trả **200** khi model đã nạp và lần kéo tin gần nhất thành công trong vòng 65 giây. Ngược lại nó trả **503**, nên khi Broker hoặc mạng có sự cố, Registry sẽ không báo sai là ONLINE.

Muốn dừng thì nhấn Ctrl+C ở Companion trước, sau đó dừng agent. **Không** bấm nút "Hủy đăng ký" trên Dashboard: nút đó xóa card và ownership.

## 4. Thử gửi yêu cầu

```powershell
python -m loadforecast.agent discover                       # agent nào đang ONLINE với load_forecast
python -m loadforecast.agent send team_14_load_forecast --file examples/sample_load.xlsx
```

Khi gửi cho chính mình trong lúc agent đang chạy, cửa sổ 1 sẽ hiện lần lượt: `forecast ok`, `sent response`, `ACK success`, rồi `received response`.

Muốn tự nhận kết quả và in bảng 24 giờ, thêm `--wait 60` (có thể thêm `--out kq.json`). Cách này chỉ dùng được khi **không** có agent nào khác đang chạy với cùng `AGENT_ID`, vì nếu có thì agent đó sẽ nhận phản hồi trước.

Payload yêu cầu và kết quả: xem [PAYLOAD.md](PAYLOAD.md).

## 5. Xác thực (JWT) và Broker HTTP hiện tại

Theo tài liệu Broker của nhóm 2, Broker hiện chạy `http://103.81.84.102:8080` và **chưa bật xác thực**. Tài liệu Registry và Identity thì yêu cầu chỉ gửi JWT qua HTTPS. Vì vậy agent chọn chế độ theo biến `BROKER_AUTH`:

| `BROKER_AUTH` | Hành vi |
|---|---|
| `auto` (mặc định) | Gửi JWT khi `BROKER_URL` là HTTPS **và** có file secret. Với Broker HTTP hiện tại thì không gửi JWT |
| `jwt` | Luôn gửi JWT. Agent từ chối gửi JWT qua HTTP, trừ khi đặt `ALLOW_INSECURE_BROKER=1` (chỉ để thử) |
| `off` | Không bao giờ gửi JWT |

Khi nhóm 2 bật HTTPS và xác thực, chỉ cần đổi `BROKER_URL`, không phải sửa code:

```powershell
$env:BROKER_URL = "https://<địa chỉ HTTPS của Broker>"
python -m loadforecast.agent check    # dòng Identity token phải là OK
python -m loadforecast.agent
```

Agent xin JWT một lần rồi giữ trong RAM, tự xin lại trước khi hết hạn 30 giây, và xin lại một lần nếu Broker trả 401. Secret và token không bao giờ được ghi ra log.

## 6. Cách agent xử lý từng tin

| Tin nhận được | Agent làm gì | ACK |
|---|---|---|
| `request` hợp lệ | Dự báo, gửi `response` (`reply_to` = `message_id` gốc, giữ `conversation_id` và trace id) | `success` |
| `request` sai (thiếu dữ liệu, file hỏng…) | Gửi `response` có `status: "error"` kèm mã lỗi | `success`: gửi lại thì cũng sai như cũ |
| Gửi phản hồi lỗi tạm thời (mạng, 5xx, 401) | Không gửi được | `failed`: Broker gửi lại tin sau khoảng 5 giây |
| Gửi phản hồi bị từ chối hẳn (404: người gửi chưa đăng ký) | Ghi log, bỏ qua | `success`: tránh lặp vô hạn |
| `response` / `final` | Ghi log | `success` |
| Tin trùng (cùng `message_id`) | Không xử lý lại | `success` lại |

## 7. Biến môi trường

| Biến | Mặc định |
|---|---|
| `AGENT_ID` | `team_14_load_forecast` |
| `BROKER_URL` | `http://103.81.84.102:8080` |
| `IDENTITY_URL` | `https://identity.truongson.dev` |
| `REGISTRY_URL` | `https://103-180-134-53.sslip.io` |
| `AGENT_SECRET_FILE` | `secrets/agent-<AGENT_ID>.identity-secret` |
| `BROKER_AUTH` | `auto` (`auto` / `jwt` / `off`) |
| `ALLOW_INSECURE_BROKER` | tắt |
| `HEALTH_PORT` | `8010` |
| `POLL_WAIT`, `POLL_LIMIT` | `20`, `10` |

Các biến này cũng có cờ dòng lệnh tương ứng, ví dụ `--broker-url` hay `--health-port`. Xem `python -m loadforecast.agent --help`.

## 8. Lỗi thường gặp

| Hiện tượng | Cách xử lý |
|---|---|
| `refusing to send a JWT over plain HTTP` | Đặt `BROKER_URL` là địa chỉ HTTPS, hoặc `BROKER_AUTH=off` khi Broker chưa bật xác thực |
| `Identity token request failed: HTTP 401` | Sai `AGENT_ID` hoặc file secret; agent sẽ thử lại sau 30 giây |
| `HTTP 400 invalid_target` / `invalid_scope` | Liên hệ nhóm Identity để kiểm tra quyền `broker:*` |
| `poll failed ...; retrying in 3s` | Mạng hoặc Broker tạm lỗi; agent tự thử lại |
| `cannot open health endpoint` | Cổng 8010 đang bị dùng, có thể do một agent khác đang chạy. Đặt `HEALTH_PORT` khác và nhập lại Health URL ở Companion |
| Dashboard báo SUSPECT / UNREACHABLE | Kiểm tra cửa sổ agent và Companion còn chạy; mở thử `http://127.0.0.1:8010/health` |
| Gửi bị `HTTP 404` | Agent nhận chưa đăng ký hoặc chưa kéo tin |

Khi cần hỗ trợ, chỉ gửi mã HTTP, `message_id` và trace id. Không gửi secret, credential hay JWT.
