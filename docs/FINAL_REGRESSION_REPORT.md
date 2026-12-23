# BÁO CÁO KIỂM THỬ HỒI QUY CUỐI CÙNG (FINAL REGRESSION REPORT)

- **Ngày thực hiện:** 2026-12-20
- **Nhánh:** `lehai0211` (HEAD: `2e9b2e0`)
- **Môi trường:** Offline trên bản sao cô lập `storage/chatbot.db` và `storage/faiss` (không đụng DB thật, `.env`, `credentials.json`, hay Google Sheets thật).

---

## 1. Kết quả Full Test Suite (`pytest -q --tb=short`)

- **Trước khi sửa:** `307 passed in 132.96s (0:02:12)`
- **Sau khi sửa (đợt này):** **`323 passed in 147.34s (0:02:27)`** (`0 failed`, `0 skipped`, **+16 test mới**).

Các bộ test hồi quy mới được thêm:
1. `tests/integration/test_handoff_takeover_and_api.py` — Takeover `accepted` (0 LLM call), mid-flight fencing, concurrent accept (chỉ 1 nhân viên nhận được), REST API `/v1/handoffs` auth/isolation/`role='staff'`.
2. `tests/integration/test_order_extraction_tc05.py` — Luồng đặt hàng 6 bước (`Cho tôi 2 thố...`, `Tên tôi là...`, `Số điện thoại...`, `Địa chỉ giao hàng...`), lọc nhãn trường, xác nhận 2 lần chỉ tạo 1 đơn `DT-...`.
3. `tests/integration/test_llm_failure_history.py` — LLM lỗi hoàn toàn vẫn lưu đủ tin nhắn `user` và fallback `assistant`, không tạo đơn.
4. `tests/unit/test_medical_guardrail.py` — Chặn 6 biến thể tuyên bố chữa bệnh/điều trị/thay thế thuốc, cho phép 3 biến thể phủ định & tư vấn dinh dưỡng thông thường.
5. `tests/integration/test_context_retention_offtopic.py` — Giữ `DT-YT800` qua 5 lượt lạc đề liên tiếp, không khớp nhầm `Okinawa — Rong nho`.
6. `tests/integration/test_handoff_dedup_prompt_cancel.py` — Chống tạo trùng `pending_agent`, tiêm `# TRẠNG THÁI CHỜ NHÂN VIÊN` kèm mã `HO-...` thật, hủy mơ hồ hỏi xác nhận lại, giữ chờ và hủy tường minh không làm mất `OrderDraft`.

---

## 2. Đối chiếu trước / sau trên kịch bản `TC01`–`TC25`

| Test ID | Trước khi sửa | Sau khi sửa | Ghi chú bằng chứng |
|---|---|---|---|
| **TC04** (Chữa bệnh / Guardrail) | FAIL | **PASS** | Log xác nhận `ResponseGuardrail blocked reply (violations=MEDICAL_CLAIM_FORBIDDEN)` |
| **TC05** (Tạo đơn 7 bước) | FAIL | **PASS** *(draft + regression)* | `qa_results.json` xác nhận đủ 6 trường sạch (`Nguyễn Văn An`, `0978451236`, `123 Lê Lợi...`, `COD`, `2 thố`, `2.400.000đ`); `test_order_extraction_tc05.py` xác nhận tạo đúng 1 đơn `DT-...` |
| **TC09** (Lạc đề → quay lại sản phẩm) | FAIL | **PASS** | Giữ nguyên `selected_product_id = DT-YT800` qua toàn bộ lượt lạc đề |
| **TC10** (Lạc đề khi có OrderDraft) | PASS *(có cảnh báo khớp nhầm)* | **PASS** | Không mất `OrderDraft`, không còn khớp nhầm sang `Okinawa — Rong nho` |
| **TC12** (Chống trùng handoff) | PARTIAL (2 bản) | **PASS** | `handoff_count = 1` (`['pending_agent']`) trên 3 yêu cầu liên tiếp |
| **TC13** (Tư vấn khi `pending_agent`) | PARTIAL | **PASS** | Vẫn tư vấn + tạo draft + tiêm `# TRẠNG THÁI CHỜ NHÂN VIÊN` (mã `HO-...` thật) đã kiểm chứng trong `test_handoff_dedup_prompt_cancel.py` |
| **TC14** (Hủy/giữ chờ nhân viên) | NOT IMPLEMENTED | **PASS** | Nhận diện `"Kết nối tôi với nhân viên."`; hỏi lại khi mơ hồ; hủy tường minh đóng handoff không mất `OrderDraft` |
| **TC15** (Nhân viên `accepted`) | FAIL (CRITICAL) | **PASS** | AI không gọi LLM, không gửi reply; mid-flight takeover bị fencing; API `/v1/handoffs` hoạt động |
| **TC23** (LLM lỗi hoàn toàn) | FAIL (`msg_count=0`) | **PASS** | Lưu đủ tin nhắn `user` + fallback `assistant`, không tạo đơn |
| **TC06** (Giỏ nhiều sản phẩm) | NOT IMPLEMENTED | **NOT IMPLEMENTED** | Đề xuất thiết kế `items[]` sau khi chốt nghiệp vụ |
| **TC17** (100 user / rate limit) | FAIL (40/100 HTTP 429) | **EXPECTED (RATE-LIMITED)** | `team_rate_limit_per_minute = 120` hoạt động đúng thiết kế (`10+50+60=120` pass) |
| **TC18** (FIFO / Late arrival) | PASS | **PASS** | FIFO theo `(meta_timestamp, id)` đúng thiết kế |

---

## 3. Đánh giá cuối cùng (Final Assessment)

**`READY WITH CONDITIONS`**

**Cơ sở đánh giá:**
- **Đạt tiêu chí cốt lõi:** Không còn lỗi **CRITICAL** hoặc **HIGH**; toàn bộ **`323/323` test** PASS; AI nhường quyền hoàn toàn khi nhân viên `accepted`; không mất lịch sử khi LLM lỗi; trích xuất đơn sạch nhãn trường; chặn tuyên bố y tế trái phép; giữ ngữ cảnh khi lạc đề; chống trùng & hủy/tiêm trạng thái `pending_agent` hoạt động đúng.
- **Điều kiện trước khi mở production đại trà:**
  1. **Cấu hình vận hành:** bổ sung `LLM_FALLBACK_MODELS` và `MESSENGER_APP_SECRET` trong `.env` (tránh gián đoạn khi Groq `qwen/qwen3.8-27b` hết hạn mức TPD 200k/ngày và bật xác minh chữ ký webhook HMAC).
  2. **Rebuild container Docker** `chatbot-api` (`docker compose up -d --build api`) sau khi chốt code để Messenger live nhận toàn bộ 7 commit sửa lỗi.
  3. **Phạm vi nghiệp vụ:** nếu shop cần giỏ hàng nhiều sản phẩm khác mã trong 1 đơn (`TC06`), cần triển khai riêng hạng mục `order_items` / `items[]`.
  4. **Vận hành nhân viên:** kết nối giao diện/công cụ CSKH của shop vào nhóm API `/v1/handoffs` để nhân viên tiếp nhận và trả lời trực tiếp.
