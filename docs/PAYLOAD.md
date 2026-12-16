# Payload `load_forecast`, phiên bản 1.0

Broker chỉ chuyển tin nhắn; nội dung (payload) do các nhóm tự thống nhất (tài liệu Registry v1.7, mục 5). Tài liệu này mô tả payload mà Load Forecast Agent nhận và trả.

- **Capability để đăng ký trên Registry:** `load_forecast`
- **Hàm xử lý:** `loadforecast.handle_message(payload)`. Hàm nhận `dict`, chuỗi JSON hoặc `bytes`, và luôn trả về `dict`. Hàm **không bao giờ báo lỗi bằng exception**; mọi lỗi đều nằm trong trường `status` / `error` của kết quả.

## Yêu cầu (request)

Mọi trường đều không bắt buộc.

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `type` | string | Nếu có, phải là `"load_forecast.request"` |
| `request_id` | bất kỳ | Được trả lại nguyên vẹn trong kết quả, để bên gửi ghép đúng câu trả lời với yêu cầu |
| `history` | list | Phụ tải theo giờ, liên tục, **ít nhất 720 giá trị** (30 ngày), đơn vị MW. Chỉ dùng 720 giá trị cuối; tối đa 10.000 phần tử |
| `last_timestamp` | string ISO-8601 | Thời điểm của giá trị cuối trong `history`. Chỉ dùng khi `history` là dãy số |

`history` có thể viết theo một trong hai dạng:

```json
{"history": [30123.5, 29876.1, ...], "last_timestamp": "2021-07-20T23:00:00"}
```
```json
{"history": [{"timestamp": "2021-06-21T00:00:00", "load": 30123.5}, ...]}
```

Với dạng thứ hai, agent sẽ tự sắp xếp theo thời gian và kiểm tra dữ liệu liên tục theo giờ.

**Nếu không gửi `history`**, agent dự báo từ dữ liệu mẫu có sẵn trong repo, và kết quả có `"source": "sample_data"`. Dữ liệu mẫu kết thúc lúc 29/07/2021 23:00, nên lần gọi nào cũng trả cùng một dự báo cho ngày 30/07/2021. Cách này chỉ dùng để chạy thử kết nối khi chưa có dữ liệu thật.

## Kết quả thành công

```json
{
  "type": "load_forecast.response",
  "version": "1.0",
  "request_id": "demo-numbers",
  "status": "ok",
  "source": "request",
  "model": "TimeBase",
  "unit": "MW",
  "horizon_hours": 24,
  "history_end": "2021-07-20T23:00:00",
  "forecast": [
    {"step": 1, "timestamp": "2021-07-21T00:00:00", "load": 26615.203},
    {"step": 24, "timestamp": "2021-07-21T23:00:00", "load": 26605.532}
  ]
}
```

Ví dụ trên rút gọn: thực tế `forecast` luôn có đủ 24 phần tử, từ `step` 1 đến 24.

- `source` cho biết dữ liệu đầu vào lấy từ đâu: `"request"` (từ yêu cầu) hoặc `"sample_data"` (dữ liệu mẫu).
- `timestamp` là `null` khi yêu cầu gửi `history` dạng dãy số mà không kèm `last_timestamp`.

## Kết quả lỗi

```json
{
  "type": "load_forecast.response", "version": "1.0", "request_id": "x", "status": "error",
  "error": {"code": "INSUFFICIENT_HISTORY", "message": "need at least 720 hourly values, got 2"}
}
```

| `code` | Khi nào |
|---|---|
| `INVALID_JSON` | Payload không phải JSON hợp lệ |
| `INVALID_REQUEST` | Sai cấu trúc: không phải object, sai `type`, `history` không phải list hoặc quá dài, timestamp sai định dạng, phần tử dạng object thiếu `timestamp` hoặc `load` |
| `INSUFFICIENT_HISTORY` | Có ít hơn 720 giá trị |
| `INVALID_VALUES` | Có giá trị không phải số, NaN hoặc vô cực; trùng giờ hoặc thiếu giờ |
| `INTERNAL_ERROR` | Lỗi phía agent; chi tiết được ghi vào log |

## Ghép vào vòng lặp Broker

Đoạn dưới chỉ là **khung tham khảo**. Tên endpoint lấy theo tài liệu Registry v1.7: `GET /receive`, `POST /send`, `POST /messages/{message_id}/ack`. Tên các trường trong tin nhắn Broker (`message_id`, `from`, `payload`…) là **giả định**; cần sửa theo hướng dẫn kết nối Broker.

```python
from loadforecast import handle_message, LoadForecaster

LoadForecaster.load()  # nạp model một lần khi khởi động (handle_message tự cache)

while True:
    for msg in broker_receive(agent_id, jwt):                # GET /receive
        response = handle_message(msg["payload"])            # luôn trả về dict, không báo lỗi
        broker_send(frm=agent_id, to=msg["from"], payload=response, jwt=jwt)   # POST /send
        broker_ack(msg["message_id"], agent_id, jwt)          # POST /messages/{id}/ack
```

Dù yêu cầu sai, agent vẫn gửi lại kết quả lỗi rồi ACK, vì gửi lại cùng một yêu cầu sai thì cũng sẽ lỗi như cũ. Còn khi `INTERNAL_ERROR`, nhóm kết nối có thể chọn không ACK để Broker gửi lại tin nhắn, tùy cách Broker xử lý.

## Thử nhanh không cần Broker

```bash
python -m loadforecast.handler examples/request_sample_data.json      # không có history
python -m loadforecast.handler examples/request_with_history.json     # 720 số + last_timestamp
python -m loadforecast.handler examples/request_with_timestamps.json  # 720 cặp {timestamp, load}
```

Hai file ví dụ có `history` dùng dữ liệu thật từ 21/06 đến 20/07/2021 và dự báo ngày 21/07/2021. Có thể so kết quả với số liệu thật trong `data/vn_load_nc.csv`.

**Kích thước tin nhắn:** 720 số khoảng 8 KB; dạng có timestamp khoảng 40 KB. Nếu Broker giới hạn kích thước tin nhắn, nên dùng dạng dãy số.
