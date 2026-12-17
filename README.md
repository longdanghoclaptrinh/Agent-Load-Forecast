# Agent Load Forecast: phần core dự báo phụ tải

Repo này là phần core của Load Forecast Agent: dự báo phụ tải điện cho **24 giờ tiếp theo**, mỗi giờ một giá trị, bằng mô hình **TimeBase** (Huang và cộng sự, ICML 2025).

Repo gồm cả phần chạy agent trên hạ tầng của lớp: agent `team_14_load_forecast` kéo yêu cầu từ Broker, xin JWT từ Identity, và mở `/health` để Lifecycle Companion giữ trạng thái ONLINE trên Registry. Người dùng có thể gửi file CSV hoặc Excel, hoặc gửi mảng dữ liệu dạng JSON. Cũng có thể gọi thẳng `forecast(...)` hoặc `handle_message(...)` từ Python.

## Chạy agent

```bash
python -m loadforecast.agent check   # kiểm tra Broker, Identity, Registry
python -m loadforecast.agent         # chạy agent (Ctrl+C để dừng)
```

Các bước đăng ký Registry, nơi để file secret, cách chạy Companion và cách xử lý JWT nằm trong [docs/AGENT.md](docs/AGENT.md).

## Cài đặt

Cần Python 3.11 trở lên. Mô hình chạy bằng CPU, không cần GPU.

```bash
pip install -r requirements.txt
```

## Dùng cho bên tích hợp

```python
from loadforecast import forecast

# history: ít nhất 720 giá trị phụ tải theo giờ, liên tục, sắp xếp từ cũ đến mới (đơn vị bất kỳ)
# last_timestamp: thời điểm của giá trị cuối cùng trong history
result = forecast(history, last_timestamp="2021-07-29 23:00")
```

Kết quả là một `dict`, có thể chuyển thẳng sang JSON:

```json
{
  "model": "TimeBase",
  "unit": "MW",
  "horizon_hours": 24,
  "history_end": "2021-07-29T23:00:00",
  "forecast": [
    {"step": 1, "timestamp": "2021-07-30T00:00:00", "load": 26918.967},
    {"step": 2, "timestamp": "2021-07-30T01:00:00", "load": 26007.074}
  ]
}
```

Mảng `forecast` luôn có đủ 24 phần tử; ví dụ trên chỉ hiện 2 phần tử đầu.

Một số điểm cần biết:
- Nếu `history` dài hơn 720 giá trị, mô hình chỉ dùng 720 giá trị cuối.
- Dự báo có cùng đơn vị và cùng mức với `history`, vì 720 giờ đầu vào được chuẩn hoá theo trung bình và độ lệch chuẩn của chính nó. `unit` trong kết quả chỉ là nhãn; có thể truyền `forecast(..., unit="kW")`.
- Hàm báo `ValueError` khi có ít hơn 720 giá trị, hoặc khi có giá trị NaN hay vô cực.
- Nếu không truyền `last_timestamp`, trường `timestamp` trong kết quả sẽ là `null`.
- Nên tạo một đối tượng `LoadForecaster.load()` rồi dùng lại cho mọi lần gọi. Hàm `forecast()` ở trên đã tự làm việc này.

Để dự báo 24 giờ ngay sau dòng cuối của một file CSV, chạy lệnh sau từ terminal:

```bash
python -m loadforecast --csv data/vn_load_nc.csv          # in JSON ra màn hình
python -m loadforecast --csv data/vn_load_nc.csv --out forecast.json
```

## Nhận tin nhắn qua Broker

Bên tích hợp đăng ký capability **`load_forecast`** trên Registry. Mỗi tin nhắn nhận từ Broker được chuyển cho hàm `handle_message`:

```python
from loadforecast import handle_message
response = handle_message(msg_payload)   # dict hoặc chuỗi JSON -> dict, không báo lỗi bằng exception
```

Người dùng gửi dữ liệu theo một trong ba cách:
- **File CSV hoặc Excel** nhúng trong tin nhắn (`file`). Agent tự tìm cột thời gian và cột phụ tải, tự nhận cách viết ngày kiểu ngày/tháng hay tháng/ngày, gộp dữ liệu 15 hoặc 30 phút thành theo giờ, và nội suy các khoảng trống ngắn.
- **Mảng `history`** dạng JSON.
- **Không gửi gì:** agent dự báo từ dữ liệu mẫu, đủ để chạy thử kết nối.

Dữ liệu lạ hoặc không giống phụ tải vẫn được dự báo, nhưng kết quả kèm `warnings`.

```bash
python -m loadforecast.handler --file examples/sample_load.xlsx    # thử gửi file Excel, không cần Broker
```

Định dạng yêu cầu và kết quả, mã lỗi và cảnh báo, khung vòng lặp Broker đều nằm trong [docs/PAYLOAD.md](docs/PAYLOAD.md).

## Giao diện web

```bash
python -m loadforecast.web        # mở http://127.0.0.1:8020
```

Trên trang web có thể:
- Kéo thả file CSV hoặc Excel, hoặc bấm **Dùng dữ liệu mẫu**.
- Xem biểu đồ 72 giờ cuối của dữ liệu đầu vào nối với 24 giờ dự báo, bảng 24 giờ, giờ cao điểm và thấp điểm, cùng các cảnh báo của agent.
- Tải kết quả về dạng CSV hoặc JSON.

Nếu giờ dự báo có trong `data/vn_load_nc.csv` thì trang vẽ thêm đường số liệu thật và tính MAPE. Ví dụ file mẫu `examples/sample_load.xlsx`, có link tải ngay trên trang, dự báo cho ngày 21/07/2021.

Trang gọi thẳng `handle_message` trong cùng tiến trình nên không cần Broker. Mặc định server chỉ nghe trên máy local; đổi cổng bằng `--port` hoặc biến `WEB_PORT`. Muốn mở trang là dự báo luôn từ dữ liệu mẫu thì vào `http://127.0.0.1:8020/#sample`. Tài liệu API ở `/api/docs`.

Giao diện theo thiết kế làm bằng Google Stitch, viết lại bằng HTML/CSS/JS thuần (không dùng Tailwind). Trang có giao diện sáng và tối, đổi bằng nút ở góc trên; lần đầu mở, trang theo cài đặt của máy. Chỉ có Chart.js và font chữ là tải từ Internet. Khi không có mạng, trang dùng font của máy và không vẽ biểu đồ, còn bảng số liệu vẫn hiện bình thường.

### Hỏi đáp

Nút **Hỏi đáp** trên header mở khung chat (hoặc vào thẳng `http://127.0.0.1:8020/#chat`). Có thể hỏi bằng tiếng Việt, ví dụ "Dự báo từ file của tôi", "Giờ nào cao điểm?", "Lúc 18 giờ là bao nhiêu?", "Sai số so với thực tế?", "WEAK_DAILY_PATTERN nghĩa là gì?". Khi chat chạy dự báo, biểu đồ và bảng bên cạnh cập nhật theo.

- **Có Gemini API key:** câu hỏi được gửi cho Gemini. Gemini gọi các hàm chạy trên máy mình: chạy dự báo, đọc kết quả gần nhất, giải thích mã lỗi hay cảnh báo, thông tin mô hình. Gemini chỉ nhận câu hỏi và các con số đã tóm tắt, **không nhận file dữ liệu**.
- **Không có key**, hoặc Gemini lỗi (hết lượt gọi, mất mạng, key sai): chat tự trả lời theo từ khoá và ghi rõ lý do.

Đặt key bằng một trong hai cách (key lấy ở Google AI Studio, không bao giờ commit):

```powershell
$env:GEMINI_API_KEY = "<key>"                 # chỉ trong cửa sổ PowerShell này
```

hoặc tạo file `.env` ở thư mục gốc repo (đã nằm trong `.gitignore`):

```
GEMINI_API_KEY=<key>
# GEMINI_MODEL=gemini-flash-latest              (mặc định: model Flash mới nhất)
# GEMINI_FALLBACK_MODEL=gemini-flash-lite-latest (dùng khi model chính quá tải; "none" để tắt)
```

Khi model chính báo quá tải (lỗi 5xx) hoặc quá 20 giây chưa trả lời, chat chuyển sang model dự phòng và bỏ qua model chính trong 2 phút.

Kiểm tra key và xem các model dùng được: `python -m loadforecast.web.chat --check`.

## Dữ liệu

Mô hình được train trên `data/vn_load_nc.csv`:
- Phụ tải theo giờ, cột `load`, đơn vị MW, từ 01/01/2021 đến 29/07/2021 (5040 giờ).
- File có thêm các cột thời tiết như `temp`. Mô hình **không dùng** các cột này, vì TimeBase gốc chỉ dùng chuỗi phụ tải.

Dữ liệu được chia theo thời gian với tỷ lệ 7:1:2, giống paper. Các khoảng dưới đây là những giờ mô hình phải dự báo trong mỗi tập:

| Tập | Khoảng thời gian | Số cửa sổ |
|---|---|---|
| Train | 31/01 – 27/05/2021 | 2785 |
| Validation | 28/05 – 17/06/2021 | 481 |
| Test | 18/06 – 29/07/2021 | 985 |

## Mô hình

Mô hình theo paper và code gốc ([hqh0728/TimeBase](https://github.com/hqh0728/TimeBase), giấy phép MIT, xem `licenses/TimeBase-LICENSE`):

- **Đầu vào:** 720 giờ gần nhất (30 ngày). Chuỗi này được cắt thành 30 đoạn, mỗi đoạn dài 24 giờ.
- **Chuẩn hoá theo chu kỳ:** trừ đi giá trị trung bình của từng giờ trong ngày, tính trên 30 ngày đầu vào. Đây là cài đặt mặc định `use_period_norm=1` của code gốc.
- **Lớp 1 (BasisExtract):** một lớp tuyến tính trích ra R = 6 thành phần cơ sở từ 30 đoạn.
- **Lớp 2 (SegmentForecast):** một lớp tuyến tính ghép các thành phần cơ sở thành đoạn 24 giờ tiếp theo.
- **Hàm loss:** MSE cộng với λ nhân ràng buộc trực giao (Eq. 5–7 trong paper).
- **Số tham số:** 193, khớp công thức (8) trong paper.

Cách huấn luyện theo paper (Phụ lục C.1):
- Optimizer Adam, tối đa 30 epoch.
- Giữ nguyên learning rate trong 3 epoch đầu, sau đó nhân với 0.8 sau mỗi epoch.
- Dừng sớm nếu 5 epoch liên tiếp không cải thiện trên tập validation.
- Thử 36 tổ hợp: λ ∈ {0, 0.04, …, 0.2} và learning rate ∈ {0.01, …, 0.5}. Chọn tổ hợp có MSE trên validation thấp nhất. Tổ hợp tốt nhất là **λ = 0.16, learning rate = 0.05**.

## Kết quả trên tập test

Đánh giá trên 985 cửa sổ dự báo 24 giờ, đích dự báo từ 18/06 đến 29/07/2021:

| Mô hình | MAE (MW) | RMSE (MW) | MAPE |
|---|---|---|---|
| **TimeBase** (cách agent dự báo thật) | **1050** | **1429** | **3.33%** |
| TimeBase, chuẩn hoá theo tập train như paper | 1054 | 1434 | 3.34% |
| Giờ này hôm qua | 1634 | 2370 | 5.12% |
| Giờ này tuần trước | 2615 | 3285 | 8.27% |

Mô hình được train đúng như paper: dữ liệu chuẩn hoá theo trung bình và độ lệch chuẩn của tập train. Khi dự báo thật, mỗi đoạn 720 giờ đầu vào được chuẩn hoá theo chính nó. Trên dữ liệu VN hai cách cho kết quả gần như nhau (dòng 1 và 2). Nhưng với phụ tải ở mức khác thì cách thứ hai tốt hơn rõ. Bảng dưới là thử trên 20% cuối của các bộ dữ liệu khác, không train lại:

| Dữ liệu | Chuẩn hoá theo tập train VN | Chuẩn hoá theo đầu vào (đang dùng) | Giờ này hôm qua |
|---|---|---|---|
| Panama, phụ tải khoảng 1.200 MW | 7.8% | **4.5%** | 6.0% |
| Hà Nội, phụ tải khoảng 2.700 MW | 11.1% | **10.2%** | 10.5% |
| Panama, nhiệt độ (không phải phụ tải) | 289% | 1.6% | 1.5% |

Với nơi khác, nếu có từ vài tháng dữ liệu trở lên thì nên train lại mô hình trên dữ liệu đó để chính xác hơn.

Chi tiết đầy đủ, kể cả sai số theo từng giờ dự báo, nằm trong `artifacts/timebase_vn_load.json`.

**Hạn chế:** dữ liệu chỉ có 7 tháng đầu năm 2021. Mô hình chưa thấy mùa thu, mùa đông, dịp Tết hay các thay đổi phụ tải sau năm 2021. Khi có dữ liệu mới thì nên train lại.

## Train lại và đánh giá

```bash
python -m loadforecast.train --csv data/vn_load_nc.csv --out artifacts/timebase_vn_load.pt   # khoảng 20 giây trên CPU
python -m loadforecast.evaluate --csv data/vn_load_nc.csv
python -m pytest
```

Với dữ liệu mới để train:
- File cần có một cột thời gian và một cột phụ tải theo giờ, không thiếu giờ nào.
- Nếu tên cột khác mặc định, truyền thêm `--time-col` và `--value-col`.

## Cấu trúc

```
loadforecast/
  model.py      TimeBase + orthogonal loss
  data.py       đọc CSV, kiểm tra liên tục theo giờ, chia 7:1:2, chuẩn hoá
  train.py      train + grid search, lưu artifact
  evaluate.py   MAE / RMSE / MAPE, so với baseline đơn giản
  predictor.py  LoadForecaster, forecast(): API cho bên tích hợp
  handler.py    handle_message(): xử lý payload load_forecast từ Broker
  tabular.py    đọc file CSV/Excel người dùng gửi: tìm cột, chuẩn về theo giờ, cảnh báo
  agent/        chạy agent trên hạ tầng: config, auth (JWT), broker, runner (vòng lặp), health, registry
  web/          giao diện web (FastAPI + HTML/Chart.js): app.py, static/
artifacts/      mô hình đã train (.pt) + metadata và kết quả (.json)
data/           vn_load_nc.csv
docs/           PAYLOAD.md: định dạng tin nhắn; AGENT.md: chạy agent, Registry, Identity, Broker
secrets/        (không commit) file .identity-secret, .credential, .json tải từ Registry Dashboard
examples/       các file yêu cầu mẫu + sample_load.xlsx
tests/          pytest
```
