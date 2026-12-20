# NHẬT KÝ SỬA LỖI (BUG FIX CHANGELOG) — DT FOOD CHATBOT

- **Nhánh:** `lehai0211` (base `2e87352`)
- **Ngày hoàn tất:** 2026-12-20
- **Chưa push lên remote** theo đúng quy trình kiểm soát.

---

## A. Danh sách lỗi đã sửa & tính năng mới

| Mã | Mức độ | Mô tả & Nguyên nhân | File đã sửa | Giải pháp | Kiểm thử chứng minh | Commit |
|---|---|---|---|---|---|---|
| **BUG-01** | CRITICAL | AI vẫn trả lời khi `handoff_requests.status == 'accepted'`; không có cơ chế fencing giữa lúc LLM đang sinh phản hồi. | `app/db_migrations.py`, `app/schemas.py`, `app/services/consultation/handoff_service.py`, `app/services/chat_service.py`, `app/services/queue/dispatcher.py`, `tests/unit/test_stage1_foundation.py` | Thêm migration `007_handoff_takeover_and_events` (cột `accepted_by`, `accepted_at`, `closed_by`, `closed_at`, `close_reason` + bảng `handoff_events`). Kiểm tra `get_active_handoff` trước khi gọi LLM **và** fencing re-check trước khi lưu/gửi reply AI; `MessengerDispatcher` bỏ qua `send_text` khi `handoff_taken_over=True`. | `tests/integration/test_handoff_takeover_and_api.py` (`10 passed` cùng `test_stage5_handoff`, `test_stage1_foundation`) | `77d7019` |
| **API Handoff** | Feature | Chưa có endpoint REST quản lý tiếp nhận, đóng và gửi tin nhắn nhân viên (`role='staff'`). | `app/routers/ops.py` | Bổ sung `GET /v1/handoffs`, `GET /v1/handoffs/{id}`, `POST /v1/handoffs/{id}/accept` (atomic `409 Conflict` nếu đã nhận), `POST /v1/handoffs/{id}/close`, `POST /v1/handoffs/{id}/messages` (`role='staff'`, yêu cầu `accepted`). Toàn bộ dùng `require_team_auth` và cô lập theo `team_id`. | `tests/integration/test_handoff_takeover_and_api.py` (`3 passed`) | `1de464d` |
| **BUG-02** | HIGH | `"Số điện thoại 0978451236."` bị lưu nhầm thành `customer_name="Số điện thoại"`; `"Địa chỉ giao hàng ..."` giữ nguyên nhãn trường; `"Cho tôi 2 thố..."` không cập nhật đơn nháp. | `app/services/chat_service.py` | Loại bỏ nhãn trường (`số điện thoại`, `địa chỉ giao hàng`, `tên tôi là`, `họ tên`) khỏi `customer_name`/`address`; chặn gán nhãn vào tên khách; bổ sung nhận diện `"cho tôi <SL>"`, `"tôi lấy"`, `"mình đặt"`, `"lấy giúp tôi"`, `"thêm cho tôi"`, `"tôi muốn mua"`, `"tên tôi là"`. | `tests/integration/test_order_extraction_tc05.py` (`1 passed`, xác nhận 2 lần chỉ tạo 1 đơn) | `04af82e` |
| **BUG-05** | HIGH | Khi cả Agent và fallback Direct RAG văng exception, `chat_messages` mất tin nhắn khách (`msg_count=0`). | `app/services/chat_service.py` | Lưu an toàn cả tin nhắn `user` và fallback `assistant` trong nhánh `except Exception` (bọc `try/except` riêng để không crash khi DB lỗi). | `tests/integration/test_llm_failure_history.py` (`1 passed`) | `176784c` |
| **BUG-03** | HIGH | `ResponseGuardrail` chưa chặn khẳng định chữa bệnh (`"chữa khỏi ung thư"`, `"điều trị tiểu đường"`, `"thay thế thuốc"`). | `app/services/consultation/response_guardrail.py` | Bổ sung rule `MEDICAL_CLAIM_FORBIDDEN` (chuẩn hóa dấu/khoảng trắng, bỏ qua câu phủ định hợp lệ) và fallback khuyến nghị hỏi bác sĩ/chuyên gia y tế. | `tests/unit/test_medical_guardrail.py`, `tests/evaluation/test_stage6_3_guardrail.py` (`10 passed`) | `0cec00a` |
| **BUG-04** | HIGH | Câu lạc đề xóa `selected_product_id` và đẩy mất `DT-YT800` khỏi `mentioned_products` (giới hạn 5); từ mô tả yếu làm khớp nhầm `Okinawa — Rong nho`. | `app/services/consultation/context_manager.py`, `app/services/consultation/product_understanding.py`, `app/services/chat_service.py` | Ghim `selected_product_id` ở đầu `mentioned_products` (mở rộng giới hạn 8); lọc stopwords & nâng ngưỡng `desc_tokens` (`d_ratio >= 0.35`, `>= 2` từ); không ghi đè `selected_product_id` khi `not_found_in_verified_catalog` hoặc chỉ khớp `desc_tokens`. | `tests/integration/test_context_retention_offtopic.py`, `test_stage3_conversation_context.py`, `test_stage2_product_understanding.py` (`5 passed`) | `2e6b71f` |
| **BUG-06, BUG-07, TC14** | MEDIUM / Feature | Nhiều yêu cầu gặp nhân viên liên tiếp tạo trùng bản ghi `HO-...`; prompt thiếu trạng thái `pending_agent`; chưa xử lý khách hủy/giữ yêu cầu chờ nhân viên. | `app/services/escalation_service.py`, `app/services/chat_service.py` | Bổ sung `reuse_open_pending=True` trong `BEGIN IMMEDIATE` khi tạo handoff từ `ChatService`; mở rộng `_DIRECT_HUMAN_REQUEST_PHRASES` (`"kết nối tôi với nhân viên"`, ...); tiêm block `# TRẠNG THÁI CHỜ NHÂN VIÊN` với mã `HO-...` thật; bổ sung `detect_handoff_cancel_request`, `detect_handoff_keep_waiting`, `detect_ambiguous_handoff_cancel` (hỏi lại khi mơ hồ, không xóa `OrderDraft`). | `tests/integration/test_handoff_dedup_prompt_cancel.py`, `test_handoff_takeover_and_api.py`, `test_stage5_handoff.py`, `test_escalation.py` (`25 passed`) | `2e9b2e0` |

---

## B. Các mục đánh giá giữ nguyên / chưa triển khai

- **TC06 (Giỏ hàng nhiều sản phẩm `items[]`):** Đánh dấu **`NOT IMPLEMENTED`**. Cần thống nhất yêu cầu nghiệp vụ chi tiết về khuyến mãi đa dòng, migration `order_items`, và đồng bộ cấu trúc cột Google Sheets trước khi mở rộng schema.
- **TC18 (Late Arrival `m_late` xếp trước `m_0`):** Hành vi **có chủ đích** — `messenger_queue` sắp xếp FIFO theo `(meta_timestamp, id)` nên tin nhắn có timestamp cũ hơn nếu tới trước khi batch được dispatch sẽ được xếp trước đúng thứ tự thời gian thực của người gửi.
- **TC17 (Rate Limit `120 req/min/team`):** Hoạt động đúng cấu hình `team_rate_limit_per_minute = 120` trong `app/config.py`; không tăng giới hạn mặc định chỉ để vượt bài test 100 người dùng liên tiếp.

---

## C. Lịch sử commit trên nhánh `lehai0211`

| Commit | Nội dung tiếng Việt | Các file chính | Kết quả test |
|---|---|---|---|
| `77d7019` | `fix: Ngăn chatbot trả lời khi nhân viên đã tiếp nhận hội thoại` | `app/db_migrations.py`, `app/schemas.py`, `handoff_service.py`, `chat_service.py`, `dispatcher.py` | `10 passed` |
| `1de464d` | `feat: Bổ sung API quản lý tiếp nhận và kết thúc yêu cầu hỗ trợ` | `app/routers/ops.py`, `test_handoff_takeover_and_api.py` | `3 passed` |
| `04af82e` | `fix: Sửa lỗi trích xuất tên khách hàng, địa chỉ và ý định đặt đơn` | `app/services/chat_service.py`, `test_order_extraction_tc05.py` | `1 passed` |
| `176784c` | `fix: Lưu lịch sử hội thoại khi mô hình AI gặp lỗi` | `app/services/chat_service.py`, `test_llm_failure_history.py` | `1 passed` |
| `0cec00a` | `fix: Bổ sung kiểm tra tuyên bố chữa bệnh trong bộ lọc phản hồi` | `response_guardrail.py`, `test_medical_guardrail.py` | `10 passed` |
| `2e6b71f` | `fix: Giữ ngữ cảnh sản phẩm khi khách chuyển chủ đề lạc đề` | `context_manager.py`, `product_understanding.py`, `chat_service.py`, `test_context_retention_offtopic.py` | `5 passed` |
| `2e9b2e0` | `fix: Chống tạo trùng yêu cầu hỗ trợ, tiêm trạng thái chờ và hỗ trợ hủy chờ nhân viên` | `escalation_service.py`, `chat_service.py`, `test_handoff_dedup_prompt_cancel.py` | `25 passed` |

*(Ghi chú: 4 file `decision_engine.py`, `promotion_engine.py`, `test_master_audit_fencing_and_e2e.py`, `test_promotion_price_and_draft.py` thuộc bản sửa tính ngược khuyến mãi `DT-YT800` có sẵn trước đợt kiểm toán nên được giữ nguyên trạng thái uncommitted riêng biệt; `docker-compose.override.yml` và `uv` không đưa vào Git).*
