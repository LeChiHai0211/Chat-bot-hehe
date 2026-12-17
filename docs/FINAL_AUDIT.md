# FINAL AUDIT REPORT — Nhánh `feat/enterprise-optimization` (`acce414`)

**Ngày kiểm toán:** 2026-12-16  
**Phạm vi:** Rà soát toàn diện Git, Source Code, Security, Data Integrity, Tests và Production Readiness trên nhánh `feat/enterprise-optimization` (commit `acce414`) so với nhánh gốc `lehai0211` (`5a29f17`).  
**Trạng thái dữ liệu thật:** Không chỉnh sửa code, không merge, không push, không thay đổi `.env`, `credentials.json`, `storage/chatbot.db`, `storage/faiss/` hay Google Sheets thật.

---

## 1. Tổng quan kết quả

- **Kết luận đề xuất:** **READY TO MERGE** *(với lưu ý 2 điểm Medium nên theo dõi/bổ sung ở đợt bảo trì nhẹ sau merge và các giới hạn single-instance đã tài liệu hóa rõ).*
- **Bộ kiểm thử:** `74 passed, 1 warning in 29.90s` (gồm 37 test regression gốc + 37 test mới across 8 giai đoạn, gồm stress test 10/50/100 senders).
- **Lỗi Critical / High:** **0** (không phát hiện rò rỉ secret, không rò rỉ dữ liệu đa team, không mất đơn hàng/message trong SQLite).

---

## 2. Phần 1 — Git Audit

- **`git status -s` (trước khi xuất file báo cáo này):** Working tree sạch, không có file rác hoặc thay đổi ngoài dự kiến.
- **Lịch sử commit từ `lehai0211` (`5a29f17`) đến `acce414` (8 commit độc lập):**
  1. `ca0b47d` — Stage 1: Config compatibility, versioned DB migrations, Provider interfaces
  2. `a8720b4` — Stage 2: Versioned FAISS index, atomic switch, E5 metadata, RAG cache
  3. `3017b4f` — Stage 3: Generalized `LLMRouter`, circuit breaker, tool idempotency, modular prompt, Direct RAG toggle
  4. `25a55dd` — Stage 4: `order_drafts`, `orders`, `order_outbox`, lease recovery, `MaDonHang` dedup
  5. `2fead76` — Stage 5: SQLite persistent `messenger_queue`, watermark/debounce, atomic lease, bounded worker
  6. `12545d2` — Stage 6: Security, hashed API keys, rate limit, ops/health endpoints, metrics, consistent SQLite+FAISS backup/restore
  7. `6b5007d` — Stage 7: Feature-flagged `SemanticAnswerCache`
  8. `acce414` — Stage 8: Stress/load tests (10/50/100 senders) & `docs/ENTERPRISE_UPGRADE.md`
- **Diff `lehai0211..feat/enterprise-optimization`:** 50 file thay đổi (`+7,600 / -271` dòng). Không có file nhạy cảm bị track (`.env`, `credentials.json`, `*.db`, `*.log`, `storage/*` đều trả rỗng khi kiểm tra `git ls-files`).
- **Remote tracking:** `feat/enterprise-optimization` là nhánh local mới, chưa push lên remote; không bị behind/diverged.
- **`.gitignore`:** Đã chặn `.env`, `credentials.json`, `storage/`, `faiss_index/`, `/data/`, `.venv`, `__pycache__/`.

---

## 3. Phần 2 — Code Audit (Danh sách phát hiện theo mức độ)

### Critical / High
- **Không phát hiện lỗi Critical hoặc High.**
  - Locking & concurrency: `Database._lock` + `BEGIN IMMEDIATE` + lease verification (`WHERE id=? AND status='processing' AND lease_owner=?`) ngăn race condition ở cả `messenger_queue` và `order_outbox`.
  - Shutdown: Cả `MessengerQueueWorker.stop()` và `OrderOutboxWorker.stop()` đều được gọi trong `lifespan` `finally:` block ([app/main.py](file:///c:/chat-bot-DT/app/main.py)), join thread và đóng `ThreadPoolExecutor` sạch sẽ.
  - Windows file locking: `RAGService` build vào `staging_vN_*`, đổi con trỏ `current.json` bằng `os.replace`, giữ `previous_version`, bỏ qua `PermissionError` khi dọn bản cũ.

### Medium
1. **`M-1` — Metrics chưa ghi nhận model/provider fallback thực tế từ `LLMRouter`:**
   - **Vị trí:** [app/services/chat_service.py](file:///c:/chat-bot-DT/app/services/chat_service.py) (hàm `_record_metric` và các lệnh gọi `router.execute(...)`).
   - **Chi tiết:** Khi `LLMRouter` chuyển sang model/provider fallback (`route_res.fallback_used=True`, `route_res.model_name`), `ChatService.chat()` chưa truyền `route_res.provider_name` / `route_res.model_name` / `route_res.fallback_used` vào `_record_metric(...)`, nên `chat_metrics` vẫn ghi giá trị mặc định của cấu hình chính; đồng thời các nhánh return sớm (forced order confirmation, small-talk) chưa gọi `_record_metric(...)`.
   - **Tác động:** Không ảnh hưởng nghiệp vụ chat hay đơn hàng, chỉ làm số liệu `by_model` và `fallback_count` trong `/v1/metrics` chưa phản ánh đầy đủ lượt fallback.
2. **`M-2` — `SemanticAnswerCache` chưa chủ động giải phóng RAM ngay khi sửa Knowledge:**
   - **Vị trí:** [app/services/knowledge_service.py](file:///c:/chat-bot-DT/app/services/knowledge_service.py) & [app/services/cache/semantic_cache.py](file:///c:/chat-bot-DT/app/services/cache/semantic_cache.py).
   - **Chi tiết:** Vì cache key gắn với `knowledge_version` nên dữ liệu cũ **không bao giờ bị trả nhầm** sau khi sửa tri thức; tuy nhiên entry của version cũ chỉ được giải phóng theo TTL/LRU thay vì gọi `invalidate_team(team_id)` ngay lập tức. (Rủi ro thấp vì cache giới hạn `maxsize=256` và mặc định OFF).

### Low
1. **`L-1` — `TeamRateLimiter` lưu trong RAM & buffer request body:** [app/main.py](file:///c:/chat-bot-DT/app/main.py) đọc `await request.body()` để kiểm tra `max_request_bytes` (an toàn với trần 1 MB), và `TeamRateLimiter` reset khi restart (phù hợp 1 instance).
2. **`L-2` — DeprecationWarning từ `langchain_community.vectorstores.FAISS`:** [app/services/rag_service.py#L22](file:///c:/chat-bot-DT/app/services/rag_service.py#L22) phát 1 warning từ thư viện ngoài khi import.
3. **`L-3` — Giới hạn at-least-once của Google Sheets khi thiếu quyền sửa header:** [app/services/integrations/google_sheet.py](file:///c:/chat-bot-DT/app/services/integrations/google_sheet.py) tự thêm cột 10 `MaDonHang` khi row 1 có `<= 9` cột; nếu không có quyền `update_cell` hoặc header bị sửa tay, hệ thống log cảnh báo và chạy ở mức *at-least-once*.

---

## 4. Phần 3 — Security Audit

| Hạng mục | Kết quả | Chi tiết xác minh |
|---|---|---|
| API key hashing | Đạt | `team_api_keys` chỉ lưu `key_hash` (SHA-256 của random key `dtk_...` entropy >=256-bit) + `key_prefix`; hỗ trợ tạo/thu hồi/xoay vòng tại `/v1/auth/keys*`, tương thích ngược `APP_API_KEYS`. |
| Auth & Authorization | Đạt | `/v1/knowledge*`, `/v1/queue/status`, `/v1/metrics`, `/v1/orders*`, `/v1/auth/keys*` đều bắt buộc `require_team_auth`. Không tin `team_id` từ client. |
| Messenger HMAC | Đạt | [app/services/integrations/messenger.py](file:///c:/chat-bot-DT/app/services/integrations/messenger.py) verify `X-Hub-Signature-256` trên `raw_body` bằng `hmac.compare_digest`. |
| PII & Secret Masking | Đạt | `PIISecretMaskingFilter` ([app/core/logging.py](file:///c:/chat-bot-DT/app/core/logging.py)) che `Bearer`, `gsk_`/`sk-`/`dtk_`, `access_token`, SĐT VN. `/health/providers` không lộ secret. |
| Rate Limit & Size Limit | Đạt | Middleware trả `413` khi vượt `MAX_REQUEST_BYTES` (1 MB) và `429` theo `team_id` khi vượt `TEAM_RATE_LIMIT_PER_MINUTE` (120). |
| Team Isolation | Đạt | Mọi bảng có `team_id` đều lọc `WHERE team_id = ?`; `test_security_and_isolation.py` đã xác minh Team B không đọc/replay được đơn & dead-letter của Team A. |

---

## 5. Phần 4 — Data Integrity Audit

- **Migration từ DB cũ:** `app/db_migrations.py` dùng `schema_migrations`, khóa đa tiến trình (`.migrate.lock` + `BEGIN IMMEDIATE`), không xóa/đổi tên `knowledge_items` & `chat_messages`; đã test trên bản sao `storage/chatbot.db` thật.
- **Foreign Keys & WAL:** `PRAGMA foreign_keys = ON` bật trên mọi connection ([app/db.py](file:///c:/chat-bot-DT/app/db.py)), `journal_mode = WAL`, `busy_timeout = 5000`.
- **Order + Outbox Atomicity:** `OrderService.create_order_atomic` ghi `orders` + `order_outbox` + đóng `order_drafts` trong 1 `BEGIN IMMEDIATE` transaction duy nhất.
- **Messenger Queue Dedup & Lease:** `UNIQUE(team_id, mid)`, atomic claim `UPDATE ... WHERE id IN (...) AND status IN ('pending','retry')`, lease owner check khi hoàn tất/thất bại, thu hồi lease hết hạn khi crash/restart.
- **FAISS & `team_state` + Backup/Restore:** `BackupService` dùng `sqlite3.Connection.backup` + sao chép FAISS version đang active trong `current.json` + `manifest.json`; restore kiểm tra `PRAGMA integrity_check` và tự rebuild nếu FAISS thiếu/lệch `knowledge_version`.

---

## 6. Phần 5 — Test Audit

- **Kết quả chạy:** `& "c:\chat-bot-DT\.venv\Scripts\pytest.exe" -q` → **`74 passed, 1 warning in 29.90s`**.
- **Warning duy nhất:** `DeprecationWarning` tại `app/services/rag_service.py:22` (`from langchain_community.vectorstores import FAISS`).
- **Chất lượng kiểm thử:** Các test mới không chỉ assert mock được gọi mà kiểm chứng trạng thái DB thật, rollback transaction, race condition đa luồng/đa tiến trình, phục hồi lease hết hạn, `PRAGMA integrity_check`, và đo latency/throughput/RAM thực tế (10/50/100 senders).
- **Test còn thiếu (nên bổ sung sau merge):**
  1. Unit/integration test cho `WebhookOrderSink` với HTTP mock kiểm tra header `Idempotency-Key` và `X-Webhook-Signature`.
  2. Test `OrderDraftService.cleanup_expired_drafts()` hết hạn TTL.
  3. Test xác minh `chat_metrics.fallback_used` và `model` khi `LLMRouter` chuyển sang model fallback (đi kèm sửa `M-1`).

---

## 7. Phần 6 — Production Readiness

- **Chạy local trên Windows & 1 Server:** **Sẵn sàng** (đã xác minh lock file, `os.replace`, `PermissionError` guard, graceful shutdown, stress 100 senders / 200 msgs đạt ~20.7 msg/s không lỗi với Fake LLM).
- **Tự phục hồi sau restart:** **Có** (`messenger_queue`, `order_outbox`, `staging_v*` cleanup & fallback `previous_version` FAISS).
- **Backup & Restore:** **Có** (`BackupService` với SQLite Online Backup API + FAISS + `manifest.json` + `PRAGMA integrity_check`).
- **Khi Groq hết quota / Messenger / Google Sheets lỗi tạm thời:** `LLMRouter` hỗ trợ fallback model/provider + circuit breaker; `OrderOutboxWorker` & `MessengerQueueWorker` retry theo backoff và lưu `dead_letter` để replay, không làm mất đơn hay tin nhắn nội bộ.
- **Giới hạn đã nêu rõ:** SQLite chỉ hỗ trợ **1 instance**; FIFO chỉ bảo đảm trong cửa sổ watermark/debounce (8s); Google Sheets/Webhook ngoài chỉ đạt *at-least-once* nếu đích không hỗ trợ idempotency; `intfloat/multilingual-e5-small` cần Internet ở lần tải đầu tiên.
- **Cấu hình cần rà soát trước khi chạy thật:** Kiểm tra `.env` thật (`APP_ENV=production`, `MESSENGER_APP_SECRET`, `MESSENGER_SYNC_DRAIN_IN_TEST=false`, `ORDER_SYNC_DISPATCH_IN_TEST=false`, `SEMANTIC_CACHE_ENABLED=false`, `ENABLE_GOOGLE_SHEET=true`, `GOOGLE_SHEET_ID`) và lên lịch chạy `BackupService.create_backup()` định kỳ.

---

## 8. Những việc trước khi Merge & Đề xuất cuối cùng

- **Có bắt buộc chặn merge không?** **Không** — không có lỗi Critical/High.
- **Việc nên làm trước hoặc ngay sau merge:**
  1. Quyết định giữ hay loại bỏ file báo cáo [docs/FINAL_AUDIT.md](file:///c:/chat-bot-DT/docs/FINAL_AUDIT.md) khỏi commit merge (hoặc commit thêm nếu muốn lưu lịch sử audit).
  2. Có thể tạo 1 PR/commit nhỏ sau merge để xử lý `M-1` (truyền `route_res.model_name` & `fallback_used` vào `_record_metric`) và bổ sung 3 test còn thiếu ở Mục 6.

**ĐỀ XUẤT CUỐI CÙNG: `READY TO MERGE`** *(vào `lehai0211` sau khi bạn duyệt kết quả audit này).*
