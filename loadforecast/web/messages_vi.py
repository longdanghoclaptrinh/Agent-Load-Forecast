"""Vietnamese explanations of the agent's error and warning codes (web page and chat).

The agent's own `message` stays in English (it is part of the Broker payload); these
are hints for people using the web UI.
"""

ERRORS = {
    "INVALID_JSON": "Yêu cầu gửi lên không phải JSON hợp lệ.",
    "INVALID_REQUEST": "Yêu cầu chưa đúng định dạng. Kiểm tra lại file và các ô trong Tuỳ chọn.",
    "FILE_TOO_LARGE": "File lớn hơn 5 MB. Chỉ cần gửi khoảng 30–40 ngày dữ liệu cuối.",
    "UNSUPPORTED_FILE": "Chỉ nhận file .csv hoặc .xlsx. File .xls đời cũ cần lưu lại thành .xlsx.",
    "INVALID_FILE": "Không đọc được file, hoặc file không có dòng dữ liệu nào.",
    "COLUMN_NOT_FOUND": "Không tìm thấy cột thời gian hoặc cột phụ tải. Kiểm tra tên cột trong Tuỳ chọn.",
    "AMBIGUOUS_COLUMN": "File có nhiều cột số. Hãy ghi tên cột phụ tải trong Tuỳ chọn.",
    "UNSUPPORTED_FREQUENCY": "Dữ liệu phải theo giờ hoặc dày hơn (5, 10, 15, 30 phút). Dữ liệu theo ngày chưa dùng được.",
    "INSUFFICIENT_HISTORY": "Cần ít nhất 30 ngày dữ liệu theo giờ, liên tục đến dòng cuối.",
    "INVALID_VALUES": "Có giá trị không phải số, hoặc khoảng trống dài hơn 3 giờ liên tiếp trong 30 ngày cuối.",
    "INTERNAL_ERROR": "Lỗi phía agent. Thử lại; nếu vẫn lỗi, xem log của server.",
}

WARNINGS = {
    "SAMPLE_DATA": "Không có dữ liệu gửi lên nên agent dự báo từ dữ liệu mẫu (phụ tải VN năm 2021).",
    "COLUMN_NAME_NOT_LOAD": "Tên cột không giống phụ tải. Mô hình chỉ được kiểm chứng với dữ liệu phụ tải điện.",
    "MULTIPLE_LOAD_COLUMNS": "Có nhiều cột giống phụ tải; agent dùng cột đầu tiên. Ghi tên cột trong Tuỳ chọn để chọn cột khác.",
    "NEGATIVE_VALUES": "Có giá trị âm, trong khi phụ tải điện thường dương.",
    "CONSTANT_SERIES": "Mọi giá trị bằng nhau nên dự báo là một đường phẳng.",
    "WEAK_DAILY_PATTERN": "Dữ liệu không lặp lại rõ theo ngày (tự tương quan trễ 24 giờ < 0,3). TimeBase dựa vào chu kỳ ngày nên dự báo có thể kém.",
    "RESAMPLED_TO_HOURLY": "Dữ liệu dày hơn 1 giờ đã được lấy trung bình thành dữ liệu theo giờ.",
    "DUPLICATE_TIMESTAMPS_AVERAGED": "Có mốc giờ bị trùng; agent đã lấy trung bình các giá trị trùng.",
    "FILLED_GAPS": "Có giờ bị thiếu hoặc không phải số; agent đã nội suy (tối đa 3 giờ liên tiếp).",
}


def hint(code: str | None) -> str | None:
    return ERRORS.get(code) or WARNINGS.get(code) if code else None


def add_hints(response: dict) -> dict:
    """Add a Vietnamese `hint` to the error and to each warning of a response (in place)."""
    err = response.get("error")
    if isinstance(err, dict) and hint(err.get("code")):
        err["hint"] = hint(err["code"])
    for w in response.get("warnings") or []:
        if hint(w.get("code")):
            w["hint"] = hint(w["code"])
    return response
