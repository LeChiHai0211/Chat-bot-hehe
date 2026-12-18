# STAGE 6.4 – FINAL INTEGRATION & RELEASE CANDIDATE AUDIT

- **Nhánh đánh giá:** `feat/customer-consultation-optimization` (baseline `1ca4054`, 11 commits từ `lehai0211` `6e84b9d`)
- **Kết luận Release Candidate:** **ĐỦ ĐIỀU KIỆN CHUẨN BỊ MERGE (`READY_FOR_MERGE_PENDING_LIVE_SMOKE_TEST`)** trên phạm vi kiểm thử tự động offline/mock; cần chạy smoke test ngắn với Groq API thật & Messenger webhook sandbox trước khi bật production.

## 1. Kiến trúc tổng thể
- **Luồng dữ liệu Stage 1–6.3:** `Messenger Webhook (HMAC)` → `MessengerQueueStore` (SQLite dedup `(team_id, mid)`, debounce/watermark) → `MessengerDispatcher` → `ChatService.chat()` → `ProductUnderstandingService` → `ConversationContextManager` → `KnowledgeCatalogService` + `RAGService` → `ResponseDecisionEngine` → `HandoffService` (nếu `HANDOFF`) / `LLMRouter` → `ResponseGuardrail` (6 lớp kiểm tra cuối) → `Messenger Graph API`.
- **Dependency Injection:** Toàn bộ dịch vụ được khởi tạo tập trung trong `lifespan()` của [main.py](file:///c:/chat-bot-DT/app/main.py) và truyền qua constructor của `ChatService`, bảo đảm tách biệt theo `team_id` và tương thích test isolation.

## 2. Các rủi ro phát hiện
1. **Chưa chạy live smoke test với Groq API thật & Facebook Graph API thật trong sandbox Stage 6.4:** Tỷ lệ 429 TPD/TPM thực tế và độ trễ mạng thật cần được kiểm chứng khi chạy live với quota sẵn có.
2. **DeprecationWarning từ `langchain-community`:** `app/services/rag_service.py:22` phát sinh 1 cảnh báo `DeprecationWarning` do gói `langchain-community` đang ở trạng thái sunset (chưa gây lỗi runtime, có thể nâng cấp sang `langchain-huggingface`/`langchain-community` thay thế ở chu kỳ bảo trì sau).
3. **3 xung đột dữ liệu `pending_verification` vẫn giữ nguyên theo yêu cầu:** `legal_entity_name`, barcode `DT-YT800`, và CTKM `DT-YS70` cần nhân viên DT Food xác nhận dữ liệu gốc trước khi đánh dấu `verified`.

## 3. Các lỗi đã sửa (qua Stage 6.1 – 6.3)
- Khắc phục nhận diện `"Yến tươi thố 800g"` (`DT-YT800`) không bị lẫn với `"yến tươi thô"`, tách khớp trực tiếp `name`/`alias` khỏi `description` cho `"Rong nho"` (`DT-RN100`), sửa `"như"` kích hoạt nhầm `"hu "` và hỗ trợ `túi/gói`.
- Chuẩn hóa lọc `verification_status = 'verified'` và ngày hiệu lực `valid_from`/`valid_to` cho cả `price_rules` và `promotions`, loại bỏ FAQ thiếu ngày hiệu lực.
- Triển khai `ResponseGuardrail` 6 lớp ([response_guardrail.py](file:///c:/chat-bot-DT/app/services/consultation/response_guardrail.py)) khắc phục toàn bộ 6 lỗ hổng adversarial phát hiện ở Stage 6.2 (`40/40` adversarial cases bị chặn, `8/8` positive cases được giữ).

## 4. Các lỗi chưa sửa / Giới hạn hiện tại
- Chưa phát hiện lỗi Critical/High mở trong mã nguồn offline.
- Các điểm ngoài phạm vi Stage 6.4 giữ nguyên: `langchain-community` deprecation warning và 3 xung đột `pending_verification`.

## 5. Kết quả kiểm tra Bảo mật
- **PASS (trên test & code audit):**
  - Xác minh HMAC Messenger trên raw request body (`403` khi chữ ký sai).
  - API key lưu hash SHA-256, rate limit theo team, giới hạn kích thước request.
  - Cô lập dữ liệu theo `team_id` trên catalog, context, queue, handoff, orders, semantic cache.
  - Che secrets/PII trong log (`install_log_masking()`); `.env` và `credentials.json` không nằm trong Git history của nhánh.
  - Không trả stack trace hay dữ liệu nội bộ cho khách hàng khi LLM/DB gặp sự cố.

## 6. Kết quả Migration & Recovery (trên SQLite & FAISS tạm)
- **Migrations `001`–`004` (`20` bảng):** Khởi tạo từ DB trống thành công; chạy lại `run_migrations()` hoàn toàn idempotent.
- **Queue & Handoff Recovery:** Đã xác minh trên SQLite tạm: worker claim batch → hết hạn lease (`lease_seconds=0.1`) → `recover_expired_leases()` thu hồi về `retry` → worker khác claim và hoàn tất không mất/trùng message; `HandoffService` chống trùng theo từng `mid` qua `tool_executions`.
- **Backup & Restore:** Đã kiểm chứng đồng bộ SQLite + FAISS qua [test_backup_restore.py](file:///c:/chat-bot-DT/tests/integration/test_backup_restore.py).

## 7. Kết quả Full Regression
- Lệnh chạy: `& "c:\chat-bot-DT\.venv\Scripts\pytest.exe" -q`
- Kết quả: **`104 passed, 1 warning in 76.52s`** (bao gồm toàn bộ unit tests, integration tests Stage 3–5, backup/restore, queue concurrency, order outbox, semantic cache, LLM router, Stage 6 evaluation, Stage 6.1 remediation, Stage 6.2 readiness, Stage 6.3 40-case guardrail).

## 8. Những phần chưa được kiểm thử trên môi trường thật (`NOT VERIFIED`)
- Gọi trực tiếp Groq LLM API thật (`qwen/qwen3.8-27b`) với câu hỏi thực tế.
- Gửi/nhận webhook thật qua ngrok tới Facebook Messenger Graph API thật.
- Ghi đơn hàng thật lên Google Sheets thật.

## 9. Hướng dẫn triển khai (Local / Single-Server)
1. Thiết lập `.env` hợp lệ (`GROQ_API_KEY`, `PAGE_ACCESS_TOKEN`, `MESSENGER_APP_SECRET`, `MESSENGER_VERIFY_TOKEN`, `APP_API_KEYS`) — không commit `.env` hoặc `credentials.json`.
2. Kiểm tra sao lưu trước khi chạy: `storage/chatbot.db` và `storage/faiss/`.
3. Khởi động ứng dụng: `uv run uvicorn app.main:app --port 8000` (local dev có thể thêm `--reload`).
4. Kiểm tra `/health` và gửi 1–2 tin nhắn thử nghiệm kiểm tra phản hồi & log trước khi mở lưu lượng chính thức.

## 10. Hướng dẫn Rollback
- **Rollback mã nguồn:** Nếu cần quay lại trước Stage 1–6.4, giữ nguyên nhánh `lehai0211` (`6e84b9d`) hoặc tạo nhánh/revert commit trên `feat/customer-consultation-optimization` (`git checkout lehai0211` hoặc `git revert <commit>`).
- **Rollback dữ liệu:** Khôi phục cặp bản sao lưu nhất quán SQLite + FAISS từ `storage/backups/` qua `BackupService` trước khi khởi động lại dịch vụ.

## 11. Commit & Trạng thái Git
- **Nhánh hiện tại:** `feat/customer-consultation-optimization`
- **Các commit Stage 1–6.3:** `4cdfde3`..`1ca4054` (11 commits), kèm commit Stage 6.4 audit reports.
- **File báo cáo xuất ra:** [stage6_4_release_candidate_audit.md](file:///c:/chat-bot-DT/reports/stage6_4_release_candidate_audit.md) và [stage6_4_release_checklist.json](file:///c:/chat-bot-DT/reports/stage6_4_release_checklist.json).
