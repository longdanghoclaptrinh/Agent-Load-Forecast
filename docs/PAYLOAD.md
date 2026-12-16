# Payload `load_forecast`, phiên bản 1.1

Broker chỉ chuyển tin nhắn; nội dung (payload) do các nhóm tự thống nhất (tài liệu Registry v1.7, mục 5). Tài liệu này mô tả payload mà Load Forecast Agent nhận và trả.

- **Capability để đăng ký trên Registry:** `load_forecast`
- **Hàm xử lý:** `loadforecast.handle_message(payload)`. Hàm nhận `dict`, chuỗi JSON hoặc `bytes`, và luôn trả về `dict`. Hàm **không bao giờ báo lỗi bằng exception**; mọi lỗi đều nằm trong trường `status` / `error` của kết quả.

Phiên bản 1.1 thêm ba thứ: nhận file CSV/Excel qua trường `file`, trả cảnh báo trong `warnings`, và cho phép ghi đơn vị bằng trường `unit`. Các yêu cầu viết theo phiên bản 1.0 vẫn chạy như cũ.

## Yêu cầu (request)

Mọi trường đều không bắt buộc. Agent lấy dữ liệu theo thứ tự ưu tiên: **`file`**, nếu không có thì **`history`**, nếu không có nữa thì dùng **dữ liệu mẫu**.

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `type` | string | Nếu có, phải là `"load_forecast.request"` |
| `request_id` | bất kỳ | Được trả lại nguyên vẹn trong kết quả |
| `file` | object | File CSV hoặc Excel (xem bên dưới) |
| `time_col`, `value_col` | string | Tên cột thời gian và cột phụ tải trong file. Không ghi thì agent tự nhận diện |
| `history` | list | Phụ tải theo giờ, ít nhất 720 giá trị, sắp xếp từ cũ đến mới, tối đa 10.000 phần tử |
| `last_timestamp` | string ISO-8601 | Thời điểm của giá trị cuối trong `history`, khi `history` là dãy số |
| `unit` | string | Nhãn đơn vị ghi vào kết quả, ví dụ `"MW"` hoặc `"kW"`. Không đổi giá trị dự báo |

### Gửi file

Tin nhắn Broker là JSON, nên nội dung file phải được nhúng vào trong tin nhắn:

```json
{"file": {"name": "phu_tai.csv",  "content": "Thời gian,Phụ tải (MW)\n01/06/2024 00:00,1520.3\n..."}}
{"file": {"name": "phu_tai.xlsx", "content_base64": "UEsDBBQABgAIAAAAIQ...", "sheet": 0}}
```

- **Định dạng hỗ trợ:**
  - `.csv`: dấu phân cách `,` `;` hoặc tab, đều được tự nhận.
  - `.xlsx`: mặc định đọc sheet đầu tiên; muốn đọc sheet khác thì ghi `sheet` là tên hoặc số thứ tự sheet.
  - `.xls` đời cũ không hỗ trợ; cần lưu lại thành `.xlsx` hoặc `.csv`.
- **Gửi file thế nào:**
  - CSV có thể gửi dạng chữ qua `content`, hoặc dạng base64 qua `content_base64`.
  - Excel bắt buộc gửi qua `content_base64`.
  - File tối đa 5 MB sau khi giải mã.
- **Nội dung file cần có:**
  - Một cột thời gian chứa cả ngày lẫn giờ, ví dụ `29/07/2021 23:00` hoặc `2021-07-29 23:00:00`.
  - Một cột phụ tải.
  - Dữ liệu phủ **ít nhất 30 ngày liên tục** tính đến dòng cuối.
- **Agent tự xử lý những việc sau:**
  - Tìm cột thời gian và cột phụ tải theo tên, kể cả tên tiếng Việt có dấu như `Thời gian`, `Phụ tải`, `Công suất`, hoặc tiếng Anh như `load`, `demand`, `consumption`, `MW`. Khi có nhiều cột số mà không đoán được cột nào là phụ tải, agent báo lỗi `AMBIGUOUS_COLUMN`; lúc đó cần ghi `value_col`.
  - Đọc được ngày viết kiểu ngày/tháng hay tháng/ngày: agent chọn cách đọc nào cho ra các mốc thời gian đều đặn.
  - Gộp dữ liệu 5, 10, 15 hoặc 30 phút thành dữ liệu theo giờ bằng cách lấy trung bình.
  - Lấy trung bình khi có mốc giờ trùng nhau.
  - Nội suy các khoảng trống dài tối đa 3 giờ liên tiếp. Khoảng trống dài hơn thì báo lỗi.
- Chỉ **720 giờ cuối** được dùng để dự báo 24 giờ tiếp theo.

Bên gửi có thể dùng hàm có sẵn để đóng gói file thành tin nhắn:
```python
from loadforecast.handler import make_file_request
req = make_file_request("phu_tai.xlsx", request_id="r1", unit="MW")   # dict, gửi qua Broker
```

### Gửi dữ liệu dạng JSON

```json
{"history": [30123.5, 29876.1, ...], "last_timestamp": "2021-07-20T23:00:00"}
{"history": [{"timestamp": "2021-06-21T00:00:00", "load": 30123.5}, ...]}
```

## Kết quả thành công

```json
{
  "type": "load_forecast.response",
  "version": "1.1",
  "request_id": "r1",
  "status": "ok",
  "source": "file",
  "input": {"file": "sample_load.xlsx", "time_col": "Thời gian", "value_col": "Phụ tải (MW)",
            "history_start": "2021-06-21T00:00:00", "history_hours": 720},
  "model": "TimeBase",
  "unit": "MW",
  "horizon_hours": 24,
  "history_end": "2021-07-20T23:00:00",
  "forecast": [
    {"step": 1, "timestamp": "2021-07-21T00:00:00", "load": 26594.822},
    {"step": 24, "timestamp": "2021-07-21T23:00:00", "load": 26585.1}
  ],
  "warnings": []
}
```

Ví dụ trên rút gọn: thực tế `forecast` luôn có đủ 24 phần tử.

- `source` cho biết dữ liệu đầu vào lấy từ đâu: `"file"`, `"request"` (mảng `history`) hoặc `"sample_data"` (dữ liệu mẫu).
- `input` chỉ có khi gửi file. Trường này cho biết agent đã dùng cột nào và đoạn thời gian nào, để người dùng tự kiểm tra agent có hiểu đúng file không.
- Dự báo có **cùng đơn vị với dữ liệu gửi lên**, vì mô hình chuẩn hoá theo chính 720 giờ đó. Gửi dữ liệu kW thì nhận về kW; gửi phụ tải một tỉnh thì nhận về mức của tỉnh đó. `unit` chỉ là nhãn: nếu yêu cầu không ghi `unit`, kết quả ghi `"same as input"`; riêng dữ liệu mẫu ghi `"MW"`.

### Cảnh báo (`warnings`)

Khi có cảnh báo, agent vẫn dự báo và vẫn trả `"status": "ok"`, kèm danh sách `{code, message}` để bên gọi quyết định có dùng kết quả hay không.

| `code` | Ý nghĩa |
|---|---|
| `SAMPLE_DATA` | Yêu cầu không gửi dữ liệu, nên agent dự báo từ dữ liệu mẫu năm 2021 |
| `COLUMN_NAME_NOT_LOAD` | Tên cột không giống phụ tải; độ chính xác chỉ được kiểm chứng với dữ liệu phụ tải |
| `MULTIPLE_LOAD_COLUMNS` | Có nhiều cột giống phụ tải, agent dùng cột đầu tiên |
| `NEGATIVE_VALUES` | Có giá trị âm |
| `CONSTANT_SERIES` | Mọi giá trị đều bằng nhau; dự báo sẽ là một đường phẳng |
| `WEAK_DAILY_PATTERN` | Dữ liệu không lặp lại rõ theo ngày (tự tương quan trễ 24 giờ < 0.3); TimeBase dựa vào chu kỳ ngày nên có thể dự báo kém |
| `RESAMPLED_TO_HOURLY` | Dữ liệu dưới 1 giờ đã được gộp thành theo giờ |
| `DUPLICATE_TIMESTAMPS_AVERAGED` | Mốc giờ trùng nhau đã được lấy trung bình |
| `FILLED_GAPS` | Có giờ bị thiếu hoặc không phải số, đã được nội suy |

**Dữ liệu không phải phụ tải** (nhiệt độ, giá…): mô hình vẫn trả ra 24 con số, vì nó không phân biệt được dữ liệu đó là gì, và cũng không có cách nào phát hiện chắc chắn. Khi đó agent chỉ cảnh báo: tên cột không giống phụ tải thì có `COLUMN_NAME_NOT_LOAD`, dữ liệu không lặp lại theo ngày thì có `WEAK_DAILY_PATTERN`. Mình đã thử với dữ liệu nhiệt độ: sai số chỉ ngang cách dự báo "giờ này hôm qua", và kết quả loại này chưa được kiểm chứng.

## Kết quả lỗi

```json
{"type": "load_forecast.response", "version": "1.1", "request_id": "r1", "status": "error",
 "error": {"code": "AMBIGUOUS_COLUMN", "message": "cannot tell which column is the load among ['a', 'b']; set 'value_col'"}}
```

| `code` | Khi nào |
|---|---|
| `INVALID_JSON` | Payload không phải JSON hợp lệ |
| `INVALID_REQUEST` | Sai cấu trúc: sai `type`, `history` không phải list hoặc quá dài, `file` thiếu `name` hoặc nội dung, base64 hỏng, gửi Excel qua `content`, timestamp sai định dạng |
| `FILE_TOO_LARGE` | File lớn hơn 5 MB |
| `UNSUPPORTED_FILE` | Không phải `.csv` hoặc `.xlsx` (kể cả `.xls` đời cũ) |
| `INVALID_FILE` | Không đọc được file, hoặc file không có dòng nào |
| `COLUMN_NOT_FOUND` | Không tìm thấy cột thời gian hoặc cột số, hoặc `time_col` / `value_col` không tồn tại |
| `AMBIGUOUS_COLUMN` | Có nhiều cột số, không đoán được cột nào là phụ tải; cần ghi `value_col` |
| `UNSUPPORTED_FREQUENCY` | Dữ liệu thưa hơn 1 giờ (ví dụ theo ngày), hoặc bước thời gian không chia hết 1 giờ |
| `INSUFFICIENT_HISTORY` | Chưa đủ 720 giờ, tức 30 ngày |
| `INVALID_VALUES` | Giá trị không phải số, NaN hoặc vô cực; khoảng trống dài hơn 3 giờ trong 720 giờ cuối; trùng giờ hoặc thiếu giờ trong `history` |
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
python -m loadforecast.handler --file examples/sample_load.xlsx                 # gửi file Excel
python -m loadforecast.handler --file my.csv --value-col "Phụ tải" --unit MW    # chỉ rõ cột
python -m loadforecast.handler examples/request_sample_data.json                # không gửi dữ liệu
python -m loadforecast.handler examples/request_with_history.json               # 720 số + last_timestamp
python -m loadforecast.handler examples/request_with_timestamps.json            # 720 cặp {timestamp, load}
```

`examples/sample_load.xlsx` là 40 ngày dữ liệu VN thật, có tiêu đề tiếng Việt và ngày viết kiểu ngày/tháng. File này và hai file `request_with_*` đều dự báo cho ngày 21/07/2021, nên có thể so với số liệu thật trong `data/vn_load_nc.csv`.

**Kích thước tin nhắn:** 30 ngày dữ liệu theo giờ ở dạng CSV khoảng 20–40 KB; Excel mã hoá base64 khoảng 30–50 KB; 720 số khoảng 8 KB. Nếu Broker giới hạn kích thước tin nhắn, chỉ nên gửi khoảng 30–40 ngày cuối.
