# STAGE 6.8.1 – BÁO CÁO ĐIỀU TRA & KHẮC PHỤC LỖI TEST CÔ LẬP

- **Repository:** `https://github.com/LeChiHai0211/Chat-bot-hehe.git`
- **Commit mốc tích hợp giữ nguyên:** `dbc368f6c7eb68d7298a02b9aef4d0b5833b0a62`

## 1. Nguyên nhân gốc
1. Trong `app/main.py` (dòng 308), router `/webhook` chỉ được đăng ký khi `resolved_settings.enable_messenger` là `True` (mặc định trong `app/config.py` là `False`).
2. Trong `app/config.py` (dòng 92), trường xác minh webhook có tên là `verify_token` (không phải `messenger_verify_token`). Do `Settings` dùng `extra="ignore"`, tham số `messenger_verify_token` trong test bị bỏ qua.
3. Trong `tests/evaluation/test_stage6_evaluation_and_e2e.py`, `_build_isolated_stack` không truyền `enable_messenger=True` và truyền nhầm `messenger_verify_token`.

## 2. Vì sao lỗi chỉ xuất hiện khi thiếu `.env`?
- Ở thư mục gốc có `.env`, Pydantic `BaseSettings` tự đọc `ENABLE_MESSENGER=true` và `VERIFY_TOKEN=...` từ `.env`, nên `/webhook` vẫn được mount dù test quên cấu hình.
- Ở worktree cô lập không có `.env`, `enable_messenger` rơi về mặc định `False`, dẫn đến route `/webhook` không được đăng ký và trả về `404 Not Found`.

## 3. File đã sửa & bảo vệ bảo mật HMAC
- **File sửa:** [test_stage6_evaluation_and_e2e.py](file:///c:/chat-bot-DT/tests/evaluation/test_stage6_evaluation_and_e2e.py) (`_env_file=None`, `enable_messenger=True`, `verify_token="dummy-verify-token"`, bổ sung kiểm tra `GET /webhook` hợp lệ `200` / sai token `403`, giữ nguyên kiểm tra `POST /webhook` HMAC sai `403` / HMAC đúng `200`).
- Không thay đổi code production (`app/config.py`, `app/main.py`), không vô hiệu hóa HMAC, không phụ thuộc `.env`.

## 4. Kết quả kiểm thử (trong worktree cô lập không có `.env`)
- **Trước khi sửa:** `106 passed, 1 failed, 1 warning` (`404` trên `/webhook`).
- **Sau khi sửa (`test_stage6_evaluation_and_e2e.py`):** **`6 passed, 1 warning in 7.63s`**.
- **Sau khi sửa (full `pytest -q` trong worktree không có `.env`):** **`107 passed, 1 warning in 52.82s`**.

## 5. Trạng thái Git
- Commit mốc `dbc368f` và `backup/pre-stage6-8-lehai0211` được giữ nguyên.
- Chưa commit, chưa push, không chạm `hehe/main` hay `origin`.
